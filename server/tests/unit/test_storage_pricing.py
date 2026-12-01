"""Phase 34 metering without a database: billing periods, signed-link estimates, pricing tiers, free allowances, the
account cost engine and presets."""

from __future__ import annotations

import itertools
import uuid
from datetime import date, timedelta

import pytest

from sonara.services.storage import metering, pricing
from sonara.services.storage.pricing import GB, DayUsage, Member

# --- billing periods ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cycle", "day", "expected"),
    [
        (1, date(2026, 11, 15), (date(2026, 11, 1), date(2026, 12, 1))),
        (1, date(2026, 12, 31), (date(2026, 12, 1), date(2027, 1, 1))),
        (15, date(2026, 11, 14), (date(2026, 10, 15), date(2026, 11, 15))),
        (15, date(2026, 11, 15), (date(2026, 11, 15), date(2026, 12, 15))),
        (15, date(2027, 1, 3), (date(2026, 12, 15), date(2027, 1, 15))),
        # 31: the month's last day in shorter months
        (31, date(2027, 2, 27), (date(2027, 1, 31), date(2027, 2, 28))),
        (31, date(2027, 2, 28), (date(2027, 2, 28), date(2027, 3, 31))),
        (31, date(2027, 3, 30), (date(2027, 2, 28), date(2027, 3, 31))),
        (30, date(2028, 2, 29), (date(2028, 2, 29), date(2028, 3, 30))),  # a leap year
        (29, date(2027, 2, 28), (date(2027, 2, 28), date(2027, 3, 29))),
    ],
)
def test_billing_periods(cycle: int, day: date, expected: tuple[date, date]) -> None:
    assert metering.period_containing(cycle, day) == expected


def test_periods_cover_a_range_without_gaps() -> None:
    periods = pricing.periods_between(31, date(2027, 1, 10), date(2027, 4, 2))
    assert periods[0][0] <= date(2027, 1, 10) and periods[-1][1] > date(2027, 4, 2)
    assert all(a[1] == b[0] for a, b in itertools.pairwise(periods))
    assert pricing.projected(3.0, date(2026, 11, 1), date(2026, 12, 1), date(2026, 11, 10)) == pytest.approx(
        9.0
    )
    assert pricing.projected(None, date(2026, 11, 1), date(2026, 12, 1), date(2026, 11, 10)) is None


# --- signed-link estimates ----------------------------------------------------------------------------------------


def test_direct_estimates() -> None:
    meter = metering.Meter(duration_s=200, bitrate_kbps=320)
    assert meter.estimate(size=1000, range_header=None) == 1000
    assert meter.estimate(size=1000, range_header="bytes=0-") == 1000
    assert meter.estimate(size=1000, range_header="bytes=400-") == 600  # the rest of the object
    assert meter.estimate(size=1000, range_header="bytes=100-199") == 100
    assert meter.estimate(size=1000, range_header="bytes=-300") == 300
    assert meter.estimate(size=1000, range_header="bytes=100-5000") == 900
    assert meter.estimate(size=None, range_header=None) == 200 * 320 * 1000 // 8  # duration * bitrate
    assert metering.Meter().estimate(size=None, range_header="items=1-2") == 0
    assert metering.traffic_class("prefetch") == "prefetch" and metering.traffic_class(None) == "interactive"


# --- prices -------------------------------------------------------------------------------------------------------


