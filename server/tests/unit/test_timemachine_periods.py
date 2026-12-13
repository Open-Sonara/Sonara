"""Time Machine period specs (decisions §5.1): calendar arithmetic, partial flags, lists and invalid specs."""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.timemachine import periods
from sonara.services.timemachine.periods import ResolvedSpan

TODAY = date(2026, 12, 13)


def p(spec: str, **kwargs: object) -> periods.Period:
    return periods.parse(spec, today=kwargs.pop("today", TODAY), **kwargs)  # type: ignore[arg-type]


def test_days_months_years_and_decades() -> None:
    day = p("day:2017-06-12")
    assert (day.start_day, day.end_day, day.label, day.precision, day.days) == (
        date(2017, 6, 12), date(2017, 6, 12), "12 June 2017", "day", 1)  # fmt: skip
    month = p("month:2016-02")
    assert (month.start_day, month.end_day, month.label) == (
        date(2016, 2, 1),
        date(2016, 2, 29),
        "February 2016",
    )
    assert p("month:2017-02").end_day == date(2017, 2, 28)
    year = p("year:2017")
    assert (year.start_day, year.end_day, year.label, year.spec) == (date(2017, 1, 1), date(2017, 12, 31), "2017",
                                                                     "year:2017")  # fmt: skip
    decade = p("decade:2010")
    assert (decade.start_day, decade.end_day, decade.label) == (
        date(2010, 1, 1),
        date(2019, 12, 31),
        "The 2010s",
    )
    assert p("decade:1990s").spec == "decade:1990"
    leap_day = p("day:2016-02-29")
    assert leap_day.start_day == date(2016, 2, 29)


def test_iso_weeks_at_year_ends() -> None:
    first = p("week:2021-W01")  # 2021's first ISO week starts on Monday 4 January
    assert (first.start_day, first.end_day) == (date(2021, 1, 4), date(2021, 1, 10))
    last = p("week:2020-W53")  # 2020 has 53 ISO weeks; the last one ends in 2021
    assert (last.start_day, last.end_day, last.label) == (
        date(2020, 12, 28),
        date(2021, 1, 3),
        "Week 53 of 2020",
    )
    early = p("week:2025-W01")  # starts in the previous calendar year
    assert early.start_day == date(2024, 12, 30)
    assert p("week:2017-w24").spec == "week:2017-W24"
    with pytest.raises(ValidationFailed, match="weeks 1 to 52"):
        p("week:2021-W53")


def test_seasons_in_both_hemispheres() -> None:
    summer = p("season:2017-summer")
    assert (summer.start_day, summer.end_day, summer.label) == (
        date(2017, 6, 1),
        date(2017, 8, 31),
        "Summer 2017",
    )
    winter = p("season:2017-winter")  # December to February, starting in its year
    assert (winter.start_day, winter.end_day) == (date(2017, 12, 1), date(2018, 2, 28))
    assert p("season:2019-winter").end_day == date(2020, 2, 29)
    south_summer = p("season:2017-summer", hemisphere="south")
    assert (south_summer.start_day, south_summer.end_day) == (date(2017, 12, 1), date(2018, 2, 28))
    south_winter = p("season:2017-winter", hemisphere="south")
    assert (south_winter.start_day, south_winter.end_day) == (date(2017, 6, 1), date(2017, 8, 31))
    assert p("season:2017-fall").spec == "season:2017-autumn"
    assert p("season:2017-autumn", hemisphere="south").start_day == date(2017, 3, 1)


def test_ranges_and_years_ago() -> None:
    r = p("range:2017-01-01..2017-03-31")
    assert (r.start_day, r.end_day, r.days, r.precision) == (date(2017, 1, 1), date(2017, 3, 31), 90, "range")
    assert p("range:1980-01-01..2019-12-31").days > 0  # just under 40 years
    with pytest.raises(ValidationFailed, match="at most 40 years"):
        p("range:1980-01-01..2020-01-01")
    with pytest.raises(ValidationFailed, match="on or after"):
        p("range:2017-03-01..2017-01-01")
    ago = p("ago:5y")
    assert ago.days == 30 and ago.start_day <= date(2021, 12, 13) <= ago.end_day
    assert ago.start_day == date(2021, 11, 28) and ago.label.startswith("5 years ago")
    assert not ago.partial
    leap = p("ago:1y", today=date(2024, 2, 29))  # 29 February becomes 28 February
    assert leap.start_day + (leap.end_day - leap.start_day) / 2 >= date(2023, 2, 27)
    assert "28 February 2023" in leap.label
    assert p("ago:4y", today=date(2024, 2, 29)).label.endswith("29 February 2020")


