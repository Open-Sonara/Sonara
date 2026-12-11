"""Sonara Vault verification (Phase 40, decisions §11, spec 55.17): every level passing and failing (a missing object,
a wrong size, a flipped byte, the wrong key, an altered age file, a broken chain), what a failure does to points,
alerts and events, sampling least-recently-verified objects first, overdue points, and the route's permissions."""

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
from sonara.models import (
    VaultAlert,
    VaultDestination,
    VaultKey,
    VaultObject,
    VaultPointCopy,
    VaultRecoveryPoint,
    VaultVerification,
)
from sonara.services.vault import paths, verification
from tests.helpers import complete_setup, login
from tests.storage_helpers import create_local_location
from tests.vault_helpers import (
    FileSpec,
    builtin_destination,
    location_destination,
    make_point,
    run_jobs_inline,
)

pytestmark = pytest.mark.integration
API = "/api/v1"
LEVELS = ("manifest", "existence", "size", "checksum", "decrypt", "database", "chain", "sample_restore")


def _files(n: int = 3) -> list[FileSpec]:
    return [
        FileSpec(f"Artist/Album/{i:02d} Song.flac", (f"song {i} ".encode()) * (400 + i)) for i in range(n)
    ]


def _verify(db: Session, dispatched: list[Any], point_id: uuid.UUID, level: str) -> VaultVerification:
    verification.start(db, point_id=point_id, level=level, origin="manual", actor_id=None)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"], level
    db.expire_all()
    row = db.scalar(select(VaultVerification).where(VaultVerification.point_id == point_id,
                                                    VaultVerification.level == level)
                    .order_by(VaultVerification.started_at.desc()).limit(1))  # fmt: skip
    assert row is not None
    return row


def _object_path(db: Session, name: str, root: Path | None = None) -> Path:
    base = root or paths.repo_dir()
    return base.joinpath(*name.split("/"))


def _entry_objects(db: Session, destination: VaultDestination, kind: str = "audio") -> list[VaultObject]:
    return list(db.scalars(select(VaultObject).where(VaultObject.destination_id == destination.id,
                                                     VaultObject.kind == kind).order_by(VaultObject.name)))  # fmt: skip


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


def test_every_level_passes_and_the_point_records_the_strongest(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any], captured: list[Any]
) -> None:
    complete_setup(client)
    destination = builtin_destination(db)
    point = make_point(db, destination, files=_files())
    for level in LEVELS:
        row = _verify(db, dispatched, point.id, level)
        assert row.status == "passed" and row.failed == 0, (level, row.details)
        assert row.checked >= (1 if level == "manifest" else 3), level
    db.expire_all()
    stored = db.get(VaultRecoveryPoint, point.id)
    assert stored is not None
    assert stored.verification == "sample_restore_passed" and stored.verified_at is not None
    assert stored.restore_tested_at is not None and stored.status == "complete"
    copy = db.scalar(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id))
    assert copy is not None and copy.state == "verified" and copy.verified_at is not None
    assert all(o.verify_ok for o in _entry_objects(db, destination))
    assert [n for n, _ in captured].count("vault.verification_completed") == len(LEVELS)
    assert not list(paths.area("drills").iterdir())  # the sample restore cleaned up after itself
    assert verification.chain_valid(db, point.id)


