"""Reading listening history for Time Machine (decisions §5.2): the only way Time Machine builders read
``listening_events`` and ``imported_play_statistics``.

Every reader takes a :class:`HistoryScope` (:func:`scope`): the person, their preference time zone, the sources that
count (the imported-history scope ``timemachine`` and ``excluded_source_ids``), their exclusions and which months
are aggregated. A month is read from the rollups (``timemachine_days``, ``timemachine_months``) only when it's
aggregated: before the watermark ``timemachine_state.complete_through``, not dirty, built in the person's current
time zone and with the current algorithm. Every other month, and the part of a month a range only touches, is read
from raw events within bounded ranges. So answers are the same whichever way they're read; they only get faster as
the ``aggregate`` job catches up.

Rules (contracts.md): a play's local day is ``(started_at AT TIME ZONE tz)::date`` except for day-precision events,
which keep their stored date (``started_at`` is midnight UTC); listening time counts known durations only (events
whose source gave none have ``played_ms`` 0 and count in ``unknown_duration``); imported totals
(``imported_play_statistics``) are never in period reads (:func:`aggregates_only` is their only reader here). Reads
return the person's own data whatever their library restrictions (totals stay theirs); lists that name library
tracks, albums or artists leave restricted ones out and count them (``hidden``).
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import Select, func, select, text
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import ImportedPlayStatistic, TimeMachineDirty, TimeMachineState, Track, User
from sonara.services import imported_history, restrictions
from sonara.services.timemachine import keys, preferences, registry
from sonara.services.timemachine.exclusions import ExclusionSet, list_for

__all__ = [
    "COUNT_NAMES",
    "EPOCH",
    "LOCAL_DAY_SQL",
    "AggregateSummary",
    "DayTotals",
    "EntityCount",
    "EventRow",
    "HistoryScope",
    "Ranked",
    "RecordingRow",
    "SourceFilter",
    "VisibleRows",
    "aggregates_only",
    "albums",
    "artists",
    "day_events",
    "days",
    "event_bounds",
    "events",
    "first_last",
    "genres",
    "local_day",
    "month_end",
    "month_start",
    "months",
    "months_between",
    "played_before",
    "recording_count",
    "recording_totals",
    "recordings",
    "scope",
    "visible_rows",
    "with_today",
]

# The local day of ``listening_events`` row ``le`` (bind ``:tz``); day-precision events keep their stored date.
LOCAL_DAY_SQL = ("(CASE WHEN le.time_precision = 'day' THEN (le.started_at AT TIME ZONE 'UTC')::date "
                 "ELSE (le.started_at AT TIME ZONE :tz)::date END)")  # fmt: skip
_SOURCE = keys.SOURCE_KEY_SQL
EPOCH = date(1970, 1, 1)
# A local day in any zone (UTC-12 to UTC+14) lies within these margins of its UTC day.
_BEFORE, _AFTER = timedelta(hours=14), timedelta(hours=12)


# --- days and months ------------------------------------------------------------------------------------------------


def month_start(day: date) -> date:
    return day.replace(day=1)


def month_end(day: date) -> date:
    following = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    return following - timedelta(days=1)


def months_between(first: date, last: date) -> list[date]:
    """The 1st of every month from ``first``'s to ``last``'s (inclusive)."""
    out: list[date] = []
    cursor = month_start(first)
    while cursor <= last:
        out.append(cursor)
        cursor = month_end(cursor) + timedelta(days=1)
    return out


def event_bounds(first: date, last: date) -> tuple[datetime, datetime]:
    """Instants ``[lo, hi)`` that hold every event whose local day lies in ``first``…``last``, in any time zone
    (readers filter the exact local day after this indexed range)."""
    lo = datetime.combine(first, time.min, tzinfo=UTC) - _BEFORE
    hi = datetime.combine(last + timedelta(days=1), time.min, tzinfo=UTC) + _AFTER
    return lo, hi


def local_day(started_at: datetime, precision: str | None, tz: str) -> date:
    """The local day of one event (the Python twin of :data:`LOCAL_DAY_SQL`)."""
    if precision == "day":
        return started_at.astimezone(UTC).date()
    return started_at.astimezone(ZoneInfo(tz)).date()


# --- scope ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceFilter:
    """Which source keys count: ``imported`` false keeps ``native`` only; ``excluded`` holds source ids (as text)
    the person left out."""

    imported: bool = True
    excluded: frozenset[str] = frozenset()

    def allows(self, key: str) -> bool:
        if key == keys.NATIVE:
            return True
        return self.imported and key not in self.excluded

    @property
    def everything(self) -> bool:
        return self.imported and not self.excluded

    def rollup_sql(self, column: str = "source_key") -> tuple[str, dict[str, Any]]:
        if not self.imported:
            return f" AND {column} = 'native'", {}
        if self.excluded:
            return f" AND NOT ({column} = ANY(:src_excluded))", {"src_excluded": sorted(self.excluded)}
        return "", {}

    def raw_sql(self) -> tuple[str, dict[str, Any]]:
        if not self.imported:
            return " AND le.origin IS NULL", {}
        if self.excluded:
            return (" AND (le.origin IS NULL OR le.migration_source_id IS NULL"
                    " OR NOT (le.migration_source_id = ANY(:src_excluded_ids)))",
                    {"src_excluded_ids": [uuid.UUID(s) for s in sorted(self.excluded)]})  # fmt: skip
        return "", {}


@dataclass(frozen=True)
class HistoryScope:
    """What one person's Time Machine reads see (see the module docstring). ``today`` is their local date."""

    user_id: uuid.UUID
    tz: str
    today: date
    sources: SourceFilter
    exclusions: ExclusionSet
    complete_through: date | None
    dirty: frozenset[date]
    data_version: int
    status: str
    restrictions: restrictions.Restrictions = field(default_factory=restrictions.Restrictions)

    def day_rollup(self, month: date) -> bool:
        """Whether ``month``'s day rollups can be read (range exclusions are applied per day)."""
        return self.complete_through is not None and month < self.complete_through and month not in self.dirty

    def month_rollup(self, month: date) -> bool:
        """Whether ``month``'s recording rollups can be read: aggregated and not cut by an excluded date range."""
        return self.day_rollup(month) and not (
            self.exclusions.ranges
            and self.exclusions.overlaps(month, month_end(month))
            and not self.exclusions.covers(month, month_end(month))
        )

    @property
    def cache_key(self) -> str:
        """Part of every cache key over this person's history. Besides the data version (moved on by each build), it
        holds what changes as soon as history does, before the next build: the months waiting to be counted again
        (an import, a merge or a deletion marks them) and the watermark (a full recount drops it)."""
        through = self.complete_through.isoformat() if self.complete_through is not None else "-"
        dirty = (hashlib.sha256(",".join(sorted(m.isoformat() for m in self.dirty)).encode()).hexdigest()[:16]
                 if self.dirty else "-")  # fmt: skip
        return (
            f"{self.user_id}:{self.tz}:{self.data_version}:{registry.ALGORITHM_VERSIONS['aggregate']}:"
            f"{through}:{dirty}"
        )


