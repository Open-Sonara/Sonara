"""Celery application.

Celery is only the transport: durable job state lives in PostgreSQL, and messages carry ids. See
ARCHITECTURE.md §3.7.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Any

from celery import Celery
from celery.signals import (
    setup_logging,
    task_failure,
    task_postrun,
    task_prerun,
    worker_init,
    worker_process_init,
    worker_ready,
    worker_shutdown,
)
from kombu import Queue

from sonara.core import garbage
from sonara.core.config import get_settings
from sonara.core.logging import configure_logging
from sonara.core.redis import get_redis
from sonara.services.health import WORKER_HEARTBEAT_PREFIX, write_heartbeat

logger = logging.getLogger("sonara.worker")

# "flow": Sonara Flow steps and matching, apart from playback and everything else (see services/flow).
# "migrate": Sonara Migration jobs, long and batched, so they never hold up playback or other work (services/migrate).
# "vault": Sonara Vault backups, verification and restores, long and throttled, apart from everything else
# (services/vault).
# "timemachine": Sonara Time Machine rollup builds and analysis jobs, batched and checkpointed (services/timemachine).
# "blend": Sonara Blend profiles, compatibility, playlists and recaps, batched and checkpointed (services/blend).
# "insights": Sonara Insights reports, exports, large queries and counts of the library (services/insights).
QUEUES = (
    "interactive",
    "default",
    "acquisition",
    "analysis",
    "flow",
    "migrate",
    "vault",
    "timemachine",
    "blend",
    "insights",
)


def create_celery() -> Celery:
    settings = get_settings()
    app = Celery(
        "sonara",
        broker=settings.redis_url,
        include=[
            "sonara.worker.tasks",
            "sonara.worker.tasks_collections",
            "sonara.worker.tasks_quality",
            "sonara.worker.tasks_watch",
            "sonara.worker.tasks_migrate",
            "sonara.worker.tasks_migrate_sync",
            "sonara.worker.tasks_vault",
            "sonara.worker.tasks_timemachine",
            "sonara.worker.tasks_blend",
            "sonara.worker.tasks_scrobble",
            "sonara.worker.tasks_insights",
            "sonara.worker.tasks_metrics",
            "sonara.worker.tasks_visualizer",
        ],
    )
    app.conf.update(
        task_default_queue="default",
        task_queues=[Queue(name) for name in QUEUES],
        # by name, so tasks sent without a queue (the scheduler sends scheduled tasks by name) land on theirs
        task_routes={
            "flow.*": {"queue": "flow"},
            "quality.run": {"queue": "analysis"},
            "migrate.*": {"queue": "migrate"},
            "vault.*": {"queue": "vault"},
            "timemachine.*": {"queue": "timemachine"},
            "blend.*": {"queue": "blend"},
            "insights.*": {"queue": "insights"},
            "visualizer.*": {"queue": "analysis"},
        },
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_track_started=False,
        task_time_limit=6 * 3600,
        task_soft_time_limit=6 * 3600 - 60,
        worker_prefetch_multiplier=1,
        worker_concurrency=settings.worker_concurrency,
        worker_hijack_root_logger=False,
        broker_connection_retry_on_startup=True,
        broker_transport_options={"visibility_timeout": 7 * 3600},
        task_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
    )
    return app


celery_app = create_celery()


@setup_logging.connect
def _configure_logging(**_: Any) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)


_stop = threading.Event()


def _heartbeat_loop(key: str) -> None:
    client = get_redis()
    while not _stop.is_set():
        write_heartbeat(client, key)
        _stop.wait(20)
    try:
        client.delete(key)
    except Exception:
        logger.debug("could not clear worker heartbeat")


@worker_ready.connect
def _start_heartbeat(sender: Any = None, **_: Any) -> None:
    hostname = getattr(sender, "hostname", None) or socket.gethostname()
    thread = threading.Thread(
        target=_heartbeat_loop,
        args=(WORKER_HEARTBEAT_PREFIX + hostname,),
        name="sonara-heartbeat",
        daemon=True,
    )
    thread.start()
    logger.info("worker ready", extra={"hostname": hostname})


@worker_init.connect
def _settle(**_: Any) -> None:
    """Before the pool processes are made from this one, so that they begin with what it has loaded."""
    garbage.settle()


@worker_process_init.connect
def _own_database_connections(**_: Any) -> None:
    """Each pool process opens its own database connections.

    A connection inherited from the parent would be one socket shared by several processes: their queries
    interleave and fail ("connection in transaction status INTRANS", "server closed the connection").
    ``close=False`` leaves the parent's sockets alone; they're simply forgotten here.
    """
    from sonara.db.session import get_engine

    get_engine().dispose(close=False)


@worker_shutdown.connect
def _stop_heartbeat(**_: Any) -> None:
    _stop.set()


_started: dict[str, float] = {}


@task_prerun.connect
def _task_started(task_id: str | None = None, **_: Any) -> None:
    if task_id:
        _started[task_id] = time.perf_counter()


_OUTCOMES = {"SUCCESS": "succeeded", "FAILURE": "failed", "RETRY": "retried"}


@task_postrun.connect
def _task_ended(task_id: str | None = None, task: Any = None, state: str | None = None, **_: Any) -> None:
    """Phase 43: every task's runs, failures and time per day (``services/metrics.py``), scheduled or not."""
    from sonara.services import metrics

    started = _started.pop(task_id or "", None)
    outcome = _OUTCOMES.get(str(state or ""))
    name = str(getattr(task, "name", "") or "")
    if outcome is not None and name and not name.startswith("celery."):
        metrics.count("task", name, outcome, ms=(time.perf_counter() - started) * 1000 if started else 0)


@task_failure.connect
def _report_failure(sender: Any = None, exception: BaseException | None = None, **_: Any) -> None:
    """A task raised: ``job.failed`` for Sonara Flow, modules and event webhooks (not for Flow's own tasks)."""
    from sonara.services.scheduling import report_task_failure

    name = str(getattr(sender, "name", "") or "")
    detail = f"{type(exception).__name__}: {exception}" if exception is not None else "failed"
    report_task_failure(name, detail)
