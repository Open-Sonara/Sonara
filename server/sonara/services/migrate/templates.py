"""Migration plan templates (builder MC; decisions §16, spec §54.48): the ``migration_plan`` template kind's validator
and applying a registry template to a plan (``template_ref``).

A plan preset (the template's ``content``, a file of its own in Sonara-Templates)::

    {"format": "sonara-migration-plan", "format_version": 1, "name": "Plex to Sonara", "description": "…",
     "version": "1.0.0", "author": "…", "min_sonara": "1.10.0",
     "plan": {"adapters": ["plex"], "mode": "simple", "categories": {"playlists": {"enabled": true, "options": {}}},
              "media_mode": "zero_copy", "matching": {…}, "metadata_policy": {"mode": "preserve"},
              "playlist_conflict": "separate", "automation_policy": {"mode": "suppress"},
              "sync": {"mode": "manual"}}}

:func:`validate_plan_template` checks the format, version, categories, modes and policies and **refuses** anything
that could carry a credential or something of one server: secret-looking keys (password, token, api key, cookie …),
URLs (with or without userinfo), absolute paths, ids (UUIDs, ``user_id`` and friends), encrypted values and long
token-like strings (MX59). A preset's automation policy is ``suppress`` or ``defer``: ``allow_selected`` names
workflows of one server and ``allow_all`` is only ever chosen by the person approving a migration.

Applying one (:func:`create_draft`, from the templates page) makes a **draft plan without a source** (``wizard_step``
``source``; the person picks or connects the source in the wizard, which keeps ``template_ref``); applying one to an
existing draft (:func:`apply_template`, ``POST /migration/plans/{id}/template``) replaces its configuration with the
preset's, checked against the plan's source and what the person may do (``plans.validate_categories``). Someone
without ``migration.manage`` gets ``separate`` for a preset's ``replace`` playlist conflict: only an administrator
could approve replacing playlists (``plans.may_replace``).
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, ValidationFailed
from sonara.core.text import plain_text
from sonara.models import MigrationPlan, User
from sonara.models.migrate import MEDIA_MODES, PLAN_MODES, PLAYLIST_CONFLICTS
from sonara.services.migrate.categories import CATEGORIES, PERSONAL_CATEGORIES, position

FORMAT = "sonara-migration-plan"
FORMAT_VERSION = 1
MAX_BYTES = 64 * 1024
MAX_OPTIONS = 8 * 1024
TOP_KEYS = {"format", "format_version", "name", "description", "version", "author", "min_sonara", "plan"}
PLAN_KEYS = {"adapters", "mode", "categories", "media_mode", "matching", "metadata_policy", "playlist_conflict",
             "automation_policy", "sync"}  # fmt: skip
CATEGORY_KEYS = {"enabled", "media_mode", "conflict", "options"}
TEMPLATE_POLICIES = ("suppress", "defer")
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")
ADAPTER = re.compile(r"^(?:[a-z][a-z0-9_]{1,40}|module:[a-z0-9][a-z0-9.-]{1,80}:[a-z0-9_-]{1,64})$")
# keys that hold secrets or one server's things (compared lower case; also as a ``_suffix``)
FORBIDDEN_KEYS = ("password", "passwd", "secret", "token", "access_token", "refresh_token", "api_key", "apikey",
                  "credential", "credentials", "cookie", "session", "authorization", "auth", "private_key",
                  "access_key", "secret_key", "salt", "url", "base_url", "uri", "host", "hostname", "path", "paths",
                  "user_id", "user_ids", "owner_id", "source_id", "source_user_id", "users",
                  "user_mappings", "path_mappings", "library_root_id", "workflow_ids", "email", "username")  # fmt: skip
_URL = re.compile(r"[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_USERINFO = re.compile(r"^[^\s/@:]+(?::[^\s/@]*)?@[^\s/@]+\.[^\s/@]+", re.IGNORECASE)  # user:pass@host
_WWW = re.compile(r"(?:^|\s)www\.[a-z0-9-]+\.", re.IGNORECASE)
_ABSOLUTE = re.compile(r"^(?:/|~[/\\]|[a-z]:[\\/]|\\\\)", re.IGNORECASE)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_TOKENISH = re.compile(r"^[A-Za-z0-9_\-+/=.]{32,}$")


def _scan(value: Any, where: str, errors: dict[str, list[str]], depth: int = 0) -> None:
    """Refuse anything that could carry a secret, a URL, a path or an id (MX59)."""
    if depth > 12:
        errors.setdefault(where, []).append("nested too deeply")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key)
            lowered = name.lower()
            here = f"{where}.{name}"
            if any(lowered == bad or lowered.endswith(f"_{bad}") for bad in FORBIDDEN_KEYS):
                errors.setdefault(here, []).append(
                    "plan templates never hold credentials, addresses, paths or accounts"
                )
                continue
            _scan(item, here, errors, depth + 1)
        return
    if isinstance(value, list):
        for index, item in enumerate(value[:500]):
            _scan(item, f"{where}.{index}", errors, depth + 1)
        return
    if not isinstance(value, str):
        return
    text = value.strip()
    problem = None
    if text.startswith("enc:"):
        problem = "holds an encrypted secret"
    elif _URL.search(text) or _WWW.search(text) or _USERINFO.search(text):
        problem = "holds an address (plan templates never name a server)"
    elif _ABSOLUTE.search(text):
        problem = "holds a file path (paths are chosen when the plan is used)"
    elif _UUID.search(text):
        problem = "holds an id of someone's server"
    elif _JWT.search(text) or (_TOKENISH.fullmatch(text) and not text.replace("_", "").isalpha()):
        problem = "looks like a token or key"
    if problem:
        errors.setdefault(where, []).append(problem)


def _version_ok(minimum: Any) -> str | None:
    from sonara import __version__
    from sonara.services.modules import manifest as mf

    if not isinstance(minimum, str) or not SEMVER.fullmatch(minimum):
        return "a version like 1.10.0"
    if mf.parse_version(minimum) > mf.parse_version(__version__):
        return f"it needs Sonara {minimum} or newer; this server runs {__version__}"
    return None


def _size(value: Any, limit: int, where: str, errors: dict[str, list[str]]) -> None:
    try:
        if len(json.dumps(value, separators=(",", ":"), default=str).encode("utf-8")) > limit:
            errors.setdefault(where, []).append(f"at most {limit // 1024} KB")
    except (TypeError, ValueError, RecursionError):
        errors.setdefault(where, []).append("values that aren't JSON")


def _categories(raw: Any, errors: dict[str, list[str]]) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.setdefault("content.plan.categories", []).append("an object of categories")
        return {}
    out: dict[str, Any] = {}
    for category, item in raw.items():
        where = f"content.plan.categories.{category}"
        if category not in CATEGORIES:
            errors.setdefault(where, []).append("unknown category")
            continue
        if isinstance(item, bool):
            item = {"enabled": item}
        if not isinstance(item, dict):
            errors.setdefault(where, []).append("an object ({enabled, options})")
            continue
        unknown = sorted(set(item) - CATEGORY_KEYS)
        if unknown:
            errors.setdefault(where, []).append(f"unknown keys {', '.join(unknown)}")
        entry: dict[str, Any] = {"enabled": bool(item.get("enabled", True))}
        options = item.get("options") or {}
        if not isinstance(options, dict):
            errors.setdefault(f"{where}.options", []).append("an object")
            options = {}
        _size(options, MAX_OPTIONS, f"{where}.options", errors)
        entry["options"] = options
        if item.get("media_mode") is not None:
            if item["media_mode"] not in MEDIA_MODES:
                errors.setdefault(f"{where}.media_mode", []).append(f"one of {', '.join(MEDIA_MODES)}")
            else:
                entry["media_mode"] = item["media_mode"]
        if item.get("conflict") is not None:
            if item["conflict"] not in PLAYLIST_CONFLICTS:
                errors.setdefault(f"{where}.conflict", []).append(f"one of {', '.join(PLAYLIST_CONFLICTS)}")
            else:
                entry["conflict"] = item["conflict"]
        out[category] = entry
    return dict(sorted(out.items(), key=lambda kv: position(kv[0])))


def validate_plan_template(data: dict[str, Any]) -> dict[str, Any]:
    """A plan preset, normalized (no credentials, URLs, paths or user ids): ``{name, description, version, author,
    min_sonara, plan: {adapters, mode, categories, media_mode, matching, metadata_policy, playlist_conflict,
    automation_policy, sync}}``. 422 with field paths otherwise."""
    from sonara.services.migrate import plans

    if not isinstance(data, dict):
        raise ValidationFailed({"content": ["a migration plan template (a JSON object)"]})
    errors: dict[str, list[str]] = {}
    _size(data, MAX_BYTES, "content", errors)
    if errors:
        raise ValidationFailed(errors)
    if data.get("format") != FORMAT:
        raise ValidationFailed(
            {"content.format": [f'this isn\'t a Sonara migration plan ("format": "{FORMAT}")']}
        )
    version = data.get("format_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValidationFailed({"content.format_version": ["a number"]})
    if version > FORMAT_VERSION:
        raise ValidationFailed({"content.format_version": [f"made with a newer Sonara (format version {version}); "
                                                           "update Sonara to use it"]})  # fmt: skip
    if version < FORMAT_VERSION:
        raise ValidationFailed({"content.format_version": ["not a format version Sonara knows"]})
    unknown = sorted(set(data) - TOP_KEYS)
    if unknown:
        errors.setdefault("content", []).append(f"unknown keys {', '.join(unknown)}")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        errors.setdefault("content.name", []).append("a name of 1 to 200 characters")
    description = data.get("description")
    if description is not None and (not isinstance(description, str) or len(description) > 2000):
        errors.setdefault("content.description", []).append("text of at most 2000 characters")
    for key in ("version",):
        if data.get(key) is not None and not SEMVER.fullmatch(str(data[key])):
            errors.setdefault(f"content.{key}", []).append("a version like 1.0.0")
    if data.get("min_sonara") is not None:
        problem = _version_ok(data["min_sonara"])
        if problem:
            errors.setdefault("content.min_sonara", []).append(problem)
    plan = data.get("plan")
    if not isinstance(plan, dict):
        errors.setdefault("content.plan", []).append("an object with the plan's settings")
        raise ValidationFailed(errors)
    unknown = sorted(set(plan) - PLAN_KEYS)
    if unknown:
        errors.setdefault("content.plan", []).append(f"unknown keys {', '.join(unknown)}")
    # category names are checked by _categories ("users" is the accounts category, not an account)
    _scan({k: v for k, v in data.items() if k not in ("description", "plan")}, "content", errors)
    _scan({k: v for k, v in plan.items() if k != "categories"}, "content.plan", errors)
    if isinstance(plan.get("categories"), dict):
        for category, item in plan["categories"].items():
            _scan(item, f"content.plan.categories.{category}", errors)
    if isinstance(description, str):
        _scan(description, "content.description", errors)
    adapters = plan.get("adapters") or []
    if (
        not isinstance(adapters, list)
        or len(adapters) > 20
        or not all(isinstance(a, str) and ADAPTER.fullmatch(a) for a in adapters)
    ):
        errors.setdefault("content.plan.adapters", []).append(
            "a list of source types (plex, subsonic, lidarr …)"
        )
        adapters = []
    mode = plan.get("mode") or "simple"
    if mode not in PLAN_MODES:
        errors.setdefault("content.plan.mode", []).append(f"one of {', '.join(PLAN_MODES)}")
    media_mode = plan.get("media_mode")
    if media_mode is not None and media_mode not in MEDIA_MODES:
        errors.setdefault("content.plan.media_mode", []).append(f"one of {', '.join(MEDIA_MODES)}")
    conflict = plan.get("playlist_conflict") or "separate"
    if conflict not in PLAYLIST_CONFLICTS:
        errors.setdefault("content.plan.playlist_conflict", []).append(
            f"one of {', '.join(PLAYLIST_CONFLICTS)}"
        )
    matching = plan.get("matching") or {}
    if not isinstance(matching, dict):
        errors.setdefault("content.plan.matching", []).append("an object")
        matching = {}
    _size(matching, MAX_OPTIONS, "content.plan.matching", errors)
    categories = _categories(plan.get("categories"), errors)
    if not any(item.get("enabled") for item in categories.values()):
        errors.setdefault("content.plan.categories", []).append("enable at least one kind of data")
    policy_raw = plan.get("automation_policy") or {}
    policy_mode = policy_raw.get("mode") if isinstance(policy_raw, dict) else None
    if (
        not isinstance(policy_raw, dict)
        or set(policy_raw) - {"mode"}
        or (policy_mode or "suppress") not in TEMPLATE_POLICIES
    ):
        errors.setdefault("content.plan.automation_policy", []).append(
            "suppress or defer: a template never lets automations run on imported data (that's chosen when a "
            "migration is approved)"
        )  # fmt: skip
    metadata_policy: dict[str, Any] = {}
    sync: dict[str, Any] = {}
    try:
        metadata_policy = plans.validate_metadata_policy(plan.get("metadata_policy"))
    except ValidationFailed as exc:
        for key, messages in (exc.details or {}).get("fields", {}).items():
            errors.setdefault(f"content.plan.{key}", []).extend(messages)
    try:
        sync = plans.validate_sync(plan.get("sync"))
    except ValidationFailed as exc:
        for key, messages in (exc.details or {}).get("fields", {}).items():
            errors.setdefault(f"content.plan.{key}", []).extend(messages)
    if errors:
        raise ValidationFailed(errors)
    return {
        "name": str(name).strip()[:200], "description": (description or "").strip()[:2000] or None,
        "version": data.get("version"), "author": plain_text(data.get("author"), 200) or None,
        "min_sonara": data.get("min_sonara"),
        "plan": {"adapters": list(dict.fromkeys(adapters)), "mode": mode, "categories": categories,
                 "media_mode": media_mode, "matching": matching, "metadata_policy": metadata_policy,
                 "playlist_conflict": conflict, "automation_policy": {"mode": policy_mode or "suppress"},
                 "sync": sync},
    }  # fmt: skip


def _normalized(data: dict[str, Any]) -> dict[str, Any]:
    """Accept the raw template content or the already normalized form."""
    if data.get("format") == FORMAT:
        return validate_plan_template(data)
    if isinstance(data.get("plan"), dict) and "format" not in data:
        return data
    return validate_plan_template(data)


def _personal_categories(
    user: User, categories: dict[str, Any], *, personal_source: bool = False
) -> dict[str, Any]:
    """The preset's categories the person may plan: everything for ``migration.manage`` (with a server source or no
    source yet); else personal categories only (the others are kept off, so the plan stays valid). Without
    ``migration.manage`` a category's ``replace`` conflict is dropped too (approving it needs an administrator)."""
    from sonara.services.migrate.plans import MANAGE_ONLY, may_replace

    if user.has_permission("migration.manage") and not personal_source:
        return categories
    out: dict[str, Any] = {}
    for category, item in categories.items():
        allowed = category in PERSONAL_CATEGORIES and category not in MANAGE_ONLY
        entry = {k: v for k, v in item.items() if k != "media_mode"}
        if entry.get("conflict") == "replace" and not may_replace(user):
            entry.pop("conflict")
        if not allowed:
            entry["enabled"] = False
        out[category] = entry
    return out


