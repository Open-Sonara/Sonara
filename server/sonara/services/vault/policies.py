"""Vault backup policies and their assignments (owner: policies builder; spec §55.6, decisions §3, §7).

A policy says what is backed up (``categories``, ``library_root_ids``), where (``destination_ids``), when
(``schedule``, ``policies_schedule``), how (``backup_type``, ``full_every``, ``compression``, encryption), how long it
is kept (``retention``), how it is checked (``verification``, ``restore_test``), its limits (``limits``: storage,
monthly transfer, monthly estimated cost), what to do on failure (``failure``), whom to tell (``notify``), its
objectives (``rpo_minutes``, ``rto_minutes``) and the protection it should reach (``protection_target``: 3-2-1 or
3-2-1-1-0, ``policies_assessment``). Every JSON field is validated here, with the same rules for the API, profiles
and templates.

* **Categories** come from the registry (§5). ``configuration`` is always added to ``database`` (a database
  restore needs it). There's no "protected users" field: the ``database`` category always covers every account, and
  parts of it are restored with selective restore. Deduplication isn't a setting either: whole files are stored once
  per destination by content (chunk-level deduplication isn't built).
* **Destinations** must exist and be enabled while the policy is enabled; with ``encryption_required`` every one of
  them must be encrypted. The ``secret_key`` category on an unencrypted destination away from this server needs the
  Storage setting ``remote_backups_include_secret_key``.
* **What applies them**: ``compression`` the engine (``auto``: the database archive, files list and catalog are gzip
  files and the configuration snapshot is stored gzip-compressed, media as it is; ``gzip``: media and the secret key
  too; ``none``: nothing is compressed, the gzip files are written at level 0); ``failure.retries`` the jobs (a
  policy's backup is tried again that many times after failed tries); ``failure.notify_after`` and
  ``notify.min_severity`` the engine's notifications (:func:`failure_settings`, :func:`notify_floor`);
  ``failure.block_protected_operations`` protection (``protection.failing_policy``).
* **Deleting** a policy needs ``confirm``; its recovery points stay (``policy_id`` becomes null) with a
  ``retention_snapshot`` of the policy's rules, so retention keeps treating them the same way, and they are listed as
  "from a deleted policy".

**Assignments** (``vault_policy_assignments``) say where a policy applies: everything (``global``), a library root,
a collection, or an operation kind (``required`` there makes protection mandatory for that operation, whatever the
``vault.protection`` setting says). :func:`effective` lists the policies that apply to a target with where each comes
from.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Collection,
    LibraryRoot,
    User,
    VaultDestination,
    VaultPolicy,
    VaultPolicyAssignment,
    VaultRecoveryPoint,
)
from sonara.models.vault import (
    ASSIGNMENT_TARGETS,
    BACKUP_TYPES,
    COMPRESSIONS,
    POLICY_ORIGINS,
    POLICY_PRIORITIES,
    PROTECTION_TARGETS,
)
from sonara.services import audit
from sonara.services.vault import alerts, policies_schedule, registry

__all__ = [
    "FIELDS",
    "RETENTION_KEYS",
    "create_assignment",
    "create_policy",
    "delete_assignment",
    "delete_policy",
    "describe",
    "effective",
    "failure_settings",
    "free_name",
    "get",
    "list_assignments",
    "notify_floor",
    "operation_requirement",
    "retention_rules",
    "update_assignment",
    "update_policy",
    "validate",
]

FIELDS = ("name", "description", "enabled", "needs_review", "backup_type", "categories", "library_root_ids",
          "destination_ids", "schedule", "full_every", "encryption_required", "compression", "retention",
          "verification", "restore_test", "limits", "priority", "failure", "notify", "rpo_minutes", "rto_minutes",
          "protection_target")  # fmt: skip
RETENTION_COUNTS = ("last", "hourly", "daily", "weekly", "monthly", "yearly")
RETENTION_KEYS = (*RETENTION_COUNTS, "within_days", "min_verified")
UNLIMITED = -1
METADATA_CATEGORIES = frozenset({"database", "configuration", "secret_key"})
CONFIG_CATEGORIES = frozenset({"configuration", "secret_key"})
VERIFICATION_KEYS = ("every_days", "sample_percent", "full_every_days")
RESTORE_TEST_KEYS = ("every_days", "scope")
LIMIT_KEYS = ("max_storage_bytes", "max_transfer_bytes_month", "max_cost_month", "currency")
FAILURE_KEYS = ("retries", "notify_after", "block_protected_operations")
FAILURE_DEFAULTS: dict[str, Any] = {"retries": 3, "notify_after": 1, "block_protected_operations": False}
NOTIFY_KEYS = ("min_severity",)
NOTIFY_DEFAULT = "warning"
FULL_EVERY_KEYS = ("runs", "days")
_CURRENCY = re.compile(r"[A-Z]{3}")


# --- validation -----------------------------------------------------------------------------------------------------


def _int(value: Any, low: int, high: int) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and low <= value <= high


def _object(value: Any, field: str, keys: tuple[str, ...], problems: dict[str, list[str]]) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        problems[field] = ["An object."]
        return {}
    for key in value:
        if key not in keys:
            problems[f"{field}.{key}"] = ["Unknown field."]
    return {k: v for k, v in value.items() if k in keys}


def _retention(value: Any, problems: dict[str, list[str]]) -> dict[str, Any]:
    raw = _object(value, "retention", RETENTION_KEYS, problems)
    out: dict[str, Any] = {}
    for key in RETENTION_COUNTS:
        item = raw.get(key)
        if item is None:
            continue
        if not _int(item, UNLIMITED, 100_000):
            problems[f"retention.{key}"] = ["A count from 0, or -1 for unlimited."]
        elif item:
            out[key] = item
    within = raw.get("within_days")
    if within is not None:
        if not _int(within, 0, 36500):
            problems["retention.within_days"] = ["Days from 0 to 36500."]
        elif within:
            out["within_days"] = within
    min_verified = raw.get("min_verified", 1)
    if not _int(min_verified, 1, 100):
        problems["retention.min_verified"] = ["From 1 to 100: the newest verified point is always kept."]
    else:
        out["min_verified"] = min_verified
    if not any(out.get(k) for k in (*RETENTION_COUNTS, "within_days")) and "retention" not in problems:
        problems.setdefault("retention", []).append("Keep at least something: a count (last, hourly, daily, weekly, "
                                                    "monthly, yearly) or within_days.")  # fmt: skip
    return out


def _verification(value: Any, problems: dict[str, list[str]]) -> dict[str, Any]:
    raw = _object(value, "verification", VERIFICATION_KEYS, problems)
    out: dict[str, Any] = {}
    for key, low, high in (("every_days", 1, 365), ("full_every_days", 1, 3650)):
        if raw.get(key) is not None:
            if not _int(raw[key], low, high):
                problems[f"verification.{key}"] = [f"Days from {low} to {high}, or null."]
            else:
                out[key] = raw[key]
    percent = raw.get("sample_percent", 5)
    if isinstance(percent, bool) or not isinstance(percent, int | float) or not 0 <= percent <= 100:
        problems["verification.sample_percent"] = ["A percentage from 0 to 100."]
    else:
        out["sample_percent"] = percent
    return out


def _restore_test(value: Any, problems: dict[str, list[str]]) -> dict[str, Any]:
    raw = _object(value, "restore_test", RESTORE_TEST_KEYS, problems)
    out: dict[str, Any] = {}
    if raw.get("every_days") is not None:
        if not _int(raw["every_days"], 1, 3650):
            problems["restore_test.every_days"] = ["Days from 1 to 3650, or null."]
        else:
            out["every_days"] = raw["every_days"]
    scope = raw.get("scope", "metadata")
    if scope not in registry.RESTORE_TEST_SCOPES:
        problems["restore_test.scope"] = [f"One of {', '.join(registry.RESTORE_TEST_SCOPES)}."]
    else:
        out["scope"] = scope
    return out


def _limits(value: Any, problems: dict[str, list[str]]) -> dict[str, Any]:
    raw = _object(value, "limits", LIMIT_KEYS, problems)
    out: dict[str, Any] = {}
    for key in ("max_storage_bytes", "max_transfer_bytes_month"):
        if raw.get(key) is not None:
            if not _int(raw[key], 1, 2**62):
                problems[f"limits.{key}"] = ["A positive number of bytes, or null."]
            else:
                out[key] = raw[key]
    cost = raw.get("max_cost_month")
    if cost is not None:
        if isinstance(cost, bool) or not isinstance(cost, int | float) or not 0 <= cost <= 1_000_000_000:
            problems["limits.max_cost_month"] = ["An amount from 0, or null."]
        else:
            out["max_cost_month"] = cost
    currency = raw.get("currency")
    if currency is not None:
        if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
            problems["limits.currency"] = ["A three-letter currency code like USD."]
        else:
            out["currency"] = currency
    return out


def _failure(value: Any, problems: dict[str, list[str]]) -> dict[str, Any]:
    raw = _object(value, "failure", FAILURE_KEYS, problems)
    out: dict[str, Any] = dict(FAILURE_DEFAULTS)
    for key, low, high in (("retries", 0, 10), ("notify_after", 1, 100)):
        if key in raw:
            if not _int(raw[key], low, high):
                problems[f"failure.{key}"] = [f"A whole number from {low} to {high}."]
            else:
                out[key] = raw[key]
    if "block_protected_operations" in raw:
        if not isinstance(raw["block_protected_operations"], bool):
            problems["failure.block_protected_operations"] = ["true or false."]
        else:
            out["block_protected_operations"] = raw["block_protected_operations"]
    return out


def _notify(value: Any, problems: dict[str, list[str]]) -> dict[str, Any]:
    raw = _object(value, "notify", NOTIFY_KEYS, problems)
    severity = raw.get("min_severity", NOTIFY_DEFAULT)
    if severity not in registry.ALERT_SEVERITIES:
        problems["notify.min_severity"] = [f"One of {', '.join(registry.ALERT_SEVERITIES)}."]
        return {}
    return {"min_severity": severity}


def failure_settings(policy: VaultPolicy) -> dict[str, Any]:
    """The policy's ``failure`` with defaults for what a row lacks (rows written before validation may)."""
    raw = dict(policy.failure or {})
    out: dict[str, Any] = dict(FAILURE_DEFAULTS)
    for key, low, high in (("retries", 0, 10), ("notify_after", 1, 100)):
        if _int(raw.get(key), low, high):
            out[key] = raw[key]
    if isinstance(raw.get("block_protected_operations"), bool):
        out["block_protected_operations"] = raw["block_protected_operations"]
    return out


