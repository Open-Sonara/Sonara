"""Cloud Usage (spec §50.21.14; Phase 34): the sections ``GET /storage/usage`` adds to the per-location usage, and
transfers grouped by dimensions for reports.

Every figure says how it was measured (:data:`MEASUREMENTS`): ``exact`` (counted as it passed through Sonara),
``estimated`` (calculated: direct links, costs, bytes saved), ``reported`` (counted by a gateway) or ``billed``
(entered from a provider's bill). Remaining allowances, active streams and abnormal usage alerts come from the quota
enforcement (``services.storage.quota``, ``streams`` and ``protection``) when this server has it; their sections say
``available: false`` otherwise.
"""

from __future__ import annotations

import importlib
import logging
import uuid
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Device,
    StorageBilledCharge,
    StorageLocation,
    StorageProvider,
    SubsonicCredential,
    User,
)
from sonara.services.storage import metering, pricing

logger = logging.getLogger("sonara.storage.cloud_usage")

MEASUREMENTS = {
    "exact": "Counted by Sonara as the bytes or requests passed through it.",
    "estimated": "Calculated by Sonara, not measured: direct links (Sonara never sees those bytes), costs and savings.",
    "reported": "Counted by the managed gateway and reported to Sonara.",
    "billed": "Entered from the provider's bill.",
}
METRICS = metering.METRICS
DIMENSIONS = (
    "day",
    "provider",
    "location",
    "user",
    "device",
    "media_type",
    "traffic_class",
    "delivery",
    "network",
)


def _measurement(row: dict[str, Any]) -> str:
    if row["delivery"] == "gateway":
        return "reported"
    return "estimated" if row["delivery"] == "direct" else "exact"


def _names(db: Session, rows: list[dict[str, Any]]) -> dict[str, dict[Any, str]]:
    users = {r["user_id"] for r in rows if r["user_id"]}
    devices = {r["device_id"] for r in rows if r["device_id"]}
    return {
        "user": {u.id: u.username for u in db.scalars(select(User).where(User.id.in_(users)))}
        if users
        else {},
        "device": {  # a Subsonic app's traffic is recorded under its credential (Phase 43)
            **{
                c.id: c.name
                for c in db.scalars(select(SubsonicCredential).where(SubsonicCredential.id.in_(devices)))
            },
            **{d.id: d.name for d in db.scalars(select(Device).where(Device.id.in_(devices)))},
        }
        if devices
        else {},
        "location": {loc.id: loc.name for loc in db.scalars(select(StorageLocation))},
        "provider": {p.id: p.name for p in db.scalars(select(StorageProvider))},
    }


def _key(row: dict[str, Any], dim: str, providers: dict[uuid.UUID, uuid.UUID]) -> Any:
    if dim == "day":
        return row["day"].isoformat()
    if dim == "provider":
        return providers.get(row["location_id"]) if row["location_id"] else None
    if dim == "location":
        return row["location_id"]
    if dim in ("user", "device"):
        return row[f"{dim}_id"]
    return row[dim]


def _group(rows: list[dict[str, Any]], dims: list[str], providers: dict[uuid.UUID, uuid.UUID],
           names: dict[str, dict[Any, str]]) -> list[dict[str, Any]]:  # fmt: skip
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        key = tuple(_key(row, d, providers) for d in dims)
        entry = groups.setdefault(key, {**dict.fromkeys(METRICS, 0), "measurements": set()})
        for metric in METRICS:
            entry[metric] += int(row[metric])
        entry["measurements"].add(_measurement(row))
    out = []
    for key, entry in groups.items():
        keys: dict[str, Any] = {}
        labels: dict[str, Any] = {}
        for dim, value in zip(dims, key, strict=True):
            keys[dim] = str(value) if isinstance(value, uuid.UUID) else value
            labels[dim] = names.get(dim, {}).get(value) if dim in names else value
            if dim in names and value is not None and labels[dim] is None:
                labels[dim] = "Deleted" if dim in ("user", "device") else str(value)
        out.append({"keys": keys, "labels": labels, **{m: entry[m] for m in METRICS},
                    "measurement": "mixed" if len(entry["measurements"]) > 1
                    else next(iter(entry["measurements"]), "exact")})  # fmt: skip
    out.sort(key=lambda e: -(e["exact_bytes"] + e["estimated_bytes"]))
    return out


