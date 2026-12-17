"""Sonara Blend (Phase 42): reading a ``sonara-taste-profile`` document from outside (decisions §6.3): nothing unknown,
nothing too large and nothing out of range gets through."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.blend.taste import exchange

NOW = datetime.now(UTC).replace(microsecond=0)


def _document(**changes: Any) -> dict[str, Any]:
    return {
        "format": exchange.FORMAT, "version": 1, "instance_id": "abc-1", "profile_id": str(uuid.uuid4()),
        "issued_at": NOW.isoformat(), "expires_at": (NOW + timedelta(days=30)).isoformat(),
        "consent": {"artists": True, "genres": True}, "confidence": 0.7,
        "artists": [{"name": "Ada", "mbid": None, "weight": 1}], "genres": [{"name": "Rock", "weight": 0.5}],
        **changes,
    }  # fmt: skip


def _refused(value: Any) -> str:
    raw = value if isinstance(value, bytes | str) else json.dumps(value)
    with pytest.raises(ValidationFailed) as caught:
        exchange.parse(raw)
    return str(caught.value.details)


def test_a_valid_document_comes_back_as_data() -> None:
    found = exchange.parse(json.dumps(_document()).encode())
    assert found["artists"] == [{"name": "Ada", "mbid": None, "weight": 1.0}]
    assert found["recordings"] == [] and found["versions"] is None and found["features"] is None
    assert exchange.parse("\ufeff" + json.dumps(_document()))["format"] == exchange.FORMAT  # saved with a BOM
    assert exchange.parse(json.dumps(found)) == found


@pytest.mark.parametrize(
    "raw",
    [b"", b"{", b"\xff\xfe\x00", b"[]", b"null", b"12", "[" * 100_000, '{"format": "other"}',
     '{"format": "sonara-taste-profile", "format": "sonara-taste-profile", "version": 1}'],
)  # fmt: skip
def test_what_is_not_a_document_is_refused(raw: bytes | str) -> None:
    assert "document" in _refused(raw)


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 2}, {"version": True}, {"version": "1"}, {"format": "sonara-taste-profile "},
        {"plays": 12}, {"artists": [{"name": "Ada", "weight": 1, "plays": 3}]},
        {"artists": [{"name": "", "weight": 1}]}, {"artists": [{"name": "x" * 301, "weight": 1}]},
        {"artists": [{"name": "Ada\u202e", "weight": 1}]}, {"artists": [{"name": "A\x00da", "weight": 1}]},
        {"artists": [{"name": "Ada", "weight": 0}]}, {"artists": [{"name": "Ada", "weight": 1.5}]},
        {"artists": [{"name": "Ada", "weight": 1, "mbid": "1"}]},
        {"artists": [{"name": f"A{i}", "weight": 1} for i in range(exchange.MAX_ARTISTS + 1)]},
        {"recordings": [{"title": "T", "isrc": "nope", "weight": 1}]},
        {"decades": [{"decade": 1995, "weight": 1}]}, {"languages": [{"code": "English", "weight": 1}]},
        {"features": {"energy": 3}}, {"features": {"bpm": 100000}}, {"versions": {"preferred": ["Live!"]}},
        {"consent": {"everything": True}}, {"instance_id": "a b"}, {"instance_id": ""}, {"profile_id": "x"},
        {"issued_at": "yesterday"}, {"issued_at": "2026-01-01T00:00:00"},
        {"expires_at": (NOW - timedelta(seconds=1)).isoformat()},
        {"issued_at": (NOW + timedelta(days=5)).isoformat()},
        {"expires_at": (NOW + timedelta(days=4000)).isoformat()},
    ],
)  # fmt: skip
def test_what_does_not_belong_in_one_is_refused(changes: dict[str, Any]) -> None:
    assert "document" in _refused(_document(**changes))


def test_numbers_that_are_none_and_large_files() -> None:
    raw = json.dumps(_document()).replace('"weight": 1', '"weight": NaN')
    assert "can't be read" in _refused(raw)
    assert "too large" in _refused(b" " * (exchange.MAX_BYTES + 1))


def test_the_end_of_a_document() -> None:
    document = exchange.parse(json.dumps(_document()))
    assert not exchange.expired(document)
    assert exchange.expired(document, now=NOW + timedelta(days=30))
    assert exchange.expired({}) and exchange.expired({"expires_at": "soon"})
