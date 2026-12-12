"""Sonara Vault (Phase 40) foundation with a database: migration 0083 both ways on existing data, keys and their
recovery paths, alerts, the built-in repository (objects reused, points registered again from the destination after
their rows are gone, the disk's repository id adopted), an encrypted repository on S3 (moto) read back with only the
recovery kit, the durable jobs (completion, deduplication, pause, resume, cancel, retries with backoff, waits,
hand-offs, job slots, stale workers, lost messages), hook events, notifications, bootstrap and maintenance steps that
fail alone, the Celery tasks, and the jobs routes (visibility, controls, audit, API keys, demo guests, the settings
group)."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine, session_scope
from sonara.models import (
    AudioFile,
    AuditLog,
    LibraryRoot,
    Notification,
    Track,
    User,
    UserPreferences,
    VaultAlert,
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultPolicy,
    VaultRecoveryPoint,
    Webhook,
)
from sonara.services import scheduling
from sonara.services.vault import (
    alerts,
    bootstrap,
    crypto,
    events,
    jobs,
    keys,
    maintenance,
    paths,
    registry,
    repository,
)
from sonara.services.vault.store import LocalStore, StoreUnavailable, TransferBlocked, open_store
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_helpers import (
    FileSpec,
    builtin_destination,
    make_key,
    make_point,
    moto_destination,
    run_jobs_inline,
)
from tests.vault_helpers import job as fresh_job

pytestmark = pytest.mark.integration
API = "/api/v1"


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _vault_messages(dispatched: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [kwargs["job_id"] for name, kwargs in dispatched if name == jobs.TASK]


# --- migration 0083 -----------------------------------------------------------------------------------------------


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


def test_migration_0083_keeps_library_data_both_ways(
    back_to_head: None, client: TestClient, db: Session, music_dir: Path, vault_dir: Path
) -> None:
    admin = complete_setup(client)
    r = admin.post(f"{API}/library/roots", json={"name": "Music", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    owner = _user(db)
    track = Track(title="Kept", title_normalized="kept", search_text="kept", deleted_at=utcnow(),
                  deleted_by_id=owner.id, deleted_reason="trash")  # fmt: skip
    db.add(track)
    db.flush()
    db.add(AudioFile(track_id=track.id, library_root_id=root.id, relative_path="kept.flac", size_bytes=10,
                     mtime=utcnow(), codec="flac", container="flac", status="trashed"))  # fmt: skip
    db.add_all([
        Notification(user_id=owner.id, category="vault", title="Backup failed"),
        Notification(user_id=owner.id, category="system", title="Kept"),
        Webhook(user_id=owner.id, name="Hook", kind="generic", url_encrypted=b"x", url_hint="example",
                categories=["vault", "system"]),
    ])  # fmt: skip
    prefs = db.get(UserPreferences, owner.id) or UserPreferences(user_id=owner.id)
    prefs.muted_notifications = ["vault", "watch"]
    db.add(prefs)
    db.execute(text("INSERT INTO system_settings (key, value) VALUES ('storage_background', :v), "
                    "('storage_background_state', :s) ON CONFLICT (key) DO UPDATE SET value = excluded.value"),
               {"v": '{"enabled": true, "kinds": {"restores": {"mbps": 5}, "replication": {"mbps": 9}}}',
                "s": '{"paused": {"restores": {"reason": "x"}, "all": {"reason": "y"}}}'})  # fmt: skip
    destination = builtin_destination(db)
    make_key(db)
    jobs.create(db, "gc", origin="system", destination_id=destination.id, enqueue=False)
    bootstrap.ensure(db)  # Essential Protection, its "checked" marker and Vault's schedules
    scheduling.ensure_system_schedules(db)
    db.commit()
    db.close()

    _downgrade("0082")
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT to_regclass('vault_jobs')")).scalar() is None
        assert conn.execute(text("SELECT status FROM audio_files")).scalar() == "missing"
        assert conn.execute(text("SELECT title FROM tracks")).scalar() == "Kept"
        assert conn.execute(text("SELECT count(*) FROM information_schema.columns WHERE table_name = 'tracks' "
                                 "AND column_name = 'deleted_at'")).scalar() == 0  # fmt: skip
        assert conn.execute(text("SELECT array_agg(category) FROM notifications")).scalar() == ["system"]
        assert conn.execute(text("SELECT categories FROM webhooks")).scalar() == ["system"]
        assert conn.execute(text("SELECT muted_notifications FROM user_preferences")).scalar() == ["watch"]
        settings = dict(conn.execute(text("SELECT key, value FROM system_settings WHERE key LIKE "
                                          "'storage_background%'")).all())  # fmt: skip
        assert settings["storage_background"]["kinds"] == {"replication": {"mbps": 9}}
        assert settings["storage_background_state"]["paused"] == {"all": {"reason": "y"}}
        assert conn.execute(text("SELECT count(*) FROM permissions WHERE code LIKE 'vault.%'")).scalar() == 0
        # Vault's settings, bootstrap marker and schedules go too, so the next upgrade starts over.
        left = ("SELECT (SELECT count(*) FROM system_settings WHERE key LIKE 'vault%') + "
                "(SELECT count(*) FROM scheduled_tasks WHERE task_name LIKE 'vault.%')")  # fmt: skip
        assert conn.execute(text(left)).scalar() == 0

    upgrade_to_head()
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM vault_jobs")).scalar() == 0
        granted = set(conn.execute(text("SELECT rp.permission_code FROM role_permissions rp JOIN roles r ON "
                                        "r.id = rp.role_id WHERE r.code = 'user'")).scalars())  # fmt: skip
        assert "vault.use" in granted and "vault.manage" not in granted
        assert conn.execute(text("SELECT count(*) FROM permissions WHERE code LIKE 'vault.%'")).scalar() == 3
        assert conn.execute(text("SELECT status FROM audio_files")).scalar() == "missing"
    with session_scope() as again:
        bootstrap.ensure(again)
        essential = again.scalar(select(VaultPolicy.name).where(VaultPolicy.origin == "legacy"))
        assert essential == "Essential Protection"


# --- keys and alerts ----------------------------------------------------------------------------------------------


def test_keys_need_an_independent_recovery_path(db: Session, vault_dir: Path) -> None:
    key, _ = make_key(db, kit=False)
    assert key.key_id.startswith("vk_") and keys.recovery_paths(key) == []
    [alert] = alerts.list_open(db, kinds=["key_not_exported"])
    assert alert.subject_id == key.key_id and alert.details == {"key_id": key.key_id}
    keys.require_usable(key, builtin_destination(db))  # the built-in destination may use any key
    remote = VaultDestination(name="Elsewhere", kind="location", prefix="x", encryption="none")
    with pytest.raises(Conflict) as refused:
        keys.require_usable(key, remote)
    assert refused.value.details == {"reason": "key_not_exported", "key_id": key.key_id}

    with pytest.raises(BadRequest):
        keys.set_passphrase(db, key, "too short")
    keys.set_passphrase(db, key, "a long recovery passphrase")
    assert keys.recovery_paths(key) == ["passphrase"] and not alerts.list_open(db, kinds=["key_not_exported"])
    blob = crypto.unwrap_key_file_passphrase(key.passphrase_wrapped, "a long recovery passphrase")
    assert crypto.parse_key_file(blob).identity == keys.load_identity(key)
    offline = crypto.generate_identity()
    with pytest.raises(BadRequest):
        keys.add_offline_recipient(
            db, key, label="USB", recipient=offline.identity
        )  # a secret, not a recipient
    entry = keys.add_offline_recipient(db, key, label="USB", recipient=offline.recipient)
    assert entry["recipient"] == offline.recipient and keys.recovery_paths(key) == ["offline", "passphrase"]
    with pytest.raises(Conflict):
        keys.add_offline_recipient(db, key, label="Again", recipient=offline.recipient)
    kit = keys.recovery_kit(db, key)
    assert crypto.parse_recovery_kit(kit).identity == keys.load_identity(key)
    db.flush()
    actions = set(db.scalars(select(AuditLog.action).where(AuditLog.target_id == key.key_id)))
    assert actions == {"vault.key.create", "vault.key.passphrase_set", "vault.key.offline_added",
                       "vault.key.kit_exported"}  # fmt: skip
    assert not any(keys.load_identity(key) in str(a.details) for a in db.scalars(select(AuditLog)))
    keys.retire_key(db, key)  # no destination uses it
    with pytest.raises(Conflict) as retired:
        keys.require_usable(key, builtin_destination(db))
    assert retired.value.details == {"reason": "key_retired"}
    assert keys.active_key(db) is None and keys.all_identities(db) == [keys.load_identity(key)]


def test_alerts_open_once_escalate_and_resolve(db: Session) -> None:
    policy = ("vault_policy", uuid.uuid4())
    first, opened = alerts.open_alert(db, "backup_overdue", policy, "Overdue.")
    assert opened and first.severity == "warning"
    again, opened = alerts.open_alert(db, "backup_overdue", policy, "Still overdue.", severity="critical")
    assert (
        not opened
        and again.id == first.id
        and again.severity == "critical"
        and again.message == "Still overdue."
    )
    calmer, _ = alerts.open_alert(db, "backup_overdue", policy, "Overdue.", severity="info")
    assert calmer.severity == "critical"  # a refresh never lowers it
    other, opened = alerts.open_alert(db, "backup_failed", policy, "Failed.", details={"attempts": 3})
    global_, _ = alerts.open_alert(db, "unprotected_assets", None, "Unprotected.")
    assert opened and global_.subject_type == "" and global_.subject_id == ""
    assert [a.kind for a in alerts.list_open(db)][:2] == ["backup_failed", "backup_overdue"]  # critical first
    with pytest.raises(ValueError, match="never carry"):
        alerts.open_alert(db, "backup_failed", policy, "x", details={"path": "/srv/music"})
    with pytest.raises(ValueError, match="unknown"):
        alerts.open_alert(db, "nothing", policy, "x")
    assert alerts.resolve(db, "backup_overdue", policy) and not alerts.resolve(db, "backup_overdue", policy)
    assert alerts.resolve_subject(db, policy) == 1 and other.id
    reopened, opened = alerts.open_alert(db, "backup_overdue", policy, "Overdue again.")
    assert opened and reopened.id != first.id
    assert db.scalar(select(VaultAlert.resolved_at).where(VaultAlert.id == first.id)) is not None


# --- repositories -------------------------------------------------------------------------------------------------


def test_builtin_repository_reuses_objects_and_registers_points_again(db: Session, vault_dir: Path,
                                                                      tmp_path: Path) -> None:  # fmt: skip
    destination = builtin_destination(db)
    assert destination.kind == "builtin" and destination.encryption == "none"
    store = open_store(db, destination)
    header = repository.read_header(store)
    assert (
        header is not None and header.repository_id == str(destination.repository_id) and not header.encrypted
    )
    assert bootstrap.ensure(db)["builtin_created"] is False

    source = tmp_path / "song.flac"
    source.write_bytes(b"fLaC" + b"\x01" * 5000)
    first = repository.put_object(db, store, destination, source, "audio")
    second = repository.put_object(db, store, destination, source, "audio")
    assert not first.reused and first.uploaded_bytes == 5004 and second.reused and second.uploaded_bytes == 0
    assert first.object.name == crypto.object_name(first.object.plaintext_sha256, None)
    repository.get_object(store, first.object.name, tmp_path / "back.flac",
                          plaintext_sha256=first.object.plaintext_sha256, plaintext_size=5004)  # fmt: skip
    assert (tmp_path / "back.flac").read_bytes() == source.read_bytes()
    with pytest.raises(crypto.DecryptFailed):
        repository.get_object(store, first.object.name, tmp_path / "bad.flac", plaintext_sha256=b"\0" * 32)
    assert not (tmp_path / "bad.flac").exists()

    point = make_point(db, destination, files=[FileSpec("Artist/Album/01 Song.flac", b"audio-bytes")])
    manifest = repository.read_point_manifest(store, point.id)
    assert (
        manifest["id"] == str(point.id)
        and manifest["database"]["format"]
        and manifest["counts"]["files"] == 1
    )
    assert (
        repository.write_point_manifest(store, {**manifest})[1] != b""
    )  # writing it again returns the stored one
    point_id = point.id
    db.execute(text("DELETE FROM vault_point_copies"))
    db.execute(text("DELETE FROM vault_recovery_points"))
    db.execute(text("DELETE FROM vault_objects WHERE kind IN ('database', 'manifest')"))
    db.commit()
    db.expunge_all()  # as after a database restore: nothing of the point is known
    counts = repository.sync_from_destination(db, destination)
    assert counts == {"found": 1, "registered": 1, "copies": 1, "unreadable": 0}
    restored = db.get(VaultRecoveryPoint, point_id)
    assert restored is not None and restored.status == "complete" and restored.verification == "uploaded"
    kinds = set(db.scalars(select(VaultObject.kind).where(VaultObject.destination_id == destination.id)))
    assert {"database", "manifest", "audio"} <= kinds
    assert repository.sync_from_destination(db, destination)["registered"] == 0

    # a database that lost track of the repository adopts the id written on disk
    on_disk = destination.repository_id
    destination.repository_id = uuid.uuid4()
    db.commit()
    bootstrap.ensure(db)
    db.commit()
    assert bootstrap.builtin_destination(db).repository_id == on_disk  # type: ignore[union-attr]


def test_encrypted_repository_on_s3_reads_back_with_only_the_recovery_kit(
    client: TestClient, db: Session, moto_s3: str, vault_dir: Path, tmp_path: Path
) -> None:
    from tests.storage_helpers import s3_client

    admin = complete_setup(client)
    key, _ = make_key(db, kit=False)
    key_id = key.key_id
    db.commit()
    with pytest.raises(Conflict):  # a remote destination needs a recovery path first
        moto_destination(db, admin, moto_s3, encrypted=True, key=key)
    db.rollback()
    found = keys.get_key(db, key_id)
    assert found is not None
    key = found
    keys.recovery_kit(db, key)
    db.commit()
    destination, made = moto_destination(db, admin, moto_s3, encrypted=True, key=key)
    assert destination.encryption == "age" and destination.naming_key_encrypted is not None
    kit = keys.recovery_kit(db, key)  # now it names this repository's naming key too
    db.commit()
    audio = b"secret-audio" * 1000
    point = make_point(db, destination, files=[FileSpec("A/a.flac", audio)])

    s3 = s3_client(moto_s3)
    names = [o["Key"] for o in s3.list_objects_v2(Bucket=made["bucket"]).get("Contents", [])]
    plain_hex = hashlib.sha256(audio).hexdigest()
    assert not any(plain_hex in n for n in names)  # object names hide the content's hash
    assert any(n.endswith(f"keys/{key.key_id}.json") for n in names)
    for name in names:
        body = s3.get_object(Bucket=made["bucket"], Key=name)["Body"].read()
        assert audio not in body and keys.load_identity(key).encode() not in body
        if "/objects/" in name:
            assert body.startswith(b"age-encryption.org/v1")

    # the command line's view: the kit alone reads the manifest and the files
    recovered = crypto.parse_recovery_kit(kit)
    encryption = repository.Encryption(key_id=recovered.key_id, identities=(recovered.identity,),
                                       naming_key=recovered.naming_keys[str(destination.repository_id)])  # fmt: skip
    store = open_store(db, destination)
    manifest = repository.read_point_manifest(store, point.id, encryption)
    listing = tmp_path / "files.jsonl.gz"
    repository.get_object(store, manifest["files"]["object"], listing, encryption,
                          plaintext_sha256=bytes.fromhex(manifest["files"]["sha256"]))  # fmt: skip
    [entry] = list(repository.read_jsonl(listing))
    repository.get_object(store, entry["obj"], tmp_path / "a.flac", encryption,
                          plaintext_sha256=bytes.fromhex(entry["sha256"]), plaintext_size=entry["size"])  # fmt: skip
    assert (tmp_path / "a.flac").read_bytes() == audio
    other = crypto.generate_identity()
    with pytest.raises(crypto.DecryptFailed):
        repository.read_point_manifest(store, point.id, repository.Encryption(identities=(other.identity,)))

    # without the key, sync counts the point as unreadable instead of failing
    db.execute(text("DELETE FROM vault_point_copies"))
    db.commit()
    assert repository.sync_from_destination(db, destination, encryption=repository.NONE)["unreadable"] == 1
    assert repository.sync_from_destination(db, destination)["copies"] == 1


# --- jobs ---------------------------------------------------------------------------------------------------------


@pytest.fixture
def handler(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Install a test handler for ``report`` jobs: append a callable taking the context to the list."""
    calls: list[Any] = []

    def run(ctx: jobs.JobContext) -> dict[str, Any] | None:
        return calls[0](ctx)

    monkeypatch.setitem(jobs._handlers, "report", run)
    return calls


