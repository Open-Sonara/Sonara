"""When Vault policies run (owner: policies builder, decisions §7): one ``scheduled_tasks`` row per enabled,
scheduled policy (``task_name="vault.policy"``, ``entity_id`` = the policy), its next run, skips, missed runs and
overdue policies.

**Schedules** are Sonara Flow schedule configs (``services/flow/schedule.py``: ``mode`` ``interval`` | ``hourly`` |
``daily`` | ``weekly`` | ``monthly`` | ``quarterly`` | ``yearly`` | ``cron``, with ``time``, ``days``,
``day_of_month``, ``month_of_quarter``, ``month``, ``every_minutes``, ``minute``, ``cron``) plus ``manual`` (never
scheduled), ``timezone`` (null: the ``vault.timezone`` setting), ``jitter_s`` (a fixed delay of ``crc32(policy id) %
jitter_s`` seconds, so policies due at the same minute don't all start together, and the same delay every time) and
``catch_up`` (after downtime, run once for the runs that were
missed; off: record the late run as skipped and wait for the next one).

**Claiming** (``scheduling.claim_due`` calls :func:`claim` for ``vault.policy`` rows): the next run is computed
again from the schedule in its time zone (never ``interval_seconds``, which only says roughly how often for the
row's CHECK), then the run starts unless it must be skipped: another backup of the policy is still active
(``overlap``), recovery mode is on (``recovery_mode``) or the run is late and catch-up is off (``missed``). Skips and
missed runs are counted in ``vault_policies.state`` (``skipped``, ``missed``, ``last_skipped_at``,
``last_skip_reason``, ``next_run_at``); the backup engine records runs and successes there.

**Overdue** (:func:`check_overdue`, from the scheduler's tick at most once a minute): an enabled scheduled policy with
no successful backup within 1.5 times its interval (or its RPO, when shorter) opens the ``backup_overdue`` alert and emits
``vault.backup_overdue`` once per overdue period; a success resolves it.
"""

from __future__ import annotations

import itertools
import logging
import time
import uuid
import zlib
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ScheduledTask, VaultJob, VaultPolicy, VaultRecoveryPoint
from sonara.services.flow import schedule as flow_schedule
from sonara.services.vault import maintenance, registry

logger = logging.getLogger("sonara.vault.schedule")

TASK = "vault.policy"
SCHEDULE_MODES = ("manual", "interval", "hourly", "daily", "weekly", "monthly", "quarterly", "yearly", "cron")
SCHEDULE_KEYS = ("mode", "time", "days", "day_of_month", "month", "month_of_quarter", "every_minutes", "minute",
                 "cron", "timezone", "jitter_s", "catch_up")  # fmt: skip
MIN_EVERY_MINUTES = 15
MAX_JITTER_S = 6 * 3600
OVERDUE_FACTOR = 1.5
OVERDUE_CHECK_EVERY_S = 60.0
_last_overdue_check = 0.0

__all__ = [
    "SCHEDULE_KEYS",
    "SCHEDULE_MODES",
    "TASK",
    "check_overdue",
    "claim",
    "describe",
    "effective_config",
    "expected_interval",
    "jitter",
    "next_fire",
    "record_skip",
    "recovery_mode_active",
    "remove",
    "sync",
    "sync_all",
    "upcoming",
    "validate",
]


# --- configuration --------------------------------------------------------------------------------------------------


