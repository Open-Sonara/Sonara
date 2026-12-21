"""What the server counts about itself, per UTC day (Phase 43, Sonara Insights): ``server_metric_days``.

Writing
    :func:`count` adds to today's counters in Redis (one round trip, from any thread, never raises); ``metrics.flush``
    moves them into the table every five minutes (:func:`flush`, each count exactly once, see
    :mod:`sonara.services.counters`). Code that runs in the event loop uses :func:`later`, which never waits.

Reading
    :func:`days` reads the table with what's still waiting in Redis added, :func:`first_day` says since when there is
    anything: before that day a number is unknown, not 0.

What a metric can say
    :data:`METRICS` names every metric and its dimensions. A dimension is a code from a fixed list, an id or a node
    type, never a person, a title or a file; anything else is stored as ``other``, and a value the caller doesn't
    know as ``unknown``. So the table stays small whatever a client sends, and nothing in it is about a person.

    ===================  ===========================================  ==================================================
    metric               dimensions                                   numbers
    ===================  ===========================================  ==================================================
    ``transcode``        codec, outcome, kind                         ``made``: FFmpeg's time. ``hit``: once per file
                                                                      and ten minutes, so the many range requests of
                                                                      one play are one hit
    ``task``             name, outcome                                background tasks and their time
    ``range_request``    media, delivery, kind (``range``, ``full``)  stream requests Sonara answered
    ``playback_start``   client, delivery, network                    plays that started, and the time until sound
    ``playback_stall``   client, delivery, network                    interruptions, and how long they took
    ``playback_error``   client, delivery, code                       plays that failed
    ``visualizer``       event, backend, client                       pictures that were opened, failed or were too slow
    ``streams``          scope (``all``, ``remote``)                  samples, once a minute: ``sum_ms`` / ``count`` is
                                                                      the average number of streams, ``max_ms`` the peak
    ``queue_depth``      queue                                        samples, once a minute, of the tasks waiting
    ``flow_run``         workflow id, trigger, state                  runs, and their running time (waits excluded)
    ``flow_node``        node type, error code, state                 steps, and their time
    ``flow_retry``       node type                                    attempts after the first
    ===================  ===========================================  ==================================================

    The ``flow_*`` metrics aren't counted as they happen: :mod:`sonara.services.flow.rollup` adds up finished days
    before Flow deletes its old runs, and :func:`days` adds today's runs from Flow's own tables.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import ServerMetricDay
from sonara.models.storage import DELIVERIES, NETWORKS, TRANSFER_MEDIA_TYPES
from sonara.services import counters

logger = logging.getLogger("sonara.metrics")

OTHER = "other"
UNKNOWN = "unknown"
COUNTERS = counters.DayCounters("metrics")
TRANSCODE_OUTCOMES = ("hit", "made", "failed", "timeout", "busy")
TRANSCODE_KINDS = (
    "cache",
    "live",
    "variant",
)  # for the cache, as it's sent (Subsonic's offset), a stored variant
TASK_OUTCOMES = ("succeeded", "failed", "retried")
CLIENTS = ("web", "desktop", "subsonic", "module")
PLAYBACK_ERRORS = (
    "load",
    "decode",
    "transcode",
    "network",
    "unavailable",
    "denied",
    "unsupported",
    "stalled",
)
# started: a picture was drawn; fallback: a simpler way of drawing took over; stopped: a preset was too slow; error: one
# couldn't be drawn; context_lost: the graphics driver took its context back
VISUALIZER_EVENTS = ("started", "fallback", "stopped", "error", "context_lost")
VISUALIZER_BACKENDS = ("webgl2", "canvas2d", "lite")
_SEEN = "metrics:seen:{key}"
WINDOW_S = 600

Check = Callable[[str], str | None]


def _one_of(*values: str) -> Check:
    known = frozenset(values)
    return lambda value: value if value in known else None


def _matching(pattern: str) -> Check:
    regex = re.compile(pattern)
    return lambda value: value if regex.fullmatch(value) else None


def _client(value: str) -> str | None:
    """``subsonic:<app>`` and the like are counted under the part before the colon."""
    kind = value.partition(":")[0]
    return kind if kind in CLIENTS else None


def _error(value: str) -> str | None:
    """The player's codes (``DECODE_ERROR``, ``not_found``) and the short ones."""
    code = value.lower().removesuffix("_error")
    code = {"not_supported": "unsupported", "not_found": "unavailable"}.get(code, code)
    return code if code in PLAYBACK_ERRORS else None


