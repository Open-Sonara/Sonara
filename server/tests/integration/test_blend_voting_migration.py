"""Migrations 0098 and 0101 on a database in use: votes and guests' ratings that wait for the next update survive a downgrade
as what their author last said, what was taken back goes, and upgrading again works. Walks the schema down and up, so it has
a file of its own."""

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


def test_a_guests_ratings_that_wait_and_what_modules_made(at_head: None) -> None:
    blend, member, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with get_engine().begin() as conn:
        conn.execute(text("INSERT INTO blends (id, name, type) VALUES (:b, 'Us', 'group')"), {"b": blend})
        for who, waits in ((member, '[{"key": "t:one", "rating": 2}]'), (other, None)):
            conn.execute(
                text(
                    "INSERT INTO blend_members (id, blend_id, role, kind) VALUES (:m, :b, 'guest', 'guest')"
                ),
                {"m": who, "b": blend},
            )
            conn.execute(
                text("INSERT INTO blend_guests (member_id, display_name, token_hash, taste, next_ratings, consent_at, "
                     "expires_at) VALUES (:m, 'Guest', :t, CAST(:g AS jsonb), CAST(:n AS jsonb), now(), now())"),
                {"m": who, "t": who.bytes, "g": '{"genres": [], "ratings": [{"key": "t:one", "rating": 5}]}', "n": waits},
            )  # fmt: skip
        for kind in ("influence", "preview", "challenge"):
            conn.execute(text("INSERT INTO blend_jobs (id, blend_id, kind) VALUES (:i, :b, :k)"),
                         {"i": uuid.uuid4(), "b": blend, "k": kind})  # fmt: skip
        for kind in ("who_added", "module"):
            conn.execute(text("INSERT INTO blend_challenges (id, blend_id, kind, title) VALUES (:i, :b, :k, 'Quiz')"),
                         {"i": uuid.uuid4(), "b": blend, "k": kind})  # fmt: skip
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0100")
    with get_engine().connect() as conn:
        rows = conn.execute(text("SELECT member_id, taste->'ratings' FROM blend_guests")).all()
        assert {row[0]: row[1] for row in rows} == {
            member: [{"key": "t:one", "rating": 2}], other: [{"key": "t:one", "rating": 5}],
        }  # fmt: skip
        assert sorted(conn.execute(text("SELECT kind FROM blend_jobs")).scalars()) == ["influence", "preview"]
        assert conn.execute(text("SELECT kind FROM blend_challenges")).scalars().all() == ["who_added"]
    upgrade_to_head()
    with get_engine().begin() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM blend_guests WHERE next_ratings IS NOT NULL")).scalar()
            == 0
        )
        conn.execute(text("INSERT INTO blend_jobs (id, blend_id, kind) VALUES (:i, :b, 'challenge')"),
                     {"i": uuid.uuid4(), "b": blend})  # fmt: skip
