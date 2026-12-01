"""Phase 33d: lyrics sources in a configurable order, lrc.red (against a fake, keeping its terms), and a speed edit's
original lyrics retimed as an automatic choice or only a suggestion (never for covers)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AudioFeatures, LibraryScan, Track, TrackLyrics
from sonara.providers.metadata import lrclib, lrcred
from sonara.services.library import lyrics, scanner
from tests.audio import make_flac
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration

LINES = "[00:01.00]Over the ridge\n[00:03.00]The sky turns green"
WORDS = """version: '1.0'
metadata: {title: Quiet Fields, artist: Aurora Band, duration_ms: 4000}
lines:
  - text: Through quiet fields
    start_ms: 500
    words:
      - {text: 'Through ', start_ms: 500, end_ms: 900}
      - {text: 'quiet ', start_ms: 900, end_ms: 1300}
      - {text: fields, start_ms: 1300, end_ms: 1800}
plain: |
  Through quiet fields
"""
ISRC = "GBAYE2600001"


class FakeLrclib:
    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}  # track_name -> record

    def handler(self, request: httpx.Request) -> httpx.Response:
        name = dict(request.url.params).get("track_name")
        if request.url.path == "/api/get":
            found = self.records.get(str(name))
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={})
        if request.url.path == "/api/search":
            return httpx.Response(200, json=[r for n, r in self.records.items() if n.startswith(str(name))])
        return httpx.Response(404)


class FakeLrcred:
    def __init__(self) -> None:
        self.agents: list[str] = []
        self.paths: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.agents.append(request.headers.get("user-agent", ""))
        self.paths.append(request.url.path)
        if request.url.path == "/search.json":
            hits = [{"isrc": ISRC, "title": "Quiet Fields", "artist": "Aurora Band", "album": "Sky", "year": 2026,
                     "duration": 4.0}] if "Quiet Fields" in request.url.params.get("q", "") else []  # fmt: skip
            return httpx.Response(200, json={"hits": hits, "next": None})
        if request.url.path == f"/s/{ISRC}.json":
            return httpx.Response(200, json={"isrc": ISRC, "title": "Quiet Fields", "artist": "Aurora Band",
                                             "album": "Sky", "duration": 4.0, "sync": "word"})  # fmt: skip
        if request.url.path == f"/s/{ISRC}.lyricsfile.yaml":
            return httpx.Response(200, text=WORDS)
        return httpx.Response(404)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeLrclib, FakeLrcred]:
    lib_fake, red_fake = FakeLrclib(), FakeLrcred()
    monkeypatch.setattr(lrclib, "transport", httpx.MockTransport(lib_fake.handler))
    monkeypatch.setattr(lrclib, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(lrclib, "sleep", lambda _s: None)
    monkeypatch.setattr(lrcred, "transport", httpx.MockTransport(red_fake.handler))
    monkeypatch.setattr(lrcred, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(lrcred, "sleep", lambda _s: None)
    return lib_fake, red_fake


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    make_flac(music_dir / "original.flac", tags={"title": "Northern Lights", "artist": "Aurora Band"}, seconds=50.0,
              sample_rate=8000, bits=16)  # fmt: skip
    make_flac(music_dir / "edit.flac", tags={"title": "Northern Lights (Nightcore)", "artist": "Edit Channel"},
              seconds=40.0, sample_rate=8000, bits=16)  # fmt: skip
    make_flac(music_dir / "fields.flac", tags={"title": "Quiet Fields", "artist": "Aurora Band"})
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def _track(db: Session, title: str) -> Track:
    found = db.scalar(select(Track).where(Track.title == title))
    assert found is not None
    return found


def _settings(api: ApiClient, **changes: Any) -> Any:
    current = api.get("/api/v1/settings/lyrics").json()
    return api.put("/api/v1/settings/lyrics", json={**current, **changes})


def _bpm(db: Session, track: Track, bpm: float) -> None:
    audio = track.primary_audio_file
    assert audio is not None
    db.add(AudioFeatures(audio_file_id=audio.id, analyzer_version=1, status="ok", file_size=audio.size_bytes,
                         file_mtime=audio.mtime, bpm=bpm, musical_key="C", mode="major"))  # fmt: skip
    db.commit()


def test_provider_order_and_settings(
    lib: ApiClient, db: Session, fakes: tuple[FakeLrclib, FakeLrcred]
) -> None:
    lib_fake, _ = fakes
    fields = _track(db, "Quiet Fields")
    # The file's own lyrics (here typed in as a sidecar would give them) vs LRCLIB word timings.
    row = TrackLyrics(track_id=fields.id, status="found", source="sidecar", synced_lrc=LINES, plain_text=None)
    db.add(row)
    db.commit()
    lib_fake.records["Quiet Fields"] = {"id": 7, "trackName": "Quiet Fields", "artistName": "Aurora Band",
                                        "albumName": None, "duration": 4.0, "instrumental": False, "plainLyrics": None,
                                        "syncedLyrics": "[00:00.50]<00:00.50>Through <00:00.90>quiet fields",
                                        "lyricsfile": None, "hasWordSync": False}  # fmt: skip
    # By default the file's synced lyrics beat any lookup, so none is needed.
    assert lib.get(f"/api/v1/tracks/{fields.id}/lyrics").json()["lookup"] == "not_needed"
    order = [*lyrics.DEFAULT_ORDER]
    assert (
        lyrics.rank_of("embedded", 2, order)
        > lyrics.rank_of("sidecar", 2, order)
        > lyrics.rank_of("embedded", 1, order)
    )
    assert (
        lyrics.rank_of("sidecar", 1, order)
        > lyrics.rank_of("lrclib", 2, order)
        > lyrics.rank_of("retimed", 2, order)
    )
    assert lyrics.rank_of("lrcred", 0, order) < lyrics.rank_of("retimed", 1, order)  # synced beats plain

    # Settings are checked: each source once; sources left out go last; lrc.red needs a contact address.
    assert _settings(lib, provider_order=["lrclib", "lrclib"]).status_code == 422
    saved = _settings(lib, provider_order=["lrclib", "sidecar"])
    assert saved.status_code == 200
    assert saved.json()["provider_order"] == ["lrclib", "sidecar", "embedded", "lrcred", "retimed"]
    assert _settings(lib, lrcred_enabled=True).status_code == 422
    assert _settings(lib, lrcred_enabled=True, lrcred_contact="not an address").status_code == 422
    # LRCLIB first: the stored sidecar lyrics can now be improved on, and LRCLIB's word timings win.
    assert lib.get(f"/api/v1/tracks/{fields.id}/lyrics").json()["lookup"] == "available"
    fetched = lib.post(f"/api/v1/tracks/{fields.id}/lyrics/fetch").json()
    assert (fetched["source"], fetched["word_synced"]) == ("lrclib", True)


def test_lrcred_lookups_keep_its_terms(
    lib: ApiClient, db: Session, fakes: tuple[FakeLrclib, FakeLrcred]
) -> None:
    _, red_fake = fakes
    fields = _track(db, "Quiet Fields")
    # Off by default: lrc.red is never asked.
    assert lib.post(f"/api/v1/tracks/{fields.id}/lyrics/fetch").json()["status"] == "none"
    assert red_fake.paths == []
    assert _settings(lib, lrcred_enabled=True, lrcred_contact="admin@example.org").status_code == 200
    body = lib.post(f"/api/v1/tracks/{fields.id}/lyrics/fetch", params={"force": "true"}).json()
    assert (body["status"], body["source"], body["word_synced"]) == ("found", "lrcred", True)
    assert body["source_url"] == f"https://lrc.red/s/{ISRC}"  # credited and linked wherever it's shown
    assert body["lines"][0]["words"][0] == {"time_ms": 500, "end_ms": 900, "text": "Through "}
    # Every request names Sonara with a link and the server's contact address.
    assert red_fake.agents and all("github.com/Open-Sonara/Sonara" in a and "admin@example.org" in a
                                   for a in red_fake.agents)  # fmt: skip
    assert red_fake.paths == ["/search.json", f"/s/{ISRC}.json", f"/s/{ISRC}.lyricsfile.yaml"]
    # Never shareable to LRCLIB (the credit would be lost there).
    assert body["share"] in ("disabled", "unavailable")
    # The chooser lists lrc.red's lyrics with the link; retiming them by hand keeps them lrc.red's.
    listed = lib.get(f"/api/v1/tracks/{fields.id}/lyrics/candidates").json()
    assert listed["lrcred"] == "ok"
    red = next(c for c in listed["items"] if c["source"] == "lrcred")  # what's stored now: the same lyrics
    assert red["current"] and red["link"] == f"https://lrc.red/s/{ISRC}" and red["kind"] == "word_synced"
    chosen = lib.post(f"/api/v1/tracks/{fields.id}/lyrics/choose", json={
        "candidate": f"lrcred:{ISRC}", "lrc": "[00:00.70]Through quiet fields", "offset_ms": 0})  # fmt: skip
    assert chosen.status_code == 200, chosen.text
    assert (chosen.json()["source"], chosen.json()["locked"]) == ("lrcred", True)
    assert lrcred.valid_contact("admin@example.org") and not lrcred.valid_contact("admin")


def test_retimed_lyrics_suggested_or_applied(
    lib: ApiClient, db: Session, fakes: tuple[FakeLrclib, FakeLrcred]
) -> None:
    edit, original = _track(db, "Northern Lights (Nightcore)"), _track(db, "Northern Lights")
    # The original is in the library with its own synced lyrics; the edit is confirmed as made from it.
    assert lib.put(f"/api/v1/tracks/{original.id}/lyrics", json={"lrc": LINES}).status_code == 200
    assert (
        lib.put(f"/api/v1/tracks/{edit.id}/version-types", json={"types": ["nightcore"]}).status_code == 200
    )
    linked = lib.post(f"/api/v1/tracks/{edit.id}/relationships", json={"kind": "derived_from",
                                                                         "related_track_id": str(original.id)})  # fmt: skip
    assert linked.status_code == 201, linked.text
    # Both measured: the edit is 150 BPM, the original 120 (1.25 times as fast; their lengths agree).
    _bpm(db, edit, 150.0)
    _bpm(db, original, 120.0)

    # Suggest only: a lookup keeps nothing, and the chooser offers the original's lyrics with the ratio.
    assert _settings(lib, retimed_lyrics="suggest").status_code == 200
    assert lib.post(f"/api/v1/tracks/{edit.id}/lyrics/fetch").json()["status"] == "none"
    listed = lib.get(f"/api/v1/tracks/{edit.id}/lyrics/candidates").json()["items"]
    retimed = next(c for c in listed if c["id"] == "retimed:library")
    assert (retimed["source"], retimed["ratio"], retimed["ratio_basis"]) == ("retimed", 1.25, "bpm")
    assert retimed["original_track_id"] == str(original.id) and retimed["title"] == "Northern Lights"
    assert [line["time_ms"] for line in retimed["lines"]] == [800, 2400]  # 1 s and 3 s, 1.25 times sooner
    chosen = lib.post(
        f"/api/v1/tracks/{edit.id}/lyrics/choose", json={"candidate": "retimed:library", "offset_ms": 0}
    )
    assert chosen.status_code == 200 and chosen.json()["source"] == "retimed"
    assert lib.delete(f"/api/v1/tracks/{edit.id}/lyrics").status_code == 200

    # Apply: the lookup keeps them (the library's original first, no LRCLIB search needed).
    assert _settings(lib, retimed_lyrics="apply").status_code == 200
    applied = lib.post(f"/api/v1/tracks/{edit.id}/lyrics/fetch", params={"force": "true"}).json()
    assert (applied["source"], applied["lines"][0]["time_ms"]) == ("retimed", 800)

    # A measured tempo that doesn't fit the kind of edit falls back to the lengths (50 s / 40 s).
    features = db.scalar(
        select(AudioFeatures).where(AudioFeatures.audio_file_id == edit.primary_audio_file_id)
    )
    assert features is not None
    features.bpm = 75.0  # half-time detection: 0.625, not a nightcore speed
    db.commit()
    ratio = lyrics.speed_ratio(db, edit, original, "nightcore")
    assert ratio == (1.25, "duration")

    # Covers never borrow another recording's timing.
    assert lib.delete(f"/api/v1/tracks/{edit.id}/lyrics").status_code == 200
    assert (
        lib.put(f"/api/v1/tracks/{edit.id}/version-types", json={"types": ["nightcore", "cover"]}).status_code
        == 200
    )
    db.expire_all()
    assert lyrics.speed_kind(db, edit) is None
    assert not [c for c in lib.get(f"/api/v1/tracks/{edit.id}/lyrics/candidates").json()["items"]
                if c["id"].startswith("retimed")]  # fmt: skip
    assert (
        lib.post(f"/api/v1/tracks/{edit.id}/lyrics/fetch", params={"force": "true"}).json()["status"]
        == "none"
    )