def validate(value: Any) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """A policy's ``schedule``, normalized, and the problems (field → messages, keys ``schedule.<key>``)."""
    problems: dict[str, list[str]] = {}
    if value is None:
        value = {"mode": "manual"}
    if not isinstance(value, dict):
        return {}, {"schedule": ["An object."]}
    unknown = sorted(set(value) - set(SCHEDULE_KEYS))
    for key in unknown:
        problems[f"schedule.{key}"] = ["Unknown field."]
    config = {k: v for k, v in value.items() if k in SCHEDULE_KEYS}
    mode = config.get("mode") or "daily"
    config["mode"] = mode
    if mode not in SCHEDULE_MODES:
        problems["schedule.mode"] = [f"One of {', '.join(SCHEDULE_MODES)}."]
        return config, problems
    timezone = config.get("timezone")
    if timezone is not None and (not isinstance(timezone, str) or not timezone.strip()):
        problems["schedule.timezone"] = [
            "A time zone name like Europe/Berlin, or null for the Vault setting."
        ]
    jitter_s = config.get("jitter_s", 0)
    if isinstance(jitter_s, bool) or not isinstance(jitter_s, int) or not 0 <= jitter_s <= MAX_JITTER_S:
        problems["schedule.jitter_s"] = [f"Seconds between 0 and {MAX_JITTER_S}."]
    catch_up = config.get("catch_up", True)
    if not isinstance(catch_up, bool):
        problems["schedule.catch_up"] = ["true or false."]
    config["jitter_s"] = jitter_s if isinstance(jitter_s, int) and not isinstance(jitter_s, bool) else 0
    config["catch_up"] = catch_up if isinstance(catch_up, bool) else True
    if mode == "manual":
        return config, problems
    for key, low, high in (
        ("every_minutes", MIN_EVERY_MINUTES, 10080),
        ("minute", 0, 59),
        ("day_of_month", 1, 31),
        ("month", 1, 12),
        ("month_of_quarter", 1, 3),
    ):
        if key in config and config[key] is not None:
            item = config[key]
            if isinstance(item, bool) or not isinstance(item, int) or not low <= item <= high:
                problems[f"schedule.{key}"] = [f"A whole number from {low} to {high}."]
    if mode == "interval" and config.get("every_minutes") is None:
        problems["schedule.every_minutes"] = [f"A whole number from {MIN_EVERY_MINUTES} to 10080."]
    for key, message in flow_schedule.problems({**config, "timezone": timezone or "UTC"}):
        problems.setdefault(f"schedule.{key}" if key else "schedule", []).append(message)
    if not problems and isinstance(jitter_s, int) and jitter_s:
        every = expected_interval(config, utcnow())
        if every is not None and jitter_s * 2 > every.total_seconds():
            problems["schedule.jitter_s"] = ["At most half the time between runs."]
    return config, problems


def _timezone(db: Session, policy: VaultPolicy) -> str:
    zone = (policy.schedule or {}).get("timezone")
    if zone:
        return str(zone)
    from sonara.services.vault import config

    return config.settings(db).timezone or "UTC"


def effective_config(db: Session, policy: VaultPolicy) -> dict[str, Any]:
    """The schedule with its time zone filled in (the policy's or the ``vault.timezone`` setting)."""
    return {**(policy.schedule or {}), "timezone": _timezone(db, policy)}


def is_scheduled(policy: VaultPolicy) -> bool:
    return bool(
        policy.enabled
        and not policy.needs_review
        and (policy.schedule or {}).get("mode", "manual") != "manual"
    )


def jitter(policy: VaultPolicy) -> int:
    """The policy's fixed delay in seconds: ``crc32(policy id) % jitter_s`` (0 without jitter)."""
    spread = int((policy.schedule or {}).get("jitter_s") or 0)
    return zlib.crc32(str(policy.id).encode()) % spread if spread > 0 else 0


def _anchor(config: dict[str, Any], policy: VaultPolicy) -> datetime | None:
    if config.get("mode") != "interval":
        return None
    created = policy.created_at or utcnow()
    return created.replace(second=0, microsecond=0)


def next_fire(config: dict[str, Any], policy: VaultPolicy, after: datetime) -> datetime | None:
    """The first run time (a schedule slot plus the policy's jitter) strictly after ``after``, in UTC."""
    if config.get("mode", "manual") == "manual":
        return None
    delay = timedelta(seconds=jitter(policy))
    slot = flow_schedule.next_run(config, after - delay, anchor=_anchor(config, policy))
    return slot + delay if slot is not None else None


def expected_interval(config: dict[str, Any], now: datetime) -> timedelta | None:
    """How long the schedule may go between runs: the longest gap among its next eight runs (None for manual)."""
    if config.get("mode", "manual") == "manual":
        return None
    config = {**config, "timezone": config.get("timezone") or "UTC"}
    times: list[datetime] = []
    cursor = now
    for _ in range(9):
        upcoming_run = flow_schedule.next_run(config, cursor)
        if upcoming_run is None:
            break
        times.append(upcoming_run)
        cursor = upcoming_run
    if len(times) < 2:
        return None
    return max(b - a for a, b in itertools.pairwise(times))


