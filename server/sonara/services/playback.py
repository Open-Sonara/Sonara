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

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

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
from sonara.services import scrobble

logger = logging.getLogger(__name__)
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
        added = db.execute(
            insert(Favorite)
            .values(user_id=user.id, entity_type=entity_type, entity_id=entity_id)
            .on_conflict_do_nothing()
            .returning(Favorite.entity_id)
        ).first()
        changed = added is not None
        if changed and entity_type in ("track", "album", "artist"):
            from sonara.services import hooks

            # track.liked, and since Phase 35 album.liked / artist.liked (Flow triggers and templates; enrollment reads
            # favorites in its daily pass instead)
            hooks.emit(db, f"{entity_type}.liked", {f"{entity_type}_id": str(entity_id)}, user_id=user.id)
    else:
        removed = db.execute(
            delete(Favorite)
            .where(
                Favorite.user_id == user.id,
                Favorite.entity_type == entity_type,
                Favorite.entity_id == entity_id,
            )
            .returning(Favorite.entity_id)
        ).first()
        changed = removed is not None
    if entity_type in ("track", "artist"):  # artist: smart playlists with "Artist you liked" (Phase 35)
        _listening_changed(db, user)
    if entity_type != "playlist":
        _taste_changed(db, user.id)
    if changed and entity_type == "track":
        scrobble.loved(db, user, entity_id, liked)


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
    _taste_changed(db, user.id)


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


def _taste_changed(db: Session, user_id: uuid.UUID) -> None:
    """What the person said about music changed: their taste profiles for Blends are built again within the hour
    (Phase 42). Not for plays, which those profiles find by themselves."""
    from sonara.services.blend import taste

    taste.mark_stale(db, user_id)


def _listening_changed(db: Session, user: User) -> None:
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db, owner_id=user.id)


# --- bulk paths (Phase 38, Sonara Migration) ------------------------------------------------------------------------
#
# Imports write thousands of favorites and ratings at once: one statement per 1,000 rows, the source's dates kept, no
# ``*.liked`` hooks per row (Flow and enrollment would otherwise react to every imported like), and one smart playlist
# refresh per person at the end (:func:`listening_changed_for`).


def bulk_set_favorites(db: Session, user_id: uuid.UUID, items: Sequence[tuple[str, uuid.UUID, datetime | None]]
                       ) -> set[tuple[str, uuid.UUID]]:  # fmt: skip
    """Add favorites ``(entity type, id, liked at)`` for one person, keeping the source's dates; favorites the person
    already has stay as they are. The caller checks the entities exist. Returns the ``(type, id)`` pairs added.
    A favorite without a usable source date gets "now" and ``date_known=False`` (Phase 41: Time Machine never shows
    the import day as the day it was favorited)."""
    now = utcnow()
    unique: dict[tuple[str, uuid.UUID], datetime] = {}
    known: set[tuple[str, uuid.UUID]] = set()
    for entity_type, entity_id, created_at in items:
        if entity_type not in ("track", "album", "artist"):
            raise ValueError(f"imports add track, album and artist favorites, not {entity_type!r}")
        dated = created_at is not None and created_at <= now
        when = created_at if dated and created_at is not None else now
        key = (entity_type, entity_id)
        unique[key] = min(unique.get(key, when), when)
        if dated:
            known.add(key)  # a dated item is always <= now, so the earliest date kept is a known one
    rows = [
        {"user_id": user_id, "entity_type": t, "entity_id": i, "created_at": c, "date_known": (t, i) in known}
        for (t, i), c in unique.items()
    ]
    added: set[tuple[str, uuid.UUID]] = set()
    for start in range(0, len(rows), 1000):
        stmt = (insert(Favorite).values(rows[start : start + 1000]).on_conflict_do_nothing()
                .returning(Favorite.entity_type, Favorite.entity_id))  # fmt: skip
        added.update((t, i) for t, i in db.execute(stmt))
    return added


