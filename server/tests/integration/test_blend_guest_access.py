"""Sonara Blend (Phase 42): who gets into ``/public/blends``, the only routes of Blend without a sign-in, and what a guest's
token doesn't open.

The first tests walk over **every** route under that prefix the app has, so a route added later is held to the same: no
answer without a valid token, while anything is turned off, during maintenance, or in a Blend that ended.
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
from sonara.models import BlendFeedback, BlendMember
from sonara.services import maintenance
from sonara.services.settings import MaintenanceSettings, put_group
from tests import blend_helpers as h
from tests.blend_guests_helpers import PUBLIC, Visitor, artwork, error, link, ok, party
from tests.helpers import complete_setup, login

pytestmark = pytest.mark.integration

# A body each route accepts, so nothing is refused only because of its shape.
BODIES: dict[tuple[str, str], Any] = {
    ("POST", "/invitation"): {"token": "x"},
    ("POST", "/join"): {"token": "x", "name": "Gwen", "agree": True, "consent_version": 1,
                        "choices": {"attribution": True, "compatibility": True, "anonymous": False}},
    ("PATCH", "/me"): {"name": "Gus"},
    ("PATCH", "/me/music"): {"artists": [{"name": "Ada"}]},
    ("POST", "/me/music/import"): {"text": "Ada - One"},
    ("PUT", "/me/ratings"): {"ref": "x", "rating": 5},
    ("PUT", "/me/votes"): {"ref": "x", "vote": "approve"},
}  # fmt: skip
WITH_LINK = {("POST", "/invitation"), ("POST", "/join")}
LEAVE = ("DELETE", "/me")


def _routes(app: Any) -> list[tuple[str, str]]:
    found = [
        (method.upper(), path.removeprefix(PUBLIC))
        for path, methods in app.openapi()["paths"].items()
        if path.startswith(f"{PUBLIC}/")
        for method in methods
    ]
    assert len(found) >= 12 and {*WITH_LINK, LEAVE} <= set(found)
    unknown = [r for r in found if r[0] not in ("GET", "DELETE") and r not in BODIES]
    assert not unknown, f"add a body for {unknown}, so these tests cover it"
    return found


@pytest.fixture
def place(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    complete_setup(client)
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = party(db, ana, ben)
    token = link(db, blend)
    visitor = Visitor(app)
    ok(visitor.join(token), 201)
    return {"ana": ana, "ben": ben, "blend": blend, "link": token, "visitor": visitor}


def _ask(place: dict[str, Any], route: tuple[str, str], token: str | None) -> Any:
    method, path = route
    body = BODIES.get(route)
    if route in WITH_LINK:
        body = {**body, "token": place["link"]}
    headers = {"X-Blend-Guest": token} if token is not None else {}
    return place["visitor"].client.request(method, f"{PUBLIC}{path}", headers=headers, json=body)


def _every(
    place: dict[str, Any], app: Any, status: int, code: str, *, links_too: bool, but: tuple[Any, ...] = ()
) -> None:
    from sonara.core.redis import get_redis

    get_redis().flushall()  # the walks of one test together are more than an address may ask
    for route in _routes(app):
        if route in but or (route in WITH_LINK and not links_too):
            continue
        response = _ask(place, route, place["visitor"].token)
        assert response.status_code == status, f"{route}: {response.status_code} {response.text}"
        assert response.json()["error"]["code"] == code, route


def test_no_route_without_a_valid_token(place: dict[str, Any], app: Any, db: Session) -> None:
    other = h.guest(db, party(db, place["ben"], name="Other"), "Gil")
    gone = h.guest(db, place["blend"], "Gone", expires_in=timedelta(seconds=-1))
    revoked = h.guest(db, place["blend"], "Revoked")
    from sonara.models import BlendGuest

    row = db.get(BlendGuest, revoked.id)
    assert row is not None
    row.revoked_at = utcnow()
    db.commit()
    messages = set()
    for token in (None, "", "sbg_", "sbg_unknown", place["link"], place["visitor"].token[4:], f"sbg_test-{gone.id}",
                  f"sbg_test-{revoked.id}", "sbg_" + "x" * 5000, f"Bearer {place['visitor'].token}"):  # fmt: skip
        for route in _routes(app):
            if route in WITH_LINK or (route == LEAVE and token and token.startswith("sbg_test-")):
                continue
            response = _ask(place, route, token)
            assert response.status_code == 401, f"{route} {token and token[:20]}: {response.text}"
            messages.add(response.json()["error"]["message"])
    assert len(messages) == 1  # nobody learns whether a token ever existed
    # someone else's token opens their own Blend only
    assert ok(_ask(place, ("GET", "/me"), f"sbg_test-{other.id}"))["blend"]["name"] == "Other"


def test_no_route_while_something_is_off(place: dict[str, Any], app: Any, db: Session) -> None:
    h.set_settings(db, enabled=False)
    _every(place, app, 409, "blends_disabled", links_too=True, but=(LEAVE,))
    h.set_settings(db, enabled=True, guests_enabled=False)
    _every(place, app, 409, "guests_disabled", links_too=True, but=(LEAVE,))
    h.set_settings(db, guests_enabled=True)
    place["blend"].allow_guests = False  # not through the settings: those also remove the guests
    db.commit()
    _every(place, app, 409, "guests_disabled", links_too=True, but=(LEAVE,))


@pytest.mark.parametrize("status", ["archived", "expired"])
def test_no_route_in_a_blend_that_ended(place: dict[str, Any], app: Any, db: Session, status: str) -> None:
    place["blend"].status = status
    db.commit()
    _every(place, app, 409, "blend_archived", links_too=True, but=(LEAVE,))


def test_a_blend_past_its_date_is_over_before_the_tick_says_so(
    place: dict[str, Any], app: Any, db: Session
) -> None:
    place["blend"].expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    _every(place, app, 409, "blend_archived", links_too=True, but=(LEAVE,))


def test_no_route_without_an_owner(place: dict[str, Any], app: Any, db: Session) -> None:
    h.deactivate(db, place["ana"])
    _every(place, app, 409, "guests_disabled", links_too=True, but=(LEAVE,))


def test_no_route_during_maintenance(place: dict[str, Any], app: Any, db: Session) -> None:
    put_group(db, "maintenance", MaintenanceSettings(maintenance_mode=True, message="Moving disks."))
    db.commit()
    maintenance.invalidate()
    try:
        _every(place, app, 503, "maintenance", links_too=True)
    finally:
        maintenance.invalidate()


def test_a_paused_blend_still_takes_guests(place: dict[str, Any], db: Session) -> None:
    place["blend"].status = "paused"
    db.commit()
    ok(place["visitor"].get("/me"))


def test_an_unknown_token_gets_the_same_answer_everywhere(place: dict[str, Any], app: Any) -> None:
    links = [error(Visitor(app).invitation(t), 404) for t in ("a", "b" * 200)]
    assert len({e["message"] for e in links}) == 1
    error(Visitor(app).invitation("c" * 201), 422)


# --- what a guest's token doesn't open ----------------------------------------------------------------------------------


def test_a_guest_reaches_nothing_else(place: dict[str, Any], app: Any, db: Session) -> None:
    """Every other GET route of the server, with the token wherever a client could put it: it opens nothing that isn't open
    to everybody, and the music least of all."""
    from sonara.core.redis import get_redis

    song = h.song(db, "One", file=True)
    visitor, blend = place["visitor"], place["blend"]
    client = TestClient(app)
    token = visitor.token
    with_token = {"X-Blend-Guest": token, "Authorization": f"Bearer {token}", "X-Api-Key": token,
                  "Cookie": f"sonara_session={token}"}  # fmt: skip
    checked = 0
    for path, methods in app.openapi()["paths"].items():
        if "get" not in methods or path.startswith(PUBLIC):
            continue
        real = path.replace("{blend_id}", str(blend.id)).replace("{track_id}", str(song.id))
        while "{" in real:
            real = real[: real.index("{")] + str(uuid.uuid4()) + real[real.index("}") + 1 :]
        if checked % 40 == 0:
            get_redis().flushall()
        without = client.get(real).status_code
        answer = client.get(real, headers=with_token).status_code
        assert answer in (without, 401), f"{path}: {answer} instead of {without}"
        checked += 1
    assert checked > 400
    for path in (f"/api/v1/blends/{blend.id}", f"/api/v1/tracks/{song.id}", f"/api/v1/tracks/{song.id}/stream",
                 "/api/v1/search?q=one", "/api/v1/artists", f"/api/v1/artwork/{uuid.uuid4()}"):  # fmt: skip
        for name, value in with_token.items():
            assert client.get(path, headers={name: value}).status_code == 401, f"{path} {name}"


def test_only_signed_covers_open(place: dict[str, Any], app: Any, db: Session) -> None:
    art = artwork(db)
    for sig in ("", "x", (place["visitor"].token or "")[:64]):
        assert TestClient(app).get(f"/api/v1/public/artwork/{art.id}?sig={sig}").status_code == 404
    assert TestClient(app).get(f"/api/v1/public/artwork/{art.id}").status_code == 422


def test_an_account_doesnt_count_as_a_guest(place: dict[str, Any], app: Any, db: Session) -> None:
    """A signed-in owner has no business here, and their session changes nothing about a guest's answers."""
    api = login(TestClient(app), "ana", h.PASSWORD)
    assert api.get(f"{PUBLIC}/me").status_code == 401
    mine = ok(api.get(f"{PUBLIC}/me", headers={"X-Blend-Guest": place["visitor"].token}))
    assert mine == ok(place["visitor"].get("/me"))