def notify_floor(policy: VaultPolicy | None) -> str | None:
    """The policy's ``notify.min_severity`` (None without a policy): its runs' notifications below it aren't sent
    (critical ones always are; ``events.notify_admins(floor=…)``)."""
    if policy is None:
        return None
    value = (policy.notify or {}).get("min_severity")
    return value if value in registry.ALERT_SEVERITIES else NOTIFY_DEFAULT


def _full_every(value: Any, problems: dict[str, list[str]]) -> dict[str, Any]:
    raw = _object(value, "full_every", FULL_EVERY_KEYS, problems)
    out: dict[str, Any] = {}
    for key, high in (("runs", 1000), ("days", 3650)):
        if raw.get(key) is not None:
            if not _int(raw[key], 1, high):
                problems[f"full_every.{key}"] = [f"A whole number from 1 to {high}, or null."]
            else:
                out[key] = raw[key]
    return out


def _categories(value: Any, backup_type: str, problems: dict[str, list[str]]) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        problems["categories"] = ["Choose at least one category."]
        return []
    unknown = sorted({v for v in value if v not in registry.CATEGORIES})
    if unknown:
        problems["categories"] = [f"Unknown: {', '.join(unknown)}. Known: {', '.join(registry.CATEGORIES)}."]
        return []
    chosen = set(value)
    if "database" in chosen:
        chosen.add("configuration")  # a database restore needs the configuration snapshot
    if backup_type == "metadata" and not chosen <= METADATA_CATEGORIES:
        problems["categories"] = ["Metadata backups hold the database, configuration and secret key only."]
    if backup_type == "configuration" and not chosen <= CONFIG_CATEGORIES:
        problems["categories"] = ["Configuration backups hold the configuration and secret key only."]
    if backup_type == "media" and not any(registry.CATEGORIES[c].media for c in chosen):
        problems["categories"] = ["Media backups need at least one media category."]
    return [c for c in registry.CATEGORIES if c in chosen]


