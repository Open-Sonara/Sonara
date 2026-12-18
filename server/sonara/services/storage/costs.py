"""Storage usage, estimated costs, warning thresholds, restrictions on background work, and storage reports (spec
§50.13, contract §13; Phase 34: billing periods, pricing profiles, budgets, report periods and dimensions).

Estimates, never bills
    Everything here is computed from Sonara's own counters (requests and bytes counted by every adapter call,
    ``storage_usage_records`` plus today's unflushed Redis counters), what direct streaming is estimated to have
    transferred and gateway-reported traffic (``transfer_usage_records``, :mod:`metering`), and the prices of each
    provider's pricing profile with its locations' overrides (:mod:`pricing`, which documents the formula, free
    allowances and tiers). It is always labelled estimated: Sonara never reads a provider's billing data.
    Administrators can enter billed charges per provider and period to compare (``storage_billed_charges``).

    Stored bytes come from usage refreshes (``storage.usage_refresh``, daily); a day without a snapshot uses the last
    one before it, and days before the first snapshot have no stored-data part. A GB-month is a GB stored for the
    whole billing period. ``minimum_storage_days`` charges the days left of objects Sonara deleted sooner (counted
    when it deletes them). The period's projection is the estimate so far ÷ days so far * days in the period.

Billing periods
    Month-to-date figures follow each provider's billing period (:func:`metering.billing_period`; the 1st of the
    month unless a cycle start day is set), and so do the cost warning's notifications and lifts.

Thresholds and restrictions (``storage.costs``, hourly)
    ``thresholds.monthly_cost_warning`` (the billing period's estimate) and ``thresholds.daily_egress_gb_limit``
    (downloaded today) notify administrators once per crossing (per period, per day); the daily limit's crossing
    also emits ``storage.bandwidth_threshold_reached``. Both count exact bytes only (Sonara's own downloads and
    gateway-reported traffic) unless ``thresholds.count_estimated`` adds direct streaming's estimates. With
    ``thresholds.restrict_background`` the location is also marked ``background_restricted`` with a reason, and
    lifted when it's back under the limit, on a new day (traffic) or a new billing period (cost).

    **Background restriction semantics**: prefetching, replication, migration, integrity sampling and downloads for
    analysis (fingerprints, recognition, waveforms) on a restricted location pause; playback never does. Code that
    starts such work checks :func:`background_allowed`, which also honours the budget's flags (emergency suspension,
    the background request allowance and, for ``purpose="replication"``, the replication storage allowance; see
    :mod:`budgets`). ``media.local_file`` does for its background purposes.

Budgets
    :mod:`budgets` evaluates the ``storage_budget`` settings at every usage flush. :func:`suspended` is the emergency
    suspension flag the quota enforcement reads.

Reports
    :func:`create_report` writes ``data_dir/exports/storage-reports/<id>.json`` and ``.csv`` (locations, usage over
    the chosen period, estimated costs, health, cache and job summaries; never a credential), plus
    ``<id>.transfers.csv`` with transfers grouped by the chosen dimensions. ``id`` is a random token; reports older
    than :data:`REPORT_RETENTION_DAYS` are removed when a new one is made.
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import re
import secrets
import uuid
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.csv import csv_lines
from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import (
    CacheEntry,
    StorageHealthRecord,
    StorageIntegrityCheck,
    StorageLocation,
    StorageMigrationJob,
    StorageProvider,
    StorageReplicationJob,
    StorageUsageRecord,
    TransferUsageRecord,
    User,
)
from sonara.services import audit
from sonara.services.storage import health, metering, pricing, usage

logger = logging.getLogger("sonara.storage.costs")

GB = 1024**3
COUNTERS = usage.FIELDS  # uploaded_bytes, downloaded_bytes, requests_class_a, requests_class_b, cache_hits, …
PRICE_KEYS = (
    "per_gb_month",
    "per_gb_egress",
    "per_gb_ingress",
    "per_1k_class_a",
    "per_1k_class_b",
)  # legacy keys
EXTRA_COUNTERS = ("direct_estimated_bytes", "gateway_bytes", "presigns", "gateway_requests")
REPORT_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
REPORT_RETENTION_DAYS = 30
ESTIMATE_NOTICE = ("Estimated from Sonara's own request and byte counts, the estimated traffic of direct links and "
                   "the prices of each provider's profile. It isn't the provider's bill.")  # fmt: skip
BUDGET_NOTICE = "An estimate, not a spending cap: your provider's bill can differ and arrive later."


# --- estimates ----------------------------------------------------------------------------------------------------


def priced(prices: dict[str, Any] | None) -> bool:
    """Whether a pricing document has any price to estimate with."""
    return pricing.priced(prices)


def _price(prices: dict[str, Any], key: str) -> float:
    value = prices.get(key)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def day_cost(
    prices: dict[str, Any] | None, day: date, values: dict[str, Any], stored_bytes: int | None
) -> float | None:
    """The estimated cost of one day at flat prices (None without prices): a GB-day of storage in a calendar month,
    transfer and requests. Kept for simple estimates; usage reports use the full engine (:mod:`pricing`)."""
    if not priced(prices):
        return None
    p = dict(prices or {})
    unit = pricing.unit_bytes(p)
    days_in_month = calendar.monthrange(day.year, day.month)[1]
    cost = (stored_bytes or 0) / unit * _price(p, "per_gb_month") / days_in_month
    cost += int(values.get("downloaded_bytes") or 0) / unit * _price(p, "per_gb_egress")
    cost += int(values.get("uploaded_bytes") or 0) / unit * _price(p, "per_gb_ingress")
    cost += int(values.get("requests_class_a") or 0) / 1000 * _price(p, "per_1k_class_a")
    cost += int(values.get("requests_class_b") or 0) / 1000 * _price(p, "per_1k_class_b")
    return round(cost, 6)


def projected(month_to_date: float | None, today: date) -> float | None:
    """A calendar month's projection from its estimate so far (days so far, today included)."""
    if month_to_date is None:
        return None
    return round(month_to_date / today.day * calendar.monthrange(today.year, today.month)[1], 6)


