"""Sonara Blend (Phase 42), roles over HTTP: every cell of the role matrix that the routes about people need, with the
owner's changes to it, who may give whom which role and remove whom, weights, and what happens when two people act at
the same moment."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.models import AuditLog, Blend, BlendMember
from sonara.services.blend import config, registry, service
from tests import blend_helpers as h
from tests import blend_people_helpers as p
from tests.blend_people_helpers import choices, error, ok
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

API = "/api/v1"
BLENDS = f"{API}/blends"
PEOPLE = ("owner", "administrator", "curator", "participant", "viewer")
ROLES = ("administrator", "curator", "participant", "viewer")  # what can be given

# what each role may do with the permissions a new Blend has (decisions §2, audit-people §12)
DEFAULTS = {
    "owner": set(registry.NEEDS),
    "administrator": set(registry.NEEDS) - {"manage_admins", "transfer", "delete"},
    "curator": {"view", "vote", "suggest", "curate", "approve", "take_part", "generate"},
    "participant": {"view", "vote", "suggest", "take_part"},
    "viewer": {"view"},
}
# and what the owner can turn on or off for it
CHANGEABLE = {
    "administrator": {"guest_links", "configure"},
    "curator": {"generate", "invite"},
    "participant": {"vote", "suggest", "curate", "approve", "generate", "invite"},
    "guest": {"vote"},
}


@pytest.fixture(autouse=True)
def calls(monkeypatch: pytest.MonkeyPatch) -> p.Calls:
    h.foundation_only(monkeypatch)
    return p.neighbours(monkeypatch)


@pytest.fixture
def crowd(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """A Blend with one person of each role, a restricted account as an administrator, and Zoe, who isn't in it."""
    complete_setup(client)
    users = {role: h.make_user(db, role) for role in (*PEOPLE, "zoe")}
    users["kid"] = h.make_user(db, "kid", role="restricted")
    blend = h.make_blend(db, users["owner"], name="Road trip")
    for role in ROLES:
        h.join(db, blend, users[role], role=role)
    h.join(db, blend, users["kid"], role="administrator")
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in users}
    return {"blend": blend, "url": f"{BLENDS}/{blend.id}", "users": users, "api": apis}


def _set_permissions(db: Session, blend: Blend, value: bool | None) -> None:
    """Everything the owner can change turned on or off (None: as in a new Blend)."""
    chosen = {} if value is None else {role: dict.fromkeys(n, value) for role, n in CHANGEABLE.items()}
    blend.permissions = config.Permissions(**chosen).model_dump(mode="json")
    db.commit()


def _may(role: str, value: bool | None) -> set[str]:
    changed = CHANGEABLE.get(role, set())
    return (
        DEFAULTS[role] if value is None else DEFAULTS[role] | changed if value else DEFAULTS[role] - changed
    )


def _member_id(db: Session, crowd: dict[str, Any], who: str) -> str:
    return str(h.member(db, crowd["blend"], crowd["users"][who]).id)


