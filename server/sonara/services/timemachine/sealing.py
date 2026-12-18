"""Summarizing old plays for good (Phase 43, decisions §17, IL16): the plays of a month become sums, and the single plays
are deleted. Only when the server's owner chose a limit (``insights.retention.raw_plays``; ``insights/retention.py``).

**What stays.** The month's rollup rows, marked ``sealed``: per day and source (``timemachine_days``), per hour, device,
list, quality and network (``listening_hours``), per recording and source with what it counted on each of its days
(``timemachine_months.by_day``), and the sessions (``listening_sessions``). ``history.py`` reads them beside raw events, so
every count, ranking, streak and first play stays what it was. What needs single plays doesn't work for that time any
more: the list of plays, the order of a session, which recording was played at what hour or on which device.

**The rule.** A play is either an event or counted in sealed rows, never both, never neither. So sealed rows are never
rebuilt, whatever changes (``aggregates.py`` leaves them alone), and plays that arrive later for those months are ordinary
events beside them until the next run adds them.

**Sealing a month** (:func:`seal`) is one transaction under the person's lock: its rollups are built again from the events
and compared with what was stored (a difference refuses: the numbers were wrong, or something is changing them, and the
next run looks again); what each recording counted per day is worked out from the events and added up against the days,
the hours and the months; the events are deleted, exactly as many as were counted; and the readers are asked for the
month before and after. Any difference undoes it all.

**Afterwards.** Merged recordings (:func:`renamed`), recordings deleted for good (:func:`detached`), devices that go
(:func:`client_renamed`) and deletions (:func:`forget`) change the sealed rows themselves. A deletion takes days and
recordings exactly. The hours and the sessions of a day only part of which is deleted don't say what was what: the hours
of what is left of such a day are "not known" from then on, and its sessions go.
"""

from __future__ import annotations

import json
import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import (
    DateTime,
    Integer,
    Interval,
    Select,
    bindparam,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    ImportedPlayStatistic,
    TimeMachineDirty,
    TimeMachineMonth,
    TimeMachineState,
    User,
)
from sonara.services import imported_history
from sonara.services.timemachine import aggregates, counting, history, keys, preferences, sessions
from sonara.services.timemachine.counting import COUNT_NAMES, LOCAL_DAY_SQL, NO_HOUR
from sonara.services.timemachine.exclusions import ExclusionSet
from sonara.services.timemachine.history import ROW_COUNTS, SourceFilter, month_end, month_start

__all__ = [
    "Outcome",
    "Removed",
    "anybodys",
    "border",
    "client_renamed",
    "clients_cleared",
    "detached",
    "first_open_month",
    "forget",
    "held",
    "matched",
    "months",
    "of_tracks",
    "plays_on",
    "private_plays",
    "recordings",
    "recounted",
    "renamed",
    "seal",
    "session_changed",
    "sessions_cleared",
    "waiting",
]

# ``by_day``'s ``t``: how ``user_track_statistics`` counts (``privacy.rebuild_track_statistics``): plays, completed plays,
# plays that ended before that, skips.
_TALLY = ("count(*) FILTER (WHERE e.was_counted)", "count(*) FILTER (WHERE e.was_completed)",
          "count(*) FILTER (WHERE e.was_counted AND e.was_ended AND NOT e.was_completed)",
          "count(*) FILTER (WHERE e.was_skipped)")  # fmt: skip
_EVENTS = f"""SELECT * FROM (SELECT {counting.EVENT_SQL}, le.counted AS was_counted, le.completed AS was_completed,
    le.skipped AS was_skipped, le.ended_at IS NOT NULL AS was_ended
  FROM listening_events le WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi OFFSET 0) x
WHERE x.day BETWEEN :first AND :last"""  # noqa: S608 - fixed SQL
_DAY_JSON = ("jsonb_strip_nulls(jsonb_build_object("
             + ", ".join(f"'{n}', nullif({counting._COUNTERS[n]}, 0)" for n in COUNT_NAMES)
             + f", 't', jsonb_build_array({', '.join(_TALLY)})))")  # fmt: skip
_COUNTS_OF = ", ".join(f"{n} bigint" for n in COUNT_NAMES)


# --- what there is --------------------------------------------------------------------------------------------------


def border(today: date, days: int) -> date:
    """Plays of the months before this one may go when they are kept ``days`` days: no play younger than that does."""
    return month_start(today - timedelta(days=days))


def held(db: Session, user_id: uuid.UUID) -> bool:
    """Whether the person has plays that are only left in sums."""
    state = db.get(TimeMachineState, user_id)
    return state is not None and state.sealed_before is not None


def recordings(
    db: Session,
    user: User,
    *,
    tracks: Collection[uuid.UUID] | None = None,
    keys_: Collection[str] | None = None,
    imported: imported_history.Scope = "statistics",
    private: bool = True,
    since: date | None = None,
) -> list[history.RecordingRow]:
    """What readers of single plays (``imported_history.mine``) miss: per recording, the plays that are only left in sums.
    ``tracks``, ``keys_``: only these; ``since``: only days from then on; ``private`` False: without the days that had
    a private session (which of their plays were private isn't known any more). Empty, after one lookup, for people who have
    none: without a limit for single plays, everybody."""
    if not held(db, user.id):
        return []
    sc = history.scope(db, user, ensure=False, imported=imported)
    wanted = None
    if tracks is not None or keys_ is not None:
        wanted = [*(keys_ or ()), *(f"t:{t}" for t in tracks or ())]
    found = history.summarized(db, sc, keys=wanted, since=since, private=private)
    return list(found.values())


def months(
    db: Session, user: User, *, imported: imported_history.Scope = "statistics", since: date | None = None
) -> Select[uuid.UUID | None, int]:
    """``(track_id, plays)`` of the summarized months (from the first whole one after ``since`` on), for a reader that counts
    in SQL: to put beside the single plays of ``imported_history.mine``."""
    m, prefs = TimeMachineMonth, imported_history.get(db, user)
    found = select(m.track_id, m.plays).where(
        m.user_id == user.id, m.sealed, m.plays > 0, m.track_id.is_not(None)
    )
    if not prefs.includes(imported):
        found = found.where(m.source_key == keys.NATIVE)
    elif prefs.excluded_source_ids:
        found = found.where(m.source_key.not_in([str(i) for i in prefs.excluded_source_ids]))
    return found if since is None else found.where(m.month >= since)


