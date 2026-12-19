"""A complete instance restore from the command line (owner: the recovery builder; spec 55.28, 55.29; decisions
§11): ``sonara vault restore``. It needs only the repository, a key and an empty or expendable database: Sonara's own
database isn't read for anything before it is replaced.

Steps, each recorded in ``<SONARA_BACKUP_DIR>/vault/work/cli-restore-<point>/checkpoint.json`` so an interrupted
restore continues where it stopped (run the same command again):

1. **validate** — the point and its chain are read and checked (names, paths, sizes), its database archive is
   downloaded, decrypted and checked (members, SHA-256s, row counts), its file list resolved into a local index;
2. **compatibility** — the archive's schema revision must be one this Sonara knows (a newer Sonara's backup is refused);
3. **stop check** — the worker and scheduler heartbeats and other database connections: refused while Sonara runs;
4. **database** — built beside the current one under the migration lock and swapped in at the end in one transaction
   (:func:`sonara.services.backup.restore_database`), then migrated to this version; recovery mode turns on at once;
5. **secret key** — restored when the point holds it (``SONARA_SECRET_KEY`` overrides the file: explained); Vault keys
   and naming keys are sealed again with the key material given on the command line; unreadable credentials counted;
6. **storage** — ``--map OLD=NEW`` rewrites library folders, local locations' folders, buckets and prefixes
   (``s3://bucket/prefix``) and provider endpoints (``https://…``); every location is tested again;
7. **media** — ``--media missing`` (default: only files that aren't there), ``all`` (also replace differing files,
   keeping them as ``<name>.before-restore``) or ``none``; every file verified against its SHA-256 before it takes its
   place; read-only libraries are never written; free space checked first;
8. **deletions** — the repository's deletion records are imported and re-applied (nothing permanently deleted after
   the point comes back);
9. **credentials** — sessions and unused invitations revoked; API keys, Subsonic app passwords, widget tokens,
   calendar feeds and Flow webhook tokens too unless ``--keep-credentials``;
10. **register** — the repository's points are registered again; jobs and points the backup caught half-way are
    closed;
11. **finish** — the restore is recorded (``vault_restores`` kind ``instance``) and the checklist written. The server
    stays in recovery mode until an administrator approves production activation.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.services.vault import crypto as vault_crypto
from sonara.services.vault import recovery_reader as reader
from sonara.services.vault.repository import Encryption, Header, RepositoryError, get_object
from sonara.services.vault.store import ObjectMissing, StoreError, VaultStore

logger = logging.getLogger("sonara.vault.instance_restore")

MEDIA_MODES = ("missing", "all", "none")
SECRET_ENTRY = "file::config/secret.key"  # noqa: S105 - a chain index key, not a secret
FREE_MARGIN = 256 * 1024 * 1024
CHECKPOINT_EVERY = 200
STEP_ORDER = ("validate", "database", "secret_key", "storage", "media", "deletions", "credentials", "register",
              "finish")  # fmt: skip


class RestoreFailed(Exception):
    """A step refused or failed; the message is safe to print (no key material)."""


@dataclass
class Options:
    point_id: uuid.UUID
    maps: list[str] = field(default_factory=list)
    media: str = "missing"
    keep_credentials: bool = False
    yes: bool = False
    work_dir: Path | None = None


# --- the checkpoint -------------------------------------------------------------------------------------------------


class Checkpoint:
    """``checkpoint.json``: which steps are done and what they found. Never holds key material."""

    def __init__(self, path: Path, point_id: uuid.UUID, repository_id: str) -> None:
        self.path = path
        data: dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
        if data.get("point_id") != str(point_id) or data.get("repository_id") != repository_id:
            data = {"version": 1, "point_id": str(point_id), "repository_id": repository_id,
                    "started_at": utcnow().isoformat(), "steps": {}}  # fmt: skip
        self.data = data

    @property
    def started_at(self) -> datetime:
        try:
            return datetime.fromisoformat(str(self.data.get("started_at")))
        except ValueError:
            return utcnow()

    def done(self, step: str) -> bool:
        return (self.data["steps"].get(step) or {}).get("status") == "done"

    def result(self, step: str) -> dict[str, Any]:
        return dict((self.data["steps"].get(step) or {}).get("result") or {})

    def mark(self, step: str, result: dict[str, Any]) -> None:
        self.data["steps"][step] = {"status": "done", "at": utcnow().isoformat(), "result": result}
        self.save()

    def progress(self, step: str, result: dict[str, Any]) -> None:
        self.data["steps"][step] = {"status": "running", "at": utcnow().isoformat(), "result": result}
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, default=str), encoding="utf-8")
        os.replace(tmp, self.path)

    @property
    def pending(self) -> list[str]:
        return [step for step in STEP_ORDER if not self.done(step)]


# --- is Sonara stopped? ---------------------------------------------------------------------------------------------


def running_services() -> list[str]:
    """What still runs against this installation: worker and scheduler heartbeats (Redis) and other connections to
    the database (the API keeps a pool). Empty when it's safe to replace the database. Tests replace this."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    from sonara.services.health import HEARTBEAT_TTL_S, SCHEDULER_HEARTBEAT_KEY, WORKER_HEARTBEAT_PREFIX

    found: list[str] = []
    try:
        from sonara.core.redis import get_redis

        client = get_redis()
        now = time.time()
        for key in client.scan_iter(match=WORKER_HEARTBEAT_PREFIX + "*", count=100):
            stamp = client.get(key)
            if stamp is not None and now - float(stamp) < HEARTBEAT_TTL_S:
                found.append("a worker is running")
                break
        stamp = client.get(SCHEDULER_HEARTBEAT_KEY)
        if stamp is not None and now - float(stamp) < HEARTBEAT_TTL_S:
            found.append("the scheduler is running")
    except Exception:  # Redis down or not configured: nothing can be running that needs it
        logger.debug("heartbeats unreadable", exc_info=True)
    engine = create_engine(get_settings().resolved_database_url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            others = conn.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
            )).scalar()  # fmt: skip
    except Exception as exc:
        raise RestoreFailed(f"Can't connect to the database: {type(exc).__name__}.") from None
    finally:
        engine.dispose()
    if others:
        found.append(
            f"{others} other connections to the database are open (the API, a worker, or another tool)"
        )
    return found


