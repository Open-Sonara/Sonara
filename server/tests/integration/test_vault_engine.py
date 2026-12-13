"""Sonara Vault (Phase 40) recovery point creation: full, incremental and differential points of the database and
media on this server's folder, storage locations (moto S3) and encrypted repositories; dedupe across policies; one
destination failing; an outage mid-run resumed from its checkpoint; cancel; budgets; files that vanish or change
after the snapshot; secrets kept out of every object; the policy runner; a 100k-asset listing in bounded memory."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, LibraryScan, VaultObject, VaultPointCopy, VaultPolicy, VaultRecoveryPoint
from sonara.services.library import scanner
from sonara.services.vault import engine, jobs, keys, repository
from sonara.services.vault.store import open_store
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.vault_helpers import builtin_destination, run_jobs_inline
from tests.vault_helpers import job as fresh_job

pytestmark = pytest.mark.integration
API = "/api/v1"


def _library(client: TestClient, db: Session, music_dir: Path, count: int = 3) -> ApiClient:
    for i in range(count):
        make_mp3(music_dir / f"{i:02d} Song.mp3", title=f"Song {i}", album="Kept", seconds=1)
    admin = complete_setup(client)
    r = admin.post(f"{API}/library/roots", json={"name": "Music", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.expire_all()
    return admin


def _policy(db: Session, name: str, *, backup_type: str = "full", categories: list[str] | None = None,
            destinations: list[uuid.UUID] | None = None, full_every: dict[str, Any] | None = None) -> VaultPolicy:  # fmt: skip
    policy = VaultPolicy(name=name, backup_type=backup_type,
                         categories=categories or ["database", "configuration", "audio"],
                         destination_ids=destinations or [], schedule={"mode": "manual"}, full_every=full_every or {},
                         retention={"last": -1}, verification={}, restore_test={}, limits={}, failure={}, notify={}, state={})  # fmt: skip
    db.add(policy)
    db.commit()
    return policy


def _run(db: Session, dispatched: list[Any], **kwargs: Any) -> VaultRecoveryPoint:
    params: dict[str, Any] = {"policy_id": None, "kind": "full", "categories": ["database", "audio"],
                              "destination_ids": [], "origin": "manual", "actor_id": None}  # fmt: skip
    params.update(kwargs)
    queued = engine.create_point(db, **params)
    db.commit()
    run_jobs_inline(dispatched)
    done = fresh_job(db, queued.id)
    point = db.get(VaultRecoveryPoint, queued.id)
    assert point is not None, (done.status, done.error)
    return point


def _entries(
    db: Session, point: VaultRecoveryPoint, destination_id: uuid.UUID | None = None, part: str = "files"
) -> list[dict[str, Any]]:
    from sonara.models import VaultDestination

    copy = db.scalar(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id, *(
        [VaultPointCopy.destination_id == destination_id] if destination_id else [])))  # fmt: skip
    assert copy is not None
    destination = db.get(VaultDestination, copy.destination_id)
    assert destination is not None
    store = open_store(db, destination)
    encryption = keys.encryption_for(db, destination, reading=True)
    manifest = repository.read_point_manifest(store, point.id, encryption)
    if not manifest.get(part):
        return []
    path = repository.cached_jsonl(store, destination.id, manifest[part]["object"], encryption,
                                   plaintext_sha256=bytes.fromhex(manifest[part]["sha256"]))  # fmt: skip
    return list(repository.read_jsonl(path))


def test_full_point_of_database_and_audio(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any]
) -> None:
    _library(client, db, music_dir)
    destination = builtin_destination(db)
    point = _run(db, dispatched)
    assert point.status == "complete", point.error
    assert point.kind == "full" and point.verification == "uploaded"
    assert point.coverage["categories"]["database"]["state"] == "complete"
    assert point.coverage["categories"]["audio"]["state"] == "complete"
    assert point.counts["assets"] == 3 and point.counts["rows"] > 0
    entries = _entries(db, point)
    assert len(entries) == 3 and {e["state"] for e in entries} == {"stored"}
    entries_by_track = {e["track"]: e for e in entries}
    files = {a.id: a for a in db.scalars(select(AudioFile))}
    for entry in entries:
        audio = files[uuid.UUID(entry["id"])]
        data = (music_dir / audio.relative_path).read_bytes()
        assert entry["sha256"] == hashlib.sha256(data).hexdigest() and entry["size"] == len(data)
        assert entry["track"] == str(audio.track_id) and entry["path"] == audio.relative_path
    copy = db.scalar(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id))
    assert copy is not None and copy.state == "stored" and copy.destination_id == destination.id
    objects = db.scalars(select(VaultObject).where(VaultObject.destination_id == destination.id))
    assert {o.kind for o in objects} >= {"audio", "database", "manifest", "catalog", "config"}
    # The catalog index keeps the ids a restore's Explorer filters by (restrictions, albums, artists, folders).
    catalog = _entries(db, point, part="catalog")
    tracks = [line for line in catalog if line["k"] == "track"]
    assert len(tracks) == 3 and catalog[-1]["k"] == "counts" and catalog[-1]["track"] == 3
    for line in tracks:
        audio = next(a for a in files.values() if str(a.track_id) == line["id"])
        assert (
            line["album_id"] and line["artist_ids"] and line["library_root_id"] == str(audio.library_root_id)
        )
        assert line["audio_size"] == entries_by_track[line["id"]]["size"]
    assert all(line.get("owner_id") for line in catalog if line["k"] == "playlist")


def _hooks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(hooks, "emit", lambda db, name, payload, **kw: sent.append((name, payload)) or 1)
    return sent


def _rescan(db: Session) -> None:
    scan, _ = scanner.request_scan(db, root_id=None, kind="full", trigger="manual", enqueue=False)
    db.commit()
    assert scanner.run_scan(scan.id) == "completed"
    db.expire_all()


def _by_path(entries: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(e["op"], e["path"]): e for e in entries}


def test_point_events_and_hook(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    _library(client, db, music_dir, count=1)
    builtin_destination(db)
    sent = _hooks(monkeypatch)
    point = _run(db, dispatched, categories=["database", "configuration", "audio"])
    names = [name for name, _ in sent]
    assert names.index("vault.backup_started") < names.index("vault.backup_completed")
    assert "vault.recovery_point_created" in names
    completed = dict(sent)["vault.backup_completed"]
    assert completed["status"] == "complete" and completed["point_id"] == str(point.id)
    assert completed["assets"] == 1 and completed["origin"] == "manual"
    legacy = dict(sent)["backup.completed"]
    assert legacy["backup_id"] == str(point.id) and legacy["kind"] == "manual"
    assert legacy["filename"] == engine.download_name(point) and legacy["size_bytes"] > 0
    for _, payload in sent:  # no paths, object names or key ids in events
        text = json.dumps(payload, default=str)
        assert str(music_dir) not in text and "objects/" not in text and str(vault_dir) not in text


def test_full_incremental_differential_chain(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any]
) -> None:
    _library(client, db, music_dir)
    builtin_destination(db)
    policy = _policy(db, "Nightly", backup_type="incremental", full_every={"runs": 3})
    run = {"policy_id": policy.id, "kind": "incremental", "categories": ["database", "audio"]}

    first = _run(db, dispatched, **run)
    assert first.status == "complete" and first.kind == "full" and first.parent_id is None
    assert first.coverage["full_reason"] == "no_base"
    assert {e["path"] for e in _entries(db, first)} == {"00 Song.mp3", "01 Song.mp3", "02 Song.mp3"}

    make_mp3(music_dir / "00 Song.mp3", title="Song 0 (remastered)", album="Kept", seconds=2)
    (music_dir / "01 Song.mp3").unlink()
    make_mp3(music_dir / "03 Song.mp3", title="Song 3", album="Kept", seconds=1)
    _rescan(db)
    second = _run(db, dispatched, **run)
    assert second.status == "complete", second.error
    assert second.kind == "incremental" and second.parent_id == first.id and second.base_id == first.id
    changes = _by_path(_entries(db, second))
    assert set(changes) == {("add", "00 Song.mp3"), ("add", "03 Song.mp3"), ("del", "01 Song.mp3")}
    assert changes[("add", "00 Song.mp3")]["sha256"] == hashlib.sha256(
        (music_dir / "00 Song.mp3").read_bytes()).hexdigest()  # fmt: skip
    assert second.counts["deleted"] == 1 and second.counts["unchanged"] == 1

    make_mp3(music_dir / "02 Song.mp3", title="Song 2 (live)", album="Kept", seconds=2)
    _rescan(db)
    third = _run(db, dispatched, **{**run, "kind": "differential"})
    assert third.kind == "differential" and third.parent_id == first.id and third.base_id == first.id
    assert set(_by_path(_entries(db, third))) == {("add", "00 Song.mp3"), ("add", "02 Song.mp3"),
                                                  ("add", "03 Song.mp3"), ("del", "01 Song.mp3")}  # fmt: skip

    fourth = _run(db, dispatched, **run)  # two points since the full: full_every runs=3 starts a new chain
    assert fourth.kind == "full" and fourth.parent_id is None
    assert fourth.coverage["full_reason"] == "full_every_runs"
    assert {e["path"] for e in _entries(db, fourth)} == {"00 Song.mp3", "02 Song.mp3", "03 Song.mp3"}
    fifth = _run(db, dispatched, **run)
    assert fifth.kind == "incremental" and fifth.parent_id == fourth.id and _entries(db, fifth) == []


def test_unchanged_assets_are_not_uploaded_again_across_policies(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any]
) -> None:
    _library(client, db, music_dir)
    destination = builtin_destination(db)
    one = _policy(db, "One", categories=["audio"])
    two = _policy(db, "Two", categories=["database", "audio"])
    first = _run(db, dispatched, policy_id=one.id, kind="media", categories=["audio"])
    assert first.status == "complete", first.error
    audio_objects = db.scalar(select(func.count()).select_from(VaultObject).where(
        VaultObject.destination_id == destination.id, VaultObject.kind == "audio"))  # fmt: skip
    assert audio_objects == 3 and first.counts["objects_new"] >= 3

    second = _run(db, dispatched, policy_id=two.id, kind="full", categories=["database", "audio"])
    assert second.status == "complete", second.error
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(VaultObject).where(
        VaultObject.destination_id == destination.id, VaultObject.kind == "audio")) == 3  # fmt: skip
    entries = _entries(db, second)
    assert len(entries) == 3 and {e["state"] for e in entries} == {"stored"}
    first_objects = {e["path"]: e["obj"] for e in _entries(db, first)}
    assert {e["path"]: e["obj"] for e in entries} == first_objects  # the same objects, not new ones
    audio_bytes = sum((music_dir / p).stat().st_size for p in first_objects)
    copy = db.scalar(select(VaultPointCopy).where(VaultPointCopy.point_id == second.id))
    assert copy is not None and copy.bytes_new < audio_bytes  # only the database, lists and manifest


def test_files_vanished_or_changed_after_the_snapshot(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any]
) -> None:
    _library(client, db, music_dir)
    builtin_destination(db)
    (music_dir / "01 Song.mp3").unlink()  # gone before capture, still in the database
    with open(music_dir / "02 Song.mp3", "ab") as handle:  # rewritten after the scan
        handle.write(b"\x00" * 512)
    point = _run(db, dispatched)
    assert point.status == "partial"
    audio = point.coverage["categories"]["audio"]
    assert audio["state"] == "partial" and set(audio["reasons"]) == {
        "missing_at_capture",
        "changed_at_capture",
    }
    states = {e["path"]: e["state"] for e in _entries(db, point)}
    assert states == {"00 Song.mp3": "stored", "01 Song.mp3": "missing_at_capture",
                      "02 Song.mp3": "changed_at_capture"}  # fmt: skip
    assert point.coverage["categories"]["database"]["state"] == "complete"
    assert "vanished" in (point.error or "") and point.instance_complete is False


def test_budget_exhausted_keeps_the_database_and_skips_media(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.vault import budgets

    _library(client, db, music_dir)
    builtin_destination(db)
    policy = _policy(db, "Capped", categories=["database", "audio"])
    asked: list[int] = []
    recorded: list[int] = []

    def check(db: Session, *, policy_id: Any, destination_id: Any, size: int, direction: str) -> str | None:
        asked.append(size)
        return None if len(asked) <= 2 else "transfer_limit"  # the database and one song fit

    monkeypatch.setattr(budgets, "check_object", check)
    monkeypatch.setattr(budgets, "record_transfer", lambda db, **kw: recorded.append(kw["uploaded"]))
    sent = _hooks(monkeypatch)
    point = _run(db, dispatched, policy_id=policy.id)
    assert point.status == "partial"
    assert point.coverage["categories"]["database"]["state"] == "complete"
    audio = point.coverage["categories"]["audio"]
    assert audio["state"] == "partial" and audio["reasons"] == ["skipped_budget"]
    states = sorted(e["state"] for e in _entries(db, point))
    assert states == ["skipped_budget", "skipped_budget", "stored"]
    assert point.coverage["budget"] == "transfer_limit"
    quota = [p for name, p in sent if name == "vault.backup_quota_reached"]
    assert quota and quota[0]["reason"] == "transfer_limit" and quota[0]["policy_id"] == str(policy.id)
    assert sum(recorded) > 0


def test_one_destination_failing_leaves_a_partial_point(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any], moto_s3: str
) -> None:
    from tests.storage_helpers import s3_client
    from tests.vault_helpers import moto_destination

    admin = _library(client, db, music_dir, count=2)
    local = builtin_destination(db)
    remote, made = moto_destination(db, admin, moto_s3)
    s3 = s3_client(moto_s3)
    for item in s3.list_objects_v2(Bucket=made["bucket"]).get("Contents", []):
        s3.delete_object(Bucket=made["bucket"], Key=item["Key"])
    s3.delete_bucket(Bucket=made["bucket"])  # the provider loses the bucket
    point = _run(db, dispatched, destination_ids=[local.id, remote.id])
    assert point.status == "partial"
    copies = {
        c.destination_id: c
        for c in db.scalars(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id))
    }
    assert copies[local.id].state == "stored" and copies[remote.id].state == "failed"
    assert point.coverage["destinations"][str(remote.id)]["state"] == "failed"
    assert point.coverage["categories"]["audio"]["state"] == "complete"
    assert "1 of 2 destinations failed" in (point.error or "")
    assert len(_entries(db, point, local.id)) == 2


def _interrupt_after(monkeypatch: pytest.MonkeyPatch, count: int, action: Any) -> list[str]:
    """Run ``action()`` once after the ``count``-th asset was captured (each asset is its own checkpoint)."""
    original = engine._Run._capture
    seen: list[str] = []

    def capture(self: Any, asset: dict[str, Any], *args: Any) -> Any:
        result = original(self, asset, *args)
        seen.append(asset["path"])
        if len(seen) == count:
            action(self)
        return result

    monkeypatch.setattr(engine, "BATCH", 1)
    monkeypatch.setattr(engine._Run, "_capture", capture)
    return seen


def test_cancel_and_pause_mid_run(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.db.session import session_scope

    _library(client, db, music_dir)
    destination = builtin_destination(db)
    earlier = _run(db, dispatched, categories=["database"], kind="metadata")
    assert earlier.status == "complete"

    def control(name: str) -> Any:
        def act(run: Any) -> None:
            with session_scope() as other:
                row = other.get(jobs.VaultJob, run.job.id)
                getattr(jobs, name)(other, row)

        return act

    sent = _hooks(monkeypatch)
    _interrupt_after(monkeypatch, 1, control("cancel"))
    queued = engine.create_point(db, policy_id=None, kind="full", categories=["database", "audio"],
                                 destination_ids=[], origin="manual", actor_id=None)  # fmt: skip
    db.commit()
    assert run_jobs_inline(dispatched) == ["cancelled"]
    point = db.get(VaultRecoveryPoint, queued.id)
    assert point is not None and point.status == "failed" and "cancelled" in (point.error or "")
    assert db.scalar(select(VaultPointCopy.state).where(VaultPointCopy.point_id == point.id)) == "failed"
    assert not any(name == "vault.backup_failed" for name, _ in sent)  # a cancel isn't a failure
    db.refresh(earlier)
    assert earlier.status == "complete"
    store = open_store(db, destination)
    assert repository.read_point_manifest(store, earlier.id)["status"] == "complete"
    assert not store.exists(repository.point_manifest_name(point.id, repository.NONE))

    seen = _interrupt_after(monkeypatch, 2, control("pause"))
    queued = engine.create_point(db, policy_id=None, kind="full", categories=["database", "audio"],
                                 destination_ids=[], origin="manual", actor_id=None)  # fmt: skip
    db.commit()
    assert run_jobs_inline(dispatched) == ["paused"]
    paused = fresh_job(db, queued.id)
    assert paused.progress["assets_done"] == 2
    jobs.resume(db, paused)
    db.commit()
    assert run_jobs_inline(dispatched) == ["completed"]
    point = db.get(VaultRecoveryPoint, queued.id)
    assert point is not None and point.status == "complete"
    entries = _entries(db, point)
    assert sorted(e["path"] for e in entries) == ["00 Song.mp3", "01 Song.mp3", "02 Song.mp3"]
    assert seen[:2] == ["00 Song.mp3", "01 Song.mp3"] and len(seen) == 3  # nothing captured twice


def test_outage_mid_run_resumes_from_the_checkpoint(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any], moto_server: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from moto.server import ThreadedMotoServer

    from tests.vault_helpers import moto_destination

    admin = _library(client, db, music_dir, count=4)
    remote, _ = moto_destination(db, admin, moto_server.endpoint)
    port = int(moto_server.endpoint.rsplit(":", 1)[1])
    seen = _interrupt_after(monkeypatch, 2, lambda run: moto_server.stop())  # the provider goes away
    queued = engine.create_point(db, policy_id=None, kind="full", categories=["database", "audio"],
                                 destination_ids=[remote.id], origin="manual", actor_id=None)  # fmt: skip
    db.commit()
    statuses = run_jobs_inline(dispatched)
    waiting = fresh_job(db, queued.id)
    assert statuses == ["waiting"] and waiting.waiting_for in ("retry", "transfer"), (
        waiting.status,
        waiting.error,
    )
    point = db.get(VaultRecoveryPoint, queued.id)
    assert point is not None and point.status == "creating"
    boundary = dict(point.boundary)
    assert waiting.progress["assets_done"] == 2 and waiting.progress["phase"] == "destinations"

    restarted = ThreadedMotoServer(ip_address="127.0.0.1", port=port, verbose=False)  # "restart": same data
    restarted.start()
    try:
        waiting.next_attempt_at = (
            waiting.next_attempt_at.replace(year=2000) if waiting.next_attempt_at else None
        )
        db.commit()
        jobs.reconcile(db)
        db.commit()
        assert run_jobs_inline(dispatched)[-1] == "completed"
        db.expire_all()
        point = db.get(VaultRecoveryPoint, queued.id)
        assert point is not None and point.status == "complete", point.error
        assert point.boundary == boundary  # the snapshot wasn't taken again
        entries = _entries(db, point)
        assert sorted(e["path"] for e in entries) == [f"{i:02d} Song.mp3" for i in range(4)]
        assert seen[:2] == ["00 Song.mp3", "01 Song.mp3"]
        assert "00 Song.mp3" not in seen[2:] and "01 Song.mp3" not in seen[2:]  # resumed after the checkpoint
        assert fresh_job(db, queued.id).attempts == 2
    finally:
        restarted.stop()


def _plain_objects(destination_id: uuid.UUID) -> dict[str, bytes]:
    """Every object of this server's (unencrypted) repository as plaintext: gzip files unpacked, the database
    archive's members joined."""
    import gzip
    import io
    import tarfile

    from sonara.services.vault import paths

    out: dict[str, bytes] = {}
    for path in paths.repo_dir().rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
            if len(data) > 262 and data[257:262] == b"ustar":
                with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                    data = b"\n".join(
                        archive.extractfile(m).read() for m in archive.getmembers() if m.isfile()
                    )  # type: ignore[union-attr]
        out[path.relative_to(paths.repo_dir()).as_posix()] = data
    return out


