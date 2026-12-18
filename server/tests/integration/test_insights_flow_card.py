"""The workflow action "Make a statistics card" (Phase 43, decisions §16) against a stand-in for the service that draws and keeps
cards: what it asks for, for whom, and what it says when that is refused. The action isn't offered yet (its module's note)."""

from __future__ import annotations

import sys
import uuid
from collections.abc import Iterator
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.models import User
from sonara.services.flow import nodes
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import action_graph, dry_run, make_user, one_action

pytestmark = pytest.mark.integration

CARD = "action.insights.card"
Person = tuple[ApiClient, User]


@pytest.fixture
def cards(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, Any]]]:
    """What was asked for; a card about genres has nothing to show."""
    from sonara.services.flow.nodes import actions_insights_card as action

    asked: list[dict[str, Any]] = []

    def make(db: Session, user: User, **how: Any) -> Any:
        asked.append({"user": user.username, **how})
        if how["kind"] == "genre_distribution":
            raise Conflict("There is nothing to show for this time.", details={"reason": "empty"})
        return SimpleNamespace(id=uuid.UUID(int=len(asked)), url="/insights/cards", size_bytes=1234)

    service = ModuleType(action.SERVICE)
    service.make = make  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, action.SERVICE, service)
    nodes.register(action.StatisticsCard())
    yield asked
    del nodes.NODES[CARD]


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def ana(admin: ApiClient, client: TestClient, db: Session) -> Person:
    api, _ = make_user(admin, client, "ana")
    return api, db.scalars(select(User).where(User.username == "ana")).one()


def test_it_isnt_offered_before_there_are_cards(ana: Person) -> None:
    assert CARD not in {n["type"] for n in ana[0].get("/api/v1/flow/nodes").json()["nodes"]}


def test_a_card_for_the_workflows_owner(
    ana: Person, cards: list[dict[str, Any]], dispatched: list[Any]
) -> None:
    api, me = ana
    step = one_action(
        api, dispatched, CARD, kind="top_artists", period="last_year", design="ink", image="svg"
    )
    assert step["state"] == "completed", step
    assert step["output"] == {"card_id": str(uuid.UUID(int=1)), "url": "/insights/cards", "size_bytes": 1234}
    (asked,) = cards
    assert asked.pop("key").startswith("flow:")
    assert asked == {"user": "ana", "kind": "top_artists", "period": {"preset": "last_year"}, "design": "ink", "image": "svg",
                     "subject_id": None, "by": "flow", "notify": False, "actor_id": me.id}  # fmt: skip


def test_what_it_is_about(ana: Person, cards: list[dict[str, Any]], dispatched: list[Any]) -> None:
    api, _ = ana
    subject = uuid.uuid4()
    step = one_action(api, dispatched, CARD, kind="achievement", achievement_id=str(subject))
    assert step["state"] == "completed" and cards[0]["subject_id"] == subject, step
    # a workflow started by hand has no achievement
    step = one_action(api, dispatched, CARD, kind="achievement")
    assert step["state"] == "failed" and step["error"]["code"] == "config_invalid" and len(cards) == 1


def test_refusals(
    admin: ApiClient, ana: Person, cards: list[dict[str, Any]], dispatched: list[Any], db: Session
) -> None:
    api, me = ana
    step = one_action(api, dispatched, CARD, kind="genre_distribution")
    assert (step["error"]["code"], step["error"]["message"]) == (
        "empty",
        "There is nothing to show for this time.",
    )
    step = dry_run(api, dispatched, CARD, kind="heatmap")
    assert (
        step["output"] == {"simulated": True, "would": "Draw a statistics card: when you listen"}
        and len(cards) == 1
    )
    h.set_preferences(db, me, enabled=False)
    assert one_action(api, dispatched, CARD)["error"]["code"] == "insights_disabled" and len(cards) == 1
    for who, scope, kind, words in ((admin, "system", "top_tracks", "can't be used in a system workflow"),
                                    (api, "personal", "blend_numbers", "Choose a Blend")):  # fmt: skip
        r = who.post(
            "/api/v1/flow/workflows",
            json={"name": "x", "scope": scope, "graph": action_graph(CARD, kind=kind)},
        )
        r = who.post(f"/api/v1/flow/workflows/{r.json()['id']}/publish")
        assert r.status_code == 422 and words in r.text, r.text