def scope(db: Session, user: User, *, ensure: bool = True, now: datetime | None = None) -> HistoryScope:
    """The person's history scope. With ``ensure`` (the default) a first use creates their state row and queues the
    first rollup build (``aggregates.ensure_state``); reads work from raw events meanwhile."""
    from sonara.services.timemachine import aggregates

    tz = preferences.zone_name(db, user)
    state = aggregates.ensure_state(db, user) if ensure else db.get(TimeMachineState, user.id)
    prefs = imported_history.get(db, user)
    sources = SourceFilter(imported=prefs.includes("timemachine"),
                           excluded=frozenset(str(s) for s in prefs.excluded_source_ids))  # fmt: skip
    usable = (state is not None and state.tz == tz
              and state.algorithm_version == registry.ALGORITHM_VERSIONS["aggregate"])  # fmt: skip
    dirty: frozenset[date] = frozenset()
    if usable:
        dirty = frozenset(
            db.scalars(select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user.id))
        )
    today = (now or utcnow()).astimezone(ZoneInfo(tz)).date()
    return HistoryScope(user_id=user.id, tz=tz, today=today, sources=sources, exclusions=list_for(db, user),
                        complete_through=state.complete_through if usable and state is not None else None,
                        dirty=dirty, data_version=state.data_version if state is not None else 0,
                        status=state.status if state is not None else "empty",
                        restrictions=restrictions.of(user))  # fmt: skip


# --- plans: which parts come from rollups, which from raw events -----------------------------------------------------


@dataclass
class _Plan:
    rollup_months: list[date] = field(default_factory=list)  # whole months from the recording rollups
    rollup_days: list[tuple[date, date]] = field(default_factory=list)  # day spans from the day rollups
    raw: list[tuple[date, date]] = field(default_factory=list)  # day spans from raw events (merged)


def _merge(spans: Iterable[tuple[date, date]]) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + timedelta(days=1):
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _plan(sc: HistoryScope, first: date, last: date, *, grain: Literal["day", "month"]) -> _Plan:
    plan = _Plan()
    raw: list[tuple[date, date]] = []
    days: list[tuple[date, date]] = []
    for month in months_between(first, last):
        a, b = max(first, month), min(last, month_end(month))
        if grain == "month":
            whole = a == month and b == month_end(month)
            if whole and sc.month_rollup(month):
                if not sc.exclusions.covers(a, b):
                    plan.rollup_months.append(month)
                continue
        elif sc.day_rollup(month):
            days.append((a, b))
            continue
        raw.append((a, b))
    plan.rollup_days = _merge(days)
    plan.raw = _merge(raw)
    return plan


# --- raw events -----------------------------------------------------------------------------------------------------

_COUNTS = """count(*) AS events,
  count(*) FILTER (WHERE le.counted) AS plays,
  coalesce(sum(le.played_ms), 0) AS listened_ms,
  count(*) FILTER (WHERE le.duration_source = 'unknown') AS unknown_duration,
  count(*) FILTER (WHERE le.completed) AS completed,
  count(*) FILTER (WHERE le.skipped) AS skipped,
  count(*) FILTER (WHERE le.time_precision = 'day') AS day_precision,
  count(*) FILTER (WHERE le.time_precision = 'minute') AS minute_precision,
  count(*) FILTER (WHERE le.track_id IS NULL) AS unmatched,
  min(le.started_at) FILTER (WHERE le.counted) AS first_at,
  max(le.started_at) FILTER (WHERE le.counted) AS last_at"""

_DETAIL = """le.track_id AS track_id,
  CASE WHEN le.track_id IS NULL THEN le.external_recording_id END AS ext_id,
  CASE WHEN le.track_id IS NULL THEN le.title_snapshot END AS title_s,
  CASE WHEN le.track_id IS NULL THEN le.artist_snapshot END AS artist_s,
  CASE WHEN le.track_id IS NULL THEN le.album_snapshot END AS album_s"""