def test_tiers_and_unit_prices() -> None:
    tiers = [{"up_to": 10, "price": 1.0}, {"up_to": 50, "price": 0.5}, {"up_to": None, "price": 0.1}]
    assert pricing.tiered(5, tiers, 9) == pytest.approx(5)
    assert pricing.tiered(30, tiers, 9) == pytest.approx(10 + 20 * 0.5)
    assert pricing.tiered(60, tiers, 9) == pytest.approx(10 + 20 + 1)
    assert pricing.tiered(60, None, 0.2) == pytest.approx(12)
    # the newer request keys win; the older class A / class B keys fill in
    legacy = {"per_1k_class_a": 5.0, "per_1k_class_b": 0.4}
    assert pricing.unit_price(legacy, "write") == pricing.unit_price(legacy, "list") == pytest.approx(0.005)
    assert pricing.unit_price({**legacy, "per_1k_list": 1.0}, "list") == pytest.approx(0.001)
    assert pricing.unit_price(legacy, "read") == pytest.approx(0.0004)
    assert not pricing.priced({"currency": "EUR", "minimum_storage_days": 30}) and pricing.priced(legacy)
    eff = pricing.effective(
        {"currency": "USD", "per_gb_month": 0.02, "billing_cycle_day": 5}, {"per_gb_month": 0.01}
    )
    assert eff == {"currency": "USD", "per_gb_month": 0.01}


def _member(profile: dict, days: dict, *, own_pricing: dict | None = None, account_currency: str | None = None,
            storage_class: str | None = None) -> Member:  # fmt: skip
    return Member(location_id=uuid.uuid4(), profile=profile, storage_class=storage_class,
                  own=pricing.own_categories(own_pricing, account_currency),
                  own_profile=pricing.own_profile(profile, own_pricing), days=days)  # fmt: skip


START, END = date(2026, 11, 1), date(2026, 12, 1)


def _run(
    account: dict, members: list[Member], *, until: date = date(2026, 11, 30), include_estimated: bool = True
):
    return pricing.account_costs(account, members, [(START, END)], since=START, until=until,
                                 include_estimated=include_estimated)  # fmt: skip


def test_legacy_location_prices_match_the_flat_formula() -> None:
    """A location priced on its own (as before profiles) costs exactly what the old per-day formula said."""
    own = {"currency": "EUR", "per_gb_month": 0.006, "per_gb_egress": 0.01, "per_1k_class_a": 0.005,
           "per_1k_class_b": 0.0004}  # fmt: skip
    day = DayUsage(stored_bytes=30 * GB, downloaded_bytes=2 * GB, uploaded_bytes=GB, requests_class_a=5000,
                   requests_class_b=20000)  # fmt: skip
    member = _member(own, {START: day}, own_pricing=own)
    result = _run({}, [member], until=START)[member.location_id]
    assert result.priced and result.daily[START] == pytest.approx(30 * 0.006 / 30 + 0.02 + 0.025 + 0.008)


def test_free_allowances_are_shared_across_an_accounts_locations() -> None:
    account = {"currency": "USD", "per_gb_egress": 0.1, "free_egress_gb": 10, "per_1k_read": 1.0,
               "free_class_b_requests": 1000}  # fmt: skip
    eff = pricing.effective(account, {})
    a = _member(eff, {START: DayUsage(downloaded_bytes=8 * GB)}, account_currency="USD")
    b = _member(eff, {START: DayUsage(downloaded_bytes=4 * GB, requests_class_b=1500),
                      START + timedelta(days=1): DayUsage(downloaded_bytes=6 * GB)}, account_currency="USD")  # fmt: skip
    out = _run(account, [a, b])
    # day 1: 12 GB, 2 over the free 10 GB, shared 8:4; reads 500 over the free 1,000 (all b's)
    assert out[a.location_id].daily[START] == pytest.approx(2 * 0.1 * 8 / 12, abs=1e-6)
    assert out[b.location_id].daily[START] == pytest.approx(2 * 0.1 * 4 / 12 + 0.5, abs=1e-6)
    assert out[b.location_id].daily[START + timedelta(days=1)] == pytest.approx(0.6)  # all billable now
    assert out[b.location_id].breakdown["read"] == pytest.approx(0.5)
    # estimated direct traffic counts as egress unless left out
    direct = _member(
        eff, {START: DayUsage(direct_estimated_bytes=20 * GB, presigns=2000)}, account_currency="USD"
    )
    assert _run(account, [direct])[direct.location_id].total == pytest.approx(10 * 0.1 + 1.0)
    assert _run(account, [direct], include_estimated=False)[direct.location_id].total == 0