# --- the restore --------------------------------------------------------------------------------------------------


class InstanceRestore:
    def __init__(self, store: VaultStore, header: Header, encryption: Encryption, material: reader.KeyMaterial,
                 options: Options, *, out: Callable[[str], None] = print,
                 ask: Callable[[str], str] = input) -> None:  # fmt: skip
        from sonara.services.vault import paths

        self.store, self.header, self.encryption, self.material = store, header, encryption, material
        self.options, self.out, self.ask = options, out, ask
        work = options.work_dir or paths.work_dir() / f"cli-restore-{options.point_id}"
        work.mkdir(parents=True, exist_ok=True)
        self.work = work
        self.checkpoint = Checkpoint(work / "checkpoint.json", options.point_id, header.repository_id)
        self.info: reader.PointInfo | None = None
        self.started = time.monotonic()

    # -- driver --

    def run(self) -> dict[str, Any]:
        """Run the remaining steps. Raises ``RestoreFailed`` with what to do."""
        if self.options.media not in MEDIA_MODES:
            raise RestoreFailed("--media is all, none or missing.")
        maps = [self._parse_map(m) for m in self.options.maps]
        if self.checkpoint.pending != list(STEP_ORDER):
            self.out(f"Continuing the restore started {self.checkpoint.started_at:%Y-%m-%d %H:%M} UTC "
                     f"(done: {', '.join(s for s in STEP_ORDER if self.checkpoint.done(s)) or 'nothing'}).")  # fmt: skip
        self.info = reader.read_point(self.store, self.options.point_id, self.encryption)
        if not self.checkpoint.done("validate"):
            self._validate()
        self._compatibility()
        if not self.checkpoint.done("finish"):
            problems = running_services()
            if problems:
                raise RestoreFailed(
                    "Stop Sonara first (api, worker and scheduler): " + "; ".join(problems) + "."
                )
            self._confirm()
        if not self.checkpoint.done("database"):
            self._database()
        if not self.checkpoint.done("secret_key"):
            self._secret_key()
        if not self.checkpoint.done("storage"):
            self._storage(maps)
        elif maps:
            self.out("The storage step was already done: the --map options are ignored now.")
        if not self.checkpoint.done("media"):
            self._media()
        if not self.checkpoint.done("deletions"):
            self._deletions()
        if not self.checkpoint.done("credentials"):
            self._credentials()
        if not self.checkpoint.done("register"):
            self._register()
        if not self.checkpoint.done("finish"):
            self._finish()
        return self.checkpoint.data

    # -- 1, 2: validate and compatibility --

    def _validate(self) -> None:
        info = self.info
        assert info is not None
        if info.status not in ("complete", "partial"):
            raise RestoreFailed(f"This recovery point isn't usable (status {info.status}): choose another.")
        if info.database is None:
            raise RestoreFailed("This recovery point holds no database: a complete restore needs one (choose a full, "
                                "incremental or metadata point).")  # fmt: skip
        self.out("Checking the recovery point and its chain")
        points = reader.chain(self.store, self.encryption, info)
        archive = self.work / "database.tar.gz"
        try:
            reader.download_part(self.store, info.database, archive, self.encryption)
        except ObjectMissing:
            raise RestoreFailed("The point's database archive is missing from the repository.") from None
        except vault_crypto.DecryptFailed:
            raise RestoreFailed("The point's database archive doesn't decrypt with the keys given, or it was "
                                "damaged or altered.") from None  # fmt: skip
        check = reader.check_database_archive(archive, info.database)
        if not check["ok"]:
            raise RestoreFailed("The database archive failed its checks: " + "; ".join(check["failures"][:5]))
        with reader.ChainState(self.work / "chain.sqlite") as state:
            files = state.resolve(self.store, self.encryption, points, self.work)
        self.out(f"Database archive verified: {check['tables']} tables, {check['rows']} rows, revision "
                 f"{check['revision']}; {files} files in the point.")  # fmt: skip
        self.checkpoint.mark("validate", {"revision": check["revision"], "tables": check["tables"],
                                          "rows": check["rows"], "files": files, "chain": len(points),
                                          "point": info.summary()})  # fmt: skip

    def _compatibility(self) -> None:
        from sonara import __version__
        from sonara.services.vault import recovery_checks

        revision = self.checkpoint.result("validate").get("revision")
        head = recovery_checks.head_revision()
        if self.info is not None and self.info.sonara_version and self.info.sonara_version != __version__:
            self.out(f"The point was made by Sonara {self.info.sonara_version}; this is {__version__}: the database "
                     "is migrated to this version after it is restored.")  # fmt: skip
        if revision and revision != head:
            self.out(f"Schema revision {revision} is known to this Sonara (current {head}).")

    def _confirm(self) -> None:
        info = self.info
        assert info is not None
        if self.options.yes:
            return
        self.out(f"Restoring recovery point {info.id} ({info.kind}, {info.created_at:%Y-%m-%d %H:%M} UTC)."
                 if info.created_at else f"Restoring recovery point {info.id}.")  # fmt: skip
        if not self.checkpoint.done("database"):
            self.out("This REPLACES everything in this installation's database.")
        if self.ask("Type RESTORE to continue: ").strip() != "RESTORE":
            raise RestoreFailed("Cancelled.")

    # -- 4: database --

    def _database(self) -> None:
        from sonara.db.session import get_engine, session_scope
        from sonara.services import backup
        from sonara.services.vault import recovery_mode

        info = self.info
        assert info is not None
        assert info.database is not None
        archive = self.work / "database.tar.gz"
        if not archive.is_file():  # resumed after the archive was removed: fetch it again (verified)
            reader.download_part(self.store, info.database, archive, self.encryption)
        get_engine().dispose()
        self.out("Restoring the database")
        try:
            # stopped: running_services() was checked (and the person confirmed) before this step; restore_database
            # still refuses when a Sonara process is connected or the migration lock is held
            result = backup.restore_database(archive, log=self.out, upgrade=True, stopped=True)
        except backup.BackupError as exc:
            raise RestoreFailed(f"The database couldn't be restored: {exc}") from None
        get_engine().dispose()
        rows = sum(result["tables"].values())
        with session_scope() as db:
            settled = _settle(db, info)
            recovery_mode.activate(db, point_id=info.id, checklist={
                "database": {"status": "done", "message": f"Restored {rows} rows into {len(result['tables'])} tables "
                             f"from the point of {info.created_at:%Y-%m-%d %H:%M} UTC and migrated to revision "
                             f"{result['revision']}." if info.created_at else f"Restored {rows} rows.",
                             "tables": len(result["tables"]), "rows": rows, "revision": result["revision"],
                             "interrupted": settled},
            })  # fmt: skip
        with contextlib.suppress(OSError):
            archive.unlink()
        self.out("Database restored; recovery mode is on.")
        self.checkpoint.mark("database", {"tables": len(result["tables"]), "rows": rows, "revision": result["revision"],
                                          "interrupted": settled})  # fmt: skip

    # -- 5: secret key and Vault keys --

    def _secret_key(self) -> None:
        from sonara.core import crypto as core_crypto
        from sonara.db.session import session_scope
        from sonara.services.vault import recovery_mode

        settings = get_settings()
        notes: list[str] = []
        restored = False
        with reader.ChainState(self.work / "chain.sqlite") as state:
            entry = _chain_entry(state, SECRET_ENTRY)
            if entry is not None and entry.restorable and entry.obj is not None:
                target = settings.resolved_config_dir / core_crypto.SECRET_FILE_NAME
                target.parent.mkdir(parents=True, exist_ok=True)
                fresh = target.with_name(core_crypto.SECRET_FILE_NAME + ".vault-restore")
                try:
                    get_object(self.store, entry.obj, fresh, self.encryption, plaintext_sha256=entry.sha256,
                               plaintext_size=entry.size)  # fmt: skip
                except (ObjectMissing, vault_crypto.DecryptFailed, StoreError):
                    notes.append("The point's secret key couldn't be read from the repository.")
                else:
                    if target.is_file() and _sha256(target) != entry.sha256:
                        shutil.copy2(
                            target, target.with_name(core_crypto.SECRET_FILE_NAME + ".before-restore")
                        )
                    os.replace(fresh, target)
                    with contextlib.suppress(OSError):
                        os.chmod(target, 0o600)
                    restored = True
                state.mark(SECRET_ENTRY, "secret_key")
                state.commit()
        if restored:
            notes.append("The secret key was restored to the config folder.")
        else:
            notes.append("The point doesn't hold the secret key: credentials stored in the database (storage "
                         "providers, webhooks, integrations) can't be decrypted and must be entered again.")  # fmt: skip
        if settings.secret_key is not None:
            notes.append("SONARA_SECRET_KEY is set and overrides the config folder's secret key: remove it (or set it "
                         "to the restored key) or the stored credentials can't be decrypted.")  # fmt: skip
        core_crypto.master_secret.cache_clear()
        core_crypto._fernet.cache_clear()
        with session_scope() as db:
            sealed = _reseal(db, self.material)
            unreadable = _unreadable_credentials(db)
            if sealed["keys_unreadable"]:
                notes.append(f"{sealed['keys_unreadable']} Vault keys can't be opened: give their recovery kits "
                             "(--key-file) to read what they encrypted.")  # fmt: skip
            if any(unreadable.values()):
                notes.append("Some stored credentials can't be decrypted: enter them again in Settings.")
            status = "done" if restored and not any(unreadable.values()) else "attention"
            recovery_mode.update_checklist(db, "secret_key", {"status": status, "message": " ".join(notes),
                                                              "restored": restored, "vault_keys": sealed,
                                                              "unreadable_credentials": unreadable,
                                                              "from_environment": settings.secret_key is not None})  # fmt: skip
        for note in notes:
            self.out(note)
        self.checkpoint.mark("secret_key", {"restored": restored, "vault_keys": sealed,
                                            "unreadable_credentials": unreadable})  # fmt: skip

    # -- 6: storage --

    def _parse_map(self, text: str) -> tuple[str, str]:
        old, sep, new = text.partition("=")
        old, new = old.strip(), new.strip()
        if not sep or not old or not new:
            raise RestoreFailed(f"--map takes OLD=NEW (got {text[:100]!r}).")
        kinds = {_map_kind(old), _map_kind(new)}
        if len(kinds) != 1:
            raise RestoreFailed(
                f"--map {text[:100]!r}: both sides must be folders, s3:// addresses or endpoints."
            )
        if kinds == {"path"} and not (_absolute(old) and _absolute(new)):
            raise RestoreFailed(f"--map {text[:100]!r}: both folders must be absolute paths.")
        return old, new

    def _storage(self, maps: list[tuple[str, str]]) -> None:
        from sonara.db.session import session_scope
        from sonara.services.storage import registry as storage_registry
        from sonara.services.vault import recovery_mode

        with session_scope() as db:
            changes = _remap(db, maps)
            _retest_storage(db)
            unmatched = [old for old, _new in maps if not any(c["map"] == old for c in changes)]
            message = (
                f"{len(changes)} storage settings changed." if changes else "No storage mapping was given."
            )
            if unmatched:
                message += f" {len(unmatched)} mappings matched nothing."
            recovery_mode.update_checklist(db, "storage", {
                "status": "attention" if unmatched else "done", "message": message + " Every storage location is "
                "tested again when the server starts.", "changes": changes, "unmatched": unmatched})  # fmt: skip
        storage_registry.forget()
        for change in changes:
            self.out(f"{change['kind']} {change['name']}: {change['from']} -> {change['to']}")
        for old in unmatched:
            self.out(f"--map {old}=…: nothing uses {old}.")
        self.checkpoint.mark("storage", {"changes": len(changes), "unmatched": len(unmatched)})

    # -- 7: media --

    def _media(self) -> None:
        from sonara.db.session import session_scope
        from sonara.services.vault import recovery_mode

        mode = self.options.media
        with reader.ChainState(self.work / "chain.sqlite") as state, session_scope() as db:
            total = state.count()
            if mode == "none":
                counts = {"skipped": total}
                recovery_mode.update_checklist(db, "media", {"status": "attention", "message": "Media weren't "
                                               "restored (--media none).", "counts": counts})  # fmt: skip
                self.checkpoint.mark("media", {"counts": counts})
                self.out("Media: not restored (--media none).")
                return
            targets = _Targets(db)
            self._check_space(state, targets)
            for done, (key, entry) in enumerate(state.entries(done=False), start=1):
                state.mark(key, self._restore_one(entry, targets, mode))
                if done % CHECKPOINT_EVERY == 0:
                    state.commit()
                    self.checkpoint.progress("media", {"counts": state.outcomes()})
            state.commit()
            counts = state.outcomes()
            counts.pop("secret_key", None)
            attention = any(counts.get(k) for k in ("unavailable", "missing", "refused", "damaged", "kept"))
            parts = [f"{counts[k]} {k}" for k in ("restored", "present", "kept", "unavailable", "missing", "refused",
                                                 "damaged") if counts.get(k)]  # fmt: skip
            recovery_mode.update_checklist(db, "media", {
                "status": "attention" if attention else "done",
                "message": ("Media: " + ", ".join(parts) + ".") if parts else "The point holds no media.",
                "counts": counts, "mode": mode,
                "explanations": {"unavailable": "Their storage isn't reachable now (a library folder that isn't "
                                 "mounted, or a remote location): restore them once it is.",
                                 "missing": "Not in the backup (missing or skipped when it was made, or the "
                                 "repository lost them): permanently missing from this point.",
                                 "refused": "Not written: a read-only library, or a path outside the allowed "
                                 "folders.", "damaged": "The repository's copy failed its SHA-256 check.",
                                 "kept": "A different file is there and --media missing keeps it."},
            })  # fmt: skip
        self.out("Media: " + (", ".join(parts) if parts else "none in the point") + ".")
        self.checkpoint.mark("media", {"counts": counts})

    def _check_space(self, state: reader.ChainState, targets: _Targets) -> None:
        needed: dict[Path, int] = {}
        for _key, entry in state.entries(done=False):
            base, target, _ = targets.resolve(entry)
            if base is None or target is None or target.exists():
                continue
            needed[base] = needed.get(base, 0) + entry.size
        for base, size in needed.items():
            probe = base if base.exists() else base.parent
            with contextlib.suppress(OSError):
                free = shutil.disk_usage(probe).free
                if size + FREE_MARGIN > free:
                    raise RestoreFailed(f"Not enough free space for the media in {base}: {size / 1024**3:.1f} GB "
                                        f"needed, {free / 1024**3:.1f} GB free. Free some space and run the "
                                        "command again (it continues where it stopped).")  # fmt: skip

    def _restore_one(self, entry: reader.FileEntry, targets: _Targets, mode: str) -> str:
        if entry.key == SECRET_ENTRY:
            return "secret_key"
        if not entry.restorable or entry.obj is None or entry.sha256 is None:
            return "missing"
        base, target, problem = targets.resolve(entry)
        if problem is not None or base is None or target is None:
            return problem or "refused"
        writable = targets.writable(entry)
        if target.exists():
            if target.is_file() and target.stat().st_size == entry.size and _sha256(target) == entry.sha256:
                return "present"
            if mode == "missing" or not writable:
                return "kept" if writable else "refused"
        elif not writable:
            return "refused"
        target.parent.mkdir(parents=True, exist_ok=True)
        fresh = target.with_name(target.name + ".vault-restore")
        try:
            get_object(self.store, entry.obj, fresh, self.encryption, plaintext_sha256=entry.sha256,
                       plaintext_size=entry.size)  # fmt: skip
        except ObjectMissing:
            return "missing"
        except vault_crypto.DecryptFailed:
            with contextlib.suppress(OSError):
                fresh.unlink()
            return "damaged"
        if target.exists():
            os.replace(target, _free_name(target.with_name(target.name + ".before-restore")))
        os.replace(fresh, target)
        return "restored"

    # -- 8: deletions --

    def _deletions(self) -> None:
        from sonara.db.session import session_scope
        from sonara.services.vault import deletions, recovery_mode
        from sonara.services.vault.repository import list_deletion_records

        info = self.info
        assert info is not None
        with session_scope() as db:
            imported = _import_deletions(db, list_deletion_records(self.store, self.encryption))
            since = info.created_at or info.completed_at or utcnow()
            try:
                reapplied: dict[str, Any] | None = deletions.reapply(db, since=since)
            except NotImplementedError:
                reapplied = None
            from sonara.services.blend import vault as blend_vault

            blends = blend_vault.after_recovery(
                db
            )  # Phase 42: who is in a Blend, and what they agreed to since
            from sonara.services.insights import vault as insights_vault

            insights = insights_vault.after_recovery(
                db
            )  # Phase 43: reports that go to others wait for their owner
            if reapplied is None:
                step = {"status": "not_available", "message": f"{imported} deletion records imported; re-applying them "
                        "isn't available in this version.", "imported": imported}  # fmt: skip
            else:
                step = {"status": "done", "message": f"{imported} deletion records imported and re-applied.",
                        "imported": imported, "reapplied": reapplied, "blends": blends, "insights": insights}  # fmt: skip
            recovery_mode.update_checklist(db, "deletions", step)
        self.out(str(step["message"]))
        self.checkpoint.mark("deletions", {"imported": imported, "reapplied": reapplied})

    # -- 9: credentials --

    def _credentials(self) -> None:
        from sonara.db.session import session_scope
        from sonara.services.vault import recovery_mode

        with session_scope() as db:
            counts = _revoke(db, keep=self.options.keep_credentials)
            kept = " API keys, app passwords, widget tokens, calendar feeds and Flow webhook tokens were kept " \
                "(--keep-credentials)." if self.options.keep_credentials else " API keys, Subsonic app passwords, " \
                "widget tokens, calendar feeds and Flow webhook tokens were revoked: create new ones."  # fmt: skip
            recovery_mode.update_checklist(db, "credentials", {
                "status": "done", "message": "Everyone signs in again; unused invitations were revoked. Links to statistics "
                "and shares of them have ended, others can't open earlier reports any more, and statistics and played songs "
                "on public pages are private." + kept,
                "counts": counts, "kept": self.options.keep_credentials})  # fmt: skip
        self.out("Credentials: " + ", ".join(f"{v} {k}" for k, v in counts.items()) + " revoked.")
        self.checkpoint.mark("credentials", {"counts": counts})

    # -- 10: register --

    def _register(self) -> None:
        from sqlalchemy import select

        from sonara.db.session import session_scope
        from sonara.models import VaultDestination
        from sonara.services.vault import repository

        info = self.info
        assert info is not None
        registered: dict[str, Any] = {}
        with session_scope() as db:
            destination = db.scalar(select(VaultDestination).where(
                VaultDestination.repository_id == uuid.UUID(self.header.repository_id)))  # fmt: skip
            if destination is not None:
                try:
                    registered = repository.sync_from_destination(db, destination, store=self.store,
                                                                  encryption=self.encryption)  # fmt: skip
                except (StoreError, repository.RepositoryError) as exc:
                    self.out(f"The repository's points couldn't be registered: {exc}")
                registered["fixed"] = _fix_points(db, destination.id, self.store, self.encryption)
                registered["destination"] = destination.name
            else:
                self.out("This repository isn't one of the restored server's destinations: add it in Vault → "
                         "Destinations to see its points.")  # fmt: skip
        self.checkpoint.mark("register", {k: v for k, v in registered.items() if isinstance(v, int | str)})

    # -- 11: finish --

    def _finish(self) -> None:
        from sonara.db.session import session_scope
        from sonara.models import VaultRestore
        from sonara.services.vault import recovery_mode

        info = self.info
        assert info is not None
        media = (self.checkpoint.result("media").get("counts") or {}) if self.checkpoint.done("media") else {}
        restored = int(media.get("restored", 0)) + int(media.get("present", 0))
        failed = sum(int(media.get(k, 0)) for k in ("missing", "damaged"))
        skipped = sum(int(media.get(k, 0)) for k in ("unavailable", "refused", "kept", "skipped"))
        state = "partial" if failed or skipped else "completed"
        now = utcnow()
        started = self.checkpoint.started_at
        duration = max(
            0.0, (now - (started if started.tzinfo else started.replace(tzinfo=UTC))).total_seconds()
        )
        with session_scope() as db:
            row = VaultRestore(kind="instance", state=state, point_id=info.id if _point_known(db, info.id) else None,
                               source="point", selection={"media": self.options.media},
                               target={"maps": len(self.options.maps)},
                               results={"counts": {"restored": restored, "skipped": skipped, "failed": failed},
                                        "steps": {s: self.checkpoint.result(s) for s in STEP_ORDER
                                                  if s != "validate"}},
                               started_at=started, finished_at=now, duration_s=round(duration, 1))  # fmt: skip
            db.add(row)
            db.flush()
            recovery_mode.update_checklist(db, "restore", {"status": "done", "restore_id": str(row.id),
                                                           "state": state})  # fmt: skip
            restore_id = str(row.id)
        self.checkpoint.mark(
            "finish", {"restore_id": restore_id, "state": state, "duration_s": round(duration, 1)}
        )
        self.out(f"Restore {state} in {duration / 60:.0f} minutes.")
        self.out("Next: start Sonara. It stays in recovery mode: nothing runs on a schedule, no downloads, no "
                 "webhooks, until an administrator reviews the checklist in Vault → Restore Center and approves "
                 "production activation.")  # fmt: skip
        with contextlib.suppress(OSError, ValueError):
            from sonara.services.vault import paths

            if self.options.work_dir is None:
                paths.remove(self.work)


