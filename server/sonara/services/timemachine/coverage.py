"""How much of a person's listening Sonara knows (decisions §5.3): the coverage summary and coverage per period.

``compute`` runs at the end of every rollup build and stores per source key (``native``, a migration source id or
``imported``) the first and last local day, counts (events, counted plays, known listening time, unknown durations,
day-precision and unmatched events) and counted plays per month in ``timemachine_state.coverage``. Readers apply the
person's sources (imported-history scope ``timemachine``, excluded sources) and date-range exclusions at read time,
and add the months after the watermark live (bounded raw reads), so native plays since the last build count.

States (``registry.COVERAGE_STATES``): ``sufficient`` (inside the known span of some source and at least
``registry.MIN_PLAYS`` counted plays), ``partial`` (part of it outside every span, inside a history pause, or fewer
plays), ``aggregate_only`` (only imported totals without dates reach it), ``none`` and ``excluded`` (an exclusion
range or left-out sources remove all of it). Collection pauses are recorded from 1.13 on (``PATCH /me``
``history_enabled``); earlier ones aren't known.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import MigrationSource, TimeMachineState
from sonara.services.timemachine import history, keys, registry
from sonara.services.timemachine.history import (
    LOCAL_DAY_SQL,
    HistoryScope,
    event_bounds,
    month_end,
    month_start,
    months_between,
)
from sonara.services.timemachine.periods import Period

VERSION = registry.ALGORITHM_VERSIONS["coverage"]
PAUSES_KNOWN_FROM = "1.13.0"
_COUNT_FIELDS = ("events", "plays", "listened_ms", "unknown_duration", "day_precision", "minute_precision",
                 "unmatched")  # fmt: skip

__all__ = [
    "PAUSES_KNOWN_FROM",
    "compute",
    "for_period",
    "month_plays",
    "pauses",
    "record_pause",
    "spans",
    "sufficient_months",
    "summary",
]

_SUMS = """sum(events), sum(plays), sum(listened_ms), sum(unknown_duration), sum(day_precision),
  sum(minute_precision), sum(unmatched)"""


def _fold(out: dict[str, dict[str, Any]], source: str, month: date, first: date, last: date,
          counts: list[Any]) -> None:  # fmt: skip
    entry = out.setdefault(source, {"first_day": first, "last_day": last, "months": {},
                                    **dict.fromkeys(_COUNT_FIELDS, 0)})  # fmt: skip
    entry["first_day"] = min(entry["first_day"], first)
    entry["last_day"] = max(entry["last_day"], last)
    for name, value in zip(_COUNT_FIELDS, counts, strict=True):
        entry[name] += int(value or 0)
    key = month.strftime("%Y-%m")
    entry["months"][key] = entry["months"].get(key, 0) + int(counts[1] or 0)


def _raw_by_month(db: Session, user_id: uuid.UUID, tz: str, first: date, last: date | None) -> list[Any]:
    lo, hi = event_bounds(first, last or first)
    upper = " AND le.started_at < :hi" if last is not None else ""
    day_upper = " AND " + LOCAL_DAY_SQL + " <= :last" if last is not None else ""
    return list(
        db.execute(
            text(f"""SELECT {keys.SOURCE_KEY_SQL}, date_trunc('month', {LOCAL_DAY_SQL})::date,
  min({LOCAL_DAY_SQL}), max({LOCAL_DAY_SQL}), count(*), count(*) FILTER (WHERE le.counted),
  coalesce(sum(le.played_ms), 0), count(*) FILTER (WHERE le.duration_source = 'unknown'),
  count(*) FILTER (WHERE le.time_precision = 'day'), count(*) FILTER (WHERE le.time_precision = 'minute'),
  count(*) FILTER (WHERE le.track_id IS NULL)
FROM listening_events le
WHERE le.user_id = :user_id AND le.started_at >= :lo{upper} AND {LOCAL_DAY_SQL} >= :first{day_upper}
GROUP BY 1, 2"""),  # noqa: S608 - fixed SQL
            {"user_id": user_id, "tz": tz, "lo": lo, "hi": hi, "first": first, "last": last},
        )
    )


def compute(db: Session, user_id: uuid.UUID, tz: str) -> dict[str, Any]:
    """The stored summary (run by the rollup build once every month before the watermark is aggregated): day
    rollups before ``complete_through``, raw events from there on. Every source, unfiltered."""
    state = db.get(TimeMachineState, user_id)
    ct = state.complete_through if state is not None else None
    sources: dict[str, dict[str, Any]] = {}
    if ct is not None:
        for row in db.execute(text(f"""SELECT source_key, date_trunc('month', day)::date, min(day), max(day), {_SUMS}