def _range_sql(sc: HistoryScope, column: str, prefix: str) -> tuple[str, dict[str, Any]]:
    parts, params = [], {}
    for i, (a, b) in enumerate(sc.exclusions.ranges):
        parts.append(f" AND NOT ({column} BETWEEN :{prefix}a{i} AND :{prefix}b{i})")
        params[f"{prefix}a{i}"], params[f"{prefix}b{i}"] = a, b
    return "".join(parts), params


def _raw_filters(sc: HistoryScope, *, recordings: bool = True) -> tuple[str, dict[str, Any]]:
    """Sources, excluded date ranges and (with ``recordings``) excluded tracks and reference recordings."""
    sql, params = sc.sources.raw_sql()
    ranges, more = _range_sql(sc, LOCAL_DAY_SQL, "rx")
    sql += ranges
    params.update(more)
    if recordings and sc.exclusions.track_ids:
        sql += " AND (le.track_id IS NULL OR NOT (le.track_id = ANY(:ex_tracks)))"
        params["ex_tracks"] = list(sc.exclusions.track_ids)
    if recordings and sc.exclusions.external_ids:
        sql += (" AND (le.track_id IS NOT NULL OR le.external_recording_id IS NULL"
                " OR NOT (le.external_recording_id = ANY(:ex_ext)))")  # fmt: skip
        params["ex_ext"] = list(sc.exclusions.external_ids)
    return sql, params


@dataclass
class _RawGroup:
    bucket: date | None
    source_key: str
    key: str | None
    track_id: uuid.UUID | None
    ext_id: uuid.UUID | None
    title: str | None
    artist: str | None
    album: str | None
    counts: dict[str, int]
    first_at: datetime | None
    last_at: datetime | None


_COUNT_NAMES = ("events", "plays", "listened_ms", "unknown_duration", "completed", "skipped", "day_precision",
                "minute_precision", "unmatched")  # fmt: skip
COUNT_NAMES = _COUNT_NAMES  # the counters of DayTotals


def _raw_grouped(
    db: Session,
    sc: HistoryScope,
    spans: Sequence[tuple[date, date]],
    *,
    bucket: Literal["day", "month", "none"],
    detail: bool,
    where: str = "",
    params: dict[str, Any] | None = None,
    exclude_recordings: bool = True,
) -> list[_RawGroup]:
    """Raw events of ``spans`` (local days) grouped by bucket and source (and, with ``detail``, by recording).
    Excluded recordings are left out (``exclude_recordings``): tracks and references in SQL, snapshot keys here."""
    if not spans:
        return []
    out: list[_RawGroup] = []
    filters, base = _raw_filters(sc, recordings=exclude_recordings)
    bucket_sql = {"day": LOCAL_DAY_SQL, "month": f"date_trunc('month', {LOCAL_DAY_SQL})::date",
                  "none": "NULL::date"}[bucket]  # fmt: skip
    cols = f"{bucket_sql} AS bucket, {_SOURCE} AS source_key" + (f", {_DETAIL}" if detail else "")
    group = "1, 2" + (", 3, 4, 5, 6, 7" if detail else "")
    for first, last in spans:
        lo, hi = event_bounds(first, last)
        stmt = text(f"""SELECT {cols}, {_COUNTS}
FROM listening_events le
WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi
  AND {LOCAL_DAY_SQL} BETWEEN :first AND :last{filters}{where}
GROUP BY {group}""")  # noqa: S608 - fixed SQL, values are bound
        bound = {"user_id": sc.user_id, "tz": sc.tz, "lo": lo, "hi": hi, "first": first, "last": last, **base,
                 **(params or {})}  # fmt: skip
        for row in db.execute(stmt, bound).mappings():
            counts = {name: int(row[name] or 0) for name in _COUNT_NAMES}
            key = None
            track_id = ext_id = None
            title = artist = album = None
            if detail:
                track_id, ext_id = row["track_id"], row["ext_id"]
                title, artist, album = row["title_s"], row["artist_s"], row["album_s"]
                key = keys.recording_key(track_id, ext_id, title, artist)
                if exclude_recordings and key in sc.exclusions.snapshot_keys:
                    continue
            out.append(_RawGroup(row["bucket"], row["source_key"], key, track_id, ext_id, title, artist, album,
                                 counts, row["first_at"], row["last_at"]))  # fmt: skip
    return out


# --- day totals -----------------------------------------------------------------------------------------------------


@dataclass
class DayTotals:
    """One local day and source: ``plays`` (counted events), ``listened_ms`` (known durations), and the rest."""

    day: date
    source_key: str
    events: int = 0
    plays: int = 0
    listened_ms: int = 0
    unknown_duration: int = 0
    completed: int = 0
    skipped: int = 0
    day_precision: int = 0
    minute_precision: int = 0
    unmatched: int = 0

    def add(self, counts: dict[str, int], sign: int = 1) -> None:
        for name in _COUNT_NAMES:
            setattr(self, name, getattr(self, name) + sign * counts.get(name, 0))


def _day_rollups(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]]) -> list[tuple[Any, ...]]:
    if not spans:
        return []
    src, params = sc.sources.rollup_sql()
    ranges, more = _range_sql(sc, "day", "rd")
    params.update(more)
    parts = []
    for i, (a, b) in enumerate(spans):
        parts.append(f"day BETWEEN :da{i} AND :db{i}")
        params[f"da{i}"], params[f"db{i}"] = a, b
    stmt = text(f"""SELECT day, source_key, {", ".join(_COUNT_NAMES)}
FROM timemachine_days WHERE user_id = :user_id AND ({" OR ".join(parts)}){src}{ranges}""")  # noqa: S608
    return list(db.execute(stmt, {"user_id": sc.user_id, **params}).all())