def _uuid_list(value: Any, field: str, problems: dict[str, list[str]]) -> list[uuid.UUID] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > 100:
        problems[field] = ["A list of ids."]
        return []
    out: list[uuid.UUID] = []
    for item in value:
        try:
            parsed = item if isinstance(item, uuid.UUID) else uuid.UUID(str(item))
        except ValueError:
            problems[field] = ["A list of ids."]
            return []
        if parsed not in out:
            out.append(parsed)
    return out


def validate(
    db: Session | None, data: dict[str, Any], *, policy_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Check a complete policy (every field of :data:`FIELDS`, defaults filled in) and return it normalized;
    ``ValidationFailed`` with field paths otherwise. Without ``db`` only the policy's own shape is checked (a portable
    policy in a template: no name clash, libraries or destinations to look up, and none may be given)."""
    problems: dict[str, list[str]] = {}
    unknown = sorted(set(data) - set(FIELDS))
    for key in unknown:
        problems[key] = ["Unknown field."]
    out: dict[str, Any] = {}
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 100:
        problems["name"] = ["1 to 100 characters."]
    else:
        query = select(VaultPolicy.id).where(func.lower(VaultPolicy.name) == name.lower())
        if policy_id is not None:
            query = query.where(VaultPolicy.id != policy_id)
        if db is not None and db.scalar(query) is not None:
            problems["name"] = ["Another policy has this name."]
    out["name"] = name
    description = data.get("description")
    if description is not None and (not isinstance(description, str) or len(description) > 2000):
        problems["description"] = ["Text of at most 2000 characters."]
    out["description"] = (description or "").strip() or None if isinstance(description, str) else None
    for key in ("enabled", "needs_review", "encryption_required"):
        value = data.get(key, key == "enabled")
        if not isinstance(value, bool):
            problems[key] = ["true or false."]
        out[key] = bool(value)
    backup_type = data.get("backup_type", "full")
    if backup_type not in BACKUP_TYPES:
        problems["backup_type"] = [f"One of {', '.join(BACKUP_TYPES)}."]
    out["backup_type"] = backup_type
    for key, allowed, default in (("compression", COMPRESSIONS, "auto"), ("priority", POLICY_PRIORITIES, "normal"),
                                  ("protection_target", PROTECTION_TARGETS, "none")):  # fmt: skip
        value = data.get(key, default)
        if value not in allowed:
            problems[key] = [f"One of {', '.join(allowed)}."]
        out[key] = value
    out["categories"] = _categories(data.get("categories"), str(backup_type), problems)
    roots = _uuid_list(data.get("library_root_ids"), "library_root_ids", problems)
    if roots and db is None:
        problems["library_root_ids"] = ["Libraries are chosen on the server that uses the policy."]
    elif roots and db is not None:
        known = set(db.scalars(select(LibraryRoot.id).where(LibraryRoot.id.in_(roots))))
        if len(known) != len(roots):
            problems["library_root_ids"] = ["Unknown library."]
    out["library_root_ids"] = roots or None
    destination_ids = _uuid_list(data.get("destination_ids") or [], "destination_ids", problems) or []
    rows: dict[uuid.UUID, VaultDestination] = {}
    if db is not None and destination_ids:
        rows = {
            d.id: d
            for d in db.scalars(select(VaultDestination).where(VaultDestination.id.in_(destination_ids)))
        }
    if db is None and destination_ids:
        problems["destination_ids"] = ["Destinations are chosen on the server that uses the policy."]
    elif len(rows) != len(destination_ids):
        problems["destination_ids"] = ["Unknown destination."]
    elif out["enabled"] and not destination_ids:
        problems["destination_ids"] = ["Choose at least one destination."]
    elif out["enabled"] and any(not d.enabled for d in rows.values()):
        problems["destination_ids"] = [
            f"Disabled: {', '.join(sorted(d.name for d in rows.values() if not d.enabled))}."
        ]
    elif out["encryption_required"] and any(d.encryption == "none" for d in rows.values()):
        problems["destination_ids"] = ["This policy requires encryption; these destinations aren't encrypted: "
                                       f"{', '.join(sorted(d.name for d in rows.values() if d.encryption == 'none'))}."]  # fmt: skip
    if db is not None and "secret_key" in out["categories"] and "destination_ids" not in problems:
        plain_remote = [d.name for d in rows.values() if d.kind != "builtin" and d.encryption == "none"]
        if plain_remote:
            from sonara.services.storage import config as storage_config

            if not storage_config.settings(db).remote_backups_include_secret_key:
                problems["categories"] = [
                    "The secret key may only go to an unencrypted destination away from this server with the "
                    f"Storage setting “remote backups include the secret key” on ({', '.join(sorted(plain_remote))})."
                ]
    out["destination_ids"] = destination_ids
    schedule, schedule_problems = policies_schedule.validate(data.get("schedule"))
    problems.update(schedule_problems)
    out["schedule"] = schedule
    out["full_every"] = _full_every(data.get("full_every"), problems)
    out["retention"] = _retention(data.get("retention"), problems)
    out["verification"] = _verification(data.get("verification"), problems)
    out["restore_test"] = _restore_test(data.get("restore_test"), problems)
    out["limits"] = _limits(data.get("limits"), problems)
    out["failure"] = _failure(data.get("failure"), problems)
    out["notify"] = _notify(data.get("notify"), problems)
    for key in ("rpo_minutes", "rto_minutes"):
        value = data.get(key)
        if value is not None and not _int(value, 1, 525_600):
            problems[key] = ["Minutes from 1 to 525600, or null."]
        out[key] = value
    if out["enabled"] and out["needs_review"]:
        problems["enabled"] = ["Review the policy first (it was imported): set needs_review to false."]
    if problems:
        raise ValidationFailed(problems)
    return out


# --- policies -------------------------------------------------------------------------------------------------------


def get(db: Session, policy_id: uuid.UUID) -> VaultPolicy:
    policy = db.get(VaultPolicy, policy_id)
    if policy is None:
        raise NotFound("Policy not found.")
    return policy


def free_name(db: Session, base: str) -> str:
    """``base``, or ``base 2``, ``base 3``… when another policy has the name."""
    base = base.strip()[:96] or "Policy"
    taken = {
        n.casefold() for n in db.scalars(select(VaultPolicy.name).where(VaultPolicy.name.ilike(f"{base}%")))
    }
    if base.casefold() not in taken:
        return base
    number = 2
    while f"{base} {number}".casefold() in taken:
        number += 1
    return f"{base} {number}"


def _values(policy: VaultPolicy) -> dict[str, Any]:
    return {key: getattr(policy, key) for key in FIELDS}


def create_policy(
    db: Session,
    data: dict[str, Any],
    *,
    actor: User | None,
    origin: str = "user",
    profile_key: str | None = None,
    ip_address: str | None = None,
) -> VaultPolicy:
    """A new policy from validated data (its schedule row made when it is enabled)."""
    if origin not in POLICY_ORIGINS:
        raise ValueError(f"unknown policy origin {origin!r}")
    values = validate(db, data)
    policy = VaultPolicy(**values, origin=origin, profile_key=profile_key, state={},
                         created_by_id=actor.id if actor else None)  # fmt: skip
    db.add(policy)
    try:
        db.flush()
    except IntegrityError:
        raise Conflict("Another policy has this name.", details={"reason": "name_taken"}) from None
    policies_schedule.sync(db, policy)
    audit.record(db, "vault.policy.create", actor=actor, target_type="vault_policy", target_id=policy.id,
                 ip_address=ip_address, details={"name": policy.name, "origin": origin,
                                                 "profile": profile_key, "enabled": policy.enabled})  # fmt: skip
    return policy


def update_policy(
    db: Session,
    policy: VaultPolicy,
    changes: dict[str, Any],
    *,
    actor: User | None,
    ip_address: str | None = None,
) -> VaultPolicy:
    """Apply ``changes`` (any of :data:`FIELDS`) after validating the whole policy; reschedules it. An imported
    policy (``needs_review``) can only be enabled in the change that clears ``needs_review``."""
    unknown = sorted(set(changes) - set(FIELDS))
    if unknown:
        raise ValidationFailed({k: ["Unknown field."] for k in unknown})
    merged = {**_values(policy), **changes}
    values = validate(db, merged, policy_id=policy.id)
    changed = sorted(k for k in changes if values.get(k) != getattr(policy, k))
    for key, value in values.items():
        setattr(policy, key, value)
    db.flush()
    policies_schedule.sync(db, policy)
    if not policy.enabled:
        alerts.resolve(db, "backup_overdue", ("policy", str(policy.id)))
    if changed:
        audit.record(db, "vault.policy.update", actor=actor, target_type="vault_policy", target_id=policy.id,
                     ip_address=ip_address, details={"name": policy.name, "changed": changed})  # fmt: skip
    return policy


def retention_rules(db: Session, policy: VaultPolicy) -> dict[str, Any]:
    """What retention needs of a policy: its rules and time zone (kept on its points when it is deleted)."""
    return {"policy_id": str(policy.id), "policy_name": policy.name, "retention": dict(policy.retention or {}),
            "timezone": policies_schedule.effective_config(db, policy)["timezone"],
            "profile_key": policy.profile_key}  # fmt: skip


def delete_policy(
    db: Session,
    policy: VaultPolicy,
    *,
    actor: User | None,
    confirm: bool,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Delete a policy; its recovery points stay. Needs ``confirm`` (the answer without it is a 409 naming how many
    points it has). The points get the policy's retention snapshot and ``policy_id`` null."""
    points = int(db.scalar(select(func.count()).select_from(VaultRecoveryPoint)
                           .where(VaultRecoveryPoint.policy_id == policy.id)) or 0)  # fmt: skip
    if not confirm:
        raise Conflict(f"Deleting the policy keeps its {points} recovery point{'s' if points != 1 else ''}; confirm "
                       "to delete it.", details={"reason": "confirmation_required", "points": points})  # fmt: skip
    snapshot = {**retention_rules(db, policy), "deleted_at": utcnow().isoformat()}
    db.execute(update(VaultRecoveryPoint).where(VaultRecoveryPoint.policy_id == policy.id)
               .values(retention_snapshot=snapshot))  # fmt: skip
    policies_schedule.remove(db, policy.id)
    alerts.resolve_subject(db, ("policy", str(policy.id)))
    audit.record(db, "vault.policy.delete", actor=actor, target_type="vault_policy", target_id=policy.id,
                 ip_address=ip_address, details={"name": policy.name, "points_kept": points})  # fmt: skip
    db.delete(policy)
    db.flush()
    return {"points_kept": points}


