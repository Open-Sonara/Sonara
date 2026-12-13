"""Phase 7a: smart playlists (rules, refresh, ordering, limits), custom tags and ratings."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFeatures, LibraryScan, SmartPlaylist, Track, User, UserTrackStatistics
from sonara.services.analysis.features import ANALYZER_VERSION
from sonara.services.discovery import smart
from sonara.services.library import scanner
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


def build(root: Path) -> None:
    make_flac(root / "a.flac", tags={"title": "Pulse", "artist": "Neon Unit", "album": "Grid", "date": "2012",
                                     "genre": "House", "language": "eng"})  # fmt: skip
    make_mp3(
        root / "b.mp3",
        title="Riff Machine",
        artist="Iron Coast",
        album="Steel",
        year="2004",
        genre="Hard Rock",
    )
    make_mp3(root / "c.mp3", title="Night Swim", artist="Calm Co", album="Tide", year="1999", genre="Jazz")
    make_mp3(root / "d.mp3", title="Unsorted", artist="Somebody", album=None, year=None, genre=None)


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
    tracks = {t.title: t for t in db.scalars(select(Track))}
    features = {
        "Pulse": (126.0, 0.85, "8A"),
        "Riff Machine": (140.0, 0.9, "5B"),
        "Night Swim": (82.0, 0.2, "8A"),
    }
    for title, (bpm, energy, camelot) in features.items():
        track = tracks[title]
        db.add(AudioFeatures(audio_file_id=track.primary_audio_file_id, analyzer_version=ANALYZER_VERSION, status="ok",
                             file_size=1, file_mtime=utcnow(), bpm=bpm, energy=energy, camelot=camelot))  # fmt: skip
    old = utcnow() - timedelta(days=60)
    db.execute(update(Track).where(Track.title == "Night Swim").values(added_at=old))
    admin_user = db.scalar(select(User).where(User.username == "admin"))
    assert admin_user is not None
    db.add(UserTrackStatistics(user_id=admin_user.id, track_id=tracks["Pulse"].id, play_count=12, skip_count=1,
                               last_played_at=utcnow() - timedelta(days=2)))  # fmt: skip
    db.add(UserTrackStatistics(user_id=admin_user.id, track_id=tracks["Night Swim"].id, play_count=1,
                               last_played_at=utcnow() - timedelta(days=200)))  # fmt: skip
    db.commit()
    return admin


def ids(admin: ApiClient) -> dict[str, str]:
    return {t["title"]: t["id"] for t in admin.get("/api/v1/tracks", params={"limit": 100}).json()["items"]}


def genre(admin: ApiClient, name: str) -> str:
    return next(g["id"] for g in admin.get("/api/v1/genres").json()["items"] if g["name"] == name)


def preview(admin: ApiClient, rules: dict[str, Any], **extra: Any) -> list[str]:
    r = admin.post("/api/v1/smart-playlists/preview", json={"rules": rules, **extra})
    assert r.status_code == 200, r.text
    return [t["title"] for t in r.json()["tracks"]]


def cond(field: str, op: str, value: Any = None, value2: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {"field": field, "op": op}
    if value is not None:
        out["value"] = value
    if value2 is not None:
        out["value2"] = value2
    return out


def every(*rules: dict[str, Any]) -> dict[str, Any]:
    return {"match": "all", "rules": list(rules)}


def any_of(*rules: dict[str, Any]) -> dict[str, Any]:
    return {"match": "any", "rules": list(rules)}


def test_fields_and_operators(lib: ApiClient) -> None:
    by = {"sort": "title", "sort_direction": "asc"}
    assert preview(lib, every(cond("genre", "eq", genre(lib, "Electronic"))), **by) == [
        "Pulse"
    ]  # House is a sub-genre
    assert preview(lib, every(cond("genre", "empty")), **by) == ["Unsorted"]
    assert preview(lib, every(cond("year", "between", 2000, 2009)), **by) == ["Riff Machine"]
    assert preview(lib, every(cond("year", "ne", 2004)), **by) == [
        "Night Swim",
        "Pulse",
        "Unsorted",
    ]  # unknown too
    assert preview(lib, every(cond("artist", "contains", "coast")), **by) == ["Riff Machine"]
    assert preview(lib, every(cond("album", "empty")), **by) == ["Unsorted"]
    assert preview(lib, every(cond("bpm", "gt", 120), cond("energy", "gt", 0.7)), **by) == [
        "Pulse",
        "Riff Machine",
    ]
    assert preview(lib, every(cond("key", "eq", "8A")), **by) == ["Night Swim", "Pulse"]
    assert preview(lib, every(cond("added", "in_last", 30)), **by) == ["Pulse", "Riff Machine", "Unsorted"]
    assert preview(lib, every(cond("last_played", "not_in_last", 90)), **by) == ["Night Swim", "Riff Machine",
                                                                                 "Unsorted"]  # fmt: skip
    assert preview(lib, every(cond("last_played", "empty")), **by) == ["Riff Machine", "Unsorted"]
    month_ago = (utcnow() - timedelta(days=30)).date().isoformat()
    assert preview(lib, every(cond("added", "before", month_ago)), **by) == ["Night Swim"]
    assert preview(lib, every(cond("added", "after", month_ago)), **by) == [
        "Pulse",
        "Riff Machine",
        "Unsorted",
    ]
    assert preview(lib, every(cond("play_count", "gt", 5)), **by) == ["Pulse"]
    assert preview(lib, every(cond("format", "eq", "flac")), **by) == ["Pulse"]
    assert preview(lib, every(cond("lossless", "eq", False)), **by) == [
        "Night Swim",
        "Riff Machine",
        "Unsorted",
    ]
    assert preview(lib, every(cond("language", "eq", "en")), **by) == ["Pulse"]
    nested = any_of(cond("genre", "eq", genre(lib, "Rock")), every(cond("genre", "eq", genre(lib, "Jazz")),
                                                                   cond("energy", "lt", 0.4)))  # fmt: skip
    assert preview(lib, nested, **by) == ["Night Swim", "Riff Machine"]


def test_validation(lib: ApiClient) -> None:
    def bad(rules: Any) -> str:
        r = lib.post("/api/v1/smart-playlists/preview", json={"rules": rules})
        assert r.status_code == 422, r.text
        return r.json()["error"]["message"]

    assert "unknown field" in bad(every(cond("nope", "eq", 1)))
    assert "not available" in bad(every(cond("title", "gt", "x")))
    assert "number" in bad(every(cond("year", "gt", "soon")))
    assert "no longer exists" in bad(every(cond("genre", "eq", "00000000-0000-4000-8000-000000000000")))
    assert "Camelot" in bad(every(cond("key", "eq", "H#")))
    deep = every(every(every(every(every(cond("year", "gt", 1))))))
    assert "4 levels" in bad(deep)
    assert "at most 50" in bad(every(*[cond("year", "gt", i + 1000) for i in range(51)]))


def test_create_refresh_and_triggers(lib: ApiClient, db: Session) -> None:
    track_ids = ids(lib)
    body = {"name": "Liked lately", "rules": every(cond("favorite", "eq", True)), "sort": "title",
            "sort_direction": "asc"}  # fmt: skip
    r = lib.post("/api/v1/smart-playlists", json=body)
    assert r.status_code == 201, r.text
    created = r.json()
    playlist_id = created["playlist"]["id"]
    assert created["playlist"]["kind"] == "smart" and created["matched"] == 0
    assert created["uses_listening_data"] is True
    # Liking a track marks the owner's smart playlists dirty; opening the playlist refreshes it.
    assert lib.put(f"/api/v1/me/favorites/track/{track_ids['Pulse']}").status_code == 204
    db.expire_all()
    assert db.get(SmartPlaylist, created["playlist"]["id"]).dirty is True  # type: ignore[union-attr]
    entries = lib.get(f"/api/v1/playlists/{playlist_id}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Pulse"]
    # Entries are filled by rules only.
    add = lib.post(f"/api/v1/playlists/{playlist_id}/tracks", json={"track_ids": [track_ids["Unsorted"]]})
    assert add.status_code == 403
    # Changing the rules re-evaluates immediately; limits and order apply.
    upd = lib.put(f"/api/v1/smart-playlists/{playlist_id}", json={"rules": every(), "sort": "title",
                                                                   "sort_direction": "desc", "limit_tracks": 2})  # fmt: skip
    assert upd.status_code == 200, upd.text
    assert upd.json()["matched"] == 4
    entries = lib.get(f"/api/v1/playlists/{playlist_id}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Unsorted", "Riff Machine"]
    shuffled = lib.put(
        f"/api/v1/smart-playlists/{playlist_id}", json={"rules": every(), "sort": "random"}
    ).json()
    assert shuffled["playlist"]["entry_count"] == 4
    assert lib.post(f"/api/v1/smart-playlists/{playlist_id}/reshuffle").status_code == 200
    # A metadata edit marks every smart playlist dirty; the background task refreshes them.
    lib.patch(f"/api/v1/tracks/{track_ids['Unsorted']}", json={"year": 1985})
    db.expire_all()
    assert db.get(SmartPlaylist, created["playlist"]["id"]).dirty is True  # type: ignore[union-attr]
    assert smart.refresh_due() >= 1
    # Duplicating gives an ordinary, editable copy.
    copy = lib.post(f"/api/v1/playlists/{playlist_id}/duplicate", json={}).json()
    assert copy["kind"] == "custom" and copy["entry_count"] == 4


def test_rules_with_deleted_references_report_an_error(lib: ApiClient, db: Session) -> None:
    custom = lib.post("/api/v1/genres", json={"name": "Vaporwave"}).json()
    r = lib.post(
        "/api/v1/smart-playlists", json={"name": "Vapor", "rules": every(cond("genre", "eq", custom["id"]))}
    )
    assert r.status_code == 201
    playlist_id = r.json()["playlist"]["id"]
    assert lib.delete(f"/api/v1/genres/{custom['id']}").status_code == 200
    refreshed = lib.post(f"/api/v1/smart-playlists/{playlist_id}/refresh").json()
    assert refreshed["error"] == "Genre not found."


def test_tags_and_ratings(lib: ApiClient) -> None:
    track_ids = ids(lib)
    road = lib.post("/api/v1/tags", json={"name": "Road Trip"}).json()
    assert lib.post("/api/v1/tags", json={"name": "road trip"}).status_code == 409
    tagged = lib.put(f"/api/v1/tracks/{track_ids['Pulse']}/tags", json={"tag_ids": [road["id"]]})
    assert tagged.status_code == 200 and tagged.json()["items"][0]["track_count"] == 1
    bulk = lib.post("/api/v1/tracks/bulk-tags", json={"track_ids": [track_ids["Riff Machine"], track_ids["Pulse"]],
                                                       "add_tag_ids": [road["id"]]})  # fmt: skip
    assert bulk.json() == {"updated": 2}
    assert preview(lib, every(cond("tag", "eq", road["id"])), sort="title", sort_direction="asc") == ["Pulse",
                                                                                                     "Riff Machine"]  # fmt: skip
    assert {t["title"] for t in lib.get("/api/v1/tracks", params={"tag_id": road["id"]}).json()["items"]} == {
        "Pulse", "Riff Machine"}  # fmt: skip
    meta = lib.get(f"/api/v1/tracks/{track_ids['Pulse']}/metadata").json()
    assert meta["fields"]["tags"]["value"] == [{"id": road["id"], "name": "Road Trip"}]
    assert (
        lib.put(f"/api/v1/me/ratings/track/{track_ids['Night Swim']}", json={"rating": 5}).status_code == 204
    )
    assert (
        lib.put(f"/api/v1/me/ratings/track/{track_ids['Night Swim']}", json={"rating": 9}).status_code == 422
    )
    rated = {
        t["title"]: t["rating"] for t in lib.get("/api/v1/tracks", params={"limit": 100}).json()["items"]
    }
    assert rated["Night Swim"] == 5 and rated["Pulse"] is None
    hidden_gems = every(cond("rating", "gt", 3), cond("play_count", "lt", 5))
    assert preview(lib, hidden_gems) == ["Night Swim"]
    assert lib.delete(f"/api/v1/me/ratings/track/{track_ids['Night Swim']}").status_code == 204
    assert preview(lib, hidden_gems) == []
    assert lib.delete(f"/api/v1/tags/{road['id']}").status_code == 204


def test_catalog_and_templates(lib: ApiClient) -> None:
    catalog = lib.get("/api/v1/smart-playlists/fields").json()
    names = {f["name"] for f in catalog["fields"]}
    assert {
        "genre",
        "mood",
        "bpm",
        "key",
        "energy",
        "last_played",
        "favorite",
        "rating",
        "tag",
        "format",
    } <= names
    assert "random" in catalog["sorts"]
    items = lib.get("/api/v1/smart-playlists/templates").json()["items"]
    assert {t["name"] for t in items} >= {"Recently Added", "Liked, not played lately", "My 2000s Collection",
                                          "Hidden Gems", "Gaming Mix", "Late Night", "Workout Mix"}  # fmt: skip
    for template in items:  # every template is a valid rule set
        r = lib.post(
            "/api/v1/smart-playlists/preview", json={"rules": template["rules"], "sort": template["sort"]}
        )
        assert r.status_code == 200, (template["name"], r.text)
    gaming = next(t for t in items if t["name"] == "Gaming Mix")
    assert list(preview(lib, gaming["rules"], sort="title", sort_direction="asc")) == [
        "Pulse",
        "Riff Machine",
    ]
