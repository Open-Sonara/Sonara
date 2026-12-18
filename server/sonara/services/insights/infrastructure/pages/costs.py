"""Costs (58.27): what storage is estimated to cost, by the prices an administrator set.

Three kinds of amounts that are never mixed: **estimated** from Sonara's own counts, **projected** to the end of the billing
period, and **billed**, typed in from a provider's bill. Limits are those of Storage's budgets; Insights has none of its own."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from sonara.models import StorageLocation
from sonara.services.insights.infrastructure import limits
from sonara.services.insights.infrastructure.costs import currency_of
from sonara.services.insights.infrastructure.sections import Nothing, Page, known
from sonara.services.insights.query import Period
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare

__all__ = ["page"]

NO_PRICES = "No prices are set, so nothing can be estimated. You can set them for each storage provider."
NO_LIMITS = "No limits are set. Budgets and alerts are part of Storage's settings."
REQUESTS = ("write_requests", "read_requests", "list_requests", "background_requests")


def page(ctx: Context, period: Period, compare: Compare | None) -> dict[str, Any]:
    found = Page(ctx, "costs", dataset="costs", period=period, compare=compare)
    found.add("estimates", lambda: _estimates(ctx, found))
    found.add("accounts", lambda: _accounts(ctx))
    found.add("usage", lambda: _usage(found))
    found.add("limits", lambda: _limits(ctx))
    return found.out()


def _locations(ctx: Context) -> list[StorageLocation]:
    stmt = (
        select(StorageLocation).options(joinedload(StorageLocation.provider)).order_by(StorageLocation.name)
    )
    return list(ctx.db.scalars(stmt))


def _estimates(ctx: Context, page: Page) -> dict[str, Any]:
    """One block per currency: amounts in different ones can't be added up."""
    from sonara.services.storage import costs

    currencies = sorted({c for loc in _locations(ctx) if (c := currency_of(loc)) is not None})
    if not currencies:
        raise Nothing(NO_PRICES)
    blocks = []
    for currency in currencies:
        asked: dict[str, Any] = {"filters": {"field": "currency", "op": "eq", "value": currency}}
        blocks.append({
            "currency": currency,
            "total": page.ask("costs", ["cost"], compare=True, **asked),
            "over_time": page.ask("costs", ["cost"], [page.grain], **asked),
            "by_category": page.ask("costs", ["cost"], ["category"], **asked),
            "by_provider": page.ask("costs", ["cost"], ["provider"], **asked),
            "by_location": page.ask("costs", ["cost"], ["location"], other=True, **asked),
        })  # fmt: skip
    return {"notice": costs.ESTIMATE_NOTICE, "currencies": blocks}


def _accounts(ctx: Context) -> list[dict[str, Any]]:
    """Each provider's current billing period."""
    from sonara.services.storage import cloud_usage, flavors

    out = []
    for p in cloud_usage.provider_accounts(ctx.db):
        kind = flavors.get(p["kind"], p["flavor"])
        out.append({
            "id": p["id"], "name": p["name"], "backend": kind.label if kind is not None else "Other storage",
            "currency": p["currency"], "prices": p["pricing_source"], "billing_period": p["billing_period"],
            "estimated": p["estimated_to_date"], "projected": p["projected"], "billed": p["billed_current_period"],
            "earlier": p["comparison"],
        })  # fmt: skip
    return out


def _usage(page: Page) -> dict[str, Any] | None:
    """What Sonara asked the providers for: the other half of a bill."""
    metrics = ["uploaded_bytes", "downloaded_bytes", *REQUESTS]
    total = page.ask("costs", metrics, compare=True)
    if not known(total):
        return None
    return {
        "total": total,
        "over_time": page.ask("costs", metrics, [page.grain]),
        "by_provider": page.ask("costs", metrics, ["provider"]),
        "by_location": page.ask("costs", metrics, ["location"], limit=20, other=True),
    }


def _limits(ctx: Context) -> dict[str, Any]:
    found = limits.overview(ctx.db)
    if found is None:
        raise Nothing(NO_LIMITS)
    return found
