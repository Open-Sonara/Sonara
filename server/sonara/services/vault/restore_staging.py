"""Staging databases for selective restore (restore builder; decisions §11).

A point's database archive is restored into a temporary database ``sonara_vault_stage_<8 hex>`` on the same server
(``backup.restore_database(url=…)``: the archive's schema, validated, upgraded to this version's head) so entities can
be read from it with the live schema and copied into the live database with ``rowgraph``. One live staging database per
point (``vault_staging_databases``), reused for an hour after its last use and dropped by ``vault.maintenance`` (and
at startup) after that, or right away when it failed. Staging databases are always dropped: never kept beyond their
expiry, and never dropped while a running restore uses them.

Needs a database role that may create databases (``CREATEDB``); without it only configuration groups (from the
point's configuration snapshot) and media can be restored, and the preview says why.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from sqlalchemy import Engine, create_engine, delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.core.config import get_settings
from sonara.core.errors import Conflict
from sonara.core.timeutil import utcnow
from sonara.models import VaultJob, VaultRecoveryPoint, VaultRestore, VaultStagingDatabase
from sonara.services.vault import restore_points

logger = logging.getLogger("sonara.vault.restore")

PREFIX = "sonara_vault_stage_"
KEEP_FOR = timedelta(hours=1)
STUCK_AFTER = timedelta(hours=6)
_NAME = re.compile(r"^sonara_vault_stage_[0-9a-f]{8}$")

__all__ = ["can_create", "drop", "engine_for", "ensure", "sweep", "url_for"]


def _admin() -> Engine:
    return create_engine(
        get_settings().resolved_database_url, poolclass=NullPool, isolation_level="AUTOCOMMIT"
    )


def can_create() -> bool:
    """Whether the database role may create databases (staging needs it)."""
    engine = _admin()
    try:
        with engine.connect() as conn:
            return bool(conn.execute(text(
                "SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")).scalar())  # fmt: skip
    except Exception:
        logger.warning("couldn't check whether staging databases can be created", exc_info=True)
        return False
    finally:
        engine.dispose()


def url_for(name: str) -> str:
    if not _NAME.match(name):
        raise ValueError("not a staging database name")
    base = get_settings().resolved_database_url
    return make_url(base).set(database=name).render_as_string(hide_password=False)


@contextmanager
def engine_for(name: str) -> Iterator[Engine]:
    engine = create_engine(url_for(name), poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()


def _create_database(name: str) -> None:
    engine = _admin()
    try:
        with engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{name}" TEMPLATE template0'))
    finally:
        engine.dispose()


def _drop_database(name: str) -> None:
    if not _NAME.match(name):
        raise ValueError("not a staging database name")
    engine = _admin()
    try:
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        engine.dispose()


def current(db: Session, point_id: uuid.UUID) -> VaultStagingDatabase | None:
    """The point's live staging database (creating or ready)."""
    return db.scalar(select(VaultStagingDatabase).where(VaultStagingDatabase.point_id == point_id,
                                                         VaultStagingDatabase.state.in_(("creating", "ready"))))  # fmt: skip


def touch(db: Session, stage: VaultStagingDatabase) -> None:
    now = utcnow()
    stage.last_used_at, stage.expires_at = now, now + KEEP_FOR
    db.flush()


