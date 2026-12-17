"""Migration 0098 on a database in use: votes that wait for the next update survive a downgrade as what their author last
said, what was taken back goes, and upgrading again works. Walks the schema down and up, so it has a file of its own."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import text

from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine

pytestmark = pytest.mark.integration


@pytest.fixture
def at_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def test_down_and_up_again_with_votes_that_wait(at_head: None) -> None:
    blend, member = uuid.uuid4(), uuid.uuid4()
    with get_engine().begin() as conn:
        conn.execute(
            text("INSERT INTO blends (id, name, type, curation_version) VALUES (:b, 'Us', 'duo', 7)"),
            {"b": blend},
        )
        conn.execute(text("INSERT INTO blend_members (id, blend_id, role) VALUES (:m, :b, 'participant')"),
                     {"m": member, "b": blend})  # fmt: skip
        for key, value, held, following in (
            ("t:open", "like", False, None), ("t:waits", "love", True, None),
            ("t:changes", "like", False, "dislike"), ("t:goes", "like", False, "cleared"),
        ):  # fmt: skip
            conn.execute(
                text("INSERT INTO blend_feedback (id, blend_id, member_id, recording_key, aspect, value, anonymous, held, "
                     "next_value) VALUES (:i, :b, :m, :k, 'reaction', :v, true, :h, :n)"),
                {"i": uuid.uuid4(), "b": blend, "m": member, "k": key, "v": value, "h": held, "n": following},
            )  # fmt: skip
        for ref, withdrawn in (("en", False), ("de", True)):
            conn.execute(
                text("INSERT INTO blend_exclusions (id, blend_id, member_id, kind, ref_key, label, held, withdrawn) "
                     "VALUES (:i, :b, :m, 'language', :r, :r, false, :w)"),
                {"i": uuid.uuid4(), "b": blend, "m": member, "r": ref, "w": withdrawn},
            )  # fmt: skip
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0093")
    with get_engine().connect() as conn:
        votes = dict(conn.execute(text("SELECT recording_key, value FROM blend_feedback")).all())  # type: ignore[arg-type]
        assert votes == {"t:open": "like", "t:waits": "love", "t:changes": "dislike"}
        assert conn.execute(text("SELECT ref_key FROM blend_exclusions")).scalars().all() == ["en"]
        columns = conn.execute(
            text("SELECT table_name, column_name FROM information_schema.columns WHERE column_name IN "
                 "('held', 'next_value', 'withdrawn', 'suggested', 'curation_version') AND table_name LIKE 'blend%'")
        ).all()  # fmt: skip
        assert columns == []
    upgrade_to_head()
    with get_engine().connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM blend_feedback WHERE held OR next_value IS NOT NULL")
            ).scalar()
            == 0
        )
        assert conn.execute(text("SELECT curation_version FROM blends")).scalar() == 1
