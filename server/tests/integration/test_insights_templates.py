"""Phase 43: dashboards, reports and card designs as templates of the registry, and dashboards and reports in the app's
search."""

from __future__ import annotations

import sys
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, InsightsDisabled, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import InsightsDashboard, InsightsReport, Permission, Role, User
from sonara.services import demo, templates
from sonara.services.insights import dashboards, report_runs, reports
from sonara.services.insights.query import context
from sonara.services.insights.render import cards
from sonara.services.modules import registry as module_registry
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

API = "/api/v1"
PLAYS = {"dataset": "history_days", "metrics": ["plays"]}
ALPHA = {"kind": "artist", "name": "Alpha", "by": None, "mbid": None}


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


def file(kind: str, config: dict[str, Any] | None = None, **more: Any) -> dict[str, Any]:
    widget = {"id": "a", "type": "stat", "query": PLAYS}
    config = config or (
        {"sections": [{"title": "", "widgets": [widget]}]} if kind == "dashboard" else {"widgets": [widget]}
    )
    return {"format": "sonara-insights", "format_version": 1, "kind": kind, "name": "From the file", "config": config,
            **more}  # fmt: skip


def manifest(kind: str, content: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "io.github.someone.numbers",
        "kind": kind,
        "name": "My numbers",
        "version": "1.0.0",
        "content": content,
    }


def apply(
    db: Session, user: User, kind: str, content: dict[str, Any], name: str | None = None
) -> dict[str, Any]:
    made = templates.apply(db, user, templates.validate(manifest(kind, content)), name=name)
    db.commit()
    return made


def without(db: Session, user: User, code: str) -> None:
    """An own role with all they have but this: the built-in roles stay as they are."""
    role = Role(code=f"t-{uuid.uuid4().hex[:12]}", name="Test role")
    role.permissions = list(
        db.scalars(select(Permission).where(Permission.code.in_(user.permission_codes - {code})))
    )
    user.roles = [role]
    db.commit()


# --- templates ------------------------------------------------------------------------------------------------------------


def test_the_registry_knows_the_kinds() -> None:
    for kind in ("insights_dashboard", "insights_report", "insights_card"):
        assert kind in templates.KINDS and kind in module_registry.TEMPLATE_KINDS
        assert templates.PERMISSIONS[kind] == "insights.use"
    assert set(templates.PERMISSIONS) == set(templates.KINDS)


def test_a_dashboard_from_a_template(db: Session, ana: User) -> None:
    alpha = h.make_artist(db, "Alpha")
    db.commit()
    heard = {
        "id": "a",
        "type": "stat",
        "title": "Alpha and Beta",
        "query": {"dataset": "tracks_by_artist", "metrics": ["plays"]},
        "filters": {"field": "artist", "op": "in", "value": ["@1", "@2"]},
    }
    content = file(
        "dashboard",
        {"sections": [{"title": "", "widgets": [heard, {"id": "b", "type": "stat", "query": PLAYS}]}]},
        entities={"@1": ALPHA, "@2": {**ALPHA, "name": "Beta"}},
    )
    made = apply(db, ana, "insights_dashboard", content)
    assert made["kind"] == "insights_dashboard" and made["name"] == "My numbers"
    row = db.get_one(InsightsDashboard, uuid.UUID(made["dashboard_id"]))
    assert row.user_id == ana.id
    assert row.origin == {"from": "template", "template": "io.github.someone.numbers"}
    shown = row.config["sections"][0]["widgets"]
    assert shown[0]["filters"]["value"][0] == str(alpha.id)
    # what isn't in this library, and data this server doesn't have, are said
    assert [(u["name"], u["reason"]) for u in made["review"]["unmatched"]] == [("Beta", "missing")]
    assert [p["widget"] for p in made["review"]["problems"]] == ["a"]
    assert apply(db, ana, "insights_dashboard", content, name="Another")["name"] == "Another"


def test_a_report_from_a_template_waits_to_be_turned_on(db: Session, ana: User) -> None:
    made = apply(db, ana, "insights_report", file("report", schedule={"mode": "monthly", "day_of_month": 1}))
    row = db.get_one(InsightsReport, uuid.UUID(made["report_id"]))
    assert (row.name, row.user_id, row.enabled) == ("My numbers", ana.id, False)
    assert row.schedule is not None and row.schedule["mode"] == "monthly"
    assert made["review"]["problems"] == []


def test_what_is_not_a_template(db: Session, ana: User) -> None:
    strange = {"sections": [{"widgets": [{"id": "a", "type": "nope"}]}]}
    for kind, content in (
        ("insights_dashboard", {}),
        ("insights_dashboard", file("report")),
        ("insights_report", file("dashboard")),
        ("insights_dashboard", file("dashboard", strange)),
        ("insights_dashboard", file("dashboard", owner="ana")),
        ("insights_report", {**file("report"), "format_version": 99}),
        ("insights_card", {"format": "x"}),
    ):
        with pytest.raises(ValidationFailed):
            templates.validate(manifest(kind, content))


