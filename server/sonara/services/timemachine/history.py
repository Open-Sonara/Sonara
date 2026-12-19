"""Reading a person's listening history: the only way Time Machine, Statistics, Rewind and Insights read
``listening_events`` and ``imported_play_statistics`` for a period.

Every reader takes a :class:`HistoryScope` (:func:`scope`, :func:`statistics_scope`): the person, their preference time
zone, the sources that count (an imported-history scope and ``excluded_source_ids``), their exclusions (Time Machine's
own: only in its scope) and which months are aggregated. A month is read from the rollups (``timemachine_days``,
``timemachine_months``, ``listening_hours``, ``listening_sessions``) only when it's aggregated: before the watermark ``timemachine_state.complete_through``, not dirty, built in the person's current
time zone and with the current algorithm. Every other month, and the part of a month a range only touches, is read
from raw events within bounded ranges. So answers are the same whichever way they're read; they only get faster as
the ``aggregate`` job catches up.

Plays that are no longer kept one by one (``sealing.py``) are in sealed rows of the same rollups. They count in every
read, also where the rest of a month comes from raw events (:func:`_sealed_grouped`): per day exactly, for each recording,
artist, album, genre and source; per hour, device, list and quality in all, but not per recording. :func:`events` and what
lists single plays doesn't have them; :attr:`HistoryScope.sealed_before` says until when that is.

What an event counts as (a play, a skip, a completed play) is in ``counting.py``, for rollups and raw reads alike. A
read can be narrowed (:class:`Only`) to some recordings, devices, contexts, sources of plays, qualities or networks.

Rules (contracts.md): a play's local day is ``(started_at AT TIME ZONE tz)::date`` except for day-precision events,
which keep their stored date (``started_at`` is midnight UTC); listening time counts known durations only (events
whose source gave none have ``played_ms`` 0 and count in ``unknown_duration``); imported totals
(``imported_play_statistics``) are never in period reads (:func:`aggregates_only` is their only reader here). Reads
return the person's own data whatever their library restrictions (totals stay theirs); lists that name library
tracks, albums or artists leave restricted ones out and count them (``hidden``).
"""

from __future__ import annotations

import hashlib
import heapq
import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import Select, func, select, text
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    ExternalRecording,
    Genre,
    ImportedPlayStatistic,
    TimeMachineDirty,
    TimeMachineState,
    Track,
    User,
)
from sonara.services import imported_history, restrictions
from sonara.services.library.text import search_key
from sonara.services.timemachine import counting, keys, preferences, registry
from sonara.services.timemachine.counting import COUNT_NAMES, LOCAL_DAY_SQL, NO_HOUR
from sonara.services.timemachine.exclusions import ExclusionSet, list_for

__all__ = [
    "COUNT_NAMES",
    "EPOCH",
    "GROUPS",
    "LOCAL_DAY_SQL",
    "NO_HOUR",
    "AggregateSummary",
    "Counts",
    "DayRepeat",
    "DayTotals",
    "EntityCount",
    "EventRow",
    "Group",
    "HistoryScope",
    "LeftOut",
    "MonthRow",
    "Only",
    "Ranked",
    "RecordingRow",
    "SourceFilter",
    "Streaks",
    "Totals",
    "VisibleRows",
    "aggregates_only",
    "albums",
    "artists",
    "count_days",
    "day_events",
    "days",
    "days_in",
    "ensure",
    "event_bounds",
    "events",
    "first_last",
    "genres",
    "hours",
    "in_order",
    "in_utc",
    "in_zone",
    "local_day",
    "merge_spans",
    "month_end",
    "month_start",
    "months",
    "months_between",
    "most_in_a_day",
    "played_before",
    "played_on",
    "raw_filters",
    "recording_count",
    "recording_months",
    "recording_totals",
    "recordings",
    "scope",
    "sessions",
    "statistics_scope",
    "streaks",
    "streaks_of",
    "totals",
    "unique_days",
    "visible_rows",
    "visible_tracks",
    "with_today",
]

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


def in_utc(at: datetime) -> datetime:
    """A moment as the database gave it (in its own time zone), in UTC: Python compares and adds up moments of one zone
    by the clock on the wall, which goes wrong in the hour a clock is set back."""
    return at if at.tzinfo is UTC else at.astimezone(UTC)


def _moment(at: datetime | None) -> datetime | None:
    return None if at is None else in_utc(at)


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
class LeftOut:
    """Plays that are left out one by one, whatever they are of: what other people see (Phase 43,
    ``services/insights/outside.py``) has none of private sessions, none started from ``playlists`` and none of recordings
    that aren't in the library. No rollup tells them apart, so whoever makes such a scope puts the months that hold one
    into ``HistoryScope.dirty``: those are read from the plays. ``key`` names all of it (and the scope's exclusions) in
    cache keys.

    Plays that are only left as sums (``sealing.py``) can't be told apart any more: of those, a day with a private session
    is left out whole, and with ``playlists`` a day with plays started from any (:func:`_sealed_unknown`). Of the others only
    the day is told, not the hour, the device or the list: on days with something left out those aren't known, and that
    would show on which."""

    key: str
    playlists: frozenset[uuid.UUID] = frozenset()

    def sql(self) -> tuple[str, dict[str, Any]]:
        out = (" AND le.track_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM private_sessions ps"
               " WHERE ps.user_id = le.user_id AND ps.started_at <= le.started_at AND ps.ends_at > le.started_at)")  # fmt: skip
        if not self.playlists:
            return out, {}
        out += (" AND NOT (coalesce(le.context_type, '') = 'playlist' AND coalesce(le.context_id = ANY(:lo_lists), false))"
                " AND NOT (coalesce(le.source_kind, '') = 'playlist' AND coalesce(le.source_ref = ANY(:lo_refs), false))")  # fmt: skip
        ids = sorted(self.playlists, key=str)
        return out, {"lo_lists": ids, "lo_refs": [str(i) for i in ids]}


@dataclass(frozen=True)
class HistoryScope:
    """What one person's reads see (see the module docstring). ``today`` is their local date; ``imported`` names the
    imported-history scope; ``session_gap_min`` and ``sessions_through`` say which sessions are stored."""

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
    imported: str = "timemachine"
    session_gap_min: int | None = None
    sessions_through: date | None = None
    sealed_before: date | None = None  # single plays of the days before aren't kept (``sealing.py``)
    left_out: LeftOut | None = None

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
        left_out = f":{self.left_out.key}" if self.left_out is not None else ""
        return (
            f"{self.user_id}:{self.tz}:{self.data_version}:{registry.ALGORITHM_VERSIONS['aggregate']}:"
            f"{through}:{dirty}{left_out}"
        )


def ensure(db: Session, user: User) -> None:
    """Make sure the person's rollups exist and follow the current algorithm, else queue their build. :func:`scope` does
    it unless told not to; call it before opening a read-only transaction and pass ``ensure=False`` there."""
    from sonara.services.timemachine import aggregates

    aggregates.follow(db, user)


def scope(
    db: Session,
    user: User,
    *,
    ensure: bool = True,
    now: datetime | None = None,
    imported: imported_history.Scope = "timemachine",
) -> HistoryScope:
    """The person's history scope. With ``ensure`` (the default) a first use creates their state row and queues the
    first rollup build (``aggregates.ensure_state``); reads work from raw events meanwhile. ``imported``: which of
    their imported-history switches applies. Time Machine's exclusions belong to Time Machine: the other scopes don't
    have them, so Statistics, Rewind and Insights agree."""
    tz = preferences.zone_name(db, user)
    if ensure:
        _ensure(db, user)
    state = db.get(TimeMachineState, user.id)
    prefs = imported_history.get(db, user)
    sources = SourceFilter(imported=prefs.includes(imported),
                           excluded=frozenset(str(s) for s in prefs.excluded_source_ids))  # fmt: skip
    usable = (state is not None and state.tz == tz
              and state.algorithm_version == registry.ALGORITHM_VERSIONS["aggregate"])  # fmt: skip
    dirty: frozenset[date] = frozenset()
    if usable:
        dirty = frozenset(
            db.scalars(select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user.id))
        )
    today = (now or utcnow()).astimezone(ZoneInfo(tz)).date()
    stored = usable and state is not None and state.complete_through is not None
    return HistoryScope(user_id=user.id, tz=tz, today=today, sources=sources,
                        exclusions=list_for(db, user) if imported == "timemachine" else ExclusionSet(),
                        complete_through=state.complete_through if usable and state is not None else None,
                        dirty=dirty, data_version=state.data_version if state is not None else 0,
                        status=state.status if state is not None else "empty",
                        restrictions=restrictions.of(user), imported=imported,
                        session_gap_min=state.session_gap_min if stored and state is not None else None,
                        sessions_through=state.sessions_through if stored and state is not None else None,
                        sealed_before=state.sealed_before if state is not None else None)  # fmt: skip


_ensure = ensure


def statistics_scope(
    db: Session,
    user: User,
    *,
    ensure: bool = True,
    now: datetime | None = None,
    imported: imported_history.Scope = "statistics",
) -> HistoryScope:
    """:func:`scope` as Statistics and Insights count: their imported-history switch, without Time Machine's
    exclusions."""
    return scope(db, user, ensure=ensure, now=now, imported=imported)


def in_zone(sc: HistoryScope, tz: str, *, now: datetime | None = None) -> HistoryScope:
    """The same scope with the days of another time zone: everything is read from raw events then (the rollups hold the
    days of the person's own zone; plays that are only there keep those). For ``/stats?tz=`` of people who never saved a
    zone."""
    if tz == sc.tz:
        return sc
    today = (now or utcnow()).astimezone(ZoneInfo(tz)).date()
    return replace(sc, tz=tz, today=today, complete_through=None, dirty=frozenset(), session_gap_min=None,
                   sessions_through=None)  # fmt: skip


# --- plans: which parts come from rollups, which from raw events -----------------------------------------------------