def _excluded_in_rollups(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]],
                         bucket: Literal["day", "month"]) -> list[_RawGroup]:  # fmt: skip
    """The excluded recordings' plays inside aggregated spans (to take away from day rollups): read raw, only in the
    months whose recording rollups hold an excluded key."""
    ex = sc.exclusions
    if not spans or not ex.recordings:
        return []
    months = sorted({m for a, b in spans for m in months_between(a, b)})
    src, params = sc.sources.rollup_sql()
    holding = set(db.scalars(text(f"""SELECT DISTINCT month FROM timemachine_months
WHERE user_id = :user_id AND month = ANY(:months) AND recording_key = ANY(:ex_keys){src}"""),  # noqa: S608
                             {"user_id": sc.user_id, "months": months, "ex_keys": sorted(ex.recording_keys),
                              **params}))  # fmt: skip
    if not holding:
        return []
    cuts = _merge(
        (max(a, m), min(b, month_end(m))) for a, b in spans for m in months_between(a, b) if m in holding
    )
    match = []
    extra: dict[str, Any] = {}
    if ex.track_ids:
        match.append("le.track_id = ANY(:only_tracks)")
        extra["only_tracks"] = list(ex.track_ids)
    if ex.external_ids:
        match.append("(le.track_id IS NULL AND le.external_recording_id = ANY(:only_ext))")
        extra["only_ext"] = list(ex.external_ids)
    if ex.snapshot_keys:
        match.append("(le.track_id IS NULL AND le.external_recording_id IS NULL)")
    rows = _raw_grouped(db, sc, cuts, bucket=bucket, detail=True, where=f" AND ({' OR '.join(match)})",
                        params=extra, exclude_recordings=False)  # fmt: skip
    return [r for r in rows if r.key is not None and ex.excludes_key(r.key)]


def days(db: Session, sc: HistoryScope, start: date, end: date) -> list[DayTotals]:
    """Per local day and source: counts of the person's events from ``start`` to ``end`` (inclusive), sources and
    exclusions applied. Days without events are left out. Sorted by day, then source."""
    if end < start:
        return []
    plan = _plan(sc, start, end, grain="day")
    totals: dict[tuple[date, str], DayTotals] = {}

    def slot(day: date, source: str) -> DayTotals:
        found = totals.get((day, source))
        if found is None:
            found = totals[(day, source)] = DayTotals(day, source)
        return found

    for row in _day_rollups(db, sc, plan.rollup_days):
        slot(row[0], row[1]).add(dict(zip(_COUNT_NAMES, (int(v) for v in row[2:]), strict=True)))
    for group in _excluded_in_rollups(db, sc, plan.rollup_days, "day"):
        assert group.bucket is not None
        slot(group.bucket, group.source_key).add(group.counts, -1)
    detail = bool(sc.exclusions.snapshot_keys)
    for group in _raw_grouped(db, sc, plan.raw, bucket="day", detail=detail):
        assert group.bucket is not None
        slot(group.bucket, group.source_key).add(group.counts)
    return sorted((t for t in totals.values() if t.events > 0), key=lambda t: (t.day, t.source_key))


def months(db: Session, sc: HistoryScope, start: date, end: date) -> dict[date, DayTotals]:
    """Per month (its 1st): :func:`days` summed over sources (``day`` is the month, ``source_key`` "all")."""
    out: dict[date, DayTotals] = {}
    for d in days(db, sc, start, end):
        month = month_start(d.day)
        slot = out.setdefault(month, DayTotals(month, "all"))
        slot.add({name: getattr(d, name) for name in _COUNT_NAMES})
    return out


# --- recordings -----------------------------------------------------------------------------------------------------


@dataclass
class RecordingRow:
    """One recording key over a range. ``title``/``artist``/``album`` are the rollup's labels (the track's at build
    time, else the plays' snapshots): use ``items.resolve`` to show a library track. ``first_at``/``last_at`` are the
    first and last counted plays (None without any)."""

    key: str
    track_id: uuid.UUID | None
    external_recording_id: uuid.UUID | None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    plays: int = 0
    events: int = 0
    listened_ms: int = 0
    unknown_duration: int = 0
    skipped: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None
    sources: frozenset[str] = frozenset()

    def merge(self, other: RecordingRow) -> None:
        self.plays += other.plays
        self.events += other.events
        self.listened_ms += other.listened_ms
        self.unknown_duration += other.unknown_duration
        self.skipped += other.skipped
        if other.first_at is not None and (self.first_at is None or other.first_at < self.first_at):
            self.first_at = other.first_at
        if other.last_at is not None and (self.last_at is None or other.last_at > self.last_at):
            self.last_at = other.last_at
            self.title, self.artist, self.album = (other.title or self.title, other.artist or self.artist,
                                                   other.album or self.album)  # fmt: skip
        else:
            self.title, self.artist, self.album = (self.title or other.title, self.artist or other.artist,
                                                   self.album or other.album)  # fmt: skip
        self.sources = self.sources | other.sources


def _row_for(key: str) -> RecordingRow:
    return RecordingRow(key, keys.track_id(key), keys.external_id(key))


Order = Literal["plays", "listened", "first", "last"]