def bulk_set_ratings(db: Session, user_id: uuid.UUID, ratings: dict[uuid.UUID, int], *,
                     update: Sequence[uuid.UUID] = ()) -> tuple[set[uuid.UUID], set[uuid.UUID]]:  # fmt: skip
    """Set 1-5 ratings for one person in bulk: tracks without a rating get one; tracks with one keep it unless they're
    in ``update`` (an import refreshing its own earlier rating). Returns ``(created, updated)`` track ids."""
    for value in ratings.values():
        if not 1 <= int(value) <= 5:
            raise ValueError("ratings are 1-5")
    rows = [{"user_id": user_id, "track_id": t, "rating": int(r)} for t, r in ratings.items()]
    created: set[uuid.UUID] = set()
    for start in range(0, len(rows), 1000):
        stmt = (insert(UserRating).values(rows[start : start + 1000]).on_conflict_do_nothing()
                .returning(UserRating.track_id))  # fmt: skip
        created.update(db.scalars(stmt))
    updated: set[uuid.UUID] = set()
    by_value: dict[int, list[uuid.UUID]] = {}
    for track_id in update:
        if track_id in ratings and track_id not in created:
            by_value.setdefault(int(ratings[track_id]), []).append(track_id)
    from sqlalchemy import update as sql_update

    for value, ids in by_value.items():
        for start in range(0, len(ids), 1000):
            chunk = ids[start : start + 1000]
            changed = db.scalars(sql_update(UserRating).where(UserRating.user_id == user_id,
                                                              in_values(UserRating.track_id, chunk))
                                 .values(rating=value, updated_at=func.now()).returning(UserRating.track_id))  # fmt: skip
            updated.update(changed)
    return created, updated


def listening_changed_for(db: Session, user_id: uuid.UUID) -> None:
    """One person's favorites or ratings changed in bulk: their smart playlists refresh once."""
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db, owner_id=user_id)
    _taste_changed(db, user_id)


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
    # one row per entry: a song queued twice is listed twice (no unique(): Track's joined loads are many-to-one)
    tracks = list(
        db.scalars(
            select(Track)
            .join(PlaybackQueueEntry, PlaybackQueueEntry.track_id == Track.id)
            .where(PlaybackQueueEntry.user_id == user.id, Track.available.is_(True))
            .options(selectinload(Track.artist_links))
            .order_by(PlaybackQueueEntry.position)
        )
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
        "collection",  # Phase 35: played from a collection (its available recordings)
        "blend",  # Phase 42: played from a Blend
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
    changed_by: str | None = None,
) -> QueueState:
    """Replace the queue. ``changed_by``: the Subsonic app saving it (``c``); None for Sonara's own players."""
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
    queue.changed_by = changed_by[:64] if changed_by else None
    queue.version += 1
    db.flush()
    return get_queue(db, user)


