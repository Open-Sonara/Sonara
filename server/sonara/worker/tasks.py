"""Task entry points. Keep these thin: load state, call a service, record the outcome."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sonara.db.session import session_scope
from sonara.services import auth as auth_service
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks")


def _record(task_name: str, entity_id: str | None, error: str | None) -> None:
    with session_scope() as db:
        scheduling.record_result(db, task_name, uuid.UUID(entity_id) if entity_id else None, error=error)


@celery_app.task(name="maintenance.purge_sessions", queue="default")
def purge_sessions(entity_id: str | None = None) -> int:
    try:
        with session_scope() as db:
            removed = auth_service.purge_expired_sessions(db)
    except Exception as exc:
        _record("maintenance.purge_sessions", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("maintenance.purge_sessions", entity_id, None)
    logger.info("purged expired sessions", extra={"removed": removed})
    return removed


@celery_app.task(name="demo.purge", queue="default")
def demo_purge(entity_id: str | None = None) -> int:
    from sonara.services import demo

    try:
        with session_scope() as db:
            removed = demo.purge(db)
        with session_scope() as db:
            demo.ensure_playlist(db)
    except Exception as exc:
        _record("demo.purge", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("demo.purge", entity_id, None)
    if removed:
        logger.info("removed expired demo guests", extra={"removed": removed})
    return removed


@celery_app.task(name="library.scan", queue="default")
def library_scan(scan_id: str) -> str:
    from sonara.services.library import scanner

    return scanner.run_scan(uuid.UUID(scan_id), worker_id=library_scan.request.hostname)


@celery_app.task(name="library.scan_object", queue="default")
def library_scan_object(root_id: str, key: str) -> str:
    """Phase 31: bring one object of a remote library up to date (provider event notifications)."""
    from sonara.services.library import scanner

    with session_scope() as db:
        return scanner.scan_object(db, uuid.UUID(root_id), key)


@celery_app.task(name="library.scan_scheduled", queue="default")
def library_scan_scheduled(entity_id: str | None = None) -> str:
    """Periodic incremental scan of every enabled library root."""
    from sonara.services.library import scanner

    try:
        with session_scope() as db:
            scan, created = scanner.request_scan(
                db, root_id=None, kind="incremental", trigger="scheduled", enqueue=False
            )
            scan_id = scan.id
        outcome = (
            scanner.run_scan(scan_id, worker_id=library_scan_scheduled.request.hostname)
            if created
            else "skipped"
        )
    except Exception as exc:
        _record("library.scan_scheduled", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("library.scan_scheduled", entity_id, None if outcome != "failed" else "scan failed")
    return outcome


@celery_app.task(name="imports.match", queue="interactive")
def imports_match(batch_id: str, only_unmatched: bool = False) -> str:
    from sonara.services.imports import service as import_service

    return import_service.run_matching(uuid.UUID(batch_id), only_unmatched=only_unmatched)


@celery_app.task(name="acquisition.run", queue="acquisition")
def acquisition_run(job_id: str) -> str:
    from sonara.services import acquisition

    return acquisition.run(uuid.UUID(job_id), worker_id=acquisition_run.request.hostname)


@celery_app.task(name="subscriptions.sync", queue="default")
def subscriptions_sync(run_id: str | None = None, entity_id: str | None = None) -> str:
    """Run a queued sync (``run_id``) or a scheduled one for subscription ``entity_id``."""
    from sonara.services import subscriptions

    if run_id:
        return subscriptions.run_sync(uuid.UUID(run_id))
    if entity_id:
        outcome = subscriptions.run_scheduled(uuid.UUID(entity_id))
        _record("subscriptions.sync", entity_id, "sync failed" if outcome == "failed" else None)
        return outcome
    return "skipped"


@celery_app.task(name="imports.find_sources", queue="default")
def imports_find_sources(batch_id: str) -> str:
    from sonara.services.imports import find

    return find.run_find(uuid.UUID(batch_id))


@celery_app.task(name="metadata.reresolve", queue="default")
def metadata_reresolve() -> int:
    from sonara.services.metadata import maintenance

    return maintenance.reresolve_all()


@celery_app.task(name="metadata.enrich", queue="default")
def metadata_enrich(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.metadata import enrichment

    return enrichment.run_pending()


@celery_app.task(name="analysis.run", queue="analysis")
def analysis_run(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.analysis import service

    return service.run_pending()


@celery_app.task(name="videos.transcode", queue="analysis")
def videos_transcode(video_id: str, quality: str = "original") -> str:
    from sonara.services.videos import service

    return service.run_transcode(uuid.UUID(video_id), quality)


@celery_app.task(name="videos.scan", queue="default")
def videos_scan(entity_id: str | None = None) -> dict[str, int]:
    from sonara.db.session import session_scope
    from sonara.services.videos import service

    with session_scope() as db:
        counts = service.scan(db)
        counts["videos_found"] = service.auto_match_recent(db)
        counts["acquisitions_requested"] = service.auto_acquire(db)
        return counts


@celery_app.task(name="acquisition.sources", queue="default")
def acquisition_sources(entity_id: str | None = None) -> dict[str, int]:
    """Songs downloaded from YouTube before Sonara used their sources: videos, covers and edit credits."""
    from sonara.db.session import session_scope
    from sonara.services.videos import sources

    with session_scope() as db:
        counts = sources.catch_up(db, limit=50)
        counts["credited"] = sources.reattribute_catch_up(db)
        return counts


@celery_app.task(name="videos.match", queue="default")
def videos_match(track_ids: list[str]) -> int:
    from sonara.db.session import session_scope
    from sonara.models import Track
    from sonara.services.videos import service

    found = 0
    for track_id in track_ids[:200]:
        with session_scope() as db:
            track = db.get(Track, uuid.UUID(track_id))
            if track is not None:
                found += len(service.match_track(db, track))
    return found


@celery_app.task(name="history.import", queue="default")
def history_import(
    user_id: str, provider: str, username: str, job_id: str | None = None
) -> dict[str, Any] | None:
    """``POST /me/history/import``: preview and approve the person's ListenBrainz migration job (Phase 38); the
    migration worker runs it. Messages queued before 1.10.0 have no job id: the person's queued job is used."""
    from sonara.services import providers

    return providers.run_history_import(uuid.UUID(user_id), provider, username,
                                        job_id=uuid.UUID(job_id) if job_id else None)  # fmt: skip