FROM timemachine_days WHERE user_id = :user_id AND day < :ct GROUP BY 1, 2"""),  # noqa: S608
                              {"user_id": user_id, "ct": ct}):  # fmt: skip
            _fold(sources, row[0], row[1], row[2], row[3], list(row[4:]))
    for row in _raw_by_month(db, user_id, tz, ct or date(1970, 1, 1), None):
        _fold(sources, row[0], row[1], row[2], row[3], list(row[4:]))
    total = {name: sum(s[name] for s in sources.values()) for name in _COUNT_FIELDS}
    return {
        "version": VERSION, "tz": tz, "computed_at": utc_iso(utcnow()),
        "complete_through": ct.isoformat() if ct is not None else None, **total,
        "sources": {key: {**value, "first_day": value["first_day"].isoformat(),
                          "last_day": value["last_day"].isoformat()} for key, value in sources.items()},
    }  # fmt: skip


# --- reading --------------------------------------------------------------------------------------------------------


def _stored(db: Session, sc: HistoryScope) -> tuple[dict[str, Any], TimeMachineState | None]:
    state = db.get(TimeMachineState, sc.user_id)
    stored = (state.coverage or {}) if state is not None else {}
    return (stored if stored.get("sources") is not None else {}), state


def _live_from(sc: HistoryScope, stored: dict[str, Any]) -> date | None:
    """Where live reads take over from the stored months: the watermark the summary was computed with (bounded:
    at most the last month or two), or None when nothing was stored yet."""
    if not stored:
        return None
    ct = stored.get("complete_through")
    return date.fromisoformat(ct) if ct else None


def _source_months(db: Session, sc: HistoryScope) -> tuple[dict[str, dict[date, int]], bool]:
    """Counted plays per allowed source and month: stored months before the stored watermark, live ones after.
    ``pending`` when nothing is stored yet (only the live tail of the current state, if any)."""
    stored, _ = _stored(db, sc)
    out: dict[str, dict[date, int]] = {}
    live_from = _live_from(sc, stored)
    for key, src in (stored.get("sources") or {}).items():
        if not sc.sources.allows(key):
            continue
        for month_key, plays in (src.get("months") or {}).items():
            month = date.fromisoformat(month_key + "-01")
            if live_from is not None and month >= live_from:
                continue
            out.setdefault(key, {})[month] = int(plays)
    if live_from is not None:
        for d in history.days(db, sc, live_from, sc.today):
            months = out.setdefault(d.source_key, {})
            months[month_start(d.day)] = months.get(month_start(d.day), 0) + d.plays
    return out, not stored


def month_plays(db: Session, sc: HistoryScope) -> dict[date, int]:
    """Counted plays per month (its 1st) over the allowed sources; months an exclusion range covers are left out,
    months without plays too."""
    per_source, _ = _source_months(db, sc)
    total: dict[date, int] = {}
    for months in per_source.values():
        for month, plays in months.items():
            total[month] = total.get(month, 0) + plays
    return {m: p for m, p in sorted(total.items())
            if p > 0 and not sc.exclusions.covers(m, month_end(m))}  # fmt: skip


def sufficient_months(db: Session, sc: HistoryScope) -> list[date]:
    """Months (1sts) with at least ``registry.MIN_PLAYS`` counted plays (``random`` periods choose from these)."""
    return [m for m, plays in month_plays(db, sc).items() if plays >= registry.MIN_PLAYS]


def spans(db: Session, sc: HistoryScope) -> list[dict[str, Any]]:
    """Per source key (allowed or not, ``included`` says): the first and last local day and counts, with the source's
    name. Sorted by first day."""
    stored, _ = _stored(db, sc)
    sources = dict(stored.get("sources") or {})
    live_from = _live_from(sc, stored)
    if live_from is not None:
        live = history.days(db, sc, live_from, sc.today)
        for d in live:
            entry = sources.setdefault(d.source_key, {"first_day": d.day.isoformat(), "last_day": d.day.isoformat(),
                                                      **dict.fromkeys(_COUNT_FIELDS, 0)})  # fmt: skip
            entry = sources[d.source_key] = dict(entry)
            entry["last_day"] = max(entry["last_day"], d.day.isoformat())
            entry["first_day"] = min(entry["first_day"], d.day.isoformat())
    ids = [uuid.UUID(k) for k in sources if k not in (keys.NATIVE, keys.IMPORTED)]
    names = {str(i): (n, a) for i, n, a in db.execute(select(MigrationSource.id, MigrationSource.name,
                                                             MigrationSource.adapter)
                                                      .where(MigrationSource.id.in_(ids)))} if ids else {}  # fmt: skip
    out = []
    for key, src in sources.items():
        name, adapter = names.get(key, (None, None))
        if key == keys.NATIVE:
            name = "Played in Sonara"
        elif name is None:
            name = "Imported (source removed)"
        out.append({"key": key, "kind": "native" if key == keys.NATIVE else "imported", "name": name,
                    "adapter": adapter, "included": sc.sources.allows(key), "first_day": src["first_day"],
                    "last_day": src["last_day"], **{n: int(src.get(n) or 0) for n in _COUNT_FIELDS}})  # fmt: skip
    out.sort(key=lambda s: (s["first_day"], s["key"]))
    return out


def _gaps(months: dict[date, int], first: date | None, last: date | None) -> list[dict[str, Any]]:
    if first is None or last is None:
        return []
    out: list[dict[str, Any]] = []
    for month in months_between(first, last):
        if months.get(month):
            continue
        if out and out[-1]["_next"] == month:
            out[-1]["end"], out[-1]["months"] = month.strftime("%Y-%m"), out[-1]["months"] + 1
        else:
            out.append({"start": month.strftime("%Y-%m"), "end": month.strftime("%Y-%m"), "months": 1})
        out[-1]["_next"] = month_end(month) + timedelta(days=1)
    for gap in out:
        gap.pop("_next")
    return out


def pauses(db: Session, sc: HistoryScope) -> list[dict[str, Any]]:
    """History-collection pauses recorded since 1.13: ``[{from, to}]`` (ISO instants; ``to`` null while paused)."""
    state = db.get(TimeMachineState, sc.user_id)
    return [{"from": _instant(p.get("from")), "to": _instant(p.get("to"))} for p in (state.pauses or [])] \
        if state is not None else []  # fmt: skip


def _instant(value: Any) -> str | None:
    """A stored instant as answers write it (pauses stored before 1.13.0's release may carry an offset)."""
    return utc_iso(datetime.fromisoformat(str(value))) if value else None


def _pause_days(sc: HistoryScope, items: list[dict[str, Any]]) -> list[tuple[date, date]]:
    zone = ZoneInfo(sc.tz)
    out = []
    for p in items:
        start = datetime.fromisoformat(p["from"]).astimezone(zone).date()
        end = datetime.fromisoformat(p["to"]).astimezone(zone).date() if p.get("to") else sc.today
        out.append((start, end))
    return out


def summary(db: Session, sc: HistoryScope) -> dict[str, Any]:
    """The person's coverage (``GET /timemachine/coverage``): first and last known listen, sources with their spans
    (``included`` per the person's settings), counts, imported totals without dates, gaps (months with no plays
    between the first and last known listen), pauses and warnings. ``pending`` until the first build stored one:
    ``counts`` is null then (not zero: nothing was counted yet) and ``sources`` holds only the recent days."""
    stored, state = _stored(db, sc)
    bounds = history.first_last(db, sc)
    first, last = bounds if bounds is not None else (None, None)
    srcs = spans(db, sc)
    included = [s for s in srcs if s["included"]]
    counts = {n: sum(s[n] for s in included) for n in _COUNT_FIELDS}
    per_month = month_plays(db, sc)
    gaps = _gaps(per_month, first, last) if stored else []
    totals = history.aggregates_only(db, sc)
    paused = pauses(db, sc)
    warnings = []
    if any(not s["included"] and s["events"] for s in srcs):
        warnings.append(registry.warning("imported_excluded"))
    if gaps:
        warnings.append(registry.warning("gaps"))
    if counts["unknown_duration"]:
        warnings.append(registry.warning("unknown_durations"))
    if counts["day_precision"]:
        warnings.append(registry.warning("day_precision"))
    if totals.plays:
        warnings.append(registry.warning("aggregate_only_tracks"))
    if paused:
        warnings.append(registry.warning("history_paused"))
    return {
        "pending": not stored, "status": state.status if state is not None else "empty",
        "data_version": sc.data_version, "computed_at": stored.get("computed_at"),
        "last_built_at": utc_iso(state.last_built_at) if state is not None else None, "tz": sc.tz,
        "first_day": first.isoformat() if first else None, "last_day": last.isoformat() if last else None,
        "sources": srcs, "counts": counts if stored else None,
        "aggregate_only": {"plays": totals.plays, "recordings": totals.recordings, "sources": totals.sources},
        "gaps": gaps, "pauses": paused, "pauses_known_from": PAUSES_KNOWN_FROM, "warnings": warnings,
    }  # fmt: skip


def _union(items: list[tuple[date, date]]) -> list[tuple[date, date]]:
    out: list[tuple[date, date]] = []
    for a, b in sorted(items):
        if out and a <= out[-1][1] + timedelta(days=1):
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _overlap_days(items: list[tuple[date, date]], first: date, last: date) -> int:
    return sum(max(0, (min(b, last) - max(a, first)).days + 1) for a, b in items)


def for_period(db: Session, sc: HistoryScope, period: Period) -> dict[str, Any]:
    """Coverage of one period: ``{state, warnings, sources, counts, covered_days, days}`` (see the module docstring).
    Reads the period's day totals (rollups or a bounded raw range) and the stored source spans."""
    first, last = period.start_day, period.end_day
    srcs = spans(db, sc)
    allowed = _union([(date.fromisoformat(s["first_day"]), date.fromisoformat(s["last_day"]))
                      for s in srcs if s["included"]])  # fmt: skip
    if not srcs:
        bounds = history.first_last(db, sc)
        allowed = [bounds] if bounds is not None else []
    days_ = history.days(db, sc, first, min(last, sc.today)) if first <= sc.today else []
    counts = {"events": 0, "plays": 0, "listened_ms": 0, "unknown_duration": 0, "day_precision": 0,
              "unmatched": 0, "active_days": len({d.day for d in days_ if d.plays})}  # fmt: skip
    by_source: dict[str, int] = {}
    for d in days_:
        for name in ("events", "plays", "listened_ms", "unknown_duration", "day_precision", "unmatched"):
            counts[name] += getattr(d, name)
        by_source[d.source_key] = by_source.get(d.source_key, 0) + d.plays
    covered = _overlap_days(allowed, first, min(last, sc.today))
    paused = _overlap_days(_pause_days(sc, pauses(db, sc)), first, last)
    totals = history.aggregates_only(db, sc)
    aggregate_overlap = any(
        s.get("first_played") is not None and s.get("last_played") is not None
        and s["first_played"].astimezone(UTC).date() <= last and s["last_played"].astimezone(UTC).date() >= first
        for s in totals.sources
    )  # fmt: skip
    left_out = [s for s in srcs if not s["included"]
                and date.fromisoformat(s["first_day"]) <= last and date.fromisoformat(s["last_day"]) >= first]  # fmt: skip
    if sc.exclusions.covers(first, last):
        state = "excluded"
    elif covered == 0:
        state = "excluded" if left_out else "aggregate_only" if aggregate_overlap else "none"
    elif counts["plays"] >= registry.MIN_PLAYS and covered == period.days and not paused:
        state = "sufficient"
    else:
        state = "partial"
    warnings = []
    if allowed and first < allowed[0][0]:
        warnings.append(registry.warning("starts_before_history"))
    if allowed and last > allowed[-1][1]:
        warnings.append(registry.warning("ends_after_history"))
    active = {month_start(d.day) for d in days_ if d.plays}
    if covered and period.days >= 28:
        a, b = max(first, allowed[0][0]), min(last, allowed[-1][1], sc.today)
        if a <= b and any(m not in active for m in months_between(a, b)):
            warnings.append(registry.warning("gaps"))
    if counts["unknown_duration"]:
        warnings.append(registry.warning("unknown_durations"))
    if counts["day_precision"]:
        warnings.append(registry.warning("day_precision"))
    if aggregate_overlap:
        warnings.append(registry.warning("aggregate_only_tracks"))
    if left_out:
        warnings.append(registry.warning("imported_excluded"))
    if paused:
        warnings.append(registry.warning("history_paused"))
    names = {s["key"]: s["name"] for s in srcs}
    return {"state": state, "warnings": warnings, "counts": counts, "covered_days": covered, "days": period.days,
            "sources": [{"key": k, "name": names.get(k), "plays": p} for k, p in sorted(by_source.items())]}  # fmt: skip


# --- pauses ---------------------------------------------------------------------------------------------------------


def record_pause(db: Session, user_id: uuid.UUID, *, enabled: bool, at: datetime | None = None) -> None:
    """``history_enabled`` changed (``PATCH /me``): open a pause when it went off, close the open one when it came
    back on. Recorded for everyone (Time Machine may be used later)."""
    from sonara.services.timemachine import aggregates

    at = at or utcnow()
    aggregates.ensure_state(db, user_id, build=False)
    state = db.get(TimeMachineState, user_id, populate_existing=True)
    assert state is not None
    items = [dict(p) for p in (state.pauses or [])]
    open_ = items and items[-1].get("to") is None
    if not enabled and not open_:
        items.append({"from": utc_iso(at), "to": None})
    elif enabled and open_:
        items[-1]["to"] = utc_iso(at)
    else:
        return
    state.pauses = items
    db.flush()
