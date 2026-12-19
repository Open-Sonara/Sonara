"""Phase 8b: lyrics from tags, sidecar .lrc files and LRCLIB (against a mock), stored for offline use."""

from __future__ import annotations

import codecs
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from mutagen.id3 import ID3, SYLT, USLT
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, LibraryRoot, LibraryScan, Track, TrackLyrics
from sonara.providers.metadata import lrclib
from sonara.services.library import lyrics, scanner
from sonara.services.library.tags import read_metadata
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

NORTH_LRC = "[ar:Aurora Band]\n[00:00.50]Over the ridge\n[00:02.00]The sky turns green"
HARBOR_LRC = "[00:01.00]Ropes and gulls\n[00:03.00]Home again"


def record(rid: int, title: str, artist: str, *, duration: float = 4, synced: str | None = None,
           plain: str | None = None, instrumental: bool = False, album: str | None = None) -> dict[str, Any]:  # fmt: skip
    return {"id": rid, "name": title, "trackName": title, "artistName": artist, "albumName": album,
            "duration": duration, "instrumental": instrumental, "plainLyrics": plain, "syncedLyrics": synced}  # fmt: skip


class FakeLrclib:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.user_agents: set[str] = set()
        self.down = False
        self.lyricsfile: str | None = None  # served (with hasWordSync) for Northern Lights when set
        self.meanwhile: Callable[[], None] | None = None  # done once, while a lookup waits for the answer

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "lrclib.net"
        params = dict(request.url.params)
        self.calls.append((request.url.path, params))
        self.user_agents.add(request.headers.get("User-Agent", ""))
        if self.meanwhile is not None:
            todo, self.meanwhile = self.meanwhile, None
            todo()
        if self.down:
            return httpx.Response(503)
        title, artist = params.get("track_name", ""), params.get("artist_name", "")
        if request.url.path == "/api/get":
            if (title, artist) == ("Northern Lights", "Aurora Band"):
                assert params.get("duration") == "4" and params.get("album_name") == "Sky"
                body = record(11, title, artist, album="Sky", synced=NORTH_LRC,
                              plain="Over the ridge\nThe sky turns green")  # fmt: skip
                if self.lyricsfile is not None:
                    body |= {"lyricsfile": self.lyricsfile, "hasWordSync": True}
                return httpx.Response(200, json=body)
            if title == "Quiet Room":
                return httpx.Response(200, json=record(12, title, artist, instrumental=True))
            return httpx.Response(404, json={"message": "Failed to find specified track", "name": "TrackNotFound",
                                             "statusCode": 404})  # fmt: skip
        if request.url.path == "/api/search":
            if title == "Harbor Song":
                return httpx.Response(200, json=[
                    record(21, "Harbor Song (Live)", "Gulls", synced="[00:01.00]Live version"),  # another recording
                    record(22, "Harbor Song", "Gulls", duration=200, synced="[00:01.00]Far too long"),
                    record(23, "Harbor Song", "Gulls", synced=HARBOR_LRC),
                    record(24, "Harbor Song", "Gulls", plain="Plain only"),
                ])  # fmt: skip
            return httpx.Response(200, json=[])
        return httpx.Response(404)


