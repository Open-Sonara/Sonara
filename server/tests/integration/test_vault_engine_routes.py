"""Sonara Vault (Phase 40) backup and recovery point routes: starting backups (a policy's run or a one-off point),
the backup jobs, the preview, recovery point lists with filters and pages, details, the sanitised manifest, pinning
and notes; ``vault.restore`` holders see points without their destinations, ``vault.use`` alone sees none, API keys
never reach them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AuditLog, LibraryScan, VaultObject, VaultPolicy
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_helpers import builtin_destination, run_jobs_inline

pytestmark = pytest.mark.integration
API = "/api/v1"


def _person(admin: ApiClient, app: Any, name: str, role: str) -> ApiClient:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "roles": [role]})
    assert r.status_code == 201, r.text
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


@pytest.fixture
def setup(app: Any, client: TestClient, db: Session, music_dir: Path, vault_dir: Path) -> dict[str, Any]:
    for i in range(2):
        make_mp3(music_dir / f"{i}.mp3", title=f"Song {i}", seconds=1)
    admin = complete_setup(client)
    assert admin.post(f"{API}/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    destination = builtin_destination(db)
    return {"admin": admin, "curator": _person(admin, app, "curator", "library_manager"),
            "listener": _person(admin, app, "listener", "user"), "destination": destination}  # fmt: skip


def test_backups_points_and_their_permissions(
    app: Any, setup: dict[str, Any], db: Session, dispatched: list[Any], vault_dir: Path, music_dir: Path
) -> None:
    admin, curator, listener = setup["admin"], setup["curator"], setup["listener"]
    destination = setup["destination"]

    preview = admin.post(
        f"{API}/vault/backups/preview", json={"kind": "full", "categories": ["database", "audio"]}
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["categories"] == ["database", "configuration", "audio"] and body["estimate"] is True
    assert body["media"]["audio"]["assets"] == 2 and body["database"]["bytes"] > 0
    [dest] = body["destinations"]
    assert dest["id"] == str(destination.id) and dest["new_assets"] == 2 and dest["unchanged_assets"] == 0
    assert {"code": "one_place"} in body["warnings"]

    r = admin.post(f"{API}/vault/backups", json={"kind": "full", "categories": ["database", "audio"],
                                                 "note": "Before the move"})  # fmt: skip
    assert r.status_code == 202, r.text
    job_id = r.json()["job"]["id"]
    assert r.json()["job"]["kind"] == "backup" and r.json()["job"]["status"] == "queued"
    assert run_jobs_inline(dispatched) == ["completed"]
    detail = admin.get(f"{API}/vault/backups/{job_id}").json()
    assert detail["job"]["status"] == "completed" and detail["point"]["status"] == "complete"
    assert detail["point"]["note"] == "Before the move" and detail["point"]["copies"][0]["state"] == "stored"
    assert [j["id"] for j in admin.get(f"{API}/vault/backups").json()["items"]] == [job_id]

    again = admin.post(
        f"{API}/vault/backups/preview", json={"kind": "full", "categories": ["database", "audio"]}
    )
    assert again.json()["destinations"][0]["unchanged_assets"] == 2
    assert again.json()["destinations"][0]["new_bytes"] == 0

    policy = VaultPolicy(name="Weekly", backup_type="metadata", categories=["database", "configuration"],
                         destination_ids=[], schedule={}, full_every={}, retention={}, verification={},
                         restore_test={}, limits={}, failure={}, notify={}, state={})  # fmt: skip
    db.add(policy)
    db.commit()
    r = admin.post(f"{API}/vault/backups", json={"policy_id": str(policy.id)})
    assert r.status_code == 202 and r.json()["job"]["policy_id"] == str(policy.id)
    assert admin.post(f"{API}/vault/backups", json={"policy_id": str(policy.id)}).json()["job"]["id"] == r.json()[
        "job"]["id"]  # its active run is answered  # fmt: skip
    assert run_jobs_inline(dispatched) == ["completed"]
    assert admin.post(f"{API}/vault/backups", json={"categories": ["nope"]}).status_code == 400
    assert admin.post(f"{API}/vault/backups", json={"policy_id": job_id}).status_code == 404

    points = admin.get(f"{API}/vault/recovery-points").json()["items"]
    assert [p["kind"] for p in points] == ["metadata", "full"]
    full = points[1]
    assert full["copies"][0]["destination_id"] == str(destination.id)
    assert full["coverage"]["destinations"] and full["counts"]["assets"] == 2
    assert [p["id"] for p in admin.get(f"{API}/vault/recovery-points", params={"kind": "full"}).json()["items"]] == [
        full["id"]]  # fmt: skip
    filtered = admin.get(f"{API}/vault/recovery-points", params={"policy_id": str(policy.id)}).json()["items"]
    assert [p["policy_name"] for p in filtered] == ["Weekly"]
    assert len(admin.get(f"{API}/vault/recovery-points",
                         params={"destination_id": str(destination.id)}).json()["items"]) == 2  # fmt: skip
    assert (
        admin.get(f"{API}/vault/recovery-points", params={"until": "2000-01-01T00:00:00Z"}).json()["items"]
        == []
    )
    page = admin.get(f"{API}/vault/recovery-points", params={"limit": 1}).json()
    rest = admin.get(
        f"{API}/vault/recovery-points", params={"limit": 1, "cursor": page["next_cursor"]}
    ).json()
    assert [p["id"] for p in page["items"] + rest["items"]] == [p["id"] for p in points]
    assert admin.get(f"{API}/vault/recovery-points", params={"status": "bogus"}).status_code == 400

    manifest = admin.get(f"{API}/vault/recovery-points/{full['id']}/manifest")
    assert manifest.status_code == 200, manifest.text
    data = manifest.json()
    assert (
        data["id"] == full["id"] and data["database"]["format_version"] == 2 and data["files"]["entries"] == 2
    )
    assert data["destination"]["id"] == str(destination.id) and data["encrypted"] is False
    text = json.dumps(data)
    for name in db.scalars(select(VaultObject.name)):  # no object names, no paths, no key ids
        assert name not in text
    assert '"object"' not in text and "stored_sha256" not in text and "key_id" not in text
    assert str(vault_dir) not in text and str(music_dir) not in text

    # pin, unpin, note
    assert admin.post(f"{API}/vault/recovery-points/{full['id']}/pin").json()["pinned"] is True
    assert admin.post(f"{API}/vault/recovery-points/{full['id']}/unpin").json()["pinned"] is False
    noted = admin.patch(f"{API}/vault/recovery-points/{full['id']}", json={"note": "  Keep for the move  "})
    assert noted.status_code == 200 and noted.json()["note"] == "Keep for the move"
    actions = set(
        db.scalars(select(AuditLog.action).where(AuditLog.target_type.in_(("vault_point", "vault_job"))))
    )
    assert {"vault.point.pin", "vault.point.unpin", "vault.point.note", "vault.backup.create"} <= actions

    # vault.restore: points without their destinations, nothing to change
    seen = curator.get(f"{API}/vault/recovery-points")
    assert seen.status_code == 200 and len(seen.json()["items"]) == 2
    one = curator.get(f"{API}/vault/recovery-points/{full['id']}").json()
    assert one["copies"] is None and "destinations" not in one["coverage"] and one["status"] == "complete"
    assert "destination" not in curator.get(f"{API}/vault/recovery-points/{full['id']}/manifest").json()
    assert curator.get(f"{API}/vault/recovery-points",
                       params={"destination_id": str(destination.id)}).status_code == 400  # fmt: skip
    for method, url in (("post", "/vault/backups"), ("get", "/vault/backups"), ("post", "/vault/backups/preview"),
                        ("get", f"/vault/backups/{job_id}"), ("post", f"/vault/recovery-points/{full['id']}/pin"),
                        ("patch", f"/vault/recovery-points/{full['id']}")):  # fmt: skip
        kwargs = {"json": {}} if method in ("post", "patch") else {}
        assert getattr(curator, method)(f"{API}{url}", **kwargs).status_code == 403, url
    # vault.use alone: no recovery points at all
    for url in ("/vault/recovery-points", f"/vault/recovery-points/{full['id']}",
                f"/vault/recovery-points/{full['id']}/manifest", "/vault/backups"):  # fmt: skip
        assert listener.get(f"{API}{url}").status_code == 403, url
    assert listener.post(f"{API}/vault/backups", json={}).status_code == 403

    # Sonara API keys never reach Vault
    token = admin.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["library:read"]}).json()["token"]
    with TestClient(app, base_url="http://testserver") as raw:
        assert (
            raw.get(f"{API}/vault/recovery-points", headers={"Authorization": f"Bearer {token}"}).status_code
            == 403
        )
        assert raw.post(f"{API}/vault/backups", json={},
                        headers={"Authorization": f"Bearer {token}"}).status_code == 403  # fmt: skip
