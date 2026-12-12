"""Sonara Vault notifications (Phase 40, spec §55.36): the rules of category ``vault`` (``CATEGORY_HOOKS["vault"]``)
and its digest.

* **Severities** ``info`` < ``warning`` < ``critical`` (``data.severity``, set by ``events.notify_admins`` and
  ``events.notify_user``). A notification below the person's threshold isn't sent: their choice (``GET/PUT
  /vault/notifications``), else the server's ``vault.notification_min_severity``. Critical ones, and the events in
  :data:`ALWAYS` (an operation stopped by protection, a recovery objective missed), always pass the threshold.
* **Digests**: while a person gets ``vault`` as a daily or weekly digest (server default ``vault.digest_frequency``,
  "off" by default: everything is sent at once), a notification is held only when it names an event the digest counts
  (``data.event`` in :data:`SUMMARIZED`) and isn't critical; anything else is sent at once, so nothing is held that the
  digest wouldn't mention (QD14). The digest pass (a step of the daily ``vault.maintenance``) counts what the durable
  tables say happened since the person's last digest: for ``vault.manage`` holders the server's backups,
  verifications, restore tests and points about to expire; for everyone their own restores. An empty period sends
  nothing.
* **Muting**: Sonara has no rule that lets a category reach someone who muted it (only ``account`` can't be muted), so
  a person who mutes ``vault`` gets none of it, critical items included; the Vault center's open alerts still show
  them. (Decided for VX25: muting stays the person's choice.)
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow

if TYPE_CHECKING:
    from sonara.models import User

SEVERITIES = ("info", "warning", "critical")
PREFS_KEY = "vault_notifications"
PERIODS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
SLACK = timedelta(hours=2)  # maintenance runs once a day: don't skip a day for a late run
MAX_PEOPLE = 500
EXPIRING_WITHIN = timedelta(days=7)

# events always sent at once and never below a threshold: they ask for someone to act now
ALWAYS = frozenset({"vault.protection_blocked", "vault.recovery_objective_violated"})
# (count key, hook events it summarizes, one, many, managers only)
LINES: tuple[tuple[str, tuple[str, ...], str, str, bool], ...] = (
    ("backups_completed", ("vault.backup_completed", "vault.recovery_point_created"), "1 backup completed",
     "{n} backups completed", True),
    ("backups_failed", ("vault.backup_failed",), "1 backup failed", "{n} backups failed", True),
    ("verifications_passed", ("vault.verification_completed",), "1 recovery point verified",
     "{n} recovery points verified", True),
    ("verifications_failed", ("vault.verification_failed",), "1 verification failed", "{n} verifications failed",
     True),
    ("restore_tests_passed", ("vault.restore_test_completed",), "1 restore test passed", "{n} restore tests passed",
     True),
    ("restore_tests_failed", ("vault.restore_test_failed",), "1 restore test failed", "{n} restore tests failed",
     True),
    ("points_expiring", ("vault.recovery_point_expiring",), "1 recovery point expires within a week",
     "{n} recovery points expire within a week", True),
    ("restores_finished", ("vault.restore_completed", "vault.restore_failed"), "1 of your restores finished",
     "{n} of your restores finished", False),
)  # fmt: skip
SUMMARIZED = frozenset(e for _, events, *_ in LINES for e in events)

__all__ = [
    "SEVERITIES",
    "SUMMARIZED",
    "counts",
    "run",
    "settings_for",
    "summarizes",
    "update_settings",
    "wanted",
]


# --- the category's rules ------------------------------------------------------------------------------------------


def _prefs(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    from sonara.models import UserPreferences

    prefs = db.get(UserPreferences, user_id)
    value = (prefs.preferences or {}).get(PREFS_KEY) if prefs else None
    return dict(value) if isinstance(value, dict) else {}


def _save_prefs(db: Session, user_id: uuid.UUID, data: dict[str, Any]) -> None:
    from sonara.models import UserPreferences

    prefs = db.get(UserPreferences, user_id)
    if prefs is None:
        prefs = UserPreferences(user_id=user_id)
        db.add(prefs)
    prefs.preferences = {**(prefs.preferences or {}), PREFS_KEY: data}
    db.flush()


def _server(db: Session) -> Any:
    from sonara.services.vault import config

    return config.settings(db)


def min_severity(db: Session, user_id: uuid.UUID) -> str:
    """The person's threshold, else the server's ``vault.notification_min_severity``."""
    chosen = _prefs(db, user_id).get("min_severity")
    return chosen if chosen in SEVERITIES else str(_server(db).notification_min_severity)


def wanted(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether the person wants this Vault notification (critical ones and :data:`ALWAYS` always pass; a notification
    without a severity passes)."""
    data = data or {}
    severity = data.get("severity")
    if severity == "critical" or str(data.get("event") or "") in ALWAYS or severity not in SEVERITIES:
        return True
    return SEVERITIES.index(str(severity)) >= SEVERITIES.index(min_severity(db, user_id))