@dataclass
class _Plan:
    rollup_months: list[date] = field(default_factory=list)  # whole months from the recording rollups
    rollup_days: list[tuple[date, date]] = field(default_factory=list)  # day spans from the day rollups
    raw: list[tuple[date, date]] = field(default_factory=list)  # day spans from raw events (merged)


def merge_spans(spans: Iterable[tuple[date, date]]) -> list[tuple[date, date]]:
    """Overlapping and adjoining spans of days joined, oldest first."""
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
    plan.rollup_days = merge_spans(days)
    plan.raw = merge_spans(raw)
    return plan


# --- narrowing a read ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Only:
    """Narrows a read to some plays (None: any): recording ``keys``, and what a play says about itself: ``clients``
    (``counting.py``: ``d:<device id>``, ``l:<label>``, ``c:<client>``), ``contexts`` (the kind of list it was queued
    from), ``source_kinds`` (what started it), ``qualities`` and ``networks``. ``""`` stands for "not recorded".
    ``hours`` are local hours of the day (0 to 23; plays known only to the day are in none).
    Everything but the keys is answered from ``listening_hours`` for aggregated months; with keys, a read goes through
    the index on (person, track, start)."""

    keys: Collection[str] | None = None
    clients: Collection[str] | None = None
    contexts: Collection[str] | None = None
    source_kinds: Collection[str] | None = None
    qualities: Collection[str] | None = None
    networks: Collection[str] | None = None
    hours: Collection[int] | None = None

    @property
    def empty(self) -> bool:
        return self.keys is None and not self.dimensions

    @property
    def dimensions(self) -> dict[str, list[Any]]:
        """The conditions on what a play says about itself, by column (:data:`counting.DIMENSIONS` and the hour)."""
        found: Iterable[tuple[str, Collection[Any] | None]] = zip(
            (*counting.DIMENSIONS, "hour"),
            (self.clients, self.contexts, self.source_kinds, self.qualities, self.networks, self.hours), strict=True)  # fmt: skip
        return {column: sorted(values) for column, values in found if values is not None}

    def sql(self, table: str) -> tuple[str, dict[str, Any]]:
        """The same as SQL over ``table``'s columns (the events of :data:`counting.EVENT_SQL`, or the hours)."""
        parts, params = [], {}
        for column, values in self.dimensions.items():
            kind = "int" if column == "hour" else "text"
            parts.append(f" AND {table}.{column} = ANY(CAST(:on_{column} AS {kind}[]))")
            params[f"on_{column}"] = values
        return "".join(parts), params


# What a read can be grouped by, over the events or the hours ``{t}``. ``hour`` is -1 when only the day is known;
# ``weekday`` is ISO (1 Monday to 7 Sunday).
GROUPS: dict[str, str] = {
    "day": "{t}.day",
    "month": "date_trunc('month', {t}.day)::date",
    "year": "extract(year FROM {t}.day)::int",
    "weekday": "extract(isodow FROM {t}.day)::int",
    "hour": "{t}.hour",
    "source_key": "{t}.source_key",
    **{name: f"{{t}}.{name}" for name in counting.DIMENSIONS},
}


def _group_sql(by: Sequence[str], table: str) -> list[str]:
    unknown = [name for name in by if name not in GROUPS]
    if unknown:
        raise ValueError(f"can't group listening by {', '.join(unknown)}")
    return [GROUPS[name].format(t=table) for name in by]


# --- counters -------------------------------------------------------------------------------------------------------


def _rate(part: int, whole: int) -> float | None:
    return round(min(part / whole, 1.0), 4) if whole > 0 else None


@dataclass(kw_only=True)
class Counts:
    """What a group of events adds up to (``counting.py`` says what each is)."""

    events: int = 0
    plays: int = 0
    listened_ms: int = 0
    unknown_duration: int = 0
    completed: int = 0
    skipped: int = 0
    day_precision: int = 0
    minute_precision: int = 0
    unmatched: int = 0
    known_outcome: int = 0
    known_plays: int = 0
    wall_ms: int = 0
    wall_events: int = 0
    covered_ms: int = 0
    covered_events: int = 0
    equivalent_milli: int = 0
    unknown_plays: int = 0
    estimate_ms: int = 0

    def add(self, counts: dict[str, int], sign: int = 1) -> None:
        mine = vars(self)  # a lifetime adds up 18 counters of every day it has: not through setattr
        for name, value in counts.items():
            mine[name] += sign * value

    def counts(self) -> dict[str, int]:
        mine = vars(self)
        return {name: mine[name] for name in COUNT_NAMES}

    @property
    def completion_rate(self) -> float | None:
        """Completed plays among the plays whose outcome is known (None: none is)."""
        return _rate(self.completed, self.known_plays)

    @property
    def skip_rate(self) -> float | None:
        """Skips among the starts whose outcome is known (None: none is)."""
        return _rate(self.skipped, self.known_outcome)

    @property
    def partial(self) -> int:
        """Plays that are known to have ended before 90 % of the track."""
        return max(0, self.known_plays - self.completed)

    @property
    def equivalent_plays(self) -> float | None:
        """Full plays' worth of music heard, for plays that recorded the parts heard (None: none did)."""
        return round(self.equivalent_milli / 1000, 3) if self.covered_events else None


# --- raw events -----------------------------------------------------------------------------------------------------

_DETAIL = ("e.track_id", "e.ext_id", "e.title_s", "e.artist_s", "e.album_s")
_COUNT_NAMES = COUNT_NAMES


def _range_sql(sc: HistoryScope, column: str, prefix: str) -> tuple[str, dict[str, Any]]:
    parts, params = [], {}
    for i, (a, b) in enumerate(sc.exclusions.ranges):
        parts.append(f" AND NOT ({column} BETWEEN :{prefix}a{i} AND :{prefix}b{i})")
        params[f"{prefix}a{i}"], params[f"{prefix}b{i}"] = a, b
    return "".join(parts), params


def raw_filters(sc: HistoryScope, *, recordings: bool = True) -> tuple[str, dict[str, Any]]:
    """Sources, excluded date ranges, single plays left out and (with ``recordings``) excluded tracks and reference
    recordings."""
    sql, params = sc.sources.raw_sql()
    ranges, more = _range_sql(sc, LOCAL_DAY_SQL, "rx")
    sql += ranges
    params.update(more)
    if sc.left_out is not None:
        left_out, more = sc.left_out.sql()
        sql += left_out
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
    by: tuple[Any, ...]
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
    played_on: tuple[date, ...] = ()


def _raw_grouped(
    db: Session,
    sc: HistoryScope,
    spans: Sequence[tuple[date, date]],
    *,
    by: Sequence[str] = (),
    detail: bool,
    only: Only | None = None,
    where: str = "",
    params: dict[str, Any] | None = None,
    exclude_recordings: bool = True,
    played_on: bool = False,
    sealed: bool = True,
    names: tuple[str, ...] = COUNT_NAMES,
) -> list[_RawGroup]:
    """Raw events of ``spans`` (local days) grouped by ``by`` (:data:`GROUPS`) and source (and, with ``detail``, by
    recording), narrowed by ``only``. Excluded recordings are left out (``exclude_recordings``): tracks and references
    in SQL, snapshot keys here. ``played_on``: also the local days with a play. ``sealed``: also the plays of these days
    that aren't kept one by one. ``names``: the counters that are needed (some take the events' JSON apart). Rows of
    different spans may share a group: callers add them up."""
    if not spans:
        return []
    only = only or Only()
    summed = (
        _sealed_grouped(db, sc, spans, by=by, detail=detail, only=only, played_on=played_on) if sealed else []
    )
    narrowed, narrow_params = _key_where(only.keys)
    wanted = set(only.keys) if only.keys is not None else None
    # snapshot keys can't be made in SQL: they're told apart here
    detail = detail or bool(exclude_recordings and sc.exclusions.snapshot_keys) or wanted is not None
    out: list[_RawGroup] = []
    filters, base = raw_filters(sc, recordings=exclude_recordings)
    dims, dim_params = only.sql("e")
    group = [*_group_sql(by, "e"), "e.source_key", *(_DETAIL if detail else ())]
    extra = ", array_agg(DISTINCT e.day) FILTER (WHERE e.play) AS played_on" if played_on else ""
    head, at = len(by), len(by) + 1
    for first, last in spans:
        lo, hi = event_bounds(first, last)
        stmt = text(f"""SELECT {", ".join(group)}, {counting.counts_sql(names)},
  min(e.started_at) FILTER (WHERE e.play) AS first_at, max(e.started_at) FILTER (WHERE e.play) AS last_at{extra}
FROM (SELECT {counting.EVENT_SQL}
  FROM listening_events le
  WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi{filters}{narrowed}{where}) e
WHERE e.day BETWEEN :first AND :last{dims}
GROUP BY {", ".join(str(n + 1) for n in range(len(group)))}""")  # noqa: S608 - fixed SQL, values are bound
        bound = {"user_id": sc.user_id, "tz": sc.tz, "lo": lo, "hi": hi, "first": first, "last": last, **base,
                 **narrow_params, **dim_params, **(params or {})}  # fmt: skip
        for row in db.execute(stmt, bound).all():
            rest = at + (len(_DETAIL) if detail else 0)
            counts = {name: int(row[rest + i] or 0) for i, name in enumerate(names)}
            key = None
            track_id = ext_id = None
            title = artist = album = None
            if detail:
                track_id, ext_id, title, artist, album = row[at:rest]
                key = keys.recording_key(track_id, ext_id, title, artist)
                if exclude_recordings and key in sc.exclusions.snapshot_keys:
                    continue
                if wanted is not None and key not in wanted:
                    continue
            tail = rest + len(names)
            out.append(_RawGroup(tuple(row[:head]), row[head], key, track_id, ext_id, title, artist, album, counts,
                                 _moment(row[tail]), _moment(row[tail + 1]),
                                 tuple(row[tail + 2] or ()) if played_on else ()))  # fmt: skip
    return out + summed


# --- plays that aren't kept one by one ------------------------------------------------------------------------------

