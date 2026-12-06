"""Sonara Migration (Phase 38) media adoption with a database (builder MA): a folder adopted as a read-only library
with nothing written to it (names, sizes and dates before and after), no ``on_import`` replication while it's
scanned and replication approved afterwards, one notification, migration scans never merged into another scan,
copies through a Sonara Storage migration job (verified, originals kept, rolled back without touching the source),
move refused without authorization and on read-only libraries, a transfer that resumes after a pause, a restricted
destination (``budget``) and one without room (``quota``), estimates with Storage's cost notice, a media server's
paths mapped to Sonara's libraries (linked, settled after the scan, reviewed without paths), an S3 location adopted
as a read-only remote library with its storage references linked, and the routes."""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.models import (
    AudioFile,
    Favorite,
    LibraryRoot,
    LibraryScan,
    MediaAssetLocation,
    MigrationJob,
    MigrationJobStage,
    MigrationJournalEntry,
    MigrationPathMapping,
    MigrationReviewItem,
    MigrationSource,
    MigrationSourceMapping,
    Notification,
    StorageLocation,
    StorageMigrationJob,
    StorageReplicationJob,
    User,
)
from sonara.services import library_roots
from sonara.services.library import scanner
from sonara.services.migrate import adoption, engine, journal, media, plans, sources
from sonara.services.migrate.adapters import filesystem, registry
from sonara.services.migrate.adapters.base import AdapterContext, BaseAdapter, Media, Page, Scope, Support
from sonara.services.migrate.records import LibraryRecord, TrackRecord
from sonara.services.storage import background
from sonara.services.storage.jobs import common
from sonara.services.storage.jobs import migration as storage_migration
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.storage_helpers import create_local_location, s3_client, s3_location, test_and_enable

pytestmark = pytest.mark.integration
API = "/api/v1"
SONGS = (("Artist A/Album/01 One.mp3", "One", "Artist A"), ("Artist A/Album/02 Two.mp3", "Two", "Artist A"),
         ("Artist B/Single.mp3", "Single", "Artist B"))  # fmt: skip


@pytest.fixture
def app(db_clean: None) -> Any:
    """The app with MA's router mounted (the lead registers it in ``api/v1/__init__.py`` at the merge)."""
    from sonara.api.v1 import migrate_adopt
    from sonara.main import create_app

    application = create_app()
    paths_now = {getattr(r, "path", "") for r in application.routes}
    if f"{API}/migration/jobs/{{job_id}}/media" not in paths_now:
        application.include_router(migrate_adopt.router, prefix=API)
    return application


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)
    background.invalidate()
    filesystem.forget_surveys()


@pytest.fixture
def disk(admin: ApiClient, music_base: Path) -> Iterator[dict[str, Any]]:
    """A local Sonara Storage location (tested, enabled): the destination of copies."""
    folder = music_base / f"dest-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    made = create_local_location(admin, str(folder), name=f"Disk {uuid.uuid4().hex[:6]}")
    test_and_enable(admin, made["id"])
    yield {"id": made["id"], "path": folder}
    shutil.rmtree(folder, ignore_errors=True)


