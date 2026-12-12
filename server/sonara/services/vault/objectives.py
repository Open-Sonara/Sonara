"""Recovery objectives (owner: recovery builder, decisions §11, spec §55.19): a policy's recovery point objective (how
old the newest usable point may be) and recovery time objective (how long a restore may take), and its recovery
readiness, evaluated for the dashboard and alerts.

* **Latest usable point**: the newest point of the policy that is complete or partial, not failed verification and
  stored on at least one destination.
* **RPO**: met when that point is younger than ``rpo_minutes``; violated when it is older or there is none.
* **RTO**: the last **measured** restore (a passed full-scope restore test, or a finished instance restore of one of
  the policy's points) against ``rto_minutes``; without a measurement, an **estimate** (the newest point's bytes ÷
  the throughput measured by earlier restore tests), labelled as such; ``unknown`` when neither exists. A schedule
  alone never makes an objective "met" (§55.19).
* **Status**: ``missed`` (RPO violated, or RTO violated by a measurement), ``at_risk`` (an estimate exceeds the RTO,
  no copy independent of this server, nothing verified, a partial point, verification or restore test overdue),
  ``met``, or ``unknown`` (no usable point and no objective set).

``evaluate(db, policy_id, record=True)`` (verification, restore tests and the daily maintenance pass) opens or
resolves the ``rpo_violated``/``rto_violated`` alerts and emits ``vault.recovery_objective_violated`` once per
violation (when its alert opens).
"""

from __future__ import annotations

import logging
import statistics
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    VaultDestination,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultRestore,
    VaultRestoreTest,
)

logger = logging.getLogger("sonara.vault.objectives")

VERIFIED_STATES = ("integrity_verified", "sample_restore_passed", "full_restore_tested")
USABLE_COPY_STATES = ("stored", "verified")

__all__ = ["destination_role", "evaluate", "evaluate_all"]


def destination_role(db: Session, destination: VaultDestination) -> str:
    """``local_rollback``, ``independent`` or ``unknown`` (the policies builder's assessment; until it is available,
    the declared role, and the built-in destination is a local rollback)."""
    from sonara.services.vault import destinations

    try:
        return str(destinations.effective_role(db, destination))
    except NotImplementedError:
        if destination.role_declared in ("local_rollback", "independent"):
            return destination.role_declared
        return "local_rollback" if destination.kind == "builtin" else "unknown"


def _minutes(delta_s: float | None) -> int | None:
    return None if delta_s is None else max(0, round(delta_s / 60))


def _usable_points(db: Session, policy_id: uuid.UUID) -> Any:
    stored = select(VaultPointCopy.point_id).where(VaultPointCopy.state.in_(USABLE_COPY_STATES))
    return select(VaultRecoveryPoint).where(
        VaultRecoveryPoint.policy_id == policy_id,
        VaultRecoveryPoint.status.in_(("complete", "partial")),
        VaultRecoveryPoint.verification != "failed",
        VaultRecoveryPoint.id.in_(stored),
    )


def _point_bytes(point: VaultRecoveryPoint) -> int | None:
    counts = point.counts or {}
    for key in ("bytes_total", "bytes", "size"):
        value = counts.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def _throughput(db: Session, policy_id: uuid.UUID) -> float | None:
    """Bytes per second measured by the latest restore tests that recorded it (the policy's first, else any)."""
    values: list[float] = []
    for scoped in (True, False):
        stmt = select(VaultRestoreTest.report).where(VaultRestoreTest.status == "passed")
        if scoped:
            stmt = stmt.where(VaultRestoreTest.policy_id == policy_id)
        for report in db.scalars(stmt.order_by(VaultRestoreTest.finished_at.desc()).limit(5)):
            rate = (report or {}).get("throughput_bps")
            if isinstance(rate, int | float) and rate > 0:
                values.append(float(rate))
        if values:
            return statistics.median(values)
    return None


def _measured(db: Session, policy_id: uuid.UUID) -> dict[str, Any] | None:
    """The latest measured restore duration: a passed full-scope restore test of the policy or a finished instance
    restore of one of its points, whichever is newer."""
    test = db.scalar(select(VaultRestoreTest).where(
        VaultRestoreTest.policy_id == policy_id, VaultRestoreTest.scope == "full", VaultRestoreTest.status == "passed",
        VaultRestoreTest.duration_s.is_not(None)).order_by(VaultRestoreTest.finished_at.desc()).limit(1))  # fmt: skip
    restore = db.scalar(select(VaultRestore).where(
        VaultRestore.kind == "instance", VaultRestore.state.in_(("completed", "partial")),
        VaultRestore.duration_s.is_not(None),
        VaultRestore.point_id.in_(select(VaultRecoveryPoint.id).where(VaultRecoveryPoint.policy_id == policy_id)),
    ).order_by(VaultRestore.finished_at.desc()).limit(1))  # fmt: skip
    candidates: list[tuple[datetime, dict[str, Any]]] = []
    if test is not None and test.finished_at is not None and test.duration_s is not None:
        candidates.append((test.finished_at, {"seconds": round(test.duration_s, 1), "source": "restore_test",
                                              "measured_at": test.finished_at}))  # fmt: skip
    if restore is not None and restore.finished_at is not None and restore.duration_s is not None:
        candidates.append((restore.finished_at, {"seconds": round(restore.duration_s, 1), "source": "restore",
                                                 "measured_at": restore.finished_at}))  # fmt: skip
    return max(candidates, key=lambda c: c[0])[1] if candidates else None


