"""Sonara Blend (Phase 42), people over HTTP: finding and inviting people, links, joining, leaving, who is in a Blend,
handing over, and what nobody learns on the way (who declined, who is anonymous, who doesn't want to be invited)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.security import hash_token
from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    Blend,
    BlendCompatibility,
    BlendConsent,
    BlendInvitation,
    BlendJob,
    BlendMember,
    Notification,
    Playlist,
    User,
)
from sonara.services.blend import (
    access,
    generate,
    invitations,
    items,
    jobs,
    members,
    naming,
    registry,
    service,
    tick,
)
from tests import blend_helpers as h
from tests import blend_people_helpers as p
from tests.blend_people_helpers import choices, error, ok
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

API = "/api/v1"
BLENDS = f"{API}/blends"
INVALID = "blend_invitation_invalid"


@pytest.fixture(autouse=True)
def calls(monkeypatch: pytest.MonkeyPatch) -> p.Calls:
    h.foundation_only(monkeypatch)
    return p.neighbours(monkeypatch)


@pytest.fixture
def world(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """Ana's Blend with Ben (participant); Cleo, Dan and the restricted Kid aren't in it."""
    admin = complete_setup(client)
    people = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dan")}
    people["kid"] = h.make_user(db, "kid", role="restricted")
    blend = h.make_blend(db, people["ana"], people["ben"], name="Road trip")
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {"admin": admin, "blend": blend, "url": f"{BLENDS}/{blend.id}", **people, "api": apis}


def _join(api: ApiClient, url: str, token: str | None = None, version: int = 1, **more: Any) -> Any:
    body: dict[str, Any] = {"consent_version": version, "choices": choices(), **more}
    if token is not None:
        body["token"] = token
    return api.post(f"{url}/join", json=body)


def _link(world: dict[str, Any], **body: Any) -> str:
    return str(ok(world["api"]["ana"].post(f"{world['url']}/invitations", json=body), 201)["token"])


def _invite(world: dict[str, Any], who: str, by: str = "ana", **body: Any) -> Any:
    sent = {"user_id": str(world[who].id), **body}
    return world["api"][by].post(f"{world['url']}/invitations", json=sent)


def _names(body: dict[str, Any]) -> list[str]:
    return [person["username"] for person in body["items"]]


def _row(db: Session, invitation_id: str) -> BlendInvitation:
    row = db.get(BlendInvitation, uuid.UUID(invitation_id), populate_existing=True)
    assert row is not None
    return row


def _by_token(db: Session, token: str) -> BlendInvitation:
    return db.scalars(select(BlendInvitation).where(BlendInvitation.token_hash == hash_token(token))).one()


# --- finding people ---------------------------------------------------------------------------------------------------


def test_who_can_be_found(world: dict[str, Any], db: Session) -> None:
    ana, url = world["api"]["ana"], f"{BLENDS}/people"
    blend = {"blend_id": str(world["blend"].id)}
    assert _names(ok(ana.get(url))) == ["admin", "ben", "cleo", "dan", "kid"]
    inside = ok(ana.get(url, params=blend))
    assert _names(inside) == ["admin", "cleo", "dan", "kid"]
    assert set(inside["items"][0]) == {"id", "username", "name"}
    assert _names(ok(ana.get(url, params={"q": "CLE"}))) == ["cleo"]
    assert _names(ok(ana.get(url, params={"q": "%"}))) == []
    h.set_preferences(db, world["dan"], allow_invites=False)
    h.deactivate(db, world["kid"])
    assert _names(ok(ana.get(url))) == ["admin", "ben", "cleo"]
    ok(_invite(world, "cleo"), 201)
    assert _names(ok(ana.get(url, params=blend))) == ["admin"]
    assert len(ok(ana.get(url, params={"limit": 2}))["items"]) == 2


def test_finding_people_is_for_those_who_invite(world: dict[str, Any]) -> None:
    error(world["api"]["kid"].get(f"{BLENDS}/people"), 403)
    inside = {"blend_id": str(world["blend"].id)}
    error(world["api"]["ben"].get(f"{BLENDS}/people", params=inside), 403)
    error(world["api"]["dan"].get(f"{BLENDS}/people", params=inside), 404)
    error(world["admin"].get(f"{BLENDS}/people", params=inside), 404)


def test_many_people_who_dont_want_to_be_invited(world: dict[str, Any], db: Session) -> None:
    """The limit counts the people found, not those looked at."""
    for n in range(12):
        person = h.make_user(db, f"zz{n:02d}")
        if n < 11:
            h.set_preferences(db, person, allow_invites=False)
    found = ok(world["api"]["ana"].get(f"{BLENDS}/people", params={"q": "zz", "limit": 2}))
    assert _names(found) == ["zz11"]


# --- inviting someone by name -------------------------------------------------------------------------------------------


def test_invite_look_and_join(world: dict[str, Any], db: Session, calls: p.Calls) -> None:
    cleo, blend = world["api"]["cleo"], world["blend"]
    with h.recorded_signals() as seen:
        made = ok(_invite(world, "cleo", message="  Come\x07 along! ", expires_in_hours=24), 201)
    assert made["token"] is None and made["path"] is None
    row = made["invitation"]
    assert row["person"] == {"id": str(world["cleo"].id), "username": "cleo", "name": "Cleo"}
    assert (row["role"], row["message"], row["link"], row["works"]) == (
        "participant",
        "Come along!",
        False,
        True,
    )
    assert row["by"]["name"] == "You" and row["uses"] is None and seen.names == ["invited"]
    assert seen.of("invited")[0].user_id == world["cleo"].id
    assert seen.of("invited")[0].actor_id == world["ana"].id

    error(cleo.get(world["url"]), 404)  # an invited person isn't in it
    listed = ok(cleo.get(f"{BLENDS}/invitations"))["items"]
    assert len(listed) == 1 and listed[0]["blend"]["name"] == "Road trip"
    assert listed[0]["invitation"]["from"]["name"] == "Ana" and listed[0]["invitation"]["id"] == row["id"]
    assert listed[0]["blend"]["participants"] == 2 and listed[0]["blend"]["people"] == ["Ana", "Ben"]
    assert calls.ensured == []  # nothing about them is read for it

    offer = ok(cleo.get(f"{world['url']}/consent"))
    assert not offer["member"] and offer["consent"]["consent_version"] == 1
    assert [s["id"] for s in offer["consent"]["switches"]] == list(registry.SWITCHES)
    with h.recorded_signals() as seen:
        body = ok(_join(cleo, world["url"], choices=choices(history=False)))
    assert body["role"] == "participant" and body["participants"] == 3 and body["me"]["member_id"]
    assert seen.names == ["member_joined", "invitation_closed"]
    assert seen.of("member_joined")[0].participants == 3
    assert seen.of("invitation_closed")[0].status == "accepted"
    member = h.member(db, blend, world["cleo"])
    assert member.sharing["history"] is False and member.sharing["tracks"] is True
    assert member.consent_version == 1 and calls.ensured == [world["cleo"].id]
    db.refresh(blend)
    assert "join" in blend.dirty_reasons
    assert ok(cleo.get(f"{BLENDS}/invitations"))["items"] == []
    assert ok(world["api"]["ana"].get(f"{world['url']}/invitations"))["items"] == []
    entries = db.scalars(select(AuditLog).where(AuditLog.action.like("blend.%")))
    assert {a.action: (a.actor_id, a.details) for a in entries} == {
        "blend.invite": (world["ana"].id, {"role": "participant", "link": False}),
        "blend.join": (world["cleo"].id, {"role": "participant"}),
    }


def test_whoever_cant_be_invited_gives_one_answer(world: dict[str, Any], db: Session) -> None:
    """Unknown, turned off, not wanting it, in it already, asked by someone else, oneself: all the same."""
    blend, ana, url = world["blend"], world["api"]["ana"], f"{world['url']}/invitations"
    h.set_preferences(db, world["dan"], allow_invites=False)
    off = h.make_user(db, "off")
    h.deactivate(db, off)
    ok(_invite(world, "cleo"), 201)
    answers = set()
    for person_id in (*(world[n].id for n in ("ana", "ben", "cleo", "dan")), off.id, uuid.uuid4()):
        found = error(ana.post(url, json={"user_id": str(person_id)}), 422)
        answers.add((found["code"], found["message"], str(found["details"])))
    assert len(answers) == 1, answers
    names = _names(ok(ana.get(f"{BLENDS}/people", params={"blend_id": str(blend.id)})))
    assert names == ["admin", "kid"]


def test_declining_and_staying_anonymous_look_like_no_answer(
    world: dict[str, Any], app: Any, db: Session
) -> None:
    """Someone who hasn't answered, someone who said no, someone who joined without their name with the invitation and
    someone who did with a link: whoever invites gets the same answers about each, or trying out names would tell who
    "Participant" is."""
    blend, ana, url = world["blend"], world["api"]["ana"], f"{world['url']}/invitations"
    names = ("silent", "refused", "hidden", "linked")
    people = {n: h.make_user(db, n) for n in names}
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in names}
    token = _link(world, max_uses=1)
    ok(_join(apis["linked"], world["url"], token, choices=choices(anonymous=True)))
    made = {n: ok(ana.post(url, json={"user_id": str(people[n].id)}), 201)["invitation"] for n in names}
    ok(apis["refused"].post(f"{BLENDS}/invitations/{made['refused']['id']}/decline"), 204)
    ok(_join(apis["hidden"], world["url"], choices=choices(anonymous=True)))

    def told(name: str, response: Any) -> tuple[int, str]:
        """What an answer says, without the parts that name the person or the moment."""
        out = response.text
        for part in (made[name]["id"], str(people[name].id), name, name.title()):
            out = out.replace(part, "·")
        out = re.sub(r'"request_id":"[^"]+"', "·", out)
        return response.status_code, re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+Z", "·", out)

    def alike(send: Callable[[str], Any]) -> None:
        answers = {n: told(n, send(n)) for n in names}
        assert len(set(answers.values())) == 1, answers

    def listed(name: str) -> Any:
        [row] = [i for i in ok(ana.get(url))["items"] if i["id"] == made[name]["id"]]
        assert row["works"] and row["person"]["username"] == name
        return row

    for name in names:
        assert listed(name) == made[name]
    alike(lambda n: ana.get(f"{BLENDS}/people", params={"blend_id": str(blend.id), "q": n}))
    alike(lambda n: ana.post(url, json={"user_id": str(people[n].id)}))
    with h.recorded_signals() as seen:
        alike(lambda n: ana.post(f"{url}/{made[n]['id']}/resend", json={"expires_in_hours": 1}))
    assert [s.user_id for s in seen.of("invited")] == [people["silent"].id]  # nobody else is asked again
    for name in names:
        listed(name)
    with h.recorded_signals() as seen:
        alike(lambda n: ana.delete(f"{url}/{made[n]['id']}"))
    assert {s.user_id for s in seen.of("invitation_closed")} == {people["silent"].id, people["linked"].id}
    assert ok(ana.get(url))["items"] == []
    alike(lambda n: ana.get(f"{BLENDS}/people", params={"blend_id": str(blend.id), "q": n}))
    with h.recorded_signals() as seen:
        alike(lambda n: _without_ids(ana.post(url, json={"user_id": str(people[n].id)})))
    assert [s.user_id for s in seen.of("invited")] == [people["silent"].id]
    for path in ("", "/members", "/invitations"):  # and nothing else tells
        text = ana.get(f"{world['url']}{path}").text
        assert "declin" not in text and "accept" not in text
    assert "Hidden" not in ana.get(f"{world['url']}/members").text


class _without_ids:  # noqa: N801 - a response with the new invitation's id taken out
    def __init__(self, response: Any) -> None:
        self.status_code = response.status_code
        self.text = response.text.replace(ok(response, 201)["invitation"]["id"], "·")


def test_an_invitation_one_isnt_told_about_is_real(world: dict[str, Any], db: Session) -> None:
    """Someone in the Blend without their name isn't bothered with it; when they leave they find it and can use it."""
    cleo, url = world["api"]["cleo"], world["url"]
    h.join(db, world["blend"], world["cleo"], anonymous=True)
    with h.recorded_signals() as seen:
        ok(_invite(world, "cleo", role="viewer"), 201)
    assert seen.names == [] and ok(cleo.get(f"{BLENDS}/invitations"))["items"] == []
    error(_join(cleo, url), 409, "conflict")
    ok(cleo.post(f"{url}/leave"), 204)
    assert len(ok(cleo.get(f"{BLENDS}/invitations"))["items"]) == 1
    assert ok(_join(cleo, url))["role"] == "viewer"