@celery_app.task(name="rewind.finalize", queue="default")
def rewind_finalize(entity_id: str | None = None) -> int:
    from sonara.db.session import session_scope
    from sonara.services.rewind import report

    with session_scope() as db:
        return report.finalize_due(db)


@celery_app.task(name="inbox.run", queue="default")
def inbox_run(entity_id: str | None = None, run_id: str | None = None) -> dict[str, int]:
    """A queued run (``run_id``), or a scheduled pass over the main inbox or the watched folder ``entity_id``."""
    from sonara.services.inbox import service

    return service.run_pending(uuid.UUID(run_id) if run_id else None,
                               folder_id=uuid.UUID(entity_id) if entity_id else None)  # fmt: skip


@celery_app.task(name="discovery.generate", queue="default")
def discovery_generate(user_id: str) -> dict[str, int]:
    from sonara.db.session import session_scope
    from sonara.models import User
    from sonara.services.external_discovery import engine, reverse

    with session_scope() as db:
        user = db.get(User, uuid.UUID(user_id))
        if user is None:
            return {}
        result = engine.generate(db, user)
        result["versions"] = reverse.run_for_user(db, user)
        return result


@celery_app.task(name="discovery.refresh", queue="default")
def discovery_refresh(entity_id: str | None = None) -> int:
    from sonara.services.external_discovery import engine

    return engine.run_due()


