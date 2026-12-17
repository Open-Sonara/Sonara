"""Sonara Blend (Phase 42), the foundation's routes: the list, one Blend, creating, changing, archiving, deleting,
options, preferences, jobs and the administration list; what API keys, demo guests and restricted accounts get.

Three tests at the end go over **every** route under ``/blends`` the app has, so they also hold for the routes other
builders add: nothing answers while Blend is off, people who aren't in a Blend get 404, and API keys reach nothing but
the few paths they may read.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, Blend, BlendConsent, BlendJob, User
from sonara.services import api_keys
from sonara.services.blend import jobs, registry, service
from tests import blend_helpers as h
from tests.blend_automation_helpers import extension, install
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

API = "/api/v1"
BLENDS = f"{API}/blends"
ALL_ON = dict.fromkeys(registry.SWITCHES, True)


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


def choices(**changes: bool) -> dict[str, Any]:
    return {"sharing": {**registry.SWITCH_DEFAULTS, **changes}, "anonymous": False}


@pytest.fixture
def trio(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """A Blend of Ana (owner), Ben (participant) and Cleo (anonymous); Dan isn't in it."""
    admin = complete_setup(client)
    people = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dan")}
    blend = h.make_blend(db, people["ana"], people["ben"], name="Road trip")
    h.join(db, blend, people["cleo"], anonymous=True)
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {"admin": admin, "blend": blend, "url": f"{BLENDS}/{blend.id}", **people, "api": apis}


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def _error(response: Any, status: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    assert code is None or error["code"] == code, error
    return error


# --- reading --------------------------------------------------------------------------------------------------------


def test_one_blend_as_its_participants_see_it(trio: dict[str, Any], db: Session) -> None:
    ana, ben = trio["api"]["ana"], trio["api"]["ben"]
    body = _ok(ana.get(trio["url"]))
    assert (body["name"], body["type"], body["status"], body["role"]) == (
        "Road trip",
        "group",
        "active",
        "owner",
    )
    assert (body["participants"], body["guests"], body["viewers"]) == (3, 0, 0)
    assert body["people"] == [
        {"name": "You", "color": 0, "you": True, "role": "owner"},
        {"name": "Ben", "color": 1, "you": False, "role": "participant"},
        {"name": "Participant", "color": None, "you": False, "role": "participant"},
    ]
    assert body["access"]["configure"] and body["access"]["delete"] and body["me"]["role"] == "owner"
    assert body["snapshot"] is None and not body["has_playlist"] and body["job"] is None
    assert body["artwork_url"] is None and body["cover_urls"] == []
    assert body["settings"]["mode"] == "balanced" and "inputs_hash" not in body["settings"]["artwork"]
    assert "cleo" not in ana.get(trio["url"]).text.lower()
    his = _ok(ben.get(trio["url"]))
    assert his["role"] == "participant" and his["access"]["vote"] and not his["access"]["configure"]
    assert [p["name"] for p in his["people"]] == ["Ana", "You", "Participant"]
    hers = _ok(trio["api"]["cleo"].get(trio["url"]))
    assert hers["people"][2] == {"name": "You", "color": 2, "you": True, "role": "participant"}
    assert hers["me"]["anonymous"]
    _error(trio["api"]["dan"].get(trio["url"]), 404)
    _error(trio["admin"].get(trio["url"]), 404)  # a server administrator is nobody here


def test_the_playlists_state(trio: dict[str, Any], db: Session) -> None:
    blend = trio["blend"]
    shot = h.snapshot(
        db, blend, [h.entry(h.song(db, "One"))], trigger="join", at=utcnow() - timedelta(days=1)
    )
    shot.warnings = [{"code": "limited_history", "message": "old words"}, {"code": "from_the_future"}]
    service.note_dirty(blend, "feedback", now=utcnow())
    service.record_failure(db, blend, "internal_error", "KeyError: 'cleo'")
    jobs.request_refresh(db, blend, "manual", actor=trio["ana"])
    db.commit()
    body = _ok(trio["api"]["ben"].get(trio["url"]))
    assert body["snapshot"]["id"] == str(shot.id) and body["snapshot"]["trigger"] == "join"
    assert body["snapshot"]["warnings"] == [registry.warning("limited_history")]
    assert body["outdated"] == ["feedback"]  # never since when
    assert body["last_error"]["code"] == "internal_error" and "cleo" not in str(body["last_error"])
    assert body["generating"] and body["job"]["status"] == "queued" and not body["job"]["yours"]


def test_the_list(trio: dict[str, Any], db: Session) -> None:
    api = trio["api"]["ana"]
    second = h.make_blend(db, trio["ana"], name="Second")
    page = _ok(api.get(BLENDS, params={"limit": 1}))
    assert [b["name"] for b in page["items"]] == ["Second"] and page["next_cursor"]
    rest = _ok(api.get(BLENDS, params={"limit": 1, "cursor": page["next_cursor"]}))
    assert [b["name"] for b in rest["items"]] == ["Road trip"]
    service.archive(db, second, actor=trio["ana"])
    db.commit()
    assert [b["name"] for b in _ok(api.get(BLENDS))["items"]] == ["Road trip"]
    assert [b["name"] for b in _ok(api.get(BLENDS, params={"status": "archived"}))["items"]] == ["Second"]
    assert len(_ok(api.get(BLENDS, params={"status": "all"}))["items"]) == 2
    assert _ok(trio["api"]["dan"].get(BLENDS))["items"] == []
    _error(api.get(BLENDS, params={"cursor": "nonsense"}), 400)


def test_options(trio: dict[str, Any], db: Session) -> None:
    h.set_settings(db, max_tracks=60)
    body = _ok(trio["api"]["ana"].get(f"{BLENDS}/options"))
    types = {t["id"]: t for t in body["types"]}
    assert (
        list(types) == list(registry.TYPES) and types["party"]["defaults"]["rules"]["length"]["value"] == 60
    )
    assert body["limits"]["max_tracks"] == 60 and body["can_create"]
    assert {s["id"]: s["default"] for s in body["switches"]} == registry.SWITCH_DEFAULTS


def test_the_servers_settings_act_at_once(trio: dict[str, Any]) -> None:
    api, url = trio["admin"], f"{API}/settings/blend"
    stored = _ok(api.get(url))
    assert stored["enabled"] and stored["max_tracks"] == 200 and not stored["guests_enabled"]
    assert (
        _ok(trio["api"]["ana"].get(f"{BLENDS}/options"))["limits"]["max_tracks"] == 200
    )  # cached from here on
    _ok(api.put(url, json={**stored, "max_tracks": 40}))
    assert _ok(trio["api"]["ana"].get(f"{BLENDS}/options"))["limits"]["max_tracks"] == 40
    _error(api.put(url, json={**stored, "max_tracks": 4}), 422)
    _error(api.put(url, json={**stored, "colour": "red"}), 422)
    _error(trio["api"]["ana"].put(url, json=stored), 403)
    _ok(api.put(url, json={**stored, "enabled": False}))
    _error(trio["api"]["ana"].get(BLENDS), 409, "blends_disabled")


def test_settings_name_what_they_are_about(trio: dict[str, Any], db: Session) -> None:
    ska = h.genre(db, "Ska")
    artist = h.make_artist(db, "Loud Band")
    install(db, extension("rule", "k", fields={"token": {"type": "string", "title": "Token"}}), module_id="m")
    rules = {"content": {"genres": {"exclude": [str(ska.id)]}, "artists_exclude": [str(artist.id)]},
             "extensions": [{"module_id": "m", "key": "k", "config": {"token": "s3cret"}}]}  # fmt: skip
    body = _ok(trio["api"]["ana"].patch(trio["url"], json={"settings": {"rules": rules}}))
    assert body["labels"]["genres"] == {str(ska.id): "Ska"}
    assert body["settings"]["rules"]["extensions"][0]["config"] == {"token": "s3cret"}
    assert "s3cret" not in trio["api"]["ben"].get(trio["url"]).text


# --- creating and changing ------------------------------------------------------------------------------------------


def test_creating(trio: dict[str, Any], db: Session) -> None:
    api = trio["api"]["dan"]
    body = {"name": "  Sunday  ", "type": "duo", "choices": choices(history=False),
            "settings": {"rules": {"artist_max": 1}}}  # fmt: skip
    made = _ok(api.post(BLENDS, json=body), 201)
    assert (
        made["name"] == "Sunday" and made["role"] == "owner" and made["settings"]["rules"]["artist_max"] == 1
    )
    consent = db.scalars(select(BlendConsent).where(BlendConsent.user_id == trio["dan"].id)).one()
    assert consent.sharing["history"] is False and consent.sharing["tracks"] is True
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "blend.create")).one()
    assert entry.details == {"type": "duo"}  # not a word about what is shared
    assert _ok(trio["api"]["dan"].get(f"{BLENDS}/{made['id']}"))["id"] == made["id"]


