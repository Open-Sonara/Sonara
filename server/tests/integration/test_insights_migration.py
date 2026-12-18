"""Migration 0103 on a database in use: what Insights wrote elsewhere goes with a downgrade, everything else stays, and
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
    wanted = {"widget_tokens", "vault_recycle_bin", "vault_deletion_records"}
    with get_engine().connect() as conn:
        for table in Base.metadata.sorted_tables:
            if not table.name.startswith("insights_") and table.name not in wanted:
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
    assert compared > 20


def test_down_and_up_again_with_insights_in_use(at_head: None) -> None:
    user, report, share = (uuid.uuid4() for _ in range(3))
    with get_engine().begin() as conn:

        def run(sql: str, **params: object) -> None:
            conn.execute(text(sql), params)

        run(
            "INSERT INTO users (id, username, display_name, password_hash) VALUES (:u, 'fan', 'Fan', 'x')",
            u=user,
        )
        run("INSERT INTO insights_dashboards (id, user_id, name, is_default) VALUES (:d, :u, 'Mine', true)",
            d=uuid.uuid4(), u=user)  # fmt: skip
        run("INSERT INTO insights_reports (id, user_id, name) VALUES (:r, :u, 'Monthly')", r=report, u=user)
        run("INSERT INTO insights_report_recipients (report_id, user_id) VALUES (:r, :u)", r=report, u=user)
        run("INSERT INTO insights_report_runs (id, report_id, user_id, title, calculation_version) "
            "VALUES (:i, :r, :u, 'January', 1)", i=uuid.uuid4(), r=report, u=user)  # fmt: skip
        run("INSERT INTO insights_shares (id, user_id, kind, title) VALUES (:s, :u, 'report', 'January')",
            s=share, u=user)  # fmt: skip
        run("INSERT INTO insights_share_recipients (share_id, user_id) VALUES (:s, :u)", s=share, u=user)
        run("INSERT INTO widget_tokens (id, user_id, name, token_hash, prefix, kind) VALUES "
            "(:a, :u, 'Card', '\\x01', 'wgt_a', 'insights_card'), (:b, :u, 'Now', '\\x02', 'wgt_b', 'now_playing')",
            a=uuid.uuid4(), b=uuid.uuid4(), u=user)  # fmt: skip
        run("INSERT INTO vault_deletion_records (id, kind) VALUES (:a, 'listening_selection'), (:b, 'watch_data')",
            a=uuid.uuid4(), b=uuid.uuid4())  # fmt: skip
        run("INSERT INTO notifications (id, user_id, category, title, body) VALUES (:n, :u, 'insights', 'Hi', 'Hi')",
            n=uuid.uuid4(), u=user)  # fmt: skip
        run("INSERT INTO user_preferences (user_id, muted_notifications, preferences) VALUES "
            "(:u, ARRAY['insights', 'watch'], '{\"insights\": {\"default_period\": \"year\"}, \"flow\": {}}')",
            u=user)  # fmt: skip
        run("INSERT INTO system_settings (key, value) VALUES ('insights', '{\"play_min_seconds\": 20}')")
        run("INSERT INTO scheduled_tasks (id, task_name, entity_id, interval_seconds, next_run_at) "
            "VALUES (:a, 'insights.report', :r, 3600, now())", a=uuid.uuid4(), r=report)  # fmt: skip

    _downgrade("0102")
    with get_engine().begin() as conn:

        def one(sql: str) -> object:
            return conn.execute(text(sql)).scalar()

        assert one("SELECT count(*) FROM users") == 1
        assert one("SELECT count(*) FROM pg_tables WHERE tablename LIKE 'insights_%'") == 0
        assert conn.execute(text("SELECT name FROM widget_tokens")).scalars().all() == ["Now"]
        assert conn.execute(text("SELECT kind FROM vault_deletion_records")).scalars().all() == ["watch_data"]
        assert one("SELECT count(*) FROM notifications") == 0
        muted, preferences = conn.execute(
            text("SELECT muted_notifications, preferences FROM user_preferences")
        ).one()
        assert muted == ["watch"] and preferences == {"flow": {}}
        assert one("SELECT count(*) FROM system_settings WHERE key = 'insights'") == 0
        assert one("SELECT count(*) FROM scheduled_tasks WHERE task_name LIKE 'insights.%'") == 0
        assert one("SELECT count(*) FROM permissions WHERE code = 'insights.use'") == 0

    upgrade_to_head()
    with get_engine().begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM insights_reports")).scalar() == 0
        assert conn.execute(text("SELECT kind, expires_at FROM widget_tokens")).one() == ("now_playing", None)
        roles = conn.execute(
            text(
                "SELECT r.code FROM role_permissions p JOIN roles r ON r.id = p.role_id "
                "WHERE p.permission_code = 'insights.use' ORDER BY 1"
            )
        ).scalars()
        assert list(roles) == ["admin", "library_manager", "user"]
