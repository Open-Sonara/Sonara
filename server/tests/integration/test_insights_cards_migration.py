"""Phase 43, migration 0112 on a database in use: designs and kept cards go when it is undone, going up again works, and the
database holds what the code counts on. Walks the schema, so it has a file of its own."""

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
BEFORE = "0111"
DESIGN = "INSERT INTO insights_card_designs (id, user_id, name, is_default) VALUES (gen_random_uuid(), :user, 'Mine', :used)"
CARD = ("INSERT INTO insights_cards (id, user_id, kind, title, job_key) "
        "VALUES (gen_random_uuid(), :user, :kind, 'Card', :key)")  # fmt: skip


@pytest.fixture
def at_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def _run(sql: str, **params: object) -> None:
    with get_engine().begin() as conn:
        conn.execute(text(sql), params)


def _count(table: str) -> object:
    with get_engine().connect() as conn:
        return conn.execute(text("SELECT count(*) FROM " + table)).scalar()  # noqa: S608 - fixed names


def test_down_and_up_again(at_head: None) -> None:
    ana, ben = uuid.uuid4(), uuid.uuid4()
    for user, name in ((ana, "ana"), (ben, "ben")):
        _run("INSERT INTO users (id, username, display_name, password_hash) VALUES (:id, :name, :name, 'x')",
             id=user, name=name)  # fmt: skip
        _run(DESIGN, user=user, used=True)  # one each
        _run(DESIGN, user=user, used=False)
        _run(CARD, user=user, kind="top_tracks", key="run-1")  # a key is the person's own
        _run(CARD, user=user, kind="top_tracks", key=None)
        _run(CARD, user=user, kind="top_tracks", key=None)
        _run("INSERT INTO insights_achievement_states (user_id) VALUES (:user)", user=user)
    with pytest.raises(IntegrityError):
        _run(DESIGN, user=ana, used=True)
    with pytest.raises(IntegrityError):
        _run(CARD, user=ana, kind="blend", key="run-1")
    with pytest.raises(IntegrityError):
        _run(CARD, user=ana, kind="devices", key=None)
    _run("DELETE FROM users WHERE id = :id", id=ben)
    assert (_count("insights_card_designs"), _count("insights_cards")) == (2, 3)
    assert _count("insights_achievement_states") == 1

    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, BEFORE)
        left = text(
            "SELECT count(*) FROM pg_tables WHERE tablename LIKE 'insights_card%' "
            "OR tablename = 'insights_achievement_states'"
        )
        assert conn.execute(left).scalar() == 0
    upgrade_to_head()
    _run(DESIGN, user=ana, used=True)
    assert (_count("insights_card_designs"), _count("insights_cards"), _count("users")) == (1, 0, 1)
