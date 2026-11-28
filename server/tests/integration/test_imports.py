from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import ImportBatch, LibraryScan
from sonara.services.imports import service as import_service
from sonara.services.library import scanner
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


@pytest.fixture
def library(client: TestClient, music_dir: Path, db: Session) -> ApiClient:
    make_mp3(music_dir / "dp" / "08.mp3", title="Get Lucky", artist=["Daft Punk", "Pharrell Williams"],
             album="Random Access Memories", seconds=248, isrc="USQX91300108")  # fmt: skip
    make_mp3(music_dir / "m83" / "03.mp3", title="Midnight City", artist="M83", album="Hurry Up, We're Dreaming",
             seconds=243)  # fmt: skip
    make_mp3(music_dir / "m83" / "03-live.mp3", title="Midnight City (Live at Coachella)", artist="M83",
             album="Live", seconds=250)  # fmt: skip
    make_flac(music_dir / "queen" / "11.flac", tags={"title": "Bohemian Rhapsody", "artist": "Queen",
              "album": "A Night at the Opera"}, seconds=354, sample_rate=44100, bits=16)  # fmt: skip
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    return admin


def run_queued_imports(db: Session) -> list[str]:
    db.expire_all()
    ids = list(db.scalars(select(ImportBatch.id).where(ImportBatch.state == "queued")))
    return [import_service.run_matching(i) for i in ids]


def upload(api: ApiClient, filename: str, content: str | bytes, **form: str) -> Any:
    data = content.encode() if isinstance(content, str) else content
    return api.post("/api/v1/imports/file", files={"file": (filename, data)}, data=form)


def entries(api: ApiClient, batch_id: str, **params: Any) -> list[dict[str, Any]]:
    return api.get(f"/api/v1/imports/{batch_id}/entries", params=params).json()["items"]


def test_csv_import_matches_reviews_and_applies(
    library: ApiClient, db: Session, dispatched: list[Any]
) -> None:
    csv_text = (
        "Track Name,Artist Name(s),Album Name,Track Duration (ms),ISRC\n"
        "Get Lucky - Radio Edit,Daft Punk,Random Access Memories,248000,USQX91300108\n"  # ISRC → auto
        "Midnight City,M83,Hurry Up We're Dreaming,243000,\n"  # exact → auto (not the live version)
        "Bohemian Rapsody,Queen,,354000,\n"  # typo → review
        "Song That Does Not Exist,Nobody,,200000,\n"  # → unmatched
    )
    r = upload(library, "road.csv", csv_text, name="Road Trip")
    assert r.status_code == 201, r.text
    batch = r.json()["items"][0]
    assert batch["state"] == "queued"
    assert batch["total"] == 4
    assert ("imports.match", {"batch_id": batch["id"]}) in dispatched

    assert run_queued_imports(db) == ["ready"]
    info = library.get(f"/api/v1/imports/{batch['id']}").json()
    assert (info["matched"], info["review"], info["unmatched"]) == (2, 1, 1)
    note = library.get("/api/v1/notifications").json()["items"][0]
    assert note["category"] == "imports" and note["title"] == "Import “Road Trip” is ready"
    assert note["body"] == "2 matched, 1 to review, 1 not found." and note["data"]["import_id"] == batch["id"]

    rows = entries(library, batch["id"])
    assert rows[0]["factors"]["identifier"] == "isrc"
    assert rows[1]["track"]["title"] == "Midnight City"
    assert rows[1]["track"]["album"]["title"] == "Hurry Up, We're Dreaming"
    review = rows[2]
    assert review["status"] == "review"
    assert review["candidates"][0]["track"]["title"] == "Bohemian Rhapsody"
    assert rows[3]["status"] == "unmatched"

    # Apply before review: the review suggestion stays an unavailable slot, order preserved.
    applied = library.post(f"/api/v1/imports/{batch['id']}/apply", json={}).json()
    playlist = applied["playlist"]
    assert playlist["name"] == "Road Trip"
    assert playlist["kind"] == "imported"
    assert playlist["entry_count"] == 4
    slots = library.get(f"/api/v1/playlists/{playlist['id']}/entries").json()["items"]
    assert [s["track"]["title"] if s["track"] else s["unavailable_title"] for s in slots] == [
        "Get Lucky", "Midnight City", "Bohemian Rapsody", "Song That Does Not Exist"]  # fmt: skip

    # Accepting the review suggestion fills the playlist slot.
    library.post(f"/api/v1/imports/{batch['id']}/entries/{review['id']}/decision", json={"action": "accept"})
    slots = library.get(f"/api/v1/playlists/{playlist['id']}/entries").json()["items"]
    assert slots[2]["track"]["title"] == "Bohemian Rhapsody"
    assert library.get(f"/api/v1/imports/{batch['id']}").json()["state"] == "applied"