def describe(db: Session, policy: VaultPolicy, *, assessment: bool = True) -> dict[str, Any]:
    """A policy for the API: its fields, schedule description, next run, state, counts and (optionally) the 3-2-1
    assessment."""
    from sonara.services.vault import policies_assessment

    names = {row[0]: row[1] for row in db.execute(select(VaultDestination.id, VaultDestination.name)
                                                  .where(VaultDestination.id.in_(policy.destination_ids or [])))}  # fmt: skip
    points: dict[str, int] = {row[0]: int(row[1]) for row in db.execute(
        select(VaultRecoveryPoint.status, func.count()).where(VaultRecoveryPoint.policy_id == policy.id)
        .group_by(VaultRecoveryPoint.status))}  # fmt: skip
    config = policies_schedule.effective_config(db, policy)
    state = dict(policy.state or {})
    return {
        **{key: getattr(policy, key) for key in FIELDS},
        "id": policy.id, "origin": policy.origin, "profile_key": policy.profile_key,
        "destinations": [{"id": i, "name": names.get(i)} for i in policy.destination_ids or []],
        "schedule_description": policies_schedule.describe(db, policy), "timezone": config["timezone"],
        "next_run_at": state.get("next_run_at"), "state": state,
        "points": {"total": sum(points.values()), **{k: int(v) for k, v in points.items()}},
        "assessment": policies_assessment.assess(db, policy) if assessment else None,
        "created_by_id": policy.created_by_id, "created_at": policy.created_at, "updated_at": policy.updated_at,
    }  # fmt: skip


