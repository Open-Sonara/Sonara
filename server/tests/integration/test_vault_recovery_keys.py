"""Sonara Vault key management routes (Phase 40, decisions §4): the recovery kit shown per request and audited, the
recovery passphrase file and offline keys readable with the right secret (and the ``age`` tool when installed),
rotation that keeps old points readable, and permissions."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import AuditLog, VaultAlert, VaultDestination, VaultKey, VaultVerification
from sonara.services.vault import crypto, recovery_reader, verification
from sonara.services.vault.store import LocalStore
from tests.helpers import ADMIN, complete_setup, login
from tests.storage_helpers import create_local_location
from tests.vault_helpers import FileSpec, location_destination, make_point, run_jobs_inline

pytestmark = pytest.mark.integration
API = "/api/v1"
PASSPHRASE = "seven tired otters juggle 42 lanterns"


def _age() -> str | None:
    folder = os.environ.get("SONARA_TEST_AGE_DIR")
    return shutil.which("age", path=folder) if folder else shutil.which("age")


def _kit(admin: Any, key_id: str) -> Any:
    return admin.post(
        f"{API}/vault/keys/{key_id}/kit", json={"confirm": True, "current_password": ADMIN["password"]}
    )


def _destination(
    admin: Any, db: Session, music_dir: Path, key: VaultKey | None = None
) -> tuple[VaultDestination, Path]:
    folder = music_dir / "vault-keys"
    folder.mkdir(exist_ok=True)
    location = create_local_location(admin, str(folder))
    destination = location_destination(db, location["id"], encrypted=True, key=key)
    return destination, folder / destination.prefix


def _audits(db: Session, action: str) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == action)) or 0)


def test_keys_are_listed_without_secrets_and_the_kit_is_shown_per_request(
    client: TestClient, app: Any, db: Session, vault_dir: Path
) -> None:
    admin = complete_setup(client)
    r = admin.post(f"{API}/vault/keys", json={"label": "Main key"})
    assert r.status_code == 201, r.text
    key_id = r.json()["key_id"]
    assert r.json()["recovery_paths"] == [] and not r.json()["independent_recovery"]
    listing = admin.get(f"{API}/vault/keys")
    assert listing.status_code == 200 and "AGE-SECRET-KEY" not in listing.text
    assert "age-keygen -pq=false" in listing.json()["offline_key_hint"]
    open_alert = db.scalar(select(VaultAlert).where(VaultAlert.kind == "key_not_exported", VaultAlert.subject_id == key_id,
                                                    VaultAlert.resolved_at.is_(None)))  # fmt: skip
    assert open_alert is not None

    assert admin.post(f"{API}/vault/keys/{key_id}/kit", json={"confirm": False}).status_code == 422
    wrong = admin.post(f"{API}/vault/keys/{key_id}/kit", json={"confirm": True, "current_password": "nope"})
    assert wrong.status_code == 422 and "AGE-SECRET-KEY" not in wrong.text
    assert _audits(db, "vault.key.kit_refused") == 1
    assert admin.post(f"{API}/vault/keys/vk_0000000000/kit", json={"confirm": True}).status_code == 404

    first = _kit(admin, key_id)
    assert first.status_code == 200, first.text
    assert "no-store" in first.headers["cache-control"] and first.headers["pragma"] == "no-cache"
    kit = crypto.parse_recovery_kit(first.json()["kit"])
    key = db.scalar(select(VaultKey).where(VaultKey.key_id == key_id))
    assert key is not None and crypto.recipient_of(kit.identity) == key.recipient
    assert first.json()["filename"] == f"sonara-vault-recovery-kit-{key_id}.txt"
    assert _audits(db, "vault.key.kit_exported") == 1
    assert _kit(admin, key_id).status_code == 200
    assert _audits(db, "vault.key.kit_exported") == 2  # every download is audited
    db.expire_all()
    assert db.scalar(select(VaultAlert).where(VaultAlert.kind == "key_not_exported", VaultAlert.subject_id == key_id,
                                              VaultAlert.resolved_at.is_(None))) is None  # fmt: skip
    after = next(k for k in admin.get(f"{API}/vault/keys").json()["items"] if k["key_id"] == key_id)
    assert after["recovery_paths"] == ["kit"] and after["kit_exported_at"] is not None
    # nothing a kit holds was stored or logged
    db.expire_all()
    for entry in db.scalars(select(AuditLog)):
        assert "AGE-SECRET-KEY" not in json.dumps(entry.details)

    admin.post(f"{API}/users", json={"username": "librarian", "password": "librarian-password-1",
                                     "display_name": "L", "roles": ["library_manager"]})  # fmt: skip
    with TestClient(app, base_url="http://testserver") as raw:
        librarian = login(raw, "librarian", "librarian-password-1")
        assert librarian.get(f"{API}/vault/keys").status_code == 403
        assert librarian.post(f"{API}/vault/keys/{key_id}/kit",
                              json={"confirm": True, "current_password": "librarian-password-1"}).status_code == 403  # fmt: skip


def test_the_recovery_passphrase_file_opens_with_the_passphrase(
    client: TestClient, db: Session, vault_dir: Path, music_dir: Path, tmp_path: Path
) -> None:
    admin = complete_setup(client)
    destination, repo = _destination(admin, db, music_dir)
    key = db.get(VaultKey, destination.key_id)
    assert key is not None
    url = f"{API}/vault/keys/{key.key_id}/passphrase"
    weak = admin.put(url, json={"passphrase": "short"})
    assert weak.status_code == 422 and "at least 12" in weak.text
    assert admin.put(url, json={"passphrase": "aaaaaaaaaaaaaaaaaa"}).status_code == 422
    assert admin.put(url, json={"passphrase": "123456789012345"}).status_code == 422
    assert (
        admin.put(url, json={"passphrase": "admin's long passphrase"}).status_code == 422
    )  # holds the username
    r = admin.put(url, json={"passphrase": PASSPHRASE})
    assert r.status_code == 200, r.text
    assert "passphrase" in r.json()["recovery_paths"]
    blob = (repo / "keys" / f"{key.key_id}.pass.age").read_bytes()
    key_file = crypto.parse_key_file(crypto.unwrap_key_file_passphrase(blob, PASSPHRASE))
    assert key_file.key_id == key.key_id and crypto.recipient_of(key_file.identity) == key.recipient
    with pytest.raises(crypto.DecryptFailed):
        crypto.unwrap_key_file_passphrase(blob, "a different passphrase")
    # the command line's reader opens the same file
    store = LocalStore(repo, read_only=True)
    material = recovery_reader.KeyMaterial()
    assert (
        recovery_reader.keys_from_passphrase(
            store, recovery_reader.require_header(store), PASSPHRASE, material
        )
        == 1
    )
    db.expire_all()
    for entry in db.scalars(select(AuditLog)):
        assert PASSPHRASE not in json.dumps(entry.details)

    age = _age()
    if age is None:
        pytest.skip("the age command line isn't installed")
    plugin = shutil.which("age-plugin-batchpass", path=str(Path(age).parent))
    if plugin is None:
        pytest.skip("age-plugin-batchpass isn't installed")
    (tmp_path / "key.pass.age").write_bytes(blob)
    env = {
        **os.environ,
        "AGE_PASSPHRASE": PASSPHRASE,
        "PATH": f"{Path(age).parent}{os.pathsep}{os.environ['PATH']}",
    }
    out = subprocess.run([age, "-d", "-j", "batchpass", str(tmp_path / "key.pass.age")],  # noqa: S603
                         check=True, capture_output=True, env=env).stdout  # fmt: skip
    assert json.loads(out)["key_id"] == key.key_id


def test_offline_keys_open_their_key_file(
    client: TestClient, db: Session, vault_dir: Path, music_dir: Path, tmp_path: Path
) -> None:
    admin = complete_setup(client)
    destination, repo = _destination(admin, db, music_dir)
    key = db.get(VaultKey, destination.key_id)
    assert key is not None
    url = f"{API}/vault/keys/{key.key_id}/recipients"
    pq = admin.post(url, json={"recipient": "age1pq1" + "q" * 60})
    assert pq.status_code == 422 and "age-keygen -pq=false" in pq.text
    bad = admin.post(url, json={"recipient": "age1notakey"})
    assert bad.status_code == 422 and "age-keygen -pq=false" in bad.text
    offline = crypto.generate_identity()
    r = admin.post(url, json={"recipient": offline.recipient, "label": "Safe at home"})
    assert r.status_code == 201, r.text
    assert (
        r.json()["offline_recipients"][0]["label"] == "Safe at home"
        and "offline" in r.json()["recovery_paths"]
    )
    blob = (repo / "keys" / f"{key.key_id}.offline.age").read_bytes()
    key_file = crypto.parse_key_file(crypto.unwrap_key_file_identity(blob, [offline.identity]))
    assert crypto.recipient_of(key_file.identity) == key.recipient
    assert key_file.naming_key is not None  # this file carries the repository's naming key
    with pytest.raises(crypto.DecryptFailed):
        crypto.unwrap_key_file_identity(blob, [crypto.generate_identity().identity])
    age = _age()
    if age is not None:
        identity_file = tmp_path / "offline.txt"
        identity_file.write_text(f"{offline.identity}\n")
        out = subprocess.run([age, "-d", "-i", str(identity_file), str(repo / "keys" / f"{key.key_id}.offline.age")],  # noqa: S603
                             check=True, capture_output=True).stdout  # fmt: skip
        assert json.loads(out)["key_id"] == key.key_id
    removed = admin.delete(url, params={"recipient": offline.recipient})
    assert removed.status_code == 200 and removed.json()["offline_recipients"] == []
    assert admin.delete(url, params={"recipient": offline.recipient}).status_code == 400


def test_rotation_waits_for_a_recovery_path_and_keeps_old_points_readable(
    client: TestClient, db: Session, vault_dir: Path, music_dir: Path, dispatched: list[Any]
) -> None:
    admin = complete_setup(client)
    destination, repo = _destination(admin, db, music_dir)
    old = db.get(VaultKey, destination.key_id)
    assert old is not None
    old_id = old.key_id
    before = make_point(db, destination, files=[FileSpec("A/one.flac", b"one" * 500)])
    known = {k["key_id"] for k in admin.get(f"{API}/vault/keys").json()["items"]}
    r = admin.post(f"{API}/vault/keys/{old_id}/rotate")
    assert r.status_code == 202, r.text
    job_id = r.json()["job"]["id"]
    assert admin.post(f"{API}/vault/keys/{old_id}/rotate").json()["job"]["id"] == job_id
    assert run_jobs_inline(dispatched) == [
        "waiting"
    ]  # the destination is off this server: the new key needs a path
    db.expire_all()
    keys_now = admin.get(f"{API}/vault/keys").json()["items"]
    new_id = next(k["key_id"] for k in keys_now if k["key_id"] not in known)
    assert next(k for k in keys_now if k["key_id"] == old_id)["rotation_job_id"] == job_id
    assert db.get(VaultDestination, destination.id).key_id == old.id  # type: ignore[union-attr]

    assert _kit(admin, new_id).status_code == 200  # wakes the rotation
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    new = db.scalar(select(VaultKey).where(VaultKey.key_id == new_id))
    old = db.scalar(select(VaultKey).where(VaultKey.key_id == old_id))
    assert new is not None and old is not None
    assert new.status == "active" and old.status == "retired" and old.retired_at is not None
    stored_destination = db.get(VaultDestination, destination.id)
    assert stored_destination is not None and stored_destination.key_id == new.id
    assert (repo / "keys" / f"{new_id}.json").is_file()
    header = json.loads((repo / "sonara-vault.json").read_text())
    assert {old_id, new_id} <= set(header["keys"])

    after = make_point(db, stored_destination, files=[FileSpec("A/two.flac", b"two" * 500)])
    store = LocalStore(repo, read_only=True)
    for point, key_id in ((before, old_id), (after, new_id)):
        manifest = verification.start(db, point_id=point.id, level="decrypt", origin="manual", actor_id=None)
        db.commit()
        assert run_jobs_inline(dispatched) == ["completed"]
        db.expire_all()
        row = db.scalar(select(VaultVerification).where(VaultVerification.job_id == manifest.id))
        assert row is not None and row.status == "passed", (key_id, row.details)
    # the old key's recovery kit alone still opens the old point, the new one the new point
    kits = {
        key_id: crypto.parse_recovery_kit(_kit(admin, key_id).json()["kit"]) for key_id in (old_id, new_id)
    }
    header_obj = recovery_reader.require_header(store)
    for point, key_id in ((before, old_id), (after, new_id)):
        material = recovery_reader.KeyMaterial()
        material.add(kits[key_id].identity, dict(kits[key_id].naming_keys), "kit")
        info = recovery_reader.read_point(
            store, point.id, recovery_reader.encryption_from(header_obj, material)
        )
        assert info.key_id == key_id
    assert admin.post(f"{API}/vault/keys/{old_id}/rotate").status_code == 409  # retired keys don't rotate
