"""Phase 43: when reports run by themselves. The expected times were written down by hand from a calendar (March 2026 begins
on a Sunday; Europe/Berlin goes to summer time on 29 March 2026 and back on 25 October)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.models import InsightsReport
from sonara.services.insights import report_schedule

BERLIN = "Europe/Berlin"
DB: Any = None  # a schedule with its own time zone asks nothing


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def report(**schedule: Any) -> InsightsReport:
    made = report_schedule.validate({"timezone": BERLIN, **schedule})
    return InsightsReport(schedule=made, enabled=True)


def following(row: InsightsReport, after: str, count: int) -> list[str]:
    out, cursor = [], at(after)
    for _ in range(count):
        found = report_schedule.next_at(DB, row, cursor)
        assert found is not None
        out.append(f"{found.astimezone(UTC):%Y-%m-%dT%H:%M}")
        cursor = found
    return out


@pytest.mark.parametrize(
    ("schedule", "after", "expected"),
    [
        # 6 in the morning is 5 UTC in winter and 4 in summer
        ({"mode": "daily", "time": "06:00"}, "2026-03-27T12:00",
         ["2026-03-28T05:00", "2026-03-29T04:00", "2026-03-30T04:00"]),
        ({"mode": "weekly", "time": "06:00", "days": ["mon", "thu"]}, "2026-03-18T12:00",
         ["2026-03-19T05:00", "2026-03-23T05:00", "2026-03-26T05:00", "2026-03-30T04:00"]),
        # a day a month doesn't have is its last one
        ({"mode": "monthly", "time": "06:00", "day_of_month": 31}, "2026-01-31T12:00",
         ["2026-02-28T05:00", "2026-03-31T04:00", "2026-04-30T04:00"]),
        ({"mode": "quarterly", "time": "00:30", "day_of_month": 1, "month_of_quarter": 1}, "2026-03-18T12:00",
         ["2026-03-31T22:30", "2026-06-30T22:30", "2026-09-30T22:30", "2026-12-31T23:30"]),
        ({"mode": "yearly", "time": "06:00", "day_of_month": 29, "month": 2}, "2026-03-18T12:00",
         ["2027-02-28T05:00", "2028-02-29T05:00"]),
        ({"mode": "cron", "cron": "0 7 1,15 * *"}, "2026-03-18T12:00", ["2026-04-01T05:00", "2026-04-15T05:00"]),
        # 02:30 doesn't exist on 29 March (it runs when the clock has jumped to 3), and comes twice on 25 October: once each
        ({"mode": "daily", "time": "02:30"}, "2026-03-28T12:00", ["2026-03-29T01:00", "2026-03-30T00:30"]),
        ({"mode": "daily", "time": "02:30"}, "2026-10-24T12:00", ["2026-10-25T00:30", "2026-10-26T01:30"]),
    ],
)  # fmt: skip
def test_the_next_times(schedule: dict[str, Any], after: str, expected: list[str]) -> None:
    assert following(report(**schedule), after, len(expected)) == expected


@pytest.mark.parametrize(
    ("schedule", "now", "due"),
    [
        ({"mode": "weekly", "time": "06:00", "days": ["mon"]}, "2026-03-18T12:00", "2026-03-16T05:00"),
        ({"mode": "monthly", "time": "06:00", "day_of_month": 1}, "2026-03-18T12:00", "2026-03-01T05:00"),
        ({"mode": "yearly", "time": "06:00", "day_of_month": 1, "month": 1}, "2026-12-30T00:00", "2026-01-01T05:00"),
        ({"mode": "daily", "time": "06:00"}, "2026-03-18T05:00", "2026-03-18T05:00"),
    ],
)  # fmt: skip
def test_after_a_break_the_latest_time_counts(schedule: dict[str, Any], now: str, due: str) -> None:
    """However many were missed, there is one to make up for: the latest."""
    assert report_schedule.slot(DB, report(**schedule), at(now)) == at(due)


def test_a_report_that_is_off_has_no_next_time() -> None:
    row = report(mode="daily", time="06:00")
    row.enabled = False
    assert report_schedule.next_at(DB, row, at("2026-03-18T12:00")) is None
    assert (
        report_schedule.slot(DB, InsightsReport(schedule=None, enabled=True), at("2026-03-18T12:00")) is None
    )


@pytest.mark.parametrize(
    ("raw", "place"),
    [
        ("daily", "schedule"),
        ({}, "schedule.mode"),
        ({"mode": "interval", "every": 5}, "schedule.mode"),
        ({"mode": "once"}, "schedule.mode"),
        ({"mode": "daily", "time": "25:00"}, "schedule.time"),
        ({"mode": "weekly", "time": "06:00", "days": []}, "schedule.days"),
        ({"mode": "monthly", "time": "06:00", "day_of_month": 32}, "schedule.day_of_month"),
        ({"mode": "monthly", "time": "06:00", "day_of_month": True}, "schedule.day_of_month"),
        ({"mode": "quarterly", "time": "06:00", "day_of_month": 1, "month_of_quarter": 4}, "schedule.month_of_quarter"),
        ({"mode": "daily", "time": "06:00", "timezone": "Mars/Base"}, "schedule.timezone"),
        ({"mode": "daily", "time": "06:00", "shell": "rm"}, "schedule.shell"),
        ({"mode": "cron", "cron": "nonsense"}, "schedule.cron"),
        ({"mode": "cron", "cron": "*/30 * * * *"}, "schedule.cron"),  # every half hour
        ({"mode": "cron", "cron": "0 0 30 2 *"}, "schedule.cron"),  # never
    ],
)  # fmt: skip
def test_what_is_wrong_is_named(raw: Any, place: str) -> None:
    with pytest.raises(ValidationFailed) as wrong:
        report_schedule.validate(raw)
    assert place in (wrong.value.details or {})["fields"]


def test_only_what_the_mode_uses_is_kept() -> None:
    raw = {
        "mode": "daily",
        "time": "06:00",
        "days": ["mon"],
        "day_of_month": 3,
        "cron": None,
        "timezone": None,
    }
    assert report_schedule.validate(raw) == {"mode": "daily", "time": "06:00"}
    assert report_schedule.validate(None) is None
    assert report_schedule.validate({"mode": "cron", "cron": "0 * * * *"})  # once an hour


def test_the_period_is_what_had_just_ended() -> None:
    found = {
        mode: report_schedule.finished_before(DB, None, {"mode": mode, "timezone": "UTC"}).preset  # type: ignore[arg-type]
        for mode in ("daily", "weekly", "monthly", "quarterly", "yearly")
    }
    assert found == {"daily": "yesterday", "weekly": "last_week", "monthly": "last_month",
                     "quarterly": "last_quarter", "yearly": "last_year"}  # fmt: skip
    for cron, preset in (("0 7 * * *", "yesterday"), ("0 7 * * 1", "last_7"), ("0 7 1,15 * *", "last_30"),
                         ("0 7 1 */3 *", "last_90"), ("0 7 1 1 *", "last_365")):  # fmt: skip
        schedule = {"mode": "cron", "cron": cron, "timezone": "UTC"}
        assert report_schedule.finished_before(DB, None, schedule).preset == preset  # type: ignore[arg-type]
