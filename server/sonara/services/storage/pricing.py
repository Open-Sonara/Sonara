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

    * On providers only, because they are about the account's bill (Phase 43): ``unit`` (``gb``: 10^9 bytes, ``gib``:
      2^30 bytes; which one its prices, allowances and tiers count in; ``gib`` without it, as before there was a choice),
      ``fixed_monthly`` (a fee per billing period), ``minimum_monthly`` (the least that is charged per period) and
      ``formula`` (:mod:`formula`: what a period is charged, in place of the single prices; ``prices`` in it is what
      those come to).
    * ``valid_from`` (the first UTC day the prices apply; without it: always) and ``history`` (the prices before, each
      with its own ``valid_from``), so a change leaves the estimates of the days before alone (:func:`revised`).

    Nothing assumes a provider's prices: without a profile there is no estimate. Presets (:data:`PRESETS`) are
    dated copies of published price lists, to start from; they're labelled "check your provider's current prices".

Accounts
    Free allowances and tiers belong to the provider account: they apply to the summed usage of the provider's
    locations, in day order through each billing period, and each day's marginal cost is shared among the locations
    in proportion to their usage that day. A location that sets its own price for a category is priced flat for that
    category (outside the account's allowances and tiers); one with another currency is priced on its own.

    The fixed fee is spread over the days of the period and shared evenly among the locations. A formula is worked out
    over everything the account used in the period so far; what it charges for nothing used is spread over the days like
    a fee, the rest falls on the day it was used, shared by stored and transferred volume. The minimum grows with the
    days of the period: while the account's usage costs less, the difference is the category ``minimum``; when usage
    catches up, the days it does cost less, because the minimum had covered them.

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
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from sonara.services.storage import formula

GB = 1024**3  # what prices "per GB" mean where a profile doesn't say
UNITS = {"gb": 10**9, "gib": GB}

PRICE_KEYS = ("per_gb_month", "per_gb_egress", "per_gb_ingress", "per_1k_class_a", "per_1k_class_b", "per_1k_write",
              "per_1k_list", "per_1k_read", "per_1k_restore", "gateway_per_1m_requests",
              "gateway_compute_per_1m_requests", "fixed_monthly", "minimum_monthly")  # fmt: skip
ALLOWANCE_KEYS = ("free_storage_gb", "free_egress_gb", "free_class_a_requests", "free_class_b_requests",
                  "free_egress_multiple_of_stored")  # fmt: skip
TIER_KEYS = ("storage_tiers", "egress_tiers")
CATEGORIES = ("storage", "egress", "ingress", "write", "list", "read", "retrieval", "restore", "early_deletion",
              "gateway", "formula", "fixed", "minimum")  # fmt: skip
BILL_KEYS = ("fixed_monthly", "minimum_monthly", "formula")  # about the account's whole bill: providers only
DATE_KEYS = ("valid_from", "history")
_NOT_PRICES = frozenset({"source", "preset", "preset_as_of", "billing_cycle_day", *DATE_KEYS})
MAX_HISTORY = 100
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
        or bool(p.get("formula"))
    )