def anybodys(people: Collection[uuid.UUID], native: Collection[uuid.UUID]) -> Select[Any]:
    """``(track_id, plays, at)`` of the summarized plays of these people together, without the days with a private session
    (which of their plays were private isn't known any more), and of ``native`` only those in Sonara."""
    rows = text("""SELECT m.track_id, sum((d.value->>'plays')::int)::int AS plays,
  max((m.month + (d.key::int - 1))::timestamp AT TIME ZONE s.tz) AS at
FROM timemachine_months m JOIN timemachine_state s ON s.user_id = m.user_id
CROSS JOIN LATERAL jsonb_each(m.by_day) d
WHERE m.user_id = ANY(:summed_people) AND m.sealed AND m.track_id IS NOT NULL AND d.value ? 'plays'
  AND (m.source_key = 'native' OR NOT m.user_id = ANY(:summed_native))
  AND NOT EXISTS (SELECT 1 FROM private_sessions p WHERE p.user_id = m.user_id
    AND p.started_at < (m.month + d.key::int)::timestamp AT TIME ZONE s.tz
    AND p.ends_at > (m.month + (d.key::int - 1))::timestamp AT TIME ZONE s.tz)
GROUP BY m.track_id""").bindparams(summed_people=list(people), summed_native=list(native))  # fmt: skip
    found = rows.columns(track_id=UUID(as_uuid=True), plays=Integer, at=DateTime(timezone=True)).subquery(
        "summed"
    )
    return select(found.c.track_id, found.c.plays, found.c.at)


def of_tracks(track_ids: Collection[uuid.UUID]) -> list[Any]:
    """Conditions on ``TimeMachineMonth``: anybody's summarized plays of these tracks. Reads nothing where nobody has any."""
    people = select(TimeMachineState.user_id).where(TimeMachineState.sealed_before.is_not(None))
    m = TimeMachineMonth
    return [m.user_id.in_(people), in_values(m.track_id, list(track_ids)), m.sealed]


def first_open_month(db: Session, user_id: uuid.UUID, before: date) -> date | None:
    """The earliest month before ``before`` with plays kept one by one (in the time zone its rollups are in)."""
    tz = db.scalar(select(TimeMachineState.tz).where(TimeMachineState.user_id == user_id))
    if tz is None:
        return None
    lo, hi = history.event_bounds(history.EPOCH, before - timedelta(days=1))
    first = db.scalar(text(f"""SELECT min(day) FROM (SELECT {LOCAL_DAY_SQL} AS day FROM listening_events le
  WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi ORDER BY le.started_at LIMIT 500) e
WHERE day < :before"""), {"user_id": user_id, "tz": tz, "lo": lo, "hi": hi, "before": before})  # fmt: skip  # noqa: S608
    return month_start(first) if first is not None else None


# --- sealing a month ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """``sealed``; ``waiting`` (the month's rollups aren't ready: ``reason``); ``refused`` (the numbers differ: ``reason``
    says where; nothing was deleted). Of :func:`recounted`: ``right``, ``corrected`` or ``waiting``."""

    status: str
    month: date
    events: int = 0
    plays: int = 0
    reason: str | None = None


class _Differs(Exception):
    """Something doesn't add up: nothing is deleted."""


def recounted(db: Session, user: User, month: date) -> Outcome:
    """Count ``month``'s rollups again from its single plays and compare: ``right``, ``corrected`` (they were wrong and are
    right now) or ``waiting`` (they aren't ready). Summarized plays can't be counted again. Runs in the caller's
    transaction, under the person's lock."""
    user_id, last = user.id, month_end(month)
    aggregates.lock(db, user_id)
    state = db.get(TimeMachineState, user_id, populate_existing=True)
    tz = preferences.zone_name(db, user)
    gap = preferences.get(db, user_id).session_gap_min
    if (state is None or state.tz != tz or state.algorithm_version != aggregates.ALGORITHM_VERSION
            or state.complete_through is None or state.complete_through <= last
            or state.session_gap_min != gap or state.sessions_through is None or state.sessions_through <= last):  # fmt: skip
        return Outcome("waiting", month, reason="not_counted")
    following = last + timedelta(days=1)
    if db.scalar(select(func.count()).select_from(TimeMachineDirty).where(
            TimeMachineDirty.user_id == user_id, TimeMachineDirty.month <= following)):  # fmt: skip
        return Outcome("waiting", month, reason="being_counted")
    lo, hi = history.event_bounds(month, last)
    params = {"user_id": user_id, "tz": tz, "lo": lo, "hi": hi, "first": month, "last": last}
    # nothing else changes these plays until this is done; ones that are added meanwhile show up in the counts below
    db.execute(text(f"""SELECT count(*) FROM (SELECT 1 FROM listening_events le WHERE le.user_id = :user_id
  AND le.started_at >= :lo AND le.started_at < :hi AND {LOCAL_DAY_SQL} BETWEEN :first AND :last FOR UPDATE) e"""),  # noqa: S608
               params)  # fmt: skip
    stored = _fingerprint(db, params)
    aggregates.build_month(db, user_id, tz, month)
    aggregates.build_sessions(db, user_id, tz, gap, month, last)
    db.flush()
    if _fingerprint(db, params) != stored:
        state.data_version += 1
        db.flush()
        return Outcome("corrected", month, reason="rollups")
    return Outcome("right", month)


def seal(db: Session, user: User, month: date) -> Outcome:
    """Turn the single plays of ``month`` into sums (see the module docstring). Runs in the caller's transaction; what it
    writes is undone when it refuses, apart from a corrected month. Months go oldest first: the caller asks
    :func:`first_open_month`."""
    counted = recounted(db, user, month)
    if counted.status == "waiting":
        return counted
    if counted.status == "corrected":
        return Outcome("refused", month, reason="rollups")  # they're right now; the next run goes on
    state = db.get_one(TimeMachineState, user.id)
    last = month_end(month)
    lo, hi = history.event_bounds(month, last)
    params = {"user_id": user.id, "tz": state.tz, "lo": lo, "hi": hi, "first": month, "last": last}
    try:
        with db.begin_nested():
            events, plays = _seal(db, user, state, month, params)
    except _Differs as exc:
        db.expire(state)
        return Outcome("refused", month, reason=str(exc))
    db.expire(state)
    return Outcome("sealed", month, events, plays)


def _fingerprint(db: Session, params: dict[str, Any]) -> tuple[Any, ...]:
    """What the month's rollups say, apart from the names of recordings (those may have been corrected since)."""
    out: list[Any] = []
    for table, columns, when in (
        ("timemachine_days", ("day", "source_key", *COUNT_NAMES, "first_at", "last_at"), "day"),
        ("listening_hours", ("day", "hour", "source_key", *counting.DIMENSIONS,
                             *(n for n in COUNT_NAMES if n != "day_precision")), "day"),
        ("timemachine_months", ("source_key", "recording_key", *ROW_COUNTS, "day_mask", "first_at", "last_at"),
         "month"),
        ("listening_sessions", ("first_event_id", "day", "started_at", "ended_at", "source_key", "client_key",
                                "gap_min", "events", "plays", "listened_ms", "tracks", "truncated"), "day"),
    ):  # fmt: skip
        row = ", ".join(f"r.{c}::text" for c in columns)
        out.append(
            db.execute(
                text(f"""SELECT count(*), md5(string_agg(h, '' ORDER BY h)) FROM (
  SELECT md5(concat_ws('|', {row})) AS h FROM {table} r
  WHERE r.user_id = :user_id AND NOT r.sealed AND r.{when} BETWEEN :first AND :last) x"""),  # noqa: S608
                params,
            ).one()
        )
    return tuple(tuple(r) for r in out)


