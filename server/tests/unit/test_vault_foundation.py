"""Sonara Vault (Phase 40) foundation without a database: age encryption (streams, files, tampering, key files,
passphrases, recovery kits, the age command line when it's installed), object names, the local store, the Vault
folders, the registries (categories, operations, alerts, events, hook events, Flow triggers, realtime channel,
API-key scopes, demo feature, notification category, Celery tasks), event payload cleaning, the settings group and
the wave-2 stubs."""

from __future__ import annotations

import hashlib
import inspect
import io
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from sonara.core.config import get_settings
from sonara.services.settings import VAULT_PROTECTION_DEFAULTS, VaultSettings
from sonara.services.vault import crypto, events, paths, registry
from sonara.services.vault.store import LocalStore, ObjectExists, ObjectMissing, StoreError, validate_name

# --- crypto -------------------------------------------------------------------------------------------------------


def test_streams_and_files_round_trip_with_hashes(tmp_path: Path) -> None:
    key = crypto.generate_identity()
    assert (
        key.identity.startswith(crypto.IDENTITY_PREFIX) and crypto.recipient_of(key.identity) == key.recipient
    )
    data = os.urandom(3 * 1024 * 1024 + 17)
    out = io.BytesIO()
    result = crypto.encrypt_stream(io.BytesIO(data), out, [key.recipient])
    assert result.plaintext_sha256 == hashlib.sha256(data).digest() and result.plaintext_size == len(data)
    assert result.stored_sha256 == hashlib.sha256(out.getvalue()).digest() and result.stored_size == len(
        out.getvalue()
    )
    back = io.BytesIO()
    assert crypto.decrypt_stream(io.BytesIO(out.getvalue()), back, [key.identity]).plaintext_sha256 == (
        result.plaintext_sha256
    )
    assert back.getvalue() == data
    assert crypto.decrypt_bytes(crypto.encrypt_bytes(b"small", [key.recipient]), [key.identity]) == b"small"

    source = tmp_path / "plain.bin"
    source.write_bytes(data)
    sealed = tmp_path / "sealed.age"
    stored = crypto.encrypt_file(source, sealed, [key.recipient])
    assert not (tmp_path / "sealed.age.partial").exists()
    target = tmp_path / "restored.bin"
    crypto.decrypt_file(
        sealed, target, [key.identity], expected_sha256=stored.plaintext_sha256, expected_size=len(data)
    )
    assert target.read_bytes() == data
    # no recipients: a plain copy with the same bookkeeping
    copied = crypto.encrypt_file(source, tmp_path / "copy.bin", None)
    assert copied.plaintext_sha256 == copied.stored_sha256 == stored.plaintext_sha256


def test_tampered_wrong_key_or_mismatched_data_never_lands(tmp_path: Path) -> None:
    key, other = crypto.generate_identity(), crypto.generate_identity()
    source = tmp_path / "plain.bin"
    source.write_bytes(os.urandom(200_000))
    sealed = tmp_path / "sealed.age"
    stored = crypto.encrypt_file(source, sealed, [key.recipient])
    damaged = bytearray(sealed.read_bytes())
    damaged[-5000] ^= 0x01  # inside a later chunk: the first chunks decrypt before the error
    bad = tmp_path / "bad.age"
    bad.write_bytes(bytes(damaged))
    target = tmp_path / "out.bin"
    for attempt in (
        lambda: crypto.decrypt_file(bad, target, [key.identity]),
        lambda: crypto.decrypt_file(sealed, target, [other.identity]),
        lambda: crypto.decrypt_file(sealed, target, [key.identity], expected_sha256=b"\0" * 32),
        lambda: crypto.decrypt_file(
            sealed, target, [key.identity], expected_sha256=stored.plaintext_sha256, expected_size=1
        ),
    ):
        with pytest.raises(crypto.CryptoError):
            attempt()
        assert not target.exists() and not (tmp_path / "out.bin.partial").exists()


