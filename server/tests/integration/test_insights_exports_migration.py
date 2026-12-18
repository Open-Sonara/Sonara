"""Phase 43, migration 0111 on a database in use: files written by modules go when it is undone, the others and the smart
playlists stay, and going up again works. Walks the schema, so it has a file of its own."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine

pytestmark = pytest.mark.integration
BEFORE = "0106"
ADD = ("INSERT INTO insights_exports (id, user_id, kind, format, status, permissions, params) "
       "VALUES (gen_random_uuid(), :user, 'query', :format, 'ready', '{}', '{}')")  # fmt: skip


@pytest.fixture
def at_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def _formats() -> list[str]:
    with get_engine().connect() as conn:
        return list(conn.execute(text("SELECT format FROM insights_exports ORDER BY format")).scalars())


def test_down_and_up_again(at_head: None) -> None:
    user = uuid.uuid4()
    with get_engine().begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, display_name, password_hash) "
                          "VALUES (:id, 'ana', 'Ana', 'x')"), {"id": user})  # fmt: skip
        for fmt in ("csv", "module"):
            conn.execute(text(ADD), {"user": user, "format": fmt})
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, BEFORE)
    assert _formats() == ["csv"]
    with pytest.raises(IntegrityError), get_engine().begin() as conn:
        conn.execute(text(ADD), {"user": user, "format": "module"})
    upgrade_to_head()
    with get_engine().begin() as conn:
        conn.execute(text(ADD), {"user": user, "format": "module"})
        question = "SELECT count(*) FROM information_schema.columns WHERE table_name = 'smart_playlists' AND column_name = 'question'"
        assert conn.execute(text(question)).scalar() == 1
    assert _formats() == ["csv", "module"]