def test_manual_selection_reject_and_approve_all(library: ApiClient, db: Session) -> None:
    text = "Queen - Bohemian Rapsody\nNobody - Missing Song\n"
    batch = library.post("/api/v1/imports/text", json={"name": "Typed", "text": text}).json()
    run_queued_imports(db)
    rows = entries(library, batch["id"])
    tracks = {
        t["title"]: t["id"] for t in library.get("/api/v1/tracks", params={"limit": 50}).json()["items"]
    }
    # Manually pick a track for the unmatched entry, then undo by rejecting.
    chosen = library.post(f"/api/v1/imports/{batch['id']}/entries/{rows[1]['id']}/decision",
                          json={"action": "select", "track_id": tracks["Midnight City"]}).json()  # fmt: skip
    assert chosen["status"] == "matched"
    assert chosen["decision"] == "user"
    rejected = library.post(
        f"/api/v1/imports/{batch['id']}/entries/{rows[1]['id']}/decision", json={"action": "reject"}
    )
    assert rejected.json()["status"] == "rejected"
    bad = library.post(f"/api/v1/imports/{batch['id']}/entries/{rows[1]['id']}/decision",
                       json={"action": "select", "track_id": str(uuid.uuid4())})  # fmt: skip
    assert bad.status_code == 422
    info = library.post(f"/api/v1/imports/{batch['id']}/approve", json={}).json()
    assert info["matched"] == 1
    assert info["review"] == 0


def test_spotify_export_creates_one_batch_per_playlist(library: ApiClient, db: Session) -> None:
    export = {"playlists": [
        {"name": "One", "items": [{"track": {"trackName": "Midnight City", "artistName": "M83", "albumName": "x",
                                             "trackUri": "spotify:track:1eyzqe2QqGZUmfcPZtrIyt"}}]},
        {"name": "Two", "items": [{"track": {"trackName": "Get Lucky", "artistName": "Daft Punk", "albumName": "y",
                                             "trackUri": "spotify:track:69kOkLUCkxIZYexIgSG8rq"}}]},
    ]}  # fmt: skip
    r = upload(library, "Playlist1.json", json.dumps(export))
    assert [b["name"] for b in r.json()["items"]] == ["One", "Two"]
    assert run_queued_imports(db) == ["ready", "ready"]
    one = entries(library, r.json()["items"][0]["id"])[0]
    assert one["source_url"] == "https://open.spotify.com/track/1eyzqe2QqGZUmfcPZtrIyt"


def test_m3u_paths_match_files_directly(library: ApiClient, db: Session, music_dir: Path) -> None:
    path = os.path.realpath(music_dir / "m83" / "03-live.mp3")
    text = f"#EXTM3U\n#EXTINF:250,M83 - Midnight City (Live at Coachella)\n{path}\n"
    batch = upload(library, "live.m3u8", text).json()["items"][0]
    run_queued_imports(db)
    [row] = entries(library, batch["id"])
    assert row["decision"] == "file"
    assert row["track"]["title"] == "Midnight City (Live at Coachella)"


