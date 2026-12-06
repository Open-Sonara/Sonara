"""Sonara Migration (Phase 38, builder MA): a folder adopted read-only (shared with another app) is never written by
any of Sonara's writers. Each writer that could change, move, add or delete a library file is called on the
adopted library and must refuse or leave it alone, with the folder's names, sizes and dates unchanged: Quality's
attach and retire, duplicate merges (files left in place) and restores, Collections' cleanup analysis, synced
lyrics sidecars, relocation, and a Sonara Storage migration that was asked to delete its sources."""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.models import (
    AudioFile,
    DuplicateBackup,
    DuplicateGroup,
    DuplicateMember,
    LibraryRoot,
    LibraryScan,
    MigrationJob,
    StorageJobItem,
    StorageLocation,
    Track,
    User,
)
from sonara.services.collections import lifecycle
from sonara.services.library import duplicates, lyrics, relocate, scanner
from sonara.services.migrate import engine, plans, sources
from sonara.services.migrate.adapters import filesystem
from sonara.services.quality import assets
from sonara.services.quality.base import QualityConflict
from sonara.services.storage import background
from sonara.services.storage.jobs import common
from sonara.services.storage.jobs import migration as storage_migration
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.storage_helpers import create_local_location, test_and_enable

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)
    background.invalidate()
    filesystem.forget_surveys()


def _snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    found: dict[str, tuple[int, int]] = {}
    for dirpath, dirnames, filenames in os.walk(folder):
        for name in [*dirnames, *filenames]:
            path = Path(dirpath) / name
            info = path.stat()
            found[path.relative_to(folder).as_posix()] = (
                info.st_size if path.is_file() else 0,
                info.st_mtime_ns,
            )
    return found


class Adopted(SimpleNamespace):
    folder: Path
    root: LibraryRoot
    files: list[AudioFile]
    user: User
    before: dict[str, tuple[int, int]]


@pytest.fixture
def adopted(admin: ApiClient, db: Session, music_dir: Path) -> Iterator[Adopted]:
    """A folder adopted read-only by a migration (the default media mode), scanned."""
    folder = music_dir / "shared"
    make_mp3(folder / "A" / "one.mp3", title="One", artist="Shared", album="Album")
    make_mp3(folder / "A" / "two.mp3", title="Two", artist="Shared", album="Album")
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    source = sources.create(db, user, adapter="filesystem", settings_={"path": str(folder)})
    sources.test(db, user, source)
    sources.capabilities(db, user, source, refresh=True)
    plan = plans.create(db, user, source_id=source.id, categories={"media": {"enabled": True}})
    job = engine.create_job(db, plan, user)
    db.commit()
    assert engine.run(job.id) == "ready"
    db.expire_all()
    job = db.get(MigrationJob, job.id)
    assert job is not None
    engine.approve(db, job, user, preview_fingerprint=job.preview_fingerprint)
    db.commit()
    engine.run(job.id)
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id, "w")
    db.expire_all()
    if db.get(MigrationJob, job.id).state == "queued":  # type: ignore[union-attr]
        engine.run(job.id)
    db.expire_all()
    assert db.get(MigrationJob, job.id).state == "completed"  # type: ignore[union-attr]
    root = db.scalar(select(LibraryRoot))
    assert root is not None and root.read_only
    files = list(db.scalars(select(AudioFile).where(AudioFile.library_root_id == root.id)
                            .order_by(AudioFile.relative_path)))  # fmt: skip
    assert len(files) == 2
    yield Adopted(folder=folder, root=root, files=files, user=user, before=_snapshot(folder))
    shutil.rmtree(folder, ignore_errors=True)


def _track(db: Session, audio: AudioFile) -> Track:
    track = db.get(Track, audio.track_id)
    assert track is not None
    return track


