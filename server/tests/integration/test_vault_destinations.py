"""Sonara Vault (Phase 40) destinations with a database: the routes (create on a Storage location with the
repository header written, prefixes that overlap media refused, update, the connection test, delete refused while
copies exist and ``forget``), Storage's ``references()`` blocking a location Vault uses, encryption needing a key
with an independent recovery path, the classification (same disk, buckets on one account, unknown), the 3-2-1
assessment, provider capabilities on moto buckets with and without Object Lock and versioning, per-object
retention recorded on objects, and Storage's ``backups`` transfer kind (a window, jobs at once, local folders paced
for Vault's transfers)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    MediaAssetLocation,
    StorageLocation,
    StorageProvider,
    User,
    VaultDestination,
    VaultObject,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultRestoreTest,
    VaultVerification,
)
from sonara.services.storage import locations
from sonara.services.vault import destinations, destinations_capabilities, policies_assessment
from tests.helpers import complete_setup
from tests.storage_helpers import create_local_location, s3_client, s3_location, test_and_enable
from tests.vault_helpers import FileSpec, builtin_destination, location_destination, make_key, make_point

pytestmark = pytest.mark.integration
API = "/api/v1"


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _local(admin: Any, music_dir: Path) -> dict[str, Any]:
    folder = music_dir / f"vault-disk-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    made = create_local_location(admin, str(folder), name=f"Disk {uuid.uuid4().hex[:6]}")
    test_and_enable(admin, made["id"])
    return {"id": made["id"], "path": folder}


def _cloud(db: Session, *, flavor: str = "aws", provider: StorageProvider | None = None, name: str | None = None,
           endpoint: str = "https://s3.eu-west-1.amazonaws.com", **destination: Any) -> VaultDestination:  # fmt: skip
    """A destination row on a remote provider that is never contacted (classification and assessment only)."""
    if provider is None:
        provider = StorageProvider(name=f"Cloud {uuid.uuid4().hex[:6]}", kind="s3", flavor=flavor,
                                   endpoint_url=endpoint)  # fmt: skip
        db.add(provider)
        db.flush()
    location = StorageLocation(name=f"Bucket {uuid.uuid4().hex[:6]}", provider_id=provider.id, purpose="general",
                               mode="read_write", bucket=f"b-{uuid.uuid4().hex[:8]}", prefix="", enabled=True)  # fmt: skip
    db.add(location)
    db.flush()
    row = VaultDestination(name=name or f"Remote {uuid.uuid4().hex[:6]}", kind="location",
                           storage_location_id=location.id, prefix="vault", encryption="none", **destination)  # fmt: skip
    db.add(row)
    db.flush()
    return row


# --- routes -----------------------------------------------------------------------------------------------------------


def test_destination_routes_on_a_local_location(client: TestClient, db: Session, vault_dir: Path,
                                                music_dir: Path) -> None:  # fmt: skip
    admin = complete_setup(client)
    disk = _local(admin, music_dir)
    r = admin.post(f"{API}/vault/destinations", json={"name": "Second disk", "storage_location_id": disk["id"],
                                                       "prefix": "/sonara-vault/"})  # fmt: skip
    assert r.status_code == 201, r.text
    made = r.json()["destination"]
    assert made["prefix"] == "sonara-vault" and made["health"] == "ok" and made["empty"]
    assert (disk["path"] / "sonara-vault" / "sonara-vault.json").is_file()
    assert (
        made["role"] == "local_rollback" and made["role_source"] == "detected"
    )  # same disk as this server's data
    assert made["immutability"]["level"] == "none"
    destination_id = made["id"]

    # folders that overlap another destination, Sonara's own folders or stored media are refused
    nested = admin.post(f"{API}/vault/destinations", json={"name": "Nested", "storage_location_id": disk["id"],
                                                            "prefix": "sonara-vault/inner"})  # fmt: skip
    assert nested.status_code == 409 and nested.json()["error"]["details"]["reason"] == "prefix_overlap"
    reserved = admin.post(f"{API}/vault/destinations", json={"name": "Reserved", "storage_location_id": disk["id"],
                                                              "prefix": "backups"})  # fmt: skip
    assert reserved.status_code == 422
    db.add(MediaAssetLocation(asset_type="audio", asset_id=uuid.uuid4(), location_id=uuid.UUID(disk["id"]),
                              object_key="music/Artist/Song.flac", role="replica"))  # fmt: skip
    db.commit()
    media = admin.post(f"{API}/vault/destinations", json={"name": "Media", "storage_location_id": disk["id"],
                                                           "prefix": "music"})  # fmt: skip
    assert media.status_code == 409, media.text

    # changes
    r = admin.patch(f"{API}/vault/destinations/{destination_id}", json={"name": "Spare disk", "quota_bytes": 10**9,
                                                                        "role_declared": "independent"})  # fmt: skip
    assert r.status_code == 200, r.text
    changed = r.json()
    assert changed["name"] == "Spare disk" and changed["quota_bytes"] == 10**9
    assert changed["role"] == "local_rollback" and changed["role_contradicted"]  # the disk says otherwise
    r = admin.patch(f"{API}/vault/destinations/{destination_id}", json={"prefix": "vault-2"})
    assert r.status_code == 200 and r.json()["prefix"] == "vault-2", r.text
    assert (disk["path"] / "vault-2" / "sonara-vault.json").is_file()

    test = admin.post(f"{API}/vault/destinations/{destination_id}/test")
    assert test.status_code == 200 and test.json()["ok"], test.text
    assert [s["step"] for s in test.json()["steps"]] == ["connect", "write", "read", "delete", "repository"]
    assert not list((disk["path"] / "vault-2" / ".probe").glob("*"))

    # once something is stored: the prefix stays, deletion needs forget, and the location can't go
    destination = db.get(VaultDestination, uuid.UUID(destination_id))
    assert destination is not None
    db.refresh(destination)
    make_point(db, destination, database=False, files=[FileSpec("A/B/01.flac", b"audio bytes")])
    assert (
        admin.patch(f"{API}/vault/destinations/{destination_id}", json={"prefix": "vault-3"}).status_code
        == 409
    )
    location = db.get(StorageLocation, uuid.UUID(disk["id"]))
    assert location is not None
    refs = locations.references(db, location)
    assert refs["vault_destinations"] == 1 and refs["vault_objects"] >= 2
    gone = admin.delete(f"{API}/storage/locations/{disk['id']}")
    assert gone.status_code == 409, gone.text
    refused = admin.delete(f"{API}/vault/destinations/{destination_id}")
    assert refused.status_code == 409 and refused.json()["error"]["details"]["reason"] == "not_empty"
    r = admin.delete(f"{API}/vault/destinations/{destination_id}", params={"forget": "true"})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(VaultDestination, uuid.UUID(destination_id)) is None
    assert (disk["path"] / "vault-2" / "sonara-vault.json").is_file()  # forget never deletes data
    assert (
        db.scalar(select(VaultPointCopy).where(VaultPointCopy.destination_id == uuid.UUID(destination_id)))
        is None
    )
    actions = {
        a.action for a in db.scalars(select(AuditLog).where(AuditLog.target_type == "vault_destination"))
    }
    assert {"vault.destination.create", "vault.destination.update", "vault.destination.test",
            "vault.destination.delete"} <= actions  # fmt: skip


def test_encryption_needs_a_key_with_a_recovery_copy(client: TestClient, db: Session, vault_dir: Path,
                                                     music_dir: Path) -> None:  # fmt: skip
    admin = complete_setup(client)
    disk = _local(admin, music_dir)
    no_kit, _ = make_key(db, label="No kit", kit=False)
    db.commit()
    r = admin.post(f"{API}/vault/destinations", json={"name": "Sealed", "storage_location_id": disk["id"],
                                                       "encryption": "age", "key_id": str(no_kit.id)})  # fmt: skip
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "key_not_exported", r.text
    kit, _ = make_key(db, label="With kit")
    db.commit()
    r = admin.post(f"{API}/vault/destinations", json={"name": "Sealed", "storage_location_id": disk["id"],
                                                       "encryption": "age", "key_id": str(kit.id)})  # fmt: skip
    assert r.status_code == 201, r.text
    made = r.json()["destination"]
    assert made["encryption"] == "age" and made["key"] == {
        "id": str(kit.id),
        "label": "With kit",
        "status": "active",
    }
    assert "vk_" not in r.text
    assert (disk["path"] / "sonara-vault" / "keys" / f"{kit.key_id}.json").is_file()


# --- classification and 3-2-1 -----------------------------------------------------------------------------------------


def test_classification(client: TestClient, db: Session, vault_dir: Path, music_dir: Path) -> None:
    admin = complete_setup(client)
    builtin = builtin_destination(db)
    assert destinations.effective_role(db, builtin) == "local_rollback"
    disk = _local(admin, music_dir)
    r = admin.post(f"{API}/vault/destinations", json={"name": "Disk", "storage_location_id": disk["id"]})
    local = db.get(VaultDestination, uuid.UUID(r.json()["destination"]["id"]))
    assert local is not None
    role = destinations.classify(db, local)
    assert role["role"] == "local_rollback" and role["facts"]["same_disk"] is True

    self_hosted = _cloud(db, flavor="minio", endpoint="https://minio.example.net")
    assert destinations.effective_role(db, self_hosted) == "unknown"
    self_hosted.failure_domain = {"site": "offsite"}
    assert destinations.classify(db, self_hosted)["role"] == "independent"
    loopback = _cloud(db, flavor="minio", endpoint="http://127.0.0.1:9000", role_declared="independent")
    looped = destinations.classify(db, loopback)
    assert looped["role"] == "local_rollback" and looped["contradicted"]
    cloud = _cloud(db)
    assert destinations.effective_role(db, cloud) == "independent"
    db.rollback()


def test_three_two_one_assessment(client: TestClient, db: Session, vault_dir: Path) -> None:
    complete_setup(client)
    builtin = builtin_destination(db)
    alone = policies_assessment.assess_destinations(db, [builtin], target="3-2-1")
    checks = {c["key"]: c for c in alone["checks"]}
    assert checks["copies"]["value"] == 2 and checks["copies"]["status"] == "not_met"
    assert checks["failure_domains"]["status"] == "not_met" and checks["offsite"]["status"] == "not_met"
    assert alone["met"] == "not_met"

    # two buckets on one provider account are one failure domain
    first = _cloud(db)
    provider = db.get(StorageProvider, db.get(StorageLocation, first.storage_location_id).provider_id)  # type: ignore[union-attr]
    second = _cloud(db, provider=provider)
    same_account = policies_assessment.assess_destinations(db, [builtin, first, second], target="3-2-1")
    checks = {c["key"]: c for c in same_account["checks"]}
    assert checks["copies"]["value"] == 4 and checks["failure_domains"]["value"] == 2
    assert same_account["met"] == "met"
    other = _cloud(db)
    spread = policies_assessment.assess_destinations(db, [builtin, first, other], target="3-2-1")
    assert {c["key"]: c for c in spread["checks"]}["failure_domains"]["value"] == 3
    # two providers declared as one account count once too
    first.failure_domain = {"provider_account": "acme"}
    other.failure_domain = {"provider_account": "ACME"}
    declared = policies_assessment.assess_destinations(db, [builtin, first, other], target="3-2-1")
    assert {c["key"]: c for c in declared["checks"]}["failure_domains"]["value"] == 2

    # an unknown destination makes the domains unknown, not met
    unknown = _cloud(db, flavor="generic", endpoint="https://objects.example.org")
    unsure = policies_assessment.assess_destinations(db, [builtin, unknown], target="3-2-1")
    checks = {c["key"]: c for c in unsure["checks"]}
    assert checks["failure_domains"]["status"] == "unknown" and checks["offsite"]["status"] == "unknown"

    # 3-2-1-1-0: an immutable or offline copy and zero errors
    strict = policies_assessment.assess_destinations(db, [builtin, first, other], target="3-2-1-1-0")
    checks = {c["key"]: c for c in strict["checks"]}
    assert checks["immutable"]["status"] == "not_met" and strict["met"] == "not_met"
    other.failure_domain = {"offline": True}
    policy = VaultPolicy(name="Strict", categories=["database"], destination_ids=[builtin.id, first.id, other.id],
                         retention={"daily": 7}, protection_target="3-2-1-1-0", enabled=False)  # fmt: skip
    db.add(policy)
    db.flush()
    result = policies_assessment.assess(db, policy)
    checks = {c["key"]: c for c in result["checks"]}
    assert checks["immutable"]["status"] == "met" and checks["zero_errors"]["status"] == "unknown"
    point = VaultRecoveryPoint(kind="full", status="complete", policy_id=policy.id, categories=["database"])
    db.add(point)
    db.flush()
    now = utcnow()
    db.add(
        VaultVerification(
            point_id=point.id, level="checksum", status="passed", started_at=now, finished_at=now
        )
    )
    db.add(VaultRestoreTest(point_id=point.id, policy_id=policy.id, status="passed", finished_at=now))
    db.flush()
    passed = policies_assessment.assess(db, policy)
    assert {c["key"]: c for c in passed["checks"]}["zero_errors"]["status"] == "met" and passed[
        "met"
    ] == "met"
    db.add(
        VaultVerification(point_id=point.id, level="checksum", status="failed", started_at=now + timedelta(1))
    )
    db.flush()
    failed = policies_assessment.assess(db, policy)
    assert {c["key"]: c for c in failed["checks"]}["zero_errors"]["status"] == "not_met"
    db.rollback()


# --- capabilities (moto) ----------------------------------------------------------------------------------------------


def test_capabilities_without_lock_or_versioning(client: TestClient, db: Session, vault_dir: Path,
                                                 moto_s3: str) -> None:  # fmt: skip
    admin = complete_setup(client)
    made = s3_location(admin, moto_s3)
    user = _admin(db)
    with pytest.raises(Conflict) as exc:
        destinations.create_destination(db, actor=user, name="Locked?", storage_location_id=uuid.UUID(made["location"]["id"]),
                                        immutable_days=3)  # fmt: skip
    assert exc.value.details["reason"] == "object_lock_unavailable"
    db.rollback()
    destination, adopted = destinations.create_destination(db, actor=user, name="Plain",
                                                           storage_location_id=uuid.UUID(made["location"]["id"]))  # fmt: skip
    db.commit()
    assert adopted is None
    caps = destination.capabilities
    assert caps["versioning"] == "disabled" and caps["object_lock"]["status"] == "disabled"
    assert destinations_capabilities.immutability(destination)["level"] == "none"
    s3_client(moto_s3).put_bucket_versioning(
        Bucket=made["bucket"], VersioningConfiguration={"Status": "Enabled"}
    )
    destinations_capabilities.refresh(db, destination)
    label = destinations_capabilities.immutability(destination)
    assert destination.capabilities["versioning"] == "enabled" and label["level"] == "application_only"
    assert destinations_capabilities.counts_as_immutable(destination) is False
    db.rollback()


def test_object_lock_detected_and_retention_recorded(client: TestClient, db: Session, vault_dir: Path,
                                                     moto_s3: str) -> None:  # fmt: skip
    admin = complete_setup(client)
    bucket = f"sonara-lock-{uuid.uuid4().hex[:12]}"
    s3 = s3_client(moto_s3)
    s3.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
    s3.put_object_lock_configuration(Bucket=bucket, ObjectLockConfiguration={
        "ObjectLockEnabled": "Enabled", "Rule": {"DefaultRetention": {"Mode": "GOVERNANCE", "Days": 1}}})  # fmt: skip
    # Storage's own connection test copies objects, which moto refuses on a locked bucket: enable it directly
    made = s3_location(admin, moto_s3, bucket=bucket, enable=False)
    db.execute(update(StorageLocation).where(StorageLocation.id == uuid.UUID(made["location"]["id"]))
               .values(enabled=True))  # fmt: skip
    db.commit()
    user = _admin(db)
    destination, _ = destinations.create_destination(db, actor=user, name="Locked",
                                                     storage_location_id=uuid.UUID(made["location"]["id"]),
                                                     immutable_days=2)  # fmt: skip
    db.commit()
    caps = destination.capabilities
    assert caps["versioning"] == "enabled"
    assert caps["object_lock"] == {"status": "enabled", "mode": "GOVERNANCE", "default_days": 1}
    label = destinations_capabilities.immutability(destination)
    assert label["level"] == "provider_enforced_removable" and label["retain_days"] == 2
    assert destinations_capabilities.counts_as_immutable(destination) is True

    point = make_point(db, destination, database=False, files=[FileSpec("A/B/01.flac", b"locked audio")])
    db.expire_all()
    audio = db.scalar(select(VaultObject).where(VaultObject.destination_id == destination.id,
                                                VaultObject.kind == "audio"))  # fmt: skip
    assert audio is not None and audio.retain_until is not None and audio.version_id
    assert timedelta(days=1, hours=23) < audio.retain_until - utcnow() <= timedelta(days=2)
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    key = f"{location.prefix + '/' if location.prefix else ''}{destination.prefix}/{audio.name}"
    head = s3.head_object(Bucket=bucket, Key=key)
    assert head["ObjectLockMode"] == "GOVERNANCE"
    # the header and key files stay replaceable: only written-once objects are locked
    header = s3.head_object(Bucket=bucket, Key=f"{destination.prefix}/sonara-vault.json")
    assert "ObjectLockRetainUntilDate" not in header or header.get("ObjectLockMode") == "GOVERNANCE"

    check = destinations.check_connection(db, destination, actor=user)
    assert check["ok"], check
    assert check["capabilities"]["probe_lock"]["mode"] == "GOVERNANCE"
    assert point.status == "complete"
    db.rollback()


def test_r2_reports_not_available_through_the_s3_api(
    client: TestClient, db: Session, vault_dir: Path
) -> None:
    complete_setup(client)
    r2 = _cloud(db, flavor="r2", endpoint="https://account.r2.cloudflarestorage.com")
    r2.capabilities = destinations_capabilities._not_available("r2")
    label = destinations_capabilities.immutability(r2)
    assert label["level"] == "unknown" and "Cloudflare" in label["detail"]
    assert destinations_capabilities.counts_as_immutable(r2) is None
    garage = _cloud(db, flavor="garage", endpoint="https://garage.example.net")
    garage.capabilities = destinations_capabilities._not_available("garage")
    assert destinations_capabilities.immutability(garage)["level"] == "none"
    assert "not available through the s3 api" in destinations_capabilities.immutability(garage)["detail"]
    db.rollback()


# --- the backups transfer kind (Storage's background transfer manager) ---------------------------------------------------


def test_backups_transfer_kind_has_a_window_jobs_at_once_and_paces_local_folders(
    client: TestClient, db: Session, vault_dir: Path, music_dir: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.storage import background, objects
    from sonara.services.vault import jobs
    from sonara.services.vault.store import TransferBlocked, open_store

    admin = complete_setup(client)
    disk = _local(admin, music_dir)
    destination = location_destination(db, disk["id"])
    paced: list[tuple[str | None, int]] = []
    monkeypatch.setattr(background, "consume", lambda kind, nbytes, lim: paced.append((kind, nbytes)) or 0.0)

    def hour(delta: int) -> str:
        return (utcnow() + timedelta(hours=delta)).strftime("%H:00")

    def limits(**backups: Any) -> None:
        current = admin.get(f"{API}/settings/storage_background").json()
        r = admin.put(f"{API}/settings/storage_background", json={**current, "enabled": True,
                                                                    "kinds": {"backups": backups}})  # fmt: skip
        assert r.status_code == 200, r.text
        background.invalidate()

    limits(mbps=100, max_jobs=1, window_start=hour(-1), window_end=hour(1), pause_during_remote_streams=True)
    kinds = {k["kind"]: k for k in admin.get(f"{API}/storage/background").json()["kinds"]}
    assert kinds["backups"]["options"] == ["max_jobs", "mbps", "pause_streams", "window"]

    # Vault's transfers are paced on a local folder too; other work's local bytes aren't
    store = open_store(db, destination)
    store.put_bytes("test/one", b"x" * 1000, if_none_match=True)
    assert sum(n for kind, n in paced if kind == "backups") >= 1000
    paced.clear()
    location = db.get(StorageLocation, uuid.UUID(disk["id"]))
    assert location is not None
    plain = tmp_path / "plain"
    plain.write_bytes(b"y" * 500)
    with background.transfer("backups"):
        objects.put_file(db, location, "elsewhere/plain", plain)
    assert paced == []

    # outside the window the store refuses to start the transfer (the job waits)
    limits(mbps=100, max_jobs=1, window_start=hour(2), window_end=hour(3))
    with pytest.raises(TransferBlocked, match="between"):
        open_store(db, destination).put_bytes("test/two", b"z", if_none_match=True)

    # jobs at once: another running backup with a live worker holds the only slot
    first, _ = jobs.create_or_get(db, "backup", job_key="backup:first", enqueue=False)
    second, _ = jobs.create_or_get(db, "backup", job_key="backup:second", enqueue=False)
    db.commit()
    assert background.vault_job_slot(db, second.id) is None
    first.status, first.heartbeat_at = "running", utcnow()
    db.commit()
    reason = background.vault_job_slot(db, second.id)
    assert reason is not None and reason.startswith(background.WAIT_PREFIX) and "at most 1" in reason
    first.heartbeat_at = utcnow() - timedelta(hours=2)  # a worker that stopped doesn't keep the slot
    db.commit()
    assert background.vault_job_slot(db, second.id) is None
    db.rollback()
