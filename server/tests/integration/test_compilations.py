"""Phase 20: the compilation importer — sources, chapters, detection, virtual tracks, splitting, links."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    AudioFile,
    CompilationImport,
    LibraryScan,
    RecordingFingerprint,
    Track,
    VirtualTrack,
)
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
    assert (
        second["artists"][0]["name"] == "Neon Coast"
        and entries[0]["track"]["artists"][0]["name"] == "DJ Someone"
    )
    assert second["duration_ms"] == 45_000 and second["album"]["title"] == "Night Drive Mix"
    # Playing a part cuts it with FFmpeg (not on this machine: players use the original with offsets instead).
    stream = admin.get(f"/api/v1/tracks/{second['id']}/stream")
    assert stream.status_code == 503 and "FFmpeg" in stream.json()["error"]["message"]
    assert admin.get(f"/api/v1/tracks/{second['id']}/stream-info").json()["reason"] == "segment"
    # Deleting the import record keeps the tracks unless asked to remove the virtual ones (they own no file).
    other = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
    admin.patch(f"/api/v1/compilations/{other['id']}", json={"album": "Late Set"})
    admin.post(f"/api/v1/compilations/{other['id']}/parse", json={"text": TRACKLIST})
    admin.post(
        f"/api/v1/compilations/{other['id']}/process", json={"mode": "virtual", "create_playlist": False}
    )
    compilations.run(uuid.UUID(other["id"]))
    made = [c["track_id"] for c in admin.get(f"/api/v1/compilations/{other['id']}").json()["chapters"]]
    assert admin.delete(f"/api/v1/compilations/{comp['id']}").status_code == 204
    assert db.get(VirtualTrack, uuid.UUID(second["id"])) is not None
    assert (
        admin.delete(
            f"/api/v1/compilations/{other['id']}", params={"remove_virtual_tracks": "true"}
        ).status_code
        == 204
    )
    db.expire_all()
    assert all(db.get(Track, uuid.UUID(t)) is None for t in made)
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
