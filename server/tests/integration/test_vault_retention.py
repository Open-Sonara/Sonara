"""Sonara Vault (Phase 40) retention, garbage collection and budgets with a database: what retention keeps (chains an
incremental needs, the last verified point, pinned, protected and in-use points, operation points for a while, points
without a policy, a deleted policy's points by its snapshot), a provider lock blocking removal, expiry after a backup
(not in recovery mode), the preview and execute routes, the daily pass announcing an expiring verified point;
garbage collection never sweeping referenced objects (other points, Quality's audio backups, Migration's journal,
protected operations, objects written recently) and stopping without deleting anything when a manifest can't be
read; budgets refusing with the right reason (quota, monthly transfer, estimated cost), announcing 80 % once,
usage rows upserted, the snapshot and ``GET /vault/usage``."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioBackup,
    AuditLog,
    MigrationJob,
    MigrationJournalEntry,
    StorageLocation,
    VaultAlert,
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultOperation,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultRestore,
    VaultUsageRecord,
)
from sonara.services.vault import (
    budgets,
    keys,
    policies,
    policies_schedule,
    repository,
    retention,
    retention_gc,
)
from sonara.services.vault.store import open_store
from tests.helpers import ApiClient, complete_setup
from tests.storage_helpers import create_local_location, test_and_enable
from tests.vault_helpers import (
    FileSpec,
    builtin_destination,
    location_destination,
    make_point,
    run_jobs_inline,
)

pytestmark = pytest.mark.integration
API = "/api/v1"


def _policy(db: Session, destination: VaultDestination, retention_rules: dict[str, Any], *, name: str = "Nightly",
            **values: Any) -> VaultPolicy:  # fmt: skip
    data = {"name": name, "categories": ["database"], "backup_type": "metadata",
            "destination_ids": [destination.id], "retention": retention_rules, **values}  # fmt: skip
    policy = policies.create_policy(db, data, actor=None)
    db.commit()
    return policy


def _point(db: Session, policy: VaultPolicy | None, days: float, *, kind: str = "full", status: str = "complete",
           verification: str = "uploaded", parent: VaultRecoveryPoint | None = None,
           base: VaultRecoveryPoint | None = None, **values: Any) -> VaultRecoveryPoint:  # fmt: skip
    when = utcnow() - timedelta(days=days)
    point = VaultRecoveryPoint(kind=kind, status=status, policy_id=policy.id if policy else None,
                               categories=values.pop("categories", ["database"]), created_at=when,
                               completed_at=when if status == "complete" else None, verification=verification,
                               parent_id=parent.id if parent else None, base_id=base.id if base else None,
                               **values)  # fmt: skip
    db.add(point)
    db.flush()
    return point


def _captured(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(hooks, "emit", lambda db, name, payload, **kw: sent.append((name, payload)) or 1)
    return sent


def _object(db: Session, destination: VaultDestination, data: bytes, work: Path) -> VaultObject:
    """A content object on the destination that no point names (committed)."""
    source = work / f"object-{uuid.uuid4().hex}"
    source.write_bytes(data)
    put = repository.put_object(db, open_store(db, destination), destination, source, "audio",
                                keys.encryption_for(db, destination), work_dir=work)  # fmt: skip
    db.commit()
    return put.object


def _by_content(db: Session, destination: VaultDestination, data: bytes) -> VaultObject:
    db.expire_all()
    row = db.scalar(select(VaultObject).where(VaultObject.destination_id == destination.id,
                                              VaultObject.plaintext_sha256 == hashlib.sha256(data).digest()))  # fmt: skip
    assert row is not None
    return row


def _age_objects(
    db: Session, destination: VaultDestination, *, except_ids: tuple[uuid.UUID, ...] = ()
) -> None:
    """Make the destination's objects older than garbage collection's grace period."""
    old = utcnow() - timedelta(days=2)
    db.execute(update(VaultObject).where(VaultObject.destination_id == destination.id,
                                         VaultObject.id.not_in(except_ids) if except_ids else True)
               .values(created_at=old, last_seen_at=old))  # fmt: skip
    db.commit()


def _open_alert(db: Session, kind: str, subject_id: Any) -> VaultAlert | None:
    db.expire_all()
    return db.scalar(select(VaultAlert).where(VaultAlert.kind == kind, VaultAlert.subject_id == str(subject_id),
                                              VaultAlert.resolved_at.is_(None)))  # fmt: skip


# --- what retention keeps ---------------------------------------------------------------------------------------------


def test_retention_keeps_chains_verified_pinned_protected_in_use_and_waits_for_locks(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any]
) -> None:
    admin = complete_setup(client)
    builtin = builtin_destination(db)
    policy = _policy(db, builtin, {"last": 1})
    now = utcnow()
    chain_base = _point(db, policy, 40)
    chain_kept = _point(db, policy, 39, kind="incremental", parent=chain_base, base=chain_base, pinned=True)
    seed_base = _point(db, policy, 30)
    seed_parent = _point(db, policy, 29, kind="incremental", parent=seed_base, base=seed_base)
    verified = _point(db, policy, 20, verification="integrity_verified")
    protected = _point(db, policy, 15, protected_until=now + timedelta(days=3))
    restoring = _point(db, policy, 12)
    locked = _point(db, policy, 10)
    plain = _point(db, policy, 8)
    newest = _point(db, policy, 1)
    _point(
        db, policy, 0, kind="incremental", status="creating", parent=seed_parent, base=seed_base
    )  # being written
    db.add(VaultRestore(point_id=restoring.id, state="preview"))
    lock_until = now + timedelta(days=2)
    db.add(
        VaultPointCopy(point_id=locked.id, destination_id=builtin.id, state="stored", retain_until=lock_until)
    )
    db.commit()

    reasons = {d.point.id: d for d in retention.plan(db, policy_id=policy.id)}
    assert set(reasons[newest.id].reasons) == {"last", "latest"}
    assert reasons[chain_kept.id].reasons == ["pinned"]
    assert {"base_of_incremental", "parent_of_incremental"} <= set(reasons[chain_base.id].reasons)
    assert reasons[seed_parent.id].reasons == ["parent_of_incremental"]
    assert "base_of_incremental" in reasons[seed_base.id].reasons
    assert set(reasons[verified.id].reasons) == {"latest_verified", "latest_instance_backup"}
    assert reasons[protected.id].reasons == ["protected"]
    assert reasons[protected.id].expires_at == protected.protected_until
    assert reasons[restoring.id].reasons == ["in_use"]
    assert reasons[locked.id].keep is False and reasons[locked.id].blockers == ["provider_lock"]
    assert reasons[plain.id].keep is False and reasons[plain.id].blockers == []
    assert retention.point_keep_reasons(db, verified.id) == reasons[verified.id].reasons
    assert retention.point_keep_reasons(db, plain.id) == []

    r = admin.post(f"{API}/vault/retention/preview", json={"policy_id": str(policy.id)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"] == {"points": 10, "keep": 8, "remove": 1, "waiting_for_lock": 1}
    rows = {p["point_id"]: p for p in body["points"]}
    assert rows[str(plain.id)]["removable"] is True and rows[str(locked.id)]["removable"] is False
    assert rows[str(verified.id)]["labels"] == ["Newest verified point", "Newest verified database backup"]
    assert (
        admin.post(f"{API}/vault/retention/execute", json={"policy_id": str(uuid.uuid4())}).status_code == 404
    )

    r = admin.post(f"{API}/vault/retention/execute", json={"policy_id": str(policy.id)})
    assert r.status_code == 202, r.text
    assert run_jobs_inline(dispatched) == ["completed"]  # nothing was on a destination: no garbage collection
    db.expire_all()
    done = db.get(VaultJob, uuid.UUID(r.json()["job"]["id"]))
    assert done is not None and done.result == {"expired": 2, "deleted": 1, "failed": 0, "waiting_for_lock": 1,
                                                "gc_destinations": 0}  # fmt: skip
    assert db.get(VaultRecoveryPoint, plain.id).status == "deleted"  # type: ignore[union-attr]
    waiting = db.get(VaultRecoveryPoint, locked.id)
    assert waiting is not None and waiting.status == "expired"
    assert waiting.expires_at is not None and waiting.expires_at.astimezone(UTC) == lock_until.astimezone(UTC)
    for point in (chain_base, chain_kept, seed_base, seed_parent, verified, protected, restoring, newest):
        assert db.get(VaultRecoveryPoint, point.id).status == "complete"  # type: ignore[union-attr]
    assert db.scalar(select(AuditLog).where(AuditLog.action == "vault.retention.execute")) is not None


def test_operation_points_deleted_policies_expiry_after_backup_and_the_daily_pass(
    db: Session, vault_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builtin = builtin_destination(db)
    sent = _captured(monkeypatch)
    policy = _policy(db, builtin, {"last": 1})
    older = _point(db, policy, 2)
    newer = _point(db, policy, 1, verification="integrity_verified")
    no_policy = _point(db, None, 400, kind="legacy")  # an earlier version's backup: only deleted by hand
    old_one_off = _point(db, None, 400)  # Back up now without a policy: kept like operation points
    new_one_off = _point(db, None, 3, kind="metadata")
    recent_operation = _point(db, None, 25, kind="operation", verification="integrity_verified")
    old_operation = _point(db, None, 45, kind="operation")
    gone = uuid.uuid4()
    snapshot = {
        "policy_id": str(gone),
        "policy_name": "Old nightly",
        "retention": {"last": 1},
        "timezone": "UTC",
    }
    left_old = _point(db, None, 6, retention_snapshot=snapshot)
    left_new = _point(db, None, 5, retention_snapshot=snapshot)
    db.commit()

    with monkeypatch.context() as patched:  # nothing is removed automatically in recovery mode
        patched.setattr(policies_schedule, "recovery_mode_active", lambda db: True)
        retention.apply_after_backup(db, policy.id)
        assert retention.daily(db) == {"skipped": "recovery_mode"}
        db.commit()
    db.expire_all()
    assert db.get(VaultRecoveryPoint, older.id).status == "complete"  # type: ignore[union-attr]
    assert db.scalar(select(VaultJob).where(VaultJob.kind == "retention")) is None

    retention.apply_after_backup(db, policy.id)
    db.commit()
    db.expire_all()
    assert db.get(VaultRecoveryPoint, older.id).status == "expired"  # type: ignore[union-attr]
    assert db.get(VaultRecoveryPoint, newer.id).status == "complete"  # type: ignore[union-attr]
    job = db.scalar(select(VaultJob).where(VaultJob.kind == "retention"))
    assert job is not None and job.job_key == f"retention:{policy.id}" and job.policy_id == policy.id

    decisions = {d["point_id"]: d for d in retention.preview(db)}
    assert decisions[no_policy.id]["reasons"] == ["no_policy"]
    assert (
        decisions[new_one_off.id]["reasons"] == ["one_off"]
        and decisions[new_one_off.id]["group"] == "one-off"
    )
    assert decisions[old_one_off.id]["removable"] is True
    assert decisions[recent_operation.id]["reasons"] == ["operation_point"]
    assert decisions[recent_operation.id]["group"] == "operations"
    assert decisions[old_operation.id]["removable"] is True
    assert (
        decisions[left_old.id]["removable"] is True and decisions[left_old.id]["from_deleted_policy"] is True
    )
    assert decisions[left_old.id]["policy_name"] == "Old nightly"
    assert set(decisions[left_new.id]["reasons"]) == {"last", "latest"}
    assert set(decisions[newer.id]["reasons"]) == {
        "last",
        "latest",
        "latest_verified",
        "latest_instance_backup",
    }
    assert {d["point_id"] for d in retention.preview(db, policy_id=gone)} == {left_old.id, left_new.id}

    first = retention.daily(db)
    db.commit()
    # expired: the old operation point, the old one-off point and the deleted policy's older point
    assert first["expired"] == 3 and first["expiring"] == 1
    expiring = [payload for name, payload in sent if name == "vault.recovery_point_expiring"]
    assert (
        len(expiring) == 1
        and expiring[0]["point_id"] == str(recent_operation.id)
        and expiring[0]["kind"] == "operation"
    )
    assert _open_alert(db, "point_expiring", recent_operation.id) is not None
    assert retention.daily(db)["expiring"] == 0  # announced once
    db.commit()
    assert db.get(VaultRecoveryPoint, old_operation.id).status == "expired"  # type: ignore[union-attr]
    assert db.get(VaultRecoveryPoint, no_policy.id).status == "complete"  # type: ignore[union-attr]
    assert db.get(VaultRecoveryPoint, old_one_off.id).status == "expired"  # type: ignore[union-attr]
    assert db.get(VaultRecoveryPoint, new_one_off.id).status == "complete"  # type: ignore[union-attr]

    point = db.get(VaultRecoveryPoint, recent_operation.id)
    assert point is not None
    point.pinned = True  # pinning keeps it, and the warning goes
    db.commit()
    retention.daily(db)
    db.commit()
    assert _open_alert(db, "point_expiring", recent_operation.id) is None
    assert retention.point_keep_reasons(db, recent_operation.id) == ["operation_point", "pinned"]
    pinned = next(d for d in retention.preview(db) if d["point_id"] == recent_operation.id)
    assert pinned["expires_at"] is None  # kept for another reason too: it doesn't go when the 30 days end


# --- garbage collection -----------------------------------------------------------------------------------------------


def test_garbage_collection_sweeps_only_what_nothing_needs(
    client: TestClient, db: Session, vault_dir: Path, tmp_path: Path, dispatched: list[Any]
) -> None:
    admin = complete_setup(client)
    builtin = builtin_destination(db)
    policy = _policy(db, builtin, {"last": 1})
    only_old, shared, only_new = b"only in the old point", b"in both points", b"only in the new point"
    old = make_point(db, builtin, database=False, policy_id=policy.id,
                     files=[FileSpec("A/1.flac", only_old), FileSpec("A/2.flac", shared)])  # fmt: skip
    new = make_point(db, builtin, database=False, policy_id=policy.id,
                     files=[FileSpec("A/2.flac", shared), FileSpec("A/3.flac", only_new)])  # fmt: skip
    old.created_at = utcnow() - timedelta(days=3)
    old_copy = db.scalar(select(VaultPointCopy).where(VaultPointCopy.point_id == old.id))
    assert old_copy is not None and old_copy.manifest_name
    old_manifest = old_copy.manifest_name
    db.commit()
    contents = {
        label: f"{label} object".encode() for label in ("quality", "journal", "operation", "orphan", "fresh")
    }
    made = {label: _object(db, builtin, data, tmp_path) for label, data in contents.items()}
    db.add(AudioBackup(source_sha256=b"\x01" * 32, state="verified", vault_object_id=made["quality"].id))
    migration = MigrationJob()
    db.add(migration)
    db.flush()
    db.add(MigrationJournalEntry(job_id=migration.id, op="created", target_table="tracks", target_id="1",
                                 vault_object_id=made["journal"].id))  # fmt: skip
    db.add(VaultOperation(kind="tracks.purge", status="protected", requirement="required", origin="request",
                          protected_objects={"audio:1": str(made["operation"].id)}))  # fmt: skip
    db.commit()
    _age_objects(db, builtin, except_ids=(made["fresh"].id,))
    store = open_store(db, builtin)
    files_list = repository.point_file_name(old.id, "files")

    r = admin.post(f"{API}/vault/retention/execute", json={"policy_id": str(policy.id)})
    assert r.status_code == 202, r.text
    assert run_jobs_inline(dispatched) == ["completed", "completed"]  # retention, then garbage collection
    db.expire_all()
    assert db.get(VaultRecoveryPoint, old.id).status == "deleted"  # type: ignore[union-attr]
    assert db.get(VaultRecoveryPoint, new.id).status == "complete"  # type: ignore[union-attr]
    assert store.head(old_manifest) is None
    gc = db.scalar(select(VaultJob).where(VaultJob.kind == "gc"))
    assert gc is not None and gc.status == "completed" and gc.job_key == f"gc:{builtin.id}"
    assert (
        gc.result["deleted"] == 3 and gc.result["failed"] == 0
    )  # the old point's file, its files list, the orphan

    swept = [_by_content(db, builtin, only_old), _by_content(db, builtin, contents["orphan"])]
    swept.append(db.scalar(select(VaultObject).where(VaultObject.destination_id == builtin.id,
                                                     VaultObject.name == files_list)))  # type: ignore[arg-type]  # fmt: skip
    for row in swept:
        assert row is not None and row.state == "deleted" and store.head(row.name) is None
    kept = [shared, only_new, *(contents[k] for k in ("quality", "journal", "operation", "fresh"))]
    for data in kept:
        row = _by_content(db, builtin, data)
        assert row.state == "present" and store.head(row.name) is not None, data
    usage = db.scalar(select(VaultUsageRecord).where(VaultUsageRecord.destination_id == builtin.id,
                                                     VaultUsageRecord.policy_id.is_(None)))  # fmt: skip
    assert usage is not None and usage.requests >= 3
    assert db.scalar(select(AuditLog).where(AuditLog.action == "vault.gc")) is not None


def test_garbage_collection_deletes_nothing_when_a_manifest_cannot_be_read(
    db: Session, vault_dir: Path, tmp_path: Path, dispatched: list[Any]
) -> None:
    builtin = builtin_destination(db)
    point = make_point(db, builtin, database=False, files=[FileSpec("A/1.flac", b"a kept file")])
    orphan = _object(db, builtin, b"nothing names this", tmp_path)
    _age_objects(db, builtin)
    copy = db.scalar(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id))
    store = open_store(db, builtin)
    assert copy is not None and copy.manifest_name
    target = store.local_path(copy.manifest_name)
    assert target is not None
    target.write_bytes(b"{not a manifest")

    retention_gc.start(db, builtin.id)
    db.commit()
    assert run_jobs_inline(dispatched) == ["failed"]
    assert _open_alert(db, "chain_invalid", builtin.id) is not None
    row = _by_content(db, builtin, b"nothing names this")
    assert row.id == orphan.id and row.state == "present" and store.head(row.name) is not None
    assert db.scalar(select(AuditLog).where(AuditLog.action == "vault.gc")) is None


def test_garbage_collection_lock_is_exclusive(db: Session, vault_dir: Path) -> None:
    builtin = builtin_destination(db)
    with retention_gc.writing(builtin.id) as allowed:
        assert allowed
        lock = retention_gc.DestinationLock(builtin.id)
        assert lock.acquire() is False  # a writer holds it shared
    lock = retention_gc.DestinationLock(builtin.id)
    assert lock.acquire() is True
    try:
        with retention_gc.writing(builtin.id) as allowed:
            assert allowed is False
    finally:
        lock.release()


# --- budgets ----------------------------------------------------------------------------------------------------------


def _priced_destination(admin: ApiClient, db: Session, music_dir: Path) -> VaultDestination:
    folder = music_dir / f"vault-disk-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    made = create_local_location(admin, str(folder), name="Priced disk")
    test_and_enable(admin, made["id"])
    db.expire_all()
    location = db.get(StorageLocation, uuid.UUID(made["id"]))
    assert location is not None
    location.pricing = {"per_gb_ingress": 1024, "currency": "USD"}  # 1 MiB uploaded costs 1.00
    db.commit()
    return location_destination(db, made["id"], name="Priced")


def test_budgets_refuse_with_the_right_reason_and_announce_once(
    client: TestClient, db: Session, vault_dir: Path, music_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = complete_setup(client)
    destination = _priced_destination(admin, db, music_dir)
    sent = _captured(monkeypatch)
    limited = _policy(db, destination, {"last": 3}, name="Limited",
                      limits={"max_storage_bytes": 10_000, "max_transfer_bytes_month": 1_000_000,
                              "max_cost_month": 2, "currency": "USD"})  # fmt: skip

    def check(size: int, direction: Any = "upload", policy: VaultPolicy | None = limited) -> str | None:
        result = budgets.check_object(db, policy_id=policy.id if policy else None, destination_id=destination.id,
                                      size=size, direction=direction)  # fmt: skip
        db.commit()
        return result

    def named(event: str) -> list[dict[str, Any]]:
        return [payload for name, payload in sent if name == event]

    # the policy's storage limit
    assert check(5_000) is None and not sent
    assert check(9_000) is None and check(9_500) is None
    assert [p["reason"] for p in named("vault.retention_threshold_reached")] == ["storage_80_percent"]
    assert check(20_000) == "quota_reached" and check(20_000) == "quota_reached"
    reached = named("vault.backup_quota_reached")
    assert len(reached) == 1 and reached[0]["reason"] == "quota_reached"
    assert reached[0]["policy_name"] == "Limited"
    assert _open_alert(db, "quota_reached", limited.id) is not None

    # the monthly transfer limit, counted from usage rows (one per month, policy and destination)
    budgets.record_transfer(db, policy_id=limited.id, destination_id=destination.id, uploaded=500_000)
    budgets.record_transfer(
        db, policy_id=limited.id, destination_id=destination.id, uploaded=400_000, requests=3
    )
    budgets.record_transfer(db, policy_id=limited.id, destination_id=destination.id)  # nothing moved
    db.commit()
    rows = list(db.scalars(select(VaultUsageRecord).where(VaultUsageRecord.policy_id == limited.id)))
    assert len(rows) == 1 and rows[0].bytes_uploaded == 900_000 and rows[0].requests == 3
    assert check(1_000) is None
    assert "transfer_80_percent" in [p["reason"] for p in named("vault.retention_threshold_reached")]
    budgets.record_transfer(db, policy_id=limited.id, destination_id=destination.id, downloaded=200_000)
    db.commit()
    assert check(10, "download") == "transfer_limit"  # read fresh: the session keeps objects across commits
    db.expire_all()
    rows = list(db.scalars(select(VaultUsageRecord).where(VaultUsageRecord.policy_id == limited.id)))
    assert len(rows) == 1 and rows[0].bytes_downloaded == 200_000

    # the estimated monthly cost (skipped when the currency isn't the prices')
    costly = _policy(
        db, destination, {"last": 3}, name="Costly", limits={"max_cost_month": 0.5, "currency": "USD"}
    )
    euros = _policy(
        db, destination, {"last": 3}, name="Euros", limits={"max_cost_month": 0.5, "currency": "EUR"}
    )
    assert check(1024 * 1024, policy=costly) == "cost_limit"
    assert check(1024 * 1024, policy=euros) is None
    assert check(100 * 1024, policy=costly) is None  # 0.10 of 0.50

    # the destination's quota (any policy, or none)
    db.expire_all()
    stored = budgets.destination_stored(db, destination.id)
    row = db.get(VaultDestination, destination.id)
    assert row is not None
    row.quota_bytes = stored + 1_000
    db.commit()
    assert check(900, policy=None) is None
    assert "destination_quota_80_percent" in [p["reason"] for p in named("vault.retention_threshold_reached")]
    assert check(5_000, policy=None) == "quota_reached"
    assert _open_alert(db, "quota_reached", destination.id) is not None

    # the daily snapshot: stored bytes and estimated cost per destination; alerts that no longer apply close
    row.quota_bytes = None
    db.commit()
    result = budgets.snapshot(db)
    db.commit()
    assert (
        result["resolved"] == 2
    )  # the destination's quota and Costly's cost; Limited's transfer is still over
    assert _open_alert(db, "quota_reached", destination.id) is None
    assert _open_alert(db, "quota_reached", costly.id) is None
    assert _open_alert(db, "quota_reached", limited.id) is not None
    total = db.scalar(select(VaultUsageRecord).where(VaultUsageRecord.destination_id == destination.id,
                                                     VaultUsageRecord.policy_id.is_(None)))  # fmt: skip
    assert total is not None and total.stored_bytes == stored and total.currency == "USD"
    assert total.estimated_cost is not None

    report = admin.get(f"{API}/vault/usage").json()
    mine = next(d for d in report["destinations"] if d["id"] == str(destination.id))
    assert mine["priced"] is True and mine["stored_bytes"] == stored
    used = next(p for p in report["policies"] if p["id"] == str(limited.id))
    assert used["transferred_bytes_month"] == 1_100_000 and used["currency"] == "USD"
    assert report["estimate_notice"] == budgets.ESTIMATE_NOTICE
    assert any(
        r["policy_id"] == str(limited.id) and r["bytes_uploaded"] == 900_000 for r in report["records"]
    )
