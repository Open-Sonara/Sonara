"""Sonara Visualizer (Phase 44), the colors of covers: for songs, and for what has a cover or shows those of its songs."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    Artwork,
    AudioFile,
    Collection,
    CollectionRequirement,
    Playlist,
    PlaylistEntry,
    Track,
    User,
)
from tests import blend_helpers
from tests import visualizer_helpers as v
from tests.helpers import ApiClient, complete_setup
from tests.visualizer_helpers import API

pytestmark = pytest.mark.integration

GREEN = ("#1f7a6d", "#59c9a5", "#071324")
RED = ("#7a1f2b", "#e84a5f", "#240710")
BLUE = ("#1f3b7a", "#4a7de8", "#071024")


class World:
    """Ana (who listens), Ben (who sees nothing explicit) and three songs with covers."""

    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))
        self.green = v.covered_song(db, "Green", artist="One", colors=GREEN)
        self.red = v.covered_song(db, "Red", artist="Two", colors=RED, explicit=True)
        self.blue = v.covered_song(db, "Blue", artist="Three", colors=BLUE)

    def restrict(self, name: str) -> None:
        user = self.db.get(User, self.users[name].id)
        assert user is not None
        user.restrictions = {"hide_explicit": True, "library_root_ids": []}
        self.db.commit()


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


def colors(api: ApiClient, **asked: Any) -> list[dict[str, Any]]:
    answer = api.get(f"{API}/palette", params=asked)
    assert answer.status_code == 200, answer.text
    items: list[dict[str, Any]] = answer.json()["items"]
    return items


def _code(api: ApiClient, **asked: Any) -> int:
    return int(api.get(f"{API}/palette", params=asked).status_code)


def _own(kind: str, thing: Any, stored: tuple[str, ...]) -> dict[str, Any]:
    return {"kind": kind, "id": str(thing.id), "basis": "artwork", "primary": stored[0], "vivid": stored[1],
            "palette": list(stored)}  # fmt: skip


def _picture(db: Session, stored: dict[str, Any]) -> Artwork:
    row = Artwork(sha256=uuid.uuid4().bytes * 2, mime_type="image/webp", width=600, height=600,
                  storage_path=f"test/{uuid.uuid4()}.webp", source="user", dominant_colors=stored)  # fmt: skip
    db.add(row)
    db.commit()
    return row


# --- songs ------------------------------------------------------------------------------------------------------------------


def test_a_queue_in_the_order_asked(world: World) -> None:
    plain = v.song(world.db, "No cover")
    asked = [world.blue.id, plain.id, uuid.uuid4(), world.green.id, world.blue.id]
    found = colors(world.ana, track_id=[str(i) for i in asked])
    assert found == [
        _own("track", world.blue, BLUE),
        {
            "kind": "track",
            "id": str(plain.id),
            "basis": "none",
            "primary": None,
            "vivid": None,
            "palette": [],
        },
        _own("track", world.green, GREEN),
    ]


def test_the_cover_in_the_file_counts_before_the_albums(world: World) -> None:
    song = v.song(world.db, "Single", album=world.db.get(Album, world.green.album_id), file=True)
    audio = world.db.get(AudioFile, song.primary_audio_file_id)
    assert audio is not None
    audio.artwork_id = _picture(world.db, {"primary": RED[0], "vivid": RED[1], "palette": list(RED)}).id
    world.db.commit()
    assert colors(world.ana, track_id=str(song.id)) == [_own("track", song, RED)]


def test_only_what_somebody_may_see(world: World) -> None:
    world.restrict("ben")
    asked = [str(world.green.id), str(world.red.id)]
    assert [i["id"] for i in colors(world.ben, track_id=asked)] == asked[:1]
    assert _code(world.ben, track_id=asked[1]) == 404
    assert _code(world.ben, album_id=str(world.red.album_id)) == 404
    assert len(colors(world.ana, track_id=asked)) == 2
    world.green.deleted_at = world.green.added_at
    world.db.commit()
    assert _code(world.ana, track_id=asked[0]) == 404


@pytest.mark.parametrize(("stored", "expected"), [
    ({}, ("none", None, None, [])),
    ({"primary": "red", "vivid": "javascript:alert(1)", "palette": ["url(x)", 7, None]}, ("none", None, None, [])),
    ({"primary": "#AABBCC", "palette": ["#AABBCC", "#aabbcc", "#112233"]},
     ("artwork", "#aabbcc", "#aabbcc", ["#aabbcc", "#112233"])),
    ({"primary": "#010203", "vivid": "#040506", "palette": []},
     ("artwork", "#010203", "#040506", ["#010203", "#040506"])),
])  # fmt: skip
def test_only_colors_come_out(world: World, stored: dict[str, Any], expected: tuple[Any, ...]) -> None:
    album = world.db.get(Album, world.green.album_id)
    assert album is not None
    album.artwork_id = _picture(world.db, stored).id
    world.db.commit()
    (found,) = colors(world.ana, track_id=str(world.green.id))
    assert (found["basis"], found["primary"], found["vivid"], found["palette"]) == expected


# --- what isn't a song --------------------------------------------------------------------------------------------------------


def test_an_album_and_an_artist(world: World) -> None:
    album = world.db.get(Album, world.green.album_id)
    assert album is not None
    assert colors(world.ana, album_id=str(album.id)) == [_own("album", album, GREEN)]
    artist = world.db.get(Artist, album.album_artist_id)
    assert artist is not None
    # without a picture of their own: the cover their page shows
    (shown,) = colors(world.ana, artist_id=str(artist.id))
    assert (shown["basis"], shown["primary"], shown["palette"]) == ("covers", GREEN[0], list(GREEN))
    artist.artwork_id = _picture(world.db, {"primary": RED[0], "vivid": RED[1], "palette": list(RED)}).id
    world.db.commit()
    assert colors(world.ana, artist_id=str(artist.id)) == [_own("artist", artist, RED)]
    assert _code(world.ana, album_id=str(uuid.uuid4())) == 404
    assert _code(world.ana, artist_id=str(uuid.uuid4())) == 404


def _playlist(world: World, *tracks: Track) -> Playlist:
    row = Playlist(name="Mine", owner_id=world.users["ana"].id, position="a0")
    world.db.add(row)
    world.db.flush()
    for n, track in enumerate(tracks):
        world.db.add(PlaylistEntry(playlist_id=row.id, track_id=track.id, position=f"a{n}"))
    world.db.commit()
    return row


def test_a_playlist_shows_the_covers_in_it(world: World) -> None:
    row = _playlist(world, world.green, world.red)
    (found,) = colors(world.ana, playlist_id=str(row.id))
    assert (found["basis"], found["primary"], found["vivid"]) == ("covers", GREEN[0], GREEN[1])
    # the strong color of each first
    assert found["palette"] == [GREEN[1], RED[1], GREEN[0], RED[0], GREEN[2], RED[2]]
    assert _code(world.ben, playlist_id=str(row.id)) == 404  # it's Ana's
    row.artwork_id = _picture(world.db, {"primary": BLUE[0], "vivid": BLUE[1], "palette": list(BLUE)}).id
    world.db.commit()
    assert colors(world.ana, playlist_id=str(row.id)) == [_own("playlist", row, BLUE)]
    empty = _playlist(world)
    (nothing,) = colors(world.ana, playlist_id=str(empty.id))
    assert (nothing["basis"], nothing["palette"]) == ("none", [])
    # and only of the songs somebody may see
    row.artwork_id = None
    world.db.commit()
    world.restrict("ana")
    assert colors(world.ana, playlist_id=str(row.id))[0]["palette"] == list(GREEN)


def test_a_blend(world: World) -> None:
    db = world.db
    blend = blend_helpers.make_blend(db, world.users["ana"])
    member = blend_helpers.member(db, blend, world.users["ana"])
    blend_helpers.snapshot(db, blend, [blend_helpers.entry(world.blue, "member_favorite", members=[member])])
    (found,) = colors(world.ana, blend_id=str(blend.id))
    assert (found["basis"], found["palette"]) == ("covers", list(BLUE))
    assert _code(world.ben, blend_id=str(blend.id)) == 404
    blend.artwork_id = _picture(db, {"primary": RED[0], "vivid": RED[1], "palette": list(RED)}).id
    db.commit()
    assert colors(world.ana, blend_id=str(blend.id)) == [_own("blend", blend, RED)]


def test_a_collection_shows_what_it_has(world: World) -> None:
    db = world.db
    row = Collection(name="Everything", kind="custom", owner_id=world.users["ana"].id, scope="personal",
                     artwork_url="https://example.org/never-asked.jpg")  # fmt: skip
    db.add(row)
    db.flush()
    for n, (track, satisfaction) in enumerate(
        ((world.red, "missing"), (world.blue, "owned"), (world.green, "owned"))
    ):
        db.add(CollectionRequirement(collection_id=row.id, requirement_key=f"r{n}", identity_key=f"r{n}", kind="recording", sort_key=n,
                                     state="eligible", satisfaction=satisfaction, satisfied_track_id=track.id))  # fmt: skip
    db.commit()
    (found,) = colors(world.ana, collection_id=str(row.id))
    assert (found["basis"], found["primary"]) == ("covers", BLUE[0])
    assert found["palette"][:2] == [BLUE[1], GREEN[1]] and RED[0] not in found["palette"]
    assert _code(world.ben, collection_id=str(row.id)) == 404


# --- the route ------------------------------------------------------------------------------------------------------------------


def test_what_can_be_asked(world: World, client: TestClient) -> None:
    green, album = str(world.green.id), str(world.green.album_id)
    assert _code(world.ana) == 422
    assert _code(world.ana, track_id=green, album_id=album) == 422
    assert _code(world.ana, track_id="x") == 422
    assert _code(world.ana, track_id=[str(uuid.uuid4()) for _ in range(51)]) == 422
    assert colors(world.ana, track_id=[str(uuid.uuid4()) for _ in range(50)]) == []
    with TestClient(world.app, base_url="http://testserver") as nobody:
        assert nobody.get(f"{API}/palette", params={"track_id": green}).status_code == 401
        key = v.api_key(world.ana, "visualizer:read")
        assert nobody.get(f"{API}/palette", params={"track_id": green}, headers=key).status_code == 200
    v.set_preferences(world.db, world.users["ana"], enabled=False)
    assert _code(world.ana, track_id=green) == 409
    v.set_settings(world.db, enabled=False)
    assert _code(world.ben, track_id=green) == 409


def test_the_same_colors_arent_sent_twice(world: World) -> None:
    first = world.ana.get(f"{API}/palette", params={"track_id": str(world.green.id)})
    tag = {"If-None-Match": first.headers["etag"]}
    assert first.headers["cache-control"] == "private, no-cache"
    again = world.ana.get(f"{API}/palette", params={"track_id": str(world.green.id)}, headers=tag)
    assert again.status_code == 304 and not again.content
    album = world.db.get(Album, world.green.album_id)
    assert album is not None
    album.artwork_id = _picture(world.db, {"primary": RED[0], "vivid": RED[1], "palette": list(RED)}).id
    world.db.commit()
    assert (
        world.ana.get(f"{API}/palette", params={"track_id": str(world.green.id)}, headers=tag).status_code
        == 200
    )


def test_a_guest_of_the_demo_sees_colors(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    guest = v.demo_guest(world.app, monkeypatch)
    assert colors(guest, track_id=str(world.green.id)) == [_own("track", world.green, GREEN)]
