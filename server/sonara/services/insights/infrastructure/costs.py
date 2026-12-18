"""The dataset ``costs``: what storage providers are asked to do, and what that is estimated to cost (spec §58.27).

Both come from :class:`sonara.services.storage.costs.Usage`, the same numbers ``GET /storage/usage`` shows, worked out when they
are asked for and stored nowhere: prices with a date of their own keep a price change from changing the past. Every amount is an
estimate; what a provider billed is entered by hand and only shown beside it (the Costs page), never mixed in.

The bytes and requests are Sonara's own with its providers (uploads, downloads into the cache, replication, Vault). What
listeners were sent is in ``traffic``. Some bytes are in both, so the two aren't added together."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select

from sonara.core.errors import ValidationFailed
from sonara.models import StorageLocation, StorageProvider, StorageUsageRecord
from sonara.services.insights.infrastructure.cells import (
    DAY_WEEK_MONTH,
    UTC_DAYS,
    Cell,
    Cells,
    Found,
    Sums,
    rate,
    rows_in,
    total,
)
from sonara.services.insights.infrastructure.names import Places
from sonara.services.insights.infrastructure.storage import PLACES
from sonara.services.insights.query import filters
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dimension,
    Field,
    Metric,
    Plan,
    Value,
    register,
)

__all__ = ["CATEGORIES", "Costs", "currency_of"]

CATEGORIES = (
    ("storage", "Storage"),
    ("egress", "Downloads"),
    ("ingress", "Uploads"),
    ("write", "Write requests"),
    ("list", "List requests"),
    ("read", "Read requests"),
    ("retrieval", "Retrieval fees"),
    ("restore", "Restore requests"),
    ("early_deletion", "Early deletions"),
    ("gateway", "Gateway"),
    ("formula", "By your formula"),
    ("fixed", "Fixed fee"),
    ("minimum", "Up to the minimum charge"),
)
_MAX_PLACES = 2_000


def _amount(sums: Sums) -> Value:
    return round(sums["cost"], 6) if "cost" in sums else None


class Costs(Cells):
    key = "costs"
    label = "Storage providers and costs"
    description = (
        "What Sonara asked its storage providers for, and what that is estimated to cost by the prices set for them. "
        f"Never a provider's bill. {UTC_DAYS}"
    )
    permission = "storage.manage"
    scope = "administrative"
    metrics = (
        Metric("cost", "Estimated cost", "money", basis="estimated", zero=False,
               description="From Sonara's own counts and the prices set for each provider. Not known for days without prices."),
        Metric("uploaded_bytes", "Uploaded", "bytes", description="Bytes Sonara sent to the provider."),
        Metric("downloaded_bytes", "Downloaded", "bytes", description="Bytes Sonara read from the provider."),
        Metric("write_requests", "Write requests", description="Uploads, copies and the steps of large uploads."),
        Metric("read_requests", "Read requests", description="Downloads and questions about single files."),
        Metric("list_requests", "List requests", description="Pages of file lists."),
        Metric("background_requests", "Background requests",
               description="Requests by scans, checks, replication and other background work, of all of the above."),
        Metric("cache_hits", "Found in the cache", description="Listens served from this server's copy of a remote file."),
        Metric("cache_misses", "Not in the cache", description="Listens for which the file had to come from the provider."),
        Metric("cache_hit_rate", "Cache hit rate", "percent", additive=False,
               description="Listens to remote files that were served from this server's copies."),
    )  # fmt: skip
    dimensions = (
        *DAY_WEEK_MONTH,
        *PLACES,
        Dimension("category", "What is charged", "choice", values=CATEGORIES,
                  description="Only costs have it."),
    )  # fmt: skip
    fields = (Field("currency", "Currency", "choice", ops=("eq",)),)
    measures = {
        "cost": _amount,
        "uploaded_bytes": total("uploaded"),
        "downloaded_bytes": total("downloaded"),
        "write_requests": total("write"),
        "read_requests": total("read"),
        "list_requests": total("list"),
        "background_requests": total("background"),
        "cache_hits": total("hits"),
        "cache_misses": total("misses"),
        "cache_hit_rate": rate("hits", "misses"),
    }

    def version(self, ctx: Context) -> str:
        """Other prices, other costs."""
        changed = (
            select(func.max(t.updated_at)).scalar_subquery() for t in (StorageProvider, StorageLocation)
        )
        return str(ctx.db.execute(select(*changed)).one())

    def first_day(self, ctx: Context) -> date | None:
        return ctx.db.scalar(select(func.min(StorageUsageRecord.day)))

    def estimate(self, ctx: Context, plan: Plan) -> int:
        days = self.known(ctx, plan.span)
        places = min(_MAX_PLACES, rows_in(ctx.db, StorageLocation.__tablename__))
        return 0 if days is None else 20 * ((days[1] - days[0]).days + 32) * max(1, places)

    def check(self, ctx: Context, plan: Plan) -> None:
        if "category" in self.needed(plan) and set(plan.metrics) != {"cost"}:
            raise ValidationFailed({"metrics": ["only the estimated cost is known by what is charged"]})
        found = self._currencies(ctx, plan) if "cost" in plan.metrics else set()
        if len(found) > 1:
            raise ValidationFailed({"filters": [f"these costs are in {' and '.join(sorted(found))}, which can't be added "
                                                "up: choose one of them with “currency”"]})  # fmt: skip

    def _locations(self, ctx: Context, plan: Plan) -> list[StorageLocation]:
        """The locations the question can be about. Conditions on anything but the place are left for the cells."""
        places = Places(ctx.db)
        found = ctx.db.scalars(select(StorageLocation).order_by(StorageLocation.name).limit(_MAX_PLACES))
        out = []
        for location in found:
            keys = {**places.keys(location.id), "currency": currency_of(location)}
            if all(keys[d] in only for d, only in plan.only.items() if d in keys) and (
                _possible(plan.filters, keys) is not False
            ):
                out.append(location)
        return out

    def _currencies(self, ctx: Context, plan: Plan) -> set[str]:
        return {c for loc in self._locations(ctx, plan) if (c := currency_of(loc)) is not None}

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        from sonara.services.storage import costs

        places, locations = Places(ctx.db), self._locations(ctx, plan)
        loaded = costs.Usage(ctx.db, locations, since=since, until=until)
        wants_cost, by_category = "cost" in plan.metrics, "category" in keys
        estimates = loaded.estimates() if wants_cost else {}
        cells: list[Cell] = []
        known = days = 0
        for location in locations:
            place = {**places.keys(location.id), "currency": currency_of(location)}
            estimate = estimates.get(location.id)
            values = loaded.day_values(location.id)
            day = since
            while day <= until:
                amounts = estimate.by_day.get(day) if estimate is not None else None
                if location.provider.kind != "local" or (estimate is not None and estimate.priced):
                    days += 1
                    known += amounts is not None
                if by_category:
                    cells += [Cell(day, {**place, "category": c}, {"cost": v})
                              for c, v in (amounts or {}).items() if v]  # fmt: skip
                else:
                    cells.append(Cell(day, place, _sums(values[day], amounts)))
                day += timedelta(days=1)
        coverage = [Coverage("cost", known, days, "days")] if wants_cost and known < days else []
        currency = next((c for loc in locations if (c := currency_of(loc)) is not None), None)
        return Found(cells, coverage, labels=places.labels(), currency=currency)


def _sums(values: dict[str, Any], amounts: dict[str, float] | None) -> dict[str, float]:
    writes = values["requests_class_a"] - values["requests_list"] - values["requests_restore"]
    out: dict[str, float] = {
        "uploaded": values["uploaded_bytes"], "downloaded": values["downloaded_bytes"], "write": max(0, writes),
        "read": values["requests_class_b"], "list": values["requests_list"],
        "background": values["requests_background"], "hits": values["cache_hits"], "misses": values["cache_misses"],
    }  # fmt: skip
    if amounts is not None:
        out["cost"] = sum(amounts.values())
    return out


def currency_of(location: StorageLocation) -> str | None:
    """The currency of the prices set for a location (None: no prices, or no currency with them)."""
    from sonara.services.storage import pricing

    profile = pricing.effective(location.provider.pricing, location.pricing)
    return str(profile.get("currency") or "") or None if pricing.priced(profile) else None


def _possible(node: dict[str, Any] | None, keys: Mapping[str, str | None]) -> bool | None:
    """Whether a filter holds for a place, going only by what is known about the place (None: it depends)."""
    if not node:
        return True
    if "field" in node:
        return filters.matches(node, keys.get) if node["field"] in keys else None
    if "not" in node:
        inner = _possible(node["not"], keys)
        return None if inner is None else not inner
    parts = [_possible(child, keys) for child in node.get("all") or node.get("any") or ()]
    decided = "any" in node  # one true part decides "any", one false part decides "all"
    return decided if decided in parts else None if None in parts else not decided


register(Costs())
