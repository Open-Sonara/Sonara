"""Plays that came from a Blend (decisions §10.1; builder BX).

A play counts when it was started from the Blend (playback context ``blend``) or from the playlist the Blend keeps for
that person, and its recording was in the Blend's playlist then (``appearances``): the context belongs to the whole queue, so
something added with "Play next" carries it too and doesn't count. Plays from Subsonic apps have no context and can't be
counted; the API says so.

Only people who allow ``history`` and ``statistics`` now are read, from the day they joined (or their own ``history_from``)
on, the last 12 months without ``historical``, and without their private sessions unless they allow those. Nothing is
stored here: a switch that's turned off takes everything out of the next answer.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendMember
from sonara.services.blend import config, taste
from sonara.services.blend.appearances import Shown, Span, merged, shown
from sonara.services.blend.taste.document import YEAR_DAYS

__all__ = [
    "BlendPlay",
    "Month",
    "MonthPlay",
    "Reader",
    "by_month",
    "for_blend",
    "months",
    "of_member",
    "readers",
    "since",
]

FOREVER = datetime(9999, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class BlendPlay:
    """Plays of one library track (``key``: ``t:<id>``) by one participant in a period."""

    member_id: uuid.UUID
    key: str
    plays: int
    listened_ms: int
    first_at: datetime
    last_at: datetime


@dataclass(frozen=True)
class Month:
    """Everyone's plays of one month (``2027-01``, in the Blend's time zone)."""

    key: str
    plays: int
    listened_ms: int


@dataclass(frozen=True)
class MonthPlay:
    """Plays of one library track by one participant in one month."""

    month: str
    member_id: uuid.UUID
    key: str
    plays: int


@dataclass(frozen=True)
class Reader:
    """Someone whose plays may be read: from when on, and whether private ones count."""

    member: BlendMember
    user_id: uuid.UUID
    since: datetime
    private: bool


def since(db: Session, member: BlendMember, *, joined: bool = True, now: datetime | None = None) -> datetime:
    """From when on a person's plays may be used: when they joined (``joined=False``: from ever), the day they chose, the
    last 12 months without ``historical``."""
    from sonara.services.timemachine import preferences

    sharing = config.Sharing.read(member.sharing)
    start = member.joined_at if joined else datetime(1970, 1, 1, tzinfo=UTC)
    if member.history_from is not None and member.user_id is not None:
        zone = ZoneInfo(preferences.zone_name(db, member.user_id))
        start = max(start, datetime.combine(member.history_from, time.min, tzinfo=zone).astimezone(UTC))
    if not sharing.on("historical"):
        start = max(start, (now or utcnow()) - timedelta(days=YEAR_DAYS))
    return start


def readers(db: Session, blend: Blend, *switches: str) -> list[Reader]:
    """Whose plays of this Blend may be read now (``switches``: they must allow these as well)."""
    out = []
    for member in taste.allowing(db, blend, "history", "statistics", *switches):
        if member.user_id is None:
            continue  # guests don't play anything here
        private = config.Sharing.read(member.sharing).on("private_sessions")
        out.append(Reader(member, member.user_id, since(db, member), private))
    return out


# One row per person, recording (and month): plays whose recording was in the playlist at that moment. Both contexts have
# an index of their own, so this reads only the Blend's plays, never someone's whole history.
_PLAYS = """
WITH p AS (
  SELECT * FROM unnest(CAST(:members AS uuid[]), CAST(:users AS uuid[]), CAST(:since AS timestamptz[]),
                       CAST(:private AS boolean[]), CAST(:playlists AS uuid[]))
    AS p(member_id, user_id, since, private, playlist_id)
), s AS (
  SELECT * FROM unnest(CAST(:tracks AS uuid[]), CAST(:froms AS timestamptz[]), CAST(:tos AS timestamptz[]))
    AS s(track_id, shown_from, shown_to)
), e AS (
  SELECT p.member_id, p.private, le.user_id, le.track_id, le.started_at, le.counted, le.played_ms
    FROM p JOIN listening_events le
      ON le.context_type = 'blend' AND le.context_id = :blend AND le.user_id = p.user_id
   WHERE le.started_at >= p.since AND le.started_at < :until
  UNION ALL
  SELECT p.member_id, p.private, le.user_id, le.track_id, le.started_at, le.counted, le.played_ms
    FROM p JOIN listening_events le
      ON le.context_type = 'playlist' AND le.context_id = p.playlist_id AND le.user_id = p.user_id
   WHERE le.started_at >= p.since AND le.started_at < :until
)
SELECT {columns}, count(*) FILTER (WHERE e.counted) AS plays, COALESCE(sum(e.played_ms), 0) AS listened_ms,
       COALESCE(min(e.started_at) FILTER (WHERE e.counted), min(e.started_at)) AS first_at,
       COALESCE(max(e.started_at) FILTER (WHERE e.counted), max(e.started_at)) AS last_at
  FROM e JOIN s ON s.track_id = e.track_id AND e.started_at >= s.shown_from AND e.started_at < s.shown_to
 WHERE e.private OR NOT EXISTS (
   SELECT 1 FROM private_sessions ps
    WHERE ps.user_id = e.user_id AND ps.started_at <= e.started_at AND ps.ends_at > e.started_at)
 GROUP BY {group}
 ORDER BY {group}
