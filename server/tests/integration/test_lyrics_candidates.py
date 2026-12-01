"""Phase 32a: the lyrics a track could use (stored, the file's, LRCLIB's), and choosing one, against a mock LRCLIB."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import AudioFile, AuditLog, LibraryScan, Track, TrackLyrics
from sonara.providers.metadata import lrclib
from sonara.services.library import lyrics, scanner
from sonara.services.library.tags import read_metadata
from tests.audio import make_flac
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

SIDECAR = "[00:00.40]Over the ridge\n[00:02.10]The sky turns green"
SIGNATURE = "[00:00.50]Over the ridge\n[00:02.00]The sky turns green"
WORDS = """version: '1.0'
metadata: {title: Northern Lights, artist: Aurora Band, duration_ms: 4000}
lines:
  - text: Over the ridge
    start_ms: 600
    words:
      - {text: 'Over ', start_ms: 600, end_ms: 900}
      - {text: 'the ', start_ms: 900, end_ms: 1100}
      - {text: ridge, start_ms: 1100, end_ms: 1600}
  - text: The sky turns green
    start_ms: 2100
plain: |
  Over the ridge
  The sky turns green
"""


def record(rid: int, title: str = "Northern Lights", *, duration: float = 4, synced: str | None = None,
           plain: str | None = None, instrumental: bool = False, album: str | None = "Sky",
           extra: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    return {"id": rid, "name": title, "trackName": title, "artistName": "Aurora Band", "albumName": album,
            "duration": duration, "instrumental": instrumental, "plainLyrics": plain, "syncedLyrics": synced,
            **(extra or {})}  # fmt: skip


RECORDS = {
    11: record(11, synced=SIGNATURE, plain="Over the ridge\nThe sky turns green"),
    31: record(
        31, synced=SIGNATURE.replace("00:00.50", "00:00.60"), extra={"lyricsfile": WORDS, "hasWordSync": True}
    ),
    32: record(32, plain="Over the ridge\nThe sky turns green, plainly", album=None),
    33: record(33, "Northern Lights (Extended)", duration=200, synced="[00:01.00]Far too long"),
    34: record(34, instrumental=True),
    35: record(35),  # nothing in it: never listed
}


class FakeLrclib:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "lrclib.net"
        self.calls.append(request.url.path)
        if self.down:
            return httpx.Response(503)
        params = dict(request.url.params)
        if request.url.path == "/api/get":
            if (params.get("track_name"), params.get("artist_name")) == ("Northern Lights", "Aurora Band"):
                return httpx.Response(200, json=RECORDS[11])
            return httpx.Response(404, json={"message": "Failed to find specified track"})
        if request.url.path.startswith("/api/get/"):
            rid = int(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(200, json=RECORDS[rid]) if rid in RECORDS else httpx.Response(404)
        if request.url.path == "/api/search":
            if params.get("track_name") == "Northern Lights":
                # The signature match again, the others in an order the listing improves on
                return httpx.Response(200, json=[RECORDS[i] for i in (33, 35, 32, 34, 11, 31)])
            return httpx.Response(200, json=[])
        return httpx.Response(404)


@pytest.fixture
def fake_lrclib(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLrclib]:
    fake = FakeLrclib()
    monkeypatch.setattr(lrclib, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(lrclib, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(lrclib, "sleep", lambda _s: None)
    return fake


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    make_flac(music_dir / "north.flac", tags={"title": "Northern Lights", "artist": "Aurora Band", "album": "Sky",
                                              "lyrics": "Over the ridge\nThe sky turns green"})  # fmt: skip
    (music_dir / "north.lrc").write_text(SIDECAR, encoding="utf-8")
    make_flac(music_dir / "quiet.flac", tags={"title": "Untitled", "artist": "Nobody"})
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def track(db: Session, title: str = "Northern Lights") -> Track:
    found = db.scalar(select(Track).where(Track.title == title))
    assert found is not None
    return found


def candidates(api: ApiClient, track_id: object, **params: str) -> dict[str, Any]:
    r = api.get(f"/api/v1/tracks/{track_id}/lyrics/candidates", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def choose(api: ApiClient, track_id: object, **body: Any) -> dict[str, Any]:
    r = api.post(f"/api/v1/tracks/{track_id}/lyrics/choose", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_candidates_list_everything_without_saving(
    lib: ApiClient, db: Session, fake_lrclib: FakeLrclib
) -> None:
    north = track(db)
    before = lib.get(f"/api/v1/tracks/{north.id}/lyrics").json()
    assert (before["source"], before["lrc"]) == ("sidecar", SIDECAR)
    body = candidates(lib, north.id)
    assert body["lrclib"] == "ok" and body["lrclib_error"] is None and body["duration_ms"] == 4000
    by = {c["id"]: c for c in body["items"]}
    # What's stored first (the sidecar, listed once), then the file's tags, then LRCLIB: the signature match, a
    # matching length, the matching engine's score; the empty record is left out and record 11 appears once.
    assert [c["id"] for c in body["items"]] == ["current", "embedded", "lrclib:11", "lrclib:31", "lrclib:32",
                                                "lrclib:34", "lrclib:33"]  # fmt: skip
    current = by["current"]
    assert (current["source"], current["current"], current["kind"], current["locked"]) == (
        "sidecar",
        True,
        "synced",
        False,
    )
    assert current["lines"][0] == {"time_ms": 400, "text": "Over the ridge", "words": []}
    assert (by["embedded"]["kind"], by["embedded"]["lines"], by["embedded"]["plain"]) == (
        "plain", [], "Over the ridge\nThe sky turns green")  # fmt: skip
    signature = by["lrclib:11"]
    assert (signature["source"], signature["provider_id"], signature["signature"], signature["kind"]) == (
        "lrclib", "11", True, "synced")  # fmt: skip
    assert (signature["title"], signature["artist"], signature["album"], signature["duration_ms"]) == (
        "Northern Lights", "Aurora Band", "Sky", 4000)  # fmt: skip
    assert signature["duration_match"] is True and signature["lrc"] == SIGNATURE
    words = by["lrclib:31"]  # the Lyricsfile's word timings, as enhanced LRC
    assert (words["kind"], words["word_synced"]) == ("word_synced", True)
    assert words["lines"][0]["words"][0] == {"time_ms": 600, "end_ms": 900, "text": "Over "}
    assert by["lrclib:32"]["kind"] == "plain"
    assert (by["lrclib:34"]["kind"], by["lrclib:34"]["instrumental"], by["lrclib:34"]["lines"]) == (
        "instrumental",
        True,
        [],
    )
    assert by["lrclib:33"]["duration_match"] is False
    # Nothing was saved, and a second look comes from the cache.
    assert lib.get(f"/api/v1/tracks/{north.id}/lyrics").json() == before
    calls = len(fake_lrclib.calls)
    assert [c["id"] for c in candidates(lib, north.id)["items"]] == [c["id"] for c in body["items"]]
    assert len(fake_lrclib.calls) == calls
    candidates(lib, north.id, refresh="true")  # asks again
    assert fake_lrclib.calls[calls:] == ["/api/get", "/api/search"]
    # A track with no lyrics anywhere.
    assert candidates(lib, track(db, "Untitled").id) | {"track_id": None} == {
        "track_id": None, "duration_ms": 4000, "items": [], "lrclib": "ok", "lrclib_error": None, "lrcred": "disabled",
        "lrcred_error": None}  # fmt: skip


def test_candidates_permissions_lrclib_off_and_down(
    lib: ApiClient, client: TestClient, db: Session, fake_lrclib: FakeLrclib
) -> None:
    north = track(db)
    settings = lib.get("/api/v1/settings/lyrics").json()
    assert lib.put("/api/v1/settings/lyrics", json={**settings, "lrclib_enabled": False}).status_code == 200
    off = candidates(lib, north.id)
    assert off["lrclib"] == "disabled" and [c["id"] for c in off["items"]] == ["current", "embedded"]
    assert fake_lrclib.calls == []
    # Choosing an LRCLIB record that isn't cached needs LRCLIB.
    r = lib.post(f"/api/v1/tracks/{north.id}/lyrics/choose", json={"candidate": "lrclib:11"})
    assert r.status_code == 503
    assert lib.put("/api/v1/settings/lyrics", json=settings).status_code == 200
    fake_lrclib.down = True
    down = candidates(lib, north.id)
    assert down["lrclib"] == "unavailable" and "busy" in down["lrclib_error"]
    assert [c["id"] for c in down["items"]] == ["current", "embedded"]
    # Listing and choosing are for people who edit metadata.
    assert lib.post("/api/v1/users", json={"username": "listener", "password": "listener-pass-123",
                                           "roles": ["user"]}).status_code == 201  # fmt: skip
    listener = login(client, "listener", "listener-pass-123")
    assert listener.get(f"/api/v1/tracks/{north.id}/lyrics/candidates").status_code == 403
    assert (
        listener.post(f"/api/v1/tracks/{north.id}/lyrics/choose", json={"candidate": "current"}).status_code
        == 403
    )


def test_choose_keeps_the_source_locks_and_sharing_rules(
    lib: ApiClient, db: Session, fake_lrclib: FakeLrclib, music_dir: Path
) -> None:
    north = track(db)
    settings = lib.get("/api/v1/settings/lyrics").json()
    assert lib.put("/api/v1/settings/lyrics", json={**settings, "sharing": True}).status_code == 200
    candidates(lib, north.id)
    calls = len(fake_lrclib.calls)

    # LRCLIB's lyrics as they are, with a timing offset: still LRCLIB's (reportable, never shared back), locked.
    chosen = choose(lib, north.id, candidate="lrclib:11", offset_ms=-120)
    assert (chosen["source"], chosen["lrc"], chosen["offset_ms"], chosen["locked"]) == (
        "lrclib",
        SIGNATURE,
        -120,
        True,
    )
    assert (chosen["share"], chosen["share_reason"], chosen["can_report"]) == (
        "unavailable", "These lyrics came from LRCLIB.", True)  # fmt: skip
    assert (chosen["plain"], chosen["lookup"]) == ("Over the ridge\nThe sky turns green", "not_needed")
    assert len(fake_lrclib.calls) == calls  # from the cache
    row = db.get(TrackLyrics, north.id)
    assert row is not None and row.provider_id == "11"
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "lyrics.choose")).one()
    assert entry.details == {"candidate": "lrclib:11", "source": "lrclib", "kind": "synced", "retimed": False,
                             "stored_source": "lrclib", "offset_ms": -120, "synced": True}  # fmt: skip
    # Lookups and rescans leave a choice alone.
    assert (
        lib.post(f"/api/v1/tracks/{north.id}/lyrics/fetch", params={"force": "true"}).json()["lrc"]
        == SIGNATURE
    )
    assert len(fake_lrclib.calls) == calls
    db.expire_all()
    fresh = db.get(Track, north.id)
    assert fresh is not None
    audio = db.get(AudioFile, fresh.primary_audio_file_id)
    assert audio is not None
    lyrics.record_local(db, fresh, audio, read_metadata(music_dir / "north.flac"))
    db.commit()
    assert lib.get(f"/api/v1/tracks/{north.id}/lyrics").json()["source"] == "lrclib"
    # The current lyrics are listed with the record's details.
    listed = candidates(lib, north.id)["items"]
    assert (listed[0]["id"], listed[0]["source"], listed[0]["offset_ms"], listed[0]["locked"]) == (
        "current",
        "lrclib",
        -120,
        True,
    )
    assert listed[0]["title"] == "Northern Lights" and "lrclib:11" not in [c["id"] for c in listed]

    # Retimed by hand: a hand edit, which can be shared (and the offset sent replaces the old one).
    retimed = SIGNATURE.replace("00:02.00", "00:02.25")
    edited = choose(lib, north.id, candidate="lrclib:11", lrc=retimed, offset_ms=0)
    assert (edited["source"], edited["lrc"], edited["offset_ms"], edited["share"], edited["can_report"]) == (
        "user", retimed, 0, "available", False)  # fmt: skip
    assert edited["plain"] == "Over the ridge\nThe sky turns green"
    # The same text sent back unchanged is still the record's (word timings compared too).
    same = choose(lib, north.id, candidate="lrclib:31", lrc=listed_lrc(lib, north.id, "lrclib:31"))
    assert (same["source"], same["word_synced"]) == ("lrclib", True)

    # The file's plain lyrics, an instrumental record, and the stored lyrics with a new offset.
    plain = choose(lib, north.id, candidate="embedded")
    assert (plain["source"], plain["synced"], plain["plain"], plain["locked"], plain["offset_ms"]) == (
        "embedded", False, "Over the ridge\nThe sky turns green", True, 0)  # fmt: skip
    quiet = choose(lib, north.id, candidate="lrclib:34")
    assert (quiet["status"], quiet["source"], quiet["locked"]) == ("instrumental", "lrclib", True)
    synced = choose(lib, north.id, candidate="sidecar", offset_ms=80)
    assert (synced["source"], synced["offset_ms"]) == ("sidecar", 80)
    again = choose(lib, north.id, candidate="current", offset_ms=150)
    assert (again["source"], again["lrc"], again["offset_ms"]) == ("sidecar", SIDECAR, 150)
    # A plain candidate synced in the editor is a hand edit.
    synced_plain = choose(
        lib, north.id, candidate="embedded", lrc="[00:00.30]Over the ridge\n[00:02.00]The sky turns green"
    )
    assert (synced_plain["source"], synced_plain["synced"]) == ("user", True)

    # Without the cache, LRCLIB is asked for the record by its id.
    get_redis().flushall()
    by_id = choose(lib, north.id, candidate="lrclib:32")
    assert (by_id["source"], by_id["plain"]) == ("lrclib", "Over the ridge\nThe sky turns green, plainly")
    assert fake_lrclib.calls[-1] == "/api/get/32"
    missing = lib.post(f"/api/v1/tracks/{north.id}/lyrics/choose", json={"candidate": "lrclib:999"})
    assert missing.status_code == 404
    assert (
        lib.post(f"/api/v1/tracks/{north.id}/lyrics/choose", json={"candidate": "musixmatch:1"}).status_code
        == 422
    )
    bad = lib.post(
        f"/api/v1/tracks/{north.id}/lyrics/choose", json={"candidate": "current", "lrc": "no stamps"}
    )
    assert bad.status_code == 422

    # Reset goes back to the file and unlocks.
    reset = lib.delete(f"/api/v1/tracks/{north.id}/lyrics").json()
    assert (reset["source"], reset["locked"]) == ("sidecar", False)
    assert (
        db.scalars(select(AuditLog.action).where(AuditLog.action == "lyrics.choose")).all()
        == ["lyrics.choose"] * 9
    )


def listed_lrc(api: ApiClient, track_id: object, candidate_id: str) -> str:
    """A candidate's lyrics as the listing shows them (a Lyricsfile turned into enhanced LRC)."""
    items = {c["id"]: c for c in candidates(api, track_id)["items"]}
    return str(items[candidate_id]["lrc"])