def test_recipients_key_files_passphrases_and_kits() -> None:
    key = crypto.generate_identity()
    for bad in ("age1bad", "AGE1" + key.recipient[4:], key.recipient + "x", key.identity):
        with pytest.raises(crypto.CryptoError):
            crypto.parse_recipient(bad)
    assert crypto.parse_recipient(f"  {key.recipient}\n") == key.recipient
    with pytest.raises(crypto.CryptoError, match=r"age-keygen -pq=false"):
        crypto.parse_recipient("age1pq1" + "q" * 1900)  # what age 1.4's age-keygen prints by default
    naming = crypto.new_naming_key()
    assert len(naming) == crypto.NAMING_KEY_BYTES
    repo = str(uuid.uuid4())
    blob = crypto.build_key_file(
        key_id="vk_0123456789", identity=key.identity, naming_key=naming, repository_ids=[repo]
    )
    parsed = crypto.parse_key_file(blob)
    assert (parsed.key_id, parsed.identity, parsed.naming_key, parsed.repository_ids) == (
        "vk_0123456789",
        key.identity,
        naming,
        (repo,),
    )
    with pytest.raises(crypto.CryptoError, match="newer"):
        crypto.parse_key_file(
            blob.replace(b'"version": 1', b'"version": 2').replace(b'"version":1', b'"version":2')
        )

    with pytest.raises(crypto.CryptoError, match="12 characters"):
        crypto.wrap_key_file_passphrase(blob, "short")
    wrapped = crypto.wrap_key_file_passphrase(blob, "correct horse battery")
    assert crypto.unwrap_key_file_passphrase(wrapped, "correct horse battery") == blob
    with pytest.raises(crypto.DecryptFailed):
        crypto.unwrap_key_file_passphrase(wrapped, "wrong horse battery!")
    offline = crypto.generate_identity()
    assert (
        crypto.unwrap_key_file_identity(
            crypto.wrap_key_file_recipients(blob, [offline.recipient]), [offline.identity]
        )
        == blob
    )

    kit = crypto.build_recovery_kit(
        key_id="vk_0123456789",
        label="Home\nserver",
        created_at="2026-12-11",
        identity=key.identity,
        repositories=[(repo, "Bucket", naming), (str(uuid.uuid4()), "Plain", None)],
    )
    assert "Label: Home server" in kit and kit.count("repository:") == 1
    read = crypto.parse_recovery_kit("notes before\n" + kit)
    assert (read.key_id, read.identity, read.naming_keys) == ("vk_0123456789", key.identity, {repo: naming})
    with pytest.raises(crypto.CryptoError, match="recovery kit"):
        crypto.parse_recovery_kit("key_id: vk_0123456789\n")


def test_object_names_hide_content_in_encrypted_repositories() -> None:
    digest = hashlib.sha256(b"song").digest()
    plain = crypto.object_name(digest, None)
    assert plain == f"objects/{digest.hex()[:2]}/{digest.hex()}"
    naming = crypto.new_naming_key()
    hidden = crypto.object_name(digest, naming)
    assert hidden != plain and digest.hex() not in hidden and hidden == crypto.object_name(digest, naming)
    assert crypto.object_name(digest, crypto.new_naming_key()) != hidden
    assert crypto.constant_time_equal(b"ab", b"ab") and not crypto.constant_time_equal("ab", "ac")


def _age_cli() -> str | None:
    folder = os.environ.get("SONARA_TEST_AGE_DIR")
    return shutil.which("age", path=folder) if folder else shutil.which("age")


