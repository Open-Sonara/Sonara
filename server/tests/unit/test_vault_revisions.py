"""Phase 40 revisions (BV): the secret scan every stored state passes, scrubbing configuration values, captures that
never break the change they protect, and playlist comparisons (moves with duplicates)."""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy.orm import Session

from sonara.services.vault import revisions, revisions_config, revisions_playlists


@pytest.mark.parametrize(
    "state",
    [
        {"graph": {"secret": "x"}},
        {"nodes": [{"config": {"url": "enc:v1:abcdef"}}]},
        {"value": "gAAAAABlZ2V0aGVy"},
        {"kit": "AGE-SECRET-KEY-1QQQQ"},
        {"pem": "-----BEGIN PRIVATE KEY-----"},
        {"mirror": "https://ana:pa55@host.example/x"},
        {"api_key": "snr_123"},
        {"deep": [{"password": "hunter2"}]},
        {"session_cookie": "abc"},
    ],
)
def test_secret_scan_refuses(state: dict[str, Any]) -> None:
    with pytest.raises(revisions.SecretInState):
        revisions.clean(state)


def test_secret_scan_allows_plain_values() -> None:
    revisions.clean({"include_secret_key": True, "token_count": 3, "password": "", "api_key": None,
                     "url": "https://example.org/path?q=a@b", "name": "Night drives", "entries": [1, "two"]})  # fmt: skip


def test_scrub_keeps_plain_fields_and_names_the_rest() -> None:
    kept, redacted = revisions_config.scrub(
        {"folder": "/nas", "token": "abc", "mirror": "http://a:b@c/", "depth": 2}
    )
    assert kept == {"folder": "/nas", "depth": 2} and redacted == ["mirror", "token"]


def test_capture_of_an_unknown_kind_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    db = cast(Session, object())  # never touched
    assert (
        revisions.capture(db, entity_type="nope", entity_id="x", owner_id=None, actor_id=None, source="user")
        is None
    )
    assert revisions.capture(db, entity_type="playlist", entity_id="x", owner_id=None, actor_id=None,
                             source="bogus") is None  # fmt: skip
    assert "unknown entity type or source" in caplog.text


def test_playlist_comparison_with_duplicates() -> None:
    def entry(entry_id: str, track: str) -> dict[str, Any]:
        return {"id": entry_id, "track_id": track, "title": track, "artist": None}

    before = {"name": "Mix", "entries": [entry("1", "a"), entry("2", "b"), entry("3", "a"), entry("4", "c")]}
    after = {"name": "Mix 2", "entries": [entry("3", "a"), entry("1", "a"), entry("2", "b"), entry("5", "d")]}
    diff = revisions_playlists.playlist_diff(before, after)
    assert {"field": "name", "before": "Mix", "after": "Mix 2"} in diff["fields"]
    entries = diff["entries"]
    assert [e["id"] for e in entries["added"]] == ["5"] and [e["id"] for e in entries["removed"]] == ["4"]
    assert entries["moved"] == 1  # entry 3 moved; the fewest moves explain the new order
    assert (entries["before"], entries["after"], entries["truncated"]) == (4, 4, False)