# --- every cell ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, True, False], ids=["defaults", "all on", "all off"])
def test_every_cell_of_the_matrix(crowd: dict[str, Any], db: Session, value: bool | None) -> None:
    """For each role: what ``access`` says, and what the routes really do."""
    blend, url = crowd["blend"], crowd["url"]
    _set_permissions(db, blend, value)
    for role in PEOPLE:
        api, may = crowd["api"][role], _may(role, value)
        body = ok(api.get(url))
        assert {n for n, yes in body["access"].items() if yes} == may, role
        extra = h.make_user(db, f"extra-{role}")  # someone in the Blend to act on
        target = str(h.join(db, blend, extra).id)
        member, invitations = f"{url}/members/{target}", f"{url}/invitations"
        people = f"{BLENDS}/people?blend_id={blend.id}"
        requests: list[tuple[str, int, str, str, Any]] = [  # what it needs, in the order it's checked
            ("view", 200, "GET", f"{url}/members", None),
            ("view", 200, "GET", f"{url}/privacy", None),
            ("view", 200, "GET", f"{url}/consent", None),
            ("invite", 200, "GET", people, None),
            ("invite", 200, "GET", invitations, None),
            ("invite", 201, "POST", invitations, {}),
            ("invite", 201, "POST", invitations, {"role": "viewer"}),
            ("invite manage_members", 201, "POST", invitations, {"role": "curator"}),
            ("invite manage_admins", 201, "POST", invitations, {"role": "administrator"}),
            ("configure", 200, "PATCH", member, {"weight": 2}),
            ("manage_members", 200, "PATCH", member, {"role": "curator"}),
            ("manage_members manage_admins", 200, "PATCH", member, {"role": "administrator"}),
        ]
        for needs, good, method, path, sent in requests:
            response = api.get(path) if method == "GET" else getattr(api, method.lower())(path, json=sent)
            missing = [need for need in needs.split() if need not in may]
            if missing:
                found = error(response, 403)
                assert found["details"] == {"need": missing[0], "role": role}, (role, needs, sent)
            else:
                assert response.status_code == good, (role, needs, sent, response.text)
        h.member(db, blend, extra).role = "participant"
        db.commit()
        removed = api.delete(member)
        assert removed.status_code == (204 if "manage_members" in may else 403), removed.text
        if role != "owner":
            error(api.post(f"{url}/transfer", json={"member_id": _member_id(db, crowd, "curator")}), 403)


def test_a_role_doesnt_replace_the_permission_to_run_blends(crowd: dict[str, Any], db: Session) -> None:
    kid, url = crowd["api"]["kid"], crowd["url"]
    target = _member_id(db, crowd, "participant")
    assert ok(kid.get(url))["role"] == "administrator"
    for response in (
        kid.get(f"{url}/invitations"),
        kid.post(f"{url}/invitations", json={}),
        kid.patch(f"{url}/members/{target}", json={"role": "viewer"}),
        kid.patch(f"{url}/members/{target}", json={"weight": 3}),
        kid.delete(f"{url}/members/{target}"),
    ):
        error(response, 403)
    assert all(not e["can"]["remove"] for e in ok(kid.get(f"{url}/members"))["items"])


def test_an_archived_blend_keeps_its_people(crowd: dict[str, Any], db: Session) -> None:
    url, owner = crowd["url"], crowd["api"]["owner"]
    target = _member_id(db, crowd, "participant")
    service.archive(db, crowd["blend"], actor=crowd["users"]["owner"])
    db.commit()
    for response in (
        owner.post(f"{url}/invitations", json={}),
        owner.get(f"{url}/invitations"),
        owner.patch(f"{url}/members/{target}", json={"role": "viewer"}),
        owner.delete(f"{url}/members/{target}"),
    ):
        error(response, 409, "blend_archived")
    items = ok(owner.get(f"{url}/members"))["items"]
    assert len(items) == 6 and not any(e["can"]["remove"] or e["can"]["roles"] for e in items)
    assert any(e["can"]["take_over"] for e in items)
    # privacy is never frozen
    body = ok(crowd["api"]["participant"].put(
        f"{url}/privacy", json={**choices(history=False), "consent_version": 1}))  # fmt: skip
    assert body["sharing"]["history"] is False and not body["in_use"]


# --- who to whom --------------------------------------------------------------------------------------------------------