_BY_DAY = frozenset(
    {"day", "month", "year", "weekday", "source_key"}
)  # what a recording's sealed plays are known by
_NOT_KNOWN = ", ".join(f"''::text AS {name}" for name in counting.DIMENSIONS)
_SEALED_COUNTS = ", ".join(f"{name} bigint" for name in COUNT_NAMES)


def _sealed_grouped(
    db: Session,
    sc: HistoryScope,
    spans: Sequence[tuple[date, date]],
    *,
    by: Sequence[str] = (),
    detail: bool,
    only: Only,
    played_on: bool = False,
) -> list[_RawGroup]:
    """What :func:`_raw_grouped` would give for plays that are only left in sealed rows. A recording's plays are known per
    day: its hour, device, list and quality are "not known" (hour -1, ``""``). Without recordings they come from the hours,
    except on days with an excluded recording: what is left of those is known per day too."""
    if sc.sealed_before is None:
        return []
    edge = sc.sealed_before - timedelta(days=1)
    spans = [(a, min(b, edge)) for a, b in spans if a <= edge]
    if spans and sc.left_out is not None:
        spans = _without(spans, _sealed_unknown(db, sc, edge))
    if not spans:
        return []
    excluded = sc.exclusions.recording_keys if sc.exclusions.recordings else None
    by_hour = bool(only.dimensions) or not set(by) <= _BY_DAY
    if detail or only.keys is not None or sc.left_out is not None or (excluded and not by_hour):
        return _sealed_recordings(db, sc, spans, by=by, only=only, played_on=played_on)
    lost: list[date] = []
    if excluded:
        lost = [
            day
            for day in db.scalars(
                text("""SELECT DISTINCT m.month + (d::int - 1)
FROM timemachine_months m CROSS JOIN LATERAL jsonb_object_keys(m.by_day) d
WHERE m.user_id = :user_id AND m.sealed AND m.recording_key = ANY(:keys)"""),
                {"user_id": sc.user_id, "keys": sorted(excluded)},
            )
            if any(a <= day <= b for a, b in spans)
        ]
    rows = _hour_rollups(db, sc, spans, (*by, "source_key"), only, sealed=True, without=lost)
    out = [
        _RawGroup(key[:-1], key[-1], None, None, None, None, None, None, counts, None, None)
        for key, counts in rows
    ]
    if lost:
        out += _sealed_recordings(db, sc, merge_spans((d, d) for d in lost), by=by, only=only)
    return out


def private_days(db: Session, user_id: uuid.UUID, tz: str, last: date) -> set[date]:
    """The local days up to ``last`` on which a private session was on."""
    zone = ZoneInfo(tz)
    days: set[date] = set()
    for start, stop in db.execute(text("SELECT started_at, ends_at FROM private_sessions WHERE user_id = :user_id"),
                                  {"user_id": user_id}):  # fmt: skip
        day, until = start.astimezone(zone).date(), min(stop.astimezone(zone).date(), last)
        while day <= until:
            days.add(day)
            day += timedelta(days=1)
    return days


def _sealed_unknown(db: Session, sc: HistoryScope, edge: date) -> set[date]:
    """The days up to ``edge`` whose sealed plays may be some that ``sc.left_out`` leaves out, without saying which."""
    assert sc.left_out is not None
    days = private_days(db, sc.user_id, sc.tz, edge)
    if sc.left_out.playlists:
        days.update(db.scalars(text("SELECT DISTINCT day FROM listening_hours WHERE user_id = :user_id AND sealed "
                                    "AND (context_type = 'playlist' OR source_kind = 'playlist')"), {"user_id": sc.user_id}))  # fmt: skip
    return days


def _without(spans: Sequence[tuple[date, date]], days: Collection[date]) -> list[tuple[date, date]]:
    out = []
    for a, b in spans:
        for day in sorted(d for d in days if a <= d <= b):
            if a < day:
                out.append((a, day - timedelta(days=1)))
            a = day + timedelta(days=1)
        if a <= b:
            out.append((a, b))
    return out


def _sealed_recordings(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]], *, by: Sequence[str],
                       only: Only, played_on: bool = False) -> list[_RawGroup]:  # fmt: skip
    """The sealed recording rows' days (``by_day``) in ``spans``. Of a recording's first and last play of the month the
    moment is known, of the others only the day: its start stands for them."""
    src, params = sc.sources.rollup_sql("m.source_key")
    where = src
    if sc.exclusions.recording_keys:
        where += " AND NOT (m.recording_key = ANY(:ex_keys))"
        params["ex_keys"] = sorted(sc.exclusions.recording_keys)
    if sc.left_out is not None:
        where += " AND m.track_id IS NOT NULL"
    if only.keys is not None:
        where += " AND m.recording_key = ANY(:only_keys)"
        params["only_keys"] = list(only.keys)
    inside, bound = _months_sql(m for a, b in spans for m in months_between(a, b))
    days_, more = _spans_sql(sc, spans)
    dims, dim_params = only.sql("e")
    group = [*_group_sql(by, "e"), "e.source_key", "e.recording_key", "e.track_id", "e.ext_id", "e.title", "e.artist",
             "e.album"]  # fmt: skip
    start = "(d.day::timestamp AT TIME ZONE :tz)"
    stmt = text(f"""SELECT {", ".join(group)}, {", ".join(f"coalesce(sum(e.{n}), 0)::bigint" for n in COUNT_NAMES)},
  min(e.first_at) FILTER (WHERE e.plays > 0), max(e.last_at) FILTER (WHERE e.plays > 0),
  array_agg(DISTINCT e.day) FILTER (WHERE e.plays > 0)
FROM (SELECT m.source_key, m.recording_key, m.track_id, m.external_recording_id AS ext_id, m.title, m.artist, m.album,
    d.day, {NO_HOUR} AS hour, {_NOT_KNOWN}, c.*,
    CASE WHEN m.day_mask & -m.day_mask = 1 << (d.n - 1) THEN m.first_at ELSE {start} END AS first_at,
    CASE WHEN m.day_mask >> d.n = 0 THEN m.last_at ELSE {start} END AS last_at
  FROM timemachine_months m
  CROSS JOIN LATERAL (SELECT key::int AS n, m.month + (key::int - 1) AS day, value FROM jsonb_each(m.by_day)) d
  CROSS JOIN LATERAL jsonb_to_record(d.value) AS c({_SEALED_COUNTS})
  WHERE m.user_id = :user_id AND m.sealed{inside.replace("month BETWEEN", "m.month BETWEEN")}{where}) e
WHERE true{days_}{dims}
GROUP BY {", ".join(str(n + 1) for n in range(len(group)))}""")  # noqa: S608 - fixed SQL, values are bound
    out = []
    head = len(by)
    for row in db.execute(
        stmt, {"user_id": sc.user_id, "tz": sc.tz, **params, **bound, **more, **dim_params}
    ):
        source, key, track_id, ext_id, title, artist, album = row[head : head + 7]
        counts = {name: int(row[head + 7 + i] or 0) for i, name in enumerate(COUNT_NAMES)}
        first_at, last_at, played = row[head + 7 + len(COUNT_NAMES) :]
        out.append(_RawGroup(tuple(row[:head]), source, key, track_id, ext_id, title, artist, album, counts,
                             _moment(first_at), _moment(last_at), tuple(played or ()) if played_on else ()))  # fmt: skip
    return out


# --- day totals -----------------------------------------------------------------------------------------------------


@dataclass
class DayTotals(Counts):
    """One local day and source: ``plays`` (counted events), ``listened_ms`` (known durations), and the rest."""

    day: date
    source_key: str


def _apart(sc: HistoryScope) -> bool:
    """Excluded recordings are taken away from the rollups' days by reading their raw events. Sealed days have none: they
    are read recording by recording instead (:func:`_sealed_grouped`), and so are all of them for other people."""
    return sc.sealed_before is not None and (bool(sc.exclusions.recordings) or sc.left_out is not None)


def _day_rollups(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]]) -> list[tuple[Any, ...]]:
    if not spans:
        return []
    src, params = sc.sources.rollup_sql()
    where, more = _spans_sql(sc, spans)
    if _apart(sc):
        where += " AND NOT sealed"
    stmt = text(f"""SELECT day, source_key, {", ".join(COUNT_NAMES)}
FROM timemachine_days WHERE user_id = :user_id{where}{src}""")  # noqa: S608 - fixed SQL, values are bound
    return list(db.execute(stmt, {"user_id": sc.user_id, **params, **more}).all())


def _spans_sql(sc: HistoryScope, spans: Sequence[tuple[date, date]]) -> tuple[str, dict[str, Any]]:
    """Conditions on a rollup's ``day``: inside ``spans`` and outside the excluded ranges."""
    ranges, params = _range_sql(sc, "day", "rd")
    parts = []
    for i, (a, b) in enumerate(spans):
        parts.append(f"day BETWEEN :da{i} AND :db{i}")
        params[f"da{i}"], params[f"db{i}"] = a, b
    return f" AND ({' OR '.join(parts)}){ranges}", params


def _hour_counts(names: Iterable[str]) -> str:
    return ", ".join("sum(CASE WHEN h.hour = -1 THEN h.events ELSE 0 END)" if name == "day_precision"
                     else f"sum(h.{name})::bigint" for name in names)  # fmt: skip


