"""Sonara Vault (Phase 40) and the backups of earlier versions: Essential Protection from the old backup settings,
``backup_records`` converted to ``legacy`` points once, the old schedule removed, the ``/admin/backups`` aliases,
``sonara backup``, and the backup written before migrations run (from a database at revision 0082, before Vault's
tables exist)."""

from __future__ import annotations

import argparse
import gzip
import io
import shutil
import tarfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine
from sonara.models import BackupRecord, ScheduledTask, VaultPolicy, VaultRecoveryPoint
from sonara.services import backup
from sonara.services.vault import bootstrap, engine, engine_legacy, engine_upgrade, paths, repository
from sonara.services.vault.store import LocalStore
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_helpers import builtin_destination, make_key, moto_destination, run_jobs_inline

pytestmark = pytest.mark.integration
API = "/api/v1"


def _legacy_file(name: str) -> Path:
    """A 1.11 backup file in the backup folder (a real archive, so it can be downloaded)."""
    path, _ = backup.create(backup.Options(include_secret_key=False, include_artwork=False),
                            path=backup.backup_dir() / name)  # fmt: skip
    return path


def test_essential_protection_from_the_old_settings(client: TestClient, db: Session, vault_dir: Path) -> None:
    admin = complete_setup(client)
    r = admin.put(f"{API}/settings/backups", json={"enabled": True, "interval": "weekly", "keep": 3,
                                                   "include_secret_key": False, "include_artwork": True,
                                                   "keep_local_copy": False})  # fmt: skip
    assert r.status_code == 200, r.text
    db.add(ScheduledTask(task_name="maintenance.backup", interval_seconds=86400, next_run_at=utcnow()))
    db.commit()
    bootstrap.ensure(db)
    db.commit()
    policy = engine_legacy.essential_policy(db)
    assert policy is not None and policy.name == "Essential Protection" and policy.enabled
    assert policy.backup_type == "full" and policy.categories == ["database", "configuration", "artwork"]
    assert policy.schedule["mode"] == "weekly" and policy.schedule["days"] == ["sun"]
    assert policy.schedule["time"] == "03:00" and policy.retention == {"weekly": 3}
    assert policy.description is not None and policy.description.startswith(
        "Your database, settings and configuration and artwork every Sunday night"
    )
    assert policy.verification["every_days"] == 7 and policy.restore_test["every_days"] == 30
    assert policy.rpo_minutes == 8 * 1440 and policy.failure["retries"] == 3
    assert policy.destination_ids == [builtin_destination(db).id] and policy.origin == "legacy"
    assert db.scalar(select(ScheduledTask.id).where(ScheduledTask.task_name == "maintenance.backup")) is None
    assert engine_legacy.create_essential(db) == {"created": False, "reason": "checked before"}  # once
    assert len(list(db.scalars(select(VaultPolicy)))) == 1
    assert policy.profile_key == "essential_protection"  # listed under the official profile
    profile = next(
        p for p in admin.get(f"{API}/vault/profiles").json()["items"] if p["key"] == policy.profile_key
    )
    assert [p["id"] for p in profile["policies"]] == [str(policy.id)]

    # every policy deleted on purpose stays deleted: the next start doesn't make Essential Protection again
    db.delete(policy)
    db.commit()
    bootstrap.ensure(db)
    db.commit()
    assert db.scalar(select(VaultPolicy.id)) is None