def clean(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    """The current prices of a profile: without null values, the day they began and the ones before."""
    return {k: v for k, v in (profile or {}).items()
            if v is not None and v != [] and v != {} and k not in DATE_KEYS}  # fmt: skip


def unit_bytes(profile: Mapping[str, Any] | None) -> int:
    """The bytes of one unit the profile's prices count in."""
    return UNITS.get(str((profile or {}).get("unit") or ""), GB)


# --- prices over time ---------------------------------------------------------------------------------------------


def _day(value: Any) -> date | None:
    return date.fromisoformat(value) if isinstance(value, str) and value else None


def at(profile: Mapping[str, Any] | None, day: date) -> dict[str, Any]:
    """The prices that applied on ``day``: {} before the first that are known."""
    p = profile or {}
    started = _day(p.get("valid_from"))
    if started is None or day >= started:
        return clean(p)
    for earlier in reversed(p.get("history") or []):
        started = _day(earlier.get("valid_from"))
        if started is None or day >= started:
            return clean(earlier)
    return {}


def changed_on(profile: Mapping[str, Any] | None) -> set[date]:
    """The days from which other prices applied."""
    p = profile or {}
    found = (_day(entry.get("valid_from")) for entry in (p, *(p.get("history") or [])))
    return {day for day in found if day is not None}


def known_since(profile: Mapping[str, Any] | None) -> date | None:
    """The first day with prices (None: there are prices for every day, or none at all)."""
    p = profile or {}
    if not p.get("valid_from"):
        return None
    oldest = (p.get("history") or [p])[0]
    return _day(oldest.get("valid_from"))


def _terms(profile: Mapping[str, Any]) -> dict[str, Any]:
    return {"unit": "gib", **{k: v for k, v in clean(profile).items() if k not in _NOT_PRICES}}


def tidied(profile: Mapping[str, Any]) -> dict[str, Any]:
    """Formulas without the space around them (an empty one is none)."""
    out = {k: v for k, v in profile.items() if k != "formula" or str(v).strip()}
    if "formula" in out:
        out["formula"] = str(out["formula"]).strip()
    if out.get("history"):
        out["history"] = [tidied(entry) for entry in out["history"]]
    return out


def problems(profile: Mapping[str, Any], *, today: date) -> dict[str, list[str]]:
    """What is wrong with a profile's formulas and days, per field: messages the form can show."""
    out: dict[str, list[str]] = {}
    history = list(profile.get("history") or [])
    for where, entry in [("pricing", profile), *((f"pricing.history.{n}", e) for n, e in enumerate(history))]:
        try:
            if entry.get("formula"):
                formula.check(entry["formula"])
        except formula.FormulaError as error:
            out[f"{where}.formula"] = [str(error)]
        try:
            started = _day(entry.get("valid_from"))
            if started is not None and started.isoformat() != entry["valid_from"]:
                raise ValueError("another way to write a date")
        except ValueError:
            out[f"{where}.valid_from"] = ["Enter a date like 2026-03-01."]
        else:
            if started is not None and started > today + timedelta(days=1):  # it's tomorrow already somewhere
                out[f"{where}.valid_from"] = ["Prices can't begin in the future."]
    if history and not out:
        days = [str(entry.get("valid_from") or "") for entry in history]
        if not profile.get("valid_from"):
            out["pricing.valid_from"] = ["Say since when the current prices apply to keep earlier ones."]
        elif (
            any(not day for day in days[1:]) or days != sorted(set(days)) or days[-1] >= profile["valid_from"]
        ):
            out["pricing.history"] = [
                "List earlier prices from the oldest to the newest, each with the day it began."
            ]
    return out


def revised(stored: Mapping[str, Any] | None, new: Mapping[str, Any], *, today: date,
            given: frozenset[str] = frozenset()) -> dict[str, Any]:  # fmt: skip
    """A profile as it's stored when somebody saves ``new``. Prices that differ apply from today and the ones before stay
    for the days before, unless ``given`` says that the caller decided: ``valid_from`` (a day, or None for "always",
    which also replaces the prices before) or ``history`` (taken as it is). First prices apply always, and without any
    price nothing is kept."""
    before = dict(stored or {})
    out = clean(new)
    if not priced(out):
        return out
    same = _terms(before) == _terms(out)
    started: str | None = before.get("valid_from") if same else today.isoformat()
    if not priced(clean(before)):
        started = None
    if "valid_from" in given:
        started = new.get("valid_from")
    history = [dict(h) for h in (new if "history" in given else before).get("history") or []]
    if "history" not in given and not same and priced(clean(before)):
        earlier = {k: v for k, v in clean(before).items() if k != "billing_cycle_day"}
        if before.get("valid_from"):
            earlier["valid_from"] = before["valid_from"]
        history.append(earlier)
    if started is None:
        return out
    history = [h for h in history if not h.get("valid_from") or h["valid_from"] < started][-MAX_HISTORY:]
    return {**out, "valid_from": started, **({"history": history} if history else {})}


def effective(
    provider_pricing: Mapping[str, Any] | None, location_pricing: Mapping[str, Any] | None
) -> dict[str, Any]:
    """A location's prices: the provider's profile with the location's own keys on top."""
    out = clean(provider_pricing)
    out.pop("billing_cycle_day", None)
    own = clean(location_pricing)
    if out and not priced(own):  # a location without prices of its own keeps its provider's currency
        own.pop("currency", None)
    if separate(location_pricing, out.get("currency")):
        for key in BILL_KEYS:
            out.pop(key, None)
    out.update(own)
    return out


def separate(location_pricing: Mapping[str, Any] | None, account_currency: str | None) -> bool:
    """Whether a location is priced apart from its provider's account: it has prices in another currency."""
    own = clean(location_pricing)
    currency = own.get("currency")
    return bool(currency and account_currency and currency != account_currency and priced(own))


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

    def units(self, days_in_period: int, *, include_estimated: bool, unit: int = GB) -> dict[str, float]:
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
            "storage": self.stored_bytes / unit / days_in_period,
            "egress": egress / unit,
            "ingress": self.uploaded_bytes / unit,
            "write": float(writes),
            "list": float(self.requests_list),
            "read": float(reads),
            "restore": float(self.requests_restore),
            "early_deletion": self.early_delete_byte_days / unit / days_in_period,
            "gateway": float(self.gateway_requests),
        }