def _user(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _tree(folder: Path) -> Path:
    for relative, title, artist in SONGS:
        make_mp3(folder / relative, title=title, artist=artist, album="Album")
    (folder / "Artist A" / "Album" / "cover.jpg").write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    (folder / "notes.txt").write_text("not music", encoding="utf-8")
    return folder


def _snapshot(folder: Path) -> dict[str, tuple[int, int]]:
    """Every file and folder under ``folder``: (size, modification time in ns)."""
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


def _source(db: Session, user: User, folder: Path | None = None, **fields: Any) -> MigrationSource:
    adapter = fields.pop("adapter", "filesystem")
    settings = {"path": str(folder)} if folder is not None else {}
    source = sources.create(db, user, adapter=adapter, settings_=settings, **fields)
    result = sources.test(db, user, source)
    assert result.ok, result.detail
    sources.capabilities(db, user, source, refresh=True)
    db.commit()
    return source


def _job(db: Session, user: User, source: MigrationSource, *, mode: str | None = None,
         options: dict[str, Any] | None = None, storage: bool = False) -> MigrationJob:  # fmt: skip
    media_line: dict[str, Any] = {"enabled": True, "options": options or {}}
    if mode is not None:
        media_line["media_mode"] = mode
    categories: dict[str, Any] = {"media": media_line}
    if storage:
        categories["storage"] = {"enabled": True}
    plan = plans.create(db, user, source_id=source.id, categories=categories)
    job = engine.create_job(db, plan, user)
    db.commit()
    return job


def _preview(db: Session, job: MigrationJob) -> MigrationJob:
    assert engine.run(job.id, worker_id="w") == "ready"
    db.expire_all()
    fresh = db.get(MigrationJob, job.id)
    assert fresh is not None
    return fresh


def _approve(db: Session, job: MigrationJob, user: User, **kwargs: Any) -> None:
    engine.approve(db, job, user, preview_fingerprint=job.preview_fingerprint, **kwargs)
    db.commit()


def _storage_jobs(db: Session, job: MigrationJob) -> list[StorageMigrationJob]:
    db.expire_all()
    return list(db.scalars(select(StorageMigrationJob).where(
        StorageMigrationJob.origin["migration_job_id"].astext == str(job.id)).order_by(StorageMigrationJob.created_at)))  # fmt: skip


def _drive(db: Session, job_id: uuid.UUID, *, storage: bool = True, rounds: int = 40) -> MigrationJob:
    """Run the job as the workers would: the job, then its scans (they wake it), its storage jobs (then it's woken,
    as Sonara Storage does once wired), until it settles or waits for something else."""
    for _ in range(rounds):
        db.expire_all()
        job = db.get(MigrationJob, job_id)
        assert job is not None
        if job.state == "queued":
            engine.run(job_id, worker_id="w")
            continue
        if job.state != "waiting":
            return job
        if job.waiting_for == "resources":
            queued = list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued")))
            for scan_id in queued:
                scanner.run_scan(scan_id, "test-worker")
            db.expire_all()
            job = db.get(MigrationJob, job_id)
            assert job is not None
            if job.state == "waiting":
                if not queued:
                    return job
                engine.wake(db, job)
                db.commit()
            continue
        if job.waiting_for == "storage" and storage:
            ran = False
            for sjob in _storage_jobs(db, job):
                if sjob.state == "running":
                    storage_migration.run(sjob.id)
                    ran = True
            db.expire_all()
            job = db.get(MigrationJob, job_id)
            assert job is not None
            if not ran:
                return job
            engine.wake(db, job)
            db.commit()
            continue
        return job
    raise AssertionError("the job never settled")


def _roots(db: Session) -> list[LibraryRoot]:
    db.expire_all()
    return list(db.scalars(select(LibraryRoot).order_by(LibraryRoot.created_at)))


def _files(db: Session, root_id: uuid.UUID) -> list[AudioFile]:
    db.expire_all()
    return list(db.scalars(select(AudioFile).where(AudioFile.library_root_id == root_id)
                           .order_by(AudioFile.relative_path)))  # fmt: skip


# --- adoption: read-only, nothing written, nothing replicated, one notification -------------------------------------


def test_a_folder_is_adopted_read_only_without_writing_or_replicating(
    admin: ApiClient, db: Session, music_dir: Path, disk: dict[str, Any], dispatched: list[tuple[str, Any]]
) -> None:
    folder = _tree(music_dir / "nas")
    before = _snapshot(folder)
    rule = admin.post(f"{API}/storage/rules", json={"name": "Copy new music", "action": "replicate",
                                                    "content_type": "audio", "location_id": disk["id"],
                                                    "schedule": "on_import"})  # fmt: skip
    assert rule.status_code == 201, rule.text
    user = _user(db)
    source = _source(db, user, folder)
    report = sources.capabilities(db, user, source)
    assert report.categories["media"].level == "full" and report.categories["library"].level == "unsupported"
    assert any("never mounts" in n for n in report.notes) and any("3 audio files" in n for n in report.notes)
    libraries = sources.libraries(db, user, source)
    assert [(lib["source_id"], lib["kind"], lib["item_count"]) for lib in libraries] == [
        (".", "folder", 3), ("Artist A", "sub_folder", 2), ("Artist B", "sub_folder", 1)]  # fmt: skip

    job = _preview(db, _job(db, user, source))
    line = job.preview["categories"]["media"]
    assert (line["records"], line["matched"], line["unmatched"]) == (3, 0, 3)
    assert line["bytes"] == sum((folder / s[0]).stat().st_size for s in SONGS)
    assert (
        any("never changes, moves or deletes" in w for w in line["warnings"])
        and not job.preview["destructive"]
    )
    assert [lib["key"] for lib in line["details"]["libraries"]] == ["."]  # sub-folders only when picked
    assert line["details"]["storage"]["transfer_bytes"] == 0 and line["details"]["storage"]["quotas"] == []
    assert _roots(db) == []  # the preview wrote nothing

    _approve(db, job, user)
    job = _drive(db, job.id)
    assert job.state == "completed", (job.state, job.error, job.waiting_for)
    assert _snapshot(folder) == before  # names, sizes and dates: nothing written to the folder
    [root] = _roots(db)
    assert (root.path, root.read_only, root.managed, root.enabled) == (
        str(folder.resolve()),
        True,
        False,
        True,
    )
    assert [a.relative_path for a in _files(db, root.id)] == sorted(s[0] for s in SONGS)
    scans = list(db.scalars(select(LibraryScan).where(LibraryScan.library_root_id == root.id)))
    assert [(s.trigger, s.migration_job_id, s.state) for s in scans] == [("migration", job.id, "completed")]
    assert db.scalar(select(func.count()).select_from(StorageReplicationJob)) == 0  # no on_import replication
    titles = [n.title for n in db.scalars(select(Notification))]
    assert "Library scan finished" not in titles and titles.count("Migration completed") == 1
    names = [name for name, _ in dispatched]
    assert (
        names.count("library.duplicates") == 1 and names.count("wishlist.reconcile") == 1
    )  # at the job's end
    entries = journal.entries(db, job.id, newest_first=False)
    assert [(e.op, e.target_table, e.target_id) for e in entries] == [
        ("created", "library_roots", str(root.id))
    ]
    links = list(
        db.scalars(select(MigrationSourceMapping).where(MigrationSourceMapping.entity_type == "file"))
    )
    assert len(links) == 3 and {m.state for m in links} == {"exact"}
    assert {m.dest_id for m in links} == {a.id for a in _files(db, root.id)}
    stages = {(s.category, s.stage): s for s in db.scalars(select(MigrationJobStage))}
    assert stages[("media", "media")].counters["imported"] == 3

    # the route summarizes it; replication waits for an administrator, then runs the on_import rule
    summary = admin.get(f"{API}/migration/jobs/{job.id}/media").json()
    assert summary["libraries"][0]["created"] is True and summary["libraries"][0]["read_only"] is True
    assert summary["scans"][0]["state"] == "completed" and summary["files_linked"] == 3
    assert summary["replication"] == {"available": True, "on_import_rules": True, "approved": None}
    approved = admin.post(f"{API}/migration/jobs/{job.id}/media/replicate")
    assert approved.status_code == 200, approved.text
    assert (approved.json()["files"], approved.json()["replicated"]) == (3, 3)
    opened = db.scalar(select(StorageReplicationJob).where(StorageReplicationJob.trigger == "on_import"))
    assert opened is not None and opened.items_total == 3
    assert admin.get(f"{API}/migration/jobs/{job.id}/media").json()["replication"]["available"] is False
    again = admin.post(f"{API}/migration/jobs/{job.id}/media/replicate")  # never queued twice
    assert again.status_code == 409 and again.json()["error"]["details"]["reason"] == "approved"
    assert _snapshot(folder) == before


def test_adopting_reuses_libraries_and_refuses_folders_that_hold_one(
    admin: ApiClient, db: Session, music_dir: Path
) -> None:
    folder = _tree(music_dir / "share")
    user = _user(db)
    writable = library_roots.create_root(db, actor=user, name="Existing", path=str(folder / "Artist A"),
                                         read_only=False, managed=True, enabled=True, excluded_patterns=[],
                                         create=False, ip_address=None)  # fmt: skip
    db.commit()
    # the whole share holds that library: refused (adopt its other folders one by one)
    job = _drive(db, _approved(db, user, _source(db, user, folder)).id)
    assert job.state == "completed_with_errors"
    apply_row = db.scalar(select(MigrationJobStage).where(MigrationJobStage.stage == "apply"))
    assert apply_row is not None and "holds the library" in apply_row.failures[0]["reason"]
    assert [r.id for r in _roots(db)] == [writable.id]
    # a folder inside it reuses it as it is (never loosened, said so) and scans only that folder
    inner = _source(db, user, folder / "Artist A" / "Album")
    job = _drive(db, _approved(db, user, inner).id)
    assert job.state == "completed", job.error
    state = media.media_state(db, job)
    assert (
        state["libraries"][0]["root_id"] == str(writable.id) and state["libraries"][0]["sub_path"] == "Album"
    )
    assert "isn't read-only" in state["libraries"][0]["note"]
    scan = db.scalar(select(LibraryScan).where(LibraryScan.migration_job_id == job.id))
    assert scan is not None and scan.sub_path == "Album"
    entries = journal.entries(db, job.id)
    assert [(e.op, e.target_id) for e in entries] == [("linked", str(writable.id))]


def _approved(db: Session, user: User, source: MigrationSource, **kwargs: Any) -> MigrationJob:
    job = _preview(db, _job(db, user, source, **kwargs))
    _approve(db, job, user)
    return job


def test_migration_scans_never_join_another_scan(admin: ApiClient, db: Session, music_dir: Path) -> None:
    folder = _tree(music_dir / "busy")
    user = _user(db)
    root = library_roots.create_root(db, actor=user, name="Busy", path=str(folder), read_only=True, managed=False,
                                     enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
    manual, _ = scanner.request_scan(db, root_id=root.id, kind="incremental", trigger="manual", enqueue=False)
    db.commit()
    job = _approved(db, user, _source(db, user, folder))
    engine.run(job.id, worker_id="w")
    db.expire_all()
    job = db.get(MigrationJob, job.id)
    assert job is not None and (job.state, job.waiting_for) == ("waiting", "resources")
    assert "another scan" in job.intent["waiting_detail"]
    assert db.scalar(select(func.count()).select_from(LibraryScan)) == 1  # not merged, not added
    with pytest.raises(adoption.ScanBusy):
        adoption.request_scan(db, job, root.id)
    db.rollback()
    # an unrelated request while the migration's scan is queued gets that scan (one scan per library)
    assert scanner.run_scan(manual.id, "w") == "completed"
    engine.wake(db, job)
    db.commit()
    engine.run(job.id, worker_id="w")
    db.expire_all()
    mine = db.scalar(select(LibraryScan).where(LibraryScan.migration_job_id == job.id))
    assert mine is not None and mine.state == "queued"
    again, created = scanner.request_scan(
        db, root_id=root.id, kind="incremental", trigger="manual", enqueue=False
    )
    assert (again.id, created) == (mine.id, False)
    db.rollback()
    assert _drive(db, job.id).state == "completed"


# --- moves and renames ----------------------------------------------------------------------------------------------


def test_a_moved_file_keeps_its_row_and_user_data(admin: ApiClient, db: Session, music_dir: Path) -> None:
    folder = _tree(music_dir / "lib")
    user = _user(db)
    job = _drive(db, _approved(db, user, _source(db, user, folder)).id)
    assert job.state == "completed"
    [root] = _roots(db)
    moved = next(a for a in _files(db, root.id) if a.relative_path.endswith("01 One.mp3"))
    track_id, file_id = moved.track_id, moved.id
    assert track_id is not None
    db.add(Favorite(user_id=user.id, entity_type="track", entity_id=track_id))
    db.commit()
    (folder / "Moved").mkdir()
    os.replace(folder / "Artist A" / "Album" / "01 One.mp3", folder / "Moved" / "One (renamed).mp3")
    scan, _ = scanner.request_scan(db, root_id=root.id, kind="incremental", trigger="manual", enqueue=False)
    db.commit()
    assert scanner.run_scan(scan.id, "w") == "completed"
    db.expire_all()
    done = db.get(LibraryScan, scan.id)
    assert done is not None and (done.files_moved, done.files_added, done.files_missing) == (1, 0, 0)
    again = db.get(AudioFile, file_id)
    assert again is not None and (again.relative_path, again.track_id) == (
        "Moved/One (renamed).mp3",
        track_id,
    )
    assert db.get(Favorite, (user.id, "track", track_id)) is not None
    assert len(_files(db, root.id)) == 3


def test_ambiguous_moves_are_left_alone(admin: ApiClient, db: Session, music_dir: Path) -> None:
    folder = music_dir / "twins"
    make_mp3(folder / "a.mp3", title="Same", artist="Twin", album="Album")
    shutil.copyfile(folder / "a.mp3", folder / "b.mp3")
    user = _user(db)
    root = library_roots.create_root(db, actor=user, name="Twins", path=str(folder), read_only=True, managed=False,
                                     enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
    first, _ = scanner.request_scan(db, root_id=root.id, kind="full", trigger="manual", enqueue=False)
    db.commit()
    assert scanner.run_scan(first.id, "w") == "completed"
    old = {a.id for a in _files(db, root.id)}
    os.replace(folder / "a.mp3", folder / "c.mp3")
    os.replace(folder / "b.mp3", folder / "d.mp3")
    scan, _ = scanner.request_scan(db, root_id=root.id, kind="incremental", trigger="manual", enqueue=False)
    db.commit()
    assert scanner.run_scan(scan.id, "w") == "completed"
    db.expire_all()
    done = db.get(LibraryScan, scan.id)
    assert done is not None and (done.files_moved, done.files_added, done.files_missing) == (0, 2, 2)
    rows = _files(db, root.id)
    assert {a.id for a in rows if a.status == "missing"} == old
    assert {a.relative_path for a in rows if a.status == "present"} == {"c.mp3", "d.mp3"}


# --- copies through Sonara Storage ----------------------------------------------------------------------------------


def _copy_options(disk: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"location_id": disk["id"], **extra}


def test_copy_goes_through_a_verified_storage_job_and_rolls_back_without_touching_the_source(
    admin: ApiClient, db: Session, music_dir: Path, disk: dict[str, Any]
) -> None:
    folder = _tree(music_dir / "copyme")
    before = _snapshot(folder)
    user = _user(db)
    job = _preview(db, _job(db, user, _source(db, user, folder), mode="copy", options=_copy_options(disk)))
    storage = job.preview["categories"]["media"]["details"]["storage"]
    size = sum((folder / s[0]).stat().st_size for s in SONGS)
    assert (storage["local_bytes"], storage["cloud_bytes"], storage["transfer_bytes"]) == (size, 0, size)
    assert storage["requests"] == 3 + 2 * 3 and storage["cost"] is None  # one write and two checks per file
    [quota] = storage["quotas"]
    assert (quota["location_id"], quota["needed"], quota["files"], quota["ok"]) == (disk["id"], size, 3, True)
    assert not job.preview["destructive"]
    _approve(db, job, user)
    job = _drive(db, job.id)
    assert job.state == "completed", (job.state, job.error, job.waiting_for, job.intent)
    assert _snapshot(folder) == before  # the originals stay exactly as they were
    [sjob] = _storage_jobs(db, job)
    assert (sjob.state, sjob.items_done, sjob.delete_source, sjob.verify) == (
        "completed",
        3,
        False,
        "checksum",
    )
    assert sjob.origin == {"migration_job_id": str(job.id), "migration_source_id": str(job.source_id)}
    adopted = next(r for r in _roots(db) if r.path == str(folder.resolve()))
    destination_root = db.scalar(
        select(LibraryRoot).where(LibraryRoot.storage_location_id == uuid.UUID(disk["id"]))
    )
    assert destination_root is not None and adopted.read_only
    copied = _files(db, destination_root.id)
    assert len(copied) == 3 and not _files(db, adopted.id)  # Sonara plays the verified copies now
    for audio in copied:
        assert (disk["path"] / audio.relative_path).read_bytes() == (
            folder / audio.relative_path
        ).read_bytes()
    kept = list(
        db.scalars(
            select(MediaAssetLocation).where(MediaAssetLocation.location_id == adopted.storage_location_id)
        )
    )
    assert len(kept) == 3 and {k.role for k in kept} == {"secondary"}  # the originals, recorded as copies
    entry = db.scalar(
        select(MigrationJournalEntry).where(MigrationJournalEntry.target_table == "storage_migration_jobs")
    )
    assert entry is not None and entry.storage_job_id == sjob.id and entry.op == "created"
    verify = db.scalar(select(MigrationJobStage).where(MigrationJobStage.stage == "verify"))
    assert verify is not None and verify.counters["matched"] == 3

    # rollback: the preview says what happens; then the copies go, the files come back, the library is removed
    entries = journal.entries(db, job.id)
    dry = media._rollback(db, job, entries, True)
    assert entry.id in dry.reverted and any("go back where they were" in n for n in dry.notes)
    assert (
        db.scalar(select(StorageMigrationJob.state).where(StorageMigrationJob.id == sjob.id)) == "completed"
    )
    outcome = media._rollback(db, job, entries, False)
    root_entry = next(e for e in entries if e.target_table == "library_roots")
    assert root_entry.id in outcome.kept_referenced and any("once Sonara Storage" in n for n in outcome.notes)
    journal.mark_reverted(db, outcome.reverted, "reverted")
    journal.mark_reverted(db, outcome.kept_referenced, "kept_referenced")
    db.commit()
    assert storage_migration.run_rollback(sjob.id) == "rolled_back"
    db.expire_all()
    rolled = db.get(StorageMigrationJob, sjob.id)
    assert rolled is not None
    media.on_storage_job_finished(db, rolled)  # what storage.jobs.common.finish calls once wired (merge seam)
    db.commit()
    assert db.get(LibraryRoot, adopted.id) is None
    db.expire_all()
    assert db.get(MigrationJournalEntry, root_entry.id).revert_state == "reverted"  # type: ignore[union-attr]
    assert not list(disk["path"].rglob("*.mp3"))  # the copies Sonara made are gone
    assert _snapshot(folder) == before  # the source never changed


def test_move_needs_authorization_and_a_writable_source(
    admin: ApiClient, db: Session, music_dir: Path, disk: dict[str, Any]
) -> None:
    folder = _tree(music_dir / "moveme")
    before = _snapshot(folder)
    user = _user(db)
    source = _source(db, user, folder)
    job = _preview(db, _job(db, user, source, mode="move", options=_copy_options(disk)))
    line = job.preview["categories"]["media"]
    assert any("authorize" in w for w in line["warnings"]) and not job.preview["destructive"]
    _approve(db, job, user)
    job = _drive(db, job.id)
    assert job.state == "completed_with_errors" and _roots(db) == [] and not _storage_jobs(db, job)
    assert _snapshot(folder) == before

    # authorized: a destructive step the approval must confirm
    job = _preview(db, _job(db, user, source, mode="move", options=_copy_options(disk, authorize_move=True)))
    [step] = job.preview["destructive"]
    assert (step["op"], step["count"], step["category"]) == ("delete_source_files", 3, "media")
    with pytest.raises(ValidationFailed):
        engine.approve(db, job, user, preview_fingerprint=job.preview_fingerprint)
    db.rollback()
    engine.cancel(db, job, user)
    db.commit()

    # a read-only library is never a move's source, authorized or not: nothing copied, nothing deleted
    library_roots.create_root(db, actor=user, name="Shared", path=str(folder), read_only=True, managed=False,
                              enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
    db.commit()
    job = _preview(db, _job(db, user, source, mode="move", options=_copy_options(disk, authorize_move=True)))
    _approve(db, job, user, confirm_destructive=True)
    job = _drive(db, job.id)
    apply_row = db.scalar(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id,
                                                          MigrationJobStage.stage == "apply"))  # fmt: skip
    assert job.state == "completed_with_errors" and apply_row is not None
    assert "read-only" in apply_row.failures[0]["reason"] and not _storage_jobs(db, job)
    assert _snapshot(folder) == before


def test_request_transfer_refuses_moves_it_may_not_make(admin: ApiClient, db: Session, music_dir: Path,
                                                        disk: dict[str, Any]) -> None:  # fmt: skip
    folder = _tree(music_dir / "guarded")
    user = _user(db)
    job = _drive(db, _approved(db, user, _source(db, user, folder)).id)
    assert job.state == "completed"
    [root] = _roots(db)
    ids = [a.id for a in _files(db, root.id)]
    stage = db.scalar(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id,
                                                      MigrationJobStage.stage == "media"))  # fmt: skip
    assert stage is not None
    source = db.get(MigrationSource, job.source_id)
    adapter = sources.adapter_of(db, source)  # type: ignore[arg-type]
    ctx = engine.StageContext(
        db=db,
        job=job,
        stage=stage,
        source=source,
        plan=None,
        adapter=adapter,  # type: ignore[arg-type]
        adapter_ctx=sources.context(db, source),
        category="media",  # type: ignore[arg-type]
        options={"options": {}},
        scope=engine.UserScope("", user.id),
        settings=None,
    )  # type: ignore[arg-type]
    with pytest.raises(Conflict) as caught:
        media.request_transfer(ctx, mode="move", location_id=uuid.UUID(disk["id"]), audio_file_ids=ids)
    assert caught.value.details == {"reason": "move_not_authorized"}
    ctx.options = {"options": {"authorize_move": True}}
    with pytest.raises(Conflict) as caught:
        media.request_transfer(ctx, mode="move", location_id=uuid.UUID(disk["id"]), audio_file_ids=ids)
    assert caught.value.details == {"reason": "read_only_root"}
    db.rollback()
    assert not _storage_jobs(db, job)


def test_a_paused_transfer_resumes_without_copying_twice(
    admin: ApiClient, db: Session, music_dir: Path, disk: dict[str, Any]
) -> None:
    folder = _tree(music_dir / "resume")
    user = _user(db)
    job = _approved(db, user, _source(db, user, folder), mode="copy", options=_copy_options(disk))
    job = _drive(db, job.id, storage=False)
    assert (job.state, job.waiting_for) == ("waiting", "storage")
    [sjob] = _storage_jobs(db, job)
    common.pause(db, sjob, actor=None)
    db.commit()
    engine.wake(db, job)
    db.commit()
    job = _drive(db, job.id, storage=False)
    assert (job.state, job.waiting_for) == ("waiting", "storage") and "paused" in job.intent["waiting_detail"]
    db.expire_all()
    paused = db.get(StorageMigrationJob, sjob.id)
    assert paused is not None
    common.resume(db, paused, actor=None)
    db.commit()
    job = _drive(db, job.id)
    assert job.state == "completed"
    [again] = _storage_jobs(db, job)  # the same storage job carried on: nothing was planned or copied twice
    assert (again.id, again.items_total, again.items_done) == (sjob.id, 3, 3)


def test_a_restricted_destination_waits_for_the_budget_and_a_full_one_for_quota(
    admin: ApiClient, db: Session, music_dir: Path, disk: dict[str, Any]
) -> None:
    folder = _tree(music_dir / "limits")
    user = _user(db)
    source = _source(db, user, folder)
    location = db.get(StorageLocation, uuid.UUID(disk["id"]))
    assert location is not None
    location.quota_bytes, location.used_bytes = 10, 0
    db.commit()
    job = _preview(db, _job(db, user, source, mode="copy", options=_copy_options(disk)))
    assert any("free" in w for w in job.preview["categories"]["media"]["warnings"])
    with pytest.raises(Conflict) as refused:
        engine.approve(db, job, user, preview_fingerprint=job.preview_fingerprint)
    assert refused.value.details["reason"] == "approval_refused"
    assert any("free" in p for p in refused.value.details["problems"])
    db.rollback()
    engine.cancel(db, job, user)
    location = db.get(StorageLocation, uuid.UUID(disk["id"]))
    assert location is not None
    location.quota_bytes = None
    location.background_restricted, location.restricted_reason = True, "a test limit"
    db.commit()
    job = _approved(db, user, source, mode="copy", options=_copy_options(disk))
    job = _drive(db, job.id)
    assert (job.state, job.waiting_for) == ("waiting", "budget") and "a test limit" in job.intent[
        "waiting_detail"
    ]
    assert not _storage_jobs(db, job)
    assert "Migration waiting for a limit" in [n.title for n in db.scalars(select(Notification))]
    location = db.get(StorageLocation, uuid.UUID(disk["id"]))
    assert location is not None
    location.background_restricted, location.quota_bytes = False, 10  # lifted, but now there's no room
    db.commit()
    engine.wake(db, job)
    db.commit()
    job = _drive(db, job.id)
    assert (job.state, job.waiting_for) == ("waiting", "quota") and not _storage_jobs(db, job)
    location = db.get(StorageLocation, uuid.UUID(disk["id"]))
    assert location is not None
    location.quota_bytes = None
    db.commit()
    engine.wake(db, job)
    db.commit()
    assert _drive(db, job.id).state == "completed"


def test_cloud_estimates_carry_the_cost_notice(admin: ApiClient, db: Session, music_dir: Path, moto_s3: str,
                                               disk: dict[str, Any]) -> None:  # fmt: skip
    folder = _tree(music_dir / "tocloud")
    user = _user(db)
    cloud = s3_location(admin, moto_s3)["location"]
    location = db.get(StorageLocation, uuid.UUID(cloud["id"]))
    assert location is not None
    location.pricing = {"currency": "USD", "per_gb_ingress": 0.0, "per_1k_class_a": 0.005, "per_1k_class_b": 0.0004,
                        "per_gb_month": 0.023}  # fmt: skip
    db.commit()
    source = _source(db, user, folder)
    job = _preview(db, _job(db, user, source, mode="cloud", options={"location_id": cloud["id"]}))
    storage = job.preview["categories"]["media"]["details"]["storage"]
    size = sum((folder / s[0]).stat().st_size for s in SONGS)
    assert (storage["cloud_bytes"], storage["local_bytes"], storage["transfer_bytes"]) == (size, 0, size)
    assert storage["cost_notice"] == storage_migration.COST_NOTICE
    cost = storage["cost"]
    assert cost["notice"] == storage_migration.COST_NOTICE and cost["estimated"] is True
    assert (cost["currency"], cost["requests_class_a"], cost["requests_class_b"]) == ("USD", 3, 6)
    assert storage["requests"] == 9 and cost["one_time"] > 0
    # cloud mode needs a cloud destination; a folder location is refused with a reason
    engine.cancel(db, job, user)
    db.commit()
    other = _preview(db, _job(db, user, source, mode="cloud", options={"location_id": disk["id"]}))
    assert any(
        "cloud mode copies to a cloud location" in w for w in other.preview["categories"]["media"]["warnings"]
    )
    assert other.preview["categories"]["media"]["details"]["storage"]["quotas"] == []


# --- a media server's own paths, mapped to Sonara's libraries -------------------------------------------------------


class _MediaServer(BaseAdapter):
    """A server source that reports Windows paths (as Plex or Jellyfin on a Windows host would)."""

    id: ClassVar[str] = "test_media_server"
    name: ClassVar[str] = "Test media server"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    categories: ClassVar[dict[str, Support]] = {"media": Support("full")}
    media: ClassVar[Media] = "paths"
    files: ClassVar[list[str]] = []

    def test(self, ctx: AdapterContext) -> Any:
        from sonara.services.migrate.adapters.base import ConnectionResult

        return ConnectionResult(ok=True, version="1.0")

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]:
        return [LibraryRecord(source_id="1", name="Music", kind="artist", paths=["D:\\Media\\Music"])]

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        tracks = [TrackRecord(source_id=str(n), title=f"T{n}", path=p) for n, p in enumerate(self.files)]
        yield Page(records=[*self.discover_libraries(ctx), *tracks])


@pytest.fixture
def media_server() -> Iterator[type[_MediaServer]]:
    registry.register(_MediaServer())
    try:
        yield _MediaServer
    finally:
        registry.unregister("test_media_server")
        _MediaServer.files = []


def test_a_media_servers_paths_are_mapped_linked_and_reviewed(
    admin: ApiClient, db: Session, music_dir: Path, media_server: type[_MediaServer]
) -> None:
    folder = _tree(music_dir / "served")
    user = _user(db)
    root = library_roots.create_root(db, actor=user, name="Served", path=str(folder), read_only=True, managed=False,
                                     enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
    media_server.files = ["D:\\Media\\Music\\Artist A\\Album\\01 One.mp3",
                          "d:\\media\\music\\ARTIST B\\single.mp3",  # another spelling of the same file
                          "E:\\Elsewhere\\x.mp3",  # no mapping covers it
                          "D:\\Media\\..\\..\\..\\Windows\\secret.mp3"]  # climbs above the drive  # fmt: skip
    source = _source(db, user, adapter="test_media_server")
    sources.set_path_mappings(db, user, source, [{"source_prefix": "D:\\Media\\Music", "style": "windows",
                                                   "case_insensitive": True, "library_root_id": str(root.id)}])  # fmt: skip
    db.commit()
    checked = admin.post(f"{API}/migration/sources/{source.id}/path-mappings/validate").json()
    assert (checked["sampled"], checked["unmapped"], checked["refused"]) == (4, 2, 1)
    assert checked["missing"] == 0 and checked["mapped"] == 2  # on disk, not catalogued yet
    job = _approved(db, user, source)
    paths_line = job.preview["categories"]["media"]["details"]["paths"]
    assert paths_line["sampled"] == 4
    job = _drive(db, job.id)
    assert job.state == "completed_with_errors" or job.state == "completed", job.error
    scan = db.scalar(select(LibraryScan).where(LibraryScan.migration_job_id == job.id))
    assert scan is not None and scan.sub_path is None and scan.state == "completed"
    files = {a.relative_path: a.id for a in _files(db, root.id)}
    links = {m.source_entity_id: m for m in db.scalars(select(MigrationSourceMapping).where(
        MigrationSourceMapping.entity_type == "file"))}  # fmt: skip
    assert links[media_server.files[0]].dest_id == files["Artist A/Album/01 One.mp3"]
    assert links[media_server.files[1]].dest_id == files["Artist B/Single.mp3"]
    assert links[media_server.files[1]].state == "exact"
    assert links[media_server.files[2]].state == "review" and links[media_server.files[3]].state == "review"
    items = list(db.scalars(select(MigrationReviewItem).where(MigrationReviewItem.kind == "unresolved_path")))
    assert sorted(i.payload["reason"] for i in items) == ["refused", "unmapped"]
    assert {i.payload["file"] for i in items} == {"Elsewhere/x.mp3", "Media/Windows/secret.mp3"}  # tails only
    assert all("E:" not in str(i.payload) and "D:" not in str(i.payload) for i in items)  # never whole paths
    assert [(e.op, e.target_id) for e in journal.entries(db, job.id)] == [("linked", str(root.id))]
    # rollback keeps a library the job only reused
    outcome = media._rollback(db, job, journal.entries(db, job.id), False)
    assert len(outcome.reverted) == 1 and db.get(LibraryRoot, root.id) is not None


def test_path_mapping_suggestions(admin: ApiClient, db: Session, music_dir: Path,
                                  media_server: type[_MediaServer]) -> None:  # fmt: skip
    user = _user(db)
    folder = music_dir / "Media" / "Music"
    folder.mkdir(parents=True)
    root = library_roots.create_root(db, actor=user, name="Music", path=str(folder), read_only=True, managed=False,
                                     enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
    source = _source(db, user, adapter="test_media_server")
    r = admin.get(f"{API}/migration/sources/{source.id}/path-mappings/suggestions")
    assert r.status_code == 200, r.text
    [item] = r.json()["items"]
    assert (item["source_prefix"], item["style"], item["case_insensitive"]) == (
        "D:\\Media\\Music",
        "windows",
        True,
    )
    assert item["library_root_id"] == str(root.id) and "Media/Music" in item["reason"]
    assert r.json()["folders"] == 1 and r.json()["survey"] is None
    sources.set_path_mappings(db, user, source, [{"source_prefix": item["source_prefix"], "style": "windows",
                                                   "library_root_id": str(root.id), "case_insensitive": True}])  # fmt: skip
    db.commit()
    assert admin.get(f"{API}/migration/sources/{source.id}/path-mappings/suggestions").json()["items"] == []
    assert db.scalar(select(func.count()).select_from(MigrationPathMapping)) == 1


def test_routes_need_their_permissions(
    admin: ApiClient, db: Session, client: TestClient, music_dir: Path
) -> None:
    folder = _tree(music_dir / "perm")
    user = _user(db)
    job = _drive(db, _approved(db, user, _source(db, user, folder)).id)
    r = admin.post(f"{API}/users", json={"username": "listener", "password": "listener-password-1",
                                         "display_name": "Listener", "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    from tests.helpers import login

    other = TestClient(client.app, base_url="http://testserver")
    other.__enter__()
    listener = login(other, "listener", "listener-password-1")
    assert listener.get(f"{API}/migration/jobs/{job.id}/media").status_code in (403, 404)
    assert listener.post(f"{API}/migration/jobs/{job.id}/media/replicate").status_code == 403
    assert (
        listener.get(f"{API}/migration/sources/{job.source_id}/path-mappings/suggestions").status_code == 403
    )
    # a job that hasn't finished can't have its replication approved
    running = _job(db, user, _source(db, user, folder / "Artist A"))
    assert admin.post(f"{API}/migration/jobs/{running.id}/media/replicate").status_code == 409


# --- an S3 location adopted as a read-only remote library -----------------------------------------------------------


def test_an_s3_location_is_adopted_read_only_and_its_objects_linked(
    admin: ApiClient, db: Session, music_dir: Path, moto_s3: str
) -> None:
    made = s3_location(admin, moto_s3)
    client = s3_client(moto_s3)
    for relative, title, artist in SONGS:
        local = make_mp3(music_dir / "up" / relative, title=title, artist=artist, album="Album")
        client.put_object(Bucket=made["bucket"], Key=relative, Body=Path(local).read_bytes())
    user = _user(db)
    location_id = uuid.UUID(made["location"]["id"])
    source = _source(db, user, adapter="s3", storage_location_id=location_id)
    assert [lib["source_id"] for lib in sources.libraries(db, user, source)] == [".", "Artist A", "Artist B"]
    job = _preview(db, _job(db, user, source, storage=True))
    assert job.preview["categories"]["media"]["records"] == 3
    assert job.preview["categories"]["storage"]["records"] == 3
    _approve(db, job, user)
    job = _drive(db, job.id)
    assert job.state == "completed", (job.state, job.error, job.waiting_for, job.intent)
    root = db.scalar(select(LibraryRoot).where(LibraryRoot.storage_location_id == location_id))
    assert root is not None and root.read_only and root.path == f"storage://{location_id}"
    assert sorted(a.relative_path for a in _files(db, root.id)) == sorted(s[0] for s in SONGS)
    keys = {m.source_entity_id for m in db.scalars(select(MigrationSourceMapping).where(
        MigrationSourceMapping.entity_type == "file", MigrationSourceMapping.state == "exact"))}  # fmt: skip
    assert keys == {s[0] for s in SONGS}
    storage_apply = db.scalar(select(MigrationJobStage).where(MigrationJobStage.category == "storage",
                                                              MigrationJobStage.stage == "apply"))  # fmt: skip
    assert storage_apply is not None
    listed = client.list_objects_v2(Bucket=made["bucket"])
    assert sorted(o["Key"] for o in listed["Contents"]) == sorted(
        s[0] for s in SONGS
    )  # nothing written there


def test_folder_sources_say_why_they_cannot_be_read(admin: ApiClient, db: Session, music_dir: Path,
                                                    tmp_path: Path) -> None:  # fmt: skip
    user = _user(db)
    gone = sources.create(db, user, adapter="filesystem", settings_={"path": str(music_dir / "unmounted")})
    result = sources.test(db, user, gone)
    assert (
        not result.ok
        and "Is the share mounted?" in (result.detail or "")
        and "never mounts" in (result.detail or "")
    )
    report = sources.capabilities(db, user, gone, refresh=True)
    assert report.categories["media"].level == "needs_setup"
    outside = sources.create(db, user, adapter="filesystem", settings_={"path": str(tmp_path)})
    assert not sources.test(db, user, outside).ok
    unset = sources.create(db, user, adapter="filesystem")
    assert "Choose the folder" in (sources.test(db, user, unset).detail or "")
    db.rollback()


def test_migration_0078_counts_moves_on_existing_scans(
    admin: ApiClient, db: Session, music_dir: Path
) -> None:
    from alembic import command
    from sqlalchemy import text

    from sonara.db.migrations import alembic_config, upgrade_to_head
    from sonara.db.session import get_engine

    folder = _tree(music_dir / "old")
    user = _user(db)
    root = library_roots.create_root(db, actor=user, name="Old", path=str(folder), read_only=True, managed=False,
                                     enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
    scanner.request_scan(db, root_id=root.id, kind="full", trigger="manual", enqueue=False)
    db.commit()
    db.close()

    def columns() -> set[str]:
        with get_engine().connect() as conn:
            return set(conn.execute(text("SELECT column_name FROM information_schema.columns "
                                         "WHERE table_name = 'library_scans'")).scalars())  # fmt: skip

    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0077")
    try:
        assert "files_moved" not in columns()
        with get_engine().connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM library_scans")).scalar() == 1  # the scan stays
    finally:
        upgrade_to_head()
    assert "files_moved" in columns()
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT files_moved FROM library_scans")).scalar() == 0