@pytest.mark.parametrize(
    "sharing",
    [
        {},
        {k: v for k, v in ALL_ON.items() if k != "private_sessions"},
        {**ALL_ON, "history": "yes"},
        {**ALL_ON, "history": 1},
        {**ALL_ON, "location": True},
    ],
)
def test_nothing_is_agreed_to_by_leaving_it_out(trio: dict[str, Any], db: Session, sharing: Any) -> None:
    body = {"name": "X", "type": "duo", "choices": {"sharing": sharing, "anonymous": False}}
    _error(trio["api"]["dan"].post(BLENDS, json=body), 422)
    assert db.scalar(select(Blend).where(Blend.name == "X")) is None


def test_restricted_accounts_dont_create(trio: dict[str, Any], app: Any, db: Session) -> None:
    kid = h.make_user(db, "kid", role="restricted")
    h.join(db, trio["blend"], kid)
    api = login(TestClient(app), "kid", h.PASSWORD)
    _error(api.post(BLENDS, json={"name": "X", "type": "duo", "choices": choices()}), 403)
    body = _ok(api.get(trio["url"]))
    assert body["access"]["vote"] and not body["access"]["invite"]
    assert not _ok(api.get(f"{BLENDS}/options"))["can_create"]


def test_changing(trio: dict[str, Any], db: Session) -> None:
    api, url = trio["api"]["ana"], trio["url"]
    body = _ok(api.patch(url, json={"expected_version": 1, "name": "Van", "settings": {"mode": "comfort"}}))
    assert (body["name"], body["settings"]["mode"], body["version"]) == ("Van", "comfort", 2)
    assert db.scalars(select(AuditLog.details).where(AuditLog.action == "blend.update")).one() == {
        "fields": ["name", "mode"]}  # fmt: skip
    assert _error(api.patch(url, json={"expected_version": 1, "name": "Bus"}), 409)["details"] == {
        "current_version": 2}  # fmt: skip
    fields = _error(api.patch(url, json={"settings": {"rules": {"length": {"value": 9}}}}), 422)["details"]
    assert "rules.length.value" in str(fields)
    _error(api.patch(url, json={"colour": "red"}), 422)
    _error(api.patch(url, json={"settings": {"colour": "red"}}), 422)
    _error(trio["api"]["ben"].patch(url, json={"name": "Mine"}), 403)
    same = _ok(api.patch(url, json={"name": "Van", "type": None}))  # null: no change
    assert same["version"] == 2 and same["type"] == "group"
    end = (utcnow() + timedelta(days=3)).isoformat()
    assert _ok(api.patch(url, json={"expires_at": end}))["expires_at"]
    assert _ok(api.patch(url, json={"expires_at": None}))["expires_at"] is None
    assert _ok(api.patch(url, json={"paused": True}))["status"] == "paused"


