"""Storage routing conditions without a database: every field and operator, durations in seconds, validation."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy.orm import Session

from sonara.services.storage import routing
from sonara.services.storage.routing import Evaluator, RouteContext

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)
ROOT = uuid.uuid4()
CTX = RouteContext(
    content_type="lossless", codec="flac", container="flac", bitrate_kbps=900, size_bytes=40_000_000, lossless=True,
    genres=["Jazz", "Bebop"], artists=["Miles Davis", "John Coltrane"], album="Kind of Blue", library_root_id=ROOT,
    version_type="live", play_count=12, last_played_at=NOW - timedelta(days=45), favorite=True,
    tags=["road trip"], track_id=uuid.uuid4(), added_at=NOW - timedelta(days=400),
)  # fmt: skip


def _check(leaf: dict[str, Any], ctx: RouteContext = CTX) -> bool:
    assert routing.validate_conditions(leaf) == [], leaf
    return Evaluator(cast(Session, None), now=NOW).matches(leaf, ctx)


@pytest.mark.parametrize(
    ("leaf", "expected"),
    [
        ({"field": "format", "op": "eq", "value": "FLAC"}, True),
        ({"field": "format", "op": "in", "value": ["mp3", "flac"]}, True),
        ({"field": "format", "op": "not_in", "value": ["mp3", "aac"]}, True),
        ({"field": "format", "op": "ne", "value": "flac"}, False),
        ({"field": "bitrate_kbps", "op": "gte", "value": 900}, True),
        ({"field": "bitrate_kbps", "op": "lt", "value": 320}, False),
        ({"field": "bitrate_kbps", "op": "between", "value": [800, 1000]}, True),
        ({"field": "size_bytes", "op": "gt", "value": 30_000_000}, True),
        ({"field": "size_bytes", "op": "lte", "value": 1_000}, False),
        ({"field": "lossless", "op": "eq", "value": True}, True),
        ({"field": "lossless", "op": "ne", "value": True}, False),
        ({"field": "genre", "op": "contains", "value": "jazz"}, True),
        ({"field": "genre", "op": "contains", "value": "Rock"}, False),
        ({"field": "genre", "op": "not_contains", "value": "Rock"}, True),
        ({"field": "genre", "op": "matches", "value": "be*"}, True),
        ({"field": "genre", "op": "not_empty", "value": None}, True),
        ({"field": "artist", "op": "contains", "value": "MILES DAVIS"}, True),
        ({"field": "album", "op": "starts_with", "value": "kind"}, True),
        ({"field": "album", "op": "contains", "value": "blue"}, True),
        ({"field": "album", "op": "eq", "value": "Blue Train"}, False),
        ({"field": "library", "op": "eq", "value": str(ROOT)}, True),
        ({"field": "library", "op": "in", "value": [str(uuid.uuid4())]}, False),
        ({"field": "version_type", "op": "eq", "value": "live"}, True),
        ({"field": "version_type", "op": "exists", "value": None}, True),
        ({"field": "play_count", "op": "gt", "value": 10}, True),
        ({"field": "play_count", "op": "eq", "value": 0}, False),
        ({"field": "last_played_at", "op": "not_in_last", "value": 30 * 86400}, True),
        ({"field": "last_played_at", "op": "in_last", "value": 60 * 86400}, True),
        ({"field": "last_played_at", "op": "in_last", "value": "30d"}, False),
        ({"field": "last_played_at", "op": "lt", "value": "2026-11-01"}, True),
        ({"field": "favorite", "op": "eq", "value": True}, True),
        ({"field": "tags", "op": "contains", "value": "Road Trip"}, True),
        ({"field": "tags", "op": "empty", "value": None}, False),
        ({"field": "age_days", "op": "gt", "value": 365}, True),
        ({"field": "added_at", "op": "in_last", "value": 30 * 86400}, False),
    ],
)
def test_fields_and_operators(leaf: dict[str, Any], expected: bool) -> None:
    assert _check(leaf) is expected


def test_trees_and_missing_values() -> None:
    tree = {"all": [{"field": "lossless", "op": "eq", "value": True},
                    {"any": [{"field": "genre", "op": "contains", "value": "Rock"},
                             {"not": {"field": "play_count", "op": "lt", "value": 5}}]}]}  # fmt: skip
    assert _check(tree)
    assert Evaluator(cast(Session, None), now=NOW).matches(None, CTX)  # no conditions: everything
    never = RouteContext(content_type="audio")  # never played, no track
    assert _check({"field": "last_played_at", "op": "not_in_last", "value": 86400}, never)
    assert not _check({"field": "last_played_at", "op": "in_last", "value": 86400}, never)
    assert not _check({"field": "favorite", "op": "eq", "value": True}, never)
    assert _check({"field": "version_type", "op": "not_exists", "value": None}, never)
    assert _check({"field": "version_type", "op": "ne", "value": "live"}, never)


@pytest.mark.parametrize(
    "tree",
    [
        {"field": "nope", "op": "eq", "value": 1},
        {"field": "size_bytes", "op": "matches", "value": "x"},
        {"field": "size_bytes", "op": "gt", "value": "big"},
        {"field": "size_bytes", "op": "gt"},
        {"field": "lossless", "op": "eq", "value": "yes"},
        {"field": "last_played_at", "op": "in_last", "value": 0},
        {"field": "last_played_at", "op": "lt", "value": "yesterday"},
        {"field": "format", "op": "in", "value": []},
        {"field": "format", "op": "eq", "value": "flac", "extra": 1},
        {"all": {"field": "lossless", "op": "eq", "value": True}},
        {"all": [], "any": []},
        {"all": [{"field": "lossless", "op": "eq", "value": True}] * 51},
        "lossless",
    ],
)
def test_invalid_trees(tree: Any) -> None:
    assert routing.validate_conditions(tree)


def test_limits() -> None:
    deep: dict[str, Any] = {"field": "lossless", "op": "eq", "value": True}
    for _ in range(12):
        deep = {"not": deep}
    assert any("nested" in p for p in routing.validate_conditions(deep))
    many = {"any": [{"any": [{"field": "lossless", "op": "eq", "value": True}] * 50}] * 3}
    assert any("100 comparisons" in p for p in routing.validate_conditions(many))
    assert routing.fields_in({"all": [{"field": "genre", "op": "empty", "value": None},
                                      {"not": {"field": "size_bytes", "op": "gt", "value": 1}}]}) == {"genre",
                                                                                                    "size_bytes"}  # fmt: skip


def test_content_types_and_acceptance() -> None:
    assert routing.content_types_for(RouteContext(content_type="lossless")) == ("lossless", "audio")
    assert routing.content_types_for(RouteContext(content_type="audio", lossless=True)) == (
        "lossless",
        "audio",
    )
    assert routing.content_types_for(RouteContext(content_type="audio", lossless=False)) == ("audio",)
    assert routing.content_types_for(RouteContext(content_type="backups")) == ("backups",)

    class Loc:
        media_types: list[str] = []

    loc = Loc()
    assert routing.accepts(loc, "backups")  # type: ignore[arg-type]
    loc.media_types = ["audio"]
    assert routing.accepts(loc, "lossless") and not routing.accepts(loc, "backups")  # type: ignore[arg-type]
    assert routing.schedule_interval("daily") == timedelta(days=1) and routing.schedule_interval(None) is None
