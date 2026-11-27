"""Phase 7c: understanding search phrases, extra result groups, suggestions and recent searches."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import LibraryScan, Track
from sonara.services.discovery import query
from sonara.services.library import scanner
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    make_flac(music_dir / "a.flac", tags={"title": "Pulse", "artist": "Daft Punk", "album": "Grid", "date": "2013",
                                          "genre": "Electronic", "mood": "Chill"})  # fmt: skip
    make_mp3(music_dir / "b.mp3", title="Riff", artist="Iron Coast", album="Steel", year="2004", genre="Rock",
             seconds=4.0)  # fmt: skip
    make_mp3(music_dir / "c.mp3", title="Old Groove", artist="Daft Punk", album="Homework", year="1997",
             genre="House")  # fmt: skip
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.execute(
        update(Track).where(Track.title == "Old Groove").values(added_at=utcnow() - timedelta(days=90))
    )
    db.commit()
    return admin


def labels(db: Session, text: str) -> tuple[list[str], str]:
    parsed = query.parse(db, text)
    return [c.label for c in parsed.conditions], parsed.text


def test_phrases(lib: ApiClient, db: Session) -> None:
    assert labels(db, "Electronic music from the 2010s") == (["Electronic", "the 2010s"], "")
    assert labels(db, "chill songs under four minutes") == (["Relaxed", "under 4 min"], "")
    assert labels(db, "unplayed rock tracks") == (["never played", "Rock"], "")
    assert labels(db, "recently added FLAC music") == (["added in the last 30 days", "FLAC"], "")
    assert labels(db, "favorite songs by Daft Punk") == (["liked", "by daft punk"], "")
    assert labels(db, "japanese '90s") == (["Japanese", "the 1990s"], "")
    assert labels(db, "pulse electronic") == (["Electronic"], "pulse")
    assert labels(db, "hip hop") == (["Hip-hop"], "")
    assert labels(db, "just words") == ([], "just words")


def test_search_extras(lib: ApiClient) -> None:
    r = lib.get("/api/v1/search/extras", params={"q": "electronic by daft punk"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert [c["label"] for c in data["interpretation"]["chips"]] == ["Electronic", "by daft punk"]
    assert [t["title"] for t in data["interpretation"]["tracks"]] == [
        "Old Groove",
        "Pulse",
    ]  # House is electronic
    genres = lib.get("/api/v1/search/extras", params={"q": "electronic"}).json()["genres"]
    assert genres[0]["name"] == "Electronic"
    unplayed_rock = lib.get("/api/v1/search/extras", params={"q": "unplayed rock"}).json()["interpretation"]
    assert unplayed_rock["matched"] == 1 and unplayed_rock["tracks"][0]["title"] == "Riff"
    new_flac = lib.get("/api/v1/search/extras", params={"q": "recently added flac"}).json()["interpretation"]
    assert [t["title"] for t in new_flac["tracks"]] == ["Pulse"]
    plain = lib.get("/api/v1/search/extras", params={"q": "nothing understood here"}).json()
    assert plain["interpretation"] is None
    moods = lib.get("/api/v1/search/extras", params={"q": "relax"}).json()
    assert {m["name"] for m in moods["moods"]} >= {"Relaxed", "Relaxing"}
    playlist = lib.post("/api/v1/playlists", json={"name": "Electronic Evenings"}).json()
    found = lib.get("/api/v1/search/extras", params={"q": "evenings"}).json()["playlists"]
    assert [p["id"] for p in found] == [playlist["id"]]


def test_suggestions_and_recent(lib: ApiClient) -> None:
    items = lib.get("/api/v1/search/suggest", params={"q": "da"}).json()["items"]
    assert items[0] == {"type": "artist", "id": items[0]["id"], "label": "Daft Punk"}
    assert {i["type"] for i in lib.get("/api/v1/search/suggest", params={"q": "el"}).json()["items"]} >= {
        "genre"
    }
    assert lib.get("/api/v1/search/recent").json() == {"items": []}
    lib.post("/api/v1/search/recent", json={"query": "daft punk"})
    lib.post("/api/v1/search/recent", json={"query": "unplayed rock"})
    assert lib.post("/api/v1/search/recent", json={"query": "Daft  Punk"}).json()["items"] == ["Daft Punk",
                                                                                              "unplayed rock"]  # fmt: skip
    assert lib.delete("/api/v1/search/recent").status_code == 204
    assert lib.get("/api/v1/search/recent").json() == {"items": []}
