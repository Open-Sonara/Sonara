"""Protection health and the Vault overview (owner: the recovery builder; spec 55.10, 55.19, 55.36): what is protected
and where, what isn't, objectives per policy, open alerts, and whether PostgreSQL archives WAL on its own (detected,
never offered as a Sonara feature). Built from a handful of aggregate queries on every call: nothing is cached, so a
state change shows at once.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import exists, func, select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Artwork,
    AudioFile,
    Track,
    VaultAlert,
    VaultDestination,
    VaultJob,
    VaultKey,
    VaultObject,
    VaultPointCopy,
    VaultPolicy,
    VaultProtectedAsset,
    VaultRecoveryPoint,
    VaultRecycleBin,
    VaultRestoreTest,
    VaultUsageRecord,
    VideoFile,
)
from sonara.services.vault import objectives, registry

logger = logging.getLogger("sonara.vault.health")

__all__ = ["health", "overview", "pitr"]

VERIFIED_STATES = ("integrity_verified", "sample_restore_passed", "full_restore_tested")
LIVE_OBJECT_STATES = ("present",)
EXPIRING_WITHIN = timedelta(days=7)
ALERTS_SHOWN = 50


# --- PITR detection (55.10) ---------------------------------------------------------------------------------------


def pitr(db: Session) -> dict[str, Any]:
    """Whether PostgreSQL archives WAL (point-in-time recovery) on its own. Sonara neither sets it up nor verifies
    it; the archive command itself is never returned (it may hold credentials), only whether one is set."""
    try:
        with db.begin_nested():
            row = db.execute(text(
                "SELECT current_setting('archive_mode', true), current_setting('archive_command', true), "
                "current_setting('archive_library', true)"
            )).one()  # fmt: skip
            archiver = db.execute(text(
                "SELECT archived_count, failed_count, last_archived_time, last_failed_time FROM pg_stat_archiver"
            )).first()  # fmt: skip
    except Exception:
        logger.debug("PITR settings unreadable", exc_info=True)
        return {"status": "unknown", "message": "Couldn't read PostgreSQL's archiving settings.",
                "archive_mode": None, "archive_target_set": None, "archiver": None,
                "sonara_feature": False}  # fmt: skip
    mode, command, library = row
    command_set = bool(command and command.strip() and command.strip() != "(disabled)")
    library_set = bool(library and library.strip())
    target_set: bool | None = command_set or library_set
    if command is None and library is None:
        target_set = None  # not visible to this role
    stats = None
    if archiver is not None:
        stats = {"archived_count": int(archiver[0] or 0), "failed_count": int(archiver[1] or 0),
                 "last_archived_at": archiver[2], "last_failed_at": archiver[3]}  # fmt: skip
    if mode in ("on", "always") and target_set is not False:
        status = "configured_outside"
        message = "WAL archiving is configured outside Sonara: not verified by Sonara."
    elif mode in ("on", "always"):
        status = "not_configured"
        message = "WAL archiving is on but nothing receives the archives: not configured."
    else:
        status = "not_configured"
        message = "WAL archiving (point-in-time recovery) is not configured."
    return {"status": status, "message": message, "archive_mode": mode, "archive_target_set": target_set,
            "archiver": stats, "sonara_feature": False}  # fmt: skip


# --- destinations, categories, assets -----------------------------------------------------------------------------


def _roles(db: Session, destinations: list[VaultDestination]) -> dict[uuid.UUID, str]:
    return {d.id: objectives.destination_role(db, d) for d in destinations}


def _grouped(db: Session, column: Any, key: Any, *where: Any) -> dict[Any, dict[str, int]]:
    out: dict[Any, dict[str, int]] = {}
    for owner, state, count in db.execute(
        select(key, column, func.count()).where(*where).group_by(key, column)
    ):
        out.setdefault(owner, {})[str(state)] = int(count)
    return out


def _destinations(
    db: Session, destinations: list[VaultDestination], roles: dict[uuid.UUID, str]
) -> list[dict[str, Any]]:
    from sonara.services.vault.events import scrub

    copies = _grouped(db, VaultPointCopy.state, VaultPointCopy.destination_id)
    objects = _grouped(db, VaultObject.state, VaultObject.destination_id)
    rows = []
    for d in destinations:
        rows.append({
            "id": d.id, "name": d.name, "kind": d.kind, "enabled": d.enabled, "health": d.health,
            "role": roles[d.id], "role_declared": d.role_declared, "encryption": d.encryption,
            "encrypted": d.encryption != "none", "last_check_at": d.last_check_at,
            "last_error": scrub(d.last_error) if d.last_error else None, "stored_bytes": d.stored_bytes,
            "object_count": d.object_count, "quota_bytes": d.quota_bytes,
            "copies": copies.get(d.id, {}), "objects": objects.get(d.id, {}),
            "damaged_objects": objects.get(d.id, {}).get("damaged", 0),
            "missing_objects": objects.get(d.id, {}).get("missing", 0),
        })  # fmt: skip
    return rows


def _newest_points(db: Session, policies: list[VaultPolicy]) -> dict[uuid.UUID, VaultRecoveryPoint]:
    out: dict[uuid.UUID, VaultRecoveryPoint] = {}
    for policy in policies:
        point = db.scalar(select(VaultRecoveryPoint).where(
            VaultRecoveryPoint.policy_id == policy.id, VaultRecoveryPoint.status.in_(("complete", "partial"))
        ).order_by(VaultRecoveryPoint.created_at.desc()).limit(1))  # fmt: skip
        if point is not None:
            out[policy.id] = point
    return out


_STRENGTH = {"complete": 4, "partial": 3, "excluded": 2, "not_applicable": 1, "missing": 0}


def categories(db: Session, policies: list[VaultPolicy] | None = None) -> list[dict[str, Any]]:
    """Every data category with its protection: ``complete``/``partial``/``excluded``/``not_applicable`` (the best
    state among the newest points of the enabled policies that include it), ``missing`` (included, but no point holds
    it yet) or ``not_configured`` (no enabled policy includes it)."""
    if policies is None:
        policies = list(db.scalars(select(VaultPolicy).where(VaultPolicy.enabled.is_(True))))
    newest = _newest_points(db, policies)
    out = []
    for key, category in registry.CATEGORIES.items():
        including = [p for p in policies if key in (p.categories or [])]
        best: str | None = None
        for policy in including:
            point = newest.get(policy.id)
            state = objectives._coverage(policy, point).get(key, "missing")
            if best is None or _STRENGTH.get(state, 0) > _STRENGTH.get(best, 0):
                best = state
        status = best if including else "not_configured"
        out.append({"category": key, "label": category.label, "status": status, "policies": len(including),
                    "opt_in": category.opt_in,
                    "protected": status in ("complete", "not_applicable")})  # fmt: skip
    return out


def _protected(asset_type: str, id_column: Any, destination_ids: list[uuid.UUID] | None) -> Any:
    """EXISTS: the asset has a protected copy (on one of ``destination_ids`` when given) whose object is present."""
    conditions = [VaultProtectedAsset.asset_type == asset_type, VaultProtectedAsset.asset_id == id_column]
    if destination_ids is not None:
        conditions.append(VaultProtectedAsset.destination_id.in_(destination_ids))
    return exists(
        select(VaultProtectedAsset.id)
        .join(VaultObject, VaultObject.id == VaultProtectedAsset.object_id)
        .where(*conditions, VaultObject.state.in_(LIVE_OBJECT_STATES))
    )


def _asset_sources() -> list[tuple[str, Any, Any, tuple[Any, ...]]]:
    return [
        ("audio", AudioFile, AudioFile.id, (AudioFile.status == "present",)),
        ("video", VideoFile, VideoFile.id, (VideoFile.status == "present",)),
        ("artwork", Artwork, Artwork.id, ()),
    ]


def unprotected_assets(db: Session, independent: list[uuid.UUID]) -> dict[str, Any]:
    """Audio files, music videos and artwork originals present on this server without a protected copy on a
    destination that survives losing it (``unprotected``), and without any protected copy at all (``no_copy``)."""
    out: dict[str, Any] = {}
    total_unprotected = 0
    for name, model, id_column, where in _asset_sources():
        total = int(db.scalar(select(func.count()).select_from(model).where(*where)) or 0)
        unprotected = int(db.scalar(select(func.count()).select_from(model).where(
            *where, ~_protected(name, id_column, independent))) or 0) if independent else total  # fmt: skip
        no_copy = int(db.scalar(select(func.count()).select_from(model).where(
            *where, ~_protected(name, id_column, None))) or 0)  # fmt: skip
        out[name] = {"total": total, "unprotected": unprotected, "no_copy": no_copy}
        total_unprotected += unprotected
    out["total_unprotected"] = total_unprotected
    out["independent_destinations"] = len(independent)
    return out


def _alerts(db: Session) -> tuple[list[dict[str, Any]], dict[str, int]]:
    rows = list(db.scalars(select(VaultAlert).where(VaultAlert.resolved_at.is_(None))
                           .order_by(VaultAlert.opened_at.desc())))  # fmt: skip
    rows.sort(key=lambda a: -registry.SEVERITY_ORDER.get(a.severity, 0))
    counts: dict[str, int] = {}
    for alert in rows:
        counts[alert.severity] = counts.get(alert.severity, 0) + 1
    shown = [{"id": a.id, "kind": a.kind, "severity": a.severity, "subject_type": a.subject_type or None,
              "subject_id": a.subject_id or None, "message": a.message, "opened_at": a.opened_at,
              "last_seen_at": a.last_seen_at} for a in rows[:ALERTS_SHOWN]]  # fmt: skip
    return shown, counts


def _policies(db: Session, policies: list[VaultPolicy]) -> list[dict[str, Any]]:
    out = []
    for policy in policies:
        state = objectives.evaluate(db, policy.id)
        out.append({"id": policy.id, "name": policy.name, "enabled": policy.enabled,
                    "categories": list(policy.categories or []), "destination_ids": list(policy.destination_ids or []),
                    "objectives": state})  # fmt: skip
    return out


def health(db: Session) -> dict[str, Any]:
    """``GET /vault/health``: per policy (objectives, coverage) and destination (health, role, copies, damaged and
    missing objects), open alerts, categories without protection, unprotected assets and PITR detection."""
    destinations = list(db.scalars(select(VaultDestination).order_by(VaultDestination.name)))
    roles = _roles(db, destinations)
    independent = [d.id for d in destinations if d.enabled and roles[d.id] == "independent"]
    policies = list(db.scalars(select(VaultPolicy).order_by(VaultPolicy.name)))
    cats = categories(db, [p for p in policies if p.enabled])
    alerts, alert_counts = _alerts(db)
    return {
        "checked_at": utcnow(),
        "policies": _policies(db, policies),
        "destinations": _destinations(db, destinations, roles),
        "alerts": alerts,
        "alert_counts": alert_counts,
        "categories": cats,
        "unprotected_categories": [c["category"] for c in cats if not c["protected"] and not c["opt_in"]],
        "unprotected_assets": unprotected_assets(db, independent),
        "pitr": pitr(db),
    }


# --- the overview (55.36 Display list) ----------------------------------------------------------------------------


def _point_brief(point: VaultRecoveryPoint | None) -> dict[str, Any] | None:
    if point is None:
        return None
    return {"id": point.id, "kind": point.kind, "status": point.status, "policy_id": point.policy_id,
            "created_at": point.created_at, "completed_at": point.completed_at, "verification": point.verification,
            "verified_at": point.verified_at}  # fmt: skip


def _protected_recordings(db: Session, independent: list[uuid.UUID]) -> dict[str, Any]:
    total = int(db.scalar(select(func.count()).select_from(Track)) or 0)
    protected = int(db.scalar(select(func.count(func.distinct(AudioFile.track_id))).where(
        AudioFile.status == "present", AudioFile.track_id.is_not(None),
        _protected("audio", AudioFile.id, None))) or 0)  # fmt: skip
    off_server = int(db.scalar(select(func.count(func.distinct(AudioFile.track_id))).where(
        AudioFile.status == "present", AudioFile.track_id.is_not(None),
        _protected("audio", AudioFile.id, independent))) or 0) if independent else 0  # fmt: skip
    return {"total": total, "protected": protected, "protected_independent": off_server}


def _dedup(db: Session) -> dict[str, Any]:
    """Bytes not stored twice: assets that share identical content (one object for several protected assets) and,
    when the backups recorded it, bytes reused from earlier points instead of uploaded again."""
    logical = db.scalar(select(func.coalesce(func.sum(VaultProtectedAsset.size), 0)))
    distinct_objects = select(VaultProtectedAsset.object_id).distinct().subquery()
    stored = db.scalar(select(func.coalesce(func.sum(VaultObject.plaintext_size), 0))
                       .where(VaultObject.id.in_(select(distinct_objects.c.object_id))))  # fmt: skip
    identical = max(0, int(logical or 0) - int(stored or 0))
    reused = 0
    recorded = False
    for counts in db.scalars(select(VaultRecoveryPoint.counts).where(
            VaultRecoveryPoint.status.in_(("complete", "partial")))):  # fmt: skip
        for key in ("dedup_savings", "bytes_reused"):
            value = (counts or {}).get(key)
            if isinstance(value, int | float):
                reused += int(value)
                recorded = True
                break
    return {"identical_content_bytes": identical, "reused_bytes": reused if recorded else None,
            "bytes": identical + (reused if recorded else 0)}  # fmt: skip


def _encryption(db: Session, destinations: list[VaultDestination]) -> dict[str, Any]:
    keys = list(db.scalars(select(VaultKey).order_by(VaultKey.created_at)))
    active = [k for k in keys if k.status == "active"]
    shown = []
    for key in active:
        paths = {"recovery_kit": key.kit_exported_at is not None, "passphrase": key.passphrase_set_at is not None,
                 "offline_recipients": len(key.offline_recipients or [])}  # fmt: skip
        shown.append({"key_id": key.key_id, "label": key.label, "created_at": key.created_at,
                      "recovery_paths": paths, "independent_path": bool(paths["recovery_kit"] or paths["passphrase"]
                                                                        or paths["offline_recipients"])})  # fmt: skip
    encrypted = sum(1 for d in destinations if d.encryption != "none")
    return {"keys_active": len(active), "keys_retired": len(keys) - len(active), "keys": shown,
            "destinations_encrypted": encrypted, "destinations_total": len(destinations),
            "without_recovery_path": sum(1 for k in shown if not k["independent_path"])}  # fmt: skip


def _retention(db: Session) -> dict[str, Any]:
    now = utcnow()
    live = VaultRecoveryPoint.status.in_(("complete", "partial"))
    expiring = int(db.scalar(select(func.count()).select_from(VaultRecoveryPoint).where(
        live, VaultRecoveryPoint.pinned.is_(False), VaultRecoveryPoint.expires_at.is_not(None),
        VaultRecoveryPoint.expires_at <= now + EXPIRING_WITHIN)) or 0)  # fmt: skip
    pinned = int(db.scalar(select(func.count()).select_from(VaultRecoveryPoint).where(
        live, VaultRecoveryPoint.pinned.is_(True))) or 0)  # fmt: skip
    held = int(db.scalar(select(func.count()).select_from(VaultRecoveryPoint).where(
        live, VaultRecoveryPoint.protected_until.is_not(None), VaultRecoveryPoint.protected_until > now)) or 0)  # fmt: skip
    last = db.scalar(select(VaultJob).where(VaultJob.kind == "retention", VaultJob.finished_at.is_not(None))
                     .order_by(VaultJob.finished_at.desc()).limit(1))  # fmt: skip
    return {"expiring_within_7_days": expiring, "pinned": pinned, "held": held,
            "last_run": {"job_id": last.id, "status": last.status, "finished_at": last.finished_at} if last else None}  # fmt: skip


def _costs(db: Session) -> dict[str, Any]:
    month = date.today().replace(day=1)
    rows = db.execute(select(VaultUsageRecord.currency, func.sum(VaultUsageRecord.estimated_cost),
                             func.sum(VaultUsageRecord.bytes_uploaded), func.sum(VaultUsageRecord.bytes_downloaded),
                             func.sum(VaultUsageRecord.requests))
                      .where(VaultUsageRecord.month == month).group_by(VaultUsageRecord.currency)).all()  # fmt: skip
    totals = []
    uploaded = downloaded = requests = 0
    for currency, cost, up, down, reqs in rows:
        uploaded, downloaded, requests = (
            uploaded + int(up or 0),
            downloaded + int(down or 0),
            requests + int(reqs or 0),
        )
        if cost is not None and currency:
            totals.append({"currency": currency, "amount": str(Decimal(cost).quantize(Decimal("0.01")))})
    return {"month": month, "estimate": True, "totals": totals, "bytes_uploaded": uploaded,
            "bytes_downloaded": downloaded, "requests": requests}  # fmt: skip


def _three_two_one(db: Session) -> dict[str, Any] | None:
    """The 3-2-1 assessment of each enabled policy that sets a protection target (``met`` is the worst of them);
    None when no policy sets one."""
    from sonara.services.vault import policies_assessment

    policies = [p for p in db.scalars(select(VaultPolicy).where(VaultPolicy.enabled.is_(True))
                                      .order_by(VaultPolicy.name))
                if (p.protection_target or "none") != "none"]  # fmt: skip
    if not policies:
        return None
    rows = []
    for policy in policies:
        assessment = policies_assessment.assess(db, policy)
        rows.append({"policy_id": str(policy.id), "name": policy.name, "target": assessment["target"],
                     "met": assessment["met"]})  # fmt: skip
    states = {row["met"] for row in rows}
    met = "not_met" if "not_met" in states else "unknown" if "unknown" in states else "met"
    return {"met": met, "policies": rows}


def overview(db: Session) -> dict[str, Any]:
    """``GET /vault/overview``: every item of the 55.36 Display list from real data."""
    destinations = list(db.scalars(select(VaultDestination).order_by(VaultDestination.name)))
    roles = _roles(db, destinations)
    independent = [d.id for d in destinations if d.enabled and roles[d.id] == "independent"]
    live = VaultRecoveryPoint.status.in_(("complete", "partial"))
    last_backup = db.scalar(select(VaultRecoveryPoint).where(VaultRecoveryPoint.status == "complete")
                            .order_by(VaultRecoveryPoint.completed_at.desc().nullslast()).limit(1))  # fmt: skip
    last_verified = db.scalar(select(VaultRecoveryPoint).where(
        live, VaultRecoveryPoint.verification.in_(VERIFIED_STATES))
        .order_by(VaultRecoveryPoint.verified_at.desc().nullslast()).limit(1))  # fmt: skip
    test = db.scalar(select(VaultRestoreTest).where(VaultRestoreTest.status == "passed")
                     .order_by(VaultRestoreTest.finished_at.desc().nullslast()).limit(1))  # fmt: skip
    point_counts = {str(status): int(count) for status, count in db.execute(
        select(VaultRecoveryPoint.status, func.count()).where(VaultRecoveryPoint.status != "deleted")
        .group_by(VaultRecoveryPoint.status))}  # fmt: skip
    recoverable = int(db.scalar(select(func.count()).select_from(VaultRecycleBin).where(
        VaultRecycleBin.state == "trashed")) or 0)  # fmt: skip
    health_counts: dict[str, int] = {}
    for d in destinations:
        if d.enabled:
            health_counts[d.health] = health_counts.get(d.health, 0) + 1
    policies = list(
        db.scalars(select(VaultPolicy).where(VaultPolicy.enabled.is_(True)).order_by(VaultPolicy.name))
    )
    compliance: dict[str, int] = {"met": 0, "at_risk": 0, "missed": 0, "unknown": 0}
    per_policy = []
    for policy in policies:
        state = objectives.evaluate(db, policy.id)
        compliance[state["status"]] = compliance.get(state["status"], 0) + 1
        per_policy.append({"policy_id": policy.id, "name": policy.name, "status": state["status"],
                           "rpo": state.get("rpo"), "rto": state.get("rto")})  # fmt: skip
    alerts, alert_counts = _alerts(db)
    assets = unprotected_assets(db, independent)
    return {
        "generated_at": utcnow(),
        "last_successful_backup": _point_brief(last_backup),
        "last_verified_point": _point_brief(last_verified),
        "last_restore_test": {"id": test.id, "point_id": test.point_id, "scope": test.scope,
                              "finished_at": test.finished_at, "duration_s": test.duration_s} if test else None,
        "protected_recordings": _protected_recordings(db, independent),
        "unprotected_assets": assets["total_unprotected"],
        "storage_usage": {"stored_bytes": sum(d.stored_bytes for d in destinations),
                          "object_count": sum(d.object_count for d in destinations),
                          "destinations": [{"id": d.id, "name": d.name, "stored_bytes": d.stored_bytes,
                                            "quota_bytes": d.quota_bytes} for d in destinations]},
        "dedup_savings": _dedup(db),
        "recovery_points": {"total": sum(point_counts.values()), "by_status": point_counts},
        "recoverable_deleted_items": recoverable,
        "destination_health": {"by_health": health_counts, "independent": len(independent),
                               "total": len(destinations)},
        "encryption": _encryption(db, destinations),
        "retention": _retention(db),
        "objectives": {"by_status": compliance, "policies": per_policy},
        "estimated_costs": _costs(db),
        "warnings": {"by_severity": alert_counts, "alerts": alerts[:10]},
        "three_two_one": _three_two_one(db),
    }  # fmt: skip
