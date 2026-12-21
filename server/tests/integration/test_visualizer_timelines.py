"""Sonara Visualizer (Phase 44), timelines with a database: making and changing them, who sees what, lists, which one plays and
what happens when the song changes. Files, proposals and packages: ``test_visualizer_timeline_files.py``."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, Track, User, VisualizerTimeline
from sonara.services.library import catalog as library
from sonara.services.library.duplicates import merge_track_into
from sonara.services.visualizer import catalog, refs, timelines
from sonara.services.visualizer import timeline_documents as documents
from tests import visualizer_helpers as v
from tests.helpers import ApiClient, complete_setup
from tests.visualizer_files import music_root
from tests.visualizer_helpers import API

pytestmark = pytest.mark.integration

URL = f"{API}/timelines"
BUILTIN = catalog.default_ref()
ISRC = "USRC17607839"
Json = dict[str, Any]


class World:
    """An administrator, Ana and Ben who listen, and a song."""

    def __init__(self, app: Any, client: TestClient, db: Session, folder: Path) -> None:
        self.app, self.db, self.folder = app, db, folder
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))
        self.song = v.covered_song(db, "Night Drive", artist="The Band", duration_ms=200_000)
        self.titled(self.song, "Night Drive")

    def track(
        self,
        title: str,
        seconds: float = 200,
        *,
        artist: str = "The Band",
        explicit: bool = False,
        **ids: Any,
    ) -> Track:
        track = v.song(self.db, title, artist=artist, duration_ms=round(seconds * 1000), explicit=explicit)
        for key, value in ids.items():
            setattr(track, key, value)
        self.titled(track, title)
        return track

    def titled(self, track: Track, title: str) -> None:
        """With what the search for titles looks at, as a scan leaves it."""
        track.title, track.title_normalized = title, title.lower()
        self.db.flush()
        library.refresh_search_text(self.db, track)
        self.db.commit()

    def file(self, track: Track, digest: str = "ab" * 32) -> AudioFile:
        """The row of a file behind a song."""
        audio = AudioFile(
            track_id=track.id, library_root_id=music_root(self.db, self.folder).id, relative_path=f"{uuid.uuid4()}.flac",
            size_bytes=1000, mtime=datetime(2024, 1, 1, tzinfo=UTC), codec="flac", container="flac",
            content_hash=bytes.fromhex(digest),
        )  # fmt: skip
        self.db.add(audio)
        self.db.flush()
        track.primary_audio_file_id = audio.id
        self.db.commit()
        return audio

    def add(self, api: ApiClient, track: Track | None = None, status: int = 201, **body: Any) -> Json:
        answer = api.post(URL, json={"track_id": str((track or self.song).id), **body})
        assert answer.status_code == status, answer.text
        made: Json = answer.json()["timeline" if status == 201 else "error"]
        return made

    def user(self, name: str) -> User:
        found = self.db.get(User, self.users[name].id)
        assert found is not None
        return found

    def hide_explicit(self, name: str) -> None:
        self.user(name).restrictions = {"hide_explicit": True, "library_root_ids": []}
        self.db.commit()

    def length(self, ms: int, track: Track | None = None) -> None:
        (track or self.song).duration_ms = ms
        self.db.commit()


@pytest.fixture
def world(app: Any, client: TestClient, db: Session, music_dir: Path) -> World:
    return World(app, client, db, music_dir)


def doc(**changes: Any) -> Json:
    return {
        "format": documents.FORMAT, "version": 1, "meta": {"name": "Lights at night"},
        "markers": [{"id": "drop", "time": 60, "end": 90, "kind": "drop", "label": "There", "basis": "person"}],
        "tracks": [{"id": "t1", "target": "preset", "enabled": True, "keys": [{"time": 0, "value": BUILTIN, "ease": "hold"}]}],
        **changes,
    }  # fmt: skip


def file_of(**recording: Any) -> Json:
    return doc(recording={"title": "Night Drive", "artist": "The Band", "duration": 200, **recording})


def fails(answer: Any, status: int, code: str, reason: str | None = None) -> Json:
    assert answer.status_code == status, answer.text
    error: Json = answer.json()["error"]
    assert error["code"] == code, error
    if reason is not None:
        assert error["details"]["reason"] == reason, error
    return error


def get(api: ApiClient, ident: Any) -> Json:
    answer = api.get(f"{URL}/{ident}")
    assert answer.status_code == 200, answer.text
    found: Json = answer.json()
    return found


def change(api: ApiClient, row: Json, status: int = 200, **changes: Any) -> Json:
    answer = api.patch(f"{URL}/{row['id']}", json={"version": row["version"], **changes})
    assert answer.status_code == status, answer.text
    found: Json = answer.json()["timeline" if status == 200 else "error"]
    return found


def playing(api: ApiClient, *tracks: Track | uuid.UUID) -> list[Json]:
    ids = [str(t.id if isinstance(t, Track) else t) for t in tracks]
    answer = api.get(f"{URL}/for-track", params={"ids": ids})
    assert answer.status_code == 200, answer.text
    items: list[Json] = answer.json()["items"]
    return items


# --- making and changing ----------------------------------------------------------------------------------------------------


def test_one_from_nothing(world: World) -> None:
    made = world.add(world.ana)
    assert made["name"] == "Night Drive" and made["version"] == 1 and made["origin"] == "own"
    assert made["mine"] and made["enabled"] and made["visibility"] == "private" and made["shared_by"] is None
    assert made["track"]["id"] == str(world.song.id) and made["track_state"] == "linked"
    assert made["track"]["artist"] == "The Band" and made["track"]["artwork_url"]
    assert not made["needs_check"] and made["off_ms"] == 0 and made["package"] is None
    assert made["document"] == {
        "format": documents.FORMAT, "version": 1,
        "meta": {"name": "Night Drive", "description": "", "author": "", "license": ""},
        "recording": {"title": "Night Drive", "artist": "The Band", "duration": 200.0}, "markers": [], "tracks": [],
    }  # fmt: skip
    assert get(world.ana, made["id"]) == made


def test_the_server_says_which_recording(world: World) -> None:
    mbid = uuid.uuid4()
    world.song.isrc, world.song.musicbrainz_recording_id = ISRC, mbid
    world.file(world.song)
    lie = doc(
        recording={"title": "Another song", "artist": "Somebody", "duration": 1, "isrc": "GBAYE0601498"}
    )
    made = world.add(world.ana, document=lie)
    known = {"title": "Night Drive", "artist": "The Band", "isrc": ISRC, "mbid": str(mbid)}
    assert made["recording"] == {**known, "duration_ms": 200_000}
    assert made["document"]["recording"] == {**known, "duration": 200.0}
    row = world.db.scalars(select(VisualizerTimeline)).one()
    assert row.recording["sha256"] == "ab" * 32 and "recording" not in row.document


def test_changing_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    made = world.add(world.ana, document=doc())
    assert made["name"] == "Lights at night" and made["markers"] == 1 and made["tracks"] == 1
    assert [p["ref"] for p in made["presets"]] == [BUILTIN] and made["presets"][0]["name"]
    with v.recorded_events(monkeypatch) as seen:
        named = change(world.ana, made, name="Another name", enabled=False)
    assert named["name"] == named["document"]["meta"]["name"] == "Another name" and not named["enabled"]
    assert named["version"] == 2 and named["document"]["markers"] == made["document"]["markers"]
    sent = seen.of("visualizer.settings.updated")
    assert sent == [{"what": "timelines", "timeline_id": made["id"], "version": 2}]
    # saved from an older version
    error = change(world.ana, made, status=409, name="Mine")
    assert error["code"] == "conflict" and error["details"] == {"current_version": 2, "reason": "version"}
    changed = change(world.ana, named, document=doc(markers=[]))
    assert changed["markers"] == 0 and changed["name"] == "Lights at night" and not changed["enabled"]
    assert world.ana.delete(f"{URL}/{made['id']}").status_code == 204
    assert world.ana.get(f"{URL}/{made['id']}").status_code == 404


def test_what_isnt_stored(world: World) -> None:
    given = doc(lyrics=["la la la"], audio="UklGRg==")
    given["markers"][0]["note"] = "x"
    answer = world.ana.post(URL, json={"track_id": str(world.song.id), "document": given})
    assert answer.status_code == 201
    assert {n["path"] for n in answer.json()["notes"]} == {"lyrics", "audio", "markers.0.note"}
    assert "la la" not in answer.text and "UklG" not in answer.text


@pytest.mark.parametrize(("changes", "where"), [
    ({"format": "sonara.visualizer.preset"}, "document.format"),
    ({"version": 2}, "document.version"),
    ({"markers": [{"id": "a", "time": -1}]}, "document.markers.0.time"),
    ({"tracks": [{"id": "a", "target": "window.location", "keys": []}]}, "document.tracks.0.target"),
    ({"meta": {"name": "x" * 101}}, "document.meta.name"),
])  # fmt: skip
def test_what_is_refused(world: World, changes: Json, where: str) -> None:
    answer = world.ana.post(URL, json={"track_id": str(world.song.id), "document": doc(**changes)})
    assert where in fails(answer, 422, "validation_error")["details"]["fields"]
    assert world.db.scalar(select(func.count()).select_from(VisualizerTimeline)) == 0
    made = world.add(world.ana)
    assert where in change(world.ana, made, status=422, document=doc(**changes))["details"]["fields"]
    assert get(world.ana, made["id"]) == made


def test_bodies_nobody_should_send(world: World) -> None:
    song = str(world.song.id)
    deep = '{"track_id":"' + song + '","document":{"markers":' + "[" * 5000 + "]" * 5000 + "}}"
    assert world.ana.post(URL, content=deep, headers={"Content-Type": "application/json"}).status_code == 422
    large = {"track_id": song, "document": doc(junk="x" * 400_000)}
    assert world.ana.post(URL, json=large).status_code == 413
    for body in ({"track_id": "x"}, {}, [], {"track_id": song, "document": "x"}, {"track_id": song, "visibility": "public"},
                 {"track_id": song, "name": "x\x00"}, {"track_id": str(uuid.uuid4())}):  # fmt: skip
        assert world.ana.post(URL, json=body).status_code == 422, body
    assert world.ana.patch(f"{URL}/{uuid.uuid4()}", json={"version": 1}).status_code == 404
    assert world.ana.get(f"{URL}/nope").status_code == 422
    assert world.ana.get(URL, params={"cursor": "nonsense"}).status_code == 400
    assert world.ana.get(URL, params={"limit": 51}).status_code == 422


def test_how_many_you_can_have(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timelines, "MAX_TIMELINES", 2)
    first = world.add(world.ana)
    world.add(world.ana)
    assert world.add(world.ana, status=409)["details"] == {"limit": 2}
    assert world.ana.post(f"{URL}/{first['id']}/copy").status_code == 409
    assert world.ana.post(f"{URL}/import", json={"document": file_of()}).status_code == 409
    world.add(world.ben)  # everybody counts for themselves


# --- who sees what ----------------------------------------------------------------------------------------------------------


def test_private_ones_are_nobody_elses(world: World) -> None:
    made = world.add(world.ana, document=doc())
    for api in (world.ben, world.admin):
        assert api.get(f"{URL}/{made['id']}").status_code == 404
        assert api.get(f"{URL}/{made['id']}/export").status_code == 404
        assert api.patch(f"{URL}/{made['id']}", json={"version": 1, "name": "x"}).status_code == 404
        assert api.post(f"{URL}/{made['id']}/copy").status_code == 404
        assert api.delete(f"{URL}/{made['id']}").status_code == 404
        assert api.get(URL).json()["items"] == []
        assert playing(api, world.song) == [{"track_id": str(world.song.id), "plays": None, "timelines": []}]
    assert get(world.ana, made["id"]) == made


def test_shared_ones_can_be_looked_at_and_copied(world: World) -> None:
    made = world.add(world.ana, document=doc(), visibility="server")
    seen = get(world.ben, made["id"])
    assert not seen["mine"] and seen["shared_by"] == "Ana"
    for api in (world.ben, world.admin):  # an administrator manages the server, not what people made
        fails(
            api.patch(f"{URL}/{made['id']}", json={"version": 1, "name": "x"}), 409, "conflict", "not_yours"
        )
        fails(api.delete(f"{URL}/{made['id']}"), 409, "conflict", "not_yours")
    mine = world.ben.post(f"{URL}/{made['id']}/copy").json()["timeline"]
    assert mine["mine"] and mine["origin"] == "copy" and mine["enabled"] and mine["visibility"] == "private"
    assert mine["document"] == made["document"]
    assert [t["id"] for t in world.ben.get(URL, params={"origin": "shared"}).json()["items"]] == [made["id"]]
    assert [t["id"] for t in world.ben.get(URL, params={"origin": "mine"}).json()["items"]] == [mine["id"]]
    # private again: gone for others, a copy stays
    change(world.ana, made, visibility="private")
    assert world.ben.get(f"{URL}/{made['id']}").status_code == 404
    assert get(world.ben, mine["id"])["name"] == mine["name"]


def test_shared_ones_of_songs_you_cannot_play(world: World) -> None:
    secret = world.track("Explicit", explicit=True, isrc=ISRC)
    world.file(secret)
    made = world.add(world.ana, secret, document=doc(), visibility="server")
    world.hide_explicit("ben")
    assert world.ben.get(f"{URL}/{made['id']}").status_code == 404
    assert world.ben.get(URL).json()["items"] == []
    assert playing(world.ben, secret, world.song) == [
        {"track_id": str(world.song.id), "plays": None, "timelines": []}
    ]
    assert world.ben.post(f"{URL}/{made['id']}/copy").status_code == 404
    assert world.add(world.ben, secret, status=422)["details"]["fields"] == {
        "track_id": ["there is no such song"]
    }
    # nor by a file: that would say what is in the library
    for said in ({"title": "Explicit"}, {"isrc": ISRC}, {"sha256": "ab" * 32}):
        answer = world.ben.post(f"{URL}/import", json={"document": file_of(**{"title": "Explicit", **said})})
        assert answer.json()["match"] == {"state": "none", "basis": None, "candidates": []}
    assert get(world.admin, made["id"])["name"] == made["name"]


def test_your_own_about_a_song_hidden_from_you(world: World) -> None:
    secret = world.track("Explicit", explicit=True)
    made = world.add(world.ben, secret, document=doc())
    world.hide_explicit("ben")
    seen = get(world.ben, made["id"])
    assert seen["track"] is None and seen["track_state"] == "unavailable" and seen["off_ms"] is None


def test_who_only_listens_makes_nothing(world: World) -> None:
    v.make_user(world.db, "rita", role="restricted")
    rita = v.as_user(world.app, "rita")
    made = world.add(world.ana, document=doc(), visibility="server")
    assert get(rita, made["id"])["name"] == made["name"]
    for answer in (rita.post(URL, json={"track_id": str(world.song.id)}), rita.post(f"{URL}/{made['id']}/copy"),
                   rita.post(f"{URL}/import", json={"document": file_of()}), rita.delete(f"{URL}/{made['id']}"),
                   rita.patch(f"{URL}/{made['id']}", json={"version": 1})):  # fmt: skip
        assert answer.status_code == 403, answer.text


def test_demo_guests_share_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    guest = v.demo_guest(world.app, monkeypatch)
    made = world.add(guest, document=doc())
    body = {"track_id": str(world.song.id), "visibility": "server"}
    fails(guest.post(URL, json=body), 403, "demo_restricted")
    changed = {"version": 1, "visibility": "server"}
    fails(guest.patch(f"{URL}/{made['id']}", json=changed), 403, "demo_restricted")
    assert change(guest, made, name="Mine")["name"] == "Mine"


def test_not_by_an_api_key_and_not_signed_out(world: World) -> None:
    made = world.add(world.ana, document=doc())
    keys = v.api_key(world.ana, "visualizer:read", "library:read")
    raw = TestClient(world.app, base_url="http://testserver")
    for path in ("", f"/{made['id']}", f"/{made['id']}/export", f"/for-track?ids={world.song.id}"):
        assert raw.get(f"{URL}{path}", headers=keys).status_code == 403
        assert raw.get(f"{URL}{path}").status_code == 401
    assert raw.post(URL, json={"track_id": str(world.song.id)}, headers=keys).status_code == 403


def test_switched_off(world: World) -> None:
    made = world.add(world.ana, document=doc())

    def refused(reason: str) -> None:
        body = {"track_id": str(world.song.id)}
        for answer in (world.ana.get(URL), world.ana.get(f"{URL}/{made['id']}"), world.ana.get(f"{URL}/{made['id']}/export"),
                       world.ana.get(f"{URL}/for-track", params={"ids": str(world.song.id)}), world.ana.post(URL, json=body),
                       world.ana.post(f"{URL}/proposals", json=body), world.ana.delete(f"{URL}/{made['id']}"),
                       world.ana.post(f"{URL}/import", json={"document": file_of()})):  # fmt: skip
            fails(answer, 409, "visualizer_disabled", reason)

    v.set_preferences(world.db, world.user("ana"), enabled=False)
    refused("person")
    v.set_settings(world.db, enabled=False)
    refused("server")
    v.set_settings(world.db, enabled=True)
    v.set_preferences(world.db, world.user("ana"), enabled=True)
    assert get(world.ana, made["id"]) == made


# --- lists ------------------------------------------------------------------------------------------------------------------


def test_lists(world: World) -> None:
    other = world.track("Daylight", artist="Someone")
    names = ["One 100%", "Two", "Three", "Four", "Five"]
    made = {n: world.add(world.ana, other if n == "Two" else None, name=n) for n in names}
    listed = [t for page in v.pages(world.ana, URL, limit=2) for t in page]
    assert [t["name"] for t in listed] == names[::-1]
    assert "document" not in listed[0]
    change(world.ana, made["Two"], enabled=False)

    def of(**asked: Any) -> list[str]:
        return [t["name"] for t in world.ana.get(URL, params=asked).json()["items"]]

    assert of()[0] == "Two"  # the one changed last
    assert of(track_id=str(other.id)) == ["Two"] and of(q="dayl") == ["Two"]
    assert of(q="THE BAND")[:2] == ["Five", "Four"]
    assert of(q="100%") == ["One 100%"] and of(q="%") == ["One 100%"]
    assert of(q="_") == [] and of(q="' OR 1=1 --") == []


# --- which one plays --------------------------------------------------------------------------------------------------------


def test_which_one_plays(world: World) -> None:
    quiet = world.track("Without")
    assert playing(world.ana, world.song, quiet, uuid.uuid4()) == [
        {"track_id": str(t.id), "plays": None, "timelines": []} for t in (world.song, quiet)
    ]
    first, second = world.add(world.ana, name="First"), world.add(world.ana, name="Second")
    shared = world.add(world.ben, name="Ben's", visibility="server")
    song, _ = playing(world.ana, world.song, quiet)
    assert song["plays"] == second["id"]
    assert [t["id"] for t in song["timelines"]] == [second["id"], first["id"], shared["id"]]
    assert [t["shared_by"] for t in song["timelines"]] == [None, None, "Ben"]
    change(world.ana, second, enabled=False)
    assert playing(world.ana, world.song)[0]["plays"] == first["id"]
    world.ana.delete(f"{URL}/{first['id']}")
    song = playing(world.ana, world.song)[0]
    assert song["plays"] is None and len(song["timelines"]) == 2  # never a shared one without being asked
    assert [i["track_id"] for i in playing(world.ana, quiet, world.song, quiet)] == [
        str(quiet.id),
        str(world.song.id),
    ]
    many = {"ids": [str(uuid.uuid4()) for _ in range(51)]}
    assert world.ana.get(f"{URL}/for-track", params=many).status_code == 422
    assert world.ana.get(f"{URL}/for-track").status_code == 422


def test_the_same_recording_under_another_id(world: World) -> None:
    """On two albums it's two tracks, and still one recording."""
    world.song.isrc = ISRC
    world.file(world.song)
    twin = world.track("Night Drive", 200.6, isrc=ISRC)
    edit = world.track("Night Drive (Radio Edit)", 150, isrc=ISRC)
    file = world.track("Night Drive", 200)
    world.file(file)
    made = world.add(world.ana, document=doc())
    found = playing(world.ana, world.song, twin, edit, file)
    assert [f["plays"] for f in found] == [made["id"], made["id"], None, made["id"]]
    # one made for the very track comes before
    own = world.add(world.ana, twin, name="For this one")
    world.add(world.ana, name="Newer, for the other")
    assert playing(world.ana, twin)[0]["plays"] == own["id"]