def _coverage(policy: VaultPolicy, point: VaultRecoveryPoint | None) -> dict[str, str]:
    """Per category of the policy: complete, partial, excluded, missing (no usable point holds it)."""
    out: dict[str, str] = {}
    for category in policy.categories or []:
        if point is None:
            out[category] = "missing"
            continue
        recorded = (point.coverage or {}).get(category)
        status = recorded.get("status") if isinstance(recorded, dict) else None
        if isinstance(status, str):
            out[category] = status
        elif category in (point.categories or []):
            out[category] = "complete" if point.status == "complete" else "partial"
        else:
            out[category] = "missing"
    return out


def evaluate(db: Session, policy_id: uuid.UUID, *, record: bool = False) -> dict[str, Any]:
    """The policy's objective state: ``{"status": "met"|"at_risk"|"missed"|"unknown", "newest_point_at",
    "rpo_minutes", "independent_copy", "verified", "restore_tested", "reasons": [...]}``, plus ``newest_point_id``,
    ``point_age_minutes``, ``rpo`` (``met``|``violated``|``not_set``), ``latest_verified_at``,
    ``minutes_since_verified``, ``rto_minutes``, ``rto`` (``met``|``violated``|``at_risk``|``unknown``|``not_set``),
    ``restore_minutes`` ``{"measured": {seconds, source, measured_at} | None, "estimated": {seconds, bytes,
    throughput_bps} | None}`` and ``coverage`` (category → state). With ``record`` the RPO/RTO alerts follow."""
    from sonara.services.vault import restore_tests

    now = utcnow()
    policy = db.get(VaultPolicy, policy_id)
    if policy is None:
        return {"status": "unknown", "newest_point_at": None, "rpo_minutes": None, "independent_copy": False,
                "verified": False, "restore_tested": False, "reasons": ["The policy no longer exists."]}  # fmt: skip
    reasons: list[str] = []
    newest = db.scalar(_usable_points(db, policy_id).order_by(VaultRecoveryPoint.created_at.desc()).limit(1))
    latest_verified = db.scalar(_usable_points(db, policy_id).where(
        VaultRecoveryPoint.verification.in_(VERIFIED_STATES)).order_by(VaultRecoveryPoint.verified_at.desc().nullslast())
        .limit(1))  # fmt: skip
    newest_at = newest.created_at if newest is not None else None
    age_s = (now - newest_at).total_seconds() if newest_at is not None else None

    rpo_state = "not_set"
    if policy.rpo_minutes:
        if age_s is None:
            rpo_state = "violated"
            reasons.append("There is no usable recovery point.")
        elif age_s > policy.rpo_minutes * 60:
            rpo_state = "violated"
            reasons.append(f"The newest usable recovery point is {_minutes(age_s)} minutes old; the objective is "
                           f"{policy.rpo_minutes}.")  # fmt: skip
        else:
            rpo_state = "met"
    elif newest is None:
        reasons.append("There is no usable recovery point.")

    independent = False
    if newest is not None:
        for copy in db.scalars(select(VaultPointCopy).where(VaultPointCopy.point_id == newest.id,
                                                            VaultPointCopy.state.in_(USABLE_COPY_STATES))):  # fmt: skip
            destination = db.get(VaultDestination, copy.destination_id)
            if destination is not None and destination_role(db, destination) == "independent":
                independent = True
                break
        if not independent:
            reasons.append("The newest recovery point has no copy that would survive losing this server.")
        if newest.status == "partial":
            reasons.append("The newest recovery point is partial.")

    verified_at = latest_verified.verified_at if latest_verified is not None else None
    if verified_at is None and newest is not None:
        reasons.append("No recovery point of this policy has been verified.")
    tested = db.scalar(select(VaultRestoreTest.finished_at).where(
        VaultRestoreTest.policy_id == policy_id, VaultRestoreTest.status == "passed",
    ).order_by(VaultRestoreTest.finished_at.desc()).limit(1))  # fmt: skip
    restore_test_overdue = False
    try:
        restore_test_overdue = restore_tests.overdue(db, policy_id)
    except Exception:  # never let a broken interval break the dashboard
        logger.debug("restore test interval unreadable", exc_info=True)
    if restore_test_overdue:
        reasons.append("A restore test is overdue.")

    measured = _measured(db, policy_id)
    estimated: dict[str, Any] | None = None
    if newest is not None:
        size, rate = _point_bytes(newest), _throughput(db, policy_id)
        if size and rate:
            estimated = {"seconds": round(size / rate, 1), "bytes": size, "throughput_bps": round(rate)}
    rto_state = "not_set"
    if policy.rto_minutes:
        limit_s = policy.rto_minutes * 60
        if measured is not None:
            rto_state = "met" if measured["seconds"] <= limit_s else "violated"
            if rto_state == "violated":
                reasons.append(f"The last measured restore took {_minutes(measured['seconds'])} minutes; the "
                               f"objective is {policy.rto_minutes}.")  # fmt: skip
        elif estimated is not None:
            rto_state = "met" if estimated["seconds"] <= limit_s else "at_risk"
            if rto_state == "at_risk":
                reasons.append(f"A restore would take about {_minutes(estimated['seconds'])} minutes (estimate); "
                               f"the objective is {policy.rto_minutes}.")  # fmt: skip
        else:
            rto_state = "unknown"
            reasons.append(
                "No restore has been measured yet: run a full restore test to know the restore time."
            )

    if rpo_state == "violated" or rto_state == "violated":
        status = "missed"
    elif newest is None and not policy.rpo_minutes and not policy.rto_minutes:
        status = "unknown"
    elif reasons:
        status = "at_risk"
    else:
        status = "met"

    result = {
        "policy_id": policy.id, "status": status, "newest_point_id": newest.id if newest else None,
        "newest_point_at": newest_at, "point_age_minutes": _minutes(age_s), "rpo_minutes": policy.rpo_minutes,
        "rpo": rpo_state, "independent_copy": independent, "verified": verified_at is not None,
        "latest_verified_at": verified_at,
        "minutes_since_verified": _minutes((now - verified_at).total_seconds()) if verified_at else None,
        "restore_tested": tested is not None, "last_restore_test_at": tested, "restore_test_overdue":
            restore_test_overdue, "rto_minutes": policy.rto_minutes, "rto": rto_state,
        "restore_minutes": {"measured": measured, "estimated": estimated},
        "coverage": _coverage(policy, newest), "reasons": reasons,
    }  # fmt: skip
    if record:
        _record(db, policy, rpo_state, rto_state, age_s, measured, estimated)
    return result