def test_archiving_restoring_and_deleting(trio: dict[str, Any], db: Session) -> None:
    api, url = trio["api"]["ana"], trio["url"]
    for path in ("archive", "restore"):
        _error(trio["api"]["ben"].post(f"{url}/{path}"), 403)
    body = _ok(api.post(f"{url}/archive"))
    assert body["status"] == "archived" and not body["access"]["configure"] and body["access"]["delete"]
    _error(api.patch(url, json={"name": "X"}), 409, "blend_archived")
    assert _ok(trio["api"]["ben"].get(url))["status"] == "archived"  # still readable
    assert _ok(api.post(f"{url}/restore", json={}))["status"] == "active"
    _error(trio["api"]["ben"].delete(url), 403)
    _ok(api.delete(url), 204)
    _error(api.get(url), 404)
    actions = db.scalars(select(AuditLog.action).where(AuditLog.target_id == str(trio["blend"].id))).all()
    assert sorted(actions) == ["blend.archive", "blend.delete", "blend.restore"]


def test_preferences(trio: dict[str, Any]) -> None:
    api, url = trio["api"]["ana"], f"{BLENDS}/preferences"
    body = _ok(api.get(url))
    assert body["allow_invites"] and body["sharing"] == registry.SWITCH_DEFAULTS
    changed = _ok(api.put(url, json={"allow_invites": False, "sharing": {"history": False}}))
    assert not changed["allow_invites"] and not changed["sharing"]["history"] and changed["sharing"]["tracks"]
    assert _ok(api.get(url)) == changed and _ok(trio["api"]["ben"].get(url)) == body
    _error(api.put(url, json={"sharing": {"location": True}}), 422)
    _error(api.put(url, json={"sharing": {"history": "no"}}), 422)
    # the general preferences can't change or drop them
    general = _ok(api.get(f"{API}/me/preferences"))
    api.put(f"{API}/me/preferences", json={"preferences": {**general["preferences"], "blend": {}}})
    assert _ok(api.get(url)) == changed