def _sort_key(order: Order) -> Any:
    far = datetime.max.replace(tzinfo=UTC)
    if order == "listened":
        return lambda r: (-r.listened_ms, -r.plays, r.key)
    if order == "first":
        return lambda r: (r.first_at or far, r.key)
    if order == "last":
        return lambda r: (-(r.last_at.timestamp() if r.last_at else 0), r.key)
    return lambda r: (-r.plays, -r.listened_ms, r.key)


_ORDER_SQL = {
    "plays": "plays DESC, listened_ms DESC, recording_key",
    "listened": "listened_ms DESC, plays DESC, recording_key",
    "first": "first_at ASC NULLS LAST, recording_key",
    "last": "last_at DESC NULLS LAST, recording_key",
}


def _month_rollups(
    db: Session,
    sc: HistoryScope,
    months_: Sequence[date],
    *,
    keys_filter: Sequence[str] | None,
    played_only: bool,
    order: Order | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[RecordingRow]:
    if not months_:
        return []
    src, params = sc.sources.rollup_sql()
    where = src
    if sc.exclusions.recording_keys:
        where += " AND NOT (recording_key = ANY(:ex_keys))"
        params["ex_keys"] = sorted(sc.exclusions.recording_keys)
    if keys_filter is not None:
        where += " AND recording_key = ANY(:only_keys)"
        params["only_keys"] = list(keys_filter)
    having = " HAVING sum(plays) > 0" if played_only else ""
    tail = ""
    if order is not None:
        tail = f" ORDER BY {_ORDER_SQL[order]}"
        if limit is not None:
            tail += " LIMIT :lim OFFSET :off"
            params.update(lim=limit, off=offset)
    stmt = text(f"""SELECT recording_key, sum(plays) AS plays, sum(events) AS events,
  sum(listened_ms) AS listened_ms, sum(unknown_duration) AS unknown_duration, sum(skipped) AS skipped,
  min(first_at) AS first_at, max(last_at) AS last_at,
  (array_agg(title ORDER BY month DESC))[1] AS title, (array_agg(artist ORDER BY month DESC))[1] AS artist,
  (array_agg(album ORDER BY month DESC))[1] AS album, array_agg(DISTINCT source_key) AS sources
FROM timemachine_months WHERE user_id = :user_id AND month = ANY(:months){where}
GROUP BY recording_key{having}{tail}""")  # noqa: S608
    out = []
    for r in db.execute(stmt, {"user_id": sc.user_id, "months": list(months_), **params}).mappings():
        row = _row_for(r["recording_key"])
        row.title, row.artist, row.album = r["title"], r["artist"], r["album"]
        row.plays, row.events, row.listened_ms = int(r["plays"]), int(r["events"]), int(r["listened_ms"])
        row.unknown_duration, row.skipped = int(r["unknown_duration"]), int(r["skipped"])
        row.first_at, row.last_at, row.sources = r["first_at"], r["last_at"], frozenset(r["sources"] or ())
        out.append(row)
    return out


def _key_where(keys_filter: Sequence[str] | None) -> tuple[str, dict[str, Any]]:
    """Raw-event conditions matching ``keys_filter`` (snapshot keys are matched after grouping)."""
    if keys_filter is None:
        return "", {}
    tracks = [k for k in (keys.track_id(x) for x in keys_filter) if k is not None]
    ext = [k for k in (keys.external_id(x) for x in keys_filter) if k is not None]
    snaps = any(x.startswith("s:") for x in keys_filter)
    parts, params = [], {}
    if tracks:
        parts.append("le.track_id = ANY(:kf_tracks)")
        params["kf_tracks"] = tracks
    if ext:
        parts.append("(le.track_id IS NULL AND le.external_recording_id = ANY(:kf_ext))")
        params["kf_ext"] = ext
    if snaps:
        parts.append("(le.track_id IS NULL AND le.external_recording_id IS NULL)")
    if not parts:
        return " AND false", {}
    return f" AND ({' OR '.join(parts)})", params


def _raw_recordings(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]],
                    keys_filter: Sequence[str] | None) -> dict[str, RecordingRow]:  # fmt: skip
    where, params = _key_where(keys_filter)
    wanted = set(keys_filter) if keys_filter is not None else None
    out: dict[str, RecordingRow] = {}
    for g in _raw_grouped(db, sc, spans, bucket="none", detail=True, where=where, params=params):
        assert g.key is not None
        if wanted is not None and g.key not in wanted:
            continue
        part = RecordingRow(g.key, g.track_id, g.ext_id, g.title, g.artist, g.album, g.counts["plays"],
                            g.counts["events"], g.counts["listened_ms"], g.counts["unknown_duration"],
                            g.counts["skipped"], g.first_at, g.last_at, frozenset({g.source_key}))  # fmt: skip
        if g.key in out:
            out[g.key].merge(part)
        else:
            out[g.key] = part
    return out


