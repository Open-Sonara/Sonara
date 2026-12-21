"""Durable recurring schedules (``scheduled_tasks``).

The scheduler process claims due rows with ``FOR UPDATE SKIP LOCKED`` so several scheduler replicas
(or a restarted one) never double-enqueue, and missed runs are caught up after downtime.
"""

from __future__ import annotations

import importlib
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ScheduledTask


@dataclass(frozen=True, slots=True)
class SystemSchedule:
    task_name: str
    interval_seconds: int
    enabled: bool = True


def system_schedules(db: Session) -> list[SystemSchedule]:
    """Schedules every installation has. Intervals may depend on operator settings."""
    from sonara.services.settings import (
        AnalysisSettings,
        BackgroundSettings,
        CollectionSettings,
        InboxSettings,
        LibrarySettings,
        LyricsSettings,
        MaintenanceSettings,
        QualitySettings,
        RecognitionSettings,
        StorageCacheSettings,
        VersionSettings,
        VideoSettings,
        WatchSettings,
        get_group,
    )

    background = get_group(db, "background", BackgroundSettings)
    enrichment = get_group(db, "library", LibrarySettings).enrichment
    analysis = get_group(db, "analysis", AnalysisSettings)
    lyrics = get_group(db, "lyrics", LyricsSettings)
    maintenance = get_group(db, "maintenance", MaintenanceSettings)
    recognition = get_group(db, "recognition", RecognitionSettings)
    inbox = get_group(db, "inbox", InboxSettings)
    video = get_group(db, "videos", VideoSettings)
    versions = get_group(db, "versions", VersionSettings)
    storage_cache = get_group(db, "storage_cache", StorageCacheSettings)
    collections = get_group(db, "collections", CollectionSettings)
    quality = get_group(db, "quality", QualitySettings)
    watch = get_group(db, "watch", WatchSettings)
    # the cache's prefetch runs every prefetch_interval_minutes; without prefetch, cleanup and reconcile run hourly
    cache_interval = storage_cache.prefetch_interval_minutes * 60 if storage_cache.prefetch else 3600
    inbox_interval = {"continuous": 60, "every_5_minutes": 300, "hourly": 3600, "daily": 86400}.get(
        inbox.mode, 300
    )
    return [
        SystemSchedule("maintenance.disk_check", 3600),
        SystemSchedule("maintenance.update_check", 86400, enabled=maintenance.check_for_updates),
        SystemSchedule("analysis.run", 900, enabled=analysis.enabled),
        SystemSchedule("recognition.run", 1800, enabled=recognition.enabled),
        SystemSchedule("inbox.run", inbox_interval, enabled=inbox.enabled and inbox.mode != "manual"),
        SystemSchedule("lyrics.fetch", 900, enabled=lyrics.lrclib_enabled and lyrics.prefetch),
        SystemSchedule("maintenance.purge_sessions", 3600),
        # Phase 43: plays left open by a player that went silent
        SystemSchedule("playback.close_open", 3600),
        SystemSchedule("demo.purge", 600),  # expired demo guests (all guests once demo mode is off)
        SystemSchedule("maintenance.notifications", 86400),
        SystemSchedule("rewind.finalize", 6 * 3600),
        SystemSchedule("videos.scan", 6 * 3600, enabled=video.enabled),
        SystemSchedule("acquisition.sources", 1800),  # YouTube downloads: videos, covers and credits catch up
        SystemSchedule("versions.detect", 900, enabled=versions.enabled),
        SystemSchedule("hooks.retry", 60),
        SystemSchedule("flow.tick", 60),  # Sonara Flow: waits, schedules, recovery, queued runs
        SystemSchedule("flow.cleanup", 86400),  # Sonara Flow: run history retention
        SystemSchedule("discovery.refresh", 3600),
        SystemSchedule("discovery.originals", 3600),
        SystemSchedule("discovery.rules", 86400),
        SystemSchedule("wishlist.reconcile", 600),
        SystemSchedule("modules.health", 300),
        SystemSchedule("modules.registry", 21600),
        SystemSchedule("smart_playlists.refresh", 300),
        SystemSchedule("maintenance.transcode_cache", 3600),
        # Phase 43: the server's own numbers: counters into the database; sizes, the library's totals and retention
        SystemSchedule("metrics.flush", 300),
        SystemSchedule("metrics.daily", 86400),
        # Sonara Storage (Phase 31): health probes of due locations, usage counters, stored bytes, stale uploads
        SystemSchedule("storage.health", 60),
        SystemSchedule("storage.usage_flush", 300),
        SystemSchedule("storage.usage_refresh", 86400),
        SystemSchedule("storage.multipart_cleanup", 86400),
        SystemSchedule("storage.costs", 3600),  # cost and traffic thresholds, background restrictions
        # Phase 34: allowance counters into Postgres, abnormal usage windows (cheap when nothing is configured)
        SystemSchedule("storage.enforcement", 60),
        # storage jobs: due scheduled jobs and rule runs, restores, stale workers; the daily integrity sample
        SystemSchedule("storage.jobs", 60),
        SystemSchedule("storage.integrity_sample", 86400),
        SystemSchedule("storage.cache_maintain", cache_interval),  # prefetch, expiry, eviction, reconcile
        SystemSchedule("storage.variants", 600),  # stored streaming variants: sweep, then pending generations
        SystemSchedule(
            "metadata.enrich", 600, enabled=enrichment.enabled and "musicbrainz" in enrichment.providers
        ),
        SystemSchedule(
            "library.scan_scheduled", background.scan_interval_minutes * 60, enabled=background.scan_enabled
        ),
        # Sonara Collections (Phase 35): one batched pass each; off with the settings that turn their work on, and a
        # single indexed lookup per run while nothing is monitored or no collection exists
        SystemSchedule(
            "collections.catalog_refresh", 600, enabled=collections.enabled and collections.monitoring_enabled
        ),
        SystemSchedule("collections.reconcile", 600, enabled=collections.enabled),
        SystemSchedule(
            "collections.acquire", 900, enabled=collections.enabled and collections.auto_acquire_enabled
        ),
        SystemSchedule(
            "collections.enroll", 86400, enabled=collections.enabled and collections.enrollment_enabled
        ),
        SystemSchedule(
            "collections.digest", 3600, enabled=collections.enabled and collections.digest_frequency != "off"
        ),
        SystemSchedule("collections.cleanup", 86400),
        # Sonara Quality (Phase 36): off with the settings that turn its work on; quality.reconcile (dangling
        # assignments, dirty statuses, history retention) is one indexed lookup per run while Quality is unused
        SystemSchedule(
            "quality.run", 900, enabled=quality.analysis_scan_enabled or quality.verification_scan_enabled
        ),
        SystemSchedule("quality.monitor", 3600, enabled=quality.monitoring_enabled),
        SystemSchedule("quality.backups", 86400, enabled=quality.backup_maintenance_enabled),
        SystemSchedule("quality.digest", 3600, enabled=quality.digest_frequency != "off"),
        SystemSchedule("quality.reconcile", 600),
        # Sonara Watch (Phase 37): one batched pass each, every one a single indexed lookup (or skipped) while nothing
        # uses it (services/watch/; worker/tasks_watch.py). Batched detection and targets need monitoring on.
        SystemSchedule(
            "watch.detect",
            86400,
            enabled=collections.enabled and collections.monitoring_enabled and watch.batch_detection,
        ),
        SystemSchedule("watch.targets", 600, enabled=collections.enabled and collections.monitoring_enabled),
        SystemSchedule("watch.reminders", 600),
        SystemSchedule("watch.digest", 3600, enabled=watch.digest_frequency != "off"),
        SystemSchedule("watch.radar", 3600),
        SystemSchedule("watch.cleanup", 86400),
        # Sonara Migration (Phase 38): expired uploads, credentials, temporary files, exports and old previews; a single
        # indexed lookup while nothing was ever migrated (services/migrate/cleanup.py; jobs are reconciled by the
        # scheduler itself)
        SystemSchedule("migrate.cleanup", 3600),
        # Sonara Vault (Phase 40): retention, recycle bin expiry, revision trimming, verification and restore-test
        # scheduling… the steps the Vault modules register (services/vault/maintenance.py; Vault jobs are reconciled
        # by the scheduler itself, policies have their own schedules)
        SystemSchedule("vault.maintenance", 86400),
        # Sonara Time Machine (Phase 41): one hourly pass over people (never one row per person): rollups for dirty
        # months and a moved watermark, the daily run per local date (services/timemachine/jobs.py; Time Machine jobs
        # are reconciled by the scheduler itself). Also while Time Machine is off: Statistics, Rewind and Insights read
        # the rollups of everyone's listening, so the tick keeps those current then and does nothing else
        SystemSchedule("timemachine.tick", 3600),
        # Sonara Blend (Phase 42): refreshes that are due, what expires (Blends, invitations, guests, suggestions,
        # exclusions) and the steps the Blend modules register (services/blend/tick.py; Blend jobs are reconciled by
        # the scheduler itself). Also while Blend is off: then only the steps run that delete what was promised to be
        # gone (guests whose time is over), one indexed lookup
        SystemSchedule("blend.tick", 900),
        # Scrobbling (Phase 43): accounts whose wait is over, plays a worker left behind, what is too old
        # (services/scrobble/sender.py). Also while it's off: what was queued still has to expire
        SystemSchedule("scrobble.tick", 300),
        # Sonara Insights (Phase 43): reports that are due and the steps the Insights modules register
        # (services/insights/tick.py; Insights jobs are reconciled by the scheduler itself). Also while Insights is off:
        # then only the steps run that delete what was promised to be gone (files of exports, finished jobs)
        SystemSchedule("insights.tick", 900),
        # Sonara Visualizer (Phase 44): marks on presets that are gone, pictures nothing uses, the size of the cache and
        # what the Visualizer's modules register (services/visualizer/tick.py). Also while it's off: what is left over
        # has to go
        SystemSchedule("visualizer.tick", 3600),
    ]


