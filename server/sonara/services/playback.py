"""Favorites, the remembered playback queue, and listening history with play-counting rules.

Play-counting rules (how a play is measured: ``services/play_reports.py``)
--------------------------------------------------------------------------
* An event becomes a **play** once ``min(30 s, 50 % of the duration)`` of the track was heard (settings group
  ``insights``; a change applies to new plays).
* A play is **complete** when it ended and at least 90 % of the track was heard, otherwise **partial**. One that
  ended below the play threshold is a **skip**.
* Events are idempotent by ``(user, client_event_id)``; clients may report progress repeatedly and
  each threshold is counted at most once.
* Two plays of the same track at the same time count once, whichever arrives first, so overlapping devices or
  duplicate submissions cannot inflate statistics.
* A play that goes on on another device or after a reload is one play, carried by its last part.
* Nothing is recorded when the user has disabled history collection.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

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
    Device,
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
from sonara.services import play_reports as plays
from sonara.services import preference_changes, scrobble
from sonara.services.play_reports import PlayReport

if TYPE_CHECKING:
    from sonara.services.play_upkeep import Recount
    from sonara.services.settings import InsightsSettings

logger = logging.getLogger(__name__)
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
        if added is not None and entity_type in ("track", "album", "artist"):
            from sonara.services import hooks

            # track.liked, and since Phase 35 album.liked / artist.liked (Flow triggers and templates; enrollment reads
            # favorites in its daily pass instead)
            hooks.emit(db, f"{entity_type}.liked", {f"{entity_type}_id": str(entity_id)}, user_id=user.id)
        changed = added is not None
    else:
        removed = delete(Favorite).where(
            Favorite.user_id == user.id,
            Favorite.entity_type == entity_type,
            Favorite.entity_id == entity_id,
        )
        changed = db.execute(removed.returning(Favorite.entity_id)).first() is not None
    if changed:  # Phase 43: favorites keep only the present
        kind = "liked" if liked else "unliked"
        preference_changes.log(db, user, preference_changes.Change(kind, entity_type, entity_id))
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
    key = (UserRating.user_id == user.id, UserRating.track_id == track_id)
    old = db.scalar(select(UserRating.rating).where(*key))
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
    if old != rating:
        kind = "unrated" if rating is None else "rated"
        preference_changes.log(
            db, user, preference_changes.Change(kind, "track", track_id, old=old, new=rating)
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
    preference_changes.log_many(
        db, user_id, [preference_changes.Change("liked", t, i, occurred_at=unique[(t, i)], date_known=(t, i) in known)
                      for t, i in added], source="migration")  # fmt: skip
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

    old = {t: int(r) for t, r in db.execute(select(UserRating.track_id, UserRating.rating).where(
        UserRating.user_id == user_id, in_values(UserRating.track_id, [t for ids in by_value.values() for t in ids])))
        } if by_value else {}  # fmt: skip
    for value, ids in by_value.items():
        for start in range(0, len(ids), 1000):
            chunk = ids[start : start + 1000]
            changed = db.scalars(sql_update(UserRating).where(UserRating.user_id == user_id,
                                                              in_values(UserRating.track_id, chunk))
                                 .values(rating=value, updated_at=func.now()).returning(UserRating.track_id))  # fmt: skip
            updated.update(changed)
    # sources rarely say when something was rated: the date is the import's, and says so
    preference_changes.log_many(
        db, user_id, [preference_changes.Change("rated", "track", t, old=old.get(t), new=int(ratings[t]), date_known=False)
                      for t in [*created, *updated] if old.get(t) != int(ratings[t])], source="migration")  # fmt: skip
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


# What put a track into the queue: the list it was played from ("context"), the person ("play next", "add to queue":
# "user"), or what started it as plays name it ("mix:daily-1", "autoplay"). Players get it back with the queue, so a play
# can still say so after a hand-over.
def entry_source(value: str) -> str:
    """A source as the queue keeps it: ``context``, ``user``, or a kind of :data:`play_reports.SOURCE_KINDS`, with
    ``:`` and which one it was when there is one. Anything else is "context"."""
    kind, _, ref = value.partition(":")
    if kind not in plays.SOURCE_KINDS:
        return value if value == "user" else "context"
    ref = "".join(c for c in ref if c.isprintable()).strip()[:96]
    return f"{kind}:{ref}" if ref else kind


@dataclass(slots=True)
class QueueState:
    queue: PlaybackQueue
    tracks: list[Track]
    sources: list[str]  # one per track, see entry_source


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
    rows = db.execute(
        select(Track, PlaybackQueueEntry.source)
        .join(PlaybackQueueEntry, PlaybackQueueEntry.track_id == Track.id)
        .where(PlaybackQueueEntry.user_id == user.id, Track.available.is_(True))
        .options(selectinload(Track.artist_links))
        .order_by(PlaybackQueueEntry.position)
    ).all()
    tracks = [track for track, _ in rows]
    if tracks and queue.current_index >= len(tracks):
        queue.current_index = len(tracks) - 1
    return QueueState(queue, tracks, [source for _, source in rows])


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
    sources: Sequence[str] | None = None,
) -> QueueState:
    """Replace the queue. ``changed_by``: the Subsonic app saving it (``c``); None for Sonara's own players.
    ``sources``: one per track (:func:`entry_source`); unknown ones, or a list of another length, are "context"."""
    _validate_state(repeat_mode, context_type)
    if len(track_ids) > MAX_QUEUE:
        raise ValidationFailed({"track_ids": [f"the queue can hold at most {MAX_QUEUE} tracks"]})
    queue = _queue_row(db, user)
    if expected_version is not None and expected_version != queue.version:
        raise Conflict("The queue changed on another device.", details={"current_version": queue.version})
    available = set(
        db.scalars(select(Track.id).where(in_values(Track.id, track_ids), Track.available.is_(True)))
    )
    if sources is None or len(sources) != len(track_ids):
        sources = ["context"] * len(track_ids)
    kept = [(t, s) for t, s in zip(track_ids, sources, strict=True) if t in available]
    db.execute(delete(PlaybackQueueEntry).where(PlaybackQueueEntry.user_id == user.id))
    for position, (track_id, source) in enumerate(kept):
        db.add(PlaybackQueueEntry(user_id=user.id, track_id=track_id, position=position,
                                  source=entry_source(source)))  # fmt: skip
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
    """What became of a report. ``recorded`` false comes with a ``reason`` (``history_off``; ``shared``: the history
    is off, but the person's other services get the play, so the player goes on reporting; ``deleted``: the person
    deleted the history it belongs to); ``duplicate``: the play was over already and nothing changed."""

    recorded: bool
    counted: bool
    completed: bool
    skipped: bool
    duplicate: bool = False
    reason: str | None = None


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
    report: PlayReport | None = None,
    player: str | None = None,
    keep_date: bool = False,
) -> EventOutcome:
    """Record a listening event (the rules: ``services/play_reports.py``). ``network`` (``local``/``remote``, from the
    client's address) and ``client_cached`` (the client played its own cached copy, as it says) go into the playback
    events' payloads for Sonara Flow; they're left out when unknown. ``device_label``: what played it, kept on a new
    event (the Subsonic app's name; Sonara's own players get the name of ``report.device_id``). ``report``: what
    newer players measure beside this. ``player``: who streams, as ``enforce.session_key`` names it, to find what this
    very player was sent. ``keep_date``: a play from long ago keeps its date (Subsonic apps that were offline)."""
    from sonara.services import hooks
    from sonara.services.insights import config

    report = (report or plays.EMPTY).clean()
    now = utcnow()
    cfg = config.settings(db)
    extra = {**_extra(network, client_cached), **_device_of(db, user, report.device_id)}
    if not user.history_enabled:
        _heartbeat(db, user, track_id, final=final)
        shared = _share_unstored(db, user, client_event_id=client_event_id, track_id=track_id, started_at=started_at,
                                 played_ms=played_ms, final=final, report=report, now=now, extra=extra)  # fmt: skip
        return EventOutcome(False, False, False, False, reason="shared" if shared else "history_off")
    if not client_event_id or len(client_event_id) > 64:
        raise ValidationFailed({"client_event_id": ["must be 1-64 characters"]})
    if started_at.tzinfo is None:
        raise ValidationFailed({"started_at": ["must include a time zone"]})
    if played_ms < 0:
        raise BadRequest("played_ms cannot be negative.")
    skew_ms: int | None = None
    if not keep_date:
        started_at, skew_ms = plays.start_of(started_at, report, played_ms, now)
    late = plays.is_late(started_at, report, played_ms, skew_ms, now, keep_date=keep_date)
    if not late:
        _heartbeat(db, user, track_id, final=final)

    plays.lock_person(db, user.id)
    event = plays.own_event(db, user.id, client_event_id)
    track = db.get(Track, track_id)
    if track is None and event is not None and event.track_id is not None:
        track = db.get(Track, event.track_id)  # it was merged into another recording while it played
    if track is None:
        raise NotFound("Track not found.")
    created = event is None
    if event is None:
        if plays.deleted_since(db, user.id, started_at, track_id=track.id, device_id=report.device_id,
                               device_label=device_label, client=report.client):  # fmt: skip
            return EventOutcome(False, False, False, False, reason="deleted")
        event = _new_event(db, user, track, client_event_id=client_event_id, started_at=started_at,
                           context_type=context_type, context_id=context_id, device_label=device_label,
                           report=report)  # fmt: skip
    if event.track_id != track.id:
        raise Conflict("client_event_id was already used for a different track.")

    before = plays.tally(event)
    speed = plays.speed_for(report, played_ms)
    played_ms = plays.believable_ms(played_ms, started_at=event.started_at, now=now, duration_ms=event.duration_ms,
                                    report=report, speed=speed)  # fmt: skip
    if event.ended_at is not None and not plays.reopen(event, more=final or played_ms > event.played_ms):
        return EventOutcome(True, event.counted, event.completed, event.skipped, duplicate=True)
    plays.apply(
        event, report, played_ms=played_ms, speed=speed, skew_ms=skew_ms if created else None, now=now
    )
    change = plays.Tally()
    if created and report.continues:
        change += plays.continue_from(db, event, report.continues, cfg)
    if final or event.continued_by is not None:
        event.ended_at = plays.end_of(event, report, skew_ms, now)
        if not final:
            plays.mark_closed(event, "continued")
    event.reported_at = now
    if event.delivered is None:
        # Phase 36: what the stream request of this track actually sent this player (asset, codec, transcoded
        # quality, local or remote), for Rewind's listening quality; stays empty when nothing is known
        from sonara.services.quality import playback as quality_playback

        event.delivered = quality_playback.delivered_for(
            user.id, track.id, players=quality_playback.player_keys(event.device_id, player),
            only_theirs=bool(event.offline) or late)  # fmt: skip
    if created and not late:
        hooks.emit(db, "playback.started", _payload(event, extra), user_id=user.id)
        _scrobble(db, user, event, final=False)
        if track.primary_audio_file_id is not None:
            from sonara.services.storage import cache

            # Sonara Storage: recency for the local cache (cheap; never raises). cache_on_play waits until the play
            # counts, so skipping a track doesn't download it in full.
            cache.record_access(db, "audio", track.primary_audio_file_id, queue_download=False)

    plays.judge(db, event, cfg)
    if created and final and report.schema_version is not None:
        following = plays.find_successor(db, event)
        if following is not None:
            plays.link(db, event, following, cfg)
    if event.continued_by is not None:
        change += plays.carry_forward(db, event, cfg)
    change += plays.tally(event) - before
    newly_counted = change.plays > 0
    if newly_counted and track.primary_audio_file_id is not None:
        from sonara.services.storage import cache

        cache.cache_on_play(db, track.primary_audio_file_id)
    if final:
        _announce_finished(db, user, event, extra, interrupted=bool(report.interrupted), late=late)
    if final or event.continued_by is not None:
        _scrobble(db, user, plays.last_part(db, event), final=True)
    if change:
        play_count = add_statistics(db, user.id, track.id, change,
                                    last_played=event.started_at if newly_counted else None)  # fmt: skip
        if (newly_counted or change.listened_ms > 0) and hooks.wanted(db, "listening.milestone"):
            _milestones(db, user, track.id, play_count if newly_counted else None, change.listened_ms)
        _listening_changed(db, user)
        rollups_changed(db, user.id, [event.started_at])
    db.flush()
    return EventOutcome(True, event.counted, event.completed, event.skipped)


def _heartbeat(db: Session, user: User, track_id: uuid.UUID, *, final: bool) -> None:
    """Phase 34: a playback report keeps the device's stream lease alive (ends it with the play); cheap, never
    raises."""
    from sonara.services.storage import enforce

    enforce.heartbeat_playback(db, user, track_id, final=final)


def _new_event(db: Session, user: User, track: Track, *, client_event_id: str, started_at: datetime,
               context_type: str | None, context_id: uuid.UUID | None, device_label: str | None,
               report: PlayReport) -> ListeningEvent:  # fmt: skip
    device = db.get(Device, report.device_id) if report.device_id is not None else None
    if device is not None and device.user_id != user.id:
        device = None
    if device is not None and device_label is None:
        from sonara.services.insights import preferences

        # kept with the play, so it stays readable when the device is renamed or removed
        device_label = device.name if preferences.get(db, user).device_names else None
    event = db.scalars(
        insert(ListeningEvent)
        .values(
            user_id=user.id,
            track_id=track.id,
            client_event_id=client_event_id,
            started_at=started_at,
            played_ms=0,
            duration_ms=track.duration_ms,
            context_type=context_type,
            context_id=context_id,
            device_label=(device_label.strip()[:120] or None) if device_label else None,
            device_id=device.id if device is not None else None,
            client=report.client,
        )
        .on_conflict_do_nothing(index_elements=[ListeningEvent.user_id, ListeningEvent.client_event_id])
        .returning(ListeningEvent)
    ).first() or plays.own_event(db, user.id, client_event_id)
    assert event is not None
    return event


def _extra(network: str | None, client_cached: bool | None) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if network in ("local", "remote"):
        extra["network"] = network
    if client_cached is not None:
        extra["client_cached"] = bool(client_cached)
    return extra


def _device_of(db: Session, user: User, device_id: uuid.UUID | None) -> dict[str, Any]:
    """Which of the person's devices plays, and what it is (a television, a phone …), for workflows that ask for it."""
    device = db.get(Device, device_id) if device_id is not None else None
    if device is None or device.user_id != user.id:
        return {}
    return {"device_id": str(device.id), "device_type": device.device_type}


def _payload(event: ListeningEvent, extra: dict[str, Any]) -> dict[str, Any]:
    """What the playback events say about a play. One that went on on another device or after a reload is told as a
    whole: the start of its first part and the time of all its parts; ``continues`` names the part before."""
    detail = event.detail or {}
    before = detail.get("before") or {}
    payload: dict[str, Any] = {
        "track_id": str(event.track_id), "event_id": event.client_event_id,
        "started_at": before.get("started_at") or plays.instant(event.started_at),
        "duration_ms": event.duration_ms, "played_ms": plays.heard(event)[0],
    }  # fmt: skip
    if event.client:
        payload["client"] = event.client.partition(":")[0]
    if event.source_kind:
        payload["source"] = event.source_kind
    if before:
        payload["continues"] = detail.get("continues")
    return {**payload, **extra}


def _announce_finished(db: Session, user: User, event: ListeningEvent, extra: dict[str, Any], *, interrupted: bool,
                       late: bool, stored: bool = True) -> None:  # fmt: skip
    """Tell modules, webhooks and workflows that a play ended, once: the one place every finished play passes, also
    those kept nowhere (history off, shared with services). A play that went on elsewhere is told by its last part.
    One that was cut off (the page closed, another device took over, the player went silent) may still go on, so it's
    only told when it counts already, and never as a skip."""
    from sonara.services import hooks

    if event.continued_by is not None or (interrupted and not event.counted):
        return
    told = bool(((event.detail or {}).get("before") or {}).get("announced"))
    counted = event.counted and not told
    if interrupted and stored:
        event.detail = {**plays.detail_of(event), "announced": True}
    payload = _payload(event, extra)
    hooks.emit(db, "playback.completed", {**payload, "counted": counted, "completed": event.completed,
                                          "skipped": event.skipped}, user_id=user.id)  # fmt: skip
    if event.skipped:
        hooks.emit(db, "playback.skipped", payload, user_id=user.id)
    elif event.completed and not late and event.track_id and hooks.wanted(db, "playback.queue_finished"):
        finished = _queue_finished(db, user, event.track_id)
        if finished is not None:
            hooks.emit(db, "playback.queue_finished", finished, user_id=user.id)


def _scrobble(db: Session, user: User, event: ListeningEvent, *, final: bool, stored: bool = True) -> None:
    """Hand a play to the person's scrobbling accounts (Phase 43; they decide, ``scrobble.enqueue`` never raises).
    ``final``: it's over and counts; otherwise it just started. A play that went on elsewhere is one play with the start
    of its first part and the time of all of them: a first part too short for a service may still become one, and one
    that was sent isn't sent again (the queue knows its start)."""
    if event.track_id is None or event.continued_by is not None or event.client_event_id is None:
        return
    if final and (event.ended_at is None or not event.counted):
        return
    began = ((event.detail or {}).get("before") or {}).get("started_at")
    play = scrobble.Play(
        event.client_event_id, event.track_id, datetime.fromisoformat(began) if began else event.started_at,
        plays.heard(event)[0], final, counted=event.counted if stored else None, first=not final,
        subsonic=(event.client or "").startswith("subsonic"),
    )  # fmt: skip
    scrobble.enqueue(db, user, play)


def close_silent(
    db: Session, user: User, event: ListeningEvent, cfg: InsightsSettings, *, tell: bool
) -> None:
    """End a play whose player went silent, as its last report left it (``play_upkeep.close_open``, which holds the
    person's lock). ``tell``: announce it when it counts, like any play that was cut off."""
    before = plays.tally(event)
    event.ended_at = event.reported_at  # players report every few seconds while they play, and not otherwise
    plays.mark_closed(event, "sweep")
    plays.judge(db, event, cfg)
    if tell:
        _announce_finished(db, user, event, {}, interrupted=True, late=True)
    _scrobble(db, user, event, final=True)
    change = plays.tally(event) - before
    if change and event.track_id is not None:
        add_statistics(db, user.id, event.track_id, change,
                       last_played=event.started_at if change.plays > 0 else None)  # fmt: skip
        _listening_changed(db, user)
        rollups_changed(db, user.id, [event.started_at])
    db.flush()


def _share_unstored(db: Session, user: User, *, client_event_id: str, track_id: uuid.UUID, started_at: datetime,
                    played_ms: int, final: bool, report: PlayReport, now: datetime, extra: dict[str, Any]) -> bool:  # fmt: skip
    """Listening history is off: nothing is stored, but a person may let other services have their plays anyway
    (``share_plays_with_services``; returns whether they do). The play is judged from this report alone and never
    written down."""
    from sonara.services import hooks
    from sonara.services.insights import config, preferences

    if not preferences.get(db, user).share_plays_with_services:
        return False
    track = db.get(Track, track_id)
    if track is None or not client_event_id or started_at.tzinfo is None:
        return True
    try:
        started_at, skew_ms = plays.start_of(started_at, report, played_ms, now)
    except plays.TooOld:
        return True
    if not _first_time(f"{user.id}:{client_event_id[:64]}:{'finished' if final else 'started'}"):
        return True
    speed = plays.speed_for(report, played_ms)
    event = ListeningEvent(user_id=user.id, track_id=track.id, client_event_id=client_event_id[:64],
                           started_at=started_at, played_ms=0, duration_ms=track.duration_ms, client=report.client,
                           counted=False, completed=False, skipped=False)  # fmt: skip
    played_ms = plays.believable_ms(max(0, played_ms), started_at=started_at, now=now, duration_ms=track.duration_ms,
                                    report=report, speed=speed)  # fmt: skip
    plays.apply(event, report, played_ms=played_ms, speed=speed, skew_ms=None, now=now)
    if not final:
        hooks.emit(db, "playback.started", _payload(event, extra), user_id=user.id)
        _scrobble(db, user, event, final=False, stored=False)
        return True
    event.ended_at = plays.end_of(event, report, skew_ms, now)
    cfg = config.settings(db)
    covered = plays.heard(event)[1] + (report.crossfade_ms or 0)
    event.counted = event.played_ms >= plays.play_threshold_ms(event.duration_ms, cfg)
    event.completed = event.counted and plays.is_complete(covered, event.duration_ms, cfg)
    event.skipped = not event.counted
    late = plays.is_late(started_at, report, played_ms, skew_ms, now)
    _scrobble(db, user, event, final=True, stored=False)
    if event.counted:
        parts = [cid[:64] for cid in (event.client_event_id, report.continues) if cid]
        first = [_first_time(f"{user.id}:{part}:counted") for part in parts]
        if not all(first):
            return True  # it was told when the other part of it counted
    _announce_finished(db, user, event, extra, interrupted=bool(report.interrupted), late=late, stored=False)
    return True


def _first_time(key: str) -> bool:
    """Whether this is said for the first time (a report sent twice, with nothing stored to tell). Without Redis
    it counts as the first time."""
    import hashlib

    from sonara.core.redis import get_redis

    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    try:
        return bool(get_redis().set(f"sonara:plays:told:{digest}", "1", nx=True, ex=2 * 86400))
    except Exception:
        return True


def add_statistics(db: Session, user_id: uuid.UUID, track_id: uuid.UUID, change: plays.Tally, *,
                   last_played: datetime | None) -> int | None:  # fmt: skip
    """Add a change to the person's statistics of a track. Returns their native plays of it: imported history never
    earns a milestone (Phase 38)."""
    stats = UserTrackStatistics
    stmt = insert(stats).values(
        user_id=user_id,
        track_id=track_id,
        play_count=max(0, change.plays),
        complete_count=max(0, change.completed),
        partial_count=max(0, change.partial),
        skip_count=max(0, change.skips),
        total_listened_ms=max(0, change.listened_ms),
        last_played_at=last_played,
    )
    return db.execute(
        stmt.on_conflict_do_update(
            index_elements=[stats.user_id, stats.track_id],
            set_={
                "play_count": _greatest(stats.play_count + change.plays, 0),
                "complete_count": _greatest(stats.complete_count + change.completed, 0),
                "partial_count": _greatest(stats.partial_count + change.partial, 0),
                "skip_count": _greatest(stats.skip_count + change.skips, 0),
                "total_listened_ms": _greatest(stats.total_listened_ms + change.listened_ms, 0),
                "last_played_at": _greatest(stats.last_played_at, stmt.excluded.last_played_at),
            },
        ).returning(stats.play_count - stats.imported_play_count)
    ).scalar()


def rollups_changed(db: Session, user_id: uuid.UUID, instants: Sequence[datetime]) -> None:
    """Plays of months the rollups hold already changed (one told weeks later, a Subsonic app that was offline, a
    recount): those months are built again. Recent months are read from the events."""
    from sonara.services.timemachine import aggregates

    held = utcnow() - timedelta(days=aggregates.WATERMARK_DAYS - 2)
    old = [i for i in instants if i < held]
    if old:
        aggregates.invalidate_at(db, user_id, old)


def recount(db: Session, user_ids: Sequence[uuid.UUID] | None = None, *,
            on_batch: Callable[[Recount], bool | None] | None = None) -> Recount:  # fmt: skip
    """Judge native history again by today's thresholds and rules (``services/play_upkeep.py``)."""
    from sonara.services import play_upkeep

    return play_upkeep.recount(db, user_ids, on_batch=on_batch)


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
