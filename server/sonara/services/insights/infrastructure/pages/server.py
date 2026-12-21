"""The server (58.45): streams at the same time, conversions, background work, queues, caches and the Visualizer's failures.
Numbers about the machine, never about who listens to what."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from sonara.core.redis import get_redis
from sonara.models import ScheduledTask
from sonara.services.insights.infrastructure.pages.bandwidth import conversions
from sonara.services.insights.infrastructure.sections import Nothing, Page, known
from sonara.services.insights.infrastructure.server import task_label
from sonara.services.insights.query import Period
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare

__all__ = ["page"]

TASKS = ["tasks", "task_failures", "task_retries", "task_success_rate", "task_time"]
VISUALIZER = ["visualizer_starts", "visualizer_errors", "visualizer_stops", "visualizer_lost", "visualizer_fallbacks",
              "visualizer_problems_per_100"]  # fmt: skip


def page(ctx: Context, period: Period, compare: Compare | None) -> dict[str, Any]:
    found = Page(ctx, "server", dataset="server", period=period, compare=compare)
    found.add("health", lambda: _health(ctx))
    found.add("streams", lambda: _streams(found))
    found.add("conversions", lambda: conversions(found))
    found.add("tasks", lambda: _tasks(ctx, found))
    found.add("queues", lambda: _queues(found))
    found.add("caches", lambda: _caches(ctx), fresh_s=300)
    found.add("visualizer", lambda: _visualizer(ctx, found))
    return found.out()


def _health(ctx: Context) -> list[dict[str, Any]]:
    from sonara.services import health

    redis = get_redis()
    parts = (
        ("database", "Database", health.check_database(ctx.db)), ("redis", "Redis", health.check_redis(redis)),
        ("workers", "Workers", health.check_workers(redis)), ("scheduler", "Scheduler", health.check_scheduler(redis)),
    )  # fmt: skip
    return [{"key": key, "label": label, "status": h.status, "detail": h.detail, "latency_ms": h.latency_ms,
             "last_heartbeat_at": h.last_heartbeat_at} for key, label, h in parts]  # fmt: skip


def _streams(page: Page) -> dict[str, Any]:
    from sonara.services.storage import streams

    now = streams.sample()
    metrics = ["streams_average", "streams_peak"]
    return {
        "now": {"streams": now[0], "remote": now[1]} if now is not None else None,
        "total": page.ask("server", metrics, compare=True),
        "over_time": page.ask("server", metrics, [page.grain]),
        "by_scope": page.ask("server", metrics, ["scope"]),
    }


def _tasks(ctx: Context, page: Page) -> dict[str, Any]:
    """Background tasks, and the scheduled ones whose last run failed. Why is on the Tasks page: the text of an error can
    hold paths."""
    failing = ctx.db.execute(
        select(ScheduledTask.task_name, ScheduledTask.last_run_at)
        .where(ScheduledTask.last_status == "failed", ScheduledTask.entity_id.is_(None)).order_by(ScheduledTask.task_name)
    )  # fmt: skip
    return {
        "total": page.ask("server", TASKS, compare=True),
        "over_time": page.ask("server", ["tasks", "task_failures", "task_retries"], [page.grain]),
        "by_task": page.ask(
            "server", TASKS, ["task"], limit=20, sort=[{"by": "task_failures", "direction": "desc"}]
        ),
        "slowest": page.ask(
            "server", TASKS, ["task"], limit=10, sort=[{"by": "task_time", "direction": "desc"}]
        ),
        "failing_now": [{"task": name, "label": task_label(name), "last_run_at": at} for name, at in failing],
    }


def _queues(page: Page) -> dict[str, Any]:
    from sonara.worker.app import QUEUES

    metrics, redis = ["queue_average", "queue_peak"], get_redis()
    return {
        "now": [{"queue": q, "label": q.capitalize(), "waiting": int(redis.llen(q) or 0)} for q in QUEUES],
        "by_queue": page.ask("server", metrics, ["queue"], limit=50),
        "over_time": page.ask("server", metrics, [page.grain]),
    }


def _visualizer(ctx: Context, page: Page) -> dict[str, Any]:
    """Pictures that failed, were too slow or got lost, as devices reported them. Which presets, only people see for
    themselves."""
    from sonara.services.visualizer import config

    found = page.ask("server", VISUALIZER, compare=True)
    if not known(found):
        on = config.enabled(ctx.db)
        raise Nothing(
            "No Visualizer was opened in this period." if on else "The Visualizer is off on this server."
        )
    return {
        "total": found,
        "over_time": page.ask("server", ["visualizer_starts", *VISUALIZER[1:4]], [page.grain]),
        "by_drawing": page.ask("server", VISUALIZER, ["drawing"]),
        "by_client": page.ask("server", VISUALIZER, ["client"]),
    }


def _caches(ctx: Context) -> list[dict[str, Any]]:
    """The two caches with a limit: converted files, and this server's copies of remote ones."""
    from sonara.services.library import transcode
    from sonara.services.storage import cache

    files, size = transcode.cache_usage()
    limit = int(transcode._settings(ctx.db).transcoding.cache_limit_gb) * 1024**3
    remote = cache.summary(ctx.db)
    return [
        _cache("conversions", "Converted files", files, size, limit, True),
        _cache(
            "remote",
            "Copies of remote files",
            remote["entries"],
            remote["used_bytes"],
            remote["max_bytes"],
            remote["enabled"],
        ),
    ]


def _cache(key: str, label: str, files: int, size: int, limit: int, enabled: bool) -> dict[str, Any]:
    return {"key": key, "label": label, "files": files, "bytes": size, "limit_bytes": limit,
            "percent": round(100 * size / limit, 1) if limit else None, "enabled": enabled}  # fmt: skip
