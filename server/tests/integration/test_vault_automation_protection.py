"""Sonara Vault protected operations (Phase 40, §55.20): requirements (default, setting, a policy that requires the
kind), operations recorded with nothing protected when off, rows captured and put back, files stored as objects in an
``operation`` point (and an object holding the same content reused, nothing uploaded twice), a database point reused
or made, blocked when the destination can't be used (nothing stored, alert, event, notification), best effort going
on, overrides (audited, never from Flow, granted on a blocked operation), large request sets protected by a job first
(``ProtectionPending``, then the same request succeeds), rollback of rows and files, and stale operations."""

from __future__ import annotations

import hashlib
import os
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Forbidden, ProtectionBlocked, ProtectionPending
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    AuditLog,
    Notification,
    Track,
    User,
    VaultAlert,
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultOperation,
    VaultPolicy,
    VaultPolicyAssignment,
    VaultRecoveryPoint,
    VaultSnapshot,
)
from sonara.services.settings import VaultSettings, get_group, put_group
from sonara.services.vault import config, protection
from tests.helpers import complete_setup
from tests.vault_automation_helpers import fake_engine
from tests.vault_helpers import builtin_destination, make_point, run_jobs_inline

pytestmark = pytest.mark.integration
API = "/api/v1"


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _set(db: Session, **changes: Any) -> None:
    current = get_group(db, "vault", VaultSettings)
    put_group(db, "vault", current.model_copy(update=changes))
    db.commit()
    config.invalidate()


def _quarantine_file(name: str, data: bytes) -> Path:
    folder = get_settings().resolved_quarantine_dir / "tests"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex[:8]}-{name}"
    path.write_bytes(data)
    return path


def _disable_destination(db: Session) -> VaultDestination:
    """Turn the built-in destination (where operations keep their protection by default) off."""
    destination = builtin_destination(db)
    destination.enabled = False
    db.commit()
    return destination


def _track(db: Session, title: str = "Gone") -> Track:
    track = Track(title=title, title_normalized=title.lower(), search_text=title.lower())
    db.add(track)
    db.commit()
    return track


# --- requirements -------------------------------------------------------------------------------------------------


def test_requirement_comes_from_a_policy_then_the_setting_then_the_default(
    db: Session, vault_dir: Path
) -> None:
    assert protection.requirement(db, "audio_file.purge") == ("required", "default")
    _set(db, protection={"audio_file.purge": "best_effort"})
    assert protection.requirement(db, "audio_file.purge") == ("best_effort", "setting")
    policy = VaultPolicy(name="Strict")
    db.add(policy)
    db.flush()
    db.add(VaultPolicyAssignment(policy_id=policy.id, target_kind="operation", target_id="audio_file.purge",
                                 required=True))  # fmt: skip
    db.commit()
    assert protection.requirement(db, "audio_file.purge") == ("required", "assignment")
    table = {row["kind"]: row for row in protection.requirements(db)}
    assert table["audio_file.purge"]["policies"] == [{"id": policy.id, "name": "Strict"}]
    assert table["audio_file.purge"]["setting"] == "best_effort"
    assert table["flow.checkpoint"]["configurable"] is False
    assert protection.requirement(db, "flow.checkpoint") == ("off", "default")


def test_off_records_the_operation_and_protects_nothing(db: Session, vault_dir: Path) -> None:
    _set(db, protection={"inbox.delete_file": "off"})
    path = _quarantine_file("off.flac", b"never stored")
    op = protection.guard(db, "inbox.delete_file", actor_id=None, origin="system",
                          media=[protection.file_media(path)], summary="Deleting one inbox file")  # fmt: skip
    assert op.status == "running" and op.requirement == "off"
    assert op.affected["protection"] == "not_required" and op.affected["files"] == {"file": 1}
    assert db.scalar(select(func.count()).select_from(VaultObject)) == 0
    protection.finish(db, op.id, status="completed")
    db.commit()
    assert db.get(VaultOperation, op.id).status == "completed"  # type: ignore[union-attr]


# --- rows ---------------------------------------------------------------------------------------------------------


