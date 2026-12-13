"""Phase 20: the compilation importer — sources, chapters, detection, virtual tracks, splitting, links."""

from __future__ import annotations

import shutil
import uuid
import zlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    Album,
    AudioFile,
    CompilationImport,
    CompilationSource,
    LibraryScan,
    ListeningEvent,
    RecordingFingerprint,
    Track,
    TrackRecognition,
    User,
    VirtualTrack,
)
from sonara.services import notifications
from sonara.services.compilations import placement
from sonara.services.compilations import service as compilations
from sonara.services.library import catalog, scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.fakes import FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration
TRACKLIST = """Best of Night Drive - 2 Hour Compilation
00:00 - Opening Track
00:30 Neon Coast - Second Track
01:15 - Third Track
"""


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    mixes = music_dir / "Mixes"
    managed = music_dir / "Managed"
    make_mp3(mixes / "mix.mp3", title="Night Drive Mix", artist="DJ Someone", album="Mixes", seconds=120)
    make_mp3(mixes / "concert.mp3", title="Live Concert", artist="Band", album="Live", seconds=90)
    (mixes / "concert.cue").write_text('PERFORMER "Band"\nFILE "concert.mp3" MP3\n  TRACK 01 AUDIO\n    TITLE "Intro"\n'
                                       '    INDEX 01 00:00:00\n  TRACK 02 AUDIO\n    TITLE "Hit"\n    INDEX 01 00:40:00\n',
                                       encoding="utf-8")  # fmt: skip
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "Mixes", "path": str(mixes)}).status_code == 201
    assert admin.post("/api/v1/library/roots", json={"name": "Managed", "path": str(managed), "managed": True,
                                                     "create": True}).status_code == 201  # fmt: skip
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    return {"admin": admin, "tracks": tracks, "managed": managed, "mixes": mixes}


