"""The scheduler process: enqueues due ``scheduled_tasks``, reconciles stale jobs, and watches the inbox folders
that process continuously (a thread; see :mod:`sonara.services.inbox.watch`)."""

from __future__ import annotations

import logging
import signal
import threading
from types import FrameType

from sqlalchemy.exc import SQLAlchemyError

from sonara.core.redis import get_redis
from sonara.db.session import session_scope
from sonara.services import acquisition, scheduling, server_samples, subscriptions
from sonara.services.blend import jobs as blend_jobs
from sonara.services.collections import jobs as collection_jobs
from sonara.services.compilations import service as compilations
from sonara.services.health import SCHEDULER_HEARTBEAT_KEY, write_heartbeat
from sonara.services.imports import service as import_service
from sonara.services.insights import jobs as insights_jobs
from sonara.services.library import scanner
from sonara.services.migrate import engine as migrate_engine
from sonara.services.quality import jobs as quality_jobs
from sonara.services.storage.jobs import common as storage_jobs
from sonara.services.timemachine import jobs as timemachine_jobs
from sonara.services.vault import jobs as vault_jobs
from sonara.services.vault import policies_schedule as vault_schedule
from sonara.services.vault import recovery_mode

logger = logging.getLogger("sonara.scheduler")

TICK_SECONDS = 15


class Scheduler:
    def __init__(self, tick_seconds: float = TICK_SECONDS) -> None:
        self.tick_seconds = tick_seconds
        self._stop = threading.Event()

    def stop(self, *_: object) -> None:
        logger.info("scheduler stopping")
        self._stop.set()

    def install_signal_handlers(self) -> None:
        def handler(signum: int, frame: FrameType | None) -> None:
            del signum, frame
            self.stop()

        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGINT, handler)

    def tick(self) -> int:
        """Run one scheduling pass. Returns the number of tasks enqueued."""
        from sonara.worker.app import celery_app

        with session_scope() as db:
            due = scheduling.claim_due(db)
            recovering = recovery_mode.is_active(db)
        with session_scope() as db:
            if recovering:
                # Vault recovery mode: only Vault jobs carry on; the other jobs restored from the backup wait until
                # an administrator approves production activation.
                vault_jobs.reconcile(db)
            else:
                # Requeue durable jobs whose worker died or whose broker message was lost.
                scanner.reconcile_scans(db)
                import_service.reconcile(db)
                acquisition.reconcile(db)
                subscriptions.reconcile(db)
                storage_jobs.reconcile(db)
                collection_jobs.reconcile(db)  # Phase 35: Sonara Collections jobs (cheap when there are none)
                quality_jobs.reconcile(db)  # Phase 36: Sonara Quality jobs (cheap when there are none)
                migrate_engine.reconcile(db)  # Phase 38: Sonara Migration jobs (cheap when there are none)
                vault_jobs.reconcile(db)  # Phase 40: Sonara Vault jobs (cheap when there are none)
                timemachine_jobs.reconcile(db)  # Phase 41: Time Machine jobs (cheap when there are none)
                blend_jobs.reconcile(db)  # Phase 42: Blend jobs (cheap when there are none)
                insights_jobs.reconcile(db)  # Phase 43: Insights jobs (cheap when there are none)
                # Phase 40: Vault policies without a recent successful backup (at most once a minute; one query)
                vault_schedule.check_overdue(db)
                compilations.reconcile(db)  # splits into tracks whose worker stopped (cheap when none)
        # Enqueue after commit: if enqueueing fails the task simply runs at its next interval.
        for task in due:
            try:
                celery_app.send_task(
                    task.task_name, kwargs={"entity_id": str(task.entity_id) if task.entity_id else None}
                )
            except Exception:
                logger.exception("failed to enqueue scheduled task", extra={"task": task.task_name})
        return len(due)

    def reconcile_on_start(self) -> None:
        """After a restart, let the storage cache's upkeep reconcile its folder with its index right away (downloads
        a worker never finished, files without an entry), instead of at its next scheduled run."""
        from sonara.worker.app import celery_app

        try:
            celery_app.send_task("storage.cache_maintain", kwargs={"entity_id": None})
        except Exception:
            logger.warning("could not enqueue the storage cache's startup upkeep", exc_info=True)

    def start_inbox_watcher(self) -> threading.Thread:
        from sonara.services.inbox.watch import InboxWatcher

        thread = threading.Thread(target=InboxWatcher(self._stop).run, name="inbox-watch", daemon=True)
        thread.start()
        return thread

    def run(self) -> None:
        from sonara.services.vault import bootstrap as vault_bootstrap

        with session_scope() as db:
            scheduling.ensure_system_schedules(db)
        vault_bootstrap.ensure_quietly()  # Phase 40: never fatal; logs loudly when the Vault can't prepare
        self.reconcile_on_start()
        redis_client = get_redis()
        self.start_inbox_watcher()
        logger.info("scheduler started", extra={"tick_s": self.tick_seconds})
        sampler = server_samples.Sampler()
        while not self._stop.is_set():
            write_heartbeat(redis_client, SCHEDULER_HEARTBEAT_KEY)
            sampler.run_if_due()  # Phase 43: streams playing and tasks waiting, once a minute (never raises)
            try:
                count = self.tick()
                if count:
                    logger.info("enqueued scheduled tasks", extra={"count": count})
            except SQLAlchemyError:
                logger.exception("scheduler tick failed; will retry")
            self._stop.wait(self.tick_seconds)
