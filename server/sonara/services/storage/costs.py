"""Storage usage, estimated costs, warning thresholds, restrictions on background work, and storage reports (spec
§50.13, contract §13).

Estimates, never bills
    Everything here is computed from Sonara's own counters (requests and bytes counted by every adapter call,
    ``storage_usage_records`` plus today's unflushed Redis counters) and the prices an administrator entered on each
    location (``pricing``). It is always labelled estimated: Sonara never reads a provider's billing data.

    A day's estimate, with GB = 1024³ bytes::

        stored GB * per_gb_month / days in that month        (a GB-day of stored data)
      + downloaded GB * per_gb_egress + uploaded GB * per_gb_ingress
      + class A requests / 1000 * per_1k_class_a + class B requests / 1000 * per_1k_class_b

    Stored bytes come from usage refreshes (``storage.usage_refresh``, daily); a day without a snapshot uses the last
    one before it, and days before the first snapshot have no stored-data part. ``minimum_storage_days`` is shown as a
    note: early deletions aren't charged in the estimate. The month projection is month-to-date ÷ days so far * days
    in the month.

Thresholds and restrictions (``storage.costs``, hourly)
    ``thresholds.monthly_cost_warning`` (the month-to-date estimate) and ``thresholds.daily_egress_gb_limit``
    (downloaded today) notify administrators once per crossing (per month, per day). With
    ``thresholds.restrict_background`` the location is also marked ``background_restricted`` with a reason, and lifted
    when it's back under the limit, on a new day (traffic) or a new month (cost).

    **Background restriction semantics**: prefetching, replication, migration, integrity sampling and downloads for
    analysis (fingerprints, recognition, waveforms) on a restricted location pause; playback never does. Code that
    starts such work checks :func:`background_allowed`. ``media.local_file`` does for its background purposes.

Reports
    :func:`create_report` writes ``data_dir/exports/storage-reports/<id>.json`` and ``.csv`` (locations, usage over 30
    days, estimated costs, health, cache and job summaries; never a credential). ``id`` is a random token; reports
    older than :data:`REPORT_RETENTION_DAYS` are removed when a new one is made.
"""

from __future__ import annotations

import calendar
import csv
import io
import json
import logging
import os
import re
import secrets
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import NotFound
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
    User,
)
from sonara.services import audit
from sonara.services.storage import health, usage

logger = logging.getLogger("sonara.storage.costs")

GB = 1024**3
COUNTERS = usage.FIELDS  # uploaded_bytes, downloaded_bytes, requests_class_a, requests_class_b, cache_hits, …
PRICE_KEYS = ("per_gb_month", "per_gb_egress", "per_gb_ingress", "per_1k_class_a", "per_1k_class_b")
REPORT_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
REPORT_RETENTION_DAYS = 30
ESTIMATE_NOTICE = ("Estimated from Sonara's own request and byte counts and the prices entered for each location. "
                   "It isn't the provider's bill.")  # fmt: skip


# --- estimates ----------------------------------------------------------------------------------------------------


def priced(pricing: dict[str, Any] | None) -> bool:
    """Whether a location has any price to estimate with."""
    return any(isinstance((pricing or {}).get(k), int | float) for k in PRICE_KEYS)


def _price(pricing: dict[str, Any], key: str) -> float:
    value = pricing.get(key)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def day_cost(
    pricing: dict[str, Any] | None, day: date, values: dict[str, Any], stored_bytes: int | None
) -> float | None:
    """The estimated cost of one day of a location (None without prices)."""
    if not priced(pricing):
        return None
    p = dict(pricing or {})
    days_in_month = calendar.monthrange(day.year, day.month)[1]
    cost = (stored_bytes or 0) / GB * _price(p, "per_gb_month") / days_in_month
    cost += int(values.get("downloaded_bytes") or 0) / GB * _price(p, "per_gb_egress")
    cost += int(values.get("uploaded_bytes") or 0) / GB * _price(p, "per_gb_ingress")
    cost += int(values.get("requests_class_a") or 0) / 1000 * _price(p, "per_1k_class_a")
    cost += int(values.get("requests_class_b") or 0) / 1000 * _price(p, "per_1k_class_b")
    return round(cost, 6)


