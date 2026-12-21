"""Sonara Vault's database engine: consistent logical dumps of the database and restores of them.

**The archive** (``sonara-backup``, a ``.tar.gz``). Format 2 (Phase 40), written by :func:`dump_database`:

* ``manifest.json`` — the **first** member (so nothing has to read the archive to its end to learn what it holds):
  format version, Sonara version, the database's migration revision, the **boundary** of the snapshot (WAL position,
  ``pg_current_snapshot()``, the server's clock, version, encoding and extensions), and every table with its columns,
  row count, size and SHA-256; the tables left out on purpose (:data:`TRANSIENT_TABLES`) and the columns written
  empty because they point at those;
* ``db/<table>.csv`` — every table the **database** has (read from ``information_schema``, not from this version's
  models, so a newer Sonara backs up an older schema before upgrading it), copied with ``COPY`` inside one
  ``REPEATABLE READ READ ONLY`` transaction: consistent while Sonara keeps running, without blocking anyone and
  without ``pg_dump``;
* ``config/secret.key`` and ``artwork/`` only in archives :func:`create` writes for the command line's plain archive
  file (Sonara Vault stores the secret key and artwork as objects of their own).

Format 1 (1.11 and earlier: ``manifest.json`` last, no checksums, tables from the models) is still restored.

**Inside the same snapshot** :func:`dump_database` runs the *snapshot readers* the caller passes (Sonara Vault's media
listing, catalog index and configuration snapshot), each in a savepoint with an ORM session on the dump's
connection, so a recovery point's database, media list, catalog and configuration describe one instant. Spool files
go to the Vault work folder (``<SONARA_BACKUP_DIR>/vault/work``), never the system temp directory.

**Restore** (:func:`restore_database`): any database URL (this installation's, a temporary test database, a staging
database), built beside the current schema (``sonara_restoring``) and swapped in at the end in one short
transaction, with the schema created at the archive's revision by the migrations and validated against
``information_schema``, members checked against their SHA-256, foreign keys re-added, every identity and
serial sequence moved past the loaded values, the rows of jobs that were still running when the backup was made
marked failed (:data:`JOB_TABLES`), then migrated to head. Restoring this installation's own database ("live") needs
the caller's confirmation that the api, worker and scheduler are stopped, and refuses when Sonara processes are
still connected or another process holds the migration lock.

Legacy backups (``backup_records``, 1.11 and earlier) stay readable: :func:`file_for`, :func:`fetch_remote`,
:func:`open_remote` and :func:`remove` serve ``/admin/backups`` and Sonara Vault's ``legacy`` recovery points.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import logging
import os
import re
import shutil
import tarfile
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.config import get_settings
from sonara.core.crypto import SECRET_FILE_NAME
from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.models import BackupRecord, StorageLocation, User

if TYPE_CHECKING:
    from sqlalchemy import Connection

__all__ = [
    "FORMAT",
    "FORMAT_VERSION",
    "JOB_TABLES",
    "TRANSIENT_TABLES",
    "BackupError",
    "BackupRecord",
    "DumpResult",
    "JobTable",
    "Options",
    "create",
    "dump_database",
    "inspect",
    "restore",
    "restore_database",
    "running_processes",
]

logger = logging.getLogger(__name__)

FORMAT = "sonara-backup"
FORMAT_VERSION = 2
READABLE_VERSIONS = (1, 2)
_NAME = re.compile(r"^sonara-backup-\d{8}-\d{6}(?:-[a-z0-9]{6})?\.tar\.gz$")
_SKIP_TABLES = frozenset({"alembic_version"})
_CHUNK = 1 << 20

# Tables a backup never captures (decisions §6). Restoring them would bring back state that must not come back, or
# that is rebuilt anyway. A restored database has them empty. Columns of captured tables that point at them are
# written empty (their foreign keys are ``SET NULL``); a table that can't do without one is left out as well.
TRANSIENT_TABLES: dict[str, str] = {
    "sessions": "Sign-in sessions: restoring them would make old tokens valid again; everyone signs in again.",
    "cache_entries": "The storage cache's index: the cached files aren't backed up and are fetched again.",
    "flow_events": "Sonara Flow's queue of events waiting for workflows: restoring it would fire old events again.",
    "webhook_deliveries": "Outbound webhook deliveries: restoring them would send old notifications again.",
    "storage_health_records": "Storage health probe history: measured again.",
    "module_health_records": "Module health probe history: measured again.",
    "storage_gateway_callbacks": "Short-lived storage gateway callbacks.",
    "transfer_allowance_counters": "Live transfer counters: counted again from the restore on.",
    "vault_jobs": "Sonara Vault's own job queue: restoring it would run old backups and restores again.",
    "vault_staging_databases": "Temporary databases of selective restores on the server that made the backup: "
    "their rows would name databases a restored server doesn't have.",
    "timemachine_jobs": "Time Machine's own job queue: restoring it would run old analyses again (the hourly tick "
    "queues what the restored history needs).",
    "blend_jobs": "Sonara Blend's own job queue: restoring it would run old generations again (the tick queues what the "
    "restored Blends need).",
    "blend_taste_profiles": "People's taste profiles for Blends: worked out again from their listening, under what they "
    "agree to now.",
    "scrobble_queue": "Plays waiting for ListenBrainz and Last.fm, and the list of those sent: what was waiting when the "
    "backup was made has been sent since, and would be sent twice.",
    "insights_jobs": "Sonara Insights' own job queue: restoring it would run old reports and exports again.",
    "insights_exports": "Files made from Insights: the files themselves aren't backed up, and are made again when asked.",
    "insights_extension_results": "What modules last answered for Insights: they are asked again.",
    "insights_checks": "What the checks of the listening data last found: they run again.",
}

# Rows whose state was only true on the server that made the backup, set right after they are loaded (on every way to
# restore). A scrobbling account's sign-in is checked again before anything is sent, and plays from before the restore
# are never sent: a report of one can still come in, and the first server sent it already. What people showed others of their
# statistics is closed, as somebody may have taken it back since: links without an account, shares with people here, public pages (also
# the thirty days and the played songs at a handle), and the runs of reports that others read (a report's list may be shorter by now).
# Lights stay off until an administrator turns them on: a copy of the server on another network must not switch somebody's lamps.
AFTER_RESTORE: dict[str, dict[str, str]] = {
    "scrobble_accounts": {"checked_at": "NULL", "plays_from": "now()", "retry_at": "NULL", "failures": "0"},
    "insights_links": {"revoked_at": "coalesce(revoked_at, now())", "snapshot": "NULL"},
    "insights_shares": {"revoked_at": "coalesce(revoked_at, now())", "data": "'{}'::jsonb"},
    "insights_profiles": {"visibility": "'private'"},
    "timemachine_shares": {"revoked_at": "coalesce(revoked_at, now())", "snapshot": "'{}'::jsonb"},
    "insights_report_runs": {"data": "data - 'others'"},
    "visualizer_lights": {
        "checked_at": "NULL",
        "enabled": "false",
        "status": "'unchecked'",
        "failures": "0",
        "snapshot": "NULL",
        "snapshot_at": "NULL",
    },
    "public_profiles": {"statistics": "false", "history": "false"},
}


@dataclass(frozen=True)
class JobTable:
    """A table of background jobs: captured, but rows whose ``column`` is still ``active`` when the backup was made
    are set to ``failed`` (with ``message_column`` saying why) when it is restored; their worker is gone."""

    column: str
    active: tuple[str, ...]
    failed: str = "failed"
    message_column: str | None = "error"
    finished_column: str | None = "finished_at"


INTERRUPTED = "Interrupted: the database was restored from a backup made while this was running."

JOB_TABLES: dict[str, JobTable] = {
    "backup_records": JobTable("status", ("queued", "running")),
    "library_scans": JobTable("state", ("queued", "running"), message_column="message"),
    "inbox_runs": JobTable("status", ("queued", "running")),
    "source_sync_runs": JobTable("state", ("queued", "running")),
    "import_batches": JobTable("state", ("queued", "matching")),
    "compilation_imports": JobTable("status", ("processing",)),
    "download_jobs": JobTable("state", ("queued", "resolving", "downloading", "verifying", "importing"),
                              message_column="message"),
    "collection_jobs": JobTable("state", ("queued", "running")),
    "quality_jobs": JobTable("state", ("queued", "running", "pausing", "waiting")),
    "migration_jobs": JobTable("state", ("queued", "running", "pausing", "waiting", "cancelling", "rolling_back")),
    "migration_job_stages": JobTable("state", ("running",)),
    "migration_exports": JobTable("state", ("queued", "running")),
    "storage_migration_jobs": JobTable("state", ("estimating", "scheduled", "running", "pausing", "rolling_back")),
    "storage_replication_jobs": JobTable("state", ("estimating", "scheduled", "running", "pausing")),
    "storage_job_items": JobTable("state", ("copying", "verifying", "switching")),
    "flow_executions": JobTable("state", ("pending", "running", "waiting", "awaiting_approval"), message_column=None),
    "flow_steps": JobTable("state", ("pending", "running", "waiting"), message_column=None),  # error is JSON
    "flow_approvals": JobTable("state", ("pending",), failed="cancelled", message_column=None,
                               finished_column=None),
    "vault_restores": JobTable("state", ("running",), message_column=None),
    "vault_restore_tests": JobTable("status", ("queued", "running"), message_column=None),
    "vault_verifications": JobTable("status", ("running",), failed="error", message_column=None),
    "vault_operations": JobTable("status", ("protecting", "running")),
    "insights_report_runs": JobTable("status", ("queued", "running"), message_column=None),
}  # fmt: skip


class BackupError(Exception):
    pass


def backup_dir() -> Path:
    path = get_settings().resolved_backup_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass(frozen=True, slots=True)
class Options:
    """For :func:`create` (the command line's plain archive): also put the secret key and the artwork folder in."""

    include_secret_key: bool = True
    include_artwork: bool = True


# --- dumping ------------------------------------------------------------------------------------------------------

SnapshotReader = Callable[[Session, Path], Any]


@dataclass
class DumpResult:
    """What :func:`dump_database` wrote. ``path``/``sha256``/``size``: the archive (None when ``tables`` was off).
    ``manifest``: the archive's ``manifest.json`` (per-table rows, sizes and SHA-256). ``boundary``: the snapshot's
    recovery boundary. ``extras``: what each snapshot reader returned (or ``{"error": …}`` when it failed);
    ``reader_errors`` names the ones that failed."""

    path: Path | None
    sha256: bytes | None
    size: int
    manifest: dict[str, Any]
    boundary: dict[str, Any]
    extras: dict[str, Any] = field(default_factory=dict)
    reader_errors: dict[str, str] = field(default_factory=dict)

    @property
    def rows(self) -> int:
        return sum(int(t.get("rows") or 0) for t in (self.manifest.get("tables") or {}).values())

    def members(self) -> dict[str, dict[str, Any]]:
        """``{member name: {sha256, size, rows}}`` for a recovery point's manifest (no column lists)."""
        out = {f"db/{name}.csv": {"sha256": spec["sha256"], "size": spec["size"], "rows": spec["rows"]}
               for name, spec in (self.manifest.get("tables") or {}).items()}  # fmt: skip
        out.update(self.manifest.get("members") or {})
        return out


class _HashingWriter:
    """Counts and hashes raw bytes while writing them gzip-compressed (level 1) to a spool file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.digest = hashlib.sha256()
        self.size = 0
        self._raw = open(path, "wb")  # noqa: SIM115 - closed in close()
        self._gz = gzip.GzipFile(fileobj=self._raw, mode="wb", compresslevel=1, mtime=0)

    def write(self, data: bytes) -> None:
        self.digest.update(data)
        self.size += len(data)
        self._gz.write(data)

    def close(self) -> None:
        self._gz.close()
        self._raw.close()


def _boundary(conn: Connection) -> dict[str, Any]:
    """The snapshot's recovery boundary. The first statement of the transaction (it takes the snapshot)."""
    row = conn.execute(text(
        "SELECT pg_current_snapshot()::text, "
        "CASE WHEN pg_is_in_recovery() THEN pg_last_wal_replay_lsn()::text ELSE pg_current_wal_lsn()::text END, "
        "now(), current_setting('server_version'), current_setting('server_version_num')::int, "
        "pg_encoding_to_char(d.encoding), d.datcollate "
        "FROM pg_database d WHERE d.datname = current_database()"
    )).one()  # fmt: skip
    extensions = [{"name": name, "version": version} for name, version in conn.execute(
        text("SELECT extname, extversion FROM pg_extension ORDER BY extname"))]  # fmt: skip
    revisions = [r[0] for r in conn.execute(text("SELECT version_num FROM alembic_version"))]
    if len(revisions) != 1:
        raise BackupError("the database has no single migration revision; is it set up?")
    return {"snapshot_at": row[2].isoformat(), "txid_snapshot": row[0], "lsn": row[1], "server_version": row[3],
            "server_version_num": row[4], "encoding": row[5], "collation": row[6], "extensions": extensions,
            "alembic_revision": revisions[0], "sonara_version": __version__}  # fmt: skip


@dataclass
class _Plan:
    tables: dict[str, list[tuple[str, str | None]]]  # table -> [(column, NULL cast type or None)]
    excluded: dict[str, str]
    nulled: dict[str, list[str]]


def _plan(conn: Connection) -> _Plan:
    """Every base table of the ``public`` schema with its non-generated columns, minus the transient tables and
    the tables that can't do without one; columns pointing at a left-out table are written empty."""
    columns: dict[str, list[tuple[str, str, bool]]] = {}
    for table, column, generated, nullable, data_type in conn.execute(text(
        "SELECT c.table_name, c.column_name, c.is_generated, c.is_nullable, "
        "format_type(a.atttypid, a.atttypmod) FROM information_schema.columns c "
        "JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
        "JOIN pg_attribute a ON a.attrelid = format('%I.%I', c.table_schema, c.table_name)::regclass "
        "AND a.attname = c.column_name "
        "WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE' ORDER BY c.table_name, c.ordinal_position"
    )):  # fmt: skip
        if generated == "ALWAYS":
            continue  # generated columns are computed again
        columns.setdefault(table, []).append((column, data_type, nullable == "YES"))
    excluded = {name: reason for name, reason in TRANSIENT_TABLES.items() if name in columns}
    references = conn.execute(text(
        "SELECT src.relname, a.attname, dst.relname FROM pg_constraint k "
        "JOIN pg_class src ON src.oid = k.conrelid JOIN pg_class dst ON dst.oid = k.confrelid "
        "JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY(k.conkey) "
        "WHERE k.contype = 'f' AND k.connamespace = 'public'::regnamespace"
    )).all()  # fmt: skip
    nulled: dict[str, set[str]] = {}
    changed = True
    while changed:  # a table that can't do without a left-out one is left out too
        changed = False
        nulled = {}
        for table, column, target in references:
            if target not in excluded or table in excluded or table in _SKIP_TABLES or table not in columns:
                continue
            spec = next((c for c in columns[table] if c[0] == column), None)
            if spec is None:
                continue
            if spec[2]:
                nulled.setdefault(table, set()).add(column)
            else:
                excluded[table] = f"Needs {target}, which isn't backed up."
                changed = True
    tables = {
        name: [(c, data_type if c in nulled.get(name, ()) else None) for c, data_type, _ in cols]
        for name, cols in sorted(columns.items())
        if name not in excluded and name not in _SKIP_TABLES
    }
    return _Plan(tables, excluded, {k: sorted(v) for k, v in nulled.items()})


def _copy_table(cursor: Any, name: str, columns: list[tuple[str, str | None]], spool: Path) -> dict[str, Any]:
    selected = sql.SQL(", ").join(
        sql.SQL("NULL::{} AS {}").format(sql.SQL(cast), sql.Identifier(c)) if cast else sql.Identifier(c)
        for c, cast in columns
    )
    if any(cast for _, cast in columns):
        statement = sql.SQL("COPY (SELECT {} FROM {}) TO STDOUT WITH (FORMAT csv)").format(
            selected, sql.Identifier(name)
        )
    else:
        statement = sql.SQL("COPY {} ({}) TO STDOUT WITH (FORMAT csv)").format(sql.Identifier(name), selected)
    writer = _HashingWriter(spool)
    try:
        with cursor.copy(statement) as copy:
            for chunk in copy:
                writer.write(bytes(chunk))
        rows = cursor.rowcount
    finally:
        writer.close()
    if rows is None or rows < 0:
        cursor.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(name)))
        found = cursor.fetchone()
        rows = int(found[0]) if found else 0
    return {"columns": [c for c, _ in columns], "rows": int(rows), "size": writer.size,
            "sha256": writer.digest.hexdigest()}  # fmt: skip