def describe(db: Session, policy: VaultPolicy) -> str:
    config = effective_config(db, policy)
    if config.get("mode", "manual") == "manual":
        return "Manually"
    return flow_schedule.describe(config)


# --- rows -----------------------------------------------------------------------------------------------------------


def _row(db: Session, policy_id: uuid.UUID) -> ScheduledTask | None:
    return db.scalar(
        select(ScheduledTask).where(ScheduledTask.task_name == TASK, ScheduledTask.entity_id == policy_id)
    )


def sync(db: Session, policy: VaultPolicy, *, now: datetime | None = None) -> ScheduledTask | None:
    """Keep the policy's ``scheduled_tasks`` row in step with it: present while it is enabled, reviewed and
    scheduled (next run recomputed, except that a run already due stays due), gone otherwise. Updates
    ``state.next_run_at``."""
    now = now or utcnow()
    row = _row(db, policy.id)
    state = dict(policy.state or {})
    if not is_scheduled(policy):
        if row is not None:
            db.delete(row)
        state["next_run_at"] = None
        policy.state = state
        db.flush()
        return None
    config = effective_config(db, policy)
    next_at = next_fire(config, policy, now)
    every = expected_interval(config, now)
    interval_s = max(60, int(every.total_seconds())) if every is not None else 86400
    if next_at is None:
        if row is not None:
            db.delete(row)
        state["next_run_at"] = None
        policy.state = state
        db.flush()
        return None
    if row is None:
        row = ScheduledTask(task_name=TASK, entity_id=policy.id, interval_seconds=interval_s, enabled=True,
                            next_run_at=next_at)  # fmt: skip
        db.add(row)
    else:
        if row.enabled and row.next_run_at is not None and row.next_run_at <= now:
            next_at = row.next_run_at  # a run that is due stays due (the scheduler claims it next)
        row.interval_seconds, row.cron, row.enabled, row.next_run_at = interval_s, None, True, next_at
    state["next_run_at"] = next_at.isoformat()
    policy.state = state
    db.flush()
    return row


def remove(db: Session, policy_id: uuid.UUID) -> None:
    db.execute(
        delete(ScheduledTask).where(ScheduledTask.task_name == TASK, ScheduledTask.entity_id == policy_id)
    )


def sync_all(db: Session) -> dict[str, Any]:
    """Resync every policy's row (the daily maintenance pass: the ``vault.timezone`` setting may have changed) and
    drop rows of policies that no longer exist."""
    synced = 0
    for policy in db.scalars(select(VaultPolicy)):
        sync(db, policy)
        synced += 1
    orphans = db.execute(
        delete(ScheduledTask).where(
            ScheduledTask.task_name == TASK,
            ScheduledTask.entity_id.not_in(select(VaultPolicy.id)),
        )
    ).rowcount  # type: ignore[attr-defined]
    return {"synced": synced, "orphans_removed": int(orphans or 0)}


# --- claiming -------------------------------------------------------------------------------------------------------


def recovery_mode_active(db: Session) -> bool:
    """Whether recovery mode is on (False while the recovery builder's part isn't merged)."""
    from sonara.services.vault import recovery_mode

    try:
        return bool(recovery_mode.is_active(db))
    except NotImplementedError:  # the recovery builder's part isn't merged
        return False


def _active_backup(db: Session, policy_id: uuid.UUID) -> bool:
    found = db.scalar(select(VaultJob.id).where(VaultJob.kind == "backup", VaultJob.policy_id == policy_id,
                                                VaultJob.status.in_(registry.JOB_ACTIVE)).limit(1))  # fmt: skip
    return found is not None


def _grace(every: timedelta | None) -> timedelta:
    """How late a run may start and still count as on time (after that it is a catch-up)."""
    if every is None:
        return timedelta(minutes=15)
    return min(timedelta(hours=1), max(timedelta(minutes=5), every / 4))


def _count_slots(config: dict[str, Any], policy: VaultPolicy, after: datetime, until: datetime) -> int:
    """Runs due strictly after ``after`` up to ``until`` (at most 1,000 counted)."""
    count, cursor = 0, after
    while count < 1000:
        nxt = next_fire(config, policy, cursor)
        if nxt is None or nxt > until:
            break
        count += 1
        cursor = nxt
    return count


