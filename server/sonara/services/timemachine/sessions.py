"""Reconstructed listening sessions: what they are (:func:`_sessionize`), Time Machine's pages about them
(:func:`list_sessions`, :func:`get`), and a period's sessions for everything that counts them (:func:`rows`), stored in
``listening_sessions`` where months are aggregated and put together when they're read otherwise.

Sessions whose plays are no longer kept one by one (``sealing.py``) stay as they were stored, whatever the gap is later. A
play that goes on with one of them, after the month's end, begins no other (:func:`_open`).

No source keeps session ids, so every session is *reconstructed* (``reconstructed: true`` with the reason). Plays
of one stream (the same source key and client: plays from different sources or devices never share a
session; plays that don't say where they were played are one stream of their source) belong to one session while each starts at most ``gap`` minutes (preference ``session_gap_min``, default
30) after the end of the stream's previous play. A play's end is its ``ended_at``, else its start plus the known
played time; a play without a known duration ends where it starts and makes the session ``approximate`` (as do
plays known to the minute and plays from the Spotify Web API, which records when a track ended, TD10). Plays known
only to the day are never in sessions. A play counts as lasting at most :data:`LOOKBACK`, and a session shows at
most :data:`MAX_SESSION` from its start (``truncated`` beyond), so reading a bounded range always gives the same
sessions as reading one session.

A session's id is its first play's id; the gap is a query parameter, so the same id may start a session with one
gap and not with another (404). :func:`built` is the same rule in SQL, for a month at a time: the tests hold the two
together. Replaying returns the ordered items (repeats kept, references for recordings that
can't play); playing them creates ordinary new plays through the player: nothing is backdated and the originals are
never touched.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import Interval, bindparam, select, text
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso
from sonara.models import MigrationSource, User
from sonara.services.timemachine import counting, history, identity, items, keys, preferences
from sonara.services.timemachine.history import EventRow, HistoryScope

__all__ = [
    "AFTER",
    "BEFORE",
    "LOOKBACK",
    "MAX_GAP_MIN",
    "MAX_RANGE_DAYS",
    "MAX_SESSION",
    "MIN_GAP_MIN",
    "REASON",
    "PeriodSessions",
    "SessionRow",
    "SessionTotals",
    "built",
    "events_of",
    "get",
    "list_sessions",
    "row_of",
    "rows",
    "store",
    "summarize",
    "totals",
    "tracks_of",
]

LOOKBACK = timedelta(
    hours=24
)  # the longest a play counts as lasting (and how far back a predecessor is looked for)
MAX_SESSION = timedelta(hours=48)  # a session shows its plays within this long of its start
MAX_RANGE_DAYS = 92  # GET /timemachine/sessions reads at most this many local days per request
MIN_GAP_MIN, MAX_GAP_MIN = 5, 240
# A play belongs to a session that began at most this many local days earlier (MAX_SESSION, LOOKBACK and the longest gap),
# and decides where sessions of at most so many days later begin: a month's plays reach sessions of these days around it.
BEFORE, AFTER = timedelta(days=4), timedelta(days=2)
MAX_LIVE_DAYS = 400  # the most local days :func:`rows` puts together from raw plays in one read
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


def _stream(e: EventRow) -> tuple[str, str]:
    return e.source_key, e.client_key


@dataclass
class _Built:
    events: list[EventRow] = field(default_factory=list)
    open_until: datetime | None = None  # the last play's end + gap


def _sessionize(events: Iterable[EventRow], gap: timedelta) -> list[_Built]:
    """Split ordered events into sessions per stream (see the module docstring)."""
    done: list[_Built] = []
    current: dict[tuple[str, str], _Built] = {}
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


# --- a period's sessions --------------------------------------------------------------------------------------------


@dataclass
class SessionRow:
    """One session of :func:`rows`. ``ended_at`` is when its last play ended (its start when that isn't known), so
    ``length_ms`` is the time from the first note to the last, pauses within the gap included; ``listened_ms`` is the
    music. ``tracks`` counts different recordings, played or only started."""

    id: uuid.UUID  # its first event
    day: date
    started_at: datetime
    ended_at: datetime
    source_key: str
    client_key: str
    gap_min: int
    events: int = 0
    plays: int = 0
    listened_ms: int = 0
    unknown_duration: int = 0
    completed: int = 0
    skipped: int = 0
    minute_precision: int = 0
    known_outcome: int = 0
    known_plays: int = 0
    tracks: int = 0
    truncated: bool = False
    summarized: bool = False  # its plays aren't kept one by one any more: what it was made of isn't known

    @property
    def length_ms(self) -> int:
        return int((self.ended_at - self.started_at).total_seconds() * 1000)

    @property
    def approximate(self) -> bool:
        """Some play's length isn't known, or its start only to the minute."""
        return self.unknown_duration > 0 or self.minute_precision > 0


@dataclass
class PeriodSessions:
    """The sessions of a period, oldest first. ``missing``: local days whose sessions aren't counted yet (they're being
    split again with another gap, or the first count is still running, and there are too many plays to do it now):
    say so instead of showing the rest as everything, and don't keep the answer."""

    rows: list[SessionRow]
    gap_min: int
    missing: list[tuple[date, date]] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def average_ms(self) -> int | None:
        return round(sum(r.length_ms for r in self.rows) / len(self.rows)) if self.rows else None

    @property
    def longest(self) -> SessionRow | None:
        """The longest one (the first of equally long ones)."""
        return max(self.rows, key=lambda r: r.length_ms, default=None)


