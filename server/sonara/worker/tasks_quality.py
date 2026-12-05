"""Sonara Quality's Celery tasks (Phase 36). Thin, like ``worker/tasks.py``: ids only, the database is the source of
truth. Five system schedules (all off or no-ops until used) plus ``quality.job`` for durable quality jobs
(``services/quality/jobs.py``).

Every scheduled pass returns at once when there's nothing to do, so a server that never uses Quality pays one
indexed lookup per run. A pass whose builder hasn't built it yet is skipped (``{"skipped": "not_built"}``), not
counted as a failure. ``quality.run`` and analysis jobs run on the ``analysis`` queue, below playback.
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

logger = logging.getLogger("sonara.tasks.quality")


def _record(task_name: str, entity_id: str | None, error: str | None) -> None:
    with session_scope() as db:
        scheduling.record_result(db, task_name, uuid.UUID(entity_id) if entity_id else None, error=error)


def _scheduled(task_name: str, entity_id: str | None, guard: Callable[[Session], bool],
               work: Callable[[Session], dict[str, Any]]) -> dict[str, Any]:  # fmt: skip
    """Run a scheduled pass: ``guard`` (cheap) decides whether there's anything to do, ``work`` does it."""
    from sonara.services.quality.base import NotSupported

    try:
        with session_scope() as db:
            if not guard(db):
                result: dict[str, Any] = {"skipped": "nothing_to_do"}
            else:
                try:
                    with db.begin_nested():
                        result = work(db)
                except NotSupported:
                    result = {"skipped": "not_built"}
    except Exception as exc:
        _record(task_name, entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record(task_name, entity_id, None)
    return result


def _scans_on(db: Session) -> bool:
    from sonara.services.quality.base import settings

    current = settings(db)
    return current.analysis_scan_enabled or current.verification_scan_enabled


def _watched(db: Session) -> bool:
    from sonara.services.quality.base import anything_to_monitor, settings

    return settings(db).monitoring_enabled and anything_to_monitor(db)


def _backups(db: Session) -> bool:
    from sonara.services.quality.base import any_backups, settings

    return settings(db).backup_maintenance_enabled and any_backups(db)


def _digests_on(db: Session) -> bool:
    from sonara.services.quality.base import any_quality_data, settings

    return settings(db).digest_frequency != "off" and any_quality_data(db)


def _used(db: Session) -> bool:
    from sonara.services.quality.base import any_quality_data

    return any_quality_data(db)


@celery_app.task(name="quality.run", queue="analysis")
def run(entity_id: str | None = None) -> dict[str, Any]:
    """Analysis and verification passes within the window and budget (QA; off by default)."""
    from sonara.services.quality import analysis

    return _scheduled("quality.run", entity_id, _scans_on, analysis.run_scheduled)


@celery_app.task(name="quality.monitor", queue="default")
def monitor(entity_id: str | None = None) -> dict[str, Any]:
    """Budgeted upgrade searches for the watchlist, with backoff (QU; off by default)."""
    from sonara.services.quality import monitor as monitor_service

    return _scheduled("quality.monitor", entity_id, _watched, monitor_service.run)


@celery_app.task(name="quality.backups", queue="default")
def backups(entity_id: str | None = None) -> dict[str, Any]:
    """Backup verification, expiry and (only when configured) cleanup (QL; off by default)."""
    from sonara.services.quality import backups as backup_service

    return _scheduled("quality.backups", entity_id, _backups, backup_service.run)


@celery_app.task(name="quality.digest", queue="default")
def digest(entity_id: str | None = None) -> dict[str, Any]:
    """Quality notification digests (QC; off by default)."""
    from sonara.services.quality import digest as digest_service

    return _scheduled("quality.digest", entity_id, _digests_on, digest_service.run)


def _sweep_upgrades(db: Session) -> int:
    """Undo what failed or cancelled upgrades left behind (``upgrade.sweep``), so it doesn't wait for the next upgrade
    or the backup pass (off by default). The sweep commits, so it works in a session of its own, never inside the
    pass's savepoint; a sweep that fails is logged and doesn't hold up the rest of the housekeeping."""
    from sonara.services.quality import upgrade

    if not upgrade.leftovers(db):
        return 0
    try:
        with session_scope() as own:
            return upgrade.sweep(own)
    except Exception:
        logger.exception("quality housekeeping: upgrade leftovers not swept")
        return 0


@celery_app.task(name="quality.reconcile", queue="default")
def reconcile(entity_id: str | None = None) -> dict[str, Any]:
    """Housekeeping (always on, cheap): what abandoned upgrades left behind (``upgrade.sweep``, only when
    ``upgrade.leftovers`` finds something), assignments whose target was deleted, dirty status rows (QP's refresher)
    and history retention (``quality.history_days``). Durable jobs are reconciled by the scheduler itself."""
    from sonara.services.quality import assign, status
    from sonara.services.quality import history as quality_history
    from sonara.services.quality.base import NotSupported, settings

    def work(db: Session) -> dict[str, Any]:
        result: dict[str, Any] = {"upgrades_swept": _sweep_upgrades(db),  # first: this session has written nothing
                                  "assignments_pruned": assign.prune_dangling(db),
                                  "history_removed": quality_history.cleanup(db, keep_days=settings(db).history_days)}  # fmt: skip
        try:
            with db.begin_nested():
                result["status_refreshed"] = status.refresh_dirty(db)
        except NotSupported:
            result["status_refreshed"] = "not_built"
        return result

    return _scheduled("quality.reconcile", entity_id, _used, work)


@celery_app.task(name="quality.job", queue="default")
def quality_job(job_id: str) -> str:
    """Run one durable quality job (``quality_jobs``; analysis kinds are sent to the ``analysis`` queue)."""
    from sonara.services.quality import jobs

    return jobs.run(uuid.UUID(job_id), worker_id=quality_job.request.hostname)
