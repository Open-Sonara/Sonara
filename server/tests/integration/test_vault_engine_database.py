"""Sonara Vault's database engine (Phase 40, format 2): one snapshot for the tables and the media listing, transient
tables left out (and the columns pointing at them written empty), member checksums, jobs that were running marked
failed on restore, format 1 archives still restored, and the guard on restoring this installation's own database."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.core.redis import get_redis
from sonara.db.session import get_engine
from sonara.models import LibraryScan
from sonara.services import backup
from sonara.services.health import WORKER_HEARTBEAT_PREFIX
from sonara.services.library import scanner
from sonara.services.vault import engine_media
from tests.audio import make_mp3
from tests.helpers import complete_setup
from tests.vault_helpers import temp_database

pytestmark = pytest.mark.integration
API = "/api/v1"


def _members(path: Path) -> dict[str, bytes]:
    with tarfile.open(path, "r:gz") as archive:
        return {m.name: archive.extractfile(m).read() for m in archive.getmembers() if m.isfile()}  # type: ignore[union-attr]


def _scalar(url: str, query: str) -> Any:
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            return conn.execute(text(query)).scalar()
    finally:
        engine.dispose()


def test_dump_is_one_snapshot(
    client: TestClient,
    db: Session,
    music_dir: Path,
    vault_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_mp3(music_dir / "a.mp3", title="Before", seconds=1)
    admin = complete_setup(client)
    assert admin.post(f"{API}/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.commit()
    settings_before = db.scalar(text("SELECT count(*) FROM system_settings"))
    original = backup._copy_table
    written: list[str] = []

    def copy_table(cursor: Any, name: str, *args: Any) -> Any:
        if not written:  # someone writes while the dump runs (after its snapshot was taken)
            with get_engine().begin() as other:
                other.execute(
                    text("INSERT INTO system_settings (key, value) VALUES ('vault-test-intruder', '{}')")
                )
                other.execute(text(
                    "INSERT INTO audio_files (id, library_root_id, relative_path, size_bytes, mtime, codec, "
                    "container, status) SELECT gen_random_uuid(), library_root_id, 'intruder.mp3', size_bytes, mtime, "
                    "codec, container, status FROM audio_files LIMIT 1"))  # fmt: skip
            written.append(name)
        return original(cursor, name, *args)

    monkeypatch.setattr(backup, "_copy_table", copy_table)
    result = backup.dump_database(out_path=tmp_path / "db.tar.gz", include_media_listing=True,
                                  media=engine_media.Selection(frozenset({"audio"})), work_dir=tmp_path)  # fmt: skip
    assert written and result.path is not None
    assert result.manifest["tables"]["system_settings"]["rows"] == settings_before
    members = _members(result.path)
    assert b"vault-test-intruder" not in members["db/system_settings.csv"]
    assert b"intruder.mp3" not in members["db/audio_files.csv"]
    listing = result.extras["media_listing"]
    assert listing["lines"] == 1 and listing["categories"]["audio"]["assets"] == 1
    lines = (tmp_path / engine_media.LISTING).read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["path"] for line in lines] == ["a.mp3"]
    boundary = result.boundary
    assert (
        boundary["txid_snapshot"]
        and boundary["lsn"]
        and boundary["alembic_revision"]
        and boundary["snapshot_at"]
    )
    assert db.scalar(text("SELECT count(*) FROM audio_files")) == 2  # the write itself went through


def test_format_2_archive_transient_tables_and_interrupted_jobs(
    client: TestClient, db: Session, vault_dir: Path, tmp_path: Path
) -> None:
    admin = complete_setup(client)
    admin.post(f"{API}/playlists", json={"name": "Keep"})
    db.add(LibraryScan(kind="full", state="running"))  # its worker won't be there after a restore
    db.commit()
    assert db.scalar(text("SELECT count(*) FROM sessions")) >= 1
    archive, manifest = backup.create(backup.Options(include_secret_key=False, include_artwork=False),
                                      path=tmp_path / "sonara-backup-x.tar.gz")  # fmt: skip
    assert manifest["format_version"] == 2
    assert set(manifest["excluded"]) >= set(backup.TRANSIENT_TABLES)
    assert {"vault_restores", "vault_restore_tests", "vault_verifications"} <= set(manifest["nulled"])
    members = _members(archive)
    names = list(members)
    assert names[0] == "manifest.json"
    assert "db/sessions.csv" not in names and "db/vault_jobs.csv" not in names and "db/playlists.csv" in names
    import hashlib

    for name, spec in manifest["tables"].items():  # every member carries its checksum
        assert hashlib.sha256(members[f"db/{name}.csv"]).hexdigest() == spec["sha256"]

    with temp_database() as url:
        summary = backup.restore_database(archive, url=url, log=lambda line: None)
        assert summary["format_version"] == 2 and summary["jobs_failed"] == {"library_scans": 1}
        assert _scalar(url, "SELECT count(*) FROM sessions") == 0
        assert _scalar(url, "SELECT count(*) FROM playlists WHERE name = 'Keep'") == 1
        assert _scalar(url, "SELECT message FROM library_scans WHERE kind = 'full'") == backup.INTERRUPTED
        assert _scalar(url, "SELECT state FROM library_scans WHERE kind = 'full'") == "failed"

        # a member that doesn't match its checksum is refused before anything is written
        damaged = tmp_path / "damaged.tar.gz"
        with tarfile.open(archive, "r:gz") as old, tarfile.open(damaged, "w:gz") as new:
            for member in old.getmembers():
                data = old.extractfile(member).read()  # type: ignore[union-attr]
                if member.name == "db/playlists.csv":
                    data = data.replace(b"Keep", b"Kept")
                info = tarfile.TarInfo(member.name)
                info.size = len(data)
                new.addfile(info, io.BytesIO(data))
        with pytest.raises(backup.BackupError, match=r"checksum|damaged"):
            backup.restore_database(damaged, url=url, log=lambda line: None)
        assert _scalar(url, "SELECT count(*) FROM playlists WHERE name = 'Keep'") == 1


def test_format_1_archives_still_restore(
    client: TestClient, db: Session, vault_dir: Path, tmp_path: Path
) -> None:
    """A 1.11 archive: ``manifest.json`` last, no checksums, every table (sessions included)."""
    admin = complete_setup(client)
    admin.post(f"{API}/playlists", json={"name": "From 1.11"})
    db.commit()
    v2, manifest = backup.create(backup.Options(include_secret_key=False, include_artwork=False),
                                 path=tmp_path / "v2.tar.gz")  # fmt: skip
    members = _members(v2)
    v1_manifest = {"format": "sonara-backup", "format_version": 1, "sonara_version": "1.11.0",
                   "created_at": manifest["created_at"], "alembic_revision": manifest["alembic_revision"],
                   "includes": [], "tables": {name: {"columns": spec["columns"], "rows": spec["rows"]}
                                               for name, spec in manifest["tables"].items()}}  # fmt: skip
    v1 = tmp_path / "sonara-backup-20240101-030000.tar.gz"
    with tarfile.open(v1, "w:gz") as archive:
        for name, data in [*((n, d) for n, d in members.items() if n.startswith("db/")),
                           ("manifest.json", json.dumps(v1_manifest).encode())]:  # fmt: skip
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    with temp_database() as url:
        summary = backup.restore_database(v1, url=url, log=lambda line: None)
        assert summary["format_version"] == 1
        assert _scalar(url, "SELECT count(*) FROM playlists WHERE name = 'From 1.11'") == 1


def test_restoring_this_installation_needs_everything_stopped(
    client: TestClient, db: Session, vault_dir: Path, tmp_path: Path
) -> None:
    admin = complete_setup(client)
    admin.post(f"{API}/playlists", json={"name": "Live"})
    db.commit()
    archive, _ = backup.create(backup.Options(include_secret_key=False, include_artwork=False),
                               path=tmp_path / "live.tar.gz")  # fmt: skip
    with pytest.raises(backup.BackupError, match="stopped"):
        backup.restore_database(archive, log=lambda line: None)  # not confirmed
    get_redis().set(WORKER_HEARTBEAT_PREFIX + "celery@box", "1")
    with pytest.raises(backup.BackupError, match="still running"):
        backup.restore_database(archive, log=lambda line: None, stopped=True)
    assert "1 worker(s)" in backup.running_processes()
    get_redis().delete(WORKER_HEARTBEAT_PREFIX + "celery@box")
    db.execute(text("SELECT 1"))  # this session's connection counts as a Sonara process too
    with pytest.raises(backup.BackupError, match="still running"):
        backup.restore_database(archive, log=lambda line: None, stopped=True)
    db.rollback()
    assert db.scalar(text("SELECT count(*) FROM playlists WHERE name = 'Live'")) == 1
