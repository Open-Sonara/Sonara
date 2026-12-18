"""Sonara Time Machine (Phase 41) foundation: rollup builds, invalidation hooks, jobs, the hourly tick, pauses and
Pulse's day-precision fix.

A first use queues one ``aggregate`` job that builds every month before the watermark; history changes mark the
months they touch (widened by a day) and queue the job once per transaction; a moved watermark, a dirty month, a new
time zone or algorithm are found by ``needing_work``; deletions forget rollups; merges and purges mark the months
holding the tracks' plays. Every rebuilt answer equals the raw one.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    ListeningEvent,
    TimeMachineDay,
    TimeMachineDirty,
    TimeMachineJob,
    TimeMachineState,
    User,
)
from sonara.services import privacy, statistics
from sonara.services.migrate import history as migrate_history
from sonara.services.timemachine import aggregates, coverage, history, jobs
from tests.timemachine_helpers import (
    EAST,
    WEST,
    Play,
    make_external,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    run_jobs_inline,
    seed_events,
    set_prefs,
    set_settings,
    set_timezone,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 6, 15, 12, tzinfo=UTC)
Dispatched = list[tuple[str, dict[str, Any]]]


def west(y: int, m: int, d: int, h: int = 12, minute: int = 0) -> datetime:
    return datetime(y, m, d, h, minute, tzinfo=ZoneInfo(WEST))


def dirty(db: Session, user: User) -> set[date]:
    return set(db.scalars(select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user.id)))


def state(db: Session, user: User) -> TimeMachineState:
    row = db.get(TimeMachineState, user.id, populate_existing=True)
    assert row is not None
    return row


def tm_jobs(db: Session, user: User) -> list[TimeMachineJob]:
    return list(db.scalars(select(TimeMachineJob).where(TimeMachineJob.user_id == user.id)
                           .order_by(TimeMachineJob.created_at)))  # fmt: skip


def sent(dispatched: Dispatched) -> int:
    return sum(1 for name, _ in dispatched if name == jobs.TASK)


def plays_by_key(
    db: Session, user: User, first: date = date(2024, 1, 1), last: date = date(2026, 6, 15)
) -> dict:
    sc = history.scope(db, user, ensure=False, now=NOW)
    return {r.key: r.plays for r in history.recordings(db, sc, first, last)}


@pytest.fixture
def listener(db: Session) -> tuple[User, Any, Any]:
    user = make_user(db, "listener", tz=WEST)
    a, b = make_track(db, "Song A", artist="Alpha"), make_track(db, "Song B", artist="Beta")
    seed_events(db, user, [
        Play(west(2025, 1, 10), a), Play(west(2025, 2, 28, 23, 30), a), Play(west(2025, 3, 5), b),
        Play(west(2025, 6, 1), b), Play(west(2026, 6, 1), a),
    ])  # fmt: skip
    return user, a, b


def test_first_use_queues_one_job_that_builds_every_month(
    db: Session, listener: tuple[User, Any, Any], dispatched: Dispatched
) -> None:
    user, _, _ = listener
    sc = history.scope(db, user)  # the first use creates the state and queues the build
    assert sc.complete_through is None and sc.status == "empty"
    history.scope(db, user)
    db.commit()
    assert sent(dispatched) == 1 and [j.kind for j in tm_jobs(db, user)] == ["aggregate"]
    assert run_jobs_inline(dispatched) == ["completed"]
    row = state(db, user)
    today = datetime.now(UTC).astimezone(ZoneInfo(WEST)).date()
    assert row.status == "ready" and row.complete_through == aggregates.watermark(today) and row.tz == WEST
    assert row.coverage["events"] == 5 and row.last_built_at is not None
    assert (
        db.scalar(select(func.count()).select_from(TimeMachineDay).where(TimeMachineDay.user_id == user.id))
        == 5
    )
    [job] = tm_jobs(db, user)
    assert job.status == "completed" and job.result["full"] is True and job.result["months"] >= 18
    assert not aggregates.needing_work(db)  # nothing left: the hourly tick stays quiet
    assert jobs.tick(db)["aggregate"] == 0


def test_a_job_that_waits_keeps_the_first_count_it_queued(
    db: Session, listener: tuple[User, Any, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ctx.wait`` commits the job's work before parking it: the first count that the handler's first
    ``history.scope`` queued stays queued, runs, and wakes the waiting job (it used to be rolled back)."""
    from sonara.services.timemachine import eras

    user, _, _ = listener
    runs: list[str] = []

    def handler(ctx: jobs.JobContext) -> dict[str, Any]:
        sc = history.scope(ctx.db, ctx.user)  # the first use: creates the state, queues the count
        if sc.complete_through is None:
            runs.append("waited")
            ctx.wait("rollups", retry_in=timedelta(minutes=5))
        runs.append("read")
        return {"read": True}

    monkeypatch.setitem(jobs._handlers, "eras", handler)
    job = jobs.create(db, "eras", user_id=user.id, job_key=eras.job_key(user.id))
    db.commit()
    assert db.get(TimeMachineState, user.id) is None
    # the job waits, the count runs and wakes it, the job reads
    assert run_jobs_inline(dispatched) == ["waiting", "completed", "completed"]
    assert runs == ["waited", "read"]
    assert [j.kind for j in tm_jobs(db, user)] == ["eras", "aggregate"]
    db.expire_all()
    assert job.status == "completed" and job.result == {"read": True} and job.waiting_for is None
    assert state(db, user).status == "ready"


