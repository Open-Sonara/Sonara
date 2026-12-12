"""Sonara Vault policy fields that change what a run does (Phase 40): ``failure.retries`` (a policy's backup is tried
that many times again, a worker that stopped counting as a try; other jobs keep their attempts), ``failure.notify_after``
(the alert at once, the notification once that many runs in a row failed or couldn't start, a success starting the
count again), ``notify.min_severity`` (the policy's run notifications below it aren't sent, critical ones are, and
"Backup completed" only from Information), ``failure.block_protected_operations`` (while the policy's latest run
failed, the operations it protects are refused with ``policy_failing``, nothing removed, an override lets one through,
a successful run ends it) and ``compression`` (how each object is written, every reader and check reading all of
them, content deduplicated whichever way it was stored)."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara import cli
from sonara.core.config import get_settings
from sonara.core.errors import ProtectionBlocked
from sonara.core.timeutil import utcnow
from sonara.db import session as db_session
from sonara.models import (
    LibraryRoot,
    LibraryScan,
    Notification,
    User,
    VaultAlert,
    VaultDestination,
    VaultObject,
    VaultOperation,
    VaultPolicy,
    VaultPolicyAssignment,
    VaultRecoveryPoint,
)
from sonara.services.library import scanner
from sonara.services.vault import engine, jobs, keys, paths, protection, repository, verification
from sonara.services.vault.store import open_store
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.vault_helpers import builtin_destination, run_jobs_inline
from tests.vault_helpers import job as fresh_job

pytestmark = pytest.mark.integration
API = "/api/v1"


def _library(client: TestClient, db: Session, music_dir: Path, count: int = 2) -> ApiClient:
    for i in range(count):
        make_mp3(music_dir / f"{i:02d} Song.mp3", title=f"Song {i}", album="Kept", seconds=1)
    admin = complete_setup(client)
    r = admin.post(f"{API}/library/roots", json={"name": "Music", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    _scan(db)
    return admin


def _scan(db: Session) -> None:
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.expire_all()


def _rescan(db: Session) -> None:
    scan, _ = scanner.request_scan(db, root_id=None, kind="full", trigger="manual", enqueue=False)
    db.commit()
    assert scanner.run_scan(scan.id) == "completed"
    db.expire_all()


def _policy(db: Session, name: str, destination: VaultDestination, *, categories: list[str] | None = None,
            backup_type: str = "metadata", compression: str = "auto", failure: dict[str, Any] | None = None,
            notify: dict[str, Any] | None = None) -> VaultPolicy:  # fmt: skip
    policy = VaultPolicy(name=name, backup_type=backup_type, categories=categories or ["database", "configuration"],
                         destination_ids=[destination.id], schedule={"mode": "manual"}, compression=compression,
                         retention={"last": -1}, verification={}, restore_test={}, limits={}, full_every={},
                         failure={"retries": 0, "notify_after": 1, "block_protected_operations": False,
                                  **(failure or {})},
                         notify=notify or {"min_severity": "warning"}, state={})  # fmt: skip
    db.add(policy)
    db.commit()
    return policy


def _start(db: Session, policy: VaultPolicy) -> uuid.UUID:
    started = engine.run_policy(db, policy.id, origin="manual")
    db.commit()
    return uuid.UUID(started["job_id"])


def _run(db: Session, dispatched: list[Any], policy: VaultPolicy) -> tuple[uuid.UUID, list[str]]:
    job_id = _start(db, policy)
    return job_id, run_jobs_inline(dispatched)


def _break(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self: Any) -> Any:
        raise RuntimeError("The backup disk stopped answering")

    monkeypatch.setattr(engine._Run, "execute", broken)


def _due(db: Session, job_id: uuid.UUID) -> None:
    """The job's retry time has come: the scheduler's tick queues it again."""
    row = fresh_job(db, job_id)
    row.next_attempt_at = utcnow() - timedelta(seconds=1)
    db.commit()
    jobs.reconcile(db)
    db.commit()


def _state(db: Session, policy: VaultPolicy) -> dict[str, Any]:
    db.expire_all()
    fresh = db.get(VaultPolicy, policy.id)
    assert fresh is not None
    return dict(fresh.state or {})


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _titles(db: Session) -> list[str]:
    db.expire_all()
    return list(db.scalars(select(Notification.title).where(Notification.user_id == _admin(db).id,
                                                            Notification.category == "vault")
                           .order_by(Notification.created_at)))  # fmt: skip


def _alert(db: Session, policy: VaultPolicy) -> VaultAlert | None:
    db.expire_all()
    return db.scalar(select(VaultAlert).where(VaultAlert.kind == "backup_failed", VaultAlert.subject_id == str(policy.id),
                                              VaultAlert.resolved_at.is_(None)))  # fmt: skip


# --- failure.retries ----------------------------------------------------------------------------------------------


def test_a_policy_backup_is_tried_again_as_often_as_its_retries_say(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    _library(client, db, music_dir, count=1)
    destination = builtin_destination(db)
    policy = _policy(db, "Twice", destination, failure={"retries": 1})
    _break(monkeypatch)

    job_id, statuses = _run(db, dispatched, policy)
    assert statuses == ["waiting"]
    row = fresh_job(db, job_id)
    assert row.params["retries"] == 1 and row.result == {"failed_tries": 1} and row.waiting_for == "retry"
    assert row.next_attempt_at is not None and row.next_attempt_at - utcnow() <= timedelta(
        minutes=1, seconds=5
    )
    assert _state(db, policy).get("last_status") != "failed"  # a try that will be repeated isn't a failed run

    _due(db, job_id)
    assert run_jobs_inline(dispatched) == ["failed"]
    row = fresh_job(db, job_id)
    assert row.attempts == 2 and "stopped answering" in (row.error or "")
    state = _state(db, policy)
    assert state["last_status"] == "failed" and state["consecutive_failures"] == 1

    # no retries: one try, and the run counts as failed at once
    policy = db.get(VaultPolicy, policy.id)  # type: ignore[assignment]
    policy.failure = {**policy.failure, "retries": 0}
    db.commit()
    job_id, statuses = _run(db, dispatched, policy)
    assert statuses == ["failed"] and fresh_job(db, job_id).attempts == 1
    assert _state(db, policy)["consecutive_failures"] == 2

    # a one-off backup has no policy: it keeps the jobs' own limit of attempts
    queued = engine.create_point(db, policy_id=None, kind="metadata", categories=["database"], destination_ids=[],
                                 origin="manual", actor_id=None)  # fmt: skip
    db.commit()
    assert run_jobs_inline(dispatched) == ["waiting"]
    one_off = fresh_job(db, queued.id)
    assert "retries" not in one_off.params and "failed_tries" not in (one_off.result or {})
    assert jobs.tries_left(one_off)
    one_off.attempts = jobs.MAX_ATTEMPTS
    assert not jobs.tries_left(one_off)
    db.rollback()


def test_a_worker_that_stopped_counts_as_a_failed_try(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any]
) -> None:
    _library(client, db, music_dir, count=1)
    destination = builtin_destination(db)
    policy = _policy(db, "Stopped", destination, failure={"retries": 1})
    job_id = _start(db, policy)
    dispatched.clear()

    def lose_the_worker() -> None:
        row = fresh_job(db, job_id)
        row.status, row.worker_id, row.heartbeat_at = "running", "gone", utcnow() - timedelta(hours=1)
        row.attempts += 1
        db.commit()
        jobs.reconcile(db)
        db.commit()

    lose_the_worker()
    row = fresh_job(db, job_id)
    assert row.status == "queued" and row.result == {"failed_tries": 1}
    lose_the_worker()
    row = fresh_job(db, job_id)
    assert row.status == "failed" and row.error == jobs.STOPPED_TOO_OFTEN
    state = _state(db, policy)
    assert state["last_status"] == "failed" and state["consecutive_failures"] == 1  # a failed run
    alert = _alert(db, policy)
    assert alert is not None and "stopped too many times" in alert.message
    assert "Backup failed" in _titles(db)


# --- failure.notify_after and notify.min_severity -----------------------------------------------------------------


def test_people_are_told_once_runs_failed_notify_after_times_in_a_row(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    _library(client, db, music_dir, count=1)
    destination = builtin_destination(db)
    policy = _policy(db, "Patient", destination, failure={"notify_after": 3})
    with monkeypatch.context() as m:
        _break(m)
        for run in (1, 2):
            assert _run(db, dispatched, policy)[1] == ["failed"]
            alert = _alert(db, policy)  # Protection health shows it from the first failure
            assert alert is not None and alert.details["consecutive_failures"] == run
            assert alert.severity == ("warning" if run == 1 else "critical")
        assert _titles(db) == []
        assert _run(db, dispatched, policy)[1] == ["failed"]
        assert _titles(db) == ["Backup failed"]
        note = db.scalar(select(Notification).where(Notification.title == "Backup failed"))
        assert (
            note is not None
            and note.data["consecutive_failures"] == 3
            and note.data["severity"] == "critical"
        )

    db.execute(delete(Notification))
    db.commit()
    assert _run(db, dispatched, policy)[1] == ["completed"]  # a success starts the count again
    assert _state(db, policy)["consecutive_failures"] == 0 and _alert(db, policy) is None
    with monkeypatch.context() as m:
        _break(m)
        assert _run(db, dispatched, policy)[1] == ["failed"]
    assert _titles(db) == [] and _alert(db, policy) is not None

    # a run that can't start counts as one of the runs in a row
    policy = db.get(VaultPolicy, policy.id)  # type: ignore[assignment]
    policy.failure = {**policy.failure, "notify_after": 2}
    policy.destination_ids = [uuid.uuid4()]  # the destination is gone
    db.commit()
    assert "failed" in jobs.run_policy(policy.id)
    assert _state(db, policy)["consecutive_failures"] == 2
    assert _titles(db) == ["Backup couldn't start"]


def test_notify_from_holds_back_a_policys_lesser_run_notifications(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    _library(client, db, music_dir, count=1)
    destination = builtin_destination(db)
    critical = _policy(db, "Only critical", destination, notify={"min_severity": "critical"})
    with monkeypatch.context() as m:
        _break(m)
        assert _run(db, dispatched, critical)[1] == ["failed"]
        alert = _alert(db, critical)
        assert alert is not None and alert.severity == "warning"  # recorded all the same
        assert _titles(db) == []
        assert _run(db, dispatched, critical)[1] == ["failed"]  # the second in a row is critical: always sent
        assert _titles(db) == ["Backup failed"]
    db.execute(delete(Notification))
    db.commit()

    assert _run(db, dispatched, critical)[1] == ["completed"]
    default = _policy(db, "Warnings", destination)
    assert _run(db, dispatched, default)[1] == ["completed"]
    assert _titles(db) == []  # a completed backup is information: neither policy sends it
    chatty = _policy(db, "Everything", destination, notify={"min_severity": "info"})
    assert _run(db, dispatched, chatty)[1] == ["completed"]
    assert _titles(db) == ["Backup completed"]
    note = db.scalar(select(Notification).where(Notification.title == "Backup completed"))
    assert note is not None and note.body.startswith("Everything: a complete recovery point on 1 destination")


# --- failure.block_protected_operations ---------------------------------------------------------------------------


def _blocked(db: Session, kind: str, **kwargs: Any) -> ProtectionBlocked:
    with pytest.raises(ProtectionBlocked) as raised:
        protection.guard(db, kind, actor_id=None, origin="system", summary="Something that deletes", **kwargs)
    db.rollback()
    return raised.value


def _passes(db: Session, kind: str, **kwargs: Any) -> VaultOperation:
    op = protection.guard(
        db, kind, actor_id=None, origin="system", summary="Something that deletes", **kwargs
    )
    db.commit()
    return op


def test_operations_a_failing_policy_protects_wait_for_its_next_successful_backup(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    admin = _library(client, db, music_dir, count=1)
    root = db.scalar(select(LibraryRoot))
    assert root is not None
    destination = builtin_destination(db)
    policy = _policy(db, "Guardian", destination, failure={"block_protected_operations": True})
    quiet = _policy(db, "Quiet", destination)  # failing too, but it doesn't block anything
    assert _passes(db, "duplicates.merge").status == "protected"

    with monkeypatch.context() as m:
        _break(m)
        assert _run(db, dispatched, policy)[1] == ["failed"]
        assert _run(db, dispatched, quiet)[1] == ["failed"]
    assert protection.failing_policy(db, "duplicates.merge") is not None

    # without operation assignments: every kind whose protection isn't off, best effort ones included
    blocked = _blocked(db, "duplicates.merge")
    assert blocked.reason == "policy_failing" and "Guardian" in blocked.message
    assert blocked.details["policy_id"] == str(policy.id) and blocked.details["policy_name"] == "Guardian"
    op = db.get(VaultOperation, blocked.operation_id)
    assert op is not None and op.status == "blocked" and op.affected["policy_id"] == str(policy.id)
    assert _passes(db, "metadata.bulk_edit").status == "running"  # off: only recorded
    assert db.scalar(select(func.count()).select_from(VaultObject).where(VaultObject.kind == "manifest")) == 0

    r = admin.delete(f"{API}/library/roots/{root.id}")
    assert r.status_code == 409, r.text
    error = r.json()["error"]
    assert error["code"] == "protection_blocked" and error["details"]["reason"] == "policy_failing"
    assert error["details"]["policy_id"] == str(policy.id) and error["details"]["policy_name"] == "Guardian"
    db.expire_all()
    assert db.get(LibraryRoot, root.id) is not None  # nothing removed

    # with operation assignments: only the kinds they name
    db.add(VaultPolicyAssignment(policy_id=policy.id, target_kind="operation", target_id="library_root.remove",
                                 required=False))  # fmt: skip
    db.commit()
    assert _passes(db, "duplicates.merge").status == "protected"
    entities = [("library_root", str(root.id))]
    blocked = _blocked(db, "library_root.remove", entities=entities)
    assert blocked.reason == "policy_failing"

    # an override lets it through: granted on the blocked operation, or given with the operation
    held = db.get(VaultOperation, blocked.operation_id)
    assert held is not None
    protection.grant_override(db, held, actor=_admin(db), reason="Moving the library to a new disk")
    db.commit()
    again = protection.guard(db, "library_root.remove", actor_id=None, origin="system", entities=entities,
                             summary="Something that deletes")  # fmt: skip
    assert again.id == held.id and again.status == "overridden"
    db.rollback()
    inline = protection.guard(db, "library_root.remove", actor_id=_admin(db).id, origin="system", entities=entities,
                              summary="Something else", override={"reason": "I know"})  # fmt: skip
    assert inline.status == "overridden" and "Guardian" in (inline.error or "")
    db.rollback()

    # a successful backup of the policy ends it
    db.execute(delete(VaultPolicyAssignment).where(VaultPolicyAssignment.policy_id == policy.id))
    db.commit()
    assert _run(db, dispatched, policy)[1] == ["completed"]
    assert protection.failing_policy(db, "duplicates.merge") is None
    assert _passes(db, "duplicates.merge").status == "protected"


# --- compression ----------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def _offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No database: any attempt to reach one fails the test."""

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the command line reached for the database")

    db_session.get_engine.cache_clear()
    db_session.get_sessionmaker.cache_clear()
    with monkeypatch.context() as m:
        m.setattr(get_settings(), "database_url", "postgresql+psycopg://nobody@127.0.0.1:1/none")
        m.setattr(db_session, "get_engine", refuse)
        m.setattr(db_session, "get_sessionmaker", refuse)
        yield
    db_session.get_engine.cache_clear()
    db_session.get_sessionmaker.cache_clear()