def recordings(
    db: Session,
    sc: HistoryScope,
    start: date,
    end: date,
    *,
    order: Order = "plays",
    limit: int | None = None,
    offset: int = 0,
    keys: Sequence[str] | None = None,
    played_only: bool = True,
) -> list[RecordingRow]:
    """Per recording key over local days ``start``…``end``: whole aggregated months from the recording rollups, the
    rest from raw events. ``order``: ``plays`` (then listening time), ``listened``, ``first`` (first counted play) or
    ``last``; ties by key. ``played_only`` keeps keys with at least one counted play. ``keys`` limits the answer to
    those recording keys."""
    if end < start:
        return []
    plan = _plan(sc, start, end, grain="month")
    if not plan.raw:
        return _month_rollups(db, sc, plan.rollup_months, keys_filter=keys, played_only=played_only, order=order,
                              limit=limit, offset=offset)  # fmt: skip
    merged = {
        r.key: r for r in _month_rollups(db, sc, plan.rollup_months, keys_filter=keys, played_only=False)
    }
    for key, part in _raw_recordings(db, sc, plan.raw, keys).items():
        if key in merged:
            merged[key].merge(part)
        else:
            merged[key] = part
    rows = [r for r in merged.values() if r.plays > 0 or not played_only]
    rows.sort(key=_sort_key(order))
    return rows[offset : offset + limit] if limit is not None else rows[offset:]


def recording_count(db: Session, sc: HistoryScope, start: date, end: date) -> int:
    """How many distinct recordings were played (counted) from ``start`` to ``end``."""
    return len(recordings(db, sc, start, end))


def first_last(db: Session, sc: HistoryScope) -> tuple[date, date] | None:
    """The local days of the person's first and last events (sources applied; exclusions not), or None without any.
    Index lookups: the earliest (latest) instant, then the events within a day of it, since a day-precision event
    keeps its UTC date and so may sort before a native play whose local day is earlier (west of UTC)."""
    src, params = sc.sources.raw_sql()
    out: list[date] = []
    for direction, agg, op, shift in (
        ("ASC", "min", "<", _BEFORE + _AFTER),
        ("DESC", "max", ">", -(_BEFORE + _AFTER)),
    ):
        edge = db.scalar(text(f"""SELECT le.started_at FROM listening_events le
WHERE le.user_id = :user_id{src} ORDER BY le.started_at {direction} LIMIT 1"""),  # noqa: S608
                         {"user_id": sc.user_id, **params})  # fmt: skip
        if edge is None:
            return None
        day = db.scalar(text(f"""SELECT {agg}({LOCAL_DAY_SQL}) FROM listening_events le
WHERE le.user_id = :user_id{src} AND le.started_at {op} :edge"""),  # noqa: S608
                        {"user_id": sc.user_id, "tz": sc.tz, "edge": edge + shift, **params})  # fmt: skip
        out.append(day)
    return out[0], out[1]


def recording_totals(db: Session, sc: HistoryScope, wanted: Sequence[str]) -> dict[str, RecordingRow]:
    """All-time totals per recording key (plays, listening time, first and last counted play) for ``wanted`` keys,
    sources and exclusions applied. Keys without events are left out."""
    if not wanted:
        return {}
    bounds = first_last(db, sc)
    if bounds is None:
        return {}
    # whole months, so the first one can come from the rollups (nothing is earlier than the first known event)
    rows = recordings(db, sc, month_start(bounds[0]), max(bounds[1], sc.today), keys=list(dict.fromkeys(wanted)),
                      played_only=False)  # fmt: skip
    return {r.key: r for r in rows}


def played_before(db: Session, sc: HistoryScope, wanted: Sequence[str], day: date) -> set[str]:
    """The keys of ``wanted`` with a counted play on a local day before ``day`` (sources and exclusions applied).
    Cheaper than :func:`recording_totals` for many keys (one index probe per key in the recording rollups; raw reads
    only for months that aren't aggregated): a key of a period's plays that isn't here was first known in the period."""
    want = [k for k in dict.fromkeys(wanted) if not sc.exclusions.excludes_key(k)]
    bounds = first_last(db, sc) if want else None
    if bounds is None or bounds[0] >= day:
        return set()
    plan = _plan(sc, month_start(bounds[0]), day - timedelta(days=1), grain="month")
    found: set[str] = set()
    if plan.rollup_months:
        src, params = sc.sources.rollup_sql("m.source_key")
        stmt = text(f"""SELECT k FROM unnest(CAST(:wanted AS text[])) AS k
WHERE EXISTS (SELECT 1 FROM timemachine_months m WHERE m.user_id = :user_id AND m.recording_key = k
  AND m.month = ANY(:months) AND m.plays > 0{src})""")  # noqa: S608 - fixed SQL, values are bound
        found.update(db.scalars(stmt, {"user_id": sc.user_id, "wanted": want, "months": plan.rollup_months,
                                       **params}))  # fmt: skip
    rest = [k for k in want if k not in found]
    if rest and plan.raw:
        found.update(k for k, row in _raw_recordings(db, sc, plan.raw, rest).items() if row.plays > 0)
    return found


# --- events ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EventRow:
    """One listening event with its provenance. ``local_day`` follows the day rule; ``duration_known`` is false when
    the source gave no duration (``played_ms`` 0); ``time_precision`` is ``second``, ``minute`` or ``day``."""

    id: uuid.UUID
    started_at: datetime
    ended_at: datetime | None
    played_ms: int
    duration_ms: int | None
    duration_known: bool
    counted: bool
    completed: bool
    skipped: bool
    track_id: uuid.UUID | None
    external_recording_id: uuid.UUID | None
    title_snapshot: str | None
    artist_snapshot: str | None
    album_snapshot: str | None
    source_key: str
    time_precision: str
    device_label: str | None
    context_type: str | None
    context_id: uuid.UUID | None
    local_day: date
    key: str