def test_interoperates_with_the_age_command_line(tmp_path: Path) -> None:
    """What Sonara writes the reference ``age`` tool reads, and the other way round (skipped without ``age``;
    ``SONARA_TEST_AGE_DIR`` may name the folder holding it). The identity is Sonara's: newer ``age-keygen`` makes
    post-quantum keys by default, which Vault doesn't use."""
    age = _age_cli()
    if age is None:
        pytest.skip("the age command line isn't installed")
    key = crypto.generate_identity()
    identity_file = tmp_path / "key.txt"
    identity_file.write_text(f"# test key\n{key.identity}\n")
    data = os.urandom(150_000)
    source = tmp_path / "plain.bin"
    source.write_bytes(data)
    crypto.encrypt_file(source, tmp_path / "by-sonara.age", [key.recipient])
    out = subprocess.run(  # noqa: S603 - the age binary found on PATH, fixed arguments
        [age, "-d", "-i", str(identity_file), str(tmp_path / "by-sonara.age")],
        check=True,
        capture_output=True,
    ).stdout
    assert out == data
    subprocess.run(  # noqa: S603
        [age, "-r", key.recipient, "-o", str(tmp_path / "by-age.age"), str(source)],
        check=True,
        capture_output=True,
    )
    crypto.decrypt_file(tmp_path / "by-age.age", tmp_path / "back.bin", [key.identity])
    assert (tmp_path / "back.bin").read_bytes() == data


# --- the local store and the Vault folders --------------------------------------------------------------------------


def test_local_store_writes_once_and_never_shows_partials(vault_dir: Path, tmp_path: Path) -> None:
    store = LocalStore(tmp_path / "repo")
    source = tmp_path / "x.bin"
    source.write_bytes(b"hello")
    sha = hashlib.sha256(b"hello").digest()
    name = crypto.object_name(sha, None)
    written = store.put_file(name, source, size=5, sha256=sha)
    assert written.size == 5 and store.exists(name) and store.get_bytes(name) == b"hello"
    with pytest.raises(ObjectExists):
        store.put_file(name, source, size=5, sha256=sha)
    with pytest.raises(StoreError):
        store.put_file("objects/aa/other", source, size=5, sha256=b"\0" * 32)  # the hash must match
    store.put_bytes("points/a.json", b"{}")
    assert sorted(o.name for o in store.list()) == [
        "objects/" + sha.hex()[:2] + "/" + sha.hex(),
        "points/a.json",
    ]
    assert [o.name for o in store.list("points/")] == ["points/a.json"]
    store.get_to_file(name, tmp_path / "copy.bin")
    assert (tmp_path / "copy.bin").read_bytes() == b"hello"
    store.delete(name)
    assert store.head(name) is None
    with pytest.raises(ObjectMissing):
        store.get_bytes(name)
    for bad in ("../escape", "/abs", "objects/../x", "a\\b", "", "objects//x"):
        with pytest.raises(StoreError):
            validate_name(bad)
    assert not list((tmp_path / "repo").rglob("*.vault-partial-*"))
    with pytest.raises(StoreError, match="read-only"):
        LocalStore(tmp_path / "repo", read_only=True).put_file("points/b.json", source)
    assert not list(paths.work_dir().iterdir())  # put_bytes' scratch folders are gone


def test_vault_folders_live_under_the_backup_folder(vault_dir: Path, tmp_path: Path) -> None:
    assert paths.root() == vault_dir / "vault" and get_settings().resolved_backup_dir == vault_dir
    assert paths.job_work_dir(uuid.UUID(int=1)).parent == paths.work_dir()
    with paths.scratch("test") as folder:
        (folder / "a").write_text("x")
        assert folder.parent == paths.work_dir()
    assert not folder.exists()
    with pytest.raises(ValueError, match="unknown vault area"):
        paths.area("elsewhere")
    for refused in (paths.repo_dir(), paths.work_dir(), tmp_path):
        with pytest.raises(ValueError, match="outside the Vault work areas"):
            paths.remove(refused)
    job_dir = paths.job_work_dir(uuid.UUID(int=2))
    (job_dir / "spool").write_bytes(b"x")
    paths.remove(job_dir)
    assert not job_dir.exists()
    with pytest.raises(ValueError, match="badly formed"):
        paths.job_work_dir("../../etc")


# --- registries ---------------------------------------------------------------------------------------------------


