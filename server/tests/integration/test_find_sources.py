"""Finding YouTube sources for imported tracks that are not in the library (e.g. from a Spotify export)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import ImportBatch
from sonara.services.imports import find
from sonara.services.imports import service as import_service
from tests.helpers import ApiClient, login
from tests.integration.fakes import FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration

OFFICIAL, LIVE, CLIP, OTHER = "offiaudio01", "livevers001", "musicvideo1", "otherssong1"

SPOTIFY_EXPORT = {
    "playlists": [
        {
            "name": "From Spotify",
            "items": [
                {"track": {"trackName": "Neon Rain", "artistName": "Nova Lines", "albumName": "Night Signals",
                           "trackUri": "spotify:track:0aaaaaaaaaaaaaaaaaaaaa"}},
                {"track": {"trackName": "Glass Garden", "artistName": "Kestrel", "albumName": "Field Notes",
                           "trackUri": "spotify:track:0bbbbbbbbbbbbbbbbbbbbb"}},
            ],
        }
    ]
}  # fmt: skip


def run_queued(db: Session) -> None:
    db.expire_all()
    for batch_id, options in db.execute(
        select(ImportBatch.id, ImportBatch.options).where(ImportBatch.state == "queued")
    ).all():
        if (options or {}).get("find"):
            find.run_find(batch_id)
        else:
            import_service.run_matching(batch_id)


@pytest.fixture
def spotify_import(setup: dict[str, Any], fake: FakeProvider, db: Session) -> dict[str, Any]:
    admin: ApiClient = setup["admin"]
    # Exports carry no durations; a CSV (Exportify) would. Use the CSV path to get exact durations.
    csv_text = ("Track Name,Artist Name(s),Album Name,Track Duration (ms)\n"
                "Neon Rain,Nova Lines,Night Signals,215000\nGlass Garden,Kestrel,Field Notes,198000\n")  # fmt: skip
    r = admin.post("/api/v1/imports/file", files={"file": ("spotify.csv", csv_text.encode())})
    assert r.status_code == 201, r.text
    batch = r.json()["items"][0]
    run_queued(db)
    fake.add(
        OFFICIAL,
        "Neon Rain",
        uploader="Nova Lines - Topic",
        artist="Nova Lines",
        track="Neon Rain",
        duration_s=215,
    )
    fake.add(LIVE, "Nova Lines - Neon Rain (Live in Berlin)", uploader="Fan Uploads", duration_s=260)
    fake.add(CLIP, "Kestrel - Glass Garden (Official Video)", uploader="KestrelVEVO", duration_s=236)
    fake.add(OTHER, "Some Other Song", uploader="Somebody", duration_s=198)
    fake.search_results = {"nova lines neon rain": [LIVE, OFFICIAL], "kestrel glass garden": [CLIP, OTHER]}
    return {"admin": admin, "batch": batch}


def entries(api: ApiClient, batch_id: str) -> list[dict[str, Any]]:
    return api.get(f"/api/v1/imports/{batch_id}/entries").json()["items"]


def test_find_picks_the_right_version_without_downloading(spotify_import: dict[str, Any], fake: FakeProvider,
                                                         db: Session) -> None:  # fmt: skip
    admin, batch = spotify_import["admin"], spotify_import["batch"]
    r = admin.post(f"/api/v1/imports/{batch['id']}/find", json={"all_unmatched": True})
    assert r.status_code == 202, r.text
    assert r.json()["searching"] == 2
    run_queued(db)
    neon, glass = entries(admin, batch["id"])
    assert neon["found_url"] == f"https://www.youtube.com/watch?v={OFFICIAL}"
    assert neon["found_score"] == 100
    live = next(c for c in neon["found_candidates"] if LIVE in c["url"])
    assert live["factors"]["version_mismatch"] == ["live"]
    # The music video is 38 s longer than the Spotify track: listed with the reason, but not proposed.
    best_glass = glass["found_candidates"][0]
    assert best_glass["url"].endswith(CLIP)
    assert best_glass["factors"]["duration_delta_s"] == 38
    assert glass["found_score"] == 75
    assert glass["found_url"] is None
    info = admin.get(f"/api/v1/imports/{batch['id']}").json()
    assert info["find"]["found"] == 1
    assert info["find"]["queued"] == 0
    assert fake.acquired == []


def test_find_and_download_confident_matches(
    spotify_import: dict[str, Any], fake: FakeProvider, db: Session
) -> None:
    admin, batch = spotify_import["admin"], spotify_import["batch"]
    applied = admin.post(f"/api/v1/imports/{batch['id']}/apply", json={}).json()
    # Without an authorization nothing downloads.
    admin.post(f"/api/v1/imports/{batch['id']}/find", json={"all_unmatched": True, "download": True})
    run_queued(db)
    assert admin.get(f"/api/v1/imports/{batch['id']}").json()["find"]["not_authorized"] == 1
    grant(admin, "provider")
    admin.post(f"/api/v1/imports/{batch['id']}/find", json={"all_unmatched": True, "download": True})
    run_queued(db)
    info = admin.get(f"/api/v1/imports/{batch['id']}").json()
    assert info["find"]["queued"] == 1  # only the confident (official audio) match
    assert run_jobs(db) == ["completed"]
    assert fake.acquired == [OFFICIAL]
    slots = admin.get(f"/api/v1/playlists/{applied['playlist']['id']}/entries").json()["items"]
    assert slots[0]["track"]["title"] == "Neon Rain"
    assert slots[1]["track"] is None

    # The uncertain one can be downloaded deliberately after review.
    glass = entries(admin, batch["id"])[1]
    job = admin.post(f"/api/v1/imports/{batch['id']}/entries/{glass['id']}/acquire",
                     json={"url": glass["found_candidates"][0]["url"]})  # fmt: skip
    assert job.status_code == 201, job.text
    assert run_jobs(db) == ["completed"]
    slots = admin.get(f"/api/v1/playlists/{applied['playlist']['id']}/entries").json()["items"]
    assert slots[1]["track"]["title"] == "Glass Garden"


def test_spotify_export_entries_can_be_found(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    batch = admin.post(
        "/api/v1/imports/file", files={"file": ("Playlist1.json", json.dumps(SPOTIFY_EXPORT).encode())}
    ).json()["items"][0]
    run_queued(db)
    fake.add(
        OFFICIAL,
        "Neon Rain",
        uploader="Nova Lines - Topic",
        artist="Nova Lines",
        track="Neon Rain",
        duration_s=215,
    )
    fake.search_results = {"nova lines neon rain": [OFFICIAL]}
    admin.post(f"/api/v1/imports/{batch['id']}/find", json={"all_unmatched": True})
    run_queued(db)
    neon = entries(admin, batch["id"])[0]
    # Exports have no duration, so the exact title + artist match decides.
    assert neon["found_score"] == 100
    assert "duration" not in neon["found_candidates"][0]["factors"]


def test_find_permissions_and_busy_state(app: Any, spotify_import: dict[str, Any], db: Session) -> None:
    admin, batch = spotify_import["admin"], spotify_import["batch"]
    assert admin.post(f"/api/v1/imports/{batch['id']}/find", json={}).status_code == 422
    admin.post(f"/api/v1/imports/{batch['id']}/find", json={"all_unmatched": True})
    assert admin.post(f"/api/v1/imports/{batch['id']}/find", json={"all_unmatched": True}).status_code == 409
    admin.post("/api/v1/users", json={"username": "fan", "password": "fan-password1", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        fan = login(c, "fan", "fan-password1")
        own = fan.post("/api/v1/imports/text", json={"name": "Mine", "text": "Nova Lines - Neon Rain"}).json()
        run_queued(db)
        r = fan.post(f"/api/v1/imports/{own['id']}/find", json={"all_unmatched": True, "download": True})
        assert r.status_code == 403
        assert fan.post(f"/api/v1/imports/{own['id']}/find", json={"all_unmatched": True}).status_code == 202


# --- choosing at creation what happens after matching ----------------------------------------------------------


CSV_TWO_MISSING = ("Track Name,Artist Name(s),Album Name,Track Duration (ms)\n"
                   "Neon Rain,Nova Lines,Night Signals,215000\nGlass Garden,Kestrel,Field Notes,198000\n")  # fmt: skip


def _sources(fake: FakeProvider) -> None:
    fake.add(OFFICIAL, "Neon Rain", uploader="Nova Lines - Topic", artist="Nova Lines", track="Neon Rain",
             duration_s=215)  # fmt: skip
    fake.add(CLIP, "Kestrel - Glass Garden (Official Video)", uploader="KestrelVEVO", duration_s=236)
    fake.search_results = {"nova lines neon rain": [OFFICIAL], "kestrel glass garden": [CLIP]}


def test_import_can_look_for_missing_tracks_after_matching(setup: dict[str, Any], fake: FakeProvider,
                                                           db: Session) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    _sources(fake)
    r = admin.post("/api/v1/imports/file", files={"file": ("mix.csv", CSV_TWO_MISSING.encode())},
                   data={"after_match": "find"})  # fmt: skip
    assert r.status_code == 201, r.text
    batch = r.json()["items"][0]
    assert batch["after_match"] == "find"
    run_queued(db)  # matching, which queues the source search by itself
    info = admin.get(f"/api/v1/imports/{batch['id']}").json()
    assert info["state"] == "queued" and info["find"]["auto"] is True
    run_queued(db)  # the search
    info = admin.get(f"/api/v1/imports/{batch['id']}").json()
    assert info["state"] == "ready"
    assert info["find"]["found"] == 1 and info["find"]["queued"] == 0
    assert fake.acquired == []
    # It runs once: matching again (retry) doesn't search again.
    assert admin.post(f"/api/v1/imports/{batch['id']}/retry").status_code == 200
    searches = len(fake.searches)
    assert import_service.run_matching(uuid.UUID(batch["id"])) == "ready"
    assert len(fake.searches) == searches


def test_import_can_download_missing_tracks_after_matching(setup: dict[str, Any], fake: FakeProvider,
                                                           db: Session) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    _sources(fake)
    grant(admin, "provider")
    r = admin.post("/api/v1/imports/file", files={"file": ("wanted.csv", CSV_TWO_MISSING.encode())},
                   data={"after_match": "download"})  # fmt: skip
    batch = r.json()["items"][0]
    assert batch["after_match"] == "download"
    run_queued(db)
    run_queued(db)
    info = admin.get(f"/api/v1/imports/{batch['id']}").json()
    assert info["find"]["queued"] == 1  # only the confident match; the music video waits for review
    assert run_jobs(db) == ["completed"]
    assert fake.acquired == [OFFICIAL]


def test_youtube_import_downloads_its_own_missing_videos(setup: dict[str, Any], fake: FakeProvider,
                                                         db: Session) -> None:  # fmt: skip
    from sonara.providers.acquisition import youtube
    from sonara.providers.acquisition.base import CollectionInfo
    from tests.integration.fakes import PLAYLIST, V1, V2

    admin: ApiClient = setup["admin"]
    fake.add(V1, "Midnight City", uploader="M83 - Topic", artist="M83", track="Midnight City", duration_s=200)
    fake.add(V2, "Nova Lines - Afterglow", uploader="Nova Lines")
    fake.collection = CollectionInfo(ref=youtube.playlist(PLAYLIST), title="Fresh Finds", uploader="Me",
                                     entries=[fake.media[V1], fake.media[V2]])  # fmt: skip
    grant(admin, "playlist", f"https://www.youtube.com/playlist?list={PLAYLIST}")
    r = admin.post("/api/v1/imports/youtube", json={"url": f"https://www.youtube.com/playlist?list={PLAYLIST}",
                                                    "after_match": "download"})  # fmt: skip
    assert r.status_code == 201, r.text
    run_queued(db)
    info = admin.get(f"/api/v1/imports/{r.json()['id']}").json()
    assert info["state"] == "ready"
    assert info["after_match_result"] == {"queued": 1, "already_present": 0, "not_authorized": 0}
    assert fake.searches == []  # the playlist's own video, no search
    assert run_jobs(db) == ["completed"]
    assert fake.acquired == [V2]


def test_after_match_choice_is_checked_up_front(app: Any, setup: dict[str, Any]) -> None:
    admin: ApiClient = setup["admin"]
    bad = admin.post("/api/v1/imports/text", json={"name": "X", "text": "A - B", "after_match": "everything"})
    assert bad.status_code == 422
    admin.post("/api/v1/users", json={"username": "fan", "password": "fan-password1", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        fan = login(c, "fan", "fan-password1")
        # Downloading needs the permission; looking for sources doesn't.
        r = fan.post(
            "/api/v1/imports/text", json={"name": "Mine", "text": "A - B", "after_match": "download"}
        )
        assert r.status_code == 403
        r = fan.post("/api/v1/imports/text", json={"name": "Mine", "text": "A - B", "after_match": "find"})
        assert r.status_code == 201
