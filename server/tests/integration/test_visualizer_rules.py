"""Sonara Visualizer (Phase 44), rules and what is chosen for a moment: every field against the library it asks, who sees what,
what is passed over, and the order of everything that can choose."""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    BlendMember,
    CollectionRequirement,
    Genre,
    Mood,
    MusicVideo,
    Theme,
    TimeMachineChapter,
    TimeMachineEra,
    Track,
    TrackVideoLink,
    UserPreferences,
    VisualizerRule,
)
from sonara.services.visualizer import catalog, collections, refs, rules
from tests import visualizer_helpers as v
from tests.blend_helpers import genre, make_blend, song
from tests.helpers import complete_setup
from tests.visualizer_helpers import API, document

pytestmark = pytest.mark.integration
URL = f"{API}/rules"


class World:
    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))

    def preset(self, name: str, who: str = "ana", **more: Any) -> str:
        return refs.to_row(v.make_preset(self.db, self.users[who], name, **more).id)

    def rule(
        self, field: str, value: Any, op: str = "is", *, api: Any = None, **action: Any
    ) -> dict[str, Any]:
        body = {"conditions": {"all": [_c(field, value, op)]}, "action": action or {"mode": "ambient"}}
        made: dict[str, Any] = _ok((api or self.ana).post(URL, json=body), 201)
        return made

    def pick(self, track: Track | None = None, *, api: Any = None, **moment: Any) -> dict[str, Any]:
        asked = {"track_id": str(track.id)} if track is not None else {}
        found: dict[str, Any] = _ok((api or self.ana).post(f"{API}/pick", json={**asked, **moment}))
        return found

    def fits(self, field: str, value: Any, op: str = "is", *, track: Track | None = None, api: Any = None,
             **moment: Any) -> bool:  # fmt: skip
        """Whether a condition nobody saved fits, tried out."""
        asked = {"track_id": str(track.id)} if track is not None else {}
        rule = {"conditions": {"all": [_c(field, value, op)]}}
        (tried,) = _ok((api or self.ana).post(f"{URL}/test", json={**asked, **moment, "rule": rule}))["items"]
        return bool(tried["fits"])


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


def _ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def _fails(answer: Any, status: int, code: str) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    return error


def _c(field: str, value: Any, op: str = "is") -> dict[str, Any]:
    return {"field": field, "op": op, "value": value}


# --- every field against the library ----------------------------------------------------------------------------------------


def test_what_a_song_is(world: World) -> None:
    db = world.db
    rock = genre(db, "Test rock")
    metal, doom, pop = (
        genre(db, "Test metal", rock),
        genre(db, "Test doom", "Test metal"),
        genre(db, "Test pop"),
    )
    one = song(db, "Alpha", artist="One", featured=["Two"], album="First", genres=[doom], year=1994, bpm=150,
               energy=0.9, versions=["live"], moods=["dark"])  # fmt: skip
    other = song(db, "Beta", artist="Three")
    artists = {a.artist.name: str(a.artist_id) for a in one.artist_links}
    three = str(other.artist_links[0].artist_id)
    mood = str(db.scalar(select(Mood.id).where(Mood.slug == "dark")))
    for field, value, wrong in (
        ("track", str(one.id), str(other.id)), ("album", str(one.album_id), None),
        ("artist", artists["One"], three), ("artist", artists["Two"], three),
        ("genre", str(doom.id), None), ("genre", str(rock.id), None), ("mood", mood, None), ("version", "live", "remix"),
        ("decade", "1990s", "1980s"),
    ):  # fmt: skip
        assert world.fits(field, value, track=one), field
        assert not world.fits(field, value, "is_not", track=one), field
        assert not world.fits(field, value, track=other), field
        if wrong is not None:
            assert not world.fits(field, wrong, track=one), field
    assert not world.fits("genre", str(pop.id), track=one)
    for field, value, op, fits in (
        ("bpm", 140, "at_least", True), ("bpm", [100, 149], "between", False), ("energy", 0.5, "at_most", False),
        ("year", [1990, 1999], "between", True), ("bpm", 400, "at_most", True),
    ):  # fmt: skip
        assert world.fits(field, value, op, track=one) is fits, field
    assert not world.fits("bpm", 400, "at_most", track=other)  # nobody measured it
    assert world.fits("decade", "unknown", track=other)
    db.get_one(Album, one.album_id).original_year = 1973  # a remaster: the song is from then
    db.get_one(Track, one.id).lyrics_status = "synced"
    db.commit()
    assert world.fits("decade", "1970s", track=one) and world.fits("has_synced_lyrics", True, track=one)
    assert world.fits("has_synced_lyrics", False, track=other)
    assert metal.parent_id == rock.id


