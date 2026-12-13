"""Reconstructed listening sessions (decisions §6.5), computed on demand from ``history.events``; no table.
**Built by BM (mixes).**

No source keeps session ids, so every session is *reconstructed* (``reconstructed: true`` with the reason). Plays
of one stream (the same source key and device label: plays from different sources or devices never share a
session) belong to one session while each starts at most ``gap`` minutes (preference ``session_gap_min``, default
30) after the end of the stream's previous play. A play's end is its ``ended_at``, else its start plus the known
played time; a play without a known duration ends where it starts and makes the session ``approximate`` (as do
plays known to the minute and plays from the Spotify Web API, which records when a track ended, TD10). Plays known
only to the day are never in sessions. A play counts as lasting at most :data:`LOOKBACK`, and a session shows at
most :data:`MAX_SESSION` from its start (``truncated`` beyond), so reading a bounded range always gives the same
sessions as reading one session.

A session's id is its first play's id; the gap is a query parameter, so the same id may start a session with one
gap and not with another (404). Replaying returns the ordered items (repeats kept, references for recordings that
can't play); playing them creates ordinary new plays through the player: nothing is backdated and the originals are
never touched.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso
from sonara.models import MigrationSource, User
from sonara.services.timemachine import history, identity, items, keys, preferences
from sonara.services.timemachine.history import EventRow, HistoryScope

__all__ = [
    "LOOKBACK",
    "MAX_GAP_MIN",
    "MAX_RANGE_DAYS",
    "MAX_SESSION",
    "MIN_GAP_MIN",
    "REASON",
    "get",
    "list_sessions",
    "summarize",
]

LOOKBACK = timedelta(
    hours=24
)  # the longest a play counts as lasting (and how far back a predecessor is looked for)
MAX_SESSION = timedelta(hours=48)  # a session shows its plays within this long of its start
MAX_RANGE_DAYS = 92  # GET /timemachine/sessions reads at most this many local days per request
MIN_GAP_MIN, MAX_GAP_MIN = 5, 240
REASON = "Reconstructed from plays close together: no source keeps session ids."
END_TIMES_ADAPTERS = ("spotify_api",)  # sources that store when a track ended as when it started (TD10)


def _gap(db: Session, sc: HistoryScope, gap_min: int | None) -> int:
    if gap_min is None:
        return preferences.get(db, sc.user_id).session_gap_min
    if not MIN_GAP_MIN <= gap_min <= MAX_GAP_MIN:
        raise ValidationFailed({"gap": [f"between {MIN_GAP_MIN} and {MAX_GAP_MIN} minutes"]})
    return gap_min


def _end(e: EventRow) -> datetime:
    """When a play ended (its start when the duration isn't known), never more than :data:`LOOKBACK` after it began."""
    if e.ended_at is not None and e.ended_at > e.started_at:
        end = e.ended_at
    elif e.duration_known and e.played_ms > 0:
        end = e.started_at + timedelta(milliseconds=e.played_ms)
    else:
        end = e.started_at
    return min(end, e.started_at + LOOKBACK)


def _stream(e: EventRow) -> tuple[str, str | None]:
    return e.source_key, (e.device_label or None)


@dataclass
class _Built:
    events: list[EventRow] = field(default_factory=list)
    open_until: datetime | None = None  # the last play's end + gap


def _sessionize(events: Iterable[EventRow], gap: timedelta) -> list[_Built]:
    """Split ordered events into sessions per stream (see the module docstring)."""
    done: list[_Built] = []
    current: dict[tuple[str, str | None], _Built] = {}
    for e in events:
        if e.time_precision == "day":
            continue
        stream = _stream(e)
        found = current.get(stream)
        if found is not None and found.open_until is not None and e.started_at <= found.open_until:
            found.events.append(e)
        else:
            if found is not None:
                done.append(found)
            found = current[stream] = _Built([e])
        found.open_until = _end(e) + gap
    done.extend(current.values())
    done.sort(key=lambda s: (s.events[0].started_at, s.events[0].id))
    return done


def _cut(built: _Built) -> tuple[list[EventRow], bool]:
    """The session's plays within :data:`MAX_SESSION` of its start, and whether it goes on beyond them. Exact when
    the events were read to :func:`_read_until` of the session's start: a play continuing it after that long
    starts within a lookback plus the gap of a shown play's start."""
    start = built.events[0].started_at
    shown = [e for e in built.events if e.started_at < start + MAX_SESSION]
    return shown, len(shown) < len(built.events)


def _read_until(start: datetime, gap: int) -> datetime:
    return start + MAX_SESSION + LOOKBACK + timedelta(minutes=gap)


def _local_start(day: date, tz: str) -> datetime:
    return datetime.combine(day, time.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def _source_names(db: Session, source_keys: Iterable[str]) -> dict[str, tuple[str, str | None]]:
    """``{source key: (name, adapter)}``."""
    wanted = set(source_keys)
    ids = []
    for k in wanted:
        if k in (keys.NATIVE, keys.IMPORTED):
            continue
        try:
            ids.append(uuid.UUID(k))
        except ValueError:
            continue
    found = {str(i): (n, a) for i, n, a in db.execute(select(MigrationSource.id, MigrationSource.name,
                                                             MigrationSource.adapter)
                                                      .where(MigrationSource.id.in_(ids)))} if ids else {}  # fmt: skip
    out: dict[str, tuple[str, str | None]] = {}
    for k in wanted:
        if k == keys.NATIVE:
            out[k] = ("Played in Sonara", None)
        elif k in found:
            out[k] = found[k]
        else:
            out[k] = ("Imported (source removed)", None)
    return out


def summarize(events: Sequence[EventRow], *, gap_min: int, truncated: bool,
              names: dict[str, tuple[str, str | None]]) -> dict[str, Any]:  # fmt: skip
    """A session's summary from its plays (oldest first)."""
    first = events[0]
    reasons = []
    if any(not e.duration_known for e in events):
        reasons.append("unknown_durations")
    if any(e.time_precision == "minute" for e in events):
        reasons.append("minute_precision")
    sources = sorted({e.source_key for e in events})
    if any(names.get(s, ("", None))[1] in END_TIMES_ADAPTERS for s in sources):
        reasons.append("end_times")
    devices = sorted({e.device_label for e in events if e.device_label})
    return {
        "id": str(first.id), "day": first.local_day.isoformat(),
        "start": utc_iso(first.started_at),
        "end": utc_iso(max(_end(e) for e in events)), "approximate": bool(reasons),
        "approximate_reasons": reasons, "events": len(events), "plays": sum(1 for e in events if e.counted),
        "listened_ms": sum(e.played_ms for e in events if e.duration_known),
        "unknown_durations": sum(1 for e in events if not e.duration_known),
        "recordings": len({e.key for e in events}),
        "sources": [{"key": s, "name": names.get(s, ("", None))[0]} for s in sources],
        "device_label": devices[0] if devices else None, "gap_min": gap_min, "truncated": truncated,
        "reconstructed": True, "reason": REASON,
    }  # fmt: skip


def list_sessions(
    db: Session, sc: HistoryScope, first: date, last: date, *, gap_min: int | None = None
) -> list[dict[str, Any]]:
    """Sessions whose first event's local day lies in ``first``…``last``, split on gaps longer than ``gap_min``
    (default the ``session_gap_min`` preference) and on a change of source or device. Each:
    ``{id (the first event's id), day, start, end, approximate, plays, listened_ms, unknown_durations, sources,
    reconstructed: true}`` (plus ``events``, ``recordings``, ``device_label``, ``approximate_reasons``,
    ``truncated``, ``gap_min``, ``reason``), oldest first. Day-precision events are never in sessions."""
    if last < first:
        return []
    gap = _gap(db, sc, gap_min)
    lo = _local_start(first, sc.tz) - LOOKBACK - timedelta(minutes=gap)
    mid = _local_start(last + timedelta(days=1), sc.tz)
    read = list(history.events(db, sc, lo, mid))
    built = _sessionize(read, timedelta(minutes=gap))
    keep = [b for b in built if first <= b.events[0].local_day <= last]
    if any(b.open_until is not None and b.open_until >= mid for b in keep):
        # a session of the range may go on after it: read on (as far as reading that one session would)
        read.extend(history.events(db, sc, mid, _read_until(mid, gap)))
        built = _sessionize(read, timedelta(minutes=gap))
        keep = [b for b in built if first <= b.events[0].local_day <= last]
    names = _source_names(db, {e.source_key for b in keep for e in b.events})
    out = []
    for b in keep:
        shown, truncated = _cut(b)
        out.append(summarize(shown, gap_min=gap, truncated=truncated, names=names))
    return out


def _event(db: Session, sc: HistoryScope, session_id: uuid.UUID) -> EventRow:
    """The person's event ``session_id`` as the history reads see it (sources and exclusions applied)."""
    at = db.scalar(text("SELECT started_at FROM listening_events WHERE id = :id AND user_id = :user_id"),
                   {"id": session_id, "user_id": sc.user_id})  # fmt: skip
    if at is None:
        raise NotFound("Session not found.")
    found = next(
        (e for e in history.events(db, sc, at, at + timedelta(microseconds=1)) if e.id == session_id), None
    )
    if found is None or found.time_precision == "day":
        raise NotFound("Session not found.")
    return found


def get(
    db: Session, sc: HistoryScope, session_id: uuid.UUID, *, gap_min: int | None = None
) -> dict[str, Any]:
    """One session (``session_id`` = its first event's id) with its ordered items (repeats kept, references for
    unavailable recordings) and ``reconstructed: true`` with the reason. NotFound when the event isn't the person's
    or doesn't start a session with this gap."""
    gap = _gap(db, sc, gap_min)
    start = _event(db, sc, session_id)
    lo = start.started_at - LOOKBACK - timedelta(minutes=gap)
    hi = _read_until(start.started_at, gap)
    built = next((b for b in _sessionize(history.events(db, sc, lo, hi), timedelta(minutes=gap))
                  if b.events[0].id == session_id), None)  # fmt: skip
    if built is None:
        raise NotFound("Session not found.")
    shown, truncated = _cut(built)
    names = _source_names(db, {e.source_key for e in shown})
    out = summarize(shown, gap_min=gap, truncated=truncated, names=names)
    user = db.get(User, sc.user_id)
    assert user is not None
    resolved = replay_items(db, user, shown)
    out["items"] = [i.out() for i in resolved.items]
    out["hidden"] = resolved.hidden
    out["skipped"] = resolved.skipped
    out["warnings"] = resolved.warnings
    return out


def replay_items(db: Session, user: User, events: Sequence[EventRow]) -> items.Resolved:
    """Ordered items for plays (one per play, repeats kept): what plays now for each (``identity.resolve`` with the
    person's substitution preference), the file that was played where it's known, and references for recordings
    that can't play (or skipped, per the ``substitution.unavailable`` preference)."""
    prefs = preferences.get(db, user).substitution
    subs = identity.resolve(db, user, [e.key for e in events], mode=prefs.mode)
    files = identity.played_files(db, user, [e.id for e in events if e.track_id is not None])
    rows = []
    for e in events:
        evidence: dict[str, Any] = {"kinds": ["played"], "played_ms": e.played_ms if e.duration_known else None,
                                    "counted": e.counted, "skipped": e.skipped, "completed": e.completed,
                                    "time_precision": e.time_precision, "event_id": str(e.id)}  # fmt: skip
        played = files.get(e.id)
        if played is not None:
            evidence["file"] = played.out()
        rows.append(items.Row(e.key, evidence=evidence, title=e.title_snapshot, artist=e.artist_snapshot,
                              album=e.album_snapshot, substitution=subs.get(e.key),
                              played_at=e.started_at.astimezone(UTC)))  # fmt: skip
    return items.resolve(db, user, rows, unavailable=prefs.unavailable)