def summarizes(data: dict[str, Any] | None) -> bool:
    """Whether the digest counts this notification (only then may it be held for the digest): never critical ones."""
    data = data or {}
    if data.get("severity") == "critical":
        return False
    event = str(data.get("event") or "")
    return event in SUMMARIZED and event not in ALWAYS


# --- settings -----------------------------------------------------------------------------------------------------


def settings_for(db: Session, user: User) -> dict[str, Any]:
    """``GET /vault/notifications``: the person's frequency and threshold, the server's defaults, whether they muted
    the category, and the events the digest counts."""
    from sonara.services import notifications

    server = _server(db)
    chosen = _prefs(db, user.id).get("min_severity")
    manager = user.has_permission("vault.manage")
    return {
        "frequency": notifications.frequency(db, user.id, "vault"),
        "chosen_frequency": notifications.chosen_frequency(db, user.id, "vault"),
        "default_frequency": notifications.default_frequency(db, "vault"),
        "digests_available": server.digest_frequency != "off",
        "min_severity": min_severity(db, user.id),
        "chosen_min_severity": chosen if chosen in SEVERITIES else None,
        "default_min_severity": server.notification_min_severity,
        "muted": "vault" in notifications.muted(db, user.id),
        "always_sent": sorted(ALWAYS),
        "digest_lines": [{"key": key, "events": list(events)} for key, events, _, _, managers in LINES
                         if manager or not managers],
        "last_digest_at": _prefs(db, user.id).get("digest_sent_at"),
    }  # fmt: skip


def update_settings(db: Session, user: User, values: dict[str, Any]) -> dict[str, Any]:
    """``PUT /vault/notifications``: ``frequency`` (instant, daily, weekly; null: the server's default) and
    ``min_severity`` (info, warning, critical; null: the server's default). Only keys given change."""
    from sonara.core.errors import ValidationFailed
    from sonara.services import notifications

    if "frequency" in values:
        notifications.set_frequency(db, user, "vault", values["frequency"])
    if "min_severity" in values:
        value = values["min_severity"]
        if value is not None and value not in SEVERITIES:
            raise ValidationFailed({"min_severity": [f"one of {', '.join(SEVERITIES)}"]})
        data = _prefs(db, user.id)
        if value is None:
            data.pop("min_severity", None)
        else:
            data["min_severity"] = value
        _save_prefs(db, user.id, data)
    return settings_for(db, user)


# --- the digest ---------------------------------------------------------------------------------------------------


