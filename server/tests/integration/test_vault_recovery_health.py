"""Sonara Vault recovery readiness (Phase 40, decisions §12, spec 55.36/55.37): recovery objectives and their alerts
(one alert and one event per violation, resolved when met again), the measured and estimated restore time, the
overview and health pages from real data, PostgreSQL PITR detection that never shows the archive command, the Vault
settings route and permissions."""

from __future__ import annotations

import json
import uuid
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    VaultAlert,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultRecycleBin,
    VaultRestoreTest,
)
from sonara.services.vault import objectives, recovery_health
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


def _policy(db: Session, destination_id: uuid.UUID, **fields: Any) -> VaultPolicy:
    policy = VaultPolicy(name=f"Policy {uuid.uuid4().hex[:6]}", categories=["database"],
                         destination_ids=[destination_id], **fields)  # fmt: skip
    db.add(policy)
    db.commit()
    return policy


def _age(db: Session, point: VaultRecoveryPoint, hours: float) -> None:
    point.created_at = utcnow() - timedelta(hours=hours)
    point.completed_at = point.created_at
    db.commit()


def _open(db: Session, kind: str, policy: VaultPolicy) -> list[VaultAlert]:
    db.expire_all()
    return list(db.scalars(select(VaultAlert).where(VaultAlert.kind == kind, VaultAlert.subject_id == str(policy.id),
                                                    VaultAlert.resolved_at.is_(None))))  # fmt: skip


def test_a_missed_recovery_point_objective_alerts_once_and_resolves(
    client: TestClient, db: Session, vault_dir: Path, captured: list[Any]
) -> None:
    complete_setup(client)
    destination = builtin_destination(db)
    policy = _policy(db, destination.id, rpo_minutes=60)
    state = objectives.evaluate(db, policy.id)
    assert state["status"] == "missed" and state["rpo"] == "violated" and state["newest_point_id"] is None

    old = make_point(db, destination, policy_id=policy.id)
    _age(db, old, 3)
    for _ in range(2):
        state = objectives.evaluate(db, policy.id, record=True)
        db.commit()
    assert state["status"] == "missed" and state["point_age_minutes"] >= 179
    assert not state["independent_copy"]  # the built-in destination is a local rollback
    assert any("minutes old" in reason for reason in state["reasons"])
    assert len(_open(db, "rpo_violated", policy)) == 1
    violated = [p for name, p in captured if name == "vault.recovery_objective_violated"]
    assert len(violated) == 1 and violated[0]["objective"] == "rpo" and violated[0]["target_minutes"] == 60

    make_point(db, destination, policy_id=policy.id)
    state = objectives.evaluate(db, policy.id, record=True)
    db.commit()
    assert (
        state["rpo"] == "met" and state["status"] == "at_risk"
    )  # met, but no independent copy or verification
    assert _open(db, "rpo_violated", policy) == []
    # a point that failed verification doesn't count
    newest = db.get(VaultRecoveryPoint, state["newest_point_id"])
    assert newest is not None
    newest.verification = "failed"
    db.commit()
    assert objectives.evaluate(db, policy.id)["newest_point_id"] == old.id


def test_the_recovery_time_objective_uses_measured_then_estimated_restores(
    client: TestClient, db: Session, vault_dir: Path, captured: list[Any]
) -> None:
    complete_setup(client)
    destination = builtin_destination(db)
    policy = _policy(db, destination.id, rto_minutes=10)
    point = make_point(db, destination, policy_id=policy.id)
    state = objectives.evaluate(db, policy.id, record=True)
    assert state["rto"] == "unknown" and state["restore_minutes"] == {"measured": None, "estimated": None}
    assert _open(db, "rto_violated", policy) == []

    # an estimate from a restore test's measured throughput and the point's size
    point.counts = {**(point.counts or {}), "bytes_total": 2_000_000}
    db.add(VaultRestoreTest(point_id=point.id, scope="metadata", status="passed", duration_s=3.0,
                            report={"throughput_bps": 1000}, finished_at=utcnow()))  # fmt: skip
    db.commit()
    state = objectives.evaluate(db, policy.id, record=True)
    db.commit()
    assert state["rto"] == "at_risk" and state["restore_minutes"]["estimated"]["seconds"] == 2000.0
    alert = _open(db, "rto_violated", policy)
    assert len(alert) == 1 and alert[0].severity == "warning"

    # a measured full restore wins over the estimate
    db.add(VaultRestoreTest(point_id=point.id, policy_id=policy.id, scope="full", status="passed", duration_s=1800.0,
                            finished_at=utcnow()))  # fmt: skip
    db.commit()
    state = objectives.evaluate(db, policy.id, record=True)
    db.commit()
    assert state["rto"] == "violated" and state["status"] == "missed"
    assert state["restore_minutes"]["measured"]["source"] == "restore_test"
    assert state["restore_tested"]
    db.add(VaultRestoreTest(point_id=point.id, policy_id=policy.id, scope="full", status="passed", duration_s=60.0,
                            finished_at=utcnow() + timedelta(seconds=5)))  # fmt: skip
    db.commit()
    state = objectives.evaluate(db, policy.id, record=True)
    db.commit()
    assert state["rto"] == "met" and _open(db, "rto_violated", policy) == []
    assert [p["objective"] for name, p in captured if name == "vault.recovery_objective_violated"] == ["rto"]