def test_an_anonymous_participant_who_shows_their_name(world: dict[str, Any], db: Session) -> None:
    """From then on they're in the Blend for everyone to see, so their invitation doesn't wait anymore."""
    ana, cleo, url = world["api"]["ana"], world["api"]["cleo"], world["url"]
    ok(_invite(world, "cleo"), 201)
    ok(_join(cleo, url, choices=choices(anonymous=True)))
    assert len(ok(ana.get(f"{url}/invitations"))["items"]) == 1
    ok(cleo.put(f"{url}/privacy", json={**choices(), "consent_version": 1}))
    assert ok(ana.get(f"{url}/invitations"))["items"] == []
    error(_invite(world, "cleo"), 422)


def test_saying_no_is_quiet_and_holds_for_a_while(world: dict[str, Any], db: Session) -> None:
    ana, dan = world["api"]["ana"], world["api"]["dan"]
    made = ok(_invite(world, "dan"), 201)["invitation"]["id"]
    error(world["api"]["cleo"].post(f"{BLENDS}/invitations/{made}/decline"), 404, INVALID)
    with h.recorded_signals() as seen:
        ok(dan.post(f"{BLENDS}/invitations/{made}/decline"), 204)
    closed = seen.of("invitation_closed")[0]
    assert closed.status == "declined" and closed.user_id == world["dan"].id and closed.actor_id is None
    error(dan.post(f"{BLENDS}/invitations/{made}/decline"), 404, INVALID)
    actions = db.scalars(select(AuditLog.action).where(AuditLog.action.like("blend.%"))).all()
    assert actions == ["blend.invite"]
    assert ok(dan.get(f"{BLENDS}/invitations"))["items"] == []
    error(_join(dan, world["url"]), 404, "not_found")
    _row(db, made).expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    with h.recorded_signals() as seen:  # asked again: they find it when they look, but aren't notified
        again = ok(_invite(world, "dan"), 201)["invitation"]["id"]
    assert seen.names == [] and len(ok(dan.get(f"{BLENDS}/invitations"))["items"]) == 1
    _row(db, made).declined_at = utcnow() - timedelta(days=31)
    db.commit()
    with h.recorded_signals() as seen:
        ok(ana.post(f"{world['url']}/invitations/{again}/resend"))
    assert seen.names == ["invited"]