def test_watermark_and_dirty_months(db: Session, listener: tuple[User, Any, Any]) -> None:
    user, _, b = listener
    assert aggregates.watermark(date(2026, 6, 15)) == date(2026, 5, 1)
    assert aggregates.watermark(date(2026, 3, 3)) == date(2026, 1, 1)  # 32 days back is 30 January
    first = rebuild_now(db, user, now=NOW)
    assert first["full"] and state(db, user).complete_through == date(2026, 5, 1)
    # a month later the watermark moves on: only the two months it passes are built
    later = NOW + timedelta(days=61)
    assert user.id in aggregates.needing_work(db, now=later)
    moved = rebuild_now(db, user, now=later)
    assert (moved["full"], moved["months"]) == (False, 2) and state(db, user).complete_through == date(
        2026, 7, 1
    )
    # a change marks the months it touches, widened by a day for time zones, and queues one job per transaction
    seed_events(db, user, [Play(west(2025, 3, 1, 0, 30), b)])
    aggregates.invalidate_at(db, user.id, [west(2025, 3, 1, 0, 30)])
    aggregates.invalidate_at(db, user.id, [west(2025, 3, 2)])
    db.commit()
    assert dirty(db, user) == {date(2025, 2, 1), date(2025, 3, 1)}
    assert [(j.kind, j.status, j.origin) for j in tm_jobs(db, user)] == [("aggregate", "queued", "system")]
    assert plays_by_key(db, user)[f"t:{b.id}"] == 3  # read raw at once
    rebuilt = rebuild_now(db, user, now=later)
    assert (rebuilt["full"], rebuilt["months"]) == (False, 2) and not dirty(db, user)
    assert plays_by_key(db, user)[f"t:{b.id}"] == 3
    # people who never used Time Machine aren't marked (their first use builds from scratch)
    other = make_user(db, "newcomer")
    seed_events(db, other, [Play(west(2025, 3, 1), b)])
    aggregates.invalidate_at(db, other.id, [west(2025, 3, 1)])
    db.commit()
    assert not dirty(db, other) and db.get(TimeMachineState, other.id) is None and not tm_jobs(db, other)


def test_a_new_time_zone_rebuilds_everything(db: Session, listener: tuple[User, Any, Any]) -> None:
    user, a, _ = listener
    src = make_source(db, user, "Last.fm", "lastfm")
    seed_events(db, user, [Play(date(2025, 3, 1), a, source=src)])  # day precision: stays 1 March everywhere
    rebuild_now(db, user, now=NOW)
    set_timezone(db, user, EAST)
    sc = history.scope(db, user, ensure=False, now=NOW)
    assert sc.complete_through is None and sc.tz == EAST  # the rollups were built in another zone: read raw
    raw = [(d.day, d.source_key, d.plays) for d in history.days(db, sc, date(2025, 1, 1), date(2025, 12, 31))]
    assert (date(2025, 3, 1), "native", 1) in raw  # 28 February 23:30 in Los Angeles is 1 March in Auckland
    assert (date(2025, 3, 1), str(src.id), 1) in raw
    assert user.id in aggregates.needing_work(db, now=NOW)
    result = rebuild_now(db, user, now=NOW)
    assert result["full"] and state(db, user).tz == EAST
    sc = history.scope(db, user, ensure=False, now=NOW)
    assert sc.complete_through == date(2026, 5, 1)
    assert [
        (d.day, d.source_key, d.plays) for d in history.days(db, sc, date(2025, 1, 1), date(2025, 12, 31))
    ] == raw