def effective_pricing(db: Session, location: StorageLocation) -> dict[str, Any]:
    """A location's prices: its provider's profile with the location's own keys on top."""
    provider = (
        location.provider if location.provider is not None else db.get(StorageProvider, location.provider_id)
    )
    return pricing.effective(provider.pricing if provider else None, location.pricing)


def location_priced(db: Session, location: StorageLocation) -> bool:
    return pricing.priced(effective_pricing(db, location))


def _usage_rows(db: Session, location_ids: Iterable[uuid.UUID], since: date, until: date) -> dict[tuple[uuid.UUID, date], dict[str, int]]:  # fmt: skip
    """Counters per (location, day): flushed rows, plus today's and yesterday's unflushed counts."""
    ids = list(location_ids)
    out: dict[tuple[uuid.UUID, date], dict[str, int]] = {}
    if not ids:
        return out
    for row in db.scalars(select(StorageUsageRecord).where(StorageUsageRecord.location_id.in_(ids),
                                                           StorageUsageRecord.day >= since,
                                                           StorageUsageRecord.day <= until)):  # fmt: skip
        values = {name: int(getattr(row, name) or 0) for name in COUNTERS}
        values["stored_bytes"] = -1 if row.stored_bytes is None else int(row.stored_bytes)
        out[(row.location_id, row.day)] = values
    today = utcnow().date()
    for day in (today - timedelta(days=1), today):
        if not since <= day <= until:
            continue
        for location_id in ids:
            extra = usage.pending(location_id, day)
            if extra:
                values = out.setdefault(
                    (location_id, day), {**dict.fromkeys(COUNTERS, 0), "stored_bytes": -1}
                )
                for name, amount in extra.items():
                    values[name] = values.get(name, 0) + int(amount)
    return out


def _stored_before(db: Session, location_id: uuid.UUID, day: date) -> int | None:
    """The last stored-bytes snapshot before ``day`` (carried forward into days without one)."""
    value = db.scalar(select(StorageUsageRecord.stored_bytes)
                      .where(StorageUsageRecord.location_id == location_id, StorageUsageRecord.day < day,
                             StorageUsageRecord.stored_bytes.is_not(None))
                      .order_by(StorageUsageRecord.day.desc()).limit(1))  # fmt: skip
    return int(value) if value is not None else None


def _transfer_extras(db: Session, since: date, until: date) -> dict[tuple[uuid.UUID, date], dict[str, int]]:
    """What reaches the provider without Sonara's adapters seeing it, per (location, day): direct streaming's
    estimated bytes and signed links, gateway-reported bytes and requests."""
    out: dict[tuple[uuid.UUID, date], dict[str, int]] = {}
    for row in metering.grouped(
        db, since, until, ("location_id", "day", "delivery"),
        where=TransferUsageRecord.location_id.is_not(None) & TransferUsageRecord.delivery.in_(("direct", "gateway")),
        keep=lambda r: r["location_id"] is not None and r["delivery"] in ("direct", "gateway"),
    ):  # fmt: skip
        values = out.setdefault((row["location_id"], row["day"]), dict.fromkeys(EXTRA_COUNTERS, 0))
        if row["delivery"] == "direct":
            values["direct_estimated_bytes"] += int(row["estimated_bytes"]) + int(row["exact_bytes"])
            values["presigns"] += int(row["presigns"])
        else:
            values["gateway_bytes"] += int(row["exact_bytes"]) + int(row["estimated_bytes"])
            values["gateway_requests"] += int(row["requests"])
    return out