def test_the_genres_somebody_chose_count(world: World) -> None:
    from sonara.services.metadata import genres

    rock, pop = genre(world.db, "Test rock"), genre(world.db, "Test pop")
    track = song(world.db, "Alpha", genres=[rock])
    assert world.fits("genre", str(rock.id), track=track)
    genres.set_user_genres(world.db, track.id, [pop.id])
    world.db.commit()
    assert world.fits("genre", str(pop.id), track=track) and not world.fits(
        "genre", str(rock.id), track=track
    )


def test_music_videos(world: World) -> None:
    from sonara.services.videos import service

    track, other = song(world.db, "Alpha"), song(world.db, "Beta")
    video = MusicVideo(title="Alpha", source_kind="youtube", source_ref="abcdefghijk")
    world.db.add(video)
    world.db.flush()
    link = TrackVideoLink(track_id=track.id, video_id=video.id, status="suggested")
    world.db.add(link)
    world.db.commit()
    here = service.settings(world.db).enabled
    assert not world.fits("has_video", True, track=track)  # nobody said it's the right one
    link.status = "confirmed"
    world.db.commit()
    assert world.fits("has_video", True, track=track) is here and not world.fits(
        "has_video", True, track=other
    )


def test_what_it_is_played_from(world: World) -> None:
    db, ana, ben = world.db, world.users["ana"], world.users["ben"]
    track = song(db, "Alpha")
    playlist, theirs = (_ok(api.post("/api/v1/playlists", json={"name": "Drive"}), 201)["id"]
                        for api in (world.ana, world.ben))  # fmt: skip

    def playing(kind: str, ident: Any, field: str | None = None, what: Any = None) -> bool:
        return world.fits(
            field or kind, str(what or ident), track=track, context={"type": kind, "id": str(ident)}
        )

    assert playing("playlist", playlist) and not world.fits("playlist", playlist, track=track)
    assert world.fits("playlist", playlist, "is_not", track=track, context={"type": "album", "id": playlist})
    # somebody else's private list: she can't name it, so nothing about it fits
    answer = world.ana.post(f"{URL}/test", json={"rule": {"conditions": {"all": [_c("playlist", theirs)]}}})
    _fails(answer, 422, "validation_error")
    blend = make_blend(db, ana, ben)
    assert playing("blend", blend.id)
    member = db.scalars(
        select(BlendMember).where(BlendMember.blend_id == blend.id, BlendMember.user_id == ana.id)
    ).one()
    member.playlist_id = uuid.UUID(playlist)
    era = TimeMachineEra(user_id=ana.id, start_day=date(2020, 1, 1), end_day=date(2020, 6, 1), title="Spring")
    chapter = TimeMachineChapter(user_id=ana.id, title="Moving", start_day=date(2020, 1, 1))
    db.add_all([era, chapter])
    db.commit()
    assert playing("playlist", playlist, "blend", blend.id)  # the playlist she keeps the Blend in
    for kind, row in (("era", era), ("chapter", chapter)):
        assert world.fits(
            "era", str(row.id), track=track, context={"type": "timemachine", "id": f"{kind}:{row.id}"}
        )
    assert not world.fits(
        "era", str(era.id), track=track, context={"type": "timemachine", "id": f"mix:{era.id}"}
    )
    for context in (
        {"type": "playlist"},
        {"type": "playlist", "id": "x"},
        {"type": "timemachine", "id": "era:"},
    ):
        assert not world.fits("playlist", playlist, track=track, context=context)


