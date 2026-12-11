"""``sonara vault points|verify|restore`` (Phase 40, decisions §11, spec 55.28): listing and verifying a repository with
no database (a folder and an S3 bucket), every key path (recovery kit, passphrase, offline key) and wrong keys
refused cleanly, malicious repositories refused before anything is written, and a complete instance restore into an
empty database with folder, bucket and endpoint remapping, damaged and read-only media, the secret key, revoked
credentials, recovery mode and a resumed run that doesn't restore the database twice."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara import cli
from sonara.core.config import get_settings
from sonara.db import session as db_session
from sonara.models import (
    ApiKey,
    AuthSession,
    LibraryRoot,
    StorageLocation,
    StorageProvider,
    VaultKey,
    VaultRecoveryPoint,
    VaultRestore,
)
from sonara.services import backup
from sonara.services.vault import config as vault_config
from sonara.services.vault import crypto, keys, paths, recovery_instance
from tests.helpers import complete_setup
from tests.storage_helpers import ACCESS_KEY, REGION, SECRET_KEY, create_local_location, s3_location
from tests.vault_helpers import (
    FileSpec,
    builtin_destination,
    location_destination,
    make_point,
    moto_destination,
    temp_database,
)

pytestmark = pytest.mark.integration
API = "/api/v1"
PASSPHRASE = "seven tired otters juggle 42 lanterns"


def _cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(["vault", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _reset_engine() -> None:
    if db_session.get_engine.cache_info().currsize:
        db_session.get_engine().dispose()
    db_session.get_engine.cache_clear()
    db_session.get_sessionmaker.cache_clear()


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


@contextlib.contextmanager
def _installation(monkeypatch: pytest.MonkeyPatch, url: str) -> Iterator[None]:
    """This installation's database is ``url`` (the new, empty server) for the duration."""
    db_session.get_engine.cache_clear()
    db_session.get_sessionmaker.cache_clear()
    with monkeypatch.context() as m:
        m.setattr(get_settings(), "database_url", url)
        vault_config.invalidate()
        try:
            yield
        finally:
            _reset_engine()
            vault_config.invalidate()
    db_session.get_engine.cache_clear()
    db_session.get_sessionmaker.cache_clear()


def _object_file(repo: Path, data: bytes) -> Path:
    name = crypto.object_name(hashlib.sha256(data).digest(), None)
    return repo.joinpath(*name.split("/"))


def _flip(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))


