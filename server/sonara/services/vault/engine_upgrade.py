"""The pre-upgrade recovery point (decisions §10): before ``sonara api`` or ``sonara migrate`` applies pending
migrations, a database + configuration point is written to this server's Vault folder.

It works without Sonara Vault's tables (the 1.11 → 1.12 upgrade creates them): nothing here uses the Vault ORM. The
point goes straight into the built-in repository (``<SONARA_BACKUP_DIR>/vault/repo``: header created when missing,
objects under their content names, the manifest last); after the migrations, the bootstrap's
``sync_from_destination`` registers it like any point found on a destination. When the built-in repository is
encrypted (its key is read with plain SQL), the point is encrypted too.

``SONARA_VAULT_PREUPGRADE_BACKUP=off`` skips it (logged loudly). A failure refuses the start: the caller stops with
the message rather than migrating without a way back.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

from sonara import __version__
from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow

logger = logging.getLogger("sonara.vault.engine")

__all__ = ["PreUpgradeFailed", "pending_migrations", "run", "run_if_needed"]


class PreUpgradeFailed(Exception):
    """The pre-upgrade backup couldn't be written (the message is safe to print)."""


def pending_migrations() -> tuple[str | None, bool]:
    """(current revision, whether migrations are pending). A database without Sonara's schema has nothing to back
    up (None, False)."""
    from alembic.runtime.migration import MigrationContext

    from sonara.db.migrations import head_revisions
    from sonara.db.session import get_engine

    with get_engine().connect() as conn:
        if conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar() is None:
            return None, False
        heads = frozenset(MigrationContext.configure(conn).get_current_heads())
    if not heads:
        return None, False
    return ",".join(sorted(heads)), heads != head_revisions()


def _encryption(conn: Any) -> Any:
    """The built-in destination's encryption for writing, read with plain SQL (the Vault models may be newer than
    the schema). NONE when Vault's tables don't exist yet or the folder isn't encrypted."""
    from sonara.core.crypto import decrypt_secret
    from sonara.services.vault import repository

    if conn.execute(text("SELECT to_regclass('public.vault_destinations')")).scalar() is None:
        return repository.NONE
    row = conn.execute(text(
        "SELECT d.encryption, d.naming_key_encrypted, k.key_id, k.recipient FROM vault_destinations d "
        "LEFT JOIN vault_keys k ON k.id = d.key_id WHERE d.kind = 'builtin' LIMIT 1"
    )).first()  # fmt: skip
    if row is None or row[0] != "age":
        return repository.NONE
    if row[1] is None or row[3] is None:
        raise PreUpgradeFailed("this server's backup folder is encrypted but its key can't be read")
    naming = bytes.fromhex(decrypt_secret(bytes(row[1])))
    return repository.Encryption(key_id=row[2], recipient=row[3], naming_key=naming)


