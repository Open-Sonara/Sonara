"""Phase 43: whatever is asked of Insights and the listening history, a value that can't be meant is refused (4xx) and never
ends as an error of the server: numbers and dates out of range, text PostgreSQL or JSON can't hold, files of another shape."""

from __future__ import annotations

import copy
import json
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

API = "/api/v1"
NUL, HALF = "a\x00b", "a\ud800"  # half a pair: JSON can name it, UTF-8 can't
WEEK = {"preset": "last_7"}


@pytest.fixture
def ana(client: TestClient, app: Any, db: Session) -> ApiClient:
    complete_setup(client)
    user = h.make_user(db, "ana")
    today = utcnow().date()
    h.days(db, user, {today - timedelta(days=n): 3 for n in (1, 2)}, track=h.song(db, "Alpha", artist="One"))
    return login(TestClient(app, raise_server_exceptions=False), "ana", h.PASSWORD)


def _failed(
    api: ApiClient, asked: list[tuple[str, str, Any]], allowed: tuple[int, ...] = (422,)
) -> list[Any]:
    """The requests that were answered with anything else."""
    found = []
    for method, path, body in asked:
        content = None if body is None else json.dumps(body).encode()
        answer = api.client.request(method, API + path, content=content,
                                    headers={**api._headers(), "Content-Type": "application/json"})  # fmt: skip
        if answer.status_code not in allowed:
            found.append((method, path, repr(body)[:140], answer.status_code))
    return found


def _leaf(field: str, value: Any, op: str = "eq") -> dict[str, Any]:
    return {"field": field, "op": op, "value": value}


def _deep(levels: int, kind: str = "not") -> Any:
    node: Any = _leaf("client", "web")
    for _ in range(levels):
        node = {"not": node} if kind == "not" else {"all": [node]}
    return node


def test_filters(ana: ApiClient) -> None:
    asked = []
    for dataset, node in (
        ("listening", _leaf("year", 10**400)), ("library", _leaf("duration", 2**40, "gte")), ("library", _leaf("play_count", 2**40, "gte")),
        ("library", _leaf("duration", 10**400, "gte")), ("listening", _leaf("client", HALF)), ("listening", _leaf("producer", HALF)),
        ("listening", _leaf("label", HALF)),
    ):  # fmt: skip
        metric = "plays" if dataset == "listening" else "tracks"
        asked.append(("POST", "/insights/query", {"dataset": dataset, "metrics": [metric], "filters": node}))
        asked.append(("POST", "/insights/filters", {"name": "F", "dataset": dataset, "filters": node}))
    assert _failed(ana, asked) == []


def test_the_first_and_the_last_day_there_is(ana: ApiClient) -> None:
    asked = [
        ("POST", "/insights/query", {"dataset": "listening", "metrics": ["plays"], "filters": _leaf(grain, day, op)})
        for grain, day, op in (("day", "9999-12-31", "gt"), ("day", "0001-01-01", "lt"), ("week", "0001-01-01", "lt"))
    ]  # fmt: skip
    assert _failed(ana, asked, (200, 422)) == []


def test_pages(ana: ApiClient) -> None:
    asked = [
        ("GET", f"/insights/{path}", None)
        for path in ("tracks?metric=%00", "artists?metric=", "albums?metric=A%20B", "genres?metric=" + "x" * 200,
                     "rankings/tracks?metric=-1", "overview?period=", "rankings/tracks?period=", "storage?period=",
                     "taste?period=", "history?q=a%00b", "filters?dataset=%00", "jobs?kind=%00")
    ]  # fmt: skip
    assert _failed(ana, asked, (403, 422)) == []


def test_choosing_plays_to_delete(ana: ApiClient) -> None:
    odd = ("since=0001-01-01T00:00:00Z", "until=0001-01-01T00:00:00Z", "since=9999-12-31T23:59:59Z", "until=9999-12-31T23:59:59Z",
           "since=0001-01-01T00:00:00%2B14:00", "until=9999-12-31T23:59:59-12:00", "first_day=0001-01-01", "last_day=9999-12-31",
           "first_day=9999-12-31", "last_day=0001-01-01", "clients=a%00b", "devices=c:a%00b", "recordings=s:a%00b",
           "since=1900-01-01T00:00:00Z", "until=2200-01-01T00:00:00Z")  # fmt: skip
    assert _failed(ana, [("GET", f"/me/history/preview?{query}", None) for query in odd], (200, 422)) == []
    assert (
        _failed(ana, [("DELETE", f"/me/history?{q}&confirm=999", None) for q in odd], (200, 204, 409, 422))
        == []
    )


def _pages() -> tuple[dict[str, Any], dict[str, Any]]:
    stat = {"id": "a", "type": "stat", "query": {"dataset": "listening", "metrics": ["plays"],
                                                 "filters": _leaf("client", "web")}}  # fmt: skip
    return {"sections": [{"title": "Plays", "widgets": [stat]}], "period": WEEK}, {
        "widgets": [stat],
        "period": WEEK,
    }


