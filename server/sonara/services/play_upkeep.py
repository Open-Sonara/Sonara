"""Listening events after the fact (Phase 43): closing plays whose player went silent, and counting native history
again by today's rules. How plays are measured: ``services/play_reports.py``."""

from __future__ import annotations

import itertools
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import ListeningEvent, User
from sonara.services import play_reports as plays
from sonara.services.insights import config
from sonara.services.settings import InsightsSettings

logger = logging.getLogger("sonara.plays")

SILENT_AFTER = timedelta(hours=6)  # a player reports every few seconds while it plays
LOOK_BACK = timedelta(days=32)
TELL_WITHIN = timedelta(hours=24)  # plays found open long after (a restored backup) aren't announced any more
RECOUNT_TRACKS = 200  # recordings judged per transaction

# People's recent open plays through the (user_id, started_at) index, oldest first. Events from before 1.15 have no
# ``reported_at`` and stay as they are: nobody knows when they ended.
_SILENT = text("""
SELECT o.user_id, o.client_event_id
FROM users u CROSS JOIN LATERAL (
    SELECT e.user_id, e.client_event_id, e.started_at FROM listening_events e
    WHERE e.user_id = u.id AND e.started_at > :since AND e.ended_at IS NULL AND e.origin IS NULL
      AND e.reported_at < :silent
    ORDER BY e.started_at LIMIT :limit
) o
ORDER BY o.user_id, o.started_at LIMIT :limit
""")


def close_open(db: Session, *, now: datetime | None = None, limit: int = 500) -> int:
    """End plays nobody reported on for hours (the app was killed, the network went away): as far as the last report
    says, they're plays, completed plays or skips. The player may still go on later (``play_reports.reopen``).
    Commits after every person; returns how many plays were closed."""
    from sonara.services import playback

    now = now or utcnow()
    found = db.execute(
        _SILENT, {"since": now - LOOK_BACK, "silent": now - SILENT_AFTER, "limit": limit}
    ).all()
    closed = 0
    for user_id, rows in itertools.groupby(found, key=lambda row: row[0]):
        user = db.get(User, user_id)
        if user is None:
            continue
        plays.lock_person(db, user_id)
        cfg = config.settings(db)
        for _, client_event_id in rows:
            event = plays.own_event(db, user_id, client_event_id)
            if event is None or event.ended_at is not None or event.reported_at is None:
                continue
            playback.close_silent(db, user, event, cfg, tell=now - event.reported_at <= TELL_WITHIN)
            closed += 1
        db.commit()
    return closed


@dataclass(slots=True)
class Recount:
    """How far a recount is (:func:`recount`)."""

    people: int = 0  # people finished
    people_total: int = 0
    events: int = 0  # plays looked at
    changed: int = 0  # plays whose outcome changed
    stopped: bool = False


def recount(
    db: Session,
    user_ids: Sequence[uuid.UUID] | None = None,
    *,
    on_batch: Callable[[Recount], bool | None] | None = None,
) -> Recount:
    """Judge native history again by today's thresholds and rules: what counts as a play, a completed play and a skip.
    Imported history keeps what its source said. Listening time doesn't change. ``user_ids``: these people (None:
    everyone). Works and commits in batches of recordings; ``on_batch`` is told how far it is after each and may
    return False to stop (what's done stays done; running it again is safe)."""
    progress = Recount()
    ids = list(user_ids) if user_ids is not None else list(db.scalars(select(User.id).order_by(User.id)))
    progress.people_total = len(ids)
    for user_id in ids:
        after: uuid.UUID | None = None
        while True:
            plays.lock_person(db, user_id)
            stmt = (
                select(ListeningEvent.track_id)
                .where(ListeningEvent.user_id == user_id, ListeningEvent.origin.is_(None),
                       ListeningEvent.track_id.isnot(None))
                .distinct().order_by(ListeningEvent.track_id).limit(RECOUNT_TRACKS)
            )  # fmt: skip
            if after is not None:
                stmt = stmt.where(ListeningEvent.track_id > after)
            tracks = [t for t in db.scalars(stmt) if t is not None]
            if not tracks:
                break
            after = tracks[-1]
            _recount_tracks(db, user_id, tracks, progress)
            db.commit()
            if on_batch is not None and on_batch(progress) is False:
                progress.stopped = True
                return progress
        db.commit()
        progress.people += 1
    return progress