def _hour_rollups(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]], by: Sequence[str], only: Only, *,
                  sealed: bool | None = None, without: Sequence[date] = (), names: tuple[str, ...] = COUNT_NAMES
                  ) -> list[tuple[tuple[Any, ...], dict[str, int]]]:  # fmt: skip
    """``listening_hours`` of ``spans`` grouped by ``by``, narrowed by what plays say about themselves. ``sealed``: only
    rows that are (not) sealed; ``without``: days left out."""
    if not spans:
        return []
    src, params = sc.sources.rollup_sql()
    where, more = _spans_sql(sc, spans)
    if sealed is not None:
        where += " AND sealed" if sealed else " AND NOT sealed"
    if without:
        where += " AND NOT (day = ANY(:without))"
        params["without"] = list(without)
    dims, dim_params = only.sql("h")
    group = _group_sql(by, "h")
    stmt = text(f"""SELECT {"".join(g + ", " for g in group)}{_hour_counts(names)}
FROM listening_hours h WHERE h.user_id = :user_id{where}{src}{dims}
{"GROUP BY " + ", ".join(str(n + 1) for n in range(len(group))) if group else ""}""")  # noqa: S608 - fixed SQL
    out = []
    for row in db.execute(stmt, {"user_id": sc.user_id, **params, **more, **dim_params}):
        counts = {name: int(v or 0) for name, v in zip(names, row[len(by) :], strict=True)}
        out.append((tuple(row[: len(by)]), counts))
    return out


