"""Sonara Blend (Phase 42): the security review's findings, each shown by what someone could do or learn before it was fixed.

Guests, people who take part without their name, and what modules are sent: what the rest of the Blend tests don't cover
already.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests import blend_helpers as h
from tests.blend_guests_helpers import Visitor, error, ok, party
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