def test_write_list_split_tiers_retrieval_early_deletion_and_gateway() -> None:
    account = {"currency": "USD", "per_1k_write": 5.0, "per_1k_list": 1.0, "free_class_a_requests": 1000,
               "storage_tiers": [{"up_to": 1, "price": 1.0}, {"up_to": None, "price": 0.5}],
               "retrieval_per_gb": {"STANDARD_IA": 0.01}, "per_1k_restore": 10.0, "per_gb_month": 1.0,
               "gateway_per_1m_requests": 0.3, "gateway_compute_per_1m_requests": 0.2}  # fmt: skip
    eff = pricing.effective(account, {})
    days = (END - START).days
    usage = DayUsage(stored_bytes=3 * GB * days, requests_class_a=2500, requests_list=1000,
                     downloaded_bytes=GB, requests_restore=1000, early_delete_byte_days=GB * days,
                     gateway_requests=1_000_000)  # fmt: skip
    m = _member(eff, {START: usage}, account_currency="USD", storage_class="STANDARD_IA")
    out = _run(account, [m], until=START)[m.location_id].breakdown
    # 3 GB-months stored that day: 1 at 1.0, 2 at 0.5
    assert out["storage"] == pytest.approx(2.0)
    # 500 writes take the free 1,000 class A first, so 500 free lists are left: 500 lists billed at 1.0 / 1,000
    assert out["write"] == pytest.approx(0) and out["list"] == pytest.approx(0.5)
    assert out["retrieval"] == pytest.approx(0.01) and out["restore"] == pytest.approx(10.0)
    assert out["early_deletion"] == pytest.approx(1.0)  # a GB-month at the base price
    assert out["gateway"] == pytest.approx(0.5)


def test_location_overrides_price_flat_outside_the_account() -> None:
    account = {"currency": "USD", "per_gb_egress": 0.1, "free_egress_gb": 100}
    own = {"per_gb_egress": 0.05}
    m = _member(pricing.effective(account, own), {START: DayUsage(downloaded_bytes=10 * GB)}, own_pricing=own,
                account_currency="USD")  # fmt: skip
    assert m.own == {"egress"} and "free_egress_gb" not in m.own_profile
    assert _run(account, [m], until=START)[m.location_id].total == pytest.approx(0.5)  # no free allowance
    own_eur = {"currency": "EUR", "per_gb_month": 0.01}
    other = _member(pricing.effective(account, own_eur), {}, own_pricing=own_eur, account_currency="USD")
    assert other.own == frozenset({"storage", "egress", "ingress", "write", "list", "read"})
    # a location that sets only a currency (the location form's default) keeps its provider's prices and currency
    plain = pricing.effective(account, {"currency": "EUR"})
    assert plain["currency"] == "USD" and pricing.own_categories({"currency": "EUR"}, "USD") == frozenset()


def test_free_egress_as_a_multiple_of_storage() -> None:
    account = {"currency": "USD", "per_gb_egress": 0.01, "free_egress_multiple_of_stored": 3}
    eff = pricing.effective(account, {})
    m = _member(
        eff, {START: DayUsage(stored_bytes=10 * GB, downloaded_bytes=35 * GB)}, account_currency="USD"
    )
    assert _run(account, [m], until=START)[m.location_id].total == pytest.approx(5 * 0.01)


def test_unpriced_locations_have_no_estimate() -> None:
    m = _member({}, {START: DayUsage(downloaded_bytes=GB)})
    result = _run({}, [m], until=START)[m.location_id]
    assert not result.priced and result.total is None and result.daily == {}


def test_presets_are_dated_and_labelled() -> None:
    items = pricing.presets()
    assert {p["key"] for p in items} >= {"r2_standard", "b2", "aws_s3_standard_us_east_1", "wasabi"}
    for preset in items:
        assert preset["as_of"] and preset["url"].startswith("https://")
        assert "check your provider's current prices" in preset["notice"]
        assert pricing.priced(preset["pricing"])
    applied = pricing.apply_preset("b2")
    assert applied["source"] == "preset" and applied["preset"] == "b2" and applied["preset_as_of"]
