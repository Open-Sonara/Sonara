"""Phase 43, migration 0114 on a database in use: what is there isn't summarized, summarized rows live beside the others
under the same key, and undoing it takes only those. Walks the schema, so it has a file of its own."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import text

from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine

pytestmark = pytest.mark.integration
BEFORE = "0111"
DAY = ("INSERT INTO timemachine_days (user_id, day, source_key, first_at, last_at, plays{more}) "
       "VALUES (:user, '2025-03-03', 'native', now(), now(), :plays{values})")  # fmt: skip


@pytest.fixture
def at_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def _plays() -> list[int]:
    with get_engine().connect() as conn:
        return list(conn.execute(text("SELECT plays FROM timemachine_days ORDER BY plays")).scalars())


def test_down_and_up_again(at_head: None) -> None:
    user = uuid.uuid4()
    with get_engine().begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, display_name, password_hash) "
                          "VALUES (:id, 'ana', 'Ana', 'x')"), {"id": user})  # fmt: skip
        conn.execute(text(DAY.format(more="", values="")), {"user": user, "plays": 2})
        conn.execute(text(DAY.format(more=", sealed", values=", true")), {"user": user, "plays": 40})
        conn.execute(
            text("INSERT INTO insights_checks (id, check_key) VALUES (gen_random_uuid(), 'rollups')")
        )
    assert _plays() == [2, 40]
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, BEFORE)
    assert _plays() == [2]
    upgrade_to_head()
    assert _plays() == [2]
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT sealed FROM timemachine_days")).scalars().all() == [False]