# --- when the song changes --------------------------------------------------------------------------------------------------


def test_a_replaced_file_of_another_length(world: World) -> None:
    made = world.add(world.ana, document=doc())
    world.length(200_900)
    seen = get(world.ana, made["id"])
    assert not seen["needs_check"] and seen["off_ms"] == 900
    assert playing(world.ana, world.song)[0]["plays"] == made["id"]
    world.length(203_000)
    seen = get(world.ana, made["id"])
    assert seen["needs_check"] and seen["off_ms"] == 3000
    song = playing(world.ana, world.song)[0]
    assert song["plays"] is None and song["timelines"][0]["needs_check"]
    # somebody looked: it belongs to the song as it is now
    changed = change(world.ana, made, timing_checked=True)
    assert not changed["needs_check"] and changed["off_ms"] == 0
    assert changed["recording"]["duration_ms"] == 203_000
    assert playing(world.ana, world.song)[0]["plays"] == made["id"]


def test_a_merged_song(world: World) -> None:
    kept, longer = world.track("Night Drive", 200.4), world.track("Night Drive", 204)
    made = world.add(world.ana, document=doc())
    source = world.song.id
    for target, check in ((kept, False), (longer, True)):
        merge_track_into(world.db, source, target.id)
        world.db.commit()
        source = target.id
        seen = get(world.ana, made["id"])
        assert seen["track"]["id"] == str(target.id) and seen["needs_check"] is check
        assert playing(world.ana, target)[0]["plays"] == (None if check else made["id"])
    assert get(world.ana, made["id"])["off_ms"] == 4000
    # the length alone doesn't take the question back
    world.length(200_000, longer)
    assert get(world.ana, made["id"])["needs_check"]