def test_secrets_never_reach_the_objects(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any], moto_s3: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.core.config import get_settings
    from tests.helpers import ADMIN
    from tests.storage_helpers import SECRET_KEY, s3_location

    admin = _library(client, db, music_dir, count=1)
    s3_location(admin, moto_s3)  # a provider credential, stored encrypted
    token = admin.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["library:read"]}).json()["token"]
    settings = get_settings()
    monkeypatch.setattr(settings, "secret_key", None)  # the key lives in a file this time
    key_file = settings.resolved_config_dir / "secret.key"
    key_file.parent.mkdir(parents=True, exist_ok=True)
    existed = key_file.exists()
    if not existed:
        key_file.write_text("a-secret-key-file-for-the-vault-secrets-test-0123456789", encoding="utf-8")
    key_bytes = key_file.read_bytes()
    categories = ["database", "configuration", "secret_key", "audio"]
    try:
        destination = builtin_destination(db)
        policy = _policy(db, "Keyed", backup_type="incremental", categories=categories)
        point = _run(db, dispatched, policy_id=policy.id, kind="incremental", categories=categories)
        again = _run(db, dispatched, policy_id=policy.id, kind="incremental", categories=categories)
    finally:
        if not existed:
            key_file.unlink()
    assert point.status == "complete", point.error
    assert point.kind == "full" and again.kind == "incremental" and again.status == "complete", again.error
    assert point.coverage["categories"]["secret_key"]["state"] == "complete"
    objects = _plain_objects(destination.id)
    holding_key = [name for name, data in objects.items() if key_bytes in data]
    assert len(holding_key) == 1 and objects[holding_key[0]] == key_bytes  # only its own object, stored once
    # Every point that stores the key lists it in its files list, outside the incremental comparison.
    for made in (point, again):
        keyed = [e for e in _entries(db, made) if e.get("c") == "secret_key"]
        assert len(keyed) == 1 and keyed[0]["path"] == "config/secret.key" and keyed[0]["t"] == "file"
        assert (
            keyed[0]["obj"] == holding_key[0] and keyed[0]["sha256"] == hashlib.sha256(key_bytes).hexdigest()
        )
    assert [e.get("c") for e in _entries(db, again)] == ["secret_key"]  # no audio changes, no del
    for name, data in objects.items():
        for secret in (SECRET_KEY.encode(), ADMIN["password"].encode(), token.encode()):
            assert secret not in data, name
    manifest = repository.read_point_manifest(open_store(db, destination), point.id)
    config_name, catalog_name = manifest["config"]["object"], manifest["catalog"]["object"]
    for name in (config_name, catalog_name, f"points/{point.id}.json", f"points/{point.id}.files.jsonl.gz"):
        data = objects[name]
        assert b"gAAAAA" not in data and b"$argon2" not in data, name
        assert str(music_dir).encode() not in data and str(vault_dir).encode() not in data, name
    config = json.loads(objects[config_name])
    assert config["format"] == "sonara-vault-config" and config["storage"]["providers"]
    assert all("credential" not in json.dumps(p).lower() or "secret" not in json.dumps(p).lower()
               for p in config["storage"]["providers"])  # fmt: skip


