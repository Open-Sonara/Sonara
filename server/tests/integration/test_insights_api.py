"""Phase 43: the foundation's routes under ``/insights``, and two tests that go over **every** route the app has there, so
they also hold for what the other builders add: nothing answers while Insights is off or without an account, and API keys
reach only the person's own numbers."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import User
from sonara.schemas.insights import InsightsResult
from sonara.services import api_keys
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.insights_helpers import Fact

pytestmark = pytest.mark.integration

API = "/api/v1"
URL = f"{API}/insights"
PLAYS = {"dataset": "history_days", "metrics": ["plays"]}
# answered while Insights is off, too
ALWAYS = {("GET", f"{URL}/preferences"), ("PUT", f"{URL}/preferences"),
          ("GET", f"{URL}/data/deletion"), ("DELETE", f"{URL}/data")}  # fmt: skip


@pytest.fixture
def people(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    ana = h.make_user(db, "ana")
    today = utcnow().date()
    h.days(
        db, ana, {today - timedelta(days=n): 3 for n in (1, 2, 5)}, track=h.song(db, "Alpha", artist="One")
    )
    return {"admin": admin, "ana": ana, "api": login(TestClient(app), "ana", h.PASSWORD)}


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def _error(response: Any, status: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    assert code is None or error["code"] == code, error
    return error


def _key(api: ApiClient, *scopes: str) -> dict[str, str]:
    token = api.post(f"{API}/me/api-keys", json={"name": "k", "scopes": list(scopes)}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


# --- the center -----------------------------------------------------------------------------------------------------------


def test_what_the_pages_open_with(people: dict[str, Any], db: Session) -> None:
    api = people["api"]
    body = _ok(api.get(f"{URL}/status"))
    assert body["recording"] and not body["timezone_chosen"] and body["timezone"] == "UTC"
    assert body["history"]["first_day"] == (utcnow().date() - timedelta(days=5)).isoformat()
    assert body["default_period"] == "last_30" and body["can_create"]
    methods = _ok(api.get(f"{URL}/methodology"))
    play = next(d for d in methods["definitions"] if d["key"] == "plays")
    assert "30" in str(play) and methods["minimum_plays"] == 20 and methods["thresholds_before"] == []
    vocabulary = _ok(api.get(f"{URL}/datasets"))
    assert "history_days" in [d["key"] for d in vocabulary["datasets"]]
    assert vocabulary["periods"][3] == {"id": "last_30", "label": "Last 30 days"}
    assert [s["key"] for s in vocabulary["comparison"]][:1] == ["listening"]


def test_a_change_of_the_thresholds_is_told(people: dict[str, Any], db: Session) -> None:
    admin, api = people["admin"], people["api"]
    body = _ok(admin.get(f"{API}/settings"))["insights"]
    for seconds in (20, 25):
        _ok(admin.put(f"{API}/settings/insights", json={**body, "play_min_seconds": seconds}))
    methods = _ok(api.get(f"{URL}/methodology"))
    assert methods["thresholds"]["play_min_seconds"] == 25
    assert [(b["play_min_seconds"], b["until"]) for b in methods["thresholds_before"]] == [
        (30, utcnow().date().isoformat())
    ]


# --- asking -----------------------------------------------------------------------------------------------------------------


def test_a_question_and_its_answer(people: dict[str, Any]) -> None:
    question = {**PLAYS, "dimensions": ["day"], "compare": "previous", "period": {"preset": "last_7"}}
    body = _ok(people["api"].post(f"{URL}/query", json=question))
    InsightsResult.model_validate(body)  # the documented shape, nothing else
    assert body["totals"]["plays"]["value"] == 9 and len(body["rows"]) == 6
    assert body["comparison"]["period"]["kind"] == "rolling" and not body["cached"]
    assert _ok(people["api"].post(f"{URL}/query", json=question))["cached"]
    plain = _ok(people["api"].post(f"{URL}/query", json=PLAYS))
    assert plain["totals"]["plays"] == {"value": 9}  # nothing about a comparison nobody asked for
    admin = _ok(people["admin"].post(f"{URL}/query", json=PLAYS))
    assert admin["totals"]["plays"]["value"] is None  # an administrator sees their own, never Ana's


def test_what_is_wrong_with_a_question_is_said_in_its_place(people: dict[str, Any]) -> None:
    api = people["api"]
    for question, place in (
        ({"dataset": "nope", "metrics": ["plays"]}, "dataset"),
        ({**PLAYS, "metrics": ["plays", "likes"]}, "metrics[1]"),
        (
            {**PLAYS, "filters": {"any": [{"field": "mood", "op": "eq", "value": "x"}]}},
            "filters.any[0].field",
        ),
        ({**PLAYS, "period": {"from": "2999-01-01", "to": "2999-01-02"}}, "period"),
    ):
        error = _error(api.post(f"{URL}/query", json=question), 422, "validation_error")
        assert place in error["details"]["fields"], error
    error = _error(api.post(f"{URL}/query", json={**PLAYS, "user_id": str(uuid.uuid4())}), 422)
    assert "user_id" in json.dumps(error)


def test_hostile_bodies_are_refused_not_fatal(people: dict[str, Any]) -> None:
    api = people["api"]
    headers = {"Content-Type": "application/json"}
    for depth in (50, 500, 100_000):
        nested = '{"not":' * depth + '{"field":"day","op":"empty"}' + "}" * depth
        raw = '{"dataset":"history_days","metrics":["plays"],"filters":' + nested + "}"
        response = api.post(f"{URL}/query", content=raw, headers=headers)
        assert response.status_code in (400, 413, 422), f"{depth}: {response.status_code}"
    wide = {"any": [{"field": "day", "op": "eq", "value": "2026-01-01"}] * 5_000}
    _error(api.post(f"{URL}/query", json={**PLAYS, "filters": wide}), 422)
    assert _ok(api.post(f"{URL}/query", json=PLAYS))


def test_questions_are_limited_answers_from_the_cache_are_not(people: dict[str, Any], db: Session) -> None:
    h.set_settings(db, query_rate_per_minute=5)
    api = people["api"]
    for _ in range(8):
        _ok(api.post(f"{URL}/query", json=PLAYS))
    for limit in range(1, 5):
        _ok(api.post(f"{URL}/query", json={**PLAYS, "dimensions": ["day"], "limit": limit}))
    error = _error(api.post(f"{URL}/query", json={**PLAYS, "dimensions": ["week"]}), 429, "rate_limited")
    assert error["details"]["retry_after_s"] > 0
    _ok(api.post(f"{URL}/query", json=PLAYS))
    for _ in range(50):
        last = api.post(f"{URL}/query", json=PLAYS)
    assert last.status_code == 429  # a loop is stopped all the same


def test_the_tracks_behind_a_row(people: dict[str, Any]) -> None:
    api = people["api"]
    row = _ok(api.post(f"{URL}/query", json={**PLAYS, "dimensions": ["day"]}))["rows"][0]
    body = _ok(api.post(f"{URL}/items", json={"dataset": "history_days", "filters": row["drill"]}))
    assert [(i["title"], i["artist"], i["values"]["plays"]) for i in body["items"]] == [("Alpha", "One", 3)]
    assert body["total"] == 1 and body["next_offset"] is None


def test_two_periods_side_by_side(people: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.insights import compare

    api = people["api"]
    monkeypatch.setattr(compare, "_sections", {"listening": compare._sections["listening"]})

    def broken(*_: Any) -> None:
        raise RuntimeError("boom")

    compare.section("broken", "Broken", order=20)(broken)
    compare.section("secret", "Secret", order=30, permission="storage.manage")(broken)
    body = _ok(api.post(f"{URL}/compare", json={"period": {"preset": "last_7"}}))
    assert [(s["key"], s["status"]) for s in body["sections"]] == [
        ("listening", "ready"),
        ("broken", "failed"),
    ]
    assert body["sections"][0]["data"]["totals"]["plays"]["value"] == 9
    error = _error(
        api.post(f"{URL}/compare", json={"period": {"preset": "month"}, "sections": ["secret"]}), 422
    )
    assert error["details"]["fields"]["sections[0]"] == ["there is no 'secret'; there are broken, listening"]
    _error(api.post(f"{URL}/compare", json={"period": {"preset": "lifetime"}}), 422)


def test_a_question_that_takes_long_becomes_a_job(
    client: TestClient, db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    api = complete_setup(client)
    question = {"dataset": "test_facts", "metrics": ["plays"], "dimensions": ["color"]}
    with h.facts(Fact(utcnow().date(), "red", 30)) as ds:
        ds.cost = 10**9
        error = _error(api.post(f"{URL}/query", json=question), 422, "query_too_heavy")
        assert error["details"] == {"reason": "size", "can_queue": True}
        job = _ok(api.post(f"{URL}/query?background=true", json=question), 202)["job"]
        assert (job["kind"], job["status"], job["has_result"]) == ("query", "queued", False)
        _error(api.get(f"{URL}/jobs/{job['id']}/result"), 409)
        assert h.run_jobs_inline(dispatched) == ["completed"]
        done = _ok(api.get(f"{URL}/jobs/{job['id']}"))
        assert done["has_result"] and done["result"] == {} and "permissions" not in done
        answer = _ok(api.get(f"{URL}/jobs/{job['id']}/result"))
    assert answer["totals"]["plays"]["value"] == 30
    assert [j["id"] for j in _ok(api.get(f"{URL}/jobs?kind=query"))["items"]] == [job["id"]]
    assert _ok(api.post(f"{URL}/jobs/{job['id']}/cancel"))["status"] == "completed"


# --- what people set ------------------------------------------------------------------------------------------------------


def test_preferences_in_one_piece(people: dict[str, Any], db: Session) -> None:
    api = people["api"]
    before = _ok(api.get(f"{URL}/preferences"))
    assert before["timezone"] is None and before["week_starts"] == "monday" and before["available"]
    changes = {
        "default_period": "year",
        "week_starts": "sunday",
        "session_gap_min": 20,
        "timezone": "Asia/Tokyo",
    }
    body = _ok(api.put(f"{URL}/preferences", json=changes))
    assert {k: body[k] for k in changes} == changes
    assert _ok(api.get(f"{API}/me/preferences"))["timezone"] == "Asia/Tokyo"
    assert _ok(api.get(f"{API}/timemachine/preferences"))["week_starts"] == "sunday"
    status = _ok(api.get(f"{URL}/status"))
    assert status["timezone_chosen"] and status["week_starts"] == "sunday"
    for wrong in ({"timezone": "Mars/Base"}, {"default_period": "eternity"}, {"session_gap_min": -1}):
        error = _error(api.put(f"{URL}/preferences", json=wrong), 422)
        assert next(iter(wrong)) in error["details"]["fields"]
    _error(api.put(f"{URL}/preferences", json={"colour": "red"}), 422)


def test_saved_filters(people: dict[str, Any], db: Session) -> None:
    api, admin = people["api"], people["admin"]
    tree = {"all": [{"field": "weekday", "op": "in", "value": ["6", "7"]}]}
    made = _ok(
        api.post(
            f"{URL}/filters", json={"name": " My  weekend ", "dataset": "history_days", "filters": tree}
        ),
        201,
    )
    assert made["name"] == "My weekend" and made["filters"] == tree["all"][0] and made["available"]
    _error(
        api.post(f"{URL}/filters", json={"name": "My weekend", "dataset": "history_days", "filters": tree}),
        409,
    )
    _error(
        api.post(f"{URL}/filters", json={"name": "x", "dataset": "history_days", "filters": {"all": []}}), 422
    )
    renamed = _ok(api.patch(f"{URL}/filters/{made['id']}", json={"name": "Weekends"}))
    assert renamed["name"] == "Weekends" and renamed["filters"] == made["filters"]
    assert [f["name"] for f in _ok(api.get(f"{URL}/filters?dataset=history_days"))["items"]] == ["Weekends"]
    assert _ok(admin.get(f"{URL}/filters"))["items"] == []
    for call in (admin.get, admin.delete):
        _error(call(f"{URL}/filters/{made['id']}"), 404)
    _ok(api.delete(f"{URL}/filters/{made['id']}"), 204)
    _error(api.get(f"{URL}/filters/{made['id']}"), 404)


# --- who may --------------------------------------------------------------------------------------------------------------


def test_restricted_accounts_keep_their_own_numbers(client: TestClient, app: Any, db: Session) -> None:
    complete_setup(client)
    kid = h.make_user(db, "kid", role="restricted")
    h.days(db, kid, {utcnow().date(): 2})
    api = login(TestClient(app), "kid", h.PASSWORD)
    assert _ok(api.post(f"{URL}/query", json=PLAYS))["totals"]["plays"]["value"] == 2
    assert not _ok(api.get(f"{URL}/status"))["can_create"]


def test_demo_guests_look_around_but_save_nothing(
    client: TestClient, app: Any, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.core.config import get_settings

    complete_setup(client)
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    guest = ApiClient(TestClient(app))
    assert guest.post(f"{API}/auth/demo", json={}).status_code in (200, 201)
    _ok(guest.get(f"{URL}/status"))
    tree = {"field": "weekday", "op": "eq", "value": "6"}
    _error(
        guest.post(f"{URL}/filters", json={"name": "x", "dataset": "history_days", "filters": tree}),
        403,
        "demo_restricted",
    )


def test_what_an_api_key_gets(client: TestClient, app: Any, db: Session) -> None:
    admin = complete_setup(client)
    key, other = _key(admin, "statistics:read"), _key(admin, "library:read")
    bare = TestClient(app)
    assert bare.post(f"{URL}/query", json=PLAYS, headers=key).status_code == 200
    assert bare.post(f"{URL}/query", json=PLAYS, headers=other).status_code == 403
    assert bare.get(f"{URL}/status", headers=key).status_code == 200
    with h.facts(Fact(utcnow().date()), admin=True):
        asked = {"dataset": "test_admin", "metrics": ["plays"]}
        assert _error(bare.post(f"{URL}/query", json=asked, headers=key), 403)["details"] == {"api_key": True}
        assert "test_admin" not in bare.get(f"{URL}/datasets", headers=key).text
    for method, path in (("POST", "query?background=true"), ("GET", "preferences"), ("PUT", "preferences"),
                         ("GET", "jobs"), ("POST", "filters")):  # fmt: skip
        response = bare.request(method, f"{URL}/{path}", json=PLAYS, headers=key)
        assert response.status_code == 403, f"{method} {path}: {response.text}"


def _routes(app: Any) -> list[tuple[str, str]]:
    found = [
        (method.upper(), path)
        for path, methods in app.openapi()["paths"].items()
        if path == URL or path.startswith(URL + "/")
        for method in sorted(methods)
    ]
    assert len(found) >= 15
    return found


def _filled(path: str) -> str:
    while "{" in path:
        path = path[: path.index("{")] + str(uuid.uuid4()) + path[path.index("}") + 1 :]
    return path


def _ask(api: ApiClient, method: str, path: str) -> Any:
    return api.client.request(method, _filled(path), headers=api._headers(), json={})


def test_every_route_refuses_while_insights_is_off(people: dict[str, Any], app: Any, db: Session) -> None:
    admin = people["admin"]
    for reason in ("server", "person"):
        h.set_settings(db, enabled=reason != "server")
        if reason == "person":
            _ok(admin.put(f"{URL}/preferences", json={"enabled": False}))
        for method, path in _routes(app):
            if (method, path) in ALWAYS:
                assert _ask(admin, method, path).status_code == 200, f"{method} {path}"
                continue
            error = _error(_ask(admin, method, path), 409, "insights_disabled")
            assert error["details"] == {"reason": reason}, f"{method} {path}"
    fresh = TestClient(app)
    for method, path in _routes(app):
        assert fresh.request(method, _filled(path)).status_code == 401, f"{method} {path}"


def test_every_route_as_an_api_key_reaches_it(app: Any) -> None:
    """Keys change nothing and read nothing about the server or about who shares what with whom."""
    denied = ("storage", "bandwidth", "costs", "acquisition", "automation", "server", "exports", "shares",
              "shared-with-me", "links", "profile", "embeds", "preferences", "extensions", "jobs", "recount",
              "validation", "retention", "data")  # fmt: skip
    questions = {f"{URL}/{name}" for name in ("query", "compare", "items")}
    for method, path in _routes(app):
        scope = api_keys.needed_scope(method, _filled(path))
        first = path.removeprefix(URL + "/").split("/")[0]
        if first in denied or path.endswith("/recipients"):
            assert scope is None, f"{method} {path}"
        elif method == "GET" or path in questions:
            assert scope == "statistics:read", f"{method} {path}"
        else:
            assert scope is None, f"{method} {path}"
    for path in (*denied, "storage/forecast", "reports/abc/recipients", "history/delete"):
        assert api_keys.needed_scope("GET", f"{URL}/{path}") is None, path


def test_statistics_take_the_place_of_insights_while_it_is_off(people: dict[str, Any], db: Session) -> None:
    from sonara.services import workspace

    def title(user: User) -> str:
        return next(d.title for d in workspace.destinations(user, db) if d.id == "statistics")

    ana = people["ana"]
    assert title(ana) == "Insights"
    h.set_preferences(db, ana, enabled=False)
    assert title(ana) == "Statistics"


def test_the_website_learns_which_of_the_two_it_links_to(client: TestClient) -> None:
    api = complete_setup(client)
    assert _ok(api.get("/api/v1/me/workspace"))["insights"] is True
    _ok(api.put(f"{URL}/preferences", json={"enabled": False}))
    assert _ok(api.get("/api/v1/me/workspace"))["insights"] is False
