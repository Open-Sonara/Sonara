"""Sonara Blend (Phase 42), the routes for voting and curating (decisions §9, §15): who may use which, what the answers
look like for different people, refusals, demo guests, archived Blends, and playlists made from a Blend.

What others may learn about anonymous votes is in ``test_blend_anonymity.py``."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import AuditLog, BlendFeedback, Favorite, Playlist, PlaylistEntry, PlaylistMember
from sonara.services.blend import generate, service
from tests import blend_helpers as h
from tests import blend_voting_helpers as v
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

API = "/api/v1"
ROLES = {"ana": "owner", "ada": "administrator", "cara": "curator", "pete": "participant", "vera": "viewer"}


@pytest.fixture
def crowd(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """One person per role, and Otto, who isn't in the Blend. One veto is enough here."""
    complete_setup(client)
    people = {name: h.make_user(db, name) for name in (*ROLES, "otto")}
    blend = h.make_blend(db, people["ana"], settings=v.rules("any"))
    for name, role in list(ROLES.items())[1:]:
        h.join(db, blend, people[name], role=role)
    songs = {t: h.song(db, t, artist=f"{t} band") for t in ("One", "Two", "Three", "Four", "Five")}
    h.snapshot(
        db,
        blend,
        [h.entry(songs[t], members=[h.member(db, blend, people["pete"])]) for t in ("One", "Two", "Three")],
    )
    return {"blend": blend, "url": f"{API}/blends/{blend.id}", "people": people, "songs": songs, "app": app,
            "keys": {t: v.key(s) for t, s in songs.items()},
            "api": {n: login(TestClient(app), n, h.PASSWORD) for n in people}}  # fmt: skip


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def _error(response: Any, status: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    assert code is None or error["code"] == code, error
    return error


def _titles(listed: list[dict[str, Any]]) -> list[str]:
    return [item["track"]["title"] for item in listed]


# --- who may -----------------------------------------------------------------------------------------------------------


def test_who_may_do_what(crowd: dict[str, Any], db: Session) -> None:
    url, keys = crowd["url"], crowd["keys"]
    calls = {  # what it needs, who has it here, what is sent
        "vote": ({"ana", "ada", "cara", "pete"}, "POST", "feedback",
                 {"recording_key": keys["One"], "aspect": "reaction", "value": "like"}),
        "leave out": ({"ana", "ada", "cara", "pete"}, "POST", "exclusions", {"kind": "language", "ref": "de"}),
        "configure": ({"ana", "ada"}, "POST", "exclusions", {"kind": "language", "ref": "fr", "for": "blend"}),
        "note": ({"ana", "ada", "cara", "pete"}, "PUT", f"notes/{keys['One']}", {"text": "Good"}),
        "pin": ({"ana", "ada", "cara"}, "PUT", f"pins/{keys['One']}", {}),
        "unpin": ({"ana", "ada", "cara"}, "DELETE", f"pins/{keys['One']}", None),
        "see votes": (set(ROLES), "GET", "votes", None),
        "see exclusions": (set(ROLES), "GET", "exclusions", None),
        "see suggestions": (set(ROLES), "GET", "suggestions", None),
        "see added": (set(ROLES), "GET", "curated", None),
        "see notes": (set(ROLES), "GET", "notes", None),
    }  # fmt: skip
    for what, (may, method, path, body) in calls.items():
        for name, api in crowd["api"].items():
            r = api.client.request(method, f"{url}/{path}", headers=api._headers(), json=body)
            expected = 404 if name == "otto" else None if name in may else 403
            assert r.status_code == expected or (expected is None and r.status_code < 300), (
                f"{what}, {name}: {r.text}"
            )
    # nothing about votes, exclusions, pins or notes is written down for administrators
    assert not db.scalars(select(AuditLog.action).where(AuditLog.target_id == str(crowd["blend"].id))).all()


def test_the_owner_decides_what_participants_may(crowd: dict[str, Any], db: Session) -> None:
    api, url, keys = crowd["api"], crowd["url"], crowd["keys"]
    _error(api["pete"].post(f"{url}/curated", json={"recording_keys": [keys["Four"]]}), 403)
    rights = {"participant": {"curate": True, "vote": False, "suggest": False}}
    _ok(api["ana"].patch(url, json={"settings": {"permissions": rights}}))
    _ok(api["pete"].post(f"{url}/curated", json={"recording_keys": [keys["Four"]]}), 201)
    _error(api["pete"].post(f"{url}/suggestions", json={"recording_key": keys["Five"]}), 403)
    _error(
        api["pete"].post(
            f"{url}/feedback", json={"recording_key": keys["One"], "aspect": "veto", "value": "veto"}
        ),
        403,
    )
    rule = _ok(api["pete"].get(f"{url}/votes"))["rule"]
    assert not rule["can_react"] and not rule["can_veto"] and rule["eligible"] == 3


def test_an_archived_blend_is_only_read(crowd: dict[str, Any], db: Session) -> None:
    api, url, keys = crowd["api"]["ana"], crowd["url"], crowd["keys"]
    _ok(api.post(f"{url}/archive"))
    for method, path, body in (
        ("post", "feedback", {"recording_key": keys["One"], "aspect": "veto", "value": "veto"}),
        ("post", "exclusions", {"kind": "explicit"}), ("post", "suggestions", {"recording_key": keys["Four"]}),
        ("post", "curated", {"recording_keys": [keys["Four"]]}), ("put", f"pins/{keys['One']}", {}),
        ("put", f"notes/{keys['One']}", {"text": "x"}),
    ):  # fmt: skip
        _error(getattr(api, method)(f"{url}/{path}", json=body), 409, "blend_archived")
    assert len(_ok(api.get(f"{url}/votes"))["items"]) == 3


def test_demo_guests_change_nothing(
    crowd: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if somebody put one into a Blend."""
    from sonara.core.config import get_settings
    from sonara.models import User

    monkeypatch.setattr(get_settings(), "demo_mode", True)
    demo = ApiClient(TestClient(crowd["app"]))
    assert demo.post(f"{API}/auth/demo", json={}).status_code in (200, 201)
    user = db.scalars(
        select(User).where(User.id == uuid.UUID(_ok(demo.get(f"{API}/auth/me"))["user"]["id"]))
    ).one()
    h.join(db, crowd["blend"], user, role="curator")
    url, key = crowd["url"], crowd["keys"]["One"]
    _ok(demo.get(f"{url}/votes"))
    for method, path, body in (
        ("post", "feedback", {"recording_key": key, "aspect": "veto", "value": "veto"}),
        ("post", "exclusions", {"kind": "explicit"}), ("delete", f"exclusions/{uuid.uuid4()}", None),
        ("post", "suggestions", {"recording_key": crowd["keys"]["Four"]}),
        ("post", f"suggestions/{uuid.uuid4()}/approve", None), ("post", f"suggestions/{uuid.uuid4()}/reject", None),
        ("post", f"suggestions/{uuid.uuid4()}/withdraw", None), ("post", "curated", {"recording_keys": [key]}),
        ("patch", "curated", {"expected_version": 1, "order": []}), ("patch", f"curated/{key}", {"note": None}),
        ("delete", f"curated/{key}", None), ("put", f"pins/{key}", {}), ("delete", f"pins/{key}", None),
        ("put", f"notes/{key}", {"text": "x"}), ("delete", f"notes/{key}", None), ("post", "playlists", {"name": "x"}),
    ):  # fmt: skip
        kw = {} if body is None else {"json": body}
        assert getattr(demo, method)(f"{url}/{path}", **kw).status_code == 403, f"{method} {path}"
    assert db.scalar(select(func.count()).select_from(BlendFeedback)) == 0


# --- votes --------------------------------------------------------------------------------------------------------------


def test_the_answer_to_a_vote(crowd: dict[str, Any], db: Session) -> None:
    api, url, keys, people = crowd["api"], crowd["url"], crowd["keys"], crowd["people"]
    body = {"recording_key": keys["One"], "aspect": "reaction", "value": "love"}
    said = _ok(api["pete"].post(f"{url}/feedback", json=body))
    assert said == {
        "key": keys["One"], "state": "none", "votable": True, "closes_at": None,
        "totals": {"likes": 0, "loves": 1, "dislikes": 0, "skips": 0, "more": 0, "less": 0, "vetoes": 0,
                   "approvals": 0, "rejections": 0, "eligible": 4},
        "you": {"reaction": "love", "steer": None, "veto": None, "approval": None, "anonymous": False, "pending": False},
        "named": [], "applied_globally": None,
    }  # fmt: skip
    assert not db.scalar(select(Favorite).where(Favorite.user_id == people["pete"].id))
    said = _ok(api["pete"].post(f"{url}/feedback", json={**body, "apply_globally": True}))
    assert said["applied_globally"] == "favorite"
    assert (
        db.scalar(select(Favorite.entity_id).where(Favorite.user_id == people["pete"].id))
        == crowd["songs"]["One"].id
    )
    _ok(
        api["cara"].post(
            f"{url}/feedback", json={"recording_key": keys["Two"], "aspect": "veto", "value": "veto"}
        )
    )
    listed = _ok(api["vera"].get(f"{url}/votes"))
    assert [i["key"] for i in listed["items"]] == [keys["One"], keys["Three"]] and listed["hidden"] == 0
    assert [p["name"] for p in listed["items"][0]["named"]] == ["Pete"]
    assert listed["rule"] == {
        "enabled": True, "rule": "any", "applies_to": "everything", "open_days": 7, "eligible": 4, "needed": 1,
        "can_react": False, "can_veto": False, "can_approve": False, "anonymous": {"allowed": True, "always": False, "note": None},
    }  # fmt: skip
    gone = _ok(
        api["vera"].get(f"{url}/votes", params={"keys": [keys["Two"], keys["Four"], f"t:{uuid.uuid4()}"]})
    )
    assert [(i["key"], i["state"], i["totals"]["vetoes"]) for i in gone["items"]] == [
        (keys["Two"], "vetoed", 1)
    ]
    back = _ok(
        api["cara"].post(
            f"{url}/feedback", json={"recording_key": keys["Two"], "aspect": "veto", "value": None}
        )
    )
    assert back["state"] == "none" and len(_ok(api["vera"].get(f"{url}/votes"))["items"]) == 3


def test_votes_that_make_no_sense(crowd: dict[str, Any]) -> None:
    api, url, key = crowd["api"]["pete"], f"{crowd['url']}/feedback", crowd["keys"]["One"]
    good = {"recording_key": key, "aspect": "reaction", "value": "like"}
    for change in ({"aspect": "opinion"}, {"value": "veto"}, {"value": "hate"}, {"aspect": "approval", "value": "approve"},
                   {"anonymous": "yes"}, {"member_id": "x"}, {"value": None, "apply_globally": True}):  # fmt: skip
        _error(api.post(url, json={**good, **change}), 422)
    for nowhere in (
        f"t:{uuid.uuid4()}",
        crowd["keys"]["Four"],
        "nonsense",
    ):  # Four is in the library, not in this Blend
        _error(api.post(url, json={**good, "recording_key": nowhere}), 404)


def test_votes_are_limited(crowd: dict[str, Any]) -> None:
    api, url = crowd["api"]["pete"], f"{crowd['url']}/feedback"
    body = {"recording_key": crowd["keys"]["One"], "aspect": "reaction", "value": "like"}
    answers = {api.post(url, json={**body, "value": ("like", "love")[n % 2]}).status_code for n in range(121)}
    assert answers == {200, 429}


def test_people_with_library_restrictions(crowd: dict[str, Any], db: Session) -> None:
    """What they may not see isn't named anywhere, and can't be voted on, suggested or curated by them."""
    kid = h.make_user(db, "kid", hide_explicit=True)
    blend, url, api = crowd["blend"], crowd["url"], crowd["api"]
    h.join(db, blend, kid, role="curator")
    little = login(TestClient(crowd["app"]), "kid", h.PASSWORD)
    loud, louder = h.song(db, "Loudness", explicit=True), h.song(db, "Louder", explicit=True)
    keys = [v.key(loud), v.key(louder)]
    _ok(api["ana"].post(f"{url}/curated", json={"recording_keys": [keys[0]], "note": "Loud!"}), 201)
    _ok(api["ana"].put(f"{url}/notes/{keys[0]}", json={"text": "So loud"}), 200)
    _ok(api["pete"].post(f"{url}/suggestions", json={"recording_key": keys[1]}), 201)
    _ok(
        api["ana"].post(
            f"{url}/feedback", json={"recording_key": keys[0], "aspect": "reaction", "value": "love"}
        )
    )
    votes = _ok(little.get(f"{url}/votes"))
    assert votes["hidden"] == 1 and keys[0] not in str(votes)
    shown = {p: _ok(little.get(f"{url}/{p}")) for p in ("curated", "suggestions", "notes", "votes")}
    assert shown["curated"]["hidden"] == 1 and shown["suggestions"]["hidden"] == 1
    assert "oud" not in str(shown) and not any(key in str(shown) for key in keys)
    for key in keys:
        _error(
            little.post(f"{url}/feedback", json={"recording_key": key, "aspect": "veto", "value": "veto"}),
            404,
        )
        _error(little.post(f"{url}/suggestions", json={"recording_key": key}), 404)
        _error(little.post(f"{url}/curated", json={"recording_keys": [key]}), 404)
        _error(little.delete(f"{url}/curated/{key}"), 404)
        _error(little.put(f"{url}/notes/{key}", json={"text": "x"}), 404)
    waiting = db.scalars(select(service.Blend).where(service.Blend.id == blend.id)).one()
    (row,) = v.suggestions_of(db, waiting)
    _error(little.post(f"{url}/suggestions/{row.id}/approve"), 404)


# --- suggestions --------------------------------------------------------------------------------------------------------


def test_suggesting_approving_rejecting(crowd: dict[str, Any], db: Session) -> None:
    api, url, keys = crowd["api"], f"{crowd['url']}/suggestions", crowd["keys"]
    made = _ok(api["pete"].post(url, json={"recording_key": keys["Four"], "note": "  For the drive "}), 201)
    assert (
        made["status"] == "pending"
        and made["item"]["track"]["title"] == "Four"
        and made["note"] == "For the drive"
    )
    assert made["by"]["you"] and made["can_withdraw"] and not made["can_decide"] and made["closes_at"]
    assert made["decided_by"] is None and not made["by_vote"] and made["votes"]["key"] == keys["Four"]
    seen = _ok(api["cara"].get(url))
    assert not seen["by_vote"] and seen["items"][0]["can_decide"] and seen["items"][0]["by"]["name"] == "Pete"
    _error(api["pete"].post(f"{url}/{made['id']}/approve"), 403)
    _error(api["cara"].post(f"{url}/{made['id']}/withdraw"), 403)
    done = _ok(api["cara"].post(f"{url}/{made['id']}/approve"))
    assert done["status"] == "approved" and done["decided_by"]["you"] and not done["can_decide"]
    _error(api["cara"].post(f"{url}/{made['id']}/reject"), 409)
    assert _ok(api["pete"].get(url))["items"] == []
    decided = _ok(api["pete"].get(f"{url}?status=decided"))["items"]
    assert [(s["status"], s["decided_by"]["name"]) for s in decided] == [("approved", "Cara")]
    no = _ok(api["pete"].post(url, json={"recording_key": keys["Five"]}), 201)
    _ok(api["cara"].post(f"{url}/{no['id']}/reject"))
    shown = _ok(api["pete"].get(f"{url}?status=all"))["items"]
    assert (shown[0]["status"], shown[0]["decided_by"]) == ("rejected", None)  # nobody is told who
    assert _error(api["pete"].post(url, json={"recording_key": keys["One"]}), 409)["details"] == {
        "reason": "in_playlist"
    }
    _error(api["pete"].post(f"{url}/{uuid.uuid4()}/withdraw"), 404)
    other = h.make_blend(db, crowd["people"]["ana"], name="Other")
    _error(api["ana"].post(f"{API}/blends/{other.id}/suggestions/{no['id']}/approve"), 404)


def test_suggestions_come_in_pages(crowd: dict[str, Any], db: Session) -> None:
    api, url = crowd["api"]["pete"], f"{crowd['url']}/suggestions"
    for n in range(5):
        v.suggest(db, crowd["blend"], crowd["people"]["pete"], h.song(db, f"S{n}"))
    seen: list[str] = []
    cursor: str | None = ""
    while cursor is not None:
        page = _ok(api.get(url, params={"limit": 2, **({"cursor": cursor} if cursor else {})}))
        seen += [item["item"]["track"]["title"] for item in page["items"]]
        cursor = page["next_cursor"]
    assert seen == ["S4", "S3", "S2", "S1", "S0"]


def test_voting_on_suggestions(crowd: dict[str, Any], db: Session) -> None:
    api, url, keys = crowd["api"], f"{crowd['url']}/suggestions", crowd["keys"]
    _ok(api["ana"].patch(crowd["url"], json={"settings": v.rules("majority", "suggestions")}))
    made = _ok(api["pete"].post(url, json={"recording_key": keys["Four"]}), 201)
    assert made["votes"]["you"]["approval"] == "approve" and made["votes"]["totals"]["eligible"] == 4
    one = _ok(api["cara"].post(f"{url}/{made['id']}/approve"))
    assert one["status"] == "pending" and one["votes"]["totals"]["approvals"] == 2
    _error(api["vera"].post(f"{url}/{made['id']}/approve"), 403)
    last = _ok(api["ada"].post(f"{url}/{made['id']}/approve"))
    assert last["status"] == "approved" and last["by_vote"] and last["decided_by"] is None
    made = _ok(api["pete"].post(url, json={"recording_key": keys["Five"]}), 201)
    quiet = _ok(api["cara"].post(f"{url}/{made['id']}/reject", json={"anonymous": True}))
    assert quiet["votes"]["you"]["pending"] and quiet["votes"]["totals"]["rejections"] == 0


def test_two_votes_at_the_same_moment(crowd: dict[str, Any], db: Session) -> None:
    """Each could be the one that decides: it's decided once, and no vote is lost."""
    api, url, keys = crowd["api"], crowd["url"], crowd["keys"]
    _ok(api["ana"].patch(url, json={"settings": v.rules("majority", "suggestions")}))
    made = _ok(api["pete"].post(f"{url}/suggestions", json={"recording_key": keys["Four"]}), 201)
    body = {"recording_key": keys["Four"], "aspect": "approval", "value": "approve"}
    with ThreadPoolExecutor(max_workers=3) as pool:
        answers = list(pool.map(lambda n: api[n].post(f"{url}/feedback", json=body), ("ana", "ada", "cara")))
    assert [r.status_code for r in answers] == [200, 200, 200]
    shown = _ok(api["vera"].get(f"{url}/suggestions?status=all"))["items"]
    assert [(s["id"], s["status"], s["votes"]["totals"]["approvals"]) for s in shown] == [
        (made["id"], "approved", 4)
    ]
    assert _titles(_ok(api["vera"].get(f"{url}/curated"))["added"]) == ["Four"]
    assert [e.title for e in generate.current(db, crowd["blend"])].count("Four") == 1


def test_another_version_shows_what_it_would_replace(crowd: dict[str, Any], db: Session) -> None:
    live = h.song(db, "One (live)", artist="One band", versions=["live"])
    h.work(db, "One", crowd["songs"]["One"], live)
    body = {"recording_key": v.key(live), "replaces_key": crowd["keys"]["One"]}
    made = _ok(crowd["api"]["pete"].post(f"{crowd['url']}/suggestions", json=body), 201)
    assert made["kind"] == "version" and made["replaces"]["track"]["title"] == "One"


# --- added tracks, pins, notes -----------------------------------------------------------------------------------------


def test_added_tracks_and_pins(crowd: dict[str, Any]) -> None:
    api, url, keys = crowd["api"], crowd["url"], crowd["keys"]
    body = {"recording_keys": [keys["Four"], keys["Five"], keys["Four"]], "note": "Try these"}
    made = _ok(api["cara"].post(f"{url}/curated", json=body), 201)
    assert _titles(made["added"]) == ["Four", "Five"] and made["skipped"] == [] and made["can_curate"]
    assert (
        made["added"][0]["by"]["you"]
        and made["added"][0]["hide_name"] is False
        and made["added"][0]["in_playlist"]
    )
    again = _ok(api["ana"].post(f"{url}/curated", json={"recording_keys": [keys["Five"]]}), 201)
    assert again["skipped"] == [{"key": keys["Five"], "reason": "It was added already."}]
    _ok(api["ana"].put(f"{url}/pins/{keys['Two']}", json={"hide_name": True}))
    seen = _ok(api["vera"].get(f"{url}/curated"))
    assert _titles(seen["pinned"]) == ["Two"] and seen["pinned"][0]["by"]["name"] == "A participant"
    assert (
        seen["added"][0]["by"]["name"] == "Cara"
        and seen["added"][0]["hide_name"] is None
        and not seen["can_curate"]
    )
    moved = _ok(api["ada"].patch(f"{url}/curated", json={"expected_version": seen["version"],
                                                          "order": [keys["Five"], keys["Four"]]}))  # fmt: skip
    assert _titles(moved["added"]) == ["Five", "Four"]
    stale = _error(
        api["ana"].patch(f"{url}/curated", json={"expected_version": seen["version"], "order": []}),
        409,
        "conflict",
    )
    assert stale["details"] == {"current_version": moved["version"]}
    changed = _ok(api["cara"].patch(f"{url}/curated/{keys['Four']}", json={"hide_name": True, "note": None}))
    assert changed["added"][1]["hide_name"] is True and changed["added"][1]["note"] is None
    _error(api["cara"].patch(f"{url}/curated/{keys['Four']}", json={}), 422)
    _error(api["ana"].patch(f"{url}/curated/{keys['Four']}", json={"hide_name": False}), 422)
    assert _titles(_ok(api["ana"].delete(f"{url}/curated/{keys['Five']}"))["added"]) == ["Four"]
    assert _ok(api["ana"].delete(f"{url}/pins/{keys['Two']}"))["pinned"] == []
    _ok(
        api["ana"].post(
            f"{url}/feedback", json={"recording_key": keys["Four"], "aspect": "veto", "value": "veto"}
        )
    )
    assert not _ok(api["cara"].get(f"{url}/curated"))["added"][0]["in_playlist"]


def test_names_beside_added_tracks_follow_the_switch(crowd: dict[str, Any], db: Session) -> None:
    api, url, blend, cara = crowd["api"], crowd["url"], crowd["blend"], crowd["people"]["cara"]
    _ok(api["cara"].post(f"{url}/curated", json={"recording_keys": [crowd["keys"]["Four"]]}), 201)
    _ok(api["cara"].put(f"{url}/notes/{crowd['keys']['One']}", json={"text": "My wedding song"}))

    def by() -> list[str | None]:
        added = _ok(api["ana"].get(f"{url}/curated"))["added"][0]["by"]
        notes = _ok(api["ana"].get(f"{url}/notes"))["items"]
        return [
            added and added["name"],
            *(n["notes"][0]["by"] and n["notes"][0]["by"]["name"] for n in notes),
        ]

    assert by() == ["Cara", "Cara"]
    h.share(db, blend, cara, attribution=False)
    assert by() == ["A participant", "A participant"]
    h.share(db, blend, cara, attribution=True)
    h.leave(db, blend, cara)
    assert by() == ["A former participant"]  # the note left with them


def test_notes(crowd: dict[str, Any]) -> None:
    api, url, key = crowd["api"], crowd["url"], crowd["keys"]["One"]
    _ok(api["pete"].put(f"{url}/notes/{key}", json={"text": "  First dance "}))
    _ok(api["cara"].put(f"{url}/notes/{key}", json={"text": "Too slow"}))
    (one,) = _ok(api["pete"].get(f"{url}/notes"))["items"]
    assert one["key"] == key
    assert [(n["text"], n["yours"], n["by"]["name"]) for n in one["notes"]] == [("First dance", True, "You"),
                                                                               ("Too slow", False, "Cara")]  # fmt: skip
    _error(api["pete"].put(f"{url}/notes/{key}", json={"text": " "}), 422)
    _error(api["pete"].put(f"{url}/notes/{crowd['keys']['Four']}", json={"text": "x"}), 404)
    _ok(api["pete"].delete(f"{url}/notes/{key}"), 204)
    _ok(api["pete"].delete(f"{url}/notes/{key}"), 204)
    assert len(_ok(api["pete"].get(f"{url}/notes", params={"keys": [key]}))["items"][0]["notes"]) == 1


def test_the_blends_exclusions(crowd: dict[str, Any]) -> None:
    api, url = crowd["api"], f"{crowd['url']}/exclusions"
    made = _ok(
        api["ana"].post(url, json={"kind": "recording", "ref": crowd["keys"]["One"], "for": "blend"}), 201
    )
    assert (made["for"], made["kind_label"], made["label"], made["pending"]) == (
        "blend",
        "Track",
        "One by One band",
        False,
    )
    seen = _ok(api["pete"].get(url))
    assert seen["items"] == [made] and not seen["can_configure"]
    assert len(_ok(api["pete"].get(f"{crowd['url']}/votes"))["items"]) == 2
    _error(api["pete"].delete(f"{url}/{made['id']}"), 404)
    _ok(api["ada"].delete(f"{url}/{made['id']}"), 204)
    assert len(_ok(api["pete"].get(f"{crowd['url']}/votes"))["items"]) == 3
    for wrong in ({"kind": "mood", "ref": "sad"}, {"kind": "artist"}, {"kind": "language", "ref": "de", "until": "2001-01-01"},
                  {"kind": "explicit", "for": "everyone"}):  # fmt: skip
        _error(api["ana"].post(url, json=wrong), 422)


# --- an ordinary playlist ----------------------------------------------------------------------------------------------


def test_a_playlist_of_ones_own(crowd: dict[str, Any], db: Session) -> None:
    api, url, blend, people = crowd["api"], crowd["url"], crowd["blend"], crowd["people"]
    outside = h.make_external(db, "From outside", ["Someone"])
    h.snapshot(db, blend, [h.entry(crowd["songs"]["One"]), h.entry(outside), h.entry(crowd["songs"]["Two"])])
    cara = h.member(db, blend, people["cara"])
    body = {"name": "Summer", "share_with": [str(cara.id)], "role": "collaborator"}
    made = _ok(api["pete"].post(f"{url}/playlists", json=body), 201)
    assert (made["name"], made["tracks"], made["left_out"], made["shared_with"]) == ("Summer", 2, 1, 1)
    row = db.get(Playlist, uuid.UUID(made["playlist_id"]))
    assert row is not None and row.owner_id == people["pete"].id and row.kind != "blend"
    tracks = db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == row.id)
                        .order_by(PlaylistEntry.position)).all()  # fmt: skip
    assert tracks == [crowd["songs"]["One"].id, crowd["songs"]["Two"].id]
    shared = db.execute(
        select(PlaylistMember.user_id, PlaylistMember.role).where(PlaylistMember.playlist_id == row.id)
    ).all()
    assert (people["cara"].id, "collaborator") in [tuple(s) for s in shared]
    _ok(api["cara"].get(f"{API}/playlists/{row.id}"))
    _ok(
        api["ana"].post(
            f"{url}/feedback", json={"recording_key": crowd["keys"]["One"], "aspect": "veto", "value": "veto"}
        )
    )
    assert (
        len(_ok(api["pete"].get(f"{API}/playlists/{row.id}/entries"))["items"]) == 2
    )  # it doesn't follow the Blend


