"""Phase 44: the Visualizer in Sonara Insights: a person's own numbers, only for those who asked for them, and the server's count
of pictures that failed."""

from __future__ import annotations

import json
import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import User, VisualizerUsage
from sonara.services import metrics
from sonara.services.insights.query import datasets
from tests import visualizer_helpers as v
from tests.helpers import ApiClient, complete_setup
from tests.infrastructure_helpers import metric

pytestmark = pytest.mark.integration

URL = "/api/v1/insights"


def ago(days: int) -> date:
    return utcnow().date() - timedelta(days=days)


def used(db: Session, user: User, day: date, ref: str, *, starts: int = 1, seconds: int = 60) -> None:
    db.add(VisualizerUsage(user_id=user.id, day=day, preset_ref=ref, starts=starts, seconds=seconds))
    db.commit()


def ask(api: ApiClient, **query: Any) -> Any:
    asked = {"dataset": "visualizer_usage", "metrics": ["shown_ms"], "period": {"preset": "last_30"}, **query}
    return api.post(f"{URL}/query", json=asked)


def rows(answer: dict[str, Any], metric_key: str) -> dict[str, Any]:
    return {next(iter(r["keys"].values()))["label"]: r["values"][metric_key]["value"] for r in answer["rows"]}


def offered(api: ApiClient) -> list[str]:
    return [d["key"] for d in api.get(f"{URL}/datasets").json()["datasets"]]


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def ana(app: Any, admin: ApiClient, db: Session) -> tuple[ApiClient, User]:
    user = v.make_user(db, "ana")
    return v.as_user(app, "ana"), user


def test_a_persons_numbers(app: Any, ana: tuple[ApiClient, User], db: Session) -> None:
    api, user = ana
    v.set_preferences(db, user, privacy={"usage": True})
    mine = v.make_preset(db, user, "Night drive")
    used(db, user, ago(3), "builtin:aurora", starts=2, seconds=600)
    used(db, user, ago(2), f"preset:{mine.id}", seconds=300)
    used(db, user, ago(2), "builtin:aurora", seconds=60)
    used(db, user, ago(1), f"preset:{uuid.uuid4()}", seconds=30)
    other = v.make_user(db, "ben")
    v.set_preferences(db, other, privacy={"usage": True})
    used(db, other, ago(1), "builtin:aurora", seconds=5000)

    total = ask(api, metrics=["shown_ms", "opened", "presets"]).json()
    assert {k: t["value"] for k, t in total["totals"].items()} == {
        "shown_ms": 990_000,
        "opened": 5,
        "presets": 3,
    }
    by_preset = ask(api, metrics=["shown_ms", "opened"], dimensions=["preset"]).json()
    assert rows(by_preset, "shown_ms") == {
        "Aurora": 660_000, "Night drive": 300_000, "A preset that isn't there any more": 30_000,
    }  # fmt: skip
    assert next(iter(rows(by_preset, "opened"))) == "Aurora"  # the longest first
    by_day = ask(api, dimensions=["day"], period={"preset": "last_7"}).json()
    days = {r["keys"]["day"]["id"]: r["values"]["shown_ms"]["value"] for r in by_day["rows"]}
    assert days[ago(3).isoformat()] == 600_000 and days[ago(2).isoformat()] == 360_000
    filtered = ask(api, filters={"field": "preset", "op": "eq", "value": "builtin:aurora"}).json()
    assert filtered["totals"]["shown_ms"]["value"] == 660_000
    # a shared preset's name isn't told to somebody who can't see it: here it is their own answer only
    assert "Night drive" not in json.dumps(ask(v.as_user(app, "ben"), dimensions=["preset"]).json())


def test_only_for_those_who_asked_for_it(ana: tuple[ApiClient, User], db: Session) -> None:
    api, user = ana
    used(db, user, ago(1), "builtin:aurora")  # from when it was on
    widgets = {"visualizer_watched", "visualizer_time"}

    def listed() -> bool:
        presets = {p["key"] for p in api.get(f"{URL}/dashboards/widgets").json()["items"]}
        there = "visualizer_usage" in offered(api)
        assert there == (widgets <= presets) and (there or not widgets & presets)
        return there

    assert not listed()
    refused = ask(api)
    assert refused.status_code == 422 and "nothing for you yet" in refused.text
    v.set_preferences(db, user, privacy={"usage": True})
    assert listed() and ask(api).json()["totals"]["shown_ms"]["value"] == 60_000
    v.set_settings(db, usage_statistics=False)
    assert not listed()


def test_numbers_that_are_deleted_are_gone_at_once(ana: tuple[ApiClient, User], db: Session) -> None:
    api, user = ana
    v.set_preferences(db, user, privacy={"usage": True})
    used(db, user, ago(1), "builtin:aurora")
    assert ask(api).json()["totals"]["shown_ms"]["value"] == 60_000
    for row in db.scalars(select(VisualizerUsage)):
        db.delete(row)
    db.commit()
    assert not ask(api).json()["totals"]["shown_ms"]["value"]


def test_pictures_that_failed_on_the_servers_page(
    admin: ApiClient, ana: tuple[ApiClient, User], db: Session
) -> None:
    page = admin.get(f"{URL}/server", params={"period": "last_7"}).json()["visualizer"]
    assert page["status"] == "empty" and page["message"] == "No Visualizer was opened in this period."
    v.set_settings(db, enabled=False)
    page = admin.get(f"{URL}/server", params={"period": "last_7"}).json()["visualizer"]
    assert page["message"] == "The Visualizer is off on this server."

    metric(db, ago(1), "visualizer", "started", "webgl2", "web", n=40)
    metric(db, ago(1), "visualizer", "error", "webgl2", "web", n=1)
    metric(db, ago(2), "visualizer", "stopped", "webgl2", "desktop", n=2)
    metric(db, ago(2), "visualizer", "context_lost", "webgl2", "web", n=1)
    metric(db, ago(2), "visualizer", "fallback", "canvas2d", "web", n=3)
    page = admin.get(f"{URL}/server", params={"period": "last_30"}).json()["visualizer"]
    assert page["status"] == "ok"
    totals = {k: t["value"] for k, t in page["data"]["total"]["totals"].items()}
    assert totals == {
        "visualizer_starts": 40, "visualizer_errors": 1, "visualizer_stops": 2, "visualizer_lost": 1,
        "visualizer_fallbacks": 3, "visualizer_problems_per_100": 10.0,
    }  # fmt: skip
    assert rows(page["data"]["by_drawing"], "visualizer_fallbacks") == {"WebGL": 0, "Canvas": 3}
    assert rows(page["data"]["by_client"], "visualizer_stops") == {"Website": 0, "Sonara Desktop": 2}
    # its groupings are its own, and nobody else may ask
    asked = {"dataset": "server", "metrics": ["visualizer_errors"], "period": {"preset": "last_7"}}
    wrong = admin.post(f"{URL}/query", json={**asked, "dimensions": ["codec"]})
    assert wrong.status_code == 422 and "Drawn with" in wrong.text
    assert ana[0].post(f"{URL}/query", json=asked).status_code == 403


def test_every_event_the_server_counts_is_in_a_number() -> None:
    server = datasets.get("server")
    assert server is not None
    counted = {f"visualizer_{event}": 1.0 for event in metrics.VISUALIZER_EVENTS}
    named = [k for k in server.measures if k.startswith("visualizer_") and not k.endswith("_per_100")]  # type: ignore[attr-defined]
    assert sum(server.measures[k](counted) for k in named) == len(metrics.VISUALIZER_EVENTS)  # type: ignore[attr-defined]