def ensure(
    db: Session, point: VaultRecoveryPoint, *, folder: Path, job: VaultJob | None = None
) -> VaultStagingDatabase:
    """The point's ready staging database, restoring the point's database into a new one when there is none (workers
    only: downloads, decrypts and loads the archive; commits). Raises ``Conflict`` when staging isn't possible."""
    stage = current(db, point.id)
    if stage is not None and stage.state == "ready":
        touch(db, stage)
        db.commit()
        return stage
    if stage is not None and stage.state == "creating":
        if stage.job_id is not None and job is not None and stage.job_id != job.id:
            other = db.get(VaultJob, stage.job_id)
            if other is not None and other.status in ("queued", "running", "waiting", "paused"):
                raise Conflict(
                    "Another restore is preparing this recovery point.", details={"reason": "staging_busy"}
                )
        _fail(db, stage, "interrupted")  # a creation that died: start over
        db.commit()
    if not can_create():
        raise Conflict("The database role can't create databases, so only configuration and media can be restored.",
                       details={"reason": "staging_unavailable"})  # fmt: skip
    name = f"{PREFIX}{uuid.uuid4().hex[:8]}"
    stage = VaultStagingDatabase(point_id=point.id, database_name=name, state="creating",
                                 job_id=job.id if job is not None else None, last_used_at=utcnow(),
                                 expires_at=utcnow() + STUCK_AFTER)  # fmt: skip
    db.add(stage)
    db.commit()  # recorded before the database exists, so a crash leaves a row the sweep drops
    try:
        source = restore_points.open_point(db, point)
        archive = restore_points.database_archive(db, source, folder)
        _create_database(name)
        from sonara.services import backup

        result = backup.restore_database(archive, url=url_for(name), log=lambda _m: None, upgrade=True)
        archive.unlink(missing_ok=True)
    except Exception as exc:
        db.rollback()
        stage = db.get(VaultStagingDatabase, stage.id) or stage
        _fail(db, stage, _safe_error(exc))
        db.commit()
        raise
    stage.state, stage.ready_at = "ready", utcnow()
    stage.alembic_revision = str(result.get("revision") or result.get("alembic_revision") or "")[:32] or None
    touch(db, stage)
    db.commit()
    return stage


def _safe_error(exc: Exception) -> str:
    from sonara.core.errors import SonaraError

    if isinstance(exc, SonaraError):
        return exc.message[:500]
    return type(exc).__name__


def _fail(db: Session, stage: VaultStagingDatabase, error: str) -> None:
    try:
        _drop_database(stage.database_name)
        stage.state, stage.dropped_at = "dropped", utcnow()
    except Exception:
        logger.warning("couldn't drop a staging database", exc_info=True)
        stage.state = "failed"
    stage.error = error[:500]
    db.flush()


def _in_use(db: Session, stage: VaultStagingDatabase) -> bool:
    """A running or waiting restore of the point uses it."""
    if stage.point_id is None:
        return False
    return bool(db.scalar(select(VaultRestore.id).join(VaultJob, VaultJob.id == VaultRestore.job_id).where(
        VaultRestore.point_id == stage.point_id, VaultJob.status.in_(("queued", "running", "waiting", "paused")))
        .limit(1)))  # fmt: skip


def drop(db: Session, stage: VaultStagingDatabase) -> bool:
    """Drop one staging database now (unless a restore is using it). Returns whether it was dropped."""
    if stage.state in ("creating", "ready") and _in_use(db, stage):
        return False
    _drop_database(stage.database_name)
    stage.state, stage.dropped_at = "dropped", utcnow()
    db.flush()
    return True


def sweep(db: Session) -> dict[str, int]:
    """Drop expired and failed staging databases. Runs in ``vault.maintenance`` and at startup. Databases are only
    ever dropped by their row (recorded before the database is created), never by name alone: another installation
    may share the database server."""
    now = utcnow()
    dropped = kept = 0
    rows = db.scalars(select(VaultStagingDatabase).where(
        VaultStagingDatabase.state.in_(("creating", "ready", "failed")))).all()  # fmt: skip
    for stage in rows:
        expired = stage.expires_at is None or stage.expires_at <= now
        if stage.state == "failed" or expired:
            try:
                if drop(db, stage):
                    dropped += 1
                else:
                    kept += 1
            except Exception:
                logger.warning("couldn't drop a staging database", exc_info=True)
                stage.state = "failed"
    db.execute(delete(VaultStagingDatabase).where(VaultStagingDatabase.state == "dropped",
                                                  VaultStagingDatabase.dropped_at < now - timedelta(days=30)))  # fmt: skip
    return {"dropped": dropped, "in_use": kept}


def _register() -> None:
    from sonara.services.vault import bootstrap, maintenance

    maintenance.register("restore.staging_cleanup", sweep, order=870)
    bootstrap.register("restore.staging_sweep", sweep, order=870)


_register()
