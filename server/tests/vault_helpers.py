"""Sonara Vault test helpers (Phase 40).

* ``vault_dir`` (fixture): a fresh ``SONARA_BACKUP_DIR`` for the test (the session's data directory is shared).
* ``builtin_destination(db, essential=True)``: the built-in destination (bootstrap run, header written; the bootstrap
  also makes Essential Protection on a new installation, which ``essential=False`` deletes).
* ``make_key(db, kit=True)``: an active key, with its recovery kit exported (so remote destinations may use it).
* ``location_destination(db, location_id, encrypted=…)``: a destination on a Sonara Storage location (header, key
  files); ``moto_destination(db, api, endpoint, encrypted=…)`` makes the bucket, provider and location first
  (``tests/storage_helpers.py``; ``api`` is an admin ``ApiClient``).
* ``make_point(db, destination, database=True, files=[…], kind="full")``: a complete recovery point built from the
  repository primitives — the database object is a ``backup.create`` archive (format 2) — with its copy, objects,
  files list and manifest in the engine's point format (``database.members``/``excluded``/``nulled``,
  ``secret_key``, ``origin``, ``destination_id``; entries carry ``cat``), for tests that need a point without running
  a backup job (``engine.create_point_sync`` runs a real one).
* ``run_jobs_inline(dispatched)``: run the ``vault.job`` messages the ``dispatched`` fixture captured, in-process,
  until none are left (jobs re-enqueued by hand-offs and wake-ups included).
* ``temp_database()``: a fresh empty database ``sonara_vault_test_<8 hex>`` on the test server (skips when the role
  can't create databases), dropped afterwards; yields its URL.

Nothing here contacts the internet.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, delete, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.models import (
    VaultDestination,
    VaultJob,
    VaultKey,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
)


@pytest.fixture
def vault_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fresh backup folder for this test (``<it>/vault/...`` holds the built-in repository and work files)."""
    from sonara.services.vault import config

    path = tmp_path / "backups"
    path.mkdir()
    monkeypatch.setattr(get_settings(), "backup_dir", path)
    config.invalidate()
    return path


def builtin_destination(db: Session, *, essential: bool = True) -> VaultDestination:
    """The built-in destination (bootstrap run once; committed). On a new installation the bootstrap also makes
    Essential Protection from the backup settings; ``essential=False`` deletes it, for tests that set up and count
    their own policies (the bootstrap doesn't make it again)."""
    from sonara.services.vault import bootstrap

    bootstrap.ensure(db)
    db.commit()
    if not essential:
        db.execute(delete(VaultPolicy).where(VaultPolicy.origin == "legacy"))
        db.commit()
    destination = bootstrap.builtin_destination(db)
    assert destination is not None
    return destination


def make_key(db: Session, *, label: str = "Test key", kit: bool = True) -> tuple[VaultKey, str | None]:
    """An active key and, with ``kit``, its recovery kit text (which gives it an independent recovery path)."""
    from sonara.services.vault import keys

    key = keys.create_key(db, label=label)
    text_kit = keys.recovery_kit(db, key) if kit else None
    db.flush()
    return key, text_kit


def location_destination(
    db: Session,
    location_id: uuid.UUID | str,
    *,
    name: str | None = None,
    prefix: str | None = None,
    encrypted: bool = False,
    key: VaultKey | None = None,
) -> VaultDestination:
    """A destination on a storage location, its repository initialized (committed). ``encrypted`` uses ``key`` or a
    new key with its kit exported."""
    from sonara.services.migrate.instance import instance_id
    from sonara.services.vault import keys, repository
    from sonara.services.vault.store import open_store

    destination = VaultDestination(name=name or f"Destination {uuid.uuid4().hex[:6]}", kind="location",
                                   storage_location_id=uuid.UUID(str(location_id)),
                                   prefix=prefix or f"vault-{uuid.uuid4().hex[:8]}", encryption="none")  # fmt: skip
    db.add(destination)
    db.flush()
    key_ids: list[str] = []
    if encrypted:
        key = key or make_key(db)[0]
        keys.require_usable(key, destination)
        keys.ensure_naming_key(db, destination)
        destination.encryption, destination.key_id = "age", key.id
        db.flush()
        key_ids.append(key.key_id)
    store = open_store(db, destination)
    repository.init_repository(store, repository_id=destination.repository_id, encrypted=encrypted,
                               instance_id=instance_id(db), key_ids=key_ids)  # fmt: skip
    if encrypted and key is not None:
        keys.publish_key_files(db, key, [destination])
    db.commit()
    return destination


