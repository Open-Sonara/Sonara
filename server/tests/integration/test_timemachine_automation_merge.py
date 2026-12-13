"""Sonara Time Machine automation against the other areas' real functions (Phase 41): the daily run with the real On
This Day, milestones and rediscovery, and the Flow actions with the real soundtracks, playlists and equivalents."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import TimeMachineJob, TimeMachineMixSnapshot, User
from sonara.services import hooks
from sonara.services.timemachine import jobs, milestones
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
    run_jobs_inline(dispatched)  # whatever the rebuild queued
    milestones.compute(db, ana)  # the first known listen, ten years before the run's date
    db.commit()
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
    assert result["on_this_day"] == {"years": 1, "recordings": 1}
    available = [p for name, p in seen if name == "timemachine.memory_available"]
    assert available == [{"date": "2026-06-15", "years": [2016], "recordings": 1}]
    reached = [p for name, p in seen if name == "timemachine.anniversary_reached"]
    assert 1 <= len(reached) <= 3 and all(p["years"] == 10 for p in reached)
    assert reached[0]["kind"] == "first_event" and reached[0]["date"] == "2016-06-15"
    assert isinstance(result["rediscovered"]["rediscovered"], int) and result["refresh"] == {
        "refreshed": 0,
        "failed": 0,
    }


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def act(api: ApiClient, dispatched: Dispatched, type_name: str, **config: Any) -> dict[str, Any]:
    step = one_action(api, dispatched, type_name, **config)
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
    assert step["state"] == "completed", step  # one month of history: generated inline
    out = step["output"]
    snapshot = db.get(TimeMachineMixSnapshot, out["snapshot_id"])
    assert snapshot is not None and snapshot.user_id == user.id and out["playlist_id"]
    assert {k: out["counts"][k] for k in ("added", "unmatched", "skipped")} == {"added": 5, "unmatched": 0,
                                                                                "skipped": 0}  # fmt: skip
    equivalent = act(admin, dispatched, "condition.timemachine.has_equivalent", recording=f"t:{songs[0].id}")
    assert equivalent["output"]["result"] is True and equivalent["output"]["track_id"] == str(songs[0].id)
    # an artist's journey through the whole history (no periods): the Artist Anniversary template relies on it
    journey = act(admin, dispatched, "action.timemachine.generate_soundtrack", strategy="artist_journey",
                  artist=str(songs[5].artist_links[0].artist_id), max_tracks=5)  # fmt: skip
    assert journey["output"]["job_id"] or journey["output"]["snapshot_id"]
