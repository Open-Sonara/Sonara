"""Sonara Blend (Phase 42): the taste routes: one's own profile, building it again, the document to take along,
``/blends/{id}/compatibility`` and ``/blends/{id}/analysis``."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, BlendJob
from sonara.services.blend import registry
from sonara.services.blend.taste import analysis, exchange, mine
from tests import blend_helpers as h
from tests.blend_taste_helpers import Dispatched, compare, current
from tests.helpers import complete_setup, login

pytestmark = pytest.mark.integration

BLENDS = "/api/v1/blends"
TASTE = f"{BLENDS}/taste"


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def _error(response: Any, status: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    assert code is None or error["code"] == code, error
    return error


@pytest.fixture
def duo(client: TestClient, app: Any, db: Session, dispatched: Dispatched) -> dict[str, Any]:
    admin = complete_setup(client)
    people = {n: h.make_user(db, n) for n in ("ana", "ben", "dan")}
    ada, bo = h.make_artist(db, "Ada"), h.make_artist(db, "Bo")
    rock, jazz = h.genre(db, "Rock"), h.genre(db, "Jazz")
    live = h.song(db, "Live one", artist=ada, genres=[rock], versions=["live"])
    both = h.song(db, "Both", artist=ada, genres=[rock])
    h.store_profile(db, people["ana"], h.make_profile(
        tracks={both: 0.9, live: 0.6}, artists={ada: 0.8, bo: 0.2}, genres={rock: 0.8, jazz: 0.2},
        decades={"1990": 0.7, "2000": 0.3}, languages={"en": 1}, version_types={"original": 0.7, "live": 0.3},
        likes=[ada], discovered=[live], sound={"energy": 0.7, "bpm": 121.4},
    ))  # fmt: skip
    h.store_profile(db, people["ben"], h.make_profile(tracks={both: 0.7}, artists={ada: 1}, genres={rock: 1}))
    current(db, people["ana"], people["ben"])  # (so no build is waiting)
    blend = h.make_blend(db, people["ana"], people["ben"])
    current(db, people["ana"], people["ben"])
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {"admin": admin, "blend": blend, "url": f"{BLENDS}/{blend.id}", **people, "api": apis}


# --- my own taste ---------------------------------------------------------------------------------------------------


def test_my_profile_in_words_and_numbers(duo: dict[str, Any]) -> None:
    body = _ok(duo["api"]["ana"].get(TASTE))
    assert body["status"] == "ready" and body["enough"] and body["hint"] is None and body["built_at"]
    profile = body["profile"]
    assert profile["summary"][0] == "Mostly Rock and Jazz."
    assert "Much of it is from the 1990s and 2000s." in profile["summary"]
    assert "About 30% are recordings of the type Live performance." in profile["summary"]
    assert [(a["name"], a["share"]) for a in profile["now"]["artists"]] == [("Ada", 0.8), ("Bo", 0.2)]
    assert (
        profile["now"]["days"] == 45
        and profile["now"]["plays"] == 80
        and profile["long_term"]["plays"] == 320
    )
    assert profile["long_term"]["sound"] == {"energy": 0.7, "bpm": 121.4, "analyzed": 1.0}
    assert [t["track"]["title"] for t in profile["tracks"]["strongest"]] == ["Both", "Live one"]
    assert [t["track"]["title"] for t in profile["tracks"]["discovered"]] == ["Live one"]
    assert profile["likes"]["artists"] == 1 and profile["basis"]["source"] == "time_machine"
    assert profile["known"]["moods"] == 0  # unknown, and said so
    assert "Ben" not in json.dumps(body)


def test_lately_is_compared_with_before(duo: dict[str, Any], db: Session) -> None:
    rock, jazz = h.genre(db, "Rock"), h.genre(db, "Jazz")
    profile = h.make_profile(genres={rock: 1})
    profile.window("now").put("genres", {str(rock.id): 0.6, str(jazz.id): 0.4})
    h.store_profile(db, duo["ana"], profile)
    assert "Lately more Jazz than before." in _ok(duo["api"]["ana"].get(TASTE))["profile"]["summary"]


def test_without_a_profile_it_says_what_would_help(duo: dict[str, Any], db: Session) -> None:
    dan = duo["api"]["dan"]
    body = _ok(dan.get(TASTE))
    assert (body["status"], body["profile"], body["enough"]) == ("none", None, False)
    assert body["hint"]["code"] == "not_built"
    h.store_profile(
        db, duo["dan"], h.make_profile(plays=0, source="recent_plays", warnings=["history_paused"])
    )
    body = _ok(dan.get(TASTE))
    assert body["hint"]["code"] == "nothing"
    assert body["profile"]["basis"]["warnings"] == [
        {"code": "history_paused", "message": mine.WARNINGS["history_paused"]}
    ]
    h.store_profile(db, duo["dan"], h.make_profile(plays=10, genres={h.genre(db, "Rock"): 1}), stale=True)
    body = _ok(dan.get(TASTE))
    assert body["hint"]["code"] == "little" and body["stale"] and not body["enough"]


def test_building_it_again(duo: dict[str, Any], db: Session, dispatched: Dispatched) -> None:
    dan = duo["api"]["dan"]
    for i in range(3):
        h.plays(db, duo["dan"], h.song(db, f"D{i}", artist="Dee"), 20)
    job = _ok(dan.post(f"{TASTE}/rebuild"), 202)["job"]
    assert job["kind"] == "profile" and job["yours"] and job["blend_id"] is None
    assert _ok(dan.get(TASTE))["status"] == "building"
    assert "failed" not in h.run_jobs_inline(dispatched)
    body = _ok(dan.get(TASTE))
    assert body["status"] == "ready" and [a["name"] for a in body["profile"]["now"]["artists"]] == ["Dee"]
    for _ in range(5):
        _ok(dan.post(f"{TASTE}/rebuild"), 202)
    _error(dan.post(f"{TASTE}/rebuild"), 429)
    assert (
        len(
            db.scalars(
                select(BlendJob.id).where(BlendJob.user_id == duo["dan"].id, BlendJob.status == "queued")
            ).all()
        )
        == 1
    )


def test_taking_it_along(duo: dict[str, Any], db: Session) -> None:
    ana = duo["api"]["ana"]
    include = {"artists": True, "genres": True, "history": True, "historical": True}
    response = ana.post(f"{TASTE}/export", json={"include": include, "days": 7})
    document = _ok(response)
    assert response.headers["content-disposition"].startswith('attachment; filename="sonara-taste-')
    assert response.headers["cache-control"] == "no-store"
    assert document == exchange.parse(response.content) | {"issued_at": document["issued_at"],
                                                           "expires_at": document["expires_at"]}  # fmt: skip
    assert datetime.fromisoformat(document["expires_at"]) - datetime.fromisoformat(
        document["issued_at"]
    ) == timedelta(days=7)
    assert [(a["name"], a["weight"]) for a in document["artists"]] == [("Ada", 1.0), ("Bo", 0.25)]
    assert document["recordings"] == []  # not chosen
    assert document["consent"] == {**dict.fromkeys(registry.SWITCHES, False), **include}
    assert str(duo["ana"].id) not in response.text and "ana" not in response.text.lower().replace(
        "canada", ""
    )
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "blend.taste_export"))
    assert entry is not None and "Ada" not in str(entry.details)
    _error(ana.post(f"{TASTE}/export", json={"include": {"history": True}}), 422)
    _error(ana.post(f"{TASTE}/export", json={"include": {"artists": "yes"}}), 422)
    _error(ana.post(f"{TASTE}/export", json={"include": {"artists": True, "statistics": True}}), 422)
    _error(ana.post(f"{TASTE}/export", json={"include": include, "days": 4000}), 422)
    _error(duo["api"]["dan"].post(f"{TASTE}/export", json={"include": include}), 409, "conflict")


def test_demo_guests_take_nothing_along(duo: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.core.errors import Forbidden
    from sonara.services import demo

    def refuse(user: Any, what: str) -> None:
        raise Forbidden("Not in the demo.")

    monkeypatch.setattr(demo, "refuse", refuse)
    _error(duo["api"]["ana"].post(f"{TASTE}/export", json={"include": {"artists": True}}), 403)


# --- in a Blend -----------------------------------------------------------------------------------------------------


def test_compatibility_of_a_blend(duo: dict[str, Any], db: Session, dispatched: Dispatched) -> None:
    ana, url = duo["api"]["ana"], f"{duo['url']}/compatibility"
    compare(db, dispatched, duo["blend"])
    body = _ok(ana.get(url))
    assert body["score"] > 50 and body["pairs"][0]["people"][0]["name"] == "You"
    assert {c["id"] for c in body["categories"]} == set(registry.COMPATIBILITY_CATEGORIES)
    assert body["algorithm_version"] == registry.ALGORITHM_VERSIONS["compatibility"]
    assert str(duo["ben"].id) not in json.dumps(body)  # members, never accounts
    _error(duo["api"]["dan"].get(url), 404)
    _error(duo["admin"].get(url), 404)
    _error(ana.get(f"{BLENDS}/{uuid.uuid4()}/compatibility"), 404)


def test_the_analysis_of_a_blend(duo: dict[str, Any], db: Session, dispatched: Dispatched) -> None:
    ana, url = duo["api"]["ana"], f"{duo['url']}/analysis"
    analysis.forget(db, blend_id=duo["blend"].id)
    first = _ok(ana.get(url))
    assert first["reason"]["code"] == "waiting" and first["waiting"] and first["sections"] == {}
    h.run_jobs_inline(dispatched)  # (opening the page asked for it)
    body = _ok(ana.get(url))
    assert body["reason"] is None and tuple(body["sections"]) == analysis.SECTIONS
    assert [r["item"]["track"]["title"] for r in body["sections"]["tracks"]["items"]] == ["Both"]
    assert str(duo["ben"].id) not in json.dumps(body)
    _error(duo["api"]["dan"].get(url), 404)
    _error(duo["admin"].get(url), 404)


def test_a_restricted_viewer_does_not_narrow_it_for_others(
    duo: dict[str, Any], db: Session, dispatched: Dispatched
) -> None:
    """The findings are the same whoever asks first (their session only sees their part of the library)."""
    from sonara.models import Track

    for track in db.scalars(select(Track).where(Track.title == "Live one")):
        track.explicit = True
    duo["ben"].restrictions = {"hide_explicit": True}
    db.commit()
    compare(db, dispatched, duo["blend"])
    url = f"{duo['url']}/analysis"
    his = _ok(duo["api"]["ben"].get(url))["sections"]["known"]
    assert his["items"] == [] and his["hidden"] == 1
    hers = _ok(duo["api"]["ana"].get(url))["sections"]["known"]
    assert [r["item"]["track"]["title"] for r in hers["items"]] == ["Live one"] and hers["hidden"] == 0


def test_archived_blends_can_still_be_read(duo: dict[str, Any], db: Session, dispatched: Dispatched) -> None:
    compare(db, dispatched, duo["blend"])
    _ok(duo["api"]["ana"].post(f"{duo['url']}/archive"))
    assert _ok(duo["api"]["ben"].get(f"{duo['url']}/compatibility"))["score"] is not None
    _ok(duo["api"]["ben"].get(f"{duo['url']}/analysis"))
    assert utcnow()
