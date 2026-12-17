"""What a Blend's playlist was on a day (decisions §10.5, §57.21; builder BX): ``GET /blends/{id}/history/at``.

Only playlists that existed. The answer says what it rests on:

* ``snapshot``: the stored playlist of that day, as it stood at the end of the day, in its order and with its reasons;
* ``record``: old snapshots are pruned, but what was in the playlist and when is kept (``appearances``): the same
  tracks, without the order and the reasons;
* ``nearest``: neither is there for that day (nothing was made yet, or the record doesn't go that far): the closest
  stored playlist, with how many days it is away.

What a Blend sounded like before it had a playlist, or what its people listened to then, is a reconstruction
(``reconstruct``) and never mixed in here.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Blend, BlendAppearance, BlendEntry, BlendSnapshot, User
from sonara.services.blend import items, naming
from sonara.services.blend.period import day_of, zone

__all__ = ["at"]

BASIS = {
    "snapshot": "The playlist as it was at the end of that day.",
    "record": "These tracks were in the playlist that day. Its order and reasons aren't kept for that long.",
    "nearest": "There is no playlist from that day. This is the closest one.",
}


def at(db: Session, blend: Blend, viewer: User, day: date) -> dict[str, Any]:
    """The playlist on a day in the Blend's time zone, as ``viewer`` may see it (NotFound before the Blend was made,
    ValidationFailed for days to come)."""
    now = utcnow()
    if day > day_of(blend, now):
        raise ValidationFailed({"day": ["that hasn't happened yet"]})
    if day < day_of(blend, blend.created_at):
        raise NotFound("This Blend didn't exist yet. You can reconstruct what you listened to then.")
    begin = datetime.combine(day, time.min, tzinfo=zone(blend)).astimezone(UTC)
    end = min(datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone(blend)).astimezone(UTC), now)
    s = BlendSnapshot
    actual = select(s).where(s.blend_id == blend.id, s.current_from.is_not(None))
    snapshot = db.scalar(
        actual.where(s.current_from < end, or_(s.current_to.is_(None), s.current_to > begin))
        .order_by(s.current_from.desc())
        .limit(1)
    )
    if snapshot is not None:
        return _out(db, blend, viewer, day, "snapshot", _entries(db, snapshot, end), snapshot)
    kept = _record(db, blend, begin, end)
    if kept:
        return _out(db, blend, viewer, day, "record", kept)
    before = db.scalar(actual.where(s.current_from < end).order_by(s.current_from.desc()).limit(1))
    after = db.scalar(actual.where(s.current_from >= end).order_by(s.current_from).limit(1))
    near = min(
        ((_away(blend, found, day), found) for found in (before, after) if found is not None),
        key=lambda row: row[0], default=None,
    )  # fmt: skip
    if near is None:
        return _out(db, blend, viewer, day, None, [])
    days, snapshot = near
    moment = _last_moment(snapshot, now) if snapshot is before else snapshot.current_from or now
    return _out(
        db,
        blend,
        viewer,
        day,
        "nearest",
        _entries(db, snapshot, moment, first=snapshot is after),
        snapshot,
        days,
    )


def _away(blend: Blend, snapshot: BlendSnapshot, day: date) -> int:
    """How many days it is until or since the snapshot was the playlist."""
    assert snapshot.current_from is not None
    first = day_of(blend, snapshot.current_from)
    last = day_of(blend, snapshot.current_to) if snapshot.current_to is not None else day
    return (first - day).days if first > day else max(0, (day - last).days)


def _last_moment(snapshot: BlendSnapshot, now: datetime) -> datetime:
    return snapshot.current_to or now


def _entries(
    db: Session, snapshot: BlendSnapshot, moment: datetime, *, first: bool = False
) -> list[items.EntryRow]:
    """What was in it at ``moment`` (``first``: when it began)."""
    e = BlendEntry
    there = e.first_added_at <= moment if first else e.first_added_at < moment
    rows = db.scalars(
        select(e)
        .where(e.snapshot_id == snapshot.id, there, or_(e.removed_at.is_(None), e.removed_at >= moment))
        .order_by(e.position, e.id)
    )
    return [items.EntryRow.of(row) for row in rows]


def _record(db: Session, blend: Blend, begin: datetime, end: datetime) -> list[items.EntryRow]:
    """What was in the playlist at the end of the day (or, if it ended that day, what was in it last)."""
    a = BlendAppearance
    rows = list(
        db.scalars(
            select(a)
            .where(a.blend_id == blend.id, a.shown_from < end, a.shown_to > begin)
            .order_by(a.shown_from, a.title, a.recording_key)
        )
    )
    if not rows:
        return []
    last = min(max(row.shown_to for row in rows), end)
    return [items.EntryRow.of(row) for row in rows if row.shown_from < last <= row.shown_to]


def _out(
    db: Session, blend: Blend, viewer: User, day: date, basis: str | None, rows: list[items.EntryRow],
    snapshot: BlendSnapshot | None = None, days_away: int = 0,
) -> dict[str, Any]:  # fmt: skip
    resolved = items.resolve(db, viewer, blend, rows, people=naming.people(db, blend, viewer))
    return {
        "day": day.isoformat(),
        "basis": basis,
        "note": BASIS[basis] if basis is not None else "This Blend has no playlist yet.",
        "days_away": days_away,
        "snapshot": None if snapshot is None else {
            "id": str(snapshot.id), "number": snapshot.number, "kind": snapshot.kind, "title": snapshot.title,
            "current_from": utc_iso(snapshot.current_from), "current_to": utc_iso(snapshot.current_to),
        },
        "items": [item.out() for item in resolved.items],
        "hidden": resolved.hidden,
    }  # fmt: skip
