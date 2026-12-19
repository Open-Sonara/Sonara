"""Phase 43: durable Insights jobs: one per key, reading as their person, cancelling, crashes, retries, Flow's origin,
starting over, and large queries answered in the background."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import InsightsJob, Track, User
from sonara.services.insights import jobs, registry
from sonara.services.insights.query import job as query_job
from sonara.services.insights.query.schema import InsightsQuery
from tests import insights_helpers as h
from tests.insights_helpers import Fact, Listen

Dispatched = list[tuple[str, dict[str, Any]]]


@pytest.fixture
def handle(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, Any], None]:
    """Use a function as the handler of a job kind for this test."""
    jobs.load_modules()
    return lambda kind, fn: monkeypatch.setitem(jobs._handlers, kind, fn)


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


def _job(db: Session, kind: str = "export", **kwargs: Any) -> InsightsJob:
    job = jobs.create(db, kind, **kwargs)
    db.commit()
    return job


def _again(db: Session, job: InsightsJob) -> InsightsJob:
    db.refresh(job)
    return job


def _elsewhere(fn: Callable[[Session], Any]) -> None:
    """Something another request does while a job runs."""
    with session_scope() as db:
        fn(db)


# --- one at a time ----------------------------------------------------------------------------------------------------


def test_the_same_job_is_one_job(db: Session, ana: User, dispatched: Dispatched, handle: Any) -> None:
    ran: list[uuid.UUID] = []
    handle("recount", lambda ctx: ran.append(ctx.job.id))
    first, created = jobs.create_or_get(db, "recount", user_id=ana.id, job_key=f"recount:{ana.id}")
    again, second = jobs.create_or_get(db, "recount", user_id=ana.id, job_key=f"recount:{ana.id}")
    other = jobs.create(db, "recount", user_id=ana.id, job_key=f"recount:{uuid.uuid4()}")
    db.commit()
    assert created and not second and again.id == first.id and other.id != first.id
    assert [name for name, _ in dispatched] == ["insights.job"] * 2
    assert h.run_jobs_inline(dispatched) == ["completed", "completed"] and len(ran) == 2
    later, new = jobs.create_or_get(db, "recount", user_id=ana.id, job_key=f"recount:{ana.id}")
    assert new and later.id != first.id  # a finished one doesn't hold the key


def test_a_job_that_is_rolled_back_is_never_sent(db: Session, ana: User, dispatched: Dispatched) -> None:
    jobs.create(db, "export", user_id=ana.id)
    db.rollback()
    assert dispatched == [] and db.scalar(select(InsightsJob.id)) is None


def test_unknown_kinds_and_second_handlers_are_mistakes(db: Session) -> None:
    with pytest.raises(ValueError, match="unknown Insights job kind"):
        jobs.create(db, "mining")
    with pytest.raises(ValueError, match="unknown Insights job origin"):
        jobs.create(db, "export", origin="cron")
    with pytest.raises(ValueError, match="already registered"):
        jobs.register("query", lambda ctx: None)


def test_a_kind_nobody_handles_fails_plainly(db: Session, dispatched: Dispatched, monkeypatch: Any) -> None:
    jobs.load_modules()
    monkeypatch.delitem(jobs._handlers, "snapshot", raising=False)
    job = _job(db, "snapshot")
    assert h.run_jobs_inline(dispatched) == ["failed"]
    assert _again(db, job).result == {"code": "not_available"}


# --- whose eyes ---------------------------------------------------------------------------------------------------------


def test_a_job_reads_as_its_person(db: Session, dispatched: Dispatched, handle: Any) -> None:
    """Their restrictions, and their choice about imported history, hold inside ``as_person`` and nowhere else."""
    from sonara.services import imported_history

    kid = h.make_user(db, "kid", hide_explicit=True)
    h.song(db, "Clean", artist="Alpha")
    h.song(db, "Dirty words", artist="Beta", explicit=True)
    seen: dict[str, Any] = {}

    def run(ctx: jobs.JobContext) -> None:
        titles = select(Track.title).order_by(Track.title)
        seen["outside"] = list(ctx.db.scalars(titles))
        with ctx.as_person():
            seen["inside"] = list(ctx.db.scalars(titles))
            seen["scope"] = imported_history.current_scope()
        seen["after"] = list(ctx.db.scalars(titles))

    handle("export", run)
    _job(db, user_id=kid.id)
    assert h.run_jobs_inline(dispatched) == ["completed"]
    assert seen == {"outside": ["Clean", "Dirty words"], "inside": ["Clean"], "scope": "statistics",
                    "after": ["Clean", "Dirty words"]}  # fmt: skip


def test_a_job_about_the_server_has_no_person(db: Session, dispatched: Dispatched, handle: Any) -> None:
    errors: list[str] = []

    def run(ctx: jobs.JobContext) -> None:
        try:
            _ = ctx.user
        except ValueError as exc:
            errors.append(str(exc))

    handle("snapshot", run)
    _job(db, "snapshot", permission="library.manage")
    assert h.run_jobs_inline(dispatched) == ["completed"] and errors == ["this job has no person"]


def test_who_may_see_a_job(db: Session, ana: User) -> None:
    ben, admin = h.make_user(db, "ben"), h.make_user(db, "root", role="admin")
    mine = _job(db, user_id=ana.id, actor_id=ana.id)
    server = _job(db, "snapshot", permission="library.manage", actor_id=ana.id)
    assert jobs.visible(db, ana, mine.id).id == mine.id
    assert [j.id for j in jobs.listing(db, ana)] == [mine.id]
    assert [j.id for j in jobs.listing(db, admin)] == [server.id]
    for person, job in ((ben, mine), (admin, mine), (ana, server)):
        with pytest.raises(NotFound):
            jobs.visible(db, person, job.id)


# --- turned off, gone ---------------------------------------------------------------------------------------------------


def test_nothing_runs_while_insights_is_off(
    db: Session, ana: User, dispatched: Dispatched, handle: Any
) -> None:
    ran: list[str] = []
    handle("export", lambda ctx: ran.append("export"))
    first = _job(db, user_id=ana.id)
    h.set_settings(db, enabled=False)
    assert h.run_jobs_inline(dispatched) == ["cancelled"] and _again(db, first).error == jobs.DISABLED
    h.set_settings(db, enabled=True)
    h.set_preferences(db, ana, enabled=False)
    _job(db, user_id=ana.id)
    _job(db)  # about the server: goes on
    assert h.run_jobs_inline(dispatched) == ["cancelled", "completed"] and ran == ["export"]


def test_what_was_promised_to_be_deleted_is(
    db: Session, ana: User, dispatched: Dispatched, handle: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    handle("cleanup", lambda ctx: {"deleted": 1})
    monkeypatch.setattr(jobs, "_while_off", {"cleanup"})
    h.set_settings(db, enabled=False)
    _job(db, "cleanup")
    assert h.run_jobs_inline(dispatched) == ["completed"]


def test_a_deleted_person_takes_their_jobs_along(db: Session, ana: User, dispatched: Dispatched) -> None:
    _job(db, user_id=ana.id)
    db.delete(ana)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["skipped"]
    ben = h.make_user(db, "ben")
    _job(db, user_id=ben.id)
    h.deactivate(db, ben)
    assert h.run_jobs_inline(dispatched) == ["cancelled"]


# --- cancelling, crashing, trying again ---------------------------------------------------------------------------------


def test_cancelling(db: Session, ana: User, dispatched: Dispatched, handle: Any) -> None:
    waiting = _job(db, user_id=ana.id)
    jobs.cancel(db, waiting)
    db.commit()
    assert _again(db, waiting).status == "cancelled" and h.run_jobs_inline(dispatched) == ["skipped"]

    def run(ctx: jobs.JobContext) -> dict[str, Any]:
        ctx.checkpoint(percent=10)
        _elsewhere(lambda other: jobs.cancel(other, other.get(InsightsJob, ctx.job.id)))  # type: ignore[arg-type]
        ctx.db.execute(update(User).values(display_name="half done"))
        ctx.checkpoint(percent=20)
        raise AssertionError("it goes on after being cancelled")

    handle("export", run)
    running = _job(db, user_id=ana.id)
    assert h.run_jobs_inline(dispatched) == ["cancelled"]
    assert _again(db, running).progress == {"percent": 20} and running.error is None


def test_the_end_is_told_to_what_the_job_was_for(
    db: Session, ana: User, dispatched: Dispatched, handle: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended: list[str] = []
    monkeypatch.setattr(jobs, "_ENDED", {})
    jobs.on_end("export")(lambda _db, job: ended.append(job.status))
    handle("export", lambda ctx: ctx.fail("The disk is full.", code="no_space"))
    failed = _job(db, user_id=ana.id)
    jobs.cancel(db, _job(db, user_id=ana.id))
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["failed", "skipped"] and sorted(ended) == ["cancelled", "failed"]
    assert _again(db, failed).error == "The disk is full." and failed.result == {"code": "no_space"}


def test_failures_are_tried_again_three_times(
    db: Session, ana: User, dispatched: Dispatched, handle: Any
) -> None:
    def run(ctx: jobs.JobContext) -> None:
        raise RuntimeError("Alpha by Beta is odd")

    handle("export", run)
    job = _job(db, user_id=ana.id)
    assert h.run_jobs_inline(dispatched) == ["waiting"]
    _again(db, job)
    assert (job.waiting_for, job.failures) == (
        "retry",
        1,
    ) and job.error == "RuntimeError"  # names stay in the log
    for expected in ("waiting", "failed"):
        job.next_attempt_at = utcnow() - timedelta(seconds=1)
        db.commit()
        assert jobs.reconcile(db) == 1
        db.commit()
        assert h.run_jobs_inline(dispatched) == [expected]
        _again(db, job)
    assert job.failures == 3 and job.result == {"code": "internal_error"}


def test_a_worker_that_stopped(db: Session, ana: User, dispatched: Dispatched, handle: Any) -> None:
    handle("export", lambda ctx: {"file": "x"})
    job = _job(db, user_id=ana.id)
    dispatched.clear()
    job.status, job.worker_id, job.heartbeat_at = "running", "gone:1", utcnow() - timedelta(minutes=5)
    db.commit()
    assert jobs.reconcile(db) == 0  # it may still be busy
    job.heartbeat_at = utcnow() - timedelta(minutes=11)
    db.commit()
    assert jobs.reconcile(db) == 1
    db.commit()
    assert _again(db, job).failures == 1 and h.run_jobs_inline(dispatched) == ["completed"]
    crashing = _job(db, user_id=ana.id)
    dispatched.clear()
    for _ in range(3):
        crashing.status, crashing.heartbeat_at = "running", utcnow() - timedelta(minutes=11)
        db.commit()
        jobs.reconcile(db)
        db.commit()
    assert _again(db, crashing).status == "failed" and crashing.error == jobs.STOPPED_TOO_OFTEN


def test_a_lost_message_is_sent_again(db: Session, ana: User, dispatched: Dispatched) -> None:
    job = _job(db, user_id=ana.id)
    dispatched.clear()
    assert jobs.reconcile(db) == 0
    job.created_at = utcnow() - timedelta(minutes=11)
    db.commit()
    assert jobs.reconcile(db) == 1
    db.commit()
    assert dispatched == [("insights.job", {"job_id": str(job.id)})]


def test_a_worker_that_comes_back_too_late_changes_nothing(
    db: Session, ana: User, dispatched: Dispatched, handle: Any
) -> None:
    def run(ctx: jobs.JobContext) -> dict[str, Any]:
        _elsewhere(lambda other: other.execute(update(InsightsJob).values(worker_id="somebody:2")))
        return {"file": "mine"}

    handle("export", run)
    job = _job(db, user_id=ana.id)
    assert h.run_jobs_inline(dispatched) == ["lost"]
    assert _again(db, job).status == "running" and job.result == {}


def test_a_long_job_hands_itself_on(
    db: Session, ana: User, dispatched: Dispatched, handle: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "RUN_BUDGET_S", -1.0)
    starts: list[int] = []

    def run(ctx: jobs.JobContext) -> dict[str, Any]:
        done = int(ctx.progress.get("done", 0))
        starts.append(done)
        if done < 2:
            ctx.checkpoint(done=done + 1)
        return {"done": done}

    handle("export", run)
    job = _job(db, user_id=ana.id)
    assert h.run_jobs_inline(dispatched) == ["queued", "queued", "completed"]
    assert starts == [0, 1, 2] and _again(db, job).failures == 0


def test_only_so_many_at_once(db: Session, ana: User, dispatched: Dispatched, handle: Any) -> None:
    h.set_settings(db, max_concurrent_jobs=1)
    handle("export", lambda ctx: {})
    slot = jobs._Slot(1)
    assert slot.acquire()
    try:
        job = _job(db, user_id=ana.id)
        assert h.run_jobs_inline(dispatched) == ["waiting"]
        assert _again(db, job).waiting_for == "slot" and job.failures == 0
    finally:
        slot.release()
    jobs._wake_slot_waiter()
    assert h.run_jobs_inline(dispatched) == ["completed"]


def test_a_long_job_makes_way_for_those_that_wait(
    db: Session, ana: User, dispatched: Dispatched, handle: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one slot, what others asked for comes first once the long one had its turn, and then it goes on."""
    h.set_settings(db, max_concurrent_jobs=1)
    ben = h.make_user(db, "ben")
    monkeypatch.setattr(jobs, "TURN_S", -1.0)
    ran: list[str] = []
    others: list[uuid.UUID] = []

    def long(ctx: jobs.JobContext) -> dict[str, Any]:
        for part in range(int(ctx.progress.get("done", 0)), 3):
            ran.append(f"part {part}")
            if part == 0:  # somebody's report finds the only slot taken
                others.append(_job(db, "report", user_id=ben.id).id)
                assert jobs.run(others[0]) == "waiting"
            ctx.checkpoint(done=part + 1)
            ctx.give_way()
        return {}

    handle("export", long)
    handle("report", lambda ctx: ran.append("report") or {})
    job = _job(db, user_id=ana.id)
    assert jobs.run(job.id) == "waiting"
    assert _again(db, job).waiting_for == "slot" and job.failures == 0 and job.progress == {"done": 1}
    assert db.get_one(InsightsJob, others[0], populate_existing=True).status == "queued"  # its turn now
    assert jobs.run(others[0]) == "completed"
    assert _again(db, job).status == "queued"  # and then the long one's again
    assert jobs.run(job.id) == "completed"  # nobody waits: to the end in one go
    assert ran == ["part 0", "report", "part 1", "part 2"]