def _tar_add_spool(archive: tarfile.TarFile, name: str, spool: Path, size: int) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = size, int(utcnow().timestamp()), 0o600
    with gzip.open(spool, "rb") as source:
        archive.addfile(info, source)


def _tar_add_bytes(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime, info.mode = len(data), int(utcnow().timestamp()), 0o600
    archive.addfile(info, io.BytesIO(data))


def _file_sha(path: Path) -> tuple[bytes, int]:
    digest, size = hashlib.sha256(), 0
    with open(path, "rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return digest.digest(), size


def dump_database(
    *,
    out_path: Path,
    include_media_listing: bool = False,
    media: Any = None,
    readers: dict[str, SnapshotReader] | None = None,
    tables: bool = True,
    url: str | None = None,
    work_dir: Path | None = None,
    secret_key: bool = False,
    artwork: bool = False,
    compresslevel: int = 6,
) -> DumpResult:
    """Write a format-2 archive of the database at ``url`` (default: this installation's) to ``out_path`` (through
    ``<out_path>.partial``) inside one ``REPEATABLE READ READ ONLY`` transaction, and run the snapshot ``readers``
    in that same transaction (``reader(session, work_dir)``; a failing reader is rolled back to its savepoint and
    reported in ``reader_errors``, the dump goes on). ``include_media_listing`` adds Sonara Vault's media listing
    (``vault.engine_media.listing_reader(media)``) as ``extras["media_listing"]``. ``tables=False`` writes no
    archive (a configuration-only or media-only recovery point still reads one consistent snapshot). ``secret_key``
    and ``artwork`` add those members (:func:`create`). Spools live in ``work_dir`` (default: a scratch folder in
    the Vault work area). ``compresslevel`` is the archive's gzip level (0: stored, nothing compressed; a Vault policy
    with compression ``none``). Never blocks writers."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from sonara.services.vault import paths as vault_paths

    all_readers: dict[str, SnapshotReader] = dict(readers or {})
    if include_media_listing:
        from sonara.services.vault import engine_media

        all_readers = {"media_listing": engine_media.listing_reader(media), **all_readers}
    engine = create_engine(url or get_settings().resolved_database_url, poolclass=NullPool,
                           connect_args={"application_name": "sonara-backup"})  # fmt: skip
    partial = out_path.with_name(out_path.name + ".partial")
    result: DumpResult
    try:
        with contextlib.ExitStack() as stack:
            spools = work_dir if work_dir is not None else stack.enter_context(vault_paths.scratch("dump"))
            spool_dir = spools / f"tables-{uuid.uuid4().hex[:8]}"
            spool_dir.mkdir(parents=True, exist_ok=True)
            stack.callback(shutil.rmtree, spool_dir, True)
            with engine.connect() as raw_conn:
                conn = raw_conn.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
                with conn.begin():
                    boundary = _boundary(conn)  # takes the snapshot
                    manifest: dict[str, Any] = {
                        "format": FORMAT, "format_version": FORMAT_VERSION, "sonara_version": __version__,
                        "created_at": boundary["snapshot_at"], "alembic_revision": boundary["alembic_revision"],
                        "boundary": boundary, "tables": {}, "excluded": {}, "nulled": {}, "includes": [],
                        "members": {},
                    }  # fmt: skip
                    if tables:
                        plan = _plan(conn)
                        manifest["excluded"], manifest["nulled"] = plan.excluded, plan.nulled
                        driver = conn.connection.driver_connection
                        assert isinstance(driver, psycopg.Connection)
                        cursor = driver.cursor()
                        for name, columns in plan.tables.items():
                            manifest["tables"][name] = _copy_table(
                                cursor, name, columns, spool_dir / f"{name}.gz"
                            )
                    extras: dict[str, Any] = {}
                    errors: dict[str, str] = {}
                    for reader_name, reader in all_readers.items():
                        session = Session(
                            bind=conn, join_transaction_mode="create_savepoint", autoflush=False
                        )
                        try:
                            extras[reader_name] = reader(session, spools)
                        except Exception as exc:  # one reader failing never spoils the dump
                            logger.warning("backup snapshot reader %s failed", reader_name, exc_info=True)
                            session.rollback()
                            errors[reader_name] = f"{type(exc).__name__}: {str(exc)[:300]}"
                            extras[reader_name] = None
                        finally:
                            session.close()
            if not tables:
                return DumpResult(None, None, 0, manifest, boundary, extras, errors)
            settings = get_settings()
            members: list[tuple[str, Path]] = []
            if secret_key:
                key_file = settings.resolved_config_dir / SECRET_FILE_NAME
                if key_file.is_file():
                    members.append((f"config/{SECRET_FILE_NAME}", key_file))
                    manifest["includes"].append("secret_key")
                elif settings.secret_key is not None:
                    manifest["includes"].append("secret_key_from_environment")
            artwork_dir = settings.resolved_artwork_dir if artwork else None
            for name, path in members:
                digest, size = _file_sha(path)
                manifest["members"][name] = {"sha256": digest.hex(), "size": size}
            if artwork_dir is not None and artwork_dir.is_dir():
                manifest["includes"].append("artwork")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with (
                gzip.open(partial, "wb", compresslevel=max(0, min(9, compresslevel))) as gz,
                tarfile.open(fileobj=gz, mode="w") as archive,
            ):
                _tar_add_bytes(archive, "manifest.json", json.dumps(manifest, indent=1).encode("utf-8"))
                for name, spec in manifest["tables"].items():
                    _tar_add_spool(archive, f"db/{name}.csv", spool_dir / f"{name}.gz", spec["size"])
                    (spool_dir / f"{name}.gz").unlink(missing_ok=True)
                for name, path in members:
                    archive.add(path, arcname=name)
                if artwork_dir is not None and artwork_dir.is_dir():
                    archive.add(artwork_dir, arcname="artwork", recursive=True)
            os.replace(partial, out_path)
            with contextlib.suppress(OSError):
                os.chmod(out_path, 0o600)
            digest, size = _file_sha(out_path)
            result = DumpResult(out_path, digest, size, manifest, boundary, extras, errors)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
    finally:
        engine.dispose()
    return result


def create(options: Options, *, path: Path | None = None) -> tuple[Path, dict[str, Any]]:
    """A plain format-2 archive file (the database, and the secret key and artwork when ``options`` say so) at
    ``path`` (default: a new file in the backup folder). Returns its path and manifest. Sonara Vault's recovery points
    use :func:`dump_database` and store the key and artwork as objects of their own."""
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    target = path or backup_dir() / f"sonara-backup-{stamp}-{uuid.uuid4().hex[:6]}.tar.gz"
    result = dump_database(out_path=target, secret_key=options.include_secret_key,
                           artwork=options.include_artwork)  # fmt: skip
    return target, result.manifest


def running_processes(url: str | None = None) -> list[str]:
    """Sonara processes still using the database at ``url`` (default: this installation's): workers and the
    scheduler by their heartbeats, and every other connection Sonara opened (``application_name`` ``sonara``).
    Empty when nothing else runs. Used before a live restore."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    found: list[str] = []
    try:
        from sonara.core.redis import get_redis
        from sonara.services.health import SCHEDULER_HEARTBEAT_KEY, WORKER_HEARTBEAT_PREFIX

        client = get_redis()
        workers = list(client.scan_iter(match=WORKER_HEARTBEAT_PREFIX + "*", count=100))
        if workers:
            found.append(f"{len(workers)} worker(s)")
        if client.exists(SCHEDULER_HEARTBEAT_KEY):
            found.append("the scheduler")
    except Exception:  # Redis may be down during a restore: the database check below still runs
        logger.debug("heartbeat check skipped", exc_info=True)
    engine = create_engine(url or get_settings().resolved_database_url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            count = conn.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND application_name = 'sonara'"
            )).scalar()  # fmt: skip
        if count:
            found.append(f"{count} database connection(s) of Sonara processes")
    finally:
        engine.dispose()
    return found


# --- legacy backup records (1.11 and earlier; Sonara Vault lists them as ``legacy`` recovery points) ---------------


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
    """Delete a legacy backup's file (and its object on a storage location, audited) and its record."""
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
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError("not a Sonara backup")
    if int(manifest.get("format_version", 0)) > FORMAT_VERSION:
        raise BackupError("this backup was made by a newer Sonara; upgrade Sonara before restoring it")
    return Inspection(manifest, members)


# Archive limits for restores (the migration reader's checks, sized for backups: a database dump compresses well and
# artwork may hold many files). gzip can't exceed about 1,032:1, so a higher ratio is a damaged or hostile file.
_GB = 1024**3
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _restore_limits() -> Any:
    from sonara.services.migrate.archives import Limits

    gb = _GB
    return Limits(max_members=1_000_000, max_member_bytes=256 * gb, max_total_bytes=4096 * gb, max_ratio=1100)


def _check_manifest(info: Inspection) -> tuple[str, dict[str, dict[str, Any]]]:
    """The archive's revision and tables, checked before anything is touched: a revision this Sonara knows, table
    and column names that are plain identifiers, checksums that look like checksums, and no files a backup doesn't
    have."""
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
        sha = spec.get("sha256")
        if sha is not None and not (isinstance(sha, str) and _HEX64.match(sha)):
            raise BackupError(f"the backup's checksum of {name!r} is invalid")
        tables[name] = {"columns": list(columns), "rows": int(spec.get("rows") or 0), "sha256": sha}
    allowed_db = {f"db/{name}.csv" for name in tables}
    for member in info.members:
        if not (member in ("manifest.json", "config", "db", f"config/{SECRET_FILE_NAME}") or member in allowed_db
                or member == "artwork" or member.startswith("artwork/")):  # fmt: skip
            raise BackupError(f"unexpected file in backup: {member!r}")
    return revision, tables


def _extract(
    path: Path, target: Path, wanted: Callable[[str], bool], *, expected: dict[str, str] | None = None
) -> list[str]:
    """Extract the members ``wanted`` accepts into ``target`` under the archive limits (no links or special files,
    member and total sizes, compression ratio) after checking there is room for them; members named in ``expected``
    must have that SHA-256 (format 2). Returns their names."""
    from sonara.core.paths import safe_join
    from sonara.services.migrate.archives import open_archive
    from sonara.services.migrate.base import UnreadableFile

    expected = expected or {}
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
                digest = hashlib.sha256()
                with archive.open(member) as source, destination.open("wb") as out:
                    while block := source.read(_CHUNK):
                        digest.update(block)
                        out.write(block)
                want = expected.get(member.name)
                if want is not None and digest.hexdigest() != want:
                    raise BackupError(
                        f"the backup's {member.name!r} doesn't match its checksum; the file is damaged"
                    )
            return [m.name for m in members]
    except UnreadableFile as exc:
        raise BackupError(exc.message) from exc


def _target_url(url: str | None) -> str:
    return url or get_settings().resolved_database_url


def _is_live(url: str | None) -> bool:
    """Whether ``url`` names this installation's own database."""
    if url is None:
        return True
    from sqlalchemy.engine import make_url

    mine, other = make_url(get_settings().resolved_database_url), make_url(url)
    return (mine.host, mine.port or 5432, mine.database) == (other.host, other.port or 5432, other.database)


_RESTORING = "sonara_restoring"  # the schema a restore builds; renamed to public once it's complete
_REPLACED = "sonara_replaced"  # the schema a restore replaced; dropped once the restored one is in place
_PER_TRANSACTION = 40  # tables dropped, or foreign keys dropped or added, in one transaction


def _parts(items: list[Any]) -> Iterator[list[Any]]:
    for start in range(0, len(items), _PER_TRANSACTION):
        yield items[start : start + _PER_TRANSACTION]


def _drop_schema(conn: Any, schema: str) -> None:
    """Drop a schema and everything in it, a few tables per transaction. One ``DROP SCHEMA … CASCADE`` locks every
    table, index, constraint and trigger at once: for Sonara's schema that's more locks than PostgreSQL's lock table
    holds with its default settings ("out of shared memory")."""
    while names := conn.execute(text(
        "SELECT quote_ident(schemaname) || '.' || quote_ident(tablename) FROM pg_tables WHERE schemaname = :s "
        "ORDER BY tablename LIMIT :n"
    ), {"s": schema, "n": _PER_TRANSACTION}).scalars().all():  # fmt: skip
        conn.execute(text(f"DROP TABLE IF EXISTS {', '.join(names)} CASCADE"))
        conn.commit()
    conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    conn.commit()


def _validate_schema(conn: Any, tables: dict[str, dict[str, Any]], schema: str) -> None:
    """The backup's tables and columns against the schema the migrations just created at its revision."""
    rows = conn.execute(text(
        "SELECT table_name, column_name, is_generated FROM information_schema.columns WHERE table_schema = :s"
    ), {"s": schema}).all()  # fmt: skip
    found: dict[str, dict[str, bool]] = {}
    for table_name, column_name, generated in rows:
        found.setdefault(table_name, {})[column_name] = generated == "ALWAYS"
    for name, spec in tables.items():
        columns = found.get(name)
        if columns is None:
            raise BackupError(f"the backup has an unknown table {name!r}")
        if not all(c in columns and not columns[c] for c in spec["columns"]):
            raise BackupError(f"the backup has unknown columns in {name!r}")


def _reseed_sequences(cursor: Any, schema: str) -> int:
    """Move every identity and serial sequence past the largest value loaded (``setval``)."""
    cursor.execute(
        "SELECT c.relname, a.attname, pg_get_serial_sequence(format('%%I.%%I', n.nspname, c.relname), a.attname) "
        "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped "
        "AND pg_get_serial_sequence(format('%%I.%%I', n.nspname, c.relname), a.attname) IS NOT NULL",
        (schema,),
    )
    found = cursor.fetchall()
    for table_name, column_name, sequence in found:
        cursor.execute(
            sql.SQL("SELECT setval(%s::regclass, COALESCE(m.v, 1), m.v IS NOT NULL) "
                    "FROM (SELECT max({}) AS v FROM {}) m").format(
                sql.Identifier(column_name), sql.Identifier(schema, table_name)),
            (sequence,),
        )  # fmt: skip
    return len(found)


def _after_restore(cursor: Any, loaded: set[str], schema: str) -> None:
    """Apply :data:`AFTER_RESTORE` (fixed SQL, nothing from the archive). A revision without one of the columns is an error: they were
    created together with their table."""
    for name, columns in AFTER_RESTORE.items():
        if name in loaded:
            cursor.execute(sql.SQL("UPDATE {} SET {}").format(sql.Identifier(schema, name), sql.SQL(", ").join(
                sql.SQL("{} = ").format(sql.Identifier(column)) + sql.SQL(value)
                for column, value in columns.items())))  # fmt: skip


def _fail_active_jobs(cursor: Any, loaded: set[str], schema: str) -> dict[str, int]:
    """Mark the rows of jobs that were running when the backup was made as failed (their workers are gone). Tables or
    columns this schema revision doesn't have are skipped; each table in a savepoint."""
    cursor.execute(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = %s", (schema,)
    )
    columns: dict[str, set[str]] = {}
    for table_name, column_name in cursor.fetchall():
        columns.setdefault(table_name, set()).add(column_name)
    failed: dict[str, int] = {}
    for name, spec in JOB_TABLES.items():
        have = columns.get(name, set())
        if name not in loaded or spec.column not in have:
            continue
        assignments = [sql.SQL("{} = %s").format(sql.Identifier(spec.column))]
        values: list[Any] = [spec.failed]
        if spec.message_column and spec.message_column in have:
            assignments.append(sql.SQL("{} = %s").format(sql.Identifier(spec.message_column)))
            values.append(INTERRUPTED)
        if spec.finished_column and spec.finished_column in have:
            assignments.append(sql.SQL("{} = coalesce({}, now())").format(
                sql.Identifier(spec.finished_column), sql.Identifier(spec.finished_column)))  # fmt: skip
        statement = sql.SQL("UPDATE {} SET {} WHERE {} = ANY(%s)").format(
            sql.Identifier(schema, name), sql.SQL(", ").join(assignments), sql.Identifier(spec.column)
        )
        cursor.execute("SAVEPOINT sonara_job_rows")
        try:
            cursor.execute(statement, [*values, list(spec.active)])
            if cursor.rowcount:
                failed[name] = cursor.rowcount
            cursor.execute("RELEASE SAVEPOINT sonara_job_rows")
        except psycopg.Error:
            cursor.execute("ROLLBACK TO SAVEPOINT sonara_job_rows")
            logger.warning("job rows of %s weren't marked failed after the restore", name)
    return failed


def restore_database(
    archive_path: Path,
    *,
    url: str | None = None,
    log: Callable[[str], None] = print,
    upgrade: bool = True,
    stopped: bool = False,
) -> dict[str, Any]:
    """Replace the database at ``url`` (default: this installation's) with a backup archive's (format 1 or 2), with
    its own engine.

    1. the manifest is checked (known revision, identifier names, expected files) and the ``db/`` tables are
       extracted under the archive limits into ``<SONARA_BACKUP_DIR>/vault/work/`` (format 2: each checked against
       its SHA-256);
    2. **beside** the target's ``public`` schema, under the migration advisory lock, in short transactions: the
       schema ``sonara_restoring`` is created at the archive's revision by the migrations, the archive's tables and
       columns are validated against ``information_schema``, the tables are truncated, foreign keys dropped, every
       table loaded with ``COPY`` (row counts checked against the manifest), foreign keys re-added (re-checking every
       row), the rows of jobs that were running when the backup was made marked failed (:data:`JOB_TABLES`), and
       every identity/serial sequence moved past the loaded values. Transient tables (:data:`TRANSIENT_TABLES`) aren't
       in format-2 archives and stay empty. Anything that fails drops ``sonara_restoring``: ``public`` was never
       touched. One transaction for all of it held a lock on every object of both schemas at once, more than
       PostgreSQL's lock table holds with its default settings ("out of shared memory");
    3. **the swap**, in one transaction: ``public`` becomes ``sonara_replaced``, ``sonara_restoring`` becomes
       ``public``, and the extensions that were in ``public`` (``pg_trgm``) move into it. ``sonara_replaced`` is then
       dropped a few tables at a time (if that fails, the next restore drops it, as it does a ``sonara_restoring``
       left by a restore that was cut off);
    4. with ``upgrade``, the database is migrated to head (under the migration advisory lock).

    **This installation's own database** (``url`` None or naming it): refused unless ``stopped`` (the caller asked the
    person, or knows, that the api, worker and scheduler are stopped), unless no Sonara process is still connected or
    sending heartbeats (:func:`running_processes`), and unless the migration advisory lock is free. Other targets
    (temporary test or staging databases) are the caller's. Returns ``{"alembic_revision", "revision", "format_version",
    "tables": {name: rows}, "sequences", "jobs_failed", "manifest"}``; raises ``BackupError`` with a safe message."""
    from alembic import command
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from sonara.db.migrations import _MIGRATION_LOCK_KEY, alembic_config
    from sonara.services.vault import paths as vault_paths

    info = inspect(archive_path)
    revision, tables = _check_manifest(info)
    target_url = _target_url(url)
    live = _is_live(url)
    if live:
        if not stopped:
            raise BackupError("restoring this installation's database needs the api, worker and scheduler stopped; "
                              "stop them and confirm")  # fmt: skip
        running = running_processes(target_url)
        if running:
            raise BackupError(f"Sonara is still running ({', '.join(running)}); stop the api, worker and scheduler "
                              "first")  # fmt: skip
    expected = {f"db/{name}.csv": spec["sha256"] for name, spec in tables.items() if spec.get("sha256")}
    engine = create_engine(target_url, poolclass=NullPool)
    loaded: dict[str, int] = {}
    jobs_failed: dict[str, int] = {}
    try:
        with vault_paths.scratch("restore-db") as work:
            present = set(
                _extract(
                    archive_path,
                    work,
                    lambda name: name.startswith("db/") and name.endswith(".csv"),
                    expected=expected,
                )
            )
            with engine.connect() as conn:
                driver = conn.connection.driver_connection
                assert isinstance(driver, psycopg.Connection)

                # Commits and rollbacks reach the driver too: what runs on its own cursor (COPY) is outside SQLAlchemy's
                # view of the transaction.
                def commit() -> None:
                    conn.commit()
                    driver.commit()

                def rollback() -> None:
                    conn.rollback()
                    driver.rollback()

                if live:
                    if not conn.execute(
                        text("SELECT pg_try_advisory_lock(:k)"), {"k": _MIGRATION_LOCK_KEY}
                    ).scalar():
                        rollback()
                        raise BackupError("another Sonara process is migrating this database; stop it first")
                else:
                    conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _MIGRATION_LOCK_KEY})
                commit()
                swapped = False
                try:
                    for leftover in (_RESTORING, _REPLACED):  # a restore that was cut off
                        if conn.execute(
                            text("SELECT 1 FROM pg_namespace WHERE nspname = :s"), {"s": leftover}
                        ).first():
                            log(f"Dropping the schema {leftover}, left by an earlier restore")
                            _drop_schema(conn, leftover)
                    log(f"Creating the schema at revision {revision}")
                    # Beside the current schema: unqualified names find the new tables first and the extensions
                    # (pg_trgm) where they are; an empty version table of its own, so the migrations start from nothing.
                    conn.execute(text(f'CREATE SCHEMA "{_RESTORING}"'))
                    conn.execute(text(f'SET search_path TO "{_RESTORING}", public'))
                    conn.execute(text(f'CREATE TABLE "{_RESTORING}".alembic_version (version_num VARCHAR(32) NOT NULL, '
                                      "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"))  # fmt: skip
                    cfg = alembic_config(target_url)
                    cfg.attributes["connection"] = conn
                    command.upgrade(cfg, revision)
                    _validate_schema(conn, tables, _RESTORING)
                    commit()
                    log("Loading tables")
                    cursor = driver.cursor()
                    names = [n for n in tables if f"db/{n}.csv" in present]
                    if names:  # rows the migrations seeded
                        cursor.execute(sql.SQL("TRUNCATE {} CASCADE").format(
                            sql.SQL(", ").join(sql.Identifier(_RESTORING, n) for n in names)))  # fmt: skip
                    # Some foreign keys form cycles (a track's primary file belongs to the track), so no table order
                    # satisfies them all: drop them, load everything, add them back (which re-checks every row).
                    cursor.execute(
                        "SELECT quote_ident(n.nspname) || '.' || quote_ident(c.relname), k.conname, "
                        "pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE k.contype = 'f' AND n.nspname = %s",
                        (_RESTORING,),
                    )
                    foreign_keys = cursor.fetchall()
                    for part in _parts(foreign_keys):
                        for table_name, constraint, _definition in part:
                            cursor.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                                sql.SQL(table_name), sql.Identifier(constraint)))  # fmt: skip
                        commit()
                    for name in names:
                        statement = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv)").format(
                            sql.Identifier(_RESTORING, name),
                            sql.SQL(", ").join(sql.Identifier(c) for c in tables[name]["columns"]),
                        )
                        with (
                            (work / "db" / f"{name}.csv").open("rb") as source,
                            cursor.copy(statement) as copy,
                        ):
                            while block := source.read(_CHUNK):
                                copy.write(block)
                        loaded[name] = cursor.rowcount
                        if loaded[name] != tables[name]["rows"]:
                            raise BackupError(f"the backup's {name!r} table has {loaded[name]} rows where its "
                                              f"manifest says {tables[name]['rows']}; the file is damaged")  # fmt: skip
                    commit()
                    for part in _parts(foreign_keys):  # from pg_catalog, not the backup
                        for table_name, constraint, definition in part:
                            cursor.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(
                                sql.SQL(table_name), sql.Identifier(constraint), sql.SQL(definition)))  # fmt: skip
                        commit()
                    jobs_failed = _fail_active_jobs(cursor, set(loaded), _RESTORING)
                    _after_restore(cursor, set(loaded), _RESTORING)
                    if jobs_failed:
                        log(f"Marked {sum(jobs_failed.values())} interrupted job(s) failed")
                    sequences = _reseed_sequences(cursor, _RESTORING)
                    commit()
                    log(f"Loaded {sum(loaded.values())} rows into {len(loaded)} tables")
                    # The swap, in one short transaction: the schema built becomes public and the extensions that were
                    # in public move into it (the restored indexes use pg_trgm's operators).
                    extensions = conn.execute(text(
                        "SELECT quote_ident(extname) FROM pg_extension WHERE extnamespace = 'public'::regnamespace"
                    )).scalars().all()  # fmt: skip
                    conn.execute(text(f'ALTER SCHEMA public RENAME TO "{_REPLACED}"'))
                    conn.execute(text(f'ALTER SCHEMA "{_RESTORING}" RENAME TO public'))
                    for extension in extensions:
                        conn.execute(text(f"ALTER EXTENSION {extension} SET SCHEMA public"))
                    commit()
                    swapped = True
                    conn.execute(text("RESET search_path"))
                    commit()
                    log("Dropping the replaced schema")
                    try:
                        _drop_schema(conn, _REPLACED)
                    except SQLAlchemyError:
                        rollback()
                        logger.warning("the replaced schema %s wasn't dropped; the next restore drops it", _REPLACED,
                                       exc_info=True)  # fmt: skip
                    current = revision
                    if upgrade:
                        log("Migrating to the current version")
                        cfg = alembic_config(target_url)
                        cfg.attributes["connection"] = conn
                        command.upgrade(cfg, "head")
                        commit()
                        current = str(conn.execute(text("SELECT version_num FROM alembic_version")).scalar())
                        commit()
                except BaseException:
                    rollback()
                    if not swapped:  # the current schema is as it was: take away what the restore built
                        try:
                            conn.execute(text("RESET search_path"))
                            _drop_schema(conn, _RESTORING)
                        except SQLAlchemyError:
                            rollback()
                            logger.warning("the schema %s of a failed restore wasn't dropped", _RESTORING,
                                           exc_info=True)  # fmt: skip
                    raise
                finally:
                    conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _MIGRATION_LOCK_KEY})
                    commit()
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
            "format_version": int(info.manifest.get("format_version") or 1), "jobs_failed": jobs_failed,
            "manifest": info.manifest}  # fmt: skip