def test_definitions(ana: ApiClient) -> None:
    asked: list[tuple[str, str, Any]] = []
    for kind, config in zip(("dashboards", "reports"), _pages(), strict=True):
        for node in (_leaf("client", HALF), _leaf(HALF, "web"), _leaf("client", {"a": [HALF]}), _leaf("client", NUL), _deep(500),
                     _deep(120, "all"), _leaf("client", json.loads("[" * 500 + "]" * 500))):  # fmt: skip
            whole = copy.deepcopy(config)
            whole["filters"] = node
            inside = copy.deepcopy(config)
            (inside["sections"][0] if kind == "dashboards" else inside)["widgets"][0]["query"]["filters"] = (
                node
            )
            beside = copy.deepcopy(config)
            (beside["sections"][0] if kind == "dashboards" else beside)["widgets"][0]["filters"] = node
            for changed in (whole, inside, beside):
                asked.append(("POST", f"/insights/{kind}", {"name": "N", "config": changed}))
                if kind == "dashboards":
                    asked.append(("POST", "/insights/dashboards/preview", {"config": changed}))
        asked.append(("POST", f"/insights/{kind}", {"name": NUL, "config": config}))
        asked.append(("POST", f"/insights/{kind}", {"name": "N", "description": HALF, "config": config}))
    assert _failed(ana, asked) == []


def test_files(ana: ApiClient) -> None:
    """A dashboard or a report somebody was given can be anything."""
    asked: list[tuple[str, str, Any]] = []
    for kind, config in zip(("dashboard", "report"), _pages(), strict=True):
        made = ana.post(f"{API}/insights/{kind}s", json={"name": "N", "config": config})
        assert made.status_code == 201, made.text
        file = ana.get(f"{API}/insights/{kind}s/{made.json()['id']}/file").json()["file"]
        for odd in (
            True,
            7,
            1.5,
            "x",
            [7],
            [None],
            [[1]],
            {"a": 1},
            _deep(500),
            json.loads("[" * 500 + "]" * 500),
        ):
            wrong = [
                {**file["config"], "sections": odd},
                {**file["config"], "widgets": odd},
                {**file["config"], "filters": odd},
            ]
            if kind == "dashboard":
                wrong += [{"sections": [{"title": "", "widgets": odd}]}]
            for key in ("query", "filters", "period", "compare", "id", "type", "preset", "title"):
                widget = {
                    "id": "a",
                    "type": "stat",
                    "query": {"dataset": "listening", "metrics": ["plays"]},
                    key: odd,
                }
                if key in ("title", "id") and isinstance(odd, str):
                    continue
                inner = {"widgets": [widget]}
                wrong.append({"sections": [inner]} if kind == "dashboard" else inner)
            asked += [
                ("POST", f"/insights/{kind}s/import", {"file": {**file, "config": c}, "preview": True})
                for c in wrong
            ]
        for name in (NUL, HALF):
            entities = {"@1": {"kind": "artist", "name": name}}
            asked.append(
                (
                    "POST",
                    f"/insights/{kind}s/import",
                    {"file": {**file, "entities": entities}, "preview": True},
                )
            )
            asked.append(
                ("POST", f"/insights/{kind}s/import", {"file": {**file, "name": name}, "preview": True})
            )
    assert _failed(ana, asked) == []


def test_names(ana: ApiClient) -> None:
    question = {"dataset": "listening", "metrics": ["plays"], "dimensions": ["day"], "period": WEEK}
    asked = [
        (
            "POST",
            "/insights/filters",
            {"name": NUL, "dataset": "listening", "filters": _leaf("client", "web")},
        ),
        (
            "POST",
            "/insights/filters",
            {"name": HALF, "dataset": "listening", "filters": _leaf("client", "web")},
        ),
        ("POST", "/insights/exports", {"kind": "query", "format": "csv", "title": NUL, "query": question}),
        ("POST", "/insights/exports", {"kind": "query", "format": "csv", "title": HALF, "query": question}),
    ]
    assert _failed(ana, asked) == []


def test_questions_and_what_is_made_of_them(ana: ApiClient) -> None:
    asked: list[tuple[str, str, Any]] = []
    for node in (
        _deep(500),
        _deep(300, "all"),
        _leaf("client", NUL),
        _leaf("client", json.loads("[" * 500 + "]" * 500)),
    ):
        asked.append(
            ("POST", "/insights/query", {"dataset": "listening", "metrics": ["plays"], "filters": node})
        )
        items = {"dataset": "listening", "period": WEEK, "filters": node}
        asked.append(("POST", "/insights/items", items))
        asked += [
            ("POST", "/insights/playlists", {"kind": kind, "name": "P", "items": items})
            for kind in ("smart", "static")
        ]
    assert _failed(ana, asked) == []


def test_rules_of_smart_playlists(ana: ApiClient) -> None:
    rules = [{"field": "title", "op": "eq", "value": NUL}, {"field": "title", "op": "contains", "value": HALF},
             {"field": "last_played", "op": "after", "value": "9999-12-31"}, {"field": "added", "op": "before", "value": "9999-12-31"},
             {"field": "version_type", "op": "eq", "value": NUL}]  # fmt: skip
    asked = [
        ("POST", "/smart-playlists/preview", {"rules": {"match": "all", "rules": [r]}, "sort": "random"})
        for r in rules
    ]
    assert _failed(ana, asked) == []


def test_play_reports(ana: ApiClient, db: Session) -> None:
    """One report that can't be read is refused; the others of its batch are kept."""
    track = h.song(db, "Beta", artist="Two")
    db.commit()
    good = {"track_id": str(track.id), "started_at": utcnow().isoformat(), "played_ms": 1000}
    asked = [("POST", "/playback/events", {**good, "client_event_id": ident}) for ident in (NUL, HALF)]
    assert _failed(ana, asked) == []
    events = [{**good, "client_event_id": ident} for ident in (NUL, HALF, "odd-input-1")]
    answer = ana.client.post(f"{API}/playback/events/batch", content=json.dumps({"events": events}).encode(),
                             headers={**ana._headers(), "Content-Type": "application/json"})  # fmt: skip
    assert answer.status_code == 200, answer.text
    assert [r["status"] for r in answer.json()["results"]] == ["refused", "refused", "recorded"]
