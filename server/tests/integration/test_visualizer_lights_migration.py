"""Migration 0119 (lights, Phase 44): what lamps looked like goes with a downgrade, the lights stay, and upgrading again works. It walks
the schema down and up, so it has a file of its own."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import inspect, text

from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine

pytestmark = pytest.mark.integration


@pytest.fixture
def at_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def _columns() -> set[str]:
    with get_engine().connect() as conn:
        return {c["name"] for c in inspect(conn).get_columns("visualizer_lights")}


def test_down_to_0115_and_up_again(at_head: None) -> None:
    light = uuid.uuid4()
    with get_engine().begin() as conn:
        conn.execute(text("INSERT INTO visualizer_lights (id, name, kind, address, snapshot, snapshot_at) "
                          "VALUES (:l, 'Shelf', 'wled', 'http://10.0.0.2:80', '{\"on\": true}', now())"), {"l": light})  # fmt: skip
    assert {"snapshot", "snapshot_at"} <= _columns()
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0115")
    assert not {"snapshot", "snapshot_at"} & _columns()
    upgrade_to_head()
    with get_engine().connect() as conn:
        row = conn.execute(
            text("SELECT name, snapshot, snapshot_at FROM visualizer_lights WHERE id = :l"), {"l": light}
        ).one()
    assert tuple(row) == ("Shelf", None, None)