def restore(path: Path, *, log: Callable[[str], None] = logger.info) -> dict[str, Any]:
    """Replace this installation's database (and artwork and secret key, if the archive has them) with a backup
    archive (format 1 or 2). The caller has made sure the api, worker and scheduler are stopped (``sonara restore``
    asks); :func:`restore_database` checks again.

    Everything currently in the database is dropped. The database part is :func:`restore_database`; the secret key
    and artwork are unpacked first (so a damaged archive stops before the database is touched) and put back after
    it."""
    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import get_engine
    from sonara.services.vault import paths as vault_paths

    info = inspect(path)
    _check_manifest(info)
    settings = get_settings()
    engine = get_engine()
    members = info.manifest.get("members") or {}
    expected = {name: spec["sha256"] for name, spec in members.items()
                if isinstance(spec, dict) and isinstance(spec.get("sha256"), str)}  # fmt: skip
    with vault_paths.scratch("restore-files") as work:
        _extract(path, work, lambda name: name == f"config/{SECRET_FILE_NAME}" or name.startswith("artwork/"),
                 expected=expected)  # fmt: skip
        engine.dispose()  # pooled connections would hold locks on the tables being dropped
        restore_database(path, log=log, upgrade=False, stopped=True)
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
    _ask_again(log)
    engine.dispose()
    return info.manifest


def _ask_again(log: Callable[[str], None]) -> None:
    """Reports of Insights that go to other people wait for their owner: somebody may have been taken off the list since the
    backup. The database is restored either way."""
    from sonara.db.session import session_scope
    from sonara.services.insights import vault as insights_vault

    try:
        with session_scope() as db:
            paused = insights_vault.after_recovery(db).get("reports_paused", 0)
    except Exception:
        logger.warning("could not pause the reports that go to other people", exc_info=True)
        log("Couldn't pause the reports that go to other people: look at them under Insights, Reports.")
        return
    if paused:
        log(
            f"Paused {paused} {'report that goes' if paused == 1 else 'reports that go'} to other people, until their owners turn them on again"
        )