def moto_destination(
    db: Session, api: Any, endpoint: str, *, encrypted: bool = False, key: VaultKey | None = None
) -> tuple[VaultDestination, dict[str, Any]]:
    """A bucket on the moto server, an S3 provider and location on it (through the API), and a destination there.
    Returns (destination, ``s3_location``'s dict)."""
    from tests.storage_helpers import s3_location

    made = s3_location(api, endpoint)
    db.expire_all()
    return location_destination(db, made["location"]["id"], encrypted=encrypted, key=key), made


_CATEGORY = {"audio": "audio", "video": "videos", "artwork": "artwork", "file": "originals"}


@dataclass
class FileSpec:
    """A file to put in a point: its content and how the files list describes it."""

    path: str  # relative path (``Artist/Album/01 Song.flac``) or data-dir path for ``file``
    data: bytes
    type: str = "audio"  # audio | video | artwork | file
    asset_id: str | None = None
    track_id: str | None = None
    root_id: str | None = None


def make_point(
    db: Session,
    destination: VaultDestination,
    *,
    database: bool = True,
    files: list[FileSpec] | None = None,
    kind: str = "full",
    categories: list[str] | None = None,
    policy_id: uuid.UUID | None = None,
    status: str = "complete",
    note: str | None = None,
) -> VaultRecoveryPoint:
    """A recovery point on ``destination`` built from the repository primitives (committed): the database object
    (a ``backup.create`` archive without the secret key or artwork), each file as a content object, the files list,
    the manifest, the copy row. ``status`` is what the point is recorded as."""
    from sonara import __version__
    from sonara.services import backup
    from sonara.services.migrate.instance import instance_id
    from sonara.services.vault import keys, paths, repository
    from sonara.services.vault.store import open_store

    files = files or []
    point = VaultRecoveryPoint(kind=kind, status="creating", policy_id=policy_id, note=note,
                               categories=categories or (["database"] if database else []) + (
                                   ["audio"] if files else []))  # fmt: skip
    db.add(point)
    db.flush()
    store = open_store(db, destination)
    encryption = keys.encryption_for(db, destination)
    if repository.read_header(store) is None:
        repository.init_repository(store, repository_id=destination.repository_id, encrypted=encryption.encrypted,
                                   instance_id=instance_id(db),
                                   key_ids=[encryption.key_id] if encryption.key_id else [])  # fmt: skip
    manifest: dict[str, Any] = {
        "id": point.id, "kind": kind, "policy": {"id": policy_id, "name": None} if policy_id else None,
        "parent": None, "base": None, "created_at": utcnow(), "status": status, "categories": point.categories,
        "coverage": {}, "boundary": {}, "counts": {}, "key_id": encryption.key_id, "database": None, "files": None,
        "catalog": None, "config": None, "secret_key": None, "instance_id": instance_id(db),
        "sonara_version": __version__, "note": note, "origin": "manual", "operation_id": None,
        "destination_id": destination.id,
    }  # fmt: skip
    new_bytes = new_objects = 0
    with paths.scratch("test-point") as work:
        if database:
            db.commit()  # the archive reads the committed database
            archive, info = backup.create(backup.Options(include_secret_key=False, include_artwork=False),
                                          path=work / "database.tar.gz")  # fmt: skip
            put = repository.put_object(
                db, store, destination, archive, "database", encryption, work_dir=work
            )
            manifest["database"] = {"object": put.object.name, "sha256": put.object.plaintext_sha256.hex(),
                                    "size": put.object.plaintext_size, "stored_size": put.object.stored_size,
                                    "stored_sha256": (put.object.stored_sha256 or b"").hex() or None,
                                    "format": info["format"], "format_version": info["format_version"],
                                    "alembic_revision": info["alembic_revision"], "tables": len(info["tables"]),
                                    "rows": sum(t["rows"] for t in info["tables"].values()),
                                    "members": {f"db/{n}.csv": {"sha256": t["sha256"], "size": t["size"],
                                                                "rows": t["rows"]}
                                                for n, t in info["tables"].items()},
                                    "excluded": info.get("excluded") or {},
                                    "nulled": info.get("nulled") or {}}  # fmt: skip
            new_bytes += put.uploaded_bytes
            new_objects += 0 if put.reused else 1
            manifest["counts"]["rows"] = manifest["database"]["rows"]
        entries = []
        for spec in files:
            source = work / f"file-{uuid.uuid4().hex}"
            source.write_bytes(spec.data)
            put = repository.put_object(db, store, destination, source, spec.type, encryption, work_dir=work)
            entries.append({"op": "add", "t": spec.type, "cat": _CATEGORY.get(spec.type, "originals"),
                            "id": spec.asset_id, "track": spec.track_id,
                            "root": spec.root_id, "path": spec.path, "size": put.object.plaintext_size,
                            "sha256": put.object.plaintext_sha256.hex(), "obj": put.object.name,
                            "stored_size": put.object.stored_size,
                            "stored_sha256": (put.object.stored_sha256 or b"").hex() or None,
                            "backed_up_at": utcnow(), "state": "stored"})  # fmt: skip
            new_bytes += put.uploaded_bytes
            new_objects += 0 if put.reused else 1
        if files:
            listing = work / "files.jsonl.gz"
            count, _ = repository.write_jsonl(entries, listing)
            row = repository.put_named(db, store, destination, repository.point_file_name(point.id, "files",
                                                                                           encryption),
                                       listing, "manifest", encryption, work_dir=work)  # fmt: skip
            manifest["files"] = {"object": row.name, "entries": count, "sha256": row.plaintext_sha256.hex(),
                                 "size": row.plaintext_size, "stored_size": row.stored_size,
                                 "stored_sha256": (row.stored_sha256 or b"").hex() or None}  # fmt: skip
            manifest["counts"]["files"] = count
    manifest["completed_at"] = utcnow()
    stored, digest = repository.write_point_manifest(store, manifest, encryption)
    db.add(VaultPointCopy(point_id=point.id, destination_id=destination.id, state="stored", manifest_name=stored.name,
                          manifest_sha256=digest, bytes_new=new_bytes, objects_new=new_objects))  # fmt: skip
    point.status, point.completed_at, point.counts = (
        status,
        manifest["completed_at"],
        dict(manifest["counts"]),
    )
    point.verification = "uploaded"
    db.commit()
    return point


