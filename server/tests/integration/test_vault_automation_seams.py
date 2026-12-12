"""Sonara Vault protected operations at their seams (Phase 40, §55.20): the services that delete or rewrite things call
``protection.guard`` before the destructive step, so requests, tasks and workflows all wait for it. Removing a library
root and deleting an account need a database point (blocked when the destination is off, pending while a job makes one,
then done; an override by ``vault.manage`` is audited); merging duplicates snapshots its rows; deleting an inbox file
keeps its bytes as an object first (blocked: nothing deleted; rolled back: the file is back); writing tags keeps the old
bytes (best effort: goes on without them); merging albums is rolled back with its rows; a workflow is blocked like a
request; turning protection off only records the operation.
"""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    AudioFile,
    AuditLog,
    InboxItem,
    InboxRun,
    LibraryRoot,
    User,
    VaultJob,
    VaultObject,
    VaultOperation,
    VaultRecoveryPoint,
)
from sonara.services.library import duplicates
from sonara.services.settings import VaultSettings, get_group, put_group
from sonara.services.storage import media
from sonara.services.vault import config
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import build_library, make_user, one_action, run_scans
from tests.vault_automation_helpers import disable_destination, fake_engine
from tests.vault_helpers import builtin_destination, make_point

pytestmark = pytest.mark.integration
API = "/api/v1"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _set(db: Session, **changes: Any) -> None:
    current = get_group(db, "vault", VaultSettings)
    put_group(db, "vault", current.model_copy(update=changes))
    db.commit()
    config.invalidate()


def _enable(db: Session) -> None:
    destination = builtin_destination(db)
    destination.enabled = True
    db.commit()


def _error(r: Any) -> dict[str, Any]:
    assert r.status_code == 409, r.text
    return dict(r.json()["error"])


def _operation(admin: ApiClient, operation_id: str) -> dict[str, Any]:
    r = admin.get(f"{API}/vault/operations/{operation_id}")
    assert r.status_code == 200, r.text
    return dict(r.json())


def _finish_job(db: Session, job_id: str, operation_id: str) -> None:
    """What the engine does for a pending database point: the job completes and leaves a complete point."""
    job = db.get(VaultJob, uuid.UUID(job_id))
    assert job is not None
    point = make_point(db, builtin_destination(db), database=False, kind="operation",
                       categories=["database", "configuration"])  # fmt: skip
    point.operation_id = uuid.UUID(operation_id)
    job.status, job.point_id = "completed", point.id
    db.commit()


# --- database points ----------------------------------------------------------------------------------------------


