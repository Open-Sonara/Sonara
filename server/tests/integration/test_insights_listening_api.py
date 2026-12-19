"""The routes of the pages about listening (Phase 43): each answers in the shape it documents, says what is wrong with a question in
its place, is the person's own, and stays quick with many plays."""

from __future__ import annotations

import json
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import User
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.insights_helpers import Library, Listen

pytestmark = pytest.mark.integration

URL = "/api/v1/insights"


@pytest.fixture
def ana(client: TestClient, app: Any, db: Session) -> tuple[ApiClient, Library, list[uuid.UUID]]:
    """Two sessions, yesterday and a week ago, and a favorite that was last played two years ago."""
    complete_setup(client)
    user, music = h.make_user(db, "ana"), h.small_library(db)
    noon = datetime.combine(utcnow().date(), datetime.min.time(), tzinfo=utcnow().tzinfo) - timedelta(
        hours=12
    )
    ids = h.listen(
        db, user, Listen(music["Alpha 1"], noon), Listen(music["Delta 1"], noon + timedelta(minutes=4)),
        Listen(music["Alpha 1"], noon - timedelta(days=7)), Listen(music["Beta 1"], noon - timedelta(days=7) + timedelta(minutes=4)),
        Listen(music["Beta 2"], noon - timedelta(days=730)),
    )  # fmt: skip
    h.like(db, user, music["Beta 2"])
    return login(TestClient(app), "ana", h.PASSWORD), music, ids


def ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def wrong(response: Any, place: str) -> None:
    assert response.status_code == 422, response.text
    assert place in json.dumps(response.json()["error"]), response.text


def test_every_page_answers_in_its_shape(ana: tuple[ApiClient, Library, list[uuid.UUID]]) -> None:
    """The response models refuse a field that is missing, so an answer is proof of the shape."""
    api, music, ids = ana
    track, album = music["Alpha 1"], music["Alpha 1"].album_id
    alpha = track.artist_links[0].artist_id
    beta = music["Beta 1"].artist_links[0].artist_id
    page = ok(api.get(f"{URL}/overview"))
    plays = next(f for f in page["figures"] if f["key"] == "plays")
    assert (
        plays["value"] == 4
        and plays["question"]["metrics"] == ["plays", "listened_ms"]
        and page["comparison"]
    )
    for kind in ("tracks", "artists", "albums", "genres", "rankings/decades"):
        page = ok(api.get(f"{URL}/{kind}", params={"order": "active_days", "limit": 2}))
        assert page["answer"]["rows"][0]["rank"] == 1 and len(page["answer"]["rows"]) <= 2, kind
    page = ok(api.get(f"{URL}/heatmap", params={"kind": "weekday", "metric": "plays", "period": "last_30"}))
    assert page["answer"]["totals"]["plays"]["value"] == 4 and page["metric"] == "plays"
    assert ok(api.get(f"{URL}/heatmap", params={"kind": "years"}))["period"]["kind"] == "lifetime"
    page = ok(api.get(f"{URL}/history", params={"period": "last_30", "limit": 3}))
    assert [p["title"] for p in page["items"]] == ["Delta 1", "Alpha 1", "Beta 1"] and page["totals"][
        "plays"
    ] == 4
    assert page["tracks"][str(track.id)]["title"] == "Alpha 1"  # ready to be played
    rest = ok(
        api.get(f"{URL}/history", params={"period": "last_30", "limit": 3, "cursor": page["next_cursor"]})
    )
    assert [p["title"] for p in rest["items"]] == ["Alpha 1"] and rest["next_cursor"] is None
    page = ok(api.get(f"{URL}/sessions"))
    assert [s["id"] for s in page["items"]] == [str(ids[0]), str(ids[2])]
    assert len(ok(api.get(f"{URL}/sessions/{ids[0]}"))["plays"]) == 2
    page = ok(api.get(f"{URL}/sessions/compare", params={"ids": [str(ids[0]), str(ids[2])]}))
    assert [i["label"] for i in page["common"]["tracks"]["items"]] == ["Alpha 1"]
    page = ok(api.get(f"{URL}/artists/{alpha}"))
    assert page["plays_ever"] == 3 and page["period"]["kind"] == "lifetime" and page["comparison"] is None
    assert ok(api.get(f"{URL}/artists/{alpha}", params={"period": "last_30", "compare": "previous"}))[
        "comparison"
    ]
    assert len(ok(api.get(f"{URL}/artists/compare", params={"ids": [str(alpha), str(beta)]}))["items"]) == 2
    assert ok(api.get(f"{URL}/albums/{album}"))["heard"]["tracks_heard"] == 1
    assert {a["label"] for a in ok(api.get(f"{URL}/albums/unfinished"))["items"]} == {
        "Alpha album",
        "Beta album",
        "Delta album",
    }
    page = ok(api.get(f"{URL}/tracks/{track.id}"))
    assert {"first_listen", "first_completed", "added"} == {e["kind"] for e in page["timeline"]} and page[
        "lately"
    ]["plays"] == 2
    assert ok(api.get(f"{URL}/tracks/t:{track.id}"))["plays_ever"] == 2
    assert [i["title"] for i in ok(api.get(f"{URL}/tracks/unplayed-favorites"))["items"]] == ["Beta 2"]
    body = {"period": {"preset": "last_7"}, "more": [{"from": "2024-01-01", "to": "2024-12-31"}]}
    page = ok(api.post(f"{URL}/compare", json=body))
    keys = [s["key"] for s in page["sections"]]
    assert [k for k in keys if k in ("listening", "artists", "tracks", "albums", "genres", "versions", "sound", "sessions", "library")] == [
        "listening", "artists", "tracks", "albums", "genres", "versions", "sound", "sessions", "library"]  # fmt: skip
    assert all(len(s["more"]) == 1 for s in page["sections"]) and page["more"][0]["period"]["days"] == 366
    assert not {s["status"] for s in page["sections"]} & {"failed", "too_heavy"}


