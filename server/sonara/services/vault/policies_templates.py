"""Portable backup policies: template kind ``backup_policy`` (owner: policies builder; decisions §14, VX14).

The portable form is ``{"format": "sonara.backup_policy", "version": 1, "name", "description", "policy",
"destinations"}``. ``policy`` holds the policy's own rules (categories, type, schedule, retention, checks, limits,
priority, failure and notification behaviour, objectives, the 3-2-1 target); nothing that belongs to one server goes
in: no destinations, libraries, keys, credentials, ids or the schedule's time zone. ``destinations`` describes what the
policy's destinations were ("an encrypted off-site destination") so whoever imports it knows what to choose.

An imported policy arrives **disabled** and **needing review** (``needs_review``; origin ``template``): its
destinations and libraries are chosen at review, and enabling it needs ``needs_review`` cleared in the same change.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import User, VaultDestination, VaultPolicy
from sonara.services.vault import policies

__all__ = ["FORMAT", "FORMAT_VERSION", "export_portable", "import_portable", "parse_portable"]

FORMAT = "sonara.backup_policy"
FORMAT_VERSION = 1
MAX_BYTES = 64 * 1024
PORTABLE_FIELDS = tuple(k for k in policies.FIELDS if k not in ("name", "description", "enabled", "needs_review",
                                                               "destination_ids", "library_root_ids"))  # fmt: skip
REQUIREMENT_KEYS = ("offsite", "encrypted", "independent", "immutable")


def _requirement(facts: dict[str, Any]) -> dict[str, Any]:
    flags = {"offsite": facts["offsite"] is True, "encrypted": facts["encryption"] != "none",
             "independent": facts["role"] == "independent", "immutable": facts["immutable"] is True}  # fmt: skip
    words = [w for w, on in (("encrypted", flags["encrypted"]), ("immutable", flags["immutable"])) if on]
    where = "off-site" if flags["offsite"] else "independent" if flags["independent"] else "local"
    phrase = " ".join([*words, where])
    return {**flags, "label": f"{'An' if phrase[0] in 'aeiou' else 'A'} {phrase} destination"}


def export_portable(db: Session, policy: VaultPolicy) -> dict[str, Any]:
    """The portable form of a policy (template kind ``backup_policy``'s ``content``)."""
    from sonara.services.vault import policies_assessment

    rules = {key: copy.deepcopy(getattr(policy, key)) for key in PORTABLE_FIELDS}
    schedule = dict(rules.get("schedule") or {})
    schedule.pop("timezone", None)
    rules["schedule"] = schedule
    rows = [d for d in (db.get(VaultDestination, i) for i in policy.destination_ids or []) if d is not None]
    requirements = [_requirement(policies_assessment.destination_facts(db, d)) for d in rows]
    return {"format": FORMAT, "version": FORMAT_VERSION, "name": policy.name, "description": policy.description,
            "policy": json.loads(json.dumps(rules, default=str)), "destinations": requirements}  # fmt: skip


def _parse(content: Any) -> tuple[str, str | None, dict[str, Any], list[dict[str, Any]], list[str]]:
    if not isinstance(content, dict):
        raise ValidationFailed({"content": ["A backup policy file (a JSON object)."]})
    try:
        size = len(json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationFailed({"content": ["The file holds values that aren't JSON."]}) from exc
    if size > MAX_BYTES:
        raise ValidationFailed({"content": [f"A policy file can be at most {MAX_BYTES // 1024} KB."]})
    if content.get("format") != FORMAT:
        raise ValidationFailed(
            {"content.format": [f'This isn\'t a Sonara backup policy ("format": "{FORMAT}").']}
        )
    version = content.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValidationFailed({"content.version": ["A number."]})
    if version > FORMAT_VERSION:
        raise ValidationFailed({"content.version": [f"Made with a newer Sonara (format version {version}); update "
                                                    "Sonara to import it."]})  # fmt: skip
    if version < FORMAT_VERSION:
        raise ValidationFailed({"content.version": ["Not a format version Sonara knows."]})
    name = content.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise ValidationFailed({"content.name": ["A name of 1 to 100 characters."]})
    description = content.get("description")
    if description is not None and (not isinstance(description, str) or len(description) > 2000):
        raise ValidationFailed({"content.description": ["Text of at most 2000 characters."]})
    raw = content.get("policy")
    if not isinstance(raw, dict):
        raise ValidationFailed({"content.policy": ["An object with the policy's rules."]})
    ignored = sorted(k for k in raw if k not in PORTABLE_FIELDS)
    rules = {k: v for k, v in raw.items() if k in PORTABLE_FIELDS}
    if isinstance(rules.get("schedule"), dict):
        rules["schedule"] = {k: v for k, v in rules["schedule"].items() if k != "timezone"}
    try:
        checked = policies.validate(
            None, {**rules, "name": name.strip(), "enabled": False, "needs_review": True}
        )
    except ValidationFailed as exc:
        fields = (exc.details or {}).get("fields") or {}
        raise ValidationFailed({f"content.policy.{k}": v for k, v in fields.items()}) from exc
    requirements: list[dict[str, Any]] = []
    raw_requirements = content.get("destinations") or []
    if not isinstance(raw_requirements, list) or len(raw_requirements) > 20:
        raise ValidationFailed({"content.destinations": ["A list of up to 20 destination requirements."]})
    for item in raw_requirements:
        if not isinstance(item, dict):
            raise ValidationFailed({"content.destinations": ["Each requirement is an object."]})
        flags = {k: item.get(k) is True for k in REQUIREMENT_KEYS}
        label = item.get("label")
        requirements.append({**flags, "label": label[:200] if isinstance(label, str) and label.strip()
                             else "A destination"})  # fmt: skip
    rules_out = {k: checked[k] for k in PORTABLE_FIELDS}
    return name.strip(), (description or "").strip()[:2000] or None, rules_out, requirements, ignored


def parse_portable(content: dict[str, Any]) -> dict[str, Any]:
    """Check a portable policy (``templates.validate`` for kind ``backup_policy``); 422 when this server can't read
    it. Returns the validated rules."""
    return _parse(content)[2]


def import_portable(
    db: Session,
    user: User,
    content: dict[str, Any],
    *,
    origin: str = "template",
    name: str | None = None,
    ip_address: str | None = None,
) -> tuple[VaultPolicy, dict[str, Any]]:
    """Create a disabled policy needing review from a portable one; returns (policy, review): what was turned off,
    left out and ignored, and the destinations to choose."""
    title, description, rules, requirements, ignored = _parse(content)
    wanted = ((name or "").strip() or title)[:100]
    data = {**rules, "name": policies.free_name(db, wanted), "description": description, "enabled": False,
            "needs_review": True, "destination_ids": [], "library_root_ids": None}  # fmt: skip
    policy = policies.create_policy(db, data, actor=user, origin=origin if origin in ("template",) else "template",
                                    ip_address=ip_address)  # fmt: skip
    review = {
        "needs_review": True,
        "turned_off": [{"field": "enabled", "message": "The policy is off until you review it and choose its "
                        "destinations."}],
        "stripped": [{"field": "destination_ids", "message": "Choose this server's destinations."},
                     {"field": "library_root_ids", "message": "Every library is included until you choose some."},
                     {"field": "schedule.timezone", "message": "Runs in the Vault time zone setting unless you set "
                      "one."}],
        "ignored": [{"field": k, "message": "This server doesn't know this setting."} for k in ignored],
        "destinations": requirements,
    }  # fmt: skip
    return policy, review