@dataclass
class LocationCosts:
    """A location's estimated costs: per day (from ``since``) and per category over the same days."""

    priced: bool
    currency: str | None
    daily: dict[date, float] = field(default_factory=dict)  # without the days whose prices aren't known
    breakdown: dict[str, float] = field(default_factory=lambda: dict.fromkeys(CATEGORIES, 0.0))
    unpriced_days: int = 0  # before the first prices, or with prices in another currency
    by_day: dict[date, dict[str, float]] = field(default_factory=dict)  # ``daily`` per category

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
    separate: bool = False  # not part of the account's bill (another currency)
    currency: str | None = None  # the currency the costs are in; days with prices in another have none


@dataclass(frozen=True)
class Change:
    """Other prices from ``day`` on: the account's profile, and each location as a :class:`Member` (its ``days`` are
    not used)."""

    day: date
    account: Mapping[str, Any]
    members: Mapping[uuid.UUID, Member]


def member(location_id: uuid.UUID, provider_pricing: Mapping[str, Any] | None,
           location_pricing: Mapping[str, Any] | None, *, day: date | None = None, storage_class: str | None = None,
           days: dict[date, DayUsage] | None = None, currency: str | None = None) -> Member:  # fmt: skip
    """A location with the prices that applied on ``day`` (None: today's)."""
    account = clean(provider_pricing) if day is None else at(provider_pricing, day)
    own = clean(location_pricing) if day is None else at(location_pricing, day)
    prices = effective(account, own)
    return Member(location_id=location_id, profile=prices, storage_class=storage_class,
                  own=own_categories(own, account.get("currency")), own_profile=own_profile(prices, own),
                  separate=separate(own, account.get("currency")), days=days or {}, currency=currency)  # fmt: skip


def own_categories(
    location_pricing: Mapping[str, Any] | None, account_currency: str | None
) -> frozenset[str]:
    """The categories a location prices itself (all of them when its currency differs from the account's)."""
    p = clean(location_pricing)
    if separate(p, account_currency):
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

    def reprice(self, profile: Mapping[str, Any], *, elapsed: int) -> None:
        """Other prices from now on. What was used so far counts towards their allowances and tiers, and isn't charged
        again."""
        factor = unit_bytes(self.profile) / unit_bytes(profile)
        for category in ("storage", "egress", "ingress"):
            self.cum[category] *= factor
        self.stored_gb_days *= factor
        self.profile = profile
        average = self.stored_gb_days / max(1, elapsed)
        for category in _SHARED:
            self.previous[category] = _shared_cost(category, self.cum, profile, avg_stored_gb=average)


# the units of a day → the names a formula knows them by
_FORMULA_UNITS = {"storage": "stored_gb", "egress": "download_gb", "ingress": "upload_gb", "write": "write_requests",
                  "list": "list_requests", "read": "read_requests", "restore": "restore_requests",
                  "gateway": "gateway_requests"}  # fmt: skip


class _Bill:
    """What an account is charged in a period beyond its single prices: the formula, the fixed fee and the minimum."""

    def __init__(self, account: Mapping[str, Any], days: int) -> None:
        self.account, self.days = account, days
        self.used: dict[str, float] = {**dict.fromkeys(formula.VARIABLES, 0.0), "days": float(days)}
        self.above = 0.0  # what the formula came to so far, beyond its charge for nothing used
        self.usage = self.least = 0.0  # so far: costs without the minimum, and the minimum

    def _formula(self) -> tuple[float, float]:
        text = str(self.account["formula"])
        nothing = formula.evaluate(text, {"days": float(self.days)})
        return nothing, formula.evaluate(text, self.used) - nothing

    def reprice(self, account: Mapping[str, Any]) -> None:
        factor = unit_bytes(self.account) / unit_bytes(account)
        for name in ("stored_gb", "download_gb", "upload_gb"):
            self.used[name] *= factor
        if account.get("currency") != self.account.get("currency"):  # amounts in two currencies don't add up
            self.usage = self.least = self.used["prices"] = 0.0
        self.account = account
        self.above = max(0.0, self._formula()[1]) if account.get("formula") else 0.0

    def day(
        self, costs: dict[uuid.UUID, dict[str, float]], units: Mapping[uuid.UUID, Mapping[str, float]]
    ) -> None:
        """Add a day: ``costs`` per location and category are changed to what the bill makes of them."""
        if not costs or not any(self.account.get(k) for k in BILL_KEYS):
            return
        for location_id in costs:
            for category, name in _FORMULA_UNITS.items():
                self.used[name] += units[location_id][category]
        self.used["prices"] += sum(sum(c.values()) for c in costs.values())
        if self.account.get("formula"):
            nothing, above = self._formula()
            charge = nothing / self.days + max(0.0, above - self.above)
            self.above = max(self.above, above)  # an estimate so far doesn't go down again
            volume = {lid: sum(units[lid][c] for c in ("storage", "egress", "ingress")) for lid in costs}
            whole = sum(volume.values())
            for location_id in costs:
                share = volume[location_id] / whole if whole else 1 / len(costs)
                costs[location_id] = {"formula": charge * share}
        for c in costs.values():
            c["fixed"] = (_num(self.account.get("fixed_monthly")) or 0.0) / self.days / len(costs)
        today = sum(sum(c.values()) for c in costs.values())
        before = max(self.usage, self.least)
        self.usage += today
        self.least += (_num(self.account.get("minimum_monthly")) or 0.0) / self.days
        missing = max(self.usage, self.least) - before - today
        if missing > 0:
            for c in costs.values():
                c["minimum"] = missing / len(costs)
        elif missing < 0 < today:  # the minimum of the days before had covered a part of it
            for c in costs.values():
                for category in c:
                    c[category] *= (today + missing) / today