class Usage:
    """Usage of a set of locations over a range of days, loaded once (counters, carried-forward stored bytes and
    transfer extras), with estimates computed per provider account."""

    def __init__(
        self, db: Session, locations: Iterable[StorageLocation], *, since: date, until: date
    ) -> None:
        self.db = db
        self.since, self.until = since, until
        self.locations = {loc.id: loc for loc in locations}
        provider_ids = {loc.provider_id for loc in self.locations.values()}
        # free allowances and tiers are per provider account: every location of each provider takes part
        self.members = {loc.id: loc for loc in db.scalars(select(StorageLocation)
                                                          .where(StorageLocation.provider_id.in_(provider_ids)))}  # fmt: skip
        self.members.update(self.locations)
        self.providers = {p.id: p for p in db.scalars(select(StorageProvider)
                                                      .where(StorageProvider.id.in_(provider_ids)))}  # fmt: skip
        self.cycles = {pid: metering.cycle_day(db, provider_id=pid) for pid in provider_ids}
        starts = [metering.period_containing(c, since)[0] for c in self.cycles.values()]
        self.load_from = min([since, *starts])
        self.rows = _usage_rows(db, self.members, self.load_from, until)
        self.extras = _transfer_extras(db, self.load_from, until)
        self.stored_start = {lid: _stored_before(db, lid, self.load_from) for lid in self.members}
        self._estimates: dict[bool, dict[uuid.UUID, pricing.LocationCosts]] = {}

    def day_values(self, location_id: uuid.UUID) -> dict[date, dict[str, Any]]:
        """Counters per day from :attr:`load_from` (stored bytes carried forward; transfer extras added)."""
        out: dict[date, dict[str, Any]] = {}
        stored = self.stored_start.get(location_id)
        day = self.load_from
        while day <= self.until:
            row = self.rows.get((location_id, day))
            values: dict[str, Any] = {name: int(row[name]) if row else 0 for name in COUNTERS}
            if row is not None and row["stored_bytes"] >= 0:
                stored = row["stored_bytes"]
            values["stored_bytes"] = stored
            values.update(self.extras.get((location_id, day), dict.fromkeys(EXTRA_COUNTERS, 0)))
            out[day] = values
            day += timedelta(days=1)
        return out

    def estimates(self, *, include_estimated: bool = True) -> dict[uuid.UUID, pricing.LocationCosts]:
        if include_estimated in self._estimates:
            return self._estimates[include_estimated]
        out: dict[uuid.UUID, pricing.LocationCosts] = {}
        for provider_id, provider in self.providers.items():
            periods = pricing.periods_between(self.cycles[provider_id], self.since, self.until)
            first = periods[0][0]
            places = [m for m in self.members.values() if m.provider_id == provider_id]
            members = []
            for loc in places:
                days = {
                    day: pricing.DayUsage(**{k: int(v or 0) for k, v in values.items()
                                             if k in pricing.DayUsage.__dataclass_fields__})
                    for day, values in self.day_values(loc.id).items()
                }  # fmt: skip
                currency = pricing.effective(provider.pricing, loc.pricing).get("currency")
                members.append(pricing.member(loc.id, provider.pricing, loc.pricing, day=first, days=days,
                                              storage_class=loc.storage_class, currency=currency))  # fmt: skip
            changed = set().union(
                *(pricing.changed_on(p) for p in (provider.pricing, *(m.pricing for m in places)))
            )
            changes = [
                pricing.Change(day, pricing.at(provider.pricing, day), {
                    loc.id: pricing.member(loc.id, provider.pricing, loc.pricing, day=day,
                                           storage_class=loc.storage_class) for loc in places})
                for day in sorted(changed) if first < day <= self.until
            ]  # fmt: skip
            out.update(pricing.account_costs(pricing.at(provider.pricing, first), members, periods, since=self.since,
                                             until=self.until, include_estimated=include_estimated,
                                             changes=changes))  # fmt: skip
        self._estimates[include_estimated] = out
        return out


