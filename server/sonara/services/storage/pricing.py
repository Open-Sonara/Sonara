"""Provider pricing profiles and the estimated cost engine (spec §50.21.8; Phase 34).

Profiles
    A provider's ``pricing`` is its profile; a location's ``pricing`` overrides it key by key (existing location
    prices, from before profiles existed, keep working as they are). Every key is optional:

    * ``currency``; ``source`` (``manual`` or ``preset``), ``preset``, ``preset_as_of``; on providers only,
      ``billing_cycle_day`` (overrides the installation's).
    * Storage ``per_gb_month``; transfer ``per_gb_egress`` (downloads) and ``per_gb_ingress`` (uploads).
    * Requests per 1,000: ``per_1k_write`` (PUT, COPY, POST), ``per_1k_list`` and ``per_1k_read`` (GET, HEAD). The
      older ``per_1k_class_a`` (write and list together) and ``per_1k_class_b`` (read) are used when the newer keys
      aren't set.
    * ``retrieval_per_gb``: ``{storage class: price}`` for reading from classes that charge retrievals (the
      location's storage class decides); ``per_1k_restore``: archive restore requests.
    * ``minimum_storage_days``: objects Sonara deletes sooner are charged for the days left (counted when Sonara
      deletes them).
    * Free allowances per billing period: ``free_storage_gb`` (GB-months), ``free_egress_gb``,
      ``free_class_a_requests`` (write and list), ``free_class_b_requests`` (read), and
      ``free_egress_multiple_of_stored`` (downloads free up to that multiple of the average stored volume).
    * Tiers: ``storage_tiers`` / ``egress_tiers`` as ``[{"up_to": GB or null, "price": per GB}]`` (breakpoints on the
      period's total; after the free allowance).
    * Gateway (an optional managed gateway in front of the bucket): ``gateway_per_1m_requests`` and
      ``gateway_compute_per_1m_requests`` (Sonara can't see the gateway's CPU time, so compute is an average per
      request).

    Nothing assumes a provider's prices: without a profile there is no estimate. Presets (:data:`PRESETS`) are
    dated copies of published price lists, to start from; they're labelled "check your provider's current prices".

Accounts
    Free allowances and tiers belong to the provider account: they apply to the summed usage of the provider's
    locations, in day order through each billing period, and each day's marginal cost is shared among the locations
    in proportion to their usage that day. A location that sets its own price for a category is priced flat for that
    category (outside the account's allowances and tiers); one with another currency is priced on its own.

Estimates
    Usage comes from Sonara's own counters (``storage_usage_records``) plus what direct streaming is estimated to have
    transferred and gateway-reported traffic (``transfer_usage_records``; ``include_estimated=False`` leaves the
    direct estimates out, as location thresholds do unless asked). Everything here is an estimate, never a bill.
"""

from __future__ import annotations

import calendar
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

GB = 1024**3

PRICE_KEYS = ("per_gb_month", "per_gb_egress", "per_gb_ingress", "per_1k_class_a", "per_1k_class_b", "per_1k_write",
              "per_1k_list", "per_1k_read", "per_1k_restore", "gateway_per_1m_requests",
              "gateway_compute_per_1m_requests")  # fmt: skip
ALLOWANCE_KEYS = ("free_storage_gb", "free_egress_gb", "free_class_a_requests", "free_class_b_requests",
                  "free_egress_multiple_of_stored")  # fmt: skip
TIER_KEYS = ("storage_tiers", "egress_tiers")
CATEGORIES = ("storage", "egress", "ingress", "write", "list", "read", "retrieval", "restore", "early_deletion",
              "gateway")  # fmt: skip
# The categories a location overrides with each key (an override prices that category flat for the location).
_OVERRIDES = {"per_gb_month": ("storage",), "storage_tiers": ("storage",), "per_gb_egress": ("egress",),
              "egress_tiers": ("egress",), "per_gb_ingress": ("ingress",), "per_1k_write": ("write",),
              "per_1k_list": ("list",), "per_1k_class_a": ("write", "list"), "per_1k_read": ("read",),
              "per_1k_class_b": ("read",)}  # fmt: skip
