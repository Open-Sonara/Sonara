"""Phase 43: reports. Making and changing them; what a run keeps; schedules that were missed, moved or changed; what happens
when something fails; who else gets one and what they see of it; a dashboard's snapshot. The numbers are added up by hand."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    InsightsExport,
    InsightsJob,
    InsightsReport,
    InsightsReportRun,
    Notification,
    ScheduledTask,
    User,
)
from sonara.services import scheduling
from sonara.services.insights import (
    center,
    dashboards,
    frozen,
    jobs,
    outside,
    report_runs,
    report_schedule,
    reports,
    widget_answers,
)
from sonara.services.insights.query import Context, context
from tests import insights_helpers as h
from tests.insights_helpers import NOW, Fact

pytestmark = pytest.mark.integration

D = date(2026, 3, 10)
PLAYS = {"dataset": "test_facts", "metrics": ["plays"]}
TOTAL = {"id": "a", "type": "stat", "query": PLAYS}
COLORS = {"id": "b", "type": "bar", "title": "By color", "query": {**PLAYS, "dimensions": ["color"]}}
SECRET = {"id": "s", "type": "stat", "query": {**PLAYS, "metrics": ["secret"]}}
# February: 5 red. March until the 18th: 3 red and 2 blue
FACTS = (Fact(D, "red", 3), Fact(D, "blue", 2), Fact(date(2026, 2, 10), "red", 5))
MONTHLY = {"mode": "monthly", "time": "06:00", "day_of_month": 1}


def config(*widgets: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "widgets": list(widgets or (TOTAL, COLORS)),
        "period": {"preset": "month"},
        "compare": "previous",
        **more,
    }


def ctx_of(db: Session, user: User, **more: Any) -> Context:
    return context(db, user, now=NOW, **more)


def made(db: Session, user: User, *widgets: dict[str, Any], **more: Any) -> InsightsReport:
    settings = {
        k: more.pop(k) for k in ("schedule", "keep_runs", "formats", "notify", "enabled") if k in more
    }
    row = reports.create(ctx_of(db, user), name="Mine", config=config(*widgets, **more), **settings)
    db.commit()
    return row


def run(db: Session, user: User, report: InsightsReport, dispatched: Any, **more: Any) -> InsightsReportRun:
    """Make it now and wait for it."""
    started = report_runs.start(db, user, report, **{"as_of": NOW, **more})
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    return started.run


def answers(found: dict[str, Any]) -> dict[str, Any]:
    return {w["id"]: w for w in found["widgets"]}


def plays(widget: dict[str, Any], what: str = "value") -> Any:
    return widget["result"]["totals"]["plays"][what]


def titles(db: Session, user: User) -> list[str]:
    return list(
        db.scalars(
            select(Notification.title)
            .where(Notification.user_id == user.id)
            .order_by(Notification.created_at)
        )
    )


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


@pytest.fixture
def ben(db: Session) -> User:
    return h.make_user(db, "ben")


@pytest.fixture(autouse=True)
def _facts_for_others(monkeypatch: pytest.MonkeyPatch) -> None:
    """Who gets a report reads only what can be counted for others: ``test_facts`` as if it could
    (``test_insights_report_recipients.py`` has real plays)."""
    monkeypatch.setattr(outside, "DATASETS", frozenset({*outside.DATASETS, "test_facts"}))


@pytest.fixture
def some_facts() -> Iterator[Any]:
    with h.facts(*FACTS) as ds:
        yield ds


# --- definitions ----------------------------------------------------------------------------------------------------------


def test_made_changed_copied_and_deleted(db: Session, ana: User, ben: User, some_facts: Any) -> None:
    ctx = ctx_of(db, ana)
    row = made(db, ana, schedule=MONTHLY, formats=["csv"])
    assert (row.version, row.scope, row.keep_runs) == (1, "personal", 12)
    changed = reports.update_report(ctx, row.id, version=1, name="  My   month ", config=config(COLORS))
    assert changed.version == 2 and changed.name == "My month" and len(changed.config["widgets"]) == 1
    assert changed.schedule == MONTHLY  # what isn't sent stays
    with pytest.raises(Conflict) as stale:
        reports.update_report(ctx, row.id, version=1, name="Old")
    assert stale.value.details == {"current_version": 2}

    copy = reports.duplicate(ctx, row.id)
    assert copy.name == "My month (copy)" and copy.config == row.config and not copy.enabled
    shown = reports.out(ctx, row)
    assert shown["schedule_text"] == "Monthly on day 1 at 06:00" and shown["titles"] == {"b": "By color"}
    assert shown["automatic_period"] == {"preset": "last_month"} and shown["next_run_at"] is not None
    assert reports.out(ctx, copy)["next_run_at"] is None

    for theirs in (lambda: reports.get(db, ben, row.id), lambda: reports.delete(ctx_of(db, ben), row.id),
                   lambda: reports.duplicate(ctx_of(db, ben), row.id), lambda: reports.recipients(db, reports.get(db, ben, row.id))):  # fmt: skip
        with pytest.raises(NotFound):
            theirs()
    reports.delete(ctx, row.id)
    assert [r.id for r in reports.listing(db, ana)] == [copy.id] and reports.listing(db, ben) == []
    assert (
        db.scalar(select(func.count()).select_from(ScheduledTask).where(ScheduledTask.entity_id == row.id))
        == 0
    )


def test_limits_and_what_is_wrong(db: Session, ana: User, some_facts: Any) -> None:
    h.set_settings(db, max_reports=1)
    made(db, ana)
    with pytest.raises(Conflict, match="You can keep 1 reports"):
        made(db, ana)
    for bad, place in (
        ({"config": config({**COLORS, "query": {**PLAYS, "dimensions": ["mood"]}})}, "config.widgets[0].query.dimensions[0]"),
        ({"config": {"widgets": []}}, "config.widgets"),
        ({"config": {**config(), "chart": 1}}, "config.chart"),
        ({"config": config(), "schedule": {"mode": "hourly"}}, "schedule.mode"),
        ({"config": config(), "formats": ["exe"]}, "formats"),
        ({"config": config(), "keep_runs": 0}, "keep_runs"),
        ({"config": config(), "name": "  "}, "name"),
    ):  # fmt: skip
        h.set_settings(db, max_reports=50)
        with pytest.raises(ValidationFailed) as wrong:
            reports.create(ctx_of(db, ana), **{"name": "X", **bad})
        assert place in (wrong.value.details or {})["fields"], bad
        db.rollback()


def test_numbers_that_need_a_permission_make_it_administrative(db: Session, ana: User) -> None:
    boss = h.make_user(db, "boss", role="admin")
    with h.facts(*FACTS):
        with pytest.raises(Forbidden):
            made(db, ana, SECRET)
        db.rollback()
        assert made(db, boss, SECRET).scope == "administrative"


# --- a run ----------------------------------------------------------------------------------------------------------------


def test_a_run_keeps_what_was_counted(db: Session, ana: User, some_facts: Any, dispatched: Any) -> None:
    row = made(db, ana)
    with h.recorded_signals() as seen:
        found = run(db, ana, row, dispatched)
    assert [n for n in seen.names if n.startswith("report")] == ["report_started", "report_finished"]
    assert found.status == "ready" and found.warnings == [] and found.origin["by"] == "user"
    shown = report_runs.out(db, ana, report_runs.open_run(db, ana, found.id))
    # March until the 18th is compared with the same 18 days of February
    assert shown["period"]["from"] == "2026-03-01" and shown["period"]["to"] == "2026-03-18"
    assert plays(answers(shown)["a"]) == 5 and plays(answers(shown)["a"], "previous") == 5
    assert h.rows(answers(shown)["b"]["result"], "plays") == {"red": 3, "blue": 2}
    assert shown["sections"] == [{"title": "", "widgets": ["a", "b"]}] and shown["own"]

    # neither new numbers nor a changed definition change what was made
    some_facts.facts.append(Fact(D, "green", 50))
    reports.update_report(ctx_of(db, ana), row.id, version=1, config=config(TOTAL))
    db.commit()
    again = report_runs.out(db, ana, report_runs.open_run(db, ana, found.id))
    assert plays(answers(again)["a"]) == 5 and len(again["widgets"]) == 2
    assert frozen.numbers(report_runs.answers_of(found, ana.id))["a"] == {
        "plays": 5, "plays_before": 5, "plays_change": 0, "plays_percent": None, "rows": 0,
    }  # fmt: skip
    newer = run(db, ana, row, dispatched)
    assert plays(answers(report_runs.out(db, ana, newer))["a"]) == 55
    assert reports.summary(db, row)["last_run"]["id"] == newer.id


def test_one_run_at_a_time_and_once_for_a_key(
    db: Session, ana: User, some_facts: Any, dispatched: Any
) -> None:
    row = made(db, ana)
    first = report_runs.start(db, ana, row, key="flow:1")
    second = report_runs.start(db, ana, row)
    assert first.created and not second.created and second.run.id == first.run.id and second.job is not None
    db.commit()
    h.run_jobs_inline(dispatched)
    repeated = report_runs.start(db, ana, row, key="flow:1")  # the step that started it is tried again
    assert not repeated.created and repeated.run.id == first.run.id and repeated.job is None
    assert report_runs.start(db, ana, row, key="flow:2").created


def test_old_runs_go_but_not_those_kept_or_the_last_good_one(
    db: Session, ana: User, some_facts: Any, dispatched: Any
) -> None:
    row = made(db, ana, keep_runs=2)
    first = run(db, ana, row, dispatched, keep=True).id
    second, third, fourth = (run(db, ana, row, dispatched).id for _ in range(3))
    there = set(db.scalars(select(InsightsReportRun.id)))
    assert there == {first, third, fourth} and second not in there
    report_runs.set_keep(db, ana, first, False)
    reports.delete(ctx_of(db, ana), row.id)
    assert db.scalar(select(func.count()).select_from(InsightsReportRun)) == 0


def test_a_question_that_fails_leaves_the_others(db: Session, dispatched: Any) -> None:
    boss = h.make_user(db, "boss", role="admin")
    with h.facts(*FACTS):
        row = made(db, boss, TOTAL, SECRET)
        boss.roles.clear()
        boss.roles.append(h.make_user(db, "ana").roles[0])
        db.commit()
        db.expire_all()
        found = run(db, boss, row, dispatched, notify=True)
        assert found.status == "ready" and found.permissions == []
        assert [(w["code"], w["widget"], w["reason"]) for w in found.warnings] == [
            ("widget_failed", "s", "forbidden")
        ]
        shown = answers(report_runs.out(db, boss, found))
        assert plays(shown["a"]) == 5 and shown["s"]["state"] == "failed" and shown["s"]["result"] is None
        assert titles(db, boss) == ["Your report is ready"]

        # nothing at all could be counted: the run fails, the last good one stays and the report says what to do
        reports.update_report(ctx_of(db, boss), row.id, version=1, config=config(TOTAL))
        row.config = config(SECRET)
        db.commit()
        failed = run(db, boss, row, dispatched, notify=True)
        assert failed.status == "failed" and failed.error is not None and failed.error["code"] == "forbidden"
        told = reports.summary(db, row)
        assert told["last_run"]["id"] == failed.id and told["last_good_run"]["id"] == found.id
        assert "Ask an administrator" in told["last_error"]["advice"]
        assert "couldn't be made" in titles(db, boss)[-1]


def test_an_error_is_tried_again(
    db: Session, ana: User, some_facts: Any, dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = made(db, ana)
    asked: list[str] = []
    real = widget_answers.answer

    def shaky(ctx: Context, widget: Any, frame: Any, **more: Any) -> dict[str, Any]:
        asked.append(widget.id)
        if widget.id == "b" and asked.count("b") < 3:
            return {**real(ctx, widget, frame, **more), "state": "failed", "result": None,
                    "error": {"code": "internal_error", "message": "No.", "details": None}}  # fmt: skip
        return real(ctx, widget, frame, **more)

    monkeypatch.setattr(widget_answers, "answer", shaky)
    started = report_runs.start(db, ana, row, as_of=NOW)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["waiting"]
    db.expire_all()
    assert started.run.status == "running" and len(started.run.data["answers"]) == 1
    for expected in ("waiting", "completed"):
        job = db.scalars(select(InsightsJob)).one()
        job.next_attempt_at = utcnow() - timedelta(seconds=1)
        db.commit()
        assert jobs.reconcile(db) == 1
        db.commit()
        assert h.run_jobs_inline(dispatched) == [expected]
        db.expire_all()
    assert started.run.status == "ready"
    assert asked == ["a", "b", "b", "b"]  # what was made stays


def test_a_run_without_its_worker_fails_later(db: Session, ana: User, some_facts: Any) -> None:
    started = report_runs.start(db, ana, made(db, ana))
    job = started.job
    assert job is not None
    job.status = "failed"
    started.run.created_at = utcnow() - timedelta(hours=1)
    db.commit()
    report_runs._tidy(db, utcnow())
    db.refresh(started.run)
    assert started.run.status == "failed" and started.run.error is not None


def test_cancelled_when_insights_is_turned_off(
    db: Session, ana: User, some_facts: Any, dispatched: Any
) -> None:
    row = made(db, ana)
    started = report_runs.start(db, ana, row)
    db.commit()
    h.set_preferences(db, ana, enabled=False)
    h.run_jobs_inline(dispatched)
    db.expire_all()
    assert started.run.status == "cancelled" and row.last_error is None


def test_files_come_with_a_run(db: Session, ana: User, some_facts: Any, dispatched: Any) -> None:
    run(db, ana, made(db, ana, formats=["csv", "json"]), dispatched, formats=("csv", "json"))
    files = db.scalars(select(InsightsExport).order_by(InsightsExport.format)).all()
    assert [(f.format, f.status, f.kind) for f in files] == [
        ("csv", "ready", "report"),
        ("json", "ready", "report"),
    ]


# --- schedules ------------------------------------------------------------------------------------------------------------


def due(db: Session, report: InsightsReport, now: datetime) -> list[uuid.UUID | None]:
    found = [d.entity_id for d in scheduling.claim_due(db, now=now) if d.task_name == report_schedule.TASK]
    db.commit()
    return found


def row_of(db: Session, report: InsightsReport) -> ScheduledTask:
    db.expire_all()
    return db.scalars(select(ScheduledTask).where(ScheduledTask.entity_id == report.id)).one()


def test_missed_times_are_made_up_for_once(db: Session, ana: User, some_facts: Any, dispatched: Any) -> None:
    h.set_timezone(db, ana, "Europe/Berlin")
    row = made(db, ana, period=None, schedule=MONTHLY)
    task = row_of(db, row)
    task.next_run_at = datetime(2025, 12, 1, 5, tzinfo=UTC)  # the server was off since November
    db.commit()
    assert due(db, row, NOW) == [row.id]
    assert row_of(db, row).next_run_at == datetime(2026, 4, 1, 4, tzinfo=UTC)
    assert due(db, row, NOW) == []
    found = report_runs.run_due(db, row.id, now=NOW)
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    assert found is not None and found.status == "ready"
    # made on the 18th, for the 1st of March: it is about February, compared with January
    assert found.data["as_of"] == "2026-03-01T05:00:00Z" and found.period["from"] == "2026-02-01"
    assert found.period["to"] == "2026-02-28"
    assert plays(answers(report_runs.out(db, ana, found))["a"]) == 5
    assert report_runs.run_due(db, row.id, now=NOW).id == found.id  # type: ignore[union-attr]  # the message came twice
    assert titles(db, ana) == ["Your report is ready"]


def test_not_while_insights_is_off_or_the_last_one_is_still_made(
    db: Session, ana: User, some_facts: Any
) -> None:
    row = made(db, ana, schedule={"mode": "daily", "time": "06:00"})

    def overdue() -> list[uuid.UUID | None]:
        row_of(db, row).next_run_at = NOW - timedelta(days=3)
        db.commit()
        return due(db, row, NOW)

    h.set_preferences(db, ana, enabled=False)
    assert overdue() == [] and row_of(db, row).next_run_at > NOW
    h.set_preferences(db, ana, enabled=True)
    started = report_runs.start(db, ana, row)
    db.commit()
    assert overdue() == []
    report_runs.delete_run(db, ana, started.run.id)
    db.commit()
    assert overdue() == [row.id]
    ana.is_active = False
    db.commit()
    assert overdue() == []


def test_a_new_time_zone_moves_the_schedule(db: Session, ana: User, some_facts: Any) -> None:
    daily = made(db, ana, schedule={"mode": "daily", "time": "06:00"})
    fixed = made(db, ana, schedule={"mode": "daily", "time": "06:00", "timezone": "UTC"})

    def hour(report: InsightsReport) -> int:
        return row_of(db, report).next_run_at.astimezone(UTC).hour

    before = row_of(db, fixed).next_run_at
    assert hour(daily) == 6
    center._set_timezone(db, ana, "Asia/Tokyo")
    db.commit()
    assert hour(daily) == 21 and row_of(db, fixed).next_run_at == before
    reports.update_report(ctx_of(db, ana), daily.id, version=1, enabled=False)
    db.commit()
    assert db.scalar(select(ScheduledTask.id).where(ScheduledTask.entity_id == daily.id)) is None


def test_quiet_hours_hold_back_the_message_not_the_report(
    db: Session, ana: User, some_facts: Any, dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notification is there at once; webhooks and modules hear of it after the quiet hours (the foundation's rule)."""
    from sonara.services.insights import notify

    monkeypatch.setattr(notify, "quiet_at", lambda hours, at: True)
    found = run(db, ana, made(db, ana), dispatched, notify=True)
    assert found.status == "ready" and titles(db, ana) == ["Your report is ready"]
    note = db.scalars(select(Notification)).one()
    assert notify.defer_outbound(db, ana.id, note.data)
    assert note.body == "Open it in Insights." and "blue" not in str(note.data)  # nothing of what is in it


