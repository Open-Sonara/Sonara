"""Search ranking: a result's own name first, then what you play most, and the top result."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan, Track, User, UserTrackStatistics
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    make_mp3(music_dir / "broken.mp3", title="Broken", artist="The Devil Wears Prada", album="Color Decay")
    # Many songs by an artist whose name has the word: they used to fill the list ahead of the song called "Broken".
    for n in range(12):
        make_mp3(
            music_dir / f"silence-{n}.mp3", title=f"Wake Up {n}", artist="A Broken Silence", album="Silence"
        )
    make_mp3(
        music_dir / "boulevard.mp3", title="Boulevard of Broken Dreams", artist="2 Shadows", album="Dreams"
    )
    make_mp3(
        music_dir / "thunder.mp3", title="Days of Thunder", artist="Blessed By A Broken Heart", album="Pedal"
    )
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.commit()
    return admin


def _search(admin: ApiClient, q: str, limit: int = 5) -> dict[str, Any]:
    response = admin.get("/api/v1/search", params={"q": q, "limit": limit})
    assert response.status_code == 200, response.text
    return response.json()


def _play(db: Session, title: str, plays: int) -> str:
    user = db.scalar(select(User).where(User.username == "admin"))
    track = db.scalar(select(Track).where(Track.title == title))
    assert user is not None and track is not None
    db.add(UserTrackStatistics(user_id=user.id, track_id=track.id, play_count=plays, complete_count=plays))
    db.commit()
    return str(track.id)


def test_a_song_called_what_you_searched_for_comes_first(lib: ApiClient, db: Session) -> None:
    found = _search(lib, "broken")
    titles = [t["title"] for t in found["tracks"]]
    # The exact title, then a title with the word, then songs found through their artist's name.
    assert titles[:2] == ["Broken", "Boulevard of Broken Dreams"], titles
    assert found["top"]["kind"] == "track" and found["top"]["id"] == found["tracks"][0]["id"]
    # Spelling, case and punctuation don't matter for the exact match.
    assert _search(lib, "BROKEN!")["tracks"][0]["title"] == "Broken"
    # A title that starts with the words comes before one that only contains them.
    assert next(t["title"] for t in _search(lib, "days of")["tracks"]) == "Days of Thunder"
    # An artist's exact name makes the artist the top result.
    prada = _search(lib, "the devil wears prada")
    assert prada["top"]["kind"] == "artist"
    assert (
        prada["artists"][0]["name"] == "The Devil Wears Prada"
        and prada["top"]["id"] == prada["artists"][0]["id"]
    )
    assert _search(lib, "silence")["artists"][0]["name"] == "A Broken Silence"


def test_what_you_play_most_rises(lib: ApiClient, db: Session) -> None:
    # A few plays don't lift a song that only contains the word above the exact title...
    _play(db, "Boulevard of Broken Dreams", 3)
    assert [t["title"] for t in _search(lib, "broken")["tracks"]][:2] == [
        "Broken",
        "Boulevard of Broken Dreams",
    ]
    # ...but a song played a lot does, and becomes the top result.
    db.query(UserTrackStatistics).delete()
    db.commit()
    boulevard = _play(db, "Boulevard of Broken Dreams", 120)
    found = _search(lib, "broken")
    assert found["tracks"][0]["title"] == "Boulevard of Broken Dreams"
    assert found["top"] == {"kind": "track", "id": boulevard}
    # Among songs found through their artist's name, the one played most comes first.
    played = _play(db, "Wake Up 7", 40)
    silence = [t["id"] for t in _search(lib, "broken silence", limit=13)["tracks"]]
    assert silence[0] == played
    # Plays are personal: another listener sees the plain order.
    created = lib.post(
        "/api/v1/users", json={"username": "bob", "password": "bob-password-1", "roles": ["user"]}
    )
    assert created.status_code == 201, created.text
    bob = login(lib.client, "bob", "bob-password-1")
    assert next(t["title"] for t in _search(bob, "broken")["tracks"]) == "Broken"


def test_nothing_that_merely_looks_alike_is_the_top_result(lib: ApiClient) -> None:
    found = _search(lib, "brokn")  # a near spelling still finds things, but none of them is called that
    assert found["tracks"] and found["top"] is None
