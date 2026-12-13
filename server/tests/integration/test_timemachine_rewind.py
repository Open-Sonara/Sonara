"""Sonara Time Machine (Phase 41, BV) historical Rewind: a Rewind for any period with a title, coverage and where its
plays came from; a milestones card when Time Machine's milestones exist; decades (exactly ten years) and long periods
built by a ``rewind`` job; saved reports (``kind=custom``, ``saved:`` keys) listed, read, replaced only when
confirmed and deleted; kept out of Rewind's own archive and ``finalize_due``; shares redacted; other people's 404."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import RewindReport, User
from sonara.services.rewind import report
from sonara.services.timemachine import rewind, shares
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import (
    PASSWORD,
    WEST,
    Play,
    make_source,
    make_track,
    make_user,
    run_jobs_inline,
    seed_events,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


def west(y: int, m: int, d: int, h: int = 12) -> datetime:
    return datetime(y, m, d, h, tzinfo=ZoneInfo(WEST))


@pytest.fixture
def ana(client: TestClient, db: Session) -> dict[str, Any]:
    complete_setup(client)
    user = make_user(db, "ana", tz=WEST)
    songs = [make_track(db, f"Song {i}", artist="Band", album=None) for i in range(3)]
    spotify = make_source(db, user, "Spotify")
    plays = [Play(west(2025, 3, d), songs[d % 3]) for d in range(1, 11)]
    plays += [
        Play(west(2025, 3, 20), songs[0], source=spotify),
        Play(west(2025, 3, 21), songs[0], source=spotify),
    ]
    seed_events(db, user, plays)
    api = login(TestClient(client.app, base_url="http://testserver"), "ana", PASSWORD)
    return {"api": api, "user": user, "client": client, "spotify": spotify}


def _generate(api: ApiClient, period: str) -> Any:
    return api.post(f"{TM}/rewind/generate", json={"period": period})


def test_generate_titles_coverage_and_provenance(
    ana: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    api: ApiClient = ana["api"]
    r = _generate(api, "month:2025-03")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True and body["kind"] == "custom" and body["saved"] is False
    assert body["totals"]["plays"] == 12  # imported plays count (Time Machine's choice of sources)
    historical = body["historical"]
    assert historical["title"] == "March 2025 Rewind" and historical["period"]["spec"] == "month:2025-03"
    assert (
        historical["coverage"]["state"] in ("sufficient", "partial")
        and historical["coverage"]["counts"]["plays"] == 12
    )
    sources = {s["kind"]: s for s in historical["sources"]}
    assert sources["native"]["plays"] == 10 and sources["native"]["name"] == "Played in Sonara"
    assert sources["imported"]["plays"] == 2 and sources["imported"]["name"] == "Spotify"
    assert not [c for c in body["cards"] if c["type"] == "milestones"]  # milestones aren't there yet
    assert _generate(api, "year:2025").json()["historical"]["title"] == "Rewind 2025"
    assert _generate(api, "season:2025-spring").json()["historical"]["title"] == "Spring 2025 Rewind"
    empty = _generate(api, "month:2024-03").json()
    assert empty["available"] is False and empty["cards"] == []
    # imported history left out of Time Machine: only Sonara's plays
    assert api.put(f"{API}/me/history/imported", json={"timemachine": False}).status_code == 200
    assert _generate(api, "month:2025-03").json()["totals"]["plays"] == 10

    # once Time Machine's milestones exist, the card lists those of the period
    from sonara.services.timemachine import milestones

    found = [SimpleNamespace(id=uuid.uuid4(), kind="plays_100", label="Your 100th play",
                             occurred_at=datetime(2025, 3, 5, tzinfo=UTC), precision="second")]  # fmt: skip
    seen: list[Any] = []
    monkeypatch.setattr(milestones, "list_milestones", lambda db, user, **kw: seen.append(kw) or found)
    card = next(c for c in _generate(api, "month:2025-03").json()["cards"] if c["type"] == "milestones")
    assert card["items"][0]["label"] == "Your 100th play" and card["count"] == 1
    assert str(seen[0]["first"]) == "2025-03-01" and str(seen[0]["last"]) == "2025-03-31"


def test_decades_and_long_periods_run_as_jobs(
    ana: dict[str, Any], db: Session, dispatched: list[Any]
) -> None:
    api: ApiClient = ana["api"]
    r = _generate(api, "decade:2020")  # 3,653 days: allowed (TD32), and long: a job
    assert r.status_code == 202, r.text
    job = r.json()["job"]
    assert job["kind"] == "rewind"
    assert set(run_jobs_inline(dispatched)) == {"completed"}  # with the first rollup build
    done = api.get(f"{TM}/jobs/{job['id']}").json()
    assert (
        done["status"] == "completed"
        and done["result"]["report"]["historical"]["title"] == "The 2020s Rewind"
    )
    assert done["result"]["report"]["totals"]["plays"] == 12
    saved = api.post(f"{TM}/rewind/save", json={"period": "decade:2020", "job_id": job["id"]})
    assert saved.status_code == 201, saved.text
    assert saved.json()["label"] == "The 2020s Rewind" and saved.json()["totals"]["plays"] == 12
    # a job of another period can't be saved as this one
    assert (
        api.post(f"{TM}/rewind/save", json={"period": "decade:2010", "job_id": job["id"]}).status_code == 422
    )
    # saving a long period without a finished job queues one that saves
    queued = api.post(
        f"{TM}/rewind/save", json={"period": "range:2020-01-01..2025-12-31", "label": "Six years"}
    )
    assert queued.status_code == 202, queued.text
    assert run_jobs_inline(dispatched) == ["completed"]
    result = api.get(f"{TM}/jobs/{queued.json()['job']['id']}").json()["result"]
    assert result["saved"] is True
    assert api.get(f"{TM}/rewind/{result['report_id']}").json()["label"] == "Six years"
    too_long = _generate(api, "range:2000-01-01..2011-01-01")
    assert too_long.status_code == 422, too_long.text


def test_saved_reports_never_overwrite_and_stay_out_of_rewind(ana: dict[str, Any], db: Session) -> None:
    api: ApiClient = ana["api"]
    user: User = ana["user"]
    first = api.post(f"{TM}/rewind/save", json={"period": "month:2025-03", "label": "  My   March  "})
    assert first.status_code == 201, first.text
    saved = first.json()
    assert saved["label"] == "My March" and saved["saved"] is True and saved["id"]
    again = api.post(f"{TM}/rewind/save", json={"period": "month:2025-03"}).json()
    assert (
        again["id"] != saved["id"] and again["label"] == "March 2025 Rewind"
    )  # a new row, never an overwrite
    rows = list(db.scalars(select(RewindReport).where(RewindReport.user_id == user.id)))
    assert [r.kind for r in rows] == ["custom", "custom"]
    assert all(r.period_key.startswith("saved:") and len(r.period_key) == 18 for r in rows)
    refused = api.post(f"{TM}/rewind/save", json={"period": "month:2025-03", "replace_id": saved["id"]})
    assert refused.status_code == 409 and refused.json()["error"]["details"]["reason"] == "confirm_replace"
    replaced = api.post(f"{TM}/rewind/save", json={"period": "season:2025-spring", "label": "Spring",
                                                   "replace_id": saved["id"], "confirm_replace": True})  # fmt: skip
    assert replaced.status_code == 201 and replaced.json()["id"] == saved["id"]
    assert (
        replaced.json()["label"] == "Spring" and replaced.json()["historical"]["period"]["kind"] == "season"
    )
    listed = api.get(f"{TM}/rewind").json()
    assert listed["total"] == 2 and {i["label"] for i in listed["items"]} == {"Spring", "March 2025 Rewind"}
    assert listed["items"][0]["plays"] == 12

    # Rewind's own archive, stored periods and finalize_due leave saved reports alone
    assert api.get(f"{API}/rewind/archive").json()["items"] == []
    db.expire_all()
    before = {r.id: (r.generated_at, r.period_key) for r in rows}
    report.finalize_due(db, now=datetime(2025, 4, 2, 12, tzinfo=UTC))
    db.commit()
    db.expire_all()
    after = {r.id: (r.generated_at, r.period_key) for r in db.scalars(select(RewindReport).where(
        RewindReport.user_id == user.id, RewindReport.kind == "custom"))}  # fmt: skip
    assert after == before
    stored = [r.kind for r in db.scalars(select(RewindReport).where(RewindReport.user_id == user.id,
                                                                    RewindReport.kind != "custom"))]  # fmt: skip
    assert "month" in stored  # March 2025 was stored by finalize_due, apart from the saved ones
    archive = api.get(f"{API}/rewind/archive").json()["items"]
    assert archive and all(i["kind"] != "custom" for i in archive)
    assert api.get(f"{API}/rewind/saved:{rows[0].period_key[6:]}").status_code == 422

    # too little listening can't be saved
    thin = api.post(f"{TM}/rewind/save", json={"period": "month:2024-03"})
    assert thin.status_code == 409 and thin.json()["error"]["details"]["reason"] == "too_little_listening"

    # another person: 404 everywhere
    make_user(db, "bob", tz=WEST)
    bo = login(TestClient(ana["client"].app, base_url="http://testserver"), "bob", PASSWORD)
    assert bo.get(f"{TM}/rewind").json()["items"] == []
    assert bo.get(f"{TM}/rewind/{saved['id']}").status_code == 404
    assert bo.delete(f"{TM}/rewind/{saved['id']}").status_code == 404
    assert bo.post(f"{TM}/rewind/save", json={"period": "month:2025-03", "replace_id": saved["id"],
                                              "confirm_replace": True}).status_code == 404  # fmt: skip
    assert api.delete(f"{TM}/rewind/{saved['id']}").status_code == 204
    assert api.get(f"{TM}/rewind/{saved['id']}").status_code == 404
    assert db.scalar(select(func.count()).select_from(RewindReport).where(RewindReport.kind == "custom")) == 1


def test_share_snapshot_is_redacted(ana: dict[str, Any], db: Session) -> None:
    api: ApiClient = ana["api"]
    user: User = ana["user"]
    saved = api.post(f"{TM}/rewind/save", json={"period": "month:2025-03"}).json()
    build = shares.subject("rewind")
    assert build is not None
    full = build(db, user, uuid.UUID(saved["id"]), {})
    assert full["kind"] == "rewind" and full["name"] == "March 2025 Rewind" and full["totals"]["plays"] == 12
    assert any(c["type"] == "listening_time" for c in full["cards"])
    assert {s.get("name") for s in full["sources"]} == {"Played in Sonara", "Spotify"}
    assert "quality_insights" not in full and "metrics" not in full
    quiet = build(db, user, uuid.UUID(saved["id"]), {"durations": True, "exact_timestamps": True,
                                                     "source_names": True})  # fmt: skip
    assert not any(c["type"] == "listening_time" for c in quiet["cards"])
    assert "listening_ms" not in quiet["totals"]
    assert all("name" not in s for s in quiet["sources"])
    first = next((c for c in quiet["cards"] if c["type"] == "first_track"), None)
    assert first is None or len(first["played_at"]) == 10
    other = make_user(db, "cyd", tz=WEST)
    from sonara.core.errors import NotFound

    with pytest.raises(NotFound):
        build(db, other, uuid.UUID(saved["id"]), {})
    assert rewind.title(rewind.Period("ago:3y", "ago", datetime(2022, 1, 1).date(), datetime(2022, 1, 30).date(),
                                      "3 years ago: around 15 January 2022", "range")) == "Rewind: 3 years ago"  # fmt: skip