def _excluded_in_rollups(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]], by: Sequence[str],
                         only: Only | None = None) -> list[_RawGroup]:  # fmt: skip
    """The excluded recordings' plays inside aggregated spans (to take away from day and hour rollups): read raw, only
    in the months whose recording rollups hold an excluded key."""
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
    cuts = merge_spans(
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
    rows = _raw_grouped(db, sc, cuts, by=by, detail=True, only=only, where=f" AND ({' OR '.join(match)})",
                        params=extra, exclude_recordings=False, sealed=False)  # fmt: skip
    return [r for r in rows if r.key is not None and ex.excludes_key(r.key)]


def _narrow(sc: HistoryScope, only: Only | None, start: date, end: date) -> tuple[Only | None, _Plan]:
    """How a read by day goes: from the rollups where months are aggregated; with recording keys, from raw events
    (no rollup holds a recording's days' counts)."""
    if only is not None and only.empty:
        only = None
    if only is not None and only.keys is not None:
        return only, _Plan(raw=[(start, end)])
    return only, _plan(sc, start, end, grain="day")


def days(
    db: Session, sc: HistoryScope, start: date, end: date, *, only: Only | None = None
) -> list[DayTotals]:
    """Per local day and source: counts of the person's events from ``start`` to ``end`` (inclusive), sources and
    exclusions applied, narrowed by ``only``. Days without events are left out. Sorted by day, then source."""
    if end < start:
        return []
    only, plan = _narrow(sc, only, start, end)
    totals: dict[tuple[date, str], DayTotals] = {}

    def slot(day: date, source: str) -> DayTotals:
        found = totals.get((day, source))
        if found is None:
            found = totals[(day, source)] = DayTotals(day, source)
        return found

    if only is None:
        for day, source, *counted in _day_rollups(db, sc, plan.rollup_days):
            found = slot(day, source)
            values = zip(COUNT_NAMES, counted, strict=True)
            if found.events:  # a sealed day that got more plays since
                found.add(dict(values))
            else:
                vars(found).update(values)
    else:
        for (day, source), counts in _hour_rollups(db, sc, plan.rollup_days, ("day", "source_key"), only,
                                                   sealed=False if _apart(sc) else None):  # fmt: skip
            slot(day, source).add(counts)
    if _apart(sc):
        for group in _sealed_grouped(
            db, sc, plan.rollup_days, by=("day",), detail=False, only=only or Only()
        ):
            slot(group.by[0], group.source_key).add(group.counts)
    for group in _excluded_in_rollups(db, sc, plan.rollup_days, ("day",), only):
        slot(group.by[0], group.source_key).add(group.counts, -1)
    for group in _raw_grouped(db, sc, plan.raw, by=("day",), detail=False, only=only):
        slot(group.by[0], group.source_key).add(group.counts)
    return sorted((t for t in totals.values() if t.events > 0), key=lambda t: (t.day, t.source_key))


def months(
    db: Session, sc: HistoryScope, start: date, end: date, *, only: Only | None = None
) -> dict[date, DayTotals]:
    """Per month (its 1st): :func:`days` summed over sources (``day`` is the month, ``source_key`` "all")."""
    out: dict[date, DayTotals] = {}
    for d in days(db, sc, start, end, only=only):
        month = month_start(d.day)
        out.setdefault(month, DayTotals(month, "all")).add(d.counts())
    return out


@dataclass
class Group(Counts):
    """One group of :func:`hours`: the values of what was asked for, in its order, and the counts."""

    by: tuple[Any, ...]


def hours(
    db: Session,
    sc: HistoryScope,
    start: date,
    end: date,
    *,
    by: Sequence[str] = ("weekday", "hour"),
    only: Only | None = None,
    names: tuple[str, ...] = COUNT_NAMES,
) -> list[Group]:
    """Counts from ``start`` to ``end`` grouped by any of :data:`GROUPS` (``day``, ``month``, ``year``, ``weekday``,
    ``hour``, ``source_key``, ``client_key``, ``context_type``, ``source_kind``, ``quality``, ``network``), in the order
    given and sorted by it. Plays known only to the day have hour ``NO_HOUR`` (-1): never an hour of the day. Groups
    without events are left out. ``names``: the counters that are needed (the others then say nothing)."""
    if end < start:
        return []
    by, names = tuple(by), tuple(dict.fromkeys(("events", *names)))
    only, plan = _narrow(sc, only, start, end)
    found: dict[tuple[Any, ...], Group] = {}

    def slot(key: tuple[Any, ...]) -> Group:
        if key not in found:
            found[key] = Group(key)
        return found[key]

    apart = _apart(sc)
    for key, counts in _hour_rollups(
        db, sc, plan.rollup_days, by, only or Only(), sealed=False if apart else None, names=names
    ):
        slot(key).add(counts)
    if apart:
        for group in _sealed_grouped(db, sc, plan.rollup_days, by=by, detail=False, only=only or Only()):
            slot(group.by).add(group.counts)
    for group in _excluded_in_rollups(db, sc, plan.rollup_days, by, only):
        slot(group.by).add(group.counts, -1)
    for group in _raw_grouped(db, sc, plan.raw, by=by, detail=False, only=only, names=names):
        slot(group.by).add(group.counts)
    return sorted((g for g in found.values() if g.events > 0), key=lambda g: g.by)


# --- days with a play, streaks --------------------------------------------------------------------------------------

Masks = dict[date, int]  # month -> bits: bit n set means a play on day n + 1


def _bit(day: date) -> int:
    return 1 << (day.day - 1)


def unique_days(
    db: Session,
    sc: HistoryScope,
    start: date,
    end: date,
    *,
    keys: Sequence[str] | None = None,
    only: Only | None = None,
    near: Mapping[str, tuple[date, date]] | None = None,
) -> dict[str, Masks]:
    """The local days each recording was played on, as bits per month: ``{recording key: {month: bits}}`` (recordings
    without a play are left out). Days of several recordings overlap, so an artist's are :func:`count_days` of its
    recordings' masks, never their sum. ``keys`` limits the answer to those recordings. ``near``: for each of these,
    only the days from one to the other are asked for; its other days may be missing then (a lifetime of thousands of
    recordings has half a million of these months)."""
    if end < start:
        return {}
    wanted = _with_keys(only, keys)
    plan = (
        _plan(sc, start, end, grain="month")
        if not (wanted and wanted.dimensions)
        else _Plan(raw=[(start, end)])
    )
    out: dict[str, Masks] = {}
    if plan.rollup_months:
        named = wanted.keys if wanted is not None and near is None else None
        where, params = _recordings_where(sc, plan.rollup_months, named)
        if near is not None:
            # (month by month: PostgreSQL then looks each row up in these few, instead of the other way around)
            where += (" AND (recording_key, month) IN (SELECT n.key, m::date FROM unnest(CAST(:near_keys AS text[]), "
                      "CAST(:near_from AS timestamp[]), CAST(:near_to AS timestamp[])) AS n(key, a, b), "
                      "generate_series(n.a, n.b, interval '1 month') AS m)")  # fmt: skip
            params |= {"near_keys": list(near), "near_from": [month_start(a) for a, _ in near.values()],
                       "near_to": [b for _, b in near.values()]}  # fmt: skip
        stmt = text(f"""SELECT recording_key, month, bit_or(day_mask)
FROM timemachine_months WHERE user_id = :user_id{where} AND day_mask <> 0
GROUP BY recording_key, month""")  # noqa: S608 - fixed SQL, values are bound
        for key, month, bits in db.execute(stmt, {"user_id": sc.user_id, **params}).all():
            out.setdefault(key, {})[month] = int(bits)
    for group in _raw_grouped(db, sc, plan.raw, detail=True, only=wanted, played_on=True, names=("plays",)):
        assert group.key is not None
        for day in group.played_on:
            masks = out.setdefault(group.key, {})
            month = month_start(day)
            masks[month] = masks.get(month, 0) | _bit(day)
    return out


def _together(masks: Iterable[Masks]) -> Masks:
    out: Masks = {}
    for one in masks:
        for month, bits in one.items():
            out[month] = out.get(month, 0) | bits
    return out


def count_days(masks: Iterable[Masks]) -> int:
    """How many different days the recordings behind ``masks`` (:func:`unique_days`) were played on, together."""
    return sum(bits.bit_count() for bits in _together(masks).values())


def days_in(masks: Iterable[Masks]) -> list[date]:
    """Those days, oldest first."""
    return [month.replace(day=n + 1) for month, bits in sorted(_together(masks).items()) for n in range(31)
            if bits >> n & 1]  # fmt: skip


@dataclass(frozen=True)
class Streaks:
    """Runs of consecutive local days with a play. ``current`` counts up to today, or to yesterday while today has no
    play yet (0 when the last run ended earlier); ``longest`` is the first of the longest runs."""

    current: int = 0
    current_start: date | None = None
    current_end: date | None = None
    longest: int = 0
    longest_start: date | None = None
    longest_end: date | None = None
    active_days: int = 0


def streaks_of(played: Iterable[date], today: date) -> Streaks:
    """The streaks of some days with a play (any recording's, artist's or genre's: :func:`days_in`)."""
    ordered = sorted(set(played))
    best: tuple[int, date, date] | None = None
    run: tuple[int, date, date] | None = None
    for day in ordered:
        if run is not None and day == run[2] + timedelta(days=1):
            run = (run[0] + 1, run[1], day)
        else:
            run = (1, day, day)
        if best is None or run[0] > best[0]:
            best = run
    if best is None or run is None:
        return Streaks()
    alive = run[2] >= today - timedelta(days=1)
    return Streaks(current=run[0] if alive else 0, current_start=run[1] if alive else None,
                   current_end=run[2] if alive else None, longest=best[0], longest_start=best[1],
                   longest_end=best[2], active_days=len(ordered))  # fmt: skip


def streaks(
    db: Session,
    sc: HistoryScope,
    start: date | None = None,
    end: date | None = None,
    *,
    only: Only | None = None,
) -> Streaks:
    """The person's streaks from ``start`` to ``end`` (default: all their history up to today)."""
    if start is None:
        bounds = first_last(db, sc)
        if bounds is None:
            return Streaks()
        start = bounds[0]
    end = end or sc.today
    return streaks_of(played_on(db, sc, start, end, only=only), sc.today)


def played_on(
    db: Session, sc: HistoryScope, start: date, end: date, *, only: Only | None = None
) -> set[date]:
    """The days from ``start`` to ``end`` with a play."""
    if end < start:
        return set()
    if (only is not None and not only.empty) or sc.exclusions.recordings:  # what is left has to be counted
        return {d.day for d in days(db, sc, start, end, only=only) if d.plays > 0}
    plan = _plan(sc, start, end, grain="day")
    out: set[date] = set()
    if plan.rollup_days:
        src, params = sc.sources.rollup_sql()
        where, more = _spans_sql(sc, plan.rollup_days)
        if _apart(sc):
            where += " AND NOT sealed"
            sealed = _sealed_grouped(db, sc, plan.rollup_days, by=("day",), detail=False, only=Only())
            out.update(g.by[0] for g in sealed if g.counts["plays"] > 0)
        stmt = text(f"""SELECT DISTINCT day FROM timemachine_days
WHERE user_id = :user_id AND plays > 0{where}{src}""")  # noqa: S608 - fixed SQL, values are bound
        out.update(db.scalars(stmt, {"user_id": sc.user_id, **params, **more}))
    raw = _raw_grouped(db, sc, plan.raw, by=("day",), detail=False, names=("plays",))
    out.update(g.by[0] for g in raw if g.counts["plays"] > 0)
    return out


# --- totals ---------------------------------------------------------------------------------------------------------


def busiest(days: Mapping[date, Counts]) -> date | None:
    """The most active day: by listening time, then plays (all there is to go by when no duration is known), then the
    earliest. None without any listening."""
    best = min(days.items(), key=lambda i: (-i[1].listened_ms, -i[1].plays, i[0]), default=None)
    return best[0] if best is not None and (best[1].listened_ms > 0 or best[1].plays > 0) else None


@dataclass
class Totals(Counts):
    """A whole period: the counts, how many different recordings were played (``recordings``; ``unmatched_recordings`` of
    them aren't in the library) and on how many days."""

    recordings: int = 0
    unmatched_recordings: int = 0
    active_days: int = 0


def totals(db: Session, sc: HistoryScope, start: date, end: date, *, only: Only | None = None,
           read: Sequence[DayTotals] | None = None) -> Totals:  # fmt: skip
    """What ``start`` to ``end`` adds up to. ``read``: what :func:`days` gave for the same range, when it was read
    already (:func:`busiest` and :func:`streaks_of` go by the same days)."""
    out = Totals()
    played: set[date] = set()
    for d in days(db, sc, start, end, only=only) if read is None else read:
        out.add(d.counts())
        if d.plays > 0:
            played.add(d.day)
    out.active_days = len(played)
    out.recordings, out.unmatched_recordings = _played_recordings(db, sc, start, end, only)
    return out


def _played_recordings(
    db: Session, sc: HistoryScope, start: date, end: date, only: Only | None
) -> tuple[int, int]:
    """How many recordings have a play in the range, and how many of those aren't in the library. Counted in SQL where
    months are aggregated: a lifetime has tens of thousands."""
    if end < start:
        return 0, 0
    keys_only = only is None or not only.dimensions
    plan = _plan(sc, start, end, grain="month") if keys_only else _Plan(raw=[(start, end)])
    raw = {
        g.key
        for g in _raw_grouped(db, sc, plan.raw, detail=True, only=only)
        if g.counts["plays"] > 0 and g.key
    }
    if not plan.rollup_months:
        return len(raw), sum(1 for k in raw if not k.startswith("t:"))
    src, params = sc.sources.rollup_sql()
    where = src
    if sc.exclusions.recording_keys:
        where += " AND NOT (recording_key = ANY(:ex_keys))"
        params["ex_keys"] = sorted(sc.exclusions.recording_keys)
    if only is not None and only.keys is not None:
        where += " AND recording_key = ANY(:only_keys)"
        params["only_keys"] = list(only.keys)
    inside, bound = _months_sql(plan.rollup_months)
    stmt = text(f"""SELECT count(*), count(*) FILTER (WHERE left(k, 2) <> 't:') FROM (
  SELECT * FROM (SELECT DISTINCT recording_key::text AS k FROM timemachine_months
                 WHERE user_id = :user_id{inside} AND plays > 0{where}) m
  UNION SELECT unnest(CAST(:raw_keys AS text[]))) d""")  # noqa: S608 - fixed SQL, values are bound
    row = db.execute(stmt, {"user_id": sc.user_id, "raw_keys": sorted(raw), **bound, **params}).one()
    return int(row[0]), int(row[1])


def _months_sql(months_: Iterable[date]) -> tuple[str, dict[str, Any]]:
    """The condition that a rollup's ``month`` is one of these, by runs of months: a lifetime is one comparison, not
    150 for each row."""
    parts, params = [], {}
    for i, (a, b) in enumerate(merge_spans((m, month_end(m)) for m in months_)):
        parts.append(f"month BETWEEN :ma{i} AND :mb{i}")
        params[f"ma{i}"], params[f"mb{i}"] = a, b
    return f" AND ({' OR '.join(parts) or 'false'})", params


# --- recordings -----------------------------------------------------------------------------------------------------


# The counters a recording's row has (the others are the day rollups': they say little about one recording).
_BRIEF_COUNTS = ("plays", "events", "listened_ms", "unknown_duration", "skipped", "completed", "known_outcome",
                 "known_plays")  # fmt: skip
ROW_COUNTS = (*_BRIEF_COUNTS, "wall_ms", "wall_events", "covered_ms", "covered_events", "equivalent_milli")


@dataclass
class RecordingRow:
    """One recording key over a range. ``title``/``artist``/``album`` are the rollup's labels (the track's at build
    time, else the plays' snapshots): use ``items.resolve`` to show a library track. ``first_at``/``last_at`` are the
    first and last counted plays (None without any). ``completed`` to ``equivalent_milli`` as in :class:`Counts`."""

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
    completed: int = 0
    known_outcome: int = 0
    known_plays: int = 0
    wall_ms: int = 0
    wall_events: int = 0
    covered_ms: int = 0
    covered_events: int = 0
    equivalent_milli: int = 0

    def merge(self, other: RecordingRow) -> None:
        for name in ROW_COUNTS:
            setattr(self, name, getattr(self, name) + getattr(other, name))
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


_TIES_SQL = {"plays": "plays DESC, listened_ms DESC", "listened": "listened_ms DESC, plays DESC"}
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
    keys_filter: Collection[str] | None,
    played_only: bool,
    order: Order | None = None,
    limit: int | None = None,
    offset: int = 0,
    ties: bool = False,
    brief: bool = False,
) -> list[RecordingRow]:
    if not months_:
        return []
    where, params = _recordings_where(sc, months_, keys_filter)
    having = " HAVING sum(plays) > 0" if played_only else ""
    tail = ""
    if order is not None:
        tail = f" ORDER BY {_ORDER_SQL[order]}"
        if limit is not None and ties:
            tail = f" ORDER BY {_TIES_SQL[order]} FETCH FIRST :lim ROWS WITH TIES"
            params["lim"] = limit + offset
        elif limit is not None:
            tail += " LIMIT :lim OFFSET :off"
            params.update(lim=limit, off=offset)
    # By source first: what is left to sort is a few rows per recording, not every month of every recording. The labels
    # are those of its latest month, looked up for the recordings that are returned (``latest``: the 1st of it for a sealed
    # row, the 2nd for one that isn't; a month can have both).
    names = _BRIEF_COUNTS if brief else ROW_COUNTS
    sums = ", ".join(f"sum({c})::bigint AS {c}" for c in names)
    if brief:
        sql = f"""SELECT recording_key, {sums}, min(first_at) AS first_at, max(last_at) AS last_at
FROM timemachine_months WHERE user_id = :user_id{where} GROUP BY recording_key{having}{tail}"""  # noqa: S608
    else:
        sql = f"""WITH s AS (
  SELECT recording_key, source_key, {sums}, min(first_at) AS first_at, max(last_at) AS last_at,
    max(month + (NOT sealed)::int) AS latest
  FROM timemachine_months WHERE user_id = :user_id{where} GROUP BY recording_key, source_key
), r AS (
  SELECT recording_key, {sums}, min(first_at) AS first_at, max(last_at) AS last_at,
    array_agg(source_key ORDER BY latest DESC, source_key) AS sources, max(latest) AS latest
  FROM s GROUP BY recording_key{having}{tail}
)
SELECT r.*, m.title, m.artist, m.album FROM r LEFT JOIN timemachine_months m ON m.user_id = :user_id
  AND m.month = date_trunc('month', r.latest)::date AND m.sealed = (extract(day FROM r.latest) = 1)
  AND m.source_key = r.sources[1] AND m.recording_key = r.recording_key"""  # noqa: S608
    out = []
    for key, *found in db.execute(text(sql), {"user_id": sc.user_id, **params}).all():
        row = _row_for(key)
        vars(row).update(zip(names, found, strict=False))
        row.first_at, row.last_at = (_moment(at) for at in found[len(names) : len(names) + 2])
        if not brief:
            sources, _, row.title, row.artist, row.album = found[len(names) + 2 :]
            row.sources = frozenset(sources)
        out.append(row)
    if order is not None:
        out.sort(key=_sort_key(order))  # looking up the labels doesn't keep the order
    return out