def test_who_gives_whom_which_role(crowd: dict[str, Any], db: Session) -> None:
    blend, url = crowd["blend"], crowd["url"]
    h.set_settings(db, guests_enabled=True)
    targets = {who: _member_id(db, crowd, who) for who in PEOPLE}
    targets["other administrator"] = _member_id(db, crowd, "kid")
    targets["guest"] = str(h.guest(db, blend).id)
    roles = {**{who: who for who in PEOPLE}, "other administrator": "administrator"}
    for actor in PEOPLE:
        for who, member_id in targets.items():
            for role in ROLES:
                if actor not in ("owner", "administrator"):
                    expected = 403
                elif who == actor:
                    expected = 409  # nobody changes their own
                elif who == "owner" or (actor == "administrator" and who == "other administrator"):
                    expected = 403
                elif who == "guest":
                    expected = 422
                else:
                    expected = 403 if actor == "administrator" and role == "administrator" else 200
                with h.recorded_signals() as seen:
                    response = crowd["api"][actor].patch(f"{url}/members/{member_id}", json={"role": role})
                assert response.status_code == expected, (actor, who, role, response.text)
                before = roles.get(who)
                changed = expected == 200 and role != before
                assert seen.names == (["role_changed"] if changed else []), (actor, who, role)
                if changed:
                    sent = seen.of("role_changed")[0]
                    assert (str(sent.member_id), sent.before, sent.after) == (member_id, before, role)
                    row = db.get(BlendMember, uuid.UUID(member_id), populate_existing=True)
                    assert row is not None and row.role == role
                    row.role = before
                    db.commit()
    owners = select(func.count()).where(BlendMember.blend_id == blend.id, BlendMember.role == "owner")
    assert db.scalar(owners) == 1


def test_who_removes_whom(crowd: dict[str, Any], db: Session) -> None:
    blend, url, users = crowd["blend"], crowd["url"], crowd["users"]
    for actor in PEOPLE:
        for who in (*PEOPLE, "kid"):
            member_id = _member_id(db, crowd, who)
            if actor not in ("owner", "administrator"):
                expected = 403
            elif who == actor:
                expected = 409
            elif who == "owner" or (actor == "administrator" and who == "kid"):
                expected = 403
            else:
                expected = 204
            shown = ok(crowd["api"][actor].get(f"{url}/members"))["items"]
            entry = next(e for e in shown if e["member_id"] == member_id)
            assert entry["can"]["remove"] == (expected == 204), (actor, who)
            response = crowd["api"][actor].delete(f"{url}/members/{member_id}")
            assert response.status_code == expected, (actor, who, response.text)
            if expected == 204:
                h.join(db, blend, users[who], role="administrator" if who == "kid" else who)


def test_people_act_only_on_their_own_blend(crowd: dict[str, Any], db: Session) -> None:
    """A member id of another Blend doesn't exist here, whoever asks."""
    other = h.make_blend(db, crowd["users"]["zoe"], crowd["users"]["viewer"], name="Other")
    there = str(h.member(db, other, crowd["users"]["viewer"]).id)
    owner, url = crowd["api"]["owner"], crowd["url"]
    error(owner.patch(f"{url}/members/{there}", json={"role": "curator"}), 404)
    error(owner.delete(f"{url}/members/{there}"), 404)
    error(owner.post(f"{url}/transfer", json={"member_id": there}), 404)
    error(crowd["api"]["zoe"].delete(f"{url}/members/{there}"), 404)
    made = ok(owner.post(f"{url}/invitations", json={}), 201)["invitation"]["id"]
    error(crowd["api"]["zoe"].delete(f"{BLENDS}/{other.id}/invitations/{made}"), 404)


def test_whose_invitations_someone_looks_after(crowd: dict[str, Any], db: Session) -> None:
    url, api = f"{crowd['url']}/invitations", crowd["api"]
    _set_permissions(db, crowd["blend"], True)
    made = {
        who: ok(api[who].post(url, json={"role": role}), 201)["invitation"]["id"]
        for who, role in (("owner", "administrator"), ("administrator", "curator"), ("curator", "viewer"),
                          ("participant", "participant"))
    }  # fmt: skip
    seen = {who: {i["id"] for i in ok(api[who].get(url))["items"]} for who in made}
    assert seen["owner"] == set(made.values())
    assert seen["administrator"] == set(made.values()) - {made["owner"]}  # they can't invite administrators
    assert seen["curator"] == {made["curator"]} and seen["participant"] == {made["participant"]}
    error(api["participant"].delete(f"{url}/{made['curator']}"), 404)
    error(api["administrator"].post(f"{url}/{made['owner']}/resend"), 404)
    ok(api["administrator"].delete(f"{url}/{made['participant']}"), 204)
    # who invited is written as for everything else: without a name when they don't want to be named
    h.share(db, crowd["blend"], crowd["users"]["curator"], attribution=False)
    by = {i["id"]: i["by"]["name"] for i in ok(api["owner"].get(url))["items"]}
    assert by[made["curator"]] == "A participant" and by[made["administrator"]] == "Administrator"


