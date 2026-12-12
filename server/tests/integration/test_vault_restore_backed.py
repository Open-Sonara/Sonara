"""Sonara Vault (Phase 40) behind Quality and Migration: a Quality backup recorded as Vault-backed (no copy) when a
verified Vault object holds the file on an independent destination, verified, retired and restored through Vault, a
damaged object refused; nothing Vault-backed when the destination is only a same-device rollback copy; a move-mode
storage migration's deleted original brought back from Vault so Storage's rollback can move the file back."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    AudioBackup,
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    StorageJobItem,
    StorageMigrationJob,
    Track,
    TrackArtist,
    VaultObject,
)
from sonara.services.quality import assets
from sonara.services.quality import backups as quality_backups
from sonara.services.quality.base import QualityConflict
from sonara.services.vault import restore_backed
from tests.helpers import ApiClient, complete_setup
from tests.vault_helpers import FileSpec, builtin_destination, make_point

pytestmark = pytest.mark.integration
API = "/api/v1"


@pytest.fixture(autouse=True)
def roles(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The policies builder's ``effective_role`` and budgets, faked (their stubs)."""
    from sonara.services.vault import budgets, destinations

    state = {"role": "independent"}
    monkeypatch.setattr(destinations, "effective_role", lambda db, destination: state["role"])
    monkeypatch.setattr(budgets, "check_object", lambda db, **kw: None)
    monkeypatch.setattr(budgets, "record_transfer", lambda db, **kw: None)
    return state


def _root(db: Session, admin: ApiClient, path: Path) -> LibraryRoot:
    path.mkdir(parents=True, exist_ok=True)
    r = admin.post(f"{API}/library/roots", json={"name": f"Root {uuid.uuid4().hex[:6]}", "path": str(path)})
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    return root


def _library_file(db: Session, root: LibraryRoot, relative: str, data: bytes) -> AudioFile:
    band = Artist(name=f"Band {uuid.uuid4().hex[:4]}", sort_name="Band", name_normalized=uuid.uuid4().hex)
    db.add(band)
    db.flush()
    track = Track(title="Song", title_normalized="song", search_text="song")
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=band.id, role="primary", position=0))
    target = Path(root.path) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path=relative, size_bytes=len(data),
                      mtime=utcnow(), codec="flac", container="flac", lossless=True, status="present",
                      content_hash=hashlib.sha256(data).digest())  # fmt: skip
    db.add(audio)
    db.flush()
    track.primary_audio_file_id = audio.id
    db.commit()
    return audio


def _vault_copy(db: Session, audio: AudioFile, data: bytes) -> VaultObject:
    make_point(db, builtin_destination(db), database=False, files=[
        FileSpec(audio.relative_path, data, asset_id=str(audio.id), track_id=str(audio.track_id),
                 root_id=str(audio.library_root_id))])  # fmt: skip
    obj = db.scalar(select(VaultObject).where(VaultObject.plaintext_sha256 == hashlib.sha256(data).digest()))
    assert obj is not None
    obj.verify_ok, obj.verified_at = True, utcnow()
    db.commit()
    return obj


def test_quality_backups_are_vault_backed_and_restored_through_vault(client: TestClient, db: Session,
                                                                     music_dir: Path, vault_dir: Path,
                                                                     roles: dict[str, str]) -> None:  # fmt: skip
    admin = complete_setup(client)
    root = _root(db, admin, music_dir / "lib")
    data = b"fLaC" + uuid.uuid4().bytes * 300
    audio = _library_file(db, root, "Band/Song.flac", data)
    obj = _vault_copy(db, audio, data)

    # a same-device rollback copy doesn't count unless Quality itself would keep one there
    roles["role"] = "local_rollback"
    with pytest.raises(QualityConflict) as refused:
        quality_backups.create(db, audio, reason="upgrade")
    assert refused.value.details["reason"] == "no_backup_location"
    roles["role"] = "independent"

    backup = quality_backups.create(db, audio, reason="upgrade")
    assert backup.vault_object_id == obj.id and backup.location_id is None and backup.copy_id is None
    assert backup.state == "verified" and backup.verify_ok is True
    assert backup.source_sha256 == hashlib.sha256(data).digest() and backup.size_bytes == len(data)
    assert db.scalar(select(func.count()).select_from(MediaAssetLocation).where(
        MediaAssetLocation.role == "backup")) == 0  # no second copy  # fmt: skip
    shown = quality_backups.backup_out(db, backup, locations=True)
    assert shown["vault_backed"] is True and shown["location_name"] == builtin_destination(db).name
    assert shown["reachable"] is True
    db.commit()
    answered = admin.get(f"/api/v1/quality/backups/{backup.id}")
    assert answered.status_code == 200, answered.text
    assert answered.json()["vault_backed"] is True
    # Vault holds the bytes: nothing counts against Quality's backup quota
    assert quality_backups.used_bytes(db) == 0
    assert quality_backups.summary_counts(db)["used_bytes"] == 0
    assert quality_backups.check(db, backup) == "ok"
    assert quality_backups.create(db, audio, reason="upgrade").id == backup.id  # one live backup per asset

    # retired (the library file goes), then restored through Vault: decrypted, checked, placed
    assets.retire(db, audio, superseded_by=None, backup=backup)
    assert not (Path(root.path) / "Band/Song.flac").exists()
    restored = assets.restore(db, audio)
    assert restored.status == "present"
    assert hashlib.sha256((Path(root.path) / restored.relative_path).read_bytes()).digest() == hashlib.sha256(
        data).digest()  # fmt: skip

    # a damaged object is refused (and found by the check)
    stored = Path(vault_dir) / "vault" / "repo"
    files = [p for p in stored.rglob("*") if p.is_file() and p.stat().st_size == obj.stored_size and
             hashlib.sha256(p.read_bytes()).digest() == (obj.stored_sha256 or obj.plaintext_sha256)]  # fmt: skip
    assert len(files) == 1
    files[0].write_bytes(b"x" * int(obj.stored_size or 0))
    db.expire_all()
    backup = db.get(AudioBackup, backup.id)  # type: ignore[assignment]
    assert backup is not None
    assert quality_backups.check(db, backup) == "mismatch"
    db.commit()
    db.refresh(obj)
    assert obj.state == "damaged" and backup.state == "failed"


