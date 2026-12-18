"""The budgets and alerts of Storage, and how much of each is used (spec §58.27). Insights has no limits of its own: these
are set, checked and acted on by ``services/storage/budgets.py`` and ``costs.py``; here they are only read."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from sonara.core.timeutil import utcnow
from sonara.models import MediaAssetLocation, StorageLocation, StorageProvider, TransferUsageRecord
from sonara.services.insights.infrastructure.costs import currency_of
from sonara.services.settings import RequestAlert, TransferAlert

__all__ = ["overview"]


class _Limits:
    def __init__(self, db: Session) -> None:
        from sonara.services.storage import budgets

        stmt = (
            select(StorageLocation)
            .options(joinedload(StorageLocation.provider))
            .order_by(StorageLocation.name)
        )
        self.db, self.today = db, utcnow().date()
        self.locations = list(db.scalars(stmt))
        self.settings = budgets.settings(db)
        self.names = {str(loc.id): loc.name for loc in self.locations}
        providers = list(db.scalars(select(StorageProvider)))
        self.names |= {str(p.id): p.name for p in providers}
        self.currencies = {str(p.id): (p.pricing or {}).get("currency") for p in providers}
        self.items: list[dict[str, Any]] = []

    def add(self, kind: str, unit: str, limit: float, used: float | None, *, scope: str = "installation",
            scope_id: str | uuid.UUID | None = None, start: date | None = None, end: date | None = None,
            currency: str | None = None, estimated: bool = False, stopped: bool = False) -> None:  # fmt: skip
        """``end``: the day after the last one. ``used`` None: not known."""
        period = (
            {"start": start, "end": end - timedelta(days=1)}
            if start is not None and end is not None
            else None
        )
        self.items.append({
            "kind": kind, "unit": unit, "scope": scope, "scope_id": str(scope_id) if scope_id else None,
            "name": self.names.get(str(scope_id)), "limit": limit, "used": used,
            "percent": round(100 * used / limit, 1) if used is not None and limit else None, "currency": currency,
            "period": period, "basis": "estimated" if estimated else "measured", "stopped": stopped,
        })  # fmt: skip

    # --- budgets ---

    def budgets(self, states: list[dict[str, Any]]) -> None:
        from sonara.services.storage import metering

        checked = {s["provider_id"]: s for s in states}
        installation = checked.get(None)
        wanted: list[tuple[str | None, float | None]] = [(None, self.settings.monthly_allowance)]
        wanted += self.settings.provider_allowances.items()
        for provider_id, allowance in wanted:
            if not allowance or (provider_id is not None and provider_id not in self.names):
                continue
            state = checked.get(provider_id) or {}
            # what a budget that was just set, or a new period, has used isn't known before Storage's next check
            start, end = metering.billing_period(
                self.db, provider_id=uuid.UUID(provider_id) if provider_id else None, today=self.today
            )
            current = state.get("period_start") == start.isoformat()
            currency = self.settings.currency if provider_id is None else self.currencies.get(provider_id)
            self.add("budget", "money", allowance, state.get("estimated_cost") if current else None,
                     scope="provider" if provider_id else "installation",
                     scope_id=provider_id, start=start, end=end, currency=state.get("currency") or currency, estimated=True,
                     stopped=bool(state.get("suspended")))  # fmt: skip
        if limit := self.settings.max_replication_storage_gb:
            copies = select(func.coalesce(func.sum(MediaAssetLocation.size_bytes), 0)).where(
                MediaAssetLocation.state.in_(("present", "archived", "restoring", "copying"))
            )
            paused = bool(installation and installation["replication_paused"])
            self.add("copies", "bytes", limit * _gb(), int(self.db.scalar(copies) or 0), stopped=paused)
        if requests := self.settings.max_background_requests:
            from sonara.services.storage import budgets, metering

            start, end = metering.billing_period(self.db, today=self.today)
            used = budgets._usage_sum(
                self.db, [loc.id for loc in self.locations], start, self.today, "requests_background"
            )
            paused = bool(installation and installation["background_paused"])
            self.add(
                "background_requests",
                "count",
                requests,
                used["requests_background"],
                start=start,
                end=end,
                stopped=paused,
            )

    def places(self) -> None:
        from sonara.services.storage import costs

        for location in self.locations:
            limits = location.thresholds or {}
            direct = bool(limits.get("count_estimated"))
            if warning := limits.get("monthly_cost_warning"):
                spent, (start, end) = costs.period_to_date(self.db, location, include_estimated=direct)
                self.add("monthly_cost", "money", warning, spent, scope="location", scope_id=location.id, start=start, end=end,
                         currency=currency_of(location), estimated=True)  # fmt: skip
            if daily := limits.get("daily_egress_gb_limit"):
                used = costs.downloaded_today(self.db, location, include_estimated=direct)
                self.add("daily_downloads", "bytes", daily * costs.GB, used, scope="location", scope_id=location.id,
                         start=self.today, end=self.today + timedelta(days=1), estimated=direct)  # fmt: skip

    # --- alerts ---

    def alerts(self) -> None:
        for transfer in self.settings.transfer_alerts:
            if (
                transfer.scope == "user"
            ):  # for each person apart: who reached it is told to those who manage storage
                self.add(
                    "transfer",
                    "bytes",
                    transfer.limit_gb * _gb(),
                    None,
                    scope="person",
                    estimated=transfer.count_estimated,
                )
                continue
            self._alert(transfer, "transfer", "bytes", transfer.limit_gb * _gb(), ("downloaded_bytes",))
        for requests in self.settings.request_alerts:
            self._alert(
                requests, "requests", "count", requests.limit, ("requests_class_a", "requests_class_b")
            )
        if floor := self.settings.cache_hit_rate_floor:
            self._cache(floor)

    def _alert(
        self,
        alert: TransferAlert | RequestAlert,
        kind: str,
        unit: str,
        limit: float,
        columns: tuple[str, ...],
    ) -> None:
        from sonara.services.storage import budgets

        cycle = budgets._alert_cycle(self.db, self.settings, alert.scope, alert.scope_id)
        start, end = budgets.calendar_period(alert.period, self.today, cycle_day=cycle)
        ids = budgets._scope_locations(self.db, alert.scope, alert.scope_id)
        used = sum(budgets._usage_sum(self.db, ids, start, self.today, *columns).values())
        used += self._past_sonara(set(ids), start, requests=kind == "requests", direct=alert.count_estimated)
        self.add(kind, unit, limit, used, scope=alert.scope, scope_id=alert.scope_id, start=start, end=end,
                 estimated=alert.count_estimated)  # fmt: skip

    def _past_sonara(self, ids: set[uuid.UUID], since: date, *, requests: bool, direct: bool) -> int:
        """What reached a provider without passing through Sonara: the gateway's count and, if wanted, signed links."""
        from sonara.services.storage import metering

        ways = ("gateway", "direct") if direct else ("gateway",)
        rows = metering.grouped(
            self.db, since, self.today, ("delivery",),
            where=TransferUsageRecord.location_id.in_(ids) & TransferUsageRecord.delivery.in_(ways),
            keep=lambda r: r["location_id"] in ids and r["delivery"] in ways,
        )  # fmt: skip
        if requests:
            return sum(r["presigns"] if r["delivery"] == "direct" else r["requests"] for r in rows)
        return sum(
            r["exact_bytes"] + (r["estimated_bytes"] if r["delivery"] == "direct" else 0) for r in rows
        )

    def _cache(self, floor: float) -> None:
        """The only limit that is a minimum: ``used`` is the hit rate."""
        from sonara.services.storage import budgets

        since = self.today - timedelta(days=self.settings.cache_hit_rate_days - 1)
        sums = budgets._usage_sum(
            self.db, [loc.id for loc in self.locations], since, self.today, "cache_hits", "cache_misses"
        )
        lookups = sums["cache_hits"] + sums["cache_misses"]
        enough = lookups >= self.settings.cache_hit_rate_min_lookups
        rate = round(100 * sums["cache_hits"] / lookups, 1) if enough else None
        self.add("cache_hit_rate", "percent", floor, rate, start=since, end=self.today + timedelta(days=1))


def _gb() -> int:
    from sonara.services.storage import costs

    return costs.GB


def overview(db: Session) -> dict[str, Any] | None:
    """Every limit that is set (None: none is)."""
    from sonara.services.storage import budgets

    found, known = _Limits(db), budgets.overview(db)
    found.budgets(known["states"])
    found.places()
    found.alerts()
    if not found.items:
        return None
    return {"notice": known["notice"], "warns_at": found.settings.warning_percents,
            "suspends_at": found.settings.emergency_suspend_percent, "items": found.items}  # fmt: skip