"""


def _spans(found: dict[str, Shown]) -> dict[uuid.UUID, list[Span]]:
    """When a play of each library track counts. Two entries that lead to the same track (an outside recording that
    arrived, and the track itself) are one."""
    by_track: dict[uuid.UUID, list[Span]] = defaultdict(list)
    for item in found.values():
        if item.track_id is not None:
            by_track[item.track_id] += item.counting()
    return {track_id: merged(spans) for track_id, spans in by_track.items()}


def _params(
    db: Session, blend: Blend, people: Sequence[Reader], start: datetime, end: datetime
) -> dict[str, Any] | None:
    spans = [
        (track_id, a, b) for track_id, found in _spans(shown(db, blend, start, end)).items() for a, b in found
    ]
    if not people or not spans or end <= start:
        return None
    return {
        "blend": blend.id,
        "until": end,
        "members": [r.member.id for r in people],
        "users": [r.user_id for r in people],
        "since": [max(start, r.since) for r in people],
        "private": [r.private for r in people],
        "playlists": [r.member.playlist_id for r in people],
        "tracks": [s[0] for s in spans],
        "froms": [s[1] for s in spans],
        "tos": [s[2] or FOREVER for s in spans],
    }


def for_blend(db: Session, blend: Blend, start: datetime, end: datetime) -> list[BlendPlay]:
    """The plays in ``[start, end)`` that started from the Blend or a kept playlist, of people who allow ``history`` and
    ``statistics`` now (``taste.allowing``), only of recordings that were in the playlist then, without private
    sessions unless the person allows them. ``plays`` are counted plays; a row may have none and still some listening time
    (a track that was skipped early)."""
    return _read(db, blend, readers(db, blend), start, end)


def of_member(db: Session, blend: Blend, member_id: uuid.UUID, start: datetime, end: datetime) -> list[BlendPlay]:  # fmt: skip
    """:func:`for_blend` for one participant (nothing when they don't allow it)."""
    return _read(db, blend, [r for r in readers(db, blend) if r.member.id == member_id], start, end)


def _read(
    db: Session, blend: Blend, people: Sequence[Reader], start: datetime, end: datetime
) -> list[BlendPlay]:
    params = _params(db, blend, people, start, end) if people else None
    if params is None:
        return []
    columns = "e.member_id, e.track_id"
    rows = db.execute(text(_PLAYS.format(columns=columns, group=columns)), params)
    return [BlendPlay(r[0], f"t:{r[1]}", int(r[2]), int(r[3]), r[4], r[5]) for r in rows]


def months(db: Session, blend: Blend, start: datetime, end: datetime) -> list[Month]:
    """:func:`for_blend` summed per month of the Blend's time zone, the earliest first (months without plays aren't in
    it)."""
    params = _params(db, blend, readers(db, blend), start, end)
    if params is None:
        return []
    column = "to_char(e.started_at AT TIME ZONE :zone, 'YYYY-MM')"
    rows = db.execute(text(_PLAYS.format(columns=column, group="1")), {**params, "zone": blend.timezone})
    return [Month(r[0], int(r[1]), int(r[2])) for r in rows]


def by_month(db: Session, blend: Blend, start: datetime, end: datetime, *switches: str) -> list[MonthPlay]:
    """:func:`for_blend` per month of the Blend's time zone, of the people who also allow ``switches``: only rows with a
    counted play, the earliest first."""
    params = _params(db, blend, readers(db, blend, *switches), start, end)
    if params is None:
        return []
    columns = "to_char(e.started_at AT TIME ZONE :zone, 'YYYY-MM'), e.member_id, e.track_id"
    rows = db.execute(text(_PLAYS.format(columns=columns, group="1, 2, 3")), {**params, "zone": blend.timezone})  # fmt: skip
    return [MonthPlay(r[0], r[1], f"t:{r[2]}", int(r[3])) for r in rows if r[3]]
