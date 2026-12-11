"""Backups and restores of everything Sonara keeps outside your music.

A backup is one ``.tar.gz`` file in ``SONARA_BACKUP_DIR`` with:

* ``manifest.json``: format version, Sonara version, the database's migration revision, and every table
  with its columns and row count;
* ``db/<table>.csv``: each table, copied out of PostgreSQL with ``COPY`` inside one read-only snapshot, so
  the backup is consistent while Sonara keeps running;
* ``config/secret.key`` (unless left out): the key that encrypts stored credentials (Spotify tokens,
  webhook addresses, two-factor secrets). Without it those can't be read after a restore;
* ``artwork/``: downloaded and uploaded artwork and its thumbnails (unless left out).

Music files, downloads in progress, the transcode cache and Redis aren't included: your music is the source
of truth and the rest is rebuilt.

A restore (``sonara restore``, with Sonara stopped) recreates the schema at the backup's revision, loads
every table, puts the files back, then migrates to the current version. It needs no ``pg_dump`` and works
across PostgreSQL versions.

Sonara Storage (Phase 31): when a routing rule places ``backups`` on a storage location, each scheduled or manual
backup is uploaded there after it's written (verified), and ``backup_records.storage_location_id`` and
``object_key`` name the object. The local file is then deleted unless the backup setting ``keep_local_copy`` is on
(off by default: the location is where backups should live). Backups sent to a location leave the secret key out
unless ``storage.remote_backups_include_secret_key`` is on: keep the key somewhere else, because a backup with it
can decrypt every stored credential. Artwork stored on a location isn't in the backup's ``artwork/`` (it lives on
that location). Downloads and restores (``sonara restore --backup-id``) read remote backups from their location;
retention deletes remote objects too (audited).
"""

from __future__ import annotations

import contextlib
import gzip
import io
import json
import logging
import os
import re
import shutil
import tarfile
import tempfile
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.config import get_settings
from sonara.core.crypto import SECRET_FILE_NAME
from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.db.base import Base
from sonara.models import BackupRecord, StorageLocation, User

__all__ = ["BackupError", "BackupRecord", "Options", "create", "inspect", "restore", "restore_database"]

logger = logging.getLogger(__name__)

FORMAT = "sonara-backup"
FORMAT_VERSION = 1
_NAME = re.compile(r"^sonara-backup-\d{8}-\d{6}(?:-[a-z0-9]{6})?\.tar\.gz$")
_SKIP_TABLES = frozenset({"alembic_version"})


class BackupError(Exception):
    pass


def backup_dir() -> Path:
    path = get_settings().resolved_backup_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


def _tables() -> list[Any]:
    """Every application table, parents before children."""
    return [t for t in Base.metadata.sorted_tables if t.name not in _SKIP_TABLES]


@dataclass(frozen=True, slots=True)
class Options:
    include_secret_key: bool = True
    include_artwork: bool = True