def _set_flag(job_id: uuid.UUID, **values: Any) -> None:
    with session_scope() as other:
        other.execute(update(VaultJob).where(VaultJob.id == job_id).values(**values))


def test_jobs_complete_once_per_key(db: Session, dispatched: list[Any], vault_dir: Path,
                                    handler: list[Any]) -> None:  # fmt: skip
    def work(ctx: jobs.JobContext) -> dict[str, Any]:
        assert ctx.params == {"scope": "all"}
        (ctx.work_dir / "spool").write_bytes(b"x")
        ctx.step("counting")
        ctx.checkpoint(counted=3)
        return {"counted": ctx.progress["counted"]}

    handler.append(work)
    first, created = jobs.create_or_get(db, "report", job_key="report:all", params={"scope": "all"})
    same, again = jobs.create_or_get(db, "report", job_key="report:all")
    assert created and not again and same.id == first.id
    db.commit()
    assert _vault_messages(dispatched) == [str(first.id)]
    assert run_jobs_inline(dispatched) == ["completed"]
    done = fresh_job(db, first.id)
    assert done.result == {"counted": 3} and done.step == "counting" and done.attempts == 1
    assert done.started_at is not None and done.finished_at is not None and done.worker_id is None
    assert not (paths.work_dir() / str(first.id)).exists()
    assert jobs.run(first.id) == "skipped"  # a duplicate message
    later, created = jobs.create_or_get(db, "report", job_key="report:all")
    assert created and later.id != first.id
    with pytest.raises(ValueError, match="unknown Vault job kind"):
        jobs.create(db, "nothing")
    with pytest.raises(ValueError, match="already registered"):
        jobs.register("report", lambda ctx: None)