def test_periods_filters_and_mistakes(ana: tuple[ApiClient, Library, list[uuid.UUID]]) -> None:
    api, music, ids = ana
    beta = str(music["Beta 1"].artist_links[0].artist_id)
    only = json.dumps({"field": "artist", "op": "eq", "value": beta})
    page = ok(api.get(f"{URL}/tracks", params={"filter": only, "period": "last_30"}))
    assert [r["keys"]["track"]["label"] for r in page["answer"]["rows"]] == ["Beta 1"] and page["labels"][
        beta
    ] == "Beta"
    day = utcnow().date() - timedelta(days=730)
    page = ok(api.get(f"{URL}/history", params={"from": str(day - timedelta(days=2)), "to": str(day)}))
    assert [p["title"] for p in page["items"]] == ["Beta 2"]
    assert ok(api.get(f"{URL}/overview", params={"period": f"year:{day.year}"}))["period"]["kind"] == "year"
    assert ok(api.get(f"{URL}/overview", params={"compare": "none"}))["comparison"] is None
    for path, params, place in (
        ("tracks", {"order": "length"}, "order"), ("tracks", {"filter": "{"}, "filter"), ("tracks", {"filter": "[1]"}, "filter"),
        ("tracks", {"filter": json.dumps({"field": "nope", "op": "eq", "value": 1})}, "filters.field"),
        ("tracks", {"filter": "[" * 3000}, "filter"), ("tracks", {"metric": "nope"}, "metrics"),
        ("overview", {"period": "last_30", "from": "2026-01-01", "to": "2026-01-02"}, "period"),
        ("overview", {"from": "2026-01-02"}, "to"), ("overview", {"from": "2026-01-02", "to": "2026-01-01"}, "to"),
        ("overview", {"period": "moon"}, "period"), ("overview", {"compare": "tomorrow"}, "compare"),
        ("heatmap", {"kind": "moon"}, "kind"), ("sessions", {"order": "moon"}, "order"),
        ("sessions", {"filter": only}, "filters.field"),  # a session is about more than one artist
        ("sessions/compare", {"ids": [str(ids[0])]}, "ids"), ("albums/unfinished", {"order": "moon"}, "order"),
        ("tracks/unplayed-favorites", {"days": 0}, "days"), ("artists/compare", {"ids": [beta, beta]}, "ids"),
    ):  # fmt: skip
        wrong(api.get(f"{URL}/{path}", params=params), place)
    assert api.get(f"{URL}/rankings/moons").status_code == 404
    assert api.get(f"{URL}/history", params={"cursor": "moon"}).status_code == 400
    for path in ("artists", "albums", "tracks", "sessions"):
        assert api.get(f"{URL}/{path}/{uuid.uuid4()}").status_code == 404, path
    for name in ("x:moon", "s:'; DROP TABLE tracks", "moon"):
        assert api.get(f"{URL}/tracks/{name}").status_code == 404, name


