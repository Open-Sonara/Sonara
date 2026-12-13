"""Sonara Time Machine automation against the other builders' real functions (Phase 41, builder BA). Each test
skips while a function it needs is still a stub (``NotImplementedError``: its builder's work isn't merged) and runs
as soon as it is: the daily run with BM's On This Day and BR's milestones and rediscovery, and the Flow actions with
BM's soundtracks, playlists and equivalents."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import TimeMachineJob, TimeMachineMixSnapshot, User
from sonara.services import hooks
from sonara.services.timemachine import jobs
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import one_action
from tests.timemachine_helpers import (
    WEST,
    Play,
    make_track,
    make_user,
    rebuild_now,
    run_jobs_inline,
    seed_events,
    set_prefs,
    set_timezone,
)

pytestmark = pytest.mark.integration
Dispatched = list[tuple[str, dict[str, Any]]]
DAY = date(2026, 6, 15)


def needs(result: dict[str, Any], *steps: str) -> None:
    for step in steps:
        if result.get(step) == {"status": "not_available"}:
            pytest.skip(f"the daily run's {step} step needs another builder's work (not merged yet)")


def test_the_daily_run_with_the_real_on_this_day_and_milestones(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(hooks, "emit", lambda db_, name, payload, **_: seen.append((name, payload)))
    monkeypatch.setattr(hooks, "wanted", lambda db_, name: True)
    ana = make_user(db, "ana", tz=WEST)
    song = make_track(db, "Teardrop", artist="Massive Attack")
    seed_events(db, ana, [Play(datetime(2016, 6, 15, 18, tzinfo=UTC), song),
                          Play(datetime(2016, 6, 15, 19, tzinfo=UTC), song),
                          Play(datetime(2026, 6, 1, 18, tzinfo=UTC), song)])  # fmt: skip
    rebuild_now(db, ana, now=datetime(2026, 6, 15, 19, tzinfo=UTC))
    set_prefs(db, ana, notifications=True)
    run_jobs_inline(dispatched)  # whatever the rebuild queued (milestones, once BR's job exists)
    seen.clear()
    job = jobs.create(db, "daily", user_id=ana.id, job_key=f"daily:{ana.id}", origin="system",
                      params={"date": DAY.isoformat(), "previous": None})  # fmt: skip
    db.commit()
    assert run_jobs_inline(dispatched)[0] == "completed"
    db.expire_all()
    done = db.get(TimeMachineJob, job.id)
    assert done is not None
    result = dict(done.result or {})
    assert {"status": "failed"} not in result.values(), result
    needs(result, "on_this_day")
    assert result["on_this_day"] == {"years": 1, "recordings": 1}
    available = [p for name, p in seen if name == "timemachine.memory_available"]
    assert available == [{"date": "2026-06-15", "years": [2016], "recordings": 1}]
    needs(result, "anniversaries", "rediscovered")
    reached = [p for name, p in seen if name == "timemachine.anniversary_reached"]
    assert len(reached) <= 3 and all(p["years"] == 10 for p in reached)


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def act(api: ApiClient, dispatched: Dispatched, type_name: str, **config: Any) -> dict[str, Any]:
    step = one_action(api, dispatched, type_name, **config)
    if step["state"] == "failed" and step["error"]["code"] == "unavailable":
        pytest.skip(f"{type_name} needs another builder's work (not merged yet)")
    assert step["state"] in ("completed", "waiting"), step
    return step


def test_flow_soundtracks_with_the_real_generator(
    admin: ApiClient, db: Session, dispatched: Dispatched
) -> None:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    set_timezone(db, user, WEST)
    songs = [make_track(db, f"Song {n}", artist=f"Band {n % 3}") for n in range(6)]
    seed_events(db, user, [Play(datetime(2016, 3, 1 + n, 18, tzinfo=UTC), song)
                           for n, song in enumerate(songs) for _ in range(n + 1)])  # fmt: skip
    step = act(admin, dispatched, "action.timemachine.generate_soundtrack", strategy="most_played",
               periods="year:2016", max_tracks=5, save=True, wait=True)  # fmt: skip
    if step["state"] == "waiting":
        run_jobs_inline(dispatched)
        pytest.skip("the soundtrack ran as a job: covered by the job-waiting test with a fake")
    out = step["output"]
    snapshot = db.get(TimeMachineMixSnapshot, out["snapshot_id"])
    assert snapshot is not None and snapshot.user_id == user.id and out["playlist_id"]
    equivalent = act(admin, dispatched, "condition.timemachine.has_equivalent", recording=f"t:{songs[0].id}")
    assert equivalent["output"]["result"] is True and equivalent["output"]["track_id"] == str(songs[0].id)
    # an artist's journey through the whole history (no periods): the Artist Anniversary template relies on it
    journey = act(admin, dispatched, "action.timemachine.generate_soundtrack", strategy="artist_journey",
                  artist=str(songs[5].artist_links[0].artist_id), max_tracks=5)  # fmt: skip
    assert journey["output"]["job_id"] or journey["output"]["snapshot_id"]
