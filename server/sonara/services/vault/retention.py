"""Vault retention (owner: policies builder, decisions §9): which points a policy keeps (counts per period, minimum
age, pinned and held points, the last verified point), expiry after each backup, and the preview.

**Rules** are restic's ``forget`` policy, ported exactly (:func:`apply_rules`): ``last``, ``hourly``, ``daily``,
``weekly`` (ISO weeks), ``monthly``, ``yearly`` (``-1``: unlimited), ORed, bucketed in the policy's time zone (its
schedule's, else the ``vault.timezone`` setting), newest first; a bucket with counts left also keeps the oldest
point ("oldest daily"…). ``within_days`` keeps every point taken within that many days of the newest one. A point
taken in the hour that repeats when clocks go back belongs to that one local hour.

**Sonara's keeps** come on top, for every point whatever the rules say:

* ``pinned``; ``protected`` (``protected_until`` in the future);
* ``operation_point``: points made before an operation or update are kept ``operation_points_days`` (Vault setting),
  then go (rules don't apply to them); ``one_off``: so are one-off backups (made without a policy: Back up now, the
  Flow and ``/admin/backups`` one-offs). Pin one to keep it;
* ``latest``: a policy's newest complete point; ``latest_verified``: its newest ``min_verified`` verified points
  (integrity verified or better); ``latest_instance_backup``: the newest verified point holding the database;
* ``in_use``: used by an open restore, a restore test or an active verification, restore or test job;
* ``base_of_incremental``/``parent_of_incremental``: the chain a kept (or in-progress) point needs, transitively;
* ``no_policy``: an earlier version's backup (``legacy``) is never removed automatically.

A point the rules and keeps let go is **removable**; when a provider lock (S3 Object Lock retention) still covers
one of its copies it is blocked (``provider_lock``): "expired, waiting for the provider lock".

**Points of a deleted policy** keep being governed by its ``retention_snapshot`` (rules and time zone at deletion).

:func:`apply_after_backup` (the engine, after a point completes) marks the policy's removable points ``expired`` and
starts a ``retention`` job; the job (also ``POST /vault/retention/execute``) re-evaluates, deletes each removed
point's manifest from its destinations, marks the copies and the point ``deleted`` and starts garbage collection
(``retention_gc``) on those destinations. Nothing is removed automatically in recovery mode. The daily maintenance step
finishes expired points whose locks have passed and announces points about to expire.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    User,
    VaultDestination,
    VaultJob,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultRestore,
    VaultRestoreTest,
)
from sonara.services import audit
from sonara.services.vault import alerts, events, jobs, maintenance, registry

logger = logging.getLogger("sonara.vault.retention")

__all__ = [
    "RULES",
    "Decision",
    "apply_after_backup",
    "apply_rules",
    "execute",
    "plan",
    "point_keep_reasons",
    "preview",
    "start_execute",
]

UNLIMITED = -1
RULES = ("last", "hourly", "daily", "weekly", "monthly", "yearly")
LIVE = ("complete", "partial")
VERIFIED = ("integrity_verified", "sample_restore_passed", "full_restore_tested")
OPERATION_POINTS = ("operation", "upgrade")
OPEN_RESTORES = ("preview", "ready", "running")
OPEN_TESTS = ("queued", "running")
EXPIRING_WITHIN = timedelta(days=7)
REASON_LABELS = {
    "last": "One of the newest", "hourly": "Hourly", "daily": "Daily", "weekly": "Weekly", "monthly": "Monthly",
    "yearly": "Yearly", "within_days": "Within the kept days", "pinned": "Pinned", "protected": "Protected",
    "operation_point": "Before an operation (kept for a while)", "latest": "Newest point",
    "latest_verified": "Newest verified point", "latest_instance_backup": "Newest verified database backup",
    "in_use": "Used by a restore, test or check", "base_of_incremental": "Base of a kept incremental",
    "parent_of_incremental": "Parent of a kept incremental", "no_policy": "No retention policy applies",
    "one_off": "One-off backup (kept for a while)",
}  # fmt: skip


# --- restic's policy (research §6) ----------------------------------------------------------------------------------


def _ymdh(t: datetime, nr: int) -> int:
    return t.year * 1_000_000 + t.month * 10_000 + t.day * 100 + t.hour


def _ymd(t: datetime, nr: int) -> int:
    return t.year * 10_000 + t.month * 100 + t.day


def _yw(t: datetime, nr: int) -> int:
    year, week, _ = t.isocalendar()
    return year * 100 + week


def _ym(t: datetime, nr: int) -> int:
    return t.year * 100 + t.month


def _y(t: datetime, nr: int) -> int:
    return t.year


def _always(t: datetime, nr: int) -> int:
    return nr


_BUCKERS: dict[str, Callable[[datetime, int], int]] = {"last": _always, "hourly": _ymdh, "daily": _ymd,
                                                       "weekly": _yw, "monthly": _ym, "yearly": _y}  # fmt: skip


@dataclass
class _Bucket:
    count: int  # left to keep; -1 unlimited
    bucker: Callable[[datetime, int], int]
    reason: str
    last: int | None = None


def apply_rules(
    snapshots: Iterable[tuple[Any, datetime]], rules: dict[str, Any], zone: tzinfo
) -> dict[Any, list[str]]:
    """restic's ``ApplyPolicy`` for (id, time) pairs: the reasons each one is kept (empty: not kept by the rules).
    Times are bucketed in ``zone``. ``within_days`` counts back from the newest snapshot."""
    ordered = sorted(snapshots, key=lambda s: (s[1], str(s[0])), reverse=True)
    out: dict[Any, list[str]] = {ident: [] for ident, _ in ordered}
    if not ordered:
        return out
    buckets = [_Bucket(int(rules[name]), _BUCKERS[name], name) for name in RULES
               if isinstance(rules.get(name), int) and not isinstance(rules.get(name), bool)
               and (rules[name] > 0 or rules[name] == UNLIMITED)]  # fmt: skip
    within = rules.get("within_days")
    newest = ordered[0][1]
    last_index = len(ordered) - 1
    for nr, (ident, when) in enumerate(ordered):
        local = when.astimezone(zone)
        why: list[str] = []
        for bucket in buckets:
            if bucket.count > 0 or bucket.count == UNLIMITED:
                value = bucket.bucker(local, nr)
                if value != bucket.last or nr == last_index:
                    oldest = value == bucket.last and nr == last_index
                    why.append(f"oldest {bucket.reason}" if oldest else bucket.reason)
                    bucket.last = value
                    if bucket.count > 0:
                        bucket.count -= 1
        if isinstance(within, int) and within > 0 and when >= newest - timedelta(days=within):
            why.append("within_days")
        out[ident] = why
    return out


# --- the plan -------------------------------------------------------------------------------------------------------


@dataclass
class Decision:
    point: VaultRecoveryPoint
    group: str  # policy:<id>, deleted:<id>, operations, none
    keep: bool = True
    reasons: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    expires_at: datetime | None = None
    lock_until: datetime | None = None
    policy_name: str | None = None

    def out(self) -> dict[str, Any]:
        point = self.point
        return {"point_id": point.id, "policy_id": point.policy_id, "policy_name": self.policy_name,
                "from_deleted_policy": self.group.startswith("deleted:"), "group": self.group, "kind": point.kind,
                "status": point.status, "created_at": point.created_at, "verification": point.verification,
                "pinned": point.pinned, "keep": self.keep, "reasons": list(self.reasons),
                "blockers": list(self.blockers), "expires_at": self.expires_at,
                "removable": not self.keep and not self.blockers,
                "labels": [REASON_LABELS.get(r.removeprefix("oldest "), r) for r in self.reasons]}  # fmt: skip


def _zone(name: Any) -> tzinfo:
    try:
        return ZoneInfo(str(name or "UTC"))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return UTC


def _rules_for(db: Session, point: VaultRecoveryPoint, policies: dict[uuid.UUID, VaultPolicy],
               default_zone: str) -> tuple[str, dict[str, Any] | None, tzinfo]:  # fmt: skip
    """(group, retention rules or None, zone) governing a point."""
    if point.policy_id is not None and point.policy_id in policies:
        policy = policies[point.policy_id]
        zone = (policy.schedule or {}).get("timezone") or default_zone
        return f"policy:{policy.id}", dict(policy.retention or {}), _zone(zone)
    snapshot = point.retention_snapshot or {}
    if isinstance(snapshot, dict) and isinstance(snapshot.get("retention"), dict):
        return (f"deleted:{snapshot.get('policy_id') or 'unknown'}", dict(snapshot["retention"]),
                _zone(snapshot.get("timezone") or default_zone))  # fmt: skip
    return "none", None, _zone(default_zone)


def _in_use(db: Session) -> set[uuid.UUID]:
    used: set[uuid.UUID] = set()
    used.update(i for i in db.scalars(select(VaultRestore.point_id).where(VaultRestore.state.in_(OPEN_RESTORES)))
                if i is not None)  # fmt: skip
    used.update(i for i in db.scalars(select(VaultRestoreTest.point_id)
                                      .where(VaultRestoreTest.status.in_(OPEN_TESTS))) if i is not None)  # fmt: skip
    used.update(i for i in db.scalars(select(VaultJob.point_id).where(
        VaultJob.kind.in_(("verify", "restore", "restore_test")), VaultJob.status.in_(registry.JOB_ACTIVE)))
        if i is not None)  # fmt: skip
    return used


def _locks(db: Session, point_ids: list[uuid.UUID], now: datetime) -> dict[uuid.UUID, datetime]:
    if not point_ids:
        return {}
    rows = db.execute(select(VaultPointCopy.point_id, VaultPointCopy.retain_until)
                      .where(VaultPointCopy.point_id.in_(point_ids), VaultPointCopy.state != "deleted",
                             VaultPointCopy.retain_until > now))  # fmt: skip
    out: dict[uuid.UUID, datetime] = {}
    for point_id, until in rows:
        if until is not None and (point_id not in out or until > out[point_id]):
            out[point_id] = until
    return out


def plan(db: Session, *, policy_id: uuid.UUID | None = None, now: datetime | None = None) -> list[Decision]:
    """Decide every point that can still be removed (live and expired ones), newest first. ``policy_id`` limits the
    answer to that policy's points (the whole instance is still read for chains and instance-wide keeps)."""
    from sonara.services.vault import config

    now = now or utcnow()
    settings = config.settings(db)
    default_zone = settings.timezone or "UTC"
    operation_days = int(settings.operation_points_days or 30)
    points = list(db.scalars(select(VaultRecoveryPoint).where(VaultRecoveryPoint.status.in_((*LIVE, "expired",
                                                                                             "creating")))
                             .order_by(VaultRecoveryPoint.created_at.desc())))  # fmt: skip
    policies = {p.id: p for p in db.scalars(select(VaultPolicy))}
    decisions: dict[uuid.UUID, Decision] = {}
    groups: dict[str, list[Decision]] = {}
    rules_by_group: dict[str, tuple[dict[str, Any] | None, tzinfo]] = {}
    seeds: set[uuid.UUID] = set()  # points whose chain must stay (kept or still being written)
    for point in points:
        if point.status == "creating":
            seeds.add(point.id)
            continue
        group, rules, zone = _rules_for(db, point, policies, default_zone)
        if point.kind in OPERATION_POINTS:
            group = "operations"
        elif rules is None and point.kind != "legacy":
            group = "one-off"
        name = policies[point.policy_id].name if point.policy_id in policies else None
        snapshot_name = (point.retention_snapshot or {}).get("policy_name")
        decision = Decision(
            point, group, keep=False, policy_name=name or (str(snapshot_name) if snapshot_name else None)
        )
        decisions[point.id] = decision
        groups.setdefault(group, []).append(decision)
        rules_by_group.setdefault(group, (rules, zone))
    # rules, per group
    for group, members in groups.items():
        rules, zone = rules_by_group[group]
        live = [d for d in members if d.point.status in LIVE]
        if group in ("operations", "one-off"):
            for d in members:
                d.expires_at = d.point.created_at + timedelta(days=operation_days)
                if d.expires_at > now and d.point.status in LIVE:
                    d.reasons.append("operation_point" if group == "operations" else "one_off")
            continue
        if rules is None:
            for d in live:
                d.reasons.append("no_policy")
            continue
        kept = apply_rules(((d.point.id, d.point.created_at) for d in live), rules, zone)
        for d in live:
            d.reasons.extend(kept.get(d.point.id, []))
        complete = [d for d in live if d.point.status == "complete"]
        if complete:
            complete[0].reasons.append("latest")
        min_verified = rules.get("min_verified", 1)
        wanted = max(1, int(min_verified)) if isinstance(min_verified, int) else 1
        for d in [d for d in live if d.point.verification in VERIFIED][:wanted]:
            d.reasons.append("latest_verified")
    # instance-wide and per-point keeps
    newest_db = next((d for d in sorted(decisions.values(), key=lambda d: d.point.created_at, reverse=True)
                      if d.point.status in LIVE and d.point.verification in VERIFIED
                      and "database" in (d.point.categories or [])), None)  # fmt: skip
    if newest_db is not None:
        newest_db.reasons.append("latest_instance_backup")
    used = _in_use(db)
    for d in decisions.values():
        point = d.point
        if point.pinned:
            d.reasons.append("pinned")
        if point.protected_until is not None and point.protected_until > now:
            d.reasons.append("protected")
        if point.id in used:
            d.reasons.append("in_use")
    # chains: what kept or in-progress points build on
    seeds.update(i for i, d in decisions.items() if d.reasons)
    by_id = {p.id: p for p in points}
    pending = list(seeds)
    visited: set[uuid.UUID] = set()
    while pending:
        current_id = pending.pop()
        if current_id in visited:
            continue
        visited.add(current_id)
        current = by_id.get(current_id) or db.get(VaultRecoveryPoint, current_id)
        if current is None:
            continue
        for link, reason in (
            (current.parent_id, "parent_of_incremental"),
            (current.base_id, "base_of_incremental"),
        ):
            if link is None:
                continue
            target = decisions.get(link)
            if target is not None and reason not in target.reasons:
                target.reasons.append(reason)
            pending.append(link)
    # results
    locks = _locks(db, list(decisions), now)
    for d in decisions.values():
        d.keep = bool(d.reasons)
        if not d.keep:
            lock = locks.get(d.point.id)
            if lock is not None:
                d.blockers.append("provider_lock")
                d.lock_until = lock
            d.expires_at = lock or (d.point.expires_at if d.point.status == "expired" and d.point.expires_at
                                    else now)  # fmt: skip
        elif d.group in ("operations", "one-off"):
            if set(d.reasons) - {"operation_point", "one_off"}:  # kept for another reason too: not going then
                d.expires_at = None
        else:
            protected = d.point.protected_until
            if d.reasons == ["protected"] and protected is not None:
                d.expires_at = protected
            elif d.point.status == "expired":
                d.expires_at = d.point.expires_at
            else:
                d.expires_at = None
    out = sorted(decisions.values(), key=lambda d: d.point.created_at, reverse=True)
    if policy_id is not None:
        out = [d for d in out if d.point.policy_id == policy_id or d.group == f"deleted:{policy_id}"]
    return out