def projected(month_to_date: float | None, today: date) -> float | None:
    """The month's projection from the month-to-date estimate (days so far, today included)."""
    if month_to_date is None:
        return None
    return round(month_to_date / today.day * calendar.monthrange(today.year, today.month)[1], 6)


def _records(db: Session, location_id: uuid.UUID, since: date) -> dict[date, StorageUsageRecord]:
    rows = db.scalars(select(StorageUsageRecord).where(StorageUsageRecord.location_id == location_id,
                                                       StorageUsageRecord.day >= since))  # fmt: skip
    return {r.day: r for r in rows}


def _stored_before(db: Session, location_id: uuid.UUID, day: date) -> int | None:
    """The last stored-bytes snapshot before ``day`` (carried forward into days without one)."""
    value = db.scalar(select(StorageUsageRecord.stored_bytes)
                      .where(StorageUsageRecord.location_id == location_id, StorageUsageRecord.day < day,
                             StorageUsageRecord.stored_bytes.is_not(None))
                      .order_by(StorageUsageRecord.day.desc()).limit(1))  # fmt: skip
    return int(value) if value is not None else None


def daily(db: Session, location: StorageLocation, *, since: date, until: date) -> list[dict[str, Any]]:
    """One entry per day from ``since`` to ``until`` (inclusive): the counters (today's and yesterday's unflushed
    Redis counts added), the stored bytes (carried forward) and the day's estimated cost."""
    records = _records(db, location.id, since)
    today = utcnow().date()
    stored = _stored_before(db, location.id, since)
    out = []
    day = since
    while day <= until:
        row = records.get(day)
        values = {name: int(getattr(row, name) or 0) if row is not None else 0 for name in COUNTERS}
        if day >= today - timedelta(days=1):
            for name, amount in usage.pending(location.id, day).items():
                values[name] = values.get(name, 0) + int(amount)
        if row is not None and row.stored_bytes is not None:
            stored = int(row.stored_bytes)
        out.append({"day": day.isoformat(), "stored_bytes": stored, **values,
                    "estimated_cost": day_cost(location.pricing, day, values, stored)})  # fmt: skip
        day += timedelta(days=1)
    return out


def _sum_costs(days: list[dict[str, Any]]) -> float | None:
    costs = [d["estimated_cost"] for d in days if d["estimated_cost"] is not None]
    return round(sum(costs), 6) if costs else None


def month_to_date(db: Session, location: StorageLocation, *, today: date | None = None) -> float | None:
    """The estimated cost of the current month so far (None without prices)."""
    if not priced(location.pricing):
        return None
    today = today or utcnow().date()
    return _sum_costs(daily(db, location, since=today.replace(day=1), until=today))


def downloaded_today(db: Session, location: StorageLocation) -> int:
    today = utcnow().date()
    row = db.scalar(select(StorageUsageRecord.downloaded_bytes).where(StorageUsageRecord.location_id == location.id,
                                                                      StorageUsageRecord.day == today))  # fmt: skip
    return int(row or 0) + int(usage.pending(location.id, today).get("downloaded_bytes", 0))


def _notes(location: StorageLocation) -> list[str]:
    notes = []
    days = (location.pricing or {}).get("minimum_storage_days")
    if isinstance(days, int) and days > 0:
        notes.append(f"The provider charges at least {days} days of storage for every object; files deleted sooner "
                     "cost more than this estimate shows.")  # fmt: skip
    if not priced(location.pricing):
        notes.append("No prices are set for this location, so there's no cost estimate.")
    return notes


