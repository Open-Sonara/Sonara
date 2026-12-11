"""Sonara Vault (Phase 40) engine pieces without a database: what each kind of point holds, the sanitised manifest,
the configuration scrub, download names, and the dump's table lists."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from sonara.core.errors import BadRequest
from sonara.db.base import Base
from sonara.services import backup
from sonara.services.vault import engine, engine_catalog, engine_points


def test_effective_categories() -> None:
    assert engine.effective_categories("full", ["audio", "database"]) == [
        "database",
        "configuration",
        "audio",
    ]
    assert engine.effective_categories("metadata", ["database", "audio", "artwork"]) == [
        "database",
        "configuration",
    ]
    assert engine.effective_categories("media", ["database", "audio"]) == ["audio"]
    assert engine.effective_categories("configuration", ["database", "audio"]) == ["configuration"]
    with pytest.raises(BadRequest):
        engine.effective_categories("full", ["nope"])
    with pytest.raises(BadRequest):
        engine.effective_categories("media", ["database"])  # nothing a media point can hold


def test_manifest_is_sanitised() -> None:
    raw = {
        "id": "p", "kind": "full", "policy": {"id": "x", "name": "Nightly", "extra": 1}, "status": "complete",
        "coverage": {"categories": {}, "destinations": {"d": {"state": "stored"}}, "budget": "transfer_limit"},
        "key_id": "vk_0123456789", "destination_id": "d",
        "database": {"object": "objects/ab/abc", "sha256": "aa", "size": 3, "stored_sha256": "bb", "stored_size": 4,
                     "format_version": 2, "members": {"db/t.csv": {"sha256": "cc", "size": 1, "rows": 1}}},
        "files": {"object": "points/p.files.jsonl.gz", "sha256": "dd", "size": 5, "entries": 2},
        "secret_key": {"object": "objects/ef/ef", "sha256": "ee"}, "config": None, "catalog": None,
    }  # fmt: skip
    for manager in (True, False):
        out = engine_points.sanitise(raw, manager=manager)
        text = str(out)
        assert "objects/" not in text and "vk_" not in text and "stored_sha256" not in text
        assert ("'d'" in text) is manager  # the destination ids only for vault.manage
        assert out["encrypted"] is True and out["secret_key"] == {"stored": True}
        assert out["database"]["members"]["db/t.csv"]["sha256"] == "cc" and out["files"]["entries"] == 2
        assert out["policy"] == {"id": "x", "name": "Nightly"}
        assert ("destinations" in out["coverage"]) is manager


def test_scrub_drops_secrets_and_paths() -> None:
    clean = engine_catalog.scrub({"name": "Box", "api_key": "abc", "password": "pw", "token": "t",
                                  "url": "https://user:pass@example.com/x", "note": "gAAAAABfernet-token",
                                  "folder": "/srv/music/private", "nested": [{"secret": "s", "keep": 1}]})  # fmt: skip
    text = str(clean)
    for leaked in ("abc", "pw", "user:pass", "gAAAAA", "/srv/music"):
        assert leaked not in text
    assert clean["name"] == "Box" and clean["nested"] == [{"keep": 1}]


def test_download_name() -> None:
    point = SimpleNamespace(id=uuid.UUID("0123456789abcdef0123456789abcdef"),
                            created_at=datetime(2026, 12, 1, 3, 4, 5, tzinfo=UTC))  # fmt: skip
    assert engine.download_name(point) == "sonara-backup-20261201-030405-012345.tar.gz"  # type: ignore[arg-type]


def test_table_lists_name_real_tables_and_columns() -> None:
    import sonara.models  # noqa: F401  (registers every table)

    tables = Base.metadata.tables
    assert set(backup.TRANSIENT_TABLES) <= set(tables)
    for name, spec in backup.JOB_TABLES.items():
        assert name in tables and spec.column in tables[name].c, name
        for column in (spec.message_column, spec.finished_column):
            assert column is None or column in tables[name].c, (name, column)
        if spec.message_column:
            assert tables[name].c[spec.message_column].type.python_type is str, name
    assert not set(backup.TRANSIENT_TABLES) & set(backup.JOB_TABLES)
