"""Statistics cards on other websites (``services/insights/embeds.py``, ``/public/insights/embeds/{token}.…``)."""

from __future__ import annotations

import io
import json
import re
from datetime import timedelta
from typing import Any
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, User, WidgetToken
from sonara.services import now_playing, widgets
from sonara.services.insights import embeds
from sonara.services.insights.card_content import CardAsk
from tests import insights_helpers as h
from tests.helpers import complete_setup, login
from tests.insights_sharing_helpers import NOW, allow, hide, world

pytestmark = pytest.mark.integration

URL = "/api/v1/public/insights/embeds"
MINE = "/api/v1/insights/embeds"
QUARTER = {"from": "2026-01-01", "to": "2026-03-31"}
FORMATS = ("svg", "png", "html", "js", "json")


def options(db: Session, user: User, kind: str = "top_tracks", **more: Any) -> embeds.Options:
    how = {"design": None, "delay_days": 1, "show_name": False, **more}
    return embeds.read_options(
        db, user, card=CardAsk.model_validate({"kind": kind, "period": QUARTER}), **how
    )


def make(db: Session, user: User, kind: str = "top_tracks", **more: Any) -> tuple[WidgetToken, str]:
    given = {k: more.pop(k) for k in ("design", "delay_days", "show_name") if k in more}
    row = embeds.create(db, user, options(db, user, kind, **given), **more)
    db.commit()
    token = widgets.token_of(row)
    assert token is not None
    return row, token


def _read(svg: bytes) -> ElementTree.Element:
    return ElementTree.fromstring(svg)  # noqa: S314 - made by this test


def test_formats(db: Session, client: TestClient) -> None:
    w = world(db)
    allow(db)
    _, token = make(db, w.ana, design="daylight")
    seen = {form: client.get(f"{URL}/{token}.{form}") for form in FORMATS}
    for form, kind in zip(FORMATS, ("image/svg+xml", "image/png", "text/html", "text/javascript", "application/json"),
                          strict=True):  # fmt: skip
        answer = seen[form]
        assert answer.status_code == 200, (form, answer.text)
        assert answer.headers["content-type"].split(";")[0] == kind
        assert answer.headers["cache-control"] == "no-store"
        assert answer.headers["referrer-policy"] == "no-referrer"
        assert (
            "noindex" in answer.headers["x-robots-tag"]
            and answer.headers["x-content-type-options"] == "nosniff"
        )
    assert _read(seen["svg"].content).tag.endswith("svg")
    assert Image.open(io.BytesIO(seen["png"].content)).size == (1080, 1080)
    assert f'<img src="{token}.svg"' in seen["html"].text and "<script" not in seen["html"].text
    # the script finds its frame beside itself, so it needs no address of this server
    assert 's.src.replace(/\\.js([?#].*)?$/,".html")' in seen["js"].text and "/api/v1" not in seen["js"].text
    card = seen["json"].json()
    assert [(e["title"], e["value"]) for e in card["content"]["entries"]][:2] == [("Alpha 1", "30 plays"), ("Beta 1", "20 plays")]  # fmt: skip
    assert card["name"] is None and card["message"] is None and card["design"]["format"] == "square"
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", seen["json"].text) and "Secret" not in seen["json"].text
    assert client.get(f"{URL}/{token}.gif").status_code in (404, 422)


def test_kinds_are_apart(db: Session, client: TestClient) -> None:
    """A token opens what it was made for and nothing else, also with the other's prefix."""
    w = world(db)
    allow(db)
    card, token = make(db, w.ana)
    playing, other = widgets.create(db, w.ana, name="Now", options={}, allowed_domains=[])
    db.commit()
    assert client.get(f"/api/v1/public/widgets/{other}.json").status_code == 200
    assert client.get(f"/api/v1/public/widgets/{token}.json").status_code == 404
    assert client.get(f"{URL}/{other}.json").status_code == 404
    playing.token_hash, card.token_hash = card.token_hash, b"x" * 32
    db.commit()
    assert client.get(f"{URL}/{token}.json").status_code == 404
    with pytest.raises(NotFound):
        widgets.resolve(db, "wgt_" + token.removeprefix("ins_"))
    # each has its own list
    assert [r.id for r in embeds.listing(db, w.ana)] == [card.id]
    assert [r.id for r in widgets.list_for(db, w.ana)] == [playing.id]
    with pytest.raises(NotFound):
        widgets.own(db, w.ana, card.id)
    with pytest.raises(NotFound):
        embeds.get(db, w.ana, playing.id)


def test_an_expired_now_playing_widget_shows_nothing(db: Session) -> None:
    w = world(db, plays=False)
    row, token = widgets.create(db, w.ana, name="Now", options={}, allowed_domains=[])
    assert widgets.resolve(db, token).id == row.id
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.flush()
    with pytest.raises(NotFound):
        widgets.resolve(db, token)