# --- jobs -----------------------------------------------------------------------------------------------------------


def test_jobs_are_shown_and_stopped(trio: dict[str, Any], db: Session) -> None:
    blend, url = trio["blend"], trio["url"]
    job = jobs.request_refresh(db, blend, "manual", actor=trio["ana"])
    assert job is not None
    job.params = {**job.params, "_flow_origin": {"workflow_id": "w"}}
    job.progress = {"percent": 10, "_dirty": {"reasons": ["join"]}}
    h_cleanup = jobs.create(db, "member_cleanup", blend_id=blend.id, params={"member_id": "x"})
    db.commit()
    listed = _ok(trio["api"]["ben"].get(f"{url}/jobs"))["items"]
    assert [j["kind"] for j in listed] == ["generate"] and listed[0]["trigger"] == "manual"
    assert listed[0]["progress"] == {"percent": 10} and "workflow_id" not in str(listed)
    assert not listed[0]["can_cancel"] and not listed[0]["yours"]
    _error(trio["api"]["ben"].post(f"{url}/jobs/{job.id}/cancel"), 403)
    _error(trio["api"]["dan"].post(f"{url}/jobs/{job.id}/cancel"), 404)
    _error(trio["api"]["ana"].post(f"{url}/jobs/{h_cleanup.id}/cancel"), 404)
    other = h.make_blend(db, trio["ana"], name="Other")
    _error(trio["api"]["ana"].post(f"{BLENDS}/{other.id}/jobs/{job.id}/cancel"), 404)
    assert _ok(trio["api"]["ana"].post(f"{url}/jobs/{job.id}/cancel"))["status"] == "cancelled"