def test_deleting_history_forgets_rollups(db: Session, listener: tuple[User, Any, Any]) -> None:
    user, a, b = listener
    rebuild_now(db, user, now=NOW)
    privacy.delete_history(db, user, since=west(2025, 6, 1, 0))
    db.commit()
    marked = dirty(db, user)
    assert min(marked) == date(2025, 5, 1) and date(2025, 6, 1) in marked and date(2025, 3, 1) not in marked
    assert plays_by_key(db, user) == {f"t:{a.id}": 2, f"t:{b.id}": 1}  # the deleted months read raw at once
    rebuild_now(db, user, now=NOW)
    assert plays_by_key(db, user) == {f"t:{a.id}": 2, f"t:{b.id}": 1}
    privacy.delete_history(db, user)
    db.commit()
    row = state(db, user)
    assert row.complete_through is None and not dirty(db, user)
    assert not db.scalar(
        select(func.count()).select_from(TimeMachineDay).where(TimeMachineDay.user_id == user.id)
    )
    assert plays_by_key(db, user) == {}


def test_merges_relinks_and_purges_mark_the_months_holding_the_plays(
    db: Session, listener: tuple[User, Any, Any]
) -> None:
    user, a, b = listener
    src = make_source(db, user)
    ext = make_external(db, "Song B", ["Beta"])
    [imported, *_] = seed_events(db, user, [
        Play(west(2025, 4, 10), None, external=ext, title="Song B", artist="Beta", source=src),
        Play(west(2025, 3, 5, 12, 1), b, source=src),
    ])  # fmt: skip
    rebuild_now(db, user, now=NOW)
    # invalidate_tracks: every month holding the tracks' plays (merges and purges call it before the change)
    assert aggregates.invalidate_tracks(db, [b.id]) == 1
    db.commit()
    assert dirty(db, user) == {
        date(2025, 3, 1),
        date(2025, 5, 1),
        date(2025, 6, 1),
    }  # 1 June widened to 31 May
    rebuild_now(db, user, now=NOW)
    # a reference recording matched later: relinking its plays marks their months
    ext.local_track_id = b.id
    db.commit()
    assert migrate_history.relink(db, user.id) == 1
    db.commit()
    assert dirty(db, user) == {date(2025, 4, 1)}
    assert plays_by_key(db, user)[f"t:{b.id}"] == 4 and f"x:{ext.id}" not in plays_by_key(db, user)
    rebuild_now(db, user, now=NOW)
    # a review decision merges an imported play into a native one
    native_march = db.scalar(select(ListeningEvent.id).where(ListeningEvent.user_id == user.id,
                                                             ListeningEvent.origin.is_(None),
                                                             ListeningEvent.track_id == b.id))  # fmt: skip
    duplicate = db.scalar(select(ListeningEvent.id).where(ListeningEvent.user_id == user.id,
                                                          ListeningEvent.origin == "migration",
                                                          ListeningEvent.id != imported))  # fmt: skip
    assert native_march is not None and duplicate is not None
    migrate_history.merge_events(db, duplicate, native_march)
    db.commit()
    assert dirty(db, user) == {date(2025, 3, 1)}
    assert plays_by_key(db, user)[f"t:{b.id}"] == 3
    # after_history_change: an import's periods (and nothing for imported totals, which only refresh coverage)
    rebuild_now(db, user, now=NOW)
    migrate_history.after_history_change(
        db, user.id, track_ids=[a.id], spans=[(date(2025, 1, 10), date(2025, 1, 10))]
    )
    db.commit()
    assert dirty(db, user) == {date(2025, 1, 1)}
    assert [j.status for j in tm_jobs(db, user)] == ["queued"]  # one job for the whole sequence (none ran)