def test_songs_of_a_collection(world: World) -> None:
    from sonara.services.collections import keys

    track, other = song(world.db, "Alpha"), song(world.db, "Beta")
    made = _ok(world.admin.post("/api/v1/collections", json={"kind": "custom", "name": "Box"}), 201)
    ident = keys.identity_key(track_id=track.id)
    world.db.add(CollectionRequirement(
        collection_id=uuid.UUID(made["id"]), requirement_key=keys.requirement_key("recording", identity=ident),
        identity_key=ident, kind="recording", title="Alpha", state="eligible", satisfaction="owned",
        satisfied_track_id=track.id, source="user"))  # fmt: skip
    world.db.commit()
    assert world.fits("collection", made["id"], track=track, api=world.admin)
    assert not world.fits("collection", made["id"], track=other, api=world.admin)
    context = {"type": "collection", "id": made["id"]}
    assert world.fits("collection", made["id"], track=other, api=world.admin, context=context)


def test_when_and_where(world: World) -> None:
    device = v.make_device(world.db, world.users["ana"], "TV", "tv")
    here = {"device_id": str(device.id), "device_type": "browser", "time": "23:30", "weekday": "sat",
            "screen": ["tv", "vertical"]}  # fmt: skip
    for field, value, op, fits in (
        ("time", ["22:00", "06:00"], "between", True), ("time", ["06:00", "22:00"], "between", False),
        ("weekday", ["sat", "sun"], "is", True), ("weekday", ["sat"], "is_not", False),
        ("device", str(device.id), "is", True), ("device_type", "tv", "is", True),  # what the server knows wins
        ("device_type", "browser", "is", False), ("screen", "vertical", "is", True), ("screen", "small", "is", False),
        ("theme", "default", "is", True),
    ):  # fmt: skip
        assert world.fits(field, value, op, **here) is fits, field
    assert world.fits("device_type", "mobile", device_type="mobile")
    theirs = v.make_device(world.db, world.users["ben"], "Phone", "mobile")
    assert world.fits("device_type", "browser", device_id=str(theirs.id), device_type="browser")
    answer = world.ana.post(
        f"{URL}/test", json={"rule": {"conditions": {"all": [_c("device", str(theirs.id))]}}}
    )
    _fails(answer, 422, "validation_error")