def test_partial_flags() -> None:
    current = p("year:2026")
    assert current.partial and current.partial_reasons == ("future",)
    assert not p("year:2025").partial
    before = p("year:2010", first_day=date(2010, 6, 1))
    assert before.partial and before.partial_reasons == ("before_history",)
    both = p("decade:2020", first_day=date(2021, 3, 1))
    assert set(both.partial_reasons) == {"before_history", "future"}


def test_first_year_earliest_and_random() -> None:
    first = p("first-year", first_day=date(2012, 5, 4))
    assert (first.start_day, first.end_day, first.days) == (date(2012, 5, 4), date(2013, 5, 3), 365)
    earliest = p("earliest", first_day=date(2012, 5, 4))
    assert (earliest.start_day, earliest.end_day) == (date(2012, 5, 1), date(2012, 5, 31))
    with pytest.raises(ValidationFailed, match="no listening history"):
        p("first-year")
    months = [date(2015, m, 1) for m in range(1, 13)] + [date(2019, 3, 1)]
    one = p("random:42", months=months)
    again = p("random:42", months=list(reversed(months)))  # the same months in another order: the same choice
    assert one == again and one.spec == "random:42" and one.days >= 28
    seeds = {p(f"random:{n}", months=months).start_day for n in range(40)}
    assert len(seeds) > 1  # different seeds choose differently
    today_seed = p("random", months=months)
    assert today_seed.spec == "random:20261213" and today_seed == p("random:20261213", months=months)
    with pytest.raises(ValidationFailed, match="enough listening history"):
        p("random:1", months=[])


def test_resolved_kinds_need_a_resolver_answer() -> None:
    era = uuid.uuid4()
    span = ResolvedSpan(date(2018, 1, 1), None, "Synthwave era")
    resolved = p(f"era:{era}", span=span)
    assert resolved.subject_id == era and resolved.end_day == TODAY and resolved.label == "Synthwave era"
    assert resolved.partial is False
    with pytest.raises(ValidationFailed):
        p(f"chapter:{uuid.uuid4()}")
    with pytest.raises(ValidationFailed, match="takes an id"):
        p("era:not-an-id")
    with pytest.raises(ValueError, match="only era, chapter"):
        periods.register_resolver("year", lambda db, user, ident: None)


def test_lists_and_invalid_specs() -> None:
    many = periods.parse_many("year:2015, month:2016-02,day:2017-06-12", today=TODAY)
    assert [x.spec for x in many] == ["year:2015", "month:2016-02", "day:2017-06-12"]
    with pytest.raises(ValidationFailed, match="at most 6"):
        periods.split(",".join(f"year:{2000 + n}" for n in range(7)))
    with pytest.raises(ValidationFailed, match="required"):
        periods.split(" , ")
    for bad in ("", "century:1900", "year", "year:17", "year:1969", "year:2101", "month:2017-13", "day:2017-02-29",
                "season:2017-monsoon", "decade:2015", "ago:5m", "ago:0y", "earliest:1", "random:x",
                "range:2017-01-01"):  # fmt: skip
        with pytest.raises(ValidationFailed):
            p(bad)
        with pytest.raises(ValueError, match=r"\w"):
            periods.check_syntax(bad)
    periods.check_syntax("season:2017-summer")


def test_bounds_follow_the_time_zone() -> None:
    day = p("day:2017-06-12")
    start, end = day.bounds("America/Los_Angeles")
    assert start.isoformat() == "2017-06-12T07:00:00+00:00" and end.isoformat() == "2017-06-13T07:00:00+00:00"
    out = day.out()
    assert out["spec"] == "day:2017-06-12" and out["days"] == 1 and out["partial_reasons"] == []