# --- assignments ----------------------------------------------------------------------------------------------------


def _target(db: Session, kind: str, target_id: Any) -> str | None:
    if kind not in ASSIGNMENT_TARGETS:
        raise ValidationFailed({"target_kind": [f"One of {', '.join(ASSIGNMENT_TARGETS)}."]})
    if kind == "global":
        if target_id not in (None, ""):
            raise ValidationFailed({"target_id": ["A global assignment has no target."]})
        return None
    if kind == "operation":
        if target_id not in registry.OPERATION_KINDS:
            raise ValidationFailed(
                {"target_id": [f"An operation kind: {', '.join(registry.OPERATION_KINDS)}."]}
            )
        return str(target_id)
    try:
        parsed = uuid.UUID(str(target_id))
    except ValueError:
        raise ValidationFailed({"target_id": ["An id."]}) from None
    model: Any = LibraryRoot if kind == "library" else Collection
    if db.get(model, parsed) is None:
        raise ValidationFailed(
            {"target_id": [f"Unknown {'library' if kind == 'library' else 'collection'}."]}
        )
    return str(parsed)


def assignment_out(db: Session, row: VaultPolicyAssignment) -> dict[str, Any]:
    policy = db.get(VaultPolicy, row.policy_id)
    return {"id": row.id, "policy_id": row.policy_id, "policy_name": policy.name if policy else None,
            "target_kind": row.target_kind, "target_id": row.target_id, "required": row.required,
            "created_at": row.created_at}  # fmt: skip