def test_sending_a_declined_invitation_again_much_later(world: dict[str, Any], db: Session) -> None:
    dan = world["api"]["dan"]
    made = ok(_invite(world, "dan", expires_in_hours=700), 201)["invitation"]["id"]
    ok(dan.post(f"{BLENDS}/invitations/{made}/decline"), 204)
    url = f"{world['url']}/invitations/{made}/resend"
    ok(world["api"]["ana"].post(url))
    assert ok(dan.get(f"{BLENDS}/invitations"))["items"] == []  # they said no
    _row(db, made).declined_at = utcnow() - timedelta(days=31)
    db.commit()
    ok(world["api"]["ana"].post(url))
    ok(_join(dan, world["url"]))


def test_resending_and_taking_back(world: dict[str, Any]) -> None:
    ana, cleo = world["api"]["ana"], world["api"]["cleo"]
    made = ok(_invite(world, "cleo", expires_in_hours=1), 201)["invitation"]
    url = f"{world['url']}/invitations/{made['id']}"
    with h.recorded_signals() as seen:
        again = ok(ana.post(f"{url}/resend", json={"expires_in_hours": 48}))
    assert seen.names == ["invited"] and again["token"] is None
    assert again["invitation"]["expires_at"] > made["expires_at"]
    assert again["invitation"]["id"] == made["id"]
    with h.recorded_signals() as seen:
        ok(ana.delete(url), 204)
    assert seen.of("invitation_closed")[0].status == "revoked"
    error(ana.delete(url), 404)
    error(ana.post(f"{url}/resend"), 404)
    assert ok(cleo.get(f"{BLENDS}/invitations"))["items"] == []
    error(_join(cleo, world["url"]), 404, "not_found")
    ok(_invite(world, "cleo"), 201)  # taken back isn't declined


def test_an_expired_invitation_makes_room_for_a_new_one(world: dict[str, Any], db: Session) -> None:
    made = ok(_invite(world, "cleo"), 201)["invitation"]["id"]
    _row(db, made).expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    cleo = world["api"]["cleo"]
    assert ok(cleo.get(f"{BLENDS}/invitations"))["items"] == []
    error(cleo.get(f"{world['url']}/consent"), 404, INVALID)
    error(_join(cleo, world["url"]), 404, INVALID)
    with h.recorded_signals() as seen:
        ok(_invite(world, "cleo"), 201)
    assert [s.status for s in seen.of("invitation_closed")] == ["expired"]
    assert _row(db, made).revoked_at is not None
    ok(_join(cleo, world["url"]))


def test_times_and_limits(world: dict[str, Any], db: Session) -> None:
    h.set_settings(db, invitation_max_days=2)
    url, ana = f"{world['url']}/invitations", world["api"]["ana"]
    for broken in (
        {"expires_in_hours": 49},
        {"expires_in_hours": 0},
        {"max_uses": 0},
        {"role": "owner"},
        {"role": "guest"},
        {"user_id": str(world["cleo"].id), "max_uses": 3},
        {"message": "x" * 501},
        {"for_guests": True},
    ):
        error(ana.post(url, json=broken), 422)
    made = ok(ana.post(url, json={}), 201)["invitation"]
    assert _row(db, made["id"]).expires_at <= utcnow() + timedelta(days=2)  # the default is within the limit
    listed = ok(ana.get(url))
    assert listed["max_hours"] == listed["default_hours"] == 48 and listed["links"]
    assert listed["roles"] == ["administrator", "curator", "participant", "viewer"]