def _events(db: Session, sc: HistoryScope, where: str, params: dict[str, Any]) -> Iterator[EventRow]:
    filters, base = _raw_filters(sc)
    stmt = text(f"""SELECT le.id, le.started_at, le.ended_at, le.played_ms, le.duration_ms, le.duration_source,
  le.counted, le.completed, le.skipped, le.track_id, le.external_recording_id, le.title_snapshot, le.artist_snapshot,
  le.album_snapshot, {_SOURCE} AS source_key, le.time_precision, le.device_label, le.context_type, le.context_id,
  {LOCAL_DAY_SQL} AS local_day
FROM listening_events le
WHERE le.user_id = :user_id{where}{filters}
ORDER BY le.started_at, le.id""").execution_options(yield_per=1000)  # noqa: S608
    result = db.execute(stmt, {"user_id": sc.user_id, "tz": sc.tz, **base, **params})
    for r in result.mappings():
        ext = r["external_recording_id"] if r["track_id"] is None else None
        title = r["title_snapshot"] if r["track_id"] is None else None
        artist = r["artist_snapshot"] if r["track_id"] is None else None
        key = keys.recording_key(r["track_id"], ext, title, artist)
        if key in sc.exclusions.snapshot_keys:
            continue
        yield EventRow(r["id"], r["started_at"], r["ended_at"], int(r["played_ms"] or 0), r["duration_ms"],
                       r["duration_source"] != "unknown", bool(r["counted"]), bool(r["completed"]),
                       bool(r["skipped"]), r["track_id"], r["external_recording_id"], r["title_snapshot"],
                       r["artist_snapshot"], r["album_snapshot"], r["source_key"], r["time_precision"] or "second",
                       r["device_label"], r["context_type"], r["context_id"], r["local_day"], key)  # fmt: skip


def events(db: Session, sc: HistoryScope, start_dt: datetime, end_dt: datetime) -> Iterator[EventRow]:
    """The person's events with ``start_dt <= started_at < end_dt``, oldest first, sources and exclusions applied.
    Streamed (fetched 1,000 at a time): iterate it once, inside the transaction."""
    return _events(
        db, sc, " AND le.started_at >= :lo AND le.started_at < :hi", {"lo": start_dt, "hi": end_dt}
    )


def day_events(db: Session, sc: HistoryScope, first: date, last: date) -> Iterator[EventRow]:
    """The person's events whose local day lies in ``first``…``last`` (the day rule applied), oldest first."""
    lo, hi = event_bounds(first, last)
    return _events(db, sc, f" AND le.started_at >= :lo AND le.started_at < :hi AND {LOCAL_DAY_SQL} BETWEEN :first "
                           "AND :last", {"lo": lo, "hi": hi, "first": first, "last": last})  # fmt: skip


# --- artists, albums, genres ----------------------------------------------------------------------------------------


@dataclass
class EntityCount:
    """Plays of one artist, album or genre over a range (from the recordings credited to it)."""

    id: uuid.UUID
    plays: int = 0
    listened_ms: int = 0
    recordings: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None
    share: float = 0.0


@dataclass
class Ranked:
    """A ranked list: ``items`` (the requested page), ``total`` entities, ``hidden`` played library recordings the
    person's restrictions hide (left out), ``unmatched_plays`` plays of recordings not in the library (not
    attributed by name), ``diversity`` (genres only: normalized Shannon entropy)."""

    items: list[EntityCount]
    total: int
    hidden: int = 0
    unmatched_plays: int = 0
    diversity: float | None = None


def _visible(db: Session, sc: HistoryScope, track_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    """The library tracks among ``track_ids`` that exist and the person may see."""
    if not track_ids:
        return set()
    table = Track.__table__
    stmt: Select[Any] = select(table.c.id).where(in_values(table.c.id, list(track_ids)))
    if sc.restrictions.active:
        stmt = stmt.where(restrictions.track_clause(sc.restrictions, table))
    return set(db.scalars(stmt))


@dataclass(frozen=True)
class VisibleRows:
    """Recordings of a range split for :func:`artists`, :func:`albums` and :func:`genres`: the library tracks the
    person may see (by track id), how many they may not (``hidden``) and the plays of unmatched recordings."""

    tracks: dict[uuid.UUID, RecordingRow]
    hidden: int
    unmatched_plays: int


def visible_rows(db: Session, sc: HistoryScope, rows: Sequence[RecordingRow]) -> VisibleRows:
    """Split ``rows`` once when several of :func:`artists`, :func:`albums` and :func:`genres` rank the same range
    (pass the result as their ``rows``)."""
    tracks = {r.track_id: r for r in rows if r.track_id is not None}
    unmatched = sum(r.plays for r in rows if r.track_id is None)
    visible = _visible(db, sc, list(tracks))
    return VisibleRows(
        {t: r for t, r in tracks.items() if t in visible}, len(tracks) - len(visible), unmatched
    )


def _track_rows(
    db: Session, sc: HistoryScope, start: date, end: date, rows: Sequence[RecordingRow] | VisibleRows | None
) -> tuple[dict[uuid.UUID, RecordingRow], int, int]:
    """(visible played library recordings by track id, hidden count, unmatched plays)."""
    split = rows if isinstance(rows, VisibleRows) else visible_rows(
        db, sc, rows if rows is not None else recordings(db, sc, start, end))  # fmt: skip
    return split.tracks, split.hidden, split.unmatched_plays


def _rank(
    groups: dict[uuid.UUID, list[RecordingRow]], *, limit: int | None, offset: int
) -> list[EntityCount]:
    items = []
    for entity, members in groups.items():
        count = EntityCount(entity)
        for r in members:
            count.plays += r.plays
            count.listened_ms += r.listened_ms
            count.recordings += 1 if r.plays > 0 else 0
            if r.first_at is not None and (count.first_at is None or r.first_at < count.first_at):
                count.first_at = r.first_at
            if r.last_at is not None and (count.last_at is None or r.last_at > count.last_at):
                count.last_at = r.last_at
        if count.plays > 0:
            items.append(count)
    total = sum(i.plays for i in items)
    for i in items:
        i.share = round(i.plays / total, 4) if total else 0.0
    items.sort(key=lambda i: (-i.plays, -i.listened_ms, str(i.id)))
    return items[offset : offset + limit] if limit is not None else items[offset:]


def artists(db: Session, sc: HistoryScope, start: date, end: date, *, limit: int | None = 50, offset: int = 0,
            rows: Sequence[RecordingRow] | VisibleRows | None = None) -> Ranked:  # fmt: skip
    """Artists by plays over ``start``…``end``, credited through ``statistics.credited_artists`` (a duet counts for
    both performers, an edit for the original performers). ``rows``: recordings already read for the range (or
    their :func:`visible_rows`)."""
    from sonara.services import statistics

    tracks, hidden, unmatched = _track_rows(db, sc, start, end, rows)
    groups: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    if tracks:
        table = Track.__table__
        credited = statistics.credited_artists(select(table.c.id).where(in_values(table.c.id, list(tracks))))
        for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()):
            groups[artist_id].append(tracks[track_id])
    all_items = _rank(groups, limit=None, offset=0)
    page = all_items[offset : offset + limit] if limit is not None else all_items[offset:]
    return Ranked(page, len(all_items), hidden, unmatched)


