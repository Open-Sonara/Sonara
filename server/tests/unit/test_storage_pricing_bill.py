"""Phase 43's additions to pricing profiles, without a database: GB or GiB, fixed fees, a minimum, own formulas, and
prices that change without changing the estimates of the days before. The expected amounts are worked out by hand in the
comments."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest

from sonara.services.storage import pricing
from sonara.services.storage.pricing import GB, Change, DayUsage, LocationCosts

START, END = date(2026, 11, 1), date(2026, 12, 1)  # 30 days
LAST = END - timedelta(days=1)
GB10 = 10**9


def _costs(account: dict[str, Any], *days: dict[date, DayUsage], own: list[dict[str, Any]] | None = None,
           until: date = LAST, since: date = START, change: tuple[date, dict[str, Any]] | None = None,
           ) -> list[LocationCosts]:  # fmt: skip
    prices = own or [{} for _ in days]
    ids = [uuid.uuid4() for _ in days]
    members = [pricing.member(i, account, p, days=d) for i, p, d in zip(ids, prices, days, strict=True)]
    changes = []
    if change is not None:
        day, later = change
        changes = [
            Change(day, later, {i: pricing.member(i, later, p) for i, p in zip(ids, prices, strict=True)})
        ]
        for m in members:
            m.currency = later.get("currency")
    out = pricing.account_costs(account, members, [(START, END)], since=since, until=until, changes=changes)
    return [out[i] for i in ids]


def _every_day(**usage: int) -> dict[date, DayUsage]:
    return {START + timedelta(days=n): DayUsage(**usage) for n in range(30)}


def test_gb_or_gib() -> None:
    days = {START: DayUsage(downloaded_bytes=5 * GB10, uploaded_bytes=GB10)}
    prices = {"currency": "USD", "per_gb_egress": 0.1, "per_gb_ingress": 1.0}
    (decimal,) = _costs({**prices, "unit": "gb"}, days)
    assert decimal.breakdown["egress"] == pytest.approx(0.5) and decimal.breakdown[
        "ingress"
    ] == pytest.approx(1)
    (binary,) = _costs({**prices, "unit": "gib"}, days)
    (unsaid,) = _costs(prices, days)
    assert (
        binary.total == unsaid.total == pytest.approx(1.5 * GB10 / GB, abs=1e-6)
    )  # as before there was a choice
    # allowances count in the same unit: 5 GB, 2 of them free
    (free,) = _costs({"unit": "gb", "per_gb_egress": 0.1, "free_egress_gb": 2}, days)
    assert free.total == pytest.approx(0.3)


def test_a_fixed_fee_is_spread_over_the_period_and_the_locations() -> None:
    a, b = _costs(
        {"currency": "EUR", "fixed_monthly": 9.0}, _every_day(), {}, until=START + timedelta(days=9)
    )
    # 9.00 over 30 days is 0.30 a day, 0.15 per location; ten days have passed
    assert a.daily[START] == b.daily[START] == pytest.approx(0.15)
    assert a.total == pytest.approx(1.5) and a.breakdown["fixed"] == pytest.approx(1.5)
    assert pricing.projected(3.0, START, END, START + timedelta(days=9)) == pytest.approx(9.0)


def test_a_minimum_is_charged_until_usage_reaches_it() -> None:
    account = {"currency": "USD", "per_gb_egress": 1.0, "minimum_monthly": 30.0}  # 1.00 a day
    ten = START + timedelta(days=9)
    (nothing,) = _costs(account, {}, until=ten)
    assert nothing.total == pytest.approx(10) and nothing.breakdown["minimum"] == pytest.approx(10)
    # 12 GB on the 10th day: so far 12, of which 9 were charged as the minimum before
    (some,) = _costs(account, {ten: DayUsage(downloaded_bytes=12 * GB)}, until=ten)
    assert some.daily[ten] == pytest.approx(3) and some.total == pytest.approx(12)
    assert some.breakdown["egress"] == pytest.approx(3) and some.breakdown["minimum"] == pytest.approx(9)
    assert min(some.daily.values()) >= 0 and min(some.breakdown.values()) >= 0
    (whole,) = _costs(account, {ten: DayUsage(downloaded_bytes=12 * GB)})
    assert whole.total == pytest.approx(30)  # the period's end: the minimum after all
    (over,) = _costs(account, {ten: DayUsage(downloaded_bytes=45 * GB)})
    assert over.total == pytest.approx(45)


def test_a_formula_charges_the_whole_period() -> None:
    """MEGA-like: 9.90 for up to 3,000 GB-months with as much download, 0.0033 per GB-month beyond."""
    text = "9.90 + max(0, stored_gb - 3000) * 0.0033 + max(0, download_gb - max(stored_gb, 3000)) * 0.01"
    account = {"currency": "EUR", "unit": "gb", "formula": text}
    days = _every_day(stored_bytes=4000 * GB10, downloaded_bytes=200 * GB10)  # 4,000 GB-months, 6,000 GB
    (costs,) = _costs(account, days)
    assert costs.total == pytest.approx(9.90 + 1000 * 0.0033 + 2000 * 0.01, abs=1e-4)
    assert costs.breakdown["formula"] == pytest.approx(costs.total) and costs.breakdown["storage"] == 0
    # what is charged for nothing used is spread over the days instead of falling on the first
    (early,) = _costs(account, days, until=START)
    assert early.total == pytest.approx(0.33)


def test_a_formula_may_build_on_the_other_prices() -> None:
    account = {"currency": "EUR", "per_gb_egress": 0.5, "formula": "prices * 1.2", "fixed_monthly": 3.0}
    a, b = _costs(
        account, {START: DayUsage(downloaded_bytes=6 * GB)}, {START: DayUsage(downloaded_bytes=2 * GB)}
    )
    # 8 GB at 0.50 and 20 % on top: 4.80, shared 3 to 1 by volume; the fee of 3.00 is shared evenly
    assert a.breakdown["formula"] == pytest.approx(3.6) and b.breakdown["formula"] == pytest.approx(1.2)
    assert a.total == pytest.approx(5.1) and b.total == pytest.approx(2.7)


def test_a_location_in_another_currency_has_no_part_in_the_bill() -> None:
    account = {"currency": "USD", "fixed_monthly": 30.0, "minimum_monthly": 60.0}
    inside, apart = _costs(account, {}, {START: DayUsage(downloaded_bytes=GB)},
                           own=[{}, {"currency": "EUR", "per_gb_egress": 2.0}])  # fmt: skip
    assert inside.currency == "USD" and inside.total == pytest.approx(60)
    assert apart.currency == "EUR" and apart.total == pytest.approx(2)


def test_other_prices_leave_the_days_before_alone() -> None:
    old = {"currency": "USD", "per_gb_egress": 0.10}
    new = {"currency": "USD", "per_gb_egress": 0.30}
    change = START + timedelta(days=10)
    days = _every_day(downloaded_bytes=GB)
    (costs,) = _costs(old, days, change=(change, new))
    assert costs.daily[change - timedelta(days=1)] == pytest.approx(0.10)
    assert costs.daily[change] == pytest.approx(0.30)
    assert costs.total == pytest.approx(10 * 0.10 + 20 * 0.30)


def test_a_change_within_a_period_keeps_what_was_used_so_far() -> None:
    """8 of 10 free GB are used when prices change (and count in GB from then on): the rest of the allowance goes on."""
    old = {"currency": "USD", "unit": "gib", "per_gb_egress": 1.0, "free_egress_gb": 10}
    new = {
        "currency": "USD",
        "unit": "gb",
        "per_gb_egress": 2.0,
        "free_egress_gb": 10,
        "minimum_monthly": 3.0,
    }
    change = START + timedelta(days=15)
    days = {START: DayUsage(downloaded_bytes=8 * GB10), change: DayUsage(downloaded_bytes=5 * GB10)}
    (costs,) = _costs(old, days, change=(change, new))
    # 13 GB, 10 free, 3 at 2.00; the minimum runs for the 15 days that are left (1.50) and isn't reached
    assert costs.daily[START] == 0 and costs.daily[change] == pytest.approx(6.0, abs=1e-5)
    assert costs.total == pytest.approx(6.0, abs=1e-5)


def test_days_in_another_currency_or_without_prices_have_no_estimate() -> None:
    days = _every_day(downloaded_bytes=GB)
    change = START + timedelta(days=10)
    new = {"currency": "EUR", "per_gb_egress": 1.0}
    for before in ({"currency": "USD", "per_gb_egress": 1.0}, {}):
        (costs,) = _costs(before, days, change=(change, new))
        assert costs.priced and costs.currency == "EUR" and costs.unpriced_days == 10
        assert change - timedelta(days=1) not in costs.daily and costs.total == pytest.approx(20)
        (past,) = _costs(before, days, change=(change, new), until=change - timedelta(days=1))
        assert not past.priced and past.total is None  # never 0


# --- what is stored -----------------------------------------------------------------------------------------------

TODAY = date(2026, 11, 20)


def _save(stored: dict[str, Any], new: dict[str, Any], *given: str) -> dict[str, Any]:
    return pricing.revised(stored, new, today=TODAY, given=frozenset(given))


def test_saving_prices() -> None:
    first = _save({}, {"currency": "USD", "per_gb_month": 0.01, "billing_cycle_day": 5})
    assert first == {
        "currency": "USD",
        "per_gb_month": 0.01,
        "billing_cycle_day": 5,
    }  # the first ones apply always
    # the same prices again, or only another cycle day or source: no change
    assert _save(first, {**first, "billing_cycle_day": 9, "source": "manual"}) == {
        **first, "billing_cycle_day": 9, "source": "manual"}  # fmt: skip
    assert "history" not in _save(first, {**first, "unit": "gib"})  # what it meant all along
    raised = _save(first, {"currency": "USD", "per_gb_month": 0.02})
    assert raised == {"currency": "USD", "per_gb_month": 0.02, "valid_from": "2026-11-20",
                      "history": [{"currency": "USD", "per_gb_month": 0.01}]}  # fmt: skip
    # a second change on the same day replaces the first one
    again = _save(raised, {"currency": "USD", "per_gb_month": 0.03})
    assert again["history"] == raised["history"] and again["per_gb_month"] == 0.03
    # since when they apply can be said: earlier prices from then on are replaced
    dated = _save(raised, {"currency": "USD", "per_gb_month": 0.04, "valid_from": "2026-06-01"}, "valid_from")
    assert dated["valid_from"] == "2026-06-01" and dated["history"] == raised["history"]
    always = _save(raised, {"currency": "USD", "per_gb_month": 0.04, "valid_from": None}, "valid_from")
    assert always == {"currency": "USD", "per_gb_month": 0.04}
    assert _save(raised, {}) == {} and _save(raised, {"currency": "EUR"}) == {"currency": "EUR"}
    fixed = [{"currency": "USD", "per_gb_month": 0.005, "valid_from": "2025-01-01"}]
    own = _save(raised, {**raised, "history": fixed}, "history", "valid_from")
    assert own["history"] == fixed


def test_which_prices_applied_on_a_day() -> None:
    document = {"per_gb_month": 0.03, "valid_from": "2026-11-20", "billing_cycle_day": 5,
                "history": [{"per_gb_month": 0.01}, {"per_gb_month": 0.02, "valid_from": "2026-03-01"}]}  # fmt: skip
    assert pricing.at(document, date(2026, 2, 28)) == {"per_gb_month": 0.01}
    assert pricing.at(document, date(2026, 3, 1)) == {"per_gb_month": 0.02}
    assert pricing.at(document, date(2026, 11, 20)) == pricing.clean(document)
    assert pricing.changed_on(document) == {date(2026, 3, 1), date(2026, 11, 20)}
    assert pricing.known_since(document) is None
    later = {"per_gb_month": 0.03, "valid_from": "2026-11-20"}
    assert pricing.at(later, date(2026, 11, 19)) == {} and pricing.known_since(later) == date(2026, 11, 20)
    assert "history" not in pricing.effective(document, {}) and "valid_from" not in pricing.effective(
        {}, document
    )