_COLUMNS = (ListeningEvent.id, ListeningEvent.track_id, ListeningEvent.origin, ListeningEvent.started_at,
            ListeningEvent.ended_at, ListeningEvent.played_ms, ListeningEvent.covered_ms, ListeningEvent.duration_ms,
            ListeningEvent.start_position_ms, ListeningEvent.speed, ListeningEvent.counted, ListeningEvent.completed,
            ListeningEvent.skipped, ListeningEvent.continued_by, ListeningEvent.time_precision,
            ListeningEvent.detail)  # fmt: skip


def _recount_tracks(db: Session, user_id: uuid.UUID, tracks: list[uuid.UUID], progress: Recount) -> None:
    from sonara.services import playback, privacy
    from sonara.services.discovery.smart import mark_dirty

    cfg = config.settings(db)
    changed: list[dict[str, object]] = []
    instants: list[datetime] = []
    touched: set[uuid.UUID] = set()
    rows = db.execute(
        select(*_COLUMNS)
        .where(ListeningEvent.user_id == user_id, in_values(ListeningEvent.track_id, tracks))
        .order_by(ListeningEvent.track_id, ListeningEvent.started_at, ListeningEvent.id)
    )
    for track_id, events in itertools.groupby(rows, key=lambda e: e.track_id):
        lengths: list[tuple[datetime, datetime]] = []  # the plays that count so far: from, to
        for event in events:
            outcome = (event.counted, event.completed, event.skipped)
            if event.origin is None:
                progress.events += 1
                outcome = _judge_again(event, cfg, lengths)
                if outcome != (event.counted, event.completed, event.skipped):
                    changed.append({"id": event.id, "counted": outcome[0], "completed": outcome[1],
                                    "skipped": outcome[2]})  # fmt: skip
                    instants.append(event.started_at)
                    if track_id is not None:
                        touched.add(track_id)
            if outcome[0] and event.time_precision != "day":
                length = event.duration_ms or cfg.play_min_seconds * 1000
                lengths.append((event.started_at, plays.until(event.started_at, event.ended_at, outcome[1], length,
                                                              event.speed)))  # fmt: skip
    if not changed:
        return
    progress.changed += len(changed)
    for start in range(0, len(changed), 1000):
        db.execute(update(ListeningEvent), changed[start : start + 1000])
    privacy.rebuild_track_statistics(db, user_id, sorted(touched))
    playback.rollups_changed(db, user_id, instants)
    mark_dirty(db, owner_id=user_id)


def _judge_again(event: Any, cfg: InsightsSettings,
                 counted: list[tuple[datetime, datetime]]) -> tuple[bool, bool, bool]:  # fmt: skip
    """(counted, completed, skipped) of a play, ``counted`` holding the times of those before it."""
    if event.continued_by is not None:
        return False, False, False
    played, covered = plays.heard(event)
    covered += int((event.detail or {}).get("crossfade_ms") or 0)
    enough = played >= plays.play_threshold_ms(event.duration_ms, cfg)
    ended = event.ended_at is not None
    complete = ended and plays.is_complete(covered, event.duration_ms, cfg)
    counts = enough
    if enough and counted:
        length = event.duration_ms or cfg.play_min_seconds * 1000
        slack = plays.slack_of(length)
        counts = all(event.started_at + slack >= end for _, end in counted[-20:])
    return counts, counts and complete, ended and not enough
