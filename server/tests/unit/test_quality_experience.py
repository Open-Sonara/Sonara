"""Sonara Quality (Phase 36) experience helpers without a database: telling a stub from a built function, CSV cells
a spreadsheet won't run, history origins, the mastering hint, the level-matching source and the comparison's
dimensions."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.services.quality import compare, exports, overview
from sonara.services.quality.base import not_built


def _stub(db: Any, track: Any) -> None:
    not_built("Something")


def _built(db: Any, track: Any) -> int:
    return len(str(track)) + overview.MAX_OPTIONS


def test_built_tells_a_stub_from_a_built_function() -> None:
    assert overview.built(_stub) is False
    assert overview.built(_built) is True
    assert overview.built(lambda *a, **k: None) is True  # monkeypatched owners in tests
    assert overview.built(len) is True  # no code object: assume built
    assert set(overview.parts()) == {"analysis", "integrity", "spectrogram", "profiles", "evaluator", "upgrades",
                                     "lifecycle", "backups", "preference", "optimization", "streaming"}  # fmt: skip


def test_every_metric_names_the_part_it_comes_from() -> None:
    assert set(overview.SOURCES) == set(overview.METRICS)
    assert set(overview.SOURCES.values()) <= set(overview.parts())
    for key in overview.METRICS:
        out = overview._unavailable(key)
        assert out["available"] is False and out["value"] is None and out["reason"] == "not_built"
    assert overview._unavailable("estimated_savings_bytes")["estimated"] is True
    assert len(compare.DIMENSIONS) == 15 and len(set(compare.DIMENSIONS)) == 15


@pytest.mark.parametrize(
    ("value", "cell"),
    [
        (None, ""),
        (True, "true"),
        (False, "false"),
        (320, "320"),
        (-3.5, "-3.5"),  # numbers stay numbers, even negative ones
        ("Song", "Song"),
        ("=1+2", "'=1+2"),
        ("+SUM(A1)", "'+SUM(A1)"),
        ("-2+3", "'-2+3"),
        ("@cmd", "'@cmd"),
        ("\tTab", "'\tTab"),
        ("\rReturn", "'\rReturn"),
        ("   =HYPERLINK(1)", "'   =HYPERLINK(1)"),
        ("a=b", "a=b"),
        ({"b": 1, "a": "x"}, '{"a":"x","b":1}'),
        (["=x"], '["=x"]'),
    ],
)
def test_safe_cell_escapes_formulas(value: Any, cell: str) -> None:
    assert exports.safe_cell(value) == cell


def test_csv_lines_quote_and_escape() -> None:
    line = exports._line([exports.safe_cell('He said "hi", then =2'), exports.safe_cell("=2"), "a\nb"])
    assert line == '"He said ""hi"", then =2",\'=2,"a\nb"\r\n'
    assert exports.CSV_COLUMNS[0] == "created_at" and exports.CSV_COLUMNS[-1] == "details"
    assert "before_tier" in exports.CSV_COLUMNS and "after_lossless" in exports.CSV_COLUMNS


def test_history_rows_summarize_before_and_after() -> None:
    entry = {"created_at": "2026-01-01T00:00:00+00:00", "action": "asset_replaced", "outcome": "ok", "verified": True,
             "count": 1, "track_id": None, "track_title": "=Song", "artist_name": "Ada", "audio_file_id": None,
             "actor": {"kind": "person", "name": "Lea"}, "origin": {"kind": "flow"},
             "before": {"codec": "mp3", "bitrate_kbps": 320, "tier": {"key": "acceptable", "label": "Acceptable"}},
             "after": {"codec": "flac", "lossless": True, "tier_key": "preferred"}, "details": {}}  # fmt: skip
    row = dict(zip(exports.CSV_COLUMNS, exports._row(entry), strict=True))
    assert row["track_title"] == "'=Song" and row["actor"] == "Lea" and row["origin"] == "flow"
    assert (
        row["before_codec"] == "mp3"
        and row["before_bitrate_kbps"] == "320"
        and row["before_tier"] == "Acceptable"
    )
    assert (
        row["after_codec"] == "flac" and row["after_lossless"] == "true" and row["after_tier"] == "preferred"
    )
    assert row["details"] == "" and row["verified"] == "true"
    assert exports._actor_text({"kind": "person"}) == "Someone"
    assert exports._actor_text({"kind": "sonara"}) == "Sonara"


def test_origins_keep_ids_only_for_managers() -> None:
    flow = {"workflow_id": "w", "execution_id": "e", "correlation_id": "c", "depth": 1}
    assert exports._origin(flow, full=False) == {"kind": "flow"}
    assert exports._origin(flow, full=True) == {"kind": "flow", "workflow_id": "w", "execution_id": "e"}
    assert exports._origin({"kind": "schedule", "schedule": "quality.run"}, full=False) == {
        "kind": "schedule"
    }
    assert exports._origin({}, full=True) is None
    assert exports._origin(None, full=True) is None
    assert exports._origin({"what": 1}, full=False) == {"kind": "other"}


def _person(*, manage: bool) -> Any:
    return SimpleNamespace(id=uuid.uuid4(), has_permission=lambda code: manage and code == "quality.manage")


def test_history_filters_are_validated_before_anything_streams() -> None:
    sam, lea = _person(manage=False), _person(manage=True)
    out = exports.clean_filters(None, sam, {"action": ["asset_replaced", "asset_replaced", "upgrade_requested"],  # type: ignore[arg-type]
                                            "outcome": "failed", "verified": False, "since": "2026-01-01T00:00:00",
                                            "track_id": str(uuid.UUID(int=1)), "until": None, "actor_id": ""})  # fmt: skip
    assert out["action"] == ["asset_replaced", "upgrade_requested"] and out["outcome"] == "failed"
    assert (
        out["verified"] is False and out["since"].tzinfo is not None and out["track_id"] == uuid.UUID(int=1)
    )
    assert "until" not in out and "actor_id" not in out
    assert exports.clean_filters(None, sam, {"action": "classified"})["action"] == ["classified"]  # type: ignore[arg-type]
    for bad in ({"action": ["nope"]}, {"outcome": "great"}, {"since": "yesterday"}, {"track_id": "x"}):
        with pytest.raises(ValidationFailed):
            exports.clean_filters(None, sam, bad)  # type: ignore[arg-type]
    with pytest.raises(Forbidden):
        exports.clean_filters(None, sam, {"actor_id": str(lea.id)})  # type: ignore[arg-type]
    assert exports.clean_filters(None, sam, {"actor_id": sam.id})["actor_id"] == sam.id  # type: ignore[arg-type]
    assert exports.clean_filters(None, lea, {"actor_id": sam.id})["actor_id"] == sam.id  # type: ignore[arg-type]


def _level(lufs: float | None, rng: float | None = 6.0, peak: float | None = -1.0) -> dict[str, float | None]:
    return {"lufs": lufs, "range": rng, "peak": peak}


def test_level_matching_needs_one_source_every_asset_has() -> None:
    qa, fa = "quality_analysis", "feature_analysis"
    assert compare._level_source([{qa: _level(-9)}, {qa: _level(-14), fa: _level(-13)}]) == qa
    assert compare._level_source([{qa: _level(-9), fa: _level(-9)}, {fa: _level(-13)}]) == fa
    assert compare._level_source([{qa: _level(-9)}, {fa: _level(-13)}]) is None
    assert compare._level_source([{qa: _level(-9)}, {}]) is None
    assert compare._level_source([]) is None


def test_the_mastering_hint_uses_the_duplicate_finders_thresholds() -> None:
    qa, fa = "quality_analysis", "feature_analysis"
    reference = {qa: _level(-9.0), fa: _level(-9.5)}
    assert compare._mastering(reference, reference, is_reference=True) == {"state": "reference"}
    assert compare._mastering(reference, {qa: _level(-9.8)}, is_reference=False) == {
        "state": "similar",
        "basis": qa,
    }
    louder = compare._mastering(reference, {qa: _level(-14.0)}, is_reference=False)
    assert louder == {"state": "different", "basis": qa, "loudness_lu": 5.0, "range_lu": 0.0, "peak_db": 0.0}
    wider = compare._mastering(reference, {fa: _level(-9.5, rng=9.0)}, is_reference=False)
    assert wider["state"] == "different" and wider["basis"] == fa and wider["range_lu"] == 3.0
    assert compare._mastering(reference, {}, is_reference=False) == {"state": "unknown", "basis": None}
    assert compare._number(True) is None and compare._number("1") is None and compare._number(3) == 3.0