def _provider_map(db: Session) -> dict[uuid.UUID, uuid.UUID]:
    return {row[0]: row[1] for row in db.execute(select(StorageLocation.id, StorageLocation.provider_id))}


def group_transfers(db: Session, *, since: date, until: date, dimensions: Iterable[str],
                    location_id: uuid.UUID | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """Transfers from ``since`` to ``until`` grouped by ``dimensions`` (any of :data:`DIMENSIONS`), largest first."""
    rows = [
        r for r in metering.rows(db, since, until) if location_id is None or r["location_id"] == location_id
    ]
    return _group(rows, list(dimensions), _provider_map(db), _names(db, rows))


def _optional(module: str, name: str) -> Callable[..., Any] | None:
    """A function another part of Sonara provides when this server has it (the quota enforcement)."""
    try:
        found = getattr(importlib.import_module(module), name, None)
    except ImportError:
        return None
    return found if callable(found) else None


def _allowances(db: Session) -> dict[str, Any]:
    """Every transfer allowance with what it has left this period (the quota enforcement's ``remaining``)."""
    remaining = _optional("sonara.services.storage.quota", "remaining")
    if remaining is None:
        return {"available": False, "items": []}
    try:
        result = dict(remaining(db, period="all") or {})
    except Exception:
        logger.warning("remaining allowances unavailable", exc_info=True)
        return {"available": False, "items": []}

    def text(value: Any) -> Any:
        return (
            value.isoformat() if hasattr(value, "isoformat") else (str(value) if value is not None else None)
        )

    items = [
        {
            "scope": i.get("scope"),
            "id": text(i.get("allowance_id")),
            "name": i.get("name") or "Allowance",
            "period": i.get("period"),
            "resets_at": text(i.get("resets_at")),
            "limit_bytes": i.get("limit_bytes"),
            "used_bytes": i.get("used_bytes"),
            "remaining_bytes": i.get("remaining_bytes"),
            "exhausted": bool(i.get("exhausted")),
        }
        for i in result.get("items") or []
        if isinstance(i, dict)
    ]
    return {"available": True, "items": items, "note": result.get("estimated_note")}


def _active_streams() -> dict[str, Any]:
    active = _optional("sonara.services.storage.streams", "active_streams")
    if active is None:
        return {"available": False, "total": None, "remote": None}
    try:
        return {"available": True, "total": int(active()), "remote": int(active(remote_only=True))}
    except Exception:
        logger.warning("active streams unavailable", exc_info=True)
        return {"available": False, "total": None, "remote": None}


def _abnormal(db: Session) -> dict[str, Any]:
    recent = _optional("sonara.services.storage.protection", "recent_alerts")
    if recent is None:
        return {"available": False, "items": []}
    try:
        return {"available": True, "items": list(recent(db, limit=20))}
    except Exception:
        logger.warning("abnormal usage alerts unavailable", exc_info=True)
        return {"available": False, "items": []}


def _sum_breakdowns(breakdowns: Iterable[dict[str, float] | None]) -> dict[str, float]:
    out = dict.fromkeys(pricing.CATEGORIES, 0.0)
    for b in breakdowns:
        for k, v in (b or {}).items():
            out[k] = round(out.get(k, 0.0) + v, 6)
    return out


def charge_json(charge: StorageBilledCharge) -> dict[str, Any]:
    return {"id": str(charge.id), "provider_id": str(charge.provider_id),
            "period_start": charge.period_start.isoformat(),
            "period_end": (charge.period_end - timedelta(days=1)).isoformat(),
            "amount": float(charge.amount), "currency": charge.currency, "note": charge.note,
            "created_at": charge.created_at.isoformat() if charge.created_at else None, "measurement": "billed"}  # fmt: skip


def _providers(db: Session, locations: list[StorageLocation], items: list[dict[str, Any]], *, loaded: Any,
               to_date: Any) -> list[dict[str, Any]]:  # fmt: skip
    from sonara.services.storage import costs

    today = utcnow().date()
    by_provider: dict[uuid.UUID, list[StorageLocation]] = {}
    for loc in locations:
        by_provider.setdefault(loc.provider_id, []).append(loc)
    item_by_id = {i["location"]["id"]: i for i in items}
    out = []
    for provider_id, locs in by_provider.items():
        provider = db.get(StorageProvider, provider_id)
        if provider is None:
            continue
        profile = pricing.clean(provider.pricing)
        priced_locs = [loc for loc in locs if item_by_id[str(loc.id)]["month_to_date_estimate"] is not None]
        if provider.kind == "local" and not priced_locs:
            continue
        period = metering.billing_period(db, provider_id=provider_id, today=today)
        to_date_total = (round(sum(costs.period_total(db, to_date, loc, today=today)[0] or 0.0 for loc in priced_locs), 6)
                         if priced_locs else None)  # fmt: skip
        in_range = [loaded.estimates()[loc.id] for loc in locs]
        charges = list(db.scalars(select(StorageBilledCharge).where(StorageBilledCharge.provider_id == provider_id)
                                  .order_by(StorageBilledCharge.period_start.desc()).limit(24)))  # fmt: skip
        comparison = []
        for start, end in sorted({(c.period_start, c.period_end) for c in charges}, reverse=True)[:6]:
            billed = round(
                sum(float(c.amount) for c in charges if (c.period_start, c.period_end) == (start, end)), 4
            )
            past = costs.Usage(db, locs, since=start, until=min(end - timedelta(days=1), today)).estimates()
            estimated = (
                round(sum(c.total or 0.0 for c in past.values() if c.priced), 6) if priced_locs else None
            )
            comparison.append({"period_start": start.isoformat(), "period_end": (end - timedelta(days=1)).isoformat(),
                               "estimated": estimated, "billed": billed,
                               "currency": next((c.currency for c in charges if c.period_start == start), None)})  # fmt: skip
        current_billed = [c for c in charges if c.period_start == period[0]]
        out.append({
            "id": str(provider.id), "name": provider.name, "kind": provider.kind, "flavor": provider.flavor,
            "currency": profile.get("currency") or next((item_by_id[str(loc.id)]["currency"] for loc in priced_locs
                                                         if item_by_id[str(loc.id)]["currency"]), None),
            "pricing_source": profile.get("source", "manual") if pricing.priced(profile) else None,
            "preset": profile.get("preset"), "preset_as_of": profile.get("preset_as_of"),
            "locations": [str(loc.id) for loc in locs],
            "billing_period": {"start": period[0].isoformat(), "end": (period[1] - timedelta(days=1)).isoformat()},
            "estimated_to_date": to_date_total,
            "projected": pricing.projected(to_date_total, period[0], period[1], today),
            "estimated_in_range": round(sum(c.total or 0.0 for c in in_range if c.priced), 6) if priced_locs else None,
            "breakdown": _sum_breakdowns(c.breakdown for c in in_range if c.priced) if priced_locs else None,
            "billed_current_period": round(sum(float(c.amount) for c in current_billed), 4) if current_billed else None,
            "billed": [charge_json(c) for c in charges[:12]], "comparison": comparison,
        })  # fmt: skip
    return out


def provider_accounts(db: Session) -> list[dict[str, Any]]:
    """Each provider's current billing period, as in ``sections()["providers"]`` (estimated so far, projected, billed and
    earlier periods side by side), without reading single transfers (Phase 43, Insights' Costs page)."""
    from sonara.services.storage import costs

    today = utcnow().date()
    locations = list(
        db.scalars(select(StorageLocation).order_by(StorageLocation.priority, StorageLocation.name))
    )
    to_date = costs.to_date_usage(db, locations, today=today)
    items = [{"location": {"id": str(loc.id)}, "currency": costs.effective_pricing(db, loc).get("currency"),
              "month_to_date_estimate": costs.period_total(db, to_date, loc, today=today)[0]} for loc in locations]  # fmt: skip
    return _providers(db, locations, items, loaded=to_date, to_date=to_date)


def sections(db: Session, locations: list[StorageLocation], items: list[dict[str, Any]], *, since: date, until: date,
             location_id: uuid.UUID | None, loaded: Any, to_date: Any) -> dict[str, Any]:  # fmt: skip
    """The Cloud Usage sections of a usage report."""
    from sonara.services.storage import budgets

    rows = [
        r for r in metering.rows(db, since, until) if location_id is None or r["location_id"] == location_id
    ]
    providers = _provider_map(db)
    names = _names(db, rows)
    totals = {m: sum(int(r[m]) for r in rows) for m in METRICS}
    cloud = [r for r in rows if r["delivery"] in metering.CLOUD_DELIVERIES]
    cached = sum(int(r["exact_bytes"]) for r in rows if r["delivery"] == "cached")
    daily = {d["keys"]["day"]: d for d in _group(rows, ["day"], providers, names)}
    series = []
    day = since
    while day <= until:
        entry = daily.get(day.isoformat())
        series.append({"day": day.isoformat(), "exact_bytes": entry["exact_bytes"] if entry else 0,
                       "estimated_bytes": entry["estimated_bytes"] if entry else 0})  # fmt: skip
        day += timedelta(days=1)
    counters = [i["totals"] for i in items]
    hits = sum(int(t["cache_hits"]) for t in counters)
    misses = sum(int(t["cache_misses"]) for t in counters)
    writes = sum(
        max(0, int(t["requests_class_a"]) - int(t["requests_list"]) - int(t["requests_restore"]))
        for t in counters
    )
    enforcement = []
    for loc in locations:
        caps = metering.capabilities(db, loc)
        enforcement.append({"location_id": str(loc.id), "name": loc.name,
                            "provider": loc.provider.name if loc.provider else None,
                            "kind": loc.provider.kind if loc.provider else None,
                            "mode": caps["mode"], "effective": caps["effective"], "capabilities": caps})  # fmt: skip
    return {
        "measurements": MEASUREMENTS,
        "transfer": {
            "totals": {**totals, "measurement": "mixed"},
            "cloud": {"exact_bytes": sum(int(r["exact_bytes"]) for r in cloud),
                      "estimated_bytes": sum(int(r["estimated_bytes"]) for r in cloud)},
            "by_provider": _group(rows, ["provider"], providers, names),
            "by_location": _group(rows, ["location"], providers, names),
            "by_user": _group(rows, ["user"], providers, names),
            "by_device": _group(rows, ["device"], providers, names),
            "by_media_type": _group(rows, ["media_type"], providers, names),
            "by_delivery": _group(rows, ["delivery"], providers, names),
            "by_network": _group(rows, ["network"], providers, names),
            "by_traffic_class": _group(rows, ["traffic_class"], providers, names),
            "daily": series,
        },
        "cache": {"hits": hits, "misses": misses, "hit_ratio": round(hits / (hits + misses), 4) if hits + misses else None,
                  "served_bytes": cached, "estimated_bytes_saved": cached,
                  "measurement": {"hits": "exact", "served_bytes": "exact", "estimated_bytes_saved": "estimated"}},
        "operations": {"write": writes, "list": sum(int(t["requests_list"]) for t in counters),
                       "read": sum(int(t["requests_class_b"]) for t in counters),
                       "restore": sum(int(t["requests_restore"]) for t in counters),
                       "background": sum(int(t["requests_background"]) for t in counters),
                       "signed_links": totals["presigns"], "measurement": "exact"},
        "replication": {"replication_bytes": sum(int(t["replication_bytes"]) for t in counters),
                        "migration_bytes": sum(int(t["migration_bytes"]) for t in counters), "measurement": "exact"},
        "providers": _providers(db, locations, items, loaded=loaded, to_date=to_date),
        "budget": budgets.overview(db),
        "allowances": _allowances(db),
        "active_streams": _active_streams(),
        "abnormal": _abnormal(db),
        "enforcement": enforcement,
    }  # fmt: skip