def _task(value: str) -> str | None:
    from sonara.worker.app import celery_app

    return value if value in celery_app.tasks else None


def _queue(value: str) -> str | None:
    from sonara.worker.app import QUEUES

    return value if value in QUEUES else None


_UUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"


_MEDIA = _one_of(*TRANSFER_MEDIA_TYPES)
_DELIVERY = _one_of(*DELIVERIES, "client_cache")  # the client's own cached copy
_PLAYED = _one_of(
    *DELIVERIES, "client_cache", "stream"
)  # players know that this server sent it, not which way
_NETWORK = _one_of(*NETWORKS)
_CODE = _matching(r"[a-z0-9_.:-]{1,80}")


@dataclass(frozen=True, slots=True)
class Metric:
    """A metric's dimensions, in order, with what each may hold. ``derived``: written by a rollup, not counted."""

    names: tuple[str, ...]
    checks: tuple[Check, ...]
    derived: bool = False


METRICS: dict[str, Metric] = {
    "transcode": Metric(
        ("codec", "outcome", "kind"),
        (_one_of("opus", "aac", "mp3", "flac"), _one_of(*TRANSCODE_OUTCOMES), _one_of(*TRANSCODE_KINDS)),
    ),
    "task": Metric(("name", "outcome"), (_task, _one_of(*TASK_OUTCOMES))),
    "range_request": Metric(("media", "delivery", "kind"), (_MEDIA, _DELIVERY, _one_of("range", "full"))),
    "playback_start": Metric(("client", "delivery", "network"), (_client, _PLAYED, _NETWORK)),
    "playback_stall": Metric(("client", "delivery", "network"), (_client, _PLAYED, _NETWORK)),
    "playback_error": Metric(("client", "delivery", "code"), (_client, _PLAYED, _error)),
    "streams": Metric(("scope",), (_one_of("all", "remote"),)),
    # Phase 44: how the pictures fare, so a browser or a preset that fails for many is noticed. Never whose, never which
    # song or preset.
    "visualizer": Metric(
        ("event", "backend", "client"), (_one_of(*VISUALIZER_EVENTS), _one_of(*VISUALIZER_BACKENDS), _client)
    ),
    "queue_depth": Metric(("queue",), (_queue,)),
    "flow_run": Metric(("workflow", "trigger", "state"), (_matching(_UUID), _CODE, _CODE), derived=True),
    "flow_node": Metric(("node", "code", "state"), (_matching(r"\S{1,160}"), _CODE, _CODE), derived=True),
    "flow_retry": Metric(("node",), (_matching(r"\S{1,160}"),), derived=True),
}

# One round trip: the counts, the longest time, and (with a "seen" key) only the first of a window.
# KEYS: the day's hash, the set of days waiting, the seen key or "". ARGV: field, n, ms, ttl, window, only-first.
_COUNT = """
if KEYS[3] ~= '' then
  if ARGV[6] == '1' then
    if not redis.call('SET', KEYS[3], '1', 'NX', 'EX', ARGV[5]) then return 0 end
  else
    redis.call('SET', KEYS[3], '1', 'EX', ARGV[5])
  end
end
redis.call('HINCRBY', KEYS[1], ARGV[1] .. '|count', ARGV[2])
local ms = tonumber(ARGV[3])
if ms > 0 then
  redis.call('HINCRBY', KEYS[1], ARGV[1] .. '|sum', ARGV[3])
  local top = tonumber(redis.call('HGET', KEYS[1], ARGV[1] .. '|max') or '0')
  if ms > top then redis.call('HSET', KEYS[1], ARGV[1] .. '|max', ARGV[3]) end
end
redis.call('EXPIRE', KEYS[1], ARGV[4])
redis.call('SADD', KEYS[2], KEYS[1])
return 1
"""


@lru_cache
def _script() -> Any:
    return get_redis().register_script(_COUNT)


def _field(metric: str, dims: Sequence[Any]) -> str | None:
    """``metric|d1|d2|d3`` with each dimension checked; None for a metric that doesn't exist."""
    spec = METRICS.get(metric)
    if spec is None or spec.derived or len(dims) > len(spec.names):
        logger.debug("not counted: no such metric or too many dimensions", extra={"metric": metric})
        return None
    values = []
    for check, value in zip(spec.checks, [*dims, *[None] * (len(spec.names) - len(dims))], strict=True):
        raw = "" if value is None else str(value).strip()
        known = check(raw) if raw else UNKNOWN
        values.append(OTHER if known is None or "|" in known else known)
    values += [""] * (3 - len(values))
    return "|".join((metric, *values))


