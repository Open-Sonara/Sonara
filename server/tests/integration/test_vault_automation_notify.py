"""Sonara Vault notifications, reports and protection settings (Phase 40, §55.36): the severity threshold (the server's
and a person's), critical items and protection blocks always sent, digests that hold only what they count and summarize
what the tables say, muting kept as chosen; reports built from real rows; the protection table and its changes; the
lists Flow's Vault pickers read."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, Notification, User, VaultPolicy, VaultRestoreTest, VaultVerification
from sonara.services.settings import VaultSettings, get_group, put_group
from sonara.services.vault import config, events, jobs, notify, reports
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import make_user
from tests.vault_helpers import builtin_destination, make_point

pytestmark = pytest.mark.integration
API = "/api/v1"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _set(db: Session, **changes: Any) -> None:
    current = get_group(db, "vault", VaultSettings)
    put_group(db, "vault", current.model_copy(update=changes))
    db.commit()
    config.invalidate()


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _titles(db: Session, user: User) -> list[str]:
    db.expire_all()
    return list(db.scalars(select(Notification.title).where(Notification.user_id == user.id,
                                                            Notification.category == "vault")
                           .order_by(Notification.created_at)))  # fmt: skip


def _send(db: Session, title: str, severity: str, event: str | None = None) -> None:
    events.notify_admins(db, title, severity=severity, data={"event": event} if event else None)
    db.commit()


# --- notifications ------------------------------------------------------------------------------------------------


def test_the_severity_threshold_of_the_server_and_of_a_person(
    admin: ApiClient, db: Session, vault_dir: Path
) -> None:
    me = _admin(db)
    _set(db, notification_min_severity="warning")
    _send(db, "Point expires soon", "info")
    _send(db, "Backup overdue", "warning")
    assert _titles(db, me) == ["Backup overdue"]

    r = admin.put(f"{API}/vault/notifications", json={"min_severity": "critical"})
    assert r.status_code == 200, r.text
    assert r.json()["min_severity"] == "critical" and r.json()["default_min_severity"] == "warning"
    db.expire_all()  # the test's session (expire_on_commit off) would keep the preferences it read before
    assert notify.min_severity(db, me.id) == "critical"
    _send(db, "Verification overdue", "warning")
    _send(db, "Backup failed twice", "critical")
    _send(db, "Deleting a library root was blocked", "warning", "vault.protection_blocked")  # always sent
    assert _titles(db, me) == ["Backup overdue", "Backup failed twice", "Deleting a library root was blocked"]

    r = admin.put(f"{API}/vault/notifications", json={"min_severity": None})
    assert r.json()["chosen_min_severity"] is None and r.json()["min_severity"] == "warning"
    assert admin.put(f"{API}/vault/notifications", json={"min_severity": "loud"}).status_code == 422


def test_digests_hold_only_what_they_count_and_muting_stays_the_persons_choice(
    admin: ApiClient, db: Session, vault_dir: Path
) -> None:
    me = _admin(db)
    r = admin.get(f"{API}/vault/notifications")
    assert r.json()["frequency"] == "instant" and r.json()["digests_available"] is False
    _set(db, digest_frequency="daily")
    assert admin.get(f"{API}/vault/notifications").json()["frequency"] == "daily"

    _send(db, "Backup completed", "info", "vault.backup_completed")  # counted by the digest: held
    _send(db, "Destination unavailable", "critical", "vault.backup_failed")  # critical: at once
    _send(db, "Something else", "info")  # the digest doesn't count it: at once
    assert _titles(db, me) == ["Destination unavailable", "Something else"]

    yesterday = utcnow() - timedelta(hours=20)
    for status in ("completed", "completed", "failed"):
        job = jobs.create(db, "backup", origin="schedule", enqueue=False)
        job.status, job.finished_at = status, yesterday
    point = make_point(db, builtin_destination(db), database=False)
    db.add(VaultVerification(point_id=point.id, destination_id=builtin_destination(db).id, level="checksum",
                             status="passed", started_at=yesterday, finished_at=yesterday))  # fmt: skip
    db.commit()
    assert notify.run(db) == {"sent": 1}
    db.commit()
    db.expire_all()
    digest = db.scalar(select(Notification).where(Notification.user_id == me.id,
                                                  Notification.data["kind"].astext == "vault_digest"))  # fmt: skip
    assert digest is not None and digest.title == "Your daily backup summary"
    assert digest.data["counts"] == {"backups_completed": 2, "backups_failed": 1, "verifications_passed": 1}
    assert digest.body.splitlines() == ["2 backups completed", "1 backup failed", "1 recovery point verified"]
    assert notify.run(db) == {"sent": 0}  # not again within the day

    r = admin.put(f"{API}/vault/notifications", json={"frequency": "instant"})
    assert r.json()["chosen_frequency"] == "instant"
    r = admin.put(f"{API}/me/notification-settings", json={"muted": ["vault"]})
    assert r.status_code == 200, r.text
    before = len(_titles(db, me))
    _send(db, "Recovery objective missed", "critical", "vault.recovery_objective_violated")
    assert len(_titles(db, me)) == before  # muted stays muted, critical included
    assert admin.get(f"{API}/vault/notifications").json()["muted"] is True


def test_a_digest_of_ones_own_restores(
    admin: ApiClient, client: TestClient, db: Session, vault_dir: Path
) -> None:
    _, sam_id = make_user(admin, client, "sam")
    sam = db.get(User, uuid.UUID(sam_id))
    assert sam is not None
    since = utcnow() - timedelta(days=1)
    found = notify.counts(db, sam.id, manager=False, since=since, until=utcnow())
    assert found == {}
    jobs.create(
        db, "backup", origin="schedule", enqueue=False
    ).status = "completed"  # not a person's business
    db.commit()
    assert notify.counts(db, sam.id, manager=False, since=since, until=utcnow()) == {}


# --- reports ------------------------------------------------------------------------------------------------------


def test_reports_count_what_happened(admin: ApiClient, db: Session, vault_dir: Path) -> None:
    destination = builtin_destination(db)
    for status in ("completed", "completed", "failed"):
        job = jobs.create(db, "backup", origin="schedule", enqueue=False)
        job.status = status
    make_point(db, destination, database=False, kind="full")
    make_point(db, destination, database=False, kind="incremental")
    policy = VaultPolicy(name="Nightly")
    db.add(policy)
    db.flush()
    db.add(VaultRestoreTest(policy_id=policy.id, scope="metadata", status="passed", duration_s=42,
                            media_sampled=3, media_ok=3, finished_at=utcnow()))  # fmt: skip
    db.commit()

    r = admin.post(f"{API}/vault/reports", json={"kind": "backup_summary"})
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["backups"]["completed"] == 2 and data["backups"]["failed"] == 1
    assert data["points"]["complete_by_kind"] == {"full": 1, "incremental": 1}
    assert [d["name"] for d in data["destinations"]] == [destination.name]
    assert r.json()["origin"] == "manual" and r.json()["label"] == "Backup summary"

    tests = admin.post(f"{API}/vault/reports", json={"kind": "restore_test"}).json()["data"]["tests"]
    assert tests["passed"] == 1 and tests["average_duration_s"] == 42.0 and tests["media_ok"] == 3
    usage = admin.post(f"{API}/vault/reports", json={"kind": "usage"}).json()["data"]
    assert usage["costs_are_estimates"] is True
    protection = admin.post(f"{API}/vault/reports", json={"kind": "protection"}).json()["data"]
    assert protection["operations"]["blocked"] == 0

    page = admin.get(f"{API}/vault/reports", params={"limit": 2}).json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    rest = admin.get(f"{API}/vault/reports", params={"cursor": page["next_cursor"]}).json()["items"]
    assert len(rest) == 2 and "data" not in rest[0]
    one = admin.get(f"{API}/vault/reports/{page['items'][0]['id']}")
    assert one.status_code == 200 and "data" in one.json()
    start = utcnow().isoformat()
    bad = admin.post(
        f"{API}/vault/reports", json={"kind": "usage", "period_start": start, "period_end": start}
    )
    assert bad.status_code == 422


def test_the_weekly_summary_is_made_once_a_week(admin: ApiClient, db: Session, vault_dir: Path) -> None:
    me = _admin(db)
    assert "report_id" in reports.weekly(db)
    db.commit()
    assert reports.weekly(db) == {"skipped": "made this week"}
    assert "Weekly backup summary" in _titles(db, me)
    _set(db, weekly_report=False)
    assert reports.weekly(db) == {"skipped": "turned off"}


def test_reports_and_protection_rules_need_vault_manage(admin: ApiClient, client: TestClient, db: Session,
                                                        vault_dir: Path) -> None:  # fmt: skip
    sam, _ = make_user(admin, client, "sam")
    assert sam.post(f"{API}/vault/reports", json={"kind": "usage"}).status_code == 403
    assert sam.get(f"{API}/vault/protection").status_code == 403
    assert sam.get(f"{API}/vault/choices/policy").status_code == 403
    assert sam.get(f"{API}/vault/notifications").status_code == 200  # one's own


# --- protection rules and picker lists ----------------------------------------------------------------------------


def test_the_protection_table_and_its_changes(admin: ApiClient, db: Session, vault_dir: Path) -> None:
    table = {row["kind"]: row for row in admin.get(f"{API}/vault/protection").json()["items"]}
    assert table["library_root.remove"]["requirement"] == "required"
    assert table["library_root.remove"]["source"] == "default"
    assert table["flow.checkpoint"]["configurable"] is False
    r = admin.put(f"{API}/vault/protection", json={"requirements": {"library.organize": "best_effort",
                                                                    "duplicates.merge": "required"}})  # fmt: skip
    assert r.status_code == 200, r.text
    table = {row["kind"]: row for row in r.json()["items"]}
    assert table["library.organize"] == {**table["library.organize"], "requirement": "best_effort",
                                         "source": "setting", "setting": "best_effort"}  # fmt: skip
    r = admin.put(f"{API}/vault/protection", json={"requirements": {"library.organize": None}})
    assert {row["kind"]: row for row in r.json()["items"]}["library.organize"]["source"] == "default"
    assert admin.put(f"{API}/vault/protection", json={"requirements": {"flow.checkpoint": "required"}}).status_code \
        == 422  # fmt: skip
    assert admin.put(f"{API}/vault/protection", json={"requirements": {"nope": "off"}}).status_code == 422
    db.expire_all()
    assert db.scalar(select(AuditLog).where(AuditLog.action == "vault.protection.update")) is not None


def test_the_lists_flows_vault_pickers_read(admin: ApiClient, db: Session, vault_dir: Path) -> None:
    destination = builtin_destination(db, essential=False)
    db.add_all([VaultPolicy(name="Nightly"), VaultPolicy(name="Archive", enabled=False)])
    db.flush()
    point = make_point(db, destination, database=False, kind="full")
    db.commit()
    policies = admin.get(f"{API}/vault/choices/policy").json()["items"]
    assert [(p["name"], p["hint"]) for p in policies] == [("Archive", "off"), ("Nightly", None)]
    destinations = admin.get(f"{API}/vault/choices/destination").json()["items"]
    assert [d["id"] for d in destinations] == [str(destination.id)]
    points = admin.get(f"{API}/vault/choices/recovery_point").json()["items"]
    assert [p["id"] for p in points] == [str(point.id)] and points[0]["hint"] == "full"
    assert admin.get(f"{API}/vault/choices/key").status_code == 422