def test_who_may_use_one(db: Session, ana: User) -> None:
    content = file("dashboard")
    h.set_preferences(db, ana, enabled=False)
    with pytest.raises(InsightsDisabled) as off:
        apply(db, ana, "insights_dashboard", content)
    assert off.value.details == {"reason": "person"}
    h.set_preferences(db, ana, enabled=True)
    h.set_settings(db, enabled=False)
    with pytest.raises(InsightsDisabled) as off:
        apply(db, ana, "insights_dashboard", content)
    assert off.value.details == {"reason": "server"}
    h.set_settings(db, enabled=True)
    without(db, ana, "insights.use")
    with pytest.raises(Forbidden):
        apply(db, ana, "insights_dashboard", content)
    guest = h.make_user(db, "guest")
    guest.kind = demo.GUEST_KIND
    db.commit()
    with pytest.raises(demo.DemoRestricted):
        apply(db, guest, "insights_dashboard", content)
    assert db.scalars(select(InsightsDashboard.id)).all() == []


def test_a_card_design_goes_to_the_cards(db: Session, ana: User, monkeypatch: pytest.MonkeyPatch) -> None:
    built_in = next(iter(cards.DESIGNS.values()))
    content = cards.portable("Plain", "", built_in.design)
    monkeypatch.setitem(sys.modules, templates.CARDS, None)  # a server without the cards' part
    with pytest.raises(Conflict):
        apply(db, ana, "insights_card", content)
    kept: list[Any] = []

    def save_design(_: Session, user: User, what: Any, *, name: str, ref: str) -> Any:
        kept.append((user.id, what, name, ref))
        return SimpleNamespace(id=uuid.UUID(int=7), name=name)

    monkeypatch.setitem(sys.modules, templates.CARDS, SimpleNamespace(save_design=save_design))
    made = apply(db, ana, "insights_card", content)
    assert made == {"kind": "insights_card", "design_id": str(uuid.UUID(int=7)), "name": "My numbers"}
    assert kept == [(ana.id, content, "My numbers", "io.github.someone.numbers")]


# --- the built-in ones ----------------------------------------------------------------------------------------------------


def test_every_built_in_template_is_answered(
    db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    """With the real data of every area that is there, for somebody who may see all of it and has almost nothing to see: no
    widget fails, and nothing was left out because a question is wrong."""
    admin = h.make_user(db, "admin", role="admin")
    h.days(db, admin, {utcnow().date() - timedelta(days=1): 2}, track=h.song(db, "Alpha", artist="One"))
    ctx = context(db, admin)
    for found in (dashboards.templates(ctx), reports.templates(ctx)):
        for item in found:
            wrong = [o for o in item["left_out"] if "has no data called" not in o["reason"]]
            assert wrong == [], item["key"]
    for item in dashboards.templates(ctx):
        if item["available"]:
            row, _ = dashboards.from_template(ctx, item["key"])
            answer = dashboards.data(ctx, row)
            failed = {w["title"]: w["error"] for w in answer["widgets"] if w["state"] == "failed"}
            assert failed == {}, item["key"]
            dashboards.delete(ctx, row.id)
    for item in reports.templates(ctx):
        if item["available"]:
            report, _ = reports.from_template(ctx, item["key"])
            db.commit()
            run = report_runs.start(db, admin, report).run
            db.commit()
            h.run_jobs_inline(dispatched)
            db.expire_all()
            assert (run.status, run.warnings, run.error) == ("ready", [], None), item["key"]


# --- search ---------------------------------------------------------------------------------------------------------------


def test_search_finds_ones_own_by_name(client: TestClient, app: Any, db: Session) -> None:
    complete_setup(client)
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    for user, what in ((ana, "evenings"), (ben, "evenings too")):
        ctx = context(db, user)
        dashboards.create(ctx, name=f"Dashboard of {what}", config=file("dashboard")["config"])
        reports.create(ctx, name=f"Report of {what}", config=file("report")["config"])
    db.commit()
    api: ApiClient = login(TestClient(app), "ana", h.PASSWORD)

    def found(q: str) -> tuple[list[str], list[tuple[str, str]]]:
        answer = api.get(f"{API}/search/extras", params={"q": q})
        assert answer.status_code == 200, answer.text
        body = answer.json()
        return [d["name"] for d in body["insights_dashboards"]], [(r["name"], r["kind"]) for r in body["insights_reports"]]  # fmt: skip

    both = (["Dashboard of evenings"], [("Report of evenings", "personal")])
    assert found("Evenings") == both
    assert found("evenings of") == both
    assert found("%") == ([], [])
    h.set_preferences(db, ana, enabled=False)
    assert found("evenings") == ([], [])
    h.set_preferences(db, ana, enabled=True)
    h.set_settings(db, enabled=False)
    assert found("evenings") == ([], [])
    h.set_settings(db, enabled=True)
    assert found("evenings") == both
    without(db, ana, "insights.use")
    assert found("evenings") == ([], [])
