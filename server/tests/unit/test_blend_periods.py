"""Periods of a Blend's life, spans of its playlist, and what a reconstruction's period means (builder BX)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import Blend
from sonara.services.blend import evolution, period, reconstruct
from sonara.services.blend.appearances import GRACE, Shown, merged

NOW = datetime(2027, 8, 15, 2, 30, tzinfo=UTC)


def _blend(
    created: datetime = datetime(2025, 11, 30, 23, 30, tzinfo=UTC), tz: str = "Europe/Berlin"
) -> Blend:
    return Blend(name="B", created_at=created, timezone=tz)


def test_months_and_years_are_the_blends_own() -> None:
    blend = _blend()
    month = period.parse(blend, "2027-03", now=NOW)  # summer time begins in it
    assert (month.start, month.end) == (datetime(2027, 2, 28, 23, tzinfo=UTC), datetime(2027, 3, 31, 22, tzinfo=UTC))  # fmt: skip
    assert month.finished and month.label == "March 2027" and month.last_day == date(2027, 3, 31)
    year = period.parse(blend, "2027", now=NOW)
    assert not year.finished and year.end == NOW and year.last_day == date(2027, 12, 31)
    assert period.parse(blend, "2025-12", now=NOW).finished  # created at 00:30 on December 1 in Berlin
    with pytest.raises(NotFound):
        period.parse(blend, "2025-11", now=NOW)
    with pytest.raises(NotFound):
        period.parse(blend, "2027-09", now=NOW)


def test_all_time_and_the_last_days() -> None:
    blend = _blend()
    life = period.parse(blend, "all", now=NOW)
    assert (
        life.kind == "lifetime"
        and life.first_day == date(2025, 12, 1)
        and life.end == NOW
        and not life.finished
    )
    days = period.parse(blend, "30d", now=NOW)
    assert (days.first_day, days.last_day) == (date(2027, 7, 17), date(2027, 8, 15))
    assert period.parse(blend, "3000d", now=NOW).first_day == date(2025, 12, 1)  # never before the Blend
    assert period.parse(blend, "1d", now=NOW).label == "Today"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "2027-13",
        "2027-1",
        "0000",
        "0000-01",
        "0d",
        "4000d",
        "99999d",
        "week",
        "٢٠٢٧",
        "-5d",
        "2027-01-01",
    ],
)
def test_other_periods_are_refused(value: str) -> None:
    with pytest.raises((ValidationFailed, NotFound)):
        period.parse(_blend(), value, now=NOW)


def test_a_recap_has_a_kind_that_belongs_to_its_key() -> None:
    blend = _blend()
    assert period.recap(blend, "month", "2027-01", now=NOW).kind == "month"
    for kind, key in (("year", "2027-01"), ("month", "2027"), ("lifetime", "2027"), ("days", "30d"), ("month", "x"), ("week", "all")):  # fmt: skip
        with pytest.raises(NotFound):
            period.recap(blend, kind, key, now=NOW)
        assert period.known(blend, kind, key, now=NOW) is None


def test_what_has_ended() -> None:
    assert [p.key for p in period.ended(_blend(), now=NOW)] == ["2027-07", "2026"]
    assert [p.key for p in period.ended(_blend(datetime(2027, 8, 1, tzinfo=UTC)), now=NOW)] == []


def _at(day: int, hour: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, tzinfo=UTC)


def _shown(*spans: Any) -> Shown:
    import uuid

    return Shown("t:1", "A", "B", None, None, uuid.uuid4(), None, tuple(spans), frozenset())


def test_spans_are_joined_and_a_queue_may_go_on() -> None:
    assert merged([(_at(5), _at(7)), (_at(1), _at(3)), (_at(3), _at(4)), (_at(6), None), (_at(9), _at(10))]) == [
        (_at(1), _at(4)), (_at(5), None)
    ]  # fmt: skip
    s = _shown((_at(1), _at(2)), (_at(4), _at(5)))
    assert s.counting() == [(_at(1), _at(2) + GRACE), (_at(4), _at(5) + GRACE)]
    assert s.at(_at(2, 11)) and not s.at(_at(2, 12)) and not s.at(_at(3)) and s.at(_at(4))
    assert (
        s.before(_at(3)) == _at(1)
        and s.before(_at(4, 5)) == _at(4)
        and s.before(_at(1) - timedelta(1)) is None
    )
    assert _shown((_at(1), None)).at(datetime(2030, 1, 1, tzinfo=UTC))


def test_the_same_day_months_and_years_later() -> None:
    assert evolution._after(date(2027, 1, 31), months=1) == date(2027, 2, 28)
    assert evolution._after(date(2028, 2, 29), years=1) == date(2029, 2, 28)
    assert evolution._after(date(2028, 2, 29), years=4) == date(2032, 2, 29)
    assert evolution._after(date(2027, 12, 5), months=1) == date(2028, 1, 5)


# --- what a reconstruction may be about -------------------------------------------------------------------------------


def _span(spec: str, **more: Any) -> Any:
    return reconstruct.span(_blend(), spec, today=date(2027, 8, 15), **more)


def test_periods_of_a_reconstruction() -> None:
    made = _span("created")
    assert (made.first_day, made.last_day) == (date(2025, 11, 1), date(2025, 12, 31))
    ago = _span("ago:24m")
    assert ago.first_day < date(2025, 8, 15) < ago.last_day
    summer = _span("season:2019-summer", hemisphere="south")
    assert summer.first_day.year == 2019 and summer.last_day.year == 2020
    assert _span("year:2014").first_day == date(2014, 1, 1)


@pytest.mark.parametrize(
    "spec", ["", "nonsense", "ago:0m", "ago:-3m", "ago:99999m", "year:2040", "chapter:1", "era:1", "last_year; drop"]
)  # fmt: skip
def test_periods_it_is_not_about(spec: str) -> None:
    with pytest.raises(ValidationFailed):
        _span(spec)