def test_registries_are_complete_and_consistent() -> None:
    from sonara.api.events_api import CHANNEL_PERMISSIONS, _channels
    from sonara.models.developer import API_SCOPES
    from sonara.services import demo
    from sonara.services.api_keys import DENIED, needed_scope
    from sonara.services.events import CHANNEL_SCOPES, SESSION_ONLY, TYPES
    from sonara.services.flow.nodes.triggers import EVENTS as FLOW_EVENTS
    from sonara.services.modules.manifest import HOOK_EVENTS
    from sonara.services.notifications import CATEGORIES as NOTIFICATIONS
    from sonara.services.permissions import PERMISSIONS, SYSTEM_ROLES

    assert list(registry.CATEGORIES) == [
        "database",
        "configuration",
        "secret_key",
        "artwork",
        "audio",
        "retired_audio",
        "videos",
        "originals",
        "extensions",
    ]
    assert registry.category("secret_key").opt_in and registry.category("audio").media
    with pytest.raises(ValueError, match="unknown"):
        registry.category("thumbnails")
    assert set(registry.OPERATIONS) == set(VAULT_PROTECTION_DEFAULTS) == set(registry.OPERATION_KINDS)
    assert set(registry.ALERTS) == set(registry.ALERT_KINDS)
    assert len(registry.EVENTS) == 16
    for name, info in registry.EVENTS.items():
        assert HOOK_EVENTS[name] == ("system", "events:subscribe"), name
        assert name in FLOW_EVENTS and info.payload, name
    assert {name for name in HOOK_EVENTS if name.startswith("vault.")} == set(registry.EVENTS)
    assert set(registry.REALTIME_TYPES) <= set(TYPES)
    assert CHANNEL_PERMISSIONS["vault"] == "vault.use" and CHANNEL_SCOPES["vault"] == SESSION_ONLY
    assert "vault" in _channels({"vault.use"}, None)
    assert "vault" not in _channels({"library.view"}, None)
    assert "vault" not in _channels({"vault.use", "vault.manage"}, list(API_SCOPES))  # never API keys
    for path in ("/api/v1/vault", "/api/v1/vault/jobs", "/api/v1/vault/keys/abc/kit"):
        assert any(pattern.search(path.removeprefix("/api/v1")) for pattern in DENIED)
        assert needed_scope("GET", path) is None and needed_scope("POST", path) is None
    assert "vault" in demo.RESTRICTED
    category = NOTIFICATIONS["vault"]
    # digests since the automation part (Phase 40): routine Vault notifications can be collected
    assert category.permission == "vault.use" and category.mutable and category.digest
    assert {"vault.use", "vault.restore", "vault.manage"} <= set(PERMISSIONS)
    roles = {code: set(perms) for code, (_, _, perms) in SYSTEM_ROLES.items()}
    assert {"vault.use", "vault.restore", "vault.manage"} <= roles["admin"]
    assert {"vault.use", "vault.restore"} <= roles["library_manager"] and "vault.manage" not in roles[
        "library_manager"
    ]
    assert "vault.use" in roles["user"] and "vault.restore" not in roles["user"]
    assert not {"vault.use", "vault.restore", "vault.manage"} & roles["restricted"]


def test_celery_tasks_and_queue() -> None:
    from sonara.worker import tasks_vault  # noqa: F401 - registers the tasks
    from sonara.worker.app import QUEUES, celery_app

    assert "vault" in QUEUES
    assert celery_app.conf.task_routes["vault.*"] == {"queue": "vault"}
    assert {"vault.job", "vault.policy", "vault.maintenance"} <= set(celery_app.tasks)
    assert "sonara.worker.tasks_vault" in celery_app.conf.include