def _recordings_where(
    sc: HistoryScope, months_: Sequence[date], keys_filter: Collection[str] | None
) -> tuple[str, dict[str, Any]]:
    """The conditions of a read of ``timemachine_months``: months, sources, exclusions, recordings."""
    where, params = sc.sources.rollup_sql()
    if sc.exclusions.recording_keys:
        where += " AND NOT (recording_key = ANY(:ex_keys))"
        params["ex_keys"] = sorted(sc.exclusions.recording_keys)
    if keys_filter is not None:
        where += " AND recording_key = ANY(:only_keys)"
        params["only_keys"] = list(keys_filter)
    inside, bound = _months_sql(months_)
    return inside + where, {**params, **bound}


def _leading(
    db: Session,
    sc: HistoryScope,
    months_: Sequence[date],
    raw: Mapping[str, RecordingRow],
    order: Order,
    count: int,
    *,
    played_only: bool,
) -> list[str] | None:
    """The recordings that can be among the first ``count`` by plays or listening time (ties included) when the months'
    rollups and the rest, read raw, are added up (None: all of them can). Only what ranks them is read of a lifetime."""
    where, params = _recordings_where(sc, months_, None)
    stmt = text(f"""SELECT recording_key, sum(plays)::bigint, sum(listened_ms)::bigint
FROM timemachine_months WHERE user_id = :user_id{where} GROUP BY recording_key""")  # noqa: S608 - fixed SQL
    values = {
        key: (plays, time) for key, plays, time in db.execute(stmt, {"user_id": sc.user_id, **params}).all()
    }
    for key, row in raw.items():
        plays, time = values.get(key, (0, 0))
        values[key] = (plays + row.plays, time + row.listened_ms)
    values = {key: (time, plays) if order == "listened" else (plays, time)
              for key, (plays, time) in values.items() if plays > 0 or not played_only}  # fmt: skip
    if len(values) <= count:
        return None
    edge = heapq.nlargest(count, values.values())[-1]
    return [key for key, value in values.items() if value >= edge]


def _key_where(keys_filter: Collection[str] | None) -> tuple[str, dict[str, Any]]:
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


def _with_keys(only: Only | None, keys_: Sequence[str] | None) -> Only | None:
    """``only`` narrowed to ``keys_`` as well."""
    if keys_ is None:
        return only
    if only is None:
        return Only(keys=list(keys_))
    return replace(only, keys=[k for k in keys_ if only.keys is None or k in set(only.keys)])


def _raw_recordings(db: Session, sc: HistoryScope, spans: Sequence[tuple[date, date]],
                    only: Only | None, *, brief: bool = False) -> dict[str, RecordingRow]:  # fmt: skip
    out: dict[str, RecordingRow] = {}
    names = _BRIEF_COUNTS if brief else ROW_COUNTS
    for g in _raw_grouped(db, sc, spans, detail=True, only=only, names=names):
        assert g.key is not None
        part = RecordingRow(g.key, g.track_id, g.ext_id, first_at=g.first_at, last_at=g.last_at)
        vars(part).update((name, g.counts[name]) for name in names)
        if not brief:
            part.title, part.artist, part.album = g.title, g.artist, g.album
            part.sources = frozenset({g.source_key})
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
    only: Only | None = None,
    names: bool = False,
    brief: bool = False,
) -> list[RecordingRow]:
    """Per recording key over local days ``start``…``end``: whole aggregated months from the recording rollups, the
    rest from raw events. ``order``: ``plays`` (then listening time), ``listened`` (then plays), ``first`` (first
    counted play) or ``last``; ties by key, or with ``names`` (for ``plays`` and ``listened``: lists people read) by
    title, then key. ``played_only`` keeps keys with at least one counted play. ``keys`` limits the answer to those
    recording keys; ``only`` narrows the plays counted (what a play says about itself is only in the raw events, so
    such a read goes through them). ``brief``: without what ranking and counting plays doesn't need (a lifetime takes
    half the time): labels, sources, time at the clock and the parts heard stay empty, which doesn't mean unknown.
    Ties between plays known only by their names are then by key."""
    if end < start:
        return []
    wanted = _with_keys(only, keys)
    names = names and order in _TIES_SQL
    by_key = wanted.keys if wanted is not None else None
    plan = _Plan(raw=[(start, end)]) if wanted and wanted.dimensions else _plan(sc, start, end, grain="month")
    if not plan.raw:
        rows = _month_rollups(db, sc, plan.rollup_months, keys_filter=by_key, played_only=played_only, order=order,
                              limit=limit, offset=offset, ties=names, brief=brief)  # fmt: skip
        if not names:
            return rows
    else:
        raw = _raw_recordings(db, sc, plan.raw, wanted, brief=brief)
        if limit and by_key is None and order in _TIES_SQL and plan.rollup_months:
            by_key = _leading(db, sc, plan.rollup_months, raw, order, offset + limit, played_only=played_only)
            if by_key is not None:
                raw = {key: raw[key] for key in by_key if key in raw}
        merged = {
            r.key: r
            for r in _month_rollups(
                db, sc, plan.rollup_months, keys_filter=by_key, played_only=False, brief=brief
            )
        }
        for key, part in raw.items():
            if key in merged:
                merged[key].merge(part)
            else:
                merged[key] = part
        rows = [r for r in merged.values() if r.plays > 0 or not played_only]
        if names:
            return in_order(db, rows, order, limit=limit, offset=offset)
        rows.sort(key=_sort_key(order))
    if names:
        rows = _by_name(db, rows, order)
    return rows[offset : offset + limit] if limit is not None else rows[offset:]


def in_order(db: Session, rows: Iterable[RecordingRow], order: Order = "plays", *,
             limit: int | None = None, offset: int = 0) -> list[RecordingRow]:  # fmt: skip
    """Rows already read, ranked as lists people read are: by ``plays`` (then listening time) or ``listened`` (then
    plays), ties by title, then key."""
    ranked = sorted(rows, key=_sort_key(order))
    if limit is not None and len(ranked) > offset + limit:
        edge = ranked[offset + limit - 1]  # rows tied with the last one may come before it by name
        ranked = [r for i, r in enumerate(ranked) if i < offset + limit or _value(r) == _value(edge)]
    ranked = _by_name(db, ranked, order)
    return ranked[offset : offset + limit] if limit is not None else ranked[offset:]


def _value(row: RecordingRow) -> tuple[int, int]:
    return row.plays, row.listened_ms


def _by_name(db: Session, rows: list[RecordingRow], order: Order) -> list[RecordingRow]:
    """``rows`` with ties (the same plays and listening time) in the order of their titles: the library's and the
    reference recordings' as they're called now, else the plays'. Only tied rows' titles are looked up."""
    seen: dict[tuple[int, int], int] = defaultdict(int)
    for r in rows:
        seen[_value(r)] += 1
    tied = [r for r in rows if seen[_value(r)] > 1]
    if not tied:
        return rows
    titles: dict[uuid.UUID, str] = {}
    for model, ids in ((Track, [r.track_id for r in tied if r.track_id]),
                       (ExternalRecording, [r.external_recording_id for r in tied if r.external_recording_id])):  # fmt: skip
        if ids:
            titles.update(
                dict(db.execute(select(model.id, model.title).where(in_values(model.id, ids))).all())
            )
    name = {r.key: search_key(titles.get(r.track_id or r.external_recording_id or _NOBODY) or r.title or "")
            for r in tied}  # fmt: skip
    first = _sort_key(order)
    return sorted(rows, key=lambda r: (first(r)[:2], name.get(r.key, ""), r.key))


_NOBODY = uuid.UUID(int=0)


def recording_count(
    db: Session, sc: HistoryScope, start: date, end: date, *, only: Only | None = None
) -> int:
    """How many distinct recordings were played (counted) from ``start`` to ``end``."""
    return _played_recordings(db, sc, start, end, only)[0]


def first_last(db: Session, sc: HistoryScope) -> tuple[date, date] | None:
    """The local days of the person's first and last events (sources applied; exclusions not), or None without any,
    plays that aren't kept one by one included. Index lookups: the earliest (latest) instant, then the events within a day of it, since a day-precision event
    keeps its UTC date and so may sort before a native play whose local day is earlier (west of UTC)."""
    sealed = _sealed_bounds(db, sc)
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
            return sealed
        day = db.scalar(text(f"""SELECT {agg}({LOCAL_DAY_SQL}) FROM listening_events le
WHERE le.user_id = :user_id{src} AND le.started_at {op} :edge"""),  # noqa: S608
                        {"user_id": sc.user_id, "tz": sc.tz, "edge": edge + shift, **params})  # fmt: skip
        out.append(day)
    if sealed is not None:
        return min(out[0], sealed[0]), max(out[1], sealed[1])
    return out[0], out[1]


def _sealed_bounds(db: Session, sc: HistoryScope) -> tuple[date, date] | None:
    if sc.sealed_before is None:
        return None
    src, params = sc.sources.rollup_sql()
    sql = f"SELECT min(day), max(day) FROM timemachine_days WHERE user_id = :user_id AND sealed AND events > 0{src}"  # noqa: S608
    first, last = db.execute(text(sql), {"user_id": sc.user_id, **params}).one()
    return (first, last) if first is not None else None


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


