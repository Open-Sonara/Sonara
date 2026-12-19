"""When someone listened privately (Phase 42, decisions §5.5). A private session (Settings > Privacy) has always kept the
public profile quiet, but the plays themselves are stored like any other, unmarked. From 1.14 on every session leaves
its window here, so a Blend can leave those plays out. Sessions from before left no record: nobody can tell their plays
apart (the Blend warning ``private_plays_unknown``).

* :func:`changed` — the only writer (``now_playing.update_profile``): a session starts, lasts longer or shorter, or ends.
* :func:`exclude` — SQL for a query over listening events: only plays that didn't start in a private session.
* :func:`covers` — whether one moment of a person is in a private session.
* :func:`plays` — what was played privately, per day, source and recording: what to subtract from counts that already
  hold it (Time Machine's rollups).

A play belongs to a session when it **started** in it. Windows go with the listening history (``privacy.delete_history``)
and are part of the person's export.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import ColumnElement, DateTime, and_, delete, exists, literal, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import ListeningEvent, PrivateSession
from sonara.services.timemachine import counting, history, keys, sealing

__all__ = [
    "PrivatePlays",
    "any_between",
    "changed",
    "covers",
    "exclude",
    "export",
    "history_deleted",
    "plays",
]


def changed(
    db: Session, user_id: uuid.UUID, until: datetime | None, *, now: datetime | None = None
) -> PrivateSession | None:
    """The person's private session now ends at ``until`` (None, or a time that has passed: it ends now). Keeps one
    window per session, however often its end moves. Returns the open window."""
    now = now or utcnow()
    current = db.scalar(
        select(PrivateSession)
        .where(
            PrivateSession.user_id == user_id, PrivateSession.started_at <= now, PrivateSession.ends_at > now
        )
        .order_by(PrivateSession.started_at)
        .limit(1)
        .with_for_update()
    )
    if until is None or until <= now:
        db.execute(
            update(PrivateSession)
            .where(PrivateSession.user_id == user_id, PrivateSession.ends_at > now)
            .values(ends_at=now)
        )
        return None
    if current is None:
        current = PrivateSession(user_id=user_id, started_at=now, ends_at=until)
        db.add(current)
    else:
        current.ends_at = until
    db.flush()
    return current


def exclude(
    started_at: Any = ListeningEvent.started_at, user_id: Any = ListeningEvent.user_id
) -> ColumnElement[bool]:
    """SQL: the play didn't start in one of its person's private sessions. For other tables or aliases pass their
    columns: ``.where(private_sessions.exclude(events.c.started_at, events.c.user_id))``."""
    return ~exists().where(
        and_(
            PrivateSession.user_id == user_id,
            PrivateSession.started_at <= started_at,
            PrivateSession.ends_at > started_at,
        )
    )


def covers(db: Session, user_id: uuid.UUID, at: datetime) -> bool:
    """Whether this moment of the person is in one of their private sessions."""
    return not db.scalar(select(exclude(literal(at, DateTime(timezone=True)), literal(user_id))))


def any_between(db: Session, user_id: uuid.UUID, first: date | None = None, last: date | None = None) -> bool:
    """Whether the person has private sessions touching these days at all (nothing to subtract otherwise)."""
    query = select(PrivateSession.id).where(PrivateSession.user_id == user_id)
    if first is not None:
        query = query.where(PrivateSession.ends_at > history.event_bounds(first, first)[0])
    if last is not None:
        query = query.where(PrivateSession.started_at < history.event_bounds(last, last)[1])
    return db.scalar(query.limit(1)) is not None


@dataclass
class PrivatePlays:
    """What was played privately of one recording on one day, counted like ``timemachine_months`` counts."""

    day: date  # in the time zone given
    source: str  # a source key: ``native``, a migration source's id, ``imported``
    key: str  # the recording key
    events: int = 0
    plays: int = 0  # counted plays
    listened_ms: int = 0
    skipped: int = 0
    completed: int = 0

    @property
    def month(self) -> date:
        return self.day.replace(day=1)


def plays(
    db: Session, user_id: uuid.UUID, tz: str, first: date | None = None, last: date | None = None
) -> list[PrivatePlays]:
    """The plays of the person's private sessions from ``first`` to ``last`` (local days in ``tz``, both included; None:
    no limit), one row per day, source and recording, the oldest day first. Subtract them from anything counted without
    :func:`exclude`. Of plays that are only left in sums (Phase 43), all of a day with a private session: which of them
    were private isn't known any more."""
    e = ListeningEvent
    query = select(
        e.started_at, e.time_precision, e.origin, e.migration_source_id, e.track_id, e.external_recording_id,
        e.title_snapshot, e.artist_snapshot, counting.is_play(e).label("counted"), counting.is_skip(e).label("skipped"),
        counting.is_completed(e).label("completed"), e.played_ms,
    ).where(e.user_id == user_id, ~exclude())  # fmt: skip
    if first is not None:
        query = query.where(e.started_at >= history.event_bounds(first, first)[0])
    if last is not None:
        query = query.where(e.started_at < history.event_bounds(last, last)[1])
    found: dict[tuple[date, str, str], PrivatePlays] = {}
    for row in db.execute(query.execution_options(yield_per=1000)):
        day = history.local_day(row.started_at, row.time_precision, tz)
        if (first is not None and day < first) or (last is not None and day > last):
            continue
        source = keys.source_key(row.origin, row.migration_source_id)
        key = keys.recording_key(
            row.track_id, row.external_recording_id, row.title_snapshot, row.artist_snapshot
        )
        entry = found.setdefault((day, source, key), PrivatePlays(day, source, key))
        entry.events += 1
        entry.plays += row.counted
        entry.skipped += row.skipped
        entry.completed += row.completed
        entry.listened_ms += row.played_ms or 0
    for day, source, key, events, counted, skipped, completed, ms in sealing.private_plays(
        db, user_id, tz, first, last
    ):
        entry = found.setdefault((day, source, key), PrivatePlays(day, source, key))
        entry.events += events
        entry.plays += counted
        entry.skipped += skipped
        entry.completed += completed
        entry.listened_ms += ms
    return sorted(found.values(), key=lambda p: (p.day, p.source, p.key))


def export(db: Session, user_id: uuid.UUID) -> list[dict[str, str | None]]:
    """The person's windows for their data export."""
    rows = db.scalars(
        select(PrivateSession).where(PrivateSession.user_id == user_id).order_by(PrivateSession.started_at)
    )
    return [{"started_at": utc_iso(r.started_at), "ends_at": utc_iso(r.ends_at)} for r in rows]


def history_deleted(
    db: Session,
    user_id: uuid.UUID,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    now: datetime | None = None,
) -> None:
    """The person's listening history was deleted (``since`` None: all of it; ``until``: up to then): the windows that
    only covered deleted plays go. A session that is still on goes on, or what is played next would not be private
    anymore."""
    now = now or utcnow()
    after = [] if since is None else [PrivateSession.started_at >= since]
    if until is not None and until < now:
        db.execute(delete(PrivateSession).where(PrivateSession.user_id == user_id, PrivateSession.ends_at <= until, *after))  # fmt: skip
        return
    db.execute(
        delete(PrivateSession).where(PrivateSession.user_id == user_id, PrivateSession.ends_at <= now, *after)
    )
    db.execute(
        update(PrivateSession)
        .where(PrivateSession.user_id == user_id, PrivateSession.started_at < now, *after)
        .values(started_at=now)
    )
