"""Migration plans (decisions §6): the wizard's server-side draft and the reusable configuration of a migration, with
its user mappings (decisions §17).

A plan belongs to the person who made it and names one source. ``categories`` holds, per data category,
``{enabled, media_mode?, conflict?, options}``; ``matching``, ``metadata_policy``, ``playlist_conflict``,
``automation_policy`` (``{mode, workflow_ids}``) and ``sync`` (``{mode: manual|scheduled, interval_hours}``) the
policies. :func:`validate` normalizes and checks all of it against who the person is: someone with only
``migration.use`` plans personal categories from their own personal sources into their own account; media modes,
library-wide tags, other people's data (user mappings) and server sources need ``migration.manage``. A personal
source is planned only by its owner, administrators included, and imports only into that account: another person's
data comes in only through a server source and an explicit user mapping (decisions §2/§17).

Only what can be approved is offered. Replacing existing playlists (``playlist_conflict`` or a category's
``conflict`` ``replace``) is destructive, so approving it needs ``migration.manage``; a personal source's migration
is approved only by its owner, so someone without ``migration.manage`` can't choose it (422 on the field). Letting
every automation react (``automation_policy`` ``allow_all``) reaches other people's and system workflows, modules
and webhooks, so it needs ``migration.manage`` too, as replaying deferred events into those workflows does.

The preview fingerprint covers :func:`config_document` (everything that changes what a run would do), so changing a
plan after its preview makes the preview stale. User mappings are never made automatically from names (MX45): the
wizard may suggest, an administrator confirms; the logic for creating accounts and claim invitations is MX's
(``accounts.py``).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import (
    FlowWorkflow,
    MigrationJob,
    MigrationPathMapping,
    MigrationPlan,
    MigrationSource,
    MigrationUserMapping,
    User,
)
from sonara.models.migrate import (
    JOB_ACTIVE,
    MEDIA_MODES,
    PLAN_MODES,
    PLAN_STATES,
    PLAYLIST_CONFLICTS,
    USER_MAPPING_ACTIONS,
)
from sonara.services import audit
from sonara.services.flow.context import MIGRATION_POLICIES
from sonara.services.migrate.categories import CATEGORIES, PERSONAL_CATEGORIES, position

METADATA_POLICIES = ("preserve", "prefer_source", "prefer_verified", "fill_missing", "merge_compatible",
                     "prefer_providers", "ask")  # fmt: skip
SYNC_MODES = ("manual", "scheduled")
WIZARD_STEPS = ("source", "connection", "discovery", "categories", "users", "libraries", "matching", "preview",
                "warnings", "confirm", "progress", "results", "review", "sync")  # fmt: skip
MAX_JSON = 64 * 1024
MAX_WORKFLOWS = 50
# categories that need migration.manage whatever the source (decisions §2, §8 tags)
MANAGE_ONLY = ("users", "media", "storage", "library", "metadata", "artwork", "tags", "quality_profiles", "automation",
               "settings", "music_videos", "lyrics")  # fmt: skip
TAGS_PERSONAL_REASON = "Tags are shared by everyone on this server, so only an administrator can import them."
REPLACE_REASON = ("Replacing needs an administrator, and only you can approve migrations from your own accounts: "
                  "choose merge, append or keep separate.")  # fmt: skip
ALLOW_ALL_REASON = ("Letting every automation react to imported data reaches other people's and the server's "
                    "workflows, modules and webhooks, so only an administrator can choose it: choose your own "
                    "workflows, or hold them back.")  # fmt: skip


def can_see(user: User, plan: MigrationPlan) -> bool:
    """The owner sees a plan; ``migration.manage`` sees every plan."""
    return plan.owner_id == user.id or user.has_permission("migration.manage")


def get_for(db: Session, user: User, plan_id: uuid.UUID) -> MigrationPlan:
    plan = db.get(MigrationPlan, plan_id)
    if plan is None or not can_see(user, plan):
        raise NotFound("Migration plan not found.")
    return plan


def list_plans(db: Session, user: User, *, state: str | None = None, source_id: uuid.UUID | None = None,
               everyone: bool = False, limit: int = 200) -> list[MigrationPlan]:  # fmt: skip
    """Plans the person may see, newest first (``everyone`` for managers: all plans, else their own)."""
    query = select(MigrationPlan)
    if not (everyone and user.has_permission("migration.manage")):
        query = query.where(MigrationPlan.owner_id == user.id)
    if state is not None:
        query = query.where(MigrationPlan.state == state)
    else:
        query = query.where(MigrationPlan.state != "archived")
    if source_id is not None:
        query = query.where(MigrationPlan.source_id == source_id)
    return list(db.scalars(query.order_by(MigrationPlan.updated_at.desc()).limit(max(1, min(limit, 500)))))


def _json_size(name: str, value: Any) -> None:
    if len(json.dumps(value, default=str)) > MAX_JSON:
        raise ValidationFailed({name: ["too large"]})


def _manage(user: User) -> bool:
    return user.has_permission("migration.manage")


def may_replace(user: User) -> bool:
    """Whether the person may choose an operation that replaces something (playlist conflicts ``replace``). Approving
    a destructive step needs ``migration.manage`` (``engine.approve``) and a personal source's migration is approved
    only by its owner (``engine.can_approve``), so the person planning it needs ``migration.manage``; server sources
    are planned by managers only. Offering it to anyone else would make a migration nobody can approve."""
    return _manage(user)


def validate_categories(user: User, source: MigrationSource, raw: dict[str, Any] | None) -> dict[str, Any]:
    """``categories`` normalized: known categories only, each ``{enabled, media_mode?, conflict?, options}``; refuses
    what the person may not import (personal sources and people without ``migration.manage``: personal categories
    only; media modes and the ``replace`` conflict need ``migration.manage``)."""
    out: dict[str, Any] = {}
    errors: dict[str, list[str]] = {}
    personal_only = source.scope == "personal" or not _manage(user)
    for category, item in (raw or {}).items():
        if category not in CATEGORIES:
            errors[f"categories.{category}"] = ["unknown category"]
            continue
        item = item if isinstance(item, dict) else {"enabled": bool(item)}
        enabled = bool(item.get("enabled", True))
        entry: dict[str, Any] = {"enabled": enabled, "options": dict(item.get("options") or {})}
        if enabled and personal_only and (category not in PERSONAL_CATEGORIES or category in MANAGE_ONLY):
            reason = TAGS_PERSONAL_REASON if category == "tags" else "Only an administrator can import this."
            errors[f"categories.{category}"] = [reason]
            continue
        if item.get("media_mode") is not None:
            if item["media_mode"] not in MEDIA_MODES:
                errors[f"categories.{category}.media_mode"] = [f"one of {', '.join(MEDIA_MODES)}"]
                continue
            if not _manage(user):
                errors[f"categories.{category}.media_mode"] = [
                    "only an administrator can choose a media mode"
                ]
                continue
            entry["media_mode"] = item["media_mode"]
        if item.get("conflict") is not None:
            if item["conflict"] not in PLAYLIST_CONFLICTS:
                errors[f"categories.{category}.conflict"] = [f"one of {', '.join(PLAYLIST_CONFLICTS)}"]
                continue
            if item["conflict"] == "replace" and not may_replace(user):
                errors[f"categories.{category}.conflict"] = [REPLACE_REASON]
                continue
            entry["conflict"] = item["conflict"]
        _json_size(f"categories.{category}.options", entry["options"])
        out[category] = entry
    if errors:
        raise ValidationFailed(errors)
    return dict(sorted(out.items(), key=lambda kv: position(kv[0])))


def validate_automation(db: Session, user: User, raw: dict[str, Any] | None) -> dict[str, Any]:
    """``{mode, workflow_ids}``: a policy of decisions §9; ``allow_selected`` lists workflows the person owns (or,
    for managers, any); ``allow_all`` needs ``migration.manage`` (it reaches every workflow, module and webhook).
    ``approved`` is never taken from a plan: only the approval sets it."""
    raw = dict(raw or {})
    mode = raw.get("mode") or "suppress"
    if mode not in MIGRATION_POLICIES:
        raise ValidationFailed({"automation_policy.mode": [f"one of {', '.join(MIGRATION_POLICIES)}"]})
    if mode == "allow_all" and not _manage(user):
        raise ValidationFailed({"automation_policy.mode": [ALLOW_ALL_REASON]})
    workflow_ids: list[str] = []
    if mode == "allow_selected":
        ids = raw.get("workflow_ids") or []
        if not isinstance(ids, list) or not ids:
            raise ValidationFailed({"automation_policy.workflow_ids": ["choose at least one workflow"]})
        if len(ids) > MAX_WORKFLOWS:
            raise ValidationFailed({"automation_policy.workflow_ids": [f"at most {MAX_WORKFLOWS}"]})
        try:
            wanted = [uuid.UUID(str(w)) for w in ids]
        except ValueError:
            raise ValidationFailed({"automation_policy.workflow_ids": ["workflow ids"]}) from None
        rows = list(db.scalars(select(FlowWorkflow).where(FlowWorkflow.id.in_(wanted))))
        allowed = {w.id for w in rows if w.owner_id == user.id or _manage(user)}
        missing = [str(w) for w in wanted if w not in allowed]
        if missing:
            raise ValidationFailed(
                {"automation_policy.workflow_ids": ["unknown workflows: " + ", ".join(missing)]}
            )
        workflow_ids = [str(w) for w in wanted]
    return {"mode": mode, "workflow_ids": workflow_ids}


def validate_sync(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = dict(raw or {})
    mode = raw.get("mode") or "manual"
    if mode not in SYNC_MODES:
        raise ValidationFailed({"sync.mode": [f"one of {', '.join(SYNC_MODES)}"]})
    out: dict[str, Any] = {"mode": mode}
    if mode == "scheduled":
        try:
            hours = int(raw.get("interval_hours") or 24)
        except (TypeError, ValueError):
            raise ValidationFailed({"sync.interval_hours": ["a whole number of hours"]}) from None
        if not 1 <= hours <= 24 * 30:
            raise ValidationFailed({"sync.interval_hours": ["between 1 and 720"]})
        out["interval_hours"] = hours
    return out


def validate_metadata_policy(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = dict(raw or {})
    mode = raw.get("mode") or "preserve"
    if mode not in METADATA_POLICIES:
        raise ValidationFailed({"metadata_policy.mode": [f"one of {', '.join(METADATA_POLICIES)}"]})
    fields: dict[str, str] = {}
    for name, value in dict(raw.get("fields") or {}).items():
        if value not in METADATA_POLICIES:
            raise ValidationFailed(
                {f"metadata_policy.fields.{name}": [f"one of {', '.join(METADATA_POLICIES)}"]}
            )
        fields[plain_text(str(name), 64)] = value
    out = {"mode": mode, "fields": fields}
    if raw.get("override_locks"):
        out["override_locks"] = [plain_text(str(f), 64) for f in raw["override_locks"]][:50]
    return out


def _source_for(db: Session, user: User, source_id: uuid.UUID) -> MigrationSource:
    from sonara.services.migrate import sources

    source = sources.get_for(db, user, source_id)
    if source.state == "disconnected":
        raise Conflict(
            "This source is disconnected. Connect it again first.", details={"reason": "disconnected"}
        )
    return source


def create(db: Session, user: User, *, source_id: uuid.UUID, name: str | None = None, mode: str = "simple",
           categories: dict[str, Any] | None = None, media_mode: str | None = None,
           matching: dict[str, Any] | None = None, metadata_policy: dict[str, Any] | None = None,
           playlist_conflict: str = "separate", automation_policy: dict[str, Any] | None = None,
           sync: dict[str, Any] | None = None, template_ref: str | None = None,
           wizard_step: str | None = None) -> MigrationPlan:  # fmt: skip
    """A new draft plan for a source the person may use (``sources.can_use``: a personal source only by its owner,
    administrators included; a server source by ``migration.manage``)."""
    from sonara.services.migrate import sources
    from sonara.services.migrate.base import settings

    source = sources.require_use(user, _source_for(db, user, source_id))
    plan = MigrationPlan(
        owner_id=user.id, source_id=source.id, name=plain_text(name or source.name, 200) or "Migration"
    )
    if automation_policy is None:
        automation_policy = {"mode": settings(db).default_automation_policy}
    _apply(db, user, plan, source, mode=mode, categories=categories or {}, media_mode=media_mode,
           matching=matching or {}, metadata_policy=metadata_policy or {}, playlist_conflict=playlist_conflict,
           automation_policy=automation_policy, sync=sync or {}, template_ref=template_ref,
           wizard_step=wizard_step)  # fmt: skip
    db.add(plan)
    db.flush()
    return plan


def update(db: Session, user: User, plan: MigrationPlan, **fields: Any) -> MigrationPlan:
    """Change a plan's name or configuration (only fields given). Archived plans can't change."""
    if plan.owner_id != user.id and not _manage(user):
        raise Forbidden("Only the plan's owner or an administrator can change it.")
    if plan.state == "archived":
        raise Conflict("This plan is archived.", details={"state": plan.state})
    if plan.source_id is None:
        raise Conflict("This plan's source was removed.", details={"reason": "no_source"})
    source = _source_for(db, user, plan.source_id)
    _require_planner(user, plan, source)
    if "name" in fields and fields["name"] is not None:
        plan.name = plain_text(fields.pop("name"), 200) or plan.name
    fields.pop("name", None)
    if "state" in fields and fields["state"] is not None:
        state = fields.pop("state")
        if state not in ("draft", "ready"):
            raise ValidationFailed({"state": ["draft or ready (archive a plan with its own action)"]})
        plan.state = state
    fields.pop("state", None)
    _apply(db, user, plan, source, **{k: v for k, v in fields.items() if v is not None})
    db.flush()
    return plan


def _require_planner(user: User, plan: MigrationPlan, source: MigrationSource) -> None:
    """A plan from a personal source is changed only by that source's owner (whose account it imports into); one from
    a server source by its owner or a manager (``update`` checked that)."""
    from sonara.services.migrate import sources

    sources.require_use(user, source)
    if source.scope == "personal" and plan.owner_id != source.owner_id:
        raise Forbidden("A personal source imports only into the account of the person who connected it.")


def _apply(db: Session, user: User, plan: MigrationPlan, source: MigrationSource, **fields: Any) -> None:
    if "mode" in fields:
        if fields["mode"] not in PLAN_MODES:
            raise ValidationFailed({"mode": [f"one of {', '.join(PLAN_MODES)}"]})
        plan.mode = fields["mode"]
    if "categories" in fields:
        plan.categories = validate_categories(user, source, fields["categories"])
    if "media_mode" in fields:
        value = fields["media_mode"]
        if value is not None and value not in MEDIA_MODES:
            raise ValidationFailed({"media_mode": [f"one of {', '.join(MEDIA_MODES)}"]})
        if value is not None and not _manage(user):
            raise ValidationFailed({"media_mode": ["only an administrator can choose a media mode"]})
        plan.media_mode = value
    if "matching" in fields:
        _json_size("matching", fields["matching"])
        from sonara.services.migrate.identity import validate_matching

        plan.matching = validate_matching(fields["matching"])
    if "metadata_policy" in fields:
        plan.metadata_policy = validate_metadata_policy(fields["metadata_policy"])
    if "playlist_conflict" in fields:
        if fields["playlist_conflict"] not in PLAYLIST_CONFLICTS:
            raise ValidationFailed({"playlist_conflict": [f"one of {', '.join(PLAYLIST_CONFLICTS)}"]})
        if fields["playlist_conflict"] == "replace" and not may_replace(user):
            raise ValidationFailed({"playlist_conflict": [REPLACE_REASON]})
        plan.playlist_conflict = fields["playlist_conflict"]
    if "automation_policy" in fields:
        plan.automation_policy = validate_automation(db, user, fields["automation_policy"])
    if "sync" in fields:
        plan.sync = validate_sync(fields["sync"])
    if "template_ref" in fields:
        plan.template_ref = plain_text(fields["template_ref"], 200) or None
    if "wizard_step" in fields:
        step = fields["wizard_step"]
        if step is not None and step not in WIZARD_STEPS:
            raise ValidationFailed({"wizard_step": [f"one of {', '.join(WIZARD_STEPS)}"]})
        plan.wizard_step = step


def archive(db: Session, user: User, plan: MigrationPlan) -> MigrationPlan:
    """Archive a plan (kept for its jobs' history). Refused while one of its jobs is active."""
    if plan.owner_id != user.id and not _manage(user):
        raise Forbidden("Only the plan's owner or an administrator can archive it.")
    active = db.scalar(select(MigrationJob.id).where(MigrationJob.plan_id == plan.id,
                                                     MigrationJob.state.in_(JOB_ACTIVE)).limit(1))  # fmt: skip
    if active is not None:
        raise Conflict("A migration of this plan is still active.", details={"job_id": str(active)})
    plan.state = "archived"
    db.flush()
    return plan


def enabled_categories(plan: MigrationPlan) -> list[str]:
    """The categories a plan imports, in the order they run."""
    return [c for c, item in sorted((plan.categories or {}).items(), key=lambda kv: position(kv[0]))
            if isinstance(item, dict) and item.get("enabled", True) and c in CATEGORIES]  # fmt: skip


def options(plan: MigrationPlan | None, category: str) -> dict[str, Any]:
    """A category's settings in a plan (``{enabled, media_mode?, conflict?, options}``), with the plan-wide
    defaults filled in (``media_mode``, ``conflict`` from ``playlist_conflict`` for playlists)."""
    if plan is None:
        return {"enabled": True, "options": {}}
    item = dict((plan.categories or {}).get(category) or {})
    item.setdefault("options", {})
    if plan.media_mode and "media_mode" not in item and category in ("media", "storage"):
        item["media_mode"] = plan.media_mode
    if category in ("playlists", "smart_playlists") and "conflict" not in item:
        item["conflict"] = plan.playlist_conflict
    return item


# --- user mappings (decisions §17) -----------------------------------------------------------------------------


def user_mappings(db: Session, plan: MigrationPlan) -> list[MigrationUserMapping]:
    return list(db.scalars(select(MigrationUserMapping).where(MigrationUserMapping.plan_id == plan.id)
                           .order_by(MigrationUserMapping.source_user_id)))  # fmt: skip


def set_user_mapping(db: Session, user: User, plan: MigrationPlan, *, source_user_id: str, action: str,
                     user_id: uuid.UUID | None = None, source_user_name: str | None = None) -> MigrationUserMapping:  # fmt: skip
    """Map one source account (administrators only): ``existing`` (a Sonara account the administrator picks),
    ``create``/``historical`` (accounts MX's ``accounts.materialize`` creates at approval) or ``exclude``. Never
    automatic. Two source accounts onto one Sonara account is a conflict the wizard shows (MX's ``accounts``)."""
    if not _manage(user):
        raise Forbidden("Only an administrator can map other people's accounts.")
    source = db.get(MigrationSource, plan.source_id) if plan.source_id else None
    if source is None or source.scope != "server":
        raise ValidationFailed({"source_user_id": ["only a server source has other people's accounts to map: a "
                                                   "personal source imports into its owner's account"]})  # fmt: skip
    if action not in USER_MAPPING_ACTIONS:
        raise ValidationFailed({"action": [f"one of {', '.join(USER_MAPPING_ACTIONS)}"]})
    key = plain_text(source_user_id, 255)
    if not key:
        raise ValidationFailed({"source_user_id": ["required"]})
    if action == "existing":
        if user_id is None:
            raise ValidationFailed({"user_id": ["choose the Sonara account"]})
        target = db.get(User, user_id)
        if target is None or target.kind != "person":
            raise ValidationFailed({"user_id": ["unknown account"]})
    elif user_id is not None and action == "exclude":
        user_id = None
    row = db.scalar(select(MigrationUserMapping).where(MigrationUserMapping.plan_id == plan.id,
                                                       MigrationUserMapping.source_user_id == key))  # fmt: skip
    if row is None:
        row = MigrationUserMapping(plan_id=plan.id, source_user_id=key, action=action)
        db.add(row)
    row.action = action
    row.source_user_name = plain_text(source_user_name, 255) or row.source_user_name
    row.user_id = (
        user_id if action == "existing" else (row.user_id if action in ("create", "historical") else None)
    )
    row.confirmed_by_id, row.confirmed_at = user.id, utcnow()
    audit.record(db, "migration.user_mapping", actor=user, target_type="migration_plan", target_id=plan.id,
                 details={"source_user_id": key[:64], "action": action})  # fmt: skip
    db.flush()
    return row


def delete_user_mapping(db: Session, user: User, plan: MigrationPlan, source_user_id: str) -> bool:
    if not _manage(user):
        raise Forbidden("Only an administrator can map other people's accounts.")
    row = db.scalar(select(MigrationUserMapping).where(MigrationUserMapping.plan_id == plan.id,
                                                       MigrationUserMapping.source_user_id == source_user_id))  # fmt: skip
    if row is None:
        return False
    db.delete(row)
    db.flush()
    return True


# --- fingerprints ---------------------------------------------------------------------------------------------


def config_document(db: Session, plan: MigrationPlan, source: MigrationSource) -> dict[str, Any]:
    """Everything that changes what a run of the plan would do: its policies and categories, its user mappings, the
    source's path mappings, uploads and installation. The preview fingerprint covers it."""
    paths = list(db.scalars(select(MigrationPathMapping).where(MigrationPathMapping.source_id == source.id)
                            .order_by(MigrationPathMapping.position, MigrationPathMapping.id)))  # fmt: skip
    return {
        "plan": {"id": str(plan.id), "categories": plan.categories, "media_mode": plan.media_mode,
                 "matching": plan.matching, "metadata_policy": plan.metadata_policy,
                 "playlist_conflict": plan.playlist_conflict, "automation_policy": plan.automation_policy},
        "users": [{"source_user_id": m.source_user_id, "action": m.action,
                   "user_id": str(m.user_id) if m.user_id else None} for m in user_mappings(db, plan)],
        "paths": [{"prefix": p.source_prefix, "style": p.style, "case_insensitive": p.case_insensitive,
                   "unicode_form": p.unicode_form, "root": str(p.library_root_id), "dest": p.dest_prefix}
                  for p in paths],
        "source": {"id": str(source.id), "adapter": source.adapter, "installation_id": source.installation_id,
                   "uploads": [str(u) for u in source.upload_ids or []], "base_url": bool(source.base_url),
                   "state": source.state},
    }  # fmt: skip


def fingerprint(document: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":"), default=str)
                          .encode("utf-8")).hexdigest()  # fmt: skip


