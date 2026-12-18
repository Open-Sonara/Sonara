"""Vault transfer and cost budgets (owner: policies builder, decisions §3 and §7, spec §55.30): per policy and
destination limits on stored bytes, transfer per month and estimated cost, recorded in ``vault_usage_records``.

**Limits**, checked by :func:`check_object` before each object the engine (upload) or a restore (download) moves:

* the destination's ``quota_bytes``: what Sonara stores there (its objects that aren't deleted) plus the object
  → ``quota_reached``;
* the policy's ``limits.max_storage_bytes``: what the policy's points added (``vault_point_copies.bytes_new`` of
  its points that aren't deleted or failed) → ``quota_reached``;
* ``limits.max_transfer_bytes_month``: the policy's bytes uploaded and downloaded this calendar month (UTC)
  → ``transfer_limit``;
* ``limits.max_cost_month``: the month's estimated cost of the policy's destinations, flat prices from the Storage
  pricing profile of each destination's location (storage at the current stored size for the whole month, uploads,
  downloads and requests at the write price; free allowances and tiers ignored), plus what this object adds →
  ``cost_limit``. Without prices (or when the policy's ``currency`` differs from the prices') there is no estimate
  and the check is skipped. Always an estimate, never a bill.

Reaching a limit opens the ``quota_reached`` alert (subject: the policy, or the destination for its quota) and emits
``vault.backup_quota_reached`` once per month; crossing 80 % of a limit emits ``vault.retention_threshold_reached``
once per month (with how many points retention could remove). The announcements made are kept in the month's usage
row (``notified``).

**Usage rows** are one per (month, policy, destination). The row without a policy holds transfers no policy caused
(restores, garbage collection) and, from the daily snapshot (:func:`snapshot`, a ``vault.maintenance`` step), the
destination's total stored bytes; a policy's row holds its transfers and the bytes its points added. The snapshot
also fills ``estimated_cost`` and ``currency`` and closes ``quota_reached`` alerts that no longer apply.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Numeric, cast, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    StorageLocation,
    VaultDestination,
    VaultObject,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultUsageRecord,
)
from sonara.services.storage import pricing
from sonara.services.vault import alerts, events, maintenance

__all__ = [
    "ESTIMATE_NOTICE",
    "check_object",
    "destination_stored",
    "estimate",
    "month_start",
    "policy_stored",
    "record_transfer",
    "snapshot",
    "usage",
]

ESTIMATE_NOTICE = (
    "Estimated from your provider pricing profile at flat prices; your provider's bill can differ."
)
THRESHOLD = 0.8
REASONS = ("quota_reached", "transfer_limit", "cost_limit")
_DEAD_POINTS = ("deleted", "failed")


def month_start(day: date | datetime | None = None) -> date:
    when = day or utcnow()
    return date(when.year, when.month, 1)


# --- measurements ---------------------------------------------------------------------------------------------------


def destination_stored(db: Session, destination_id: uuid.UUID) -> int:
    """Bytes Sonara keeps on a destination: its objects that aren't deleted (stored size, else plaintext size)."""
    return int(db.scalar(select(func.coalesce(func.sum(func.coalesce(VaultObject.stored_size,
                                                                      VaultObject.plaintext_size)), 0))
                         .where(VaultObject.destination_id == destination_id, VaultObject.state != "deleted")) or 0)  # fmt: skip


def policy_stored(db: Session, policy_id: uuid.UUID, destination_id: uuid.UUID | None = None) -> int:
    """Bytes a policy's points added (``bytes_new`` of their copies), on one destination or all."""
    query = (select(func.coalesce(func.sum(VaultPointCopy.bytes_new), 0))
             .join(VaultRecoveryPoint, VaultRecoveryPoint.id == VaultPointCopy.point_id)
             .where(VaultRecoveryPoint.policy_id == policy_id, VaultRecoveryPoint.status.not_in(_DEAD_POINTS),
                    VaultPointCopy.state != "deleted"))  # fmt: skip
    if destination_id is not None:
        query = query.where(VaultPointCopy.destination_id == destination_id)
    return int(db.scalar(query) or 0)


