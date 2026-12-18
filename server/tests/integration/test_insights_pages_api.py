"""Phase 43: dashboards and reports through the API: what each route answers, who may call it, and that nobody reaches
another person's. What they count: ``test_insights_dashboards.py`` and ``test_insights_reports.py``."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import InsightsDashboard, InsightsReport, Permission, Role
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.insights_helpers import Fact

pytestmark = pytest.mark.integration

API = "/api/v1"
URL = f"{API}/insights"
PLAYS = {"dataset": "history_days", "metrics": ["plays"]}
STAT = {"id": "a", "type": "stat", "query": PLAYS}
BROKEN = {"id": "b", "type": "stat", "query": {"dataset": "history_days", "metrics": ["nope"]}}
PAGE = {"sections": [{"title": "One", "widgets": [STAT]}], "period": {"preset": "last_7"}}
CONTENT = {"widgets": [STAT], "period": {"preset": "last_7"}}


@pytest.fixture
def people(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """Ana heard 3 + 3 songs yesterday and the day before, Ben 1 yesterday."""
    admin = complete_setup(client)
    ana, ben, today = h.make_user(db, "ana"), h.make_user(db, "ben"), utcnow().date()
    h.days(db, ana, {today - timedelta(days=n): 3 for n in (1, 2)})
    h.days(db, ben, {today - timedelta(days=1): 1})
    return {"admin": admin, "user": ana, "other": ben, "ana": login(TestClient(app), "ana", h.PASSWORD),
            "ben": login(TestClient(app), "ben", h.PASSWORD)}  # fmt: skip


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def refused(response: Any, status: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    assert code is None or error["code"] == code, error
    return error


def dashboard(api: ApiClient, name: str = "Mine", config: dict[str, Any] = PAGE) -> dict[str, Any]:
    return ok(api.post(f"{URL}/dashboards", json={"name": name, "config": config}), 201)


def report(api: ApiClient, name: str = "Weekly", **more: Any) -> dict[str, Any]:
    return ok(api.post(f"{URL}/reports", json={"name": name, "config": CONTENT, **more}), 201)


def key_of(api: ApiClient) -> dict[str, str]:
    token = api.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["statistics:read"]}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def number(answer: dict[str, Any]) -> Any:
    return answer["widgets"][0]["result"]["totals"]["plays"]["value"]


# --- dashboards -----------------------------------------------------------------------------------------------------------


def test_a_dashboard_from_the_first_look_to_the_last(people: dict[str, Any]) -> None:
    ana = people["ana"]
    assert ok(ana.get(f"{URL}/dashboards"))["items"] == []
    presets = ok(ana.get(f"{URL}/dashboards/widgets"))["items"]
    assert presets and all(p["key"] and p["title"] and p["group_label"] for p in presets)
    assert ok(ana.get(f"{URL}/dashboards/templates"))["items"]

    look = ok(ana.post(f"{URL}/dashboards/preview", json={"config": PAGE}))
    assert number(look) == 6
    mine = dashboard(ana)
    assert (mine["version"], mine["administrative"], mine["missing"]) == (1, False, [])
    one = f"{URL}/dashboards/{mine['id']}"
    assert number(ok(ana.post(f"{one}/data", json={}))) == 6
    yesterday = (utcnow().date() - timedelta(days=1)).isoformat()
    assert number(ok(ana.post(f"{one}/data", json={"period": {"from": yesterday, "to": yesterday}}))) == 3

    changed = ok(ana.patch(one, json={"version": 1, "name": "Ours"}))
    assert (changed["name"], changed["version"], changed["config"]) == ("Ours", 2, mine["config"])
    late = refused(ana.patch(one, json={"version": 1, "name": "Late"}), 409)
    assert late["details"]["current_version"] == 2
    copy = ok(ana.post(f"{one}/duplicate", json={}), 201)
    assert copy["id"] != mine["id"] and copy["name"] != "Ours"
    ordered = ok(ana.put(f"{URL}/dashboards/order", json={"ids": [copy["id"]]}))["items"]
    assert [d["id"] for d in ordered] == [copy["id"], mine["id"]]
    assert ok(ana.post(f"{one}/default", json={"on": True}))["is_default"] is True
    ok(ana.delete(one), 204)
    refused(ana.get(one), 404)
    assert [d["id"] for d in ok(ana.get(f"{URL}/dashboards"))["items"]] == [copy["id"]]


def test_a_dashboard_travels_as_a_file(people: dict[str, Any]) -> None:
    ana, ben = people["ana"], people["ben"]
    mine = dashboard(ana, "For Ben")
    file = ok(ana.get(f"{URL}/dashboards/{mine['id']}/file"))
    assert (file["filename"], file["left_out"]) == ("for-ben.sonara-dashboard.json", [])
    look = ok(ben.post(f"{URL}/dashboards/import", json={"file": file["file"], "preview": True}))
    assert look["dashboard"] is None and look["review"]["problems"] == []
    theirs = ok(ben.post(f"{URL}/dashboards/import", json={"file": file["file"]}), 201)["dashboard"]
    assert theirs["name"] == "For Ben"
    assert number(ok(ben.post(f"{URL}/dashboards/{theirs['id']}/data", json={}))) == 1  # Ben's own day
    refused(ben.post(f"{URL}/dashboards/import", json={"file": {"format": "x"}}), 422)


def test_a_mistake_names_its_widget_and_hostile_bodies_are_refused(people: dict[str, Any]) -> None:
    ana = people["ana"]
    bad = {"sections": [{"title": "", "widgets": [STAT, BROKEN]}]}
    error = refused(ana.post(f"{URL}/dashboards", json={"name": "x", "config": bad}), 422, "validation_error")
    assert list(error["details"]["fields"]) == ["config.sections[0].widgets[1].query.metrics[0]"]
    looked = ok(ana.post(f"{URL}/dashboards/preview", json={"config": bad}))
    assert [w["state"] for w in looked["widgets"]] == ["ready", "failed"]
    deep: Any = {"field": "weekday", "op": "eq", "value": "1"}
    for _ in range(60):
        deep = {"all": [deep]}
    for config in ({}, {"sections": "x"}, {"sections": [{"widgets": [STAT] * 200}]}, {**PAGE, "filters": deep},
                   {**PAGE, "sql": "select 1"}, {"sections": [{"widgets": [{**STAT, "options": {"a": "\x00"}}]}]}):  # fmt: skip
        for path in ("dashboards", "dashboards/preview"):
            body = {"config": config} if "preview" in path else {"config": config, "name": "x"}
            answer = ana.post(f"{URL}/{path}", json=body)
            assert answer.status_code < 500, f"{path} {config}: {answer.text}"
            assert answer.status_code == 422 or config == {}, f"{path} {config}: {answer.text}"


# --- reports --------------------------------------------------------------------------------------------------------------


def test_a_report_from_the_first_run_to_the_last(
    people: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    ana, ben = people["ana"], people["ben"]
    assert ok(ana.get(f"{URL}/reports/templates"))["items"]
    weekly = report(ana, schedule={"mode": "weekly", "days": ["mon"], "time": "06:00"})
    assert weekly["enabled"] and weekly["next_run_at"] and weekly["schedule_text"]
    one = f"{URL}/reports/{weekly['id']}"
    changed = ok(ana.patch(one, json={"version": weekly["version"], "enabled": False}))
    assert changed["schedule"] == weekly["schedule"] and changed["next_run_at"] is None
    refused(ana.patch(one, json={"version": weekly["version"], "name": "Late"}), 409)

    # Ben gets it, and reads what is in it: Ana's numbers, because Ana said so
    others = ok(ana.post(f"{one}/recipients", json={"user_id": str(people["other"].id)}), 201)["items"]
    assert len(others) == 1
    started = ok(ana.post(f"{one}/runs", json={"deliver": True}), 202)
    assert started["created"] and started["run"]["status"] == "queued" and started["job"]["id"]
    h.run_jobs_inline(dispatched)
    db.expire_all()
    run = f"{URL}/reports/runs/{started['run']['id']}"
    assert number(ok(ana.get(run))) == 6
    read = ok(ben.get(run))
    assert number(read) == 6 and read["own"] is False and read["owner"]["username"] == "ana"
    assert [r["name"] for r in ok(ben.get(f"{URL}/reports"))["received"]] == ["Weekly"]
    ok(ben.post(f"{one}/answer", json={"accept": False}), 204)
    refused(ben.get(run), 404)

    assert ok(ana.patch(run, json={"keep": True}))["keep"] is True
    assert [r["id"] for r in ok(ana.get(f"{URL}/reports/runs?report={weekly['id']}"))["items"]] == [started["run"]["id"]]  # fmt: skip
    ok(ana.delete(one), 204)
    assert ok(ana.get(run))["report_id"] is None  # kept without its report
    ok(ana.delete(run), 204)
    refused(ana.get(run), 404)


def test_a_snapshot_of_a_dashboard(
    people: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    ana = people["ana"]
    mine = dashboard(ana)
    started = ok(ana.post(f"{URL}/dashboards/{mine['id']}/snapshot", json={"title": "Before"}), 202)
    h.run_jobs_inline(dispatched)
    db.expire_all()
    run = ok(ana.get(f"{URL}/reports/runs/{started['run']['id']}"))
    assert (run["title"], run["status"], run["dashboard_id"], number(run)) == (
        "Before",
        "ready",
        mine["id"],
        6,
    )


# --- who may --------------------------------------------------------------------------------------------------------------


def routes(mine: dict[str, Any], weekly: dict[str, Any], run: str, ana: str) -> list[tuple[str, str, Any]]:
    """Every route that names one dashboard, report or run."""
    d, r = f"dashboards/{mine['id']}", f"reports/{weekly['id']}"
    return [
        ("GET", d, None), ("PATCH", d, {"version": 1, "name": "x"}), ("DELETE", d, None),
        ("POST", f"{d}/default", {"on": True}), ("POST", f"{d}/duplicate", {}), ("GET", f"{d}/file", None),
        ("POST", f"{d}/data", {}), ("POST", f"{d}/snapshot", {}),
        ("GET", r, None), ("PATCH", r, {"version": 1, "name": "x"}), ("DELETE", r, None),
        ("POST", f"{r}/duplicate", {}), ("GET", f"{r}/file", None), ("POST", f"{r}/runs", {}),
        ("GET", f"{r}/recipients", None), ("POST", f"{r}/recipients", {"user_id": ana}),
        ("DELETE", f"{r}/recipients/{ana}", None), ("POST", f"{r}/answer", {"accept": True}),
        ("GET", f"reports/runs/{run}", None), ("PATCH", f"reports/runs/{run}", {"keep": True}),
        ("DELETE", f"reports/runs/{run}", None),
    ]  # fmt: skip


def test_nobody_reaches_another_persons(
    people: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    ana = people["ana"]
    mine, weekly = dashboard(ana), report(ana)
    started = ok(ana.post(f"{URL}/reports/{weekly['id']}/runs", json={}), 202)
    h.run_jobs_inline(dispatched)
    every = routes(mine, weekly, started["run"]["id"], str(people["user"].id))
    for api in (people["ben"], people["admin"]):  # an administrator is nobody special here
        for method, path, body in every:
            answer = api.client.request(method, f"{URL}/{path}", headers=api._headers(), json=body)
            assert answer.status_code == 404, f"{method} {path}: {answer.status_code} {answer.text}"
        assert ok(api.get(f"{URL}/dashboards"))["items"] == []
        assert ok(api.get(f"{URL}/reports")) == {"items": [], "received": [], "limit": 50}
        assert ok(api.get(f"{URL}/reports/runs?report={weekly['id']}"))["items"] == []
    assert ok(ana.get(f"{URL}/dashboards/{mine['id']}"))["version"] == 1
    assert ok(ana.get(f"{URL}/reports/{weekly['id']}"))["version"] == weekly["version"]


def test_without_the_permission_one_still_reads_but_changes_nothing(
    people: dict[str, Any], db: Session
) -> None:
    ana, user = people["ana"], people["user"]
    mine, weekly = dashboard(ana), report(ana)
    role = Role(code=f"t-{uuid.uuid4().hex[:12]}", name="Test role")
    codes = user.permission_codes - {"insights.use"}
    role.permissions = list(db.scalars(select(Permission).where(Permission.code.in_(codes))))
    user.roles = [role]
    db.commit()
    assert number(ok(ana.post(f"{URL}/dashboards/{mine['id']}/data", json={}))) == 6
    ok(ana.get(f"{URL}/reports/{weekly['id']}"))
    for method, path, body in routes(mine, weekly, str(uuid.uuid4()), str(user.id)):
        if method != "GET" and not path.endswith(("/data", "/answer")):
            refused(ana.client.request(method, f"{URL}/{path}", headers=ana._headers(), json=body), 403)
    for path, body in (("dashboards", {"name": "x", "config": PAGE}), ("reports", {"name": "x", "config": CONTENT}),
                       ("dashboards/preview", {"config": PAGE}), ("dashboards/from-template", {"template": "x"})):  # fmt: skip
        refused(ana.post(f"{URL}/{path}", json=body), 403)


def test_an_api_key_reads_definitions_but_not_administrative_ones(
    people: dict[str, Any], app: Any, db: Session
) -> None:
    admin = people["admin"]
    bare, key = TestClient(app), key_of(admin)
    mine, weekly = dashboard(admin), report(admin)
    with h.facts(Fact(utcnow().date()), admin=True):
        server = {"id": "s", "type": "stat", "query": {"dataset": "test_admin", "metrics": ["plays"]}}
        of_server = dashboard(admin, "Server", {"sections": [{"title": "", "widgets": [server]}]})
        server_report = ok(admin.post(f"{URL}/reports", json={"name": "Server", "config": {"widgets": [server]}}), 201)  # fmt: skip
        assert of_server["administrative"] and server_report["scope"] == "administrative"
        assert [d["name"] for d in ok(bare.get(f"{URL}/dashboards", headers=key))["items"]] == ["Mine"]
        assert [r["name"] for r in ok(bare.get(f"{URL}/reports", headers=key))["items"]] == ["Weekly"]
        for path in (f"dashboards/{mine['id']}", f"reports/{weekly['id']}"):
            for more in ("", "/file"):
                ok(bare.get(f"{URL}/{path}{more}", headers=key))
        for path in (f"dashboards/{of_server['id']}", f"reports/{server_report['id']}"):
            for more in ("", "/file"):
                error = refused(bare.get(f"{URL}/{path}{more}", headers=key), 403)
                assert error["details"] == {"api_key": True}
                ok(admin.get(f"{URL}/{path}{more}"))
    for method, path in (("POST", "dashboards"), ("POST", "reports"), ("POST", f"dashboards/{mine['id']}/data"),
                         ("POST", f"reports/{weekly['id']}/runs"), ("DELETE", f"dashboards/{mine['id']}"),
                         ("GET", f"reports/{weekly['id']}/recipients")):  # fmt: skip
        assert bare.request(method, f"{URL}/{path}", json={}, headers=key).status_code == 403, (
            f"{method} {path}"
        )


def test_demo_guests_look_but_keep_nothing(
    client: TestClient, app: Any, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.core.config import get_settings

    complete_setup(client)
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    guest = ApiClient(TestClient(app))
    assert guest.post(f"{API}/auth/demo", json={}).status_code in (200, 201)
    for path in ("dashboards", "dashboards/templates", "dashboards/widgets", "reports", "reports/templates"):
        ok(guest.get(f"{URL}/{path}"))
    for path, body in (("dashboards", {"name": "x", "config": PAGE}), ("reports", {"name": "x", "config": CONTENT}),
                       ("dashboards/from-template", {"template": "x"}), ("dashboards/import", {"file": {}}),
                       ("reports/from-template", {"template": "x"}), ("reports/import", {"file": {}})):  # fmt: skip
        error = refused(guest.post(f"{URL}/{path}", json=body), 403, "forbidden")
        assert error["details"] == {"missing": ["insights.use"]}
    assert db.scalars(select(InsightsDashboard.id)).all() == db.scalars(select(InsightsReport.id)).all() == []