_SHARED = ("storage", "egress", "ingress", "write", "list", "read")


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def priced(profile: Mapping[str, Any] | None) -> bool:
    """Whether a profile has any price to estimate with."""
    p = profile or {}
    return (
        any(_num(p.get(k)) is not None for k in PRICE_KEYS)
        or bool(p.get("retrieval_per_gb"))
        or any(p.get(k) for k in TIER_KEYS)
    )


def clean(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    """A profile without null values."""
    return {k: v for k, v in (profile or {}).items() if v is not None and v != [] and v != {}}


def effective(
    provider_pricing: Mapping[str, Any] | None, location_pricing: Mapping[str, Any] | None
) -> dict[str, Any]:
    """A location's prices: the provider's profile with the location's own keys on top."""
    out = clean(provider_pricing)
    out.pop("billing_cycle_day", None)
    own = clean(location_pricing)
    if out and not priced(own):  # a location without prices of its own keeps its provider's currency
        own.pop("currency", None)
    out.update(own)
    return out


def unit_price(profile: Mapping[str, Any], category: str) -> float:
    """The flat price of one unit of ``category``: GB-month, GB, or one request."""
    p = profile
    if category == "storage":
        return _num(p.get("per_gb_month")) or 0.0
    if category == "egress":
        return _num(p.get("per_gb_egress")) or 0.0
    if category == "ingress":
        return _num(p.get("per_gb_ingress")) or 0.0
    if category in ("write", "list", "read"):
        newer = _num(p.get(f"per_1k_{category}"))
        older = _num(p.get("per_1k_class_b" if category == "read" else "per_1k_class_a"))
        return (newer if newer is not None else older or 0.0) / 1000
    if category == "restore":
        return (_num(p.get("per_1k_restore")) or 0.0) / 1000
    if category == "gateway":
        return ((_num(p.get("gateway_per_1m_requests")) or 0.0)
                + (_num(p.get("gateway_compute_per_1m_requests")) or 0.0)) / 1_000_000  # fmt: skip
    return 0.0


def tiered(units: float, tiers: Iterable[Mapping[str, Any]] | None, flat: float) -> float:
    """The cost of ``units`` with breakpoint tiers (``[{"up_to": total or None, "price": per unit}]``, in order);
    flat pricing without tiers. Units past the last bounded tier use the last tier's price."""
    tiers = [t for t in (tiers or []) if _num(t.get("price")) is not None]
    if not tiers:
        return units * flat
    cost, done = 0.0, 0.0
    for tier in tiers:
        price = float(tier["price"])
        bound = _num(tier.get("up_to"))
        if bound is None or bound <= done:
            if bound is None:
                return cost + max(0.0, units - done) * price
            continue
        take = min(units, bound) - done
        if take <= 0:
            return cost
        cost += take * price
        done = bound
    return cost + max(0.0, units - done) * float(tiers[-1]["price"])


def retrieval_price(profile: Mapping[str, Any], storage_class: str | None) -> float:
    fees = profile.get("retrieval_per_gb")
    if not isinstance(fees, Mapping) or not storage_class:
        return 0.0
    return _num(fees.get(storage_class)) or 0.0


def period_days(start: date, end: date) -> int:
    return max(1, (end - start).days)


# --- usage of one location on one day -----------------------------------------------------------------------------


@dataclass
class DayUsage:
    """What a location used on one day, in priced units."""

    stored_bytes: int = 0
    downloaded_bytes: int = 0  # Sonara's own reads (exact)
    uploaded_bytes: int = 0
    requests_class_a: int = 0
    requests_class_b: int = 0
    requests_list: int = 0
    requests_restore: int = 0
    early_delete_byte_days: int = 0
    direct_estimated_bytes: int = 0  # signed links (estimated)
    gateway_bytes: int = 0  # reported by a gateway
    presigns: int = 0
    gateway_requests: int = 0

    def units(self, days_in_period: int, *, include_estimated: bool) -> dict[str, float]:
        egress = (
            self.downloaded_bytes
            + self.gateway_bytes
            + (self.direct_estimated_bytes if include_estimated else 0)
        )
        reads = self.requests_class_b + self.gateway_requests + (self.presigns if include_estimated else 0)
        writes = max(
            0, self.requests_class_a - self.requests_list - self.requests_restore
        )  # restores priced apart
        return {
            "storage": self.stored_bytes / GB / days_in_period,
            "egress": egress / GB,
            "ingress": self.uploaded_bytes / GB,
            "write": float(writes),
            "list": float(self.requests_list),
            "read": float(reads),
            "restore": float(self.requests_restore),
            "early_deletion": self.early_delete_byte_days / GB / days_in_period,
            "gateway": float(self.gateway_requests),
        }


@dataclass
class LocationCosts:
    """A location's estimated costs: per day (from ``since``) and per category over the same days."""

    priced: bool
    currency: str | None
    daily: dict[date, float] = field(default_factory=dict)
    breakdown: dict[str, float] = field(default_factory=lambda: dict.fromkeys(CATEGORIES, 0.0))

    @property
    def total(self) -> float | None:
        return round(sum(self.daily.values()), 6) if self.priced else None


@dataclass
class Member:
    """A location in an account computation. ``own_profile`` prices the categories in ``own`` (its effective prices,
    keeping only the free allowances the location sets itself)."""

    location_id: uuid.UUID
    profile: dict[str, Any]  # its effective prices
    storage_class: str | None
    own: frozenset[str]  # categories priced by its own keys, outside the account
    days: dict[date, DayUsage]
    own_profile: dict[str, Any] = field(default_factory=dict)


def own_categories(
    location_pricing: Mapping[str, Any] | None, account_currency: str | None
) -> frozenset[str]:
    """The categories a location prices itself (all of them when its currency differs from the account's)."""
    p = clean(location_pricing)
    currency = p.get("currency")
    if currency and account_currency and currency != account_currency and priced(p):
        return frozenset(_SHARED)
    out: set[str] = set()
    for key, cats in _OVERRIDES.items():
        if key in p:
            out.update(cats)
    return frozenset(out)


def own_profile(
    effective_prices: Mapping[str, Any], location_pricing: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The prices a location's own categories use: free allowances only when the location sets them itself."""
    own = clean(location_pricing)
    return {k: v for k, v in effective_prices.items() if k not in ALLOWANCE_KEYS or k in own}


def _free_a(account: Mapping[str, Any]) -> float:
    return _num(account.get("free_class_a_requests")) or 0.0


def _shared_cost(category: str, cum: Mapping[str, float], account: Mapping[str, Any], *,
                 avg_stored_gb: float) -> float:  # fmt: skip
    """The cost of a category so far in the period (free allowances, then tiers)."""
    if category == "storage":
        billable = max(0.0, cum["storage"] - (_num(account.get("free_storage_gb")) or 0.0))
        return tiered(billable, account.get("storage_tiers"), unit_price(account, "storage"))
    if category == "egress":
        free = (_num(account.get("free_egress_gb")) or 0.0) + (
            _num(account.get("free_egress_multiple_of_stored")) or 0.0
        ) * avg_stored_gb
        billable = max(0.0, cum["egress"] - free)
        return tiered(billable, account.get("egress_tiers"), unit_price(account, "egress"))
    if category == "ingress":
        return cum["ingress"] * unit_price(account, "ingress")
    if category == "write":  # the class A allowance goes to writes first
        return max(0.0, cum["write"] - _free_a(account)) * unit_price(account, "write")
    if category == "list":
        left = max(0.0, _free_a(account) - cum["write"])
        return max(0.0, cum["list"] - left) * unit_price(account, "list")
    if category == "read":
        return max(0.0, cum["read"] - (_num(account.get("free_class_b_requests")) or 0.0)) * unit_price(
            account, "read"
        )
    return 0.0


class _Running:
    """Cumulative units and costs of one pricing scope (the account, or a location's own categories) in a period."""

    def __init__(self, profile: Mapping[str, Any]) -> None:
        self.profile = profile
        self.cum: dict[str, float] = defaultdict(float)
        self.previous: dict[str, float] = defaultdict(float)
        self.stored_gb_days = 0.0

    def add(self, category: str, amount: float, *, elapsed: int) -> float:
        """Add a day's units of ``category``; returns that day's marginal cost."""
        self.cum[category] += amount
        total = _shared_cost(
            category, self.cum, self.profile, avg_stored_gb=self.stored_gb_days / max(1, elapsed)
        )
        marginal = total - self.previous[category]
        self.previous[category] = total
        return marginal


def account_costs(
    account: Mapping[str, Any],
    members: list[Member],
    periods: list[tuple[date, date]],
    *,
    since: date,
    until: date,
    include_estimated: bool = True,
) -> dict[uuid.UUID, LocationCosts]:
    """Estimated costs of a provider account's locations from ``since`` to ``until`` (inclusive).

    ``account`` is the provider's profile; ``periods`` the billing periods covering ``since``..``until`` (in order,
    the first starting on or before ``since``); each member's ``days`` must cover them from the first period's start
    (so free allowances are consumed in order)."""
    currency = account.get("currency")
    out = {m.location_id: LocationCosts(priced=priced(m.profile), currency=m.profile.get("currency") or currency)
           for m in members}  # fmt: skip
    for start, end in periods:
        n = period_days(start, end)
        shared = _Running(account)
        own = {m.location_id: _Running(m.own_profile or m.profile) for m in members}
        elapsed = 0
        day = start
        while day < end and day <= until:
            elapsed += 1
            usage = {m.location_id: m.days.get(day) or DayUsage() for m in members}
            units = {lid: u.units(n, include_estimated=include_estimated) for lid, u in usage.items()}
            for m in members:
                stored = usage[m.location_id].stored_bytes / GB
                own[m.location_id].stored_gb_days += stored
                if "egress" not in m.own:
                    shared.stored_gb_days += stored
            costs_today: dict[uuid.UUID, dict[str, float]] = {m.location_id: {} for m in members}
            for category in _SHARED:
                sharing = [m for m in members if category not in m.own]
                amount = sum(units[m.location_id][category] for m in sharing)
                marginal = shared.add(category, amount, elapsed=elapsed)
                for m in sharing:
                    share = units[m.location_id][category] / amount if amount else 1.0 / len(sharing)
                    costs_today[m.location_id][category] = marginal * share
                for m in members:
                    if category in m.own:
                        costs_today[m.location_id][category] = own[m.location_id].add(
                            category, units[m.location_id][category], elapsed=elapsed
                        )
            for m in members:
                u, c = units[m.location_id], costs_today[m.location_id]
                c["retrieval"] = u["egress"] * retrieval_price(m.profile, m.storage_class)
                c["restore"] = u["restore"] * unit_price(m.profile, "restore")
                c["early_deletion"] = u["early_deletion"] * unit_price(m.profile, "storage")
                c["gateway"] = u["gateway"] * unit_price(m.profile, "gateway")
                if day >= since and out[m.location_id].priced:
                    result = out[m.location_id]
                    result.daily[day] = round(sum(c.values()), 6)
                    for category, amount in c.items():
                        result.breakdown[category] = result.breakdown.get(category, 0.0) + amount
            day += timedelta(days=1)
    for result in out.values():
        result.breakdown = {k: round(v, 6) for k, v in result.breakdown.items()}
    return out


def periods_between(cycle_day: int, since: date, until: date) -> list[tuple[date, date]]:
    """The billing periods (start inclusive, end exclusive) covering ``since``..``until``."""
    from sonara.services.storage.metering import period_containing

    out = [period_containing(cycle_day, since)]
    while out[-1][1] <= until:
        out.append(period_containing(cycle_day, out[-1][1]))
    return out


def projected(to_date: float | None, start: date, end: date, today: date) -> float | None:
    """A billing period's projection from its estimate so far (days so far, today included)."""
    if to_date is None:
        return None
    elapsed = max(1, (min(today, end - timedelta(days=1)) - start).days + 1)
    return round(to_date / elapsed * period_days(start, end), 6)


def days_in_month(day: date) -> int:
    return calendar.monthrange(day.year, day.month)[1]


# --- presets ------------------------------------------------------------------------------------------------------

PRESET_NOTICE = ("Prices copied from the provider's published price list on the date shown. Providers change prices "
                 "and add conditions Sonara doesn't model, so check your provider's current prices.")  # fmt: skip

# Dated copies of published list prices (USD). They're a starting point, never assumed: a provider gets a profile
# only when an administrator applies one.
PRESETS: dict[str, dict[str, Any]] = {
    "r2_standard": {
        "label": "Cloudflare R2 (Standard storage)", "flavors": ["r2"], "as_of": "2025-06-01",
        "url": "https://developers.cloudflare.com/r2/pricing/",
        "notes": ["Downloads are free. The free tier counts per account each month."],
        "pricing": {"currency": "USD", "per_gb_month": 0.015, "per_gb_egress": 0.0, "per_gb_ingress": 0.0,
                    "per_1k_write": 0.0045, "per_1k_list": 0.0045, "per_1k_read": 0.00036, "free_storage_gb": 10,
                    "free_class_a_requests": 1_000_000, "free_class_b_requests": 10_000_000},
    },
    "r2_infrequent": {
        "label": "Cloudflare R2 (Infrequent Access storage)", "flavors": ["r2"], "as_of": "2025-06-01",
        "url": "https://developers.cloudflare.com/r2/pricing/",
        "notes": ["Objects are charged for at least 30 days. Reads are charged a retrieval fee per GB."],
        "pricing": {"currency": "USD", "per_gb_month": 0.01, "per_gb_egress": 0.0, "per_gb_ingress": 0.0,
                    "per_1k_write": 0.009, "per_1k_list": 0.009, "per_1k_read": 0.0009, "minimum_storage_days": 30,
                    "retrieval_per_gb": {"InfrequentAccess": 0.01, "STANDARD_IA": 0.01}},
    },
    "b2": {
        "label": "Backblaze B2", "flavors": ["b2"], "as_of": "2025-06-01",
        "url": "https://www.backblaze.com/cloud-storage/pricing",
        "notes": ["Downloads are free up to three times the average data stored per month.",
                  "Backblaze's free calls are counted per day (2,500 class B and 2,500 class C); entered here as "
                  "75,000 a month."],
        "pricing": {"currency": "USD", "per_gb_month": 0.006, "per_gb_egress": 0.01, "per_gb_ingress": 0.0,
                    "per_1k_write": 0.0, "per_1k_list": 0.004, "per_1k_read": 0.0004, "free_storage_gb": 10,
                    "free_egress_multiple_of_stored": 3, "free_class_a_requests": 75_000,
                    "free_class_b_requests": 75_000},
    },
    "aws_s3_standard_us_east_1": {
        "label": "Amazon S3 Standard (US East, N. Virginia)", "flavors": ["aws"], "as_of": "2025-06-01",
        "url": "https://aws.amazon.com/s3/pricing/",
        "notes": ["The 100 GB of free downloads a month is shared with your other AWS services.",
                  "Other regions and storage classes have other prices."],
        "pricing": {"currency": "USD", "per_gb_month": 0.023, "per_gb_egress": 0.09, "per_gb_ingress": 0.0,
                    "per_1k_write": 0.005, "per_1k_list": 0.005, "per_1k_read": 0.0004, "free_egress_gb": 100,
                    "storage_tiers": [{"up_to": 51200, "price": 0.023}, {"up_to": 512000, "price": 0.022},
                                      {"up_to": None, "price": 0.021}],
                    "egress_tiers": [{"up_to": 10240, "price": 0.09}, {"up_to": 51200, "price": 0.085},
                                     {"up_to": 153600, "price": 0.07}, {"up_to": None, "price": 0.05}]},
    },
    "wasabi": {
        "label": "Wasabi (pay as you go)", "flavors": ["wasabi"], "as_of": "2025-06-01",
        "url": "https://wasabi.com/pricing",
        "notes": ["Objects are charged for at least 90 days.",
                  "Wasabi charges for at least 1 TB a month and expects downloads to stay below the data stored; "
                  "Sonara doesn't model either."],
        "pricing": {"currency": "USD", "per_gb_month": 0.0068, "per_gb_egress": 0.0, "per_gb_ingress": 0.0,
                    "per_1k_write": 0.0, "per_1k_list": 0.0, "per_1k_read": 0.0, "minimum_storage_days": 90},
    },
}  # fmt: skip


def presets() -> list[dict[str, Any]]:
    return [{"key": key, "label": p["label"], "flavors": list(p["flavors"]), "as_of": p["as_of"], "url": p["url"],
             "notes": list(p["notes"]), "notice": PRESET_NOTICE, "pricing": dict(p["pricing"])}
            for key, p in PRESETS.items()]  # fmt: skip


def apply_preset(key: str) -> dict[str, Any]:
    """A profile from a preset (marked ``source: preset`` with its key and date)."""
    from sonara.core.errors import NotFound

    preset = PRESETS.get(key)
    if preset is None:
        raise NotFound("Pricing preset not found.")
    return {**preset["pricing"], "source": "preset", "preset": key, "preset_as_of": preset["as_of"]}