def _month_rows(db: Session, month: date, *, policy_id: uuid.UUID | None = None,
                destination_id: uuid.UUID | None = None) -> list[VaultUsageRecord]:  # fmt: skip
    query = select(VaultUsageRecord).where(VaultUsageRecord.month == month)
    if policy_id is not None:
        query = query.where(VaultUsageRecord.policy_id == policy_id)
    if destination_id is not None:
        query = query.where(VaultUsageRecord.destination_id == destination_id)
    # the counters change through upserts (record_transfer), not the ORM: always read them fresh
    return list(db.scalars(query.execution_options(populate_existing=True)))


def _prices(db: Session, destination: VaultDestination) -> dict[str, Any] | None:
    if destination.storage_location_id is None:
        return None
    from sonara.services.storage import costs

    location = db.get(StorageLocation, destination.storage_location_id)
    if location is None:
        return None
    prices = costs.effective_pricing(db, location)
    return prices if pricing.priced(prices) else None


def estimate(prices: dict[str, Any], *, stored: int, uploaded: int = 0, downloaded: int = 0,
             requests: int = 0) -> float:  # fmt: skip
    """A month's estimated cost at flat prices: storage at ``stored`` bytes for the month, uploads, downloads and
    requests (priced as writes, the dearer class)."""
    gb = pricing.unit_bytes(prices)
    return round(stored / gb * pricing.unit_price(prices, "storage")
                 + uploaded / gb * pricing.unit_price(prices, "ingress")
                 + downloaded / gb * pricing.unit_price(prices, "egress")
                 + requests * pricing.unit_price(prices, "write"), 6)  # fmt: skip


def _policy_cost(db: Session, policy: VaultPolicy, month: date, *, extra: tuple[uuid.UUID, int, str] | None = None,
                 currency: str | None = None) -> tuple[float, str | None] | None:  # fmt: skip
    """The policy's estimated cost this month (and its currency), with ``extra`` = (destination, bytes, direction)
    added; None when no destination has prices or the currencies don't match."""
    rows = {r.destination_id: r for r in _month_rows(db, month, policy_id=policy.id)}
    ids = list(dict.fromkeys([*(policy.destination_ids or []), *rows]))
    if extra is not None and extra[0] not in ids:
        ids.append(extra[0])
    total, seen_currency, priced_any = 0.0, None, False
    for destination_id in ids:
        destination = db.get(VaultDestination, destination_id)
        prices = _prices(db, destination) if destination is not None else None
        if prices is None:
            continue
        unit_currency = prices.get("currency")
        if currency and unit_currency and str(unit_currency).upper() != currency.upper():
            return None
        seen_currency = seen_currency or unit_currency
        priced_any = True
        row = rows.get(destination_id)
        stored = policy_stored(db, policy.id, destination_id)
        uploaded = row.bytes_uploaded if row else 0
        downloaded = row.bytes_downloaded if row else 0
        if extra is not None and extra[0] == destination_id:
            if extra[2] == "upload":
                stored += extra[1]
                uploaded += extra[1]
            else:
                downloaded += extra[1]
        total += estimate(prices, stored=stored, uploaded=uploaded, downloaded=downloaded,
                          requests=row.requests if row else 0)  # fmt: skip
    return (round(total, 6), seen_currency) if priced_any else None


# --- announcements --------------------------------------------------------------------------------------------------


def _announced(db: Session, month: date, key: str, *, policy_id: uuid.UUID | None,
               destination_id: uuid.UUID | None) -> bool:  # fmt: skip
    query = select(VaultUsageRecord.id).where(VaultUsageRecord.month == month,
                                              VaultUsageRecord.notified.has_key(key))  # fmt: skip
    if policy_id is not None:
        query = query.where(VaultUsageRecord.policy_id == policy_id)
    elif destination_id is not None:
        query = query.where(VaultUsageRecord.destination_id == destination_id)
    return db.scalar(query.limit(1)) is not None