def _playlist_conflict(user: User, value: str) -> str:
    """The preset's playlist conflict, or ``separate`` instead of ``replace`` for someone who couldn't have it
    approved (``plans.may_replace``), so the plan stays valid."""
    from sonara.services.migrate.plans import may_replace

    return "separate" if value == "replace" and not may_replace(user) else value


def create_draft(db: Session, user: User, data: dict[str, Any], *, name: str, ref: str | None = None
                 ) -> MigrationPlan:  # fmt: skip
    """Applying a ``migration_plan`` template (``services/templates.apply``): a draft plan with no source yet, the
    preset's settings validated, ``template_ref`` = ``ref``. Needs ``migration.use`` (checked by the caller)."""
    from sonara.services.migrate import plans

    if not user.has_permission("migration.use"):
        raise Forbidden("Applying migration plan templates needs migration.use.")
    preset = _normalized(data)
    settings = preset["plan"]
    manage = user.has_permission("migration.manage")
    plan = MigrationPlan(owner_id=user.id, source_id=None,
                         name=plain_text(name or preset["name"], 200) or "Migration",
                         mode=settings["mode"], wizard_step="source",
                         categories=_personal_categories(user, settings["categories"]),
                         media_mode=settings["media_mode"] if manage else None,
                         matching=dict(settings["matching"]), metadata_policy=settings["metadata_policy"],
                         playlist_conflict=_playlist_conflict(user, settings["playlist_conflict"]),
                         automation_policy=plans.validate_automation(db, user, settings["automation_policy"]),
                         sync=settings["sync"], state="draft",
                         template_ref=plain_text(ref, 200) if ref else None)  # fmt: skip
    db.add(plan)
    db.flush()
    return plan