def test_retry_matches_newly_added_music(library: ApiClient, db: Session, music_dir: Path) -> None:
    batch = library.post("/api/v1/imports/text", json={"name": "Later", "text": "Kestrel - Low Tide"}).json()
    run_queued_imports(db)
    assert entries(library, batch["id"])[0]["status"] == "unmatched"
    make_flac(
        music_dir / "kestrel" / "01.flac",
        tags={"title": "Low Tide", "artist": "Kestrel"},
        sample_rate=44100,
        bits=16,
    )
    library.post("/api/v1/library/scan", json={})
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    assert library.post(f"/api/v1/imports/{batch['id']}/retry").json()["state"] == "queued"
    assert run_queued_imports(db) == ["ready"]
    assert entries(library, batch["id"])[0]["status"] == "matched"


def test_import_permissions_and_isolation(app: Any, library: ApiClient, db: Session) -> None:
    from tests.helpers import login

    batch = library.post("/api/v1/imports/text", json={"name": "Private", "text": "A - B"}).json()
    library.post("/api/v1/users", json={"username": "other", "password": "other-password", "roles": ["user"]})
    library.post(
        "/api/v1/users", json={"username": "kid", "password": "kid-password-1", "roles": ["restricted"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        other = login(c, "other", "other-password")
        assert other.get(f"/api/v1/imports/{batch['id']}").status_code == 404
        assert other.get("/api/v1/imports").json()["items"] == []
    with TestClient(app, base_url="http://testserver") as c:
        kid = login(c, "kid", "kid-password-1")
        assert kid.post("/api/v1/imports/text", json={"name": "x", "text": "A - B"}).status_code == 403


def test_spotify_url_import_explains_alternative(library: ApiClient) -> None:
    bad = library.post("/api/v1/imports/spotify", json={"url": "https://open.spotify.com/playlist/x"})
    assert bad.status_code == 422
    assert "invalid Spotify playlist" in bad.json()["error"]["message"]
    # a valid link without a Spotify connection points at the connection and the export alternative
    r = library.post(
        "/api/v1/imports/spotify", json={"url": "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"}
    )
    assert r.status_code == 422
    assert "Playlist1.json" in r.json()["error"]["message"]


def test_matching_thresholds_setting(library: ApiClient) -> None:
    cfg = library.get("/api/v1/settings/matching").json()
    assert cfg == {"auto_threshold": 95, "review_threshold": 80}
    bad = library.put("/api/v1/settings/matching", json={"auto_threshold": 80, "review_threshold": 90})
    assert bad.status_code == 422


def test_delete_import_keeps_its_playlist(library: ApiClient, db: Session) -> None:
    batch = library.post(
        "/api/v1/imports/text", json={"name": "Temp", "text": "Queen - Bohemian Rhapsody"}
    ).json()
    run_queued_imports(db)
    playlist = library.post(f"/api/v1/imports/{batch['id']}/apply", json={}).json()["playlist"]
    assert library.delete(f"/api/v1/imports/{batch['id']}").status_code == 204
    assert library.get(f"/api/v1/imports/{batch['id']}").status_code == 404
    assert library.get(f"/api/v1/playlists/{playlist['id']}").status_code == 200


def test_acquisition_settings_permissions(app: Any, library: ApiClient) -> None:
    from tests.helpers import login

    assert library.get("/api/v1/settings/acquisition").status_code == 200
    library.post(
        "/api/v1/users",
        json={"username": "curator", "password": "curator-pass", "roles": ["library_manager"]},
    )
    with TestClient(app, base_url="http://testserver") as c:
        curator = login(c, "curator", "curator-pass")
        assert curator.get("/api/v1/settings/acquisition").status_code == 403  # lacks acquisition.manage
        assert curator.get("/api/v1/settings/audio").status_code == 403
