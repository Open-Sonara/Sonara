"""Phase 35: download a recording into a playlist and split it into tracks ("it's a whole album or mix"), and the
parts taking the recording's place in playlists (also from "Split into tracks…")."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    CompilationImport,
    DownloadJob,
    LibraryScan,
    Notification,
    Playlist,
    PlaylistEntry,
    RecordingFingerprint,
    Role,
    RolePermission,
    Track,
    User,
    VirtualTrack,
)
from sonara.services import acquisition
from sonara.services.compilations import downloads
from sonara.services.compilations import service as compilations
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, login
from tests.integration.fakes import V1, V2, V3, FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration

ALBUM_CHAPTERS = [
    {"start_time": 0, "end_time": 40, "title": "Opening"},
    {"start_time": 40, "end_time": 80, "title": "Neon Coast - Middle"},
    {"start_time": 80, "end_time": 120, "title": "Closing"},
]
TRACKLIST = "Tracklist:\n0:00 Opening\n0:40 Neon Coast - Middle\n1:20 Closing"


def _work(db: Session, dispatched: list[Any]) -> list[str]:
    """Run what the worker would: queued downloads, then the splits they started, then the processing."""
    outcomes = [f"download:{o}" for o in run_jobs(db)]
    for kind, run in (
        ("compilations.after_download", downloads.run),
        ("compilations.process", compilations.run),
    ):
        for name, kwargs in list(dispatched):
            if name == kind:
                dispatched.remove((name, kwargs))
                outcomes.append(f"{kind}:{run(uuid.UUID(next(iter(kwargs.values()))))}")
    db.expire_all()
    return outcomes


def _titles(api: ApiClient, playlist_id: str) -> list[str]:
    r = api.get(f"/api/v1/playlists/{playlist_id}/entries")
    assert r.status_code == 200, r.text
    return [e["track"]["title"] if e["track"] else e["title"] for e in r.json()["items"]]


def _person(admin: ApiClient, client: TestClient, name: str, roles: list[str]) -> tuple[ApiClient, str]:
    r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1", "roles": roles})
    assert r.status_code == 201, r.text
    return login(TestClient(client.app, base_url="http://testserver"), name, f"{name}-password-1"), r.json()[
        "id"
    ]


def _fake_ffmpeg(monkeypatch: pytest.MonkeyPatch, *, fail: set[int] | None = None, prints: Any = None,
                 duplicate_of: int | None = None, on_extract: Any = None) -> None:  # fmt: skip
    """FFmpeg "cuts" parts as small MP3s; chapters in ``fail`` can't be cut; chapter ``duplicate_of`` has
    ``prints`` (a recording already in the library); ``on_extract(position)`` runs before each cut."""

    def extract(source: Path, target: Path, start_ms: int, end_ms: int, options: list[str]) -> None:
        if on_extract is not None:
            on_extract(int(target.stem))
        if fail and int(target.stem) in fail:
            raise RuntimeError("FFmpeg failed")
        make_mp3(target, title=None, artist=None, album=None, track=None, year=None,
                 seconds=max(1, (end_ms - start_ms) // 1000))  # fmt: skip

    def fingerprint(path: Path) -> tuple[Any, float]:
        if duplicate_of is not None and int(path.stem) == duplicate_of:
            return prints, 45.0
        return None, 0.0

    monkeypatch.setattr(compilations, "_fingerprint", fingerprint)
    monkeypatch.setattr(compilations, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(compilations, "extract", extract)


@pytest.fixture
def mixes(setup: dict[str, Any], music_dir: Path, db: Session) -> dict[str, Any]:
    """A folder library with a long mix (and its tracks by title) next to the managed one."""
    admin: ApiClient = setup["admin"]
    folder = music_dir / "Mixes"
    make_mp3(folder / "mix.mp3", title="Night Drive Mix", artist="DJ Someone", album="Mixes", seconds=120)
    make_mp3(folder / "concert.mp3", title="Live Concert", artist="Band", album="Live", seconds=90)
    assert admin.post("/api/v1/library/roots", json={"name": "Mixes", "path": str(folder)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    return {**setup, "folder": folder, "tracks": tracks}


def test_confident_chapters_are_split_into_the_playlist_at_the_albums_place(
    setup: dict[str, Any], fake: FakeProvider, db: Session, dispatched: list[Any]
) -> None:
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Nova Lines - Night Album (Full Album)", uploader="Nova Lines", duration_s=120,
             chapters=ALBUM_CHAPTERS, description="My new album, enjoy")  # fmt: skip
    fake.add(V2, "Kestrel - Low Tide", uploader="Kestrel", duration_s=60)
    grant(admin, "provider")
    midnight = admin.get("/api/v1/tracks", params={"limit": 10}).json()["items"][0]
    playlist = admin.post("/api/v1/playlists", json={"name": "Road trip"}).json()
    admin.post(f"/api/v1/playlists/{playlist['id']}/tracks", json={"track_ids": [midnight["id"]]})

    asked = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "playlist_id": playlist["id"],
                                                  "split": {"same_artist": True}})  # fmt: skip
    assert asked.status_code == 201, asked.text
    assert asked.json()["split"] == {"state": "waiting", "replace_in_playlist": True, "same_artist": True,
                                     "import_id": None, "message": None}  # fmt: skip
    # Another download lands in the playlist after the album, before the album is split.
    assert admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}",
                                                 "playlist_id": playlist["id"]}).json()["split"] is None  # fmt: skip
    outcomes = _work(db, dispatched)
    assert outcomes == ["download:completed", "download:completed", "compilations.after_download:processing",
                        "compilations.process:completed"]  # fmt: skip

    job = admin.get(f"/api/v1/downloads/{asked.json()['id']}").json()
    assert job["state"] == "completed" and job["split"]["state"] == "done" and job["split"]["import_id"]
    imp = admin.get(f"/api/v1/compilations/{job['split']['import_id']}").json()
    assert imp["status"] == "completed" and imp["mode"] == "virtual"  # the default way to make tracks
    assert imp["chapter_origin"] == "chapters" and imp["source"]["kind"] == "url"
    assert imp["source"]["download_job_id"] == job["id"] and imp["source"]["removable"] is True
    assert imp["options"]["replace_in_playlists"] == [playlist["id"]]
    # The tracks took the album's place, in order; no extra "made from a compilation" playlist.
    assert _titles(admin, playlist["id"]) == ["Midnight City", "Opening", "Middle", "Closing", "Low Tide"]
    assert imp["playlist_id"] is None and imp["report"]["playlist_id"] is None
    assert imp["report"]["playlists"] == [{"playlist_id": playlist["id"], "name": "Road trip", "replaced": True,
                                           "added": 3, "reason": None}]  # fmt: skip
    # The original stays in the library (kept by default); the parts are by its artist ("every song is theirs"),
    # except the one the chapter names.
    original = admin.get(f"/api/v1/tracks/{job['result_track_id']}")
    assert original.status_code == 200
    by = original.json()["artists"][0]["name"]
    assert by != "Unknown Artist" and imp["album_artist"] == by and imp["same_artist"] is True
    parts = {c["title"]: db.get(Track, uuid.UUID(c["track_id"])) for c in imp["chapters"]}
    assert parts["Opening"].primary_artists[0].name == by  # type: ignore[union-attr]
    assert parts["Middle"].primary_artists[0].name == "Neon Coast"  # type: ignore[union-attr]
    assert all(db.get(VirtualTrack, p.id) is not None for p in parts.values() if p)
    # What the source said was only kept until the import was made.
    row = db.get(DownloadJob, uuid.UUID(job["id"]))
    assert row is not None and row.split is not None and "chapters" not in row.split
    done = db.scalars(select(Notification).where(Notification.data["import_id"].astext == imp["id"])).all()
    assert [n.title for n in done] == ["“Night Album (Full Album)” is split into 3 tracks"]


def test_split_into_files_by_default_keeps_the_original(
    setup: dict[str, Any],
    fake: FakeProvider,
    db: Session,
    dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin: ApiClient = setup["admin"]
    settings = admin.get("/api/v1/settings/compilations").json()
    assert (
        admin.put("/api/v1/settings/compilations", json={**settings, "default_mode": "split"}).status_code
        == 200
    )
    _fake_ffmpeg(monkeypatch)
    fake.add(V1, "Night Album", duration_s=120, chapters=ALBUM_CHAPTERS)
    grant(admin, "provider")
    playlist = admin.post("/api/v1/playlists", json={"name": "Albums"}).json()
    asked = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "playlist_id": playlist["id"],
                                                  "split": {"replace_in_playlist": False}})  # fmt: skip
    assert asked.json()["split"]["replace_in_playlist"] is False
    _work(db, dispatched)
    job = admin.get(f"/api/v1/downloads/{asked.json()['id']}").json()
    imp = admin.get(f"/api/v1/compilations/{job['split']['import_id']}").json()
    assert imp["status"] == "completed" and imp["mode"] == "split" and imp["report"]["created"] == 3
    assert imp["report"]["original"] == "kept"
    # Not replaced: the playlist keeps the recording, and the parts get a playlist of their own.
    assert _titles(admin, playlist["id"]) == ["Night Album"]
    assert imp["playlist_id"] and _titles(admin, imp["playlist_id"]) == ["Opening", "Middle", "Closing"]
    names = {p.name for p in setup["managed"].rglob("*.mp3")}
    assert {"01 - Opening.mp3", "02 - Middle.mp3", "03 - Closing.mp3"} <= names
    assert admin.get(f"/api/v1/tracks/{job['result_track_id']}").status_code == 200


def test_unsure_chapters_wait_for_review_and_nothing_is_cut(
    setup: dict[str, Any], fake: FakeProvider, db: Session, dispatched: list[Any]
) -> None:
    admin: ApiClient = setup["admin"]
    me = admin.get("/api/v1/auth/me").json()["user"]["id"]
    fake.add(V1, "Night Drive Mix", duration_s=120, description=TRACKLIST)
    fake.add(V2, "Unmarked Mix", duration_s=90)
    fake.add(V3, "Numbered Mix", duration_s=120,
             chapters=[{"start_time": 0, "title": "Chapter 1"}, {"start_time": 60, "title": "Chapter 2"}])  # fmt: skip
    grant(admin, "provider")
    playlist = admin.post("/api/v1/playlists", json={"name": "Mixes"}).json()
    jobs = [admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{v}", "playlist_id": playlist["id"],
                                                  "split": {}}).json()["id"] for v in (V1, V2, V3)]  # fmt: skip
    assert _work(db, dispatched)[3:] == ["compilations.after_download:review"] * 3
    reviews = [admin.get(f"/api/v1/downloads/{j}").json()["split"] for j in jobs]
    assert [r["state"] for r in reviews] == ["review"] * 3
    assert "description" in reviews[0]["message"]
    assert reviews[1]["message"].startswith("No chapters were found")
    assert reviews[2]["message"] == "Its chapters have numbers, not titles."

    imp = admin.get(f"/api/v1/compilations/{reviews[0]['import_id']}").json()
    assert imp["status"] == "draft" and imp["chapter_origin"] == "description" and len(imp["chapters"]) == 3
    assert imp["options"]["review"] == reviews[0]["message"] and imp["options"]["create_playlist"] is False
    # Nothing was cut and the playlist still holds the recordings.
    assert db.scalar(select(VirtualTrack.track_id).limit(1)) is None
    assert _titles(admin, playlist["id"]) == ["Night Drive Mix", "Unmarked Mix", "Numbered Mix"]
    # The person is told, with a link to the import.
    notes = db.scalars(select(Notification).where(Notification.user_id == uuid.UUID(me),
                                                  Notification.title == "Review the tracks to split")).all()  # fmt: skip
    assert sorted(n.data["import_id"] for n in notes) == sorted(r["import_id"] for r in reviews)
    assert all(n.data["kind"] == "compilation" and n.category == "imports" for n in notes)
    # The download's playlist is suggested for the tracks.
    places = admin.get(f"/api/v1/compilations/{imp['id']}/playlists").json()["items"]
    assert places == [{"id": playlist["id"], "name": "Mixes", "kind": "custom", "owned": True, "entries": 1,
                       "replaceable": True, "reason": None, "suggested": True}]  # fmt: skip

    # Checked and processed: the tracks take its place.
    started = admin.post(f"/api/v1/compilations/{imp['id']}/process",
                         json={"mode": "virtual", "create_playlist": False, "replace_in_playlists": [playlist["id"]]})  # fmt: skip
    assert started.status_code == 202, started.text
    assert admin.get(f"/api/v1/downloads/{jobs[0]}").json()["split"]["state"] == "processing"
    assert compilations.run(uuid.UUID(imp["id"])) == "completed"
    assert _titles(admin, playlist["id"]) == ["Opening", "Middle", "Closing", "Unmarked Mix", "Numbered Mix"]
    assert admin.get(f"/api/v1/downloads/{jobs[0]}").json()["split"]["state"] == "done"

    # Deleting an import that waits for review: the download stays one track.
    assert admin.delete(f"/api/v1/compilations/{reviews[1]['import_id']}").status_code == 204
    after = admin.get(f"/api/v1/downloads/{jobs[1]}").json()["split"]
    assert after["state"] == "cancelled" and "stays one track" in after["message"]


def test_without_the_compilation_importer_it_stays_a_plain_download(
    setup: dict[str, Any], fake: FakeProvider, db: Session, dispatched: list[Any], client: TestClient
) -> None:
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Night Album", duration_s=120, chapters=ALBUM_CHAPTERS)
    fake.add(V2, "Other Album", duration_s=120, chapters=ALBUM_CHAPTERS)
    grant(admin, "provider")
    # Someone who may download but not import compilations.
    role = Role(code="downloader", name="Downloader")
    db.add(role)
    db.flush()
    for code in ("library.view", "library.stream", "playlists.create", "acquisition.request"):
        db.add(RolePermission(role_id=role.id, permission_code=code))
    db.commit()
    dan, _ = _person(admin, client, "dan", ["downloader"])
    asked = dan.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "split": {}})
    assert asked.status_code == 201, asked.text
    split = asked.json()["split"]
    assert split["state"] == "skipped" and "permission to import compilations" in split["message"]
    assert asked.json()["state"] == "awaiting_approval"  # the acquisition rules apply as always
    assert admin.post(f"/api/v1/downloads/{asked.json()['id']}/approve").status_code == 200
    assert _work(db, dispatched) == ["download:completed"]  # downloaded as one track; no split task
    assert admin.get(f"/api/v1/downloads/{asked.json()['id']}").json()["split"]["state"] == "skipped"
    assert db.scalar(select(CompilationImport.id).limit(1)) is None
    # The importer turned off: the same for everyone.
    settings = admin.get("/api/v1/settings/compilations").json()
    assert admin.put("/api/v1/settings/compilations", json={**settings, "enabled": False}).status_code == 200
    off = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}", "split": {}}).json()
    assert off["split"]["state"] == "skipped" and "turned off" in off["split"]["message"]
    # Turned off while the download ran: checked again once it's in the library.
    assert admin.put("/api/v1/settings/compilations", json={**settings, "enabled": True}).status_code == 200
    job = db.get(DownloadJob, uuid.UUID(off["id"]))
    assert job is not None
    job.split = {**(job.split or {}), "state": "waiting", "message": None}
    db.commit()
    assert admin.put("/api/v1/settings/compilations", json={**settings, "enabled": False}).status_code == 200
    assert _work(db, dispatched) == ["download:completed", "compilations.after_download:skipped"]
    assert db.scalar(select(CompilationImport.id).limit(1)) is None


def test_a_recording_split_before_is_not_split_again(
    setup: dict[str, Any], fake: FakeProvider, db: Session, dispatched: list[Any]
) -> None:
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Night Album", duration_s=120, chapters=ALBUM_CHAPTERS)
    grant(admin, "provider")
    first = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "split": {}}).json()
    _work(db, dispatched)
    made = admin.get(f"/api/v1/downloads/{first['id']}").json()["split"]
    assert made["state"] == "done"
    # The same link again, into a playlist: the library has it, and its tracks are used.
    playlist = admin.post("/api/v1/playlists", json={"name": "Again"}).json()
    again = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "playlist_id": playlist["id"],
                                                  "split": {}}).json()  # fmt: skip
    assert again["state"] == "skipped"
    assert _work(db, dispatched) == ["compilations.after_download:done"]
    reused = admin.get(f"/api/v1/downloads/{again['id']}").json()["split"]
    assert reused["import_id"] == made["import_id"] and "split into tracks before" in reused["message"]
    assert _titles(admin, playlist["id"]) == ["Opening", "Middle", "Closing"]
    assert (
        db.scalar(select(CompilationImport.id).where(CompilationImport.id != uuid.UUID(made["import_id"])))
        is None
    )
    assert len(db.scalars(select(VirtualTrack.track_id)).all()) == 3  # one set of parts


def test_a_lost_split_task_is_sent_again(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                         dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Night Album", duration_s=120, chapters=ALBUM_CHAPTERS)
    grant(admin, "provider")
    job_id = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "split": {}}).json()["id"]
    run_jobs(db)
    dispatched.clear()  # the worker stopped before the split ran
    acquisition.reconcile(db)
    db.commit()
    assert ("compilations.after_download", {"job_id": job_id}) not in dispatched  # finished just now
    db.execute(update(DownloadJob).where(DownloadJob.id == uuid.UUID(job_id))
               .values(finished_at=utcnow() - timedelta(minutes=5)))  # fmt: skip
    acquisition.reconcile(db)
    db.commit()
    assert ("compilations.after_download", {"job_id": job_id}) in dispatched
    assert downloads.run(uuid.UUID(job_id)) == "processing"
    assert downloads.run(uuid.UUID(job_id)) == "skipped"  # once only


def test_split_into_tracks_replaces_the_recording_only_where_you_can(
    mixes: dict[str, Any], db: Session, client: TestClient
) -> None:
    """ "Split into tracks…" on a track in playlists: yours are offered; smart, source-managed and other people's
    playlists are never touched; every entry of the recording goes and nothing is listed twice."""
    admin: ApiClient = mixes["admin"]
    mix, concert = mixes["tracks"]["Night Drive Mix"], mixes["tracks"]["Live Concert"]
    mine = admin.post("/api/v1/playlists", json={"name": "Mine"}).json()
    admin.post(
        f"/api/v1/playlists/{mine['id']}/tracks", json={"track_ids": [concert["id"], mix["id"], mix["id"]]}
    )
    smart = admin.post("/api/v1/playlists", json={"name": "Smart"}).json()
    synced = admin.post("/api/v1/playlists", json={"name": "Synced"}).json()
    for p in (smart, synced):
        admin.post(f"/api/v1/playlists/{p['id']}/tracks", json={"track_ids": [mix["id"]]})
    db.execute(update(Playlist).where(Playlist.id == uuid.UUID(smart["id"])).values(kind="smart"))
    db.execute(update(Playlist).where(Playlist.id == uuid.UUID(synced["id"])).values(kind="source_managed"))
    db.commit()
    bob, _ = _person(admin, client, "bob", ["user"])
    bobs = bob.post("/api/v1/playlists", json={"name": "Bob's", "visibility": "authenticated"}).json()
    assert bob.post(
        f"/api/v1/playlists/{bobs['id']}/tracks", json={"track_ids": [mix["id"]]}
    ).status_code in (200, 201)

    comp = admin.post("/api/v1/compilations", json={"track_id": mix["id"], "name": "Night Drive"}).json()
    admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
    places = {p["name"]: p for p in admin.get(f"/api/v1/compilations/{comp['id']}/playlists").json()["items"]}
    assert set(places) == {"Mine", "Smart", "Synced"}  # Bob's is visible but not yours to change
    assert (
        places["Mine"]["replaceable"] and places["Mine"]["entries"] == 2 and not places["Mine"]["suggested"]
    )
    assert places["Smart"]["reason"] == "A smart playlist: its rules choose its tracks."
    assert places["Synced"]["reason"] == "Kept in sync with its source, so it isn't changed."
    for wrong in (smart["id"], bobs["id"]):
        refused = admin.post(f"/api/v1/compilations/{comp['id']}/process",
                             json={"mode": "virtual", "replace_in_playlists": [wrong]})  # fmt: skip
        assert (
            refused.status_code == 422
            and "replace_in_playlists" in refused.json()["error"]["details"]["fields"]
        )

    started = admin.post(f"/api/v1/compilations/{comp['id']}/process",
                         json={"mode": "virtual", "replace_in_playlists": [mine["id"]]})  # fmt: skip
    assert started.status_code == 202, started.text
    assert compilations.run(uuid.UUID(comp["id"])) == "completed"
    assert _titles(admin, mine["id"]) == ["Live Concert", "Opening", "Middle", "Closing"]
    for other in (smart, synced):
        assert _titles(admin, other["id"]) == ["Night Drive Mix"]
    assert _titles(bob, bobs["id"]) == ["Night Drive Mix"]
    done = admin.get(f"/api/v1/compilations/{comp['id']}").json()
    assert done["playlist_id"]  # "Make a playlist" stays on unless turned off
    assert done["report"]["original"] == "kept" and (mixes["folder"] / "mix.mp3").is_file()


def test_turning_parts_into_files_never_lists_a_song_twice(
    mixes: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = mixes["admin"]
    mix, concert = mixes["tracks"]["Night Drive Mix"], mixes["tracks"]["Live Concert"]
    mine = admin.post("/api/v1/playlists", json={"name": "Mine"}).json()
    admin.post(f"/api/v1/playlists/{mine['id']}/tracks", json={"track_ids": [concert["id"], mix["id"]]})
    comp = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
    admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
    admin.post(f"/api/v1/compilations/{comp['id']}/process",
               json={"mode": "virtual", "create_playlist": False, "replace_in_playlists": [mine["id"]]})  # fmt: skip
    assert compilations.run(uuid.UUID(comp["id"])) == "completed"
    assert _titles(admin, mine["id"]) == ["Live Concert", "Opening", "Middle", "Closing"]
    # The middle part turns out to be the concert already in the playlist.
    prints = np.random.default_rng(5).integers(0, 2**32, size=400, dtype=np.uint64).astype(np.uint32)
    db.add(RecordingFingerprint(fingerprint=prints.astype("<u4").tobytes(), duration_s=45.0, file_sha256=b"\x01" * 32,
                                track_id=uuid.UUID(concert["id"])))  # fmt: skip
    db.commit()
    _fake_ffmpeg(monkeypatch, prints=prints, duplicate_of=2)
    copy = admin.post(f"/api/v1/compilations/{comp['id']}/materialize", json={}).json()
    assert compilations.run(uuid.UUID(copy["id"])) == "completed"
    assert _titles(admin, mine["id"]) == ["Live Concert", "Opening", "Closing"]
    entries = db.scalars(
        select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == uuid.UUID(mine["id"]))
    )
    assert all(db.get(VirtualTrack, t) is None for t in entries)
    assert db.get(Playlist, uuid.UUID(mine["id"])).entry_count == 3  # type: ignore[union-attr]


def test_a_failed_or_cancelled_split_leaves_the_playlist_and_the_original(
    mixes: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = mixes["admin"]
    mix = mixes["tracks"]["Night Drive Mix"]
    mine = admin.post("/api/v1/playlists", json={"name": "Mine"}).json()
    admin.post(f"/api/v1/playlists/{mine['id']}/tracks", json={"track_ids": [mix["id"]]})

    def attempt(**process: Any) -> dict[str, Any]:
        comp = admin.post("/api/v1/compilations", json={"track_id": mix["id"]}).json()
        admin.post(f"/api/v1/compilations/{comp['id']}/parse", json={"text": TRACKLIST})
        r = admin.post(f"/api/v1/compilations/{comp['id']}/process",
                       json={"replace_in_playlists": [mine["id"]], "create_playlist": False, **process})  # fmt: skip
        assert r.status_code == 202, r.text
        return comp

    # One chapter can't be cut: the playlist keeps the whole recording, and so does the library.
    _fake_ffmpeg(monkeypatch, fail={2})
    partial = attempt(mode="split", original="archive")
    assert compilations.run(uuid.UUID(partial["id"])) == "completed"
    report = admin.get(f"/api/v1/compilations/{partial['id']}").json()["report"]
    assert report["verified"] is False and report["playlists"][0]["replaced"] is False
    assert "keeps the whole recording" in report["playlists"][0]["reason"]
    assert _titles(admin, mine["id"]) == ["Night Drive Mix"] and (mixes["folder"] / "mix.mp3").is_file()

    # Cancelled before it started, and half-way through.
    _fake_ffmpeg(monkeypatch)
    cancelled = attempt(mode="virtual")
    assert admin.post(f"/api/v1/compilations/{cancelled['id']}/cancel").status_code == 200
    assert compilations.run(uuid.UUID(cancelled["id"])) == "skipped"
    assert _titles(admin, mine["id"]) == ["Night Drive Mix"]
    halfway: dict[str, Any] = {}

    def cancel_after_first(position: int) -> None:
        if position == 2:
            assert admin.post(f"/api/v1/compilations/{halfway['id']}/cancel").status_code == 200

    _fake_ffmpeg(monkeypatch, on_extract=cancel_after_first)
    halfway.update(attempt(mode="split"))
    assert compilations.run(uuid.UUID(halfway["id"])) == "cancelled"
    assert "playlists" not in admin.get(f"/api/v1/compilations/{halfway['id']}").json()["report"]
    assert _titles(admin, mine["id"]) == ["Night Drive Mix"]

    # Processing fails outright.
    def broken(db: Session, imp: CompilationImport) -> dict[str, Any]:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(compilations, "_virtual", broken)
    failed = attempt(mode="virtual")
    assert compilations.run(uuid.UUID(failed["id"])) == "failed"
    assert _titles(admin, mine["id"]) == ["Night Drive Mix"]
    assert db.get(Track, uuid.UUID(mix["id"])) is not None


def test_a_download_whose_split_fails_says_so(
    setup: dict[str, Any],
    fake: FakeProvider,
    db: Session,
    dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Night Album", duration_s=120, chapters=ALBUM_CHAPTERS)
    grant(admin, "provider")
    playlist = admin.post("/api/v1/playlists", json={"name": "Albums"}).json()
    job_id = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "playlist_id": playlist["id"],
                                                   "split": {}}).json()["id"]  # fmt: skip

    def broken(db: Session, imp: CompilationImport) -> dict[str, Any]:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(compilations, "_virtual", broken)
    assert _work(db, dispatched)[-1] == "compilations.process:failed"
    split = admin.get(f"/api/v1/downloads/{job_id}").json()["split"]
    assert split["state"] == "failed" and "stays one track" in split["message"]
    assert _titles(admin, playlist["id"]) == ["Night Album"]  # the playlist keeps the recording

    # Reading its chapters fails: the download is still done, nothing half-made stays, and the person is told.
    fake.add(V2, "Other Album", duration_s=120, chapters=ALBUM_CHAPTERS)

    def unreadable(*args: Any) -> Any:
        raise RuntimeError("ffprobe crashed")

    monkeypatch.setattr(downloads, "_detect", unreadable)
    other = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}", "split": {}}).json()
    assert _work(db, dispatched) == ["download:completed", "compilations.after_download:failed"]
    job = admin.get(f"/api/v1/downloads/{other['id']}").json()
    assert job["state"] == "completed" and job["result_track_id"]
    assert (
        job["split"]["state"] == "failed"
        and job["split"]["message"]
        == "It wasn't split, so it stays one track. Its chapters couldn't be read."
    )
    assert job["split"]["import_id"] is None
    assert db.scalar(select(func.count()).select_from(CompilationImport)) == 1  # only the first one
    note = db.scalar(select(Notification).where(Notification.title == "“Other Album” wasn't split"))
    assert note is not None and note.data == {"kind": "download", "download_id": other["id"]}


def test_only_audio_downloads_are_split(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Night Album", duration_s=120)
    grant(admin, "provider")
    from sonara.core.errors import ValidationFailed

    me = db.scalar(select(User).where(User.username == "admin"))
    assert me is not None
    with pytest.raises(ValidationFailed):
        acquisition.request(db, me, f"https://youtu.be/{V1}", media="video", split={})
    db.rollback()