def out(db: Session, plan: MigrationPlan) -> dict[str, Any]:
    """The API shape of a plan (no credentials: plans never hold any)."""
    return {"id": plan.id, "owner_id": plan.owner_id, "source_id": plan.source_id, "name": plan.name,
            "mode": plan.mode, "wizard_step": plan.wizard_step, "categories": plan.categories,
            "media_mode": plan.media_mode, "matching": plan.matching, "metadata_policy": plan.metadata_policy,
            "playlist_conflict": plan.playlist_conflict, "automation_policy": plan.automation_policy,
            "sync": plan.sync, "state": plan.state, "template_ref": plan.template_ref,
            "cutover_at": plan.cutover_at, "created_at": plan.created_at, "updated_at": plan.updated_at,
            "user_mappings": [{"source_user_id": m.source_user_id, "source_user_name": m.source_user_name,
                               "action": m.action, "user_id": m.user_id, "invite_id": m.invite_id,
                               "confirmed_at": m.confirmed_at} for m in user_mappings(db, plan)]}  # fmt: skip


def touch(plan: MigrationPlan, when: datetime | None = None) -> None:
    plan.updated_at = when or utcnow()


__all__ = ["ALLOW_ALL_REASON", "MANAGE_ONLY", "METADATA_POLICIES", "PLAN_STATES", "REPLACE_REASON", "SYNC_MODES",
           "WIZARD_STEPS", "archive", "can_see", "config_document", "create", "delete_user_mapping",
           "enabled_categories", "fingerprint", "get_for", "list_plans", "may_replace", "options", "out",
           "set_user_mapping", "update", "user_mappings", "validate_automation", "validate_categories",
           "validate_metadata_policy", "validate_sync"]  # fmt: skip