class _Result:
    def __init__(self, row: Any) -> None:
        self.row = row

    def one(self) -> Any:
        return self.row

    def first(self) -> Any:
        return self.row


class _FakeDb:
    """Answers the two PITR queries with fixed rows."""

    def __init__(
        self, settings: tuple[Any, ...] | Exception, archiver: tuple[Any, ...] | None = None
    ) -> None:
        self.settings, self.archiver = settings, archiver

    def begin_nested(self) -> Any:
        return nullcontext()

    def execute(self, statement: Any, *args: Any) -> _Result:
        if isinstance(self.settings, Exception):
            raise self.settings
        return _Result(self.settings if "current_setting" in str(statement) else self.archiver)


def test_pitr_is_detected_without_showing_the_archive_command(
    client: TestClient, db: Session, vault_dir: Path
) -> None:
    secret_command = "aws s3 cp %p s3://bucket/wal/%f --secret-access-key AKIDSECRETVALUE"
    outside = recovery_health.pitr(_FakeDb(("on", secret_command, ""), (12, 0, None, None)))  # type: ignore[arg-type]
    assert outside["status"] == "configured_outside" and outside["archive_target_set"] is True
    assert outside["archiver"]["archived_count"] == 12 and outside["sonara_feature"] is False
    assert "AKIDSECRETVALUE" not in json.dumps(outside, default=str) and "not verified" in outside["message"]
    nothing = recovery_health.pitr(_FakeDb(("on", "", ""), None))  # type: ignore[arg-type]
    assert nothing["status"] == "not_configured" and nothing["archive_target_set"] is False
    off = recovery_health.pitr(_FakeDb(("off", "(disabled)", ""), None))  # type: ignore[arg-type]
    assert off["status"] == "not_configured"
    hidden = recovery_health.pitr(_FakeDb(("on", None, None), None))  # type: ignore[arg-type]
    assert hidden["status"] == "configured_outside" and hidden["archive_target_set"] is None
    broken = recovery_health.pitr(_FakeDb(RuntimeError("permission denied"), None))  # type: ignore[arg-type]
    assert broken["status"] == "unknown"

    admin = complete_setup(client)
    r = admin.get(f"{API}/vault/health")
    assert r.status_code == 200, r.text
    real = r.json()["pitr"]
    assert (
        real["status"] in ("not_configured", "configured_outside", "unknown")
        and real["sonara_feature"] is False
    )
    assert "archive_command" not in real