def count(metric: str, *dims: Any, n: int = 1, ms: float = 0, once: str | None = None, seen: str | None = None,
          window_s: int = WINDOW_S) -> None:  # fmt: skip
    """Add ``n`` to today's count of a metric, and ``ms`` to its time. Never raises.

    ``once``: count only the first time this key appears within ``window_s`` seconds. ``seen``: always count, and
    make a later ``once`` with the same key wait out the window (a transcode that was just made isn't a cache hit for
    the rest of the same play). Keys stay in Redis for the window only."""
    try:
        name = _field(metric, dims)
        if name is None or n <= 0:
            return
        key = once or seen
        _script()(
            keys=[COUNTERS.key(), COUNTERS.dirty, _SEEN.format(key=key) if key else ""],
            args=[name, int(n), max(0, round(ms)), counters.TTL_S, max(1, int(window_s)), "1" if once else "0"],
        )  # fmt: skip
    except Exception:
        logger.debug("not counted", extra={"metric": metric}, exc_info=True)


def increment(metric: str, *dims: Any, n: int = 1) -> counters.Increment:
    """The same as a plain count (no time), to hand to :func:`counters.later` together with other increments."""
    name = _field(metric, dims)
    return COUNTERS, ({f"{name}|count": int(n)} if name is not None and n > 0 else {})


def later(metric: str, *dims: Any, n: int = 1) -> None:
    """Like :func:`count` without a time, for code in the event loop: the background thread writes it."""
    try:
        counters.later([increment(metric, *dims, n=n)])
    except Exception:
        logger.debug("not counted", extra={"metric": metric}, exc_info=True)


# --- flush ----------------------------------------------------------------------------------------------------------

_NUMBERS = {"count": "count", "sum": "sum_ms", "max": "max_ms"}


def _parse(values: Mapping[str, int]) -> dict[tuple[str, str, str, str], dict[str, int]]:
    out: dict[tuple[str, str, str, str], dict[str, int]] = {}
    for name, value in values.items():
        parts = name.split("|")
        if len(parts) != 5 or parts[4] not in _NUMBERS or parts[0] not in METRICS:
            continue
        key = (parts[0], parts[1], parts[2], parts[3])
        out.setdefault(key, {"count": 0, "sum_ms": 0, "max_ms": 0})[_NUMBERS[parts[4]]] = int(value)
    return out


def add(db: Session, day: date, rows: Mapping[tuple[str, str, str, str], Mapping[str, int]]) -> int:
    """Add counts to a day's rows."""
    if not rows:
        return 0
    stmt = insert(ServerMetricDay)
    stmt = stmt.on_conflict_do_update(
        index_elements=["day", "metric", "d1", "d2", "d3"],
        set_={"count": ServerMetricDay.count + stmt.excluded["count"],
              "sum_ms": ServerMetricDay.sum_ms + stmt.excluded["sum_ms"],
              "max_ms": func.greatest(ServerMetricDay.max_ms, stmt.excluded["max_ms"])},
    )  # fmt: skip
    db.execute(stmt, [{"day": day, "metric": m, "d1": a, "d2": b, "d3": c, **numbers}
                      for (m, a, b, c), numbers in sorted(rows.items())])  # fmt: skip
    return len(rows)


def flush(db: Session) -> int:
    """Move the counters into ``server_metric_days``. Returns rows touched; the counters are deleted after the
    commit."""
    touched = 0
    for claim in COUNTERS.claim(db):
        try:
            with db.begin_nested():
                touched += add(db, claim.day, _parse(claim.values))
        except Exception:
            logger.warning(
                "metrics not written; counts kept", extra={"day": claim.day.isoformat()}, exc_info=True
            )
            claim.put_back()
    return touched


# --- reading --------------------------------------------------------------------------------------------------------


