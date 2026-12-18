"""The workflow action "Make a statistics card" (Phase 43, decisions §16): a card of the workflow's owner, kept in their
Insights and nowhere else; what it says when there is nothing to show."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import InsightsAchievement, InsightsCard, Notification, User
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import action_graph, dry_run, make_user, one_action

pytestmark = pytest.mark.integration

CARD = "action.insights.card"
Person = tuple[ApiClient, User]


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def ana(admin: ApiClient, client: TestClient, db: Session) -> Person:
    """She played one song 30 times and another 20 times in the last days. Neither has a genre."""
    api, _ = make_user(admin, client, "ana")
    me = db.scalars(select(User).where(User.username == "ana")).one()
    for n, (title, artist, plays) in enumerate((("Alpha", "One", 30), ("Beta", "Two", 20))):
        day = utcnow().date() - timedelta(days=3 + n)
        h.days(db, me, {day: plays}, track=h.song(db, title, artist=artist))
    return api, me


def cards(db: Session) -> list[InsightsCard]:
    db.expire_all()
    return list(db.scalars(select(InsightsCard).order_by(InsightsCard.created_at)))


def test_a_card_for_the_workflows_owner(
    admin: ApiClient, ana: Person, dispatched: list[Any], db: Session
) -> None:
    api, me = ana
    assert CARD in {n["type"] for n in api.get("/api/v1/flow/nodes").json()["nodes"]}
    step = one_action(
        api, dispatched, CARD, kind="top_artists", period="last_30", design="daylight", image="svg"
    )
    assert step["state"] == "completed", step
    (card,) = cards(db)
    assert (card.user_id, card.origin, card.kind) == (me.id, "flow", "top_artists")
    assert (card.job_key or "").startswith("flow:")
    assert [(e["title"], e["value"]) for e in card.data["content"]["entries"]] == [("One", "30 plays"), ("Two", "20 plays")]  # fmt: skip
    output = step["output"]
    assert output.pop("size_bytes") > 1_000
    assert output == {"card_id": str(card.id), "url": f"/insights/shared?card={card.id}"}
    assert "One" not in str(step["execution"])  # whoever looks after workflows reads no music in the run
    page = f"/api/v1/insights/cards/{card.id}"
    assert api.get(page).json()["content"] == card.data["content"]
    assert admin.get(page).status_code == 404


def test_names_of_designs_and_kinds(ana: Person, dispatched: list[Any], db: Session) -> None:
    api, _ = ana
    step = one_action(api, dispatched, CARD, kind="top_tracks", period="last_30", design="nope")
    assert step["state"] == "failed" and cards(db) == [], step
    step = one_action(api, dispatched, CARD, kind="genre_distribution", period="last_30")
    assert (step["error"]["code"], step["error"]["message"]) == (
        "empty",
        "None of these plays has a known genre.",
    )


def test_what_it_is_about(ana: Person, dispatched: list[Any], db: Session) -> None:
    api, me = ana
    row = InsightsAchievement(user_id=me.id, key="plays_100", reached_on=date(2026, 3, 1), value=100, data={})
    db.add(row)
    db.commit()
    step = one_action(api, dispatched, CARD, kind="achievement", achievement_id=str(row.id))
    assert step["state"] == "completed", step
    assert cards(db)[0].data["content"]["lead"]["title"] == "100 plays"
    step = one_action(api, dispatched, CARD, kind="achievement", achievement_id=str(uuid.uuid4()))
    assert step["error"]["code"] == "empty", step
    # a workflow started by hand has no achievement
    step = one_action(api, dispatched, CARD, kind="achievement")
    assert step["state"] == "failed" and step["error"]["code"] == "config_invalid" and len(cards(db)) == 1


def test_told_when_wanted(ana: Person, dispatched: list[Any], db: Session) -> None:
    api, me = ana
    one_action(api, dispatched, CARD, kind="listening_time", period="last_30")
    told = select(Notification).where(Notification.user_id == me.id, Notification.category == "insights")
    assert db.scalars(told).all() == []
    step = one_action(api, dispatched, CARD, kind="listening_time", period="last_30", notify=True)
    db.expire_all()
    (one,) = db.scalars(told).all()
    assert one.data["card_id"] == step["output"]["card_id"] and one.title == "Your statistics card is ready"


def test_refusals(admin: ApiClient, ana: Person, dispatched: list[Any], db: Session) -> None:
    api, me = ana
    step = dry_run(api, dispatched, CARD, kind="heatmap")
    assert step["output"] == {"simulated": True, "would": "Draw a statistics card: when you listen"}
    h.set_preferences(db, me, enabled=False)
    assert one_action(api, dispatched, CARD)["error"]["code"] == "insights_disabled" and cards(db) == []
    for who, scope, kind, words in ((admin, "system", "top_tracks", "can't be used in a system workflow"),
                                    (api, "personal", "blend_numbers", "Choose a Blend")):  # fmt: skip
        r = who.post(
            "/api/v1/flow/workflows",
            json={"name": "x", "scope": scope, "graph": action_graph(CARD, kind=kind)},
        )
        r = who.post(f"/api/v1/flow/workflows/{r.json()['id']}/publish")
        assert r.status_code == 422 and words in r.text, r.text