def test_chapters_from_tracklists_cue_detection_and_editing(
    lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = lib["admin"]
    created = admin.post("/api/v1/compilations", json={"track_id": lib["tracks"]["Night Drive Mix"]["id"]})
    assert created.status_code == 201, created.text
    comp = created.json()
    assert comp["status"] == "draft" and comp["source"]["duration_ms"] and comp["chapters"] == []
    assert comp["album"] == "Night Drive Mix" and comp["album_artist"] == "DJ Someone"

    parsed = admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST}).json()
    chapters = parsed["compilation"]["chapters"]
    assert [(c["title"], c["artist"], c["start_ms"]) for c in chapters] == [
        ("Opening Track", None, 0), ("Second Track", "Neon Coast", 30_000), ("Third Track", None, 75_000)]  # fmt: skip
    assert chapters[-1]["end_ms"] == comp["source"]["duration_ms"]  # the last one ends with the recording
    assert parsed["compilation"]["chapter_origin"] == "tracklist"
    assert (
        admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": "no times"}).status_code == 422
    )

    # The editor saves all chapters at once; overlaps and spans past the end are refused.
    edited = [{**c} for c in chapters]
    edited[0]["excluded"] = True  # an intro
    edited[1]["title"] = "Second Track (Edit)"
    saved = admin.put(f"/api/v1/compilations/{comp['id']}/chapters", json={"chapters": edited})
    assert saved.status_code == 200 and saved.json()["compilation"]["chapters"][0]["excluded"] is True
    overlap = [{**edited[0], "end_ms": 40_000}, edited[1]]
    bad = admin.put(f"/api/v1/compilations/{comp['id']}/chapters", json={"chapters": overlap})
    assert bad.status_code == 422 and "chapters.1.start_ms" in bad.json()["error"]["details"]["fields"]
    late = [{"start_ms": 0, "end_ms": 10_000_000, "title": "Too long"}]
    assert (
        admin.put(f"/api/v1/compilations/{comp['id']}/chapters", json={"chapters": late}).status_code == 422
    )

    # Without timestamps: silences (uncertain) or an album's lengths.
    monkeypatch.setattr(compilations, "silences", lambda path, **kw: [(29_000, 31_000), (74_000, 76_000)])
    detected = admin.post(f"/api/v1/compilations/{comp['id']}/detect", json={"method": "silence"}).json()
    assert [c["start_ms"] for c in detected["compilation"]["chapters"]] == [0, 30_000, 75_000]
    assert all(c["uncertain"] for c in detected["compilation"]["chapters"])
    by_length = admin.post(f"/api/v1/compilations/{comp['id']}/detect",
                           json={"method": "durations", "durations_ms": [60_000, 60_000]}).json()  # fmt: skip
    assert [c["end_ms"] for c in by_length["compilation"]["chapters"]] == [60_000, 120_000] or by_length[
        "warnings"
    ]
    # Boundaries worked out from lengths are guesses too.
    assert all(c["uncertain"] for c in by_length["compilation"]["chapters"])
    assert by_length["compilation"]["chapter_origin"] == "durations"

    # Transitions and acoustic changes (local analysis of the decoded audio): uncertain, and a continuous mix is
    # reported as one whose songs blend together.
    from sonara.services.compilations import transitions

    monkeypatch.setattr(compilations, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(transitions, "analyze",
                        lambda path, min_gap_s: transitions.Result([40_000, 80_000], at_pause=0, frames=240))  # fmt: skip
    found = admin.post(f"/api/v1/compilations/{comp['id']}/detect", json={"method": "transitions",
                                                                          "min_length_s": 30})  # fmt: skip
    assert found.status_code == 200, found.text
    body = found.json()
    assert [c["start_ms"] for c in body["compilation"]["chapters"]] == [0, 40_000, 80_000]
    assert all(c["uncertain"] for c in body["compilation"]["chapters"])
    assert body["compilation"]["chapter_origin"] == "transitions"
    assert any("continuous mix" in w for w in body["warnings"])
    monkeypatch.setattr(transitions, "analyze", lambda path, min_gap_s: transitions.Result([], 0, 240))
    nothing = admin.post(f"/api/v1/compilations/{comp['id']}/detect", json={"method": "transitions"}).json()
    assert "No clear transitions" in nothing["warnings"][0]
    monkeypatch.setattr(compilations, "ffmpeg", lambda: None)
    assert admin.post(f"/api/v1/compilations/{comp['id']}/detect",
                      json={"method": "transitions"}).status_code == 503  # fmt: skip

    # An album tracklist with lengths ("1. Title 3:42"): worked out, or chosen explicitly.
    lengths = admin.post(f"/api/v1/compilations/{comp['id']}/parse",
                         json={"text": "1. Intro 0:30\n2. Neon Coast - Drive 0:50\n3. Outro 0:40"}).json()  # fmt: skip
    assert lengths["times"] == "lengths" and any("track lengths" in w for w in lengths["warnings"])
    assert [(c["start_ms"], c["end_ms"], c["artist"]) for c in lengths["compilation"]["chapters"]] == [
        (0, 30_000, None), (30_000, 80_000, "Neon Coast"), (80_000, comp["source"]["duration_ms"], None)]  # fmt: skip
    starts = admin.post(f"/api/v1/compilations/{comp['id']}/parse",
                        json={"text": "1. Intro 0:30\n2. Drive 0:50", "times": "starts"}).json()  # fmt: skip
    assert starts["times"] == "starts" and [c["start_ms"] for c in starts["compilation"]["chapters"]] == [
        30_000,
        50_000,
    ]

    # A CUE sheet next to the file is read when the import starts.
    concert = admin.post(
        "/api/v1/compilations", json={"track_id": lib["tracks"]["Live Concert"]["id"]}
    ).json()
    assert concert["chapter_origin"] == "cue" and concert["source"]["has"]["cue"] is True
    assert [(c["title"], c["artist"], c["start_ms"]) for c in concert["chapters"]] == [("Intro", "Band", 0),
                                                                                      ("Hit", "Band", 40_000)]  # fmt: skip
    assert admin.delete(f"/api/v1/compilations/{concert['id']}").status_code == 204


def test_virtual_tracks(lib: dict[str, Any], db: Session, dispatched: list[Any]) -> None:
    admin: ApiClient = lib["admin"]
    mix = lib["tracks"]["Night Drive Mix"]
    comp = admin.post("/api/v1/compilations", json={"track_id": mix["id"], "name": "Night Drive"}).json()
    admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
    assert (
        admin.post(
            f"/api/v1/compilations/{comp['id']}/process", json={"mode": "virtual", "original": "archive"}
        ).status_code
        == 422
    )
    started = admin.post(f"/api/v1/compilations/{comp['id']}/process", json={"mode": "virtual"})
    assert started.status_code == 202 and started.json()["status"] == "processing"
    assert ("compilations.process", {"import_id": comp["id"]}) in dispatched
    assert compilations.run(uuid.UUID(comp["id"])) == "completed"

    done = admin.get(f"/api/v1/compilations/{comp['id']}").json()
    assert (
        done["status"] == "completed"
        and done["report"]["created"] == 3
        and done["report"]["original"] == "kept"
    )
    entries = admin.get(f"/api/v1/playlists/{done['playlist_id']}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Opening Track", "Second Track", "Third Track"]
    second = entries[1]["track"]
    assert second["segment"]["source_track_id"] == mix["id"] and second["segment"]["start_ms"] == 30_000
    assert second["segment"]["source_title"] == mix["title"] and second["format"] is None
    # A chapter's artist comes from its tracklist line; the mix's artist (the DJ) is the album artist, not the
    # artist of songs nobody named.
    assert second["artists"][0]["name"] == "Neon Coast"
    assert entries[0]["track"]["artists"][0]["name"] == compilations.UNKNOWN_ARTIST
    assert done["report"]["unidentified"] == 2
    assert second["duration_ms"] == 45_000 and second["album"]["title"] == "Night Drive Mix"
    album = db.scalar(
        select(Album).where(Album.title == "Night Drive Mix", Album.id == uuid.UUID(second["album"]["id"]))
    )
    assert album is not None and album.album_artist.name == "DJ Someone"  # all parts stay one album
    # Playing a part as its own stream cuts it with FFmpeg; without FFmpeg players use the original with offsets.
    stream = admin.get(f"/api/v1/tracks/{second['id']}/stream")
    if compilations.ffmpeg() is None:
        assert stream.status_code == 503 and "FFmpeg" in stream.json()["error"]["message"]
    else:
        assert (
            stream.status_code == 200
            and stream.headers["content-type"].startswith("audio/")
            and stream.content
        )
        from sonara.services.library import transcode

        shutil.rmtree(transcode.cache_dir() / "segments", ignore_errors=True)  # other tests count the cache
    assert admin.get(f"/api/v1/tracks/{second['id']}/stream-info").json()["reason"] == "segment"
    # Deleting the import record keeps the tracks unless asked to remove the virtual ones (they own no file).
    other = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
    # "Every song is by the album artist" (an album in one file): songs without an artist are the DJ's.
    patched = admin.patch(
        f"/api/v1/compilations/{other['id']}", json={"album": "Late Set", "same_artist": True}
    )
    assert patched.json()["same_artist"] is True
    admin.post(f"/api/v1/compilations/{other['id']}/parse", json={"text": TRACKLIST})
    admin.post(
        f"/api/v1/compilations/{other['id']}/process", json={"mode": "virtual", "create_playlist": False}
    )
    compilations.run(uuid.UUID(other["id"]))
    made = [c["track_id"] for c in admin.get(f"/api/v1/compilations/{other['id']}").json()["chapters"]]
    first = db.get(Track, uuid.UUID(made[0]))
    assert first is not None and first.primary_artists[0].name == "DJ Someone"
    assert admin.delete(f"/api/v1/compilations/{comp['id']}").status_code == 204
    assert db.get(VirtualTrack, uuid.UUID(second["id"])) is not None
    # Phase 41: a play of a part removed with the import keeps its title and artist (Time Machine reads them)
    from tests.timemachine_helpers import Play, seed_events

    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    [played] = seed_events(db, owner, [Play(utcnow() - timedelta(days=1), first)])
    part_title = first.title
    assert (
        admin.delete(
            f"/api/v1/compilations/{other['id']}", params={"remove_virtual_tracks": "true"}
        ).status_code
        == 204
    )
    db.expire_all()
    assert all(db.get(Track, uuid.UUID(t)) is None for t in made)
    event = db.get(ListeningEvent, played)
    assert event is not None and event.track_id is None
    assert (event.title_snapshot, event.artist_snapshot) == (part_title, "DJ Someone")
    # The album made for those parts went with them; the source's album stays.
    assert db.scalar(select(Album).where(Album.title == "Late Set")) is None
    assert db.scalar(select(Album).where(Album.title == "Night Drive Mix")) is not None
    # The original stays a track of its own; parts are not "orphans" and follow its availability.
    catalog.prune_orphans(db)
    db.commit()
    assert db.get(Track, uuid.UUID(second["id"])) is not None
    audio = db.scalar(select(AudioFile).join(Track, Track.primary_audio_file_id == AudioFile.id)
                      .where(Track.id == uuid.UUID(mix["id"])))  # fmt: skip
    assert audio is not None
    audio.status = "missing"
    db.flush()
    catalog.refresh_availability(db, [uuid.UUID(mix["id"])])
    db.commit()
    db.expire_all()
    assert db.get(Track, uuid.UUID(second["id"])).available is False  # type: ignore[union-attr]


def test_split_into_files(
    lib: dict[str, Any], db: Session, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = lib["admin"]
    mix = lib["tracks"]["Night Drive Mix"]
    comp = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
    admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
    monkeypatch.setattr(compilations, "ffmpeg", lambda: None)
    assert admin.post(f"/api/v1/compilations/{comp['id']}/process", json={"mode": "split"}).status_code == 503

    # Pretend FFmpeg cuts the parts. The third one has the fingerprint of the concert already in the library.
    prints = np.random.default_rng(3).integers(0, 2**32, size=400, dtype=np.uint64).astype(np.uint32)
    concert_id = uuid.UUID(lib["tracks"]["Live Concert"]["id"])
    db.add(RecordingFingerprint(fingerprint=prints.astype("<u4").tobytes(), duration_s=45.0, file_sha256=b"\x00" * 32,
                                track_id=concert_id))  # fmt: skip
    db.commit()

    def extract(source: Path, target: Path, start_ms: int, end_ms: int, options: list[str]) -> None:
        make_mp3(
            target,
            title=None,
            artist=None,
            album=None,
            track=None,
            year=None,
            seconds=(end_ms - start_ms) // 1000,
        )

    def fingerprint(path: Path) -> tuple[Any, float]:
        return (prints, 45.0) if path.name.startswith("003") else (None, 0.0)

    monkeypatch.setattr(compilations, "_fingerprint", fingerprint)
    monkeypatch.setattr(compilations, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(compilations, "extract", extract)
    started = admin.post(
        f"/api/v1/compilations/{comp['id']}/process", json={"mode": "split", "original": "remove"}
    )
    assert started.status_code == 422  # only downloads made for an import can be removed
    started = admin.post(f"/api/v1/compilations/{comp['id']}/process", json={"mode": "split"})
    assert started.status_code == 202, started.text
    assert compilations.run(uuid.UUID(comp["id"])) == "completed"
    done = admin.get(f"/api/v1/compilations/{comp['id']}").json()
    assert (
        done["report"]["created"] == 2 and done["report"]["duplicates"] == 1 and done["report"]["failed"] == 0
    )
    statuses = [c["status"] for c in done["chapters"]]
    assert statuses == ["done", "done", "duplicate"]
    assert (
        done["chapters"][2]["track_id"] == lib["tracks"]["Live Concert"]["id"]
    )  # the copy is the concert itself
    files = sorted(p.name for p in lib["managed"].rglob("*.mp3"))
    assert files == ["01 - Opening Track.mp3", "02 - Second Track.mp3"]
    made = db.scalar(select(Track).where(Track.title == "Second Track"))
    assert made is not None and made.primary_artists[0].name == "Neon Coast"
    entries = admin.get(f"/api/v1/playlists/{done['playlist_id']}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Opening Track", "Second Track", "Live Concert"]
    assert (lib["mixes"] / "mix.mp3").is_file()  # the original is kept
    # The song nobody named is "Unknown Artist" and queued for recognition (the duplicate is an existing track).
    opening = db.scalar(select(Track).where(Track.title == "Opening Track"))
    assert opening is not None and opening.primary_artists[0].name == compilations.UNKNOWN_ARTIST
    assert done["report"]["unidentified"] == 1 and done["report"]["recognition_queued"] == 1
    assert db.scalar(select(TrackRecognition).where(TrackRecognition.track_id == opening.id)) is not None


def _fake_ffmpeg(
    monkeypatch: pytest.MonkeyPatch, *, fail: set[int] | None = None, on_extract: Any = None
) -> None:
    """FFmpeg "cuts" parts as small MP3s; chapters whose position is in ``fail`` can't be cut."""
    calls = {"n": 0}

    def extract(source: Path, target: Path, start_ms: int, end_ms: int, options: list[str]) -> None:
        calls["n"] += 1
        if on_extract is not None:
            on_extract(calls["n"])
        if fail and int(target.stem) in fail:
            raise RuntimeError("FFmpeg failed")
        make_mp3(target, title=None, artist=None, album=None, track=None, year=None,
                 seconds=max(1, (end_ms - start_ms) // 1000))  # fmt: skip

    monkeypatch.setattr(compilations, "_fingerprint", lambda path: (None, 0.0))
    monkeypatch.setattr(compilations, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(compilations, "extract", extract)


def test_original_only_handled_after_a_complete_verified_split(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: archiving (or removing) the original after a cancelled or partly failed split."""
    admin: ApiClient = lib["admin"]
    mix = lib["tracks"]["Night Drive Mix"]
    comp = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
    admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
    _fake_ffmpeg(monkeypatch, fail={2})
    assert admin.post(f"/api/v1/compilations/{comp['id']}/process",
                      json={"mode": "split", "original": "archive"}).status_code == 202  # fmt: skip
    assert compilations.run(uuid.UUID(comp["id"])) == "completed"
    done = admin.get(f"/api/v1/compilations/{comp['id']}").json()
    assert [c["status"] for c in done["chapters"]] == ["done", "failed", "done"]
    assert done["report"]["original"] == "kept, because 1 of 3 chapters weren't made"
    assert done["report"]["verified"] is False and done["report"]["original_requested"] == "archive"
    assert (lib["mixes"] / "mix.mp3").is_file()

    # Cancelled half-way: the original stays too.
    concert = lib["tracks"]["Live Concert"]
    other = admin.post("/api/v1/compilations", json={"track_id": concert["id"]}).json()
    assert len(other["chapters"]) == 2  # from the CUE sheet

    def cancel_after_first(n: int) -> None:
        if n == 1:
            assert admin.post(f"/api/v1/compilations/{other['id']}/cancel").status_code == 200

    _fake_ffmpeg(monkeypatch, on_extract=cancel_after_first)
    assert admin.post(f"/api/v1/compilations/{other['id']}/process",
                      json={"mode": "split", "original": "archive"}).status_code == 202  # fmt: skip
    assert compilations.run(uuid.UUID(other["id"])) == "cancelled"
    cancelled = admin.get(f"/api/v1/compilations/{other['id']}").json()
    assert cancelled["report"]["cancelled"] is True
    assert cancelled["report"]["original"] == "kept, because the import was cancelled"
    assert (lib["mixes"] / "concert.mp3").is_file()

    # Complete and verified, but virtual tracks of another import play the recording: it stays.
    virtual = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
    admin.post(f"/api/v1/compilations/{virtual['id']}/parse", json={"text": TRACKLIST})
    admin.post(f"/api/v1/compilations/{virtual['id']}/process", json={"mode": "virtual"})
    assert compilations.run(uuid.UUID(virtual["id"])) == "completed"
    again = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
    admin.post(f"/api/v1/compilations/{again['id']}/parse", json={"text": TRACKLIST})
    _fake_ffmpeg(monkeypatch)
    assert admin.post(f"/api/v1/compilations/{again['id']}/process",
                      json={"mode": "split", "original": "archive"}).status_code == 202  # fmt: skip
    assert compilations.run(uuid.UUID(again["id"])) == "completed"
    report = admin.get(f"/api/v1/compilations/{again['id']}").json()["report"]
    assert report["original"] == "kept, because virtual tracks of another import play it"
    assert (lib["mixes"] / "mix.mp3").is_file()


def test_link_downloads_and_removal(
    lib: dict[str, Any], db: Session, fake: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: "remove" only ever deletes the file the import's own download created, never a file the library
    already had (the acquisition job comes back "skipped" with the existing track)."""
    admin: ApiClient = lib["admin"]
    fake.add("mixVideo002", "Best of Night Drive", uploader="Some Channel", duration_s=120,
             description="0:00 Opening\n0:40 Neon Coast - Middle\n1:20 Closing")  # fmt: skip
    url = "https://www.youtube.com/watch?v=mixVideo002"
    grant(admin, "video", url)
    first = admin.post("/api/v1/compilations", json={"url": url}).json()
    assert first["album_artist"] is None  # the uploader is not the artist
    run_jobs(db)
    first = admin.get(f"/api/v1/compilations/{first['id']}").json()
    assert first["source"]["status"] == "ready" and first["source"]["removable"] is True
    downloaded = db.scalar(
        select(AudioFile).where(AudioFile.track_id == uuid.UUID(first["source"]["track_id"]))
    )
    assert downloaded is not None
    path = Path(downloaded.library_root.path) / downloaded.relative_path
    assert path.is_file()

    # The same link again: its audio is already in the library, so this import didn't download anything.
    second = admin.post("/api/v1/compilations", json={"url": url}).json()
    second = admin.get(f"/api/v1/compilations/{second['id']}").json()
    assert (
        second["source"]["status"] == "ready" and second["source"]["track_id"] == first["source"]["track_id"]
    )
    assert second["source"]["removable"] is False
    _fake_ffmpeg(monkeypatch)
    refused = admin.post(
        f"/api/v1/compilations/{second['id']}/process", json={"mode": "split", "original": "remove"}
    )
    assert refused.status_code == 422 and "already had it" in refused.text
    # Even with the option forced, the processing step keeps a file that isn't the import's own.
    imp = db.get(CompilationImport, uuid.UUID(second["id"]))
    assert imp is not None
    imp.options = {"original": "remove"}
    source = db.get(CompilationSource, imp.source_id)
    track = db.get(Track, uuid.UUID(second["source"]["track_id"]))
    assert source is not None and track is not None
    assert (
        compilations._original(db, imp, source, track) == "kept, because it wasn't downloaded for this import"
    )
    db.rollback()
    assert path.is_file()

    # The import that did download it: a complete, verified split removes that file.
    assert admin.post(f"/api/v1/compilations/{first['id']}/process",
                      json={"mode": "split", "original": "remove"}).status_code == 202  # fmt: skip
    assert compilations.run(uuid.UUID(first["id"])) == "completed"
    done = admin.get(f"/api/v1/compilations/{first['id']}").json()
    assert done["report"]["created"] == 3 and done["report"]["original"] == "removed"
    assert not path.exists()
    titles = {c["title"]: c for c in done["chapters"]}
    middle = db.get(Track, uuid.UUID(titles["Middle"]["track_id"]))
    assert middle is not None and middle.primary_artists[0].name == "Neon Coast"
    opening = db.get(Track, uuid.UUID(titles["Opening"]["track_id"]))
    assert opening is not None and opening.primary_artists[0].name == compilations.UNKNOWN_ARTIST


def test_materialize_replaces_virtual_tracks(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch, app: Any
) -> None:
    admin: ApiClient = lib["admin"]
    mix = lib["tracks"]["Night Drive Mix"]
    comp = admin.post("/api/v1/compilations", json={"track_id": mix["id"], "name": "Night Drive"}).json()
    admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
    admin.post(f"/api/v1/compilations/{comp['id']}/process", json={"mode": "virtual"})
    assert compilations.run(uuid.UUID(comp["id"])) == "completed"
    virtual = admin.get(f"/api/v1/compilations/{comp['id']}").json()
    parts = [c["track_id"] for c in virtual["chapters"]]
    assert admin.put(f"/api/v1/me/favorites/track/{parts[1]}").status_code == 204  # liked a part

    # Guests of a demo can't turn parts into files (shared changes), like they can't process.
    from sonara.api.v1.compilations import router

    route = next(
        r for r in router.routes if getattr(r, "path", "") == "/compilations/{import_id}/materialize"
    )
    assert any(
        getattr(d.call, "__name__", "") == "no_demo_shared_changes" for d in route.dependant.dependencies
    )  # type: ignore[attr-defined]

    _fake_ffmpeg(monkeypatch)
    started = admin.post(f"/api/v1/compilations/{comp['id']}/materialize", json={})
    assert started.status_code == 202, started.text
    copy = started.json()
    assert admin.post(f"/api/v1/compilations/{comp['id']}/materialize", json={}).status_code == 409  # already
    assert compilations.run(uuid.UUID(copy["id"])) == "completed"
    made = admin.get(f"/api/v1/compilations/{copy['id']}").json()
    assert made["report"]["created"] == 3 and made["report"]["retired_virtual"] == 3
    assert made["playlist_id"] == virtual["playlist_id"]  # no second playlist
    db.expire_all()
    # The virtual tracks are gone; the playlist and the like moved to the files, so nothing is listed twice.
    assert all(db.get(Track, uuid.UUID(t)) is None for t in parts)
    entries = admin.get(f"/api/v1/playlists/{virtual['playlist_id']}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Opening Track", "Second Track", "Third Track"]
    assert all(e["track"]["segment"] is None for e in entries)
    assert entries[1]["track"]["id"] in admin.get("/api/v1/me/favorites/track/ids",
                                                   params={"ids": [e["track"]["id"] for e in entries]}).json()["items"]  # fmt: skip
    titles = [t["title"] for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]]
    assert titles.count("Second Track") == 1
    after = admin.get(f"/api/v1/compilations/{comp['id']}").json()
    assert after["report"]["materialized_into"] == copy["id"]
    assert (
        admin.post(f"/api/v1/compilations/{comp['id']}/materialize", json={}).status_code == 409
    )  # all files


def test_settings_options_and_tracklist_providers(
    lib: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = lib["admin"]
    mix = lib["tracks"]["Night Drive Mix"]
    comp = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
    admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
    options = admin.get("/api/v1/compilations/options").json()
    assert (
        options["enabled"] is True
        and options["default_mode"] == "virtual"
        and options["tracklist_providers"] == []
    )

    # A module that supplies tracklists (an authorized tracklist provider).
    from sonara.providers.catalog.base import Capability, NotFoundError, Provider, Unavailable

    class Tracklists(Provider):
        id, name = "mod_tracklists", "Tracklist Module"
        capabilities = frozenset({Capability.TRACKLISTS})
        error: Exception | None = None

        def get_tracklist(self, *, url: str | None, title: str, duration_ms: int | None,
                          artist: str | None) -> list[dict[str, Any]]:  # fmt: skip
            if self.error is not None:
                raise self.error
            assert title == "Night Drive Mix" and duration_ms
            return [{"start": "0:00", "title": "Neon Coast - First"}, {"start_ms": 50_000, "title": "Second"}]

    module = Tracklists()
    monkeypatch.setattr(compilations, "tracklist_providers", lambda: [module])
    assert admin.get("/api/v1/compilations/options").json()["tracklist_providers"] == [
        {"id": "mod_tracklists", "name": "Tracklist Module"}]  # fmt: skip
    used = admin.post(f"/api/v1/compilations/{comp['id']}/from-provider", json={"provider": "mod_tracklists"})
    assert used.status_code == 200, used.text
    chapters = used.json()["compilation"]["chapters"]
    assert [(c["title"], c["artist"], c["start_ms"]) for c in chapters] == [("First", "Neon Coast", 0),
                                                                            ("Second", None, 50_000)]  # fmt: skip
    assert used.json()["compilation"]["chapter_origin"] == "provider"
    assert (
        admin.post(f"/api/v1/compilations/{comp['id']}/from-provider", json={"provider": "nope"}).status_code
        == 404
    )
    module.error = Unavailable("down for maintenance")
    failed = admin.post(
        f"/api/v1/compilations/{comp['id']}/from-provider", json={"provider": "mod_tracklists"}
    )
    assert failed.status_code == 424 and "down for maintenance" in failed.json()["error"]["message"]
    module.error = NotFoundError("no tracklist")
    assert admin.post(f"/api/v1/compilations/{comp['id']}/from-provider",
                      json={"provider": "mod_tracklists"}).status_code == 404  # fmt: skip

    # Settings → Compilations: the suggested way to make tracks, and turning the importer off.
    settings = admin.get("/api/v1/settings/compilations").json()
    assert admin.put("/api/v1/settings/compilations",
                     json={**settings, "default_mode": "split", "enabled": False}).status_code == 200  # fmt: skip
    options = admin.get("/api/v1/compilations/options").json()
    assert options["enabled"] is False and options["default_mode"] == "split"
    off = admin.post("/api/v1/compilations", json={"track_id": mix["id"]})
    assert off.status_code == 403 and off.json()["error"]["details"]["reason"] == "disabled"
    assert (
        admin.post(f"/api/v1/compilations/{comp['id']}/process", json={"mode": "virtual"}).status_code == 403
    )
    assert (
        admin.get(f"/api/v1/compilations/{comp['id']}").status_code == 200
    )  # existing imports stay readable


def test_link_sources(lib: dict[str, Any], db: Session, fake: FakeProvider, dispatched: list[Any]) -> None:
    admin: ApiClient = lib["admin"]
    fake.add("mixVideo001", "Best of Night Drive", duration_s=120,
             description="Tracklist:\n0:00 Opening\n0:40 Neon Coast - Middle\n1:20 Closing")  # fmt: skip
    url = "https://www.youtube.com/watch?v=mixVideo001"
    grant(admin, "video", url)
    created = admin.post("/api/v1/compilations", json={"url": url})
    assert created.status_code == 201, created.text
    comp = created.json()
    assert comp["source"]["kind"] == "url" and comp["source"]["status"] == "downloading"
    assert comp["chapter_origin"] == "description" and len(comp["chapters"]) == 3
    assert (
        admin.post(f"/api/v1/compilations/{comp['id']}/process", json={"mode": "virtual"}).status_code == 409
    )
    run_jobs(db)
    ready = admin.get(f"/api/v1/compilations/{comp['id']}").json()
    assert ready["source"]["status"] == "ready" and ready["source"]["track_id"]
    assert (
        admin.post(f"/api/v1/compilations/{comp['id']}/process", json={"mode": "virtual"}).status_code == 202
    )
    assert compilations.run(uuid.UUID(comp["id"])) == "completed"
    assert db.get(CompilationImport, uuid.UUID(comp["id"])).report["created"] == 3  # type: ignore[union-attr]


def _processing(admin: ApiClient, track_id: str, name: str, **body: Any) -> uuid.UUID:
    """A virtual import of three chapters, started (its task captured, not run)."""
    comp = admin.post("/api/v1/compilations", json={"track_id": track_id, "name": name}).json()
    admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
    started = admin.post(f"/api/v1/compilations/{comp['id']}/process", json={"mode": "virtual", **body})
    assert started.status_code == 202, started.text
    return uuid.UUID(comp["id"])


def _reconcile() -> int:
    with session_scope() as s:
        return compilations.reconcile(s)


def _age(db: Session, import_id: uuid.UUID, **values: Any) -> None:
    db.execute(update(CompilationImport).where(CompilationImport.id == import_id)
               .values(updated_at=utcnow() - compilations.RESEND_AFTER - timedelta(minutes=1), **values))  # fmt: skip
    db.commit()


def test_a_split_whose_worker_stopped_is_sent_again(
    lib: dict[str, Any], db: Session, dispatched: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    import_id = _processing(admin, lib["tracks"]["Night Drive Mix"]["id"], "Night Drive")
    dispatched.clear()
    assert _reconcile() == 0  # just started: its task is on its way
    _age(db, import_id)  # the task was lost (a worker stopped): nothing happened for a while
    key = zlib.crc32(import_id.bytes) & 0x7FFFFFFF
    with session_scope() as worker:  # a worker that is making its tracks holds it
        assert worker.scalar(select(func.pg_try_advisory_xact_lock(43, key)))
        assert _reconcile() == 0
        assert compilations.run(import_id) == "skipped"  # and a second copy of the task does nothing
    assert dispatched == []
    assert _reconcile() == 1
    assert dispatched == [("compilations.process", {"import_id": str(import_id)})]
    db.expire_all()
    imp = db.get(CompilationImport, import_id)
    assert imp is not None and imp.status == "processing" and imp.options["resends"] == 1
    assert _reconcile() == 0  # sent again just now: not before another wait
    assert compilations.run(import_id) == "completed"
    assert compilations.run(import_id) == "skipped"  # a copy that was still queued
    assert _reconcile() == 0
    db.expire_all()
    assert db.get(CompilationImport, import_id).report["created"] == 3  # type: ignore[union-attr]

    # One that keeps stopping is failed after a few tries, so it can be processed again by hand.
    other = _processing(admin, lib["tracks"]["Live Concert"]["id"], "Concert")
    _age(db, other, options={"resends": compilations.MAX_RESENDS})
    dispatched.clear()
    assert _reconcile() == 0 and dispatched == []
    failed = admin.get(f"/api/v1/compilations/{other}").json()
    assert failed["status"] == "failed" and "stopped without finishing" in failed["error"]
    again = admin.post(f"/api/v1/compilations/{other}/process", json={"mode": "virtual"})
    assert again.status_code == 202 and "resends" not in again.json()["options"]


def test_a_split_never_stays_processing(
    lib: dict[str, Any], db: Session, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = lib["admin"]
    mix, concert = lib["tracks"]["Night Drive Mix"], lib["tracks"]["Live Concert"]
    playlist = admin.post("/api/v1/playlists", json={"name": "Drive"}).json()
    admin.post(f"/api/v1/playlists/{playlist['id']}/tracks", json={"track_ids": [mix["id"]]})

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("boom")

    # A playlist that can't take the parts, and a notification that can't be sent, don't undo the tracks.
    import_id = _processing(admin, mix["id"], "Night Drive", create_playlist=False,
                            replace_in_playlists=[playlist["id"]])  # fmt: skip
    monkeypatch.setattr(placement, "_replace_one", boom)
    monkeypatch.setattr(notifications, "notify", boom)
    assert compilations.run(import_id) == "completed"
    done = admin.get(f"/api/v1/compilations/{import_id}").json()
    assert done["status"] == "completed" and done["report"]["created"] == 3
    assert done["report"]["playlists"] == [{"playlist_id": playlist["id"], "name": "Drive", "replaced": False,
                                            "added": 0, "reason": "It couldn't be changed, so it keeps the whole recording."}]  # fmt: skip
    entries = admin.get(f"/api/v1/playlists/{playlist['id']}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Night Drive Mix"]

    # Anything else that goes wrong ends as failed, with the reason, never as an import left processing.
    other = _processing(admin, concert["id"], "Concert")
    monkeypatch.setattr(compilations, "_place", boom)
    assert compilations.run(other) == "failed"
    failed = admin.get(f"/api/v1/compilations/{other}").json()
    assert failed["status"] == "failed" and failed["error"] == "boom"
    assert (
        db.scalar(select(func.count()).select_from(VirtualTrack).where(VirtualTrack.import_id == other)) == 0
    )