def ensure_system_schedules(db: Session) -> None:
    now = utcnow()
    for spec in system_schedules(db):
        row = db.scalar(
            select(ScheduledTask).where(
                ScheduledTask.task_name == spec.task_name, ScheduledTask.entity_id.is_(None)
            )
        )
        if row is None:
            db.add(
                ScheduledTask(
                    task_name=spec.task_name,
                    interval_seconds=spec.interval_seconds,
                    enabled=spec.enabled,
                    # Spread first runs so a fresh install does not fire everything at once.
                    next_run_at=now + timedelta(seconds=random.randint(30, 300)),  # noqa: S311
                )
            )
        elif row.interval_seconds != spec.interval_seconds or row.enabled != spec.enabled:
            row.interval_seconds = spec.interval_seconds
            row.enabled = spec.enabled
            row.next_run_at = min(row.next_run_at, now + timedelta(seconds=spec.interval_seconds))
    db.flush()


def next_run(task: ScheduledTask, after: datetime) -> datetime:
    if task.interval_seconds:
        return after + timedelta(seconds=task.interval_seconds)
    if task.cron:
        from croniter import croniter

        result: datetime = croniter(task.cron, after).get_next(datetime)
        return result
    raise ValueError(f"scheduled task {task.task_name} has no schedule")