# --- who else gets it -----------------------------------------------------------------------------------------------------


def test_others_get_it_until_they_say_no(
    db: Session, ana: User, ben: User, some_facts: Any, dispatched: Any
) -> None:
    ctx = ctx_of(db, ana)
    row = made(db, ana)
    before = run(db, ana, row, dispatched, deliver=True)
    reports.add_recipient(ctx, row.id, ben.id)
    for wrong in (ana.id, uuid.uuid4()):
        with pytest.raises(ValidationFailed):
            reports.add_recipient(ctx, row.id, wrong)
    db.commit()
    with pytest.raises(NotFound):  # what was made before isn't theirs
        report_runs.open_run(db, ben, before.id)
    alone = run(db, ana, row, dispatched)  # made by hand, for its owner
    with pytest.raises(NotFound):
        report_runs.open_run(db, ben, alone.id)
    sent = run(db, ana, row, dispatched, deliver=True)
    assert titles(db, ben) == ["A report you get is ready"] and "ana" not in str(
        db.scalars(select(Notification)).one().data
    )
    shown = report_runs.out(db, ben, report_runs.open_run(db, ben, sent.id))
    assert not shown["own"] and shown["owner"].id == ana.id and plays(answers(shown)["a"]) == 5
    assert all(
        r["drill"] is None for r in answers(shown)["b"]["result"]["rows"]
    )  # it would ask about their own plays
    assert [r["last_run"]["id"] for r in reports.received(db, ben)] == [sent.id]
    assert [r.id for r in report_runs.listing(db, ben)] == [sent.id] and reports.listing(db, ben) == []
    for theirs in (
        lambda: report_runs.set_keep(db, ben, sent.id, True),
        lambda: report_runs.delete_run(db, ben, sent.id),
    ):
        with pytest.raises(NotFound):
            theirs()

    reports.answer_invitation(db, ben, row.id, False)
    db.commit()
    with pytest.raises(NotFound):
        report_runs.open_run(db, ben, sent.id)
    run(db, ana, row, dispatched, deliver=True)
    assert len(titles(db, ben)) == 1
    reports.add_recipient(ctx, row.id, ben.id)  # asked again: no stays no
    assert [r["status"] for r in reports.recipients(db, row)] == ["declined"]
    with pytest.raises(Conflict):
        reports.remove_recipient(ctx, row.id, ben.id)
    reports.answer_invitation(db, ben, row.id, True)
    reports.remove_recipient(ctx, row.id, ben.id)
    assert reports.recipients(db, row) == [] and reports.received(db, ben) == []