# --- what a role changes -----------------------------------------------------------------------------------------------


def test_a_viewer_who_takes_part_shares_nothing_until_they_choose(
    crowd: dict[str, Any], db: Session, calls: p.Calls
) -> None:
    blend, url, viewer = crowd["blend"], crowd["url"], crowd["api"]["viewer"]
    ok(viewer.put(f"{url}/privacy", json={**choices(), "consent_version": 1}))  # whatever they send
    member = h.member(db, blend, crowd["users"]["viewer"])
    assert not any(member.sharing.values()) and calls.ensured == []
    ok(crowd["api"]["owner"].patch(f"{url}/members/{member.id}", json={"role": "participant"}))
    mine = ok(viewer.get(f"{url}/privacy"))
    assert mine["consent_outdated"] and not mine["in_use"] and not any(mine["sharing"].values())
    assert ok(viewer.get(url))["me"]["consent_outdated"]
    assert calls.ensured == []
    mine = ok(viewer.put(f"{url}/privacy", json={**choices(), "consent_version": 1}))
    assert not mine["consent_outdated"] and mine["in_use"] and calls.ensured == [crowd["users"]["viewer"].id]


def test_a_participant_made_a_viewer_isnt_used_anymore(
    crowd: dict[str, Any], db: Session, calls: p.Calls
) -> None:
    blend, url, owner = crowd["blend"], crowd["url"], crowd["api"]["owner"]
    person = crowd["users"]["participant"]
    member = h.member(db, blend, person)
    h.store_profile(db, person, h.make_profile())
    ok(owner.patch(f"{url}/members/{member.id}", json={"weight": 3}))
    ok(owner.patch(f"{url}/members/{member.id}", json={"role": "viewer"}))
    row = h.member(db, blend, person)
    assert row.weight is None and row.sharing["history"] and calls.dropped == [person.id]
    db.refresh(blend)
    assert blend.dirty_reasons == ["rules"]  # doesn't say that someone stopped taking part
    mine = ok(crowd["api"]["participant"].get(f"{url}/privacy"))
    assert not mine["in_use"] and not mine["consent_outdated"]
    ok(owner.patch(f"{url}/members/{member.id}", json={"role": "curator"}))  # their own choices count again
    mine = ok(crowd["api"]["participant"].get(f"{url}/privacy"))
    assert mine["in_use"] and not mine["consent_outdated"] and calls.ensured == [person.id]


def test_a_duo_has_no_room_for_a_third(crowd: dict[str, Any], db: Session) -> None:
    users = crowd["users"]
    duo = h.make_blend(db, users["owner"], users["participant"], type_="duo", name="Us")
    h.join(db, duo, users["viewer"], role="viewer")
    url = f"{BLENDS}/{duo.id}/members/{h.member(db, duo, users['viewer']).id}"
    error(crowd["api"]["owner"].patch(url, json={"role": "participant"}), 409, "blend_full")
    h.leave(db, duo, users["participant"])
    ok(crowd["api"]["owner"].patch(url, json={"role": "participant"}))


