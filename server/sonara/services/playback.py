"""Favorites, the remembered playback queue, and listening history with play-counting rules.

Play-counting rules
-------------------
* An event becomes a **play** once ``played_ms >= min(30 s, 50 % of the duration)``.
* A play is **complete** when the final report has ``played_ms >= 90 %`` of the duration, otherwise
  **partial**. A final report below the play threshold and under 30 s is a **skip**.
* Events are idempotent by ``(user, client_event_id)``; clients may report progress repeatedly and
  each threshold is counted at most once.
* A second event for the same track that starts while a previous counted play of it would still be
  running (started within that track's duration) is not counted again, so overlapping devices or
  duplicate submissions cannot inflate statistics.
* Nothing is recorded when the user has disabled history collection.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload

from sonara.core.errors import BadRequest, Conflict, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Favorite,
    ListeningEvent,
    PlaybackQueue,
    PlaybackQueueEntry,
    Playlist,
    Track,
    User,
    UserRating,
    UserTrackStatistics,
)

PLAY_THRESHOLD_MS = 30_000
COMPLETE_RATIO = 0.9
MAX_QUEUE = 2000
FAVORITE_TYPES = {"track": Track, "album": Album, "artist": Artist, "playlist": Playlist}


# --- favorites -------------------------------------------------------------------------------------------------


def set_favorite(db: Session, user: User, entity_type: str, entity_id: uuid.UUID, liked: bool) -> None:
    model = FAVORITE_TYPES.get(entity_type)
    if model is None:
        raise NotFound(f"Unknown favorite type '{entity_type}'.")
    if liked:
        entity = db.get(model, entity_id)
        if entity is None or (isinstance(entity, Playlist) and not _can_open(db, entity, user)):
            raise NotFound(f"{entity_type.capitalize()} not found.")
        db.execute(
            insert(Favorite)
            .values(user_id=user.id, entity_type=entity_type, entity_id=entity_id)
            .on_conflict_do_nothing()
        )
    else:
        db.execute(
            delete(Favorite).where(
                Favorite.user_id == user.id,
                Favorite.entity_type == entity_type,
                Favorite.entity_id == entity_id,
            )
        )
    if entity_type == "track":
        _listening_changed(db, user)


def _can_open(db: Session, playlist: Playlist, user: User) -> bool:
    from sonara.services.playlists import can_view

    return can_view(db, playlist, user)


def set_rating(db: Session, user: User, track_id: uuid.UUID, rating: int | None) -> None:
    """Rate a track 1-5 (``None`` clears the rating)."""
    if db.get(Track, track_id) is None:
        raise NotFound("Track not found.")
    if rating is None:
        db.execute(delete(UserRating).where(UserRating.user_id == user.id, UserRating.track_id == track_id))
    else:
        db.execute(
            insert(UserRating)
            .values(user_id=user.id, track_id=track_id, rating=rating)
            .on_conflict_do_update(
                index_elements=[UserRating.user_id, UserRating.track_id],
                set_={"rating": rating, "updated_at": func.now()},
            )
        )
    _listening_changed(db, user)


def ratings(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not ids:
        return {}
    return {
        t: int(r)
        for t, r in db.execute(
            select(UserRating.track_id, UserRating.rating).where(
                UserRating.user_id == user.id, in_values(UserRating.track_id, ids)
            )
        ).all()
    }


def _listening_changed(db: Session, user: User) -> None:
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db, owner_id=user.id)


def liked_ids(db: Session, user: User, entity_type: str, ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    if not ids:
        return set()
    return set(
        db.scalars(
            select(Favorite.entity_id).where(
                Favorite.user_id == user.id,
                Favorite.entity_type == entity_type,
                in_values(Favorite.entity_id, ids),
            )
        )
    )


def liked_tracks(
    db: Session, user: User, *, limit: int, cursor: str | None
) -> tuple[list[tuple[Track, datetime]], str | None]:
    stmt = (
        select(Track, Favorite.created_at)
        .join(Favorite, and_(Favorite.entity_id == Track.id, Favorite.entity_type == "track"))
        .where(Favorite.user_id == user.id, Track.available.is_(True))
        .options(selectinload(Track.artist_links))
        .order_by(Favorite.created_at.desc(), Track.id.desc())
    )
    if cursor:
        stamp, last_id = decode_cursor(cursor, 2)
        when = datetime.fromisoformat(str(stamp))
        stmt = stmt.where(
            or_(
                Favorite.created_at < when,
                and_(Favorite.created_at == when, Track.id < uuid.UUID(str(last_id))),
            )
        )
    rows = [(r[0], r[1]) for r in db.execute(stmt.limit(limit + 1)).unique().all()]
    next_cursor = None
    if len(rows) > limit:
        track, when = rows[limit - 1]
        next_cursor = encode_cursor([when.isoformat(), str(track.id)])
    return rows[:limit], next_cursor


def liked_count(db: Session, user: User) -> int:
    from sqlalchemy import func

    return int(
        db.scalar(
            select(func.count())
            .select_from(Favorite)
            .join(Track, Track.id == Favorite.entity_id)
            .where(Favorite.user_id == user.id, Favorite.entity_type == "track", Track.available.is_(True))
        )
        or 0
    )


# --- queue -----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class QueueState:
    queue: PlaybackQueue
    tracks: list[Track]


def _queue_row(db: Session, user: User) -> PlaybackQueue:
    queue = db.get(PlaybackQueue, user.id)
    if queue is None:
        db.execute(insert(PlaybackQueue).values(user_id=user.id).on_conflict_do_nothing())
        queue = db.get(PlaybackQueue, user.id)
    assert queue is not None
    return queue


def get_queue(db: Session, user: User) -> QueueState:
    queue = _queue_row(db, user)
    tracks = list(
        db.scalars(
            select(Track)
            .join(PlaybackQueueEntry, PlaybackQueueEntry.track_id == Track.id)
            .where(PlaybackQueueEntry.user_id == user.id, Track.available.is_(True))
            .options(selectinload(Track.artist_links))
            .order_by(PlaybackQueueEntry.position)
        ).unique()
    )
    if tracks and queue.current_index >= len(tracks):
        queue.current_index = len(tracks) - 1
    return QueueState(queue, tracks)


def _validate_state(repeat_mode: str | None, context_type: str | None) -> None:
    if repeat_mode is not None and repeat_mode not in ("off", "all", "one"):
        raise ValidationFailed({"repeat_mode": ["must be off, all or one"]})
    if context_type is not None and context_type not in (
        "album",
        "artist",
        "playlist",
        "liked",
        "search",
        "queue",
    ):
        raise ValidationFailed({"context_type": ["unknown context type"]})


def replace_queue(
    db: Session,
    user: User,
    *,
    track_ids: Sequence[uuid.UUID],
    current_index: int,
    position_ms: int,
    shuffle: bool,
    repeat_mode: str,
    context_type: str | None,
    context_id: uuid.UUID | None,
    expected_version: int | None,
) -> QueueState:
    _validate_state(repeat_mode, context_type)
    if len(track_ids) > MAX_QUEUE:
        raise ValidationFailed({"track_ids": [f"the queue can hold at most {MAX_QUEUE} tracks"]})
    queue = _queue_row(db, user)
    if expected_version is not None and expected_version != queue.version:
        raise Conflict("The queue changed on another device.", details={"current_version": queue.version})
    available = set(
        db.scalars(select(Track.id).where(in_values(Track.id, track_ids), Track.available.is_(True)))
    )
    kept = [t for t in track_ids if t in available]
    db.execute(delete(PlaybackQueueEntry).where(PlaybackQueueEntry.user_id == user.id))
    for position, track_id in enumerate(kept):
        db.add(PlaybackQueueEntry(user_id=user.id, track_id=track_id, position=position))
    queue.current_index = max(0, min(current_index, len(kept) - 1)) if kept else 0
    queue.position_ms = max(0, position_ms)
    queue.shuffle = shuffle
    queue.repeat_mode = repeat_mode
    queue.context_type = context_type
    queue.context_id = context_id
    queue.version += 1
    db.flush()
    return get_queue(db, user)


def update_queue_state(
    db: Session,
    user: User,
    *,
    fields: dict[str, object],
    expected_version: int | None,
) -> QueueState:
    _validate_state(fields.get("repeat_mode"), None)  # type: ignore[arg-type]
    state = get_queue(db, user)
    queue = state.queue
    if expected_version is not None and expected_version != queue.version:
        raise Conflict("The queue changed on another device.", details={"current_version": queue.version})
    if "current_index" in fields:
        index = int(fields["current_index"])  # type: ignore[call-overload]
        if state.tracks and not 0 <= index < len(state.tracks):
            raise ValidationFailed({"current_index": ["out of range"]})
        queue.current_index = index
    if "position_ms" in fields:
        queue.position_ms = max(0, int(fields["position_ms"]))  # type: ignore[call-overload]
    if "shuffle" in fields:
        queue.shuffle = bool(fields["shuffle"])
    if "repeat_mode" in fields:
        queue.repeat_mode = str(fields["repeat_mode"])
    if set(fields) - {"position_ms"}:
        queue.version += 1  # saving the playback position alone doesn't count as a change to the queue
    db.flush()
    return state


# --- listening events --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EventOutcome:
    recorded: bool
    counted: bool
    completed: bool
    skipped: bool


def _threshold(duration_ms: int | None) -> int:
    if not duration_ms:
        return PLAY_THRESHOLD_MS
    return min(PLAY_THRESHOLD_MS, duration_ms // 2)


def record_event(
    db: Session,
    user: User,
    *,
    client_event_id: str,
    track_id: uuid.UUID,
    started_at: datetime,
    played_ms: int,
    final: bool,
    context_type: str | None = None,
    context_id: uuid.UUID | None = None,
) -> EventOutcome:
    if not user.history_enabled:
        return EventOutcome(False, False, False, False)
    if not client_event_id or len(client_event_id) > 64:
        raise ValidationFailed({"client_event_id": ["must be 1-64 characters"]})
    now = utcnow()
    if started_at.tzinfo is None:
        raise ValidationFailed({"started_at": ["must include a time zone"]})
    if started_at > now + timedelta(minutes=5) or started_at < now - timedelta(days=30):
        raise ValidationFailed({"started_at": ["is outside the accepted range"]})
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    duration = track.duration_ms
    if played_ms < 0:
        raise BadRequest("played_ms cannot be negative.")
    elapsed_cap = int((now - started_at).total_seconds() * 1000) + 10_000
    played_ms = min(played_ms, (duration or played_ms) + 5_000, max(elapsed_cap, 0))

    db.execute(
        insert(ListeningEvent)
        .values(
            user_id=user.id,
            track_id=track_id,
            client_event_id=client_event_id,
            started_at=started_at,
            played_ms=0,
            duration_ms=duration,
            context_type=context_type,
            context_id=context_id,
        )
        .on_conflict_do_nothing(index_elements=[ListeningEvent.user_id, ListeningEvent.client_event_id])
    )
    event = db.scalar(
        select(ListeningEvent)
        .where(ListeningEvent.user_id == user.id, ListeningEvent.client_event_id == client_event_id)
        .with_for_update()
    )
    assert event is not None
    if event.track_id != track_id:
        raise Conflict("client_event_id was already used for a different track.")
    if event.ended_at is not None:
        return EventOutcome(True, event.counted, event.completed, event.skipped)
    from sonara.services import hooks

    if event.played_ms == 0:
        hooks.emit(db, "playback.started", {"track_id": str(track_id), "event_id": client_event_id,
                                            "started_at": started_at.isoformat()}, user_id=user.id)  # fmt: skip

    delta = max(0, played_ms - event.played_ms)
    event.played_ms = max(event.played_ms, played_ms)
    stats_values: dict[str, object] = {"total_listened_ms": delta}

    newly_counted = False
    if not event.counted and event.played_ms >= _threshold(duration):
        window = timedelta(milliseconds=duration or PLAY_THRESHOLD_MS)
        overlapping = db.scalar(
            select(ListeningEvent.id).where(
                ListeningEvent.user_id == user.id,
                ListeningEvent.track_id == track_id,
                ListeningEvent.counted.is_(True),
                ListeningEvent.id != event.id,
                ListeningEvent.started_at > started_at - window,
                ListeningEvent.started_at <= started_at + timedelta(seconds=1),
            )
        )
        if overlapping is None:
            event.counted = newly_counted = True
            stats_values["play_count"] = 1
    if final:
        event.ended_at = now
        if event.counted:
            if duration and event.played_ms >= duration * COMPLETE_RATIO:
                event.completed = True
                stats_values["complete_count"] = 1
            else:
                stats_values["partial_count"] = 1
        elif event.played_ms < PLAY_THRESHOLD_MS:
            event.skipped = True
            stats_values["skip_count"] = 1
        hooks.emit(db, "playback.completed", {"track_id": str(track_id), "event_id": client_event_id,
                                              "played_ms": event.played_ms, "counted": event.counted,
                                              "skipped": event.skipped}, user_id=user.id)  # fmt: skip

    stmt = insert(UserTrackStatistics).values(
        user_id=user.id,
        track_id=track_id,
        play_count=int(stats_values.get("play_count", 0)),  # type: ignore[call-overload]
        complete_count=int(stats_values.get("complete_count", 0)),  # type: ignore[call-overload]
        partial_count=int(stats_values.get("partial_count", 0)),  # type: ignore[call-overload]
        skip_count=int(stats_values.get("skip_count", 0)),  # type: ignore[call-overload]
        total_listened_ms=delta,
        last_played_at=started_at if newly_counted else None,
    )
    excluded = stmt.excluded
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=[UserTrackStatistics.user_id, UserTrackStatistics.track_id],
            set_={
                "play_count": UserTrackStatistics.play_count + excluded.play_count,
                "complete_count": UserTrackStatistics.complete_count + excluded.complete_count,
                "partial_count": UserTrackStatistics.partial_count + excluded.partial_count,
                "skip_count": UserTrackStatistics.skip_count + excluded.skip_count,
                "total_listened_ms": UserTrackStatistics.total_listened_ms + excluded.total_listened_ms,
                "last_played_at": _greatest(UserTrackStatistics.last_played_at, excluded.last_played_at),
            },
        )
    )
    db.flush()
    _listening_changed(db, user)
    return EventOutcome(True, event.counted, event.completed, event.skipped)


def _greatest(a: object, b: object) -> object:
    from sqlalchemy import func

    return func.greatest(a, b)


def history(
    db: Session, user: User, *, limit: int, cursor: str | None
) -> tuple[list[tuple[ListeningEvent, Track]], str | None]:
    stmt = (
        select(ListeningEvent, Track)
        .join(Track, Track.id == ListeningEvent.track_id)
        .where(ListeningEvent.user_id == user.id, ListeningEvent.counted.is_(True), Track.available.is_(True))
        .options(selectinload(Track.artist_links))
        .order_by(ListeningEvent.started_at.desc(), ListeningEvent.id.desc())
    )
    if cursor:
        stamp, last_id = decode_cursor(cursor, 2)
        when = datetime.fromisoformat(str(stamp))
        stmt = stmt.where(
            or_(
                ListeningEvent.started_at < when,
                and_(ListeningEvent.started_at == when, ListeningEvent.id < uuid.UUID(str(last_id))),
            )
        )
    rows = [(r[0], r[1]) for r in db.execute(stmt.limit(limit + 1)).unique().all()]
    next_cursor = None
    if len(rows) > limit:
        event, _ = rows[limit - 1]
        next_cursor = encode_cursor([event.started_at.isoformat(), str(event.id)])
    return rows[:limit], next_cursor