def test_a_permission_is_looked_at_when_it_is_sent_and_when_it_is_opened(
    db: Session, ana: User, dispatched: Any
) -> None:
    boss, deputy = h.make_user(db, "boss", role="admin"), h.make_user(db, "deputy", role="admin")
    with h.facts(*FACTS):
        row = made(db, boss, TOTAL, SECRET)
        with pytest.raises(ValidationFailed) as refused:
            reports.add_recipient(ctx_of(db, boss), row.id, ana.id)
        assert "same permissions" in str((refused.value.details or {})["fields"])
        reports.add_recipient(ctx_of(db, boss), row.id, deputy.id)
        db.commit()
        first = run(db, boss, row, dispatched, deliver=True)
        assert first.permissions == ["storage.manage"] and first.scope == "administrative"
        assert report_runs.open_run(db, deputy, first.id).id == first.id
        with pytest.raises(Forbidden) as by_key:
            report_runs.open_run(db, boss, first.id, via_key=True)
        assert by_key.value.details == {"api_key": True}

        deputy.roles[:] = ana.roles
        db.commit()
        db.expire_all()
        with pytest.raises(Forbidden) as lacking:
            report_runs.open_run(db, deputy, first.id)
        assert lacking.value.details == {"missing": ["storage.manage"]}
        assert report_runs.listing(db, deputy) == [] and reports.received(db, deputy)[0]["last_run"] is None
        run(db, boss, row, dispatched, deliver=True)
        assert len(titles(db, deputy)) == 1  # nothing more was sent
        assert [r["can_open"] for r in reports.recipients(db, row)] == [False]