@pytest.mark.parametrize(("damage", "level", "problem"), [
    ("delete", "existence", "missing"),
    ("truncate", "size", "wrong size"),
    ("flip", "checksum", "checksum doesn't match"),
])  # fmt: skip
def test_damaged_objects_fail_their_level_and_mark_the_point(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any], captured: list[Any],
    damage: str, level: str, problem: str,
) -> None:  # fmt: skip
    complete_setup(client)
    destination = builtin_destination(db)
    point = make_point(db, destination, database=False, files=_files())
    other = make_point(db, destination, database=False, files=_files())  # the same content: the same objects
    victim = _entry_objects(db, destination)[1]
    target = _object_path(db, victim.name)
    data = target.read_bytes()
    if damage == "delete":
        target.unlink()
    elif damage == "truncate":
        target.write_bytes(data[:-10])
    else:
        target.write_bytes(data[:100] + bytes([data[100] ^ 0x01]) + data[101:])
    # a weaker level still passes (deleting is already caught by existence)
    if level != "existence":
        weaker = LEVELS[LEVELS.index(level) - 1]
        assert _verify(db, dispatched, point.id, weaker).status == "passed"
    row = _verify(db, dispatched, point.id, level)
    assert row.status == "failed" and row.failed == 1, row.details
    assert row.details["failures"] == [{"part": "audio", "problem": problem}]
    assert "objects/" not in str(row.details)
    db.expire_all()
    for pid in (point.id, other.id):
        stored = db.get(VaultRecoveryPoint, pid)
        assert stored is not None and stored.status == "partial", pid  # every point referencing it
        assert stored.error and "missing or damaged" in stored.error
    assert db.get(VaultRecoveryPoint, point.id).verification == "failed"  # type: ignore[union-attr]
    obj = db.get(VaultObject, victim.id)
    assert (
        obj is not None
        and obj.state == ("missing" if damage == "delete" else "damaged")
        and not obj.verify_ok
    )
    alerts = list(db.scalars(select(VaultAlert).where(VaultAlert.kind == "verification_failed",
                                                      VaultAlert.resolved_at.is_(None))))  # fmt: skip
    assert len(alerts) == 1 and alerts[0].subject_id == str(point.id) and alerts[0].severity == "critical"
    failed = [p for n, p in captured if n == "vault.verification_failed"]
    assert len(failed) == 1 and str(failed[0]["point_id"]) == str(point.id) and failed[0]["level"] == level
    assert not verification.chain_valid(db, point.id)


def _encrypted(
    client: TestClient, db: Session, music_dir: Path
) -> tuple[VaultDestination, VaultRecoveryPoint]:
    admin = complete_setup(client)
    folder = music_dir / "vault-local"
    folder.mkdir()
    location = create_local_location(admin, str(folder))
    destination = location_destination(db, location["id"], encrypted=True)
    return destination, make_point(db, destination, files=_files(2))


def test_encrypted_points_fail_with_the_wrong_key_or_altered_age_data(
    client: TestClient, db: Session, vault_dir: Path, music_dir: Path, dispatched: list[Any]
) -> None:
    from sonara.core.crypto import encrypt_secret
    from sonara.services.vault import crypto

    destination, point = _encrypted(client, db, music_dir)
    assert _verify(db, dispatched, point.id, "decrypt").status == "passed"
    assert _verify(db, dispatched, point.id, "database").status == "passed"

    # an altered age file: one byte in the middle of an encrypted object
    victim = _entry_objects(db, destination)[0]
    target = music_dir / "vault-local" / destination.prefix / Path(*victim.name.split("/"))
    data = target.read_bytes()
    target.write_bytes(data[:200] + bytes([data[200] ^ 0x40]) + data[201:])
    row = _verify(db, dispatched, point.id, "decrypt")
    assert row.status == "failed" and row.details["failures"][0]["problem"].startswith("doesn't decrypt"), (
        row.details
    )
    assert _verify(db, dispatched, point.id, "size").status == "passed"  # the size is still right

    # the wrong key: every identity Sonara holds is replaced by another one
    db.expire_all()
    stranger = crypto.generate_identity()
    for key in db.scalars(select(VaultKey)):
        key.identity_encrypted = encrypt_secret(stranger.identity)
    db.commit()
    row = _verify(db, dispatched, point.id, "manifest")
    assert row.status == "failed", row.details
    assert row.details["failures"] == [{"part": "manifest",
                                        "problem": "doesn't decrypt (wrong key, or damaged or altered data)"}]  # fmt: skip
    assert "AGE-SECRET-KEY" not in str(row.details)


def test_a_broken_chain_fails_the_chain_level(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any]
) -> None:
    complete_setup(client)
    destination = builtin_destination(db)
    full = make_point(db, destination, database=False, files=_files(1))
    incremental = make_point(db, destination, database=False, files=_files(2), kind="incremental")
    incremental.parent_id = full.id
    db.commit()
    assert _verify(db, dispatched, incremental.id, "chain").status == "passed"
    assert verification.chain_valid(db, incremental.id)
    # the parent's manifest disappears from the repository
    manifest = paths.repo_dir() / "points" / f"{full.id}.json"
    manifest.unlink()
    row = _verify(db, dispatched, incremental.id, "chain")
    assert row.status == "failed"
    assert {"part": "chain", "problem": "a point this one depends on can't be read on this destination"} in \
        row.details["failures"]  # fmt: skip
    # and when the parent is recorded as failed
    full.status = "failed"
    db.commit()
    assert not verification.chain_valid(db, incremental.id)