def daily(db: Session, location: StorageLocation, *, since: date, until: date,
          loaded: Usage | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """One entry per day from ``since`` to ``until`` (inclusive): the counters (today's and yesterday's unflushed
    Redis counts added), the stored bytes (carried forward), direct and gateway traffic, and the day's estimated
    cost."""
    loaded = loaded or Usage(db, [location], since=since, until=until)
    values = loaded.day_values(location.id)
    costs = loaded.estimates()[location.id]
    out = []
    day = since
    while day <= until:
        entry = values[day]
        out.append({"day": day.isoformat(), **entry,
                    "estimated_cost": costs.daily.get(day) if costs.priced else None})  # fmt: skip
        day += timedelta(days=1)
    return out


def period_to_date(db: Session, location: StorageLocation, *, today: date | None = None,
                   include_estimated: bool = True) -> tuple[float | None, tuple[date, date]]:  # fmt: skip
    """The estimated cost of the location's current billing period so far (None without prices), and the period."""
    today = today or utcnow().date()
    period = metering.billing_period(db, provider_id=location.provider_id, today=today)
    if not location_priced(db, location):
        return None, period
    loaded = Usage(db, [location], since=period[0], until=today)
    return loaded.estimates(include_estimated=include_estimated)[location.id].total, period


def month_to_date(db: Session, location: StorageLocation, *, today: date | None = None,
                  include_estimated: bool = True) -> float | None:  # fmt: skip
    """The estimated cost of the current billing period so far (None without prices)."""
    return period_to_date(db, location, today=today, include_estimated=include_estimated)[0]


def downloaded_today(db: Session, location: StorageLocation, *, include_estimated: bool = False) -> int:
    """Bytes downloaded from the location today: Sonara's own downloads and gateway-reported traffic (exact), plus
    direct streaming's estimates with ``include_estimated``."""
    today = utcnow().date()
    row = db.scalar(select(StorageUsageRecord.downloaded_bytes).where(StorageUsageRecord.location_id == location.id,
                                                                      StorageUsageRecord.day == today))  # fmt: skip
    total = int(row or 0) + int(usage.pending(location.id, today).get("downloaded_bytes", 0))
    extra = _transfer_extras(db, today, today).get((location.id, today))
    if extra:
        total += extra["gateway_bytes"] + (extra["direct_estimated_bytes"] if include_estimated else 0)
    return total


def _notes(
    db: Session, location: StorageLocation, profile: dict[str, Any], unpriced_days: int = 0
) -> list[str]:
    notes = []
    days = profile.get("minimum_storage_days")
    if isinstance(days, int) and days > 0:
        notes.append(f"The provider charges at least {days} days of storage for every object; the estimate adds the "
                     "days left when Sonara deletes a file sooner.")  # fmt: skip
    if not pricing.priced(profile):
        notes.append("No prices are set for this location or its provider, so there's no cost estimate.")
    elif unpriced_days:
        notes.append(f"{unpriced_days} {'day has' if unpriced_days == 1 else 'days have'} no estimate: the prices Sonara "
                     "knows began later or were in another currency.")  # fmt: skip
    if profile.get("source") == "preset":
        notes.append(pricing.PRESET_NOTICE)
    return notes


def period_total(db: Session, loaded: Usage, location: StorageLocation, *,
                 today: date) -> tuple[float | None, tuple[date, date]]:  # fmt: skip
    """The location's billing period so far, from usage loaded from (at least) its start until ``today``."""
    period = metering.billing_period(db, provider_id=location.provider_id, today=today)
    costs = loaded.estimates()[location.id]
    if not costs.priced:
        return None, period
    return round(sum(v for d, v in costs.daily.items() if period[0] <= d <= today), 6), period


def to_date_usage(db: Session, locations: list[StorageLocation], *, today: date | None = None) -> Usage:
    """Usage from the earliest current billing period start of ``locations`` until today (for period totals)."""
    today = today or utcnow().date()
    providers = {loc.provider_id for loc in locations}
    starts = [metering.billing_period(db, provider_id=pid, today=today)[0] for pid in providers]
    return Usage(db, locations, since=min([today, *starts]), until=today)


def location_usage(db: Session, location: StorageLocation, *, days: int = 30, since: date | None = None,
                   until: date | None = None, loaded: Usage | None = None,
                   to_date: Usage | None = None) -> dict[str, Any]:  # fmt: skip
    today = utcnow().date()
    until = until or today
    since = since or until - timedelta(days=max(1, days) - 1)
    loaded = loaded or Usage(db, [location], since=since, until=until)
    entries = daily(db, location, since=since, until=until, loaded=loaded)
    totals: dict[str, Any] = {
        name: sum(int(d[name]) for d in entries) for name in (*COUNTERS, *EXTRA_COUNTERS)
    }
    totals["stored_bytes"] = entries[-1]["stored_bytes"] if entries else None
    costs = loaded.estimates()[location.id]
    totals["estimated_cost"] = costs.total
    profile = effective_pricing(db, location)
    if to_date is not None:
        mtd, period = period_total(db, to_date, location, today=today)
    else:
        mtd, period = period_to_date(db, location, today=today)
    return {
        "location": {"id": str(location.id), "name": location.name, "tier": location.tier,
                     "provider_id": str(location.provider_id)},
        "currency": profile.get("currency"),
        "days": entries, "totals": totals, "breakdown": costs.breakdown if costs.priced else None,
        "month_to_date_estimate": mtd,
        "projected_month_estimate": pricing.projected(mtd, period[0], period[1], today),
        "billing_period": {"start": period[0].isoformat(), "end": (period[1] - timedelta(days=1)).isoformat()},
        "pricing_source": "location" if pricing.priced(location.pricing) else
                          ("provider" if pricing.priced(profile) else None),
        "thresholds": dict(location.thresholds or {}),
        "background_restricted": location.background_restricted, "restricted_reason": location.restricted_reason,
        "unpriced_days": costs.unpriced_days if pricing.priced(profile) else None,
        "notes": _notes(db, location, profile, costs.unpriced_days),
    }  # fmt: skip


def hit_ratio(hits: int, misses: int) -> float | None:
    total = hits + misses
    return round(hits / total, 4) if total else None


PERIODS = ("day", "week", "month", "billing", "custom")


def resolve_period(db: Session, *, period: str | None, days: int = 30, start: date | None = None,
                   end: date | None = None) -> tuple[str, date, date]:  # fmt: skip
    """``(kind, since, until)`` of a usage request: ``day`` (today), ``week`` (the last 7 days), ``month`` (the last 30
    days), ``billing`` (the installation's billing period so far), ``custom`` (``start``..``end``, at most 366 days),
    or the last ``days`` days without a period."""
    today = utcnow().date()
    if period is None:
        return "days", today - timedelta(days=max(1, days) - 1), today
    if period == "day":
        return period, today, today
    if period == "week":
        return period, today - timedelta(days=6), today
    if period == "month":
        return period, today - timedelta(days=29), today
    if period == "billing":
        return period, metering.billing_period(db, today=today)[0], today
    if period == "custom":
        if start is None or end is None:
            raise ValidationFailed({"start": ["Choose the first and last day."]})
        if end < start:
            raise ValidationFailed({"end": ["The last day can't be before the first."]})
        if (end - start).days > 365:
            raise ValidationFailed({"end": ["Choose at most 366 days."]})
        return period, start, min(end, today) if start <= today else end
    raise ValidationFailed({"period": [f"Use one of {', '.join(PERIODS)}."]})


def usage_report(db: Session, *, days: int = 30, location_id: uuid.UUID | None = None, period: str | None = None,
                 start: date | None = None, end: date | None = None, detail: bool = True) -> dict[str, Any]:  # fmt: skip
    """``GET /storage/usage`` (contract §13, Phase 34 Cloud Usage): every location (or one), always
    ``estimated: true``; with ``detail``, the Cloud Usage sections (``cloud_usage.sections``)."""
    kind, since, until = resolve_period(db, period=period, days=days, start=start, end=end)
    stmt = select(StorageLocation).order_by(StorageLocation.priority, StorageLocation.name)
    if location_id is not None:
        stmt = stmt.where(StorageLocation.id == location_id)
    locations = list(db.scalars(stmt))
    if location_id is not None and not locations:
        raise NotFound("Storage location not found.")
    loaded = Usage(db, locations, since=since, until=until)
    to_date = to_date_usage(db, locations)
    items = [
        location_usage(db, loc, since=since, until=until, loaded=loaded, to_date=to_date) for loc in locations
    ]
    # one currency at the top when every priced location uses the same one
    currencies = {i["currency"] for i in items if i["month_to_date_estimate"] is not None}
    currencies.discard(None)
    hits = sum(int(i["totals"]["cache_hits"]) for i in items)
    misses = sum(int(i["totals"]["cache_misses"]) for i in items)
    report: dict[str, Any] = {
        "currency": currencies.pop() if len(currencies) == 1 else None, "estimated": True,
        "days": (until - since).days + 1, "notice": ESTIMATE_NOTICE, "locations": items,
        "cache_hit_ratio": hit_ratio(hits, misses),
        "period": {"kind": kind, "start": since.isoformat(), "end": until.isoformat()},
    }  # fmt: skip
    if detail:
        from sonara.services.storage import cloud_usage

        report.update(cloud_usage.sections(db, locations, items, since=since, until=until,
                                           location_id=location_id, loaded=loaded, to_date=to_date))  # fmt: skip
    return report


# --- thresholds and background restrictions -----------------------------------------------------------------------


def background_block_reason(
    db: Session, location: StorageLocation, *, purpose: str | None = None
) -> str | None:
    """Why background work may not use ``location`` now (None when it may): the location's restriction, a budget
    flag (:mod:`budgets`), or an exhausted transfer allowance with the ``pause_background`` action (until its period
    ends)."""
    if location.background_restricted:
        return location.restricted_reason or "a cost or traffic limit was reached"
    from sonara.services.storage import budgets, quota

    reason = budgets.background_reason(db, provider_id=location.provider_id, purpose=purpose)
    if reason is None and quota.background_paused(db, location):
        reason = "a transfer allowance ran out and pauses background work until its period ends"
    return reason


def background_allowed(db: Session, location: StorageLocation, *, purpose: str | None = None) -> bool:
    """Whether background work (prefetch, replication, migration, integrity sampling, downloads for analysis) may use
    ``location`` now. Playback never asks: it's never restricted here (the emergency suspension is the quota
    enforcement's to apply, through :func:`suspended`)."""
    return background_block_reason(db, location, purpose=purpose) is None


def suspended(db: Session, *, provider_id: uuid.UUID | None = None) -> bool:
    """Whether the budget's emergency suspension of cloud playback is on (installation-wide, or for ``provider_id``).
    The quota enforcement reads this; the flag is set and lifted by :func:`budgets.evaluate`."""
    from sonara.services.storage import budgets

    return budgets.suspended(db, provider_id=provider_id)


def _once(key: str, ttl_s: int) -> bool:
    """True the first time ``key`` is claimed in its period (notifications once per crossing)."""
    try:
        return bool(get_redis().set(key, "1", nx=True, ex=ttl_s))
    except Exception:
        logger.debug("redis unavailable for storage cost notifications", exc_info=True)
        return False


def _money(amount: float, currency: str | None) -> str:
    return f"{amount:,.2f} {currency}" if currency else f"{amount:,.2f}"


def _period_key(start: date) -> str:
    return f"{start:%Y-%m}" if start.day == 1 else start.isoformat()


def check_location(db: Session, location: StorageLocation) -> dict[str, Any]:
    """Check one location's thresholds now: notify on a crossing, set or lift the background restriction."""
    from sonara.services import hooks, notifications

    thresholds = dict(location.thresholds or {})
    warning, limit_gb = thresholds.get("monthly_cost_warning"), thresholds.get("daily_egress_gb_limit")
    restrict = thresholds.get("restrict_background") is True
    estimated = thresholds.get("count_estimated") is True
    today = utcnow().date()
    currency = effective_pricing(db, location).get("currency")
    mtd, period = (period_to_date(db, location, today=today, include_estimated=estimated)
                   if isinstance(warning, int | float) else (None, None))  # fmt: skip
    egress = (
        downloaded_today(db, location, include_estimated=estimated)
        if isinstance(limit_gb, int | float)
        else 0
    )
    over_cost = mtd is not None and isinstance(warning, int | float) and mtd >= float(warning)
    over_egress = isinstance(limit_gb, int | float) and egress >= float(limit_gb) * GB
    reasons = []
    if over_cost and mtd is not None and period is not None and isinstance(warning, int | float):
        reasons.append(f"the estimated cost this billing period reached {_money(mtd, currency)} (warning at "
                       f"{_money(float(warning), currency)})")  # fmt: skip
        if _once(f"storage:costs:{location.id}:cost:{_period_key(period[0])}", 40 * 86400):
            notifications.notify_permission(
                db, "storage.manage", "system", f"Storage location “{location.name}”: estimated cost warning",
                f"The estimated cost of “{location.name}” this billing period reached {_money(mtd, currency)}, over "
                f"the warning of {_money(float(warning), currency)}. "
                + ("Background work on it is paused until the period ends or the warning is raised. "
                   if restrict else "")
                + "This is Sonara's estimate from its own counts, not the provider's bill.",
                data={"location_id": str(location.id), "kind": "storage_costs"},
                group_key=f"storage-costs:{location.id}")  # fmt: skip
    if over_egress:
        reasons.append(f"downloads today reached {egress / GB:,.1f} GB (limit {float(limit_gb):g} GB)")  # type: ignore[arg-type]
        if _once(f"storage:costs:{location.id}:egress:{today.isoformat()}", 2 * 86400):
            notifications.notify_permission(
                db, "storage.manage", "system", f"Storage location “{location.name}”: daily download limit reached",
                f"Sonara downloaded {egress / GB:,.1f} GB from “{location.name}” today, over the limit of "
                f"{float(limit_gb):g} GB. "  # type: ignore[arg-type]
                + ("Background work on it is paused until tomorrow. " if restrict else "")
                + "Playback isn't limited. "
                + ("Direct streaming is counted as estimated." if estimated
                   else "Direct streaming isn't counted: Sonara doesn't see those bytes."),
                data={"location_id": str(location.id), "kind": "storage_egress"},
                group_key=f"storage-costs:{location.id}")  # fmt: skip
            limit_bytes = int(float(limit_gb) * GB)  # type: ignore[arg-type]
            hooks.emit(db, "storage.bandwidth_threshold_reached", {
                "scope": "location", "scope_id": str(location.id), "period": "day",
                "percent": round(egress / limit_bytes * 100, 1) if limit_bytes else 100.0,
                "used_bytes": int(egress), "limit_bytes": limit_bytes})  # fmt: skip
    changed = None
    if restrict and reasons:
        reason = "Background work is paused: " + "; ".join(reasons) + "."
        if not location.background_restricted or location.restricted_reason != reason:
            changed = "restricted" if not location.background_restricted else None
            location.background_restricted, location.restricted_reason = True, reason[:1000]
    elif location.background_restricted:
        location.background_restricted, location.restricted_reason = False, None
        changed = "lifted"
        db.flush()
        from sonara.services.storage.jobs import common as jobs_common

        jobs_common.resume_restricted(db, location.id)  # migrations and replications that waited for this
    if changed:
        audit.record(db, "storage.location.update", actor=None, target_type="storage_location", target_id=location.id,
                     details={"name": location.name, "changed": ["background_restricted"], "restriction": changed})  # fmt: skip
    return {"over_cost": over_cost, "over_egress": bool(over_egress), "restricted": location.background_restricted,
            "changed": changed}  # fmt: skip


def check_all() -> dict[str, int]:
    """``storage.costs`` (hourly): every location with thresholds, or with a restriction to lift; then the budgets."""
    from sonara.db.session import session_scope
    from sonara.services.storage import budgets

    with session_scope() as db:
        ids = [
            loc.id
            for loc in db.scalars(select(StorageLocation))
            if loc.thresholds or loc.background_restricted
        ]
    counts = {"checked": 0, "restricted": 0, "lifted": 0}
    for location_id in ids:
        with session_scope() as db:
            location = db.get(StorageLocation, location_id)
            if location is None:
                continue
            result = check_location(db, location)
            counts["checked"] += 1
            counts["restricted"] += int(result["changed"] == "restricted")
            counts["lifted"] += int(result["changed"] == "lifted")
    with session_scope() as db:
        budgets.evaluate(db)
    return counts


# --- reports ------------------------------------------------------------------------------------------------------


def reports_dir() -> Path:
    return get_settings().data_dir / "exports" / "storage-reports"


def report_path(report_id: str, fmt: str, table: str = "usage") -> Path:
    """The file of a report (``fmt``: json or csv; ``table``: usage or transfers, for CSV). Raises :class:`NotFound`
    for anything that isn't one."""
    if (
        fmt not in ("json", "csv")
        or table not in ("usage", "transfers")
        or not REPORT_ID.fullmatch(report_id or "")
    ):
        raise NotFound("Report not found.")
    name = f"{report_id}.transfers.csv" if fmt == "csv" and table == "transfers" else f"{report_id}.{fmt}"
    path = safe_join(reports_dir(), name)
    if not path.is_file():
        raise NotFound("Report not found.")
    return path


def _health_summary(db: Session, location: StorageLocation, since: datetime) -> dict[str, Any]:
    checks, failures = db.execute(select(func.count(), func.count().filter(StorageHealthRecord.ok.is_(False)))
                                  .where(StorageHealthRecord.location_id == location.id,
                                         StorageHealthRecord.checked_at >= since)).one()  # fmt: skip
    state = health.status(location)
    return {"status": state["status"], "checked_at": _iso(state["checked_at"]), "error": state["error"],
            "unavailable_since": _iso(state["unavailable_since"]), "checks_30d": int(checks),
            "failures_30d": int(failures)}  # fmt: skip


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, datetime | date) else None