def preview(db: Session, *, policy_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """What retention would keep and expire now, per point: ``{"point_id", "keep", "reasons"}``; all policies when
    ``policy_id`` is ``None``."""
    return [d.out() for d in plan(db, policy_id=policy_id)]


def point_keep_reasons(db: Session, point_id: uuid.UUID) -> list[str]:
    """Why a point is kept: the rules (``last``, ``hourly``, ``daily``, ``weekly``, ``monthly``, ``yearly``, with
    ``oldest …`` for a bucket's oldest point, ``within_days``) and Sonara's keeps (``pinned``, ``protected``,
    ``operation_point``, ``latest``, ``latest_verified``, ``latest_instance_backup``, ``in_use``,
    ``base_of_incremental``, ``parent_of_incremental``, ``one_off``, ``no_policy``; labels in :data:`REASON_LABELS`).
    Empty when
    retention would remove it (or it is already deleted)."""
    for decision in plan(db):
        if decision.point.id == point_id:
            return list(decision.reasons)
    return []


# --- expiry and removal ---------------------------------------------------------------------------------------------


def _expire(db: Session, decisions: list[Decision], now: datetime) -> int:
    count = 0
    for d in decisions:
        if not d.keep and d.point.status in LIVE:
            d.point.status = "expired"
            d.point.expires_at = d.lock_until or now
            count += 1
    db.flush()
    return count


def _recovery_mode(db: Session) -> bool:
    from sonara.services.vault import policies_schedule

    return policies_schedule.recovery_mode_active(db)


def start_execute(
    db: Session, *, policy_id: uuid.UUID | None, origin: str, actor_id: uuid.UUID | None
) -> VaultJob:
    """Queue the ``retention`` job (one per policy, or one for everything)."""
    key = f"retention:{policy_id or 'all'}"
    job, _ = jobs.create_or_get(db, "retention", job_key=key, origin=origin, actor_id=actor_id,
                                params={"policy_id": str(policy_id) if policy_id else None}, policy_id=policy_id)  # fmt: skip
    return job


def apply_after_backup(db: Session, policy_id: uuid.UUID) -> None:
    """Expire the policy's points its retention no longer keeps (``status="expired"``, ``expires_at`` set); their
    objects become garbage once no other point uses them. Called by the engine after a point completes."""
    if _recovery_mode(db):
        return
    now = utcnow()
    decisions = plan(db, policy_id=policy_id, now=now)
    _expire(db, decisions, now)
    if any(not d.keep and not d.blockers for d in decisions):
        start_execute(db, policy_id=policy_id, origin="system", actor_id=None)


def _delete_copy(db: Session, copy: VaultPointCopy, destination: VaultDestination) -> str | None:
    """Delete one copy's manifest from its destination; None when done, else the error."""
    from sonara.services.vault.store import ObjectMissing, StoreError, open_store

    if not destination.enabled:
        return "destination_disabled"
    try:
        store = open_store(db, destination)
        if copy.manifest_name:
            found = store.head(copy.manifest_name)
            if found is not None:
                store.delete(copy.manifest_name, version_id=found.version_id, size=found.size)
    except ObjectMissing:
        pass
    except StoreError as exc:
        return type(exc).__name__
    copy.state = "deleted"
    return None


def execute(db: Session, *, policy_id: uuid.UUID | None = None, actor: User | None = None,
            checkpoint: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:  # fmt: skip
    """Re-evaluate, expire, delete removable points' manifests and mark them deleted, then queue garbage collection
    on the destinations touched. Returns counts."""
    from sonara.services.vault import retention_gc

    now = utcnow()
    decisions = plan(db, policy_id=policy_id, now=now)
    expired = _expire(db, decisions, now)
    removable = [d for d in decisions if not d.keep and not d.blockers and d.point.status == "expired"]
    deleted, failed, touched = 0, 0, set()
    for d in removable:
        copies = list(db.scalars(select(VaultPointCopy).where(VaultPointCopy.point_id == d.point.id,
                                                              VaultPointCopy.state != "deleted")))  # fmt: skip
        errors = []
        for copy in copies:
            destination = db.get(VaultDestination, copy.destination_id)
            if destination is None:
                continue
            error = _delete_copy(db, copy, destination)
            if error is None:
                touched.add(destination.id)
            else:
                errors.append(error)
        if errors:
            failed += 1
            d.point.error = "Retention couldn't remove every copy yet; it tries again."
        else:
            d.point.status = "deleted"
            d.point.pinned = False
            deleted += 1
            events.publish(db, "vault.point", {"point_id": d.point.id, "status": "deleted",
                                               "verification": d.point.verification,
                                               "policy_id": d.point.policy_id})  # fmt: skip
        db.flush()
        if checkpoint is not None:
            checkpoint({"deleted": deleted, "failed": failed})
    for destination_id in touched:
        retention_gc.start(db, destination_id, origin="system", actor_id=actor.id if actor else None)
    blocked = sum(1 for d in decisions if not d.keep and d.blockers)
    result = {"expired": expired, "deleted": deleted, "failed": failed, "waiting_for_lock": blocked,
              "gc_destinations": len(touched)}  # fmt: skip
    if deleted or expired or failed:
        audit.record(db, "vault.retention.execute", actor=actor, target_type="vault_policy", target_id=policy_id,
                     details=result)  # fmt: skip
    return result


def _job(ctx: jobs.JobContext) -> dict[str, Any]:
    if _recovery_mode(ctx.db):
        ctx.wait(
            "recovery_mode", retry_in=timedelta(hours=1), detail="Retention waits while recovery mode is on."
        )
    raw = ctx.params.get("policy_id")
    policy_id = uuid.UUID(str(raw)) if raw else None
    actor = ctx.db.get(User, ctx.job.created_by_id) if ctx.job.created_by_id else None
    ctx.step("retention")

    def progress(counts: dict[str, Any]) -> None:
        ctx.checkpoint(**counts)

    return execute(ctx.db, policy_id=policy_id, actor=actor, checkpoint=progress)


# --- the daily pass -------------------------------------------------------------------------------------------------


def _expiring(db: Session, decisions: list[Decision], now: datetime) -> int:
    """Announce unpinned points that will go within 7 days and are their group's newest verified point (once)."""
    sent = 0
    newest: dict[str, Decision] = {}
    for d in decisions:  # newest first
        if d.point.status in LIVE and d.point.verification in VERIFIED and d.group not in newest:
            newest[d.group] = d
    for d in newest.values():
        point = d.point
        if point.pinned or d.expires_at is None or not now < d.expires_at <= now + EXPIRING_WITHIN:
            continue
        policy = db.get(VaultPolicy, point.policy_id) if point.policy_id else None
        name = policy.name if policy else (point.retention_snapshot or {}).get("policy_name")
        _, opened = alerts.open_alert(db, "point_expiring", ("point", str(point.id)),
                                      "A verified recovery point will be removed soon; pin it to keep it.",
                                      details={"expires_at": d.expires_at.isoformat(), "kind": point.kind})  # fmt: skip
        if opened:
            events.emit(db, "vault.recovery_point_expiring", {"point_id": point.id, "policy_id": point.policy_id,
                                                              "policy_name": name, "kind": point.kind,
                                                              "expires_at": d.expires_at, "pinned": point.pinned})  # fmt: skip
            sent += 1
    return sent


def daily(db: Session) -> dict[str, Any]:
    """The ``vault.maintenance`` step: expire what retention lets go, queue removal where something can be removed,
    announce expiring points."""
    if _recovery_mode(db):
        return {"skipped": "recovery_mode"}
    now = utcnow()
    decisions = plan(db, now=now)
    expired = _expire(db, decisions, now)
    groups = {d.point.policy_id for d in decisions if not d.keep and not d.blockers}
    for policy_id in groups:
        start_execute(db, policy_id=policy_id, origin="system", actor_id=None)
    for alert in alerts.list_open(db, kinds=["point_expiring"]):
        point = db.get(VaultRecoveryPoint, uuid.UUID(alert.subject_id)) if alert.subject_id else None
        if point is None or point.pinned or point.status not in LIVE:
            alerts.resolve(db, "point_expiring", ("point", alert.subject_id))
    return {"expired": expired, "jobs": len(groups), "expiring": _expiring(db, decisions, now)}


jobs.register("retention", _job)
maintenance.register("retention.daily", daily, order=40)
