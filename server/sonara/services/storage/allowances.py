"""Managing transfer allowances (Phase 34): create, change, delete, list with this period's usage, grant more.

Every change is audited and clears the per-process caches (:func:`sonara.services.storage.enforce.invalidate`).
Deleting an allowance removes its counters; nothing else (no file, copy or setting) is touched.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import TransferAllowance, User
from sonara.services import audit
from sonara.services.storage import enforce, quota

FIELDS = ("name", "enabled", "scope", "scope_id", "media_type", "per_user", "traffic_class", "deliveries", "period",
          "transfer_bytes", "emergency_bytes", "requests_per_minute", "requests_per_period", "max_streams",
          "max_rate_kbps", "low_percent", "reduced_quality", "actions", "notes")  # fmt: skip


def _values(row: TransferAllowance) -> dict[str, Any]:
    return {f: getattr(row, f) for f in FIELDS}


def out(db: Session, row: TransferAllowance, *, with_usage: bool = True) -> dict[str, Any]:
    usage = quota.counters_of(db, row, limit=20) if with_usage and row.enabled else []
    return {
        **_values(row), "id": row.id, "actions": list(row.actions or []),
        "scope_label": quota.scope_label(db, row.scope, row.scope_id, row.media_type),
        "created_at": row.created_at, "updated_at": row.updated_at, "usage": usage,
        "approvals_waiting": sum(1 for u in usage if u.get("approval_requested_at")),
    }  # fmt: skip


def listing(db: Session) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(TransferAllowance).order_by(TransferAllowance.enabled.desc(), TransferAllowance.name)
    )
    return [out(db, r) for r in rows]


def create(
    db: Session, values: dict[str, Any], *, actor: User, ip_address: str | None = None
) -> TransferAllowance:
    quota.validate_scope(db, values["scope"], values.get("scope_id"), values.get("media_type"))
    row = TransferAllowance(**{k: values.get(k) for k in FIELDS if k in values}, created_by_id=actor.id)
    db.add(row)
    db.flush()
    audit.record(db, "storage.allowance.create", actor=actor, target_type="transfer_allowance", target_id=row.id,
                 ip_address=ip_address, details={"name": row.name, "scope": row.scope})  # fmt: skip
    enforce.invalidate()
    return row


def update(
    db: Session,
    row: TransferAllowance,
    changes: dict[str, Any],
    *,
    actor: User,
    ip_address: str | None = None,
) -> TransferAllowance:
    from pydantic import ValidationError

    from sonara.schemas.storage_protection import AllowanceIn

    merged = {**_values(row), **changes, "actions": changes.get("actions", list(row.actions or []))}
    try:
        checked = AllowanceIn.model_validate(merged).model_dump()
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            name = ".".join(str(p) for p in err.get("loc", ())) or "allowance"
            fields.setdefault(name, []).append(
                str(err.get("msg", "invalid value")).removeprefix("Value error, ")
            )
        raise ValidationFailed(fields) from exc
    quota.validate_scope(db, checked["scope"], checked.get("scope_id"), checked.get("media_type"))
    changed = [k for k in FIELDS if getattr(row, k) != checked[k]]
    for key in changed:
        setattr(row, key, checked[key])
    db.flush()
    if changed:
        audit.record(db, "storage.allowance.update", actor=actor, target_type="transfer_allowance", target_id=row.id,
                     ip_address=ip_address, details={"name": row.name, "changed": changed})  # fmt: skip
    enforce.invalidate()
    return row


def delete(db: Session, row: TransferAllowance, *, actor: User, ip_address: str | None = None) -> None:
    audit.record(db, "storage.allowance.delete", actor=actor, target_type="transfer_allowance", target_id=row.id,
                 ip_address=ip_address, details={"name": row.name, "scope": row.scope})  # fmt: skip
    db.delete(row)
    db.flush()
    enforce.invalidate()


def grant(
    db: Session,
    row: TransferAllowance,
    *,
    subject: str,
    nbytes: int,
    actor: User,
    ip_address: str | None = None,
) -> dict[str, Any]:
    if subject.startswith("user:"):
        try:
            uuid.UUID(subject[5:])
        except ValueError as exc:
            raise ValidationFailed({"subject": ["unknown subject"]}) from exc
    result = quota.grant(db, row, subject_key=subject, nbytes=nbytes)
    audit.record(db, "storage.allowance.grant", actor=actor, target_type="transfer_allowance", target_id=row.id,
                 ip_address=ip_address, details={"name": row.name, "subject": subject, "bytes": nbytes})  # fmt: skip
    return result


__all__ = ["create", "delete", "grant", "listing", "out", "update"]