# Rows whose next run isn't ``interval_seconds``/``cron`` (Phase 40): task name → "module:function" taking
# (db, row, now) and returning (next run, start it now). Sonara Vault's policies run on Flow schedules in their own
# time zone with jitter, and may skip a due run (overlap, catch-up off, recovery mode). Insights reports likewise.
NEXT_RUN_RULES: dict[str, str] = {
    "vault.policy": "sonara.services.vault.policies_schedule:claim",
    "insights.report": "sonara.services.insights.report_schedule:claim",
}
_rules: dict[str, Callable[[Session, ScheduledTask, datetime], tuple[datetime, bool]]] = {}


def _rule(task_name: str) -> Callable[[Session, ScheduledTask, datetime], tuple[datetime, bool]] | None:
    target = NEXT_RUN_RULES.get(task_name)
    if target is None:
        return None
    if task_name not in _rules:
        module, _, name = target.partition(":")
        _rules[task_name] = getattr(importlib.import_module(module), name)
    return _rules[task_name]


@dataclass(frozen=True, slots=True)
class DueTask:
    id: uuid.UUID
    task_name: str
    entity_id: uuid.UUID | None


def claim_due(db: Session, *, limit: int = 50, now: datetime | None = None) -> list[DueTask]:
    """Lock and advance due tasks; the caller enqueues them after commit. In Vault recovery mode only the essential
    tasks are claimed; the others stay due until an administrator approves production activation."""
    from sonara.services.vault import recovery_mode

    now = now or utcnow()
    query = select(ScheduledTask).where(ScheduledTask.enabled.is_(True), ScheduledTask.next_run_at <= now)
    if recovery_mode.is_active(db):
        query = query.where(ScheduledTask.task_name.in_(sorted(recovery_mode.ESSENTIAL_TASKS)))
    rows = list(
        db.scalars(query.order_by(ScheduledTask.next_run_at).limit(limit).with_for_update(skip_locked=True))
    )
    due = []
    for row in rows:
        rule = _rule(row.task_name)
        if rule is not None:
            next_at, start = rule(db, row, now)
            row.next_run_at = next_at
            if not start:
                row.last_status = "skipped"
                continue
            row.last_run_at = now
            row.last_status = "enqueued"
            due.append(DueTask(row.id, row.task_name, row.entity_id))
            continue
        row.last_run_at = now
        row.last_status = "enqueued"
        # Skip missed intervals rather than replaying each of them after downtime.
        row.next_run_at = next_run(row, now)
        due.append(DueTask(row.id, row.task_name, row.entity_id))
    db.flush()
    return due