def test_a_restricted_reader_sees_no_hidden_names(db: Session, ana: User, dispatched: Any) -> None:
    child = h.make_user(db, "child", hide_explicit=True)
    clean = h.song(db, "Clean", artist="Open", file=True)
    dirty = h.song(db, "Dirty", artist="Closed", file=True, explicit=True)
    ids = [str(t.artist_links[0].artist_id) for t in (clean, dirty)]
    artists = {"id": "c", "type": "table", "query": {**PLAYS, "dimensions": ["artist"]}}
    with h.facts(Fact(D, artist=ids[0], n=2), Fact(D, artist=ids[1], n=9)):
        row = made(db, ana, artists)
        reports.add_recipient(ctx_of(db, ana), row.id, child.id)
        db.commit()
        found = run(db, ana, row, dispatched, deliver=True)
    labels = {
        user.username: [
            r["keys"]["artist"]["label"]
            for r in answers(report_runs.out(db, user, found))["c"]["result"]["rows"]
        ]
        for user in (ana, child)
    }
    assert labels == {"ana": ["Closed", "Open"], "child": [frozen.HIDDEN, "Open"]}
    db.delete(dirty)  # what is gone from the library keeps its name for its owner
    db.commit()


# --- snapshots and modules ------------------------------------------------------------------------------------------------