def _point(
    db: Session, dispatched: list[Any], policy: VaultPolicy
) -> tuple[VaultRecoveryPoint, dict[str, Any]]:
    job_id, statuses = _run(db, dispatched, policy)
    assert statuses == ["completed"], fresh_job(db, job_id).error
    db.expire_all()
    point = db.get(VaultRecoveryPoint, job_id)
    assert point is not None and point.status == "complete", point.error if point else None
    destination = db.get(VaultDestination, policy.destination_ids[0])
    assert destination is not None
    manifest = repository.read_point_manifest(open_store(db, destination), point.id,
                                              keys.encryption_for(db, destination, reading=True))  # fmt: skip
    return point, manifest


def _listed(
    db: Session, destination: VaultDestination, manifest: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    store = open_store(db, destination)
    path = repository.cached_jsonl(store, destination.id, manifest["files"]["object"], repository.NONE,
                                   plaintext_sha256=bytes.fromhex(manifest["files"]["sha256"]))  # fmt: skip
    return {e["path"]: e for e in repository.read_jsonl(path) if e.get("t") == "audio"}


def _stored(name: str) -> bytes:
    return paths.repo_dir().joinpath(*name.split("/")).read_bytes()


def test_compression_decides_how_objects_are_written_and_every_reader_reads_them(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any], tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    admin = _library(client, db, music_dir, count=2)
    destination = builtin_destination(db, essential=False)
    media = ["database", "configuration", "audio"]

    # automatic: the database, configuration and lists compressed, media as it is
    auto = _policy(db, "Automatic", destination, categories=media, backup_type="full")
    _, manifest = _point(db, dispatched, auto)
    assert manifest["compression"] == "auto"
    assert (
        manifest["config"]["object"].endswith(".gz")
        and _stored(manifest["config"]["object"])[:2] == b"\x1f\x8b"
    )
    assert isinstance(json.loads(gzip.decompress(_stored(manifest["config"]["object"]))), dict)
    listed = _listed(db, destination, manifest)
    assert len(listed) == 2 and not any(e["obj"].endswith(".gz") for e in listed.values())
    for path, entry in listed.items():
        assert _stored(entry["obj"]) == (music_dir / path).read_bytes()
    archive = _stored(manifest["database"]["object"])
    assert len(archive) < len(gzip.decompress(archive)) // 2

    # gzip: media too; what the destination already holds is reused as it was stored
    audio_objects = db.scalar(
        select(func.count()).select_from(VaultObject).where(VaultObject.kind == "audio")
    )
    make_mp3(music_dir / "02 Song.mp3", title="Song 2", album="Kept", seconds=1)
    _rescan(db)
    zipped = _policy(
        db, "Everything zipped", destination, categories=media, backup_type="full", compression="gzip"
    )
    point, manifest = _point(db, dispatched, zipped)
    assert manifest["compression"] == "gzip"
    listed = _listed(db, destination, manifest)
    assert {p: e["obj"].endswith(".gz") for p, e in listed.items()} == {
        "00 Song.mp3": False, "01 Song.mp3": False, "02 Song.mp3": True}  # fmt: skip
    assert db.scalar(select(func.count()).select_from(VaultObject).where(VaultObject.kind == "audio")) == (
        (audio_objects or 0) + 1
    )
    new = listed["02 Song.mp3"]
    original = (music_dir / "02 Song.mp3").read_bytes()
    stored = _stored(new["obj"])
    assert stored[:2] == b"\x1f\x8b" and stored != original and gzip.decompress(stored) == original
    assert new["sha256"] == hashlib.sha256(original).hexdigest() and new["size"] == len(original)
    assert new["stored_size"] == len(stored) and new["stored_sha256"] == hashlib.sha256(stored).hexdigest()
    row = db.scalar(select(VaultObject).where(VaultObject.name == new["obj"]))
    assert row is not None and bytes(row.plaintext_sha256) == hashlib.sha256(original).digest()
    # the same content asked for again uncompressed is the object already there, not a second copy
    again = repository.put_object(
        db, open_store(db, destination), destination, music_dir / "02 Song.mp3", "audio"
    )
    assert again.reused and again.object.name == new["obj"]
    db.rollback()

    fetched = tmp_path / "fetched.mp3"
    repository.get_object(open_store(db, destination), new["obj"], fetched,
                          plaintext_sha256=bytes.fromhex(new["sha256"]), plaintext_size=new["size"])  # fmt: skip
    assert fetched.read_bytes() == original
    verification.start(db, point_id=point.id, level="sample_restore", origin="manual", actor_id=None)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    checked = db.get(VaultRecoveryPoint, point.id)
    assert checked is not None and checked.verification == "sample_restore_passed"
    r = admin.get(f"{API}/vault/recovery-points/{point.id}/manifest")
    assert r.status_code == 200, r.text
    assert r.json()["compression"] == "gzip"
    repo = paths.repo_dir()
    with _offline(monkeypatch):
        code = cli.main(
            ["vault", "verify", "--repo", str(repo), "--point", str(point.id), "--level", "database"]
        )
        out = capsys.readouterr()
        assert code == 0, out.out + out.err

    # a damaged compressed object fails its check
    damaged = bytearray(stored)
    damaged[len(damaged) // 2] ^= 0xFF
    repo.joinpath(*new["obj"].split("/")).write_bytes(bytes(damaged))
    verification.start(db, point_id=point.id, level="decrypt", origin="manual", actor_id=None)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert db.get(VaultRecoveryPoint, point.id).verification == "failed"  # type: ignore[union-attr]
    repo.joinpath(*new["obj"].split("/")).write_bytes(stored)

    # none: nothing compressed; the database archive and lists keep their gzip files, stored as they are
    make_mp3(music_dir / "03 Song.mp3", title="Song 3", album="Kept", seconds=1)
    _rescan(db)
    plain = _policy(db, "Plain", destination, categories=media, backup_type="full", compression="none")
    _, manifest = _point(db, dispatched, plain)
    assert manifest["compression"] == "none"
    assert not manifest["config"]["object"].endswith(".gz")
    json.loads(_stored(manifest["config"]["object"]))
    listed = _listed(db, destination, manifest)
    assert not listed["03 Song.mp3"]["obj"].endswith(".gz")
    assert _stored(listed["03 Song.mp3"]["obj"]) == (music_dir / "03 Song.mp3").read_bytes()
    for part in ("database", "files", "catalog"):
        packed = _stored(manifest[part]["object"])
        assert packed[:2] == b"\x1f\x8b" and len(packed) > len(gzip.decompress(packed)), part
