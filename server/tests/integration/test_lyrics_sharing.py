"""Phase 28c: sharing lyrics with LRCLIB (and reporting wrong ones), against a mock LRCLIB."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan, LyricsContribution, Track, TrackLyrics
from sonara.providers.metadata import lrclib
from sonara.services.library import lyrics_sharing, lyricsfile, scanner
from tests.audio import make_flac
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

PREFIX = "VXMwW2qPfW2gkCNSl1i708NJkDghtAyU"
EASY = "00" + "FF" * 31  # the first byte must be zero: a few hundred tries
WORDS = "[00:01.00]<00:01.00>Fold <00:01.40>the <00:01.70>page<00:02.10>\n[00:03.00]Set it free"


class FakeLrclib:
    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []
        self.flags: list[dict[str, Any]] = []
        self.tokens: list[str] = []
        self.reject = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "lrclib.net" and request.method == "POST"
        assert request.headers["User-Agent"].startswith("Sonara/")
        if request.url.path == "/api/request-challenge":
            return httpx.Response(200, json={"prefix": PREFIX, "target": EASY})
        token = request.headers.get("X-Publish-Token", "")
        prefix, _, nonce = token.partition(":")
        assert prefix == PREFIX and hashlib.sha256((prefix + nonce).encode()).digest() <= bytes.fromhex(EASY)
        self.tokens.append(token)
        if self.reject:
            return httpx.Response(
                400, json={"message": "The provided publish token is incorrect", "statusCode": 400}
            )
        body = json.loads(request.content)
        (self.published if request.url.path == "/api/publish" else self.flags).append(body)
        return httpx.Response(201)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLrclib]:
    fake = FakeLrclib()
    monkeypatch.setattr(lrclib, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(lrclib, "MIN_INTERVAL_MS", 0)
    return fake


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    make_flac(
        music_dir / "boats.flac",
        tags={"title": "Paper Boats", "artist": "Kite", "album": "Harbor", "lyrics": WORDS},
    )
    make_flac(music_dir / "north.flac", tags={"title": "Northern Lights", "artist": "Aurora Band"})
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def track(db: Session, title: str) -> Track:
    found = db.scalar(select(Track).where(Track.title == title))
    assert found is not None
    return found


def test_share_word_synced_lyrics(
    lib: ApiClient, db: Session, fake: FakeLrclib, dispatched: list[Any]
) -> None:
    boats = track(db, "Paper Boats")
    url = f"/api/v1/tracks/{boats.id}/lyrics"
    assert lib.get(url).json()["share"] == "disabled"  # off by default
    assert lib.post(url + "/share").status_code == 503
    settings = lib.get("/api/v1/settings/lyrics").json()
    assert settings["sharing"] is False
    assert lib.put("/api/v1/settings/lyrics", json={**settings, "sharing": True}).status_code == 200
    body = lib.get(url).json()
    assert (body["share"], body["share_reason"], body["can_report"]) == ("available", None, False)
    # Shift the lyrics a little: what's shared is what people see.
    assert lib.put(url + "/offset", json={"offset_ms": 100}).status_code == 200
    r = lib.post(url + "/share")
    assert r.status_code == 202, r.text
    shared = r.json()
    assert (shared["kind"], shared["status"], shared["word_synced"]) == ("publish", "queued", True)
    assert ("lyrics.contribute", {"contribution_id": shared["id"]}) in dispatched
    assert lyrics_sharing.run(shared["id"]) == "sent"
    (sent,) = fake.published
    assert (sent["trackName"], sent["artistName"], sent["albumName"]) == ("Paper Boats", "Kite", "Harbor")
    assert isinstance(sent["duration"], int) and sent["duration"] > 0
    assert "plainLyrics" not in sent and "syncedLyrics" not in sent
    document = lyricsfile.parse(sent["lyricsfile"])
    assert document.word_synced and document.lines[0].text == "Fold the page"
    assert [(w.text, w.start_ms, w.end_ms) for w in document.lines[0].words] == [
        ("Fold ", 1100, 1500), ("the ", 1500, 1800), ("page", 1800, 2200)]  # fmt: skip
    assert document.lines[1].start_ms == 3100 and document.plain == "Fold the page\nSet it free\n"
    listed = lib.get(url + "/contributions").json()["items"]
    assert [(c["kind"], c["status"]) for c in listed] == [("publish", "sent")]
    # The same lyrics aren't sent twice.
    assert lib.post(url + "/share").status_code == 409


def test_failures_permissions_and_reports(
    lib: ApiClient, client: TestClient, db: Session, fake: FakeLrclib
) -> None:
    settings = lib.get("/api/v1/settings/lyrics").json()
    assert lib.put("/api/v1/settings/lyrics", json={**settings, "sharing": True}).status_code == 200
    boats, north = track(db, "Paper Boats"), track(db, "Northern Lights")
    # LRCLIB refuses: the contribution fails with its message, and can be tried again.
    fake.reject = True
    failed = lib.post(f"/api/v1/tracks/{boats.id}/lyrics/share").json()
    assert lyrics_sharing.run(failed["id"]) == "failed"
    db.expire_all()
    row = db.get(LyricsContribution, failed["id"])
    assert row is not None and row.message is not None and "publish token is incorrect" in row.message
    fake.reject = False
    assert lib.post(f"/api/v1/tracks/{boats.id}/lyrics/share").status_code == 202
    # Nothing to share for a track without lyrics; lyrics from LRCLIB can only be reported.
    assert lib.get(f"/api/v1/tracks/{north.id}/lyrics").json()["share"] == "unavailable"
    assert lib.post(f"/api/v1/tracks/{north.id}/lyrics/share").status_code == 422
    db.add(TrackLyrics(track_id=north.id, status="found", source="lrclib", provider_id="3396226",
                       synced_lrc="[00:01.00]Over the ridge", plain_text="Over the ridge"))  # fmt: skip
    db.commit()
    body = lib.get(f"/api/v1/tracks/{north.id}/lyrics").json()
    assert (body["share"], body["share_reason"], body["can_report"]) == (
        "unavailable",
        "These lyrics came from LRCLIB.",
        True,
    )
    assert lib.post(f"/api/v1/tracks/{boats.id}/lyrics/report", json={}).status_code == 422  # not from LRCLIB
    reported = lib.post(f"/api/v1/tracks/{north.id}/lyrics/report", json={"reason": "Wrong song"})
    assert reported.status_code == 202, reported.text
    assert lyrics_sharing.run(reported.json()["id"]) == "sent"
    assert fake.flags == [{"trackId": 3396226, "content": "Wrong song"}]
    # Listeners don't have lyrics.share.
    assert lib.post("/api/v1/users", json={"username": "listener", "password": "listener-pass-123",
                                           "roles": ["user"]}).status_code == 201  # fmt: skip
    listener = login(client, "listener", "listener-pass-123")
    assert listener.get(f"/api/v1/tracks/{boats.id}/lyrics").json()["share"] == "not_allowed"
    assert listener.post(f"/api/v1/tracks/{boats.id}/lyrics/share").status_code == 403
    assert listener.get(f"/api/v1/tracks/{boats.id}/lyrics/contributions").status_code == 403


def test_lyrics_timed_by_line_go_as_classic_lrc(lib: ApiClient, db: Session, fake: FakeLrclib) -> None:
    settings = lib.get("/api/v1/settings/lyrics").json()
    assert lib.put("/api/v1/settings/lyrics", json={**settings, "sharing": True}).status_code == 200
    north = track(db, "Northern Lights")
    lrc = "[00:01.00]Over the ridge\n[00:02.50]Green sky"
    saved = lib.put(f"/api/v1/tracks/{north.id}/lyrics", json={"lrc": lrc})
    assert saved.status_code == 200 and saved.json()["share"] == "available"
    shared = lib.post(f"/api/v1/tracks/{north.id}/lyrics/share").json()
    assert shared["word_synced"] is False
    assert lyrics_sharing.run(shared["id"]) == "sent"
    (sent,) = fake.published
    assert sent["syncedLyrics"] == lrc
    assert sent["plainLyrics"] == "Over the ridge\nGreen sky" and "lyricsfile" not in sent