def run(*, revision: str | None = None) -> dict[str, Any]:
    """Write the pre-upgrade point (database + configuration) to the built-in repository. Returns its id and
    sizes; raises :class:`PreUpgradeFailed`."""
    from sonara.db.session import get_engine
    from sonara.services import backup
    from sonara.services.vault import crypto, engine_catalog, paths, repository
    from sonara.services.vault.store import LocalStore, ObjectExists

    point_id = uuid.uuid4()
    try:
        store = LocalStore(paths.repo_dir(), label="Built-in")
        with get_engine().connect() as conn:
            encryption = _encryption(conn)
            instance = conn.execute(text("SELECT value->>'instance_id' FROM system_settings WHERE key = 'instance'")
                                    ).scalar() if conn.execute(text("SELECT to_regclass('public.system_settings')")
                                                               ).scalar() else None  # fmt: skip
            conn.rollback()
        header = repository.read_header(store)
        if header is None:
            repository.init_repository(store, repository_id=uuid.uuid4(), encrypted=encryption.encrypted,
                                       instance_id=instance,
                                       key_ids=[encryption.key_id] if encryption.key_id else [])  # fmt: skip
        with paths.scratch("preupgrade") as work:
            result = backup.dump_database(out_path=work / "database.tar.gz", work_dir=work,
                                          readers={"config": engine_catalog.config_reader()})  # fmt: skip
            if result.path is None or result.sha256 is None:
                raise PreUpgradeFailed("the database dump wrote no archive")
            objects: dict[str, dict[str, Any]] = {}
            parts: list[tuple[str, Path, bytes | None]] = [("database", result.path, result.sha256)]
            config_file = work / engine_catalog.CONFIG
            if config_file.is_file():
                parts.append(("config", config_file, None))
            for part, path, sha in parts:
                if sha is None:
                    sha = repository._hash_file(path)[0]
                size = path.stat().st_size
                name = crypto.object_name(sha, encryption.naming_key if encryption.encrypted else None)
                upload, stored_sha, stored_size = path, sha, size
                if encryption.encrypted:
                    sealed = work / f"{part}.age"
                    sealed_result = crypto.encrypt_file(path, sealed, encryption.recipients())
                    upload, stored_sha, stored_size = (
                        sealed,
                        sealed_result.stored_sha256,
                        sealed_result.stored_size,
                    )
                with contextlib.suppress(ObjectExists):  # the same bytes are already there
                    store.put_file(name, upload, size=stored_size, sha256=stored_sha, if_none_match=True)
                objects[part] = {"object": name, "sha256": sha.hex(), "size": size, "stored_size": stored_size,
                                 "stored_sha256": stored_sha.hex()}  # fmt: skip
            manifest = result.manifest
            now = utcnow()
            document: dict[str, Any] = {
                "id": point_id, "kind": "upgrade", "policy": None, "parent": None, "base": None,
                "created_at": manifest["created_at"], "completed_at": now, "status": "complete",
                "categories": ["database", "configuration"] if "config" in objects else ["database"],
                "coverage": {"categories": {
                    "database": {"state": "complete", "tables": len(manifest["tables"]), "rows": result.rows,
                                 "note": "A complete logical dump, made before updating Sonara."},
                    "configuration": {"state": "complete" if "config" in objects else "partial"}}},
                "boundary": result.boundary,
                "counts": {"tables": len(manifest["tables"]), "rows": result.rows,
                           "bytes_total": result.size},
                "key_id": encryption.key_id,
                "database": {**objects["database"], "format": manifest["format"],
                             "format_version": manifest["format_version"],
                             "alembic_revision": manifest["alembic_revision"], "tables": len(manifest["tables"]),
                             "rows": result.rows, "members": result.members(),
                             "excluded": manifest.get("excluded") or {}, "nulled": manifest.get("nulled") or {}},
                "files": None, "catalog": None, "config": objects.get("config"), "secret_key": None,
                "instance_id": instance, "sonara_version": __version__, "origin": "system",
                "note": f"Before updating to Sonara {__version__} (database revision {revision or '?'}).",
            }  # fmt: skip
            repository.write_point_manifest(store, document, encryption)
    except PreUpgradeFailed:
        raise
    except Exception as exc:
        logger.exception("the pre-upgrade backup failed")
        message = getattr(exc, "message", None) or str(exc) or type(exc).__name__
        raise PreUpgradeFailed(f"the backup before updating couldn't be written: {message}") from exc
    logger.info("pre-upgrade backup written", extra={"point_id": str(point_id), "size": result.size})
    return {"point_id": str(point_id), "size": result.size, "rows": result.rows}


def run_if_needed() -> dict[str, Any] | None:
    """The start-up hook (``sonara api`` with auto-migrate, ``sonara migrate``): a point when migrations are pending
    and the setting allows it. Raises :class:`PreUpgradeFailed` when the point can't be written."""
    if not get_settings().vault_preupgrade_backup:
        revision, pending = pending_migrations()
        if pending:
            logger.warning(
                "SONARA_VAULT_PREUPGRADE_BACKUP is off: migrating the database WITHOUT a backup made just before "
                "(revision %s)",
                revision,
            )
        return None
    revision, pending = pending_migrations()
    if not pending:
        return None
    logger.info("migrations are pending: writing a backup to this server's Vault folder first")
    return run(revision=revision)
