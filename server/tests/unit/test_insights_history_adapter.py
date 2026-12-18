"""Phase 43: Sonara Migration reads a history exported from Insights (``sonara_history``). Files are told apart by what is in
them, not by their name; what isn't one of ours, or is from a newer version, says so."""

from __future__ import annotations

import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sonara.core.csv import csv_line
from sonara.services.insights.history_file import FIELDS
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import AdapterContext
from sonara.services.migrate.adapters.history_common import SkippedItem
from sonara.services.settings import MigrationSettings

PLAY = {
    **dict.fromkeys(FIELDS), "v": 1, "id": "here:1", "started_at": "2026-03-01T12:00:00Z", "time_precision": "minute",
    "played_ms": 1000, "duration_ms": 200_000, "counted": False, "skipped": True, "title": "=Song", "artists": ["One", "Two"],
    "album": "First", "isrc": "GBAYE9400123", "device": "Phone", "hidden": False,
}  # fmt: skip


def jsonl(*plays: dict[str, Any]) -> bytes:
    return "".join(json.dumps(p) + "\n" for p in plays).encode()


def whole(*plays: dict[str, Any], **head: Any) -> bytes:
    return json.dumps({"format": "sonara-history", "version": 1, **head, "plays": list(plays)}).encode()


def table(*plays: dict[str, Any]) -> bytes:
    rows = [{**p, "artists": "; ".join(p["artists"])} for p in plays]
    return (csv_line(FIELDS) + "".join(csv_line(r[f] for f in FIELDS) for r in rows)).encode()


def ctx(path: Path, kind: str = "unknown") -> AdapterContext:
    source = SimpleNamespace(upload_ids=[], settings={}, detected_version=None, capabilities=None)
    return AdapterContext(
        db=None, source=source, settings=MigrationSettings(), uploads=[path], upload_kinds=[kind]
    )  # type: ignore[arg-type]


def read(where: AdapterContext) -> list[Any]:
    adapter = registry.get("sonara_history")
    return [
        record
        for page in adapter.iter_records(where, "history", None, source_user_id="me")
        for record in page.records
    ]


@pytest.mark.parametrize("make", [jsonl, whole, table])
def test_each_form_is_read_by_its_content(tmp_path: Path, make: Any) -> None:
    path = tmp_path / "data.txt-without-a-name"
    for raw in (make(PLAY), b"\xef\xbb\xbf" + make(PLAY)):  # an editor put a mark in front of it
        path.write_bytes(raw)
        adapter, where = registry.get("sonara_history"), ctx(path)
        assert adapter.test(where).ok and adapter.detect_version(where) == "1"
        (found,) = read(where)
        assert isinstance(found, rec.ListenRecord)
        assert (found.source_event_id, found.started_at) == ("here:1", datetime(2026, 3, 1, 12, tzinfo=UTC))
        assert (found.time_precision, found.played_ms, found.counted, found.skipped) == (
            "minute",
            1000,
            False,
            True,
        )
        assert (found.track.title, found.track.artists, found.track.isrc) == (
            "=Song",
            ["One", "Two"],
            "GBAYE9400123",
        )
        assert (found.device_label, found.source_user_id, found.track.album) == ("Phone", "me", "First")
        assert adapter.estimate(where, "history", {}).records == 1


@pytest.mark.parametrize("make", [jsonl, whole, table])
def test_what_is_left_out_and_what_isnt_known(tmp_path: Path, make: Any) -> None:
    path = tmp_path / "history"
    path.write_bytes(make(
        {**PLAY, "id": "here:2", "title": None, "artists": [], "hidden": True},
        {**PLAY, "id": "here:3", "started_at": None},
        {**PLAY, "id": "here:4", "played_ms": None, "duration_ms": None, "counted": None, "skipped": None, "artists": []},
    ))  # fmt: skip
    hidden, timeless, unknown = read(ctx(path))
    assert (hidden, timeless) == (SkippedItem("here:2", "no_metadata"), SkippedItem("here:3", "no_time"))
    assert (unknown.played_ms, unknown.duration_ms, unknown.counted, unknown.skipped) == (
        None,
        None,
        None,
        None,
    )
    assert unknown.track.artists == []
    estimate = registry.get("sonara_history").estimate(ctx(path), "history", {})
    assert estimate.records == 1 and estimate.details["skipped"] == {"no_metadata": 1, "no_time": 1}


@pytest.mark.parametrize(
    ("raw", "what"),
    [
        (b'{"plays": []}', "isn't a listening history"),
        (b'{"format": "sonara-something", "plays": []}', "isn't a listening history"),
        (b"title,artist\r\nSong,One\r\n", "isn't a listening history"),
        (b"", "isn't a listening history"),
        (b"\x00\xff\x00", "isn't a listening history"),
        (jsonl({**PLAY, "v": 2}), "newer version"),
        (whole(PLAY, version=2), "newer version"),
        (table({**PLAY, "v": 2}), "newer version"),
    ],
)
def test_other_files_say_so(tmp_path: Path, raw: bytes, what: str) -> None:
    path = tmp_path / "file"
    path.write_bytes(raw)
    (problem,) = read(ctx(path))
    assert isinstance(problem, Exception) and what in str(problem), problem
    if "newer" not in what:
        adapter = registry.get("sonara_history")
        assert (
            not adapter.test(ctx(path)).ok
            and adapter.capabilities(ctx(path)).categories["history"].level == "unsupported"
        )


def test_a_zip_of_several(tmp_path: Path) -> None:
    path = tmp_path / "all.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a/2025.jsonl", jsonl({**PLAY, "id": "here:1"}))
        archive.writestr("a/2026.csv", table({**PLAY, "id": "here:2"}))
        archive.writestr("notes.txt", "hello")
    where = ctx(path, "zip")
    result = registry.get("sonara_history").test(where)
    assert result.ok and "2 files" in (result.detail or "")
    assert [r.source_event_id for r in read(where)] == ["here:1", "here:2"]
