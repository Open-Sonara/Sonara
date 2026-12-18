"""Sonara Flow's runs per day, kept after the runs are deleted (Phase 43).

``flow.cleanup`` deletes successful runs after ``flow.history_days`` and failed ones after twice that, so a success
rate over a longer time, worked out from the runs that are left, is too low. :func:`roll_up` adds up each finished day
into ``server_metric_days`` before anything is deleted:

* ``flow_run`` (workflow id, trigger, state): runs and their running time. Skipped runs are stored folded, one row a
  minute with a count, and are counted in full here.
* ``flow_node`` (node type, error code, state): steps and their time.
* ``flow_retry`` (node type): attempts after a step's first.

Test and dry runs, and simulated steps, don't count.

A day is replaced, not added to, so running it again changes nothing, and only by at least as many runs as it already
has: once runs of that day have been deleted, what is stored is the truth.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import FlowExecution, ServerMetricDay
from sonara.services import metrics

logger = logging.getLogger("sonara.flow.rollup")

METRICS = ("flow_run", "flow_node", "flow_retry")
MAX_CODES = 20  # error codes kept per node type and day (a module names its own); the rarest become "other"
_FAILED = ("failed", "timed_out")

Rows = dict[tuple[str, str, str, str], dict[str, int]]

_RUNS = text("""
SELECT (finished_at AT TIME ZONE 'UTC')::date AS day, workflow_id::text AS d1, trigger_kind AS d2, state AS d3,
       sum(CASE WHEN state = 'skipped' THEN 1 + skip_count ELSE 1 END) AS n,
       sum(CASE WHEN state = 'skipped' THEN 0 ELSE running_ms END) AS sum_ms,
       max(CASE WHEN state = 'skipped' THEN 0 ELSE running_ms END) AS max_ms
FROM flow_executions
WHERE finished_at >= :since AND finished_at < :until AND NOT test AND NOT dry_run
GROUP BY 1, 2, 3, 4
""")

_STEPS = text("""
SELECT day, d1, d2, d3, count(*) AS n, sum(ms) AS sum_ms, max(ms) AS max_ms, sum(retries) AS retries
FROM (
    SELECT (e.finished_at AT TIME ZONE 'UTC')::date AS day, s.node_type AS d1,
           coalesce(nullif(lower(s.error ->> 'code'), ''), '') AS d2, s.state AS d3,
           greatest(0, coalesce(extract(epoch FROM s.finished_at - s.started_at) * 1000, 0))::bigint AS ms,
           greatest(0, s.attempt - 1) AS retries
    FROM flow_steps s JOIN flow_executions e ON e.id = s.execution_id
    WHERE e.finished_at >= :since AND e.finished_at < :until AND NOT e.test AND NOT e.dry_run AND NOT s.simulated
      AND s.state IN ('completed', 'failed', 'skipped', 'cancelled')
) steps
GROUP BY 1, 2, 3, 4
""")


def _bounds(since: date, until: date) -> dict[str, datetime]:
    return {"since": datetime.combine(since, time(), UTC),
            "until": datetime.combine(until + timedelta(days=1), time(), UTC)}  # fmt: skip


def _compute(db: Session, since: date, until: date) -> dict[date, Rows]:
    """The days' rows from the runs that still exist."""
    out: dict[date, Rows] = {}
    for row in db.execute(_RUNS, _bounds(since, until)):
        _add(out, row.day, ("flow_run", row.d1, row.d2, row.d3), row.n, row.sum_ms, row.max_ms)
    steps = list(db.execute(_STEPS, _bounds(since, until)))
    kept: dict[tuple[date, str], list[str]] = {}
    for row in sorted(steps, key=lambda r: -r.n):
        codes = kept.setdefault((row.day, row.d1), [])
        if row.d2 and row.d2 not in codes and len(codes) < MAX_CODES:
            codes.append(row.d2)
    for row in steps:
        code = row.d2 if not row.d2 or row.d2 in kept[(row.day, row.d1)] else metrics.OTHER
        _add(out, row.day, ("flow_node", row.d1[:160], code[:160], row.d3), row.n, row.sum_ms, row.max_ms)
        if row.retries:
            _add(out, row.day, ("flow_retry", row.d1[:160], "", ""), row.retries, 0, 0)
    return out