def apply_template(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any], *,
                   ref: str | None = None) -> MigrationPlan:  # fmt: skip
    """Apply a validated preset to a draft plan (``template_ref`` = ``ref``)."""
    from sonara.services.migrate import plans

    if plan.owner_id != user.id and not user.has_permission("migration.manage"):
        raise Forbidden("Only the plan's owner or an administrator can change it.")
    if plan.state != "draft":
        raise Conflict("Templates apply to draft plans only.", details={"state": plan.state})
    preset = _normalized(data)
    settings = preset["plan"]
    if plan.source_id is None:
        manage = user.has_permission("migration.manage")
        plan.mode = settings["mode"]
        plan.categories = _personal_categories(user, settings["categories"])
        plan.media_mode = settings["media_mode"] if manage else None
        plan.matching = dict(settings["matching"])
        plan.metadata_policy = settings["metadata_policy"]
        plan.playlist_conflict = _playlist_conflict(user, settings["playlist_conflict"])
        plan.automation_policy = plans.validate_automation(db, user, settings["automation_policy"])
        plan.sync = settings["sync"]
        plan.template_ref = plain_text(ref, 200) if ref else plan.template_ref
        db.flush()
        return plan
    from sonara.models import MigrationSource

    source = db.get(MigrationSource, plan.source_id)
    personal = source is not None and source.scope == "personal"
    categories = _personal_categories(user, settings["categories"], personal_source=personal)
    media_mode = settings["media_mode"] if user.has_permission("migration.manage") else None
    return plans.update(db, user, plan, mode=settings["mode"], categories=categories, media_mode=media_mode,
                        matching=dict(settings["matching"]), metadata_policy=settings["metadata_policy"],
                        playlist_conflict=_playlist_conflict(user, settings["playlist_conflict"]),
                        automation_policy=settings["automation_policy"], sync=settings["sync"],
                        template_ref=ref)  # fmt: skip


__all__ = ["FORMAT", "FORMAT_VERSION", "apply_template", "create_draft", "validate_plan_template"]