def test_points_and_verify_read_a_folder_without_the_database(
    client: TestClient,
    db: Session,
    vault_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    complete_setup(client)
    destination = builtin_destination(db)
    one, two = b"one " * 3000, b"two " * 3000
    first = make_point(db, destination, files=[FileSpec("A/one.flac", one), FileSpec("A/two.flac", two)])
    second = make_point(
        db, destination, files=[FileSpec("A/three.flac", b"three " * 3000)], note="before the move"
    )
    repo = paths.repo_dir()
    with _offline(monkeypatch):
        code, out, err = _cli(capsys, "points", "--repo", str(repo), "--json")
        assert code == 0, err
        listed = json.loads(out)
        assert listed["encrypted"] is False and listed["repository_id"] == str(destination.repository_id)
        assert [p["id"] for p in listed["points"]] == [str(first.id), str(second.id)]
        assert listed["points"][1]["note"] == "before the move" and listed["points"][0]["database"] is True
        code, out, _ = _cli(capsys, "points", "--repo", str(repo))
        assert code == 0 and "2 recovery points" in out and str(second.id) in out

        code, out, err = _cli(capsys, "verify", "--repo", str(repo), "--point", str(first.id))
        assert code == 0, out + err
        assert "passed at level database" in out
        code, out, _ = _cli(capsys, "verify", "--repo", str(repo), "--point", str(first.id), "--level", "checksum",
                            "--json")  # fmt: skip
        report = json.loads(out)
        assert (
            code == 0 and report["failed"] == 0 and report["checked"] >= 4
        )  # database, files list, two files

        _flip(_object_file(repo, two))
        code, out, _ = _cli(
            capsys, "verify", "--repo", str(repo), "--point", str(first.id), "--level", "existence"
        )
        assert code == 0  # it's there and the right size
        code, out, _ = _cli(
            capsys, "verify", "--repo", str(repo), "--point", str(first.id), "--level", "checksum"
        )
        assert code == 2 and "FAILED" in out
        code, out, _ = _cli(
            capsys, "verify", "--repo", str(repo), "--point", str(second.id), "--level", "checksum"
        )
        assert code == 0  # the other point doesn't hold it

        code, _, err = _cli(capsys, "verify", "--repo", str(repo), "--point", "nope")
        assert code == 1 and "--point takes a recovery point id" in err
        code, _, err = _cli(capsys, "verify", "--repo", str(repo), "--point", str(uuid.uuid4()))
        assert code == 1 and "manifest isn't in the repository" in err
        code, _, err = _cli(capsys, "points", "--repo", str(vault_dir / "nowhere"))
        assert code == 1 and "no folder" in err
        code, _, err = _cli(capsys, "points", "--repo", "ftp://example.org/x")
        assert code == 1 and "s3://bucket/prefix" in err


def test_points_and_verify_read_a_bucket_without_the_database(
    client: TestClient,
    db: Session,
    vault_dir: Path,
    moto_s3: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    admin = complete_setup(client)
    destination, made = moto_destination(db, admin, moto_s3)
    point = make_point(db, destination, files=[FileSpec("A/one.flac", b"cloud " * 3000)])
    repo = f"s3://{made['bucket']}/{destination.prefix}"
    credentials = tmp_path / "credentials"
    credentials.write_text(
        f"[backup]\naws_access_key_id = {ACCESS_KEY}\naws_secret_access_key = {SECRET_KEY}\n"
    )
    with _offline(monkeypatch):
        monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
        monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)
        code, out, err = _cli(capsys, "points", "--repo", repo, "--endpoint", moto_s3, "--region", REGION,
                              "--credentials-file", str(credentials), "--profile", "backup", "--json")  # fmt: skip
        assert code == 0, err
        assert [p["id"] for p in json.loads(out)["points"]] == [str(point.id)]
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", ACCESS_KEY)
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", SECRET_KEY)
        code, out, err = _cli(capsys, "verify", "--repo", repo, "--endpoint", moto_s3, "--region", REGION,
                              "--point", str(point.id))  # fmt: skip
        assert code == 0, out + err
        code, _, err = _cli(capsys, "points", "--repo", repo, "--endpoint", moto_s3, "--region", REGION,
                            "--credentials-file", str(credentials))  # fmt: skip
        assert code == 1 and "no [default] profile" in err
    assert SECRET_KEY not in out + err


def test_every_recovery_path_opens_an_encrypted_repository(
    client: TestClient,
    db: Session,
    vault_dir: Path,
    music_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    admin = complete_setup(client)
    folder = music_dir / "vault-cli"
    folder.mkdir()
    location = create_local_location(admin, str(folder))
    destination = location_destination(db, location["id"], encrypted=True)
    key = db.get(VaultKey, destination.key_id)
    assert key is not None
    point = make_point(db, destination, files=[FileSpec("A/one.flac", b"secret song " * 2000)])
    kit = tmp_path / "kit.txt"
    kit.write_text(keys.recovery_kit(db, key))
    keys.set_passphrase(db, key, PASSPHRASE)
    offline = crypto.generate_identity()
    keys.add_offline_recipient(db, key, label="Home", recipient=offline.recipient)
    db.commit()
    identity = tmp_path / "offline-key.txt"
    identity.write_text(
        f"# created: by age-keygen -pq=false\n# public key: {offline.recipient}\n{offline.identity}\n"
    )
    wrong = tmp_path / "wrong-kit.txt"
    wrong.write_text(crypto.generate_identity().identity + "\n")
    stranger = tmp_path / "stranger.txt"
    stranger.write_text(crypto.generate_identity().identity + "\n")
    huge = tmp_path / "huge.txt"
    huge.write_bytes(b"#" * (70 * 1024))
    repo = str(folder / destination.prefix)
    monkeypatch.setenv("SONARA_TEST_VAULT_PASSPHRASE", PASSPHRASE)
    monkeypatch.setenv("SONARA_TEST_WRONG_PASSPHRASE", "not the passphrase at all")
    printed: list[str] = []
    with _offline(monkeypatch):
        code, _, err = _cli(capsys, "points", "--repo", repo)
        assert code == 1 and "This repository is encrypted" in err
        for key_args in (["--key-file", str(kit)], ["--passphrase-env", "SONARA_TEST_VAULT_PASSPHRASE"],
                         ["--identity-file", str(identity)]):  # fmt: skip
            code, out, err = _cli(capsys, "verify", "--repo", repo, "--point", str(point.id), *key_args)
            assert code == 0, (key_args, out, err)
            printed.append(out + err)
            code, out, err = _cli(capsys, "points", "--repo", repo, "--json", *key_args)
            assert code == 0 and json.loads(out)["points"][0]["key_id"] == key.key_id
            printed.append(out + err)

        code, out, err = _cli(
            capsys, "verify", "--repo", repo, "--point", str(point.id), "--key-file", str(wrong)
        )
        assert code == 1 and "doesn't open this recovery point" in err and "Traceback" not in err
        code, out, err = _cli(capsys, "points", "--repo", repo, "--key-file", str(wrong))
        assert code == 0 and "the key doesn't open it" in out
        code, _, err = _cli(
            capsys, "points", "--repo", repo, "--passphrase-env", "SONARA_TEST_WRONG_PASSPHRASE"
        )
        assert code == 1 and "doesn't open any key" in err
        code, _, err = _cli(
            capsys, "points", "--repo", repo, "--passphrase-env", "SONARA_TEST_UNSET_VARIABLE"
        )
        assert code == 1 and "is empty" in err
        code, _, err = _cli(capsys, "points", "--repo", repo, "--identity-file", str(stranger))
        assert code == 1 and "doesn't open any key" in err
        code, _, err = _cli(capsys, "points", "--repo", repo, "--key-file", str(huge))
        assert code == 1 and "too large" in err
        code, _, err = _cli(capsys, "points", "--repo", repo, "--key-file", str(tmp_path / "missing.txt"))
        assert code == 1 and "can't be read" in err
    for text in printed:
        assert "AGE-SECRET-KEY" not in text and PASSPHRASE not in text


def _copy(repo: Path, tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(repo, target)
    return target


def _rewrite_files(repo: Path, point_id: uuid.UUID, raw: bytes) -> None:
    """Replace a point's files list with ``raw`` (JSON lines) and record its new checksum in the manifest, the way
    someone with write access to the repository could."""
    data = gzip.compress(raw)
    (repo / "points" / f"{point_id}.files.jsonl.gz").write_bytes(data)
    manifest_path = repo / "points" / f"{point_id}.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    digest = hashlib.sha256(data).hexdigest()
    manifest["files"].update(sha256=digest, size=len(data), stored_size=len(data), stored_sha256=digest)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def test_malicious_repositories_are_refused_before_anything_is_written(
    client: TestClient,
    db: Session,
    vault_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    complete_setup(client)
    destination = builtin_destination(db)
    data = b"song " * 2000
    point = make_point(db, destination, files=[FileSpec("A/one.flac", data)])
    source = paths.repo_dir()
    entry = json.loads(
        gzip.decompress((source / "points" / f"{point.id}.files.jsonl.gz").read_bytes()).splitlines()[0]
    )
    pid = str(point.id)

    newer = _copy(source, tmp_path, "newer")
    header = json.loads((newer / "sonara-vault.json").read_text(encoding="utf-8"))
    (newer / "sonara-vault.json").write_text(json.dumps({**header, "version": 2}), encoding="utf-8")

    outside = _copy(source, tmp_path, "outside")
    manifest = json.loads((outside / "points" / f"{pid}.json").read_text(encoding="utf-8"))
    manifest["database"]["object"] = "objects/../../keys/stolen"
    (outside / "points" / f"{pid}.json").write_text(json.dumps(manifest), encoding="utf-8")

    cases = {"traversal": "../../../escape.flac", "absolute": "/etc/cron.d/evil", "drive": "C:/Windows/evil.dll",
             "backslash": "A\\..\\..\\evil.flac"}  # fmt: skip
    for name, path in cases.items():
        _rewrite_files(
            _copy(source, tmp_path, name), point.id, (json.dumps({**entry, "path": path}) + "\n").encode()
        )
    huge_line = _copy(source, tmp_path, "huge-line")
    _rewrite_files(
        huge_line, point.id, (json.dumps({**entry, "pad": "x" * (1024 * 1024 + 10)}) + "\n").encode()
    )
    bad_object = _copy(source, tmp_path, "bad-object")
    _rewrite_files(
        bad_object, point.id, (json.dumps({**entry, "obj": "keys/vk_0000000000.json"}) + "\n").encode()
    )
    work = tmp_path / "work"

    with _offline(monkeypatch):
        code, _, err = _cli(capsys, "points", "--repo", str(newer))
        assert code == 1 and "newer Sonara" in err
        code, out, _ = _cli(capsys, "points", "--repo", str(outside))
        assert code == 0 and "outside the repository's objects folder" in out
        code, _, err = _cli(capsys, "verify", "--repo", str(outside), "--point", pid)
        assert code == 1 and "refused" in err
        code, _, err = _cli(
            capsys, "restore", "--repo", str(outside), "--point", pid, "--yes", "--work-dir", str(work)
        )
        assert code == 1 and "refused" in err
        for name in (*cases, "huge-line", "bad-object"):
            repo = str(tmp_path / name)
            code, out, err = _cli(capsys, "verify", "--repo", repo, "--point", pid, "--level", "existence")
            assert code == 2 and "the file list can't be read" in out and "refused" in out, (name, out, err)
            code, out, err = _cli(capsys, "restore", "--repo", repo, "--point", pid, "--yes", "--work-dir",
                                  str(tmp_path / f"work-{name}"))  # fmt: skip
            assert code == 1 and "refused" in err, (name, out, err)
            assert "Restoring the database" not in out
    assert not (tmp_path / "escape.flac").exists() and not (tmp_path.parent / "escape.flac").exists()


def test_an_instance_restore_rebuilds_the_server_from_a_point(
    client: TestClient,
    db: Session,
    vault_dir: Path,
    music_dir: Path,
    moto_s3: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(get_settings(), "data_dir", data_dir)
    admin = complete_setup(client)
    library, read_only, moved = music_dir / "Lib", music_dir / "RO", music_dir / "NewLib"
    for folder in (library, read_only, moved):
        folder.mkdir()
    roots = {}
    for name, folder, flag in (("Lib", library, False), ("RO", read_only, True)):
        r = admin.post(f"{API}/library/roots", json={"name": name, "path": str(folder), "read_only": flag})
        assert r.status_code == 201, r.text
        roots[name] = r.json()
    cloud = s3_location(admin, moto_s3)
    assert admin.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["library:read"]}).status_code in (
        200,
        201,
    )
    one, two, four, three = b"one " * 3000, b"two " * 3000, b"four " * 3000, b"three " * 3000
    secret = b"the-restored-instance-secret-key-0123456789abcdef"
    destination = builtin_destination(db)
    point = make_point(db, destination, files=[
        FileSpec("A/one.flac", one, root_id=roots["Lib"]["id"]),
        FileSpec("A/two.flac", two, root_id=roots["Lib"]["id"]),  # damaged in the repository
        FileSpec("A/four.flac", four, root_id=roots["Lib"]["id"]),  # a different file is already there
        FileSpec("B/three.flac", three, root_id=roots["RO"]["id"]),  # a read-only library
        FileSpec("config/secret.key", secret, type="file"),
    ])  # fmt: skip
    repo = paths.repo_dir()
    _flip(_object_file(repo, two))
    (moved / "A").mkdir()
    (moved / "A" / "four.flac").write_bytes(b"a local edit")
    config_dir = data_dir / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "secret.key").write_bytes(b"this server's own secret")
    work = tmp_path / "restore-work"
    args = ["restore", "--repo", str(repo), "--point", str(point.id), "--yes", "--work-dir", str(work),
            "--map", f"{roots['Lib']['path']}={moved}", "--map", f"s3://{cloud['bucket']}=s3://moved-bucket/vault",
            "--map", f"{moto_s3}=http://127.0.0.1:9"]  # fmt: skip

    calls: list[int] = []
    original = backup.restore_database

    def counting(*a: Any, **k: Any) -> Any:
        calls.append(1)
        return original(*a, **k)

    def no_space(self: Any, state: Any, targets: Any) -> None:
        raise recovery_instance.RestoreFailed("Not enough free space for the media (test).")

    monkeypatch.setattr(backup, "restore_database", counting)
    monkeypatch.setattr(recovery_instance, "running_services", lambda: [])
    with temp_database() as url, _installation(monkeypatch, url):
        code, _, err = _cli(capsys, "restore", "--repo", str(repo), "--point", str(point.id), "--work-dir",
                            str(tmp_path / "refused-work"), "--map", "relative=folder")  # fmt: skip
        assert code == 1 and "both folders must be absolute paths" in err and not calls
        with monkeypatch.context() as m:
            m.setattr(recovery_instance.InstanceRestore, "_check_space", no_space)
            code, out, err = _cli(capsys, *args)
        assert code == 1 and "Not enough free space" in err and "Run the same command again" in err, out + err
        steps = json.loads((work / "checkpoint.json").read_text(encoding="utf-8"))["steps"]
        assert {s for s, v in steps.items() if v["status"] == "done"} == {"validate", "database", "secret_key",
                                                                           "storage"}  # fmt: skip
        assert "SONARA_SECRET_KEY is set" in out
        assert not (moved / "A" / "one.flac").exists()

        code, out, err = _cli(capsys, *args)
        assert code == 0, out + err
        assert "Continuing the restore" in out and "the --map options are ignored now" in out
        assert len(calls) == 1  # the database was restored once
        assert "Restore partial" in out and "recovery mode" in out

        # media: restored, damaged, kept and refused; nothing half-written
        assert (moved / "A" / "one.flac").read_bytes() == one
        assert not (moved / "A" / "two.flac").exists()
        assert (moved / "A" / "four.flac").read_bytes() == b"a local edit"
        assert not (read_only / "B").exists()
        assert not list(moved.rglob("*.vault-restore")) and not list(moved.rglob("*.partial"))
        assert (config_dir / "secret.key").read_bytes() == secret
        assert (config_dir / "secret.key.before-restore").read_bytes() == b"this server's own secret"

        with db_session.session_scope() as target:
            by_name = {r.name: r for r in target.scalars(select(LibraryRoot))}
            assert Path(by_name["Lib"].path) == moved and Path(by_name["RO"].path) == read_only
            location = target.get(StorageLocation, uuid.UUID(cloud["location"]["id"]))
            assert location is not None and (location.bucket, location.prefix) == ("moved-bucket", "vault")
            assert location.health_status == "unknown"
            provider = target.get(StorageProvider, uuid.UUID(cloud["provider"]["id"]))
            assert provider is not None and provider.endpoint_url == "http://127.0.0.1:9"
            assert all(k.revoked_at is not None for k in target.scalars(select(ApiKey)))
            assert all(s.revoked_at is not None for s in target.scalars(select(AuthSession)))
            restored_point = target.get(VaultRecoveryPoint, point.id)
            assert restored_point is not None and restored_point.status == "complete"
            restore = target.scalar(select(VaultRestore).where(VaultRestore.kind == "instance"))
            assert restore is not None and restore.state == "partial" and restore.point_id == point.id
            assert restore.results["counts"] == {"restored": 1, "skipped": 2, "failed": 1}
            state = vault_config.recovery(target)
            assert state.active and state.point_id == str(point.id)
            media = state.checklist["media"]
            assert media["counts"] == {"restored": 1, "damaged": 1, "kept": 1, "refused": 1}
            assert media["status"] == "attention"
            assert state.checklist["secret_key"]["from_environment"] is True
            assert state.checklist["credentials"]["counts"]["api_keys"] == 1
            assert state.checklist["storage"]["status"] == "done"
            assert state.checklist["deletions"]["status"] in ("done", "not_available")

        # finished: running it again changes nothing
        code, out, _ = _cli(capsys, *args)
        assert code == 0 and len(calls) == 1


def test_vault_keys_sealed_by_the_old_server_are_sealed_again_from_the_recovery_paths(
    client: TestClient, db: Session, vault_dir: Path, music_dir: Path
) -> None:
    """A point without the secret key holds Vault keys sealed with the old server's secret: the instance restore seals
    them again with this server's from the kit, passphrase or offline key it was given."""
    from sonara.core.crypto import encrypt_secret
    from sonara.models import VaultDestination
    from sonara.services.vault import recovery_reader

    admin = complete_setup(client)
    folder = music_dir / "vault-reseal"
    folder.mkdir()
    destination = location_destination(db, create_local_location(admin, str(folder))["id"], encrypted=True)
    key = db.get(VaultKey, destination.key_id)
    assert key is not None
    kit = crypto.parse_recovery_kit(keys.recovery_kit(db, key))
    naming = keys.naming_key(destination)
    (music_dir / "vault-other").mkdir()
    other = location_destination(
        db, create_local_location(admin, str(music_dir / "vault-other"))["id"], encrypted=True
    )
    other_key = db.get(VaultKey, other.key_id)
    assert other_key is not None
    # sealed with another server's secret (a Fernet token under a different key)
    from cryptography.fernet import Fernet

    foreign = Fernet(Fernet.generate_key())
    for row in (key, other_key):
        row.identity_encrypted = foreign.encrypt(b"AGE-SECRET-KEY-1 not readable here")
    destination.naming_key_encrypted = foreign.encrypt(b"00")
    db.commit()
    material = recovery_reader.KeyMaterial()
    material.add(kit.identity, dict(kit.naming_keys), "kit")
    counts = recovery_instance._reseal(db, material)
    db.commit()
    assert counts == {"keys_readable": 0, "keys_resealed": 1, "keys_unreadable": 1, "naming_resealed": 1,
                      "naming_unreadable": 0}  # fmt: skip
    db.expire_all()
    key = db.get(VaultKey, key.id)
    restored = db.get(VaultDestination, destination.id)
    assert key is not None and restored is not None
    assert crypto.recipient_of(keys.load_identity(key)) == key.recipient
    assert keys.naming_key(restored) == naming
    assert encrypt_secret("x")  # this server's secret still works
