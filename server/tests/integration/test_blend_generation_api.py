"""A Blend's playlist as people get it (decisions §7.5, §7.8, §5.2, §13): the playlist with reasons for the person asking, past
ones, saving them, trying out other rules, asking for a new one, and the copy kept in someone's own playlists."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import (
    BlendEntry,
    BlendLedgerEntry,
    BlendMember,
    BlendSnapshot,
    Playlist,
    PlaylistActivity,
    PlaylistEntry,
    VaultRevision,
)
from sonara.services.blend import (
    consent,
    generate,
    jobs,
    kept,
    members,
    previews,
    registry,
    signals,
    snapshots,
    tick,
)
from tests import blend_helpers as h
from tests.blend_generation_helpers import external, fan, keys, scene
from tests.blend_generation_helpers import generate as run
from tests.helpers import ApiClient, login

pytestmark = pytest.mark.integration

Dispatched = list[tuple[str, dict[str, Any]]]
API = "/api/v1"
RULES = {"length": {"unit": "tracks", "value": 12}, "artist_max": 4}


@pytest.fixture
def trio(app: Any, db: Session) -> dict[str, Any]:
    """Ana (owner), Ben and Cleo with a playlist of three: something all like, one of Ben's, one of Cleo's."""
    people = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dan")}
    blend = h.make_blend(
        db, people["ana"], people["ben"], people["cleo"], name="Road trip", settings={"rules": RULES}
    )
    ids = {n: h.member(db, blend, people[n]).id for n in ("ana", "ben", "cleo")}
    songs = [h.song(db, f"Song {n}", artist=f"Band {n}") for n in range(3)]
    shot = h.snapshot(db, blend, [
        h.entry(songs[0], "shared_favorite", members=ids.values()),
        h.entry(songs[1], members=[ids["ben"]]),
        h.entry(songs[2], members=[ids["cleo"]]),
    ], at=utcnow() - timedelta(days=1))  # fmt: skip
    shot.participants = [
        {"member_id": str(ids[n]), "weight": 0.3333, "share": s, "confidence": 0.9}
        for n, s in (("ana", 0.25), ("ben", 0.35), ("cleo", 0.4))
    ]
    shot.counts = {"tracks": 3, "new": 3, "left": 0, "duration_ms": 600_000}
    shot.config = {"mode": "balanced", "weighting": "equal", "rules": {**RULES, "extensions": [
        {"module_id": "m", "key": "k", "config": {"token": "s3cret"}}]}}  # fmt: skip
    db.commit()
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {**people, "ids": ids, "blend": blend, "songs": songs, "shot": shot, "api": apis,
            "url": f"{API}/blends/{blend.id}"}  # fmt: skip


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def _error(response: Any, status: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    assert code is None or error["code"] == code, error
    return error


def _reasons(body: dict[str, Any]) -> list[str]:
    return [i["reason"]["text"] for i in body["items"]]


# --- the playlist -------------------------------------------------------------------------------------------------------


def test_the_playlist_as_one_person_sees_it(trio: dict[str, Any]) -> None:
    body = _ok(trio["api"]["ben"].get(f"{trio['url']}/tracks"))
    assert [i["track"]["title"] for i in body["items"]] == ["Song 0", "Song 1", "Song 2"]
    assert _reasons(body) == [
        "You, Ana and Cleo like this",
        "One of your favorites",
        "One of Cleo's favorites",
    ]
    assert (body["hidden"], body["skipped"], body["warnings"]) == (0, 0, [])
    first = body["items"][0]
    assert first["playable"] and first["key"] == f"t:{trio['songs'][0].id}" and first["substitute"] is None
    assert first["new"] and first["id"] and first["section"] == "generated"
    head = body["snapshot"]
    assert head["id"] == str(trio["shot"].id) and head["current"] and head["trigger_label"]
    assert (head["tracks"], head["new"], head["mode"]) == (3, 3, "balanced")
    assert [(p["name"], p["share"]) for p in body["shares"]["people"]] == [
        ("You", 35),
        ("Cleo", 40),
        ("Ana", 25),
    ]
    assert "confidence" not in str(body["shares"])


def test_a_blend_without_a_playlist(db: Session, trio: dict[str, Any]) -> None:
    empty = h.make_blend(db, trio["ana"])
    body = _ok(trio["api"]["ana"].get(f"{API}/blends/{empty.id}/tracks"))
    assert body == {"snapshot": None, "shares": None, "items": [], "hidden": 0, "skipped": 0, "warnings": []}
    assert _ok(trio["api"]["ana"].get(f"{API}/blends/{empty.id}/snapshots"))["items"] == []


def test_anonymous_people_stay_anonymous(db: Session, trio: dict[str, Any]) -> None:
    """With one unnamed person among three, anything about the others would give them away."""
    h.share(db, trio["blend"], trio["cleo"], anonymous=True)
    body = _ok(trio["api"]["ana"].get(f"{trio['url']}/tracks"))
    assert "Cleo" not in str(body) and "cleo" not in str(body) and str(trio["ids"]["cleo"]) not in str(body)
    assert "Ben" not in str(_reasons(body))  # (only herself)
    assert body["shares"] == {"people": [], "hidden": 3}
    hers = _ok(trio["api"]["cleo"].get(f"{trio['url']}/tracks"))
    assert _reasons(hers)[2] == "One of your favorites"


def test_switches_act_when_it_is_read(db: Session, trio: dict[str, Any]) -> None:
    """Turned off after the playlist was made, and long before the next one."""
    ana, url = trio["api"]["ana"], f"{trio['url']}/tracks"
    h.share(db, trio["blend"], trio["ben"], tracks=False)
    body = _ok(ana.get(url))
    assert "Ben" not in str(_reasons(body))
    h.share(db, trio["blend"], trio["ben"], tracks=True, statistics=False)
    body = _ok(ana.get(url))
    assert body["shares"] == {"people": [], "hidden": 3} and "Ben" in _reasons(body)[1]
    h.share(db, trio["blend"], trio["cleo"], statistics=False)
    assert [p["name"] for p in _ok(ana.get(url))["shares"]["people"]] == ["You"]


def test_someone_who_left(db: Session, trio: dict[str, Any]) -> None:
    h.leave(db, trio["blend"], trio["ben"])
    body = _ok(trio["api"]["ana"].get(f"{trio['url']}/tracks"))
    assert "Ben" not in str(body)
    assert "former participant" in _reasons(body)[0]
    assert len(body["shares"]["people"]) == 0 or "Ben" not in str(body["shares"])
    _error(trio["api"]["ben"].get(f"{trio['url']}/tracks"), 404)


def test_restricted_people_see_what_they_may(db: Session, trio: dict[str, Any]) -> None:
    """An explicit track is hidden, never replaced and never named; what they may see comes with everything."""
    blend, songs = trio["blend"], trio["songs"]
    eve = h.make_user(db, "eve", role="restricted", hide_explicit=True)
    h.join(db, blend, eve)
    songs[1].explicit, songs[1].isrc = True, "USAAA2400001"
    twin = h.song(db, "Song 1 (clean)", artist="Band 1")
    twin.isrc = "USAAA2400001"
    db.commit()
    api = trio["api"]["eve"] = login(TestClient(trio["api"]["ana"].client.app), "eve", h.PASSWORD)
    body = _ok(api.get(f"{trio['url']}/tracks"))
    assert [i["track"]["title"] for i in body["items"]] == ["Song 0", "Song 2"] and body["hidden"] == 1
    assert body["warnings"][0]["code"] == "restricted_hidden" and "Song 1" not in str(body)
    saved = _ok(api.post(f"{trio['url']}/snapshots/{trio['shot'].id}/save-playlist"), 201)
    assert (saved["added"], saved["hidden"], saved["skipped"]) == (2, 1, [])


def test_api_keys_get_no_names(app: Any, trio: dict[str, Any]) -> None:
    made = (
        trio["api"]["ana"].post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["playlists:read"]}).json()
    )
    key = {"Authorization": f"Bearer {made['token']}"}
    fresh = TestClient(app)
    for path in ("tracks", f"snapshots/{trio['shot'].id}"):
        body = _ok(fresh.get(f"{trio['url']}/{path}", headers=key))
        assert len(body["items"]) == 3 and body["shares"]["people"] == []
        assert not any(
            name in str(body) for name in ("Ana", "Ben", "Cleo", "You", *map(str, trio["ids"].values()))
        )


# --- another recording they can play --------------------------------------------------------------------------------------


def test_another_recording_for_whoever_cant_play_one(db: Session, trio: dict[str, Any]) -> None:
    blend, songs = trio["blend"], trio["songs"]
    songs[0].available, songs[0].isrc = False, "USAAA2400002"
    other = h.song(db, "Song 0", artist="Band 0")
    other.isrc = "USAAA2400002"
    live = h.song(db, "Song 1 (Live)", artist="Band 1", versions=["live"])
    h.work(db, "Song 1", songs[1], live)
    songs[1].available = False
    songs[2].available = False  # nothing in its place
    db.commit()
    body = _ok(trio["api"]["ana"].get(f"{trio['url']}/tracks"))
    first, second, third = body["items"]
    assert first["track"]["id"] == str(other.id) and first["substitute"]["kind"] == "same"
    assert first["key"] == f"t:{songs[0].id}"  # votes stay with the recording in the Blend
    assert second["track"]["id"] == str(live.id) and second["substitute"]["kind"] == "version"
    assert not third["playable"] and third["substitute"] is None and third["reference"]["title"] == "Song 2"
    blend.rules = {**blend.rules, "availability": "listener", "versions": {"exclude": ["live"]}}
    db.commit()
    body = _ok(trio["api"]["ana"].get(f"{trio['url']}/tracks"))
    assert [i["track"]["id"] for i in body["items"]] == [str(other.id)] and body["skipped"] == 2


# --- playlists from before ------------------------------------------------------------------------------------------------


def test_past_playlists(db: Session, trio: dict[str, Any], dispatched: Dispatched) -> None:
    api, url, blend = trio["api"]["ben"], trio["url"], trio["blend"]
    newer = h.song(db, "Newer")
    second = h.snapshot(db, blend, [h.entry(trio["songs"][0], "shared_favorite"), h.entry(newer, "exploration")],
                        trigger="schedule")  # fmt: skip
    body = _ok(api.get(f"{url}/snapshots"))
    assert [(i["number"], i["current"]) for i in body["items"]] == [(2, True), (1, False)]
    assert body["items"][1]["current_to"] and body["next_cursor"] is None
    page = _ok(api.get(f"{url}/snapshots", params={"limit": 1}))
    rest = _ok(api.get(f"{url}/snapshots", params={"limit": 1, "cursor": page["next_cursor"]}))
    assert [i["number"] for i in (*page["items"], *rest["items"])] == [2, 1]

    old = _ok(api.get(f"{url}/snapshots/{trio['shot'].id}"))
    assert [i["track"]["title"] for i in old["items"]] == ["Song 0", "Song 1", "Song 2"]
    assert not any(i["new"] for i in old["items"]) and old["rules"]["artist_max"] == 4
    assert "s3cret" not in str(old) and old["snapshot"]["number"] == 1

    changed = _ok(api.get(f"{url}/snapshots/{second.id}/changes"))
    assert changed["previous"]["number"] == 1
    assert [i["track"]["title"] for i in changed["added"]["items"]] == ["Newer"]
    assert [i["track"]["title"] for i in changed["left"]["items"]] == ["Song 1", "Song 2"]
    first = _ok(api.get(f"{url}/snapshots/{trio['shot'].id}/changes"))
    assert first["previous"] is None and first["added"]["items"] == [] and first["left"]["items"] == []

    other = h.make_blend(db, trio["ana"], trio["ben"])
    _error(api.get(f"{API}/blends/{other.id}/snapshots/{trio['shot'].id}"), 404)
    _error(api.get(f"{url}/snapshots/{uuid.uuid4()}"), 404)


def test_saving_and_deleting_playlists(db: Session, trio: dict[str, Any]) -> None:
    ana, ben, url, blend = trio["api"]["ana"], trio["api"]["ben"], trio["url"], trio["blend"]
    _error(ben.post(f"{url}/snapshots", json={}), 403)
    with h.recorded_signals() as seen:
        saved = _ok(ana.post(f"{url}/snapshots", json={"title": "  Summer  "}), 201)
    assert (saved["kind"], saved["title"], saved["keep"], saved["current"]) == (
        "saved",
        "Summer",
        True,
        False,
    )
    assert saved["tracks"] == 3 and saved["current_from"] is None
    assert [s.kind for s in seen.of("snapshot_created")] == ["saved"]
    db.scalars(
        select(BlendEntry).where(BlendEntry.snapshot_id == trio["shot"].id)
    ).first().removed_at = utcnow()  # type: ignore[union-attr]
    db.commit()
    assert len(_ok(ben.get(f"{url}/snapshots/{saved['id']}"))["items"]) == 3  # it stays as it was
    assert len(_ok(ben.get(f"{url}/tracks"))["items"]) == 2

    h.snapshot(db, blend, [h.entry(trio["songs"][0])])
    old = str(trio["shot"].id)
    kept_one = _ok(ana.post(f"{url}/snapshots", json={"snapshot_id": old, "title": "The first"}), 201)
    assert (kept_one["id"], kept_one["kind"], kept_one["keep"]) == (old, "generated", True)
    listed = _ok(ben.get(f"{url}/snapshots", params={"kind": "saved"}))["items"]
    assert {i["title"] for i in listed} == {"Summer", "The first"}

    current = str(blend.current_snapshot_id)
    _error(ana.delete(f"{url}/snapshots/{current}"), 409)
    _error(ben.delete(f"{url}/snapshots/{saved['id']}"), 403)
    h.member(db, blend, trio["ben"]).role = "curator"
    db.commit()
    _error(ben.delete(f"{url}/snapshots/{old}"), 403)
    _ok(ben.delete(f"{url}/snapshots/{saved['id']}"), 204)
    _ok(ana.delete(f"{url}/snapshots/{old}"), 204)
    assert [i["id"] for i in _ok(ana.get(f"{url}/snapshots"))["items"]] == [current]


def test_a_blend_keeps_a_limited_number_of_saved_playlists(
    db: Session, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snapshots, "MAX_SAVED", 1)
    api, url = trio["api"]["ana"], f"{trio['url']}/snapshots"
    _ok(api.post(url), 201)
    assert "at most 1" in _error(api.post(url), 409)["message"]


def test_saving_one_as_an_ordinary_playlist(db: Session, trio: dict[str, Any]) -> None:
    """In order, with a slot for what isn't in the library, and what can't be placed is told."""
    blend, songs, ben = trio["blend"], trio["songs"], trio["ben"]
    wish = external(db, "A wish", "Wish Band")
    gone = h.song(db, "Gone")
    rows = [h.entry(songs[2]), h.entry(wish, "discovery"), h.entry(gone), h.entry(songs[0])]
    shot = h.snapshot(db, blend, rows)
    db.delete(gone)
    db.commit()
    url = f"{trio['url']}/snapshots/{shot.id}/save-playlist"
    body = _ok(trio["api"]["ben"].post(url, json={"name": "Mine"}), 201)
    assert (body["name"], body["added"], body["unmatched"], body["hidden"]) == ("Mine", 2, 1, 0)
    assert body["skipped"] == [{"title": "Gone", "artist": "Artist", "reason": "not_in_library"}]
    playlist = db.get_one(Playlist, uuid.UUID(body["playlist_id"]))
    assert (playlist.kind, playlist.owner_id, playlist.visibility) == ("custom", ben.id, "private")
    entries = db.scalars(
        select(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id).order_by(PlaylistEntry.position)
    ).all()
    assert [(e.track_id, e.external_recording_id) for e in entries] == [
        (songs[2].id, None), (None, wish.id), (songs[0].id, None)]  # fmt: skip
    assert _ok(trio["api"]["ben"].post(url), 201)["name"] == "Road trip"
    _error(trio["api"]["dan"].post(url), 404)


def test_an_archived_blend_can_still_be_read(db: Session, trio: dict[str, Any]) -> None:
    trio["blend"].status = "archived"
    db.commit()
    api, url = trio["api"]["ana"], trio["url"]
    assert len(_ok(api.get(f"{url}/tracks"))["items"]) == 3
    _ok(api.post(f"{url}/snapshots/{trio['shot'].id}/save-playlist"), 201)
    for path in ("refresh", "generate", "snapshots"):
        _error(api.post(f"{url}/{path}", json={}), 409, "blend_archived")
    assert (
        _ok(api.put(f"{url}/keep", json={"keep": True}))["tracks"] == 3
    )  # their own copy: the Blend stays as it is


# --- asking for one ---------------------------------------------------------------------------------------------------------


def test_asking_for_a_new_playlist(db: Session, trio: dict[str, Any], dispatched: Dispatched) -> None:
    ana, ben, url, blend = trio["api"]["ana"], trio["api"]["ben"], trio["url"], trio["blend"]
    _error(ben.post(f"{url}/refresh"), 403)
    first = _ok(ana.post(f"{url}/refresh"), 202)["job"]
    assert (first["kind"], first["trigger"], first["yours"]) == ("generate", "manual", True)
    assert _ok(ana.post(f"{url}/generate", json={}), 202)["job"]["id"] == first["id"]
    for user, style in (("ana", "rock"), ("ben", "rap"), ("cleo", "folk")):
        h.store_profile(db, trio[user], fan(scene(db, style)))
    assert h.run_jobs_inline(dispatched)[0] == "completed"
    late = _error(ana.post(f"{url}/refresh"), 409, "blend_refresh_too_soon")
    assert late["details"]["retry_at"]
    db.expire_all()
    blend.last_error = {"code": "no_tracks", "message": "x", "hint": "y", "at": "2027-01-01T00:00:00Z"}
    db.commit()
    assert _ok(ana.post(f"{url}/refresh"), 202)["job"]["trigger"] == "retry"  # after a failure at any time
    _error(ana.post(f"{url}/generate", json={"mode": "comfort"}), 422)


# --- trying out other rules ------------------------------------------------------------------------------------------------


@pytest.fixture
def styles(db: Session, trio: dict[str, Any]) -> dict[str, Any]:
    out = {"ana": "rock", "ben": "rap", "cleo": "folk"}
    found = {user: scene(db, name, artists=5) for user, name in out.items()}
    for user, where in found.items():
        h.store_profile(db, trio[user], fan(where))
    return found


def _preview(api: ApiClient, trio: dict[str, Any], dispatched: Dispatched, **changes: Any) -> tuple[str, Any]:
    job = _ok(api.post(f"{trio['url']}/generate", json={"preview": True, **changes}), 202)["job"]
    assert job["kind"] == "preview" and job["status"] == "queued"
    path = f"{trio['url']}/previews/{job['id']}"
    assert _ok(api.get(path))["playlist"] is None
    h.run_jobs_inline(dispatched)
    return path, _ok(api.get(path))


def test_trying_out_other_rules(
    db: Session, trio: dict[str, Any], styles: dict[str, Any], dispatched: Dispatched
) -> None:
    ana, blend, before = trio["api"]["ana"], trio["blend"], trio["shot"].id
    rules = {"length": {"unit": "tracks", "value": 15}}
    path, body = _preview(ana, trio, dispatched, mode="comfort", weighting="host_priority", rules=rules)
    made = body["playlist"]
    assert body["job"]["status"] == "completed" and len(made["items"]) == 15 == made["tracks"]
    assert (made["mode"], made["weighting"], made["left"], made["new"]) == ("comfort", "host_priority", 3, 15)
    assert made["rules"]["artist_max"] == 4  # the rest as the Blend has it
    assert [i["track"]["title"] for i in made["leaving"]] == ["Song 0", "Song 1", "Song 2"]
    assert all(i["new"] and i["reason"]["text"] for i in made["items"])
    assert made["shares"]["people"][0]["name"] == "You" and made["shares"]["people"][0]["weight"] == 50
    db.expire_all()
    assert blend.current_snapshot_id == before and (blend.mode, blend.weighting) == ("balanced", "equal")
    assert db.scalars(select(BlendSnapshot.id)).all() == [before]
    get_redis().delete(previews._key(uuid.UUID(body["job"]["id"])))
    _error(ana.get(path), 404)


def test_previews_are_private_and_follow_the_switches(
    db: Session, trio: dict[str, Any], styles: dict[str, Any], dispatched: Dispatched
) -> None:
    ana, ben, blend = trio["api"]["ana"], trio["api"]["ben"], trio["blend"]
    path, body = _preview(ana, trio, dispatched, mode="comfort")
    _error(ben.get(path), 404)
    job_id = body["job"]["id"]
    _error(ben.post(f"{trio['url']}/jobs/{job_id}/cancel"), 404)
    assert job_id not in ben.get(f"{trio['url']}").text
    row = h.member(db, blend, trio["cleo"])
    choices = consent.current(row)
    choices.sharing.artists = choices.sharing.genres = choices.sharing.tracks = False
    consent.change(db, blend, row, choices)
    db.commit()
    _error(ana.get(path), 409)  # made with what Cleo shared before
    _error(ana.get(path.replace(job_id, str(uuid.uuid4()))), 404)


def test_who_may_try_out_what(db: Session, trio: dict[str, Any], styles: Any, dispatched: Dispatched) -> None:
    ana, ben, url = trio["api"]["ana"], trio["api"]["ben"], f"{trio['url']}/generate"
    _error(ben.post(url, json={"preview": True}), 403)
    h.member(db, trio["blend"], trio["ben"]).role = "curator"
    db.commit()
    _, body = _preview(ben, trio, dispatched)  # what the next one might look like
    assert len(body["playlist"]["items"]) == 12
    _error(ben.post(url, json={"preview": True, "mode": "comfort"}), 403)
    _error(ana.post(url, json={"preview": True, "mode": "loud"}), 422)
    _error(ana.post(url, json={"preview": True, "rules": {"artist_max": 0}}), 422)
    _error(ana.post(url, json={"preview": True, "rules": {"length": {"unit": "tracks", "value": 499}}}), 422)
    first = _ok(ana.post(url, json={"preview": True, "mode": "comfort"}), 202)["job"]["id"]
    second = _ok(ana.post(url, json={"preview": True, "mode": "discovery"}), 202)["job"]["id"]
    assert _ok(ana.get(f"{trio['url']}/previews/{first}"))["job"]["status"] == "cancelled" and first != second


def test_only_who_may_configure_sees_what_an_extension_was_given(
    db: Session, trio: dict[str, Any], styles: Any, dispatched: Dispatched
) -> None:
    blend, given = trio["blend"], {"module_id": "m", "key": "k", "config": {"token": "s3cret"}}
    blend.rules = {**blend.rules, "extensions": [given]}
    h.member(db, blend, trio["ben"]).role = "curator"  # may make one, but not change the settings
    db.commit()
    _, mine = _preview(trio["api"]["ana"], trio, dispatched)
    assert mine["playlist"]["rules"]["extensions"] == [given]
    _, his = _preview(trio["api"]["ben"], trio, dispatched)
    assert his["playlist"]["rules"]["extensions"] == [{**given, "config": {}}]
    assert "s3cret" not in str(his) and "s3cret" not in str(_ok(trio["api"]["ben"].get(trio["url"])))


def test_a_preview_that_cant_be_made(
    db: Session, trio: dict[str, Any], styles: Any, dispatched: Dispatched
) -> None:
    _, body = _preview(trio["api"]["ana"], trio, dispatched, rules={"content": {"decades": [1910]}})
    assert body["job"]["status"] == "failed" and body["job"]["result"]["code"] == "no_tracks"
    assert body["playlist"] is None
    db.expire_all()
    assert trio["blend"].last_error is None  # nothing happened to the Blend


# --- the kept copy -----------------------------------------------------------------------------------------------------------


def _copy(db: Session, member_id: uuid.UUID) -> tuple[Playlist, list[str]]:
    db.expire_all()
    row = db.get_one(BlendMember, member_id)
    playlist = db.get_one(Playlist, row.playlist_id)
    tracks = db.scalars(
        select(PlaylistEntry.track_id)
        .where(PlaylistEntry.playlist_id == playlist.id)
        .order_by(PlaylistEntry.position)
    )
    return playlist, [f"t:{i}" for i in tracks]


def test_keeping_the_playlist(db: Session, trio: dict[str, Any], styles: Any, dispatched: Dispatched) -> None:
    ben, url, blend, mine = trio["api"]["ben"], f"{trio['url']}/keep", trio["blend"], trio["ids"]["ben"]
    body = _ok(ben.put(url, json={"keep": True}))
    playlist, tracks = _copy(db, mine)
    assert body == {"keep_playlist": True, "playlist_id": str(playlist.id), "tracks": 3}
    assert (playlist.kind, playlist.name, playlist.visibility) == ("blend", "Road trip", "private")
    assert tracks == [f"t:{s.id}" for s in trio["songs"]]
    assert _ok(ben.put(url, json={"keep": True}))["playlist_id"] == str(playlist.id)  # not a second one

    run(db, blend, dispatched)
    again, tracks = _copy(db, mine)
    assert again.id == playlist.id and tracks == keys(generate.current(db, blend)) and len(tracks) == 12
    told = db.scalars(select(PlaylistActivity).where(PlaylistActivity.playlist_id == playlist.id)).all()
    assert {a.action for a in told} >= {"blend_updated"} and all(a.actor_id is None for a in told if
                                                                 a.action == "blend_updated")  # fmt: skip
    saved = db.scalars(
        select(VaultRevision).where(
            VaultRevision.entity_type == "playlist", VaultRevision.entity_id == str(playlist.id)
        )
    ).all()
    assert len(saved) >= 1  # what it replaced can be brought back

    off = _ok(ben.put(url, json={"keep": False}))
    assert off == {"keep_playlist": False, "playlist_id": str(playlist.id), "tracks": 0}
    db.expire_all()
    assert playlist.kind == "custom" and playlist.entry_count == 12
    run(db, blend, dispatched)
    db.expire_all()
    assert playlist.entry_count == 12 and db.get_one(BlendMember, mine).playlist_id is None
    _ok(ben.put(url, json={"keep": True}))
    _ok(ben.put(url, json={"keep": False, "remove": True}))
    assert len(db.scalars(select(Playlist)).all()) == 1


def test_everyones_copy_holds_what_they_can_play(db: Session, trio: dict[str, Any]) -> None:
    blend, songs = trio["blend"], trio["songs"]
    eve = h.make_user(db, "eve", role="restricted", hide_explicit=True)
    row = h.join(db, blend, eve)
    songs[0].explicit = True
    songs[1].available, songs[1].isrc = False, "USAAA2400003"
    twin = h.song(db, "Song 1", artist="Band 1")
    twin.isrc = "USAAA2400003"
    db.commit()
    for user in ("ana", "ben"):
        _ok(trio["api"][user].put(f"{trio['url']}/keep", json={"keep": True}))
    api = login(TestClient(trio["api"]["ana"].client.app), "eve", h.PASSWORD)
    assert _ok(api.put(f"{trio['url']}/keep", json={"keep": True}))["tracks"] == 2
    assert _copy(db, row.id)[1] == [f"t:{twin.id}", f"t:{songs[2].id}"]
    assert _copy(db, trio["ids"]["ana"])[1] == [f"t:{songs[0].id}", f"t:{twin.id}", f"t:{songs[2].id}"]


def test_changes_by_hand_reach_the_copies_once(db: Session, trio: dict[str, Any]) -> None:
    blend, ids = trio["blend"], trio["ids"]
    _ok(trio["api"]["ben"].put(f"{trio['url']}/keep", json={"keep": True}))
    playlist, _ = _copy(db, ids["ben"])
    for n in (0, 1):
        entry = db.scalars(
            select(BlendEntry).where(BlendEntry.recording_key == f"t:{trio['songs'][n].id}")
        ).one()
        entry.removed_at = utcnow()
        db.flush()
        signals.send(db, blend, "playlist_changed", snapshot_id=trio["shot"].id)
        db.commit()
    assert playlist.entry_count == 3
    jobs.load_modules()
    assert tick._steps["playlists.keep"].fn(db, utcnow()) == 1
    db.commit()
    assert _copy(db, ids["ben"])[1] == [f"t:{trio['songs'][2].id}"]
    assert not db.scalars(select(BlendLedgerEntry).where(BlendLedgerEntry.kind == kept.CHANGED)).all()
    assert tick._steps["playlists.keep"].fn(db, utcnow()) == 0
    updates = select(PlaylistActivity).where(
        PlaylistActivity.playlist_id == playlist.id, PlaylistActivity.action == "blend_updated"
    )
    assert len(db.scalars(updates).all()) == 2  # when it was made, and once for both changes


def test_deleting_the_copy_turns_it_off(
    db: Session, trio: dict[str, Any], styles: Any, dispatched: Dispatched
) -> None:
    ben = trio["api"]["ben"]
    made = _ok(ben.put(f"{trio['url']}/keep", json={"keep": True}))
    assert ben.delete(f"{API}/playlists/{made['playlist_id']}").status_code in (200, 204)
    run(db, trio["blend"], dispatched)
    row = db.get_one(BlendMember, trio["ids"]["ben"])
    assert not row.keep_playlist and row.playlist_id is None
    assert db.scalars(select(Playlist).where(Playlist.owner_id == trio["ben"].id)).all() == []


def test_leaving_keeps_an_ordinary_playlist(db: Session, trio: dict[str, Any]) -> None:
    _ok(trio["api"]["ben"].put(f"{trio['url']}/keep", json={"keep": True}))
    playlist, _ = _copy(db, trio["ids"]["ben"])
    members.erase(db, trio["blend"], db.get_one(BlendMember, trio["ids"]["ben"]))
    db.commit()
    db.expire_all()
    assert playlist.kind == "custom" and playlist.entry_count == 3


def test_before_the_first_playlist(
    db: Session, trio: dict[str, Any], styles: Any, dispatched: Dispatched
) -> None:
    blend = h.make_blend(db, trio["ana"], trio["ben"], name="New", settings={"rules": RULES})
    url = f"{API}/blends/{blend.id}/keep"
    assert _ok(trio["api"]["ana"].put(url, json={"keep": True})) == {
        "keep_playlist": True, "playlist_id": None, "tracks": 0}  # fmt: skip
    run(db, blend, dispatched, "created")
    assert len(_copy(db, h.member(db, blend, trio["ana"]).id)[1]) == 12


def test_demo_guests_store_nothing(trio: dict[str, Any], app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.core.config import get_settings

    monkeypatch.setattr(get_settings(), "demo_mode", True)
    guest = ApiClient(TestClient(app))
    assert guest.post(f"{API}/auth/demo", json={}).status_code in (200, 201)
    _error(guest.put(f"{trio['url']}/keep", json={"keep": True}), 403)
    _error(guest.post(f"{trio['url']}/snapshots/{trio['shot'].id}/save-playlist"), 403)


def test_every_warning_and_trigger_has_words() -> None:
    assert set(registry.TRIGGER_LABELS) >= set(registry.TRIGGERS)
    for code in ("not_enough_tracks", "few_shared_interests", "analysis_missing", "external_off", "stale_profile",
                 "participants_paused", "no_history", "limited_history"):  # fmt: skip
        assert registry.warning(code)["message"]