def location_usage(db: Session, location: StorageLocation, *, days: int = 30) -> dict[str, Any]:
    today = utcnow().date()
    entries = daily(db, location, since=today - timedelta(days=max(1, days) - 1), until=today)
    totals: dict[str, Any] = {name: sum(int(d[name]) for d in entries) for name in COUNTERS}
    totals["stored_bytes"] = entries[-1]["stored_bytes"] if entries else None
    totals["estimated_cost"] = _sum_costs(entries)
    mtd = month_to_date(db, location, today=today)
    return {
        "location": {"id": str(location.id), "name": location.name, "tier": location.tier},
        "currency": (location.pricing or {}).get("currency"),
        "days": entries, "totals": totals,
        "month_to_date_estimate": mtd, "projected_month_estimate": projected(mtd, today),
        "thresholds": dict(location.thresholds or {}),
        "background_restricted": location.background_restricted, "restricted_reason": location.restricted_reason,
        "notes": _notes(location),
    }  # fmt: skip


def hit_ratio(hits: int, misses: int) -> float | None:
    total = hits + misses
    return round(hits / total, 4) if total else None


def usage_report(db: Session, *, days: int = 30, location_id: uuid.UUID | None = None) -> dict[str, Any]:
    """``GET /storage/usage`` (contract §13): every location (or one), always ``estimated: true``."""
    stmt = select(StorageLocation).order_by(StorageLocation.priority, StorageLocation.name)
    if location_id is not None:
        stmt = stmt.where(StorageLocation.id == location_id)
    locations = list(db.scalars(stmt))
    if location_id is not None and not locations:
        raise NotFound("Storage location not found.")
    items = [location_usage(db, loc, days=days) for loc in locations]
    # one currency at the top when every priced location uses the same one
    currencies = {(loc.pricing or {}).get("currency") for loc in locations if priced(loc.pricing)}
    currencies.discard(None)
    hits = sum(int(i["totals"]["cache_hits"]) for i in items)
    misses = sum(int(i["totals"]["cache_misses"]) for i in items)
    return {"currency": currencies.pop() if len(currencies) == 1 else None, "estimated": True, "days": days,
            "notice": ESTIMATE_NOTICE, "locations": items, "cache_hit_ratio": hit_ratio(hits, misses)}  # fmt: skip


# --- thresholds and background restrictions -----------------------------------------------------------------------


def background_allowed(db: Session, location: StorageLocation) -> bool:
    """Whether background work (prefetch, replication, migration, integrity sampling, downloads for analysis) may use
    ``location`` now. Playback never asks: it's never restricted. Phase 34: also paused while an exhausted
    allowance with the ``pause_background`` action covers the location (until its period ends)."""
    from sonara.services.storage import quota

    return not location.background_restricted and not quota.background_paused(db, location)


def _once(key: str, ttl_s: int) -> bool:
    """True the first time ``key`` is claimed in its period (notifications once per crossing)."""
    try:
        return bool(get_redis().set(key, "1", nx=True, ex=ttl_s))
    except Exception:
        logger.debug("redis unavailable for storage cost notifications", exc_info=True)
        return False


def _money(amount: float, currency: str | None) -> str:
    return f"{amount:,.2f} {currency}" if currency else f"{amount:,.2f}"