def test_rows_are_captured_in_the_callers_transaction_and_put_back(
    client: TestClient, db: Session, vault_dir: Path
) -> None:
    complete_setup(client)
    actor = _admin(db)
    track = _track(db, "Captured")
    op = protection.guard(db, "tracks.purge", actor_id=actor.id, origin="system", entities=[("track", track.id)],
                          summary="Deleting one recording")  # fmt: skip
    assert op.status == "protected" and len(op.snapshot_ids) == 1 and op.affected["rows"] >= 1
    snapshot = db.get(VaultSnapshot, op.snapshot_ids[0])
    assert snapshot is not None and snapshot.owner_kind == "operation" and snapshot.owner_id == op.id
    db.delete(track)
    protection.finish(db, op.id, status="completed")
    db.commit()
    assert db.get(Track, track.id) is None

    preview = protection.rollback_preview(db, op)
    assert preview["rows"]["tracks"] == 1 and preview["possible"] and preview["files"]["total"] == 0
    db.rollback()  # the preview's dry run left nothing
    outcome = protection.rollback(db, op, actor=actor)
    db.commit()
    assert outcome["rows"]["tracks"] == 1 and outcome["job"] is None
    restored = db.get(Track, track.id)
    assert restored is not None and restored.title == "Captured"
    assert db.get(VaultOperation, op.id).status == "rolled_back"  # type: ignore[union-attr]
    assert db.scalar(select(AuditLog).where(AuditLog.action == "vault.operation.rollback")) is not None


def test_a_rows_operation_that_cant_be_captured_is_blocked(db: Session, vault_dir: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.vault import rowgraph

    track = _track(db)

    def too_many(*_: Any, **__: Any) -> Any:
        raise rowgraph.SnapshotTooLarge("More than 250000 rows")

    monkeypatch.setattr(rowgraph, "capture", too_many)
    with pytest.raises(ProtectionBlocked) as blocked:
        protection.guard(db, "tracks.purge", actor_id=None, origin="task", entities=[("track", track.id)],
                         summary="Deleting one recording")  # fmt: skip
    db.rollback()
    assert blocked.value.reason == "too_many_rows"
    op = db.get(VaultOperation, blocked.value.operation_id)
    assert op is not None and op.status == "blocked"
    assert db.get(Track, track.id) is not None


# --- files --------------------------------------------------------------------------------------------------------


def test_files_are_stored_in_an_operation_point_and_the_same_content_is_reused(
    client: TestClient, db: Session, vault_dir: Path
) -> None:
    complete_setup(client)
    data = b"inbox bytes " * 100
    first = _quarantine_file("a.flac", data)
    op = protection.guard(db, "inbox.delete_file", actor_id=None, origin="task",
                          media=[protection.file_media(first)], summary="Deleting an inbox file")  # fmt: skip
    db.commit()
    assert op.status == "protected" and op.affected["protection"] == "established"
    key = f"file:{protection.path_key(first)}"
    [object_id] = op.objects.values()
    assert list(op.objects) == [key]
    stored = db.get(VaultObject, object_id)
    assert stored is not None and stored.plaintext_sha256 == hashlib.sha256(data).digest()
    point = db.get(VaultRecoveryPoint, op.point_id)
    assert point is not None and point.kind == "operation" and point.operation_id == op.id
    assert point.status == "complete" and point.categories == ["originals"] and point.expires_at is not None
    assert point.expires_at - utcnow() > timedelta(days=29)
    assert op.affected["result"]["stored"] == 1
    first.unlink()

    second = _quarantine_file("b.flac", data)  # same content, another file
    again = protection.guard(db, "inbox.delete_file", actor_id=None, origin="task",
                             media=[protection.file_media(second)], summary="Deleting an inbox file")  # fmt: skip
    db.commit()
    assert again.affected["result"] == {"stored": 0, "reused": 1, "covered": 0, "failed": 0, "failures": [],
                                        "bytes_uploaded": 0}  # fmt: skip
    assert list(again.objects.values()) == [object_id]
    assert db.scalar(select(func.count()).select_from(VaultObject).where(VaultObject.kind == "file")) == 1

    # rollback puts the deleted file back from its object (verified), and leaves a present one alone
    outcome = protection.rollback(db, op, actor=_admin(db))
    db.commit()
    assert outcome["files"]["restored"] == 1 and first.read_bytes() == data


def test_files_named_as_protected_assets_are_looked_up(client: TestClient, db: Session, vault_dir: Path,
                                                      music_dir: Path) -> None:  # fmt: skip
    """The recycle bin's purge names files the way ``vault_protected_assets`` does: ``{asset_type, asset_id}``."""
    from tests.integration.flow_action_helpers import build_library

    lib = build_library(complete_setup(client), db, music_dir)
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == uuid.UUID(lib["tracks"]["Alpha"]["id"])))
    assert audio is not None
    data = (music_dir / audio.relative_path).read_bytes()
    op = protection.guard(db, "audio_file.purge", actor_id=None, origin="task",
                          media=[{"asset_type": "audio", "asset_id": str(audio.id)}], summary="Purging a file")  # fmt: skip
    db.commit()
    assert op.status == "protected" and list(op.objects) == [f"audio:{audio.id}"]
    stored = db.get(VaultObject, op.objects[f"audio:{audio.id}"])
    assert stored is not None and stored.plaintext_sha256 == hashlib.sha256(data).digest()
    with pytest.raises(ProtectionBlocked):  # a file that isn't there can't be kept: required, so blocked
        protection.guard(db, "audio_file.purge", actor_id=None, origin="task",
                         media=[{"asset_type": "audio", "asset_id": str(uuid.uuid4())}], summary="Purging a file")  # fmt: skip
    with pytest.raises(ValueError, match="type is one of"):
        protection.guard(db, "audio_file.purge", actor_id=None, origin="task",
                         media=[{"asset_type": "playlist", "asset_id": "x"}], summary="Purging a file")  # fmt: skip