def run_jobs_inline(dispatched: list[tuple[str, dict[str, Any]]], *, limit: int = 100) -> list[str]:
    """Run the captured ``vault.job`` messages in this process (in order, new ones included) and return the
    statuses they ended in. Other captured messages are left alone."""
    from sonara.services.vault import jobs

    statuses: list[str] = []
    for _ in range(limit):
        index = next((i for i, (name, _) in enumerate(dispatched) if name == jobs.TASK), None)
        if index is None:
            return statuses
        _, kwargs = dispatched.pop(index)
        statuses.append(jobs.run(uuid.UUID(kwargs["job_id"]), worker_id="test"))
    raise AssertionError(f"more than {limit} Vault job runs: is a job re-enqueueing itself forever?")


run_jobs_inline.__test__ = False  # type: ignore[attr-defined]


def job(db: Session, job_id: uuid.UUID | str) -> VaultJob:
    """A job row, fresh from the database."""
    db.expire_all()
    row = db.get(VaultJob, uuid.UUID(str(job_id)))
    assert row is not None
    return row


@contextlib.contextmanager
def temp_database() -> Iterator[str]:
    """A fresh empty database on the test server, dropped afterwards. Skips when the role can't create one."""
    base = get_settings().resolved_database_url
    admin = create_engine(base, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    name = f"sonara_vault_test_{uuid.uuid4().hex[:8]}"
    try:
        with admin.connect() as conn:
            allowed = conn.execute(
                text("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")
            )
            if not allowed.scalar():
                pytest.skip("the test database role can't create databases")
            conn.execute(text(f'CREATE DATABASE "{name}"'))
        try:
            yield make_url(base).set(database=name).render_as_string(hide_password=False)
        finally:
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()