def test_a_page_is_the_persons_own(
    ana: tuple[ApiClient, Library, list[uuid.UUID]], client: TestClient
) -> None:
    """An administrator sees their own listening there, and no session of anybody else."""
    _, music, ids = ana
    admin = ApiClient(client)
    track = music["Alpha 1"]
    assert ok(admin.get(f"{URL}/tracks/{track.id}"))["plays_ever"] == 0
    assert ok(admin.get(f"{URL}/history"))["items"] == []
    assert admin.get(f"{URL}/sessions/{ids[0]}").status_code == 404
    assert admin.get(f"{URL}/sessions/compare", params={"ids": [str(i) for i in ids[:2]]}).status_code == 404


def test_a_key_reads_the_pages_and_nothing_else(
    ana: tuple[ApiClient, Library, list[uuid.UUID]], app: Any
) -> None:
    api, music, _ = ana
    token = api.post("/api/v1/me/api-keys", json={"name": "k", "scopes": ["statistics:read"]}).json()["token"]
    other = api.post("/api/v1/me/api-keys", json={"name": "o", "scopes": ["library:read"]}).json()["token"]
    anyone = TestClient(app)
    for path in ("overview", "tracks", "history", "sessions", "heatmap", f"tracks/{music['Alpha 1'].id}"):
        assert anyone.get(f"{URL}/{path}", headers={"Authorization": f"Bearer {token}"}).status_code == 200, (
            path
        )
        assert anyone.get(f"{URL}/{path}", headers={"Authorization": f"Bearer {other}"}).status_code == 403, (
            path
        )
        assert anyone.get(f"{URL}/{path}").status_code == 401, path


def test_pages_stay_quick_with_many_plays(
    ana: tuple[ApiClient, Library, list[uuid.UUID]], db: Session
) -> None:
    """60,000 plays of three years: no page reads them one by one. Far more time than they need, so a busy machine passes."""
    api, music, _ = ana
    user = db.scalars(select(User).where(User.username == "ana")).one()
    db.execute(text("""INSERT INTO listening_events (id, user_id, track_id, client_event_id, started_at, ended_at, played_ms,
            duration_ms, counted, completed, skipped)
        SELECT gen_random_uuid(), :user, (CAST(:tracks AS uuid[]))[1 + n % 12], 'many-' || n,
               now() - n * interval '26 minutes', now() - n * interval '26 minutes' + interval '3 minutes',
               180000, 200000, true, true, false
        FROM generate_series(1, 60000) n"""), {"user": user.id, "tracks": [t.id for t in music.tracks.values()]})  # fmt: skip
    db.commit()
    h.rebuild_now(db, user)
    db.execute(text("ANALYZE listening_events"))
    db.commit()
    track = music["Alpha 1"]
    for path in ("overview?period=lifetime", "tracks?period=lifetime", "artists?period=lifetime&order=active_days", "heatmap?period=lifetime",
                 "history?period=lifetime", "sessions?period=lifetime&order=longest", f"tracks/{track.id}", f"albums/{track.album_id}",
                 "albums/unfinished", f"artists/{track.artist_links[0].artist_id}"):  # fmt: skip
        began = time.perf_counter()
        ok(api.get(f"{URL}/{path}"))
        assert time.perf_counter() - began < 15, path
    assert ok(api.get(f"{URL}/overview?period=lifetime"))["period"]["from"] < str(
        date.today() - timedelta(days=1000)
    )
