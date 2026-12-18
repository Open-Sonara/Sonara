"""Phase 43: the days a question is about: presets, dates, the part that has passed, what it is compared with, buckets."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from sonara.core.errors import ValidationFailed
from sonara.services.insights.query import periods
from sonara.services.insights.query.schema import InsightsQuery, Period, parse

WEDNESDAY = date(2026, 3, 18)


def span(
    preset: str | None = None, *, today: date = WEDNESDAY, week: str = "monday", **raw: Any
) -> periods.Span:
    period = Period.model_validate({"preset": preset} if preset else raw)
    return periods.resolve(period, today=today, week_starts=week, first_day=lambda: date(2014, 5, 2))


@pytest.mark.parametrize(
    ("preset", "first", "last", "end", "running"),
    [
        ("today", "2026-03-18", "2026-03-18", "2026-03-18", True),
        ("yesterday", "2026-03-17", "2026-03-17", "2026-03-17", False),
        ("last_7", "2026-03-12", "2026-03-18", "2026-03-18", False),
        ("last_30", "2026-02-17", "2026-03-18", "2026-03-18", False),
        ("week", "2026-03-16", "2026-03-18", "2026-03-22", True),
        ("month", "2026-03-01", "2026-03-18", "2026-03-31", True),
        ("quarter", "2026-01-01", "2026-03-18", "2026-03-31", True),
        ("year", "2026-01-01", "2026-03-18", "2026-12-31", True),
        ("last_week", "2026-03-09", "2026-03-15", "2026-03-15", False),
        ("last_month", "2026-02-01", "2026-02-28", "2026-02-28", False),
        ("last_quarter", "2025-10-01", "2025-12-31", "2025-12-31", False),
        ("last_year", "2025-01-01", "2025-12-31", "2025-12-31", False),
        ("lifetime", "2014-05-02", "2026-03-18", "2026-03-18", True),
    ],
)  # fmt: skip
def test_presets(preset: str, first: str, last: str, end: str, running: bool) -> None:
    found = span(preset).out()
    assert (found["from"], found["to"], found["end"], found["running"]) == (first, last, end, running)
    assert found["label"] == periods.PRESET_LABELS[preset]


def test_a_week_starts_where_the_person_says() -> None:
    assert span("week", week="sunday").first == date(2026, 3, 15)
    assert span("last_week", week="sunday").first == date(2026, 3, 8)
    assert span("week", week="sunday", today=date(2026, 3, 15)).days == 1


def test_a_running_period_is_compared_with_the_same_part_of_the_earlier_one() -> None:
    month = periods.earlier(span("month"), "previous")  # 18 days against 18 days, not against all of February
    assert (month.first, month.last, month.end) == (date(2026, 2, 1), date(2026, 2, 18), date(2026, 2, 28))
    assert month.label == "February 2026"
    year = periods.earlier(span("year"), "previous")
    assert (year.first, year.last) == (date(2025, 1, 1), date(2025, 3, 18))
    week = periods.earlier(span("week"), "previous")
    assert (week.first, week.last, week.end) == (date(2026, 3, 9), date(2026, 3, 11), date(2026, 3, 15))
    whole = periods.earlier(
        span("last_month"), "previous"
    )  # over: whole against whole, though they differ in length
    assert (whole.first, whole.last) == (date(2026, 1, 1), date(2026, 1, 31))


def test_a_month_that_is_longer_than_the_one_before() -> None:
    found = periods.earlier(span("month", today=date(2026, 3, 31)), "previous")
    assert (found.first, found.last) == (date(2026, 2, 1), date(2026, 2, 28))
    leap = periods.earlier(span("month", today=date(2028, 3, 30)), "previous")
    assert leap.last == date(2028, 2, 29)


def test_the_same_period_a_year_before() -> None:
    month = periods.earlier(span("month"), "year_before")
    assert (month.first, month.last, month.end) == (date(2025, 3, 1), date(2025, 3, 18), date(2025, 3, 31))
    week = periods.earlier(span("last_week"), "year_before")
    assert week.first.weekday() == 0 and week.days == 7  # whole weeks: weekdays matter more than the date
    leap = periods.earlier(
        span(**{"from": "2028-02-29", "to": "2028-02-29"}, today=date(2029, 1, 1)), "year_before"
    )
    assert leap.first == leap.last == date(2027, 2, 28)
    rolling = periods.earlier(span("last_30"), "year_before")
    assert rolling.days == 30


def test_dates_and_rolling_days_are_compared_with_as_many_days_before() -> None:
    found = periods.earlier(span(**{"from": "2026-03-01", "to": "2026-03-10"}), "previous")
    assert (found.first, found.last) == (date(2026, 2, 19), date(2026, 2, 28))
    assert periods.earlier(span("last_7"), "previous").out()["from"] == "2026-03-05"
    running = periods.earlier(span(**{"from": "2026-03-17", "to": "2026-03-26"}), "previous")
    assert (running.first, running.last, running.end) == (
        date(2026, 3, 7),
        date(2026, 3, 8),
        date(2026, 3, 16),
    )


def test_comparing_with_a_period_that_was_named() -> None:
    other = span(**{"from": "2025-12-01", "to": "2025-12-31"})
    assert periods.earlier(span("last_month"), other) is other
    assert periods.earlier(span("month"), other).last == date(2025, 12, 18)


def test_what_makes_no_sense_is_said() -> None:
    with pytest.raises(ValidationFailed) as before:
        periods.earlier(span("lifetime"), "previous")
    assert "nothing before" in str(before.value.details)
    with pytest.raises(ValidationFailed) as future:
        span(**{"from": "2026-04-01", "to": "2026-04-03"})
    assert "hasn't started" in str(future.value.details)
    with pytest.raises(ValidationFailed):
        span(**{"from": "1801-01-01", "to": "1801-02-01"})
    with pytest.raises(ValidationFailed):
        periods.earlier(span(**{"from": "1970-01-01", "to": "1975-01-01"}), "previous")
    with pytest.raises(ValidationFailed):
        span(spec="year:2015")  # this data has no such periods


@pytest.mark.parametrize("raw", [
    {}, {"preset": "month", "from": "2026-01-01", "to": "2026-01-02"}, {"from": "2026-01-02"}, {"preset": "eternity"},
    {"from": "2026-01-02", "to": "2026-01-01"}, {"preset": "month", "spec": "year:2015"}, {"spec": ""}, {"since": 1},
])  # fmt: skip
def test_a_period_is_exactly_one_thing(raw: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Period.model_validate(raw)


def test_messages_name_the_place() -> None:
    with pytest.raises(ValidationFailed) as refused:
        parse(
            InsightsQuery,
            {"dataset": "x", "metrics": [], "period": {"from": "yesterday"}, "sql": "DROP TABLE"},
        )
    fields = refused.value.details["fields"]
    assert fields["sql"] == ["is not something a query has"]
    assert "metrics" in fields and any(name.startswith("period") for name in fields)


def test_time_machine_periods_come_from_the_person() -> None:
    era = SimpleNamespace(
        kind="era", precision=None, start_day=date(2025, 11, 1), end_day=date(2026, 5, 1), label="Winter"
    )
    found = periods.resolve(Period(spec="era:x"), today=WEDNESDAY, spec=lambda _: era)
    assert (found.last, found.end, found.kind, found.running) == (WEDNESDAY, date(2026, 5, 1), "range", True)


def test_days_in_a_zone_with_daylight_saving() -> None:
    day = span(**{"from": "2026-03-08", "to": "2026-03-08"})  # New York: clocks go forward
    start, end = day.instants("America/New_York")
    assert (end - start).total_seconds() == 23 * 3600 and start == datetime(2026, 3, 8, 5, tzinfo=UTC)
    back = periods.Span(date(2025, 11, 2), date(2025, 11, 2), date(2025, 11, 2), "day", "")
    start, end = back.instants("America/New_York")
    assert (end - start).total_seconds() == 25 * 3600


def test_buckets() -> None:
    assert list(periods.buckets("month", date(2025, 11, 20), date(2026, 2, 1))) == [
        "2025-11", "2025-12", "2026-01", "2026-02"]  # fmt: skip
    assert list(periods.buckets("week", date(2026, 3, 4), date(2026, 3, 10), "sunday")) == [
        "2026-03-01",
        "2026-03-08",
    ]
    assert periods.bucket("quarter", date(2026, 12, 1)) == "2026-Q4"
    assert periods.bucket_span("quarter", "2026-Q1") == (date(2026, 1, 1), date(2026, 3, 31))
    for grain in periods.GRAINS:
        ident = periods.bucket(grain, WEDNESDAY)
        first, last = periods.bucket_span(grain, ident)
        assert first <= WEDNESDAY <= last and periods.bucket_label(grain, ident)
    for grain, bad in (
        ("day", "20260302"),
        ("month", "2026-3"),
        ("quarter", "2026-Q5"),
        ("year", "20267"),
        ("day", "x"),
    ):
        with pytest.raises(ValueError, match=r"like|isoformat|range|invalid"):
            periods.bucket_span(grain, bad)  # type: ignore[arg-type]


def test_days_are_compared_by_their_place() -> None:
    now, then = span("month"), periods.earlier(span("month"), "previous")
    assert periods.align("day", "2026-03-05", now, then) == "2026-02-05"
    assert periods.align("day", "2026-03-31", span("last_month", today=date(2026, 4, 2)), then) is None
    year = span("year", today=date(2026, 12, 31))
    assert periods.align("month", "2026-04", year, periods.earlier(year, "previous")) == "2025-04"
    assert (
        periods.align("week", "2026-03-09", span("last_30"), periods.earlier(span("last_30"), "previous"))
        == "2026-02-02"  # the fourth week of each
    )