def test_linking_by_hand(world: World) -> None:
    live, close = world.track("Night Drive (Live)", 260), world.track("Night Drive", 200.3)
    made = world.add(world.ana, document=doc())
    moved = change(world.ana, made, track_id=str(live.id))
    assert moved["track"]["id"] == str(live.id) and moved["needs_check"] and moved["off_ms"] == 60_000
    assert moved["recording"]["duration_ms"] == 200_000  # the length the times were set at
    both = change(world.ana, moved, track_id=str(live.id), timing_checked=True)
    assert not both["needs_check"] and both["recording"]["title"] == "Night Drive (Live)"
    back = change(world.ana, both, track_id=str(close.id), timing_checked=True)
    assert back["recording"]["duration_ms"] == 200_300
    # with nothing in it there are no times that could be wrong
    empty = change(world.ana, world.add(world.ana), track_id=str(live.id))
    assert not empty["needs_check"] and empty["recording"]["duration_ms"] == 260_000
    fields = change(world.ana, back, status=422, track_id=str(uuid.uuid4()))["details"]["fields"]
    assert "track_id" in fields


def test_a_song_in_the_bin_and_one_gone_for_good(world: World) -> None:
    song = world.song
    song.isrc = ISRC
    world.db.commit()
    made = world.add(world.ana, document=doc(), visibility="server")
    song.deleted_at = utcnow()
    world.db.commit()
    seen = get(world.ana, made["id"])
    assert seen["track"] is None and seen["track_state"] == "unavailable"
    assert seen["recording"]["title"] == "Night Drive"
    assert playing(world.ana, song) == [] and world.ben.get(f"{URL}/{made['id']}").status_code == 404
    song.deleted_at = None
    world.db.commit()
    assert playing(world.ana, song)[0]["plays"] == made["id"]
    world.db.delete(song)
    world.db.commit()
    seen = get(world.ana, made["id"])
    assert seen["track_state"] == "none" and seen["markers"] == 1 and not seen["needs_check"]
    fields = change(world.ana, made, status=422, timing_checked=True)["details"]["fields"]
    assert "timing_checked" in fields
    # added again: another track, the same recording
    again = world.track("Night Drive", isrc=ISRC)
    assert playing(world.ana, again)[0]["plays"] == made["id"]
    assert get(world.ben, made["id"])["name"] == made["name"]