# --- helpers ------------------------------------------------------------------------------------------------------


def _sha256(path: Path) -> bytes:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.digest()


def _free_name(path: Path) -> Path:
    if not path.exists():
        return path
    for n in range(1, 1000):
        candidate = path.with_name(f"{path.name}.{n}")
        if not candidate.exists():
            return candidate
    raise RestoreFailed(f"Too many earlier copies next to {path.name}.")


def _chain_entry(state: reader.ChainState, key: str) -> reader.FileEntry | None:
    row = state.conn.execute("SELECT data FROM entries WHERE key = ?", (key,)).fetchone()
    return reader.parse_entry(json.loads(row[0])) if row else None


def _absolute(value: str) -> bool:
    return Path(value).is_absolute() or value.startswith("/")  # a POSIX path is accepted on Windows too


def _map_kind(value: str) -> str:
    if value.startswith("s3://"):
        return "s3"
    if value.startswith(("http://", "https://")):
        return "endpoint"
    return "path"


def _point_known(db: Any, point_id: uuid.UUID) -> bool:
    from sonara.models import VaultRecoveryPoint

    return db.get(VaultRecoveryPoint, point_id) is not None


def _settle(db: Any, info: reader.PointInfo) -> dict[str, int]:
    """Close what the backup caught half-way: active Vault jobs, running restore tests and restores (their workers
    are gone), and points being created (the restored point itself becomes what its manifest says)."""
    from sqlalchemy import update

    from sonara.models import VaultJob, VaultRecoveryPoint, VaultRestore, VaultRestoreTest
    from sonara.services.vault import registry

    now = utcnow()
    message = "Stopped by an instance restore."
    jobs = db.execute(update(VaultJob).where(VaultJob.status.in_(registry.JOB_ACTIVE))
                      .values(status="failed", error=message, finished_at=now, worker_id=None,
                              waiting_for=None, next_attempt_at=None)).rowcount  # fmt: skip
    tests = db.execute(update(VaultRestoreTest).where(VaultRestoreTest.status.in_(("queued", "running")))
                       .values(status="failed", finished_at=now,
                               report={"error": message})).rowcount  # fmt: skip
    restores = db.execute(update(VaultRestore).where(VaultRestore.state == "running")
                          .values(state="failed", finished_at=now)).rowcount  # fmt: skip
    point = db.get(VaultRecoveryPoint, info.id)
    if point is not None and point.status == "creating":
        point.status = info.status
        point.completed_at = info.completed_at or point.completed_at
        point.error = None
    others = db.execute(update(VaultRecoveryPoint).where(VaultRecoveryPoint.status == "creating",
                                                         VaultRecoveryPoint.id != info.id)
                        .values(status="failed", error=message)).rowcount  # fmt: skip
    db.flush()
    return {"jobs": int(jobs or 0), "restore_tests": int(tests or 0), "restores": int(restores or 0),
            "points": int(others or 0)}  # fmt: skip