def test_blocked_when_the_destination_cant_be_used_nothing_is_stored(
    client: TestClient, db: Session, vault_dir: Path
) -> None:
    complete_setup(client)
    _disable_destination(db)
    path = _quarantine_file("kept.flac", b"stay")
    with pytest.raises(ProtectionBlocked) as blocked:
        protection.guard(db, "inbox.delete_file", actor_id=_admin(db).id, origin="request",
                         media=[protection.file_media(path)], summary="Deleting an inbox file")  # fmt: skip
    db.rollback()
    assert blocked.value.reason == "destination_disabled" and path.read_bytes() == b"stay"
    op = db.get(VaultOperation, blocked.value.operation_id)
    assert op is not None and op.status == "blocked" and op.point_id is None and not op.protected_objects
    assert db.scalar(select(func.count()).select_from(VaultObject)) == 0
    alert = db.scalar(select(VaultAlert).where(VaultAlert.kind == "protection_blocked"))
    assert alert is not None and alert.subject_id == "inbox.delete_file" and alert.resolved_at is None
    note = db.scalar(select(Notification).where(Notification.category == "vault"))
    assert note is not None and note.data["event"] == "vault.protection_blocked"

    # best effort goes on and says what wasn't protected
    _set(db, protection={"inbox.delete_file": "best_effort"})
    op = protection.guard(db, "inbox.delete_file", actor_id=None, origin="task", media=[protection.file_media(path)],
                          summary="Deleting an inbox file")  # fmt: skip
    db.commit()
    assert (
        op.status == "running" and op.affected["protection"] == "failed" and "turned off" in (op.error or "")
    )


def test_overrides_are_audited_and_never_come_from_flow(
    client: TestClient, db: Session, vault_dir: Path
) -> None:
    complete_setup(client)
    admin = _admin(db)
    _disable_destination(db)
    path = _quarantine_file("over.flac", b"x")
    media = [protection.file_media(path)]
    with pytest.raises(Forbidden):
        protection.guard(db, "inbox.delete_file", actor_id=admin.id, origin="flow", media=media, summary="x",
                         override={"reason": "testing"})  # fmt: skip
    op = protection.guard(db, "inbox.delete_file", actor_id=admin.id, origin="request", media=media,
                          summary="Deleting an inbox file", override={"reason": "Disk is being replaced"})  # fmt: skip
    db.commit()
    assert op.status == "overridden" and op.override["reason"] == "Disk is being replaced"  # type: ignore[index]
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "vault.operation.override"))
    assert entry is not None and entry.actor_id == admin.id

    # granted on the blocked operation, the same request sent again proceeds
    with pytest.raises(ProtectionBlocked) as blocked:
        protection.guard(
            db, "inbox.delete_file", actor_id=admin.id, origin="request", media=media, summary="x"
        )
    db.rollback()
    blocked_op = db.get(VaultOperation, blocked.value.operation_id)
    assert blocked_op is not None
    protection.grant_override(db, blocked_op, actor=admin, reason="Proceed")
    db.commit()
    again = protection.guard(
        db, "inbox.delete_file", actor_id=admin.id, origin="request", media=media, summary="x"
    )
    assert again.id == blocked_op.id and again.status == "overridden"


# --- requests: a job first ----------------------------------------------------------------------------------------