def test_what_went_wrong_inside_stays_in_the_log(
    trio: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(ctx: jobs.JobContext) -> dict[str, Any]:
        raise KeyError("cleo")

    jobs.load_modules()
    monkeypatch.setitem(jobs._handlers, "compatibility", broken)  # for this test only
    job = jobs.create(db, "compatibility", blend_id=trio["blend"].id)
    db.commit()
    assert jobs.run(job.id) == "waiting"
    shown = _ok(trio["api"]["ben"].get(f"{trio['url']}/jobs"))["items"][0]
    assert shown["status"] == "waiting" and shown["error"].startswith("Something went wrong")
    assert "cleo" not in str(shown)
    db.expire_all()
    stored = db.get(BlendJob, job.id)
    assert stored is not None and stored.error is not None and "cleo" in stored.error


# --- the server's administrator, API keys, demo ------------------------------------------------------------------------


def test_the_administration_list(trio: dict[str, Any], db: Session) -> None:
    admin, url = trio["admin"], f"{BLENDS}/administration"
    _error(trio["api"]["ana"].get(url), 403)
    body = _ok(admin.get(url))
    assert [(b["name"], b["owner"], b["participants"]) for b in body["items"]] == [("Road trip", "Ana", 3)]
    assert set(body["items"][0]) == {"id", "name", "owner", "status", "participants", "snapshots", "created_at",
                                     "last_generated_at"}  # fmt: skip
    _error(trio["api"]["ana"].delete(f"{url}/{trio['blend'].id}"), 403)
    _ok(admin.delete(f"{url}/{trio['blend'].id}"), 204)
    _error(admin.delete(f"{url}/{trio['blend'].id}"), 404)
    assert _ok(admin.get(url))["items"] == []


def _key(api: ApiClient, *scopes: str) -> dict[str, str]:
    token = api.post(f"{API}/me/api-keys", json={"name": "k", "scopes": list(scopes)}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_api_keys_read_without_names(trio: dict[str, Any], app: Any) -> None:
    fresh = TestClient(app)
    key = _key(trio["api"]["ana"], "playlists:read", "playlists:write")
    body = _ok(fresh.get(trio["url"], headers=key))
    assert body["people"] == [] and body["participants"] == 3
    assert not any(name in str(body).lower() for name in ("ben", "cleo"))
    assert _ok(fresh.get(BLENDS, headers=key))["items"][0]["people"] == []
    _error(fresh.patch(trio["url"], json={"name": "X"}, headers=key), 403)
    _error(fresh.get(f"{BLENDS}/preferences", headers=key), 403)
    _error(fresh.get(trio["url"], headers=_key(trio["api"]["ana"], "library:read")), 403)


def test_demo_guests_look_around_but_start_nothing(
    trio: dict[str, Any], app: Any, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.core.config import get_settings

    monkeypatch.setattr(get_settings(), "demo_mode", True)
    guest = ApiClient(TestClient(app))
    assert guest.post(f"{API}/auth/demo", json={}).status_code in (200, 201)
    assert _ok(guest.get(BLENDS))["items"] == [] and not _ok(guest.get(f"{BLENDS}/options"))["can_create"]
    _error(guest.post(BLENDS, json={"name": "X", "type": "duo", "choices": choices()}), 403)


# --- every route of Blend (also the ones other builders add) ------------------------------------------------------------


def _routes(app: Any, prefix: str = "/api/v1/blends") -> list[tuple[str, str]]:
    found = [
        (method.upper(), path)
        for path, methods in app.openapi()["paths"].items()
        if path == prefix or path.startswith(prefix + "/")
        for method in sorted(methods)
    ]
    assert len(found) >= 14
    for _, path in found:  # the Blend is always ``blend_id`` (the tests below fill it in)
        first = path.removeprefix(prefix).split("/")[1:2]
        assert not first or not first[0].startswith("{") or first[0] == "{blend_id}", path
    return found


def _filled(path: str, blend: Blend) -> str:
    path = path.replace("{blend_id}", str(blend.id))
    while "{" in path:
        path = path[: path.index("{")] + str(uuid.uuid4()) + path[path.index("}") + 1 :]
    return path


def test_every_route_refuses_while_blend_is_off(trio: dict[str, Any], app: Any, db: Session) -> None:
    h.set_settings(db, enabled=False)
    api = trio["admin"]
    for method, path in _routes(app):
        response = api.client.request(method, _filled(path, trio["blend"]), headers=api._headers(), json={})
        assert response.status_code == 409, f"{method} {path}: {response.status_code} {response.text}"
        assert response.json()["error"]["code"] == "blends_disabled", f"{method} {path}"
    fresh = TestClient(app)
    for method, path in _routes(app):
        assert fresh.request(method, _filled(path, trio["blend"])).status_code == 401, f"{method} {path}"


def test_no_route_tells_outsiders_that_a_blend_exists(trio: dict[str, Any], app: Any, db: Session) -> None:
    """404 for a real Blend exactly as for one that doesn't exist (or 422 for the empty body of both)."""
    nowhere = Blend(id=uuid.uuid4(), name="", type="duo")
    for method, path in _routes(app):
        if not path.startswith("/api/v1/blends/{blend_id}"):
            continue
        for api in (trio["api"]["dan"], trio["admin"]):
            answers = []
            for blend in (trio["blend"], nowhere):
                r = api.client.request(method, _filled(path, blend), headers=api._headers(), json={})
                assert r.status_code in (404, 422), f"{method} {path}: {r.status_code} {r.text}"
                answers.append((r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]))
            assert answers[0] == answers[1], f"{method} {path}"


def test_api_keys_reach_only_a_few_paths(trio: dict[str, Any], app: Any) -> None:
    open_to_keys = {
        "/api/v1/blends",
        "/api/v1/blends/options",
        "/api/v1/blends/{blend_id}",
        "/api/v1/blends/{blend_id}/tracks",
        "/api/v1/blends/{blend_id}/snapshots",
        "/api/v1/blends/{blend_id}/snapshots/{snapshot_id}",
    }
    for method, path in _routes(app):
        scope = api_keys.needed_scope(method, _filled(path, trio["blend"]))
        wanted = "playlists:read" if method == "GET" and path in open_to_keys else None
        assert scope == wanted, f"{method} {path}: {scope}"
    for path in ("taste", "people", "invitations", "extensions", f"{trio['blend'].id}/members",
                 f"{trio['blend'].id}/statistics", f"{trio['blend'].id}/watchlist"):  # fmt: skip
        assert api_keys.needed_scope("GET", f"{BLENDS}/{path}") is None


def test_people_are_unknown_here(trio: dict[str, Any], db: Session) -> None:
    """Deactivated accounts are signed out everywhere; their place in a Blend waits."""
    h.deactivate(db, trio["ben"])
    body = _ok(trio["api"]["ana"].get(trio["url"]))
    assert body["participants"] == 2 and [p["name"] for p in body["people"]] == ["You", "Participant"]
    assert db.scalar(select(User.is_active).where(User.username == "ben")) is False
