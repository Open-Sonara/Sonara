"""Speed edits (nightcore, slowed…) get their original's LRCLIB lyrics, retimed to the edit (against a mock)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan, Track
from sonara.providers.metadata import lrclib
from sonara.services.library import lyrics, scanner
from tests.audio import make_flac
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration

ORIGINAL = "[00:00.50]<00:00.50>Over <00:01.00>the <00:01.50>ridge\n[00:02.00]The sky turns green"


def record(rid: int, title: str, duration: float, synced: str | None) -> dict[str, Any]:
    return {"id": rid, "trackName": title, "artistName": "Aurora Band", "albumName": "Sky", "duration": duration,
            "instrumental": False, "plainLyrics": None, "syncedLyrics": synced}  # fmt: skip


class FakeLrclib:
    def __init__(self) -> None:
        self.own: dict[str, Any] | None = None  # the edit's own record, once someone publishes one

    def handler(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        if request.url.path == "/api/get":
            if self.own is not None and params.get("track_name") == "Northern Lights (Nightcore)":
                return httpx.Response(200, json=self.own)
            return httpx.Response(404, json={"message": "Failed to find specified track"})
        if request.url.path == "/api/search":
            if params.get("track_name") == "Northern Lights" and params.get("artist_name") == "Aurora Band":
                return httpx.Response(200, json=[
                    record(1, "Northern Lights (Sped Up)", 30.0, "[00:00.10]Another edit"),  # another version: skipped
                    record(2, "Northern Lights", 90.0, "[00:00.10]Far too long"),  # 2.25 times: not a nightcore speed
                    record(3, "Northern Lights", 50.0, ORIGINAL),  # 1.25 times as long as the 40 s edit
                ])  # fmt: skip
            return httpx.Response(200, json=[])
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLrclib]:
    fake = FakeLrclib()
    monkeypatch.setattr(lrclib, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(lrclib, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(lrclib, "sleep", lambda _s: None)
    return fake


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    make_flac(
        music_dir / "edit.flac",
        tags={"title": "Northern Lights (Nightcore)", "artist": "Aurora Band"},
        seconds=40.0,
        sample_rate=8000,
        bits=16,
    )
    make_flac(music_dir / "plain.flac", tags={"title": "Quiet Fields", "artist": "Aurora Band"})
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def test_speed_edit_gets_the_original_retimed(lib: ApiClient, db: Session, fake: FakeLrclib) -> None:
    edit = db.scalar(select(Track).where(Track.title == "Northern Lights (Nightcore)"))
    assert edit is not None and lyrics.speed_edit(edit) == "nightcore"
    r = lib.post(f"/api/v1/tracks/{edit.id}/lyrics/fetch")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["source"], body["word_synced"], body["lookup"]) == (
        "found",
        "lrclib_original",
        True,
        "later",
    )
    # 1.25 times faster: every time divided by 1.25.
    assert [(line["time_ms"], line["text"]) for line in body["lines"]] == [
        (400, "Over the ridge"),
        (1600, "The sky turns green"),
    ]
    assert [(w["time_ms"], w["end_ms"]) for w in body["lines"][0]["words"]] == [
        (400, 800),
        (800, 1200),
        (1200, None),
    ]
    # Not a speed edit: nothing borrowed.
    plain = db.scalar(select(Track).where(Track.title == "Quiet Fields"))
    assert plain is not None and lyrics.speed_edit(plain) is None
    assert lib.post(f"/api/v1/tracks/{plain.id}/lyrics/fetch").json()["status"] == "none"
    # Once LRCLIB has the edit's own lyrics, they win at the next check.
    fake.own = record(
        9, "Northern Lights (Nightcore)", 40.0, "[00:00.40]Over the ridge\n[00:01.60]The sky turns green"
    )
    forced = lib.post(f"/api/v1/tracks/{edit.id}/lyrics/fetch", params={"force": "true"}).json()
    assert (forced["source"], forced["lines"][0]["time_ms"]) == ("lrclib", 400)


def test_retime() -> None:
    assert (
        lyrics.retime("[00:10.00]<00:10.00>a <00:12.50>b<00:15.00>", 1.25)
        == "[00:08.000]<00:08.000>a <00:10.000>b<00:12.000>"
    )
    assert lyrics.retime("[00:01.00]slow", 0.8) == "[00:01.250]slow"