def test_jobs_pause_resume_and_cancel_at_checkpoints(db: Session, dispatched: list[Any], vault_dir: Path,
                                                     handler: list[Any]) -> None:  # fmt: skip
    def work(ctx: jobs.JobContext) -> dict[str, Any]:
        done = ctx.progress.get("done", 0)
        if done == 0:
            _set_flag(ctx.job.id, pause_requested=True)
        elif done == 1:
            _set_flag(ctx.job.id, cancel_requested=True)
        ctx.checkpoint(done=done + 1)
        return {"done": done + 1}

    handler.append(work)
    job = jobs.create(db, "report")
    db.commit()
    assert run_jobs_inline(dispatched) == ["paused"]
    paused = fresh_job(db, job.id)
    assert paused.progress == {"done": 1} and not paused.pause_requested
    jobs.resume(db, paused)
    db.commit()
    assert run_jobs_inline(dispatched) == ["cancelled"]
    assert fresh_job(db, job.id).progress == {"done": 2}

    queued = jobs.create(db, "report")
    jobs.pause(db, queued)
    assert queued.status == "paused"
    jobs.cancel(db, queued)
    db.commit()
    assert fresh_job(db, queued.id).status == "cancelled"
    assert run_jobs_inline(dispatched) == ["skipped"]  # its message arrives after the cancel