def test_a_snapshot_of_a_dashboard(
    db: Session, ana: User, ben: User, some_facts: Any, dispatched: Any
) -> None:
    page = dashboards.create(ctx_of(db, ana), name="Mine", config={
        "sections": [{"title": "One", "widgets": [TOTAL]}, {"title": "Two", "widgets": [COLORS]}],
        "period": {"from": "2026-03-01", "to": "2026-03-31"}})  # fmt: skip
    db.commit()
    started = report_runs.snapshot(db, ana, page, title="Spring")
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    shown = report_runs.out(db, ana, report_runs.open_run(db, ana, started.run.id))
    assert shown["title"] == "Spring" and [s["title"] for s in shown["sections"]] == ["One", "Two"]
    assert plays(answers(shown)["a"]) == 5 and shown["report_id"] is None
    assert [r.id for r in report_runs.listing(db, ana, dashboard_id=page.id)] == [started.run.id]
    with pytest.raises(NotFound):
        report_runs.open_run(db, ben, started.run.id)


def test_what_a_module_said_is_kept(
    db: Session, ana: User, some_facts: Any, dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run asks the module itself (``fetch``), with nothing uncommitted, and keeps the answer."""
    import sys

    said = {"status": "ready", "module_id": "weather", "module_name": "Weather", "key": "rain", "title": "Rain",
            "blocks": [{"type": "text", "text": "It rained."}], "stale": False}  # fmt: skip
    asked: list[Any] = []

    def fetch(
        session: Session, user: User, module_id: str, key: str, first: date, last: date
    ) -> dict[str, Any]:
        assert not session.new
        assert not session.dirty
        asked.append((user.username, module_id, key, first, last))
        return said

    monkeypatch.setitem(
        sys.modules, "sonara.services.insights.extensions", SimpleNamespace(fetch=fetch, content=None)
    )
    widget = {"id": "m", "type": "module", "options": {"module": {"module_id": "weather", "key": "rain"}}}
    found = run(db, ana, made(db, ana, TOTAL, widget), dispatched)
    assert asked == [("ana", "weather", "rain", date(2026, 3, 1), date(2026, 3, 18))]
    assert answers(report_runs.out(db, ana, found))["m"]["module"]["blocks"] == said["blocks"]


def test_what_is_kept_stays_small() -> None:
    rows = [{"keys": {"color": {"id": str(n), "label": "x" * 80}}, "values": {}} for n in range(4000)]
    answer = {"id": "a", "state": "ready", "result": {"rows": rows, "warnings": []}}
    small = {"id": "b", "state": "ready", "result": {"rows": rows[:3], "warnings": []}}
    kept = frozen.fit([answer, small], 100_000)
    assert frozen.size(kept) <= 101_000 and len(kept[1]["result"]["rows"]) == 3
    assert [w["code"] for w in kept[0]["result"]["warnings"]] == ["truncated"]
    assert len(answer["result"]["rows"]) == 4000


# --- templates and files --------------------------------------------------------------------------------------------------


def test_the_examples_say_what_is_missing(db: Session, ana: User) -> None:
    """Without the data of the other areas nothing can be made of them, and they say so instead of failing."""
    ctx = ctx_of(db, ana)
    listed = {t["key"]: t for t in reports.templates(ctx)}
    assert {"nightcore_remote", "weekend_genres", "lossless_unheard", "blend_artists"} <= listed.keys()
    for key, item in listed.items():
        assert item["available"] or item["left_out"], key
    with pytest.raises(NotFound):
        reports.from_template(ctx, "nope")


def test_a_file_for_another_server(db: Session, ana: User, ben: User, some_facts: Any) -> None:
    row = made(db, ana, schedule={**MONTHLY, "timezone": "Europe/Berlin"})
    file, left_out = reports.export_file(ctx_of(db, ana), row.id)
    assert file["kind"] == "report" and file["schedule"] == MONTHLY and left_out == []
    assert str(ana.id) not in str(file)
    nothing, review = reports.import_file(ctx_of(db, ben), file, preview=True)
    assert nothing is None and review["widgets"] == 2 and review["problems"] == []
    made_there, _ = reports.import_file(ctx_of(db, ben), file)
    assert made_there is not None and not made_there.enabled and made_there.config == row.config
    with pytest.raises(ValidationFailed):
        dashboards.import_file(ctx_of(db, ben), file)