def days(
    db: Session,
    metric: str,
    since: date,
    until: date,
    *,
    group_by: Sequence[str] | None = None,
    where: Mapping[str, str | Sequence[str]] | None = None,
) -> list[dict[str, Any]]:
    """A metric's numbers from ``since`` to ``until`` (UTC days, inclusive), with what isn't written yet.

    ``group_by``: ``day`` and any of the metric's dimension names (default: the day and all of them; ``()`` for one
    total). ``where``: dimension name → a value or several. Each row has the grouped values and ``count``, ``sum_ms``
    and ``max_ms`` (a missing row means nothing was counted: see :func:`first_day` for since when). Sorted by the
    grouped values."""
    spec = METRICS.get(metric)
    if spec is None:
        raise ValueError(f"no metric {metric!r}")
    names = ("day", *spec.names)
    wanted = tuple(names if group_by is None else group_by)
    unknown = [n for n in (*wanted, *(where or {})) if n not in names or (n == "day" and n in (where or {}))]
    if unknown:
        raise ValueError(f"{metric} has no dimension {unknown[0]!r}")
    columns = dict(zip(spec.names, ("d1", "d2", "d3"), strict=False))
    only = {n: {v} if isinstance(v, str) else set(v) for n, v in (where or {}).items()}

    groups: dict[tuple[Any, ...], dict[str, int]] = {}

    def add_up(key: tuple[Any, ...], numbers: Mapping[str, Any]) -> None:
        entry = groups.setdefault(key, {"count": 0, "sum_ms": 0, "max_ms": 0})
        entry["count"] += int(numbers["count"] or 0)
        entry["sum_ms"] += int(numbers["sum_ms"] or 0)
        entry["max_ms"] = max(entry["max_ms"], int(numbers["max_ms"] or 0))

    live = _live(db, metric, since, until)
    group_columns = [
        ServerMetricDay.day if n == "day" else getattr(ServerMetricDay, columns[n]) for n in wanted
    ]
    stmt = select(*group_columns, func.sum(ServerMetricDay.count).label("count"),
                  func.sum(ServerMetricDay.sum_ms).label("sum_ms"), func.max(ServerMetricDay.max_ms).label("max_ms"),
                  ).where(ServerMetricDay.metric == metric, ServerMetricDay.day >= since,
                          ServerMetricDay.day <= until)  # fmt: skip
    for name, values in only.items():
        stmt = stmt.where(getattr(ServerMetricDay, columns[name]).in_(values))
    if live.replaces:
        stmt = stmt.where(ServerMetricDay.day.notin_(live.replaces))
    if group_columns:
        stmt = stmt.group_by(*group_columns)
    for row in db.execute(stmt):
        key, numbers = (
            tuple(row[: len(wanted)]),
            dict(zip(_NUMBERS.values(), row[len(wanted) :], strict=True)),
        )
        if numbers["count"] is not None:  # a total without rows
            add_up(key, numbers)

    for day, rows in live.rows.items():
        for (_, *dims), numbers in rows.items():
            named = {"day": day, **dict(zip(spec.names, dims, strict=False))}
            if all(named[n] in values for n, values in only.items()):
                add_up(tuple(named[n] for n in wanted), numbers)
    return [{**dict(zip(wanted, key, strict=True)), **numbers} for key, numbers in sorted(groups.items())]


@dataclass(frozen=True, slots=True)
class _Live:
    """Numbers that aren't in the table yet. ``replaces``: days whose stored rows these stand in for."""

    rows: dict[date, dict[tuple[str, str, str, str], dict[str, int]]]
    replaces: frozenset[date] = frozenset()


def _live(db: Session, metric: str, since: date, until: date) -> _Live:
    if METRICS[metric].derived:
        from sonara.services.flow import rollup

        rows = rollup.recent(db, metric, since, until)
        return _Live(rows, frozenset(rows))
    return _Live({day: {key: n for key, n in _parse(COUNTERS.read(day)).items() if key[0] == metric}
                  for day in COUNTERS.days() if since <= day <= until})  # fmt: skip


def first_day(db: Session, metric: str | None = None) -> date | None:
    """The first day with a number (of one metric, or of any): nothing was recorded before it."""
    stmt = select(func.min(ServerMetricDay.day))
    if metric is not None:
        stmt = stmt.where(ServerMetricDay.metric == metric)
    stored = db.scalar(stmt)
    if stored is not None:
        return stored
    today = utcnow().date()
    if metric is not None and METRICS[metric].derived:
        return min(_live(db, metric, today - timedelta(days=1), today).rows, default=None)
    waiting = [day for day in COUNTERS.days() if day <= today
               and any(metric in (None, key[0]) for key in _parse(COUNTERS.read(day)))]  # fmt: skip
    return min(waiting, default=None)


def purge(db: Session, *, keep_days: int) -> int:
    """Delete days older than ``keep_days`` (``insights.retention.metrics``)."""
    before = utcnow().date() - timedelta(days=max(1, keep_days))
    done = db.execute(delete(ServerMetricDay).where(ServerMetricDay.day < before))
    return int(getattr(done, "rowcount", 0) or 0)


__all__ = ["METRICS", "OTHER", "UNKNOWN", "Metric", "add", "count", "days", "first_day", "flush", "increment",
           "later", "purge"]  # fmt: skip
