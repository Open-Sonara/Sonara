"""Sonara Time Machine automation rules that need no database (Phase 41, builder BA): when the daily run is due
(the notify hour, quiet hours across midnight, a notify hour inside the quiet hours), the quiet-hours window, dynamic
mix cadences, February 29 anniversaries, plain notification text and the Flow nodes' declarations."""

from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from sonara.services.flow import nodes
from sonara.services.timemachine import daily, notify
from sonara.services.timemachine.preferences import QuietHours, TimeMachinePreferences

ZONE = ZoneInfo("Pacific/Auckland")


def prefs(**changes: Any) -> TimeMachinePreferences:
    return TimeMachinePreferences.model_validate(changes)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 6, day, hour, minute, tzinfo=ZONE)


@pytest.mark.parametrize(
    ("quiet", "clock", "inside"),
    [
        (QuietHours(enabled=True, start="22:00", end="07:00"), time(23, 30), True),
        (QuietHours(enabled=True, start="22:00", end="07:00"), time(0, 0), True),
        (QuietHours(enabled=True, start="22:00", end="07:00"), time(6, 59), True),
        (QuietHours(enabled=True, start="22:00", end="07:00"), time(7, 0), False),
        (QuietHours(enabled=True, start="22:00", end="07:00"), time(21, 59), False),
        (QuietHours(enabled=True, start="13:00", end="15:00"), time(14, 0), True),
        (QuietHours(enabled=True, start="13:00", end="15:00"), time(15, 0), False),
        (QuietHours(enabled=True, start="09:00", end="09:00"), time(9, 0), False),  # an empty window
        (QuietHours(enabled=False, start="22:00", end="07:00"), time(23, 0), False),
    ],
)
def test_quiet_hours_window(quiet: QuietHours, clock: time, inside: bool) -> None:
    assert notify.quiet_at(quiet, clock) is inside


def test_the_daily_run_is_due_once_a_local_day_from_the_notify_hour() -> None:
    p = prefs(notify_hour=9)
    assert not daily.due(p, at(15, 8, 59), None)
    assert daily.due(p, at(15, 9), None)
    assert daily.due(p, at(15, 23), date(2026, 6, 14))
    assert not daily.due(p, at(15, 23), date(2026, 6, 15))  # ran today
    assert daily.due(p, at(16, 0, 5), date(2026, 6, 15)) is False  # a new day, before 09:00


def test_quiet_hours_hold_the_daily_run_across_midnight() -> None:
    quiet = {"enabled": True, "start": "22:00", "end": "07:00"}
    p = prefs(
        notify_hour=6, quiet_hours=quiet
    )  # the notify hour is inside the quiet hours: it waits for 07:00
    assert not daily.due(p, at(15, 6, 30), date(2026, 6, 14))
    assert daily.due(p, at(15, 7), date(2026, 6, 14))
    late = prefs(notify_hour=23, quiet_hours=quiet)  # 23:00 is quiet: the run happens at 07:00 instead
    assert not daily.due(late, at(15, 23, 30), date(2026, 6, 14))
    assert not daily.due(late, at(16, 3), date(2026, 6, 15))
    assert daily.due(late, at(16, 7), date(2026, 6, 15))
    normal = prefs(notify_hour=9, quiet_hours=quiet)
    assert not daily.due(normal, at(15, 8), date(2026, 6, 14)) and daily.due(
        normal, at(15, 9), date(2026, 6, 14)
    )
    assert not daily.due(
        normal, at(15, 22, 30), date(2026, 6, 14)
    )  # missed the day until quiet: next morning


def test_who_gets_a_daily_run() -> None:
    assert daily.wants_run(prefs(), has_history=True)
    assert not daily.wants_run(prefs(), has_history=False)
    assert daily.wants_run(prefs(notifications=True), has_history=False)  # memory reminders
    assert daily.wants_run(prefs(automated=False, notifications=True), has_history=True)
    assert not daily.wants_run(prefs(automated=False), has_history=True)
    assert not daily.wants_run(prefs(enabled=False, notifications=True), has_history=True)