# --- copies, presets --------------------------------------------------------------------------------------------------------


def test_a_copy_of_your_own_waits(world: World) -> None:
    made = world.add(world.ana, document=doc(), name="x" * 100)
    copied = world.ana.post(f"{URL}/{made['id']}/copy").json()["timeline"]
    assert copied["name"] == "x" * 93 + " (copy)" and not copied["enabled"] and copied["version"] == 1
    assert playing(world.ana, world.song)[0]["plays"] == made["id"]
    named = world.ana.post(f"{URL}/{made['id']}/copy", json={"name": "Second try"}).json()["timeline"]
    assert named["name"] == "Second try"


def test_presets_of_a_timeline(world: World) -> None:
    preset = v.make_preset(world.db, world.user("ana"), "Rain")
    ref = refs.to_row(preset.id)
    keys = [{"time": 0, "value": BUILTIN, "ease": "hold"}, {"time": 60, "value": ref, "ease": "hold"}]
    given = doc(tracks=[{"id": "t", "target": "preset", "enabled": True, "keys": keys}])
    body = {"track_id": str(world.song.id), "document": given, "visibility": "server"}
    answer = world.ana.post(URL, json=body).json()
    made = answer["timeline"]
    assert made["presets"][1] == {"ref": ref, "name": "Rain"}
    assert [n["code"] for n in answer["notes"]] == ["private_preset"]
    assert "Rain" in answer["notes"][0]["message"]
    seen = world.ben.get(f"{URL}/{made['id']}")
    assert seen.json()["presets"][1] == {"ref": ref, "name": None} and "Rain" not in seen.text
    assert world.ana.delete(f"{API}/presets/{ref}").status_code == 204
    assert get(world.ana, made["id"])["presets"][1]["name"] is None
    saved = world.ana.patch(f"{URL}/{made['id']}", json={"version": 1, "name": "Still there"}).json()
    assert [n["code"] for n in saved["notes"]] == ["missing_preset"]