def test_too_many_invitations(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(invitations, "MAX_OPEN", 2)
    _link(world)
    _link(world)
    error(world["api"]["ana"].post(f"{world['url']}/invitations", json={}), 409)


def test_links_for_guests_are_not_invitations(
    world: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They're rows of the same table with routes of their own: not in this list, its limit or its routes."""
    ana, blend, url = world["api"]["ana"], world["blend"], f"{world['url']}/invitations"
    maker = h.member(db, blend, world["ana"]).id
    rows = [
        BlendInvitation(blend_id=blend.id, token_hash=hash_token(f"guest-{n}"), role="guest", for_guests=True,
                        created_by_member_id=maker, expires_at=utcnow() + timedelta(days=1), max_uses=None)
        for n in range(3)
    ]  # fmt: skip
    db.add_all(rows)
    db.commit()
    monkeypatch.setattr(invitations, "MAX_OPEN", 2)
    ok(_invite(world, "cleo"), 201)
    _link(world)
    error(ana.post(url, json={}), 409)
    assert [i["role"] for i in ok(ana.get(url))["items"]] == ["participant", "participant"]
    error(ana.delete(f"{url}/{rows[0].id}"), 404)
    error(ana.post(f"{url}/{rows[0].id}/resend"), 404)
    error(world["api"]["cleo"].get(f"{BLENDS}/invitations/guest-0"), 404, INVALID)
    error(_join(world["api"]["cleo"], world["url"], "guest-0"), 404, INVALID)


def test_inviting_and_joining_are_limited(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.api.v1 import blends_people

    seen: list[str] = []
    monkeypatch.setattr(blends_people, "limit_invitations", lambda limiter, user: seen.append(user.username))
    monkeypatch.setattr(blends_people, "limit_join", lambda limiter, ip: seen.append("join"))
    token = _link(world, max_uses=5)
    ok(world["api"]["cleo"].get(f"{BLENDS}/invitations/{token}"))
    ok(_join(world["api"]["cleo"], world["url"], token))
    assert seen == ["ana", "join", "join"]


def test_codes_cant_be_tried_out(world: dict[str, Any]) -> None:
    dan = world["api"]["dan"]
    answers = [dan.get(f"{BLENDS}/invitations/sbi_{n}").status_code for n in range(31)]
    assert answers == [404] * 30 + [429]


# --- links --------------------------------------------------------------------------------------------------------------


def test_a_link_lets_people_with_an_account_in(world: dict[str, Any], db: Session) -> None:
    ana, cleo = world["api"]["ana"], world["api"]["cleo"]
    made = ok(ana.post(f"{world['url']}/invitations", json={"max_uses": 2, "message": "Hi"}), 201)
    token = made["token"]
    assert made["path"] == f"/blends/join/{token}" and made["invitation"]["person"] is None
    assert _by_token(db, token).invited_user_id is None
    assert token not in ana.get(f"{world['url']}/invitations").text  # shown once
    assert not any(token in str(a.details) for a in db.scalars(select(AuditLog)))
    offer = ok(cleo.get(f"{BLENDS}/invitations/{token}"))
    shown = offer["invitation"]
    assert (shown["id"], shown["link"], shown["role"], shown["message"]) == (None, True, "participant", "Hi")
    assert shown["from"]["name"] == "Ana" and shown["expires_at"]
    assert not offer["blend"]["full"] and offer["blend"]["rules"]["mode"] == "balanced"
    ok(_join(cleo, world["url"], token))
    assert ok(ana.get(f"{world['url']}/invitations"))["items"][0]["uses"] == 1
    again = ok(cleo.get(f"{BLENDS}/invitations/{token}"))  # reloading the page after joining
    assert again["member"] and again["invitation"] is None
    assert again["blend"]["id"] == str(world["blend"].id)
    error(_join(cleo, world["url"], token), 409, "conflict")
    ok(_join(world["api"]["dan"], world["url"], token))
    error(world["api"]["kid"].get(f"{BLENDS}/invitations/{token}"), 404, INVALID)
    error(_join(world["api"]["kid"], world["url"], token), 404, INVALID)
    assert ok(ana.get(f"{world['url']}/invitations"))["items"] == []  # used up


def test_a_renewed_link_has_a_new_address(world: dict[str, Any]) -> None:
    ana, cleo = world["api"]["ana"], world["api"]["cleo"]
    made = ok(ana.post(f"{world['url']}/invitations", json={}), 201)
    again = ok(ana.post(f"{world['url']}/invitations/{made['invitation']['id']}/resend"))
    assert again["token"] != made["token"]
    error(cleo.get(f"{BLENDS}/invitations/{made['token']}"), 404, INVALID)
    ok(cleo.get(f"{BLENDS}/invitations/{again['token']}"))


def test_a_link_that_doesnt_work_says_only_that(world: dict[str, Any], db: Session) -> None:
    """Unknown, expired, taken back, used up, for guests, another Blend in the address, the inviter gone or not allowed
    anymore, links off, the Blend archived: one answer."""
    blend, cleo = world["blend"], world["api"]["cleo"]
    tokens = {name: _link(world) for name in ("expired", "revoked", "used", "guests")}
    _by_token(db, tokens["expired"]).expires_at = utcnow() - timedelta(seconds=1)
    _by_token(db, tokens["revoked"]).revoked_at = utcnow()
    _by_token(db, tokens["used"]).uses = 1
    guests = _by_token(db, tokens["guests"])
    guests.role, guests.for_guests = "guest", True
    eve = h.make_user(db, "eve")
    h.join(db, blend, eve, role="administrator")
    hers, left = invitations.link(db, blend, access.get_blend(db, eve, blend.id)[1])
    other = h.make_blend(db, world["dan"], name="Other")
    db.commit()
    good = _link(world)
    answers = set()

    def refused(response: Any) -> None:
        found = error(response, 404, INVALID)
        answers.add((found["message"], str(found["details"])))

    for token in (*tokens.values(), "sbi_nothing", "x" * 200):
        refused(cleo.get(f"{BLENDS}/invitations/{token}"))
        refused(_join(cleo, world["url"], token))
    refused(_join(cleo, f"{BLENDS}/{other.id}", good))
    refused(_join(cleo, f"{BLENDS}/{uuid.uuid4()}", good))
    ok(cleo.get(f"{BLENDS}/invitations/{left}"))
    h.member(db, blend, eve).role = "curator"  # may no longer invite
    db.commit()
    refused(cleo.get(f"{BLENDS}/invitations/{left}"))
    h.member(db, blend, eve).role = "administrator"
    h.deactivate(db, eve)
    refused(_join(cleo, world["url"], left))
    h.set_settings(db, allow_links=False)
    refused(_join(cleo, world["url"], good))
    error(world["api"]["ana"].post(f"{world['url']}/invitations", json={}), 403)
    h.set_settings(db, allow_links=True)
    ok(cleo.get(f"{BLENDS}/invitations/{good}"))
    service.archive(db, blend, actor=world["ana"])
    db.commit()
    refused(_join(cleo, world["url"], good))
    assert len(answers) == 1, answers
    assert db.scalar(select(BlendMember.id).where(BlendMember.user_id == world["cleo"].id)) is None
    assert _row(db, str(hers.id)).uses == 0


def test_a_link_settles_the_invitation_by_name(world: dict[str, Any]) -> None:
    ok(_invite(world, "cleo"), 201)
    token = _link(world, role="viewer")
    with h.recorded_signals() as seen:
        assert ok(_join(world["api"]["cleo"], world["url"], token))["role"] == "viewer"
    assert [s.status for s in seen.of("invitation_closed")] == ["accepted"]
    assert ok(world["api"]["cleo"].get(f"{BLENDS}/invitations"))["items"] == []


# --- joining ------------------------------------------------------------------------------------------------------------


def test_nobody_joins_uninvited(world: dict[str, Any]) -> None:
    for api in (world["api"]["cleo"], world["admin"]):
        real, nowhere = _join(api, world["url"]), _join(api, f"{BLENDS}/{uuid.uuid4()}")
        assert error(real, 404)["message"] == error(nowhere, 404)["message"]
        error(api.get(f"{world['url']}/consent"), 404, "not_found")
    error(_join(world["api"]["ben"], world["url"]), 409, "conflict")  # in it already


def test_joining_needs_every_switch_and_todays_version(world: dict[str, Any], db: Session) -> None:
    ok(_invite(world, "cleo"), 201)
    cleo, url, body = world["api"]["cleo"], world["url"], choices()
    incomplete = {name: True for name in registry.SWITCHES if name != "history"}
    for broken in (
        {"consent_version": 1},
        {"choices": body},
        {"consent_version": 1, "choices": {**body, "sharing": incomplete}},
        {"consent_version": 1, "choices": {**body, "sharing": {**body["sharing"], "history": "yes"}}},
        {"consent_version": 1, "choices": {"sharing": body["sharing"]}},
        {"consent_version": 1, "choices": body, "role": "owner"},
    ):
        error(cleo.post(f"{url}/join", json=broken), 422)
    ok(world["api"]["ana"].patch(url, json={"settings": {"sharing_request": {"modules": True}}}))
    found = error(_join(cleo, url), 409, "blend_consent_required")
    assert found["details"] == {"consent_version": 2}
    assert db.scalar(select(BlendConsent.id).where(BlendConsent.user_id == world["cleo"].id)) is None
    ok(_join(cleo, url, version=2))  # the refused tries didn't use the invitation up
    record = db.scalars(select(BlendConsent).where(BlendConsent.user_id == world["cleo"].id)).one()
    assert record.version == 2 and record.sharing["modules"] is False


def test_joining_as_a_viewer_shares_nothing(world: dict[str, Any], db: Session, calls: p.Calls) -> None:
    ok(_invite(world, "cleo", role="curator"), 201)
    body = ok(_join(world["api"]["cleo"], world["url"], viewer=True))
    assert body["role"] == "viewer" and body["viewers"] == 1 and body["participants"] == 2
    member = h.member(db, world["blend"], world["cleo"])
    assert not any(member.sharing.values()) and calls.ensured == []


def test_a_restricted_account_joins_a_family_blend(world: dict[str, Any], db: Session) -> None:
    """Children have no ``blend.use`` and no ``playlists.create`` (BP11): they join, look and leave, and run nothing."""
    family = h.make_blend(db, world["ana"], type_="family", name="Family")
    url, ana, kid = f"{BLENDS}/{family.id}", world["api"]["ana"], world["api"]["kid"]
    assert not world["kid"].has_permission("blend.use")
    assert not world["kid"].has_permission("playlists.create")
    found = ana.get(f"{BLENDS}/people", params={"q": "kid", "blend_id": str(family.id)})
    assert _names(ok(found)) == ["kid"]
    sent = {"user_id": str(world["kid"].id), "role": "curator"}
    ok(ana.post(f"{url}/invitations", json=sent), 201)
    ok(kid.get(f"{url}/consent"))
    body = ok(_join(kid, url))
    assert body["role"] == "curator" and body["access"]["vote"] and body["access"]["curate"]
    assert not any(body["access"][n] for n in ("generate", "invite", "configure", "manage_members"))
    assert ok(kid.get(f"{url}/members"))["items"][1]["name"] == "You"
    ok(kid.get(f"{url}/privacy"))
    ok(kid.put(f"{url}/privacy", json={**choices(history=False), "consent_version": 1}))
    error(kid.post(f"{url}/invitations", json={}), 403)
    entry = {e["name"]: e for e in ok(ana.get(f"{url}/members"))["items"]}["Kid"]
    assert entry["can"]["remove"] and not entry["can"]["take_over"]
    error(ana.post(f"{url}/transfer", json={"member_id": entry["member_id"]}), 422)
    ok(kid.post(f"{url}/leave"), 204)
    error(kid.get(url), 404)


def test_a_duo_has_two_places_and_viewers(world: dict[str, Any], db: Session) -> None:
    duo = h.make_blend(db, world["ana"], type_="duo", name="Us")
    url, ana = f"{BLENDS}/{duo.id}", world["api"]["ana"]
    token = ok(ana.post(f"{url}/invitations", json={"max_uses": None}), 201)["token"]
    ok(_join(world["api"]["ben"], url, token))
    offer = ok(world["api"]["cleo"].get(f"{BLENDS}/invitations/{token}"))
    assert offer["blend"]["full"] and offer["blend"]["capacity"] == 2
    error(_join(world["api"]["cleo"], url, token), 409, "blend_full")
    error(ana.post(f"{url}/invitations", json={}), 409, "blend_full")
    ok(_join(world["api"]["cleo"], url, token, viewer=True))
    ok(ana.post(f"{url}/invitations", json={"role": "viewer"}), 201)
    h.set_settings(db, max_participants=3)
    error(_join(world["api"]["dan"], url, token, viewer=True), 409, "blend_full")


def test_demo_guests_neither_join_nor_invite(
    world: dict[str, Any], app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _link(world, max_uses=5)
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    guest = ApiClient(TestClient(app, base_url="https://testserver", client=("203.0.113.20", 4000)))
    ok(guest.post(f"{API}/auth/demo"), 201)
    error(guest.get(f"{BLENDS}/invitations/{token}"), 403, "demo_restricted")
    error(_join(guest, world["url"], token), 403, "demo_restricted")
    assert ok(guest.get(f"{BLENDS}/invitations"))["items"] == []


# --- leaving and being removed ------------------------------------------------------------------------------------------


def test_leaving_takes_everything_along(world: dict[str, Any], db: Session, calls: p.Calls) -> None:
    blend, ben = world["blend"], world["api"]["ben"]
    cleo = h.join(db, blend, world["cleo"])
    one = h.song(db, "One", artist="Ida")
    member = h.member(db, blend, world["ben"])
    member_id = member.id
    p.everything_of(db, blend, member, cleo, one)
    assert set(p.left_of(db, member_id)) == p.OWN | {"added", "pinned", "decided"}
    kept = h.keep(db, blend, world["ben"], [one]).id
    h.snapshot(db, blend, [h.entry(one, members=[member])])
    db.add(
        Notification(user_id=world["ben"].id, category="blend", title="x", data={"blend_id": str(blend.id)})
    )
    db.commit()
    with h.recorded_signals() as seen:
        ok(ben.post(f"{world['url']}/leave"), 204)
    assert seen.names == ["member_left"]
    left = seen.of("member_left")[0]
    assert (left.member_id, left.user_id, left.participants) == (member_id, world["ben"].id, 2)
    assert set(p.left_of(db, member_id)) == {"added", "pinned", "decided"}  # without a name from now on
    assert calls.released == [(member_id, False)] and calls.dropped == [world["ben"].id]
    assert calls.applied == []
    db.expire_all()
    playlist = db.get(Playlist, kept)
    assert playlist is not None and playlist.kind != "blend"  # stays, as an ordinary one
    row = db.get(BlendMember, member_id)
    assert row is not None
    assert (row.status, row.user_id, row.sharing, row.consented_at) == ("left", None, {}, None)
    assert db.scalar(select(Notification.id).where(Notification.user_id == world["ben"].id)) is None
    record = db.scalars(select(BlendConsent).where(BlendConsent.user_id == world["ben"].id)).one()
    assert record.withdrawn_at is not None  # theirs to keep
    error(ben.get(world["url"]), 404)
    error(ben.post(f"{world['url']}/leave"), 404)
    db.refresh(blend)
    assert "leave" in blend.dirty_reasons
    assert "ben" not in world["api"]["ana"].get(f"{world['url']}/members").text.lower()


def test_leaving_can_take_tracks_and_the_playlist_along(
    world: dict[str, Any], db: Session, calls: p.Calls
) -> None:
    blend = world["blend"]
    one = h.song(db, "One")
    member = h.member(db, blend, world["ben"])
    member_id = member.id
    p.everything_of(db, blend, member, h.member(db, blend, world["ana"]), one)
    kept = h.keep(db, blend, world["ben"], [one]).id
    h.snapshot(db, blend, [h.entry(one, members=[member])])
    body = {"keep_playlist": False, "remove_tracks": True}
    ok(world["api"]["ben"].post(f"{world['url']}/leave", json=body), 204)
    assert set(p.left_of(db, member_id)) == {"pinned", "decided"} and calls.applied == [blend.id]
    assert calls.released == [(member_id, True)]
    db.expire_all()
    assert db.get(Playlist, kept) is None
    # with Ana alone, the Blend's own score was her score with Ben
    assert db.scalar(select(BlendCompatibility.id)) is None


def test_leaving_an_archived_blend(world: dict[str, Any], db: Session) -> None:
    service.archive(db, world["blend"], actor=world["ana"])
    db.commit()
    ok(world["api"]["ben"].post(f"{world['url']}/leave"), 204)
    error(world["api"]["ben"].get(world["url"]), 404)


def test_invitations_end_with_whoever_made_them(world: dict[str, Any], db: Session) -> None:
    h.member(db, world["blend"], world["ben"]).role = "administrator"
    db.commit()
    ok(_invite(world, "cleo", by="ben"), 201)
    ok(_invite(world, "dan"), 201)
    with h.recorded_signals() as seen:
        ok(world["api"]["ben"].post(f"{world['url']}/leave"), 204)
    assert [(s.user_id, s.status) for s in seen.of("invitation_closed")] == [(world["cleo"].id, "revoked")]
    assert ok(world["api"]["cleo"].get(f"{BLENDS}/invitations"))["items"] == []
    assert len(ok(world["api"]["dan"].get(f"{BLENDS}/invitations"))["items"]) == 1


def test_the_owner_hands_over_before_leaving(world: dict[str, Any], db: Session) -> None:
    ana, ben, url = world["api"]["ana"], world["api"]["ben"], world["url"]
    error(ana.post(f"{url}/leave"), 409, "blend_owner_must_transfer")
    target = h.member(db, world["blend"], world["ben"]).id
    mine = h.member(db, world["blend"], world["ana"]).id
    error(ben.post(f"{url}/transfer", json={"member_id": str(target)}), 403)
    with h.recorded_signals() as seen:
        body = ok(ana.post(f"{url}/transfer", json={"member_id": str(target)}))
    assert body["role"] == "administrator" and not body["access"]["delete"]
    changed = seen.of("owner_changed")[0]
    assert (changed.member_id, changed.reason, changed.actor_id) == (target, "transfer", world["ana"].id)
    assert changed.previous_member_id == mine
    assert ok(ben.get(url))["role"] == "owner"
    ok(ana.post(f"{url}/leave"), 204)
    entries = select(AuditLog.action).where(AuditLog.target_id == str(world["blend"].id))
    assert db.scalars(entries.order_by(AuditLog.created_at)).all() == ["blend.transfer", "blend.leave"]


def test_handing_over_works_in_an_archived_blend(world: dict[str, Any], db: Session) -> None:
    service.archive(db, world["blend"], actor=world["ana"])
    db.commit()
    target = str(h.member(db, world["blend"], world["ben"]).id)
    ok(world["api"]["ana"].post(f"{world['url']}/transfer", json={"member_id": target}))
    ok(world["api"]["ben"].post(f"{world['url']}/restore"))


def test_who_cant_take_a_blend_over(world: dict[str, Any], db: Session) -> None:
    blend, url, ana = world["blend"], f"{world['url']}/transfer", world["api"]["ana"]
    viewer = h.join(db, blend, world["cleo"], role="viewer")
    kid = h.join(db, blend, world["kid"])
    h.set_settings(db, guests_enabled=True)
    guest = h.guest(db, blend)
    off = h.join(db, blend, world["dan"])
    h.deactivate(db, world["dan"])
    unnamed = h.join(db, blend, h.make_user(db, "eve"), anonymous=True)
    mine = h.member(db, blend, world["ana"])
    messages = set()
    for member in (viewer, kid, guest, off, unnamed):
        messages.add(error(ana.post(url, json={"member_id": str(member.id)}), 422)["message"])
    assert len(messages) == 1  # doesn't say what is missing
    error(ana.post(url, json={"member_id": str(mine.id)}), 422)
    shown = {e["member_id"]: e["can"]["take_over"] for e in ok(ana.get(f"{world['url']}/members"))["items"]}
    assert [i for i, yes in shown.items() if yes] == [str(h.member(db, blend, world["ben"]).id)]
    error(ana.post(url, json={"member_id": str(uuid.uuid4())}), 404)
    error(ana.post(url, json={}), 422)


def test_coming_back_starts_anew(world: dict[str, Any], db: Session) -> None:
    blend, url, ben = world["blend"], world["url"], world["api"]["ben"]
    member = h.member(db, blend, world["ben"])
    first = member.id
    h.snapshot(db, blend, [h.entry(h.song(db, "One"), "curated", members=[member], section="curated")])
    assert "Ben" in _reason(db, blend, world["ana"])
    ok(ben.post(f"{url}/leave"), 204)
    ok(_invite(world, "ben", role="viewer"), 201)
    body = ok(_join(ben, url))
    assert body["me"]["member_id"] != str(first) and body["role"] == "viewer"
    records = db.scalars(select(BlendConsent).where(BlendConsent.user_id == world["ben"].id)).all()
    assert len(records) == 2 and sum(r.withdrawn_at is None for r in records) == 1
    # what they left behind isn't theirs again, for nobody
    for viewer in ("ana", "ben"):
        text = _reason(db, blend, world[viewer])
        assert "Ben" not in text and "You" not in text and "former participant" in text


def _reason(db: Session, blend: Blend, viewer: User) -> str:
    db.refresh(blend)
    rows = [items.EntryRow.of(e) for e in generate.current(db, blend)]
    shown = items.resolve(db, viewer, blend, rows, people=naming.people(db, blend, viewer)).items
    return str(shown[0].reason)


def test_an_owner_without_their_name_isnt_named_to_administrators(world: dict[str, Any], db: Session) -> None:
    """Not even when the Blend came to them because the last owner's account was deleted."""
    listed = ok(world["admin"].get(f"{BLENDS}/administration"))["items"]
    assert [(b["name"], b["owner"], b["participants"]) for b in listed] == [("Road trip", "Ana", 2)]
    ok(world["api"]["ben"].put(
        f"{world['url']}/privacy", json={**choices(anonymous=True), "consent_version": 1}))  # fmt: skip
    members.on_user_deleted(db, world["ana"])
    db.commit()
    assert h.member(db, world["blend"], world["ben"]).role == "owner"
    body = world["admin"].get(f"{BLENDS}/administration")
    assert ok(body)["items"][0]["owner"] is None and "ben" not in body.text.lower()


def test_removing_someone(world: dict[str, Any], db: Session, calls: p.Calls) -> None:
    blend, url, ana, ben = world["blend"], world["url"], world["api"]["ana"], world["api"]["ben"]
    member = h.member(db, blend, world["ben"]).id
    token = _link(world, max_uses=None)
    with h.recorded_signals() as seen:
        ok(ana.delete(f"{url}/members/{member}"), 204)
    assert seen.names == ["member_removed"] and seen.of("member_removed")[0].actor_id == world["ana"].id
    db.expire_all()
    row = db.get(BlendMember, member)
    assert row is not None and row.status == "removed" and row.user_id is None
    assert calls.dropped == [world["ben"].id]
    error(ben.get(url), 404)
    error(_join(ben, url, token), 404, INVALID)  # no way straight back
    error(ana.delete(f"{url}/members/{member}"), 404)
    mine = h.member(db, blend, world["ana"]).id
    error(ana.delete(f"{url}/members/{mine}"), 409)
    ok(_invite(world, "ben"), 201)  # but they can be invited again


def test_removing_a_guest_is_the_guests_way_out(world: dict[str, Any], db: Session, calls: p.Calls) -> None:
    h.set_settings(db, guests_enabled=True)
    guest = h.guest(db, world["blend"], "Gwen").id
    ok(world["api"]["ana"].delete(f"{world['url']}/members/{guest}"), 204)
    assert calls.revoked == [guest] and calls.released == []


def test_what_jobs_wrote_late_is_cleared(world: dict[str, Any], db: Session, dispatched: list[Any]) -> None:
    """A job that read someone before they left may store something about them afterwards."""
    blend = world["blend"]
    cleo = h.join(db, blend, world["cleo"])
    member = h.member(db, blend, world["ben"])
    member_id = member.id
    running = BlendJob(blend_id=blend.id, kind="compatibility", status="running",
                       started_at=utcnow() - timedelta(minutes=1))  # fmt: skip
    db.add(running)
    db.commit()
    ok(world["api"]["ben"].post(f"{world['url']}/leave"), 204)
    p.everything_of(db, blend, member, cleo, h.song(db, "One"))
    h.set_settings(db, enabled=False)  # it runs also while Blend is off
    job = db.scalars(select(BlendJob).where(BlendJob.kind == "member_cleanup")).one()
    assert job.user_id is None and job.requested_by_id is None
    assert job.params == {"member_id": str(member_id)}
    mine = [m for m in dispatched if m[0] == jobs.TASK and m[1]["job_id"] == str(job.id)]
    assert h.run_jobs_inline(list(mine)) == ["waiting"]  # for the one that was running
    running.status = "completed"
    db.commit()
    db.refresh(job)
    assert jobs.wake(db, job)  # the maintenance tick does it when it's due
    db.commit()
    assert jobs.run(job.id) == "completed"
    assert set(p.left_of(db, member_id)) == {"added", "pinned", "decided"}
    db.refresh(job)
    assert job.result["rows"] >= 7


def test_the_cleanup_leaves_those_who_are_there_alone(world: dict[str, Any], db: Session) -> None:
    blend = world["blend"]
    ben = h.member(db, blend, world["ben"])
    p.everything_of(db, blend, ben, h.member(db, blend, world["ana"]), h.song(db, "One"))
    job = jobs.create(db, "member_cleanup", blend_id=blend.id, params={"member_id": str(ben.id)})
    db.commit()
    assert jobs.run(job.id) == "completed" and set(p.left_of(db, ben.id)) >= p.OWN


# --- who is in it -------------------------------------------------------------------------------------------------------


def test_the_list_of_people(world: dict[str, Any], db: Session) -> None:
    blend, url = world["blend"], f"{world['url']}/members"
    cleo = h.join(db, blend, world["cleo"], anonymous=True, weight=2)
    h.join(db, blend, world["dan"], role="viewer", sharing={"attribution": False})
    body = ok(world["api"]["ana"].get(url))
    assert [(e["name"], e["role"], e["you"]) for e in body["items"]] == [
        ("You", "owner", True),
        ("Ben", "participant", False),
        ("Dan", "viewer", False),
        ("Participant", "participant", False),
    ]
    hidden = body["items"][3]
    assert hidden["color"] is None and hidden["joined_at"] is None and hidden["member_id"] == str(cleo.id)
    assert hidden["can"]["remove"] and hidden["can"]["roles"] and hidden["weight"] == 2
    assert (body["participants"], body["viewers"], body["capacity"]) == (3, 1, 10)
    assert set(body["items"][1]) == {
        "member_id", "name", "color", "you", "anonymous", "kind", "role", "away", "joined_at", "weight", "can",
    }  # fmt: skip
    his = ok(world["api"]["ben"].get(url))
    assert his["items"][3]["weight"] is None and "cleo" not in str(his).lower()
    nothing = {"roles": [], "weight": False, "remove": False, "take_over": False}
    assert all(e["can"] == nothing for e in his["items"])
    me = next(e for e in ok(world["api"]["cleo"].get(url))["items"] if e["you"])
    assert me["anonymous"] and me["weight"] == 2 and me["color"] is not None and me["joined_at"]
    error(world["admin"].get(url), 404)  # the server's administrator gets nothing more
    error(world["api"]["kid"].get(url), 404)


def test_nothing_says_what_others_share(world: dict[str, Any], db: Session) -> None:
    """Ben's switches change nothing in what Ana sees about the people."""
    ana, paths = world["api"]["ana"], ("/members", "/invitations")
    before = [ana.get(f"{world['url']}{path}").text for path in paths]
    h.share(
        db, world["blend"], world["ben"], history=False, genres=False, compatibility=False, statistics=True
    )
    assert [ana.get(f"{world['url']}{path}").text for path in paths] == before
    for path in ("", "/members", "/privacy", "/consent"):
        assert str(world["ben"].id) not in ana.get(f"{world['url']}{path}").text


def test_a_turned_off_account_keeps_its_place(world: dict[str, Any], db: Session) -> None:
    admin, ana, blend, url = world["admin"], world["api"]["ana"], world["blend"], f"{world['url']}/members"
    h.join(db, blend, world["cleo"], role="administrator")
    h.join(db, blend, world["dan"])
    account = f"{API}/users/{world['ben'].id}"
    ok(admin.patch(account, json={"is_active": False}))
    db.refresh(blend)
    assert blend.dirty_reasons == ["leave"]
    body = ok(ana.get(url))
    assert body["participants"] == 3
    entry = next(e for e in body["items"] if e["away"])
    assert entry["name"] == "Ben" and entry["can"]["remove"] and not entry["can"]["take_over"]
    assert any(e["away"] for e in ok(world["api"]["cleo"].get(url))["items"])
    assert not any(e["away"] for e in ok(world["api"]["dan"].get(url))["items"])  # nobody else needs to know
    ok(admin.patch(account, json={"is_active": True}))
    db.refresh(blend)
    assert "join" in blend.dirty_reasons and ok(ana.get(url))["participants"] == 4
    ok(admin.patch(account, json={"is_active": False}))
    ok(ana.delete(f"{url}/{entry['member_id']}"), 204)  # frees the place
    assert not any(e["away"] for e in ok(ana.get(url))["items"])


def test_anonymous_people_arent_named_in_the_audit_log(world: dict[str, Any], db: Session) -> None:
    blend, url, cleo = world["blend"], world["url"], world["api"]["cleo"]
    ok(_invite(world, "cleo", role="administrator"), 201)
    ok(_join(cleo, url, choices=choices(anonymous=True)))
    ok(cleo.post(f"{url}/invitations", json={}), 201)
    ben = str(h.member(db, blend, world["ben"]).id)
    ok(cleo.patch(f"{url}/members/{ben}", json={"role": "curator"}))
    ok(cleo.put(f"{url}/privacy", json={**choices(anonymous=True, history=False), "consent_version": 1}))
    ok(cleo.delete(f"{url}/members/{ben}"), 204)
    ok(cleo.post(f"{url}/leave"), 204)
    rows = db.scalars(
        select(AuditLog).where(AuditLog.action.like("blend.%")).order_by(AuditLog.created_at)
    ).all()
    assert [r.action for r in rows] == [
        "blend.invite", "blend.join", "blend.invite", "blend.member.role", "blend.member.remove", "blend.leave",
    ]  # fmt: skip
    assert rows[0].actor_id == world["ana"].id and all(r.actor_id is None for r in rows[1:])
    text = str([r.details for r in rows]).lower()
    assert "cleo" not in text and str(world["cleo"].id) not in text
    assert "sharing" not in text and "anonym" not in text


def test_what_is_announced_names_nobody(
    world: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over the WebSocket and to modules: people in the Blend hear that someone came or went, the invited person that
    there's an invitation, and nobody else anything."""
    cleo, url = world["api"]["cleo"], world["url"]
    inside, hers = {world["ana"].id, world["ben"].id}, world["cleo"].id
    with h.recorded_events(monkeypatch) as seen:
        ok(_invite(world, "cleo"), 201)
        assert [(to, kind) for to, kind, _ in seen.realtime] == [([hers], "blend.invitation.updated")]
        assert seen.hooks == []
        ok(_join(cleo, url, choices=choices(anonymous=True)))
        ok(cleo.put(f"{url}/privacy", json={**choices(anonymous=True, history=False), "consent_version": 1}))
        ok(cleo.post(f"{url}/leave"), 204)
        ok(_invite(world, "dan"), 201)
        ok(world["api"]["ana"].delete(f"{url}/members/{h.member(db, world['blend'], world['ben']).id}"), 204)
    kinds = [kind for _, kind, _ in seen.realtime]
    assert kinds.count("blend.member.joined") == 1 and kinds.count("blend.member.left") == 2
    assert "blend.updated" in kinds  # what a change of someone's privacy looks like to the others
    for to, kind, payload in seen.realtime:
        assert set(to) <= inside | ({hers} if kind != "blend.invitation.updated" else {hers, world["dan"].id})
        text = str(payload).lower()
        assert str(hers) not in text and "cleo" not in text and "sharing" not in text and "anonym" not in text
    assert {name for name, _, _ in seen.hooks} == {"blend.member_joined", "blend.member_left"}
    for _, payload, to_user in seen.hooks:
        assert to_user in inside | {hers} and str(hers) not in str(payload)


def test_expired_invitations_are_tidied_up(world: dict[str, Any], db: Session) -> None:
    """The invited person's notification goes when their invitation runs out (the foundation's tick step)."""
    made = ok(_invite(world, "cleo", expires_in_hours=1), 201)["invitation"]["id"]
    with h.recorded_signals() as seen:
        tick.run(now=utcnow() + timedelta(hours=2), only="invitations.expire")
    assert [(str(s.invitation_id), s.status) for s in seen.of("invitation_closed")] == [(made, "expired")]
