"""``backup.restore_database``: a backup archive restored into another database (a temporary one here) with its
own engine, the schema created at the archive's revision and validated, sequences re-seeded, then migrated to head;
archives that don't match the schema are refused before anything is written."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.db.migrations import head_revisions
from sonara.services import backup
from tests.helpers import ApiClient, complete_setup
from tests.vault_helpers import temp_database

pytestmark = pytest.mark.integration


def _rewrite(source: Path, target: Path, change: Any) -> Path:
    """A copy of an archive with its manifest changed by ``change(manifest)``."""
    with tarfile.open(source, "r:gz") as old, tarfile.open(target, "w:gz") as new:
        for member in old.getmembers():
            data = old.extractfile(member).read() if member.isfile() else b""  # type: ignore[union-attr]
            if member.name == "manifest.json":
                manifest = json.loads(data)
                change(manifest)
                data = json.dumps(manifest).encode()
            info = tarfile.TarInfo(member.name)
            info.size, info.mode, info.type = len(data), member.mode, member.type
            new.addfile(info, io.BytesIO(data) if member.isfile() else None)
    return target


def _schemas(url: str) -> list[str]:
    """The schemas a restore works in (``sonara_restoring``, ``sonara_replaced``) that are still there."""
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            return list(
                conn.execute(
                    text("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'sonara\\_%'")
                ).scalars()
            )
    finally:
        engine.dispose()


def _counts(url: str, tables: list[str]) -> dict[str, int]:
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            return {t: int(conn.execute(text(f'SELECT count(*) FROM "{t}"')).scalar() or 0) for t in tables}  # noqa: S608
    finally:
        engine.dispose()


def test_restore_into_another_database(
    client: TestClient, music_dir: Path, db: Session, tmp_path: Path, vault_dir: Path
) -> None:
    admin: ApiClient = complete_setup(client)
    for name in ("One", "Two"):
        folder = music_dir / name
        folder.mkdir()
        assert (
            admin.post("/api/v1/library/roots", json={"name": name, "path": str(folder)}).status_code == 201
        )
    admin.post("/api/v1/playlists", json={"name": "Keep"})
    db.commit()
    archive, manifest = backup.create(backup.Options(include_secret_key=False, include_artwork=False),
                                      path=tmp_path / "sonara-backup-x.tar.gz")  # fmt: skip
    expected = {name: spec["rows"] for name, spec in manifest["tables"].items()}
    assert expected["library_roots"] == 2 and expected["playlists"] == 1

    with temp_database() as url:
        # what a restore that was cut off left: dropped by the next one
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.begin() as conn:
                for leftover in ("sonara_restoring", "sonara_replaced"):
                    conn.execute(text(f'CREATE SCHEMA "{leftover}"'))
                    conn.execute(text(f'CREATE TABLE "{leftover}".playlists (id integer)'))
        finally:
            engine.dispose()
        lines: list[str] = []
        summary = backup.restore_database(archive, url=url, log=lines.append)
        assert lines[:3] == [
            "Dropping the schema sonara_restoring, left by an earlier restore",
            "Dropping the schema sonara_replaced, left by an earlier restore",
            f"Creating the schema at revision {manifest['alembic_revision']}",
        ]
        assert lines[-2:] == ["Dropping the replaced schema", "Migrating to the current version"]
        assert _schemas(url) == []
        assert summary["alembic_revision"] == manifest["alembic_revision"]
        assert summary["revision"] in head_revisions()
        assert summary["sequences"] >= 1 and summary["tables"] == expected
        assert _counts(url, list(expected)) == expected
        # the identity sequence moved past the restored folder numbers
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.begin() as conn:
                numbers = sorted(conn.execute(text("SELECT folder_number FROM library_roots")).scalars())
                source = conn.execute(text("SELECT storage_location_id FROM library_roots LIMIT 1")).scalar()
                # each root has a location of its own: a copy of one under another name
                location = conn.execute(text(
                    "INSERT INTO storage_locations SELECT (jsonb_populate_record(NULL::storage_locations, "
                    "to_jsonb(s) || jsonb_build_object('id', gen_random_uuid(), 'name', 'Three'))).* "
                    "FROM storage_locations s WHERE s.id = :src RETURNING id"
                ), {"src": source}).scalar()  # fmt: skip
                added = conn.execute(text(
                    "INSERT INTO library_roots (id, name, path, storage_location_id) "
                    "VALUES (gen_random_uuid(), 'Three', '/somewhere/else', :loc) RETURNING folder_number"
                ), {"loc": location}).scalar()  # fmt: skip
            assert added is not None and added > max(numbers)
        finally:
            engine.dispose()
        # nothing of the restore is left in the work folder
        assert not any((vault_dir / "vault" / "work").iterdir())

        # an archive whose columns don't match the schema at its revision is refused before anything is written
        before = _counts(url, list(expected))
        bad = _rewrite(archive, tmp_path / "bad.tar.gz",
                       lambda m: m["tables"]["playlists"]["columns"].append("no_such_column"))  # fmt: skip
        with pytest.raises(backup.BackupError, match="unknown columns in 'playlists'"):
            backup.restore_database(bad, url=url, log=lines.append)
        unknown = _rewrite(archive, tmp_path / "unknown.tar.gz",
                           lambda m: m["tables"].update({"no_such_table": {"columns": ["id"], "rows": 0}}))  # fmt: skip
        with pytest.raises(backup.BackupError, match="unknown table 'no_such_table'"):
            backup.restore_database(unknown, url=url, log=lines.append)
        damaged = _rewrite(archive, tmp_path / "damaged.tar.gz",
                           lambda m: m["tables"]["playlists"].update({"rows": 5}))  # fmt: skip
        with pytest.raises(backup.BackupError, match="damaged"):
            backup.restore_database(damaged, url=url, log=lines.append)
        assert _counts(url, list(expected)) == before
        added_count = _counts(url, ["library_roots"])["library_roots"]
        assert added_count == expected["library_roots"] + 1  # the row added after the restore is still there
        assert _schemas(url) == []  # a failed restore takes away the schema it built