def _add_bytes(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = int(utcnow().timestamp())
    info.mode = 0o600
    archive.addfile(info, io.BytesIO(data))


def create(options: Options, *, path: Path | None = None) -> tuple[Path, dict[str, Any]]:
    """Write a backup file and return its path and manifest. The database stays fully usable meanwhile."""
    from sonara.db.session import get_engine

    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    target = path or backup_dir() / f"sonara-backup-{stamp}-{uuid.uuid4().hex[:6]}.tar.gz"
    partial = target.with_name(target.name + ".partial")
    manifest: dict[str, Any] = {"format": FORMAT, "format_version": FORMAT_VERSION, "sonara_version": __version__,
                                "created_at": utcnow().isoformat(), "tables": {}, "includes": []}  # fmt: skip
    settings = get_settings()
    raw = get_engine().raw_connection()
    driver = raw.driver_connection
    raw.detach()  # this connection's settings change; never hand it back to the pool
    assert isinstance(driver, psycopg.Connection)
    driver.rollback()
    # One consistent, read-only snapshot for every table, without blocking writers.
    driver.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    driver.read_only = True
    try:
        with gzip.open(partial, "wb", compresslevel=6) as gz, tarfile.open(fileobj=gz, mode="w") as archive:
            cursor = driver.cursor()
            cursor.execute("SELECT version_num FROM alembic_version")
            revisions = [r[0] for r in cursor.fetchall()]
            if len(revisions) != 1:
                raise BackupError("the database has no single migration revision; is it set up?")
            manifest["alembic_revision"] = revisions[0]
            for table in _tables():
                columns = [c.name for c in table.columns if c.computed is None]  # generated columns rebuild
                column_list = ", ".join(f'"{c}"' for c in columns)
                with tempfile.TemporaryFile() as spool:
                    with cursor.copy(
                        f'COPY "{table.name}" ({column_list}) TO STDOUT WITH (FORMAT csv)'
                    ) as copy:
                        for chunk in copy:
                            spool.write(bytes(chunk))
                    size = spool.tell()
                    spool.seek(0)
                    info = tarfile.TarInfo(f"db/{table.name}.csv")
                    info.size, info.mtime, info.mode = size, int(utcnow().timestamp()), 0o600
                    archive.addfile(info, spool)
                cursor.execute(f'SELECT count(*) FROM "{table.name}"')  # noqa: S608 - names come from the ORM
                row = cursor.fetchone()
                manifest["tables"][table.name] = {"columns": columns, "rows": int(row[0]) if row else 0}
            driver.rollback()
            if options.include_secret_key:
                key_file = settings.resolved_config_dir / SECRET_FILE_NAME
                if key_file.is_file():
                    archive.add(key_file, arcname=f"config/{SECRET_FILE_NAME}")
                    manifest["includes"].append("secret_key")
                elif settings.secret_key is not None:
                    manifest["includes"].append("secret_key_from_environment")
            if options.include_artwork:
                artwork = settings.resolved_artwork_dir
                if artwork.is_dir():
                    archive.add(artwork, arcname="artwork", recursive=True)
                    manifest["includes"].append("artwork")
            _add_bytes(archive, "manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
        os.replace(partial, target)
        with contextlib.suppress(OSError):
            os.chmod(target, 0o600)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
    finally:
        raw.close()
    return target, manifest


# --- records, schedule and retention ---------------------------------------------------------------------------


def _remote_location(db: Session) -> StorageLocation | None:
    """The storage location a routing rule picks for backups (None: they stay in the backup folder)."""
    from sonara.services.storage import routing

    try:
        return routing.choose_location(db, routing.RouteContext(content_type="backups"), default=None)
    except Exception:
        logger.warning("backup routing skipped", exc_info=True)
        return None


def _keep_local(db: Session) -> bool:
    from sonara.services.settings import BackupSettings, get_group

    return bool(get_group(db, "backups", BackupSettings).keep_local_copy)


def _offload(db: Session, record: BackupRecord, path: Path, location: StorageLocation) -> dict[str, Any]:
    """Upload a finished backup to its location (verified); the local file goes unless it's kept."""
    from sonara.services.storage import background, objects

    key = f"backups/{path.name}"
    try:
        with background.transfer("backups"):  # the background transfer manager's bandwidth limit for backups
            objects.put_file(db, location, key, path, content_type="application/gzip", if_none_match=True)
    except Exception as exc:
        message = getattr(exc, "message", None) or type(exc).__name__
        logger.warning("backup kept locally: upload failed", extra={"location_id": str(location.id)})
        return {
            "location": location.name,
            "uploaded": False,
            "error": f"Not uploaded to {location.name}: {message}",
        }
    record.storage_location_id, record.object_key = location.id, key
    kept = _keep_local(db)
    if not kept:
        path.unlink(missing_ok=True)
    return {"location": location.name, "uploaded": True, "local_copy": kept}


def run(db: Session, record: BackupRecord, options: Options) -> BackupRecord:
    """Create the backup for a queued record, updating it as it goes."""
    record.status, record.started_at = "running", utcnow()
    db.commit()
    location = _remote_location(db)
    secret_left_out = False
    if location is not None and options.include_secret_key:
        from sonara.services.storage import config as storage_config

        if not storage_config.settings(db).remote_backups_include_secret_key:
            options, secret_left_out = replace(options, include_secret_key=False), True
    try:
        path, manifest = create(options)
    except Exception as exc:
        db.rollback()
        record.status, record.finished_at, record.error = (
            "failed",
            utcnow(),
            f"{type(exc).__name__}: {exc}"[:2000],
        )
        db.commit()
        _notify(db, record)
        raise
    record.status, record.finished_at = "completed", utcnow()
    record.filename, record.size_bytes = path.name, path.stat().st_size
    details: dict[str, Any] = {"tables": len(manifest["tables"]),
                               "rows": sum(t["rows"] for t in manifest["tables"].values()),
                               "includes": manifest["includes"], "alembic_revision": manifest["alembic_revision"]}  # fmt: skip
    if location is not None:
        details["storage"] = {**_offload(db, record, path, location), "secret_key_left_out": secret_left_out}
    record.details = details
    from sonara.services import hooks

    hooks.emit(db, "backup.completed", {"backup_id": str(record.id), "kind": record.kind, "filename": record.filename,
                                        "size_bytes": record.size_bytes})  # fmt: skip
    db.commit()
    _notify(db, record)
    return record


def _notify(db: Session, record: BackupRecord) -> None:
    from sonara.services import notifications

    if record.status == "completed":
        size = f"{(record.size_bytes or 0) / 1024 / 1024:.1f} MB"
        notifications.notify_permission(db, "system.manage", "system", "Backup completed", f"{record.filename} ({size})",
                                        data={"backup_id": str(record.id)}, group_key="backup")  # fmt: skip
    else:
        notifications.notify_permission(db, "system.manage", "system", "Backup failed", record.error or "",
                                        data={"backup_id": str(record.id)}, group_key="backup-failed")  # fmt: skip
    db.commit()


def queue(db: Session, *, kind: str, actor_id: uuid.UUID | None) -> BackupRecord:
    record = BackupRecord(kind=kind, status="queued", created_by_id=actor_id)
    db.add(record)
    db.flush()
    return record


def get(db: Session, backup_id: uuid.UUID) -> BackupRecord:
    record = db.get(BackupRecord, backup_id)
    if record is None:
        raise NotFound("Backup not found.")
    return record


def file_for(record: BackupRecord) -> Path:
    if record.status != "completed" or not record.filename or not _NAME.fullmatch(record.filename):
        raise NotFound("This backup has no file.")
    path = backup_dir() / record.filename
    if not path.is_file():
        raise NotFound("The backup file is missing from the backup folder.")
    return path


def is_remote(record: BackupRecord) -> bool:
    """The backup's file is (also) on a storage location."""
    return record.storage_location_id is not None and bool(record.object_key)


def has_file(record: BackupRecord) -> bool:
    try:
        file_for(record)
    except NotFound:
        return record.status == "completed" and is_remote(record)
    return True


def open_remote(db: Session, record: BackupRecord) -> tuple[Iterator[bytes], int | None, Callable[[], None]]:
    """The backup's bytes from its storage location: ``(chunks, size, close)``."""
    from sonara.services.storage import registry

    location = db.get(StorageLocation, record.storage_location_id) if record.storage_location_id else None
    if record.status != "completed" or location is None or not record.object_key:
        raise NotFound("This backup has no file.")
    stream = registry.adapter_for(db, location, foreground=True).open(record.object_key)
    return iter(stream), stream.content_length, stream.close


def fetch_remote(db: Session, record: BackupRecord) -> Path:
    """Download a backup stored on a location into the backup folder (verified) and return its path."""
    from sonara.services.storage import objects

    with contextlib.suppress(NotFound):
        return file_for(record)
    location = db.get(StorageLocation, record.storage_location_id) if record.storage_location_id else None
    if (
        location is None
        or not record.object_key
        or not record.filename
        or not _NAME.fullmatch(record.filename)
    ):
        raise NotFound("This backup has no file.")
    target = backup_dir() / record.filename
    objects.get_to_file(db, location, record.object_key, target, foreground=True)
    return target


def remove(
    db: Session, record: BackupRecord, *, actor: User | None = None, reason: str = "Backup deleted"
) -> None:
    """Delete a backup's file (and its object on a storage location, audited) and its record."""
    if is_remote(record):
        from sonara.services.storage import objects
        from sonara.services.storage.base import ObjectNotFound

        location = db.get(StorageLocation, record.storage_location_id)
        if location is not None and record.object_key:
            with contextlib.suppress(ObjectNotFound):
                objects.delete(
                    db, location, record.object_key, actor=actor, reason=reason, size=record.size_bytes
                )
    if record.filename and _NAME.fullmatch(record.filename):
        with contextlib.suppress(FileNotFoundError):
            (backup_dir() / record.filename).unlink()
    db.delete(record)
    db.flush()


def prune(db: Session, keep: int) -> int:
    """Keep the newest ``keep`` completed scheduled backups; manual ones are never pruned automatically."""
    old = list(
        db.scalars(
            select(BackupRecord)
            .where(BackupRecord.kind == "scheduled", BackupRecord.status == "completed")
            .order_by(BackupRecord.finished_at.desc())
            .offset(keep)
        )
    )
    removed = 0
    for record in old:
        try:
            with db.begin_nested():
                remove(db, record, reason="Backup retention")
            removed += 1
        except Exception:
            logger.warning("old backup not pruned (its storage location can't be reached)",
                           extra={"backup_id": str(record.id)}, exc_info=True)  # fmt: skip
    # Records of failed or abandoned runs older than 30 days.
    db.execute(
        delete(BackupRecord).where(BackupRecord.status.in_(("failed", "queued", "running")),
                                   BackupRecord.created_at < utcnow() - timedelta(days=30))
    )  # fmt: skip
    return removed


def fail_stale(db: Session) -> int:
    """Mark runs that were interrupted (worker restarted) as failed after six hours."""
    stale = list(
        db.scalars(
            select(BackupRecord).where(
                BackupRecord.status.in_(("queued", "running")),
                BackupRecord.created_at < utcnow() - timedelta(hours=6),
            )
        )
    )
    for record in stale:
        record.status, record.finished_at, record.error = (
            "failed",
            utcnow(),
            "Interrupted (the worker restarted).",
        )
    db.flush()
    return len(stale)


# --- restore -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Inspection:
    manifest: dict[str, Any]
    members: list[str]


def _safe_members(archive: tarfile.TarFile) -> Iterator[tarfile.TarInfo]:
    for member in archive.getmembers():
        name = member.name
        if name.startswith(("/", "\\")) or ".." in Path(name).parts or ":" in name:
            raise BackupError(f"unsafe path in backup: {name!r}")
        if not (member.isfile() or member.isdir()):
            raise BackupError(f"unsupported entry in backup: {name!r}")
        yield member


def inspect(path: Path) -> Inspection:
    try:
        with tarfile.open(path, mode="r:gz") as archive:
            members = [m.name for m in _safe_members(archive)]
            handle = archive.extractfile("manifest.json") if "manifest.json" in members else None
            if handle is None:
                raise BackupError("not a Sonara backup (no manifest.json)")
            manifest = json.loads(handle.read())
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        raise BackupError(f"not a readable backup file ({type(exc).__name__})") from exc
    if manifest.get("format") != FORMAT:
        raise BackupError("not a Sonara backup")
    if int(manifest.get("format_version", 0)) > FORMAT_VERSION:
        raise BackupError("this backup was made by a newer Sonara; upgrade Sonara before restoring it")
    return Inspection(manifest, members)


# Archive limits for restores (the migration reader's checks, sized for backups: a database dump compresses well and
# artwork may hold many files). gzip can't exceed about 1,032:1, so a higher ratio is a damaged or hostile file.
_GB = 1024**3
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _restore_limits() -> Any:
    from sonara.services.migrate.archives import Limits

    gb = _GB
    return Limits(max_members=1_000_000, max_member_bytes=256 * gb, max_total_bytes=4096 * gb, max_ratio=1100)


def _check_manifest(info: Inspection) -> tuple[str, dict[str, dict[str, Any]]]:
    """The archive's revision and tables, checked before anything is touched: a revision this Sonara knows, table
    and column names that are plain identifiers, and no files a backup doesn't have."""
    from alembic.script import ScriptDirectory

    from sonara.db.migrations import alembic_config

    manifest = info.manifest
    revision = str(manifest.get("alembic_revision") or "")
    known = {rev.revision for rev in ScriptDirectory.from_config(alembic_config()).walk_revisions()}
    if revision not in known:
        raise BackupError(f"the backup's database revision {revision!r} is unknown to this Sonara version "
                          "(made by a newer version?)")  # fmt: skip
    tables: dict[str, dict[str, Any]] = {}
    for name, spec in (manifest.get("tables") or {}).items():
        if not isinstance(name, str) or not _IDENTIFIER.match(name) or name in _SKIP_TABLES:
            raise BackupError(f"the backup has an unknown table {str(name)[:80]!r}")
        columns = spec.get("columns") if isinstance(spec, dict) else None
        if (
            not isinstance(columns, list)
            or not columns
            or not all(isinstance(c, str) and _IDENTIFIER.match(c) for c in columns)
        ):
            raise BackupError(f"the backup has unknown columns in {name!r}")
        tables[name] = {"columns": list(columns), "rows": int(spec.get("rows") or 0)}
    allowed_db = {f"db/{name}.csv" for name in tables}
    for member in info.members:
        if not (member in ("manifest.json", "config", "db", f"config/{SECRET_FILE_NAME}") or member in allowed_db
                or member == "artwork" or member.startswith("artwork/")):  # fmt: skip
            raise BackupError(f"unexpected file in backup: {member!r}")
    return revision, tables


def _extract(path: Path, target: Path, wanted: Callable[[str], bool]) -> list[str]:
    """Extract the members ``wanted`` accepts into ``target`` under the archive limits (no links or special files,
    member and total sizes, compression ratio) after checking there is room for them. Returns their names."""
    from sonara.core.paths import safe_join
    from sonara.services.migrate.archives import open_archive
    from sonara.services.migrate.base import UnreadableFile

    try:
        with open_archive(path, "tar", limits=_restore_limits()) as archive:
            members = [m for m in archive.members() if wanted(m.name)]
            needed = sum(m.size for m in members)
            free = shutil.disk_usage(target).free
            if needed + 256 * 1024 * 1024 > free:
                raise BackupError(f"not enough free space to unpack the backup ({needed / 1024**3:.1f} GB needed "
                                  f"next to {target.name}, {free / 1024**3:.1f} GB free)")  # fmt: skip
            for member in members:
                destination = safe_join(target, member.name)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, destination.open("wb") as out:
                    shutil.copyfileobj(source, out, 1 << 20)
            return [m.name for m in members]
    except UnreadableFile as exc:
        raise BackupError(exc.message) from exc


def _target_url(url: str | None) -> str:
    return url or get_settings().resolved_database_url


def _validate_schema(conn: Any, tables: dict[str, dict[str, Any]]) -> None:
    """The backup's tables and columns against the schema the migrations just created at its revision."""
    rows = conn.execute(text(
        "SELECT table_name, column_name, is_generated FROM information_schema.columns "
        "WHERE table_schema = 'public'"
    )).all()  # fmt: skip
    schema: dict[str, dict[str, bool]] = {}
    for table_name, column_name, generated in rows:
        schema.setdefault(table_name, {})[column_name] = generated == "ALWAYS"
    for name, spec in tables.items():
        columns = schema.get(name)
        if columns is None:
            raise BackupError(f"the backup has an unknown table {name!r}")
        if not all(c in columns and not columns[c] for c in spec["columns"]):
            raise BackupError(f"the backup has unknown columns in {name!r}")


def _reseed_sequences(cursor: Any) -> int:
    """Move every identity and serial sequence past the largest value loaded (``setval``)."""
    cursor.execute(
        "SELECT c.relname, a.attname, pg_get_serial_sequence(format('%I.%I', n.nspname, c.relname), a.attname) "
        "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped "
        "AND pg_get_serial_sequence(format('%I.%I', n.nspname, c.relname), a.attname) IS NOT NULL"
    )
    found = cursor.fetchall()
    for table_name, column_name, sequence in found:
        cursor.execute(
            sql.SQL("SELECT setval(%s::regclass, COALESCE(m.v, 1), m.v IS NOT NULL) "
                    "FROM (SELECT max({}) AS v FROM {}) m").format(
                sql.Identifier(column_name), sql.Identifier(table_name)),
            (sequence,),
        )  # fmt: skip
    return len(found)


def restore_database(
    archive_path: Path,
    *,
    url: str | None = None,
    log: Callable[[str], None] = print,
    upgrade: bool = True,
) -> dict[str, Any]:
    """Replace the database at ``url`` (default: this installation's) with a backup archive's, with its own engine.

    1. the manifest is checked (known revision, identifier names, expected files) and the ``db/`` tables are
       extracted under the archive limits into ``<SONARA_BACKUP_DIR>/vault/work/``;
    2. in **one transaction** on the target: the ``public`` schema is dropped and created at the archive's revision
       by the migrations, the archive's tables and columns are validated against ``information_schema`` (a mismatch
       rolls everything back, so nothing was written), the tables are truncated, foreign keys dropped, every table
       loaded with ``COPY`` (row counts checked against the manifest), foreign keys re-added (re-checking every row),
       and every identity/serial sequence moved past the loaded values; then committed;
    3. with ``upgrade``, the database is migrated to head (under the migration advisory lock).

    Holds the migration advisory lock throughout. The caller makes sure nothing else uses the target (the live
    database: every Sonara process stopped). Returns ``{"alembic_revision", "revision", "tables": {name: rows},
    "sequences", "manifest"}``; raises ``BackupError`` with a safe message."""
    from alembic import command
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from sonara.db.migrations import _MIGRATION_LOCK_KEY, alembic_config
    from sonara.services.vault import paths as vault_paths

    info = inspect(archive_path)
    revision, tables = _check_manifest(info)
    target_url = _target_url(url)
    engine = create_engine(target_url, poolclass=NullPool)
    loaded: dict[str, int] = {}
    try:
        with vault_paths.scratch("restore-db") as work:
            present = set(
                _extract(archive_path, work, lambda name: name.startswith("db/") and name.endswith(".csv"))
            )
            with engine.connect() as conn:
                conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _MIGRATION_LOCK_KEY})
                conn.commit()
                try:
                    log("Dropping the current schema")
                    conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
                    conn.execute(text("CREATE SCHEMA public"))
                    log(f"Creating the schema at revision {revision}")
                    cfg = alembic_config(target_url)
                    cfg.attributes["connection"] = conn
                    command.upgrade(cfg, revision)
                    _validate_schema(conn, tables)
                    log("Loading tables")
                    driver = conn.connection.driver_connection
                    assert isinstance(driver, psycopg.Connection)
                    cursor = driver.cursor()
                    names = [n for n in tables if f"db/{n}.csv" in present]
                    if names:  # rows the migrations seeded
                        cursor.execute(sql.SQL("TRUNCATE {} CASCADE").format(
                            sql.SQL(", ").join(sql.Identifier(n) for n in names)))  # fmt: skip
                    # Some foreign keys form cycles (a track's primary file belongs to the track), so no table order
                    # satisfies them all: drop them, load everything, add them back (which re-checks every row).
                    cursor.execute(
                        "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint "
                        "WHERE contype = 'f' AND connamespace = 'public'::regnamespace"
                    )
                    foreign_keys = cursor.fetchall()
                    for table_name, constraint, _definition in foreign_keys:
                        cursor.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                            sql.SQL(table_name), sql.Identifier(constraint)))  # fmt: skip
                    for name in names:
                        statement = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv)").format(
                            sql.Identifier(name),
                            sql.SQL(", ").join(sql.Identifier(c) for c in tables[name]["columns"]),
                        )
                        with (
                            (work / "db" / f"{name}.csv").open("rb") as source,
                            cursor.copy(statement) as copy,
                        ):
                            while block := source.read(1 << 20):
                                copy.write(block)
                        loaded[name] = cursor.rowcount
                        if loaded[name] != tables[name]["rows"]:
                            raise BackupError(f"the backup's {name!r} table has {loaded[name]} rows where its "
                                              f"manifest says {tables[name]['rows']}; the file is damaged")  # fmt: skip
                    for table_name, constraint, definition in foreign_keys:  # from pg_catalog, not the backup
                        cursor.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(
                            sql.SQL(table_name), sql.Identifier(constraint), sql.SQL(definition)))  # fmt: skip
                    sequences = _reseed_sequences(cursor)
                    conn.commit()
                    log(f"Loaded {sum(loaded.values())} rows into {len(loaded)} tables")
                    current = revision
                    if upgrade:
                        log("Migrating to the current version")
                        cfg = alembic_config(target_url)
                        cfg.attributes["connection"] = conn
                        command.upgrade(cfg, "head")
                        conn.commit()
                        current = str(conn.execute(text("SELECT version_num FROM alembic_version")).scalar())
                        conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
                finally:
                    conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _MIGRATION_LOCK_KEY})
                    conn.commit()
    except BackupError:
        raise
    except psycopg.Error as exc:
        raise BackupError(
            f"the database couldn't be restored: {str(exc).strip().splitlines()[0][:300]}"
        ) from exc
    except Exception as exc:
        original = getattr(exc, "orig", None)
        if isinstance(original, psycopg.Error):
            message = str(original).strip().splitlines()[0][:300]
            raise BackupError(f"the database couldn't be restored: {message}") from exc
        raise
    finally:
        engine.dispose()
    return {"alembic_revision": revision, "revision": current, "tables": loaded, "sequences": sequences,
            "manifest": info.manifest}  # fmt: skip


