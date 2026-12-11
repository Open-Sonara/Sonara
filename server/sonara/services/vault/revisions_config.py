"""Revisions of configuration (Phase 40, spec 55.25): public settings groups, collection profiles (which Watch's
monitoring uses too), quality profiles, storage routing rules, module configurations and themes. Network routing is
the ``storage_streaming`` settings group.

Each state is an allowlist of the entity's fields, without secrets:

* settings: the public groups only (internal ones such as ``service_keys``, ``setup`` or ``vault_recovery`` keep no
  revisions); a value that looks like a credential (a URL with a password, text under a secret-sounding key) is left
  out and named in ``redacted``, and a restore keeps the current value for it;
* module configurations: the values of fields the module's ``config_schema`` doesn't mark ``secret`` (the encrypted
  secrets are never read); a restore leaves the secret fields as they are;
* profiles, rules and themes hold no secrets (themes leave out the address they were downloaded from).

A restore goes through the owning service, which checks the old values again against today's rules (a profile setting
the server's limits no longer allow, a rule whose location is gone, a theme that fails today's contrast checks are
refused with the service's own validation error). Official collection and quality profiles are rewritten by Sonara
itself (``ensure_official``) and keep no revisions.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import ValidationError
from sqlalchemy import ColumnElement, or_, true
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.models import (
    Artwork,
    CollectionProfile,
    Module,
    ModuleConfiguration,
    QualityProfile,
    StorageRoutingRule,
    Theme,
    User,
    VaultRevision,
)
from sonara.services.vault import revisions


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def scrub(values: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """``values`` without the top-level keys whose value looks like a secret (:func:`revisions.clean`)."""
    kept: dict[str, Any] = {}
    dropped: list[str] = []
    for key, value in values.items():
        try:
            revisions.clean({key: value})
        except revisions.SecretInState:
            dropped.append(key)
            continue
        kept[key] = value
    return kept, sorted(dropped)


def _system_only(permission: str) -> Any:
    def scope(user: User) -> ColumnElement[bool] | None:
        return true() if user.has_permission(permission) or user.has_permission("system.manage") else None

    return scope


def _personal_or(permission: str) -> Any:
    """Personal profiles: their owner's; profiles everyone shares: holders of ``permission``."""

    def scope(user: User) -> ColumnElement[bool]:
        own = VaultRevision.owner_id == user.id
        if user.has_permission(permission):
            return or_(own, VaultRevision.state["scope"].astext == "system")
        return own

    return scope


def _owner_or_self(db: Session, user: User, owner_id: uuid.UUID | None) -> User:
    """Who a personal entity is changed as: its owner (a Vault manager restores someone else's profile on their
    behalf); system ones as the person restoring, whose permissions the service checks."""
    if owner_id is None or owner_id == user.id:
        return user
    owner = db.get(User, owner_id)
    if owner is None or not owner.is_active:
        raise Forbidden("The owner of this profile no longer has an active account.")
    return owner


# --- settings ---------------------------------------------------------------------------------------------------


def capture_settings(db: Session, group: str, new: Any, actor: User | None) -> None:
    """Before ``put_group`` saves a public group: a revision of its current values when they change."""
    from sonara.models import SystemSetting
    from sonara.services import settings as settings_service

    model = settings_service.GROUPS.get(group)
    if model is None:
        return  # internal groups keep no revisions
    current = settings_service._from_row(model, db.get(SystemSetting, group)).model_dump(mode="json")
    if current == new.model_dump(mode="json"):
        return
    revisions.capture(db, entity_type="settings", entity_id=group, owner_id=None,
                      actor_id=actor.id if actor else None, source="user" if actor else "system",
                      summary=f"Before the {group} settings changed")  # fmt: skip


def _load_settings(db: Session, entity_id: str) -> tuple[str, Any] | None:
    from sonara.models import SystemSetting
    from sonara.services import settings as settings_service

    model = settings_service.GROUPS.get(entity_id)
    if model is None:
        return None
    return entity_id, settings_service._from_row(model, db.get(SystemSetting, entity_id))


def _settings_state(db: Session, entity: tuple[str, Any]) -> dict[str, Any]:
    del db
    group, values = entity
    kept, redacted = scrub(values.model_dump(mode="json"))
    return {"group": group, "values": kept, "redacted": redacted}


def _settings_permission(group: str) -> str:
    from sonara.api.v1.settings import _GROUP_PERMISSIONS

    return _GROUP_PERMISSIONS.get(group, "system.manage")


def _settings_scope(user: User) -> ColumnElement[bool] | None:
    from sonara.services import settings as settings_service

    if user.has_permission("system.manage"):
        return true()
    groups = [g for g in settings_service.GROUPS if user.has_permission(_settings_permission(g))]
    return VaultRevision.entity_id.in_(groups) if groups else None


