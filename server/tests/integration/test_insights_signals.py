"""Phase 43: signals and what follows from them: realtime and hook events, notifications and their digest, the tick, the
ledger, limits of the server passed on, and ids that follow a merge."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import InsightsFilter, InsightsLedgerEntry, Notification, User
from sonara.services import hooks
from sonara.services.insights import events, ledger, merges, notify, registry, signals, tick
from tests import insights_helpers as h

DAY = date(2026, 3, 18)


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


def _notes(db: Session, user: User) -> list[Notification]:
    db.expire_all()
    return list(
        db.scalars(
            select(Notification).where(Notification.user_id == user.id).order_by(Notification.created_at)
        )
    )


def _report(db: Session, user: User, name: str = "report_finished", **more: Any) -> uuid.UUID:
    run_id = uuid.uuid4()
    signals.send(db, name, user, **{"run_id": run_id, "report_id": uuid.uuid4(), **more})
    db.commit()
    return run_id


# --- signals --------------------------------------------------------------------------------------------------------------


def test_a_signal_only_carries_what_it_declares(db: Session, ana: User) -> None:
    with pytest.raises((TypeError, ValueError)):
        signals.send(db, "streak", ana, days=7, day=DAY, title="Alpha")
    with pytest.raises((KeyError, ValueError)):
        signals.send(db, "rained", ana)


def test_a_handler_that_fails_stops_nobody(db: Session, ana: User, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []

    def broken(inner: Session, user_id: uuid.UUID | None, data: Any) -> None:
        inner.add(InsightsLedgerEntry(user_id=ana.id, kind="half", subject_key="x", period_key=""))
        inner.flush()
        raise RuntimeError("boom")

    def after(inner: Session, user_id: uuid.UUID | None, data: Any) -> None:
        ran.append(str(user_id))

    signals.on("streak", order=1)(broken)
    signals.on("streak", order=2)(after)
    try:
        monkeypatch.setattr(signals, "strict", False)
        signals.send(db, "streak", ana, days=7, day=DAY)
        db.commit()
    finally:
        signals.off(broken)
        signals.off(after)
    assert ran == [str(ana.id)] and not ledger.seen(db, ana.id, "half", "x")  # what it did is undone


# --- events ---------------------------------------------------------------------------------------------------------------


def test_hook_events_carry_exactly_what_they_declare(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = {name: uuid.uuid4() for name in ("achievement_id", "artist_id", "genre_id", "run_id", "export_id")}
    sent: list[tuple[str, User | None, dict[str, Any]]] = [
        (
            "milestone",
            ana,
            {"achievement_id": ids["achievement_id"], "key": "plays_1000", "value": 1000, "day": DAY},
        ),
        ("streak", ana, {"days": 30, "day": DAY}),
        ("favorite_artist", ana, {"artist_id": ids["artist_id"], "plays": 12}),
        ("genre_discovered", ana, {"genre_id": ids["genre_id"], "day": DAY}),
        ("report_finished", ana, {"run_id": ids["run_id"], "warnings": 1}),
        ("report_failed", ana, {"run_id": uuid.uuid4(), "code": "too_big"}),
        ("export_finished", ana, {"export_id": ids["export_id"], "kind": "query", "format": "csv"}),
        ("completeness_dropped", None, {"check": "genres", "before": 90, "after": 80, "missing": 12}),
    ]
    with h.recorded_events(monkeypatch) as seen:
        for name, user, data in sent:
            signals.send(db, name, user, **data)
        db.commit()
    sent_hooks = [event for event in seen.hooks if event[0] != "notification.created"]
    assert {name for name, _, _ in sent_hooks} == set(registry.EVENTS)
    for name, payload, user_id in sent_hooks:
        assert set(payload) == set(registry.EVENTS[name].payload), name
        assert (user_id is None) == (registry.EVENTS[name].audience == "system")
    assert seen.hook("insights.streak_reached") == [{"days": 30, "date": "2026-03-18"}]
    assert {t for _, t, _ in seen.realtime} <= {*registry.REALTIME_TYPES, "notification.created"}


def test_names_and_times_never_leave_the_server() -> None:
    assert events.clean({"a": uuid.UUID(int=1), "b": DAY, "c": [1, 2], "d": None})["b"] == "2026-03-18"
    for bad in ("Alpha Song", utcnow(), {"a": 1}, [[1]], "x" * 65):
        with pytest.raises(ValueError, match="Insights event payloads"):
            events.clean({"key": bad})


def test_nothing_is_said_while_insights_is_off(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    h.set_preferences(db, ana, enabled=False)
    with h.recorded_events(monkeypatch) as seen:
        signals.send(db, "streak", ana, days=7, day=DAY)
        signals.send(db, "updated", ana, data_version=3)
        _report(db, ana)
    assert seen.hooks == [] and _notes(db, ana) == []
    assert not [t for _, t, _ in seen.realtime if t == "insights.updated"]


def test_newer_numbers_are_announced_at_most_every_five_minutes(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    ben = h.make_user(db, "ben")
    with h.recorded_events(monkeypatch) as seen:
        for version in (1, 2, 3):
            signals.send(db, "updated", ana, data_version=version)
        signals.send(db, "updated", ben, data_version=9)
        db.commit()
    assert seen.of("insights.updated") == [
        {"data_version": 1, "again_in_s": 300},
        {"data_version": 9, "again_in_s": 300},
    ]
    assert [ids for ids, _, _ in seen.realtime] == [[ana.id], [ben.id]]


def test_a_play_that_is_counted_is_announced(db: Session, ana: User) -> None:
    from sonara.services.timemachine import events as timemachine_events

    with h.recorded_signals() as seen:
        timemachine_events.coverage_updated(db, ana.id, data_version=4, status="ready")
        db.commit()
    assert [(n, u, d.data_version) for n, u, d in seen.sent] == [("updated", ana.id, 4)]


def test_limits_of_the_server_go_to_those_who_may_see_them(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = h.make_user(db, "root", role="admin")
    for name in events.THRESHOLDS:
        assert name in hooks.OBSERVERS
    with h.recorded_events(monkeypatch) as seen:
        events.forward(
            db, "storage.budget_threshold_reached", {"percent": 90, "scope": "server", "name": "Secret"}
        )
        db.commit()
    assert [(ids, p) for ids, t, p in seen.realtime if t == "insights.threshold_reached"] == [
        ([admin.id], {"source": "budget", "percent": 90, "scope": "server", "scope_id": None})
    ]
    assert seen.hooks == []  # the event itself was sent by the feature it belongs to


# --- notifications --------------------------------------------------------------------------------------------------------


def test_reports_and_exports_are_told_once(db: Session, ana: User) -> None:
    run_id = _report(db, ana)
    signals.send(db, "report_finished", ana, run_id=run_id)  # the job ran twice
    _report(db, ana, warnings=2)
    _report(db, ana, "report_failed", code="timeout")
    signals.send(db, "export_finished", ana, export_id=uuid.uuid4(), kind="query", format="csv")
    _report(db, ana, notify=False)  # they were looking at it
    found = _notes(db, ana)
    assert [n.title for n in found] == [
        "Your report is ready", "Your report is ready", "A report couldn't be made", "Your file is ready"]  # fmt: skip
    assert all(n.category == "insights" and n.data["event"] in registry.NOTIFICATION_KINDS for n in found)
    assert found[0].data["run_id"] == str(run_id)


def test_achievements_are_only_told_to_who_asked(db: Session, ana: User) -> None:
    def reach(**more: Any) -> None:
        signals.send(db, "milestone", ana, achievement_id=uuid.uuid4(), key="plays_1000", value=1000, **more)
        db.commit()

    reach()
    assert _notes(db, ana) == []
    h.set_preferences(db, ana, achievements=True, achievement_notifications=True)
    reach(announce=False)  # years ago, found in an import
    assert _notes(db, ana) == []
    reach()
    (note,) = _notes(db, ana)
    assert note.title == "You reached an achievement" and "1000" not in f"{note.title}{note.body}"


def test_achievements_can_wait_for_a_digest(db: Session, ana: User) -> None:
    h.set_settings(db, digest_frequency="weekly")
    h.set_preferences(db, ana, achievements=True, achievement_notifications=True)
    for key in ("plays_1000", "days_100"):
        signals.send(db, "milestone", ana, achievement_id=uuid.uuid4(), key=key)
    run_id = _report(db, ana)  # somebody waits for it: at once
    assert [n.data["event"] for n in _notes(db, ana)] == ["report_ready"] and run_id
    now = utcnow()
    assert tick.run(now=now + timedelta(days=3), only="notify.digest") == {"notify.digest": 0}
    assert tick.run(now=now + timedelta(days=7), only="notify.digest") == {"notify.digest": 1}
    assert tick.run(now=now + timedelta(days=14), only="notify.digest") == {"notify.digest": 0}
    digest = _notes(db, ana)[-1]
    assert digest.title == "You reached 2 achievements" and digest.data == {"event": "digest", "count": 2}


def test_texts_name_nothing() -> None:
    assert set(registry.NOTIFICATION_KINDS) <= set(notify.TEXTS)
    for title, body in notify.TEXTS.values():
        assert "{" not in title + body and len(title) < 60


# --- the tick and the ledger ------------------------------------------------------------------------------------------------


def test_a_step_that_fails_stops_no_other_and_is_tried_again(db: Session) -> None:
    ran: list[str] = []

    def bad(inner: Session, now: datetime) -> int:
        ran.append("bad")
        raise RuntimeError("boom")

    tick.register("test.bad", bad, timedelta(hours=1), order=1)
    tick.register("test.good", lambda inner, now: 3, timedelta(hours=1), order=2)
    try:
        first, second = tick.run(), tick.run()
    finally:
        for name in ("test.bad", "test.good"):
            tick._steps.pop(name)
    assert first["test.bad"] == -1 and first["test.good"] == 3 and "jobs.prune" in first
    assert second == {"test.bad": -1} and ran == ["bad", "bad"]  # the others are done for their hour


def test_while_off_only_what_was_promised_runs(db: Session) -> None:
    h.set_settings(db, enabled=False)
    assert set(tick.run()) == {"jobs.prune", "ledger.prune", "notify.quiet"}


def test_the_tick_is_scheduled_and_recorded(db: Session) -> None:
    from sonara.models import ScheduledTask
    from sonara.services import scheduling
    from sonara.worker import tasks_insights

    scheduling.ensure_system_schedules(db)
    db.commit()
    assert tasks_insights.insights_tick.run()["jobs.prune"] == 0
    row = db.scalars(select(ScheduledTask).where(ScheduledTask.task_name == "insights.tick")).one()
    assert row.enabled and row.last_error is None


def test_once_is_once(db: Session, ana: User) -> None:
    ben = h.make_user(db, "ben")
    assert ledger.once(db, ana.id, "streak", 7, "2026-03") and not ledger.once(
        db, ana.id, "streak", 7, "2026-03"
    )
    assert ledger.once(db, ana.id, "streak", 7, "2026-04") and ledger.once(db, ben.id, "streak", 7, "2026-03")
    assert ledger.once(db, None, "streak", 7) and not ledger.once(db, None, "streak", 7)
    db.commit()
    assert ledger.forget(db, ana.id, "streak") == 2 and ledger.once(db, ana.id, "streak", 7, "2026-03")
    assert ledger.prune(db, now=utcnow() + timedelta(days=900)) == 3


# --- merges ----------------------------------------------------------------------------------------------------------------


def test_saved_definitions_follow_a_merge(db: Session, ana: User) -> None:
    old, new = h.song(db, "Alpha", artist="One"), h.song(db, "Alpha (2)", artist="Two")
    tree = {"any": [{"field": "track", "op": "in", "value": [str(old.id), str(new.id)]},
                    {"field": "recording", "op": "eq", "value": f"t:{old.id}"}]}  # fmt: skip
    row = InsightsFilter(user_id=ana.id, name="Mine", dataset="listening", tree=tree)
    db.add(row)
    db.commit()
    told: list[Any] = []
    key = "tests.told"
    merges._handlers[key] = lambda db, kind, source, target: told.append((kind, source, target))
    try:
        merges.merged(db, "track", old.id, new.id)
        db.commit()
    finally:
        merges._handlers.pop(key)
    db.expire_all()
    assert row.tree["any"][0]["value"] == [str(new.id)] and row.tree["any"][1]["value"] == f"t:{new.id}"
    assert told == [("track", old.id, new.id)]


def test_the_library_calls_the_merge_hook(db: Session, ana: User) -> None:
    """Every way two things become one in the library tells Insights (audit ID9)."""
    from sonara.services.metadata import genres

    rock, metal = h.genre(db, "Test rock"), h.genre(db, "Test metal")
    tree = {"field": "genre", "op": "eq", "value": str(rock.id)}
    db.add(InsightsFilter(user_id=ana.id, name="Rock", dataset="listening", tree=tree))
    db.commit()
    genres.merge_genres(db, metal, [rock.id])
    db.commit()
    db.expire_all()
    assert db.scalars(select(InsightsFilter)).one().tree["value"] == str(metal.id)