def test_jobs_retry_wait_fail_and_hand_off(db: Session, dispatched: list[Any], vault_dir: Path, handler: list[Any],
                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    outcomes: list[Any] = []

    def work(ctx: jobs.JobContext) -> dict[str, Any] | None:
        outcome = outcomes.pop(0)
        if callable(outcome):
            return outcome(ctx)  # type: ignore[no-any-return]
        raise outcome

    handler.append(work)
    job = jobs.create(db, "report")
    db.commit()
    outcomes.append(StoreUnavailable("The bucket can't be reached at https://s3.example/b."))
    assert run_jobs_inline(dispatched) == ["waiting"]
    row = fresh_job(db, job.id)
    assert row.waiting_for == "retry" and row.attempts == 1 and "can't be reached" in (row.error or "")
    assert timedelta(seconds=50) < row.next_attempt_at - utcnow() < timedelta(seconds=70)  # type: ignore[operator]
    for attempt in range(2, jobs.MAX_ATTEMPTS + 1):
        db.execute(
            update(VaultJob).where(VaultJob.id == job.id).values(next_attempt_at=utcnow() - timedelta(1))
        )
        assert jobs.reconcile(db) == 1
        db.commit()
        outcomes.append(RuntimeError("boom"))
        status = run_jobs_inline(dispatched)
        row = fresh_job(db, job.id)
        if attempt < jobs.MAX_ATTEMPTS:
            assert status == ["waiting"] and row.attempts == attempt
            expected = timedelta(minutes=1 << (attempt - 1))
            assert expected - timedelta(seconds=10) < row.next_attempt_at - utcnow() < expected  # type: ignore[operator]
    assert status == ["failed"] and row.error == "RuntimeError: boom"

    def waits(ctx: jobs.JobContext) -> None:
        ctx.wait("approval", detail="Waiting for an administrator.")

    for outcome, status_, waiting_for in (
        (waits, "waiting", "approval"),
        (TransferBlocked("Outside the transfer window."), "waiting", "transfer"),
        (lambda ctx: ctx.fail("No destination."), "failed", None),
        (NotFound("Gone."), "failed", None),
    ):
        other = jobs.create(db, "report")
        db.commit()
        outcomes.append(outcome)
        assert run_jobs_inline(dispatched) == [status_]
        row = fresh_job(db, other.id)
        assert row.waiting_for == waiting_for
    assert row.error == "Gone."
    approval = db.scalar(select(VaultJob).where(VaultJob.waiting_for == "approval"))
    assert approval is not None and approval.next_attempt_at is None
    assert approval.result == {"waiting_detail": "Waiting for an administrator."}
    assert jobs.wake(db, approval) and not jobs.wake(db, approval)
    db.commit()
    outcomes.append(lambda ctx: {"approved": True})
    assert run_jobs_inline(dispatched) == ["completed"]

    monkeypatch.setattr(jobs, "RUN_BUDGET_S", -1.0)  # every checkpoint hands off

    def long(ctx: jobs.JobContext) -> dict[str, Any]:
        if ctx.progress.get("half"):
            return {"runs": 2}
        ctx.checkpoint(half=True)
        raise AssertionError("not reached")

    outcomes.extend([long, long])
    handed = jobs.create(db, "report")
    db.commit()
    assert run_jobs_inline(dispatched) == ["queued", "completed"]
    assert fresh_job(db, handed.id).result == {"runs": 2}

    monkeypatch.delitem(jobs._handlers, "rotate_key", raising=False)
    unbuilt = jobs.create(db, "rotate_key")
    db.commit()
    assert run_jobs_inline(dispatched) == ["failed"]
    assert fresh_job(db, unbuilt.id).error == "Vault rotate key jobs aren't available in this version."


def test_jobs_share_slots_and_survive_lost_workers(db: Session, dispatched: list[Any], vault_dir: Path,
                                                   handler: list[Any]) -> None:  # fmt: skip
    handler.append(lambda ctx: {"ran": True})
    first, second = jobs.create(db, "report", enqueue=False), jobs.create(db, "report", enqueue=False)
    db.commit()
    with get_engine().connect() as holder:
        assert holder.execute(text("SELECT pg_try_advisory_lock(40, 1)")).scalar()
        assert jobs.run(first.id) == "waiting"
        holder.execute(text("SELECT pg_advisory_unlock(40, 1)"))
        holder.commit()
    assert fresh_job(db, first.id).waiting_for == "slot"
    assert jobs.run(second.id) == "completed"
    assert _vault_messages(dispatched) == [str(first.id)]  # a free slot wakes the waiting job
    assert run_jobs_inline(dispatched) == ["completed"]

    now = utcnow()
    stale = [jobs.create(db, "report", enqueue=False) for _ in range(3)]
    for row, attempts, cancel in zip(stale, (1, jobs.MAX_ATTEMPTS, 1), (False, False, True), strict=True):
        row.status, row.worker_id, row.heartbeat_at = "running", "gone", now - timedelta(minutes=11)
        row.attempts, row.cancel_requested = attempts, cancel
    lost = jobs.create(db, "report", enqueue=False)
    fresh = jobs.create(db, "report", enqueue=False)
    db.commit()
    db.execute(update(VaultJob).where(VaultJob.id == lost.id).values(created_at=now - timedelta(minutes=20)))
    db.commit()
    assert jobs.reconcile(db) == 4
    db.commit()
    assert [fresh_job(db, r.id).status for r in stale] == ["queued", "failed", "cancelled"]
    assert set(_vault_messages(dispatched)) == {str(stale[0].id), str(lost.id)}
    assert fresh_job(db, fresh.id).status == "queued" and jobs.reconcile(db) == 0


def test_job_work_folders_are_cleaned_up(db: Session, vault_dir: Path) -> None:
    active = jobs.create(db, "report", enqueue=False)
    ended = jobs.create(db, "report", enqueue=False)
    ended.status = "failed"
    db.commit()
    for job_id in (active.id, ended.id, uuid.uuid4()):
        (paths.job_work_dir(job_id) / "spool").write_bytes(b"x")
    young = paths.work_dir() / "restore-db-young"
    young.mkdir()
    assert "jobs.work_cleanup" in maintenance.steps()
    assert jobs.clean_work_dirs(db) == {"removed": 2}
    assert sorted(p.name for p in paths.work_dir().iterdir()) == sorted([str(active.id), young.name])


# --- events, notifications, bootstrap, maintenance, tasks -----------------------------------------------------------


def test_hook_events_and_notifications(client: TestClient, app: Any, db: Session,
                                       monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services import hooks

    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(hooks, "emit", lambda db, name, payload, **kw: sent.append((name, payload)) or 1)
    events.emit(db, "vault.backup_failed", {"job_id": uuid.uuid4(), "error": "disk /srv/backups full",
                                            "will_retry": True})  # fmt: skip
    [(name, payload)] = sent
    assert name == "vault.backup_failed" and set(payload) == set(registry.event(name).payload)
    assert payload["error"] == "disk [path] full" and payload["policy_id"] is None

    admin = complete_setup(client)
    _person(admin, "listener", "user")
    listener = _user(db, "listener")
    assert events.notify_admins(db, "Backup failed", "See https://bucket/x", severity="critical",
                                data={"job_id": uuid.uuid4()}) == 1  # fmt: skip
    assert events.notify_user(db, listener.id, "Your restore finished")
    db.commit()
    rows = {
        (n.user_id, n.title, n.body)
        for n in db.scalars(select(Notification).where(Notification.category == "vault"))
    }
    assert rows == {
        (_user(db).id, "Backup failed", "See [address]"),
        (listener.id, "Your restore finished", ""),
    }
    with pytest.raises(ValueError, match="severity"):
        events.notify_admins(db, "x", severity="loud")


def test_bootstrap_and_maintenance_steps_fail_alone(db: Session, vault_dir: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.models import ScheduledTask
    from sonara.services import scheduling
    from sonara.worker import tasks_vault

    jobs.load_modules()  # the builders' own steps are registered before the lists are swapped
    ran: list[str] = []

    def broken(db: Session) -> None:
        raise RuntimeError("step broke")

    monkeypatch.setattr(bootstrap, "_steps", {})
    bootstrap.register("b.broken", broken, order=1)
    bootstrap.register("b.fine", lambda db: ran.append("bootstrap") or {"ok": 1}, order=2)
    summary = bootstrap.ensure_quietly()
    assert summary is not None and summary["builtin_created"] is True
    assert summary["steps"] == {"b.broken": {"error": "RuntimeError: step broke"}, "b.fine": {"ok": 1}}
    assert summary["sync"] == {"found": 0, "registered": 0, "copies": 0, "unreadable": 0}
    assert bootstrap.ensure_quietly()["builtin_created"] is False  # type: ignore[index]
    assert repository.read_header(LocalStore(paths.repo_dir())) is not None

    monkeypatch.setattr(maintenance, "_steps", {})
    maintenance.register("m.broken", broken, order=1)
    maintenance.register("m.fine", lambda db: ran.append("maintenance") or None, order=2)
    scheduling.ensure_system_schedules(db)
    db.commit()
    result = tasks_vault.vault_maintenance()
    assert result == {"m.broken": {"error": "RuntimeError: step broke"}, "m.fine": {}}
    assert ran == ["bootstrap", "bootstrap", "maintenance"]
    db.expire_all()
    task = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == "vault.maintenance"))
    assert task is not None and task.last_status == "failed" and task.last_error == "failed steps: m.broken"

    monkeypatch.setattr(jobs, "_policy_runner", [])
    assert tasks_vault.vault_policy(str(uuid.uuid4())) == {"skipped": "no_runner"}
    assert tasks_vault.vault_policy() == {"skipped": "no_policy"}
    seen: list[uuid.UUID] = []
    monkeypatch.setattr(jobs, "_policy_runner", [lambda db, pid: seen.append(pid) or {"job_id": "j"}])
    policy = uuid.uuid4()
    assert tasks_vault.vault_policy(str(policy)) == {"job_id": "j"} and seen == [policy]


# --- routes -------------------------------------------------------------------------------------------------------


def test_jobs_routes_visibility_controls_and_audit(client: TestClient, app: Any, db: Session,
                                                   dispatched: list[Any]) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    _person(admin, "guest", "restricted")
    listener, guest = _as(app, "listener"), _as(app, "guest")
    mine = jobs.create(db, "report", actor_id=_user(db, "listener").id, enqueue=False)
    db.commit()
    theirs = jobs.create(db, "verify", actor_id=_user(db).id, enqueue=False)
    db.commit()
    system = jobs.create(db, "gc", origin="system", enqueue=False)
    db.commit()

    assert guest.get(f"{API}/vault/jobs").status_code == 403
    page = listener.get(f"{API}/vault/jobs")
    assert page.status_code == 200, page.text
    assert [j["id"] for j in page.json()["items"]] == [str(mine.id)] and page.json()["next_cursor"] is None
    item = page.json()["items"][0]
    assert item["kind"] == "report" and item["status"] == "queued"
    assert not {"worker_id", "job_key", "heartbeat_at"} & set(item)
    everything = admin.get(f"{API}/vault/jobs").json()["items"]
    assert [j["id"] for j in everything] == [str(system.id), str(theirs.id), str(mine.id)]
    first = admin.get(f"{API}/vault/jobs", params={"limit": 2}).json()
    rest = admin.get(f"{API}/vault/jobs", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [j["id"] for j in first["items"] + rest["items"]] == [j["id"] for j in everything]
    assert [j["id"] for j in admin.get(f"{API}/vault/jobs", params={"kind": "verify"}).json()["items"]] == [
        str(theirs.id)
    ]
    assert admin.get(f"{API}/vault/jobs", params={"kind": "bogus"}).status_code == 400
    assert admin.get(f"{API}/vault/jobs", params={"cursor": "garbage"}).status_code == 400

    assert listener.get(f"{API}/vault/jobs/{theirs.id}").status_code == 404
    assert listener.post(f"{API}/vault/jobs/{theirs.id}/cancel").status_code == 404
    r = listener.post(f"{API}/vault/jobs/{mine.id}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled", r.text
    assert admin.post(f"{API}/vault/jobs/{system.id}/pause").json()["status"] == "paused"
    assert admin.post(f"{API}/vault/jobs/{system.id}/resume").json()["status"] == "queued"
    assert _vault_messages(dispatched) == [str(system.id)]
    db.expire_all()
    audited = {
        (a.action, a.target_id)
        for a in db.scalars(select(AuditLog).where(AuditLog.target_type == "vault_job"))
    }
    assert audited == {("vault.job.cancel", str(mine.id)), ("vault.job.pause", str(system.id)),
                       ("vault.job.resume", str(system.id))}  # fmt: skip

    # Sonara API keys never reach Vault, whatever their scopes
    token = admin.post(
        f"{API}/me/api-keys", json={"name": "k", "scopes": ["library:read", "library:write"]}
    ).json()["token"]
    with TestClient(app, base_url="http://testserver") as raw:
        r = raw.get(f"{API}/vault/jobs", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 403, r.text


def test_demo_guests_are_refused(app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.core.config import get_settings

    monkeypatch.setattr(get_settings(), "demo_mode", True)
    complete_setup(client)
    with TestClient(app, base_url="https://testserver", client=("203.0.113.21", 4000)) as c:
        guest = ApiClient(c)
        assert guest.post(f"{API}/auth/demo").status_code == 201
        r = guest.get(f"{API}/vault/jobs")
        assert r.status_code == 403 and r.json()["error"]["code"] == "demo_restricted", r.text


def test_settings_group_needs_vault_manage(client: TestClient, app: Any, db: Session) -> None:
    from sonara.services.settings import VaultSettings
    from sonara.services.vault import config

    admin = complete_setup(client)
    _person(admin, "librarian", "library_manager")
    librarian = _as(app, "librarian")
    current = admin.get(f"{API}/settings/vault")
    assert current.status_code == 200 and current.json()["max_concurrent_jobs"] == 1
    assert librarian.get(f"{API}/settings/vault").status_code == 403
    assert librarian.put(f"{API}/settings/vault", json=current.json()).status_code == 403
    for bad in ({"max_concurrent_jobs": 9}, {"protection": {"made.up": "off"}}, {"timezone": "Nowhere/Here"},
                {"protection": {"flow.checkpoint": "required"}},
                {"operation_destination_id": str(uuid.uuid4())}):  # fmt: skip
        assert admin.put(f"{API}/settings/vault", json={**current.json(), **bad}).status_code == 422, bad
    assert config.settings(db).max_concurrent_jobs == 1  # cached now
    r = admin.put(f"{API}/settings/vault", json={**current.json(), "max_concurrent_jobs": 2,
                                                 "protection": {"tracks.purge": "best_effort"}})  # fmt: skip
    assert r.status_code == 200, r.text
    saved = config.settings(db)  # the save dropped the cache
    assert saved.max_concurrent_jobs == 2 and saved.requirement("tracks.purge") == "best_effort"
    assert admin.get(f"{API}/settings/vault_recovery").status_code in (403, 404)
    assert VaultSettings.model_validate(admin.get(f"{API}/settings/vault").json()) == saved