def test_damaged_vault_object_is_refused_on_restore(client: TestClient, db: Session, music_dir: Path,
                                                   vault_dir: Path) -> None:  # fmt: skip
    admin = complete_setup(client)
    root = _root(db, admin, music_dir / "lib2")
    data = b"original" * 1000
    audio = _library_file(db, root, "Band/Other.flac", data)
    obj = _vault_copy(db, audio, data)
    backup = quality_backups.create(db, audio, reason="upgrade")
    assets.retire(db, audio, superseded_by=None, backup=backup)
    for path in (Path(vault_dir) / "vault" / "repo").rglob("*"):
        if path.is_file() and path.stat().st_size == obj.stored_size and \
                hashlib.sha256(path.read_bytes()).digest() == (obj.stored_sha256 or obj.plaintext_sha256):  # fmt: skip
            path.write_bytes(b"y" * int(obj.stored_size or 0))
    with pytest.raises(QualityConflict) as damaged:
        assets.restore(db, audio)
    assert damaged.value.details["reason"] == "backup_damaged"
    db.expire_all()
    assert db.get(VaultObject, obj.id).state == "damaged"  # type: ignore[union-attr]
    assert db.get(AudioBackup, backup.id).state == "failed"  # type: ignore[union-attr]
    assert not list((Path(root.path) / "Band").glob("*.partial"))


def test_move_mode_originals_come_back_from_vault(client: TestClient, db: Session, music_dir: Path,
                                                 vault_dir: Path) -> None:  # fmt: skip
    from sonara.services.storage.jobs import migration as storage_migration

    admin = complete_setup(client)
    source_root = _root(db, admin, music_dir / "old")
    dest_root = _root(db, admin, music_dir / "new")
    data = b"moved bytes " * 500
    audio = _library_file(db, dest_root, "Band/Moved.flac", data)
    _vault_copy(db, audio, data)
    sjob = StorageMigrationJob(name="Move to new", delete_source=True, state="completed", selection={},
                               destination_location_id=dest_root.storage_location_id, items_done=1)  # fmt: skip
    db.add(sjob)
    db.flush()
    item = StorageJobItem(migration_job_id=sjob.id, asset_type="audio", asset_id=audio.id,
                          source_location_id=source_root.storage_location_id, source_key="Band/Moved.flac",
                          dest_location_id=dest_root.storage_location_id, dest_key="Band/Moved.flac",
                          size_bytes=len(data), state="done", checksum_sha256=hashlib.sha256(data).digest())  # fmt: skip
    db.add(item)
    db.commit()
    assert storage_migration.rollbackable(db, sjob) == 0  # the original was deleted by the move
    assert not (Path(source_root.path) / "Band/Moved.flac").exists()

    planned = restore_backed.restore_moved_sources(db, sjob, dry_run=True)
    assert planned == {"restored": 1, "already_there": 0, "not_in_vault": 0, "failed": 0, "candidates": 1}
    assert not (Path(source_root.path) / "Band/Moved.flac").exists()
    done = restore_backed.restore_moved_sources(db, sjob)
    assert done["restored"] == 1 and done["failed"] == 0
    assert (Path(source_root.path) / "Band/Moved.flac").read_bytes() == data
    assert storage_migration.rollbackable(db, sjob) == 1  # Storage's rollback can now move it back
    again = restore_backed.restore_moved_sources(db, sjob)
    assert again["candidates"] == 0
    # a different file under the old name is never overwritten
    copy = db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.job_item_id == item.id))
    assert copy is not None
    db.delete(copy)
    db.commit()
    (Path(source_root.path) / "Band/Moved.flac").write_bytes(b"someone else's file")
    blocked = restore_backed.restore_moved_sources(db, sjob)
    assert blocked["failed"] == 1
    assert (Path(source_root.path) / "Band/Moved.flac").read_bytes() == b"someone else's file"


def test_nothing_is_vault_backed_without_a_vault_copy(client: TestClient, db: Session, music_dir: Path,
                                                     vault_dir: Path, monkeypatch: pytest.MonkeyPatch,
                                                     roles: dict[str, str]) -> None:  # fmt: skip
    admin = complete_setup(client)
    root = _root(db, admin, music_dir / "lib3")
    audio = _library_file(db, root, "Band/None.flac", b"never backed up")
    read: list[Any] = []
    monkeypatch.setattr(restore_backed, "_source_sha", lambda db, a: read.append(a) or None)
    assert restore_backed.quality_backup(db, audio, reason="upgrade", user=None, job=None,
                                         replacement_audio_file_id=None, strategy="replace_with_backup") is None  # fmt: skip
    assert read == []  # the file isn't read when Vault holds nothing for it