def list_assignments(db: Session, *, policy_id: uuid.UUID | None = None,
                     target_kind: str | None = None) -> list[VaultPolicyAssignment]:  # fmt: skip
    query = select(VaultPolicyAssignment)
    if policy_id is not None:
        query = query.where(VaultPolicyAssignment.policy_id == policy_id)
    if target_kind is not None:
        if target_kind not in ASSIGNMENT_TARGETS:
            raise ValidationFailed({"target_kind": [f"One of {', '.join(ASSIGNMENT_TARGETS)}."]})
        query = query.where(VaultPolicyAssignment.target_kind == target_kind)
    return list(db.scalars(query.order_by(VaultPolicyAssignment.created_at, VaultPolicyAssignment.id)))


def create_assignment(db: Session, *, actor: User, policy_id: uuid.UUID, target_kind: str, target_id: Any,
                      required: bool = False, ip_address: str | None = None) -> VaultPolicyAssignment:  # fmt: skip
    policy = get(db, policy_id)
    target = _target(db, target_kind, target_id)
    exists = db.scalar(select(VaultPolicyAssignment.id).where(
        VaultPolicyAssignment.policy_id == policy.id, VaultPolicyAssignment.target_kind == target_kind,
        VaultPolicyAssignment.target_id.is_(None) if target is None else VaultPolicyAssignment.target_id == target))  # fmt: skip
    if exists is not None:
        raise Conflict("The policy is already assigned there.", details={"reason": "duplicate"})
    row = VaultPolicyAssignment(
        policy_id=policy.id, target_kind=target_kind, target_id=target, required=required
    )
    db.add(row)
    db.flush()
    audit.record(db, "vault.assignment.create", actor=actor, target_type="vault_policy", target_id=policy.id,
                 ip_address=ip_address, details={"target_kind": target_kind, "target_id": target,
                                                 "required": required})  # fmt: skip
    return row


