"""Migration 0115 on a database in use: what the Visualizer wrote elsewhere goes with a downgrade, everything else stays, and
upgrading again works. It walks the schema down and up, so it has a file of its own."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import CheckConstraint, text

from sonara.db.base import Base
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
    compared = 0
    wanted = {"widget_tokens", "vault_recycle_bin", "vault_revisions"}
    with get_engine().connect() as conn:
        for table in Base.metadata.sorted_tables:
            if not table.name.startswith("visualizer_") and table.name not in wanted:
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
    assert compared > 15


def test_down_and_up_again_with_the_visualizer_in_use(at_head: None) -> None:
    user, preset = uuid.uuid4(), uuid.uuid4()
    with get_engine().begin() as conn:

        def run(sql: str, **params: object) -> None:
            conn.execute(text(sql), {"u": user, **params})

        run("INSERT INTO users (id, username, display_name, password_hash) VALUES (:u, 'fan', 'Fan', 'x')")
        run(
            "INSERT INTO visualizer_presets (id, user_id, name, category) VALUES (:p, :u, 'Mine', 'spectrum')",
            p=preset,
        )
        run(
            "INSERT INTO visualizer_marks (user_id, preset_ref, favorite) VALUES (:u, 'builtin:aurora', true)"
        )
        run("INSERT INTO visualizer_lights (id, name, kind, address) VALUES (:l, 'Shelf', 'wled', 'http://10.0.0.2')",
            l=uuid.uuid4())  # fmt: skip
        run("INSERT INTO widget_tokens (id, user_id, name, token_hash, prefix, kind) VALUES "
            "(:a, :u, 'Stream', '\\x01', 'viz_a', 'visualizer_overlay'), (:b, :u, 'Now', '\\x02', 'wgt_b', 'now_playing')",
            a=uuid.uuid4(), b=uuid.uuid4())  # fmt: skip
        run("INSERT INTO api_keys (id, user_id, name, token_hash, prefix, scopes) VALUES "
            "(:k, :u, 'k', '\\x03', 'snr_c', ARRAY['library:read', 'visualizer:read'])", k=uuid.uuid4())  # fmt: skip
        run("INSERT INTO user_preferences (user_id, preferences) VALUES "
            "(:u, '{\"visualizer\": {\"enabled\": false}, \"flow\": {}}')")  # fmt: skip
        run("INSERT INTO user_sidebar_items (user_id, item_key) VALUES (:u, 'visualizer:builtin:aurora'), "
            "(:u, 'page:visualizer'), (:u, 'page:library')")  # fmt: skip
        run("INSERT INTO system_settings (key, value) VALUES ('visualizer', '{\"displays\": false}')")
        run("INSERT INTO scheduled_tasks (id, task_name, interval_seconds, next_run_at) "
            "VALUES (:a, 'visualizer.tick', 3600, now()) ON CONFLICT DO NOTHING", a=uuid.uuid4())  # fmt: skip

    _downgrade("0114")
    with get_engine().begin() as conn:

        def one(sql: str) -> object:
            return conn.execute(text(sql)).scalar()

        assert one("SELECT count(*) FROM users") == 1
        assert one("SELECT count(*) FROM pg_tables WHERE tablename LIKE 'visualizer_%'") == 0
        assert conn.execute(text("SELECT name FROM widget_tokens")).scalars().all() == ["Now"]
        assert one("SELECT scopes FROM api_keys") == ["library:read"]
        assert one("SELECT preferences FROM user_preferences") == {"flow": {}}
        assert conn.execute(text("SELECT item_key FROM user_sidebar_items")).scalars().all() == [
            "page:library"
        ]
        assert one("SELECT count(*) FROM system_settings WHERE key = 'visualizer'") == 0
        assert one("SELECT count(*) FROM scheduled_tasks WHERE task_name LIKE 'visualizer.%'") == 0
        assert one("SELECT count(*) FROM permissions WHERE code = 'visualizer.use'") == 0

    upgrade_to_head()
    with get_engine().begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM visualizer_presets")).scalar() == 0
        roles = conn.execute(
            text(
                "SELECT r.code FROM role_permissions p JOIN roles r ON r.id = p.role_id "
                "WHERE p.permission_code = 'visualizer.use' ORDER BY 1"
            )
        ).scalars()
        assert list(roles) == ["admin", "library_manager", "user"]