def record_skip(db: Session, policy: VaultPolicy, reason: str, *, now: datetime | None = None) -> None:
    """Count a run that came due and wasn't started (``overlap``, ``missed``, ``recovery_mode``…) in the policy's
    state. The engine calls it too when it refuses a run (for example an overlap it finds itself)."""
    now = now or utcnow()
    state = dict(policy.state or {})
    state["skipped"] = int(state.get("skipped") or 0) + 1
    state["last_skipped_at"] = now.isoformat()
    state["last_skip_reason"] = reason[:64]
    policy.state = state
    db.flush()


def claim(db: Session, row: ScheduledTask, now: datetime) -> tuple[datetime, bool]:
    """``scheduling.claim_due``'s rule for ``vault.policy`` rows: (the row's next run, whether to start the run now).
    Records skips and missed runs on the policy."""
    policy = db.get(VaultPolicy, row.entity_id) if row.entity_id is not None else None
    if policy is None or not is_scheduled(policy):
        row.enabled = False
        return now + timedelta(days=1), False
    config = effective_config(db, policy)
    scheduled = row.next_run_at
    next_at = next_fire(config, policy, now) or now + timedelta(days=1)
    every = expected_interval(config, now)
    state = dict(policy.state or {})
    missed = _count_slots(config, policy, scheduled, now) if scheduled is not None else 0
    if missed:
        state["missed"] = int(state.get("missed") or 0) + missed
        state["last_missed_at"] = now.isoformat()
    state["next_run_at"] = next_at.isoformat()
    policy.state = state
    late = scheduled is not None and now - scheduled > _grace(every)
    reason: str | None = None
    if recovery_mode_active(db):
        reason = "recovery_mode"
    elif _active_backup(db, policy.id):
        reason = "overlap"
    elif late and not bool((policy.schedule or {}).get("catch_up", True)):
        reason = "missed"
    if reason is not None:
        record_skip(db, policy, reason, now=now)
        logger.info(
            "scheduled Vault policy run skipped", extra={"policy_id": str(policy.id), "reason": reason}
        )
        return next_at, False
    if late:
        state = dict(policy.state or {})
        state["last_catch_up_at"] = now.isoformat()
        policy.state = state
    db.flush()
    return next_at, True


# --- overdue --------------------------------------------------------------------------------------------------------


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def last_success(db: Session, policies: list[VaultPolicy]) -> dict[uuid.UUID, datetime | None]:
    """Each policy's last successful backup: ``state.last_success_at`` or its newest complete point."""
    ids = [p.id for p in policies]
    newest: dict[uuid.UUID, datetime | None] = {}
    if ids:
        rows = db.execute(select(VaultRecoveryPoint.policy_id, func.max(func.coalesce(
            VaultRecoveryPoint.completed_at, VaultRecoveryPoint.created_at)))
            .where(VaultRecoveryPoint.policy_id.in_(ids), VaultRecoveryPoint.status == "complete")
            .group_by(VaultRecoveryPoint.policy_id))  # fmt: skip
        newest = {row[0]: row[1] for row in rows if row[0] is not None}
    out: dict[uuid.UUID, datetime | None] = {}
    for policy in policies:
        candidates = [
            t for t in (_parse((policy.state or {}).get("last_success_at")), newest.get(policy.id)) if t
        ]
        out[policy.id] = max(candidates) if candidates else None
    return out


