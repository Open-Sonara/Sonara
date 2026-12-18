"""Sonara Blend (Phase 42), guests without an account (decisions §8.5): links made by the people who run a Blend, joining
with one, the choices a guest makes, and every way out. What a guest sees and enters is in
``test_blend_guest_page.py``; who gets in at all in ``test_blend_guest_access.py``."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.security import hash_token
from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    Blend,
    BlendConsent,
    BlendFeedback,
    BlendGuest,
    BlendInvitation,
    BlendJob,
    BlendMember,
    ScheduledTask,
)
from sonara.services import scheduling
from sonara.services.blend import access, config, guests, members, naming, period, signals, taste, tick
from sonara.services.blend.taste.document import GuestArtist, GuestInput
from tests import blend_helpers as h
from tests.blend_guests_helpers import Visitor, error, link, ok, party
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

BLENDS = "/api/v1/blends"


@pytest.fixture
def place(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """Ana (owner), Adi (administrator), Ben (participant) and Cleo (anonymous) in a Blend that takes guests."""
    admin = complete_setup(client)
    people = {n: h.make_user(db, n) for n in ("ana", "adi", "ben", "cleo", "dan")}
    blend = party(db, people["ana"], people["ben"])
    h.join(db, blend, people["adi"], role="administrator")
    h.join(db, blend, people["cleo"], anonymous=True)
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {"admin": admin, "blend": blend, "url": f"{BLENDS}/{blend.id}", **people, "api": apis}


def _token(api: ApiClient, url: str, **body: Any) -> str:
    path = ok(api.post(f"{url}/guests", json=body), 201)["path"]
    assert path.startswith("/blend-guest#")
    return str(path.split("#")[1])


# --- links ----------------------------------------------------------------------------------------------------------


def test_links_are_shown_once_and_stored_as_a_hash(place: dict[str, Any], db: Session) -> None:
    api = place["api"]["ana"]
    made = ok(api.post(f"{place['url']}/guests", json={"expires_in_hours": 5, "max_uses": 2}), 201)
    token = made["path"].split("#")[1]
    row = db.scalars(select(BlendInvitation)).one()
    assert len(token) >= 43 and row.token_hash == hash_token(token) and row.for_guests and row.role == "guest"
    assert abs(row.expires_at - utcnow() - timedelta(hours=5)) < timedelta(minutes=1)
    listed = ok(api.get(f"{place['url']}/guests"))
    assert listed["links"] == [made["link"]] and made["link"]["uses"] == 0 and made["link"]["max_uses"] == 2
    assert token not in str(listed) and listed["can_create"] and listed["available"]
    assert listed["limits"] == {"max_guests": 10, "max_days": 30, "default_hours": 168, "max_open_links": 10}
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "blend.guest_link.create")).one()
    assert entry.target_id == str(place["blend"].id) and token not in str(entry.details)


def test_who_makes_links(place: dict[str, Any], db: Session) -> None:
    url, api = f"{place['url']}/guests", place["api"]
    _token(api["adi"], place["url"])
    for name in ("ben", "cleo"):
        error(api[name].post(url, json={}), 403)
        error(api[name].get(url), 403)
    error(api["dan"].get(url), 404)
    error(place["admin"].get(url), 404)  # no server permission opens a Blend
    ok(
        api["ana"].patch(
            place["url"], json={"settings": {"permissions": {"administrator": {"guest_links": False}}}}
        )
    )
    error(api["adi"].post(url, json={}), 403)


def test_links_need_guests_to_be_allowed(place: dict[str, Any], db: Session) -> None:
    api, url = place["api"]["ana"], f"{place['url']}/guests"
    ok(api.patch(place["url"], json={"allow_guests": False}))
    assert error(api.post(url, json={}), 409, "guests_disabled")["details"] == {"by": "blend"}
    assert not ok(api.get(url))["can_create"]
    ok(api.patch(place["url"], json={"allow_guests": True}))
    h.set_settings(db, guests_enabled=False)
    assert error(api.post(url, json={}), 409, "guests_disabled")["details"] == {"by": "server"}
    assert not ok(api.get(url))["available"]


def test_limits_of_links(place: dict[str, Any], db: Session) -> None:
    api, url, blend = place["api"]["ana"], f"{place['url']}/guests", place["blend"]
    h.set_settings(db, guest_max_days=2)
    for hours in (0, 49, 10**9):
        error(api.post(url, json={"expires_in_hours": hours}), 422)
    error(api.post(url, json={"max_uses": 0}), 422)
    error(api.post(url, json={"role": "owner"}), 422)
    made = ok(api.post(url, json={}), 201)["link"]
    assert made["max_uses"] is None
    row = db.scalars(select(BlendInvitation)).one()
    assert row.expires_at <= utcnow() + timedelta(days=2)  # the default never goes past the limit
    blend.expires_at = utcnow() + timedelta(hours=3)
    db.commit()
    assert ok(api.post(url, json={}), 201)
    newest = db.scalars(select(BlendInvitation).order_by(BlendInvitation.id.desc())).first()
    assert newest is not None and newest.expires_at == blend.expires_at
    for _ in range(guests.OPEN_LINKS - 2):
        ok(api.post(url, json={}), 201)
    assert error(api.post(url, json={}), 409, "conflict")["details"]["limit"] == guests.OPEN_LINKS


def test_a_duo_has_no_room_for_guests(db: Session, app: Any) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = party(db, ana, ben, type_="duo")
    api = login(TestClient(app), "ana", h.PASSWORD)
    error(api.post(f"{BLENDS}/{blend.id}/guests", json={}), 409, "conflict")


def test_demo_visitors_make_no_links(place: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services import demo

    monkeypatch.setattr(demo, "is_guest", lambda user: True)
    error(place["api"]["ana"].post(f"{place['url']}/guests", json={}), 403, "demo_restricted")


def test_taking_a_link_back(place: dict[str, Any], app: Any, db: Session) -> None:
    api, url = place["api"]["ana"], place["url"]
    token = _token(api, url)
    visitor = Visitor(app)
    ok(visitor.join(token), 201)
    link_id = ok(api.get(f"{url}/guests"))["links"][0]["id"]
    other = party(db, place["dan"], name="Other")
    error(place["api"]["dan"].delete(f"{BLENDS}/{other.id}/guests/links/{link_id}"), 404)
    error(place["api"]["ben"].delete(f"{url}/guests/links/{link_id}"), 403)
    ok(api.delete(f"{url}/guests/links/{link_id}"), 204)
    error(Visitor(app).join(token), 404, "blend_invitation_invalid")
    error(Visitor(app).invitation(token), 404, "blend_invitation_invalid")
    ok(visitor.get("/me"))  # who is in already stays
    assert ok(api.get(f"{url}/guests"))["links"] == []
    ok(api.delete(f"{url}/guests/links/{link_id}"), 204)  # twice is fine
    assert db.scalar(select(func.count()).where(AuditLog.action == "blend.guest_link.revoke")) == 2


def test_links_go_with_who_made_them(place: dict[str, Any], app: Any, db: Session) -> None:
    """Someone who was removed, or may not make links anymore, could still know the ones they made."""
    blend, mine = place["blend"], _token(place["api"]["adi"], place["url"])
    owners = _token(place["api"]["ana"], place["url"])
    adi = h.member(db, blend, place["adi"])
    adi.role = "curator"
    signals.send(db, blend, "role_changed", member_id=adi.id, before="administrator", after="curator")
    db.commit()
    error(Visitor(app).invitation(mine), 404)
    ok(Visitor(app).invitation(owners))
    adi.role = "administrator"
    signals.send(db, blend, "role_changed", member_id=adi.id, before="curator", after="administrator")
    db.commit()
    again = _token(place["api"]["adi"], place["url"])
    members.erase(db, blend, adi, status="removed")
    signals.send(db, blend, "member_removed", member_id=adi.id, user_id=place["adi"].id, participants=3)
    db.commit()
    error(Visitor(app).invitation(again), 404)
    ok(Visitor(app).invitation(owners))


def test_closed_links_are_forgotten_after_a_month(place: dict[str, Any], db: Session) -> None:
    blend, now = place["blend"], utcnow()
    people_link = BlendInvitation(blend_id=blend.id, role="participant", token_hash=b"p" * 32,
                                  expires_at=now - timedelta(days=90))  # fmt: skip
    old = [BlendInvitation(blend_id=blend.id, role="guest", for_guests=True, token_hash=bytes([n]) * 32,
                           expires_at=now + timedelta(days=ends), revoked_at=now - timedelta(days=gone) if gone else None)
           for n, (ends, gone) in enumerate([(-31, 0), (5, 31), (-29, 0), (5, 2), (5, 0)])]  # fmt: skip
    db.add_all([people_link, *old])
    db.commit()
    assert tick.run(only="guests.links") == {"guests.links": 2}
    left = {row.token_hash[0] for row in db.scalars(select(BlendInvitation))}
    assert left == {2, 3, 4, ord("p")}


# --- joining --------------------------------------------------------------------------------------------------------


def test_joining(place: dict[str, Any], app: Any, db: Session, dispatched: list[Any]) -> None:
    blend, visitor = place["blend"], Visitor(app)
    token = link(db, blend, hours=24)
    seen = ok(visitor.invitation(token))
    assert seen["name"] == "Garden party" and not seen["full"] and seen["consent_version"] == 1
    assert seen["asked"] == {"attribution": True, "compatibility": True} and seen["votes"]
    with h.recorded_signals() as sent:
        body = ok(visitor.join(token, "Gwen", compatibility=False), 201)
    assert sent.names == ["member_joined"] and sent.of("member_joined")[0].participants == 5
    assert body["token"].startswith("sbg_") and len(body["token"]) >= 47
    me = body["me"]
    assert me["blend"]["ref"] == seen["ref"] and me["until"] == seen["until"] and me["name"] == "Gwen"
    assert me["choices"] == {"attribution": True, "compatibility": False, "anonymous": False}
    row = visitor.row(db)
    assert row.token_hash == hash_token(body["token"]) and row.display_name == "Gwen (guest)"
    member = db.get(BlendMember, row.member_id)
    assert member is not None and (member.kind, member.role, member.user_id) == ("guest", "guest", None)
    assert member.consented_at is not None and row.consent_at is not None
    on = {name for name, value in member.sharing.items() if value}
    assert on == {
        "artists",
        "tracks",
        "genres",
        "explicit_preference",
        "attribution",
    }  # nothing that needs an account
    assert db.scalars(select(BlendInvitation)).one().uses == 1
    assert not db.scalars(select(BlendConsent).where(BlendConsent.user_id.is_(None))).all()
    db.refresh(blend)
    asked = {uuid.UUID(m["job_id"]) for _, m in dispatched}
    kinds = set(db.scalars(select(BlendJob.kind).where(BlendJob.id.in_(asked)))) if asked else set()
    assert blend.dirty_since is None and kinds <= {
        "profile",
        "compatibility",
    }  # no playlist: nothing to count yet
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "blend.guest.join")).one()
    assert entry.actor_id is None and entry.ip_address is None and "Gwen" not in str(entry.details)


@pytest.mark.parametrize(
    "change",
    [
        {"agree": False},
        {"agree": "yes"},
        {"agree": None},
        {"choices": {"attribution": True, "compatibility": True}},
        {"choices": {"attribution": 1, "compatibility": True, "anonymous": False}},
        {"choices": {"attribution": True, "compatibility": True, "anonymous": False, "history": True}},
        {"consent_version": "1"},
        {"user_id": str(uuid.uuid4())},
        {"role": "owner"},
    ],
)
def test_nothing_is_agreed_to_by_accident(
    place: dict[str, Any], app: Any, db: Session, change: dict[str, Any]
) -> None:
    token = link(db, place["blend"])
    body = {"token": token, "name": "Gwen", "agree": True, "consent_version": 1,
            "choices": {"attribution": True, "compatibility": True, "anonymous": False}, **change}  # fmt: skip
    error(Visitor(app).post("/join", json=body), 422)
    missing = {k: v for k, v in body.items() if k != "agree"}
    error(Visitor(app).post("/join", json=missing), 422)
    assert not db.scalars(select(BlendGuest)).all()


def test_joining_needs_todays_terms(place: dict[str, Any], app: Any, db: Session) -> None:
    token = link(db, place["blend"])
    place["blend"].consent_version = 2
    db.commit()
    found = error(Visitor(app).join(token), 409, "blend_consent_required")
    assert found["details"] == {"consent_version": 2}
    ok(Visitor(app).join(token, consent_version=2), 201)


def test_a_link_is_used_up(place: dict[str, Any], app: Any, db: Session) -> None:
    token = link(db, place["blend"], max_uses=2)
    for name in ("Gwen", "Gil"):
        ok(Visitor(app).join(token, name), 201)
    error(Visitor(app).join(token, "Gus"), 404, "blend_invitation_invalid")
    error(Visitor(app).invitation(token), 404, "blend_invitation_invalid")


def test_the_server_limits_guests(place: dict[str, Any], app: Any, db: Session) -> None:
    h.set_settings(db, guests_per_blend=1)
    token = link(db, place["blend"])
    ok(Visitor(app).join(token), 201)
    assert ok(Visitor(app).invitation(token))["full"]
    error(Visitor(app).join(token, "Gil"), 409, "blend_full")
    h.set_settings(db, guests_per_blend=10, max_participants=5)
    error(Visitor(app).join(token, "Gil"), 409, "blend_full")
    assert db.scalars(select(BlendInvitation)).one().uses == 1


def test_only_guest_links_let_guests_in(place: dict[str, Any], app: Any, db: Session) -> None:
    db.add(BlendInvitation(blend_id=place["blend"].id, role="participant", token_hash=hash_token("people-link"),
                           expires_at=utcnow() + timedelta(days=1)))  # fmt: skip
    db.commit()
    for token in ("people-link", "nothing", "sbg_nothing"):
        error(Visitor(app).invitation(token), 404, "blend_invitation_invalid")
        error(Visitor(app).join(token), 404, "blend_invitation_invalid")


def test_names(place: dict[str, Any], app: Any, db: Session) -> None:
    token = link(db, place["blend"])
    for bad in ("", "   ", "<script>alert(1)</script>", "\u202e\u200b", "x" * 33, "see https://evil.example", "www.evil.example",
                "mail me@evil.example", "!!!"):  # fmt: skip
        assert "name" in error(Visitor(app).join(token, bad), 422)["details"]["fields"], bad
    one = Visitor(app)
    ok(one.join(token, "  <b>Ana</b>\x07 \u202eSmith (Guest) (guest)  "), 201)
    assert one.row(db).display_name == "Ana Smith (guest)"
    assert ok(one.get("/me"))["name"] == "Ana Smith"
    people = naming.people(db, place["blend"], place["ben"]).present
    assert people[one.member_id(db)].name == "Ana Smith (guest)"  # never to be mistaken for Ana
    listed = ok(place["api"]["ana"].get(f"{place['url']}/guests"))["guests"][0]
    assert (listed["name"], listed["anonymous"], listed["added_music"]) == ("Ana Smith (guest)", False, False)
    assert listed["last_seen_on"] == period.day_of(place["blend"], utcnow()).isoformat()  # the Blend's day


def test_anonymous_guests(place: dict[str, Any], app: Any, db: Session) -> None:
    token, visitor = link(db, place["blend"]), Visitor(app)
    me = ok(visitor.join(token, "Gwen", anonymous=True), 201)["me"]
    assert me["name"] == "" and me["choices"]["anonymous"]
    assert visitor.row(db).display_name == "Guest"  # the name they typed isn't kept
    listed = ok(place["api"]["ana"].get(f"{place['url']}/guests"))["guests"][0]
    assert {k: listed[k] for k in ("name", "color", "anonymous", "last_seen_on", "added_music")} == {
        "name": "Participant", "color": None, "anonymous": True, "last_seen_on": None, "added_music": None}  # fmt: skip
    body = ok(place["api"]["ben"].get(place["url"]))
    assert "Gwen" not in str(body) and body["guests"] == 1


# --- choices --------------------------------------------------------------------------------------------------------


def test_changing_choices(place: dict[str, Any], app: Any, db: Session) -> None:
    visitor = Visitor(app)
    ok(visitor.join(link(db, place["blend"])), 201)
    assert ok(visitor.patch("/me", json={"name": "Gwendolyn"}))["name"] == "Gwendolyn"
    with h.recorded_signals() as sent:
        me = ok(visitor.patch("/me", json={"compatibility": False}))
    assert me["choices"] == {"attribution": True, "compatibility": False, "anonymous": False}
    change = sent.of("consent_changed")[0]
    assert change.lowered == ("compatibility",) and change.actor_id is None
    me = ok(visitor.patch("/me", json={"anonymous": True}))
    assert me["name"] == "" and visitor.row(db).display_name == "Guest"
    assert naming.people(db, place["blend"], place["ben"]).present[visitor.member_id(db)].listed is None
    error(visitor.patch("/me", json={"anonymous": False}), 422)  # the old name is gone: they enter one again
    assert ok(visitor.patch("/me", json={"anonymous": False, "name": "Gus"}))["name"] == "Gus"
    with h.recorded_signals() as sent:
        ok(visitor.patch("/me", json={"name": "Gus", "compatibility": False, "anonymous": False}))
    assert not sent.names  # nothing changed
    for bad in ({"compatibility": "no"}, {"history": True}, {"name": "<i></i>"}):
        error(visitor.patch("/me", json=bad), 422)


def test_choices_decide_what_the_gate_lets_through(
    place: dict[str, Any], app: Any, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    h.guest_taste(monkeypatch)
    blend, visitor = place["blend"], Visitor(app)
    ok(visitor.join(link(db, blend), compatibility=False), 201)
    artist = h.make_artist(db, "Ada")
    row = visitor.row(db)
    row.taste = GuestInput(artists=[GuestArtist(name="Ada", id=artist.id)]).model_dump(mode="json")
    db.commit()
    member_id = row.member_id
    today = utcnow().date()
    assert member_id in taste.for_blend(db, blend, purpose="generation", today=today)
    assert member_id not in taste.for_blend(db, blend, purpose="compatibility", today=today)
    assert member_id not in taste.for_blend(db, blend, purpose="module", today=today)
    ok(visitor.patch("/me", json={"compatibility": True}))
    db.expire_all()
    assert member_id in taste.for_blend(db, blend, purpose="compatibility", today=today)
    assert member_id not in taste.for_blend(db, blend, purpose="module", today=today)


# --- ways out -------------------------------------------------------------------------------------------------------


def _with_music(db: Session, visitor: Visitor, blend: Blend) -> uuid.UUID:
    """A guest who entered something and voted."""
    row = visitor.row(db)
    row.taste = GuestInput(artists=[GuestArtist(name="Ada")]).model_dump(mode="json")
    db.add(BlendFeedback(blend_id=blend.id, member_id=row.member_id, recording_key=f"t:{uuid.uuid4()}", aspect="reaction",
                         value="love"))  # fmt: skip
    db.commit()
    return row.member_id


def _nothing_left(db: Session, member_id: uuid.UUID, status: str) -> None:
    db.expire_all()
    member = db.get(BlendMember, member_id)
    assert member is not None and member.status == status and not member.sharing
    assert db.get(BlendGuest, member_id) is None
    assert not db.scalars(select(BlendFeedback).where(BlendFeedback.member_id == member_id)).all()


def test_delete_me(place: dict[str, Any], app: Any, db: Session) -> None:
    blend, visitor = place["blend"], Visitor(app)
    ok(visitor.join(link(db, blend)), 201)
    member_id = _with_music(db, visitor, blend)
    with h.recorded_signals() as sent:
        ok(visitor.delete("/me"), 204)
    assert sent.names == ["member_left"] and sent.of("member_left")[0].user_id is None
    _nothing_left(db, member_id, "left")
    db.refresh(blend)
    assert "leave" in blend.dirty_reasons
    error(visitor.get("/me"), 401, "unauthenticated")
    error(visitor.delete("/me"), 401, "unauthenticated")


def test_leaving_without_having_entered_anything_changes_no_playlist(
    place: dict[str, Any], app: Any, db: Session
) -> None:
    visitor = Visitor(app)
    ok(visitor.join(link(db, place["blend"])), 201)
    ok(visitor.delete("/me"), 204)
    db.refresh(place["blend"])
    assert not place["blend"].dirty_reasons


@pytest.mark.parametrize("state", ["blend off", "guests off", "archived", "expired", "over"])
def test_delete_me_always_works(place: dict[str, Any], app: Any, db: Session, state: str) -> None:
    """Taking it back must not depend on a switch somebody else has."""
    blend, visitor = place["blend"], Visitor(app)
    ok(visitor.join(link(db, blend)), 201)
    member_id = _with_music(db, visitor, blend)
    if state == "blend off":
        h.set_settings(db, enabled=False)
    elif state == "guests off":
        h.set_settings(db, guests_enabled=False)
    elif state in ("archived", "expired"):
        blend.status = state
    else:
        visitor.row(db).expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert visitor.get("/me").status_code in (401, 409)
    ok(visitor.delete("/me"), 204)
    _nothing_left(db, member_id, "left")


def test_removing_a_guest(place: dict[str, Any], app: Any, db: Session) -> None:
    blend, url, visitor, other = place["blend"], place["url"], Visitor(app), Visitor(app)
    token = link(db, blend)
    ok(visitor.join(token), 201)
    ok(other.join(token, "Gil"), 201)
    member_id = _with_music(db, visitor, blend)
    error(place["api"]["ben"].delete(f"{url}/guests/{member_id}"), 403)
    error(place["api"]["dan"].delete(f"{url}/guests/{member_id}"), 404)
    ben = h.member(db, blend, place["ben"])
    error(place["api"]["ana"].delete(f"{url}/guests/{ben.id}"), 404)  # only guests
    with h.recorded_signals() as sent:
        ok(place["api"]["adi"].delete(f"{url}/guests/{member_id}"), 204)
    assert sent.names == ["member_removed"] and sent.of("member_removed")[0].actor_id == place["adi"].id
    _nothing_left(db, member_id, "removed")
    error(visitor.get("/me"), 401)
    ok(other.get("/me"))
    error(place["api"]["adi"].delete(f"{url}/guests/{member_id}"), 404)
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "blend.guest.remove")).one()
    assert "Gwen" not in str(entry.details) and str(member_id) not in str(entry.details)


def test_revoke_is_for_guests_only(place: dict[str, Any], db: Session) -> None:
    with pytest.raises(ValueError, match="guest"):
        guests.revoke(db, place["blend"], h.member(db, place["blend"], place["ben"]))


def test_turning_guests_off_for_a_blend_ends_them(place: dict[str, Any], app: Any, db: Session) -> None:
    blend, visitor = place["blend"], Visitor(app)
    token = link(db, blend)
    ok(visitor.join(token), 201)
    member_id = _with_music(db, visitor, blend)
    ok(place["api"]["ana"].patch(place["url"], json={"name": "Garden"}))
    ok(visitor.get("/me"))
    ok(place["api"]["ana"].patch(place["url"], json={"allow_guests": False}))
    _nothing_left(db, member_id, "removed")
    ok(place["api"]["ana"].patch(place["url"], json={"allow_guests": True}))
    error(visitor.get("/me"), 401)
    error(Visitor(app).invitation(token), 404)  # an old link doesn't come back to life


def test_turning_guests_off_for_the_server_deletes_nothing(
    place: dict[str, Any], app: Any, db: Session
) -> None:
    visitor = Visitor(app)
    ok(visitor.join(link(db, place["blend"])), 201)
    h.set_settings(db, guests_enabled=False)
    error(visitor.get("/me"), 409, "guests_disabled")
    h.set_settings(db, guests_enabled=True)
    ok(visitor.get("/me"))


def test_expired_guests_are_deleted_also_while_blend_is_off(
    place: dict[str, Any], app: Any, db: Session
) -> None:
    blend, visitor, other = place["blend"], Visitor(app), Visitor(app)
    ok(visitor.join(link(db, blend, hours=1)), 201)
    ok(other.join(link(db, blend, hours=48), "Gil"), 201)
    member_id = _with_music(db, visitor, blend)
    h.set_settings(db, enabled=False)
    scheduling.ensure_system_schedules(db)  # the tick keeps its schedule while Blend is off
    schedule = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == "blend.tick"))
    assert schedule is not None and schedule.enabled
    assert tick.run(now=utcnow() + timedelta(hours=2))["guests.expire"] == 1
    _nothing_left(db, member_id, "left")
    assert other.row(db).display_name == "Gil (guest)"
    assert access.member_ids(db, blend.id)[-1] == other.member_id(db)


def test_an_expired_blend_ends_its_guests_with_it(place: dict[str, Any], app: Any, db: Session) -> None:
    blend, visitor = place["blend"], Visitor(app)
    token = link(db, blend, hours=100)
    blend.expires_at = utcnow() + timedelta(hours=2)
    db.commit()
    body = ok(visitor.join(token), 201)
    assert visitor.row(db).expires_at == blend.expires_at
    assert datetime.fromisoformat(body["me"]["until"]) == blend.expires_at


def test_settings_of_the_blend_are_read_when_asked(place: dict[str, Any], app: Any, db: Session) -> None:
    visitor = Visitor(app)
    assert ok(visitor.join(link(db, place["blend"])), 201)["me"]["can_vote"]
    ok(
        place["api"]["ana"].patch(
            place["url"], json={"settings": {"permissions": {"guest": {"vote": False}}}}
        )
    )
    assert not ok(visitor.get("/me"))["can_vote"]
    assert not config.load(db.get(Blend, place["blend"].id, populate_existing=True)).permissions.guest.vote