def _seal(
    db: Session, user: User, state: TimeMachineState, month: date, params: dict[str, Any]
) -> tuple[int, int]:
    user_id = user.id
    before = _answers(db, user, month)
    _by_day(db, params)
    _check(db, params)
    events, plays = db.execute(text("""SELECT coalesce(sum(events), 0), coalesce(sum(plays), 0) FROM timemachine_days
WHERE user_id = :user_id AND NOT sealed AND day BETWEEN :first AND :last"""), params).one()  # fmt: skip
    _imported_totals(db, params)
    following = month_end(month) + timedelta(days=1)
    if state.sealed_before is None or following > state.sealed_before:
        open_ = _last_ends(db, user_id, str(params["tz"]), following)
        db.execute(update(TimeMachineState).where(TimeMachineState.user_id == user_id)
                   .values(sealed_before=following, sealed_open=open_))  # fmt: skip
    _mark(db, user_id, month)
    deleted = db.execute(
        text(f"""DELETE FROM listening_events le WHERE le.user_id = :user_id
  AND le.started_at >= :lo AND le.started_at < :hi AND {LOCAL_DAY_SQL} BETWEEN :first AND :last"""),  # noqa: S608
        params,
    )
    if int(getattr(deleted, "rowcount", 0) or 0) != int(events):
        raise _Differs("events")  # a play was added meanwhile
    db.execute(update(TimeMachineState).where(TimeMachineState.user_id == user_id)
               .values(data_version=TimeMachineState.data_version + 1))  # fmt: skip
    db.expire(state)
    if _answers(db, user, month) != before:
        raise _Differs("answers")
    return int(events), int(plays)


def _answers(db: Session, user: User, month: date) -> tuple[Any, ...]:
    """What the readers say about the month, everything counted."""
    last = month_end(month)
    sc = replace(
        history.statistics_scope(db, user, ensure=False), sources=SourceFilter(), exclusions=ExclusionSet()
    )
    days = history.days(db, sc, month, last)
    hours = history.hours(
        db, sc, month, last, by=("hour", "source_key", "client_key", "context_type", "source_kind")
    )
    rows = history.recordings(db, sc, month, last, played_only=False)
    split = sessions.rows(db, sc, month, last)
    return (
        [(d.day, d.source_key, d.counts()) for d in days],
        [(g.by, g.counts()) for g in hours],
        [(r.key, r.first_at, r.last_at, r.sources, *(getattr(r, n) for n in ROW_COUNTS)) for r in rows],
        history.unique_days(db, sc, month, last),
        [(s.id, s.started_at, s.ended_at, s.events, s.plays, s.listened_ms, s.tracks) for s in split.rows],
    )


def _by_day(db: Session, params: dict[str, Any]) -> None:
    """Fill ``by_day`` of the month's recording rows from the events."""
    db.execute(text(f"""UPDATE timemachine_months m SET by_day = s.by_day FROM (
  SELECT g.source_key, g.recording_key, jsonb_object_agg(g.n::text, g.c) AS by_day FROM (
    SELECT e.source_key, CASE WHEN e.track_id IS NOT NULL THEN 't:' || e.track_id::text ELSE 'x:' || e.ext_id::text END
      AS recording_key, extract(day FROM e.day)::int AS n, {_DAY_JSON} AS c
    FROM ({_EVENTS}) e WHERE e.track_id IS NOT NULL OR e.ext_id IS NOT NULL GROUP BY 1, 2, 3) g
  GROUP BY 1, 2) s
WHERE m.user_id = :user_id AND m.month = :first AND NOT m.sealed AND m.source_key = s.source_key
  AND m.recording_key = s.recording_key"""), params)  # fmt: skip  # noqa: S608
    named: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for source, title, artist, n, counts in db.execute(
        text(f"""SELECT e.source_key, e.title_s, e.artist_s,
  extract(day FROM e.day)::int, {_DAY_JSON}
FROM ({_EVENTS}) e WHERE e.track_id IS NULL AND e.ext_id IS NULL GROUP BY 1, 2, 3, 4"""),  # noqa: S608
        params,
    ):
        found = named[(source, keys.snapshot_key(title, artist))]
        found[str(n)] = _added(found.get(str(n)), counts)
    if named:
        db.execute(text("""UPDATE timemachine_months m SET by_day = s.by_day
FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS s(source_key text, recording_key text, by_day jsonb)
WHERE m.user_id = :user_id AND m.month = :first AND NOT m.sealed AND m.source_key = s.source_key
  AND m.recording_key = s.recording_key"""),
                   {**params, "rows": json.dumps([{"source_key": s, "recording_key": k, "by_day": d}
                                                  for (s, k), d in named.items()])})  # fmt: skip


def _added(one: Mapping[str, Any] | None, other: Mapping[str, Any]) -> dict[str, Any]:
    """Two days' counts of a recording as one."""
    out = dict(one or {})
    for name, value in other.items():
        if name == "t":
            out["t"] = [a + b for a, b in zip(out.get("t") or (0, 0, 0, 0), value, strict=True)]
        else:
            out[name] = int(out.get(name) or 0) + int(value)
    return out


def _check(db: Session, params: dict[str, Any]) -> None:
    """The recordings' days add up to their months, to the days and to the hours."""
    zero = [f"coalesce(s.{n}, 0)" for n in ROW_COUNTS]
    wrong = db.scalar(text(f"""SELECT count(*) FROM timemachine_months m LEFT JOIN LATERAL (
  SELECT {", ".join(f"sum(c.{n}) AS {n}" for n in ROW_COUNTS)}
  FROM jsonb_each(m.by_day) d CROSS JOIN LATERAL jsonb_to_record(d.value) AS c({_COUNTS_OF})) s ON true
WHERE m.user_id = :user_id AND m.month = :first AND NOT m.sealed AND (m.by_day IS NULL
  OR ({", ".join("m." + n for n in ROW_COUNTS)}) IS DISTINCT FROM ({", ".join(zero)}))"""), params)  # fmt: skip  # noqa: S608
    if wrong:
        raise _Differs("recordings")
    hours = ("day", *(n for n in COUNT_NAMES))
    summed = ", ".join("coalesce(sum(events) FILTER (WHERE hour = -1), 0) AS day_precision" if n == "day_precision"
                       else f"coalesce(sum({n}), 0) AS {n}" for n in COUNT_NAMES)  # fmt: skip
    for what, query in (
        ("days", f"""SELECT m.month + (d.key::int - 1) AS day, m.source_key,
    {", ".join(f"coalesce(sum(c.{n}), 0) AS {n}" for n in COUNT_NAMES)}
  FROM timemachine_months m CROSS JOIN LATERAL jsonb_each(m.by_day) d
  CROSS JOIN LATERAL jsonb_to_record(d.value) AS c({_COUNTS_OF})
  WHERE m.user_id = :user_id AND m.month = :first AND NOT m.sealed GROUP BY 1, 2"""),  # noqa: S608
        ("hours", f"""SELECT day, source_key, {summed} FROM listening_hours
  WHERE user_id = :user_id AND NOT sealed AND day BETWEEN :first AND :last GROUP BY 1, 2"""),  # noqa: S608
    ):  # fmt: skip
        wrong = db.scalar(
            text(f"""SELECT count(*) FROM (SELECT * FROM timemachine_days
  WHERE user_id = :user_id AND NOT sealed AND day BETWEEN :first AND :last) t
FULL JOIN ({query}) s ON s.day = t.day AND s.source_key = t.source_key
WHERE ({", ".join("t." + n for n in hours)}) IS DISTINCT FROM ({", ".join("s." + n for n in hours)})"""),  # noqa: S608
            params,
        )
        if wrong:
            raise _Differs(what)