def test_weights(crowd: dict[str, Any], db: Session) -> None:
    blend, url, owner = crowd["blend"], crowd["url"], crowd["api"]["owner"]
    member = h.member(db, blend, crowd["users"]["participant"]).id
    url_member = f"{url}/members/{member}"
    for broken in ({"weight": -1}, {"weight": 11}, {"weight": "much"}, {}, {"role": None}, {"sharing": {}}):
        error(owner.patch(url_member, json=broken), 422)
    viewer = h.member(db, blend, crowd["users"]["viewer"]).id
    error(owner.patch(f"{url}/members/{viewer}", json={"weight": 2}), 422)
    db.refresh(blend)
    version = blend.version
    with h.recorded_signals() as seen:
        body = ok(owner.patch(url_member, json={"weight": 2.5}))
    assert next(e for e in body["items"] if e["member_id"] == str(member))["weight"] == 2.5
    assert seen.of("updated")[0].fields == ("weights",)
    db.refresh(blend)
    assert blend.version == version + 1 and blend.dirty_reasons == []  # not the weighting this Blend uses
    with h.recorded_signals() as seen:
        ok(owner.patch(url_member, json={"weight": 2.5}))
    assert seen.names == []
    blend.weighting = "custom"
    db.commit()
    mine = h.member(db, blend, crowd["users"]["owner"]).id
    ok(owner.patch(f"{url}/members/{mine}", json={"weight": 0}))  # one's own too: it's a setting
    db.refresh(blend)
    assert blend.dirty_reasons == ["rules"]
    ok(owner.patch(url_member, json={"weight": None}))
    assert h.member(db, blend, crowd["users"]["participant"]).weight is None
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "blend.update")).all()
    assert [e.details for e in entries] == [{"fields": ["weights"]}] * 3  # never whose


def test_a_role_and_a_weight_at_once(crowd: dict[str, Any], db: Session) -> None:
    """Both or nothing: a weight someone may not set takes the role back with it."""
    blend, url = crowd["blend"], crowd["url"]
    _set_permissions(db, blend, False)
    member = h.member(db, blend, crowd["users"]["participant"]).id
    both = {"role": "curator", "weight": 2}
    found = error(crowd["api"]["administrator"].patch(f"{url}/members/{member}", json=both), 403)
    assert found["details"]["need"] == "configure"
    assert h.member(db, blend, crowd["users"]["participant"]).role == "participant"
    ok(crowd["api"]["owner"].patch(f"{url}/members/{member}", json=both))
    row = h.member(db, blend, crowd["users"]["participant"])
    assert (row.role, row.weight) == ("curator", 2)


def test_handing_over_with_the_host_first(crowd: dict[str, Any], db: Session) -> None:
    blend = crowd["blend"]
    blend.weighting = "host_priority"
    db.commit()
    target = _member_id(db, crowd, "curator")
    ok(crowd["api"]["owner"].post(f"{crowd['url']}/transfer", json={"member_id": target}))
    db.refresh(blend)
    assert blend.dirty_reasons == ["rules"]
    assert ok(crowd["api"]["curator"].get(crowd["url"]))["role"] == "owner"


# --- at the same moment -------------------------------------------------------------------------------------------------


def _together(db: Session, blend_id: uuid.UUID, *sends: Callable[[], Any]) -> list[Any]:
    """Send these requests so that all of them have arrived at the Blend's lock before the first gets it."""
    db.execute(select(Blend.id).where(Blend.id == blend_id).with_for_update())
    answers: dict[int, Any] = {}

    def run(n: int, send: Callable[[], Any]) -> None:
        answers[n] = send()

    threads = [threading.Thread(target=run, args=(n, send)) for n, send in enumerate(sends)]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 30
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    while time.monotonic() < deadline:
        db.execute(text("SELECT pg_stat_clear_snapshot()"))
        if (db.scalar(waiting) or 0) >= len(sends):
            break
        time.sleep(0.02)
    else:
        db.rollback()
        raise AssertionError("the requests didn't get to the lock")
    db.commit()
    for thread in threads:
        thread.join(timeout=60)
    assert len(answers) == len(sends)
    db.expire_all()
    return [answers[n] for n in range(len(sends))]


def _join(api: ApiClient, blend: Blend, token: str) -> Callable[[], Any]:
    body = {"token": token, "consent_version": 1, "choices": choices()}
    return lambda: api.post(f"{BLENDS}/{blend.id}/join", json=body)


def _active(db: Session, blend: Blend, *where: Any) -> int:
    query = select(func.count()).where(
        BlendMember.blend_id == blend.id, BlendMember.status == "active", *where
    )
    return db.scalar(query) or 0


