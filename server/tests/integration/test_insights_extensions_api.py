"""Sonara Insights (Phase 43): the routes for what modules add (``/insights/extensions``): who sees what, the person's choices,
what is asked in the background, and who gets nothing at all."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, InsightsExtensionResult, InsightsJob, StorageProvider
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.insights_automation_helpers import MODULE_ID, FakeInsightsModule, extension, install, module

__all__ = ["module"]

pytestmark = pytest.mark.integration

API = "/api/v1"
URL = f"{API}/insights/extensions"
DAYS = {"from": (utcnow().date() - timedelta(days=6)).isoformat(), "to": utcnow().date().isoformat()}


@pytest.fixture
def people(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    ana = h.make_user(db, "ana")
    h.make_user(db, "cleo", role="restricted")
    install(
        db, extension("metric", "mood", label="Mood", inputs=["listening_days"], unit="score", combine="average",
                      fields={"city": {"type": "string", "title": "City", "max_length": 20}}),
        extension("widget", "sleep"), extension("metric", "heat", scope="server"), extension("dimension", "tempo"),
        extension("billing", "bills"), extension("export", "sheet", file="xlsx"),
    )  # fmt: skip
    return {"admin": admin, "ana": ana, "api": login(TestClient(app), "ana", h.PASSWORD),
            "cleo": login(TestClient(app), "cleo", h.PASSWORD)}  # fmt: skip


def one(key: str, what: str = "") -> str:
    return f"{URL}/{MODULE_ID}/{key}{what}"


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def refused(response: Any, status: int) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    return error


def test_turning_one_on_and_off(
    people: dict[str, Any], db: Session, module: FakeInsightsModule, dispatched: list[Any]
) -> None:
    api: ApiClient = people["api"]
    items = {e["key"]: e for e in ok(api.get(URL))["items"]}
    assert set(items) == {"mood", "sleep", "tempo", "sheet"}  # heat and bills are about the server
    mood = items["mood"]
    fields = mood.pop("fields")
    assert (fields["city"]["title"], fields["city"]["max_length"]) == ("City", 20)
    assert mood == {
        "id": f"module:{MODULE_ID}:mood", "module_id": MODULE_ID, "module_name": "Insight", "key": "mood",
        "kind": "metric", "kind_label": "Number", "label": "Mood", "description": "", "personal": True,
        "inputs": [{"id": "listening_days", "label": "Days",
                    "description": "How many plays and how long you listened on each day, private sessions included."}],
        "allowed": False, "chosen_inputs": [], "settings": {}, "available": True, "problem": None, "unit": "score", "file": None, "can_refresh": True,
        "computed_at": None, "warning": None,
    }  # fmt: skip
    assert (items["tempo"]["personal"], items["tempo"]["can_refresh"]) == (False, False)

    refused(api.post(one("mood", "/refresh")), 422)  # not turned on
    body = {"inputs": ["listening_days"], "settings": {"city": "Bern"}}
    turned_on = ok(api.put(one("mood"), json=body))
    assert (turned_on["allowed"], turned_on["chosen_inputs"]) == (True, ["listening_days"])
    assert turned_on["settings"] == {"city": "Bern"}
    today = utcnow().date().isoformat()
    module.answers["mood"] = {"values": [{"day": today, "value": 80}]}
    assert h.run_jobs_inline(dispatched) == ["completed"]
    assert ok(api.get(URL))["items"][0]["computed_at"] is not None
    asked = {"dataset": "module_metrics", "metrics": [mood["id"]], "dimensions": ["day"]}
    answer = ok(api.post(f"{API}/insights/query", json=asked))
    assert answer["totals"][mood["id"]]["value"] == 80
    assert answer["columns"][1]["external"] == "Insight"
    listed = ok(api.get(f"{API}/insights/datasets"))["datasets"]
    assert next(d for d in listed if d["key"] == "module_metrics")["metrics"][0]["external"] == "Insight"

    job = ok(api.post(one("mood", "/refresh")), 202)["job"]
    assert (job["kind"], job["origin"]) == ("extension", "user")
    ok(api.delete(one("mood")), 204)
    assert not ok(api.get(URL))["items"][0]["allowed"]
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(InsightsExtensionResult)) == 0
    # the log says what was turned on, never what the person typed into it
    said = " ".join(str(d) for d in db.scalars(select(AuditLog.details)))
    assert "mood" in said
    assert "Bern" not in said


def test_what_is_refused(people: dict[str, Any], module: FakeInsightsModule) -> None:
    api: ApiClient = people["api"]
    for body, where in [
        ({"inputs": ["top_tracks"]}, "inputs"),
        ({"settings": {"city": "x" * 21}}, "settings.city"),
        ({"settings": {"town": "Bern"}}, "settings.town"),
        ({"everything": True}, "everything"),
    ]:
        assert where in str(refused(api.put(one("mood"), json=body), 422))
    for call in (api.put(one("heat"), json={}), api.put(one("nothing"), json={}), api.post(one("bills", "/refresh")),
                 api.post(one("nothing", "/refresh"))):  # fmt: skip
        refused(call, 404)
    ok(
        api.delete(one("heat")), 204
    )  # turning off what isn't on works always, and says nothing about what there is
    refused(api.put(one("tempo"), json={}), 422)  # about the library: nobody's own choice
    refused(api.post(one("tempo", "/refresh")), 403)
    refused(api.post(one("sheet", "/refresh")), 422)
    refused(api.get(f"{URL}/charges"), 403)
    refused(api.get(one("sleep", "/content")), 422)
    for days in ({"from": DAYS["to"], "to": DAYS["from"]}, {"from": "1990-01-01", "to": DAYS["to"]}):
        refused(api.get(one("sleep", "/content"), params=days), 422)
    cleo: ApiClient = people["cleo"]  # only her own listening: her numbers, no files
    assert {e["key"] for e in ok(cleo.get(URL))["items"]} == {"mood", "sleep", "tempo"}
    refused(cleo.put(one("sheet"), json={}), 404)
    assert module.calls == []


def test_a_widget_over_the_api(
    people: dict[str, Any], db: Session, module: FakeInsightsModule, dispatched: list[Any]
) -> None:
    api: ApiClient = people["api"]
    assert ok(api.get(one("sleep", "/content"), params=DAYS))["status"] == "not_allowed"
    assert ok(api.get(one("nothing", "/content"), params=DAYS))["status"] == "gone"
    ok(api.put(one("sleep"), json={}))
    waiting = ok(api.get(one("sleep", "/content"), params=DAYS))
    assert waiting["status"] == "waiting"
    assert ok(api.get(f"{API}/insights/jobs/{waiting['job_id']}"))["status"] == "queued"
    chart = {"type": "chart", "chart": "bar", "points": ["Deep", "Light"], "unit": "percent",
             "series": [{"label": "Share", "values": [40, 60]}]}  # fmt: skip
    module.answers["sleep"] = {"blocks": [{"type": "text", "text": "Well"}, chart]}
    assert h.run_jobs_inline(dispatched) == ["completed"]
    ready = ok(api.get(one("sleep", "/content"), params=DAYS))
    assert (ready["status"], ready["from"], ready["blocks"][0]) == (
        "ready", DAYS["from"], {"type": "text", "chart": None, "title": None, "result": None, "text": "Well"})  # fmt: skip
    drawn = ready["blocks"][1]
    assert (drawn["chart"], drawn["result"]["rows"][0]["keys"]["point"]["label"]) == ("bar", "Deep")
    assert drawn["result"]["columns"][1]["external"] == "Insight"


def test_charges_and_the_server_are_for_who_keeps_them(
    people: dict[str, Any], db: Session, module: FakeInsightsModule, dispatched: list[Any]
) -> None:
    admin: ApiClient = people["admin"]
    attic = StorageProvider(name="Attic", kind="s3", flavor="b2")
    db.add(attic)
    db.commit()
    ref = str(attic.id)
    module.answers["bills"] = {
        "charges": [{"provider": ref, **DAYS, "amount": 3.5, "currency": "EUR", "final": True}]
    }
    assert ok(admin.post(one("bills", "/refresh")), 202)["job"]["kind"] == "extension"
    assert h.run_jobs_inline(dispatched) == ["completed"]
    (charge,) = ok(admin.get(f"{URL}/charges"))["items"]
    assert (charge["provider"], charge["amount"], charge["currency"], charge["final"]) == (
        ref,
        3.5,
        "EUR",
        True,
    )
    assert charge["module_name"] == "Insight"
    keys = {e["key"] for e in ok(admin.get(URL))["items"]}
    assert {"heat", "bills"} <= keys


def test_nobody_else_gets_anything(
    people: dict[str, Any], app: Any, db: Session, module: FakeInsightsModule
) -> None:
    """Without an account, with an API key and while Insights is off."""
    api: ApiClient = people["api"]
    calls = [("GET", URL), ("PUT", one("mood")), ("DELETE", one("mood")), ("GET", one("sleep", "/content")),
             ("POST", one("mood", "/refresh")), ("GET", f"{URL}/charges")]  # fmt: skip
    stranger = TestClient(app)
    for method, url in calls:
        assert stranger.request(method, url).status_code in (401, 403), url
    token = ok(api.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["statistics:read"]}), 201)[
        "token"
    ]
    for method, url in calls:
        refused(stranger.request(method, url, headers={"Authorization": f"Bearer {token}"}), 403)
    h.set_preferences(db, people["ana"], enabled=False)
    for method, url in calls[:5]:
        answer = api.client.request(
            method, url, headers={"X-CSRF-Token": api.csrf or ""}, json={}, params=DAYS
        )
        assert refused(answer, 409)["code"] == "insights_disabled"
    assert db.scalar(select(func.count()).select_from(InsightsJob)) == 0
    assert module.calls == []


def test_a_demo_guest_changes_nothing(
    people: dict[str, Any], app: Any, module: FakeInsightsModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    guest = ApiClient(TestClient(app))
    ok(guest.post(f"{API}/auth/demo", json={}), 201)
    assert ok(guest.get(URL))["items"]
    for call in (guest.put(one("mood"), json={}), guest.post(one("mood", "/refresh"))):
        assert refused(call, 403)["code"] == "demo_restricted"
    assert module.calls == []