def test_sampling_takes_the_least_recently_verified_objects(
    client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any]
) -> None:
    complete_setup(client)
    destination = builtin_destination(db)
    make_point(db, destination, database=False, files=_files(10))
    objects = _entry_objects(db, destination)
    now = utcnow()
    for index, obj in enumerate(objects):  # the first ones were verified longest ago
        obj.verified_at, obj.verify_ok = now - timedelta(days=100 - index), True
    db.commit()
    oldest = {o.id for o in objects[:3]}
    verification.start_sample(db, destination.id, percent=30)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    refreshed = {o.id for o in _entry_objects(db, destination) if o.verified_at and o.verified_at > now - timedelta(
        minutes=5)}  # fmt: skip
    assert oldest <= refreshed and len(refreshed) <= 4, (len(refreshed), len(objects))


def test_overdue_is_computed_from_the_policy_interval(
    db: Session, client: TestClient, vault_dir: Path
) -> None:
    from sonara.models import VaultPolicy

    complete_setup(client)
    destination = builtin_destination(db)
    policy = VaultPolicy(name="Nightly", categories=["database"], destination_ids=[destination.id],
                         verification={"every_days": 7})  # fmt: skip
    db.add(policy)
    db.flush()
    point = make_point(db, destination, database=False, files=_files(1), policy_id=policy.id)
    assert verification.overdue(db, point)  # never verified
    point.verified_at = utcnow() - timedelta(days=2)
    assert not verification.overdue(db, point)
    assert verification.overdue(db, point, now=utcnow() + timedelta(days=6))
    policy.verification = {}
    assert not verification.overdue(db, point, now=utcnow() + timedelta(days=60))


def test_the_verify_route_needs_vault_manage(client: TestClient, app: Any, db: Session, vault_dir: Path,
                                             dispatched: list[Any]) -> None:  # fmt: skip
    admin = complete_setup(client)
    destination = builtin_destination(db)
    point = make_point(db, destination, database=False, files=_files(1))
    r = admin.post(f"{API}/vault/recovery-points/{point.id}/verify", json={"level": "size"})
    assert r.status_code == 202, r.text
    assert r.json()["job"]["kind"] == "verify" and r.json()["job"]["point_id"] == str(point.id)
    again = admin.post(f"{API}/vault/recovery-points/{point.id}/verify", json={"level": "size"})
    assert again.json()["job"]["id"] == r.json()["job"]["id"]  # the same verification isn't queued twice
    assert admin.post(f"{API}/vault/recovery-points/{point.id}/verify",
                      json={"level": "full_restore"}).status_code == 400  # fmt: skip
    assert (
        admin.post(f"{API}/vault/recovery-points/{uuid.uuid4()}/verify", json={"level": "size"}).status_code
        == 404
    )
    run_jobs_inline(dispatched)
    page = admin.get(f"{API}/vault/verifications", params={"point_id": str(point.id)})
    assert page.status_code == 200 and page.json()["items"][0]["status"] == "passed", page.text

    r = admin.post(f"{API}/users", json={"username": "librarian", "password": "librarian-password-1",
                                         "display_name": "L", "roles": ["library_manager"]})  # fmt: skip
    assert r.status_code == 201
    with TestClient(app, base_url="http://testserver") as raw:
        librarian = login(raw, "librarian", "librarian-password-1")
        assert librarian.post(f"{API}/vault/recovery-points/{point.id}/verify",
                              json={"level": "size"}).status_code == 403  # fmt: skip
        assert librarian.get(f"{API}/vault/verifications").status_code == 403
    token = admin.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["library:read"]}).json()["token"]
    with TestClient(app, base_url="http://testserver") as raw:
        r = raw.post(f"{API}/vault/recovery-points/{point.id}/verify", json={"level": "size"},
                     headers={"Authorization": f"Bearer {token}"})  # fmt: skip
        assert r.status_code == 403, r.text