def test_the_tick_queues_people_who_need_work_and_reconcile_requeues_lost_jobs(
    db: Session, listener: tuple[User, Any, Any], dispatched: Dispatched
) -> None:
    user, _, _ = listener
    rebuild_now(db, user, now=NOW)
    later = NOW + timedelta(days=40)
    assert jobs.tick(db, now=later) == {"aggregate": 1, "daily": 0, "delivered": 0}
    db.commit()
    assert sent(dispatched) == 1
    assert jobs.tick(db, now=later) == {
        "aggregate": 0,
        "daily": 0,
        "delivered": 0,
    }  # active: not queued twice
    # a lost message (queued for a while, never picked up) is sent again
    [job] = tm_jobs(db, user)
    job.created_at = job.created_at - timedelta(hours=1)
    db.commit()
    assert jobs.reconcile(db) == 1
    db.commit()
    assert sent(dispatched) == 2
    assert run_jobs_inline(dispatched) == ["completed", "skipped"]
    # the rollups are everyone's (Statistics, Rewind and Insights read them): they're kept up while Time Machine is off,
    # for the person or for the server
    set_prefs(db, user, enabled=False)
    for _ in range(2):
        aggregates.invalidate_at(db, user.id, [west(2025, 3, 5)], queue_job=False)
        db.commit()
        assert aggregates.needing_work(db, now=later) == [user.id]
        assert jobs.tick(db, now=later)["aggregate"] == 1
        db.commit()
        assert run_jobs_inline(dispatched) == ["completed"]
        assert dirty(db, user) == set()
        set_prefs(db, user, enabled=True)
        set_settings(db, enabled=False)


def test_history_pauses_are_recorded(db: Session, listener: tuple[User, Any, Any]) -> None:
    user, _, _ = listener
    coverage.record_pause(db, user.id, enabled=False, at=datetime(2025, 8, 1, tzinfo=UTC))
    coverage.record_pause(db, user.id, enabled=False, at=datetime(2025, 8, 2, tzinfo=UTC))  # already paused
    coverage.record_pause(db, user.id, enabled=True, at=datetime(2025, 9, 1, tzinfo=UTC))
    coverage.record_pause(db, user.id, enabled=True, at=datetime(2025, 9, 2, tzinfo=UTC))  # already on
    coverage.record_pause(db, user.id, enabled=False, at=datetime(2026, 1, 1, tzinfo=UTC))
    db.commit()
    sc = history.scope(db, user, ensure=False, now=NOW)
    assert coverage.pauses(db, sc) == [{"from": "2025-08-01T00:00:00Z", "to": "2025-09-01T00:00:00Z"},
                                       {"from": "2026-01-01T00:00:00Z", "to": None}]  # fmt: skip
    summary = coverage.summary(db, sc)
    assert summary["pauses_known_from"] == coverage.PAUSES_KNOWN_FROM and len(summary["pauses"]) == 2


def test_pulse_keeps_day_precision_plays_on_their_date(db: Session) -> None:
    user = make_user(db, "pulse", tz=WEST)
    track = make_track(db, "Daily", artist="Someone")
    src = make_source(db, user, "Last.fm", "lastfm")
    seed_events(db, user, [Play(date(2025, 3, 1), track, source=src, played_ms=200_000) for _ in range(2)]
                + [Play(west(2025, 3, 1, 20), track)])  # fmt: skip
    march = statistics.period(db, user, year=2025, month=3, tz=WEST, now=NOW)
    february = statistics.period(db, user, year=2025, month=2, tz=WEST, now=NOW)
    days = {d["key"]: d["plays"] for d in statistics.history(db, user, march, "day")}
    assert days["2025-03-01"] == 3 and sum(days.values()) == 3
    assert sum(d["plays"] for d in statistics.history(db, user, february, "day")) == 0
    assert sum(h["plays"] for h in statistics.history(db, user, march, "hour")) == 1  # no hour for a date
    assert statistics.busiest_day(db, user, march)["key"] == "2025-03-01"  # type: ignore[index]