def test_starting_over_after_history_was_deleted(
    db: Session, ana: User, dispatched: Dispatched, handle: Any
) -> None:
    """A running job that has read what is gone now stores nothing of it and counts again."""
    runs: list[int] = []

    def run(ctx: jobs.JobContext) -> dict[str, Any]:
        runs.append(len(runs))
        if len(runs) == 1:
            _elsewhere(lambda other: jobs.start_over(other, ana.id))
        return {"run": len(runs)}

    handle("report", run)
    job = _job(db, "report", user_id=ana.id)
    assert h.run_jobs_inline(dispatched) == ["queued", "completed"]
    assert _again(db, job).result == {"run": 2} and job.params == {} and not job.cancel_requested


# --- events ---------------------------------------------------------------------------------------------------------------


def test_a_job_started_by_a_workflow_keeps_its_origin(
    db: Session, ana: User, dispatched: Dispatched, handle: Any
) -> None:
    """Events of a job carry the Flow step it was started from, so chains of workflows end (recursion limit)."""
    from sonara.services.collections import jobs as collection_jobs

    origin = {
        "execution_id": str(uuid.uuid4()), "workflow_id": str(uuid.uuid4()), "correlation_id": str(uuid.uuid4()),
        "depth": 3, "ancestry": [str(uuid.uuid4())], "test": False,
    }  # fmt: skip
    seen: list[Any] = []
    handle("export", lambda ctx: seen.append(collection_jobs.flow_origin()))
    with collection_jobs.inside_origin(origin):
        job = _job(db, user_id=ana.id)
    assert job.params[jobs.FLOW_ORIGIN] == origin
    assert h.run_jobs_inline(dispatched) == ["completed"] and seen == [origin]
    assert collection_jobs.flow_origin() is None