def _assignment(db: Session, assignment_id: uuid.UUID) -> VaultPolicyAssignment:
    row = db.get(VaultPolicyAssignment, assignment_id)
    if row is None:
        raise NotFound("Assignment not found.")
    return row


def update_assignment(db: Session, assignment_id: uuid.UUID, *, actor: User, required: bool,
                      ip_address: str | None = None) -> VaultPolicyAssignment:  # fmt: skip
    row = _assignment(db, assignment_id)
    row.required = required
    db.flush()
    audit.record(db, "vault.assignment.update", actor=actor, target_type="vault_policy", target_id=row.policy_id,
                 ip_address=ip_address, details={"assignment_id": str(row.id), "required": required})  # fmt: skip
    return row


def delete_assignment(
    db: Session, assignment_id: uuid.UUID, *, actor: User, ip_address: str | None = None
) -> None:
    row = _assignment(db, assignment_id)
    audit.record(db, "vault.assignment.delete", actor=actor, target_type="vault_policy", target_id=row.policy_id,
                 ip_address=ip_address, details={"target_kind": row.target_kind, "target_id": row.target_id})  # fmt: skip
    db.delete(row)
    db.flush()


# --- effective policy -----------------------------------------------------------------------------------------------


def effective(db: Session, target_kind: str, target_id: Any = None) -> dict[str, Any]:
    """The policies that apply to a target, broadest first (global → library → collection; operation kinds have
    their own assignments), each with its source: an assignment (``global``, ``library``, ``collection``,
    ``operation``) or the policy's own library selection (``selection``: a policy with media categories and no or a
    matching ``library_root_ids``). For an operation, ``requirement`` is what protection it gets: ``required`` when an
    administrator's required assignment says so (it overrides the ``vault.protection`` setting), else the setting."""
    target = _target(db, target_kind, target_id)
    entries: list[dict[str, Any]] = []
    seen: set[tuple[uuid.UUID, str]] = set()

    def add(row: VaultPolicyAssignment | None, policy: VaultPolicy, source: str) -> None:
        if (policy.id, source) in seen:
            return
        seen.add((policy.id, source))
        entries.append({"policy": {"id": policy.id, "name": policy.name, "enabled": policy.enabled},
                        "source": source, "assignment_id": row.id if row else None,
                        "required": bool(row.required) if row else False})  # fmt: skip

    def assigned(kind: str, ident: str | None) -> list[tuple[VaultPolicyAssignment, VaultPolicy]]:
        query = (select(VaultPolicyAssignment, VaultPolicy)
                 .join(VaultPolicy, VaultPolicy.id == VaultPolicyAssignment.policy_id)
                 .where(VaultPolicyAssignment.target_kind == kind)
                 .order_by(VaultPolicy.name))  # fmt: skip
        query = query.where(VaultPolicyAssignment.target_id.is_(None) if ident is None
                            else VaultPolicyAssignment.target_id == ident)  # fmt: skip
        return [(row[0], row[1]) for row in db.execute(query)]

    if target_kind != "operation":
        for row, policy in assigned("global", None):
            add(row, policy, "global")
    if target_kind == "library" and target is not None:
        for row, policy in assigned("library", target):
            add(row, policy, "library")
        root_id = uuid.UUID(target)
        for policy in db.scalars(select(VaultPolicy).order_by(VaultPolicy.name)):
            media = any(
                registry.CATEGORIES[c].media for c in policy.categories or [] if c in registry.CATEGORIES
            )
            if media and (policy.library_root_ids is None or root_id in policy.library_root_ids):
                add(None, policy, "selection")
    if target_kind == "collection" and target is not None:
        for row, policy in assigned("collection", target):
            add(row, policy, "collection")
    result: dict[str, Any] = {"target": {"kind": target_kind, "id": target}, "policies": entries}
    if target_kind == "operation" and target is not None:
        for row, policy in assigned("operation", target):
            add(row, policy, "operation")
        requirement, source = operation_requirement(db, target)
        result.update({"requirement": requirement, "requirement_source": source})
    return result


def operation_requirement(db: Session, kind: str) -> tuple[str, str]:
    """(requirement, source) for an operation kind: ``required`` from an administrator's required assignment
    (``assignment``) overrides the setting (``setting`` when ``vault.protection`` names the kind, else ``default``)."""
    from sonara.services.vault import config

    required = db.scalar(select(VaultPolicyAssignment.id).join(VaultPolicy, VaultPolicy.id ==
                                                                VaultPolicyAssignment.policy_id)
                         .where(VaultPolicyAssignment.target_kind == "operation",
                                VaultPolicyAssignment.target_id == kind, VaultPolicyAssignment.required.is_(True),
                                VaultPolicy.enabled.is_(True)).limit(1))  # fmt: skip
    if required is not None:
        return "required", "assignment"
    settings = config.settings(db)
    return settings.requirement(kind), "setting" if kind in settings.protection else "default"