def _mark(
    db: Session, month: date, key: str, *, policy_id: uuid.UUID | None, destination_id: uuid.UUID
) -> None:
    stamp = {key: utcnow().isoformat()}
    base = insert(VaultUsageRecord).values(id=uuid.uuid4(), month=month, policy_id=policy_id,
                                           destination_id=destination_id, notified=stamp)  # fmt: skip
    db.execute(base.on_conflict_do_update(constraint="uq_vault_usage_records_scope",
                                          set_={"notified": VaultUsageRecord.notified.op("||")(base.excluded.notified),
                                                "updated_at": func.now()}))  # fmt: skip


def _removable(db: Session, policy: VaultPolicy | None) -> tuple[int, int]:
    """(points, removable now) for the threshold event."""
    if policy is None:
        return 0, 0
    from sonara.services.vault import retention

    plan = retention.preview(db, policy_id=policy.id)
    return len(plan), sum(1 for p in plan if not p["keep"])


_THRESHOLD_REASONS = {("destination", "quota_reached"): "destination_quota", ("policy", "quota_reached"): "storage",
                      ("policy", "transfer_limit"): "transfer", ("policy", "cost_limit"): "cost"}  # fmt: skip


def _threshold(db: Session, month: date, *, policy: VaultPolicy | None, destination: VaultDestination, reason: str,
               scope: str, limit: float, used: float) -> None:  # fmt: skip
    """Emit ``vault.retention_threshold_reached`` when ``used`` crosses 80 % of ``limit`` (once a month per scope
    and limit)."""
    if limit <= 0 or used < THRESHOLD * limit:
        return
    what = _THRESHOLD_REASONS[(scope, reason)]
    key = f"threshold:{what}"
    scoped_policy = policy.id if policy is not None and scope == "policy" else None
    if _announced(db, month, key, policy_id=scoped_policy, destination_id=destination.id):
        return
    points, removable = _removable(db, policy)
    events.emit(db, "vault.retention_threshold_reached", {
        "policy_id": policy.id if policy else None, "policy_name": policy.name if policy else None,
        "destination_id": destination.id, "points": points, "removable": removable,
        "reason": f"{what}_80_percent"})  # fmt: skip
    _mark(db, month, key, policy_id=scoped_policy, destination_id=destination.id)


_REASON_TEXT = {
    "quota_reached": "its storage limit",
    "transfer_limit": "its monthly transfer limit",
    "cost_limit": "its monthly estimated cost limit",
}


def _reached(db: Session, month: date, *, policy: VaultPolicy | None, destination: VaultDestination, reason: str,
             scope: str, limit: float, used: float) -> None:  # fmt: skip
    """Open the ``quota_reached`` alert and emit ``vault.backup_quota_reached`` (once a month per scope and reason)."""
    if scope == "destination":
        subject: tuple[str, str] = ("destination", str(destination.id))
        message = f"Destination {destination.name} reached its storage quota; backups to it wait."
    else:
        assert policy is not None
        subject = ("policy", str(policy.id))
        message = f"Policy {policy.name} reached {_REASON_TEXT[reason]}; its media backups wait."
    alerts.open_alert(db, "quota_reached", subject, message,
                      details={"reason": reason, "scope": scope, "limit": limit, "used": used,
                               "destination_id": str(destination.id)})  # fmt: skip
    key = f"reached:{scope}:{reason}"
    policy_id = policy.id if policy is not None and scope == "policy" else None
    if _announced(db, month, key, policy_id=policy_id, destination_id=destination.id):
        return
    events.emit(db, "vault.backup_quota_reached", {
        "policy_id": policy.id if policy else None, "policy_name": policy.name if policy else None,
        "destination_id": destination.id, "reason": reason, "limit": limit, "used": used})  # fmt: skip
    _mark(db, month, key, policy_id=policy_id, destination_id=destination.id)