def restore(path: Path, *, log: Callable[[str], None] = logger.info) -> dict[str, Any]:
    """Replace this installation's database (and artwork and secret key, if included) with a backup.

    Run it with every Sonara process stopped. Everything currently in the database is dropped. The database part is
    :func:`restore_database`; the secret key and artwork are unpacked first (so a damaged archive stops before the
    database is touched) and put back after it.
    """
    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import get_engine
    from sonara.services.vault import paths as vault_paths

    info = inspect(path)
    _check_manifest(info)
    settings = get_settings()
    engine = get_engine()
    with vault_paths.scratch("restore-files") as work:
        _extract(path, work, lambda name: name == f"config/{SECRET_FILE_NAME}" or name.startswith("artwork/"))
        engine.dispose()  # pooled connections would hold locks on the tables being dropped
        restore_database(path, log=log, upgrade=False)
        if (work / "config" / SECRET_FILE_NAME).is_file():
            target = settings.resolved_config_dir / SECRET_FILE_NAME
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                shutil.copy2(target, target.with_name(f"{SECRET_FILE_NAME}.before-restore"))
            shutil.copy2(work / "config" / SECRET_FILE_NAME, target)
            with contextlib.suppress(OSError):
                os.chmod(target, 0o600)
            log("Restored the secret key")
        if (work / "artwork").is_dir():
            artwork = settings.resolved_artwork_dir
            artwork.mkdir(parents=True, exist_ok=True)
            shutil.copytree(work / "artwork", artwork, dirs_exist_ok=True)
            log("Restored artwork")

    # Pooled connections may hold prepared statements for the dropped tables.
    engine.dispose()
    log("Migrating to the current version")
    upgrade_to_head()
    engine.dispose()
    return info.manifest