def test_settings_group_validates() -> None:
    s = VaultSettings()
    assert s.max_concurrent_jobs == 1 and s.recycle_bin_purge_files is False and s.metadata_history_days == 0
    assert s.requirement("library_root.remove") == "required"
    assert (
        VaultSettings(protection={"library_root.remove": "off"}).requirement("library_root.remove") == "off"
    )
    for bad in (
        {"timezone": "Mars/Base"},
        {"max_concurrent_jobs": 5},
        {"protection": {"nothing.here": "off"}},
        {"protection": {"tracks.purge": "maybe"}},
        {"operation_destination_id": "nope"},
        {"recycle_bin_days": 0},
    ):
        with pytest.raises(ValidationError):
            VaultSettings.model_validate(bad)


# --- event payloads -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {"path": "Music/a.flac"},
        {"object_name": "x"},
        {"key_id": "vk_0123456789"},
        {"destination_url": "x"},
        {"status": "see https://bucket.example/obj?X-Amz-Signature=abc"},
        {"status": "/srv/music/a.flac"},
        {"status": "C:\\Music\\a.flac"},
        {"status": "objects/ab/abcdef"},
        {"details": {"nested": {"password": "x"}}},
        {"status": "AGE-SECRET-KEY-1QQQQ"},
        {"blob": b"raw"},
    ],
)
def test_payloads_never_carry_paths_addresses_objects_or_keys(payload: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="never carry"):
        events.clean(payload)


def test_payload_text_is_scrubbed_and_values_normalized() -> None:
    point = uuid.uuid4()
    out = events.clean(
        {
            "point_id": point,
            "error": "upload of /data/backups/vault/x to https://s3.example/b "
            "failed (objects/ab/cd, vk_0123456789)",
            "counts": list(range(150)),
            "status": "complete",
        }
    )
    assert out["point_id"] == str(point) and out["status"] == "complete" and len(out["counts"]) == 100
    assert "/data" not in out["error"] and "https" not in out["error"] and "objects/" not in out["error"]
    assert "vk_" not in out["error"]
    assert events.clean({"key_id": "vk_0123456789"}, allow=("key_id",)) == {"key_id": "vk_0123456789"}
    with pytest.raises(ValueError, match="doesn't declare"):
        events.emit(None, "vault.backup_completed", {"surprise": 1})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown"):
        registry.event("vault.nothing")


# --- stubs --------------------------------------------------------------------------------------------------------

STUBS = {
    "engine": ("create_point", "create_point_sync"),
    "destinations": ("effective_role",),
    "budgets": ("check_object", "record_transfer"),
    "retention": ("apply_after_backup", "point_keep_reasons", "preview"),
    "verification": ("start", "chain_valid"),
    "restore_tests": ("start", "overdue"),
    "objectives": ("evaluate",),
    "recovery_mode": ("is_active",),
    "restores": ("preview", "start"),
    "recycle": ("trash",),
    "deletions": ("record", "reapply", "hidden_subjects"),
    "revisions": ("capture",),
    "protection": ("guard", "finish"),
}


@pytest.mark.parametrize(("module", "names"), sorted(STUBS.items()))
def test_wave_two_stubs_import_and_are_documented(module: str, names: tuple[str, ...]) -> None:
    import importlib

    mod = importlib.import_module(f"sonara.services.vault.{module}")
    assert mod.__doc__ and "owner" in mod.__doc__.lower()
    for name in names:
        fn = getattr(mod, name)
        assert fn.__doc__, f"{module}.{name}"
        signature = inspect.signature(fn)
        assert all(p.annotation is not inspect.Parameter.empty for p in signature.parameters.values())
        args = [None] * sum(
            1
            for p in signature.parameters.values()
            if p.kind == p.POSITIONAL_OR_KEYWORD and p.default is p.empty
        )
        kwargs = {
            p.name: None
            for p in signature.parameters.values()
            if p.kind == p.KEYWORD_ONLY and p.default is p.empty
        }
        try:
            fn(*args, **kwargs)
        except NotImplementedError:
            pass
        except Exception:  # implemented, and it refuses the empty call (an unknown kind, no session)
            pytest.skip(f"{module}.{name} is implemented")
        else:  # a builder implemented it: then it's no longer a stub
            pytest.skip(f"{module}.{name} is implemented")