def test_taken_away_and_turned_off(db: Session, client: TestClient) -> None:
    w = world(db)
    allow(db)
    row, token = make(db, w.ana)

    def codes() -> set[int]:
        return {client.get(f"{URL}/{token}.{form}").status_code for form in FORMATS}

    assert codes() == {200}
    h.set_settings(db, public_sharing=False)
    assert codes() == {404}
    with pytest.raises(Forbidden):
        embeds.create(db, w.ana, options(db, w.ana))
    h.set_settings(db, public_sharing=True)
    h.set_preferences(db, w.ana, enabled=False)
    assert codes() == {404}
    h.set_preferences(db, w.ana, enabled=True)
    assert codes() == {200}
    embeds.revoke(db, w.ana, row.id)
    db.commit()
    assert codes() == {404}
    with pytest.raises(Conflict):
        embeds.update_embed(db, w.ana, row.id, changes={"name": "x"})
    assert embeds.revoke(db, w.ana, row.id) is None
    db.commit()
    assert embeds.listing(db, w.ana) == []


def test_expired(db: Session) -> None:
    w = world(db)
    allow(db)
    until = utcnow() + timedelta(days=2)
    row, token = make(db, w.ana, expires_at=until)
    assert embeds.data(db, token, now=until - timedelta(seconds=1))[1]["content"] is not None
    with pytest.raises(NotFound):
        embeds.data(db, token, now=until)
    embeds.update_embed(db, w.ana, row.id, changes={"expires_at": None})  # until it is taken away
    assert embeds.data(db, token, now=until)[0].id == row.id
    with pytest.raises(ValidationFailed):
        embeds.update_embed(db, w.ana, row.id, changes={"expires_at": utcnow()})


def test_domains(db: Session, client: TestClient) -> None:
    w = world(db)
    allow(db)
    _, anywhere = make(db, w.ana)
    _, token = make(db, w.ana, allowed_domains=["https://Blog.example.org/", "*.friends.example"])
    page = client.get(f"{URL}/{token}.html").headers["content-security-policy"]
    assert "frame-ancestors 'self' https://blog.example.org https://*.friends.example" in page
    assert page.startswith("default-src 'none'") and "script-src" not in page
    assert "frame-ancestors *" in client.get(f"{URL}/{anywhere}.html").headers["content-security-policy"]

    def allowed(origin: str, of: str = token) -> str | None:
        found = client.get(f"{URL}/{of}.json", headers={"Origin": origin})
        return found.headers.get("access-control-allow-origin")

    assert allowed("https://blog.example.org") == "https://blog.example.org"
    assert allowed("https://a.friends.example") == "https://a.friends.example"
    assert (
        allowed("https://evil.example") is None and allowed("https://blog.example.org.evil.example") is None
    )
    assert allowed("https://evil.example", anywhere) == "*"
    with pytest.raises(ValidationFailed):
        make(db, w.ana, allowed_domains=["not a domain; script-src *"])


def test_markup_is_text(db: Session, client: TestClient) -> None:
    """A title that is markup is read as the words it is, in every format."""
    ana = h.make_user(db, "ana")
    allow(db)
    evil = "</text></title><script>alert(1)</script>"
    track = h.song(db, evil, artist='"onload="alert(2)')
    h.days(db, ana, {utcnow().date() - timedelta(days=n): 1 for n in range(3, 33)}, track=track)
    ask = CardAsk.model_validate({"kind": "favorite_track", "period": {"preset": "last_90"}})
    asked = embeds.read_options(db, ana, card=ask, design=None, delay_days=1, show_name=True)
    ana.display_name = "<b>Ana</b>"
    row = embeds.create(db, ana, asked, name="<i>")
    db.commit()
    token = widgets.token_of(row)
    svg = client.get(f"{URL}/{token}.svg")
    root = _read(svg.content)  # well-formed, so nothing got out of its place
    assert not [e for e in root.iter() if e.tag.endswith("script")]
    assert svg.headers["content-security-policy"].startswith("default-src 'none'")
    page = client.get(f"{URL}/{token}.html").text
    assert "<script" not in page and "&lt;script&gt;" in page and '"onload="' not in page
    assert "alert" not in client.get(f"{URL}/{token}.js").text
    assert client.get(f"{URL}/{token}.json").json()["content"]["lead"]["title"] == evil
    code = embeds.out(db, ana, row, api_base="/api/v1")["code"]
    assert "alert" not in json.dumps(code) and "<i>" not in json.dumps(code)