def test_a_large_request_set_is_protected_by_a_job_first(
    db: Session,
    vault_dir: Path,
    dispatched: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(protection, "REQUEST_MAX_FILES", 2)
    paths = [_quarantine_file(f"{n}.flac", f"file {n}".encode()) for n in range(3)]
    media = [protection.file_media(p) for p in paths]
    with pytest.raises(ProtectionPending) as pending:
        protection.guard(
            db, "inbox.delete_file", actor_id=None, origin="request", media=media, summary="3 files"
        )
    db.rollback()
    job = db.get(VaultJob, pending.value.job_id)
    assert job is not None and job.kind == "protect" and job.operation_id == pending.value.operation_id
    assert all("local" not in m and "/" not in str(m.get("path_key", ""))[:1] for m in job.params["media"])
    with pytest.raises(ProtectionPending):  # sent again while the job runs
        protection.guard(
            db, "inbox.delete_file", actor_id=None, origin="request", media=media, summary="3 files"
        )
    db.rollback()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    op = protection.guard(
        db, "inbox.delete_file", actor_id=None, origin="request", media=media, summary="3 files"
    )
    assert op.id == pending.value.operation_id and op.status == "protected" and len(op.objects) == 3
    db.commit()


# --- database points ----------------------------------------------------------------------------------------------


def test_database_operations_reuse_a_recent_point_or_make_one(
    db: Session, vault_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = fake_engine(monkeypatch)
    destination = builtin_destination(db)
    root_id = uuid.uuid4()
    op = protection.guard(db, "library_root.remove", actor_id=None, origin="task",
                          entities=[("library_root", root_id)], summary="Removing a library root")  # fmt: skip
    db.commit()
    assert op.status == "protected" and op.point_id is not None and len(calls) == 1
    assert calls[0]["categories"] == ["database", "configuration"] and calls[0]["origin"] == "operation"
    assert calls[0]["destination_ids"] == [destination.id] and not op.snapshot_ids  # the point holds the rows

    again = protection.guard(db, "user.delete", actor_id=None, origin="system", entities=[("user", uuid.uuid4())],
                             summary="Deleting an account")  # fmt: skip
    assert again.point_id == op.point_id and len(calls) == 1  # recent enough: reused

    db.execute(update(VaultRecoveryPoint).values(created_at=utcnow() - timedelta(hours=2)))
    db.commit()
    with pytest.raises(ProtectionPending) as pending:  # a request starts the point and is sent again
        protection.guard(db, "user.delete", actor_id=None, origin="request", entities=[("user", root_id)],
                         summary="Deleting an account")  # fmt: skip
    db.rollback()
    job = db.get(VaultJob, pending.value.job_id)
    assert job is not None and job.kind == "backup" and job.operation_id == pending.value.operation_id
    point = make_point(
        db, destination, database=False, kind="operation", categories=["database", "configuration"]
    )
    point.operation_id = pending.value.operation_id
    job.status = "completed"
    db.commit()
    done = protection.guard(db, "user.delete", actor_id=None, origin="request", entities=[("user", root_id)],
                            summary="Deleting an account")  # fmt: skip
    assert done.id == pending.value.operation_id and done.status == "protected" and done.point_id == point.id

    # a failed point job blocks the required operation
    db.execute(update(VaultRecoveryPoint).values(created_at=utcnow() - timedelta(hours=2)))
    db.commit()
    other = uuid.uuid4()
    with pytest.raises(ProtectionPending) as pending:
        protection.guard(
            db, "user.delete", actor_id=None, origin="request", entities=[("user", other)], summary="x"
        )
    db.rollback()
    db.execute(
        update(VaultJob).where(VaultJob.id == pending.value.job_id).values(status="failed", error="disk full")
    )
    db.commit()
    with pytest.raises(ProtectionBlocked) as blocked:
        protection.guard(
            db, "user.delete", actor_id=None, origin="request", entities=[("user", other)], summary="x"
        )
    assert blocked.value.operation_id == pending.value.operation_id and "disk full" in blocked.value.message


# --- stale --------------------------------------------------------------------------------------------------------


def test_operations_that_never_ended_are_marked_failed(db: Session, vault_dir: Path) -> None:
    op = protection.guard(db, "tracks.purge", actor_id=None, origin="system", entities=[("track", uuid.uuid4())],
                          summary="x")  # fmt: skip
    db.commit()
    db.execute(update(VaultOperation).where(VaultOperation.id == op.id)
               .values(created_at=utcnow() - timedelta(days=3)))  # fmt: skip
    db.commit()
    assert protection.stale(db) == {"marked_failed": 1}
    db.commit()
    refreshed = db.get(VaultOperation, op.id)
    assert refreshed is not None and refreshed.status == "failed" and "no record" in (refreshed.error or "")


def test_media_items_never_carry_absolute_paths_into_jobs(db: Session, vault_dir: Path) -> None:
    path = _quarantine_file("p.flac", b"p")
    item = protection._Media.parse(protection.file_media(path))
    ref = item.ref()
    assert (
        "local" not in ref
        and not os.path.isabs(ref["path_key"])
        and ref["path_key"].startswith("quarantine/")
    )
    assert (
        protection.path_of(ref["path_key"]) == path.resolve() or protection.path_of(ref["path_key"]) == path
    )
    with pytest.raises(ValueError, match="Sonara"):
        protection.path_key(Path(os.sep) / "etc" / "passwd")