def summarized(
    db: Session,
    sc: HistoryScope,
    *,
    keys: Sequence[str] | None = None,
    since: date | None = None,
    private: bool = True,
) -> dict[str, RecordingRow]:
    """Per recording key, only the plays that aren't kept one by one any more (``sealing.py``), of all time or ``since`` a
    day: what readers of single plays miss. Nothing without any. ``private`` False: without the days that had a private
    session."""
    bounds = _sealed_bounds(db, sc)
    if bounds is None or (keys is not None and not keys):
        return {}
    spans = [(max(bounds[0], since) if since is not None else bounds[0], bounds[1])]
    if not private:
        spans = _without(spans, private_days(db, sc.user_id, sc.tz, bounds[1]))
    only = Only(keys=tuple(dict.fromkeys(keys))) if keys is not None else Only()
    out: dict[str, RecordingRow] = {}
    for g in _sealed_grouped(db, sc, spans, detail=True, only=only):
        out[str(g.key)] = row = out.get(str(g.key)) or _row_for(str(g.key))
        part = RecordingRow(row.key, g.track_id, g.ext_id, g.title, g.artist, g.album, first_at=g.first_at,
                            last_at=g.last_at, sources=frozenset({g.source_key}))  # fmt: skip
        vars(part).update((name, g.counts[name]) for name in ROW_COUNTS)
        row.merge(part)
    return out


def summarized_until(db: Session, sc: HistoryScope, first: date) -> date | None:
    """The last day from ``first`` on with plays that aren't kept one by one (None: there are none)."""
    bounds = _sealed_bounds(db, sc) if sc.sealed_before is not None and first < sc.sealed_before else None
    return bounds[1] if bounds is not None and bounds[1] >= first else None


def summarized_day(db: Session, sc: HistoryScope, day: date, keys: Sequence[str]) -> list[_RawGroup]:
    """What these recordings were played on a day of plays that aren't kept one by one, per source. ``first_at`` and
    ``last_at`` are moments when they are the recording's first and last play of the month, else the day's start."""
    found = _sealed_grouped(db, sc, [(day, day)], detail=True, only=Only(keys=tuple(keys)))
    return [g for g in found if g.counts["plays"] > 0]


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
        found.update(
            k
            for k, row in _raw_recordings(db, sc, plan.raw, Only(keys=rest), brief=True).items()
            if row.plays > 0
        )
    return found


_MONTH_BITS = 31  # a month's days as bits


def first_days(
    db: Session, sc: HistoryScope, wanted: Sequence[str], *, since: date | None = None
) -> dict[str, date]:
    """The local day of each recording's first known play ever (sources and exclusions applied); recordings never
    played are left out. ``since``: those played before that day are left out too, which is found out much faster than
    when it was."""
    bounds = first_last(db, sc) if wanted else None
    if bounds is None:
        return {}
    asked = list(dict.fromkeys(wanted))
    start = bounds[0]
    if since is not None and start < since:
        earlier = played_before(db, sc, asked, since)
        asked, start = [key for key in asked if key not in earlier], since
    if not asked:
        return {}
    plan = _plan(sc, month_start(start), max(bounds[1], sc.today), grain="month")
    out: dict[str, date] = {}
    if plan.rollup_months:
        where, params = _recordings_where(sc, plan.rollup_months, asked)
        # the earliest month and the lowest bit of its days in one number, so nothing but the first comes back
        stmt = text(f"""SELECT recording_key,
  min(((month - DATE '1970-01-01')::bigint << {_MONTH_BITS}) | (day_mask & -day_mask))
FROM timemachine_months WHERE user_id = :user_id{where} AND day_mask <> 0
GROUP BY recording_key""")  # noqa: S608 - fixed SQL, values are bound
        for key, first in db.execute(stmt, {"user_id": sc.user_id, **params}).all():
            day = (first & ((1 << _MONTH_BITS) - 1)).bit_length() - 1
            out[key] = EPOCH + timedelta(days=(first >> _MONTH_BITS) + day)
    raw = _raw_grouped(db, sc, plan.raw, detail=True, only=Only(keys=asked), played_on=True, names=("plays",))
    for group in raw:
        if group.key is not None and group.played_on:
            day_ = min(group.played_on)
            out[group.key] = min(out.get(group.key, day_), day_)
    return out


# --- recordings by month and day ------------------------------------------------------------------------------------


@dataclass
class MonthRow:
    """One recording in one month (within the range asked for). ``days``: bits as in :func:`unique_days`."""

    key: str
    month: date
    plays: int = 0
    listened_ms: int = 0
    days: int = 0

    @property
    def most_in_a_day(self) -> int:
        """The most plays a day of it can have had: each of its days had one."""
        return self.plays - self.days.bit_count() + 1 if self.plays else 0


def recording_months(db: Session, sc: HistoryScope, start: date, end: date, *, keys: Sequence[str] | None = None,
                     top: int | None = None) -> list[MonthRow]:  # fmt: skip
    """Every recording's plays, listening time and days with a play, month by month, oldest month first and the most
    played first. ``top``: only so many library recordings a month (others aren't in the answer at all then)."""
    if end < start:
        return []
    plan = _plan(sc, start, end, grain="month")
    found: dict[tuple[date, str], MonthRow] = {}
    if plan.rollup_months:
        src, params = sc.sources.rollup_sql()
        where = src
        if sc.exclusions.recording_keys:
            where += " AND NOT (recording_key = ANY(:ex_keys))"
            params["ex_keys"] = sorted(sc.exclusions.recording_keys)
        if keys is not None:
            where += " AND recording_key = ANY(:only_keys)"
            params["only_keys"] = list(keys)
        if top is not None:
            where += " AND left(recording_key, 2) = 't:'"
            params["top"] = top
        inside, bound = _months_sql(plan.rollup_months)
        rank = "row_number() OVER (PARTITION BY month ORDER BY sum(plays) DESC, sum(listened_ms) DESC, recording_key)"
        stmt = text(f"""SELECT recording_key, month, plays, listened_ms, days FROM (
  SELECT recording_key, month, sum(plays) AS plays, sum(listened_ms) AS listened_ms, bit_or(day_mask) AS days,
    {rank if top is not None else "0"} AS n
  FROM timemachine_months WHERE user_id = :user_id{inside}{where}
  GROUP BY recording_key, month) m{" WHERE n <= :top" if top is not None else ""}""")  # noqa: S608 - fixed SQL
        for r in db.execute(stmt, {"user_id": sc.user_id, **bound, **params}).all():
            found[(r[1], r[0])] = MonthRow(r[0], r[1], int(r[2]), int(r[3]), int(r[4] or 0))
    only = Only(keys=list(keys)) if keys is not None else None
    for g in _raw_grouped(db, sc, plan.raw, by=("month",), detail=True, only=only, played_on=True,
                          names=("plays", "listened_ms")):  # fmt: skip
        assert g.key is not None
        if top is not None and g.track_id is None:
            continue
        row = found.setdefault((g.by[0], g.key), MonthRow(g.key, g.by[0]))
        row.plays += g.counts["plays"]
        row.listened_ms += g.counts["listened_ms"]
        for day in g.played_on:
            row.days |= _bit(day)
    rows = sorted(found.values(), key=lambda r: (r.month, -r.plays, -r.listened_ms, r.key))
    if top is None:
        return rows
    seen: dict[date, int] = defaultdict(int)
    out = []
    for row in rows:
        seen[row.month] += 1
        if seen[row.month] <= top:
            out.append(row)
    return out


@dataclass(frozen=True)
class DayRepeat:
    """The day a recording was played most often on, and how often (the first of such days)."""

    key: str
    day: date
    plays: int


def most_in_a_day(db: Session, sc: HistoryScope, start: date, end: date, *, limit: int = 1, at_least: int = 2,
                  keys: Sequence[str] | None = None) -> list[DayRepeat]:  # fmt: skip
    """The library recordings played most often in a single day, most first (ties: the earlier day). A month's count and
    days bound what a day of it can hold, so only the months that can still matter are read play by play."""
    months_ = [r for r in recording_months(db, sc, start, end, keys=keys)
               if r.key.startswith("t:") and r.most_in_a_day >= at_least]  # fmt: skip
    months_.sort(key=lambda r: (-r.most_in_a_day, r.month, r.key))
    best: dict[str, DayRepeat] = {}

    def ranked() -> list[DayRepeat]:
        return sorted(best.values(), key=lambda d: (-d.plays, d.day, d.key))[:limit]

    step = max(50, 2 * limit)
    for at in range(0, len(months_), step):
        part = months_[at : at + step]
        top = ranked()
        if len(top) == limit and top[-1].plays > part[0].most_in_a_day:
            break
        by_month: dict[date, list[str]] = defaultdict(list)
        for row in part:
            by_month[row.month].append(row.key)
        for month, wanted in by_month.items():
            span = (max(start, month), min(end, month_end(month)))
            counts: dict[tuple[str, date], int] = defaultdict(int)
            for g in _raw_grouped(db, sc, [span], by=("day",), detail=True, only=Only(keys=wanted)):
                assert g.key is not None
                counts[(g.key, g.by[0])] += g.counts["plays"]
            for (key, day), plays in counts.items():
                known = best.get(key)
                if plays >= at_least and (known is None or (-plays, day) < (-known.plays, known.day)):
                    best[key] = DayRepeat(key, day, plays)
    return ranked()


# --- events ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EventRow:
    """One listening event with its provenance. ``local_day`` follows the day rule; ``duration_known`` is false when
    the source gave no duration (``played_ms`` 0); ``time_precision`` is ``second``, ``minute`` or ``day``.
    ``counted``, ``completed``, ``skipped`` and ``known_outcome`` are what the event counts as (``counting.py``), so a
    play that went on on another device is none of them here."""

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
    client_key: str = ""
    source_kind: str | None = None
    quality: str = ""
    network: str = ""
    known_outcome: bool = False
    wall_ms: int | None = None
    covered_ms: int | None = None
    client_event_id: str = ""
    continued_by: str | None = None


