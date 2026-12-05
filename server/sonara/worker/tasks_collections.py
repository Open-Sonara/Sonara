"""Sonara Collections' Celery tasks (Phase 35). Thin, like ``worker/tasks.py``: ids only, the database is the source
of truth. Six system schedules, each batched and budgeted (never one task per artist), plus ``collections.job`` for
durable collection jobs.

Every scheduled pass returns at once when there's nothing to do (nothing monitored, no collection), so a server that
never uses Collections pays one indexed lookup per run. A pass whose builder hasn't built it yet is skipped
(``{"skipped": "not_built"}``), not counted as a failure.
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

logger = logging.getLogger("sonara.tasks.collections")


def _record(task_name: str, entity_id: str | None, error: str | None) -> None:
    with session_scope() as db:
        scheduling.record_result(db, task_name, uuid.UUID(entity_id) if entity_id else None, error=error)


def _scheduled(task_name: str, entity_id: str | None, guard: Callable[[Session], bool],
               work: Callable[[Session], dict[str, Any]], *, nested: bool = True) -> dict[str, Any]:  # fmt: skip
    """Run a scheduled pass: ``guard`` (cheap) decides whether there's anything to do, ``work`` does it (in a
    savepoint; ``nested`` False for a pass that commits as it goes, like the catalog refresh)."""
    from sonara.services.collections.base import NotSupported, settings

    try:
        with session_scope() as db:
            if not settings(db).enabled or not guard(db):
                result: dict[str, Any] = {"skipped": "nothing_to_do"}
            else:
                try:
                    if nested:
                        with db.begin_nested():
                            result = work(db)
                    else:
                        result = work(db)
                except NotSupported:
                    result = {"skipped": "not_built"}
    except Exception as exc:
        _record(task_name, entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record(task_name, entity_id, None)
    return result


def _monitored(db: Session) -> bool:
    from sonara.services.collections.base import anything_monitored

    return anything_monitored(db)


def _collections(db: Session) -> bool:
    from sonara.services.collections.base import any_collections

    return any_collections(db)


def _always(db: Session) -> bool:
    return True


@celery_app.task(name="collections.catalog_refresh", queue="default")
def catalog_refresh(entity_id: str | None = None) -> dict[str, Any]:
    """Due catalog references of monitored artists and releases, within the catalog request budget (B2)."""
    from sonara.services.collections import refresh

    # the pass commits after claiming and after each reference (a failure or a restart loses one reference at most)
    return _scheduled("collections.catalog_refresh", entity_id, _monitored, refresh.run_due, nested=False)


@celery_app.task(name="collections.reconcile", queue="default")
def reconcile(entity_id: str | None = None) -> dict[str, Any]:
    """New and changed tracks against expected recordings; statistics (B3, with B1's matching)."""
    from sonara.services.collections import missing

    return _scheduled("collections.reconcile", entity_id, _collections, missing.run_reconcile)


@celery_app.task(name="collections.acquire", queue="default")
def acquire(entity_id: str | None = None) -> dict[str, Any]:
    """Automatic acquisition of eligible missing recordings within the limits (B3)."""
    from sonara.services.collections import acquire as acquire_service

    return _scheduled("collections.acquire", entity_id, _monitored, acquire_service.run_due)


@celery_app.task(name="collections.enroll", queue="default")
def enroll(entity_id: str | None = None) -> dict[str, Any]:
    """Automatic enrollment rules (B2)."""
    from sonara.services.collections import enroll as enroll_service

    return _scheduled("collections.enroll", entity_id, _always, enroll_service.run)


@celery_app.task(name="collections.digest", queue="default")
def digest(entity_id: str | None = None) -> dict[str, Any]:
    """Notification digests (B2)."""
    from sonara.services.collections import digest as digest_service

    return _scheduled("collections.digest", entity_id, _collections, digest_service.run)


@celery_app.task(name="collections.cleanup", queue="default")
def cleanup(entity_id: str | None = None) -> dict[str, Any]:
    """History retention (B5)."""
    from sonara.services.collections import history
    from sonara.services.collections.base import settings

    def work(db: Session) -> dict[str, Any]:
        return {"history_removed": history.cleanup(db, keep_days=settings(db).history_days)}

    return _scheduled("collections.cleanup", entity_id, _collections, work)


@celery_app.task(name="collections.job", queue="default")
def collection_job(job_id: str) -> str:
    """Run one durable collection job (``collection_jobs``)."""
    from sonara.services.collections import jobs

    return jobs.run(uuid.UUID(job_id), worker_id=collection_job.request.hostname)