def record_result(db: Session, task_name: str, entity_id: uuid.UUID | None, *, error: str | None) -> None:
    row = db.scalar(
        select(ScheduledTask).where(
            ScheduledTask.task_name == task_name,
            ScheduledTask.entity_id.is_(None) if entity_id is None else ScheduledTask.entity_id == entity_id,
        )
    )
    if row is not None:
        failed_before = row.last_status == "failed"
        row.last_status = "failed" if error else "succeeded"
        row.last_error = error[:2000] if error else None
        db.flush()
        if task_name.startswith("maintenance."):
            from sonara.services import hooks

            hooks.emit(db, "maintenance.completed", {"task": task_name, "status": row.last_status,
                                                     "error": (error or "")[:500] or None})  # fmt: skip
        if error and failed_before:
            # Twice in a row is worth telling an administrator about; repeats merge while unread.
            from sonara.services import notifications

            notifications.notify_permission(db, "system.view", "system",
                                            f"Background task \u201c{task_name}\u201d keeps failing", error[:500],
                                            data={"task": task_name}, group_key=f"task-failing:{task_name}")  # fmt: skip


# --- background job failures (``job.failed``) -------------------------------------------------------------------

JOB_FAILED_QUIET_S = 600  # one job.failed per task name per ten minutes
_JOB_FAILED_KEY = "jobs:failed:"


def report_task_failure(task_name: str, error: str) -> bool:
    """Emit ``job.failed`` for a background task that raised (called from the worker's failure signal).

    Sonara Flow's own tasks are left out (a workflow reacting to its own failures could loop), and repeats of the
    same task are quiet for ten minutes. Never raises; returns whether the event was emitted."""
    import logging

    if not task_name or task_name.startswith("flow."):
        return False
    try:
        from sonara.core.redis import get_redis
        from sonara.db.session import session_scope
        from sonara.services import hooks

        if not get_redis().set(_JOB_FAILED_KEY + task_name, "1", nx=True, ex=JOB_FAILED_QUIET_S):
            return False
        with session_scope() as db:
            hooks.emit(db, "job.failed", {"task": task_name, "error": error[:500]})
        return True
    except Exception:
        logging.getLogger(__name__).warning("could not report a failed task", exc_info=True)
        return False