def update_queue_state(
    db: Session,
    user: User,
    *,
    fields: dict[str, object],
    expected_version: int | None,
    changed_by: str | None = None,
) -> QueueState:
    """Change the queue's state. ``changed_by``: the Subsonic app saving it (``c``); None for Sonara's own players."""
    _validate_state(fields.get("repeat_mode"), None)  # type: ignore[arg-type]
    state = get_queue(db, user)
    queue = state.queue
    if expected_version is not None and expected_version != queue.version:
        raise Conflict("The queue changed on another device.", details={"current_version": queue.version})
    if "current_index" in fields:
        index = int(fields["current_index"])  # type: ignore[call-overload]
        if state.tracks and not 0 <= index < len(state.tracks):
            raise ValidationFailed({"current_index": ["out of range"]})
        if index != queue.current_index and "position_ms" not in fields:
            # Another track: the saved position was the previous track's. A device restoring the queue would seek the
            # new track there (past its end when it's shorter), so it starts at 0 unless a position comes with it.
            queue.position_ms = 0
        queue.current_index = index
    if "position_ms" in fields:
        queue.position_ms = max(0, int(fields["position_ms"]))  # type: ignore[call-overload]
    if "shuffle" in fields:
        queue.shuffle = bool(fields["shuffle"])
    if "repeat_mode" in fields:
        queue.repeat_mode = str(fields["repeat_mode"])
    queue.changed_by = changed_by[:64] if changed_by else None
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
    network: str | None = None,
    client_cached: bool | None = None,
    device_label: str | None = None,
) -> EventOutcome:
    """Record a listening event. ``network`` (``local``/``remote``, from the client's address) and ``client_cached``
    (the client played its own cached copy, as it says) go into the playback events' payloads for Sonara Flow; they're
    left out when unknown. ``device_label``: what played it, kept on a new event (the Subsonic app's name; Sonara's own
    players leave it empty)."""
    from sonara.services.storage import enforce

    # Phase 34: a playback report keeps the device's stream lease alive (ends it with the play); cheap, never raises
    enforce.heartbeat_playback(db, user, track_id, final=final)
    if not user.history_enabled:
        # nothing is kept here; the person's scrobbling accounts may still get the play (they decide, off by default)
        scrobble.enqueue(db, user, scrobble.Play(client_event_id, track_id, started_at, played_ms, final, counted=None,
                                                 subsonic=device_label is not None))  # fmt: skip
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
            device_label=(device_label.strip()[:120] or None) if device_label else None,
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
    if event.delivered is None:
        # Phase 36: what the stream request of this track actually sent this listener (asset, codec, transcoded
        # quality, local or remote), for Rewind's listening quality; stays empty when nothing is known
        from sonara.services.quality import playback as quality_playback

        event.delivered = quality_playback.delivered_for(user.id, track_id)
    from sonara.services import hooks

    extra: dict[str, Any] = {}
    if network in ("local", "remote"):
        extra["network"] = network
    if client_cached is not None:
        extra["client_cached"] = bool(client_cached)
    first = event.played_ms == 0
    if first:
        hooks.emit(db, "playback.started", {"track_id": str(track_id), "event_id": client_event_id,
                                            "started_at": started_at.isoformat(), **extra}, user_id=user.id)  # fmt: skip
        if track.primary_audio_file_id is not None:
            from sonara.services.storage import cache

            # Sonara Storage: recency for the local cache (cheap; never raises). cache_on_play waits until the play
            # counts, so skipping a track doesn't download it in full.
            cache.record_access(db, "audio", track.primary_audio_file_id, queue_download=False)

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
            if track.primary_audio_file_id is not None:
                from sonara.services.storage import cache

                cache.cache_on_play(db, track.primary_audio_file_id)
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
                                              "skipped": event.skipped, **extra}, user_id=user.id)  # fmt: skip
        if event.skipped:
            hooks.emit(db, "playback.skipped", {"track_id": str(track_id), "event_id": client_event_id,
                                                "played_ms": event.played_ms, **extra}, user_id=user.id)  # fmt: skip
        elif event.completed and hooks.wanted(db, "playback.queue_finished"):
            finished = _queue_finished(db, user, track_id)
            if finished is not None:
                hooks.emit(db, "playback.queue_finished", finished, user_id=user.id)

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
    play_count = db.execute(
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
        ).returning(UserTrackStatistics.play_count - UserTrackStatistics.imported_play_count)
    ).scalar()  # native plays only: imported history never earns a milestone (Phase 38)
    db.flush()
    if (newly_counted or delta) and hooks.wanted(db, "listening.milestone"):
        _milestones(db, user, track_id, play_count if newly_counted else None, delta)
    _listening_changed(db, user)
    scrobble.enqueue(db, user, scrobble.Play(client_event_id, track_id, event.started_at, event.played_ms, final,
                                             counted=event.counted, first=first, subsonic=device_label is not None))  # fmt: skip
    return EventOutcome(True, event.counted, event.completed, event.skipped)


# A track's play count reaching one of these, and someone's total listening time reaching one of these (hours), is
# a listening milestone (``listening.milestone``). Each fires once, when the count crosses it.
TRACK_PLAY_MILESTONES = (10, 25, 50, 100, 250, 500, 1000)
LISTENING_HOUR_MILESTONES = (1, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)
_MILESTONE_LOCK = 29  # advisory lock namespace: one milestone check per person at a time


