"""Routing rules: create, change, delete (``storage_routing_rules``; contract §10).

* ``place`` rules have no schedule; any routable content type; ``acquisition_temp`` and ``transcode_cache`` only to
  local locations;
* ``replicate`` rules copy ``audio``, ``lossless`` or ``video`` files (music videos, Phase 34) with a role
  (``secondary``, ``backup``, ``replica``), right after import (``on_import``) or ``hourly``/``daily``/``weekly``;
* ``migrate`` rules move ``audio``, ``lossless`` or ``video`` files ``hourly``/``daily``/``weekly`` (tiering);
  options ``{delete_source: false, verify: "checksum"|"size"}``.

``video`` rules have no conditions (the condition fields describe audio files).

Conditions are validated against the storage field catalogue (``routing.validate_conditions``).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import StorageLocation, StorageProvider, StorageRoutingRule, User
from sonara.models.storage import REPLICA_ROLES, ROUTABLE_CONTENT_TYPES, RULE_ACTIONS
from sonara.services import audit
from sonara.services.storage import routing

FIELDS = ("name", "enabled", "priority", "action", "content_type", "conditions", "location_id", "role", "schedule",
          "options")  # fmt: skip


def list_rules(db: Session) -> list[StorageRoutingRule]:
    return list(db.scalars(select(StorageRoutingRule).order_by(StorageRoutingRule.action, StorageRoutingRule.priority,
                                                               StorageRoutingRule.created_at)))  # fmt: skip


def get_rule(db: Session, rule_id: uuid.UUID) -> StorageRoutingRule:
    rule = db.get(StorageRoutingRule, rule_id)
    if rule is None:
        raise NotFound("Routing rule not found.")
    return rule


def validate(db: Session, rule: StorageRoutingRule) -> None:
    """Check a rule as a whole (raises ``ValidationFailed`` naming the field)."""
    name = (rule.name or "").strip()
    if not name or len(name) > 200:
        raise ValidationFailed({"name": ["must be 1-200 characters"]})
    rule.name = name
    if rule.action not in RULE_ACTIONS:
        raise ValidationFailed({"action": ["must be place, replicate or migrate"]})
    if rule.content_type not in ROUTABLE_CONTENT_TYPES:
        raise ValidationFailed({"content_type": ["this kind of content can't be routed"]})
    if not -100_000 <= int(rule.priority) <= 100_000:
        raise ValidationFailed({"priority": ["must be between -100000 and 100000"]})
    location = db.get(StorageLocation, rule.location_id) if rule.location_id else None
    if location is None:
        raise ValidationFailed({"location_id": ["no such storage location"]})
    if location.mode != "read_write":
        raise ValidationFailed({"location_id": [f"“{location.name}” is read-only: nothing can be put there"]})
    provider = db.get(StorageProvider, location.provider_id)
    if rule.content_type == "audio_backups" and location.purpose == "library":
        # Phase 36: backups of replaced audio assets (Sonara Quality) never go into a library
        raise ValidationFailed({"location_id": [f"“{location.name}” holds a library: backups of replaced audio need a "
                                                "general-purpose location"]})  # fmt: skip
    if rule.action == "place":
        if rule.schedule is not None:
            raise ValidationFailed(
                {"schedule": ["placement rules apply as files arrive; they have no schedule"]}
            )
        rule.role = None
        if rule.content_type in routing.LOCAL_ONLY_TYPES and (provider is None or provider.kind != "local"):
            raise ValidationFailed({"location_id": ["downloads in progress and the transcode cache need a folder on "
                                                    "this server"]})  # fmt: skip
    else:
        if rule.content_type not in ("audio", "lossless", "video"):
            raise ValidationFailed(
                {"content_type": [f"{rule.action} rules work on audio, lossless and video files"]}
            )
        if rule.content_type == "video" and rule.conditions:
            raise ValidationFailed({"conditions": ["video rules have no conditions: they apply to every music video "
                                                   "file"]})  # fmt: skip
        allowed = ("on_import", "hourly", "daily", "weekly") if rule.action == "replicate" else ("hourly", "daily",
                                                                                                  "weekly")  # fmt: skip
        if rule.schedule not in allowed:
            raise ValidationFailed({"schedule": [f"must be one of {', '.join(allowed)}"]})
    if rule.action == "replicate":
        rule.role = rule.role or "replica"
        if rule.role not in REPLICA_ROLES:
            raise ValidationFailed({"role": ["must be secondary, backup or replica"]})
    elif rule.role is not None and rule.action != "place":
        rule.role = None
    options = dict(rule.options or {})
    unknown = set(options) - {"delete_source", "verify"}
    if unknown:
        raise ValidationFailed({"options": [f"unknown options: {', '.join(sorted(unknown))}"]})
    if "delete_source" in options:
        if not isinstance(options["delete_source"], bool):
            raise ValidationFailed({"options.delete_source": ["must be true or false"]})
        if rule.action != "migrate" and options["delete_source"]:
            raise ValidationFailed({"options.delete_source": ["only migrate rules can delete the original"]})
    if "verify" in options and options["verify"] not in ("checksum", "size"):
        raise ValidationFailed({"options.verify": ["must be checksum or size"]})
    rule.options = options
    if rule.conditions == {}:
        rule.conditions = None
    problems = routing.validate_conditions(rule.conditions)
    if problems:
        raise ValidationFailed({"conditions": problems[:10]})


def create_rule(
    db: Session, data: dict[str, Any], *, actor: User, ip: str | None = None
) -> StorageRoutingRule:
    rule = StorageRoutingRule(name=data.get("name") or "", enabled=data.get("enabled", True),
                              priority=data.get("priority") if data.get("priority") is not None else 100,
                              action=data.get("action"), content_type=data.get("content_type"),
                              conditions=data.get("conditions"), location_id=data.get("location_id"),
                              role=data.get("role"), schedule=data.get("schedule"), options=data.get("options") or {},
                              created_by_id=actor.id)  # fmt: skip
    validate(db, rule)
    db.add(rule)
    db.flush()
    routing.invalidate()
    audit.record(db, "storage.rule.create", actor=actor, target_type="storage_rule", target_id=rule.id, ip_address=ip,
                 details={"name": rule.name, "action": rule.action, "content_type": rule.content_type,
                          "location_id": str(rule.location_id)})  # fmt: skip
    return rule


def preview_rule(db: Session, data: dict[str, Any]) -> StorageRoutingRule:
    """An unsaved rule for a preview (validated the same way)."""
    rule = StorageRoutingRule(name=data.get("name") or "Preview", enabled=True, priority=data.get("priority") or 100,
                              action=data.get("action"), content_type=data.get("content_type"),
                              conditions=data.get("conditions"), location_id=data.get("location_id"),
                              role=data.get("role"), schedule=data.get("schedule"), options=data.get("options") or {})  # fmt: skip
    validate(db, rule)
    return rule


def update_rule(db: Session, rule: StorageRoutingRule, changes: dict[str, Any], *, actor: User,
                ip: str | None = None) -> StorageRoutingRule:  # fmt: skip
    from sonara.services.vault import revisions_config

    revisions_config.capture_storage_rule(db, rule, actor)
    changed = []
    for key in FIELDS:
        if key in changes:
            value = changes[key]
            if key in ("enabled", "priority", "options") and value is None:
                continue
            if getattr(rule, key) != value:
                setattr(rule, key, value)
                changed.append(key)
    validate(db, rule)
    db.flush()
    routing.invalidate()
    audit.record(db, "storage.rule.update", actor=actor, target_type="storage_rule", target_id=rule.id, ip_address=ip,
                 details={"name": rule.name, "changed": changed})  # fmt: skip
    return rule


def delete_rule(db: Session, rule: StorageRoutingRule, *, actor: User, ip: str | None = None) -> None:
    audit.record(db, "storage.rule.delete", actor=actor, target_type="storage_rule", target_id=rule.id, ip_address=ip,
                 details={"name": rule.name, "action": rule.action})  # fmt: skip
    db.delete(rule)
    db.flush()
    routing.invalidate()


__all__ = ["create_rule", "delete_rule", "get_rule", "list_rules", "preview_rule", "update_rule", "validate"]
