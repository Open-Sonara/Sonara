"""Sonara Blend (Phase 42): the security review's findings, each shown by what someone could do or learn before it was fixed.

Guests, people who take part without their name, and what modules are sent: what the rest of the Blend tests don't cover
already.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests import blend_helpers as h
from tests import blend_people_helpers as p
from tests.blend_guests_helpers import Visitor, error, link, ok, party
from tests.helpers import complete_setup, login

pytestmark = pytest.mark.integration

BLENDS = "/api/v1/blends"


@pytest.fixture
def place(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """Ana (owner), Adi (administrator) and Ben in a Blend that takes guests; Cleo and Dan have accounts."""
    complete_setup(client)
    people = {n: h.make_user(db, n) for n in ("ana", "adi", "ben", "cleo", "dan")}
    blend = party(db, people["ana"], people["ben"])
    h.join(db, blend, people["adi"], role="administrator")
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {"blend": blend, "url": f"{BLENDS}/{blend.id}", **people, "api": apis}


def _guest_link(place: dict[str, Any], who: str) -> str:
    path = ok(place["api"][who].post(f"{place['url']}/guests", json={}), 201)["path"]
    return str(path.split("#")[1])


def _join(place: dict[str, Any], who: str, *, anonymous: bool) -> dict[str, Any]:
    """``who`` is invited by name by Ana and joins with the API, the way people do."""
    user = place[who]
    ok(place["api"]["ana"].post(f"{place['url']}/invitations", json={"user_id": str(user.id)}), 201)
    choices = p.choices(anonymous=anonymous)
    return ok(place["api"][who].post(f"{place['url']}/join", json={"consent_version": 1, "choices": choices}))  # type: ignore[no-any-return]


# --- guest links close with what their maker may do ---------------------------------------------------------------


def test_a_guest_link_stops_when_its_maker_may_not_make_links_anymore(
    place: dict[str, Any], app: Any, db: Session
) -> None:
    """Attacker: an administrator who made a guest link, and who the owner then no longer lets make links (or whose account
    was turned off). Before the fix the link went on letting guests in: guest links were closed only when their maker
    left, was removed or got another role, never when the Blend's permissions or the account changed."""
    kept = _guest_link(place, "adi")
    other = _guest_link(place, "adi")
    owners = _guest_link(place, "ana")
    ok(place["api"]["ana"].patch(place["url"], json={"settings": {"permissions": {"administrator": {"guest_links": False}}}}))  # fmt: skip
    error(Visitor(app).invitation(kept), 404, "blend_invitation_invalid")
    error(Visitor(app).join(kept), 404, "blend_invitation_invalid")
    ok(Visitor(app).invitation(owners))  # the owner's own still work
    ok(place["api"]["ana"].patch(place["url"], json={"settings": {"permissions": {"administrator": {"guest_links": True}}}}))  # fmt: skip
    ok(Visitor(app).invitation(other))
    place["adi"].is_active = False
    db.commit()
    error(Visitor(app).invitation(other), 404, "blend_invitation_invalid")
    error(Visitor(app).join(other), 404, "blend_invitation_invalid")
    ok(Visitor(app).join(owners), 201)


# --- nothing tells when somebody without a name joined -------------------------------------------------------------


def test_the_id_of_someone_without_a_name_doesnt_tell_when_they_joined(
    place: dict[str, Any], app: Any
) -> None:
    """Attacker: anyone in the Blend (Ana, who invited Cleo by name at a known moment). The list of participants leaves out
    the day someone anonymous joined, and the guests' list should too; but member ids were UUIDv7, which carry the
    millisecond they were made, so ``member_id`` gave the moment back."""
    _join(place, "cleo", anonymous=True)
    listed = ok(place["api"]["ben"].get(f"{place['url']}/members"))["items"]
    hidden = [e for e in listed if e["anonymous"]]
    assert len(hidden) == 1 and hidden[0]["joined_at"] is None
    assert uuid.UUID(hidden[0]["member_id"]).version != 7
    guest = Visitor(app)
    ok(guest.join(_guest_link(place, "ana"), anonymous=True), 201)
    shown = ok(place["api"]["ana"].get(f"{place['url']}/guests"))["guests"]
    assert len(shown) == 1 and shown[0]["anonymous"]
    assert shown[0]["joined_at"] is None
    assert uuid.UUID(shown[0]["member_id"]).version != 7


def test_the_faces_of_a_blend_dont_place_someone_anonymous_among_the_others(
    place: dict[str, Any], db: Session
) -> None:
    """Attacker: anyone in the Blend. The faces on the Blend's page and in the list were in the order people joined, so a
    "Participant" between Ben and Dan had joined between them (whose days the list of participants shows)."""
    _join(place, "cleo", anonymous=True)
    _join(place, "dan", anonymous=False)
    names = [f["name"] for f in ok(place["api"]["dan"].get(place["url"]))["people"]]
    assert names[0] == place["ana"].display_name and names[-1] == "Participant"
    assert names.count("Participant") == 1


# --- a guest can't count what is hidden from them ------------------------------------------------------------------


def test_pages_of_the_playlist_dont_show_where_hidden_tracks_are(app: Any, db: Session) -> None:
    """Attacker: a guest. What the owner's restrictions hide is left out of the playlist, but pages were counted over every
    track: a page of one that came back empty with a ``next`` said that a hidden track stood there, and how many."""
    ana = h.make_user(db, "ana")
    blend = party(db, ana)
    visitor = Visitor(app)
    ok(visitor.join(link(db, blend)), 201)
    loud, two = h.song(db, "Loud", explicit=True), h.song(db, "Two")
    h.snapshot(db, blend, [h.entry(loud), h.entry(two), h.entry(h.song(db, "Louder", explicit=True))])
    ana.restrictions = {"hide_explicit": True}
    db.commit()
    first = ok(visitor.get("/me/tracks?limit=1"))
    assert [t["title"] for t in first["items"]] == ["Two"] and first["next"] is None
    assert ok(visitor.get("/me/tracks?limit=1&after=1")) == {"items": [], "next": None}


# --- what the host sees of a guest without a name -------------------------------------------------------------------


@pytest.mark.xfail(
    strict=True,
    reason="an anonymous guest's first entries mark the playlist out of date at once (guest_page._store); holding that "
    "until the tick, as their ratings are, changes when Blends refresh",
)
def test_the_host_doesnt_see_when_a_guest_without_a_name_enters_music(
    place: dict[str, Any], app: Any, db: Session
) -> None:
    """Attacker: the host, who looks at the Blend's page. The list of guests leaves out whether an anonymous guest entered
    anything, but the playlist is marked out of date ("join") the moment they do, and the page says why it is."""
    guest = Visitor(app)
    ok(guest.join(_guest_link(place, "ana"), anonymous=True), 201)
    place["blend"].dirty_since, place["blend"].dirty_reasons = None, []
    db.commit()
    assert ok(place["api"]["ana"].get(place["url"]))["outdated"] == []
    ok(guest.patch("/me/music", json={"artists": [{"name": "Somebody"}]}))
    assert ok(place["api"]["ana"].get(place["url"]))["outdated"] == []