def overdue_status(
    db: Session, policy: VaultPolicy, success: datetime | None, now: datetime
) -> dict[str, Any]:
    """``{overdue, threshold_minutes, expected_every_minutes, since}`` for an enabled scheduled policy."""
    config = effective_config(db, policy)
    every = expected_interval(config, now)
    if every is None or not is_scheduled(policy):
        return {"overdue": False, "threshold_minutes": None, "expected_every_minutes": None, "since": None}
    threshold = every * OVERDUE_FACTOR
    if policy.rpo_minutes:
        threshold = min(threshold, timedelta(minutes=policy.rpo_minutes))
    since = success or policy.created_at or now
    overdue = now - since > threshold
    return {"overdue": overdue, "threshold_minutes": int(threshold.total_seconds() // 60),
            "expected_every_minutes": int(every.total_seconds() // 60), "since": since}  # fmt: skip


def check_overdue(db: Session, *, now: datetime | None = None, force: bool = False) -> int:
    """Open ``backup_overdue`` (and emit ``vault.backup_overdue`` once) for overdue policies, resolve it for the
    others. Cheap: one query for the enabled policies, one for their newest points; runs at most once a minute per
    process unless ``force``. Returns the number of overdue policies."""
    global _last_overdue_check
    if not force and time.monotonic() - _last_overdue_check < OVERDUE_CHECK_EVERY_S:
        return 0
    _last_overdue_check = time.monotonic()
    from sonara.services.vault import alerts, events

    now = now or utcnow()
    policies = [
        p for p in db.scalars(select(VaultPolicy).where(VaultPolicy.enabled.is_(True))) if is_scheduled(p)
    ]
    successes = last_success(db, policies)
    overdue = 0
    for policy in policies:
        status = overdue_status(db, policy, successes.get(policy.id), now)
        subject = ("policy", str(policy.id))
        if not status["overdue"]:
            alerts.resolve(db, "backup_overdue", subject)
            continue
        overdue += 1
        minutes = int((now - status["since"]).total_seconds() // 60)
        _, opened = alerts.open_alert(
            db, "backup_overdue", subject,
            f"The policy “{policy.name}” has no successful backup for {minutes // 60} h {minutes % 60} min.",
            details={"overdue_minutes": minutes, "threshold_minutes": status["threshold_minutes"]},
        )  # fmt: skip
        if opened:
            success = successes.get(policy.id)
            events.emit(db, "vault.backup_overdue", {
                "policy_id": str(policy.id), "policy_name": policy.name,
                "last_success_at": success.isoformat() if success else None, "overdue_minutes": minutes,
                "expected_every_minutes": status["expected_every_minutes"]})  # fmt: skip
    db.flush()
    return overdue


def reset_overdue_throttle() -> None:
    """Tests: let the next :func:`check_overdue` run at once."""
    global _last_overdue_check
    _last_overdue_check = 0.0


# --- the Scheduled Backups page -------------------------------------------------------------------------------------


def upcoming(db: Session, *, runs: int = 3, now: datetime | None = None) -> list[dict[str, Any]]:
    """Every policy with its schedule: the next ``runs`` run times, time zone, jitter, catch-up, overdue state and
    the state counters, sorted by the next run (manual and disabled policies last)."""
    now = now or utcnow()
    policies = list(db.scalars(select(VaultPolicy).order_by(VaultPolicy.name)))
    successes = last_success(db, policies)
    items: list[dict[str, Any]] = []
    for policy in policies:
        config = effective_config(db, policy)
        times: list[datetime] = []
        if is_scheduled(policy):
            cursor = now
            for _ in range(max(1, min(runs, 10))):
                nxt = next_fire(config, policy, cursor)
                if nxt is None:
                    break
                times.append(nxt)
                cursor = nxt
        status = overdue_status(db, policy, successes.get(policy.id), now)
        state = policy.state or {}
        items.append({
            "policy_id": policy.id, "policy_name": policy.name, "enabled": policy.enabled,
            "needs_review": policy.needs_review, "mode": config.get("mode", "manual"),
            "description": describe(db, policy), "timezone": config["timezone"],
            "jitter_s": int(config.get("jitter_s") or 0), "jitter_applied_s": jitter(policy),
            "catch_up": bool(config.get("catch_up", True)), "next_runs": times,
            "last_success_at": successes.get(policy.id), "overdue": status["overdue"],
            "expected_every_minutes": status["expected_every_minutes"],
            "missed": int(state.get("missed") or 0), "skipped": int(state.get("skipped") or 0),
            "last_skipped_at": state.get("last_skipped_at"), "last_skip_reason": state.get("last_skip_reason"),
            "last_run_at": state.get("last_run_at"), "last_failure_at": state.get("last_failure_at"),
        })  # fmt: skip
    far = now + timedelta(days=36500)
    items.sort(key=lambda i: (i["next_runs"][0] if i["next_runs"] else far, i["policy_name"].casefold()))
    return items


maintenance.register("schedule.sync", sync_all, order=20)