Leading = Literal["length_ms", "plays", "listened_ms"]
_SESSION_COUNTS = ("events", "plays", "listened_ms", "unknown_duration", "completed", "skipped", "minute_precision",
                   "known_outcome", "known_plays")  # fmt: skip
_STORED = ("day", "started_at", "ended_at", "source_key", "client_key", "gap_min", *_SESSION_COUNTS, "tracks",
           "truncated")  # fmt: skip


def built(
    db: Session,
    user_id: uuid.UUID,
    tz: str,
    gap: int,
    first: date,
    last: date,
    *,
    filters: str = "",
    params: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The sessions that began on the local days ``first``…``last``, as rows of ``listening_sessions``: the rule of
    :func:`_sessionize` and :func:`_cut` in SQL. ``filters``: conditions on the events ``le`` that count."""
    found = _found(db, user_id, tz, gap, first, last, "SELECT * FROM found", filters, params)
    return [_with_names(dict(r._mapping)) for r in found]


def store(
    db: Session, user_id: uuid.UUID, tz: str, gap: int, first: date, last: date
) -> list[dict[str, Any]]:
    """Insert the sessions :func:`built` gives into ``listening_sessions``, without reading them here: only those with
    plays known by their names (whose keys are made in Python) are returned instead, for the caller to insert."""
    columns = ", ".join(("user_id", "first_event_id", *_STORED))
    then = f""", kept AS (
  INSERT INTO listening_sessions ({columns}) SELECT {columns} FROM found WHERE names IS NULL
)
SELECT * FROM found WHERE names IS NOT NULL"""  # noqa: S608 - fixed SQL
    rest = _found(db, user_id, tz, gap, first, last, then)
    return [_with_names(dict(r._mapping)) for r in rest]


def _with_names(row: dict[str, Any]) -> dict[str, Any]:
    """A row of :func:`_found` with its recordings known only by their names counted, in Python's types."""
    names = {keys.snapshot_key(title, artist) for title, artist in (row.pop("names") or ())}
    for name in (*_SESSION_COUNTS, "tracks"):
        row[name] = int(row[name])
    row["tracks"] += len(names)
    row["started_at"], row["ended_at"] = history.in_utc(row["started_at"]), history.in_utc(row["ended_at"])
    return row


def _open(db: Session, user_id: uuid.UUID) -> tuple[date | None, list[dict[str, Any]]]:
    """The first day whose plays are kept one by one, and when the last play before it ended, per source and device
    (``timemachine_state.sealed_open``)."""
    row = db.execute(
        text("SELECT sealed_before, sealed_open FROM timemachine_state WHERE user_id = :u"), {"u": user_id}
    ).first()
    return (row[0], list(row[1] or [])) if row is not None else (None, [])


def _found(
    db: Session,
    user_id: uuid.UUID,
    tz: str,
    gap: int,
    first: date,
    last: date,
    then: str,
    filters: str = "",
    params: dict[str, Any] | None = None,
) -> Any:
    """What the statement ``then`` makes of ``found``, the sessions as rows. Within a stream the plays are put in order
    once: a play starts a session when it comes later than the gap after the one before; its session began at the last
    such start; a session goes on beyond what it shows when a shown play is followed, within the gap, by one too far
    from its start. The first play of a stream may go on with a session that is summarized already: it belongs to none
    that is found here then."""
    lo = _local_start(first, tz) - LOOKBACK - timedelta(minutes=gap)
    hi = _read_until(_local_start(last + timedelta(days=1), tz), gap)
    kept_from, ended = _open(db, user_id)
    stmt = text(f"""WITH plays AS (
  SELECT e.*, least(CASE WHEN e.stopped_at > e.started_at THEN e.stopped_at
                         WHEN NOT e.unknown AND e.played_ms > 0 THEN e.started_at + e.played_ms * interval '1 ms'
                         ELSE e.started_at END, e.started_at + :lookback) AS end_at
  FROM (SELECT {counting.EVENT_SQL}, le.ended_at AS stopped_at
    FROM listening_events le
    WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi
      AND le.time_precision IS DISTINCT FROM 'day'{filters}) e
), marked AS (
  SELECT e.*, coalesce(e.started_at > coalesce(lag(e.end_at) OVER stream, o.ended) + :gap, true) AS starts,
    lead(e.started_at) OVER stream AS next_at
  FROM plays e LEFT JOIN jsonb_to_recordset(CAST(:open AS jsonb)) AS o(source_key text, client_key text, ended timestamptz)
    ON o.source_key = e.source_key AND o.client_key = e.client_key AND e.day >= :kept_from
  WINDOW stream AS (PARTITION BY e.source_key, e.client_key ORDER BY e.started_at, e.id)
), placed AS (
  SELECT e.*, max(e.started_at) FILTER (WHERE e.starts)
    OVER (PARTITION BY e.source_key, e.client_key ORDER BY e.started_at, e.id) AS began
  FROM marked e
), found AS (
  SELECT * FROM (
    SELECT CAST(:user_id AS uuid) AS user_id, (array_agg(e.id) FILTER (WHERE e.starts))[1] AS first_event_id,
      (e.began AT TIME ZONE :tz)::date AS day, e.began AS started_at, max(e.end_at) AS ended_at, e.source_key,
      e.client_key, CAST(:gap_min AS int) AS gap_min, {counting.counts_sql(_SESSION_COUNTS)},
      count(DISTINCT coalesce(e.track_id, e.ext_id)) AS tracks,
      coalesce(bool_or(e.next_at <= e.end_at + :gap AND e.next_at >= e.began + :longest), false) AS truncated,
      array_agg(DISTINCT ARRAY[coalesce(e.title_s, ''), coalesce(e.artist_s, '')])
        FILTER (WHERE e.track_id IS NULL AND e.ext_id IS NULL) AS names
    FROM placed e WHERE e.started_at < e.began + :longest
    GROUP BY e.source_key, e.client_key, e.began OFFSET 0) s
  WHERE s.day BETWEEN :first AND :last
){then}""").bindparams(  # noqa: S608 - fixed SQL, values are bound
        bindparam("gap", type_=Interval()), bindparam("lookback", type_=Interval()),
        bindparam("longest", type_=Interval()))  # fmt: skip
    return db.execute(stmt, {"user_id": user_id, "tz": tz, "lo": lo, "hi": hi, "gap": timedelta(minutes=gap),
                             "kept_from": kept_from, "open": json.dumps(ended), "gap_min": gap, "lookback": LOOKBACK,
                             "longest": MAX_SESSION, "first": first, "last": last, **(params or {})}).all()  # fmt: skip


def _stored_days(sc: HistoryScope, gap: int, first: date, last: date
                 ) -> tuple[list[tuple[date, date]], list[tuple[date, date]]]:  # fmt: skip
    """``(stored, live)`` spans of ``first``…``last``: stored sessions are read for days whose sessions no play of a
    month that isn't aggregated can change. Exclusions change what is in a session, so nothing is stored for them."""
    through = sc.sessions_through
    if (through is None or sc.complete_through is None or sc.session_gap_min != gap
            or sc.exclusions.recordings or sc.exclusions.ranges):  # fmt: skip
        return [], [(first, last)]
    until = min(through, sc.complete_through - BEFORE) - timedelta(days=1)  # later plays may still arrive
    live = [(max(first, until + timedelta(days=1)), last)] if last > until else []
    for month in sorted(sc.dirty):
        a, b = max(first, month - BEFORE), min(last, until, history.month_end(month) + AFTER)
        if a <= b:
            live.append((a, b))
    live = history.merge_spans(live)
    stored: list[tuple[date, date]] = []
    cursor = first
    for a, b in live:
        if cursor < a:
            stored.append((cursor, a - timedelta(days=1)))
        cursor = b + timedelta(days=1)
    if cursor <= last:
        stored.append((cursor, last))
    return stored, live


def rows(
    db: Session,
    sc: HistoryScope,
    first: date,
    last: date,
    *,
    gap_min: int | None = None,
    clients: Sequence[str] | None = None,
    max_live_days: int = MAX_LIVE_DAYS,
    leading: tuple[Leading, int] | None = None,
) -> PeriodSessions:
    """The sessions that began on the local days ``first``…``last`` (default gap: the person's preference), sources and
    exclusions applied, oldest first; ``clients`` keeps those played there (``counting.py``'s client keys). At most
    ``max_live_days`` days, the latest ones, are put together from raw plays; older ones that aren't stored are
    ``missing``. ``leading``: at least the so many with the most plays, the most music or the longest, and not all the
    others (to put them in order is the caller's)."""
    gap = _gap(db, sc, gap_min)
    out = PeriodSessions([], gap)
    if last < first:
        return out
    stored, live = _stored_days(sc, gap, first, last)
    where, params = _of_days(sc, stored, first, last)
    if where:
        most = ""
        if leading is not None:
            what = _LENGTH if leading[0] == "length_ms" else f"s.{leading[0]}"
            most = (
                f" AND s.plays > 0 ORDER BY {what} DESC, s.started_at DESC, s.first_event_id LIMIT :leading"
            )
            params["leading"] = leading[1]
        stmt = text(f"""SELECT first_event_id, {", ".join(_STORED)}, sealed FROM listening_sessions s
WHERE {where}{most}""")  # noqa: S608 - fixed SQL, values are bound
        for r in db.execute(stmt, params):
            row = SessionRow(r[0], **dict(zip((*_STORED, "summarized"), r[1:], strict=True)))
            row.started_at, row.ended_at = history.in_utc(row.started_at), history.in_utc(row.ended_at)
            out.rows.append(row)
    spans, missing = _to_put_together(sc, live, max_live_days)
    out.missing = history.merge_spans([*missing, *_untold(db, sc, first, last)])
    for a, b in spans:
        out.rows.extend(_live(db, sc, gap, a, b))
    if clients is not None:
        wanted = set(clients)
        out.rows = [r for r in out.rows if r.client_key in wanted]
    out.rows.sort(key=lambda r: (r.started_at, r.id))
    return out


def _of_days(
    sc: HistoryScope, stored: Sequence[tuple[date, date]], first: date, last: date
) -> tuple[str, dict[str, Any]]:
    """The condition on ``listening_sessions`` for the person's sessions of the days ``stored``, and its values (no
    condition: there is nothing to read). Sessions of summarized plays (``sealing.py``) are read for all of
    ``first``…``last``: their plays are gone, so these are all there will ever be."""
    src, params = sc.sources.rollup_sql()
    parts = []
    for i, (a, b) in enumerate(stored):
        parts.append(f"day BETWEEN :da{i} AND :db{i}")
        params[f"da{i}"], params[f"db{i}"] = a, b
    if sc.left_out is None and sc.sealed_before is not None and first < sc.sealed_before:
        ranges, more = history._range_sql(sc, "day", "rs")
        parts.append(f"(sealed AND day BETWEEN :first AND :last{ranges})")
        params.update(first=first, last=last, **more)
    if not parts:
        return "", {}
    single = (
        " AND NOT sealed" if sc.left_out is not None else ""
    )  # which plays were in one isn't known any more
    return f"user_id = :user_id AND ({' OR '.join(parts)}){single}{src}", {"user_id": sc.user_id, **params}


def _untold(db: Session, sc: HistoryScope, first: date, last: date) -> list[tuple[date, date]]:
    """The days whose sessions other people aren't told about: those of summarized plays may have had one that is left out."""
    bounds = None
    if sc.left_out is not None and sc.sealed_before is not None and first < sc.sealed_before:
        bounds = history._sealed_bounds(db, sc)
    if bounds is None or first > bounds[1] or last < bounds[0]:
        return []
    return [(max(first, bounds[0]), min(last, bounds[1]))]


def _to_put_together(
    sc: HistoryScope, live: Sequence[tuple[date, date]], left: int
) -> tuple[list[tuple[date, date]], list[tuple[date, date]]]:
    """The latest ``left`` days of the spans ``live``, to put together now; and the spans that are left out. Days whose plays
    were summarized aren't counted: what came to them later is little, and isn't waiting for anything."""
    spans, missing = [], []
    for a, b in reversed(live):
        if sc.sealed_before is not None and a < sc.sealed_before:
            edge = sc.sealed_before - timedelta(days=1)
            spans.append((a, min(b, edge)))
            a = sc.sealed_before
            if a > b:
                continue
        if (b - a).days + 1 > left:
            cut = b - timedelta(days=left)
            missing.append((a, cut))
            a = cut + timedelta(days=1)
        if a <= b:
            left -= (b - a).days + 1
            spans.append((a, b))
    missing.reverse()
    return spans, missing


def tracks_of(
    db: Session, sc: HistoryScope, found: Sequence[SessionRow]
) -> dict[uuid.UUID, dict[uuid.UUID, int]]:
    """``{session: {library track: its plays}}`` of some sessions, read together. Recordings that aren't in the library, and
    starts that weren't plays, aren't in it."""
    if not found:
        return {}
    filters, params = history.raw_filters(sc)
    # OFFSET 0: one look into the plays' index per session, instead of one through all of somebody's plays for all of them
    stmt = text(f"""SELECT s.id, e.track_id, count(*) FROM
  unnest(CAST(:ids AS uuid[]), CAST(:starts AS timestamptz[]), CAST(:ends AS timestamptz[]), CAST(:sources AS text[]),
         CAST(:clients AS text[])) AS s(id, began, ended, source_key, client_key)
  CROSS JOIN LATERAL (SELECT le.track_id FROM listening_events le
    WHERE le.user_id = :user_id AND le.started_at >= s.began AND le.started_at <= s.ended
      AND le.started_at < s.began + :longest AND le.track_id IS NOT NULL AND le.time_precision IS DISTINCT FROM 'day'
      AND {keys.SOURCE_KEY_SQL} = s.source_key AND {counting.CLIENT_SQL} = s.client_key AND {counting.PLAY_SQL}{filters}
    OFFSET 0) e
GROUP BY 1, 2""").bindparams(bindparam("longest", type_=Interval()))  # noqa: S608 - fixed SQL, values are bound
    out: dict[uuid.UUID, dict[uuid.UUID, int]] = {r.id: {} for r in found}
    for ident, track, plays in db.execute(stmt, {
        "user_id": sc.user_id, "longest": MAX_SESSION, "ids": [r.id for r in found],
        "starts": [r.started_at for r in found], "ends": [r.ended_at for r in found],
        "sources": [r.source_key for r in found], "clients": [r.client_key for r in found], **params,
    }):  # fmt: skip
        out[ident][track] = int(plays)
    return out


# whole milliseconds, by way of whole microseconds (``extract`` would reckon with numerics, which takes longer)
_LENGTH = "(date_part('epoch', s.ended_at - s.started_at) * 1000000)::bigint / 1000"
_ADDED = ("length_ms", "plays", "listened_ms", "completed", "known_plays", "skipped", "known_outcome")


@dataclass
class SessionTotals:
    """What :func:`rows` adds up to, of the sessions with at least one play. ``longest``: the one that took the longest (of
    equally long ones the one with the most music, then the first). ``missing``: as there."""

    sessions: int = 0
    length_ms: int = 0
    plays: int = 0
    listened_ms: int = 0
    completed: int = 0
    known_plays: int = 0
    skipped: int = 0
    known_outcome: int = 0
    longest: SessionRow | None = None
    missing: list[tuple[date, date]] = field(default_factory=list)

    def add(self, counts: Sequence[int], longest: SessionRow | None) -> None:
        self.sessions += int(counts[0])
        for name, count in zip(_ADDED, counts[1:], strict=True):
            setattr(self, name, getattr(self, name) + int(count))
        if longest is not None and (self.longest is None or _longer(longest) > _longer(self.longest)):
            self.longest = longest


def _longer(row: SessionRow) -> tuple[int, int, float]:
    return row.length_ms, row.listened_ms, -row.started_at.timestamp()


def _totals_sql(source: str, names: str) -> str:
    """One row: what the sessions ``s`` of ``source`` add up to, then the longest of them."""
    added = ", ".join(f"coalesce(sum({_LENGTH if c == 'length_ms' else f's.{c}'}), 0) AS {c}" for c in _ADDED)
    return f"""SELECT t.sessions, {", ".join(f"t.{c}" for c in _ADDED)}, l.*
FROM (SELECT count(*) AS sessions, {added}, date_trunc('milliseconds', max(s.ended_at - s.started_at)) AS longest
  FROM {source} WHERE s.plays > 0) t
LEFT JOIN LATERAL (SELECT s.first_event_id, {", ".join(f"s.{c}" for c in _STORED)}, {names} FROM {source}
  WHERE s.plays > 0 AND s.ended_at - s.started_at >= t.longest
  ORDER BY {_LENGTH} DESC, s.listened_ms DESC, s.started_at, s.first_event_id LIMIT 1) l ON true"""  # noqa: S608 - fixed SQL


def totals(
    db: Session, sc: HistoryScope, first: date, last: date, *, max_live_days: int = MAX_LIVE_DAYS
) -> SessionTotals:
    """:func:`rows` added up, without reading them: a lifetime can have a hundred thousand."""
    out = SessionTotals()
    if last < first:
        return out
    if sc.exclusions.snapshot_keys:  # told apart in Python, like in :func:`_live`
        found = rows(db, sc, first, last, max_live_days=max_live_days)
        for row in found.rows:
            if row.plays:
                out.add((1, *(getattr(row, name) for name in _ADDED)), row)
        out.missing = found.missing
        return out
    gap = _gap(db, sc, None)
    stored, live = _stored_days(sc, gap, first, last)
    spans, missing = _to_put_together(sc, live, max_live_days)
    out.missing = history.merge_spans([*missing, *_untold(db, sc, first, last)])
    read = []
    where, params = _of_days(sc, stored, first, last)
    if where:
        kept = f"(SELECT * FROM listening_sessions WHERE {where}) s"  # noqa: S608 - fixed SQL, values are bound
        read.append(db.execute(text(_totals_sql(kept, "NULL AS names")), params).one())
    filters, values = history.raw_filters(sc)
    then = "\n" + _totals_sql("found s", "s.names")
    for a, b in spans:
        read += _found(db, sc.user_id, sc.tz, gap, a, b, then, filters, values)
    counted = 1 + len(_ADDED)
    for found_row in read:
        longest = None
        if found_row[counted] is not None:
            longest = SessionRow(**_with_names(dict(zip(_ROW, found_row[counted:], strict=True))))
        out.add(found_row[:counted], longest)
    return out


_ROW = ("id", *_STORED, "names")


def _live(db: Session, sc: HistoryScope, gap: int, first: date, last: date) -> list[SessionRow]:
    if not sc.exclusions.snapshot_keys:
        filters, params = history.raw_filters(sc)
        return [SessionRow(r["first_event_id"], **{k: r[k] for k in _STORED})
                for r in built(db, sc.user_id, sc.tz, gap, first, last, filters=filters, params=params)]  # fmt: skip
    # plays known only by their names are told apart in Python
    lo = _local_start(first, sc.tz) - LOOKBACK - timedelta(minutes=gap)
    hi = _read_until(_local_start(last + timedelta(days=1), sc.tz), gap)
    found = _sessionize(history.events(db, sc, lo, hi), timedelta(minutes=gap))
    kept_from, open_ = _open(db, sc.user_id)
    ended = {(o["source_key"], o["client_key"]): datetime.fromisoformat(o["ended"]) for o in open_}

    def goes_on(b: _Built) -> bool:
        start, before = b.events[0], ended.get(_stream(b.events[0]))
        return (before is not None and kept_from is not None and start.local_day >= kept_from
                and start.started_at <= before + timedelta(minutes=gap))  # fmt: skip

    return [_row(b, gap) for b in found if first <= b.events[0].local_day <= last and not goes_on(b)]


def _row(session: _Built, gap: int) -> SessionRow:
    """A session put together in Python, as a row."""
    shown, truncated = _cut(session)
    return row_of(shown, gap, truncated)


def row_of(shown: Sequence[EventRow], gap: int, truncated: bool) -> SessionRow:
    """The row of the session made of these plays, oldest first (:func:`events_of` gives them)."""
    start = shown[0]
    return SessionRow(
        start.id, start.local_day, start.started_at, max(_end(e) for e in shown), start.source_key, start.client_key,
        gap, events=len(shown), plays=sum(e.counted for e in shown), listened_ms=sum(e.played_ms for e in shown),
        unknown_duration=sum(not e.duration_known for e in shown), completed=sum(e.completed for e in shown),
        skipped=sum(e.skipped for e in shown), minute_precision=sum(e.time_precision == "minute" for e in shown),
        known_outcome=sum(e.known_outcome for e in shown),
        known_plays=sum(e.known_outcome and e.counted for e in shown), tracks=len({e.key for e in shown}),
        truncated=truncated)  # fmt: skip


# --- one session ----------------------------------------------------------------------------------------------------


def _event(db: Session, sc: HistoryScope, session_id: uuid.UUID) -> EventRow:
    """The person's event ``session_id`` as the history reads see it (sources and exclusions applied)."""
    at = db.scalar(text("SELECT started_at FROM listening_events WHERE id = :id AND user_id = :user_id"),
                   {"id": session_id, "user_id": sc.user_id})  # fmt: skip
    if at is None:
        kept = text(
            "SELECT 1 FROM listening_sessions WHERE user_id = :user_id AND first_event_id = :id AND sealed"
        )
        if db.scalar(kept, {"id": session_id, "user_id": sc.user_id}):
            raise NotFound(
                "The single plays of this session aren't kept any more.", details={"reason": "summarized"}
            )
        raise NotFound("Session not found.")
    found = next(
        (e for e in history.events(db, sc, at, at + timedelta(microseconds=1)) if e.id == session_id), None
    )
    if found is None or found.time_precision == "day":
        raise NotFound("Session not found.")
    return found


def _find(db: Session, sc: HistoryScope, session_id: uuid.UUID, gap: int) -> _Built:
    """The session that begins with event ``session_id`` (NotFound when none does with this gap)."""
    start = _event(db, sc, session_id)
    lo = start.started_at - LOOKBACK - timedelta(minutes=gap)
    hi = _read_until(start.started_at, gap)
    found = next((b for b in _sessionize(history.events(db, sc, lo, hi), timedelta(minutes=gap))
                  if b.events[0].id == session_id), None)  # fmt: skip
    if found is None:
        raise NotFound("Session not found.")
    return found


def events_of(
    db: Session, sc: HistoryScope, session_id: uuid.UUID, *, gap_min: int | None = None
) -> tuple[int, list[EventRow], bool]:
    """``(gap, plays oldest first, truncated)`` of the session beginning with event ``session_id``, whatever the person's
    restrictions (NotFound as in :func:`get`)."""
    gap = _gap(db, sc, gap_min)
    return gap, *_cut(_find(db, sc, session_id, gap))


def get(
    db: Session, sc: HistoryScope, session_id: uuid.UUID, *, gap_min: int | None = None
) -> dict[str, Any]:
    """One session (``session_id`` = its first event's id) with its ordered items (repeats kept, references for
    unavailable recordings) and ``reconstructed: true`` with the reason. NotFound when the event isn't the person's
    or doesn't start a session with this gap."""
    gap, shown, truncated = events_of(db, sc, session_id, gap_min=gap_min)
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