def test_a_playlist_isnt_shared_with_just_anybody(crowd: dict[str, Any], db: Session) -> None:
    """Choosing someone by member id mustn't tell who an anonymous participant is."""
    api, url, blend = crowd["api"], f"{crowd['url']}/playlists", crowd["blend"]
    h.share(db, blend, crowd["people"]["cara"], anonymous=True)
    gone = h.leave(db, blend, crowd["people"]["ada"])
    guest = h.guest(db, blend, "Gwen")
    for member_id in (h.member(db, blend, crowd["people"]["cara"]).id, gone.id, guest.id, uuid.uuid4()):
        _error(api["pete"].post(url, json={"name": "X", "share_with": [str(member_id)]}), 422)
    assert db.scalar(select(Playlist.id).where(Playlist.name == "X")) is None


def test_no_playlist_without_tracks_or_permission(crowd: dict[str, Any], db: Session) -> None:
    api, blend = crowd["api"], crowd["blend"]
    kid = h.make_user(db, "kid", role="restricted")
    h.join(db, blend, kid)
    little = login(TestClient(crowd["app"]), "kid", h.PASSWORD)
    _error(little.post(f"{crowd['url']}/playlists", json={"name": "X"}), 403)
    h.snapshot(db, blend, [h.entry(h.make_external(db, "From outside", ["Someone"]))])
    _error(api["pete"].post(f"{crowd['url']}/playlists", json={"name": "X"}), 409)
    _error(api["pete"].post(f"{crowd['url']}/playlists", json={"name": " "}), 422)
