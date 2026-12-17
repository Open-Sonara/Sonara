"""Migration 0093 on a database in use: what the feature wrote elsewhere goes with a downgrade, everything else stays,
and upgrading again works. Takes a while (it walks the schema down and up), so it has a file of its own."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import text

from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine

pytestmark = pytest.mark.integration


def _downgrade(target: str) -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture
def at_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def test_the_tables_allow_exactly_what_the_models_say(at_head: None) -> None:
    """The migration keeps its own copy of every vocabulary: it must be the models' one."""
    from sqlalchemy import CheckConstraint

    from sonara.db.base import Base

    compared = 0
    with get_engine().connect() as conn:
        for table in Base.metadata.sorted_tables:
            if not table.name.startswith("blend"):
                continue
            stored = {
                str(row[0]): set(re.findall(r"'([^']*)'", str(row[1])))
                for row in conn.execute(
                    text("SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                         "WHERE conrelid = CAST(:t AS regclass) AND contype = 'c'"), {"t": table.name})
            }  # fmt: skip
            for constraint in table.constraints:
                if isinstance(constraint, CheckConstraint):
                    words = set(re.findall(r"'([^']*)'", str(constraint.sqltext)))
                    assert stored[str(constraint.name)] == words, f"{table.name}: {constraint.name}"
                    compared += 1
    assert compared > 30


def test_down_and_up_again_with_blends_in_use(at_head: None) -> None:
    user, blend, member, snapshot = (uuid.uuid4() for _ in range(4))
    folder, playlist, plain, collection = (uuid.uuid4() for _ in range(4))
    key = f"blend:{blend}"
    with get_engine().begin() as conn:

        def run(sql: str, **params: object) -> None:
            conn.execute(text(sql), params)

        run(
            "INSERT INTO users (id, username, display_name, password_hash) VALUES (:u, 'fan', 'Fan', 'x')",
            u=user,
        )
        run("INSERT INTO blends (id, name, type) VALUES (:b, 'Us', 'duo')", b=blend)
        run(
            "INSERT INTO blend_members (id, blend_id, user_id, role) VALUES (:m, :b, :u, 'owner')",
            m=member,
            b=blend,
            u=user,
        )
        run("INSERT INTO blend_snapshots (id, blend_id, number) VALUES (:s, :b, 1)", s=snapshot, b=blend)
        run(
            "INSERT INTO blend_entries (id, snapshot_id, position, reason, recording_key) "
            "VALUES (:e, :s, 0, 'member_favorite', 't:x')",
            e=uuid.uuid4(),
            s=snapshot,
        )
        run("INSERT INTO blend_taste_profiles (id, user_id) VALUES (:p, :u)", p=uuid.uuid4(), u=user)
        run(
            "INSERT INTO blend_jobs (id, blend_id, kind) VALUES (:j, :b, 'generate')", j=uuid.uuid4(), b=blend
        )
        run(
            "INSERT INTO private_sessions (id, user_id, started_at, ends_at) VALUES (:p, :u, now(), now())",
            p=uuid.uuid4(),
            u=user,
        )
        run(
            "INSERT INTO playlist_folders (id, owner_id, name, position) VALUES (:f, :u, 'Together', 'a0')",
            f=folder,
            u=user,
        )
        run(
            "INSERT INTO user_sidebar_items (user_id, item_key, folder_id) VALUES (:u, :k, :f)",
            u=user,
            k=key,
            f=folder,
        )
        run(
            "INSERT INTO user_sidebar_items (user_id, item_key) VALUES (:u, 'page:blends'), (:u, 'liked')",
            u=user,
        )
        run(
            "INSERT INTO user_pinned_collections (user_id, item_key, position) VALUES (:u, :k, 'a0')",
            u=user,
            k=key,
        )
        run(
            "INSERT INTO playlists (id, owner_id, name, position, kind) VALUES (:p, :u, 'Kept', 'a0', 'blend'), (:q, :u, 'Mine', 'a1', 'custom')",
            p=playlist,
            q=plain,
            u=user,
        )
        run(
            "INSERT INTO collections (id, owner_id, name, kind, origin) "
            "VALUES (:c, :u, 'Finds', 'custom', 'blend')",
            c=collection,
            u=user,
        )
        run(
            "INSERT INTO notifications (id, user_id, category, title, body) VALUES (:n, :u, 'blend', 'Hi', 'Hi')",
            n=uuid.uuid4(),
            u=user,
        )
        run(
            "INSERT INTO user_preferences (user_id, muted_notifications, preferences) VALUES "
            "(:u, ARRAY['blend', 'watch'], '{\"blend\": {\"allow_invites\": false}, \"flow\": {}}')",
            u=user,
        )
        run("INSERT INTO system_settings (key, value) VALUES ('blend', '{\"max_participants\": 5}')")

    _downgrade("0092")
    with get_engine().begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM users")).scalar() == 1
        assert conn.execute(text("SELECT to_regclass('blends')")).scalar() is None
        assert conn.execute(text("SELECT to_regclass('private_sessions')")).scalar() is None
        kinds = dict(conn.execute(text("SELECT name, kind FROM playlists")).all())
        assert kinds == {"Kept": "custom", "Mine": "custom"}  # the kept playlist stays, as an ordinary one
        assert conn.execute(text("SELECT origin FROM collections")).scalar() == "user"
        assert conn.execute(text("SELECT count(*) FROM notifications")).scalar() == 0
        assert conn.execute(text("SELECT item_key FROM user_sidebar_items")).scalars().all() == ["liked"]
        assert conn.execute(text("SELECT count(*) FROM user_pinned_collections")).scalar() == 0
        muted, preferences = conn.execute(
            text("SELECT muted_notifications, preferences FROM user_preferences")
        ).one()
        assert muted == ["watch"] and preferences == {"flow": {}}
        assert conn.execute(text("SELECT count(*) FROM system_settings WHERE key = 'blend'")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM permissions WHERE code = 'blend.use'")).scalar() == 0

    upgrade_to_head()
    with get_engine().begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM blends")).scalar() == 0
        roles = conn.execute(
            text(
                "SELECT r.code FROM role_permissions p JOIN roles r ON r.id = p.role_id "
                "WHERE p.permission_code = 'blend.use' ORDER BY 1"
            )
        ).scalars()
        assert list(roles) == ["admin", "library_manager", "user"]