def _fix_points(db: Any, destination_id: uuid.UUID, store: VaultStore, encryption: Encryption) -> int:
    """Copies on this destination that the backup caught uploading: stored when the repository has their manifest."""
    from sqlalchemy import select

    from sonara.models import VaultPointCopy

    fixed = 0
    for copy in db.scalars(select(VaultPointCopy).where(VaultPointCopy.destination_id == destination_id,
                                                        VaultPointCopy.state == "uploading")):  # fmt: skip
        try:
            reader.read_point(store, copy.point_id, encryption)
        except (RepositoryError, ObjectMissing, StoreError, vault_crypto.CryptoError):
            continue
        copy.state = "stored"
        fixed += 1
    db.flush()
    return fixed


def _reseal(db: Any, material: reader.KeyMaterial) -> dict[str, int]:
    """Vault keys and naming keys sealed with this installation's secret again, from the key material given (the
    restored rows were sealed with the old server's secret when the secret key wasn't part of the point)."""
    from sqlalchemy import select

    from sonara.core.crypto import encrypt_secret
    from sonara.models import VaultDestination, VaultKey
    from sonara.services.vault import crypto, keys

    by_recipient: dict[str, str] = {}  # recipient -> identity
    for identity in material.identities:
        with contextlib.suppress(crypto.CryptoError):
            by_recipient[crypto.recipient_of(identity)] = identity
    counts = {"keys_readable": 0, "keys_resealed": 0, "keys_unreadable": 0, "naming_resealed": 0,
              "naming_unreadable": 0}  # fmt: skip
    for key in db.scalars(select(VaultKey)):
        try:
            keys.load_identity(key)
            counts["keys_readable"] += 1
        except keys.KeyUnavailable:
            found = by_recipient.get(key.recipient)
            if found is None:
                counts["keys_unreadable"] += 1
            else:
                key.identity_encrypted = encrypt_secret(found)
                counts["keys_resealed"] += 1
    for destination in db.scalars(
        select(VaultDestination).where(VaultDestination.naming_key_encrypted.is_not(None))
    ):
        try:
            keys.naming_key(destination)
        except keys.KeyUnavailable:
            value = material.naming_keys.get(str(destination.repository_id))
            if value is None:
                counts["naming_unreadable"] += 1
            else:
                destination.naming_key_encrypted = encrypt_secret(value.hex())
                counts["naming_resealed"] += 1
    db.flush()
    return counts