@pytest.mark.parametrize(
    ("refresh", "last", "due"),
    [
        ("daily", None, True),
        ("daily", date(2026, 6, 14), True),
        ("daily", date(2026, 6, 15), False),
        ("weekly", date(2026, 6, 8), True),
        ("weekly", date(2026, 6, 9), False),
        ("monthly", date(2026, 5, 31), True),
        ("monthly", date(2026, 6, 1), False),
        (None, None, False),
    ],
)
def test_dynamic_mix_cadence(refresh: str | None, last: date | None, due: bool) -> None:
    assert daily.refresh_due(refresh, last, date(2026, 6, 15)) is due


def test_february_29_anniversaries() -> None:
    feb28 = date(2027, 2, 28)
    assert daily._same_day(2016, feb28) == (date(2016, 2, 28), date(2016, 2, 29))  # celebrated on the 28th
    assert daily._same_day(2015, feb28) == (date(2015, 2, 28), date(2015, 2, 28))
    assert daily._same_day(2015, date(2028, 2, 29)) is None  # no 29 February in 2015
    assert daily._same_day(2016, date(2028, 2, 28)) == (
        date(2016, 2, 28),
        date(2016, 2, 28),
    )  # 2028 has a 29th


def test_anniversary_text_names_no_titles() -> None:
    one = [(SimpleNamespace(kind="first_event"), date(2016, 6, 15), 1)]
    assert daily._anniversary_text(one) == ("A musical anniversary today",  # type: ignore[arg-type]
                                            "Your first known listen was 1 year ago today.")  # fmt: skip
    artist = [(SimpleNamespace(kind="first_artist"), date(2016, 6, 15), 10)]
    assert (
        daily._anniversary_text(artist)[1] == "Your first known listen of an artist was 10 years ago today."
    )  # type: ignore[arg-type]
    three = [(SimpleNamespace(kind="plays_100"), date(2016, 6, 15), 10)] * 3
    assert daily._anniversary_text(three) == ("Musical anniversaries today",  # type: ignore[arg-type]
                                              "3 of your milestones happened on this date in earlier years.")  # fmt: skip


def test_flow_nodes_are_personal_and_need_library_stream() -> None:
    ours = {n.type: n for n in nodes.all_nodes() if n.type.startswith(("condition.timemachine.",
                                                                        "action.timemachine."))}  # fmt: skip
    assert (
        sum(t.startswith("condition.") for t in ours) == 11
        and sum(t.startswith("action.") for t in ours) == 11
    )
    for spec in ours.values():
        assert (
            spec.scopes == ("personal",)
            and spec.permission == "library.stream"
            and spec.group == "Time Machine"
        )
        assert spec.dry_run == ("safe" if spec.category == "condition" else "simulated")
        keys = [f.key for f in spec.fields]
        assert len(keys) == len(set(keys)) and "as_user" not in keys  # personal workflows act for their owner
    # every notification a workflow sends goes through the opt-in action, never Flow's own in-app one
    assert ours["action.timemachine.notify"].emits == ()


@pytest.mark.parametrize(
    ("spec", "today", "expected"),
    [
        ("last-month", date(2027, 1, 1), "month:2026-12"),
        ("last-month", date(2026, 3, 31), "month:2026-02"),
        ("LAST-MONTH ", date(2026, 7, 15), "month:2026-06"),
        ("last-year", date(2027, 1, 1), "year:2026"),
        ("last-week", date(2027, 1, 4), "week:2026-W53"),  # a Monday: the week before is 2026's 53rd ISO week
        ("last-week", date(2026, 6, 17), "week:2026-W24"),
        (" year:2015", date(2026, 6, 17), "year:2015"),
        ("ago:10y", date(2026, 6, 17), "ago:10y"),
    ],
)
def test_relative_periods_in_flow(spec: str, today: date, expected: str) -> None:
    from sonara.services.flow.nodes import actions_timemachine
    from sonara.services.timemachine import periods

    assert actions_timemachine.relative(spec, today) == expected
    periods.check_syntax(expected)