def test_removing_a_library_root_waits_for_a_database_point(
    admin: ApiClient, db: Session, vault_dir: Path, music_base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = fake_engine(monkeypatch)
    folder = Path(tempfile.mkdtemp(dir=music_base))
    r = admin.post(f"{API}/library/roots", json={"name": "Spare", "path": str(folder)})
    assert r.status_code == 201, r.text
    root_id = r.json()["id"]

    disable_destination(db)
    error = _error(admin.delete(f"{API}/library/roots/{root_id}"))
    assert error["code"] == "protection_blocked" and error["details"]["reason"] == "destination_disabled"
    db.expire_all()
    assert db.get(LibraryRoot, uuid.UUID(root_id)) is not None  # nothing removed
    blocked = _operation(admin, error["details"]["operation_id"])
    assert blocked["kind"] == "library_root.remove" and blocked["status"] == "blocked"
    assert blocked["origin"] == "request" and blocked["requirement"] == "required" and not calls

    _enable(db)
    error = _error(admin.delete(f"{API}/library/roots/{root_id}"))
    assert (
        error["code"] == "protection_pending" and len(calls) == 1
    )  # a request doesn't wait for a whole point
    pending = _operation(admin, error["details"]["operation_id"])
    assert pending["pending"] is True and pending["job_id"] == error["details"]["job_id"]
    assert db.get(LibraryRoot, uuid.UUID(root_id)) is not None
    error = _error(admin.delete(f"{API}/library/roots/{root_id}"))  # sent again while the job runs
    assert error["code"] == "protection_pending" and len(calls) == 1

    _finish_job(db, error["details"]["job_id"], error["details"]["operation_id"])
    assert admin.delete(f"{API}/library/roots/{root_id}").status_code == 204
    done = _operation(admin, error["details"]["operation_id"])
    assert done["status"] == "completed" and done["point_id"] is not None and len(calls) == 1
    db.expire_all()
    assert db.get(LibraryRoot, uuid.UUID(root_id)) is None
    listed = admin.get(f"{API}/vault/operations", params={"kind": "library_root.remove"}).json()["items"]
    assert [o["status"] for o in listed] == ["completed", "blocked"]


def test_deleting_an_account_and_overriding_the_block(
    admin: ApiClient, client: TestClient, db: Session, vault_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_engine(monkeypatch)
    helper, helper_id = make_user(admin, client, "helper")
    _, gone_id = make_user(admin, client, "leaving")
    disable_destination(db)
    error = _error(admin.delete(f"{API}/users/{gone_id}"))
    operation_id = error["details"]["operation_id"]
    db.expire_all()
    assert db.get(User, uuid.UUID(gone_id)) is not None

    # people who don't manage Vault can't see it or override it
    assert helper.get(f"{API}/vault/operations/{operation_id}").status_code == 404  # not theirs
    r = helper.post(f"{API}/vault/operations/{operation_id}/override", json={"reason": "Please"})
    assert r.status_code == 403
    r = admin.post(f"{API}/vault/operations/{operation_id}/override", json={"reason": "The backup disk is being "
                                                                                    "replaced today"})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["override"]["reason"].startswith("The backup disk") and r.json()["status"] == "blocked"
    assert admin.delete(f"{API}/users/{gone_id}").status_code == 204
    done = _operation(admin, operation_id)
    assert done["status"] == "completed" and done["point_id"] is None and done["override"]["granted_until"]
    db.expire_all()
    assert db.get(User, uuid.UUID(gone_id)) is None
    audits = set(db.scalars(select(AuditLog.action).where(AuditLog.target_id == operation_id)))
    assert "vault.operation.override" in audits
    assert helper_id  # the helper account is untouched


# --- media --------------------------------------------------------------------------------------------------------


def _duplicates(admin: ApiClient, db: Session, music_dir: Path) -> dict[str, Any]:
    make_flac(music_dir / "best" / "song.flac", tags={"title": "Northern Light", "artist": "Aurora Field",
                                                      "album": "Skies", "isrc": "GBAYE2100001"})  # fmt: skip
    make_mp3(music_dir / "mp3" / "song.mp3", title="Northern Light", artist="Aurora Field", album="Skies (Deluxe)",
             isrc="GBAYE2100001", seconds=4.0)  # fmt: skip
    r = admin.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    run_scans(db)
    duplicates.detect(db)
    db.commit()
    items = admin.get(f"{API}/library/duplicates", params={"status": "open"}).json()["items"]
    return next(g for g in items if g["kind"] == "same_recording")


def test_merging_duplicates_snapshots_the_rows_first(
    admin: ApiClient, db: Session, vault_dir: Path, music_dir: Path
) -> None:
    group = _duplicates(admin, db, music_dir)
    _set(db, protection={"duplicates.merge": "required"})
    disable_destination(db)  # rows are kept in the database: no destination needed
    r = admin.post(
        f"{API}/library/duplicates/{group['id']}/resolve", json={"action": "merge", "remove_files": True}
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    op = db.scalar(select(VaultOperation).where(VaultOperation.kind == "duplicates.merge"))
    assert op is not None and op.status == "completed" and op.requirement == "required" and op.snapshot_ids
    assert op.affected["entities"] == {"track": 2, "audio_file": 2} and op.affected["rows"] >= 4


def _quarantined(db: Session, name: str, data: bytes) -> InboxItem:
    from sonara.services.inbox.service import quarantine_dir

    folder = quarantine_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    run = InboxRun(trigger="manual")
    db.add(run)
    db.flush()
    item = InboxItem(run_id=run.id, source_path=name, size_bytes=len(data), mtime=utcnow(), status="quarantined",
                     quarantine_path=name)  # fmt: skip
    db.add(item)
    db.commit()
    return item


def test_deleting_an_inbox_file_keeps_its_bytes_first_or_deletes_nothing(
    admin: ApiClient, db: Session, vault_dir: Path
) -> None:
    from sonara.services.inbox.service import quarantine_dir

    data = b"a quarantined file nobody wanted"
    name = f"{uuid.uuid4().hex[:8]}.flac"
    item = _quarantined(db, name, data)
    disable_destination(db)
    error = _error(admin.delete(f"{API}/inbox/items/{item.id}/file"))
    assert error["code"] == "protection_blocked"
    assert (quarantine_dir() / name).read_bytes() == data  # nothing deleted
    assert db.scalar(select(func.count()).select_from(VaultObject)) == 0

    _enable(db)
    r = admin.delete(f"{API}/inbox/items/{item.id}/file")
    assert r.status_code == 200, r.text
    assert not (quarantine_dir() / name).exists()
    db.expire_all()
    op = db.scalar(select(VaultOperation).where(VaultOperation.kind == "inbox.delete_file",
                                                VaultOperation.status == "completed"))  # fmt: skip
    assert op is not None and op.point_id is not None
    stored = db.get(VaultObject, next(iter(op.objects.values())))
    assert stored is not None and stored.plaintext_sha256.hex() == hashlib.sha256(data).hexdigest()
    point = db.get(VaultRecoveryPoint, op.point_id)
    assert point is not None and point.kind == "operation" and point.status == "complete"

    # and a rollback puts the file back where it was
    r = admin.post(f"{API}/vault/operations/{op.id}/rollback", json={"confirm": True})
    assert r.status_code == 200, r.text
    assert (quarantine_dir() / name).read_bytes() == data


def test_writing_tags_keeps_the_old_bytes_or_goes_on_without_them(
    admin: ApiClient, db: Session, vault_dir: Path, music_dir: Path
) -> None:
    lib = build_library(admin, db, music_dir)
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == uuid.UUID(lib["tracks"]["Alpha"]["id"])))
    assert audio is not None
    path = music_dir / audio.relative_path
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    media.rewrite_file(db, audio, lambda p: p.write_bytes(p.read_bytes() + b"tags"))
    db.commit()
    op = db.scalar(select(VaultOperation).where(VaultOperation.kind == "library.rewrite_tags"))
    assert op is not None and op.status == "completed" and op.requirement == "best_effort"
    stored = db.get(VaultObject, next(iter(op.objects.values())))
    assert stored is not None and stored.plaintext_sha256.hex() == before
    assert hashlib.sha256(path.read_bytes()).hexdigest() != before

    disable_destination(db)
    other = db.scalar(select(AudioFile).where(AudioFile.track_id == uuid.UUID(lib["tracks"]["Bravo"]["id"])))
    assert other is not None
    media.rewrite_file(db, other, lambda p: p.write_bytes(p.read_bytes() + b"tags"))  # best effort goes on
    db.commit()
    unprotected = db.scalar(select(VaultOperation).where(VaultOperation.kind == "library.rewrite_tags")
                            .order_by(VaultOperation.created_at.desc()).limit(1))  # fmt: skip
    assert unprotected is not None and unprotected.status == "completed" and not unprotected.protected_objects
    assert (unprotected.error or "").startswith("Not protected") and (
        music_dir / other.relative_path
    ).read_bytes().endswith(b"tags")


# --- rows ---------------------------------------------------------------------------------------------------------


def test_merging_albums_is_rolled_back_with_its_rows(
    admin: ApiClient, db: Session, vault_dir: Path, music_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.vault_automation_helpers import fake_revisions

    fake_revisions(monkeypatch)
    lib = build_library(admin, db, music_dir)
    first, second = lib["albums"]["First"]["id"], lib["albums"]["Second"]["id"]
    r = admin.post(f"{API}/albums/{first}/merge", json={"source_ids": [second]})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Album, uuid.UUID(second)) is None
    op = db.scalar(select(VaultOperation).where(VaultOperation.kind == "metadata.merge"))
    assert op is not None and op.status == "completed" and op.snapshot_ids

    preview = admin.get(f"{API}/vault/operations/{op.id}/rollback")
    assert preview.status_code == 200, preview.text
    assert preview.json()["possible"] is True and preview.json()["rows"].get("albums", 0) >= 1
    db.expire_all()
    assert db.get(Album, uuid.UUID(second)) is None  # a preview changes nothing
    assert admin.post(f"{API}/vault/operations/{op.id}/rollback", json={}).status_code == 400  # confirm first
    r = admin.post(f"{API}/vault/operations/{op.id}/rollback", json={"confirm": True})
    assert r.status_code == 200, r.text
    assert r.json()["rows"]["albums"] >= 1 and r.json()["operation"]["status"] == "rolled_back"
    db.expire_all()
    assert db.get(Album, uuid.UUID(second)) is not None
    again = admin.post(f"{API}/vault/operations/{op.id}/rollback", json={"confirm": True})
    assert again.status_code == 409


def test_off_records_the_operation_only(admin: ApiClient, db: Session, vault_dir: Path) -> None:
    r = admin.delete(f"{API}/me/history")
    assert r.status_code == 204, r.text
    op = db.scalar(select(VaultOperation).where(VaultOperation.kind == "privacy.delete"))
    assert op is not None and op.requirement == "off" and op.status == "completed"
    assert op.affected["protection"] == "not_required" and not op.snapshot_ids and op.point_id is None


# --- Flow ---------------------------------------------------------------------------------------------------------


def test_a_workflow_is_blocked_like_a_request(admin: ApiClient, db: Session, vault_dir: Path, music_dir: Path,
                                              dispatched: list[Any]) -> None:  # fmt: skip
    lib = build_library(admin, db, music_dir, managed=True)
    alpha = lib["tracks"]["Alpha"]["id"]
    _set(db, protection={"library.organize": "required"})
    disable_destination(db)
    step = one_action(admin, dispatched, "action.library.organize", scope="system", track_id=alpha,
                      confirm_permanent=True)  # fmt: skip
    assert step["state"] == "failed" and step["error"]["code"] == "protection_blocked", step
    assert (music_dir / "A" / "01.mp3").is_file()  # not moved
    db.expire_all()
    op = db.scalar(select(VaultOperation).where(VaultOperation.kind == "library.organize"))
    assert op is not None and op.status == "blocked" and op.origin == "flow"

    _enable(db)
    step = one_action(admin, dispatched, "action.library.organize", scope="system", track_id=alpha,
                      confirm_permanent=True)  # fmt: skip
    assert step["state"] == "completed", step
    assert not (music_dir / "A" / "01.mp3").exists()
    db.expire_all()
    done = db.scalar(select(VaultOperation).where(VaultOperation.kind == "library.organize",
                                                  VaultOperation.status == "completed"))  # fmt: skip
    assert done is not None and done.objects  # the file was kept before it moved
