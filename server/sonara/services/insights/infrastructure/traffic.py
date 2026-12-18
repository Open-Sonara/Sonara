"""The dataset ``traffic``: what this server and its storage providers sent to people's players (spec §58.26), from
``transfer_usage_records`` through :mod:`sonara.services.storage.metering`, with the counts of today that aren't written yet.

Counted and estimated bytes stay apart. What goes through Sonara, its cache or the managed gateway is counted; a signed link
leads straight to the provider, so Sonara only knows what the link was for. Whether a CDN in front of a provider answered it from its
own cache can't be seen from here either.

This is traffic to listeners. What Sonara itself exchanges with providers (uploads, replication, Vault) is in ``costs`` and
on the storage pages, and the two are never added together."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from sqlalchemy import func, select

from sonara.models import TransferUsageRecord
from sonara.services.insights.infrastructure.cells import (
    DAY_WEEK_MONTH,
    UTC_DAYS,
    Cell,
    Cells,
    Found,
    Sums,
    rate,
    rows_in,
    text_id,
    total,
)
from sonara.services.insights.infrastructure.names import Places, labels_for
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Coverage, Dimension, Label, Metric, Plan, register

__all__ = ["DELIVERIES", "MEDIA", "NETWORKS", "PURPOSES", "Traffic"]

MEDIA = (
    ("audio", "Music"),
    ("video", "Music videos"),
    ("artwork", "Covers and images"),
    ("other", "Other files"),
)
PURPOSES = (("interactive", "Playing now"), ("prefetch", "Loaded ahead"), ("offline", "Saved for offline"),
            ("sync", "Sync"), ("background", "In the background"))  # fmt: skip
DELIVERIES = (
    ("local", "From this server's folders"),
    ("cached", "From this server's cache"),
    ("transcoded", "Converted by this server"),
    ("proxied", "From a provider, through Sonara"),
    ("direct", "Straight from a provider"),
    ("gateway", "Through the managed gateway"),
)
NETWORKS = (("local", "Home network"), ("remote", "Remote"))
COLUMNS = {"location": "location_id", "provider": "location_id", "backend": "location_id", "person": "user_id", "device": "device_id",
           "media": "media_type", "purpose": "traffic_class", "delivery": "delivery", "network": "network"}  # fmt: skip
_SHARES = {"cached_share": "delivery", "direct_share": "delivery", "converted_share": "delivery",
           "remote_share": "network"}  # fmt: skip


class Traffic(Cells):
    key = "traffic"
    label = "Traffic"
    description = (
        "What was sent to people's players: bytes and requests, by storage, way, network and person. "
        f"{UTC_DAYS}"
    )
    permission = "storage.manage"
    scope = "administrative"
    metrics = (
        Metric("bytes", "Data sent", "bytes", description="Counted and estimated bytes together."),
        Metric("counted_bytes", "Counted", "bytes", description="Bytes Sonara or its gateway counted as they were sent."),
        Metric("estimated_bytes", "Estimated", "bytes", basis="estimated",
               description="What signed links were handed out for. Sonara never sees those bytes."),
        Metric("requests", "Requests", description="Stream requests that Sonara or its gateway answered."),
        Metric("links", "Signed links", description="Links handed out that lead straight to a provider."),
        Metric("cached_share", "Served from the cache", "percent", additive=False,
               description="Part of the data that came from this server's copies of remote files."),
        Metric("direct_share", "Straight from a provider", "percent", additive=False, basis="estimated",
               description="Part of the data that didn't pass through Sonara."),
        Metric("converted_share", "Converted", "percent", additive=False,
               description="Part of the data that this server converted to another format or quality."),
        Metric("remote_share", "Remote", "percent", additive=False,
               description="Part of the data that left the home network, of what is known about it."),
    )  # fmt: skip
    dimensions = (
        *DAY_WEEK_MONTH,
        Dimension("location", "Storage location", "entity", entity="storage_location"),
        Dimension("provider", "Storage provider", "entity", entity="storage_provider"),
        Dimension("backend", "Kind of storage"),
        Dimension("person", "Person", "entity", entity="account", subject="person"),
        Dimension("device", "Device", "entity", entity="listener_device", subject="person",
                  description="By kind and whose it is, not by the name they gave it."),
        Dimension("media", "Kind of file", "choice", values=MEDIA),
        Dimension("purpose", "Purpose", "choice", values=PURPOSES),
        Dimension("delivery", "Way", "choice", values=DELIVERIES),
        Dimension("network", "Network", "choice", values=NETWORKS,
                  description="Not known when a proxy in front of Sonara doesn't say where a request came from."),
    )  # fmt: skip
    measures = {
        "bytes": total("counted", "estimated"),
        "counted_bytes": total("counted"),
        "estimated_bytes": total("estimated"),
        "requests": total("requests"),
        "links": total("links"),
        "cached_share": rate("cached", "not_cached"),
        "direct_share": rate("direct", "not_direct"),
        "converted_share": rate("converted", "not_converted"),
        "remote_share": rate("remote", "home"),
    }

    def first_day(self, ctx: Context) -> date | None:
        return first_day(ctx)

    def estimate(self, ctx: Context, plan: Plan) -> int:
        days = self.known(ctx, plan.span)
        if days is None:
            return 0
        first = self.first_day(ctx) or days[0]
        share = ((days[1] - days[0]).days + 1) / max(1, (self.recorded_until(ctx) - first).days + 1)
        return round(rows_in(ctx.db, TransferUsageRecord.__tablename__) * share)

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        from sonara.services.storage import metering

        extra = {_SHARES[m] for m in plan.metrics if m in _SHARES}
        columns = list(dict.fromkeys(["day", *(COLUMNS[k] for k in (*keys, *sorted(extra), "delivery"))]))
        rows = metering.grouped(ctx.db, since, until, columns)
        places = Places(ctx.db) if {"location", "provider", "backend"} & set(keys) else None
        cells = []
        for row in rows:
            named = {k: text_id(row[COLUMNS[k]]) for k in keys}
            if places is not None:
                named |= places.keys(row["location_id"])
            size = row["exact_bytes"] + row["estimated_bytes"]
            cells.append(Cell(row["day"], named, _sums(row, size)))
        labels = places.labels() if places is not None else {}
        return Found(cells, labels=labels | self._labels(ctx, keys, cells))

    def covered(self, plan: Plan, sums: Sums) -> list[Coverage]:
        counted, sent = sums.get("counted", 0), sums.get("sent", 0)
        known, asked = sums.get("remote", 0) + sums.get("home", 0), "remote_share" in plan.metrics
        out = []
        if sums.get("estimated"):
            out.append(Coverage("bytes", round(counted), round(sent), "bytes"))
        if known < sent and (asked or "network" in self.needed(plan)):
            out.append(Coverage("network", round(known), round(sent), "bytes"))
        return out

    def _labels(self, ctx: Context, keys: tuple[str, ...], cells: list[Cell]) -> dict[tuple[str, str], Label]:
        found: dict[tuple[str, str], Label] = {}
        for key, kind, gone in (
            ("person", "account", "Deleted account"),
            ("device", "listener_device", "Deleted device"),
        ):
            if key in keys:
                found |= labels_for(ctx, key, kind, {c.keys[key] for c in cells}, gone)
        return found


def _sums(row: Mapping[str, Any], size: int) -> dict[str, float]:
    way, network = row["delivery"], row.get("network")
    out: dict[str, float] = {"counted": row["exact_bytes"], "estimated": row["estimated_bytes"],
                             "requests": row["requests"], "links": row["presigns"], "sent": size}  # fmt: skip
    for name, code in (("cached", "cached"), ("direct", "direct"), ("converted", "transcoded")):
        out[name if way == code else f"not_{name}"] = size
    if network is not None:
        out["remote" if network == "remote" else "home"] = size
    return out


def first_day(ctx: Context) -> date | None:
    """The first day with traffic. (A day without any after it is 0.)"""
    from sonara.core.timeutil import utcnow
    from sonara.services.storage import metering

    stored: date | None = ctx.db.scalar(select(func.min(TransferUsageRecord.day)))
    if stored is not None:
        return stored
    today = utcnow().date()
    return today if metering.pending(today) else None


register(Traffic())