# --- the checks -----------------------------------------------------------------------------------------------------


def _limit_reason(db: Session, *, policy: VaultPolicy | None, destination: VaultDestination, size: int,
                  direction: str, month: date, announce: bool,
                  scopes: tuple[str, ...] = ("destination", "policy")) -> tuple[str, str, float, float] | None:  # fmt: skip
    """(reason, scope, limit, used now) of the first limit the object would pass, else None."""
    checks: list[tuple[str, str, float, float]] = []  # reason, scope, limit, used after the object
    if "policy" not in scopes:
        policy = None
    if "destination" in scopes and direction == "upload" and destination.quota_bytes:
        checks.append(("quota_reached", "destination", float(destination.quota_bytes),
                       float(destination_stored(db, destination.id) + size)))  # fmt: skip
    limits = dict(policy.limits or {}) if policy is not None else {}
    if policy is not None and direction == "upload" and limits.get("max_storage_bytes"):
        checks.append(("quota_reached", "policy", float(limits["max_storage_bytes"]),
                       float(policy_stored(db, policy.id) + size)))  # fmt: skip
    if policy is not None and limits.get("max_transfer_bytes_month"):
        moved = sum(
            r.bytes_uploaded + r.bytes_downloaded for r in _month_rows(db, month, policy_id=policy.id)
        )
        checks.append(
            ("transfer_limit", "policy", float(limits["max_transfer_bytes_month"]), float(moved + size))
        )
    if policy is not None and limits.get("max_cost_month") is not None:
        cost = _policy_cost(db, policy, month, extra=(destination.id, size, direction),
                            currency=limits.get("currency"))  # fmt: skip
        if cost is not None:
            checks.append(("cost_limit", "policy", float(limits["max_cost_month"]), cost[0]))
    for reason, scope, limit, used in checks:
        if used > limit:
            if reason == "cost_limit":
                assert policy is not None
                now = _policy_cost(db, policy, month, currency=limits.get("currency"))
                return reason, scope, limit, now[0] if now else used
            return reason, scope, limit, used - size
        if announce:
            _threshold(db, month, policy=policy, destination=destination, reason=reason, scope=scope, limit=limit,
                       used=used)  # fmt: skip
    return None


def check_object(
    db: Session,
    *,
    policy_id: uuid.UUID | None,
    destination_id: uuid.UUID,
    size: int,
    direction: Literal["upload", "download"],
) -> str | None:
    """Whether moving one object of ``size`` bytes now stays within the budgets: ``None`` when it may, otherwise
    the reason (``quota_reached``, ``transfer_limit``, ``cost_limit``). Callers raise ``store.TransferBlocked`` (or
    ``QuotaReached``) with it so the job waits."""
    if direction not in ("upload", "download"):
        raise ValueError(f"unknown direction {direction!r}")
    destination = db.get(VaultDestination, destination_id)
    if destination is None:
        return None
    policy = db.get(VaultPolicy, policy_id) if policy_id is not None else None
    month = month_start()
    found = _limit_reason(db, policy=policy, destination=destination, size=max(0, int(size)), direction=direction,
                          month=month, announce=True)  # fmt: skip
    if found is None:
        return None
    reason, scope, limit, used = found
    _reached(
        db, month, policy=policy, destination=destination, reason=reason, scope=scope, limit=limit, used=used
    )
    return reason