def test_the_overview_and_health_pages_report_real_data(
    client: TestClient, app: Any, db: Session, vault_dir: Path
) -> None:
    admin = complete_setup(client)
    destination = builtin_destination(db, essential=False)
    policy = _policy(db, destination.id, rpo_minutes=1440)
    make_point(db, destination, policy_id=policy.id, status="partial")
    make_point(db, destination, policy_id=policy.id)
    db.add(VaultRecycleBin(entity_type="playlist", entity_id=str(uuid.uuid4()), label="Road trip"))
    db.add(VaultRecycleBin(entity_type="playlist", entity_id=str(uuid.uuid4()), label="Gone", state="purged"))
    db.commit()

    r = admin.get(f"{API}/vault/overview")
    assert r.status_code == 200, r.text
    body = r.json()
    for key in ("last_successful_backup", "last_verified_point", "last_restore_test", "protected_recordings",
                "unprotected_assets", "storage_usage", "dedup_savings", "recovery_points", "recoverable_deleted_items",
                "destination_health", "encryption", "retention", "objectives", "estimated_costs", "warnings",
                "three_two_one"):  # fmt: skip
        assert key in body, key
    assert body["recovery_points"]["by_status"] == {"complete": 1, "partial": 1}
    assert body["last_successful_backup"]["status"] == "complete" and body["last_verified_point"] is None
    assert body["last_restore_test"] is None
    assert body["recoverable_deleted_items"] == 1
    assert body["objectives"]["policies"][0]["policy_id"] == str(policy.id)
    assert body["estimated_costs"] is None or body["estimated_costs"]["estimate"] is True
    assert body["protected_recordings"]["total"] == 0
    assert body["three_two_one"] is None  # no policy sets a protection target
    policy.protection_target = "3-2-1"
    db.commit()
    three = admin.get(f"{API}/vault/overview").json()["three_two_one"]
    assert three["met"] == "not_met"  # one copy on this server besides the original
    assert three["policies"] == [{"policy_id": str(policy.id), "name": policy.name, "target": "3-2-1",
                                  "met": "not_met"}]  # fmt: skip

    r = admin.get(f"{API}/vault/health")
    assert r.status_code == 200, r.text
    health = r.json()
    assert [p["id"] for p in health["policies"]] == [str(policy.id)]
    builtin = next(d for d in health["destinations"] if d["id"] == str(destination.id))
    assert builtin["role"] == "local_rollback"
    assert {c["category"] for c in health["categories"]} >= {"database", "audio"}
    database = next(c for c in health["categories"] if c["category"] == "database")
    assert database["protected"]
    assert "audio" in health["unprotected_categories"]  # the policy covers the database only

    admin.post(f"{API}/users", json={"username": "listener", "password": "listener-password-1",
                                     "display_name": "L", "roles": ["user"]})  # fmt: skip
    with TestClient(app, base_url="http://testserver") as raw:
        listener = login(raw, "listener", "listener-password-1")
        assert listener.get(f"{API}/vault/overview").status_code == 403
        assert listener.get(f"{API}/vault/health").status_code == 403
        assert listener.get(f"{API}/vault/settings").status_code == 403
    token = admin.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["library:read"]}).json()["token"]
    assert (
        client.get(f"{API}/vault/overview", headers={"Authorization": f"Bearer {token}"}).status_code == 403
    )


def test_the_vault_settings_are_validated_and_audited(
    client: TestClient, db: Session, vault_dir: Path
) -> None:
    admin = complete_setup(client)
    current = admin.get(f"{API}/vault/settings")
    assert current.status_code == 200 and current.json()["timezone"] == "UTC"
    body = current.json()
    bad = admin.put(f"{API}/vault/settings", json={**body, "timezone": "Mars/Olympus"})
    assert bad.status_code == 422 and "unknown time zone" in bad.text
    assert admin.put(f"{API}/vault/settings", json={**body, "max_concurrent_jobs": 9}).status_code == 422
    assert (
        admin.put(f"{API}/vault/settings", json={**body, "protection": {"nonsense": "off"}}).status_code
        == 422
    )
    missing = admin.put(f"{API}/vault/settings", json={**body, "operation_destination_id": str(uuid.uuid4())})
    assert missing.status_code == 422 and "no such destination" in missing.text

    destination = builtin_destination(db)
    r = admin.put(f"{API}/vault/settings", json={**body, "timezone": "Europe/Berlin", "recycle_bin_days": 14,
                                                 "operation_destination_id": str(destination.id)})  # fmt: skip
    assert r.status_code == 200, r.text
    assert admin.get(f"{API}/vault/settings").json()["recycle_bin_days"] == 14
    from sonara.services.vault import config

    assert config.settings(db).timezone == "Europe/Berlin"
    db.expire_all()
    entry = db.scalar(
        select(AuditLog).where(AuditLog.action == "settings.update", AuditLog.target_id == "vault")
    )
    assert entry is not None
    assert entry.details["changed"] == ["operation_destination_id", "recycle_bin_days", "timezone"]
    assert (
        int(db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.target_id == "vault")) or 0)
        == 1
    )