def test_legacy_backups_become_points_once(client: TestClient, db: Session, vault_dir: Path) -> None:
    complete_setup(client)
    builtin_destination(db)
    kept = _legacy_file("sonara-backup-20240101-030000.tar.gz")
    db.add_all([
        BackupRecord(kind="scheduled", status="completed", filename=kept.name, size_bytes=kept.stat().st_size,
                     details={"tables": 80, "rows": 1234, "includes": ["secret_key"], "alembic_revision": "0082"}),
        BackupRecord(kind="manual", status="completed", filename="sonara-backup-20230101-030000.tar.gz"),  # gone
        BackupRecord(kind="manual", status="running"),
        BackupRecord(kind="manual", status="queued"),
        BackupRecord(kind="manual", status="failed", error="disk full"),
    ])  # fmt: skip
    db.commit()
    assert engine_legacy.convert_legacy_backups(db) == {"converted": 1, "failed": 2}
    db.commit()
    assert engine_legacy.convert_legacy_backups(db) == {"converted": 0, "failed": 0}
    [point] = db.scalars(select(VaultRecoveryPoint).where(VaultRecoveryPoint.kind == "legacy"))
    assert point.status == "complete" and point.categories == ["database", "secret_key"]
    assert point.counts["rows"] == 1234 and point.boundary == {"alembic_revision": "0082"}
    stopped = db.scalars(select(BackupRecord).where(BackupRecord.error == engine_legacy.INTERRUPTED))
    assert len(list(stopped)) == 2