def test_encrypted_destination_round_trip(
    client: TestClient,
    db: Session,
    music_dir: Path,
    vault_dir: Path,
    dispatched: list[Any],
    moto_s3: str,
    tmp_path: Path,
) -> None:
    import os
    import re
    import shutil
    import subprocess

    from tests.storage_helpers import s3_client
    from tests.vault_helpers import make_key, moto_destination

    admin = _library(client, db, music_dir, count=2)
    key, kit = make_key(db)
    db.commit()
    destination, made = moto_destination(db, admin, moto_s3, encrypted=True, key=key)
    point = _run(db, dispatched, destination_ids=[destination.id])
    assert point.status == "complete", point.error
    s3 = s3_client(moto_s3)
    stored = {o["Key"]: s3.get_object(Bucket=made["bucket"], Key=o["Key"])["Body"].read()
              for o in s3.list_objects_v2(Bucket=made["bucket"]).get("Contents", [])}  # fmt: skip
    songs = {p.name: p.read_bytes() for p in music_dir.glob("*.mp3")}
    for data in songs.values():
        plain = hashlib.sha256(data).hexdigest()
        assert not any(plain in k for k in stored)  # names don't give the content away
        assert not any(data[:4096] in v for v in stored.values())
    entries = _entries(db, point)  # Sonara reads it back with its key
    assert sorted(e["path"] for e in entries) == sorted(songs)
    folder = os.environ.get("SONARA_TEST_AGE_DIR")
    age = shutil.which("age", path=folder) if folder else shutil.which("age")
    if age is None:
        pytest.skip("the age command line isn't installed (Sonara's own round trip passed)")
    identity = re.search(r"AGE-SECRET-KEY-1[0-9A-Z]+", kit or "")
    assert identity is not None
    identity_file = tmp_path / "kit.txt"
    identity_file.write_text(identity.group(0) + "\n")
    for entry in entries:
        [object_key] = [k for k in stored if k.endswith(entry["obj"])]
        sealed = tmp_path / "object.age"
        sealed.write_bytes(stored[object_key])
        out = subprocess.run([age, "-d", "-i", str(identity_file), str(sealed)],  # noqa: S603 - fixed arguments
                             check=True, capture_output=True).stdout  # fmt: skip
        assert out == songs[entry["path"]]