def test_two_people_and_the_last_place(crowd: dict[str, Any], db: Session) -> None:
    users, api = crowd["users"], crowd["api"]
    duo = h.make_blend(db, users["owner"], type_="duo", name="Us")
    token = ok(api["owner"].post(f"{BLENDS}/{duo.id}/invitations", json={"max_uses": None}), 201)["token"]
    answers = _together(db, duo.id, _join(api["zoe"], duo, token), _join(api["curator"], duo, token))
    assert sorted(r.status_code for r in answers) == [200, 409]
    error(next(r for r in answers if r.status_code == 409), 409, "blend_full")
    assert _active(db, duo) == 2


def test_two_people_and_a_link_for_one(crowd: dict[str, Any], db: Session) -> None:
    users, api = crowd["users"], crowd["api"]
    blend = h.make_blend(db, users["owner"], name="Other")
    token = ok(api["owner"].post(f"{BLENDS}/{blend.id}/invitations", json={}), 201)["token"]
    answers = _together(db, blend.id, _join(api["zoe"], blend, token), _join(api["curator"], blend, token))
    assert sorted(r.status_code for r in answers) == [200, 404]
    error(next(r for r in answers if r.status_code == 404), 404, "blend_invitation_invalid")
    assert _active(db, blend) == 2


def test_the_same_person_twice(crowd: dict[str, Any], db: Session, app: Any) -> None:
    users, api = crowd["users"], crowd["api"]
    blend = h.make_blend(db, users["owner"], name="Other")
    token = ok(api["owner"].post(f"{BLENDS}/{blend.id}/invitations", json={"max_uses": 5}), 201)["token"]
    phone = login(TestClient(app), "zoe", h.PASSWORD)
    answers = _together(db, blend.id, _join(api["zoe"], blend, token), _join(phone, blend, token))
    assert sorted(r.status_code for r in answers) == [200, 409]
    assert _active(db, blend, BlendMember.user_id == users["zoe"].id) == 1


@pytest.mark.parametrize("who", ["owner", "curator"])
def test_leaving_while_handing_over(crowd: dict[str, Any], db: Session, app: Any, who: str) -> None:
    """The owner leaves while they hand over, or the one who should take over leaves: whoever comes first, the Blend has
    exactly one owner."""
    api, blend, url = crowd["api"], crowd["blend"], crowd["url"]
    target = _member_id(db, crowd, "curator")
    leaving = login(TestClient(app), who, h.PASSWORD)
    handed, left = _together(
        db,
        blend.id,
        lambda: api["owner"].post(f"{url}/transfer", json={"member_id": target}),
        lambda: leaving.post(f"{url}/leave"),
    )
    if who == "owner":
        assert handed.status_code == 200 and left.status_code in (204, 409)
    else:
        assert (handed.status_code, left.status_code) in ((200, 409), (404, 204))
    for response in (handed, left):
        if response.status_code == 409:
            error(response, 409, "blend_owner_must_transfer")
    assert _active(db, blend, BlendMember.role == "owner") == 1


def test_handing_over_to_two_people(crowd: dict[str, Any], db: Session, app: Any) -> None:
    blend, url = crowd["blend"], crowd["url"]
    phone = login(TestClient(app), "owner", h.PASSWORD)
    to = [_member_id(db, crowd, who) for who in ("curator", "participant")]
    answers = _together(
        db,
        blend.id,
        lambda: crowd["api"]["owner"].post(f"{url}/transfer", json={"member_id": to[0]}),
        lambda: phone.post(f"{url}/transfer", json={"member_id": to[1]}),
    )
    assert sorted(r.status_code for r in answers) == [200, 403]
    assert _active(db, blend, BlendMember.role == "owner") == 1


def test_removing_someone_who_is_leaving(crowd: dict[str, Any], db: Session) -> None:
    blend, url = crowd["blend"], crowd["url"]
    member = _member_id(db, crowd, "participant")
    removed, left = _together(
        db,
        blend.id,
        lambda: crowd["api"]["owner"].delete(f"{url}/members/{member}"),
        lambda: crowd["api"]["participant"].post(f"{url}/leave"),
    )
    assert (removed.status_code, left.status_code) in ((204, 404), (404, 204))
    row = db.get(BlendMember, uuid.UUID(member))
    assert row is not None and row.status != "active" and row.user_id is None