def _add(out: dict[date, Rows], day: date, key: tuple[str, str, str, str], count: int, sum_ms: int, max_ms: int) -> None:  # fmt: skip
    entry = out.setdefault(day, {}).setdefault(key, {"count": 0, "sum_ms": 0, "max_ms": 0})
    entry["count"] += int(count or 0)
    entry["sum_ms"] += int(sum_ms or 0)
    entry["max_ms"] = max(entry["max_ms"], int(max_ms or 0))


def _runs(rows: Rows) -> int:
    return sum(numbers["count"] for key, numbers in rows.items() if key[0] == "flow_run")


def _stored_runs(db: Session, since: date, until: date) -> dict[date, int]:
    return {row[0]: int(row[1]) for row in db.execute(
        select(ServerMetricDay.day, func.sum(ServerMetricDay.count))
        .where(ServerMetricDay.metric == "flow_run", ServerMetricDay.day >= since, ServerMetricDay.day <= until)
        .group_by(ServerMetricDay.day))}  # fmt: skip


def _first_whole_day(db: Session, today: date) -> date:
    """The first day whose runs are all still there. Failed runs are kept longer than successful ones, so a day before
    the oldest success may have lost its successes; the oldest success' own day too, if anything is older. (Runs that
    others still hang on are kept however old they are, so they don't say anything.)"""
    from sonara.services.flow.engine import flow_settings

    plain = (
        FlowExecution.finished_at.isnot(None),
        FlowExecution.test.is_(False),
        FlowExecution.dry_run.is_(False),
    )
    parents = select(FlowExecution.parent_execution_id).where(FlowExecution.parent_execution_id.isnot(None))
    oldest = db.scalar(select(func.min(FlowExecution.finished_at)).where(*plain))
    success = db.scalar(select(func.min(FlowExecution.finished_at)).where(
        *plain, FlowExecution.state.notin_(_FAILED), FlowExecution.id.notin_(parents)))  # fmt: skip
    if success is None:
        return today - timedelta(days=flow_settings(db).history_days - 1)
    day = success.astimezone(UTC).date()
    return day if oldest is None or oldest.astimezone(UTC).date() >= day else day + timedelta(days=1)


def roll_up(db: Session, now: datetime | None = None) -> int:
    """Store every finished day whose runs are all still there. Returns the days written. Doesn't commit."""
    today = (now or utcnow()).date()
    since, until = _first_whole_day(db, today), today - timedelta(days=1)
    if since > until:
        return 0
    stored = _stored_runs(db, since, until)
    written = 0
    for day, rows in _compute(db, since, until).items():
        if _runs(rows) < stored.get(day, 0):
            continue  # some of its runs are gone (a workflow was deleted): what was stored stays
        db.execute(
            delete(ServerMetricDay).where(ServerMetricDay.day == day, ServerMetricDay.metric.in_(METRICS))
        )
        metrics.add(db, day, rows)
        written += 1
    return written


def recent(db: Session, metric: str, since: date, until: date) -> dict[date, Rows]:
    """The days of the range that may not be stored yet (today and yesterday), from Flow's own tables; a day that's
    already stored with more runs is left out."""
    today = utcnow().date()
    since, until = max(since, today - timedelta(days=1)), min(until, today)
    if since > until:
        return {}
    stored = _stored_runs(db, since, until)
    return {day: {key: n for key, n in rows.items() if key[0] == metric}
            for day, rows in _compute(db, since, until).items() if _runs(rows) >= stored.get(day, 0)}  # fmt: skip