def _milestones(db: Session, user: User, track_id: uuid.UUID, play_count: int | None, delta_ms: int) -> None:
    """Emit the milestones this report crossed. Only runs when something listens to ``listening.milestone``.

    Crossing is exact: a track's count goes up by one per counted play (under the statistics row's lock), and
    the person's total is summed under a per-person advisory lock after this report's own update, so two devices
    reporting at once split the range between them instead of both (or neither) seeing a milestone.

    Both count native listening only (``play_count`` is the native count here, and the total subtracts
    ``imported_listened_ms``): imported history never triggers live rewards (decisions §9, MX38)."""
    import zlib

    from sqlalchemy import text

    from sonara.services import hooks

    if play_count in TRACK_PLAY_MILESTONES:
        hooks.emit(db, "listening.milestone", {"kind": "track_plays", "value": play_count,
                                               "track_id": str(track_id)}, user_id=user.id)  # fmt: skip
    if delta_ms <= 0:
        return
    db.execute(text("SELECT pg_advisory_xact_lock(:ns, :key)"),
               {"ns": _MILESTONE_LOCK, "key": zlib.crc32(user.id.bytes) & 0x7FFFFFFF})  # fmt: skip
    native_ms = UserTrackStatistics.total_listened_ms - UserTrackStatistics.imported_listened_ms
    total = int(db.scalar(select(func.coalesce(func.sum(native_ms), 0))
                          .where(UserTrackStatistics.user_id == user.id)) or 0)  # fmt: skip
    before, after = (total - delta_ms) / 3_600_000, total / 3_600_000
    for hours in LISTENING_HOUR_MILESTONES:
        if before < hours <= after:
            hooks.emit(db, "listening.milestone", {"kind": "listening_hours", "value": hours,
                                                   "track_id": str(track_id)}, user_id=user.id)  # fmt: skip


def _queue_finished(db: Session, user: User, track_id: uuid.UUID) -> dict[str, object] | None:
    """The payload of ``playback.queue_finished`` when this finished track was the last of the saved queue (repeat
    off), else ``None``. Only asked when something listens."""
    queue = db.get(PlaybackQueue, user.id)
    if queue is None or queue.repeat_mode != "off":
        return None
    ids = list(db.scalars(select(PlaybackQueueEntry.track_id).join(Track, Track.id == PlaybackQueueEntry.track_id)
                          .where(PlaybackQueueEntry.user_id == user.id, Track.available.is_(True))
                          .order_by(PlaybackQueueEntry.position)))  # fmt: skip
    if not ids or ids[-1] != track_id or queue.current_index != len(ids) - 1:
        return None
    return {"track_id": str(track_id), "tracks": len(ids), "context_type": queue.context_type,
            "context_id": str(queue.context_id) if queue.context_id else None}  # fmt: skip


def announce_state_changes(
    user_id: uuid.UUID, changes: Sequence[str], previous: dict[str, object] | None, current: dict[str, object]
) -> None:
    """Hook events for what a Sonara Connect state report changed: ``playback.paused`` and
    ``playback.device_changed``. Called from the Connect socket; never raises. When nothing listens, the session
    it opens never runs a query (both listener lookups are cached)."""
    wanted = [c for c in changes if c in ("playback.paused", "playback.device_changed")]
    if not wanted:
        return
    from sonara.db.session import session_scope
    from sonara.services import hooks

    try:
        with session_scope() as db:
            for event_type in wanted:
                payload: dict[str, object] = {"track_id": current.get("track_id"),
                                              "device_id": current.get("device_id"),
                                              "position_ms": current.get("position_ms")}  # fmt: skip
                if event_type == "playback.device_changed":
                    payload["previous_device_id"] = (previous or {}).get("device_id")
                hooks.emit(db, event_type, payload, user_id=user_id)
    except Exception:
        logger.warning("could not announce a playback change", exc_info=True)


def _greatest(a: object, b: object) -> object:
    from sqlalchemy import func

    return func.greatest(a, b)


def history_source_names(db: Session, events: Sequence[ListeningEvent]) -> dict[uuid.UUID, str]:
    """The migration sources' names of imported events (``/me/history`` labels them)."""
    from sonara.models import MigrationSource

    ids = {
        e.migration_source_id for e in events if e.origin is not None and e.migration_source_id is not None
    }
    if not ids:
        return {}
    return {row[0]: row[1] for row in db.execute(select(MigrationSource.id, MigrationSource.name)
                                                 .where(MigrationSource.id.in_(ids)))}  # fmt: skip


def history(
    db: Session, user: User, *, limit: int, cursor: str | None
) -> tuple[list[tuple[ListeningEvent, Track]], str | None]:
    """The person's listening history, newest first: native plays and imported history (labelled by the caller;
    imported plays whose recording isn't in the library aren't listed: there's no track to show)."""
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
