"""Phase 43: what the server counts about itself (``services/metrics.py``, ``services/counters.py``): counts from Redis
into ``server_metric_days`` exactly once, what a dimension may hold, background tasks, the samples of streams and
queues, and Sonara Flow's runs kept after the runs are deleted."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import FlowExecution, ServerMetricDay, User
from sonara.services import counters, metrics, server_samples
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_helpers import create, manual_graph, node, run

pytestmark = pytest.mark.integration


def today() -> date:
    return utcnow().date()


def flush() -> int:
    with session_scope() as db:
        return metrics.flush(db)


def stored(db: Session) -> dict[tuple[str, ...], tuple[int, int, int]]:
    db.rollback()
    return {
        (r.metric, r.d1, r.d2, r.d3): (r.count, r.sum_ms, r.max_ms)
        for r in db.scalars(select(ServerMetricDay))
    }


def test_counts_reach_the_table_once_and_are_readable_before_that(db: Session) -> None:
    for ms in (1200, 300, 4000):
        metrics.count("transcode", "opus", "made", "cache", ms=ms)
    metrics.count("transcode", "mp3", "failed", "cache")
    metrics.count("transcode", "opus", "hit", "cache", n=5)

    waiting = metrics.days(db, "transcode", today(), today())
    assert [(r["codec"], r["outcome"], r["count"], r["sum_ms"], r["max_ms"]) for r in waiting] == [
        ("mp3", "failed", 1, 0, 0), ("opus", "hit", 5, 0, 0), ("opus", "made", 3, 5500, 4000)]  # fmt: skip
    assert metrics.first_day(db, "transcode") == today() and metrics.first_day(db, "task") is None

    assert flush() == 3 and flush() == 0
    assert stored(db)[("transcode", "opus", "made", "cache")] == (3, 5500, 4000)
    assert metrics.days(db, "transcode", today(), today()) == waiting
    assert not [k for k in get_redis().keys("metrics:*") if k.startswith("metrics:20")]

    metrics.count("transcode", "opus", "made", "cache", ms=9000)  # both: what's stored and what's waiting
    (total,) = metrics.days(
        db, "transcode", today(), today(), group_by=(), where={"outcome": ["made", "failed"]}
    )
    assert total == {"count": 5, "sum_ms": 14500, "max_ms": 9000}
    by_codec = metrics.days(db, "transcode", today(), today(), group_by=("codec",))
    assert [(r["codec"], r["count"]) for r in by_codec] == [("mp3", 1), ("opus", 9)]
    assert metrics.days(db, "transcode", today() - timedelta(days=9), today() - timedelta(days=1)) == []
    assert metrics.first_day(db) == today()
    with pytest.raises(ValueError, match="person"):
        metrics.days(db, "transcode", today(), today(), group_by=("person",))
    with pytest.raises(ValueError, match="nothing"):
        metrics.days(db, "nothing", today(), today())


def test_a_dimension_holds_nothing_that_is_not_on_its_list(db: Session) -> None:
    """Whatever a client sends, the table stays small and says nothing about a person or a file."""
    metrics.count("playback_error", "web", "proxied", "DECODE_ERROR")
    metrics.count("playback_error", "subsonic:Some App", "Midnight City.flac", str(uuid.uuid4()))
    metrics.count("playback_error", "evil|x|y", None, "")
    metrics.count("playback_start", "desktop", "client_cache", "local", ms=140)
    metrics.count("range_request", "audio", "local", "range")
    metrics.count("task", "no.such.task", "failed")
    metrics.count("queue_depth", "somebody", ms=3)
    for wrong in (("playback_error", "a", "b", "c", "d"), ("not_a_metric",), ("flow_run", "x", "y", "z")):
        metrics.count(*wrong)  # nothing is counted, nothing is raised
    metrics.count("transcode", "opus", "hit", "cache", n=0)
    flush()
    assert set(stored(db)) == {
        ("playback_error", "web", "proxied", "decode"),
        ("playback_error", "subsonic", "other", "other"),
        ("playback_error", "other", "unknown", "unknown"),
        ("playback_start", "desktop", "client_cache", "local"),
        ("range_request", "audio", "local", "range"),
        ("task", "other", "failed", ""),
        ("queue_depth", "other", "", ""),
    }


def test_once_and_seen(db: Session) -> None:
    metrics.count("transcode", "opus", "made", "cache", seen="a")
    for _ in range(5):
        metrics.count("transcode", "opus", "hit", "cache", once="a")  # the rest of the play that made it
        metrics.count("transcode", "opus", "hit", "cache", once="b")  # many requests of one play
    rows = metrics.days(db, "transcode", today(), today(), group_by=("outcome",))
    assert {r["outcome"]: r["count"] for r in rows} == {"hit": 1, "made": 1}


def test_a_flush_that_fails_keeps_the_counts(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    metrics.count("range_request", "audio", "local", "full", n=3)
    db.rollback()
    assert metrics.flush(db) == 1
    db.rollback()  # the flush's transaction doesn't make it
    assert stored(db) == {}
    metrics.count("range_request", "audio", "local", "full")
    assert flush() == 2  # what the first one had taken, and what came since
    assert stored(db) == {("range_request", "audio", "local", "full"): (4, 0, 0)}

    real = metrics.add
    metrics.count("range_request", "audio", "local", "full", n=10)
    with monkeypatch.context() as patch:
        patch.setattr(metrics, "add", lambda *a: real(*a) and 1 / 0)
        assert flush() == 0  # the table refused them: kept, and still read
    (row,) = metrics.days(db, "range_request", today(), today())
    assert row["count"] == 14
    flush()
    assert stored(db) == {("range_request", "audio", "local", "full"): (14, 0, 0)}


def test_a_process_that_ends_after_the_commit_does_not_count_twice(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    metrics.count("range_request", "audio", "local", "full", n=3)
    with monkeypatch.context() as patch:
        patch.setattr(counters, "_after_commit", lambda *a: None)  # it never got to delete them
        assert flush() == 1
    assert get_redis().smembers("metrics:flushing")
    assert flush() == 0 and not get_redis().smembers("metrics:flushing")
    assert stored(db) == {("range_request", "audio", "local", "full"): (3, 0, 0)}


def test_counts_that_arrive_during_a_flush_wait_for_the_next(db: Session) -> None:
    metrics.count("range_request", "audio", "local", "full")
    with session_scope() as writing:
        metrics.flush(writing)
        metrics.count("range_request", "audio", "local", "full", n=5)
        with session_scope() as other:  # two flushes at once: the second leaves it alone
            assert metrics.flush(other) == 0
    assert stored(db) == {("range_request", "audio", "local", "full"): (1, 0, 0)}
    flush()
    assert stored(db) == {("range_request", "audio", "local", "full"): (6, 0, 0)}


def test_yesterdays_counts_go_to_yesterday(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    yesterday = utcnow() - timedelta(days=1)
    with monkeypatch.context() as patch:
        patch.setattr(counters, "utcnow", lambda: yesterday)
        metrics.count("range_request", "audio", "local", "full")
    metrics.count("range_request", "audio", "local", "full")
    flush()
    db.rollback()
    assert set(db.scalars(select(ServerMetricDay.day))) == {today(), yesterday.date()}
    assert metrics.first_day(db) == yesterday.date()


def test_counting_never_breaks_what_it_counts(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    def away(*_: Any, **__: Any) -> Any:
        raise ConnectionError("Redis is away")

    with monkeypatch.context() as patch:
        patch.setattr(metrics, "_script", away)
        patch.setattr(counters, "get_redis", away)
        metrics.count("range_request", "audio", "local", "full")
        metrics.later("range_request", "audio", "local", "full")
        counters.drain()
        assert metrics.days(db, "range_request", today(), today()) == []
    assert flush() == 0


def test_counts_from_the_event_loop(db: Session) -> None:
    for _ in range(50):
        metrics.later("range_request", "video", "local", "range")
    (row,) = metrics.days(db, "range_request", today(), today())  # reading waits for the background thread
    assert row["count"] == 50
    flush()
    assert stored(db) == {("range_request", "video", "local", "range"): (50, 0, 0)}


def test_background_tasks_are_counted_with_their_time(db: Session) -> None:
    import sonara.worker.tasks  # noqa: F401 - registers them, as a worker does
    from sonara.worker.app import celery_app

    celery_app.tasks["maintenance.purge_sessions"].apply()
    (row,) = metrics.days(db, "task", today(), today(), where={"name": "maintenance.purge_sessions"})
    assert (row["outcome"], row["count"]) == ("succeeded", 1) and row["sum_ms"] >= 0
    failing = celery_app.tasks["library.scan"].apply(kwargs={"scan_id": "not-an-id"})
    assert failing.failed()
    (row,) = metrics.days(db, "task", today(), today(), where={"name": "library.scan"})
    assert (row["outcome"], row["count"]) == ("failed", 1)


def test_streams_and_queues_are_sampled(db: Session) -> None:
    from sonara.services.storage import streams

    one, two, song = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    streams.seen(one, song, remote=False)
    streams.seen(two, song, remote=True)
    streams.seen(two, song, remote=True)  # the same play
    get_redis().rpush("acquisition", "a", "b", "c")
    sampler = server_samples.Sampler()
    assert sampler.run_if_due() and not sampler.run_if_due()  # once a minute
    streams.seen(one, song, final=True)
    server_samples.take()
    rows = metrics.days(db, "streams", today(), today(), group_by=("scope",))
    assert rows == [{"scope": "all", "count": 2, "sum_ms": 3, "max_ms": 2},
                    {"scope": "remote", "count": 2, "sum_ms": 2, "max_ms": 1}]  # fmt: skip
    depths = {r["queue"]: r for r in metrics.days(db, "queue_depth", today(), today(), group_by=("queue",))}
    assert depths["acquisition"]["max_ms"] == 3 and depths["default"]["max_ms"] == 0
    assert {r["count"] for r in depths.values()} == {2}
    assert streams.listing() == []  # nobody is named for it


def test_daily_upkeep(client: TestClient, db: Session) -> None:
    from sonara.models import AcquisitionLog, LibrarySnapshot, ScheduledTask, StorageCategoryDay
    from sonara.worker.tasks_metrics import metrics_daily, metrics_flush

    api = complete_setup(client)
    settings = api.get("/api/v1/settings").json()["insights"]
    settings["retention"] |= {"metrics": 400, "acquisition": 400}
    assert api.put("/api/v1/settings/insights", json=settings).status_code == 200
    long_ago = utcnow() - timedelta(days=401)
    with session_scope() as writing:
        numbers = {"count": 1, "sum_ms": 0, "max_ms": 0}
        for day in (long_ago.date(), long_ago.date() + timedelta(days=2)):
            metrics.add(writing, day, {("task", "library.scan", "failed", ""): numbers})
        writing.add_all(
            [AcquisitionLog(event="requested", provider="youtube", at=at) for at in (long_ago, utcnow())]
        )
    done = metrics_daily()
    assert (done["metrics_purged"], done["downloads_purged"]) == (1, 1), done
    db.rollback()
    assert db.scalar(select(func.count()).select_from(ServerMetricDay)) == 1
    assert db.scalar(select(func.count()).select_from(AcquisitionLog)) == 1
    assert db.scalar(select(func.count()).select_from(LibrarySnapshot)) == 1
    assert db.scalar(select(func.count()).select_from(StorageCategoryDay))
    metrics_flush()
    db.rollback()
    results = {t.task_name: t.last_status for t in db.scalars(
        select(ScheduledTask).where(ScheduledTask.task_name.like("metrics.%")))}  # fmt: skip
    assert results == {"metrics.daily": "succeeded", "metrics.flush": "succeeded"}


# --- Sonara Flow ------------------------------------------------------------------------------------------------------


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _runs(admin: ApiClient, dispatched: list[Any]) -> tuple[str, str]:
    """Three runs that succeed and one that fails; the two workflows."""
    good = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]),
                  options={"max_runs_per_hour": 100})  # fmt: skip
    bad = create(
        admin, manual_graph([node("halt", "logic.stop", outcome="failed")], [("start", "halt")]), name="F"
    )
    for _ in range(3):
        run(admin, good["id"], dispatched)
    run(admin, bad["id"], dispatched)
    return good["id"], bad["id"]


def _rate(db: Session, days: int) -> float:
    rows = metrics.days(db, "flow_run", today() - timedelta(days=days), today(), group_by=("state",))
    by_state = {r["state"]: r["count"] for r in rows}
    return by_state.get("completed", 0) / sum(by_state.values())


def test_the_success_rate_over_sixty_days_is_not_too_low(
    admin: ApiClient, dispatched: list[Any], db: Session
) -> None:
    """II7: successful runs are deleted after 30 days and failed ones after 60, so over 60 days only the failures of
    the older half were left."""
    from sonara.services.flow import maintenance

    good, bad = _runs(admin, dispatched)
    assert _rate(db, 60) == 0.75  # today's runs, straight from Flow
    db.execute(update(FlowExecution).values(finished_at=utcnow() - timedelta(days=45)))
    db.commit()
    maintenance.cleanup(now=utcnow() - timedelta(days=44))  # the day after: added up, nothing is old enough
    assert db.scalar(select(func.count()).select_from(FlowExecution)) == 4
    for _ in range(2):  # the successes go; the second time only the failure is left to add up
        maintenance.cleanup()
    db.rollback()
    assert list(db.scalars(select(FlowExecution.state))) == ["failed"]
    assert _rate(db, 60) == 0.75
    per_workflow = metrics.days(
        db, "flow_run", today() - timedelta(days=60), today(), group_by=("workflow", "trigger")
    )
    assert {r["workflow"]: r["count"] for r in per_workflow} == {good: 3, bad: 1}
    assert {r["trigger"] for r in per_workflow} == {"manual"}
    steps = metrics.days(db, "flow_node", today() - timedelta(days=60), today(), group_by=("node", "state"))
    assert {"node": "transform.template", "state": "completed", "count": 3}.items() <= next(
        r for r in steps if r["node"] == "transform.template").items()  # fmt: skip


def test_a_stored_day_is_not_replaced_by_what_is_left_of_it(
    admin: ApiClient, dispatched: list[Any], db: Session
) -> None:
    from sonara.services.flow import rollup

    good, _ = _runs(admin, dispatched)
    db.execute(update(FlowExecution).values(finished_at=utcnow() - timedelta(days=3)))
    db.commit()
    with session_scope() as writing:
        assert rollup.roll_up(writing) == 1
    assert admin.delete(f"/api/v1/flow/workflows/{good}").status_code in (200, 204)
    with session_scope() as writing:
        assert rollup.roll_up(writing) == 0  # its runs went with the workflow
    assert _rate(db, 10) == 0.75


def test_test_and_skipped_runs(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    """Test runs don't count; runs skipped within a minute are one row with a count, and count in full."""
    _runs(admin, dispatched)
    ids = list(db.scalars(select(FlowExecution.id).where(FlowExecution.state == "completed")))
    db.execute(update(FlowExecution).where(FlowExecution.id == ids[0]).values(test=True))
    db.execute(update(FlowExecution).where(FlowExecution.id == ids[1]).values(state="skipped", skip_count=4))
    db.commit()
    rows = metrics.days(db, "flow_run", today(), today(), group_by=("state",))
    assert {r["state"]: r["count"] for r in rows} == {"completed": 1, "failed": 1, "skipped": 5}


def test_nothing_in_the_table_is_about_a_person(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    from sonara.services.flow import rollup

    _runs(admin, dispatched)
    with session_scope() as writing:
        rollup.roll_up(writing, now=utcnow() + timedelta(days=1))
    flush()
    db.rollback()
    content = " ".join(
        str(v) for row in db.execute(text("SELECT d1, d2, d3 FROM server_metric_days")) for v in row
    )
    user = db.scalars(select(User).where(User.kind == "person")).first()
    assert user is not None and str(user.id) not in content and user.username not in content.split()