def test_clients_hear_of_jobs_without_their_contents(
    db: Session, ana: User, dispatched: Dispatched, handle: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    handle("export", lambda ctx: ctx.fail("Alpha is missing", code="missing"))
    with h.recorded_events(monkeypatch) as seen:
        _job(db, user_id=ana.id, params={"name": "My secret report"})
        h.run_jobs_inline(dispatched)
    sent = seen.of("insights.job_updated")
    assert [e["status"] for e in sent] == ["queued", "running", "failed"]
    assert all(ids == [ana.id] for ids, _, _ in seen.realtime)
    assert "secret" not in str(sent) and "Alpha" not in str(sent)


def test_finished_jobs_are_forgotten_after_a_week(db: Session, ana: User) -> None:
    old, new, active = _job(db, user_id=ana.id), _job(db, user_id=ana.id), _job(db, user_id=ana.id)
    for job, days in ((old, 8), (new, 6)):
        job.status, job.finished_at = "completed", utcnow() - timedelta(days=days)
    active.created_at = utcnow() - timedelta(days=30)
    db.commit()
    assert jobs.prune(db) == 1
    db.commit()
    assert set(db.scalars(select(InsightsJob.id))) == {new.id, active.id}


def test_every_kind_is_labelled_and_owned() -> None:
    assert set(registry.JOB_LABELS) == set(registry.JOB_KINDS) == set(registry.JOB_OWNERS)


# --- large queries in the background ----------------------------------------------------------------------------------------


def _query(**more: Any) -> InsightsQuery:
    raw = {"dataset": "test_facts", "metrics": ["plays"], "period": {"preset": "last_365"}, **more}
    return InsightsQuery.model_validate(raw)


def test_a_large_question_is_answered_by_a_job(db: Session, dispatched: Dispatched) -> None:
    admin = h.make_user(db, "root", role="admin")
    with h.facts(Fact(date.today() - timedelta(days=1), "red", 25)) as ds:
        ds.cost = 10**9
        job, created = query_job.submit(db, admin, _query(metrics=["plays", "secret"]))
        same, again = query_job.submit(db, admin, _query(metrics=["plays", "secret"]))
        db.commit()
        assert created and not again and same.id == job.id
        with pytest.raises(Conflict):
            query_job.result(db, admin, job.id)
        assert h.run_jobs_inline(dispatched) == ["completed"]
        db.expire_all()
        answer = query_job.result(db, admin, job.id)
        assert answer["totals"]["plays"]["value"] == 25 and answer["totals"]["secret"]["value"] == 175
    with pytest.raises(NotFound):
        query_job.result(db, h.make_user(db, "other", role="admin"), job.id)


def test_a_stored_answer_is_checked_again_when_it_is_read(db: Session, dispatched: Dispatched) -> None:
    from sonara.models import Role

    admin = h.make_user(db, "root", role="admin")
    with h.facts(Fact(date.today(), "red", 25)):
        job, _ = query_job.submit(db, admin, _query(metrics=["secret"]))
        db.commit()
        h.run_jobs_inline(dispatched)
        db.expire_all()
        query_job.result(db, admin, job.id)
        admin.roles = [db.scalars(select(Role).where(Role.code == "user")).one()]
        db.commit()
        db.expire_all()
        with pytest.raises(Forbidden):
            query_job.result(db, admin, job.id)
        with pytest.raises(Forbidden):
            query_job.submit(db, admin, _query(metrics=["secret"]))
        with pytest.raises(ValidationFailed):
            query_job.submit(db, admin, _query(metrics=["nothing"]))


def test_an_answer_made_under_other_restrictions_is_not_shown(db: Session, dispatched: Dispatched) -> None:
    from sonara.services import restrictions

    kid = h.make_user(db, "kid")
    h.listen(db, kid, Listen(h.make_track(db, "Alpha"), datetime.now() - timedelta(days=2)))
    question = InsightsQuery.model_validate({"dataset": "history_days", "metrics": ["plays"]})
    job, _ = query_job.submit(db, kid, question)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert query_job.result(db, kid, job.id)["totals"]["plays"]["value"] == 1
    assert not restrictions.of(kid).active
    kid.restrictions = {"hide_explicit": True}
    db.commit()
    db.expire_all()
    with pytest.raises(Conflict) as outdated:
        query_job.result(db, kid, job.id)
    assert outdated.value.details == {"status": "outdated"}
    assert jobs.forget(db, kid.id) == 1
