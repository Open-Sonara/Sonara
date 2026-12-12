"""Sonara Vault's events: hook events (modules, event webhooks and Sonara Flow), realtime events (channel ``vault``)
and notifications (category ``vault``).

* **Hook events** — the 16 ``vault.*`` events of ``registry.EVENTS`` (scope ``system``, modules need
  ``events:subscribe``). :func:`emit` refuses events and payload keys the registry doesn't declare, and
  :func:`clean` refuses what must never leave the server (VX29): keys that look like paths, object names, URLs,
  tokens, credentials or key ids, values that look like absolute paths, URLs, object names (``objects/…``) or key ids
  (``vk_…``). Free-text keys (``error``, ``summary``, ``message``, ``reason``) are scrubbed instead of refused: the
  text of an exception may mention a path. A builder's mistake fails loudly in tests instead of leaking.
* **Realtime** — :func:`publish` sends ``vault.job``, ``vault.point``, ``vault.alert``, ``vault.restore`` or
  ``vault.bin`` after commit to the holders of ``vault.manage`` (and ``user_ids``, e.g. a restore's owner).
  :func:`job_progress` is throttled to one event per job every 2 s.
* **Notifications** — :func:`notify_admins` (holders of ``vault.manage``) and :func:`notify_user` (one person,
  e.g. the owner of a restore or a recycle bin entry), category ``vault``.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.services import events as realtime
from sonara.services import hooks
from sonara.services.vault import registry

MAX_LIST = 100
PROGRESS_EVERY_S = 2
_FORBIDDEN_KEYS = ("path", "paths", "relative_path", "file", "filename", "url", "base_url", "endpoint", "signed_url",
                   "presigned_url", "token", "secret", "password", "passphrase", "credential", "credentials",
                   "api_key", "apikey", "identity", "recipient", "naming_key", "key_id", "key_hint", "object",
                   "object_key", "object_name", "manifest_name", "bucket", "prefix", "authorization", "cookie",
                   "ip_address", "user_agent")  # fmt: skip
_TEXT_KEYS = ("error", "summary", "message", "reason", "note", "label", "title", "body", "policy_name",
              "destination_name")  # fmt: skip
_URL = re.compile(r"[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
_ABSOLUTE_PATH = re.compile(r"(?:(?<![\w.])/[^\s/]+(?:/[^\s]*)?|\b[a-z]:[\\/]\S*|\\\\\S+)", re.IGNORECASE)
_OBJECT_NAME = re.compile(r"\b(?:objects|points|keys|deletions)/[^\s]+", re.IGNORECASE)
_KEY_ID = re.compile(r"\bvk_[0-9a-f]{10}\b")
_AGE_SECRET = re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]+")
_AGE_RECIPIENT = re.compile(r"\bage1[02-9ac-hj-np-z]{20,}\b")

__all__ = [
    "clean",
    "emit",
    "job_changed",
    "job_payload",
    "job_progress",
    "notify_admins",
    "notify_user",
    "publish",
    "scrub",
    "vault_managers",
]


def scrub(text: str) -> str:
    """Free text as it may leave the server: URLs, absolute paths, object names, key ids and key material
    replaced."""
    value = _AGE_SECRET.sub("[key]", text)
    value = _AGE_RECIPIENT.sub("[key]", value)
    value = _URL.sub("[address]", value)
    value = _OBJECT_NAME.sub("[object]", value)
    value = _ABSOLUTE_PATH.sub("[path]", value)
    value = _KEY_ID.sub("[key]", value)
    return value[:2000]


def _check_key(key: str, allow: tuple[str, ...] = ()) -> None:
    lowered = str(key).lower()
    if lowered in allow:
        return
    if any(lowered == bad or lowered.endswith(f"_{bad}") for bad in _FORBIDDEN_KEYS):
        raise ValueError(f"Vault event payloads never carry {key!r}")


def _check_value(key: str, value: Any, depth: int = 0, allow: tuple[str, ...] = ()) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, bytes):
        raise ValueError(f"Vault event payloads never carry raw bytes ({key!r})")
    if isinstance(value, str):
        if key in _TEXT_KEYS:
            return scrub(value)
        if key in allow and _KEY_ID.fullmatch(value):
            return value
        if (_URL.search(value) or _ABSOLUTE_PATH.fullmatch(value) or _OBJECT_NAME.search(value)
                or _KEY_ID.search(value) or _AGE_SECRET.search(value) or _AGE_RECIPIENT.search(value)):  # fmt: skip
            raise ValueError(
                f"Vault event payloads never carry paths, addresses, object names or keys ({key!r})"
            )
        return value
    if isinstance(value, dict):
        if depth > 3:
            raise ValueError("Vault event payloads are shallow")
        out = {}
        for k, v in value.items():
            _check_key(k, allow)
            out[str(k)] = _check_value(str(k), v, depth + 1, allow)
        return out
    if isinstance(value, list | tuple | set | frozenset):
        return [_check_value(key, v, depth + 1, allow) for v in list(value)[:MAX_LIST]]
    return value


def clean(payload: dict[str, Any], *, allow: tuple[str, ...] = ()) -> dict[str, Any]:
    """The payload as it may leave the server: UUIDs and dates as text, lists capped at 100, free text scrubbed.
    Raises ValueError for keys or values that look like paths, URLs, object names, credentials or keys.
    ``allow``: keys accepted anyway for data that stays on the server (alert details may name a ``key_id``)."""
    out: dict[str, Any] = {}
    for key, value in payload.items():
        _check_key(key, allow)
        out[str(key)] = _check_value(str(key), value, 0, allow)
    return out


# --- hook events --------------------------------------------------------------------------------------------------


def emit(db: Session, name: str, payload: dict[str, Any]) -> None:
    """Queue a ``vault.*`` hook event (delivered after commit; Flow triggers receive it too). Only the keys the
    registry declares for the event are allowed; missing ones are sent as null."""
    info = registry.event(name)
    unknown = sorted(set(payload) - set(info.payload))
    if unknown:
        raise ValueError(f"{name} doesn't declare {', '.join(unknown)}")
    data = clean({key: payload.get(key) for key in info.payload})
    hooks.emit(db, name, data)


# --- realtime -----------------------------------------------------------------------------------------------------


def vault_managers(db: Session) -> list[uuid.UUID]:
    """Active people who hold ``vault.manage``."""
    from sonara.models import Permission, Role, RolePermission, User, UserRole

    return list(db.scalars(
        select(UserRole.user_id).join(Role, Role.id == UserRole.role_id)
        .join(RolePermission, RolePermission.role_id == Role.id)
        .join(Permission, Permission.code == RolePermission.permission_code)
        .join(User, User.id == UserRole.user_id)
        .where(Permission.code == "vault.manage", User.is_active.is_(True), User.kind == "person").distinct()
    ))  # fmt: skip


def publish(
    db: Session,
    event_type: str,
    payload: dict[str, Any],
    *,
    user_ids: list[uuid.UUID] | None = None,
    managers: bool = True,
) -> None:
    """A realtime event on channel ``vault`` after commit, to the ``vault.manage`` holders (``managers``) and
    ``user_ids``."""
    if event_type not in registry.REALTIME_TYPES:
        raise ValueError(f"unknown Vault realtime event {event_type}")
    targets = list(user_ids or [])
    if managers:
        targets.extend(vault_managers(db))
    targets = list(dict.fromkeys(targets))
    if targets:
        realtime.after_commit(db, targets, event_type, clean(payload))


def job_payload(job: Any) -> dict[str, Any]:
    """The ``vault.job`` payload of a ``VaultJob``: ids, kind, status, step, waiting reason and numeric progress."""
    progress = {
        k: v
        for k, v in (job.progress or {}).items()
        if isinstance(v, int | float) and not isinstance(v, bool)
    }
    return {"job_id": job.id, "kind": job.kind, "status": job.status, "step": job.step,
            "waiting_for": job.waiting_for, "progress": progress, "policy_id": job.policy_id,
            "point_id": job.point_id, "restore_id": job.restore_id, "test_id": job.test_id}  # fmt: skip


def job_changed(db: Session, job: Any, *, user_ids: list[uuid.UUID] | None = None) -> None:
    """``vault.job`` for a job's state change (always sent)."""
    owner = [job.created_by_id] if getattr(job, "created_by_id", None) else []
    publish(db, "vault.job", job_payload(job), user_ids=[*owner, *(user_ids or [])])