def _imported_totals(db: Session, params: dict[str, Any]) -> None:
    """Totals a source gave (``imported_play_statistics``) count together with the plays after the moment they were read
    (``as_of``). Of summarized plays only the day is known, so for totals read in this month the plays after that
    moment are counted now. Later months are counted by their days."""
    db.execute(text(f"""UPDATE imported_play_statistics a SET sealed_after = jsonb_build_array(
  coalesce((a.sealed_after->>0)::bigint, 0) + s.plays, coalesce((a.sealed_after->>1)::bigint, 0) + s.skips,
  coalesce((a.sealed_after->>2)::bigint, 0) + s.ms)
FROM (
  SELECT i.id, count(le.id) FILTER (WHERE le.counted) AS plays, count(le.id) FILTER (WHERE le.skipped) AS skips,
    coalesce(sum(le.played_ms), 0) AS ms
  FROM imported_play_statistics i LEFT JOIN listening_events le ON le.user_id = i.user_id AND le.track_id = i.track_id
    AND le.started_at > i.as_of AND le.started_at >= :lo AND le.started_at < :hi
    AND {LOCAL_DAY_SQL} BETWEEN :first AND :last
  WHERE i.user_id = :user_id AND i.track_id IS NOT NULL AND (i.as_of AT TIME ZONE :tz)::date BETWEEN :first AND :last
  GROUP BY i.id) s
WHERE a.id = s.id"""), params)  # fmt: skip  # noqa: S608


def _last_ends(db: Session, user_id: uuid.UUID, tz: str, day: date) -> list[dict[str, Any]]:
    """When the last play before the local day ``day`` ended, per source and device, where a play after it may still go on
    with the same session (``sessions.py``: whether it does depends on the gap, then)."""
    at = datetime.combine(day, time.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)
    reach = sessions.LOOKBACK + timedelta(minutes=sessions.MAX_GAP_MIN)
    stmt = text(f"""SELECT DISTINCT ON (e.source_key, e.client_key) e.source_key, e.client_key,
  least(CASE WHEN e.stopped_at > e.started_at THEN e.stopped_at
             WHEN NOT e.unknown AND e.played_ms > 0 THEN e.started_at + e.played_ms * interval '1 ms'
             ELSE e.started_at END, e.started_at + :lookback) AS ended
FROM (SELECT {counting.EVENT_SQL}, le.ended_at AS stopped_at FROM listening_events le
  WHERE le.user_id = :user_id AND le.started_at >= :lo AND le.started_at < :hi
    AND le.time_precision IS DISTINCT FROM 'day') e
WHERE e.day < :day
ORDER BY e.source_key, e.client_key, e.started_at DESC, e.id DESC""").bindparams(  # noqa: S608 - fixed SQL
        bindparam("lookback", type_=Interval()))  # fmt: skip
    rows = db.execute(stmt, {"user_id": user_id, "tz": tz, "lo": at - reach, "hi": at + timedelta(days=1), "day": day,
                             "lookback": sessions.LOOKBACK})  # fmt: skip
    return [
        {"source_key": source, "client_key": client, "ended": history.in_utc(ended).isoformat()}
        for source, client, ended in rows
        if ended + timedelta(minutes=sessions.MAX_GAP_MIN) >= at
    ]


_HOUR_COUNTS = tuple(n for n in COUNT_NAMES if n != "day_precision")


def _mark(db: Session, user_id: uuid.UUID, month: date) -> None:
    """The month's rows become sealed, added to those that are already (plays that came later)."""
    params = {"user_id": user_id, "first": month, "last": month_end(month)}
    later = _rows(db, "m.month = :first AND NOT m.sealed AND EXISTS (SELECT 1 FROM timemachine_months s WHERE "
                      "s.user_id = m.user_id AND s.month = m.month AND s.source_key = m.source_key "
                      "AND s.recording_key = m.recording_key AND s.sealed)", params)  # fmt: skip
    if later:
        _into(db, user_id, later)
    db.execute(text("UPDATE timemachine_months SET sealed = true WHERE user_id = :user_id AND month = :first "
                    "AND NOT sealed"), params)  # fmt: skip
    for table, pk, names, dated in (
        ("timemachine_days", ("user_id", "day", "source_key", "sealed"), COUNT_NAMES, True),
        ("listening_hours", ("user_id", "day", "hour", "source_key", *counting.DIMENSIONS, "sealed"), _HOUR_COUNTS,
         False),
    ):  # fmt: skip
        columns = [*pk[:-1], *names, *(("first_at", "last_at") if dated else ())]
        sums = ", ".join(f"{n} = {table}.{n} + EXCLUDED.{n}" for n in names)
        if dated:
            sums += (f", first_at = least({table}.first_at, EXCLUDED.first_at), "
                     f"last_at = greatest({table}.last_at, EXCLUDED.last_at)")  # fmt: skip
        db.execute(
            text(f"""WITH moved AS (
  DELETE FROM {table} WHERE user_id = :user_id AND NOT sealed AND day BETWEEN :first AND :last RETURNING *)
INSERT INTO {table} ({", ".join(columns)}, sealed) SELECT {", ".join(columns)}, true FROM moved
ON CONFLICT ({", ".join(pk)}) DO UPDATE SET {sums}"""),  # noqa: S608
            params,
        )
    db.execute(text("UPDATE listening_sessions SET sealed = true WHERE user_id = :user_id AND NOT sealed "
                    "AND day BETWEEN :first AND :last"), params)  # fmt: skip


# --- recording rows in Python (a few at a time) ---------------------------------------------------------------------

_MONTH_COLUMNS = tuple(c.name for c in TimeMachineMonth.__table__.columns)


