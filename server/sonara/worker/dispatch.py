"""Enqueue Celery tasks only after the surrounding database transaction commits.

Savepoints (``db.begin_nested()``) are part of that transaction: releasing one sends nothing yet, and rolling one back
drops only what was queued inside it.

A worker must never receive a job id whose row is not yet visible. If sending fails (broker down),
the durable job row stays ``queued`` and the scheduler's reconciler enqueues it again later.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session, SessionTransaction

logger = logging.getLogger(__name__)

_PENDING_KEY = "sonara_pending_tasks"
_CALLBACKS_KEY = "sonara_after_commit"
_MARKS_KEY = "sonara_savepoints"  # per open savepoint: how much was queued when it began


def _celery_send(task_name: str, kwargs: dict[str, Any], queue: str | None) -> None:
    from sonara.worker.app import celery_app

    celery_app.send_task(task_name, kwargs=kwargs, queue=queue, retry=False)


# Replaced in tests to capture dispatched tasks.
sender: Callable[[str, dict[str, Any], str | None], None] = _celery_send


def send_now(task_name: str, kwargs: dict[str, Any], queue: str | None = None) -> bool:
    try:
        sender(task_name, kwargs, queue)
    except Exception:
        logger.warning("could not enqueue task; it will be retried", extra={"task": task_name}, exc_info=True)
        return False
    return True


def enqueue_after_commit(db: Session, task_name: str, *, queue: str | None = None, **kwargs: Any) -> None:
    pending: list[tuple[str, dict[str, Any], str | None]] = db.info.setdefault(_PENDING_KEY, [])
    pending.append((task_name, kwargs, queue))


def after_commit(db: Session, callback: Callable[[], None]) -> None:
    """Run ``callback`` once the surrounding transaction commits (dropped if it rolls back)."""
    callbacks: list[Callable[[], None]] = db.info.setdefault(_CALLBACKS_KEY, [])
    callbacks.append(callback)


@event.listens_for(Session, "after_transaction_create")
def _mark_savepoint(session: Session, transaction: SessionTransaction) -> None:
    if transaction.nested:
        marks: list[tuple[int, int]] = session.info.setdefault(_MARKS_KEY, [])
        marks.append((len(session.info.get(_PENDING_KEY) or ()), len(session.info.get(_CALLBACKS_KEY) or ())))


@event.listens_for(Session, "after_transaction_end")
def _forget_savepoint(session: Session, transaction: SessionTransaction) -> None:
    if transaction.nested and session.info.get(_MARKS_KEY):
        session.info[_MARKS_KEY].pop()


@event.listens_for(Session, "after_commit")
def _flush_pending(session: Session) -> None:
    if session.in_nested_transaction():  # SQLAlchemy also calls this when a savepoint is released
        return
    pending = session.info.pop(_PENDING_KEY, None)
    for task_name, kwargs, queue in pending or []:
        send_now(task_name, kwargs, queue)
    for callback in session.info.pop(_CALLBACKS_KEY, None) or []:
        try:
            callback()
        except Exception:
            logger.warning("an after-commit callback failed", exc_info=True)


@event.listens_for(Session, "after_rollback")
def _drop_pending(session: Session) -> None:
    marks = session.info.get(_MARKS_KEY)
    if session.in_nested_transaction() and marks:
        tasks, callbacks = marks[-1]
        del session.info.setdefault(_PENDING_KEY, [])[tasks:]
        del session.info.setdefault(_CALLBACKS_KEY, [])[callbacks:]
        return
    session.info.pop(_PENDING_KEY, None)
    session.info.pop(_CALLBACKS_KEY, None)