def test_the_time_is_the_persons_own(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    from sonara.services.visualizer import picking

    monkeypatch.setattr(picking, "utcnow", lambda: datetime(2026, 12, 31, 23, 30, tzinfo=UTC))  # a Thursday
    night = ("time", ["08:00", "09:00"], "between")
    assert world.fits(*night, timezone="Asia/Tokyo") and world.fits("weekday", "fri", timezone="Asia/Tokyo")
    assert not world.fits(*night) and world.fits("weekday", "thu")
    prefs = world.db.get_one(UserPreferences, world.users["ana"].id)
    prefs.timezone = "Asia/Tokyo"
    world.db.commit()
    assert world.fits(*night, timezone="Europe/Berlin")  # what she saved counts
    prefs.timezone = None
    world.db.commit()
    answer = world.ana.post(
        f"{URL}/test", json={"timezone": "Mars/Olympus", "rule": {"conditions": {"all": [_c(*night)]}}}
    )
    _fails(answer, 422, "validation_error")


# --- keeping rules ----------------------------------------------------------------------------------------------------------


def test_a_rule_from_start_to_end(world: World) -> None:
    metal, preset = genre(world.db, "Test metal"), world.preset("Pulse")
    world.db.commit()
    made = world.rule("genre", str(metal.id), preset=preset, palette="artwork", intensity=0.8)
    assert (
        made["name"] == made["when"] == "Genre is Test metal"
        and made["enabled"] is True
        and made["position"] == 0
    )
    assert made["then"] == "Pulse, colors of the cover, intensity 80 %" and made["preset"]["ref"] == preset
    assert made["names"] == {str(metal.id): "Test metal"} and made["problem"] is None
    url = f"{URL}/{made['id']}"
    saved = _ok(world.ana.patch(url, json={"name": "Metal", "enabled": False}))
    assert (saved["name"], saved["enabled"], saved["conditions"]) == ("Metal", False, made["conditions"])
    changed = _ok(
        world.ana.patch(url, json={"conditions": {"all": []}, "action": {"mode": "video"}, "name": ""})
    )
    assert changed["name"] == "Always" and changed["then"] == "the music video" and changed["preset"] is None
    # nobody gave it a name: it goes on being called after what it asks
    changed = _ok(world.ana.patch(url, json={"conditions": {"all": [_c("weekday", "mon")]}}))
    assert changed["name"] == "Day of the week is Monday"
    assert _ok(world.ana.get(url)) == changed
    for method, body in (("get", None), ("patch", {"name": "x"}), ("delete", None)):
        answer = getattr(world.ben, method)(url, **({"json": body} if body else {}))
        _fails(answer, 404, "not_found")
        _fails(getattr(world.admin, method)(url, **({"json": body} if body else {})), 404, "not_found")
    _ok(world.ana.delete(url), 204)
    assert _ok(world.ana.get(URL))["items"] == []


def test_the_order(world: World) -> None:
    one, two, three = (world.rule("weekday", day) for day in ("mon", "tue", "wed"))
    body = {"conditions": {"all": [_c("weekday", "thu")]}, "action": {"mode": "ambient"}, "first": True}
    first = _ok(world.ana.post(URL, json=body), 201)

    def ids() -> list[str]:
        return [r["id"] for r in _ok(world.ana.get(URL))["items"]]

    assert ids() == [first["id"], one["id"], two["id"], three["id"]]
    answer = _ok(world.ana.put(f"{URL}/order", json={"ids": [three["id"], one["id"]]}))
    assert [r["id"] for r in answer["items"]] == ids() == [three["id"], one["id"], first["id"], two["id"]]
    assert [r["position"] for r in answer["items"]] == [0, 1, 2, 3]
    theirs = world.rule("weekday", "mon", api=world.ben)
    _fails(world.ana.put(f"{URL}/order", json={"ids": [theirs["id"]]}), 422, "validation_error")
    _fails(world.ana.put(f"{URL}/order", json={"ids": [one["id"], one["id"]]}), 422, "validation_error")


def test_rules_about_one_thing(world: World) -> None:
    drive, other = (
        _ok(world.ana.post("/api/v1/playlists", json={"name": n}), 201)["id"] for n in ("Drive", "Other")
    )
    about = world.rule("playlist", [other, drive])
    world.rule("playlist", drive, "is_not")
    world.rule("weekday", "mon")
    found = _ok(world.ana.get(URL, params={"field": "playlist", "id": drive}))["items"]
    assert [r["id"] for r in found] == [about["id"]]
    assert _ok(world.ana.get(URL, params={"field": "blend", "id": drive}))["items"] == []
    _fails(world.ana.get(URL, params={"field": "playlist"}), 422, "validation_error")
    _fails(world.ana.get(URL, params={"field": "weekday", "id": drive}), 422, "validation_error")


@pytest.mark.parametrize(
    ("body", "where"),
    [
        (
            {"conditions": {"all": [_c("genre", str(uuid.uuid4()))]}, "action": {"mode": "video"}},
            "conditions",
        ),
        ({"conditions": {"all": [_c("version", "polka")]}, "action": {"mode": "video"}}, "conditions"),
        (
            {"conditions": {"all": [_c("theme", "io.github.nobody.x")]}, "action": {"mode": "video"}},
            "conditions",
        ),
        (
            {"conditions": {"all": [_c("bpm", 9000, "at_least")]}, "action": {"mode": "video"}},
            "conditions.all.0.value",
        ),
        ({"conditions": {"all": []}, "action": {}}, "action"),
        ({"conditions": {"all": []}, "action": {"preset": f"preset:{uuid.uuid4()}"}}, "action.preset"),
        ({"conditions": {"all": []}, "action": {"collection": str(uuid.uuid4())}}, "action.collection"),
        ({"conditions": {"all": []}, "action": {"mode": "video"}, "name": "x" * 101}, "name"),
    ],
)
def test_rules_nobody_may_keep(world: World, body: dict[str, Any], where: str) -> None:
    error = _fails(world.ana.post(URL, json=body), 422, "validation_error")
    assert where in error["details"]["fields"], error
    assert world.db.scalar(select(VisualizerRule)) is None


def test_what_is_gone_stays_in_the_rule_and_is_named(world: World) -> None:
    metal, preset = genre(world.db, "Test metal"), world.preset("Pulse")
    world.db.commit()
    made = world.rule("genre", str(metal.id), preset=preset)
    url = f"{URL}/{made['id']}"
    _ok(world.ana.patch(url, json={"name": "Metal"}))
    world.db.delete(world.db.get_one(Genre, metal.id))
    world.db.commit()
    _ok(world.ana.delete(f"{API}/presets/{preset}"), 204)
    seen = _ok(world.ana.get(url))
    assert (
        seen["when"] == "Genre is something that is gone"
        and seen["names"] == {}
        and seen["problem"] == "missing"
    )
    assert seen["then"] == "a preset that is gone" and seen["preset"] is None
    # everything else about it can still change
    _ok(
        world.ana.patch(
            url, json={"conditions": seen["conditions"], "action": seen["action"], "enabled": False}
        )
    )


def test_limits_of_rules(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules, "MAX", 1)
    world.rule("weekday", "mon")
    body = {"conditions": {"all": []}, "action": {"mode": "video"}}
    error = _fails(world.ana.post(URL, json=body), 409, "conflict")
    assert error["details"] == {"limit": 1, "reason": "limit"}
    key = v.api_key(world.ana, "visualizer:read")
    with TestClient(world.app, base_url="http://testserver") as raw:
        for method, path in (
            ("GET", "rules"),
            ("GET", "rules/fields"),
            ("POST", "pick"),
            ("POST", "rules/test"),
        ):
            assert raw.request(method, f"{API}/{path}", headers=key, json={}).status_code == 403, path


def test_what_can_be_asked(world: World) -> None:
    found = _ok(world.ana.get(f"{URL}/fields"))
    fields = {f["field"]: f for f in found["fields"]}
    assert set(fields) == set(rules.FIELDS) and found["limits"]["rules"] == rules.MAX
    assert fields["bpm"]["ops"] == ["at_least", "at_most", "between"] and fields["bpm"]["unit"] == "BPM"
    assert (
        "nightcore" in {c["value"] for c in fields["version"]["choices"]} and fields["genre"]["of"] == "genre"
    )
    assert fields["theme"]["choices"][0] == {"value": "default", "label": "Sonara's own"}
    assert fields["decade"]["choices"][0]["value"] == "before-1950" and fields["genre"]["choices"] is None
    for field in fields.values():
        assert field["label"] and (field["choices"] is not None) == (field["kind"] == "choices"), field


# --- what is chosen ---------------------------------------------------------------------------------------------------------


def test_the_first_rule_that_fits_decides(world: World) -> None:
    metal = genre(world.db, "Test metal")
    track = song(world.db, "Alpha", genres=[metal], bpm=150)
    pulse, calm = world.preset("Pulse"), world.preset("Calm")
    world.rule("bpm", 160, "at_least", preset=calm)
    loud = world.rule("genre", str(metal.id), preset=pulse, palette="custom", colors=["#FF0000", "#00ff00"],
                      intensity=0.9, brightness=0.8, mode="video")  # fmt: skip
    _ok(world.ana.patch(f"{URL}/{loud['id']}", json={"name": "Metal"}))
    world.rule("bpm", 20, "at_least", preset=calm)
    found = world.pick(track)
    assert (
        found["preset"]["ref"] == pulse
        and found["by"] == "rule"
        and found["rule"] == {"id": loud["id"], "name": "Metal"}
    )
    assert found["reason"] == "Rule 'Metal' matched: genre Test metal"
    assert (
        found["palette"] == {"source": "custom", "colors": ["#ff0000", "#00ff00"]}
        and found["palette_from"] == "rule"
    )
    assert (found["intensity"], found["brightness"], found["mode"]) == (0.9, 0.8, "video")
    # never beyond what she set for herself, and colors she locked stay
    changes = {"safety": {"intensity": 0.5, "brightness": 0.6}, "palette": {"locked": True}}
    _ok(world.ana.patch(f"{API}/settings", json=changes))
    found = world.pick(track)
    assert (found["intensity"], found["brightness"], found["palette"], found["palette_from"]) == (
        0.5,
        0.6,
        None,
        None,
    )
    _ok(world.ana.patch(f"{URL}/{loud['id']}", json={"enabled": False}))
    assert world.pick(track)["preset"]["ref"] == calm
    _ok(world.ana.patch(f"{API}/settings", json={"rules_enabled": False}))
    assert world.pick(track)["by"] == "default" and world.pick(track)["rule"] is None
    assert world.pick(track, api=world.ben)["by"] == "default"


def test_a_rule_that_only_changes_colors(world: World) -> None:
    start = world.preset("Start")
    _ok(world.ana.patch(f"{API}/settings", json={"start_preset": start}))
    made = world.rule("weekday", "sat", palette="artwork")
    found = world.pick(weekday="sat")
    assert found["rule"]["id"] == made["id"] and found["by"] == "start" and found["preset"]["ref"] == start
    assert (
        found["palette"] == {"source": "artwork", "colors": []}
        and found["reason"] == "Your rule matched: day of the week Saturday"
    )
    assert world.pick(weekday="sun")["rule"] is None


def test_what_a_rule_passes_over(world: World) -> None:
    value = document("Lightning")
    value["accessibility"]["flashing"] = "strong"
    kinds = list(catalog.catalog().categories)
    strong, gone = world.preset("Lightning", value=value), world.preset("Gone")
    other, plain = world.preset("Other kind", category=kinds[1]), world.preset("Plain")
    empty = _ok(world.ana.post(f"{API}/collections", json={"name": "Empty"}), 201)["id"]
    made = [world.rule("weekday", "sat", **action) for action in (
        {"preset": strong}, {"preset": gone}, {"preset": other}, {"collection": empty}, {"preset": plain})]  # fmt: skip
    _ok(world.ana.delete(f"{API}/presets/{gone}"), 204)
    _ok(world.ana.patch(f"{API}/settings", json={"disabled_categories": [kinds[1]]}))
    device = v.make_device(world.db, world.users["ana"], "Kitchen")
    found = world.pick(weekday="sat", device_id=str(device.id))
    assert found["preset"]["ref"] == plain and found["rule"]["id"] == made[-1]["id"]
    assert [(s["by"], s["reason"], s["rule_id"]) for s in found["skipped"]] == [
        ("rule", reason, r["id"])
        for reason, r in zip(("strong", "missing", "category", "empty"), made, strict=False)
    ]
    assert found["skipped"][0]["name"] == "Lightning"
    problems = [r["problem"] for r in _ok(world.ana.get(URL))["items"]]
    assert problems == [None, "missing", "category", None, None]
    _ok(world.ana.put(f"{API}/settings/devices/{device.id}", json={"strong_allowed": True}))
    assert world.pick(weekday="sat", device_id=str(device.id))["preset"]["ref"] == strong
    assert world.pick(weekday="sat")["preset"]["ref"] == plain  # allowed on that device only


def test_everything_that_can_choose_in_its_order(world: World) -> None:
    db, ana = world.db, world.users["ana"]
    device = v.make_device(db, ana, "TV", "tv")
    here = {"device_id": str(device.id)}
    assert (
        world.pick(**here)["by"] == "default" and world.pick(**here)["preset"]["ref"] == catalog.default_ref()
    )
    used = world.preset("Used")
    _ok(world.ana.post(f"{API}/presets/{used}/used"))
    found = world.pick(**here)
    assert (found["by"], found["preset"]["ref"], found["reason"]) == ("last", used, "What you used last")
    themed = next(
        ident for ident in catalog.builtin_documents() if f"builtin:{ident}" != catalog.default_ref()
    )
    db.add(Theme(id="io.github.someone.dusk", name="Dusk", version="1.0.0", modes={}, source="upload",
                 components={"now_playing": {"visualizer_preset": f"builtin:{themed}", "visualizer_palette": "theme",
                                             "visualizer_transition": "fade"}}))  # fmt: skip
    db.get_one(UserPreferences, ana.id).theme_id = "io.github.someone.dusk"
    db.commit()
    found = world.pick(**here)
    assert (found["by"], found["preset"]["ref"]) == ("theme", f"builtin:{themed}")
    assert found["palette"] == {"source": "theme", "colors": []} and found["palette_from"] == "theme"
    assert found["transition"] == "fade"
    _ok(world.ana.patch(f"{API}/settings", json={"start_preset": used, "palette": {"source": "artwork"}}))
    found = world.pick(**here)
    assert (found["by"], found["preset"]["ref"], found["palette"]) == ("start", used, None)
    own = world.preset("Own")
    _ok(world.ana.put(f"{API}/settings/devices/{device.id}", json={"default_preset": own}))
    assert (world.pick(**here)["by"], world.pick()["by"]) == ("device", "start")

    def collection(name: str, **config: Any) -> str:
        body = {"name": name, "config": {"items": [{"ref": own}], **config}}
        ident: str = _ok(world.ana.post(f"{API}/collections", json=body), 201)["id"]
        return ident

    rotating = collection("Rotation")
    _ok(world.ana.patch(f"{API}/settings", json={"rotation_collection": rotating}))
    found = world.pick(**here)
    assert found["by"] == "rotation" and found["collection"] == {
        "id": rotating,
        "name": "Rotation",
        "version": 1,
    }
    assert found["preset"] is None and found["reason"] == "You rotate through 'Rotation'"
    for name, config in (("Theme", {"themes": ["io.github.someone.dusk"]}), ("Kind", {"device_types": ["tv"]}),
                         ("Device", {"devices": [str(device.id)]})):  # fmt: skip
        made = collection(name, **config)
        found = world.pick(**here)
        assert (found["by"], found["collection"]["id"]) == ("placed", made), name
    assert world.pick(theme="default")["by"] == "rotation"  # another look on this device
    # what can't be shown any more gives way to the next one, and is named
    _ok(world.ana.delete(f"{API}/presets/{own}"), 204)
    found = world.pick(**here)
    assert found["by"] == "start" and {(s["by"], s["reason"]) for s in found["skipped"]} == {
        ("placed", "empty"), ("rotation", "empty"), ("device", "missing")}  # fmt: skip


def test_a_song_somebody_may_not_hear(world: World) -> None:
    """A restricted account: the song is as if it weren't there, also in what a rule says about it."""
    track = song(world.db, "Secret title", explicit=True, bpm=120)
    made = world.rule("bpm", 100, "at_least")
    assert world.pick(track)["rule"]["id"] == made["id"]
    allowed = {"restrictions": {"hide_explicit": True, "library_root_ids": []}}
    _ok(world.admin.patch(f"/api/v1/users/{world.users['ana'].id}", json=allowed))
    assert world.pick(track)["rule"] is None
    assert world.pick(api=world.ana, track_id=str(uuid.uuid4()))["rule"] is None


def test_trying_rules_out(world: World) -> None:
    rock, metal = genre(world.db, "Test rock"), genre(world.db, "Test metal")
    track = song(world.db, "Alpha", genres=[rock], bpm=128)
    one, two = world.rule("genre", str(metal.id)), world.rule("bpm", 100, "at_least")
    three = world.rule("bpm", [120, 130], "between")
    _ok(world.ana.patch(f"{URL}/{two['id']}", json={"enabled": False}))
    tried = _ok(world.ana.post(f"{URL}/test", json={"track_id": str(track.id)}))["items"]
    assert [(t["id"], t["fits"], t["wins"], t["enabled"]) for t in tried] == [
        (one["id"], False, False, True), (two["id"], True, False, False), (three["id"], True, True, True)]  # fmt: skip
    assert tried[0]["conditions"] == [{"says": "Genre is Test metal", "fits": False, "known": "Test rock"}]
    assert tried[2]["conditions"][0]["known"] == "128 BPM"
    draft = {
        "conditions": {"any": [_c("bpm", 200, "at_least"), _c("weekday", "sat")]},
        "action": {"mode": "video"},
    }
    (only,) = _ok(
        world.ana.post(f"{URL}/test", json={"track_id": str(track.id), "weekday": "sat", "rule": draft})
    )["items"]
    assert only["id"] is None and only["fits"] and only["wins"]
    assert [c["fits"] for c in only["conditions"]] == [False, True] and only["conditions"][1][
        "known"
    ] == "Saturday"
    assert len(_ok(world.ana.get(URL))["items"]) == 3
    nothing = _ok(world.ana.post(f"{URL}/test", json={}))["items"]
    assert not any(t["fits"] for t in nothing) and nothing[0]["conditions"][0]["known"] is None


def test_only_what_rules_ask_is_looked_up(world: World) -> None:
    track = song(world.db, "Alpha", genres=["Test rock"], bpm=128)
    world.pick(track)
    asked: list[str] = []

    def note(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        asked.append(statement)

    engine = world.db.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        world.pick(track)
        bare = " ".join(asked)
        for table in (
            "track_genres",
            "audio_features",
            "track_moods",
            "recording_version_assignments",
            "track_video",
        ):
            assert table not in bare, table
        asked.clear()
        world.rule("weekday", "mon", preset=catalog.default_ref())
        world.rule("genre", str(genre(world.db, "Test rock").id), preset=catalog.default_ref())
        asked.clear()
        assert world.pick(track)["by"] == "rule"
    finally:
        event.remove(engine, "before_cursor_execute", note)
    joined = " ".join(asked)
    assert "track_genres" in joined and "track_moods" not in joined
    assert "Alpha" not in json.dumps(world.pick(track)) and collections.MAX_ITEMS == 200


# --- off ----------------------------------------------------------------------------------------------------------------------


def test_every_route_here_is_off_with_the_visualizer(world: World) -> None:
    """Rules, pick, collections, pictures, files, packages and numbers, whatever the body: 409 before anything is read.
    Only one's own numbers stay, so they can be looked at and deleted."""
    from fastapi.routing import APIRoute

    from sonara.api.v1 import (
        visualizer_collections,
        visualizer_images,
        visualizer_packages,
        visualizer_presets,
        visualizer_rules,
        visualizer_usage,
    )

    routers = (visualizer_collections, visualizer_images, visualizer_packages, visualizer_presets, visualizer_rules,
               visualizer_usage)  # fmt: skip
    routes = [r for m in routers for r in m.router.routes if isinstance(r, APIRoute)]
    assert len(routes) >= 40
    v.set_settings(world.db, enabled=False)
    ident = str(uuid.uuid4())
    for route in routes:
        path = "/api/v1" + route.path_format.replace("{ref}", f"preset:{ident}")
        for name in ("collection_id", "rule_id", "image_id", "package_id"):
            path = path.replace(f"{{{name}}}", ident)
        for method in route.methods - {"HEAD"}:
            body = {"json": {}} if method in ("POST", "PUT", "PATCH") else {}
            answer = getattr(world.ana, method.lower())(path, **body)
            if route.endpoint.__name__ in ("visualizer_usage", "visualizer_usage_delete"):
                assert answer.status_code == 200, (method, path, answer.text)
                continue
            error = _fails(answer, 409, "visualizer_disabled")
            assert error["details"]["reason"] == "server", (method, path)