def record_transfer(
    db: Session,
    *,
    policy_id: uuid.UUID | None,
    destination_id: uuid.UUID,
    uploaded: int = 0,
    downloaded: int = 0,
    requests: int = 0,
) -> None:
    """Add bytes moved and requests made to the current period's ``vault_usage_records`` row (an upsert on
    ``uq_vault_usage_records_scope``)."""
    if not (uploaded or downloaded or requests):
        return
    table = VaultUsageRecord.__table__.c
    base = insert(VaultUsageRecord).values(id=uuid.uuid4(), month=month_start(), policy_id=policy_id,
                                           destination_id=destination_id, bytes_uploaded=max(0, uploaded),
                                           bytes_downloaded=max(0, downloaded), requests=max(0, requests))  # fmt: skip
    db.execute(base.on_conflict_do_update(
        constraint="uq_vault_usage_records_scope",
        set_={"bytes_uploaded": table.bytes_uploaded + base.excluded.bytes_uploaded,
              "bytes_downloaded": table.bytes_downloaded + base.excluded.bytes_downloaded,
              "requests": table.requests + base.excluded.requests, "updated_at": func.now()}))  # fmt: skip


# --- the daily snapshot and the usage report ------------------------------------------------------------------------


def _set_stored(db: Session, month: date, *, policy_id: uuid.UUID | None, destination: VaultDestination,
                stored: int) -> VaultUsageRecord:  # fmt: skip
    table = VaultUsageRecord.__table__.c
    base = insert(VaultUsageRecord).values(id=uuid.uuid4(), month=month, policy_id=policy_id,
                                           destination_id=destination.id, stored_bytes=stored)  # fmt: skip
    row_id = db.execute(base.on_conflict_do_update(constraint="uq_vault_usage_records_scope",
                                                   set_={"stored_bytes": base.excluded.stored_bytes,
                                                         "updated_at": func.now()})
                        .returning(table.id)).scalar_one()  # fmt: skip
    row = db.get(VaultUsageRecord, row_id, populate_existing=True)
    assert row is not None
    prices = _prices(db, destination)
    if prices is not None:
        row.estimated_cost = Decimal(str(estimate(prices, stored=row.stored_bytes, uploaded=row.bytes_uploaded,
                                                  downloaded=row.bytes_downloaded, requests=row.requests)))  # fmt: skip
        row.currency = str(prices.get("currency") or "")[:3].upper() or None
    return row


def snapshot(db: Session) -> dict[str, Any]:
    """The daily stored-bytes snapshot (``vault.maintenance`` step ``usage.snapshot``): per destination and per
    policy on it, with estimated costs; closes ``quota_reached`` alerts whose limits are no longer reached."""
    month = month_start()
    destinations = list(db.scalars(select(VaultDestination)))
    rows = 0
    for destination in destinations:
        _set_stored(db, month, policy_id=None, destination=destination,
                    stored=destination_stored(db, destination.id))  # fmt: skip
        rows += 1
        policy_ids = set(db.scalars(select(VaultRecoveryPoint.policy_id).distinct()
                                    .join(VaultPointCopy, VaultPointCopy.point_id == VaultRecoveryPoint.id)
                                    .where(VaultPointCopy.destination_id == destination.id,
                                           VaultRecoveryPoint.policy_id.is_not(None))))  # fmt: skip
        for policy_id in policy_ids:
            if policy_id is None:
                continue
            _set_stored(db, month, policy_id=policy_id, destination=destination,
                        stored=policy_stored(db, policy_id, destination.id))  # fmt: skip
            rows += 1
    resolved = 0
    for destination in destinations:
        if _limit_reason(db, policy=None, destination=destination, size=0, direction="upload", month=month,
                         announce=False, scopes=("destination",)) is None:  # fmt: skip
            resolved += alerts.resolve(db, "quota_reached", ("destination", str(destination.id)))
    by_id = {d.id: d for d in destinations}
    for policy in db.scalars(select(VaultPolicy)):
        mine = [by_id[i] for i in policy.destination_ids or [] if i in by_id]
        over = any(_limit_reason(db, policy=policy, destination=d, size=0, direction="upload", month=month,
                                 announce=False, scopes=("policy",)) is not None for d in mine)  # fmt: skip
        if not over:
            resolved += alerts.resolve(db, "quota_reached", ("policy", str(policy.id)))
    return {"rows": rows, "resolved": resolved}


