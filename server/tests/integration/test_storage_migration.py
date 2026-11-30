"""Migration 0049 (Sonara Storage): existing library roots get local locations, and the downgrade is clean."""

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
def at_0048(migrated_db: str, db_clean: None) -> Iterator[None]:
    engine = get_engine()
    with engine.begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0048")
    try:
        yield
    finally:
        upgrade_to_head()


def test_existing_roots_get_local_locations(at_0048: None) -> None:
    engine = get_engine()
    roots = [(uuid.uuid4(), "Music", "/data/music/a", False), (uuid.uuid4(), "Music", "/data/music/b", True),
             (uuid.uuid4(), "Vinyl rips", "/data/music/c", True)]  # fmt: skip
    with engine.begin() as conn:
        assert conn.execute(text("SELECT to_regclass('storage_locations')")).scalar() is None
        for i, (root_id, name, path, read_only) in enumerate(roots):
            conn.execute(text("INSERT INTO library_roots (id, name, path, read_only, created_at) "
                              "VALUES (:id, :name, :path, :ro, now() + make_interval(secs => :i))"),
                         {"id": root_id, "name": name, "path": path, "ro": read_only, "i": i})  # fmt: skip
    upgrade_to_head()
    with engine.connect() as conn:
        provider = conn.execute(
            text("SELECT id, name, kind, flavor FROM storage_providers WHERE builtin")
        ).one()
        assert (provider.name, provider.kind, provider.flavor) == ("This server", "local", "disk")
        rows = conn.execute(text(
            "SELECT r.id, r.path, l.name, l.base_path, l.mode, l.enabled, l.purpose, l.health_status, l.provider_id "
            "FROM library_roots r JOIN storage_locations l ON l.id = r.storage_location_id ORDER BY r.created_at")).all()  # fmt: skip
        assert [r.name for r in rows] == ["Music", "Music (2)", "Vinyl rips"]
        assert [r.mode for r in rows] == ["read_write", "read_only", "read_only"]
        assert all(r.base_path == r.path and r.enabled and r.purpose == "library" and r.health_status == "healthy"
                   and r.provider_id == provider.id for r in rows)  # fmt: skip
        nullable = conn.execute(text("SELECT is_nullable FROM information_schema.columns "
                                     "WHERE table_name = 'library_roots' AND column_name = 'storage_location_id'")).scalar()  # fmt: skip
        assert nullable == "NO"
        granted = conn.execute(text("SELECT count(*) FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
                                    "WHERE rp.permission_code = 'storage.manage' AND r.code = 'admin'")).scalar()  # fmt: skip
        assert granted == 1
    with engine.begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0048")
    with engine.connect() as conn:
        for table in ("storage_providers", "storage_locations", "media_asset_locations", "cache_entries"):
            assert conn.execute(text(f"SELECT to_regclass('{table}')")).scalar() is None
        columns = {r[0] for r in conn.execute(text("SELECT column_name FROM information_schema.columns "
                                                   "WHERE table_name = 'library_roots'"))}  # fmt: skip
        assert "storage_location_id" not in columns
        assert conn.execute(text("SELECT count(*) FROM library_roots")).scalar() == 3
        assert (
            conn.execute(text("SELECT count(*) FROM permissions WHERE code = 'storage.manage'")).scalar() == 0
        )
