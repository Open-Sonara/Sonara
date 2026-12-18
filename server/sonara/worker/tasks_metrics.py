"""The server's own numbers (Phase 43, Sonara Insights): writing counters down, and the daily measurements. Thin, like
``worker/tasks.py``.

- ``metrics.flush`` (every five minutes): counters from Redis into ``server_metric_days``.
- ``metrics.daily``: sizes by category (``storage_category_days``; folders are only walked here), the library's totals
  (``library_snapshots``), and what's kept too long or about an account that's gone. Each step stands alone: one that
  fails doesn't keep the others from running.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks.metrics")


def _record(task_name: str, entity_id: str | None, error: str | None) -> None:
    with session_scope() as db:
        scheduling.record_result(db, task_name, uuid.UUID(entity_id) if entity_id else None, error=error)


@celery_app.task(name="metrics.flush", queue="default")
def metrics_flush(entity_id: str | None = None) -> int:
    """Move the day counters of ``services/metrics.py`` into the database."""
    from sonara.services import metrics

    try:
        with session_scope() as db:
            written = metrics.flush(db)
    except Exception as exc:
        _record("metrics.flush", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("metrics.flush", entity_id, None)
    return written


@celery_app.task(name="metrics.daily", queue="default")
def metrics_daily(entity_id: str | None = None) -> dict[str, Any]:
    """Measure sizes and the library, and delete what's older than the retention settings."""
    from sonara.services import acquisition_log, metrics
    from sonara.services.insights import config
    from sonara.services.library import snapshots
    from sonara.services.storage import metering, sizes

    def in_session(work: Callable[[Session], Any]) -> Callable[[], Any]:
        def run() -> Any:
            with session_scope() as db:
                return work(db)

        return run

    steps: dict[str, Callable[[], Any]] = {
        "library": in_session(snapshots.take),
        "sizes": sizes.record,
        "metrics_purged": in_session(
            lambda db: metrics.purge(db, keep_days=config.settings(db).retention.metrics)
        ),
        "downloads_purged": in_session(
            lambda db: acquisition_log.purge(db, keep_days=config.settings(db).retention.acquisition)
        ),
        "accounts_forgotten": in_session(metering.forget),
    }
    done: dict[str, Any] = {}
    problems = []
    for name, step in steps.items():
        try:
            done[name] = step()
        except Exception as exc:
            logger.exception("a daily measurement failed", extra={"step": name})
            problems.append(f"{name}: {type(exc).__name__}")
    _record("metrics.daily", entity_id, "; ".join(problems) or None)
    return done
