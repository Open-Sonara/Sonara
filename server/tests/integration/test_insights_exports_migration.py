"""Phase 43, migration 0111 on a database in use: files written by modules go when it is undone and playlists that
Insights filled become ordinary ones, the others stay, and going up again works. Walks the schema, so it has a file of its own."""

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
BEFORE = "0107"
ADD = ("INSERT INTO insights_exports (id, user_id, kind, format, status, permissions, params) "
       "VALUES (gen_random_uuid(), :user, 'query', :format, 'ready', '{}', '{}')")  # fmt: skip
PLAYLIST = ("WITH made AS (INSERT INTO playlists (id, owner_id, name, kind, position) "
            "VALUES (gen_random_uuid(), :user, :name, 'smart', 'a') "
            "RETURNING id) INSERT INTO smart_playlists (playlist_id, rules, random_seed, question) "
            "SELECT id, '{}', 1, CAST(:question AS jsonb) FROM made")  # fmt: skip
KINDS = ("SELECT p.name, p.kind, s.playlist_id IS NOT NULL FROM playlists p "
         "LEFT JOIN smart_playlists s ON s.playlist_id = p.id ORDER BY p.name")  # fmt: skip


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
        for name, question in (("Asked", '{"items": {}}'), ("Ruled", None)):
            conn.execute(text(PLAYLIST), {"user": user, "name": name, "question": question})
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, BEFORE)
    assert _formats() == ["csv"]
    with get_engine().connect() as conn:  # without its question it would be filled with every track
        assert conn.execute(text(KINDS)).all() == [("Asked", "custom", False), ("Ruled", "smart", True)]
    with pytest.raises(IntegrityError), get_engine().begin() as conn:
        conn.execute(text(ADD), {"user": user, "format": "module"})
    upgrade_to_head()
    with get_engine().begin() as conn:
        conn.execute(text(ADD), {"user": user, "format": "module"})
        question = "SELECT count(*) FROM information_schema.columns WHERE table_name = 'smart_playlists' AND column_name = 'question'"
        assert conn.execute(text(question)).scalar() == 1
    assert _formats() == ["csv", "module"]