def counts(
    db: Session, user_id: uuid.UUID, *, manager: bool, since: datetime, until: datetime
) -> dict[str, int]:
    """What the digest says for one person over a period (zero counts left out)."""
    from sonara.models import VaultJob, VaultRecoveryPoint, VaultRestore, VaultRestoreTest, VaultVerification

    out: dict[str, int] = {}
    if manager:
        jobs_in = (VaultJob.kind == "backup", VaultJob.finished_at >= since, VaultJob.finished_at < until)
        for status, n in db.execute(
            select(VaultJob.status, func.count()).where(*jobs_in).group_by(VaultJob.status)
        ):
            if status == "completed":
                out["backups_completed"] = int(n)
            elif status == "failed":
                out["backups_failed"] = int(n)
        for status, n in db.execute(select(VaultVerification.status, func.count()).where(
                VaultVerification.finished_at >= since, VaultVerification.finished_at < until)
                .group_by(VaultVerification.status)):  # fmt: skip
            if status == "passed":
                out["verifications_passed"] = int(n)
            elif status in ("failed", "error"):
                out["verifications_failed"] = out.get("verifications_failed", 0) + int(n)
        for status, n in db.execute(select(VaultRestoreTest.status, func.count()).where(
                VaultRestoreTest.finished_at >= since, VaultRestoreTest.finished_at < until)
                .group_by(VaultRestoreTest.status)):  # fmt: skip
            if status == "passed":
                out["restore_tests_passed"] = int(n)
            elif status == "failed":
                out["restore_tests_failed"] = int(n)
        out["points_expiring"] = int(db.scalar(select(func.count()).select_from(VaultRecoveryPoint).where(
            VaultRecoveryPoint.status == "complete", VaultRecoveryPoint.pinned.is_(False),
            VaultRecoveryPoint.expires_at.is_not(None), VaultRecoveryPoint.expires_at >= until,
            VaultRecoveryPoint.expires_at < until + EXPIRING_WITHIN)) or 0)  # fmt: skip
    out["restores_finished"] = int(db.scalar(select(func.count()).select_from(VaultRestore).where(
        VaultRestore.requested_by_id == user_id, VaultRestore.finished_at >= since, VaultRestore.finished_at < until,
        VaultRestore.state.in_(("completed", "partial", "failed")))) or 0)  # fmt: skip
    return {k: v for k, v in out.items() if v}


def _lines(found: dict[str, int]) -> list[str]:
    return [(one if found[key] == 1 else many.format(n=f"{found[key]:,}")) for key, _, one, many, _ in LINES
            if found.get(key)]  # fmt: skip


def run(db: Session) -> dict[str, Any]:
    """The digest pass (maintenance): one summary per person whose period ended, when anything happened."""
    from sonara.models import Permission, Role, RolePermission, User, UserRole
    from sonara.services import notifications

    if _server(db).digest_frequency == "off":
        return {"skipped": "digests are off"}
    now = utcnow()
    people = list(db.scalars(
        select(User).join(UserRole, UserRole.user_id == User.id).join(Role, Role.id == UserRole.role_id)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.code == RolePermission.permission_code)
        .where(Permission.code == "vault.use", User.is_active.is_(True), User.kind == "person").distinct()
        .limit(MAX_PEOPLE)
    ))  # fmt: skip
    sent = 0
    for person in people:
        how = notifications.frequency(db, person.id, "vault")
        if how not in PERIODS:
            continue
        prefs = _prefs(db, person.id)
        last = prefs.get("digest_sent_at")
        since = datetime.fromisoformat(last) if isinstance(last, str) else now - PERIODS[how]
        if now - since < PERIODS[how] - SLACK:
            continue
        found = counts(db, person.id, manager=person.has_permission("vault.manage"), since=since, until=now)
        prefs["digest_sent_at"] = now.isoformat()
        _save_prefs(db, person.id, prefs)
        if not found:
            continue
        title = "Your daily backup summary" if how == "daily" else "Your weekly backup summary"
        notifications.notify(db, person.id, "vault", title, "\n".join(_lines(found)),
                             data={"kind": "vault_digest", "counts": found, "period": how, "severity": "info"},
                             digest=True)  # fmt: skip
        sent += 1
    return {"sent": sent}


def _register() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("notifications.digest", run, order=95)


_register()