def _cache_summary(db: Session) -> dict[str, Any]:
    entries, ready, pinned, size = db.execute(select(
        func.count(), func.count().filter(CacheEntry.state == "ready"), func.count().filter(CacheEntry.pinned.is_(True)),
        func.coalesce(func.sum(CacheEntry.size_bytes), 0))).one()  # fmt: skip
    return {"entries": int(entries or 0), "ready": int(ready or 0), "pinned": int(pinned or 0),
            "size_bytes": int(size or 0)}  # fmt: skip


def _jobs_summary(db: Session, since: datetime) -> dict[str, Any] | None:
    out: dict[str, Any] = {}
    models: tuple[tuple[str, Any], ...] = (
        ("migrations", StorageMigrationJob),
        ("replications", StorageReplicationJob),
    )
    for kind, model in models:
        jobs = list(db.scalars(select(model).where(model.created_at >= since).order_by(model.created_at.desc())
                               .limit(100)))  # fmt: skip
        if jobs:
            out[kind] = [{"id": str(j.id), "name": j.name, "state": j.state, "trigger": j.trigger,
                          "items_done": j.items_done, "items_failed": j.items_failed, "bytes_done": j.bytes_done,
                          "created_at": _iso(j.created_at), "finished_at": _iso(j.finished_at)} for j in jobs]  # fmt: skip
    failed = db.scalar(select(func.count()).select_from(StorageIntegrityCheck).where(
        StorageIntegrityCheck.checked_at >= since, StorageIntegrityCheck.result != "ok"))  # fmt: skip
    checked = db.scalar(select(func.count()).select_from(StorageIntegrityCheck).where(
        StorageIntegrityCheck.checked_at >= since))  # fmt: skip
    if checked:
        out["integrity"] = {"checked_30d": int(checked), "failed_30d": int(failed or 0)}
    return out or None