def _unreadable(values: list[bytes | None]) -> bool:
    from sonara.core.crypto import decrypt_secret

    for value in values:
        if value is None:
            continue
        try:
            decrypt_secret(value)
        except Exception:
            return True
    return False


def _unreadable_credentials(db: Any) -> dict[str, int]:
    from sqlalchemy import select

    from sonara.models import StorageCredential, Webhook, WebhookSubscription

    counts = {"storage_credentials": 0, "event_webhooks": 0, "notification_webhooks": 0}
    for credential in db.scalars(select(StorageCredential).where(StorageCredential.retired_at.is_(None))):
        if _unreadable(
            [credential.access_key_encrypted, credential.secret_encrypted, credential.extra_encrypted]
        ):
            counts["storage_credentials"] += 1
    for sub in db.scalars(select(WebhookSubscription)):
        if _unreadable([sub.url_encrypted, sub.secret_encrypted]):
            counts["event_webhooks"] += 1
    for hook in db.scalars(select(Webhook)):
        if _unreadable([hook.url_encrypted, hook.secret_encrypted]):
            counts["notification_webhooks"] += 1
    return counts


def _rebase(value: str, old: str, new: str) -> str | None:
    """``value`` moved from under ``old`` to under ``new`` (None: not under ``old``)."""
    path, before = Path(value), Path(old)
    if path == before:
        return str(Path(new))
    try:
        rest = path.relative_to(before)
    except ValueError:
        return None
    return str(Path(new) / rest)


