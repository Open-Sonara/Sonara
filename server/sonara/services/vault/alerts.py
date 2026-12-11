"""Protection health alerts (``vault_alerts``): one open alert per (kind, subject). ``open_alert`` opens one or
refreshes it (``last_seen_at``, message, details, a raised severity); ``resolve`` closes it. Opening a new alert
publishes ``vault.alert`` on the realtime channel; notifications and hook events are the caller's (or BA's
notification hook's) decision. Subjects are (type, id) pairs such as ``("policy", <uuid>)``,
``("destination", <uuid>)``, ``("vault_key", "vk_…")`` or ``("", "")`` for instance-wide alerts. Messages and
details never carry paths, object names, URLs or key material (``events.clean`` checks the details; a public
``key_id`` is allowed there because alerts stay on the server)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import VaultAlert
from sonara.services.vault import registry

Subject = tuple[str, str | uuid.UUID] | None

__all__ = ["list_open", "open_alert", "resolve", "resolve_subject"]


def _subject(subject: Subject) -> tuple[str, str]:
    if subject is None:
        return "", ""
    kind, ident = subject
    return str(kind or ""), str(ident or "")


def open_alert(
    db: Session,
    kind: str,
    subject: Subject,
    message: str,
    *,
    severity: str | None = None,
    details: dict[str, Any] | None = None,
) -> tuple[VaultAlert, bool]:
    """Open an alert or refresh the open one of the same kind and subject. ``severity`` defaults to the kind's
    usual one; a refresh never lowers it. Returns (alert, opened now)."""
    from sonara.services.vault import events

    info = registry.alert_kind(kind)
    level = severity or info.severity
    if level not in registry.ALERT_SEVERITIES:
        raise ValueError(f"unknown severity {level!r}")
    subject_type, subject_id = _subject(subject)
    clean_details = events.clean(details or {}, allow=("key_id",))  # alert details stay on the server
    now = utcnow()
    values = {"kind": kind, "severity": level, "subject_type": subject_type, "subject_id": subject_id,
              "message": message, "details": clean_details, "opened_at": now, "last_seen_at": now}  # fmt: skip
    base = insert(VaultAlert).values(id=uuid.uuid4(), **values)
    stmt = base.on_conflict_do_update(
        index_elements=[VaultAlert.kind, VaultAlert.subject_type, VaultAlert.subject_id],
        index_where=text("resolved_at IS NULL"),
        set_={"message": base.excluded.message, "details": base.excluded.details,
              "last_seen_at": base.excluded.last_seen_at,
              "severity": text("CASE WHEN vault_alerts.severity = 'critical' OR excluded.severity = 'critical' "
                               "THEN 'critical' WHEN vault_alerts.severity = 'warning' OR excluded.severity = "
                               "'warning' THEN 'warning' ELSE 'info' END")},
    ).returning(VaultAlert.id, VaultAlert.opened_at)  # fmt: skip
    alert_id, opened_at = db.execute(stmt).one()
    alert = db.get(VaultAlert, alert_id, populate_existing=True)
    assert alert is not None
    opened = opened_at == now
    if opened:
        events.publish(db, "vault.alert", {"alert_id": alert.id, "kind": kind, "severity": alert.severity,
                                           "state": "opened"})  # fmt: skip
    return alert, opened


def resolve(db: Session, kind: str, subject: Subject) -> bool:
    """Close the open alert of ``kind`` about ``subject``. Returns whether one was open."""
    from sonara.services.vault import events

    subject_type, subject_id = _subject(subject)
    alert_id = db.scalar(
        update(VaultAlert)
        .where(VaultAlert.kind == kind, VaultAlert.subject_type == subject_type,
               VaultAlert.subject_id == subject_id, VaultAlert.resolved_at.is_(None))
        .values(resolved_at=utcnow())
        .returning(VaultAlert.id)
    )  # fmt: skip
    if alert_id is None:
        return False
    events.publish(db, "vault.alert", {"alert_id": alert_id, "kind": kind, "state": "resolved"})
    return True


def resolve_subject(db: Session, subject: Subject) -> int:
    """Close every open alert about ``subject`` (a deleted policy or destination)."""
    subject_type, subject_id = _subject(subject)
    kinds = list(db.scalars(select(VaultAlert.kind).where(VaultAlert.subject_type == subject_type,
                                                          VaultAlert.subject_id == subject_id,
                                                          VaultAlert.resolved_at.is_(None))))  # fmt: skip
    return sum(resolve(db, kind, subject) for kind in kinds)


def list_open(db: Session, *, kinds: list[str] | None = None) -> list[VaultAlert]:
    """Open alerts, most severe first, then newest."""
    stmt = select(VaultAlert).where(VaultAlert.resolved_at.is_(None))
    if kinds:
        stmt = stmt.where(VaultAlert.kind.in_(kinds))
    rows = list(db.scalars(stmt.order_by(VaultAlert.opened_at.desc())))
    return sorted(rows, key=lambda a: -registry.SEVERITY_ORDER.get(a.severity, 0))