def albums(db: Session, sc: HistoryScope, start: date, end: date, *, limit: int | None = 50, offset: int = 0,
           rows: Sequence[RecordingRow] | VisibleRows | None = None) -> Ranked:  # fmt: skip
    """Albums by plays over ``start``…``end`` (a recording counts for its album)."""
    tracks, hidden, unmatched = _track_rows(db, sc, start, end, rows)
    groups: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    if tracks:
        table = Track.__table__
        stmt = select(table.c.id, table.c.album_id).where(in_values(table.c.id, list(tracks)),
                                                          table.c.album_id.isnot(None))  # fmt: skip
        for track_id, album_id in db.execute(stmt):
            groups[album_id].append(tracks[track_id])
    all_items = _rank(groups, limit=None, offset=0)
    page = all_items[offset : offset + limit] if limit is not None else all_items[offset:]
    return Ranked(page, len(all_items), hidden, unmatched)


def genres(db: Session, sc: HistoryScope, start: date, end: date, *, limit: int | None = 50, offset: int = 0,
           rows: Sequence[RecordingRow] | VisibleRows | None = None) -> Ranked:  # fmt: skip
    """Genres by plays over ``start``…``end`` (a recording counts for each of its effective genres:
    ``statistics.effective_genres``), with the genre diversity."""
    from sonara.services import statistics

    tracks, hidden, unmatched = _track_rows(db, sc, start, end, rows)
    groups: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    if tracks:
        table = Track.__table__
        effective = statistics.effective_genres(select(table.c.id).where(in_values(table.c.id, list(tracks))))
        for track_id, genre_id in db.execute(select(effective.c.track_id, effective.c.genre_id)):
            groups[genre_id].append(tracks[track_id])
    all_items = _rank(groups, limit=None, offset=0)
    page = all_items[offset : offset + limit] if limit is not None else all_items[offset:]
    return Ranked(page, len(all_items), hidden, unmatched, statistics.diversity([i.plays for i in all_items]))


# --- imported totals ------------------------------------------------------------------------------------------------


@dataclass
class AggregateSummary:
    """Imported play counts (totals without dates, ``imported_play_statistics``): never part of a period's numbers.
    ``sources``: per source key ``{source_key, plays, recordings, as_of_first, as_of_last, first_played,
    last_played}`` (``first_played``/``last_played`` only where the source said)."""

    plays: int = 0
    recordings: int = 0
    sources: list[dict[str, Any]] = field(default_factory=list)


def aggregates_only(db: Session, sc: HistoryScope) -> AggregateSummary:
    """The person's imported totals, by source (sources applied; Time Machine never spreads them over days)."""
    if not sc.sources.imported:
        return AggregateSummary()
    ips = ImportedPlayStatistic
    stmt = (select(ips.source_id, func.sum(ips.play_count), func.count(), func.min(ips.as_of), func.max(ips.as_of),
                   func.min(ips.first_played_at), func.max(ips.last_played_at))
            .where(ips.user_id == sc.user_id, ips.play_count > 0).group_by(ips.source_id))  # fmt: skip
    out = AggregateSummary()
    for source_id, plays, count, as_of_first, as_of_last, first_played, last_played in db.execute(stmt):
        key = str(source_id)
        if not sc.sources.allows(key):
            continue
        out.plays += int(plays or 0)
        out.recordings += int(count or 0)
        out.sources.append({"source_key": key, "plays": int(plays or 0), "recordings": int(count or 0),
                            "as_of_first": as_of_first, "as_of_last": as_of_last, "first_played": first_played,
                            "last_played": last_played})  # fmt: skip
    out.sources.sort(key=lambda s: s["source_key"])
    return out


def with_today(sc: HistoryScope, today: date) -> HistoryScope:
    """The same scope with another local "today" (tests and the daily job)."""
    return replace(sc, today=today)