def _s3_parts(value: str) -> tuple[str, str]:
    bucket, _, prefix = value[5:].partition("/")
    return bucket, prefix.strip("/")


def _remap(db: Any, maps: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Apply ``--map`` rewrites (checked first, then written). Library folders must stay inside
    ``SONARA_LIBRARY_BASES``; local locations inside the allowed local folders."""
    from sqlalchemy import select

    from sonara.core.errors import PathNotAllowed
    from sonara.core.paths import resolve_within_bases
    from sonara.models import LibraryRoot, StorageLocation, StorageProvider
    from sonara.services.storage import locations as storage_locations

    settings = get_settings()
    changes: list[dict[str, Any]] = []
    roots = list(db.scalars(select(LibraryRoot).order_by(LibraryRoot.name)))
    locations = list(db.scalars(select(StorageLocation).order_by(StorageLocation.name)))
    providers = {p.id: p for p in db.scalars(select(StorageProvider))}
    local_bases = [*settings.library_bases, settings.data_dir, *settings.storage_local_bases]
    planned: list[tuple[Callable[[], None], dict[str, Any]]] = []
    for old, new in maps:
        kind = _map_kind(old)
        if kind == "path":
            if not Path(new).is_absolute():
                raise RestoreFailed(f"--map {old}={new}: the new folder must be an absolute path.")
            for root in roots:
                if root.path.startswith("storage://"):
                    continue
                moved = _rebase(root.path, old, new)
                if moved is None:
                    continue
                try:
                    resolve_within_bases(moved, list(settings.library_bases))
                except PathNotAllowed:
                    raise RestoreFailed(f"{moved} isn't inside the allowed library folders (SONARA_LIBRARY_BASES): "
                                        "set it first.") from None  # fmt: skip
                planned.append((_setter(root, "path", moved, after=_sync_root(db, root, storage_locations.sync_root)),
                                {"map": old, "kind": "Library folder", "name": root.name, "from": root.path,
                                 "to": moved}))  # fmt: skip
            library_locations = {r.storage_location_id for r in roots}
            for location in locations:
                provider = providers.get(location.provider_id)
                if provider is None or provider.kind != "local" or not location.base_path:
                    continue
                if location.id in library_locations:
                    continue  # follows its library folder
                moved = _rebase(location.base_path, old, new)
                if moved is None:
                    continue
                try:
                    resolve_within_bases(moved, local_bases)
                except PathNotAllowed:
                    raise RestoreFailed(f"{moved} isn't inside the allowed local storage folders "
                                        "(SONARA_STORAGE_LOCAL_BASES).") from None  # fmt: skip
                planned.append((_setter(location, "base_path", moved),
                                {"map": old, "kind": "Storage location", "name": location.name,
                                 "from": location.base_path, "to": moved}))  # fmt: skip
        elif kind == "s3":
            old_bucket, old_prefix = _s3_parts(old)
            new_bucket, new_prefix = _s3_parts(new)
            if not old_bucket or not new_bucket:
                raise RestoreFailed(f"--map {old}={new}: give s3://bucket[/prefix] on both sides.")
            for location in locations:
                if location.bucket != old_bucket:
                    continue
                prefix = (location.prefix or "").strip("/")
                if old_prefix and prefix != old_prefix and not prefix.startswith(old_prefix + "/"):
                    continue
                rest = prefix[len(old_prefix) :].strip("/") if old_prefix else prefix
                moved_prefix = "/".join(p for p in (new_prefix, rest) if p)
                before = f"s3://{location.bucket}/{prefix}".rstrip("/")
                after = f"s3://{new_bucket}/{moved_prefix}".rstrip("/")

                def apply(loc: Any = location, bucket: str = new_bucket, value: str = moved_prefix) -> None:
                    loc.bucket, loc.prefix = bucket, value

                planned.append((apply, {"map": old, "kind": "Storage location", "name": location.name,
                                        "from": before, "to": after}))  # fmt: skip
        else:
            for provider in providers.values():
                if (provider.endpoint_url or "").rstrip("/") != old.rstrip("/"):
                    continue
                planned.append((_setter(provider, "endpoint_url", new.rstrip("/")),
                                {"map": old, "kind": "Storage provider", "name": provider.name,
                                 "from": provider.endpoint_url, "to": new.rstrip("/")}))  # fmt: skip
    for apply_change, change in planned:
        apply_change()
        changes.append(change)
    db.flush()
    return changes


def _sync_root(db: Any, root: Any, sync: Callable[[Any, Any], None]) -> Callable[[], None]:
    def apply() -> None:
        sync(db, root)

    return apply


def _setter(
    row: Any, attribute: str, value: Any, *, after: Callable[[], None] | None = None
) -> Callable[[], None]:
    def apply() -> None:
        setattr(row, attribute, value)
        if after is not None:
            after()

    return apply


def _retest_storage(db: Any) -> None:
    """Every location and provider is tested again (VD16): capabilities re-detected, health unknown, probed soon."""
    from sqlalchemy import delete, update

    from sonara.models import StorageLocation, StorageProvider
    from sonara.models.storage import StorageCapability

    now = utcnow()
    db.execute(delete(StorageCapability))
    db.execute(update(StorageLocation).values(last_test_ok=None, health_status="unknown", health_error=None,
                                              consecutive_failures=0, unavailable_since=None,
                                              next_probe_at=now))  # fmt: skip
    db.execute(update(StorageProvider).values(last_test_ok=None))
    db.flush()


class _Targets:
    """Where each kind of file goes on this server, and whether it may be written."""

    def __init__(self, db: Any) -> None:
        from sqlalchemy import select

        from sonara.models import LibraryRoot

        settings = get_settings()
        self.db = db
        self.roots = {str(r.id): (r.path, r.read_only, r.enabled) for r in db.scalars(select(LibraryRoot))}
        self.bases = list(settings.library_bases)
        self.dirs = {"artwork": settings.resolved_artwork_dir, "video": settings.resolved_videos_dir,
                     "file": settings.data_dir}  # fmt: skip
        self._remote: dict[str, bool] = {}

    def _on_location(self, entry: reader.FileEntry) -> bool:
        """Artwork and videos stored on a Storage location (restored through Storage, not here)."""
        if entry.id is None or entry.t not in ("artwork", "video"):
            return False
        cached = self._remote.get(entry.key)
        if cached is not None:
            return cached
        from sonara.models import Artwork, VideoFile

        model = Artwork if entry.t == "artwork" else VideoFile
        row = self.db.get(model, uuid.UUID(entry.id))
        remote = bool(row is not None and row.storage_location_id is not None)
        if len(self._remote) < 10_000:
            self._remote[entry.key] = remote
        return remote

    def resolve(self, entry: reader.FileEntry) -> tuple[Path | None, Path | None, str | None]:
        """(base folder, target file, problem): problem ``unavailable`` or ``refused`` when it can't be placed."""
        from sonara.core.errors import PathNotAllowed
        from sonara.core.paths import resolve_within_bases, safe_join

        if entry.t == "audio":
            root = self.roots.get(entry.root or "")
            if root is None:
                return None, None, "refused"  # its library folder no longer exists in the restored database
            path, _read_only, _enabled = root
            if path.startswith("storage://"):
                return None, None, "unavailable"
            base = Path(path)
            if not base.is_dir():
                return base, None, "unavailable"  # not mounted here
            try:
                resolve_within_bases(str(base), self.bases)
            except PathNotAllowed:
                return base, None, "refused"
        else:
            if self._on_location(entry):
                return None, None, "unavailable"
            base = self.dirs[entry.t]
            base.mkdir(parents=True, exist_ok=True)
        try:
            return base, safe_join(base, entry.path), None
        except PathNotAllowed:
            return base, None, "refused"

    def writable(self, entry: reader.FileEntry) -> bool:
        if entry.t != "audio":
            return True
        root = self.roots.get(entry.root or "")
        return bool(root is not None and not root[1])


def _import_deletions(db: Any, records: Any) -> int:
    from sonara.models import User, VaultDeletionRecord
    from sonara.services.vault import registry

    imported = 0
    for document in records:
        try:
            record_id = uuid.UUID(str(document.get("id")))
        except ValueError:
            continue
        kind = document.get("kind")
        if kind not in registry.DELETION_KINDS or db.get(VaultDeletionRecord, record_id) is not None:
            continue
        actor = document.get("actor_id")
        actor_id = None
        with contextlib.suppress(ValueError, TypeError):
            candidate = uuid.UUID(str(actor)) if actor else None
            actor_id = candidate if candidate is not None and db.get(User, candidate) is not None else None
        subject = document.get("subject") if isinstance(document.get("subject"), dict) else {}
        reason = document.get("reason") if isinstance(document.get("reason"), str) else None
        created = _time(document.get("created_at")) or utcnow()
        db.add(VaultDeletionRecord(id=record_id, kind=kind, subject=subject, actor_id=actor_id,
                                   reason=reason[:2000] if reason else None, mirrored_at=utcnow(),
                                   created_at=created))  # fmt: skip
        imported += 1
    db.flush()
    return imported


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _revoke(db: Any, *, keep: bool) -> dict[str, int]:
    """Credentials a restore must not bring back (VG37): sessions, unused invitations, Blends' invitations and guest
    links, and links to statistics always (one that was taken back since the backup would work again); API keys, Subsonic app passwords, widget tokens, calendar feeds and Flow webhook tokens unless ``keep``."""
    from sqlalchemy import update

    from sonara.models import ApiKey, AuthSession, FlowTrigger, Invite, SubsonicCredential, WidgetToken
    from sonara.models.watch import WatchCalendarFeed
    from sonara.services.blend import vault as blend_vault
    from sonara.services.insights import links as insights_links

    now = utcnow()

    def revoke(model: Any, *where: Any) -> int:
        result = db.execute(update(model).where(model.revoked_at.is_(None), *where).values(revoked_at=now))
        return int(result.rowcount or 0)

    counts = {"sessions": revoke(AuthSession), "invitations": revoke(Invite, Invite.used_at.is_(None))}
    counts |= blend_vault.revoke_links(db, now=now)
    counts["insights_links"] = insights_links.revoke_all(db)
    if not keep:
        counts["api_keys"] = revoke(ApiKey)
        counts["subsonic_app_passwords"] = revoke(SubsonicCredential)
        counts["widget_tokens"] = revoke(WidgetToken)
        counts["calendar_feeds"] = revoke(WatchCalendarFeed)
        counts["flow_webhook_tokens"] = int(db.execute(
            update(FlowTrigger).where(FlowTrigger.webhook_token_hash.is_not(None))
            .values(webhook_token_hash=None, webhook_token_created_at=None)).rowcount or 0)  # fmt: skip
    db.flush()
    return counts