def test_quality_never_attaches_to_or_retires_from_a_read_only_library(db: Session, adopted: Adopted,
                                                                       tmp_path: Path) -> None:  # fmt: skip
    staged = make_mp3(tmp_path / "better.mp3", title="One", artist="Shared", album="Album", seconds=2.0)
    with pytest.raises(QualityConflict) as attach:
        assets.attach_file(db, _track(db, adopted.files[0]), Path(staged))
    # no writable library can receive it (the file's own is read-only): refused before anything is written
    assert attach.value.details["reason"] in ("no_library", "read_only_root")
    db.rollback()
    with pytest.raises(QualityConflict) as retire:
        assets.retire(db, adopted.files[1], superseded_by=None, backup=None)
    assert retire.value.details == {"reason": "read_only_root"}
    db.rollback()
    assert _snapshot(adopted.folder) == adopted.before


def test_duplicate_merges_leave_files_in_place_and_restores_are_refused(
    db: Session, adopted: Adopted
) -> None:
    keep, other = (_track(db, a) for a in adopted.files)
    group = DuplicateGroup(kind="same_recording", tier=3, confidence=1.0, signature=uuid.uuid4().hex)
    db.add(group)
    db.flush()
    db.add_all([DuplicateMember(group_id=group.id, track_id=keep.id), DuplicateMember(group_id=group.id,
                                                                                       track_id=other.id)])  # fmt: skip
    db.flush()
    result = duplicates.merge(db, adopted.user, group, keep_track_id=keep.id, remove_files=True)
    assert (result["files_moved_to_trash"], result["files_left_in_place"]) == (0, 1)
    db.commit()
    assert _snapshot(adopted.folder) == adopted.before
    backup = DuplicateBackup(library_root_id=adopted.root.id, root_name=adopted.root.name, relative_path="A/x.mp3",
                             backup_path=str(adopted.folder.parent / "elsewhere.mp3"), title="X", artist="Y")  # fmt: skip
    db.add(backup)
    db.flush()
    with pytest.raises(Conflict) as refused:
        duplicates.restore(db, adopted.user, backup)
    assert "read-only" in refused.value.message
    db.rollback()
    assert _snapshot(adopted.folder) == adopted.before


def test_collections_cleanup_keeps_recordings_only_a_read_only_library_holds(
    db: Session, adopted: Adopted
) -> None:
    track = _track(db, adopted.files[0])
    [item] = lifecycle.analyze(db, SimpleNamespace(id=uuid.uuid4()), [track.id])  # type: ignore[arg-type]
    assert "read_only" in item["reasons"] and not item["removable"]


def test_lyrics_sidecars_are_never_written_into_a_read_only_library(db: Session, adopted: Adopted) -> None:
    track = _track(db, adopted.files[0])
    track.primary_audio_file_id = adopted.files[0].id
    assert lyrics._write_sidecar(db, track, "[00:01.00]Hello") is False
    db.rollback()
    assert _snapshot(adopted.folder) == adopted.before


def test_relocation_refuses_a_read_only_library(db: Session, adopted: Adopted) -> None:
    track = _track(db, adopted.files[0])
    track.primary_audio_file_id = adopted.files[0].id
    with pytest.raises(Conflict) as refused:
        relocate.plan(db, track)
    assert "read-only" in refused.value.message
    db.rollback()
    assert _snapshot(adopted.folder) == adopted.before


def test_a_storage_migration_keeps_originals_in_a_read_only_library(admin: ApiClient, db: Session, adopted: Adopted,
                                                                    music_base: Path) -> None:  # fmt: skip
    folder = music_base / f"dest-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    made = create_local_location(admin, str(folder))
    test_and_enable(admin, made["id"])
    destination = db.get(StorageLocation, uuid.UUID(made["id"]))
    assert destination is not None
    job = storage_migration.create(db, selection={"kind": "library_roots", "ids": [str(adopted.root.id)],
                                                  "filters": None, "all_files": False},
                                   destination=destination, actor=adopted.user, delete_source=True,
                                   audio_ids=[a.id for a in adopted.files])  # fmt: skip
    assert any("read-only" in p for p in job.estimate["problems"])
    common.start(db, job, actor=adopted.user)
    db.commit()
    storage_migration.run(job.id)
    db.expire_all()
    items = list(db.scalars(select(StorageJobItem).where(StorageJobItem.migration_job_id == job.id)))
    assert len(items) == 2 and all(
        i.state == "done" and "original was kept" in (i.error or "") for i in items
    )
    assert _snapshot(adopted.folder) == adopted.before
    shutil.rmtree(folder, ignore_errors=True)