def _events(db: Session, sc: HistoryScope, where: str, params: dict[str, Any],
            only: Only | None = None) -> Iterator[EventRow]:  # fmt: skip
    filters, base = raw_filters(sc)
    only = only or Only()
    narrowed, more = _key_where(only.keys)
    wanted = set(only.keys) if only.keys is not None else None
    dims, dim_params = only.sql("e")
    stmt = text(f"""SELECT * FROM (SELECT le.id, le.started_at, le.ended_at, le.played_ms, le.duration_ms,
    le.duration_source, {counting.PLAY_SQL} AS counted, {counting.COMPLETED_SQL} AS completed,
    {counting.SKIP_SQL} AS skipped, {counting.KNOWN_SQL} AS known_outcome, le.track_id, le.external_recording_id,
    le.title_snapshot, le.artist_snapshot, le.album_snapshot, {keys.SOURCE_KEY_SQL} AS source_key, le.time_precision,
    le.device_label, coalesce(le.context_type, '') AS context_type, le.context_id, {LOCAL_DAY_SQL} AS local_day,
    {counting.CLIENT_SQL} AS client_key, coalesce(le.source_kind, '') AS source_kind,
    {counting.QUALITY_SQL} AS quality, {counting.NETWORK_SQL} AS network, le.wall_ms, le.covered_ms,
    le.client_event_id, le.continued_by
  FROM listening_events le
  WHERE le.user_id = :user_id{where}{filters}{narrowed}) e
WHERE true{dims}
ORDER BY e.started_at, e.id""").execution_options(yield_per=1000)  # noqa: S608
    result = db.execute(stmt, {"user_id": sc.user_id, "tz": sc.tz, **base, **more, **dim_params, **params})
    # by position, in the order of the SELECT: a history of a million plays goes through here
    for (event_id, started_at, ended_at, played_ms, duration_ms, duration_source, counted, completed, skipped, known,
         track_id, ext_id, title, artist, album, source, precision, label, context, context_id, day, client, kind, quality,
         network, wall_ms, covered_ms, client_event_id, continued_by) in result:  # fmt: skip
        key = (keys.recording_key(track_id, None, None, None) if track_id is not None
               else keys.recording_key(None, ext_id, title, artist))  # fmt: skip
        if key in sc.exclusions.snapshot_keys or (wanted is not None and key not in wanted):
            continue
        yield EventRow(event_id, in_utc(started_at), _moment(ended_at), int(played_ms or 0), duration_ms,
                       duration_source != "unknown", bool(counted), bool(completed), bool(skipped), track_id, ext_id, title,
                       artist, album, source, precision or "second", label, context or None, context_id, day, key, client,
                       kind or None, quality, network, bool(known), wall_ms, covered_ms, client_event_id, continued_by)  # fmt: skip


def events(db: Session, sc: HistoryScope, start_dt: datetime, end_dt: datetime, *,
           only: Only | None = None) -> Iterator[EventRow]:  # fmt: skip
    """The person's events with ``start_dt <= started_at < end_dt``, oldest first, sources and exclusions applied,
    narrowed by ``only``; plays before ``sc.sealed_before`` aren't kept one by one. Streamed (fetched 1,000 at a time): iterate it once, inside the transaction."""
    return _events(
        db, sc, " AND le.started_at >= :lo AND le.started_at < :hi", {"lo": start_dt, "hi": end_dt}, only
    )


def events_named(db: Session, sc: HistoryScope, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, EventRow]:
    """These plays and starts of the person, as far as the scope has them."""
    if not ids:
        return {}
    return {e.id: e for e in _events(db, sc, " AND le.id = ANY(CAST(:ids AS uuid[]))", {"ids": list(ids)})}


def day_events(db: Session, sc: HistoryScope, first: date, last: date, *,
               only: Only | None = None) -> Iterator[EventRow]:  # fmt: skip
    """The person's events whose local day lies in ``first``…``last`` (the day rule applied), oldest first."""
    lo, hi = event_bounds(first, last)
    return _events(db, sc, f" AND le.started_at >= :lo AND le.started_at < :hi AND {LOCAL_DAY_SQL} BETWEEN :first "
                           "AND :last", {"lo": lo, "hi": hi, "first": first, "last": last}, only)  # fmt: skip


def sessions(db: Session, sc: HistoryScope, start: date, end: date, **options: Any) -> Any:
    """Reconstructed sessions that began from ``start`` to ``end``: :func:`sonara.services.timemachine.sessions.rows`
    (stored ones where months are aggregated, the rest put together now)."""
    from sonara.services.timemachine import sessions as reconstructed

    return reconstructed.rows(db, sc, start, end, **options)


# --- artists, albums, genres ----------------------------------------------------------------------------------------


@dataclass
class EntityCount:
    """Plays of one artist, album or genre over a range (from the recordings credited to it). Listening time counts
    every start, plays and ``recordings`` only plays."""

    id: uuid.UUID
    plays: int = 0
    listened_ms: int = 0
    recordings: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None
    share: float = 0.0
    skipped: int = 0
    completed: int = 0
    known_outcome: int = 0
    known_plays: int = 0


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


def visible_tracks(db: Session, sc: HistoryScope, track_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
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
    visible = visible_tracks(db, sc, list(tracks))
    hidden = sum(1 for t, r in tracks.items() if t not in visible and (r.plays > 0 or not r.events))
    return VisibleRows({t: r for t, r in tracks.items() if t in visible}, hidden, unmatched)


def _track_rows(
    db: Session, sc: HistoryScope, start: date, end: date, rows: Sequence[RecordingRow] | VisibleRows | None
) -> tuple[dict[uuid.UUID, RecordingRow], int, int]:
    """(visible library recordings by track id, hidden count, unmatched plays). Recordings that were only started are
    read too: their time is time with the artist, the album and the genre."""
    split = rows if isinstance(rows, VisibleRows) else visible_rows(
        db, sc, rows if rows is not None else recordings(db, sc, start, end, played_only=False))  # fmt: skip
    return split.tracks, split.hidden, split.unmatched_plays


def _rank(
    db: Session, groups: dict[uuid.UUID, list[RecordingRow]], named: Any, order: Order = "plays"
) -> list[EntityCount]:
    """Groups with a play, by plays (then listening time) or listening time (then plays); ties by the name of the
    entity (``named``: its model), then its id."""
    items = []
    for entity, members in groups.items():
        count = EntityCount(entity)
        for r in members:
            count.plays += r.plays
            count.listened_ms += r.listened_ms
            count.skipped += r.skipped
            count.completed += r.completed
            count.known_outcome += r.known_outcome
            count.known_plays += r.known_plays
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

    def value(i: EntityCount) -> tuple[int, int]:
        return (-i.listened_ms, -i.plays) if order == "listened" else (-i.plays, -i.listened_ms)

    seen: dict[tuple[int, int], int] = defaultdict(int)
    for i in items:
        seen[value(i)] += 1
    tied = [i.id for i in items if seen[value(i)] > 1]
    names: dict[uuid.UUID, str] = {}
    if tied:
        label = named.title if named is Album else named.name
        names = {
            i: search_key(n or "")
            for i, n in db.execute(select(named.id, label).where(in_values(named.id, tied)))
        }
    items.sort(key=lambda i: (value(i), names.get(i.id, ""), str(i.id)))
    return items


def _page[T](items: list[T], limit: int | None, offset: int) -> list[T]:
    return items[offset : offset + limit] if limit is not None else items[offset:]


def artists(db: Session, sc: HistoryScope, start: date, end: date, *, limit: int | None = 50, offset: int = 0,
            rows: Sequence[RecordingRow] | VisibleRows | None = None, order: Order = "plays",
            credits: Iterable[tuple[uuid.UUID, uuid.UUID]] | None = None) -> Ranked:  # fmt: skip
    """Artists by plays over ``start``…``end``, credited through ``statistics.credited_artists`` (a duet counts for
    both performers, an edit for the original performers). ``rows``: recordings already read for the range (or
    their :func:`visible_rows`), with ``played_only=False`` so that time counts starts that were skipped; ``credits``:
    their :func:`credited` pairs, when they were read too."""
    tracks, hidden, unmatched = _track_rows(db, sc, start, end, rows)
    groups: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    for track_id, artist_id in credited(db, list(tracks)) if credits is None else credits:
        groups[artist_id].append(tracks[track_id])
    ranked = _rank(db, groups, Artist, order)
    return Ranked(_page(ranked, limit, offset), len(ranked), hidden, unmatched)


def credited(db: Session, track_ids: Sequence[uuid.UUID]) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(track, artist) for each artist a play of these tracks counts for (``statistics.credited_artists``)."""
    from sonara.services import statistics

    if not track_ids:
        return []
    table = Track.__table__
    found = statistics.credited_artists(select(table.c.id).where(in_values(table.c.id, list(track_ids))))
    return [(t, a) for t, a in db.execute(select(found.c.track_id, found.c.artist_id).distinct())]


def albums(db: Session, sc: HistoryScope, start: date, end: date, *, limit: int | None = 50, offset: int = 0,
           rows: Sequence[RecordingRow] | VisibleRows | None = None, order: Order = "plays") -> Ranked:  # fmt: skip
    """Albums by plays over ``start``…``end`` (a recording counts for its album)."""
    tracks, hidden, unmatched = _track_rows(db, sc, start, end, rows)
    groups: dict[uuid.UUID, list[RecordingRow]] = defaultdict(list)
    if tracks:
        table = Track.__table__
        stmt = select(table.c.id, table.c.album_id).where(in_values(table.c.id, list(tracks)),
                                                          table.c.album_id.isnot(None))  # fmt: skip
        for track_id, album_id in db.execute(stmt):
            groups[album_id].append(tracks[track_id])
    ranked = _rank(db, groups, Album, order)
    return Ranked(_page(ranked, limit, offset), len(ranked), hidden, unmatched)


def genres(db: Session, sc: HistoryScope, start: date, end: date, *, limit: int | None = 50, offset: int = 0,
           rows: Sequence[RecordingRow] | VisibleRows | None = None, order: Order = "plays") -> Ranked:  # fmt: skip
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
    ranked = _rank(db, groups, Genre, order)
    return Ranked(_page(ranked, limit, offset), len(ranked), hidden, unmatched,
                  statistics.diversity([i.plays for i in ranked]))  # fmt: skip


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