def check_location(db: Session, location: StorageLocation) -> dict[str, Any]:
    """Check one location's thresholds now: notify on a crossing, set or lift the background restriction."""
    from sonara.services import notifications

    thresholds = dict(location.thresholds or {})
    warning, limit_gb = thresholds.get("monthly_cost_warning"), thresholds.get("daily_egress_gb_limit")
    restrict = thresholds.get("restrict_background") is True
    today = utcnow().date()
    currency = (location.pricing or {}).get("currency")
    mtd = month_to_date(db, location, today=today) if isinstance(warning, int | float) else None
    egress = downloaded_today(db, location) if isinstance(limit_gb, int | float) else 0
    over_cost = mtd is not None and isinstance(warning, int | float) and mtd >= float(warning)
    over_egress = isinstance(limit_gb, int | float) and egress >= float(limit_gb) * GB
    reasons = []
    if over_cost and mtd is not None and isinstance(warning, int | float):
        reasons.append(f"the estimated cost this month reached {_money(mtd, currency)} (warning at "
                       f"{_money(float(warning), currency)})")  # fmt: skip
        if _once(f"storage:costs:{location.id}:cost:{today:%Y-%m}", 40 * 86400):
            notifications.notify_permission(
                db, "storage.manage", "system", f"Storage location “{location.name}”: estimated cost warning",
                f"The estimated cost of “{location.name}” this month reached {_money(mtd, currency)}, over the "
                f"warning of {_money(float(warning), currency)}. "
                + ("Background work on it is paused until the month ends or the warning is raised. "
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
                + "Playback isn't limited.",
                data={"location_id": str(location.id), "kind": "storage_egress"},
                group_key=f"storage-costs:{location.id}")  # fmt: skip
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
    """``storage.costs`` (hourly): every location with thresholds, or with a restriction to lift."""
    from sonara.db.session import session_scope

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
    return counts


# --- reports ------------------------------------------------------------------------------------------------------


def reports_dir() -> Path:
    return get_settings().data_dir / "exports" / "storage-reports"


def report_path(report_id: str, fmt: str) -> Path:
    """The file of a report (``fmt``: json or csv). Raises :class:`NotFound` for anything that isn't one."""
    if fmt not in ("json", "csv") or not REPORT_ID.fullmatch(report_id or ""):
        raise NotFound("Report not found.")
    path = safe_join(reports_dir(), f"{report_id}.{fmt}")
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
            "pricing": dict(location.pricing or {}), "thresholds": dict(location.thresholds or {}),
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


CSV_COLUMNS = ("location", "location_id", "day", "stored_bytes", *COUNTERS, "estimated_cost", "currency")


def create_report(db: Session, *, actor: User | None, days: int = 30) -> dict[str, Any]:
    """Write a storage report as JSON and CSV; returns ``{id, url, csv_url, created_at}``."""
    now = utcnow()
    since = now - timedelta(days=30)
    report_id = secrets.token_urlsafe(18)
    locations = list(
        db.scalars(select(StorageLocation).order_by(StorageLocation.priority, StorageLocation.name))
    )
    report = usage_report(db, days=days)
    data = {
        "id": report_id, "generated_at": now.isoformat(), "estimated": True, "notice": ESTIMATE_NOTICE, "days": days,
        "locations": [{**_location_summary(db, loc), "health": _health_summary(db, loc, since)} for loc in locations],
        "usage": report, "cache": {**_cache_summary(db), "hit_ratio": report["cache_hit_ratio"]},
        "jobs": _jobs_summary(db, since),
    }  # fmt: skip
    rows = io.StringIO()
    writer = csv.writer(rows)
    writer.writerow(CSV_COLUMNS)
    for item in report["locations"]:
        for day in item["days"]:
            writer.writerow([item["location"]["name"], item["location"]["id"], day["day"], day["stored_bytes"],
                             *(day[name] for name in COUNTERS), day["estimated_cost"], item["currency"] or ""])  # fmt: skip
    directory = reports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    _prune_reports(directory)
    _write(
        safe_join(directory, f"{report_id}.json"),
        json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"),
    )
    _write(safe_join(directory, f"{report_id}.csv"), rows.getvalue().encode("utf-8"))
    audit.record(db, "storage.report.create", actor=actor, target_type="storage_report", target_id=None,
                 details={"report_id": report_id, "locations": len(locations), "days": days})  # fmt: skip
    url = f"/api/v1/storage/reports/{report_id}"
    return {"id": report_id, "url": url, "csv_url": f"{url}?format=csv", "created_at": now}