def _record(db: Session, policy: VaultPolicy, rpo_state: str, rto_state: str, age_s: float | None,
            measured: dict[str, Any] | None, estimated: dict[str, Any] | None) -> None:  # fmt: skip
    from sonara.services.vault import alerts, events

    subject = ("policy", policy.id)
    if rpo_state == "violated":
        actual = _minutes(age_s)
        message = (f"“{policy.name}” has no usable recovery point." if actual is None else
                   f"The newest usable recovery point of “{policy.name}” is {actual} minutes old (objective "
                   f"{policy.rpo_minutes}).")  # fmt: skip
        _, opened = alerts.open_alert(
            db, "rpo_violated", subject, message, details={"policy_id": str(policy.id)}
        )
        if opened:
            events.emit(db, "vault.recovery_objective_violated", {
                "policy_id": policy.id, "policy_name": policy.name, "objective": "rpo",
                "target_minutes": policy.rpo_minutes, "actual_minutes": actual})  # fmt: skip
            events.notify_admins(db, "Recovery point objective missed", message, severity="critical",
                                 data={"policy_id": policy.id}, group_key=f"vault:rpo:{policy.id}")  # fmt: skip
    else:
        alerts.resolve(db, "rpo_violated", subject)
    if rto_state in ("violated", "at_risk"):
        seconds = (measured or estimated or {}).get("seconds")
        actual = _minutes(seconds)
        kind = "measured" if rto_state == "violated" else "estimated"
        message = (f"A restore of “{policy.name}” takes about {actual} minutes ({kind}); the objective is "
                   f"{policy.rto_minutes}.")  # fmt: skip
        _, opened = alerts.open_alert(db, "rto_violated", subject, message,
                                      severity="critical" if rto_state == "violated" else "warning",
                                      details={"policy_id": str(policy.id), "basis": kind})  # fmt: skip
        if opened:
            events.emit(db, "vault.recovery_objective_violated", {
                "policy_id": policy.id, "policy_name": policy.name, "objective": "rto",
                "target_minutes": policy.rto_minutes, "actual_minutes": actual})  # fmt: skip
    else:
        alerts.resolve(db, "rto_violated", subject)


def evaluate_all(db: Session) -> dict[str, Any]:
    """Maintenance step ``objectives.evaluate``: every enabled policy, alerts recorded."""
    counts: dict[str, int] = {}
    for policy_id in db.scalars(select(VaultPolicy.id).where(VaultPolicy.enabled.is_(True))):
        status = evaluate(db, policy_id, record=True)["status"]
        counts[status] = counts.get(status, 0) + 1
    return counts


def _register_maintenance() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("objectives.evaluate", evaluate_all, order=80)


_register_maintenance()
