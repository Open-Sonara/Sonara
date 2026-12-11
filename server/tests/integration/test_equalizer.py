"""Phase 32: the equalizer kept on the server: saved presets, songs' own EQs and the default EQ in the preferences."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import EqPreset, Track, TrackEq
from sonara.services import sound
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration

PEAK = {"type": "peaking", "freq": 1000, "gain": 3.5, "q": 1.4, "enabled": True}
SHELF = {"type": "lowshelf", "freq": 105, "gain": 4, "q": 0.71, "enabled": True}
CUT = {"type": "highpass", "freq": 30, "gain": 0, "q": 0.71, "enabled": False}


def make_track(db: Session, title: str, *, explicit: bool | None = None) -> Track:
    track = Track(title=title, title_normalized=title.lower(), search_text=title.lower(), explicit=explicit)
    db.add(track)
    db.commit()
    return track


def make_user(admin: ApiClient, client: TestClient, name: str) -> tuple[ApiClient, str]:
    r = admin.post(
        "/api/v1/users", json={"username": name, "password": f"{name}-password-1", "roles": ["user"]}
    )
    assert r.status_code == 201, r.text
    return login(TestClient(client.app, base_url="http://testserver"), name, f"{name}-password-1"), r.json()[
        "id"
    ]


@pytest.fixture
def ctx(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    return {"admin": admin, "one": make_track(db, "Night Drive"), "two": make_track(db, "Harbor Song")}


def test_a_song_gets_its_own_eq_and_back_to_the_default(ctx: dict[str, Any]) -> None:
    admin: ApiClient = ctx["admin"]
    one, two = str(ctx["one"].id), str(ctx["two"].id)
    url = f"/api/v1/me/track-eq/{one}"

    r = admin.put(url, json={"mode": "layer", "bands": [PEAK, CUT], "preamp_db": -2.5})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["track_id"] == one and body["mode"] == "layer" and body["preamp_db"] == -2.5
    assert body["bands"] == [PEAK, CUT]
    first_update = body["updated_at"]

    # Changed later: replace the default instead, with other bands. Values are rounded and defaults filled in.
    r = admin.put(
        url, json={"mode": "replace", "bands": [{"type": "peaking", "freq": 1234.5678, "gain": 1.23456}]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "replace" and r.json()["preamp_db"] == 0
    assert r.json()["bands"] == [
        {"type": "peaking", "freq": 1234.6, "gain": 1.23, "q": 0.71, "enabled": True}
    ]
    assert r.json()["updated_at"] >= first_update

    # The player asks for the current and the next song at once; songs without an EQ are left out.
    r = admin.get("/api/v1/me/track-eq/lookup", params={"ids": [one, two]})
    assert r.status_code == 200
    assert [e["track_id"] for e in r.json()["items"]] == [one]

    admin.put(f"/api/v1/me/track-eq/{two}", json={"mode": "layer", "bands": [SHELF]})
    listing = admin.get("/api/v1/me/track-eq", params={"limit": 1}).json()
    assert listing["total"] == 2 and len(listing["items"]) == 1
    assert listing["items"][0]["track"]["title"] == "Harbor Song"  # most recently changed first
    assert listing["items"][0]["eq"]["bands"] == [SHELF]
    rest = admin.get("/api/v1/me/track-eq", params={"limit": 1, "cursor": listing["next_cursor"]}).json()
    assert [i["track"]["title"] for i in rest["items"]] == ["Night Drive"] and rest["next_cursor"] is None

    # "Use the default for this song" removes it; doing it again is harmless.
    assert admin.delete(url).status_code == 204
    assert admin.delete(url).status_code == 204
    assert admin.get("/api/v1/me/track-eq/lookup", params={"ids": [one]}).json()["items"] == []
    assert admin.get("/api/v1/me/track-eq").json()["total"] == 1


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"mode": "both", "bands": []}, "mode"),
        ({"mode": "layer", "bands": [PEAK] * 17}, "bands"),
        ({"mode": "layer", "bands": [{**PEAK, "freq": 10}]}, "freq"),
        ({"mode": "layer", "bands": [{**PEAK, "freq": 25_000}]}, "freq"),
        ({"mode": "layer", "bands": [{**PEAK, "gain": 30}]}, "gain"),
        ({"mode": "layer", "bands": [{**PEAK, "q": 0}]}, "q"),
        ({"mode": "layer", "bands": [{**PEAK, "type": "bandpass"}]}, "type"),
        ({"mode": "layer", "bands": [{**PEAK, "color": "red"}]}, "color"),
        ({"mode": "layer", "bands": [], "preamp_db": 20}, "preamp_db"),
    ],
)
def test_song_eq_is_validated(ctx: dict[str, Any], body: dict[str, Any], field: str) -> None:
    r = ctx["admin"].put(f"/api/v1/me/track-eq/{ctx['one'].id}", json=body)
    assert r.status_code == 422, r.text
    assert field in json.dumps(r.json()["error"])


def test_song_eq_needs_a_song_you_can_see(ctx: dict[str, Any], client: TestClient, db: Session) -> None:
    admin: ApiClient = ctx["admin"]
    assert (
        admin.put(f"/api/v1/me/track-eq/{uuid.uuid4()}", json={"mode": "layer", "bands": []}).status_code
        == 404
    )
    r = admin.get("/api/v1/me/track-eq/lookup", params={"ids": [str(uuid.uuid4()) for _ in range(51)]})
    assert r.status_code == 422

    # A listener whose explicit songs are hidden can't give one an EQ, and doesn't get an earlier one back.
    explicit = make_track(db, "Loud Words", explicit=True)
    kid, kid_id = make_user(admin, client, "kid")
    assert (
        kid.put(f"/api/v1/me/track-eq/{explicit.id}", json={"mode": "layer", "bands": [PEAK]}).status_code
        == 200
    )
    r = admin.patch(
        f"/api/v1/users/{kid_id}", json={"restrictions": {"hide_explicit": True, "library_root_ids": []}}
    )
    assert r.status_code == 200, r.text
    assert (
        kid.put(f"/api/v1/me/track-eq/{explicit.id}", json={"mode": "layer", "bands": [PEAK]}).status_code
        == 404
    )
    assert kid.get("/api/v1/me/track-eq/lookup", params={"ids": [str(explicit.id)]}).json()["items"] == []
    assert kid.get("/api/v1/me/track-eq").json()["items"] == []

    anonymous = TestClient(client.app, base_url="http://testserver")
    assert anonymous.get("/api/v1/me/track-eq").status_code == 401


def test_songs_eqs_belong_to_one_listener(ctx: dict[str, Any], client: TestClient) -> None:
    admin: ApiClient = ctx["admin"]
    one = str(ctx["one"].id)
    admin.put(f"/api/v1/me/track-eq/{one}", json={"mode": "layer", "bands": [PEAK]})
    other, _ = make_user(admin, client, "robin")

    assert other.get("/api/v1/me/track-eq/lookup", params={"ids": [one]}).json()["items"] == []
    assert other.get("/api/v1/me/track-eq").json() == {"items": [], "next_cursor": None, "total": 0}
    # Their own EQ for the same song is theirs alone, and removing it leaves the other person's.
    assert other.put(f"/api/v1/me/track-eq/{one}", json={"mode": "replace", "bands": []}).status_code == 200
    assert other.delete(f"/api/v1/me/track-eq/{one}").status_code == 204
    mine = admin.get("/api/v1/me/track-eq/lookup", params={"ids": [one]}).json()["items"]
    assert [(e["mode"], e["bands"]) for e in mine] == [("layer", [PEAK])]


def test_deleting_a_song_or_a_person_removes_their_eq(
    ctx: dict[str, Any], client: TestClient, db: Session
) -> None:
    admin: ApiClient = ctx["admin"]
    one, two = ctx["one"], ctx["two"]
    other, other_id = make_user(admin, client, "sam")
    for api in (admin, other):
        api.put(f"/api/v1/me/track-eq/{one.id}", json={"mode": "layer", "bands": [PEAK]})
        api.put(f"/api/v1/me/track-eq/{two.id}", json={"mode": "replace", "bands": [SHELF]})
    assert other.post("/api/v1/me/eq-presets", json={"name": "Mine", "bands": [PEAK]}).status_code == 201

    db.delete(db.get(Track, one.id))
    db.commit()
    assert set(db.scalars(select(TrackEq.track_id))) == {two.id}

    admin_id = uuid.UUID(admin.get("/api/v1/auth/me").json()["user"]["id"])
    recent_database_point()  # Sonara Vault: deleting an account needs a recent database point
    assert admin.delete(f"/api/v1/users/{other_id}").status_code == 204
    db.expire_all()
    assert list(db.scalars(select(TrackEq.user_id))) == [admin_id]
    assert db.scalar(select(EqPreset).where(EqPreset.user_id == uuid.UUID(other_id))) is None


def test_presets_are_saved_renamed_and_deleted(
    ctx: dict[str, Any], client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = ctx["admin"]
    assert admin.get("/api/v1/me/eq-presets").json() == {"items": []}

    r = admin.post(
        "/api/v1/me/eq-presets",
        json={"name": "  Studio   headphones ", "bands": [SHELF, PEAK], "preamp_db": -6.2},
    )
    assert r.status_code == 201, r.text
    studio = r.json()
    assert (
        studio["name"] == "Studio headphones"
        and studio["preamp_db"] == -6.2
        and studio["bands"] == [SHELF, PEAK]
    )
    admin.post("/api/v1/me/eq-presets", json={"name": "car", "bands": []})

    # Names are unique per person, ignoring case.
    r = admin.post("/api/v1/me/eq-presets", json={"name": "STUDIO HEADPHONES", "bands": []})
    assert r.status_code == 422 and "name" in r.json()["error"]["details"]["fields"]
    assert [p["name"] for p in admin.get("/api/v1/me/eq-presets").json()["items"]] == [
        "car",
        "Studio headphones",
    ]

    r = admin.patch(f"/api/v1/me/eq-presets/{studio['id']}", json={"name": "Studio"})
    assert r.status_code == 200 and r.json()["name"] == "Studio" and r.json()["bands"] == [SHELF, PEAK]
    r = admin.patch(f"/api/v1/me/eq-presets/{studio['id']}", json={"bands": [PEAK], "preamp_db": -3})
    assert r.status_code == 200 and r.json()["bands"] == [PEAK] and r.json()["preamp_db"] == -3
    assert r.json()["name"] == "Studio"
    assert admin.patch(f"/api/v1/me/eq-presets/{studio['id']}", json={"name": "Car"}).status_code == 422
    assert (
        admin.patch(f"/api/v1/me/eq-presets/{studio['id']}", json={"bands": [PEAK] * 17}).status_code == 422
    )

    # Someone else's preset doesn't exist for you.
    other, _ = make_user(admin, client, "alex")
    assert other.get("/api/v1/me/eq-presets").json() == {"items": []}
    assert other.patch(f"/api/v1/me/eq-presets/{studio['id']}", json={"name": "Taken"}).status_code == 404
    assert other.delete(f"/api/v1/me/eq-presets/{studio['id']}").status_code == 404
    # The same name is fine for another person.
    assert other.post("/api/v1/me/eq-presets", json={"name": "Studio", "bands": []}).status_code == 201

    assert admin.delete(f"/api/v1/me/eq-presets/{studio['id']}").status_code == 204
    assert admin.delete(f"/api/v1/me/eq-presets/{studio['id']}").status_code == 404
    assert [p["name"] for p in admin.get("/api/v1/me/eq-presets").json()["items"]] == ["car"]

    monkeypatch.setattr(sound, "MAX_PRESETS", 1)
    r = admin.post("/api/v1/me/eq-presets", json={"name": "One more", "bands": []})
    assert r.status_code == 409 and "at most 1" in r.json()["error"]["message"]


def test_the_default_eq_in_preferences_is_validated(ctx: dict[str, Any]) -> None:
    admin: ApiClient = ctx["admin"]
    prefs = admin.get("/api/v1/me/preferences").json()
    eq = {"enabled": True, "auto_gain": True, "preamp_db": -4, "bands": [SHELF, PEAK]}
    playback = {"crossfade_s": 0, "eq_preset": "custom", "eq_gains": [0] * 10, "eq": eq}
    r = admin.put(
        "/api/v1/me/preferences",
        json={**prefs, "preferences": {**prefs["preferences"], "playback": playback}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["preferences"]["playback"]["eq"] == eq

    bad = {**playback, "eq": {**eq, "bands": [{**PEAK, "gain": 40}]}}
    r = admin.put("/api/v1/me/preferences", json={**prefs, "preferences": {"playback": bad}})
    assert r.status_code == 422
    assert "playback.eq.bands.0.gain" in json.dumps(r.json()["error"])
    r = admin.put(
        "/api/v1/me/preferences",
        json={**prefs, "preferences": {"playback": {**playback, "eq": {"bands": [PEAK] * 17}}}},
    )
    assert r.status_code == 422
    # Older clients that send only the 10 graphic gains still save.
    r = admin.put(
        "/api/v1/me/preferences",
        json={**prefs, "preferences": {"playback": {"eq_preset": "rock", "eq_gains": [4] * 10}}},
    )
    assert r.status_code == 200


def test_the_export_includes_the_equalizer(ctx: dict[str, Any]) -> None:
    admin: ApiClient = ctx["admin"]
    admin.post("/api/v1/me/eq-presets", json={"name": "Warm", "bands": [SHELF], "preamp_db": -4})
    admin.put(f"/api/v1/me/track-eq/{ctx['one'].id}", json={"mode": "replace", "bands": [PEAK]})
    data = admin.get("/api/v1/me/export").json()
    assert [(p["name"], p["preamp_db"], p["bands"]) for p in data["equalizer"]["presets"]] == [
        ("Warm", -4, [SHELF])
    ]
    assert [(s["title"], s["mode"], s["bands"]) for s in data["equalizer"]["songs"]] == [
        ("Night Drive", "replace", [PEAK])
    ]


def test_an_older_player_doesnt_drop_the_parametric_eq(ctx: dict[str, Any]) -> None:
    admin: ApiClient = ctx["admin"]
    prefs = admin.get("/api/v1/me/preferences").json()
    eq = {"enabled": True, "auto_gain": False, "preamp_db": -3, "bands": [SHELF, PEAK]}
    saved = {"crossfade_s": 0, "eq_preset": "custom", "eq_gains": [0] * 10, "eq": eq}
    assert (
        admin.put("/api/v1/me/preferences", json={**prefs, "preferences": {"playback": saved}}).status_code
        == 200
    )

    # A player from before Phase 32 changes the crossfade and sends back only what it knows: the EQ stays.
    older = {"crossfade_s": 5, "eq_preset": "flat", "eq_gains": [0] * 10}
    r = admin.put("/api/v1/me/preferences", json={**prefs, "preferences": {"playback": older}})
    assert r.json()["preferences"]["playback"] == {**older, "eq": eq, "eq_preset": "custom"}

    # There the person moved a graphic slider: their new gains win and the parametric EQ goes.
    changed = {**older, "eq_preset": "custom", "eq_gains": [3] + [0] * 9}
    r = admin.put("/api/v1/me/preferences", json={**prefs, "preferences": {"playback": changed}})
    assert r.json()["preferences"]["playback"] == changed