def test_policy_runner_overlap_and_failures(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.models import VaultAlert, VaultDestination

    _library(client, db, music_dir, count=1)
    destination = builtin_destination(db)
    policy = _policy(db, "Nightly", categories=["database"], destinations=[destination.id])
    policy.backup_type = "metadata"
    db.commit()
    started = jobs.run_policy(policy.id)
    assert set(started) == {"job_id"}
    again = jobs.run_policy(policy.id)  # the first run hasn't finished: skipped, counted
    assert again == {"skipped": "overlap", "job_id": started["job_id"]}
    db.expire_all()
    assert policy.state["skipped"] == 1 and policy.state["last_skip_reason"] == "overlap"
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert policy.state["last_status"] == "complete" and policy.state["consecutive_failures"] == 0

    off = VaultDestination(name="Old disk", kind="builtin", enabled=False, repository_id=uuid.uuid4())
    policy.destination_ids = [destination.id, uuid.uuid4()]  # one destination is gone
    db.commit()
    for _ in range(2):
        failed = jobs.run_policy(policy.id)
        assert "failed" in failed and "no longer exists" in failed["failed"]
    db.expire_all()
    assert policy.state["consecutive_failures"] == 2
    alert = db.scalar(
        select(VaultAlert).where(VaultAlert.kind == "backup_failed", VaultAlert.resolved_at.is_(None))
    )
    assert alert is not None and alert.severity == "critical" and alert.subject_id == str(policy.id)
    del off

    policy.destination_ids = [destination.id]
    db.commit()
    jobs.run_policy(policy.id)
    assert run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert db.scalar(select(VaultAlert.resolved_at).where(VaultAlert.id == alert.id)) is not None


def test_a_large_listing_streams_in_bounded_memory(
    client: TestClient, db: Session, music_dir: Path, vault_dir: Path, tmp_path: Path
) -> None:
    import tracemalloc

    from sqlalchemy import text

    from sonara.services.vault import engine_media

    admin = complete_setup(client)
    assert admin.post(f"{API}/library/roots", json={"name": "Big", "path": str(music_dir)}).status_code == 201
    db.execute(text(
        "INSERT INTO audio_files (id, library_root_id, relative_path, size_bytes, mtime, codec, container, status) "
        "SELECT gen_random_uuid(), r.id, 'Artist ' || (n / 100) || '/Song ' || n || '.flac', 30000000, now(), "
        "'flac', 'flac', 'present' FROM library_roots r, generate_series(1, 100000) AS n"))  # fmt: skip
    db.commit()
    target = tmp_path / "listing.jsonl"
    tracemalloc.start()
    try:
        summary = engine_media.write_listing(db, target, engine_media.Selection(frozenset({"audio"})))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert summary["lines"] == 100_000 and summary["categories"]["audio"]["bytes"] == 100_000 * 30_000_000
    assert sum(1 for _ in target.open(encoding="utf-8")) == 100_000
    assert peak < 64 * 1024 * 1024, f"the listing held {peak / 1024 / 1024:.0f} MB"


def test_time_machine_images_are_kept_with_the_originals(db: Session, tmp_path: Path) -> None:
    """Phase 41: the images of memories and life chapters (``<data dir>/timemachine/images``) are listed with the
    kept originals, read from their folder, and a whole-server recovery puts them back where their rows point."""
    from sonara.core.config import get_settings
    from sonara.services.timemachine import images
    from sonara.services.vault import engine_media

    folder = images.images_dir() / str(uuid.uuid4())
    folder.mkdir(parents=True)
    (folder / "picture.webp").write_bytes(b"RIFF\x10\x00\x00\x00WEBPVP8 ")
    try:
        target = tmp_path / "listing.jsonl"
        summary = engine_media.write_listing(db, target, engine_media.Selection(frozenset({"originals"})))
        listed = [json.loads(line) for line in target.open(encoding="utf-8")]
        [item] = [
            i for i in listed if i.get("base") == "timemachine/images" and i["rel"].startswith(folder.name)
        ]
        assert (item["c"], item["t"], item["path"], item["size"]) == (
            "originals",
            "file",
            f"timemachine/images/{folder.name}/picture.webp",
            16,
        )
        assert summary["categories"]["originals"]["assets"] >= 1
        found = engine_media.Sources(db, {"media": summary}).local_path(item)
        assert found is not None and found.resolve() == (folder / "picture.webp").resolve()
        # whole-server recovery writes "file" entries under the data folder by their path
        assert (get_settings().data_dir / item["path"]).resolve() == (folder / "picture.webp").resolve()
    finally:
        for child in folder.iterdir():
            child.unlink()
        folder.rmdir()