def _rows(db: Session, where: str, params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Rows ``m`` of ``timemachine_months`` of one person, taken out of the table."""
    found = db.execute(
        text(f"""WITH gone AS (DELETE FROM timemachine_months m WHERE m.user_id = :user_id AND {where}
RETURNING m.*) SELECT * FROM gone"""),  # noqa: S608
        dict(params),
    ).mappings()
    return [dict(r) for r in found]


def _into(db: Session, user_id: uuid.UUID, rows: Iterable[dict[str, Any]]) -> None:
    """Add rows to the sealed ones: those of the same month, source and recording become one."""
    wanted: dict[tuple[date, str, str], dict[str, Any]] = {}
    for row in rows:
        key = (row["month"], row["source_key"], row["recording_key"])
        wanted[key] = _joined(wanted[key], row) if key in wanted else {**row, "sealed": True}
    if not wanted:
        return
    there = _rows(db, """m.sealed AND (m.month, m.source_key, m.recording_key) IN (
  SELECT * FROM unnest(CAST(:months AS date[]), CAST(:sources AS text[]), CAST(:keys AS text[])))""",
                  {"user_id": user_id, "months": [k[0] for k in wanted], "sources": [k[1] for k in wanted],
                   "keys": [k[2] for k in wanted]})  # fmt: skip
    for row in there:
        key = (row["month"], row["source_key"], row["recording_key"])
        wanted[key] = _joined(row, wanted[key])
    aggregates.store_rows(
        db, "timemachine_months", [{c: row[c] for c in _MONTH_COLUMNS} for row in wanted.values()]
    )


def _joined(one: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    out = {**one, "sealed": True}
    for name in ROW_COUNTS:
        out[name] = int(one[name]) + int(other[name])
    out["day_mask"] = int(one["day_mask"]) | int(other["day_mask"])
    out["first_at"] = min((v for v in (one["first_at"], other["first_at"]) if v is not None), default=None)
    out["last_at"] = max((v for v in (one["last_at"], other["last_at"]) if v is not None), default=None)
    for name in ("title", "artist", "album"):
        out[name] = one[name] if one[name] is not None else other[name]
    out["by_day"] = dict(one["by_day"] or {})
    for n, counts in (other["by_day"] or {}).items():
        out["by_day"][n] = _added(out["by_day"].get(n), counts)
    return out


def _day_start(month: date, n: int, tz: str) -> datetime:
    return datetime.combine(month.replace(day=n), time.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def _without(row: dict[str, Any], days: Collection[int], tz: str) -> dict[str, Any] | None:
    """The row without what it counted on those days of the month (None: nothing is left). When its first or last play
    was among them, only the day of the next one is known: its start stands for it."""
    left = {n: counts for n, counts in row["by_day"].items() if int(n) not in days}
    if not left:
        return None
    out = {**row, "by_day": left}
    for name in ROW_COUNTS:
        out[name] = sum(int(c.get(name) or 0) for c in left.values())
    played = sorted(int(n) for n, c in left.items() if c.get("plays"))
    before = sorted(int(n) for n, c in row["by_day"].items() if c.get("plays"))
    out["day_mask"] = sum(1 << (n - 1) for n in played)
    if not played:
        out["first_at"] = out["last_at"] = None
        return out
    if played[0] != before[0]:
        out["first_at"] = _day_start(row["month"], played[0], tz)
    if played[-1] != before[-1]:
        out["last_at"] = _day_start(row["month"], played[-1], tz)
    return out


# --- deleting -------------------------------------------------------------------------------------------------------


@dataclass
class Removed:
    """What a deletion takes out of summarized months. ``tracks``: library recordings whose statistics change;
    ``blurred``: days of which only a part goes, whose hours and sessions go with it."""

    events: int = 0
    plays: int = 0
    listened_ms: int = 0
    first: date | None = None
    last: date | None = None
    tracks: set[uuid.UUID] = field(default_factory=set)
    blurred: int = 0

    def days(self, found: Iterable[date]) -> None:
        for day in found:
            self.first = day if self.first is None or day < self.first else self.first
            self.last = day if self.last is None or day > self.last else self.last


Spans = Sequence[tuple[date, date]]


def forget(
    db: Session,
    user_id: uuid.UUID,
    *,
    spans: Spans | None = None,
    recordings: Collection[str] | None = None,
    sources: Collection[str] | None = None,
    dry_run: bool = False,
) -> Removed:
    """Take plays out of the person's sealed rows: of these days, of these recordings (recording keys), of these sources,
    all that are given at once. ``dry_run`` only counts. The caller deletes the events, rebuilds the statistics of
    ``tracks`` and tells everyone who follows the history."""
    out = Removed()
    state = db.get(TimeMachineState, user_id, populate_existing=True)
    if state is None or state.sealed_before is None or (recordings is not None and not recordings):
        return out
    edge = state.sealed_before - timedelta(days=1)
    cut = [
        (a, min(b, edge)) for a, b in (spans if spans is not None else [(history.EPOCH, edge)]) if a <= edge
    ]
    if not cut or (sources is not None and not sources):
        return out
    cut = history.merge_spans(cut)
    if not dry_run:
        aggregates.lock(db, user_id)
        db.flush()
    if recordings is None:
        _forget_days(db, user_id, cut, sources, state.tz, out, dry_run)
    else:
        _forget_recordings(db, user_id, cut, recordings, sources, state.tz, out, dry_run)
    if dry_run or not out.events:
        return out
    ended = [o for o in state.sealed_open or [] if not (out.last == edge and _touched(o, sources))]
    left = db.scalar(
        text("SELECT 1 FROM timemachine_days WHERE user_id = :u AND sealed LIMIT 1"), {"u": user_id}
    )
    db.execute(update(TimeMachineState).where(TimeMachineState.user_id == user_id).values(
        sealed_open=ended if left else [], sealed_before=state.sealed_before if left else None,
        data_version=TimeMachineState.data_version + 1))  # fmt: skip
    if len(ended) != len(
        state.sealed_open or []
    ):  # the plays after the border begin sessions of their own now
        aggregates.invalidate(db, user_id, spans=[(state.sealed_before, state.sealed_before)])
    _totals_by_day(db, user_id, out.tracks)
    db.expire(state)
    return out


def _touched(entry: Mapping[str, Any], sources: Collection[str] | None) -> bool:
    return sources is None or entry.get("source_key") in sources


def _totals_by_day(db: Session, user_id: uuid.UUID, tracks: Collection[uuid.UUID] | None) -> None:
    """Summarized plays after imported totals were read: from now on counted by their days (``_imported_totals``)."""
    stmt = update(ImportedPlayStatistic).where(
        ImportedPlayStatistic.user_id == user_id, ImportedPlayStatistic.sealed_after.is_not(None)
    )
    if tracks is not None:
        stmt = stmt.where(ImportedPlayStatistic.track_id.in_(list(tracks)))
    db.execute(stmt.values(sealed_after=None).execution_options(synchronize_session=False))


def _where(cut: Spans, sources: Collection[str] | None, column: str = "day") -> tuple[str, dict[str, Any]]:
    parts: list[str] = []
    params: dict[str, Any] = {}
    for i, (a, b) in enumerate(cut):
        parts.append(f"{column} BETWEEN :a{i} AND :b{i}")
        params[f"a{i}"], params[f"b{i}"] = a, b
    sql = f"({' OR '.join(parts)})"
    if sources is not None:
        sql += " AND source_key = ANY(:sources)"
        params["sources"] = sorted(sources)
    return sql, params


def _forget_days(db: Session, user_id: uuid.UUID, cut: Spans, sources: Collection[str] | None, tz: str, out: Removed,
                 dry_run: bool) -> None:  # fmt: skip
    """Whole days of some sources: every rollup knows them exactly."""
    where, params = _where(cut, sources)
    params["user_id"] = user_id
    row = db.execute(text(f"""SELECT coalesce(sum(events), 0), coalesce(sum(plays), 0), coalesce(sum(listened_ms), 0),
  min(day), max(day) FROM timemachine_days WHERE user_id = :user_id AND sealed AND events > 0 AND {where}"""),  # noqa: S608
                     params).one()  # fmt: skip
    out.events, out.plays, out.listened_ms = int(row[0]), int(row[1]), int(row[2])
    if row[3] is not None:
        out.days((row[3], row[4]))
    if dry_run or not out.events:
        return
    for table in ("timemachine_days", "listening_hours", "listening_sessions"):
        db.execute(text(f"DELETE FROM {table} WHERE user_id = :user_id AND sealed AND {where}"), params)  # noqa: S608
    _reaching_into(db, user_id, cut, sources, tz)
    months = {m for a, b in cut for m in history.months_between(a, b)}
    whole = sorted(m for m in months if any(a <= m and month_end(m) <= b for a, b in cut))
    src = " AND m.source_key = ANY(:sources)" if sources is not None else ""
    base: dict[str, Any] = {"user_id": user_id, "sources": sorted(sources or ())}
    out.tracks.update(_whole(db, whole, src, base))
    partly = sorted(months - set(whole))
    if partly:
        kept = []
        for found in _rows(db, f"m.sealed AND m.month = ANY(:months){src}", {**base, "months": partly}):
            gone = _in(found["month"], cut)
            if found["track_id"] is not None and any(int(n) in gone for n in found["by_day"]):
                out.tracks.add(found["track_id"])
            rest = _without(found, gone, tz)
            if rest is not None:
                kept.append(rest)
        _into(db, user_id, kept)


def _whole(db: Session, months: list[date], src: str, params: dict[str, Any]) -> list[uuid.UUID]:
    if not months:
        return []
    stmt = text(f"""WITH gone AS (DELETE FROM timemachine_months m WHERE m.user_id = :user_id AND m.sealed
  AND m.month = ANY(:months){src} RETURNING m.track_id)
SELECT DISTINCT track_id FROM gone WHERE track_id IS NOT NULL""")  # noqa: S608 - fixed conditions
    return list(db.scalars(stmt, {**params, "months": months}))


def _in(month: date, cut: Spans) -> set[int]:
    last = month_end(month)
    return {
        n for a, b in cut for n in range(max(a, month).day, min(b, last).day + 1) if a <= last and b >= month
    }


def _reaching_into(
    db: Session, user_id: uuid.UUID, cut: Spans, sources: Collection[str] | None, tz: str
) -> None:
    """Sessions that began on a day before and went on into one of these."""
    src = " AND source_key = ANY(:sources)" if sources is not None else ""
    zone = ZoneInfo(tz)
    for a, b in cut:
        db.execute(text(f"""DELETE FROM listening_sessions WHERE user_id = :u AND sealed AND started_at < :hi
  AND ended_at > :lo AND day >= :near{src}"""),  # noqa: S608
                   {"u": user_id, "lo": datetime.combine(a, time.min, tzinfo=zone),
                    "hi": datetime.combine(b + timedelta(days=1), time.min, tzinfo=zone),
                    "near": a - sessions.BEFORE, "sources": sorted(sources or ())})  # fmt: skip


def _forget_recordings(db: Session, user_id: uuid.UUID, cut: Spans, recordings: Collection[str],
                       sources: Collection[str] | None, tz: str, out: Removed, dry_run: bool) -> None:  # fmt: skip
    """Some recordings: their rows know their days exactly. What is left of such a day has no hours any more."""
    params: dict[str, Any] = {"user_id": user_id, "keys": sorted(recordings), "sources": sorted(sources or ()),
                              "first": month_start(cut[0][0]), "last": cut[-1][1]}  # fmt: skip
    where = "m.sealed AND m.recording_key = ANY(:keys) AND m.month BETWEEN :first AND :last"
    if sources is not None:
        where += " AND m.source_key = ANY(:sources)"
    found = [dict(r) for r in db.execute(text(f"SELECT m.* FROM timemachine_months m WHERE m.user_id = :user_id AND {where}"),  # noqa: S608
                                         params).mappings()] if dry_run else _rows(db, where, params)  # fmt: skip
    kept: list[dict[str, Any]] = []
    gone: dict[tuple[date, str], dict[str, Any]] = {}
    for row in found:
        days = _in(row["month"], cut) & {int(n) for n in row["by_day"]}
        for n in days:
            counts, at = row["by_day"][str(n)], (row["month"].replace(day=n), row["source_key"])
            gone[at] = _added(gone.get(at), counts)
        if days and row["track_id"] is not None:
            out.tracks.add(row["track_id"])
        rest = _without(row, days, tz) if days else row
        if rest is not None:
            kept.append(rest)
    for counts in gone.values():
        out.events += int(counts.get("events") or 0)
        out.plays += int(counts.get("plays") or 0)
        out.listened_ms += int(counts.get("listened_ms") or 0)
    out.days(day for day, _ in gone)
    if dry_run:
        out.blurred = _left_days(db, user_id, gone)
        return
    _into(db, user_id, kept)
    if not gone:
        return
    out.blurred = _take(db, user_id, gone, tz)
    _reaching_into(db, user_id, history.merge_spans((d, d) for d, _ in gone), {s for _, s in gone}, tz)


def _changes(gone: Mapping[tuple[date, str], Mapping[str, Any]]) -> str:
    return json.dumps([{"day": day.isoformat(), "source_key": source, **{n: int(c.get(n) or 0) for n in COUNT_NAMES}}
                       for (day, source), c in gone.items()])  # fmt: skip


def _left_days(db: Session, user_id: uuid.UUID, gone: Mapping[tuple[date, str], Mapping[str, Any]]) -> int:
    return int(
        db.scalar(
            text(f"""SELECT count(DISTINCT t.day) FROM timemachine_days t
JOIN jsonb_to_recordset(CAST(:gone AS jsonb)) AS g(day date, source_key text, {_COUNTS_OF})
  ON g.day = t.day AND g.source_key = t.source_key
WHERE t.user_id = :u AND t.sealed AND t.events > g.events"""),  # noqa: S608
            {"u": user_id, "gone": _changes(gone)},
        )
        or 0
    )


def _take(
    db: Session, user_id: uuid.UUID, gone: Mapping[tuple[date, str], Mapping[str, Any]], tz: str
) -> int:
    """Take counts away from days, whose hours become one row that says nothing but the day. Returns how many days still
    have plays."""
    params = {"u": user_id, "gone": _changes(gone), "tz": tz}
    given = f"jsonb_to_recordset(CAST(:gone AS jsonb)) AS g(day date, source_key text, {_COUNTS_OF})"
    less = ", ".join(f"{n} = greatest(t.{n} - g.{n}, 0)" for n in COUNT_NAMES
                     if n not in ("day_precision", "minute_precision"))  # fmt: skip
    # ``first_at`` and ``last_at`` would still say when a play was that is gone
    db.execute(
        text(f"""UPDATE timemachine_days t SET {less}, day_precision = greatest(t.events - g.events, 0),
  minute_precision = 0, first_at = t.day::timestamp AT TIME ZONE :tz, last_at = t.day::timestamp AT TIME ZONE :tz
FROM {given} WHERE t.user_id = :u AND t.sealed AND t.day = g.day AND t.source_key = g.source_key"""),  # noqa: S608
        params,
    )
    db.execute(
        text(f"""DELETE FROM listening_hours t USING {given}
WHERE t.user_id = :u AND t.sealed AND t.day = g.day AND t.source_key = g.source_key"""),  # noqa: S608
        params,
    )
    db.execute(
        text(f"""DELETE FROM timemachine_days t USING {given} WHERE t.user_id = :u AND t.sealed AND t.day = g.day
  AND t.source_key = g.source_key AND t.events = 0"""),  # noqa: S608
        params,
    )
    names = ", ".join(_HOUR_COUNTS)
    made = db.execute(
        text(f"""INSERT INTO listening_hours (user_id, day, hour, source_key, sealed, {names})
SELECT t.user_id, t.day, {NO_HOUR}, t.source_key, true, {", ".join("t." + n for n in _HOUR_COUNTS)}
FROM timemachine_days t JOIN {given} ON t.day = g.day AND t.source_key = g.source_key
WHERE t.user_id = :u AND t.sealed RETURNING day"""),  # noqa: S608
        params,
    ).all()
    return len({row[0] for row in made})


def session_changed(
    db: Session, user_id: uuid.UUID, source_key: str, client_key: str, first: datetime, last: datetime
) -> int:
    """Plays of this source and device from ``first`` to ``last`` go that are still kept one by one: a summarized session
    that went on into them can't be counted again and goes too."""
    state = db.get(TimeMachineState, user_id, populate_existing=True)
    if state is None or state.sealed_before is None:
        return 0
    gone = db.execute(text("""DELETE FROM listening_sessions WHERE user_id = :u AND sealed AND source_key = :s
  AND client_key = :c AND started_at <= :last AND ended_at >= :first AND day >= :near"""),
                      {"u": user_id, "s": source_key, "c": client_key, "first": first, "last": last,
                       "near": state.sealed_before - sessions.BEFORE})  # fmt: skip
    count = int(getattr(gone, "rowcount", 0) or 0)
    if count:
        state.sealed_open = [o for o in state.sealed_open or []
                             if (o.get("source_key"), o.get("client_key")) != (source_key, client_key)]  # fmt: skip
        state.data_version += 1
        db.flush()
        aggregates.invalidate(db, user_id, spans=[(state.sealed_before, state.sealed_before)])
    return count


# --- what changes their names ---------------------------------------------------------------------------------------


def _people(db: Session, user_id: uuid.UUID | None = None) -> list[uuid.UUID]:
    stmt = select(TimeMachineState.user_id).where(TimeMachineState.sealed_before.is_not(None))
    if user_id is not None:
        stmt = stmt.where(TimeMachineState.user_id == user_id)
    return list(db.scalars(stmt.order_by(TimeMachineState.user_id)))


def _counted_again(db: Session, user_id: uuid.UUID) -> None:
    db.execute(update(TimeMachineState).where(TimeMachineState.user_id == user_id)
               .values(data_version=TimeMachineState.data_version + 1)
               .execution_options(synchronize_session="fetch"))  # fmt: skip


def renamed(db: Session, old: str, new: str, *, user_id: uuid.UUID | None = None,
            source_key: str | None = None) -> set[uuid.UUID]:  # fmt: skip
    """The recording ``old`` is ``new`` now (two were merged, an imported play was matched): the sealed rows follow, for
    everyone or one person, all sources or one. Returns the people it changed something for; the caller rebuilds their
    statistics of the recordings where those aren't moved another way."""
    changed: set[uuid.UUID] = set()
    for person in _people(db, user_id):
        params: dict[str, Any] = {"user_id": person, "old": old, "source": source_key}
        where = "m.sealed AND m.recording_key = :old" + (" AND m.source_key = :source" if source_key else "")
        there = db.scalar(text(f"SELECT 1 FROM timemachine_months m WHERE m.user_id = :user_id AND {where} LIMIT 1"),  # noqa: S608
                          params)  # fmt: skip
        if there is None:
            continue
        aggregates.lock(db, person)
        rows = _rows(db, where, params)
        for row in rows:
            row["recording_key"] = new
            row["track_id"], row["external_recording_id"] = keys.track_id(new), keys.external_id(new)
        _into(db, person, rows)
        tracks = {t for t in (keys.track_id(old), keys.track_id(new)) if t is not None}
        if tracks:
            _totals_by_day(db, person, tracks)
        _counted_again(db, person)
        changed.add(person)
    return changed


_WAITING = """FROM timemachine_months m JOIN external_recordings r ON r.id = m.external_recording_id
JOIN tracks t ON t.id = r.local_track_id WHERE m.sealed AND m.track_id IS NULL AND m.user_id = ANY(:people)"""


def waiting(db: Session, user_id: uuid.UUID | None = None) -> set[uuid.UUID]:
    """People with summarized plays of recordings the library has by now (:func:`matched`)."""
    people = _people(db, user_id)
    return (
        set(db.scalars(text(f"SELECT DISTINCT m.user_id {_WAITING}"), {"people": people}))
        if people
        else set()
    )


def matched(db: Session, user_id: uuid.UUID) -> set[uuid.UUID]:
    """Summarized plays of recordings that weren't in the library and are now belong to its tracks. Returns the tracks;
    the caller rebuilds their statistics."""
    people = _people(db, user_id)
    if not people:
        return set()
    found = db.execute(text(f"SELECT DISTINCT r.id, r.local_track_id {_WAITING}"), {"people": people}).all()
    for recording, track in found:
        renamed(db, f"x:{recording}", f"t:{track}", user_id=user_id)
    return {track for _, track in found}


def detached(
    db: Session, names: Mapping[uuid.UUID, tuple[str | None, str | None, str | None]]
) -> set[uuid.UUID]:
    """These recordings are deleted for good: their plays are known by title, artists and album from now on."""
    changed: set[uuid.UUID] = set()
    if not names:
        return changed
    for person in _people(db):
        params = {"user_id": person, "ids": list(names)}
        there = db.scalar(text("SELECT 1 FROM timemachine_months m WHERE m.user_id = :user_id AND m.sealed "
                               "AND m.track_id = ANY(:ids) LIMIT 1"), params)  # fmt: skip
        if there is None:
            continue
        aggregates.lock(db, person)
        rows = _rows(db, "m.sealed AND m.track_id = ANY(:ids)", params)
        for row in rows:
            title, artist, album = names[row["track_id"]]
            row["title"], row["artist"], row["album"] = title or row["title"], artist or row["artist"], album
            row["recording_key"], row["track_id"] = keys.snapshot_key(row["title"], row["artist"]), None
            for counts in row["by_day"].values():
                counts["unmatched"] = int(counts.get("events") or 0)
        _into(db, person, rows)
        _recount_unmatched(db, person, rows)
        _counted_again(db, person)
        changed.add(person)
    return changed


def _recount_unmatched(db: Session, user_id: uuid.UUID, rows: Iterable[Mapping[str, Any]]) -> None:
    """Days count the plays of recordings that aren't in the library: they're more now. Which hour those were isn't
    known, so the hours say it of none of them."""
    more: dict[tuple[date, str], dict[str, Any]] = {}
    for row in rows:
        for n, counts in row["by_day"].items():
            at = (row["month"].replace(day=int(n)), row["source_key"])
            more[at] = {
                "unmatched": int((more.get(at) or {}).get("unmatched") or 0) + int(counts.get("events") or 0)
            }
    db.execute(text(f"""UPDATE timemachine_days t SET unmatched = least(t.unmatched + g.unmatched, t.events)
FROM jsonb_to_recordset(CAST(:gone AS jsonb)) AS g(day date, source_key text, {_COUNTS_OF})
WHERE t.user_id = :u AND t.sealed AND t.day = g.day AND t.source_key = g.source_key"""),  # noqa: S608
               {"u": user_id, "gone": _changes(more)})  # fmt: skip


def _regroup(
    db: Session, user_id: uuid.UUID, where: str, values: Mapping[str, str], params: Mapping[str, Any]
) -> int:
    """Give sealed hours other dimensions (SQL by column); rows that are the same then become one."""
    group = ("user_id", "day", "hour", "source_key", *counting.DIMENSIONS)
    taken = ", ".join(f"{values.get(c, c)} AS {c}" for c in group)
    stmt = text(f"""WITH moved AS (
  DELETE FROM listening_hours WHERE user_id = :user_id AND sealed AND {where} RETURNING *
), named AS (SELECT {taken}, {", ".join(_HOUR_COUNTS)} FROM moved), done AS (
  INSERT INTO listening_hours ({", ".join(group)}, sealed, {", ".join(_HOUR_COUNTS)})
  SELECT {", ".join(group)}, true, {", ".join(f"sum({n})" for n in _HOUR_COUNTS)} FROM named GROUP BY {", ".join(group)}
  ON CONFLICT ({", ".join(group)}, sealed) DO UPDATE SET
    {", ".join(f"{n} = listening_hours.{n} + EXCLUDED.{n}" for n in _HOUR_COUNTS)} RETURNING 1)
SELECT count(*) FROM moved""")  # noqa: S608 - fixed names
    return int(db.scalar(stmt, {"user_id": user_id, **params}) or 0)


def client_renamed(db: Session, user_id: uuid.UUID, old: str, new: str) -> None:
    """A device is gone and its plays keep its name (``counting.py``'s client keys)."""
    state = db.get(TimeMachineState, user_id)
    if state is None or state.sealed_before is None:
        return
    _regroup(db, user_id, "client_key = :old", {"client_key": "CAST(:new AS text)"}, {"old": old, "new": new})
    db.execute(text("UPDATE listening_sessions SET client_key = :new WHERE user_id = :u AND sealed "
                    "AND client_key = :old"), {"u": user_id, "old": old, "new": new})  # fmt: skip
    state.sealed_open = [
        {**o, "client_key": new} if o.get("client_key") == old else o for o in state.sealed_open or []
    ]
    state.data_version += 1
    db.flush()


def clients_cleared(db: Session, user_id: uuid.UUID, before: date) -> int:
    """Forget which devices summarized plays before the local day ``before`` came from (an app's name stays)."""
    if not held(db, user_id):
        return 0
    params = {"before": before}
    named = "(client_key LIKE 'd:%' OR client_key LIKE 'l:%')"
    changed = _regroup(db, user_id, f"day < :before AND {named}", {"client_key": "''::text"}, params)
    sql = f"UPDATE listening_sessions SET client_key = '' WHERE user_id = :u AND sealed AND day < :before AND {named}"  # noqa: S608
    found = db.execute(text(sql), {"u": user_id, **params})
    if changed or int(getattr(found, "rowcount", 0) or 0):
        _counted_again(db, user_id)
    return changed


def sessions_cleared(db: Session, user_id: uuid.UUID, before: date) -> int:
    """Delete the summarized sessions that began before the local day ``before``."""
    if not held(db, user_id):
        return 0
    found = db.execute(text("DELETE FROM listening_sessions WHERE user_id = :u AND sealed AND day < :before"),
                       {"u": user_id, "before": before})  # fmt: skip
    count = int(getattr(found, "rowcount", 0) or 0)
    if count:
        _counted_again(db, user_id)
    return count


def private_plays(db: Session, user_id: uuid.UUID, tz: str, first: date | None, last: date | None
                  ) -> list[tuple[date, str, str, int, int, int, int, int]]:  # fmt: skip
    """Summarized plays of the days with a private session: which of them were private isn't known any more, so whoever
    takes private plays out takes all of them. ``(day, source key, recording key, events, plays, skipped, completed, ms)``."""
    state = db.get(TimeMachineState, user_id)
    if state is None or state.sealed_before is None:
        return []
    edge = state.sealed_before - timedelta(days=1)
    days = history.private_days(db, user_id, tz, min(edge, last) if last is not None else edge)
    days = {d for d in days if first is None or d >= first}
    if not days:
        return []
    rows = db.execute(text("""SELECT m.month + (d.key::int - 1) AS day, m.source_key, m.recording_key,
  coalesce((d.value->>'events')::bigint, 0), coalesce((d.value->>'plays')::bigint, 0),
  coalesce((d.value->>'skipped')::bigint, 0), coalesce((d.value->>'completed')::bigint, 0),
  coalesce((d.value->>'listened_ms')::bigint, 0)
FROM timemachine_months m CROSS JOIN LATERAL jsonb_each(m.by_day) d
WHERE m.user_id = :u AND m.sealed AND m.month = ANY(:months) AND m.month + (d.key::int - 1) = ANY(:days)"""),
                      {"u": user_id, "months": sorted({month_start(d) for d in days}), "days": sorted(days)})  # fmt: skip
    return [(r[0], r[1], r[2], int(r[3]), int(r[4]), int(r[5]), int(r[6]), int(r[7])) for r in rows]


def plays_on(
    db: Session, user_id: uuid.UUID, wanted: Iterable[tuple[str, date]]
) -> dict[tuple[str, date], int]:
    """How often recordings were played (or started) on days that are summarized: what an import compares with."""
    pairs = list(dict.fromkeys(wanted))
    if not pairs or not held(db, user_id):
        return {}
    rows = db.execute(text("""SELECT m.recording_key, m.month + (d.key::int - 1), sum((d.value->>'events')::int)
FROM timemachine_months m CROSS JOIN LATERAL jsonb_each(m.by_day) d
WHERE m.user_id = :u AND m.sealed AND m.recording_key = ANY(:keys) AND m.month = ANY(:months) GROUP BY 1, 2"""),
                      {"u": user_id, "keys": sorted({k for k, _ in pairs}),
                       "months": sorted({month_start(d) for _, d in pairs})})  # fmt: skip
    there = {(key, day): int(n or 0) for key, day, n in rows}
    return {pair: there[pair] for pair in pairs if there.get(pair)}