def usage(db: Session, *, months: int = 3, policy_id: uuid.UUID | None = None,
          destination_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /vault/usage``: per month, destination and policy: stored, transferred, requests, estimated cost; and per
    policy the limits with this month's use. ``dedup_saved_bytes`` per destination: what the points reference beyond
    what is stored (whole files stored once however many points use them), from point counts."""
    months = max(1, min(int(months), 24))
    first = month_start()
    year, month = first.year, first.month - (months - 1)
    while month <= 0:
        year, month = year - 1, month + 12
    since = date(year, month, 1)
    query = select(VaultUsageRecord).where(VaultUsageRecord.month >= since)
    if policy_id is not None:
        query = query.where(VaultUsageRecord.policy_id == policy_id)
    if destination_id is not None:
        query = query.where(VaultUsageRecord.destination_id == destination_id)
    names = {row[0]: row[1] for row in db.execute(select(VaultDestination.id, VaultDestination.name))}
    policy_names = {row[0]: row[1] for row in db.execute(select(VaultPolicy.id, VaultPolicy.name))}
    records = [{"month": r.month, "destination_id": r.destination_id, "destination_name": names.get(r.destination_id),
                "policy_id": r.policy_id, "policy_name": policy_names.get(r.policy_id) if r.policy_id else None,
                "policy_deleted": r.policy_id is not None and r.policy_id not in policy_names,
                "bytes_uploaded": r.bytes_uploaded, "bytes_downloaded": r.bytes_downloaded, "requests": r.requests,
                "stored_bytes": r.stored_bytes,
                "estimated_cost": float(r.estimated_cost) if r.estimated_cost is not None else None,
                "currency": r.currency}
               for r in db.scalars(query.order_by(VaultUsageRecord.month.desc(), VaultUsageRecord.destination_id))]  # fmt: skip
    destinations_out = []
    for destination in db.scalars(select(VaultDestination).order_by(VaultDestination.name)):
        if destination_id is not None and destination.id != destination_id:
            continue
        stored = destination_stored(db, destination.id)
        referenced = int(db.scalar(select(func.coalesce(func.sum(cast(VaultRecoveryPoint.counts["bytes_total"]
                                                                      .astext, Numeric)), 0))
                                   .join(VaultPointCopy, VaultPointCopy.point_id == VaultRecoveryPoint.id)
                                   .where(VaultPointCopy.destination_id == destination.id,
                                          VaultRecoveryPoint.status.not_in(_DEAD_POINTS))) or 0)  # fmt: skip
        destinations_out.append({"id": destination.id, "name": destination.name, "stored_bytes": stored,
                                 "quota_bytes": destination.quota_bytes, "referenced_bytes": referenced,
                                 "dedup_saved_bytes": max(0, referenced - stored),
                                 "priced": _prices(db, destination) is not None})  # fmt: skip
    policies_out = []
    for policy in db.scalars(select(VaultPolicy).order_by(VaultPolicy.name)):
        if policy_id is not None and policy.id != policy_id:
            continue
        limits = dict(policy.limits or {})
        rows = _month_rows(db, first, policy_id=policy.id)
        cost = _policy_cost(db, policy, first, currency=limits.get("currency"))
        policies_out.append({
            "id": policy.id, "name": policy.name, "limits": limits,
            "stored_bytes": policy_stored(db, policy.id),
            "transferred_bytes_month": sum(r.bytes_uploaded + r.bytes_downloaded for r in rows),
            "estimated_cost_month": cost[0] if cost else None, "currency": cost[1] if cost else None,
        })  # fmt: skip
    return {"since": since, "records": records, "destinations": destinations_out, "policies": policies_out,
            "estimate_notice": ESTIMATE_NOTICE}  # fmt: skip


maintenance.register("usage.snapshot", snapshot, order=80)
