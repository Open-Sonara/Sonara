from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ScheduledTask

pytestmark = pytest.mark.integration


def test_schema_matches_models(migrated_db: str) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    from sonara.db.base import Base
    from sonara.db.session import get_engine

    with get_engine().connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], f"models and migrations disagree: {diff}"


def test_roles_seeded(db: Session) -> None:
    codes = set(db.scalars(text("SELECT code FROM roles")))
    assert codes == {"admin", "library_manager", "user", "restricted"}


def test_ensure_system_schedules_is_idempotent(db: Session) -> None:
    from sonara.services import scheduling

    scheduling.ensure_system_schedules(db)
    scheduling.ensure_system_schedules(db)
    db.commit()
    rows = list(db.scalars(select(ScheduledTask).order_by(ScheduledTask.task_name)))
    by_name = {r.task_name: r for r in rows}
    assert list(by_name) == [
        "acquisition.sources",
        "analysis.run",
        "blend.tick",
        "collections.acquire",
        "collections.catalog_refresh",
        "collections.cleanup",
        "collections.digest",
        "collections.enroll",
        "collections.reconcile",
        "demo.purge",
        "discovery.originals",
        "discovery.refresh",
        "discovery.rules",
        "flow.cleanup",
        "flow.tick",
        "hooks.retry",
        "inbox.run",
        "insights.tick",
        "library.scan_scheduled",
        "lyrics.fetch",
        "maintenance.disk_check",
        "maintenance.notifications",
        "maintenance.purge_sessions",
        "maintenance.transcode_cache",
        "maintenance.update_check",
        "metadata.enrich",
        "metrics.daily",
        "metrics.flush",
        "migrate.cleanup",
        "modules.health",
        "modules.registry",
        "playback.close_open",
        "quality.backups",
        "quality.digest",
        "quality.monitor",
        "quality.reconcile",
        "quality.run",
        "recognition.run",
        "rewind.finalize",
        "scrobble.tick",
        "smart_playlists.refresh",
        "storage.cache_maintain",
        "storage.costs",
        "storage.enforcement",
        "storage.health",
        "storage.integrity_sample",
        "storage.jobs",
        "storage.multipart_cleanup",
        "storage.usage_flush",
        "storage.usage_refresh",
        "storage.variants",
        "timemachine.tick",
        "vault.maintenance",
        "versions.detect",
        "videos.scan",
        "visualizer.tick",
        "watch.cleanup",
        "watch.detect",
        "watch.digest",
        "watch.radar",
        "watch.reminders",
        "watch.targets",
        "wishlist.reconcile",
    ]
    assert all(r.next_run_at > utcnow() for r in rows)
    assert by_name["library.scan_scheduled"].interval_seconds == 360 * 60  # default scan interval
    assert (by_name["metadata.enrich"].interval_seconds, by_name["metadata.enrich"].enabled) == (600, True)
    assert (by_name["analysis.run"].interval_seconds, by_name["analysis.run"].enabled) == (900, True)
    assert by_name["smart_playlists.refresh"].interval_seconds == 300
    # Phase 35: Collections' passes that act on their own are off until their settings turn them on
    collections_on = {n: r.enabled for n, r in by_name.items() if n.startswith("collections.")}
    assert collections_on == {"collections.acquire": False, "collections.catalog_refresh": False,
                              "collections.cleanup": True, "collections.digest": True, "collections.enroll": False,
                              "collections.reconcile": True}  # fmt: skip
    # Phase 36: Quality's passes are off until their settings turn them on; quality.reconcile is a cheap guard
    quality_on = {n: (r.interval_seconds, r.enabled) for n, r in by_name.items() if n.startswith("quality.")}
    assert quality_on == {"quality.backups": (86400, False), "quality.digest": (3600, False),
                          "quality.monitor": (3600, False), "quality.reconcile": (600, True),
                          "quality.run": (900, False)}  # fmt: skip
    # Phase 37: Watch's passes; detection and targets wait for monitoring, the others are one indexed lookup while
    # nothing uses them
    watch_on = {n: (r.interval_seconds, r.enabled) for n, r in by_name.items() if n.startswith("watch.")}
    assert watch_on == {"watch.cleanup": (86400, True), "watch.detect": (86400, False),
                        "watch.digest": (3600, True), "watch.radar": (3600, True), "watch.reminders": (600, True),
                        "watch.targets": (600, False)}  # fmt: skip
    # Phase 38: Migration's housekeeping is one indexed lookup while nothing was migrated
    assert (by_name["migrate.cleanup"].interval_seconds, by_name["migrate.cleanup"].enabled) == (3600, True)
    # Phase 40: Sonara Vault's daily maintenance pass (each step is cheap while the Vault is unused)
    vault_maintenance = by_name["vault.maintenance"]
    assert (vault_maintenance.interval_seconds, vault_maintenance.enabled) == (86400, True)
    # Phase 41: Time Machine's hourly tick (one schedule for everyone; one indexed lookup while nothing needs work)
    tick = by_name["timemachine.tick"]
    assert (tick.interval_seconds, tick.enabled) == (3600, True)
    # Phase 42: Blend's tick (a few indexed lookups while there are no Blends)
    blend_tick = by_name["blend.tick"]
    assert (blend_tick.interval_seconds, blend_tick.enabled) == (900, True)
    insights_tick = by_name["insights.tick"]  # also while Insights is off: files that were to be deleted are
    assert (insights_tick.interval_seconds, insights_tick.enabled) == (900, True)
    # Phase 43: the server's own numbers
    metrics_on = {n: (r.interval_seconds, r.enabled) for n, r in by_name.items() if n.startswith("metrics.")}
    assert metrics_on == {"metrics.daily": (86400, True), "metrics.flush": (300, True)}


