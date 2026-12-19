"""Phase 43, migration 0107 on a database in use: undone, Time Machine's mixes with the new strategies go and the others stay,
and going up again works. Walks the schema, so it has a file of its own."""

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
MIX = ("INSERT INTO timemachine_mixes (id, user_id, name, strategy, config, seed) "
       "VALUES (gen_random_uuid(), :user, :strategy, :strategy, '{}', 1)")  # fmt: skip
OFFER = ("INSERT INTO recommendation_offers (user_id, month, surface, algorithm, recording_key) "
         "VALUES (:user, '2026-03-01', 'mix', 'daily_mix', 't:1')")  # fmt: skip
TABLES = ("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' "
          "AND table_name IN ('recommendation_offers', 'recommendation_offer_days')")  # fmt: skip


@pytest.fixture
def at_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def _strategies() -> list[str]:
    with get_engine().connect() as conn:
        return list(
            conn.execute(text("SELECT strategy FROM timemachine_mixes ORDER BY strategy COLLATE \"C\"")).scalars()
        )  # fmt: skip


def test_down_and_up_again(at_head: None) -> None:
    user = uuid.uuid4()
    with get_engine().begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, display_name, password_hash) "
                          "VALUES (:id, 'ana', 'Ana', 'x')"), {"id": user})  # fmt: skip
        for strategy in ("most_played", "past_genres", "top_artists"):
            conn.execute(text(MIX), {"user": user, "strategy": strategy})
        conn.execute(text(OFFER), {"user": user})
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, BEFORE)
    assert _strategies() == ["most_played"]
    with get_engine().connect() as conn:
        assert conn.execute(text(TABLES)).scalar() == 0
    with pytest.raises(IntegrityError), get_engine().begin() as conn:
        conn.execute(text(MIX), {"user": user, "strategy": "top_artists"})
    upgrade_to_head()
    with get_engine().begin() as conn:
        assert conn.execute(text(TABLES)).scalar() == 2
        conn.execute(text(MIX), {"user": user, "strategy": "top_artists"})
        conn.execute(text(OFFER), {"user": user})
    assert _strategies() == ["most_played", "top_artists"]
