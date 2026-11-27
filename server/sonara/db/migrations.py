"""Programmatic Alembic helpers used by the CLI, readiness checks and tests."""

from __future__ import annotations

import logging
import time
from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.db.session import get_engine

logger = logging.getLogger(__name__)

SERVER_DIR = Path(__file__).resolve().parents[2]
_MIGRATION_LOCK_KEY = 0x534F_4E41_4D49_4752  # "SONAMIGR"


def alembic_config(database_url: str | None = None) -> Config:
    cfg = Config(str(SERVER_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVER_DIR / "migrations"))
    cfg.set_main_option(
        "sqlalchemy.url", (database_url or get_settings().resolved_database_url).replace("%", "%%")
    )
    return cfg


@lru_cache
def head_revisions() -> frozenset[str]:
    return frozenset(ScriptDirectory.from_config(alembic_config()).get_heads())


def migrations_current(db: Session) -> bool:
    context = MigrationContext.configure(db.connection())
    return frozenset(context.get_current_heads()) == head_revisions()


def upgrade_to_head() -> None:
    """Apply pending migrations under a PostgreSQL advisory lock (safe with several starting containers)."""
    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _MIGRATION_LOCK_KEY})
        try:
            cfg = alembic_config()
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
            conn.commit()
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _MIGRATION_LOCK_KEY})
            conn.commit()


def wait_for_database(timeout_s: float = 120) -> None:
    deadline = time.monotonic() + timeout_s
    delay = 0.5
    while True:
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            return
        except OperationalError:
            if time.monotonic() > deadline:
                raise
            logger.info("waiting for database", extra={"retry_in_s": delay})
            time.sleep(delay)
            delay = min(delay * 2, 5)


def wait_for_migrations(timeout_s: float = 300) -> None:
    """Block until the schema is at head (used by worker and scheduler, which never migrate)."""
    deadline = time.monotonic() + timeout_s
    while True:
        with get_engine().connect() as conn:
            current = frozenset(MigrationContext.configure(conn).get_current_heads())
        if current == head_revisions():
            return
        if time.monotonic() > deadline:
            raise RuntimeError("database schema is not up to date; is the api container running migrations?")
        logger.info("waiting for migrations", extra={"current": sorted(current)})
        time.sleep(3)