def _location_summary(db: Session, location: StorageLocation) -> dict[str, Any]:
    provider = db.get(StorageProvider, location.provider_id)
    return {"id": str(location.id), "name": location.name, "purpose": location.purpose, "tier": location.tier,
            "mode": location.mode, "enabled": location.enabled,
            "provider": {"name": provider.name, "kind": provider.kind, "flavor": provider.flavor} if provider else None,
            "bucket": location.bucket, "prefix": location.prefix, "base_path": location.base_path,
            "quota_bytes": location.quota_bytes, "used_bytes": location.used_bytes, "object_count": location.object_count,
            "pricing": dict(location.pricing or {}), "effective_pricing": effective_pricing(db, location),
            "thresholds": dict(location.thresholds or {}), "streaming_mode": location.streaming_mode,
            "background_restricted": location.background_restricted, "restricted_reason": location.restricted_reason}  # fmt: skip


def _prune_reports(directory: Path) -> None:
    cutoff = utcnow().timestamp() - REPORT_RETENTION_DAYS * 86400
    for path in directory.glob("*.*"):
        try:
            if path.suffix in (".json", ".csv") and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _write(path: Path, data: bytes) -> None:
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.partial")
    try:
        with temp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


CSV_COLUMNS = ("location", "location_id", "day", "stored_bytes", *COUNTERS, *EXTRA_COUNTERS, "estimated_cost",
               "currency")  # fmt: skip