def job_progress(db: Session, job: Any, *, final: bool = False) -> bool:
    """A throttled ``vault.job`` progress snapshot (at most one per job every 2 s; ``final`` always sends). Returns
    whether it was sent."""
    if not final:
        try:
            if not get_redis().set(f"vault:progress:{job.id}", "1", nx=True, ex=PROGRESS_EVERY_S):
                return False
        except Exception:  # Redis down: progress is best-effort
            return False
    job_changed(db, job)
    return True


# --- notifications ------------------------------------------------------------------------------------------------


def notify_admins(
    db: Session,
    title: str,
    body: str = "",
    *,
    severity: str = "warning",
    data: dict[str, Any] | None = None,
    group_key: str | None = None,
    floor: str | None = None,
) -> int:
    """Notify every ``vault.manage`` holder (category ``vault``). ``data`` is cleaned (and carries ``severity``);
    ``group_key`` merges repeats into one unread notification. ``floor``: the policy's ``notify.min_severity`` when the
    notification comes from a policy's run; one below it isn't sent (critical ones always are). Each person's own
    threshold applies on top (``notify.wanted``). Returns how many were sent."""
    from sonara.services.notifications import notify_permission

    if severity not in registry.ALERT_SEVERITIES:
        raise ValueError(f"unknown severity {severity!r}")
    order = registry.SEVERITY_ORDER
    if floor is not None and severity != "critical" and order[severity] < order.get(floor, 0):
        return 0
    payload = clean({**(data or {}), "severity": severity})
    return notify_permission(db, "vault.manage", "vault", scrub(title), scrub(body), data=payload,
                             group_key=group_key, instant=severity == "critical")  # fmt: skip


def notify_user(
    db: Session,
    user_id: uuid.UUID,
    title: str,
    body: str = "",
    *,
    severity: str = "info",
    data: dict[str, Any] | None = None,
    group_key: str | None = None,
) -> bool:
    """Notify one person (category ``vault``): their restore finished, their recycle bin entries expire soon."""
    from sonara.services.notifications import notify

    if severity not in registry.ALERT_SEVERITIES:
        raise ValueError(f"unknown severity {severity!r}")
    payload = clean({**(data or {}), "severity": severity})
    sent = notify(db, user_id, "vault", scrub(title), scrub(body), data=payload, group_key=group_key,
                  instant=severity == "critical")  # fmt: skip
    return sent is not None
