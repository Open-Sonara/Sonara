"""Sonara Blend (Phase 42): when recordings are merged, tables are found by their columns. One that may hold a recording only
once needs a rule of its own about which row stays."""

from __future__ import annotations

from sqlalchemy import Table, UniqueConstraint

from sonara.db.base import Base
from sonara.services.blend import merges
from sonara.services.vault import recycle_purge


def _tables() -> dict[str, Table]:
    return {t.name: t for t in Base.metadata.sorted_tables if t.name.startswith("blend")}


def _once(table: Table) -> bool:
    unique = [list(i.columns) for i in table.indexes if i.unique]
    unique += [list(c.columns) for c in table.constraints if isinstance(c, UniqueConstraint)]
    return any(c.name in ("recording_key", "subject_key", "ref_key") for columns in unique for c in columns)


def test_every_table_with_a_recording_follows_a_merge() -> None:
    named = {name for name, t in _tables().items() if "recording_key" in t.c}
    assert named >= {"blend_entries", "blend_curated", "blend_feedback", "blend_notes", "blend_discoveries"}
    for name in named:
        assert any(s.split()[:4] == ["UPDATE", name, "SET", "recording_key"] for s in merges._KEY), name
    for name, table in _tables().items():
        if "track_id" in table.c:
            assert any(s.split()[:4] == ["UPDATE", name, "SET", "track_id"] for s in merges._TRACK), name
            assert name in recycle_purge._BLEND_ROWS, name


def test_tables_that_hold_a_recording_once_say_which_row_stays() -> None:
    once = {name for name, t in _tables().items() if _once(t)}
    assert once >= {"blend_curated", "blend_notes", "blend_discoveries", "blend_influence", "blend_ledger"}
    for name in once:
        assert any(s.split()[:3] == ["DELETE", "FROM", name] for s in merges._KEY + merges._LEDGER), name