@celery_app.task(name="discovery.originals", queue="default")
def discovery_originals(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.external_discovery import originals

    return originals.run()


@celery_app.task(name="discovery.rules", queue="default")
def discovery_rules(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.external_discovery import following

    return following.run_rules()


@celery_app.task(name="wishlist.reconcile", queue="default")
def wishlist_reconcile(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.external_discovery import wishlist

    return wishlist.reconcile()


@celery_app.task(name="wishlist.find_source", queue="default")
def wishlist_find_source(item_id: str) -> str:
    from sonara.services.external_discovery import wishlist

    return wishlist.run_find(uuid.UUID(item_id))


@celery_app.task(name="compilations.process", queue="default")
def compilations_process(import_id: str) -> str:
    from sonara.services.compilations import service

    return service.run(uuid.UUID(import_id))


@celery_app.task(name="compilations.after_download", queue="default")
def compilations_after_download(job_id: str) -> str:
    """Phase 35: a download marked "it's a whole album or mix" is in the library; split it into tracks."""
    from sonara.services.compilations import downloads

    return downloads.run(uuid.UUID(job_id))


@celery_app.task(name="hooks.deliver", queue="default")
def hooks_deliver(delivery_id: str) -> str:
    from sonara.services import hooks

    return hooks.deliver(uuid.UUID(delivery_id))


@celery_app.task(name="hooks.retry", queue="default")
def hooks_retry(entity_id: str | None = None) -> int:
    from sonara.services import hooks

    return hooks.retry_due()


@celery_app.task(name="modules.health", queue="default")
def modules_health(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services import providers
    from sonara.services.modules import service

    counts = service.check_all()
    with session_scope() as db:  # catalog providers whose requests started failing: integration.unavailable
        counts["providers_failing"] = len(providers.check_availability(db))
    return counts


@celery_app.task(name="modules.registry", queue="default")
def modules_registry(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.modules import registry

    return registry.check()


@celery_app.task(name="versions.detect", queue="default")
def versions_detect(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.versions import service

    return service.run_pending()


@celery_app.task(name="recognition.run", queue="default")
def recognition_run(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.recognition import service

    return service.run_pending()


@celery_app.task(name="lyrics.fetch", queue="default")
def lyrics_fetch(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.library import lyrics

    return lyrics.run_pending()


@celery_app.task(name="lyrics.contribute", queue="default")
def lyrics_contribute(contribution_id: str) -> str:
    from sonara.services.library import lyrics_sharing

    return lyrics_sharing.run(uuid.UUID(contribution_id))


@celery_app.task(name="library.duplicates", queue="default")
def library_duplicates(entity_id: str | None = None) -> dict[str, int]:
    from sonara.db.session import get_sessionmaker
    from sonara.services.library import duplicates

    with get_sessionmaker()() as db:
        counts = duplicates.detect(db)
        db.commit()
    return counts


@celery_app.task(name="smart_playlists.refresh", queue="default")
def smart_playlists_refresh(entity_id: str | None = None) -> int:
    from sonara.services.discovery import smart

    return smart.refresh_due()


@celery_app.task(name="maintenance.transcode_cache", queue="default")
def transcode_cache(entity_id: str | None = None) -> int:
    from sonara.services.library import transcode
    from sonara.services.settings import AudioSettings, get_group

    with session_scope() as db:
        limit = get_group(db, "audio", AudioSettings).transcoding.cache_limit_gb
    return transcode.trim(limit * 1024**3)


@celery_app.task(name="maintenance.notifications", queue="default")
def notifications_maintenance(entity_id: str | None = None) -> dict[str, int]:
    """Drop old notifications and storage health records, and trim long playlist histories."""
    from sonara.services import notifications
    from sonara.services import playlists as playlist_service
    from sonara.services.storage import health as storage_health

    try:
        with session_scope() as db:
            counts = {
                "notifications": notifications.purge(db),
                "activity": playlist_service.trim_activity(db),
                "storage_health": storage_health.prune(db),  # storage health records older than 30 days
            }
    except Exception as exc:
        _record("maintenance.notifications", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("maintenance.notifications", entity_id, None)
    return counts


@celery_app.task(name="notifications.webhook", queue="default", bind=True, max_retries=3)
def notifications_webhook(self: Any, webhook_id: str, notification: dict[str, Any]) -> str:
    """Deliver one notification to one webhook, retrying with backoff on temporary failures."""
    from sonara.services import webhooks

    outcome = webhooks.deliver(uuid.UUID(webhook_id), notification, attempt=self.request.retries)
    if isinstance(outcome, int):
        raise self.retry(countdown=outcome)
    return outcome


@celery_app.task(name="maintenance.backup", queue="default")
def maintenance_backup(record_id: str | None = None, entity_id: str | None = None) -> str:
    """A backup requested by an administrator (``record_id``) or the scheduled one."""
    from sonara.services import backup
    from sonara.services.settings import BackupSettings, get_group

    with session_scope() as db:
        cfg = get_group(db, "backups", BackupSettings)
        options = backup.Options(
            include_secret_key=cfg.include_secret_key, include_artwork=cfg.include_artwork
        )
        if record_id:
            record = db.get(backup.BackupRecord, uuid.UUID(record_id))
            if record is None or record.status != "queued":
                return "skipped"
        else:
            backup.fail_stale(db)
            record = backup.queue(db, kind="scheduled", actor_id=None)
            db.commit()
        try:
            backup.run(db, record, options)
        except Exception as exc:
            if not record_id:
                _record("maintenance.backup", entity_id, f"{type(exc).__name__}: {exc}")
            raise
        if not record_id:
            backup.prune(db, cfg.keep)
    if not record_id:
        _record("maintenance.backup", entity_id, None)
    return "completed"


@celery_app.task(name="maintenance.disk_check", queue="default")
def maintenance_disk_check(entity_id: str | None = None) -> list[str]:
    from sonara.services import maintenance

    with session_scope() as db:
        low = maintenance.check_disk(db)
    _record("maintenance.disk_check", entity_id, None)
    return low


@celery_app.task(name="maintenance.update_check", queue="default")
def maintenance_update_check(entity_id: str | None = None) -> str | None:
    from sonara.services import maintenance

    with session_scope() as db:
        status = maintenance.check_updates(db)
    _record("maintenance.update_check", entity_id, status.error)
    return status.latest


# --- Sonara Flow (queue "flow"; ids only, the database is the source of truth) ----------------------------------


@celery_app.task(name="flow.step", queue="flow")
def flow_step(step_id: str) -> str:
    from sonara.services.flow import engine

    return engine.run_step(uuid.UUID(step_id))


@celery_app.task(name="flow.match", queue="flow")
def flow_match(event_id: str) -> int:
    from sonara.services.flow import intake

    return intake.match_event(uuid.UUID(event_id))


@celery_app.task(name="flow.dispatch", queue="flow")
def flow_dispatch() -> int:
    from sonara.services.flow import engine

    with session_scope() as db:
        return engine.dispatch_pending(db)


@celery_app.task(name="flow.tick", queue="flow")
def flow_tick(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.flow import maintenance

    try:
        counts = maintenance.tick()
    except Exception as exc:
        _record("flow.tick", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("flow.tick", entity_id, None)
    return counts


@celery_app.task(name="flow.cleanup", queue="flow")
def flow_cleanup(entity_id: str | None = None) -> dict[str, int]:
    from sonara.services.flow import maintenance

    try:
        counts = maintenance.cleanup()
    except Exception as exc:
        _record("flow.cleanup", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("flow.cleanup", entity_id, None)
    return counts


# --- Sonara Storage (Phase 31) ------------------------------------------------------------------------------------


def _storage_task(task_name: str, entity_id: str | None, run: Any) -> Any:
    try:
        result = run()
    except Exception as exc:
        _record(task_name, entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record(task_name, entity_id, None)
    return result


@celery_app.task(name="storage.health", queue="default")
def storage_health_task(entity_id: str | None = None) -> int:
    """Probe enabled storage locations whose health check is due (and apply deferred circuit transitions)."""
    from sonara.services.storage import health

    return int(_storage_task("storage.health", entity_id, health.probe_due))


@celery_app.task(name="storage.usage_flush", queue="default")
def storage_usage_flush(entity_id: str | None = None) -> int:
    """Move the storage request and byte counters from Redis into storage_usage_records, transfer counters into
    transfer_usage_records and the cache's buffered accesses into cache_entries; settle cloud gateway tokens whose
    final report never came; then evaluate the storage budget (nothing on servers without remote locations or budget
    settings)."""
    from sonara.services.storage import budgets, cache, gateway, media, metering, usage

    def run() -> int:
        with session_scope() as db:
            flushed = usage.flush(db)
        with session_scope() as db:
            flushed += metering.flush(db)
        with session_scope() as db:
            cache.flush_access(db)
        with session_scope() as db:
            if media.remote_enabled(db):  # gateways need a remote location: local-only servers skip this
                gateway.sweep(db)
        with session_scope() as db:
            budgets.evaluate(db)
        return flushed

    return int(_storage_task("storage.usage_flush", entity_id, run))


@celery_app.task(name="storage.usage_refresh", queue="default")
def storage_usage_refresh(entity_id: str | None = None) -> int:
    """Recompute how much every enabled storage location stores (and check quotas)."""
    from sonara.services.storage import locations

    return int(_storage_task("storage.usage_refresh", entity_id, locations.refresh_all_usage))


@celery_app.task(name="storage.multipart_cleanup", queue="default")
def storage_multipart_cleanup(entity_id: str | None = None) -> int:
    """Abort multipart uploads older than a day under Sonara's prefixes."""
    from sonara.services.storage import locations

    return int(_storage_task("storage.multipart_cleanup", entity_id, locations.cleanup_multipart))


@celery_app.task(name="storage.costs", queue="default")
def storage_costs(entity_id: str | None = None) -> dict[str, int]:
    """Check storage locations' cost and traffic thresholds: notify once per crossing, pause or resume background
    work on locations that ask for it."""
    from sonara.services.storage import costs

    result: dict[str, int] = _storage_task("storage.costs", entity_id, costs.check_all)
    return result


@celery_app.task(name="storage.enforcement", queue="default")
def storage_enforcement(entity_id: str | None = None) -> dict[str, int]:
    """Phase 34: copy allowance counters from Redis into Postgres (so allowances survive restarts and the loss of
    Redis), assess the last abnormal usage window, and drop counters of long-gone periods once a day."""
    from sonara.services.storage import enforcement_tick

    result: dict[str, int] = _storage_task("storage.enforcement", entity_id, enforcement_tick.run)
    return result


@celery_app.task(name="storage.jobs", queue="default")
def storage_jobs_task(entity_id: str | None = None) -> dict[str, int]:
    """Storage jobs: start due scheduled jobs, run scheduled rules, poll archive restores, reconcile stale workers."""
    from sonara.services.storage.jobs import schedule

    result: dict[str, int] = _storage_task("storage.jobs", entity_id, schedule.tick)
    return result


@celery_app.task(name="storage.integrity_sample", queue="default")
def storage_integrity_sample(entity_id: str | None = None) -> dict[str, int]:
    """Check a daily sample of stored copies (``storage.integrity_daily_sample``)."""
    from sonara.services.storage.jobs import integrity

    result: dict[str, int] = _storage_task("storage.integrity_sample", entity_id, integrity.daily_sample)
    return result


@celery_app.task(name="storage.job_estimate", queue="default")
def storage_job_estimate(kind: str, job_id: str) -> str:
    """Resolve a migration's or replication's selection and plan its items."""
    from sonara.services.storage.jobs import migration, replication

    if kind == "migration":
        return migration.estimate(uuid.UUID(job_id))
    return replication.estimate(uuid.UUID(job_id))


@celery_app.task(name="storage.migration_run", queue="default")
def storage_migration_run(job_id: str) -> str:
    from sonara.services.storage.jobs import migration

    return migration.run(uuid.UUID(job_id))


@celery_app.task(name="storage.migration_rollback", queue="default")
def storage_migration_rollback(job_id: str) -> str:
    from sonara.services.storage.jobs import migration

    return migration.run_rollback(uuid.UUID(job_id))


@celery_app.task(name="storage.replication_run", queue="default")
def storage_replication_run(job_id: str) -> str:
    from sonara.services.storage.jobs import replication

    return replication.run(uuid.UUID(job_id))


@celery_app.task(name="storage.integrity_verify", queue="default")
def storage_integrity_verify(
    selection: dict[str, Any] | None = None, location_id: str | None = None, sample: int | None = None
) -> dict[str, int]:
    """Check the copies of a selection or a location (``POST /storage/integrity/verify``)."""
    from sonara.services.storage.jobs import integrity

    return integrity.run_verify(selection=selection, location_id=location_id, sample=sample)


@celery_app.task(name="storage.artwork_offload", queue="default")
def storage_artwork_offload(artwork_id: str, content_type: str = "album_artwork") -> str:
    """Upload new artwork to the location a routing rule chose for it."""
    from sonara.services.library import artwork

    return artwork.offload(uuid.UUID(artwork_id), content_type=content_type)


@celery_app.task(name="storage.cache_fetch", queue="default", bind=True, max_retries=None)
def storage_cache_fetch(self: Any, asset_type: str, asset_id: str, reason: str = "played") -> str:
    """Download a queued file into the storage cache. When all ``max_concurrent_downloads`` slots are busy it tries
    again later (the entry stays queued)."""
    from sonara.services.storage import cache

    outcome = cache.run_fetch(asset_type, uuid.UUID(asset_id), reason)
    if outcome == "busy":
        raise self.retry(countdown=cache.retry_delay(self.request.retries or 0))
    return outcome


@celery_app.task(name="storage.variants", queue="default")
def storage_variants(entity_id: str | None = None) -> dict[str, int]:
    """Stored streaming variants (Phase 34): outdated detection and cleanup, then a batch of pending generations."""
    from sonara.services.storage import variants

    return dict(_storage_task("storage.variants", entity_id, variants.maintain))


@celery_app.task(name="storage.cache_maintain", queue="default")
def storage_cache_maintain(entity_id: str | None = None) -> dict[str, int]:
    """The storage cache's upkeep: reconcile with the folder, expire and shrink, queue pinned files, prefetch."""
    from sonara.services.storage import cache

    return dict(_storage_task("storage.cache_maintain", entity_id, cache.maintain))