@pytest.fixture
def fake_lrclib(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLrclib]:
    fake = FakeLrclib()
    monkeypatch.setattr(lrclib, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(lrclib, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(lrclib, "sleep", lambda _s: None)
    return fake


def build(root: Path) -> None:
    make_flac(root / "north.flac", tags={"title": "Northern Lights", "artist": "Aurora Band", "album": "Sky"})
    # LRC text stored in the plain lyrics field (common in the wild) counts as synced.
    make_flac(root / "boats.flac", tags={"title": "Paper Boats", "artist": "Kite",
                                         "lyrics": "[00:01.00]Fold the page\n[00:02.50]Set it free"})  # fmt: skip
    make_flac(
        root / "harbor.flac",
        tags={"title": "Harbor Song", "artist": "Gulls", "lyrics": "Plain words\nLine two"},
    )
    make_flac(root / "quiet.flac", tags={"title": "Quiet Room", "artist": "Hush"})
    make_flac(root / "nothing.flac", tags={"title": "Nothing Here", "artist": "Nobody"})
    side = make_mp3(root / "side.mp3", title="Sidecar Tune", artist="Moth")
    tags = ID3(side)
    tags.add(USLT(encoding=3, lang="eng", desc="", text="Embedded plain words"))
    tags.save(side)
    sidecar = codecs.BOM_UTF8 + b"[00:00.40]From the sidecar\r\n[00:01.20]Second line\r\n"
    (root / "side.lrc").write_bytes(sidecar)  # BOM and CRLF, as Windows tools write them
    sylt = make_mp3(root / "sylt.mp3", title="Timed Frames", artist="Moth")
    tags = ID3(sylt)
    tags.add(
        SYLT(encoding=3, lang="eng", format=2, type=1, desc="", text=[("First", 500), ("\nSecond", 61250)])
    )
    tags.save(sylt)


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    build(music_dir)
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def ids(db: Session) -> dict[str, Track]:
    return {t.title: t for t in db.scalars(select(Track))}


def get(api: ApiClient, track: Track) -> dict[str, Any]:
    r = api.get(f"/api/v1/tracks/{track.id}/lyrics")
    assert r.status_code == 200, r.text
    return r.json()


def test_local_lyrics_from_scan(lib: ApiClient, db: Session) -> None:
    by = ids(db)
    boats = get(lib, by["Paper Boats"])
    assert (boats["status"], boats["source"], boats["synced"]) == ("found", "embedded", True)
    assert boats["lines"] == [
        {"time_ms": 1000, "text": "Fold the page", "words": []},
        {"time_ms": 2500, "text": "Set it free", "words": []},
    ]
    assert boats["word_synced"] is False
    assert boats["plain"] == "Fold the page\nSet it free" and boats["lookup"] == "not_needed"
    side = get(lib, by["Sidecar Tune"])  # sidecar synced beats embedded plain
    assert (side["source"], side["lines"][0]) == (
        "sidecar", {"time_ms": 400, "text": "From the sidecar", "words": []})  # fmt: skip
    timed = get(lib, by["Timed Frames"])  # ID3 SYLT converted to LRC
    assert timed["lrc"] == "[00:00.50]First\n[01:01.25]Second" and timed["source"] == "embedded"
    harbor = get(lib, by["Harbor Song"])
    assert (harbor["source"], harbor["synced"], harbor["plain"], harbor["lookup"]) == (
        "embedded", False, "Plain words\nLine two", "available")  # fmt: skip
    north = get(lib, by["Northern Lights"])
    assert (north["status"], north["lines"], north["lookup"]) == ("unknown", [], "available")
    tracks = {t["title"]: t["lyrics"] for t in lib.get("/api/v1/tracks").json()["items"]}
    assert tracks == {"Paper Boats": "synced", "Sidecar Tune": "synced", "Timed Frames": "synced",
                      "Harbor Song": "available", "Northern Lights": "unknown", "Quiet Room": "unknown",
                      "Nothing Here": "unknown"}  # fmt: skip


def test_lrclib_prefetch(lib: ApiClient, db: Session, fake_lrclib: FakeLrclib) -> None:
    by = ids(db)
    assert lyrics.run_pending() == {"found": 2, "instrumental": 1, "none": 1}
    asked = {params["track_name"] for _, params in fake_lrclib.calls}
    assert asked == {
        "Northern Lights",
        "Harbor Song",
        "Quiet Room",
        "Nothing Here",
    }  # tracks with synced: never
    assert all(
        ua.startswith("Sonara/") and "github.com/Open-Sonara/Sonara" in ua for ua in fake_lrclib.user_agents
    )
    north = get(lib, by["Northern Lights"])
    # Timed by line: LRCLIB is asked again in 30 days in case someone has synced it word by word.
    assert (north["status"], north["source"], north["lookup"]) == ("found", "lrclib", "later")
    assert north["lines"][0] == {"time_ms": 500, "text": "Over the ridge", "words": []}
    retry = utcnow() + timedelta(days=30) - datetime.fromisoformat(north["next_retry_at"])
    assert abs(retry.total_seconds()) < 120
    harbor = get(
        lib, by["Harbor Song"]
    )  # LRCLIB synced beats embedded plain; the live and long ones are skipped
    assert (harbor["source"], harbor["lrc"]) == ("lrclib", HARBOR_LRC)
    quiet = get(lib, by["Quiet Room"])
    assert (quiet["status"], quiet["lookup"]) == ("instrumental", "later")
    nothing = get(lib, by["Nothing Here"])
    assert (nothing["status"], nothing["lookup"]) == ("none", "later")
    retry = utcnow() + timedelta(days=30) - datetime.fromisoformat(nothing["next_retry_at"])
    assert abs(retry.total_seconds()) < 120
    db.expire_all()
    assert {t.title: t.lyrics_status for t in db.scalars(select(Track))}["Quiet Room"] == "none"
    # Nothing is due now, and an on-demand lookup respects the retry schedule.
    calls = len(fake_lrclib.calls)
    assert lyrics.run_pending() == {}
    assert lib.post(f"/api/v1/tracks/{by['Nothing Here'].id}/lyrics/fetch").json()["status"] == "none"
    assert len(fake_lrclib.calls) == calls
    # Stored lyrics keep working with LRCLIB unreachable.
    fake_lrclib.down = True
    assert get(lib, by["Northern Lights"])["synced"] is True
    # A failed lookup is retried after a day.
    row = db.get(TrackLyrics, by["Nothing Here"].id)
    assert row is not None
    row.next_retry_at = utcnow() - timedelta(minutes=1)
    db.commit()
    failed = lib.post(f"/api/v1/tracks/{by['Nothing Here'].id}/lyrics/fetch").json()
    assert failed["status"] == "error" and "busy" in failed["error"] and failed["lookup"] == "later"
    db.expire_all()
    assert {t.title: t.lyrics_status for t in db.scalars(select(Track))}["Nothing Here"] == "unknown"


def test_a_track_deleted_while_it_is_looked_up(lib: ApiClient, db: Session, fake_lrclib: FakeLrclib) -> None:
    by = ids(db)

    def gone(title: str) -> Callable[[], None]:
        def run() -> None:
            db.execute(delete(Track).where(Track.id == by[title].id))
            db.commit()

        return run

    # Without stored lyrics, with stored lyrics (its file's), and when LRCLIB can't be reached.
    for title, down in (("Northern Lights", False), ("Harbor Song", False), ("Quiet Room", True)):
        fake_lrclib.down, fake_lrclib.meanwhile = down, gone(title)
        answer = lib.post(f"/api/v1/tracks/{by[title].id}/lyrics/fetch")
        assert (title, answer.status_code) == (title, 404)
        assert answer.json()["error"]["message"] == "Track not found."
    # The lookups in the background go on with the next track.
    fake_lrclib.down, fake_lrclib.meanwhile = False, gone("Nothing Here")
    assert lyrics.run_pending() == {}
    assert db.scalar(select(TrackLyrics).where(TrackLyrics.track_id == by["Nothing Here"].id)) is None


def test_lyrics_that_change_while_they_are_looked_up(
    lib: ApiClient, db: Session, fake_lrclib: FakeLrclib
) -> None:
    by = ids(db)
    north, harbor = by["Northern Lights"].id, by["Harbor Song"].id

    def edit(track_id: Any) -> Callable[[], None]:
        def run() -> None:
            track = db.get_one(Track, track_id, populate_existing=True)
            lyrics.save_user(
                db, track, lrc="[00:01.00]My own line", plain=None, instrumental=False, language="en"
            )
            db.commit()

        return run

    # What somebody enters meanwhile stays, whether or not the track had lyrics before.
    for track_id in (north, harbor):
        fake_lrclib.meanwhile = edit(track_id)
        answer = lib.post(f"/api/v1/tracks/{track_id}/lyrics/fetch")
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert (body["source"], body["locked"], body["lrc"]) == ("user", True, "[00:01.00]My own line")
    db.expire_all()
    assert {db.get_one(Track, t).lyrics_status for t in (north, harbor)} == {"synced"}

    # Two lookups at the same time: both are answered, with the same lyrics.
    assert lib.delete(f"/api/v1/tracks/{north}/lyrics").status_code == 200
    second: list[int] = []
    fake_lrclib.meanwhile = lambda: second.append(
        lib.post(f"/api/v1/tracks/{north}/lyrics/fetch").status_code
    )
    first = lib.post(f"/api/v1/tracks/{north}/lyrics/fetch")
    assert (first.status_code, second) == (200, [200])
    assert (first.json()["source"], first.json()["lrc"]) == ("lrclib", NORTH_LRC)

    # Lyrics that were removed meanwhile don't get in the way of what was found.
    row = db.get_one(TrackLyrics, north, populate_existing=True)
    row.next_retry_at = utcnow() - timedelta(minutes=1)
    db.commit()

    def forget() -> None:
        db.execute(delete(TrackLyrics).where(TrackLyrics.track_id == north))
        db.commit()

    fake_lrclib.meanwhile = forget
    again = lib.post(f"/api/v1/tracks/{north}/lyrics/fetch")
    assert (again.status_code, again.json()["lrc"]) == (200, NORTH_LRC)


def test_edit_offset_reset_and_permissions(
    lib: ApiClient, client: TestClient, db: Session, fake_lrclib: FakeLrclib, music_dir: Path
) -> None:
    by = ids(db)
    nothing = by["Nothing Here"].id
    bad = lib.put(f"/api/v1/tracks/{nothing}/lyrics", json={"lrc": "no timestamps here"})
    assert bad.status_code == 422 and "lrc" in bad.json()["error"]["details"]["fields"]
    assert lib.put(f"/api/v1/tracks/{nothing}/lyrics", json={}).status_code == 422
    saved = lib.put(f"/api/v1/tracks/{nothing}/lyrics", json={"lrc": "[00:01.00]Mine now", "language": "en"})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert (body["source"], body["locked"], body["plain"], body["language"]) == (
        "user",
        True,
        "Mine now",
        "en",
    )
    calls = len(fake_lrclib.calls)
    forced = lib.post(f"/api/v1/tracks/{nothing}/lyrics/fetch", params={"force": "true"}).json()
    assert forced["source"] == "user" and len(fake_lrclib.calls) == calls  # locked: never looked up
    offset = lib.put(f"/api/v1/tracks/{nothing}/lyrics/offset", json={"offset_ms": 250})
    assert offset.json()["offset_ms"] == 250
    harbor = by["Harbor Song"].id
    assert (
        lib.put(f"/api/v1/tracks/{harbor}/lyrics/offset", json={"offset_ms": 100}).status_code == 422
    )  # plain
    instrumental = lib.put(f"/api/v1/tracks/{harbor}/lyrics", json={"instrumental": True}).json()
    assert (instrumental["status"], instrumental["locked"]) == ("instrumental", True)
    # Removing a hand edit goes back to what the file has.
    reset = lib.delete(f"/api/v1/tracks/{harbor}/lyrics").json()
    assert (reset["source"], reset["plain"], reset["locked"]) == ("embedded", "Plain words\nLine two", False)
    gone = lib.delete(f"/api/v1/tracks/{nothing}/lyrics").json()
    assert (gone["status"], gone["lookup"]) == ("unknown", "available")
    # Opt-in: save fetched synced lyrics next to the audio, never overwriting.
    settings = lib.get("/api/v1/settings/lyrics").json()
    assert settings == {"lrclib_enabled": True, "prefetch": True, "write_sidecar": False, "sharing": False,
                        "provider_order": ["embedded", "sidecar", "lrclib", "lrcred", "retimed"],
                        "retimed_lyrics": "apply", "lrcred_enabled": False, "lrcred_contact": None}  # fmt: skip
    assert lib.put("/api/v1/settings/lyrics", json={**settings, "write_sidecar": True}).status_code == 200
    north = by["Northern Lights"].id
    assert lib.post(f"/api/v1/tracks/{north}/lyrics/fetch").json()["source"] == "lrclib"
    assert not (music_dir / "north.lrc").exists()  # only into libraries Sonara manages
    root = db.scalar(select(LibraryRoot))
    assert root is not None
    root.managed = True
    db.commit()
    forced = lib.post(f"/api/v1/tracks/{north}/lyrics/fetch", params={"force": "true"})
    assert forced.json()["source"] == "lrclib"
    assert (music_dir / "north.lrc").read_text(encoding="utf-8") == NORTH_LRC + "\n"
    (music_dir / "north.lrc").write_text("[00:00.10]Mine", encoding="utf-8")
    assert lib.post(f"/api/v1/tracks/{north}/lyrics/fetch", params={"force": "true"}).status_code == 200
    assert (music_dir / "north.lrc").read_text(encoding="utf-8") == "[00:00.10]Mine"  # never overwritten
    (music_dir / "north.lrc").write_text(NORTH_LRC + "\n", encoding="utf-8")
    # Rereading the file now finds the copy Sonara wrote; the source stays LRCLIB.
    db.expire_all()
    track = db.get(Track, north)
    assert track is not None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    lyrics.record_local(db, track, audio, read_metadata(music_dir / "north.flac"))
    db.commit()
    assert get(lib, by["Northern Lights"])["source"] == "lrclib"
    # Re-tagging a file without its lyrics forgets them.
    make_flac(music_dir / "boats.flac", tags={"title": "Paper Boats", "artist": "Kite"})
    boats = db.get(Track, by["Paper Boats"].id)
    assert boats is not None
    boats_audio = db.get(AudioFile, boats.primary_audio_file_id)
    assert boats_audio is not None
    lyrics.record_local(db, boats, boats_audio, read_metadata(music_dir / "boats.flac"))
    db.commit()
    assert get(lib, by["Paper Boats"])["status"] == "unknown"
    # Turned off: no lookups and the integration shows as not configured.
    assert lib.put("/api/v1/settings/lyrics", json={**settings, "lrclib_enabled": False}).status_code == 200
    assert lib.post(f"/api/v1/tracks/{nothing}/lyrics/fetch").status_code == 503
    assert get(lib, by["Nothing Here"])["lookup"] == "disabled"
    integrations = {i["id"]: i for i in lib.get("/api/v1/integrations").json()["items"]}
    assert integrations["lrclib"]["available"] is True and integrations["lrclib"]["configured"] is False
    assert lyrics.run_pending() == {"disabled": 1}
    # Listeners can read and look up lyrics, but not edit or force.
    assert lib.put("/api/v1/settings/lyrics", json=settings).status_code == 200
    assert lib.post("/api/v1/users", json={"username": "listener", "password": "listener-pass-123",
                                           "roles": ["user"]}).status_code == 201  # fmt: skip
    listener = login(client, "listener", "listener-pass-123")
    assert get(listener, by["Paper Boats"])["status"] == "unknown"
    assert listener.put(f"/api/v1/tracks/{nothing}/lyrics", json={"plain": "x"}).status_code == 403
    assert (
        listener.post(f"/api/v1/tracks/{nothing}/lyrics/fetch", params={"force": "true"}).status_code == 403
    )
    assert listener.post(f"/api/v1/tracks/{nothing}/lyrics/fetch").json()["status"] == "none"


def incremental(api: ApiClient, db: Session) -> LibraryScan:
    assert api.post("/api/v1/library/scan", json={"kind": "incremental"}).status_code == 202
    db.expire_all()
    scan_id = db.scalar(select(LibraryScan.id).where(LibraryScan.state == "queued"))
    assert scan_id is not None and scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    done = db.get(LibraryScan, scan_id)
    assert done is not None
    return done


def test_incremental_scans_pick_up_unrecorded_lyrics(lib: ApiClient, db: Session, music_dir: Path) -> None:
    by = ids(db)
    assert incremental(lib, db).files_unchanged == 7
    # Lyrics in tags that were never recorded (files scanned before lyrics existed) are read once.
    row = db.get(TrackLyrics, by["Paper Boats"].id)
    assert row is not None
    db.delete(row)
    db.commit()
    # A .lrc added next to an unchanged file is picked up.
    (music_dir / "nothing.lrc").write_bytes(b"[00:01.00]Found it later")
    assert incremental(lib, db).files_unchanged == 5
    assert get(lib, by["Paper Boats"])["source"] == "embedded"
    assert (get(lib, by["Nothing Here"])["source"], get(lib, by["Nothing Here"])["synced"]) == (
        "sidecar",
        True,
    )
    assert incremental(lib, db).files_unchanged == 7  # settled: skipped again


NORTH_WORDS = """version: '1.0'
metadata: {title: Northern Lights, artist: Aurora Band, duration_ms: 4000}
lines:
  - text: Over the ridge
    start_ms: 500
    words:
      - {text: 'Over ', start_ms: 500, end_ms: 900}
      - {text: 'the ', start_ms: 900, end_ms: 1100}
      - {text: ridge, start_ms: 1100, end_ms: 1600}
  - text: The sky turns green
    start_ms: 2000
plain: |
  Over the ridge
  The sky turns green
"""


def test_word_timings_from_lrclib(
    lib: ApiClient, db: Session, fake_lrclib: FakeLrclib, music_dir: Path
) -> None:
    by = ids(db)
    north = by["Northern Lights"].id
    assert lyrics.run_pending()["found"] == 2  # timed by line for now
    assert get(lib, by["Northern Lights"])["word_synced"] is False
    # Someone syncs it word by word on LRCLIB: Sonara notices at the next check, not before.
    fake_lrclib.lyricsfile = NORTH_WORDS
    assert lyrics.run_pending() == {}
    settings = lib.get("/api/v1/settings/lyrics").json()
    assert lib.put("/api/v1/settings/lyrics", json={**settings, "write_sidecar": True}).status_code == 200
    root = db.scalar(select(LibraryRoot))
    assert root is not None
    root.managed = True
    row = db.get(TrackLyrics, north)
    assert row is not None
    row.next_retry_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert lyrics.run_pending() == {"found": 1}
    body = get(lib, by["Northern Lights"])
    assert (body["word_synced"], body["lookup"], body["next_retry_at"]) == (True, "not_needed", None)
    assert body["lines"][0] == {
        "time_ms": 500,
        "text": "Over the ridge",
        "words": [
            {"time_ms": 500, "end_ms": 900, "text": "Over "},
            {"time_ms": 900, "end_ms": 1100, "text": "the "},
            {"time_ms": 1100, "end_ms": 1600, "text": "ridge"},
        ],
    }
    assert body["lines"][1] == {"time_ms": 2000, "text": "The sky turns green", "words": []}
    assert body["plain"] == "Over the ridge\nThe sky turns green"
    # The .lrc written next to the audio leaves the word timings out (not every player reads them)...
    sidecar = (music_dir / "north.lrc").read_text(encoding="utf-8")
    assert sidecar == "[00:00.500]Over the ridge\n[00:02.000]The sky turns green\n"
    # ...and rereading the file doesn't trade LRCLIB's word timings for that copy.
    db.expire_all()
    track = db.get(Track, north)
    assert track is not None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    lyrics.record_local(db, track, audio, read_metadata(music_dir / "north.flac"))
    db.commit()
    assert get(lib, by["Northern Lights"])["word_synced"] is True
    # A forced lookup that only finds lyrics timed by line keeps the word timings.
    fake_lrclib.lyricsfile = None
    forced = lib.post(f"/api/v1/tracks/{north}/lyrics/fetch", params={"force": "true"}).json()
    assert forced["word_synced"] is True
    # Hand-edited enhanced LRC keeps its word timings too.
    nothing = by["Nothing Here"].id
    edited = lib.put(
        f"/api/v1/tracks/{nothing}/lyrics", json={"lrc": "[00:01.00]<00:01.00>My <00:01.40>words"}
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["word_synced"] is True and edited.json()["plain"] == "My words"