def test_admin_backups_aliases(
    app: Any, client: TestClient, db: Session, vault_dir: Path, dispatched: list[Any], moto_s3: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services import hooks

    admin = complete_setup(client)
    builtin_destination(db)
    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(hooks, "emit", lambda db, name, payload, **kw: sent.append((name, payload)) or 1)

    r = admin.post(f"{API}/admin/backups")
    assert r.status_code == 202 and r.json()["status"] == "queued", r.text
    job_id = r.json()["id"]
    assert admin.post(f"{API}/admin/backups").json()["id"] == job_id  # one at a time
    first = admin.get(f"{API}/admin/backups").json()
    assert first["items"][0]["id"] == job_id and first["items"][0]["status"] == "queued"
    assert run_jobs_inline(dispatched) == ["completed"]
    listed = admin.get(f"{API}/admin/backups").json()["items"]
    assert (
        listed[0]["id"] == job_id and listed[0]["status"] == "completed" and listed[0]["file_present"] is True
    )
    assert listed[0]["details"]["rows"] > 0 and listed[0]["filename"].startswith("sonara-backup-")
    assert ("backup.completed", {"backup_id": job_id, "kind": "manual", "filename": listed[0]["filename"],
                                 "size_bytes": sent[-1][1]["size_bytes"]}) in sent  # fmt: skip
    download = admin.get(f"{API}/admin/backups/{job_id}/download")
    assert download.status_code == 200 and download.content[:2] == b"\x1f\x8b"
    with tarfile.open(fileobj=gzip.GzipFile(fileobj=io.BytesIO(download.content))) as archive:
        assert archive.getnames()[0] == "manifest.json" and "db/playlists.csv" in archive.getnames()
    r = admin.delete(f"{API}/admin/backups/{job_id}")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "vault_point"

    # a backup of 1.11, converted: listed, downloaded, deleted with its file
    kept = _legacy_file("sonara-backup-20240101-030000.tar.gz")
    record = BackupRecord(kind="scheduled", status="completed", filename=kept.name, size_bytes=kept.stat().st_size,
                          details={"includes": []})  # fmt: skip
    db.add(record)
    db.commit()
    engine_legacy.convert_legacy_backups(db)
    db.commit()
    legacy = db.scalar(select(VaultRecoveryPoint).where(VaultRecoveryPoint.legacy_backup_id == record.id))
    assert legacy is not None
    page = admin.get(f"{API}/admin/backups", params={"limit": 1}).json()
    assert len(page["items"]) == 1 and page["next_cursor"]
    rest = admin.get(f"{API}/admin/backups", params={"limit": 1, "cursor": page["next_cursor"]}).json()
    assert {page["items"][0]["id"], rest["items"][0]["id"]} == {job_id, str(legacy.id)}
    assert admin.get(f"{API}/admin/backups/{legacy.id}/download").content == kept.read_bytes()
    assert admin.get(f"{API}/admin/backups/{record.id}/download").status_code == 200  # the old id works too
    assert admin.delete(f"{API}/admin/backups/{legacy.id}").status_code == 204
    assert not kept.exists()
    assert admin.get(f"{API}/admin/backups/{legacy.id}/download").status_code == 404

    # an encrypted point isn't a file to download: Sonara Vault restores it
    key, _ = make_key(db)
    db.commit()
    secret, _ = moto_destination(db, admin, moto_s3, encrypted=True, key=key)
    point = engine.create_point_sync(db, kind="metadata", categories=["database"], destination_ids=[secret.id],
                                     origin="manual", actor_id=None)  # fmt: skip
    r = admin.get(f"{API}/admin/backups/{point.id}/download")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "encrypted"

    admin.post(f"{API}/users", json={"username": "viewer", "password": "viewer-password", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        viewer = login(c, "viewer", "viewer-password")
        assert viewer.get(f"{API}/admin/backups").status_code == 403
        assert viewer.post(f"{API}/admin/backups").status_code == 403
        assert viewer.get(f"{API}/admin/backups/{job_id}/download").status_code == 403


def test_cli_backup_writes_a_point(client: TestClient, db: Session, vault_dir: Path, tmp_path: Path,
                                   capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    from sonara import cli

    complete_setup(client)
    db.commit()
    args = argparse.Namespace(output=None, no_secret_key=True, no_artwork=True)
    assert cli.cmd_backup(args) == 0
    db.expire_all()
    [point] = db.scalars(select(VaultRecoveryPoint))
    assert point.kind == "metadata" and point.status == "complete" and point.categories == ["database",
                                                                                           "configuration"]  # fmt: skip
    assert str(point.id) in capsys.readouterr().out
    plain = tmp_path / "plain.tar.gz"
    assert cli.cmd_backup(argparse.Namespace(output=str(plain), no_secret_key=True, no_artwork=True)) == 0
    assert backup.inspect(plain).manifest["format_version"] == 2
    fetched = engine_legacy.fetch_database(db, point.id)  # `sonara restore --backup-id`
    assert backup.inspect(fetched).manifest["format"] == "sonara-backup"


# --- before migrations ----------------------------------------------------------------------------------------------


def _downgrade(target: str) -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture
def back_to_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def test_backup_before_migrations_from_0082(
    back_to_head: None, client: TestClient, db: Session, vault_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara import cli

    admin: ApiClient = complete_setup(client)
    made = admin.post(f"{API}/playlists", json={"name": "Before the update"})
    assert made.status_code == 201, made.text
    db.commit()
    db.close()
    _downgrade("0082")  # 1.11: no Vault tables
    assert engine_upgrade.pending_migrations() == ("0082", True)

    monkeypatch.setattr(get_settings(), "vault_preupgrade_backup", False)
    assert engine_upgrade.run_if_needed() is None  # off: nothing written (logged loudly)
    assert not paths.repo_dir().exists() or not any(paths.repo_dir().rglob("points/*"))
    monkeypatch.setattr(get_settings(), "vault_preupgrade_backup", True)

    blocked = vault_dir / "vault"
    shutil.rmtree(blocked, ignore_errors=True)
    blocked.write_text("not a folder")  # the backup can't be written: the start is refused
    with pytest.raises(SystemExit, match="Sonara didn't start"):
        cli._backup_before_upgrade()
    blocked.unlink()

    written = engine_upgrade.run_if_needed()
    assert written is not None and written["rows"] > 0
    store = LocalStore(paths.repo_dir(), label="Built-in")
    manifest = repository.read_point_manifest(store, written["point_id"])
    assert manifest["kind"] == "upgrade" and manifest["database"]["alembic_revision"] == "0082"
    assert manifest["database"]["format_version"] == 2 and manifest["status"] == "complete"

    upgrade_to_head()
    assert engine_upgrade.pending_migrations()[1] is False
    assert engine_upgrade.run_if_needed() is None  # nothing pending: no point
    bootstrap.ensure(db)
    db.commit()
    point = db.get(VaultRecoveryPoint, uuid.UUID(written["point_id"]))
    assert point is not None and point.kind == "upgrade" and point.status == "complete"
    fetched = engine_legacy.fetch_database(db, point.id)
    info = backup.inspect(fetched)
    assert info.manifest["alembic_revision"] == "0082" and info.manifest["tables"]["playlists"]["rows"] == 1