def _settings_diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    return {"fields": revisions.field_diff(a.get("values") or {}, b.get("values") or {})}


def _restore_settings(db: Session, user: User, entity: tuple[str, Any] | None, revision: VaultRevision,
                      request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    from sonara.api.v1.settings import _authorize_group
    from sonara.services import settings as settings_service
    from sonara.services import settings_changes

    del request
    assert entity is not None
    group, current = entity
    _authorize_group(user, group)
    state = revision.state or {}
    fields = settings_service.GROUPS[group].model_fields
    stored = {k: v for k, v in (state.get("values") or {}).items() if k in fields}
    settings_changes.save_group(db, group, {**current.model_dump(mode="json"), **stored}, actor=user)
    notes = []
    if state.get("redacted"):
        notes.append(f"Kept as they are now (never stored in revisions): {', '.join(state['redacted'])}.")
    gone = sorted(k for k in (state.get("values") or {}) if k not in fields)
    if gone:
        notes.append(f"No longer settings: {', '.join(gone)}.")
    return {"entity_id": group, "notes": notes}


# --- collection profiles ----------------------------------------------------------------------------------------


def capture_collection_profile(db: Session, profile: CollectionProfile, actor: User) -> None:
    revisions.capture(db, entity_type="collection_profile", entity_id=str(profile.id), owner_id=profile.owner_id,
                      actor_id=actor.id, source="user", summary="Before the profile changed")  # fmt: skip


def _load_collection_profile(db: Session, entity_id: str) -> CollectionProfile | None:
    profile_id = _uuid(entity_id)
    return db.get(CollectionProfile, profile_id) if profile_id is not None else None


def _collection_profile_state(db: Session, profile: CollectionProfile) -> dict[str, Any]:
    del db
    return {"name": profile.name, "description": profile.description, "scope": profile.scope,
            "owner_id": profile.owner_id, "settings": profile.settings, "origin": profile.origin}  # fmt: skip


def _restore_collection_profile(db: Session, user: User, profile: CollectionProfile | None, revision: VaultRevision,
                                request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    from sonara.services.collections import profiles

    del request
    assert profile is not None
    state = revision.state or {}
    actor = _owner_or_self(db, user, profile.owner_id if profile.scope != "system" else None)
    profiles.update(db, actor, profile.id, {"name": state.get("name") or profile.name,
                                            "description": state.get("description"),
                                            "settings": state.get("settings") or {}})  # fmt: skip
    return {"entity_id": str(profile.id), "notes": []}


# --- quality profiles -------------------------------------------------------------------------------------------


def capture_quality_profile(db: Session, profile: QualityProfile, actor: User) -> None:
    revisions.capture(db, entity_type="quality_profile", entity_id=str(profile.id), owner_id=profile.owner_id,
                      actor_id=actor.id, source="user", summary="Before the profile changed")  # fmt: skip


def _load_quality_profile(db: Session, entity_id: str) -> QualityProfile | None:
    profile_id = _uuid(entity_id)
    return db.get(QualityProfile, profile_id) if profile_id is not None else None


def _quality_profile_state(db: Session, profile: QualityProfile) -> dict[str, Any]:
    del db
    return {"name": profile.name, "description": profile.description, "scope": profile.scope,
            "owner_id": profile.owner_id, "settings": profile.settings, "origin": profile.origin}  # fmt: skip


def _restore_quality_profile(db: Session, user: User, profile: QualityProfile | None, revision: VaultRevision,
                             request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    from sonara.services.quality import profiles

    del request
    assert profile is not None
    state = revision.state or {}
    actor = _owner_or_self(db, user, profile.owner_id if profile.scope != "system" else None)
    profiles.update(db, actor, profile, name=state.get("name") or profile.name,
                    description=state.get("description") or "", settings=state.get("settings") or {})  # fmt: skip
    return {"entity_id": str(profile.id), "notes": []}


# --- storage routing rules --------------------------------------------------------------------------------------


def capture_storage_rule(db: Session, rule: StorageRoutingRule, actor: User | None) -> None:
    revisions.capture(db, entity_type="storage_rule", entity_id=str(rule.id), owner_id=None,
                      actor_id=actor.id if actor else None, source="user", summary="Before the rule changed")  # fmt: skip


def _load_storage_rule(db: Session, entity_id: str) -> StorageRoutingRule | None:
    rule_id = _uuid(entity_id)
    return db.get(StorageRoutingRule, rule_id) if rule_id is not None else None


def _storage_rule_state(db: Session, rule: StorageRoutingRule) -> dict[str, Any]:
    from sonara.models import StorageLocation
    from sonara.services.storage.jobs.rules import FIELDS

    location = db.get(StorageLocation, rule.location_id) if rule.location_id else None
    return {**{key: getattr(rule, key) for key in FIELDS}, "location": location.name if location else None}


def _restore_storage_rule(db: Session, user: User, rule: StorageRoutingRule | None, revision: VaultRevision,
                          request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    from sonara.services.storage.jobs import rules

    del request
    assert rule is not None
    if not (user.has_permission("storage.manage") or user.has_permission("system.manage")):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["storage.manage"]})
    state = revision.state or {}
    changes = {key: state[key] for key in rules.FIELDS if key in state}
    changes["location_id"] = _uuid(changes.get("location_id"))
    notes = []
    if changes.get("enabled") and (changes.get("options") or {}).get("delete_source"):
        # a rule that deletes originals comes back turned off: it acts on its own once on
        changes["enabled"] = False
        notes.append(
            "It deletes the originals it moves, so it comes back turned off: turn it on when you're sure."
        )
    rules.update_rule(db, rule, changes, actor=user)
    return {"entity_id": str(rule.id), "notes": notes}


# --- module configurations --------------------------------------------------------------------------------------


def capture_module_config(db: Session, module: Module, actor: User | None) -> None:
    revisions.capture(db, entity_type="module_config", entity_id=module.id, owner_id=None,
                      actor_id=actor.id if actor else None, source="user",
                      summary="Before the module's settings changed")  # fmt: skip


def _secret_keys(module: Module) -> set[str]:
    schema: dict[str, Any] = (module.manifest or {}).get("config_schema") or {}
    return {key for key, spec in schema.items() if isinstance(spec, dict) and spec.get("secret")}


def _load_module(db: Session, entity_id: str) -> Module | None:
    return db.get(Module, entity_id)


def _module_state(db: Session, module: Module) -> dict[str, Any]:
    row = db.get(ModuleConfiguration, module.id)
    secret = _secret_keys(module)
    # the plain values only: the encrypted secrets (row.secrets_encrypted) are never read
    plain = {k: v for k, v in ((row.values if row is not None else None) or {}).items() if k not in secret}
    kept, redacted = scrub(plain)
    return {"name": module.name, "module_version": module.version, "values": kept, "redacted": redacted}


def _module_diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    return {"fields": revisions.field_diff(a.get("values") or {}, b.get("values") or {})}


def _restore_module(db: Session, user: User, module: Module | None, revision: VaultRevision,
                    request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    from sonara.services.modules import service

    del request
    assert module is not None
    if not user.has_permission("system.manage"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["system.manage"]})
    state = revision.state or {}
    schema: dict[str, Any] = (module.manifest or {}).get("config_schema") or {}
    secret = _secret_keys(module)
    current = service.config_values(db, module)
    stored = state.get("values") or {}
    # every plain field the module has today: the revision's value, else today's (secret fields aren't sent, so
    # they stay as they are)
    values = {key: stored.get(key, current.get(key)) for key in schema if key not in secret}
    _config, warning = service.configure(db, user, module, values)
    notes = [warning] if warning else []
    gone = sorted(k for k in stored if k not in schema)
    if gone:
        notes.append(f"No longer settings of this module: {', '.join(gone)}.")
    if state.get("redacted"):
        notes.append(f"Kept as they are now (never stored in revisions): {', '.join(state['redacted'])}.")
    return {"entity_id": module.id, "notes": notes}


# --- themes -----------------------------------------------------------------------------------------------------

_THEME_FIELDS = ("name", "version", "author", "license", "description", "official", "source", "modes", "radius",
                 "font", "preview_artwork_id", "background_artwork_id", "backgrounds", "components", "requires",
                 "suggests", "enabled")  # fmt: skip


def capture_theme(db: Session, theme: Theme, actor: User | None) -> None:
    revisions.capture(db, entity_type="theme", entity_id=theme.id, owner_id=None,
                      actor_id=actor.id if actor else None, source="user", summary="Before the theme changed")  # fmt: skip


def _load_theme(db: Session, entity_id: str) -> Theme | None:
    return db.get(Theme, entity_id)


def _theme_state(db: Session, theme: Theme) -> dict[str, Any]:
    del db
    return {key: getattr(theme, key) for key in _THEME_FIELDS}


def _check_theme(state: dict[str, Any]) -> None:
    """Today's rules for what a theme may hold (``themes.validate`` checks a manifest with downloadable images; a
    revision refers to images already stored)."""
    from sonara.services import themes

    problems: dict[str, list[str]] = {}
    modes = state.get("modes") or {}
    if not isinstance(modes, dict) or not modes or set(modes) - {"dark", "light"}:
        problems["modes"] = ["dark and/or light colors"]
    else:
        for mode, colors in modes.items():
            try:
                themes.Colors.model_validate(colors)
            except ValidationError as exc:
                problems[f"modes.{mode}"] = [str(e["msg"]) for e in exc.errors()][:5]
        if not problems:
            for mode, result in themes.report(modes).items():
                if not result["ok"]:
                    problems[f"modes.{mode}"] = ["fails today's contrast checks"]
    try:
        themes.Components.model_validate(state.get("components") or {})
    except ValidationError as exc:
        problems["components"] = [str(e["msg"]) for e in exc.errors()][:5]
    for key, model in (("requires", themes.Requirement), ("suggests", themes.Suggestion)):
        try:
            for item in state.get(key) or []:
                model.model_validate(item)
        except ValidationError as exc:
            problems[key] = [str(e["msg"]) for e in exc.errors()][:5]
    radius = state.get("radius")
    if not isinstance(radius, int) or not 0 <= radius <= 24:
        problems["radius"] = ["0-24"]
    if state.get("font") not in ("system", "serif", "mono", "rounded"):
        problems["font"] = ["system, serif, mono or rounded"]
    if not str(state.get("name") or "").strip():
        problems["name"] = ["required"]
    if problems:
        raise ValidationFailed(problems)


def _restore_theme(db: Session, user: User, theme: Theme | None, revision: VaultRevision,
                   request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    del request
    assert theme is not None
    if not user.has_permission("system.manage"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["system.manage"]})
    state = dict(revision.state or {})
    _check_theme(state)
    notes: list[str] = []

    def artwork(value: Any) -> uuid.UUID | None:
        artwork_id = _uuid(value)
        if artwork_id is not None and db.get(Artwork, artwork_id) is None:
            notes.append("An image of the theme no longer exists, so it's left out.")
            return None
        return artwork_id

    backgrounds = {}
    for area, item in (state.get("backgrounds") or {}).items():
        if isinstance(item, dict) and artwork(item.get("artwork_id")) is not None:
            backgrounds[area] = item
    for key in ("name", "version", "author", "license", "description", "modes", "radius", "font", "components",
                "requires", "suggests", "enabled"):  # fmt: skip
        if key in state:
            setattr(theme, key, state[key])
    theme.preview_artwork_id = artwork(state.get("preview_artwork_id"))
    theme.background_artwork_id = artwork(state.get("background_artwork_id"))
    theme.backgrounds = backgrounds
    db.flush()
    return {"entity_id": theme.id, "notes": sorted(set(notes))}


# --- registration -----------------------------------------------------------------------------------------------


def _label_of(key: str) -> Any:
    return lambda state: str(state.get(key) or "")


revisions.register(revisions.Kind(
    entity_type="settings", label="Settings", load=_load_settings, state=_settings_state, owner_of=lambda e: None,
    scope=_settings_scope, restorer=_restore_settings, name_of=_label_of("group"), diff=_settings_diff,
    details=lambda state: {"redacted": state.get("redacted") or []}))  # fmt: skip
revisions.register(revisions.Kind(
    entity_type="collection_profile", label="Collection profile", load=_load_collection_profile,
    state=_collection_profile_state, owner_of=lambda p: p.owner_id, scope=_personal_or("collections.manage"),
    restorer=_restore_collection_profile, details=lambda state: {"scope": state.get("scope")}))  # fmt: skip
revisions.register(revisions.Kind(
    entity_type="quality_profile", label="Quality profile", load=_load_quality_profile, state=_quality_profile_state,
    owner_of=lambda p: p.owner_id, scope=_personal_or("quality.manage"), restorer=_restore_quality_profile,
    details=lambda state: {"scope": state.get("scope")}))  # fmt: skip
revisions.register(revisions.Kind(
    entity_type="storage_rule", label="Storage rule", load=_load_storage_rule, state=_storage_rule_state,
    owner_of=lambda r: None, scope=_system_only("storage.manage"), restorer=_restore_storage_rule))  # fmt: skip
revisions.register(revisions.Kind(
    entity_type="module_config", label="Module settings", load=_load_module, state=_module_state,
    owner_of=lambda m: None, scope=_system_only("system.manage"), restorer=_restore_module, diff=_module_diff,
    details=lambda state: {"redacted": state.get("redacted") or []}))  # fmt: skip
revisions.register(revisions.Kind(
    entity_type="theme", label="Theme", load=_load_theme, state=_theme_state, owner_of=lambda t: None,
    scope=_system_only("system.manage"), restorer=_restore_theme))  # fmt: skip

__all__ = ["capture_collection_profile", "capture_module_config", "capture_quality_profile", "capture_settings",
           "capture_storage_rule", "capture_theme", "scrub"]  # fmt: skip