def test_nothing_to_show(db: Session, client: TestClient) -> None:
    """Too little to show is said on the page; there is no picture of it."""
    ana = h.make_user(db, "ana")
    allow(db)
    h.days(db, ana, {utcnow().date() - timedelta(days=3): 5})
    ask = CardAsk.model_validate({"kind": "top_tracks", "period": {"preset": "last_30"}})
    asked = embeds.read_options(db, ana, card=ask, design=None, delay_days=1, show_name=False)
    looked = embeds.preview(db, ana, asked)
    assert looked["card"]["content"] is None and "20 plays" in looked["problems"][0]
    row = embeds.create(db, ana, asked)
    db.commit()
    token = widgets.token_of(row)
    assert "enough to show" in client.get(f"{URL}/{token}.html").text
    data = client.get(f"{URL}/{token}.json").json()
    assert data["content"] is None and data["through"] is None and "20" not in data["message"]
    assert client.get(f"{URL}/{token}.svg").status_code == 404


def test_follows_privacy(db: Session) -> None:
    w = world(db, hiding=False)
    allow(db)
    _, token = make(db, w.ana, "top_artists")

    def names() -> list[str]:
        return [e["title"] for e in embeds.data(db, token, now=NOW)[1]["content"]["entries"]]

    assert "Secret" in names()
    hide(db, w)
    assert names() == ["Alpha", "Beta", "Gamma"]


def test_another_persons_embed(db: Session) -> None:
    w = world(db)
    allow(db)
    row, _ = make(db, w.ana)
    for call in (
        lambda: embeds.get(db, w.twin, row.id),
        lambda: embeds.revoke(db, w.twin, row.id),
        lambda: embeds.update_embed(db, w.twin, row.id, changes={"name": "x"}),
    ):
        with pytest.raises(NotFound):
            call()
    assert embeds.listing(db, w.twin) == []


def test_what_cannot_be_embedded(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    w = world(db)
    allow(db)
    for wrong in ({"kind": "top_tracks", "hide": False}, {"kind": "top_tracks", "period": {"spec": "year:2026"}},
                  {"kind": "blend", "subject_id": str(w.ana.id)}, {"kind": "achievement", "subject_id": str(w.ana.id)}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            embeds.read_options(db, w.ana, card=CardAsk.model_validate(wrong), design=None, delay_days=1, show_name=False)  # fmt: skip
    monkeypatch.setattr(embeds, "MAX_EMBEDS", 1)
    widgets.create(db, w.ana, name="Now", options={}, allowed_domains=[])  # those have a limit of their own
    make(db, w.ana)
    with pytest.raises(Conflict) as full:
        make(db, w.ana)
    assert full.value.details == {"reason": "limit"}


def test_audit(db: Session) -> None:
    w = world(db)
    allow(db)
    row, token = make(db, w.ana, name="My blog", allowed_domains=["blog.example.org"])
    embeds.revoke(db, w.ana, row.id)
    db.commit()
    entries = db.scalars(
        select(AuditLog).where(AuditLog.target_type == "widget").order_by(AuditLog.created_at)
    ).all()
    assert [e.action for e in entries] == ["insights.embed.create", "insights.embed.revoke"]
    said = json.dumps([e.details for e in entries])
    assert not any(secret in said for secret in (token, "My blog", "blog.example.org"))


def test_in_the_api(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    w = world(db)
    allow(db)
    now_playing.profile(db, w.ana.id)
    db.commit()
    api = login(TestClient(app), "ana", h.PASSWORD)
    asked = {"card": {"kind": "top_tracks", "period": QUARTER}, "show_name": True}
    seen = api.post(f"{MINE}/preview", json=asked).json()
    assert seen["problems"] == [] and seen["card"]["name"] == w.ana.display_name
    made = api.post(MINE, json={"name": "Blog", "options": asked, "allowed_domains": ["blog.example.org"]})
    assert made.status_code == 201, made.text
    body = made.json()
    assert body["state"] == "active" and body["options"]["show_name"] and body["last_used_on"] is None
    for key in ("svg", "png", "page", "json"):
        assert client.get(body["code"][key]).status_code == 200, key
    assert body["code"]["iframe"].startswith("<iframe src=") and body["code"]["svg"] in body["code"]["markdown"].replace(".png", ".svg")  # fmt: skip
    changed = api.patch(f"{MINE}/{body['id']}", json={"options": {**asked, "show_name": False}}).json()
    assert not changed["options"]["show_name"] and changed["name"] == "Blog" and changed["allowed_domains"] == ["blog.example.org"]  # fmt: skip
    assert client.get(body["code"]["json"]).json()["name"] is None
    (listed,) = api.get(MINE).json()["items"]
    assert listed["last_used_on"] is not None and listed["code"] == body["code"]
    assert api.delete(f"{MINE}/{body['id']}").json()["state"] == "revoked"
    assert client.get(body["code"]["json"]).status_code == 404
    assert api.delete(f"{MINE}/{body['id']}").json() is None
    assert api.get("/api/v1/me/widgets").json().get("items", []) == []
