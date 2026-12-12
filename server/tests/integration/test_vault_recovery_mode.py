"""Sonara Vault recovery mode (Phase 40, decisions §13, spec 55.28 step 13): while it's on, only essential schedules
run, webhook deliveries and outbound notifications wait, Flow starts nothing and downloads don't start; the checks
run on the restored database; approving production activation releases what waited, wakes the hook retry and Flow,
announces the instance restore and is audited. People without vault.manage only learn whether it's on."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import get_engine
from sonara.models import AuditLog, ScheduledTask, User, VaultRestore, WebhookDelivery, WebhookSubscription
from sonara.services import acquisition, hooks, notifications, scheduling
from sonara.services.flow import engine
from sonara.services.vault import recovery_mode
from tests.helpers import complete_setup, login
from tests.vault_helpers import builtin_destination, make_point

pytestmark = pytest.mark.integration
API = "/api/v1"


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services.vault import events

    seen: list[tuple[str, dict[str, Any]]] = []
    original = events.emit

    def emit(db: Session, name: str, payload: dict[str, Any]) -> None:
        seen.append((name, payload))
        original(db, name, payload)

    monkeypatch.setattr(events, "emit", emit)
    return seen


def _locks(db: Session) -> int:
    """How many Flow start locks ``dispatch_pending`` takes (it takes one whenever it may start runs)."""
    seen: list[str] = []

    def spy(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "pg_advisory_xact_lock" in statement:
            seen.append(statement)

    event.listen(get_engine(), "before_cursor_execute", spy)
    try:
        engine.dispatch_pending(db)
    finally:
        event.remove(get_engine(), "before_cursor_execute", spy)
    db.rollback()
    return len(seen)


def test_recovery_mode_holds_outbound_work_until_approved(
    client: TestClient,
    app: Any,
    db: Session,
    vault_dir: Path,
    dispatched: list[Any],
    captured: list[Any],
) -> None:
    admin = complete_setup(client)
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    past = utcnow() - timedelta(minutes=5)
    db.add_all([
        ScheduledTask(task_name="maintenance.disk_check", interval_seconds=3600, next_run_at=past),
        ScheduledTask(task_name="library.rescan_test", interval_seconds=3600, next_run_at=past),
    ])  # fmt: skip
    created = admin.post(f"{API}/me/event-webhooks", json={"name": "Site", "url": "https://hooks.example.org/sonara",
                                                           "event_types": ["user.created"]})  # fmt: skip
    assert created.status_code == 201, created.text
    subscription = db.get(WebhookSubscription, uuid.UUID(created.json()["id"]))
    assert subscription is not None
    delivery = WebhookDelivery(subscription_id=subscription.id, event_id="evt_recovery", event_type="user.created",
                               payload={"type": "user.created"})  # fmt: skip
    db.add(delivery)
    destination = builtin_destination(db)
    point = make_point(db, destination)
    db.add(VaultRestore(kind="instance", state="completed", point_id=point.id, source="point", duration_s=42.0,
                        results={"counts": {"restored": 3, "skipped": 1, "failed": 0}}, finished_at=utcnow()))  # fmt: skip
    db.commit()
    assert _locks(db) == 1  # Flow may start runs before recovery mode
    recovery_mode.activate(
        db, point_id=point.id, checklist={"database": {"status": "done", "message": "Restored."}}
    )
    db.commit()

    assert recovery_mode.is_active(db)
    claimed = scheduling.claim_due(db)
    db.commit()
    names = {task.task_name for task in claimed}
    assert "maintenance.disk_check" in names and "library.rescan_test" not in names
    assert names <= recovery_mode.ESSENTIAL_TASKS
    assert hooks.deliver(delivery.id) == "retrying"
    db.expire_all()
    held = db.get(WebhookDelivery, delivery.id)
    assert held is not None and held.attempts == 0 and held.error == recovery_mode.HELD_DELIVERY
    assert held.next_attempt_at is not None and held.next_attempt_at > utcnow()
    assert notifications._deferred(None, db, user.id, None)
    assert _locks(db) == 0
    assert acquisition._held(db)

    # people without vault.manage only learn that it's on
    admin.post(f"{API}/users", json={"username": "listener", "password": "listener-password-1",
                                     "display_name": "L", "roles": ["user"]})  # fmt: skip
    with TestClient(app, base_url="http://testserver") as raw:
        listener = login(raw, "listener", "listener-password-1")
        assert listener.get(f"{API}/vault/recovery-mode").json() == {"active": True}
        assert listener.post(f"{API}/vault/recovery-mode/approve", json={"confirm": True}).status_code == 403
        assert listener.post(f"{API}/vault/recovery-mode/checks").status_code == 403
    state = admin.get(f"{API}/vault/recovery-mode").json()
    assert state["active"] and state["point_id"] == str(point.id)
    steps = {step["key"]: step for step in state["steps"]}
    assert steps["database"]["status"] == "done" and steps["checks"]["status"] == "pending"
    assert steps["integrations"]["counts"]["held_deliveries"] >= 1  # creating the listener queued another
    assert steps["caches"]["status"] == "info"

    checks = admin.post(f"{API}/vault/recovery-mode/checks")
    assert checks.status_code == 200, checks.text
    after = {step["key"]: step for step in checks.json()["steps"]}
    assert after["checks"]["status"] == "done", after["checks"]
    assert {"schema_at_head", "foreign_keys", "users_and_roles"} <= set(after["checks"]["results"])
    assert after["playback"]["status"] == "skipped"  # no folder library here

    assert admin.post(f"{API}/vault/recovery-mode/approve", json={"confirm": False}).status_code == 422
    dispatched.clear()
    approved = admin.post(f"{API}/vault/recovery-mode/approve", json={"confirm": True})
    assert approved.status_code == 200, approved.text
    assert approved.json()["active"] is False and approved.json()["approved_at"] is not None
    assert {name for name, _ in dispatched} >= {"hooks.retry", "flow.tick"}
    db.expire_all()
    released = db.get(WebhookDelivery, delivery.id)
    assert released is not None and released.error is None and released.next_attempt_at is not None
    assert released.next_attempt_at <= utcnow()
    completed = [p for name, p in captured if name == "vault.restore_completed"]
    assert len(completed) == 1 and completed[0]["kind"] == "instance" and completed[0]["restored"] == 3
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "vault.recovery_mode.approve"))
    assert entry is not None and entry.details["released_deliveries"] == 1
    assert admin.post(f"{API}/vault/recovery-mode/approve", json={"confirm": True}).status_code == 409

    assert not recovery_mode.is_active(db)
    assert not acquisition._held(db) and not notifications._deferred(None, db, user.id, None)
    assert _locks(db) == 1
    claimed = scheduling.claim_due(db)
    db.commit()
    assert "library.rescan_test" in {task.task_name for task in claimed}
    assert int(db.scalar(select(func.count()).select_from(AuditLog)
                         .where(AuditLog.action == "vault.recovery_mode.checks")) or 0) == 1  # fmt: skip


def test_essential_tasks_are_real_schedules(db: Session) -> None:
    names = {schedule.task_name for schedule in scheduling.system_schedules(db)}
    assert names >= recovery_mode.ESSENTIAL_TASKS
    assert "vault.maintenance" not in recovery_mode.ESSENTIAL_TASKS