def account_costs(
    account: Mapping[str, Any],
    members: list[Member],
    periods: list[tuple[date, date]],
    *,
    since: date,
    until: date,
    include_estimated: bool = True,
    changes: Iterable[Change] = (),
) -> dict[uuid.UUID, LocationCosts]:
    """Estimated costs of a provider account's locations from ``since`` to ``until`` (inclusive).

    ``account`` is the provider's profile; ``periods`` the billing periods covering ``since``..``until`` (in order,
    the first starting on or before ``since``); each member's ``days`` must cover them from the first period's start
    (so free allowances are consumed in order). ``account`` and the members' prices are those of the first period's
    first day; ``changes`` what they became since, in day order."""
    waiting = list(changes)
    out = {m.location_id: LocationCosts(priced=False,  # as soon as a day has prices
                                        currency=m.currency or m.profile.get("currency") or account.get("currency"))
           for m in members}  # fmt: skip
    for start, end in periods:
        n = period_days(start, end)
        shared, bill = _Running(account), _Bill(account, n)
        own = {m.location_id: _Running(m.own_profile or m.profile) for m in members}
        elapsed = 0
        day = start
        while day < end and day <= until:
            while waiting and waiting[0].day <= day:
                change = waiting.pop(0)
                account = change.account
                members = [
                    replace(change.members[m.location_id], days=m.days, currency=m.currency) for m in members
                ]
                shared.reprice(account, elapsed=elapsed)
                bill.reprice(account)
                for m in members:
                    own[m.location_id].reprice(m.own_profile or m.profile, elapsed=elapsed)
            elapsed += 1
            unit = unit_bytes(account)
            usage = {m.location_id: m.days.get(day) or DayUsage() for m in members}
            units = {
                lid: u.units(n, include_estimated=include_estimated, unit=unit) for lid, u in usage.items()
            }
            for m in members:
                stored = usage[m.location_id].stored_bytes / unit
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
            together = {m.location_id: costs_today[m.location_id] for m in members if not m.separate}
            bill.day(together, units)
            costs_today.update(together)
            for m in members:
                if day < since:
                    continue
                result = out[m.location_id]
                currency = m.profile.get("currency") or account.get("currency")
                if not priced(m.profile) or (currency and result.currency and currency != result.currency):
                    result.unpriced_days += 1
                    continue
                result.priced = True
                result.daily[day] = round(sum(costs_today[m.location_id].values()), 6)
                result.by_day[day] = dict(costs_today[m.location_id])
                for category, amount in costs_today[m.location_id].items():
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

_UNIT_NOTE = ("The price list doesn't say whether its GB has 1,000,000,000 bytes or 1,073,741,824 (GiB); Sonara counts in GiB "
              "unless you choose GB.")  # fmt: skip

# Dated copies of published list prices (USD). They're a starting point, never assumed: a provider gets a profile
# only when an administrator applies one.
PRESETS: dict[str, dict[str, Any]] = {
    "r2_standard": {
        "label": "Cloudflare R2 (Standard storage)", "flavors": ["r2"], "as_of": "2025-06-01",
        "url": "https://developers.cloudflare.com/r2/pricing/",
        "notes": ["Downloads are free. The free tier counts per account each month.", _UNIT_NOTE],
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
                  "75,000 a month.", _UNIT_NOTE],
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
        "pricing": {"currency": "USD", "unit": "gib", "per_gb_month": 0.023, "per_gb_egress": 0.09, "per_gb_ingress": 0.0,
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


def formula_help() -> dict[str, Any]:
    """What a formula may use, for the form."""
    return {"variables": [{"key": key, "label": label} for key, label in formula.VARIABLES.items()],
            "functions": [{"key": key, "label": label} for key, label in formula.FUNCTIONS.items()],
            "max_length": formula.MAX_LENGTH}  # fmt: skip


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
