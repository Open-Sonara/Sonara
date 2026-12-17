"""Sonara Blend (Phase 42): durable jobs and asking for a playlist (decisions §5.3): one generation at a time, exactly one
follow-up, out-of-date work stops before it replaces anything, failures, crashes and cancelling."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import BlendArchived, BlendRefreshTooSoon, Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import Blend, BlendJob, BlendSnapshot, User
from sonara.services.blend import config, jobs, registry, service
from tests import blend_helpers as h

Dispatched = list[tuple[str, dict[str, Any]]]


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def duo(db: Session) -> tuple[Blend, User, User]:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    return h.make_blend(db, ana, ben), ana, ben


@pytest.fixture
def handle(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, Any], None]:
    """Use a function as the handler of a job kind for this test."""
    jobs.load_modules()
    return lambda kind, fn: monkeypatch.setitem(jobs._handlers, kind, fn)


def _make(ctx: jobs.JobContext) -> dict[str, Any]:
    """What ``generate.py`` will do in the end, without choosing any music."""
    ctx.checkpoint(step="reading", percent=10)
    blend = ctx.lock_blend()
    number = len(ctx.db.scalars(select(BlendSnapshot.id).where(BlendSnapshot.blend_id == blend.id)).all()) + 1
    snapshot = BlendSnapshot(blend_id=blend.id, number=number, kind="generated", trigger=ctx.trigger)
    ctx.db.add(snapshot)
    ctx.db.flush()
    service.record_generated(ctx.db, blend, snapshot, job=ctx.job)
    return {"snapshot_id": str(snapshot.id)}


def _elsewhere(fn: Callable[[Session, Blend], Any], blend_id: uuid.UUID) -> Any:
    """Something another request does while a job runs."""
    with session_scope() as db:
        blend = db.get(Blend, blend_id)
        assert blend is not None
        return fn(db, blend)


def _ask(db: Session, blend: Blend, trigger: str = "manual", actor: User | None = None) -> BlendJob | None:
    job = jobs.request_refresh(db, blend, trigger, actor=actor)
    db.commit()
    return job


def _all(db: Session) -> list[BlendJob]:
    db.expire_all()
    return list(db.scalars(select(BlendJob).order_by(BlendJob.created_at, BlendJob.id)))


# --- one at a time ----------------------------------------------------------------------------------------------------


def test_a_generation_from_request_to_playlist(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    blend, ana, _ = duo
    handle("generate", _make)
    job = _ask(db, blend, actor=ana)
    assert job is not None and (job.origin, job.requested_by_id, job.status) == ("user", ana.id, "queued")
    with h.recorded_signals() as seen:
        assert h.run_jobs_inline(dispatched) == ["completed"]
    assert seen.names == ["generation_started", "snapshot_created", "generated"]
    assert seen.of("generated")[0].job_id == job.id and seen.of("generated")[0].actor_id == ana.id
    db.expire_all()
    assert (
        str(blend.current_snapshot_id) == job.result["snapshot_id"] and job.attempts == 1 and not job.failures
    )
    assert job.finished_at is not None and job.worker_id is None and job.progress == {"percent": 10}


def test_requests_before_it_starts_are_one(db: Session, duo: Any, dispatched: Dispatched) -> None:
    blend, ana, _ = duo
    first = _ask(db, blend, "join")
    assert first is not None and first.priority == 0
    assert _ask(db, blend, "rules") == first and _ask(db, blend, "schedule") == first
    assert _ask(db, blend, "manual", ana) == first
    assert (first.origin, first.requested_by_id, first.priority) == ("user", ana.id, 10)
    assert _ask(db, blend, "manual", ana) == first
    assert len(_all(db)) == 1 and len([d for d in dispatched if d[0] == jobs.TASK]) == 1
    assert first.params["trigger"] == "rules"  # the weightiest of all


def test_requests_while_it_runs_leave_one_follow_up(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    """However many changes come in while a playlist is made: it stops before replacing anything, and one new run
    answers all of them."""
    blend, _, ben = duo
    blend_id, ben_id = blend.id, ben.id
    runs: list[str] = []

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        runs.append(ctx.trigger)
        if len(runs) == 1:
            for trigger in ("join", "leave", "manual", "rules", "manual"):
                _elsewhere(lambda db, b, t=trigger: jobs.request_refresh(
                    db, b, t, actor=db.get(User, ben_id) if t == "manual" else None), blend_id)  # fmt: skip
            with pytest.raises(jobs._Superseded):
                ctx.lock_blend()
        return _make(ctx)

    handle("generate", generate)
    _ask(db, blend, "schedule")
    assert h.run_jobs_inline(dispatched) == ["superseded", "completed"]
    first, second = _all(db)
    assert runs == ["schedule", "leave"]
    assert (first.status, first.error) == ("superseded", None)
    assert (second.origin, second.requested_by_id) == ("user", ben.id)
    assert (
        len(db.scalars(select(BlendSnapshot)).all()) == 1
        and second.generation_version == blend.generation_version
    )


def test_it_checks_again_with_the_row_locked(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    """A switch turned off after the last checkpoint: what was read before it never becomes the playlist."""
    blend, _, ben = duo
    blend_id, ben_id = blend.id, ben.id
    runs: list[int] = []

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        runs.append(1)
        ctx.checkpoint(percent=90)
        if len(runs) == 1:

            def less(db: Session, b: Blend) -> None:
                from sonara.services.blend import consent

                person = db.get(User, ben_id)
                assert person is not None
                consent.change(
                    db, b, h.member(db, b, person), consent.Choices(sharing=config.Sharing(history=False))
                )

            _elsewhere(less, blend_id)
        return _make(ctx)

    handle("generate", generate)
    _ask(db, blend)
    assert h.run_jobs_inline(dispatched) == ["superseded", "completed"]
    _, second = _all(db)
    assert second.params["trigger"] == "rules" and len(db.scalars(select(BlendSnapshot)).all()) == 1


def test_smaller_changes_wait_for_the_next_refresh(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    blend, *_ = duo
    blend_id = blend.id

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        assert _elsewhere(lambda db, b: jobs.request_refresh(db, b, "taste"), blend_id) is None
        _elsewhere(lambda db, b: service.mark_dirty(db, [b.id], "feedback"), blend_id)
        assert not ctx.should_stop()
        return _make(ctx)

    handle("generate", generate)
    _ask(db, blend)
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert (
        blend.dirty_reasons == ["taste", "feedback"] and blend.dirty_since is not None
    )  # still to be answered
    assert blend.next_refresh_at == service.earliest_automatic(
        blend, config.settings(db), now=blend.last_generated_at
    )


def test_what_had_changed_is_answered_or_given_back(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    blend, *_ = duo
    service.note_dirty(blend, "taste", now=utcnow() - timedelta(days=1))
    service.note_dirty(blend, "feedback", now=utcnow())
    db.commit()
    since = blend.dirty_since
    reasons: list[list[str]] = []

    def fail(ctx: jobs.JobContext) -> None:
        reasons.append(ctx.dirty_reasons)
        assert jobs.DIRTY not in ctx.progress
        ctx.fail("No track fits.", code="no_tracks")

    handle("generate", fail)
    _ask(db, blend)
    assert h.run_jobs_inline(dispatched) == ["failed"]
    db.expire_all()
    assert reasons == [["taste", "feedback"]]
    assert blend.dirty_reasons == ["taste", "feedback"] and blend.dirty_since == since
    handle("generate", _make)
    _ask(db, blend, "retry")
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    assert blend.dirty_reasons == [] and blend.dirty_since is None and blend.last_error is None


# --- when a request is refused or noted -------------------------------------------------------------------------------


def test_automatic_refreshes_keep_their_distance_and_people_wait_a_little(db: Session, duo: Any) -> None:
    blend, ana, _ = duo
    h.set_settings(db, min_interval_hours=6, manual_cooldown_minutes=5)
    blend.last_generated_at = utcnow() - timedelta(minutes=2)
    db.commit()
    assert _ask(db, blend, "join") is None
    assert blend.dirty_reasons == ["join"] and blend.next_refresh_at == blend.last_generated_at + timedelta(
        hours=6
    )
    with pytest.raises(BlendRefreshTooSoon) as soon:
        _ask(db, blend, "manual", ana)
    assert "retry_at" in soon.value.details
    db.rollback()
    blend.last_error = {"code": "no_tracks"}
    db.commit()
    assert _ask(db, blend, "retry", ana) is not None  # a failed one may be tried again at once


def test_closed_paused_and_turned_off(db: Session, duo: Any) -> None:
    blend, ana, _ = duo
    blend.status = "paused"
    db.commit()
    assert _ask(db, blend, "schedule") is None and _ask(db, blend, "join") is None
    asked = _ask(db, blend, "manual", ana)
    assert asked is not None
    jobs.cancel(db, asked)
    blend.status = "archived"
    db.commit()
    assert _ask(db, blend, "schedule") is None
    with pytest.raises(BlendArchived):
        _ask(db, blend, "manual", ana)
    db.rollback()
    blend.status = "active"
    h.set_settings(db, enabled=False)
    assert _ask(db, blend, "manual", ana) is None
    assert len(_all(db)) == 1
    with pytest.raises(ValueError, match="trigger"):
        jobs.request_refresh(db, blend, "boredom")


def test_jobs_stop_while_blend_is_off(db: Session, duo: Any, dispatched: Dispatched, handle: Any) -> None:
    blend, _, ben = duo
    ran: list[str] = []
    handle("generate", lambda ctx: ran.append("generate"))
    handle("member_cleanup", lambda ctx: ran.append("cleanup"))
    _ask(db, blend)
    jobs.create(db, "member_cleanup", blend_id=blend.id, user_id=ben.id)
    db.commit()
    h.set_settings(db, enabled=False)
    with h.recorded_signals() as seen:
        assert h.run_jobs_inline(dispatched) == ["cancelled", "completed"]
    assert ran == ["cleanup"] and seen.names == []
    assert _all(db)[0].error == jobs.DISABLED


# --- failing ----------------------------------------------------------------------------------------------------------


def test_three_failures_and_the_last_playlist_stays(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    blend, *_ = duo
    before = h.snapshot(db, blend, [h.entry(h.song(db, "One"))], at=utcnow() - timedelta(days=2))

    def broken(ctx: jobs.JobContext) -> None:
        ctx.db.add(BlendSnapshot(blend_id=ctx.blend.id, number=99, kind="generated", trigger="manual"))
        ctx.db.flush()
        raise KeyError("ana's secret")

    handle("generate", broken)
    job = _ask(db, blend)
    assert job is not None
    with h.recorded_signals() as seen:
        for n in (1, 2):
            assert h.run_jobs_inline(dispatched) == ["waiting"]
            db.refresh(job)
            assert (job.failures, job.waiting_for) == (n, "retry") and job.next_attempt_at > utcnow()
            assert jobs.reconcile(db) == 0  # not yet
            job.next_attempt_at = utcnow()
            db.commit()
            assert jobs.reconcile(db) == 1
            db.commit()
        assert h.run_jobs_inline(dispatched) == ["failed"]
    db.expire_all()
    assert blend.current_snapshot_id == before.id and len(db.scalars(select(BlendSnapshot)).all()) == 1
    assert blend.last_error["code"] == "internal_error" and "secret" not in str(blend.last_error)
    assert "secret" in (job.error or "")  # for the log of the administrator, never in an answer
    assert job.result == {"code": "internal_error"}
    assert seen.names == ["generation_started", "generation_failed"]  # told once, not per try


def test_a_kind_nobody_built(db: Session, duo: Any, dispatched: Dispatched, monkeypatch: Any) -> None:
    blend, *_ = duo
    jobs.load_modules()
    monkeypatch.delitem(jobs._handlers, "artwork", raising=False)
    jobs.create(db, "artwork", blend_id=blend.id)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["failed"]
    assert _all(db)[0].result == {"code": "not_available"}
    for wrong in (
        lambda: jobs.create(db, "dance", blend_id=blend.id),
        lambda: jobs.create(db, "recap"),
        lambda: jobs.create(db, "recap", blend_id=blend.id, origin="magic"),
        lambda: jobs.register("dance", _make),
        lambda: jobs.register("generate", lambda ctx: None) or jobs.register("generate", _make),
    ):
        with pytest.raises(ValueError, match=r"kind|origin|about|already"):
            wrong()
    monkeypatch.delitem(jobs._handlers, "generate", raising=False)


def test_errors_people_may_read(db: Session, duo: Any, dispatched: Dispatched, handle: Any) -> None:
    blend, *_ = duo

    def refuse(ctx: jobs.JobContext) -> None:
        raise Conflict("Not today.")

    handle("recap", refuse)
    jobs.create(db, "recap", blend_id=blend.id)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["failed"]
    job = _all(db)[0]
    assert (job.error, job.failures) == (
        "Not today.",
        0,
    ) and blend.last_error is None  # only generations are noted


def test_waiting_and_waking(db: Session, duo: Any, dispatched: Dispatched, handle: Any) -> None:
    blend, *_ = duo

    def discover(ctx: jobs.JobContext) -> dict[str, Any]:
        if not ctx.progress.get("asked"):
            ctx.job.progress = {"asked": 1}
            ctx.wait("provider", retry_in=timedelta(hours=1))
        return {"found": 2}

    handle("discover", discover)
    job = jobs.create(db, "discover", blend_id=blend.id)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["waiting"]
    db.refresh(job)
    assert (job.waiting_for, job.failures) == ("provider", 0)
    assert jobs.wake(db, job) and not jobs.wake(db, job)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.refresh(job)
    assert job.result == {"found": 2} and job.attempts == 2


def test_a_long_job_is_handed_on(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any, monkeypatch: Any
) -> None:
    blend, *_ = duo
    monkeypatch.setattr(jobs, "RUN_BUDGET_S", -1.0)

    def influence(ctx: jobs.JobContext) -> None:
        done = ctx.progress.get("done", 0)
        if done < 3:
            ctx.checkpoint(done=done + 1)

    handle("influence", influence)
    job = jobs.create(db, "influence", blend_id=blend.id)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["queued", "queued", "queued", "completed"]
    db.refresh(job)
    assert (job.attempts, job.failures, job.progress) == (4, 0, {"done": 3})


# --- cancelling -------------------------------------------------------------------------------------------------------


def test_cancelling(db: Session, duo: Any, dispatched: Dispatched, handle: Any) -> None:
    blend, ana, _ = duo
    queued = _ask(db, blend)
    assert queued is not None and jobs.cancel(db, queued).status == "cancelled"
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["skipped"]
    blend_id = blend.id

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        _elsewhere(
            lambda db, b: jobs.request_refresh(db, b, "rules"), blend_id
        )  # asked for before the cancel: gone too
        _elsewhere(lambda db, b: jobs.cancel(db, jobs.active_generation(db, b.id)), blend_id)
        return _make(ctx)

    handle("generate", generate)
    _ask(db, blend, "manual", ana)
    assert h.run_jobs_inline(dispatched) == ["cancelled"]
    assert [j.status for j in _all(db)] == ["cancelled", "cancelled"] and blend.current_snapshot_id is None


def test_a_request_after_the_cancel_gets_its_playlist(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    blend, ana, _ = duo
    blend_id, ana_id, runs = blend.id, ana.id, []

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        runs.append(1)
        if len(runs) == 1:
            _elsewhere(lambda db, b: jobs.cancel(db, jobs.active_generation(db, b.id)), blend_id)
            _elsewhere(
                lambda db, b: jobs.request_refresh(db, b, "manual", actor=db.get(User, ana_id)), blend_id
            )
        return _make(ctx)

    handle("generate", generate)
    _ask(db, blend, "schedule")
    assert h.run_jobs_inline(dispatched) == ["cancelled", "completed"]
    assert _all(db)[1].requested_by_id == ana_id


def test_archiving_stops_a_running_generation(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    blend, ana, _ = duo
    blend_id, ana_id = blend.id, ana.id

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        _elsewhere(lambda db, b: service.archive(db, b, actor=db.get(User, ana_id)), blend_id)
        return _make(ctx)

    handle("generate", generate)
    _ask(db, blend)
    assert h.run_jobs_inline(dispatched) == ["cancelled"]
    db.expire_all()
    assert blend.current_snapshot_id is None and blend.status == "archived"


def test_a_blend_deleted_meanwhile(db: Session, duo: Any, dispatched: Dispatched, handle: Any) -> None:
    blend, *_ = duo
    blend_id = blend.id

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        _elsewhere(lambda db, b: service.delete(db, b), blend_id)
        return _make(ctx)

    handle("generate", generate)
    _ask(db, blend)
    assert h.run_jobs_inline(dispatched) == ["gone"]
    assert db.scalars(select(BlendJob.id)).all() == []


# --- crashes and slots ------------------------------------------------------------------------------------------------


def test_a_worker_that_died(db: Session, duo: Any, dispatched: Dispatched, handle: Any) -> None:
    blend, *_ = duo
    job = _ask(db, blend)
    assert job is not None
    for n in (1, 2, 3):
        dispatched.clear()
        assert jobs._claim(db, job.id, f"worker-{n}") is not None  # and then nothing more is heard of it
        db.commit()
        assert jobs.reconcile(db) == 0
        db.execute(update(BlendJob).values(heartbeat_at=utcnow() - jobs.STALE_AFTER - timedelta(seconds=1)))
        db.commit()
        assert jobs.reconcile(db) == 1
        db.commit()
        db.refresh(job)
        assert job.failures == n
        assert job.status == ("queued" if n < 3 else "failed")
        assert len([d for d in dispatched if d[0] == jobs.TASK]) == (1 if n < 3 else 0)
    db.refresh(blend)
    assert blend.last_error["code"] == "worker_stopped" and job.attempts == 3


def test_a_lost_message_is_sent_again(db: Session, duo: Any, dispatched: Dispatched) -> None:
    blend, *_ = duo
    job = _ask(db, blend)
    dispatched.clear()
    db.execute(update(BlendJob).values(created_at=utcnow() - timedelta(hours=1)))
    db.commit()
    assert jobs.reconcile(db) == 1 and jobs.reconcile(db) == 0
    db.commit()
    assert job is not None and dispatched == [(jobs.TASK, {"job_id": str(job.id)})]


def test_another_worker_took_it(db: Session, duo: Any, dispatched: Dispatched, handle: Any) -> None:
    blend, *_ = duo

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        with session_scope() as other:
            other.execute(update(BlendJob).values(worker_id="someone else"))
        return _make(ctx)

    handle("generate", generate)
    _ask(db, blend)
    assert h.run_jobs_inline(dispatched) == ["lost"]
    assert _all(db)[0].status == "running" and db.scalars(select(BlendSnapshot.id)).all() == []


def test_only_so_many_at_once(db: Session, duo: Any, dispatched: Dispatched, handle: Any) -> None:
    blend, *_ = duo
    handle("generate", _make)
    job = _ask(db, blend)
    slot = jobs._Slot(1)
    assert slot.acquire()
    try:
        assert h.run_jobs_inline(dispatched) == ["waiting"]
        assert job is not None
        db.refresh(job)
        assert (job.waiting_for, job.failures, job.attempts) == ("slot", 0, 0)
    finally:
        slot.release()
    jobs._wake_slot_waiter()
    assert h.run_jobs_inline(dispatched) == ["completed"]


# --- from a workflow, and who sees a job ------------------------------------------------------------------------------


def test_a_workflows_request_keeps_its_origin(
    db: Session, duo: Any, dispatched: Dispatched, handle: Any
) -> None:
    """Events of a generation a workflow started carry the step's origin, so "when refreshed, refresh" ends at Flow's
    limit instead of going on forever. A follow-up something else asked for doesn't."""
    from sonara.services.collections.jobs import flow_origin, inside_origin
    from sonara.services.flow.context import current_origin

    blend, *_ = duo
    blend_id = blend.id
    origin = {"execution_id": str(uuid.uuid4()), "workflow_id": str(uuid.uuid4()), "depth": 2,
              "correlation_id": str(uuid.uuid4()), "ancestry": [], "test": False}  # fmt: skip
    seen: list[Any] = []

    def generate(ctx: jobs.JobContext) -> dict[str, Any]:
        seen.append(flow_origin())
        if len(seen) == 1:
            token = current_origin.set(None)  # someone changes the settings on the website meanwhile
            _elsewhere(lambda db, b: jobs.request_refresh(db, b, "rules"), blend_id)
            current_origin.reset(token)
        return _make(ctx)

    handle("generate", generate)
    with inside_origin(origin):
        raw = flow_origin()
        job = jobs.request_refresh(db, blend, "flow")
        db.commit()
    assert job is not None and job.params[jobs.FLOW_ORIGIN] == raw and job.origin == "flow"
    assert h.run_jobs_inline(dispatched) == ["superseded", "completed"]
    assert seen == [origin, None] and raw == origin


def test_whose_jobs_one_sees(db: Session, duo: Any) -> None:
    blend, ana, ben = duo
    eve = h.make_user(db, "eve")
    kept = jobs.create(db, "generate", blend_id=blend.id)
    mine = jobs.create(db, "profile", user_id=ben.id)
    cleanup = jobs.create(db, "member_cleanup", blend_id=blend.id, user_id=eve.id)
    db.commit()
    assert jobs.visible(db, ana, kept.id) == kept and jobs.visible(db, ben, mine.id) == mine
    for person, job in ((eve, kept), (ana, mine), (ana, cleanup), (eve, cleanup)):
        with pytest.raises(NotFound):
            jobs.visible(db, person, job.id)
    assert jobs.listing(db, blend.id) == [kept]


def test_old_jobs_are_forgotten(db: Session, duo: Any) -> None:
    blend, *_ = duo
    job = _ask(db, blend)
    assert job is not None
    old = jobs.create(db, "recap", blend_id=blend.id)
    old.status, old.finished_at = "completed", utcnow() - jobs.KEEP_FINISHED - timedelta(days=1)
    db.commit()
    assert jobs.prune(db) == 1 and _all(db) == [job]
    assert set(registry.JOB_KINDS) == set(registry.JOB_OWNERS)