DIMENSION_CHOICES = ("day", "provider", "location", "user", "device", "media_type", "traffic_class", "delivery",
                     "network")  # fmt: skip


def create_report(
    db: Session,
    *,
    actor: User | None,
    days: int = 30,
    period: str | None = None,
    start: date | None = None,
    end: date | None = None,
    dimensions: Iterable[str] = ("provider", "user", "delivery"),
) -> dict[str, Any]:
    """Write a storage report as JSON and CSV (usage per location and day) plus a transfers CSV grouped by
    ``dimensions``; returns ``{id, url, csv_url, transfers_csv_url, created_at, period, dimensions, costs}`` (``costs``:
    :func:`budgets.outlook`)."""
    from sonara.services.storage import budgets, cloud_usage

    dims = list(dict.fromkeys(dimensions))
    unknown = [d for d in dims if d not in DIMENSION_CHOICES]
    if unknown:
        raise ValidationFailed({"dimensions": [f"Use any of {', '.join(DIMENSION_CHOICES)}."]})
    now = utcnow()
    report = usage_report(db, days=days, period=period, start=start, end=end)
    since_day = date.fromisoformat(report["period"]["start"])
    until_day = date.fromisoformat(report["period"]["end"])
    since = datetime.combine(since_day, datetime.min.time(), tzinfo=now.tzinfo)
    report_id = secrets.token_urlsafe(18)
    locations = list(
        db.scalars(select(StorageLocation).order_by(StorageLocation.priority, StorageLocation.name))
    )
    grouped = cloud_usage.group_transfers(db, since=since_day, until=until_day, dimensions=dims)
    data = {
        "id": report_id, "generated_at": now.isoformat(), "estimated": True, "notice": ESTIMATE_NOTICE,
        "days": report["days"], "period": report["period"], "dimensions": dims,
        "measurements": cloud_usage.MEASUREMENTS,
        "locations": [{**_location_summary(db, loc), "health": _health_summary(db, loc, since)} for loc in locations],
        "usage": report, "cache": {**_cache_summary(db), "hit_ratio": report["cache_hit_ratio"]},
        "transfers": grouped, "jobs": _jobs_summary(db, since),
    }  # fmt: skip
    # names of locations, people, devices and apps are whatever somebody typed: protected like every CSV
    by_day = csv_lines(CSV_COLUMNS, (
        [item["location"]["name"], item["location"]["id"], day["day"], day["stored_bytes"],
         *(day[name] for name in COUNTERS), *(day[name] for name in EXTRA_COUNTERS), day["estimated_cost"],
         item["currency"]]
        for item in report["locations"] for day in item["days"]
    ))  # fmt: skip
    transfers = csv_lines(
        [*dims, "exact_bytes", "estimated_bytes", "requests", "presigns", "period_start", "period_end"],
        ([*(entry["keys"].get(d) or None for d in dims), entry["exact_bytes"], entry["estimated_bytes"],
          entry["requests"], entry["presigns"], since_day, until_day] for entry in grouped),
    )  # fmt: skip
    directory = reports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    _prune_reports(directory)
    _write(
        safe_join(directory, f"{report_id}.json"),
        json.dumps(data, indent=2, ensure_ascii=False, default=str).encode("utf-8"),
    )
    _write(safe_join(directory, f"{report_id}.csv"), "".join(by_day).encode("utf-8"))
    _write(safe_join(directory, f"{report_id}.transfers.csv"), "".join(transfers).encode("utf-8"))
    audit.record(db, "storage.report.create", actor=actor, target_type="storage_report", target_id=None,
                 details={"report_id": report_id, "locations": len(locations), "days": report["days"],
                          "period": report["period"], "dimensions": dims})  # fmt: skip
    url = f"/api/v1/storage/reports/{report_id}"
    return {"id": report_id, "url": url, "csv_url": f"{url}?format=csv",
            "transfers_csv_url": f"{url}?format=csv&table=transfers", "created_at": now,
            "period": report["period"], "dimensions": dims, "costs": budgets.outlook(db, report)}  # fmt: skip