def test_claim_due_advances_and_skips_locked(db: Session) -> None:
    from sonara.db.session import get_sessionmaker
    from sonara.services import scheduling

    now = utcnow()
    db.add_all(
        [
            ScheduledTask(task_name="t.due", interval_seconds=600, next_run_at=now - timedelta(hours=3)),
            ScheduledTask(task_name="t.later", interval_seconds=600, next_run_at=now + timedelta(hours=1)),
            ScheduledTask(
                task_name="t.off", interval_seconds=600, enabled=False, next_run_at=now - timedelta(hours=1)
            ),
        ]
    )
    db.commit()

    other = get_sessionmaker()()
    try:
        first = scheduling.claim_due(db, now=now)
        # A concurrent scheduler sees the row as locked and claims nothing.
        assert scheduling.claim_due(other, now=now) == []
        other.rollback()
        db.commit()
    finally:
        other.close()

    assert [t.task_name for t in first] == ["t.due"]
    row = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == "t.due"))
    assert row is not None
    # Missed runs are not replayed: the next run is one interval after now.
    assert row.next_run_at == now + timedelta(seconds=600)
    assert scheduling.claim_due(db, now=now) == []


def test_scheduler_tick_enqueues_after_commit(db: Session) -> None:
    from sonara.scheduler.loop import Scheduler

    db.add(ScheduledTask(task_name="maintenance.purge_sessions", interval_seconds=3600, next_run_at=utcnow()))
    db.commit()
    with patch("sonara.worker.app.celery_app.send_task") as send:
        assert Scheduler().tick() == 1
    send.assert_called_once_with("maintenance.purge_sessions", kwargs={"entity_id": None})


def test_purge_sessions_task(db: Session, client: Any) -> None:
    from sonara.models import AuthSession
    from sonara.worker.tasks import purge_sessions
    from tests.helpers import create_admin

    create_admin(client)
    session = db.scalar(select(AuthSession))
    assert session is not None
    session.expires_at = utcnow() - timedelta(days=30)
    db.commit()
    assert purge_sessions.run() == 1
    assert db.scalar(select(AuthSession)) is None


def test_worker_processes_open_their_own_database_connections(db: Session) -> None:
    # Prefork pool processes must not reuse connections inherited from the parent: one socket shared by several
    # processes interleaves their queries ("connection in transaction status INTRANS").
    from sonara.db.session import get_engine
    from sonara.worker.app import _own_database_connections

    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    assert engine.pool.checkedin() >= 1  # type: ignore[attr-defined]
    _own_database_connections()
    assert engine.pool.checkedin() == 0  # type: ignore[attr-defined]
    with engine.connect() as conn:  # and the engine still works, with a new connection
        assert conn.execute(text("SELECT 1")).scalar() == 1