def test_one_guest_cant_use_what_another_was_shown(place: dict[str, Any], app: Any, db: Session) -> None:
    blend, first, second = place["blend"], place["visitor"], Visitor(app)
    ok(second.join(place["link"], "Gil"), 201)
    h.snapshot(db, blend, [h.entry(h.song(db, "One"))])
    mine = ok(first.get("/me/tracks"))["items"][0]
    theirs = ok(second.get("/me/tracks"))["items"][0]
    assert mine["title"] == theirs["title"] and mine["ref"] != theirs["ref"]
    assert mine["artists"][0]["ref"] != theirs["artists"][0]["ref"]
    error(second.put("/me/ratings", json={"ref": mine["ref"], "rating": 5}), 404)
    ok(first.put("/me/ratings", json={"ref": mine["ref"], "rating": 5}), 204)
    votes = db.scalars(select(BlendFeedback)).all()
    assert [v.member_id for v in votes] == [first.member_id(db)]


# --- limits ---------------------------------------------------------------------------------------------------------


def test_addresses_and_guests_are_limited(place: dict[str, Any], app: Any, db: Session) -> None:
    visitor = place["visitor"]
    codes = [visitor.get("/me").status_code for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429
    other = Visitor(app)
    ok(other.join(place["link"], "Gil"), 201)
    ok(other.get("/me"))  # the limit of one guest isn't another's
    codes = [Visitor(app, "sbg_guess").get("/me").status_code for _ in range(240)]
    assert codes[0] == 401 and codes[-1] == 429  # nor can tokens be tried out
    error(other.get("/me"), 429, "rate_limited")


def test_links_cant_be_tried_out(place: dict[str, Any], app: Any) -> None:
    codes = [Visitor(app).invitation(f"guess-{n}").status_code for n in range(31)]
    assert codes[0] == 404 and codes[-1] == 429
    error(Visitor(app).join(place["link"]), 429, "rate_limited")


def test_large_bodies_are_not_read(place: dict[str, Any], app: Any) -> None:
    visitor = place["visitor"]
    error(visitor.post("/me/music/import", json={"text": "x" * 1_100_000}), 413, "payload_too_large")

    def endless() -> Any:  # without a Content-Length
        for _ in range(40):
            yield b"x" * 65_536

    response = visitor.post(
        "/me/music/import", content=endless(), headers={"Content-Type": "application/json"}
    )
    error(response, 413, "payload_too_large")
    error(visitor.post("/me/music/import", json={"text": "x" * 250_001}), 422)
    error(
        visitor.post("/me/music/import", content=b"not json", headers={"Content-Type": "application/json"}),
        422,
    )


def test_answers_are_never_stored_by_caches(place: dict[str, Any]) -> None:
    assert place["visitor"].get("/me").headers["cache-control"] == "no-store"
    assert place["visitor"].get("/me", headers={"X-Blend-Guest": "x"}).headers["cache-control"] == "no-store"


def test_a_member_who_is_a_guest_is_not_an_account(place: dict[str, Any], db: Session) -> None:
    member = db.get(BlendMember, place["visitor"].member_id(db))
    assert member is not None and member.user_id is None
    from sonara.services.blend import access

    assert access.user_ids(db, place["blend"].id) == [
        place["ana"].id,
        place["ben"].id,
    ]  # events go to these only
