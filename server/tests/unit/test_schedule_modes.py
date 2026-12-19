"""Phase 43: schedules that repeat every quarter or every year (Sonara Flow's trigger and Vault policies)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from sonara.services.flow import schedule
from sonara.services.vault import policies_schedule


def _runs(config: dict[str, Any], after: str, count: int = 4) -> list[str]:
    moment, found = datetime.fromisoformat(after).replace(tzinfo=UTC), []
    for _ in range(count):
        upcoming = schedule.next_run(config, moment)
        assert upcoming is not None and upcoming > moment
        found.append(upcoming.astimezone(schedule._zone(config.get("timezone"))).strftime("%Y-%m-%d %H:%M"))
        moment = upcoming
    return found


def test_every_quarter() -> None:
    assert _runs({"mode": "quarterly", "time": "08:00"}, "2026-01-01T08:00:00") == [
        "2026-04-01 08:00", "2026-07-01 08:00", "2026-10-01 08:00", "2027-01-01 08:00"]  # fmt: skip
    last = {"mode": "quarterly", "month_of_quarter": 3, "day_of_month": 31, "time": "23:30"}
    assert _runs(last, "2026-03-01T00:00:00") == [
        "2026-03-31 23:30", "2026-06-30 23:30", "2026-09-30 23:30", "2026-12-31 23:30"]  # fmt: skip


def test_every_year() -> None:
    assert _runs({"mode": "yearly", "month": 1, "day_of_month": 2, "time": "09:15"}, "2026-01-02T09:15:00", 2) == [
        "2027-01-02 09:15", "2028-01-02 09:15"]  # fmt: skip
    leap = {"mode": "yearly", "month": 2, "day_of_month": 29, "time": "06:00"}
    assert _runs(leap, "2026-06-01T00:00:00", 3) == [
        "2027-02-28 06:00",
        "2028-02-29 06:00",
        "2029-02-28 06:00",
    ]


def test_the_time_stays_the_same_over_daylight_saving() -> None:
    berlin = {"mode": "quarterly", "time": "08:00", "timezone": "Europe/Berlin"}
    assert _runs(berlin, "2026-01-02T00:00:00", 2) == ["2026-04-01 08:00", "2026-07-01 08:00"]
    april = schedule.next_run(berlin, datetime(2026, 1, 2, tzinfo=UTC))
    january = schedule.next_run(berlin, datetime(2026, 10, 2, tzinfo=UTC))
    assert april is not None and january is not None
    assert (april.astimezone(UTC).hour, january.astimezone(UTC).hour) == (6, 7)


@pytest.mark.parametrize(("config", "field"), [
    ({"mode": "quarterly", "month_of_quarter": 4}, "month_of_quarter"),
    ({"mode": "yearly", "month": 13}, "month"),
    ({"mode": "yearly", "month": 4, "day_of_month": 31}, "day_of_month"),
    ({"mode": "yearly", "month": 2, "day_of_month": 30}, "day_of_month"),
    ({"mode": "yearly", "time": "25:00"}, "time"),
])  # fmt: skip
def test_what_makes_no_sense_is_said_at_its_field(config: dict[str, Any], field: str) -> None:
    assert field in [name for name, _ in schedule.problems(config)]


def test_in_words() -> None:
    assert schedule.problems({"mode": "yearly", "month": 2, "day_of_month": 29}) == []
    assert schedule.describe({"mode": "quarterly", "month_of_quarter": 2, "day_of_month": 15}).startswith(
        "Quarterly on day 15 of the second month at 08:00"
    )
    assert schedule.describe({"mode": "yearly", "month": 12, "day_of_month": 24}).startswith(
        "Yearly on 24 December at 08:00"
    )


def test_backup_policies_know_both() -> None:
    for config in ({"mode": "quarterly", "month_of_quarter": 2, "time": "03:00"},
                   {"mode": "yearly", "month": 6, "day_of_month": 1, "time": "03:00"}):  # fmt: skip
        stored, errors = policies_schedule.validate(config)
        assert errors == {} and stored["mode"] == config["mode"]
    _, errors = policies_schedule.validate({"mode": "yearly", "month": 14})
    assert "schedule.month" in errors or "month" in errors


def test_flows_editor_offers_both() -> None:
    from sonara.services.flow.nodes import triggers

    fields = {f.key: f for f in triggers.ScheduleTrigger.fields}
    assert {"quarterly", "yearly"} <= {o.value for o in fields["mode"].options}
    assert [o.value for o in fields["month_of_quarter"].options] == ["1", "2", "3"]
    assert len(fields["month"].options) == 12


@pytest.mark.parametrize("name", ["A" * 5000, "America", "../../etc/passwd", "a\0b", "Mars/Olympus"])
def test_a_time_zone_that_is_none_is_said_and_never_an_error(name: str) -> None:
    """A very long name, a folder of the time zone files or one outside them: the operating system refuses those."""
    from sonara.core.errors import ValidationFailed
    from sonara.services import statistics
    from sonara.services.insights import report_schedule

    assert [key for key, _ in schedule.problems({"mode": "daily", "time": "08:00", "timezone": name})] == [
        "timezone"
    ]
    with pytest.raises(ValidationFailed):
        report_schedule.validate({"mode": "daily", "time": "08:00", "timezone": name})
    with pytest.raises(ValidationFailed):
        statistics.zone(name)
