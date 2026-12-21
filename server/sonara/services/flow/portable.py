"""Portable workflow files (contract §10): export, import with review, and workflow templates.

**The file** (``<name>.sonara-flow.json``)::

    {"format": "sonara-flow", "format_version": 1, "name": "...", "description": "...", "version": "1.0.0",
     "author": null, "min_sonara": "1.9.0", "scope": "personal" | "system", "graph": {...}, "options": {...},
     "requires": {"permissions": [...], "modules": [{"id": "...", "version": ">=1.0.0"}]},
     "needs_setup": [{"node_id": "n3", "field": "playlist_id"}]}

**Export** removes what belongs to this server or this person, and lists it in ``needs_setup`` so an import can ask
for it again:

* secrets (``secret: true`` fields) and anything stored encrypted;
* stored things picked by id: fields of the types in :data:`STORED_FIELDS` (webhooks, devices, playlists, playlist
  folders, people and lists of people, library roots, workflows, subscriptions, Vault policies, destinations and
  recovery points) and the settings in
  :data:`STORED_KEYS` (``as_user``, whom a system workflow's action acts for; ``subscription_id``) unless they hold
  an expression (in a list, the entries that are expressions stay), and any other literal id (a UUID, or a list of
  them, anywhere in a node's settings or a workflow variable, such as a condition on one playlist);
* owner data (owner, shares, who edited it), node results and run history are never part of the file.

``requires`` lists the Sonara permissions the nodes need and the modules whose nodes it uses.

**Import** (also used by templates) validates the file strictly (format, version, size, the graph: unknown node
types, connections, loops and limits refuse the file; settings to fill in don't), then creates a **disabled**,
unpublished workflow (``origin: import``) owned by the importer: personal, unless the file says ``system`` and the
importer has ``flow.manage``. It can't run before the person reviews it, publishes it and turns it on. Destructive
nodes have their "permanently …"-style options turned off (:func:`force_off`). The answer reviews the file: the
permissions it uses (and which the importer lacks), destructive nodes, calls outside Sonara, missing modules and
the fields to fill in again.

Check files against this server's node catalogue (template authors, CI)::

    uv run python -m sonara.services.flow.portable FILE [FILE ...]
"""

from __future__ import annotations

import copy
import json
import re
import sys
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.errors import Forbidden, SonaraError, ValidationFailed
from sonara.models import FlowWorkflow, User
from sonara.services.flow import graph as graphs
from sonara.services.flow import nodes
from sonara.services.flow.nodes import NodeType
from sonara.services.flow.nodes import modules as module_nodes
from sonara.services.modules import manifest as mf

FORMAT = "sonara-flow"
FORMAT_VERSION = 1
MAX_FILE = 2 * 1024 * 1024
# pickers whose values are ids of things stored on this server (or a person's): never exported
STORED_FIELDS = frozenset({"notification_webhook", "device", "playlist", "playlist_folder", "user", "users",
                           "library_root", "workflow", "subscription", "storage_location", "collection",
                           "collection_profile", "quality_profile", "release_group", "monitoring_target",
                           "migration_source", "migration_job", "vault_policy", "vault_destination",
                           "vault_recovery_point", "blend", "insights_report", "insights_dashboard",
                           "visualizer_collection", "visualizer_light"})  # fmt: skip
# settings that hold such an id whatever their field type: whom a system workflow's action acts for, a subscription
STORED_KEYS = frozenset({"as_user", "subscription_id"})
# also a visualizer preset of this server ("preset:<id>"); those that come with Sonara ("builtin:…") leave with the file
_UUID = re.compile(
    r"^(?:preset:)?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
# in destructive nodes, true booleans named like this are turned off on import ("confirm_permanent", "delete_files")
FORCE_OFF = re.compile(r"(^confirm|permanent|delete|purge|erase|wipe)", re.IGNORECASE)
# turned off on import in any node: overriding metadata locks, and the destructive actions' confirmation
ALWAYS_OFF = frozenset({"change_locked", "confirm_permanent"})
_EXTERNAL_HINTS = ("webhook", "discord", "email", "http")


class FileInvalid(SonaraError):
    status_code, code = 422, "validation_error"


class FileTooLarge(SonaraError):
    status_code, code = 413, "payload_too_large"


# --- the file ----------------------------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RequiredModule(_Strict):
    id: str = Field(max_length=64)
    version: str = Field(default="", max_length=40)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not mf.ID.fullmatch(value):
            raise ValueError("a module id like community.example.scanner")
        return value


class Requires(_Strict):
    permissions: list[str] = Field(default_factory=list, max_length=100)
    modules: list[RequiredModule] = Field(default_factory=list, max_length=50)


class SetupField(_Strict):
    node_id: str | None = Field(default=None, max_length=64)
    field: str = Field(min_length=1, max_length=200)


class FlowFile(_Strict):
    format: Literal["sonara-flow"]
    format_version: int
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    version: str = Field(default="1.0.0", max_length=32)
    author: str | None = Field(default=None, max_length=200)
    min_sonara: str | None = Field(default=None, max_length=32)
    scope: Literal["personal", "system"] = "personal"
    graph: dict[str, Any]
    options: dict[str, Any] = Field(default_factory=dict)
    requires: Requires = Field(default_factory=Requires)
    needs_setup: list[SetupField] = Field(default_factory=list, max_length=1000)

    @field_validator("format_version")
    @classmethod
    def _format_version(cls, value: int) -> int:
        if value > FORMAT_VERSION:
            raise ValueError(f"made with a newer Sonara (format version {value}); update Sonara to import it")
        if value < FORMAT_VERSION:
            raise ValueError("not a format version Sonara knows")
        return value

    @field_validator("version", "min_sonara")
    @classmethod
    def _semver(cls, value: str | None) -> str | None:
        if value is not None and not mf.SEMVER.fullmatch(value):
            raise ValueError("a version like 1.2.3")
        return value


def parse_file(raw: Any) -> FlowFile:
    """The file, checked: a JSON object of at most 2 MB in the sonara-flow format this server reads."""
    if not isinstance(raw, dict):
        raise ValidationFailed({"file": ["a workflow file (a JSON object)"]})
    try:
        size = len(json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationFailed({"file": ["the file holds values that aren't JSON"]}) from exc
    if size > MAX_FILE:
        raise FileTooLarge(f"A workflow file can be at most {MAX_FILE // (1024 * 1024)} MB.")
    if raw.get("format") != FORMAT:
        raise ValidationFailed(
            {"file.format": ['this isn\'t a Sonara workflow file ("format": "sonara-flow")']}
        )
    try:
        parsed = FlowFile.model_validate(raw)
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            loc = ".".join(str(p) for p in ("file", *err["loc"]))
            fields.setdefault(loc, []).append(str(err["msg"]).removeprefix("Value error, "))
        raise ValidationFailed(fields) from exc
    if parsed.min_sonara and mf.parse_version(parsed.min_sonara) > mf.parse_version(__version__):
        raise ValidationFailed({"file.min_sonara": [f"it needs Sonara {parsed.min_sonara} or newer; this server runs "
                                                    f"{__version__}"]})  # fmt: skip
    return parsed


# --- export ------------------------------------------------------------------------------------------------------


def _has_expression(value: Any) -> bool:
    return isinstance(value, str) and "{{" in value


def _scrub(value: Any, depth: int = 0) -> tuple[Any, bool]:
    """``value`` without literal ids and encrypted values (and whether anything was removed)."""
    if depth > 30:
        return value, False
    if isinstance(value, str):
        if graphs.is_encrypted(value) or _UUID.fullmatch(value.strip()):
            return None, True
        return value, False
    if isinstance(value, list):
        out, changed = [], False
        for item in value:
            clean, removed = _scrub(item, depth + 1)
            changed = changed or removed
            if not (removed and clean is None):
                out.append(clean)
        return out, changed
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        changed = False
        for key, item in value.items():
            clean, removed = _scrub(item, depth + 1)
            changed = changed or removed
            result[key] = clean
        return result, changed
    return value, False


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def strip(graph: dict[str, Any], db: Session | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The graph without secrets and this server's ids, and the fields that need choosing again."""
    clean = copy.deepcopy(graphs.normalize(graph))
    needs: list[dict[str, Any]] = []
    for node in clean["nodes"]:
        config = node.get("config")
        if not isinstance(config, dict):
            node["config"] = {}
            continue
        node_type = nodes.get(str(node.get("type")), db)
        specs = {f.key: f for f in node_type.fields} if node_type is not None else {}
        for key in list(config):
            if key == "retry":
                continue
            value = config[key]
            if _empty(value):
                continue
            spec = specs.get(key)
            removed = False
            stored = key in STORED_KEYS or (spec is not None and spec.type in STORED_FIELDS)
            if (spec is not None and spec.secret) or (
                stored and not isinstance(value, list) and not _has_expression(value)
            ):
                config[key], removed = None, True
            elif stored and isinstance(value, list):
                # a list of people: the entries that are expressions stay
                kept = [v for v in value if _has_expression(v)]
                config[key], removed = kept, len(kept) != len(value)
            else:
                config[key], removed = _scrub(value)
            if removed:
                needs.append({"node_id": node.get("id"), "field": key})
    for variable in clean["variables"]:
        if isinstance(variable, dict):
            value, removed = _scrub(variable.get("value"))
            if removed:
                variable["value"] = value if not _empty(value) else None
                needs.append({"node_id": None, "field": f"variables.{variable.get('name')}"})
    return clean, needs


def requirements(graph: dict[str, Any], db: Session | None = None) -> dict[str, Any]:
    """``requires``: the permissions the graph's nodes need and the modules whose nodes it uses."""
    permissions: set[str] = set()
    modules: dict[str, str] = {}
    installed = module_nodes.specs(db)
    for node in graphs.normalize(graph)["nodes"]:
        type_name = str(node.get("type"))
        node_type = nodes.get(type_name, db)
        if node_type is not None and node_type.permission:
            permissions.add(node_type.permission)
        parts = module_nodes.split(type_name)
        if parts is not None:
            spec = installed.get(parts[1])
            modules.setdefault(parts[1], f">={spec.version}" if spec is not None else "")
    return {"permissions": sorted(permissions),
            "modules": [{"id": mid, "version": version} for mid, version in sorted(modules.items())]}  # fmt: skip


def export(db: Session, workflow: FlowWorkflow, graph: dict[str, Any]) -> dict[str, Any]:
    """The portable file of ``graph`` (the workflow's draft or one of its versions)."""
    from sonara.schemas.flow import FlowOptionsIn

    clean, needs = strip(graph, db)
    allowed = set(FlowOptionsIn.model_fields)
    return {
        "format": FORMAT, "format_version": FORMAT_VERSION, "name": workflow.name,
        "description": workflow.description, "version": "1.0.0", "author": None, "min_sonara": __version__,
        "scope": "system" if workflow.scope == "system" else "personal", "graph": clean,
        "options": {k: v for k, v in (workflow.options or {}).items() if k in allowed},
        "requires": requirements(clean, db), "needs_setup": needs,
    }  # fmt: skip


# --- import ------------------------------------------------------------------------------------------------------


def force_off(graph: dict[str, Any], db: Session | None = None) -> dict[str, list[str]]:
    """Turn off "permanently …"-style options (in place). Returns node id -> keys turned off.

    In every node, :data:`ALWAYS_OFF` (``change_locked``: change locked metadata; ``confirm_permanent``: the
    destructive actions' confirmation). In a destructive node (or a module node this server doesn't know), also
    every boolean that is on and is named ``confirm…`` or contains ``permanent``, ``delete``, ``purge``, ``erase`` or
    ``wipe``, plus any field the node type lists in ``confirm_fields``."""
    out: dict[str, list[str]] = {}
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or not isinstance(node.get("config"), dict):
            continue
        type_name = str(node.get("type"))
        node_type = nodes.get(type_name, db)
        destructive = (
            node_type.destructive if node_type is not None else module_nodes.is_module_type(type_name)
        )
        listed = set(getattr(node_type, "confirm_fields", ()) or ())
        config = node["config"]
        turned = [key for key, value in config.items() if value is True and (
            key in ALWAYS_OFF or (destructive and (key in listed or FORCE_OFF.search(key))))]  # fmt: skip
        for key in turned:
            config[key] = False
        if turned:
            out[str(node.get("id"))] = sorted(turned)
    return out


def _fixable(problem: dict[str, Any]) -> bool:
    """A problem the person fixes in the editor (a setting), rather than one that makes the file unusable."""
    return bool(problem.get("node_id")) and problem.get("field") not in (None, "variables")


def _label(node: dict[str, Any], node_type: NodeType | None) -> str:
    return str(node.get("label") or (node_type.label if node_type is not None else node.get("type")))


def _options(user: User, raw: dict[str, Any], db: Session) -> dict[str, Any]:
    from sonara.schemas.flow import FlowOptionsIn
    from sonara.services.flow import engine
    from sonara.services.flow.service import RAISED_BY_ADMINS

    try:
        options = FlowOptionsIn.model_validate(raw).model_dump(exclude_none=True, mode="json")
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            fields.setdefault(".".join(str(p) for p in ("file", "options", *err["loc"])), []).append(
                str(err["msg"])
            )
        raise ValidationFailed(fields) from exc
    if not user.has_permission("flow.manage"):
        settings = engine.flow_settings(db)
        for key in RAISED_BY_ADMINS:
            if (options.get(key) or 0) > getattr(settings, key):
                options.pop(key)  # only Flow administrators raise these above the server's defaults
    return options


def review(db: Session, user: User, graph: dict[str, Any], *, listed: list[dict[str, Any]],
           turned_off: dict[str, list[str]], requires: Requires | None = None,
           validation: dict[str, Any] | None = None, scope: str) -> dict[str, Any]:  # fmt: skip
    """What a person should look at before turning an imported workflow on (contract §9 ``review``)."""
    required_modules = {m.id: m.version for m in requires.modules} if requires is not None else {}
    permissions: set[str] = set()
    destructive: list[dict[str, Any]] = []
    external: list[dict[str, Any]] = []
    missing: dict[str, str] = {}
    setup: list[dict[str, Any]] = []
    known_nodes: dict[str, dict[str, Any]] = {}
    for node in graphs.normalize(graph)["nodes"]:
        node_id, type_name = str(node.get("id")), str(node.get("type"))
        known_nodes[node_id] = node
        node_type = nodes.get(type_name, db)
        config = node.get("config") if isinstance(node.get("config"), dict) else {}
        if node_type is not None and node_type.permission:
            permissions.add(node_type.permission)
        parts = module_nodes.split(type_name)
        if parts is not None and node_type is None:
            missing.setdefault(parts[1], required_modules.get(parts[1], ""))
        label = _label(node, node_type)
        if node_id in turned_off:
            destructive.append({"node_id": node_id, "label": label, "message": "Turned off on import: "
                                f"{', '.join(turned_off[node_id])}. Turn it on in the editor only if you mean it."})  # fmt: skip
        elif node_type is not None and node_type.destructive:
            destructive.append(
                {"node_id": node_id, "label": label, "message": "Can make changes that can't be undone."}
            )
        message = None
        if parts is not None:
            module = node_type.module["name"] if node_type is not None and node_type.module else parts[1]
            message = (f"Started by events from the module {module}." if parts[0] == "trigger"
                       else f"Sends its settings to the module {module} and uses its answer.")  # fmt: skip
        elif type_name == "trigger.webhook":
            message = "Can be started from outside Sonara through its secret address."
        elif node_type is not None and any(f.type == "notification_webhook" for f in node_type.fields):
            message = "Sends messages to a webhook you choose."
        elif (
            node_type is not None
            and node_type.category == "action"
            and any(hint in type_name for hint in _EXTERNAL_HINTS)
        ):
            message = "Sends data to a service outside Sonara."
        elif node_type is not None and getattr(node_type, "external", False):
            message = "Contacts a service outside Sonara."
        if message:
            external.append({"node_id": node_id, "label": label, "message": message})
        if node_type is not None:
            for spec in node_type.fields:
                if (
                    spec.required
                    and spec.default is None
                    and spec.shown(config)
                    and _empty(config.get(spec.key))
                ):
                    setup.append({"node_id": node_id, "field": spec.key})
    for item in listed:
        target = item.get("node_id")
        if target is None and str(item.get("field", "")).startswith("variables."):
            setup.append({"node_id": None, "field": item["field"]})
        elif target in known_nodes:
            config = known_nodes[target].get("config") or {}
            value = config.get(item.get("field"))
            if _empty(value) or value is False:  # still to choose (or to turn on, like a confirmation)
                setup.append({"node_id": target, "field": item.get("field")})
    seen: set[tuple[Any, Any]] = set()
    needs_setup = []
    for item in setup:
        key = (item["node_id"], item["field"])
        if key not in seen:
            seen.add(key)
            needs_setup.append(item)
    ordered = sorted(permissions)
    return {
        "permissions": ordered,
        "permissions_missing": [p for p in ordered if not user.has_permission(p)],
        "destructive": destructive,
        "external": external,
        "modules_missing": [{"id": mid, "version": version} for mid, version in sorted(missing.items())],
        "needs_setup": needs_setup,
        "scope": scope,
        "validation": validation or {"errors": [], "warnings": []},
    }


def import_file(db: Session, user: User, raw: Any, *, origin: str = "import",
                name: str | None = None) -> tuple[FlowWorkflow, dict[str, Any]]:  # fmt: skip
    """Create a disabled, unpublished workflow from a portable file. Returns it and its review."""
    from sonara.services.flow import service

    parsed = parse_file(raw)
    scope = "system" if parsed.scope == "system" and user.has_permission("flow.manage") else "personal"
    if parsed.graph.get("schema") != graphs.SCHEMA:
        raise ValidationFailed({"file.graph.schema": [f"a graph of schema {graphs.SCHEMA}"]})
    graph = graphs.normalize(parsed.graph)
    # secrets never travel in files: whatever a file holds there is dropped and asked for again
    stripped: list[dict[str, Any]] = []
    for node in graph["nodes"]:
        config = node.get("config")
        node_type = nodes.get(str(node.get("type")), db)
        if not isinstance(config, dict):
            continue
        for key in graphs.secret_fields(node_type):
            if not _empty(config.get(key)):
                config[key] = None
                stripped.append({"node_id": node.get("id"), "field": key})
        for key, value in list(config.items()):
            if graphs.is_encrypted(value):
                config[key] = None
                stripped.append({"node_id": node.get("id"), "field": key})
    turned_off = force_off(graph, db)
    problems = graphs.validate(graph, scope=scope, publish=False, db=db)
    fatal = [p for p in problems["errors"] if not _fixable(p)]
    if fatal:
        if scope != parsed.scope and any("can't be used in a" in p["message"] for p in fatal):
            raise Forbidden("This is a system workflow with steps only system workflows can have; someone who "
                            "manages Flow can import it.", details={"errors": fatal, "missing": ["flow.manage"]})  # fmt: skip
        raise FileInvalid("This workflow file can't be imported: " + fatal[0]["message"],
                          details={"errors": fatal, "warnings": problems["warnings"]})  # fmt: skip
    options = _options(user, parsed.options, db)
    workflow = service.create(db, user, name=name or parsed.name, description=parsed.description, scope=scope,
                              graph=graph, options=options, origin=origin)  # fmt: skip
    listed = [s.model_dump() for s in parsed.needs_setup] + stripped
    result = review(db, user, graph, listed=listed, turned_off=turned_off, requires=parsed.requires,
                    validation=problems, scope=scope)  # fmt: skip
    result["scope_changed"] = scope != parsed.scope
    return workflow, result


# --- templates ---------------------------------------------------------------------------------------------------


def template_items(states: Any) -> list[dict[str, Any]]:
    """``GET /flow/templates``: the registry's workflow templates (official ones are signed with the official key)."""
    from sonara.services.modules import registry

    out = []
    for entry in registry.entries(states, "templates"):
        if entry.get("kind") != "workflow":
            continue
        best = registry.latest_compatible(entry)
        requires = entry.get("requires") or {}
        official = bool(entry.get("official"))
        out.append({
            "id": entry["id"], "name": entry["name"], "description": entry.get("description") or None,
            "source": "official" if official else "registry", "tags": list(entry.get("categories") or []),
            "requires": {"permissions": list(requires.get("permissions") or []),
                         "modules": list(requires.get("modules") or [])},
            "signed": official, "author": entry.get("author") or None,
            "version": best["version"] if best else None, "compatible": best is not None,
            "review_status": (entry.get("security_review") or {}).get("status", "unreviewed"),
            "repository": entry.get("repository"), "documentation": entry.get("documentation"),
        })  # fmt: skip
    return sorted(out, key=lambda t: (t["source"] != "official", t["name"].lower()))


def use_template(db: Session, user: User, template_id: str, *, version: str | None = None,
                 name: str | None = None) -> tuple[FlowWorkflow, dict[str, Any], dict[str, Any]]:  # fmt: skip
    """Download a workflow template (checksum and signature checked), then import it like a file. Returns the
    workflow, its review and the release that was used."""
    from sonara.core.errors import NotFound
    from sonara.services.modules import registry

    manifest, found = registry.template(template_id, version)
    if manifest.kind != "workflow":
        raise NotFound("That isn't a workflow template.")
    origin = "template" if found["entry"].get("official") else "registry"
    workflow, result = import_file(db, user, manifest.content, origin=origin, name=name or manifest.name)
    return workflow, result, found


# --- command line ------------------------------------------------------------------------------------------------


def check_files(paths: list[str]) -> int:
    """Check workflow files against this server's node catalogue (without a database: module nodes count as
    missing). Prints the problems; returns the number of files that can't be imported."""
    module_nodes.OFFLINE = True
    failed = 0
    for path in paths:
        try:
            with open(path, encoding="utf-8") as handle:
                raw = json.load(handle)
            parsed = parse_file(raw)
        except (OSError, ValueError, SonaraError) as exc:
            fields = (getattr(exc, "details", None) or {}).get("fields") or {}
            print(f"{path}: error: {exc}")
            for where, messages in fields.items():
                print(f"{path}: error: {where}: {'; '.join(messages)}")
            failed += 1
            continue
        graph = graphs.normalize(parsed.graph)
        problems = graphs.validate(graph, scope=parsed.scope, publish=False)
        fatal = [p for p in problems["errors"] if not _fixable(p)]
        for problem in problems["errors"]:
            kind = "error" if problem in fatal else "setting"
            print(f"{path}: {kind}: {problem['node_id'] or '-'}: {problem['message']}")
        for problem in problems["warnings"]:
            print(f"{path}: warning: {problem['node_id'] or '-'}: {problem['message']}")
        if fatal:
            failed += 1
        else:
            print(f"{path}: ok ({len(graph['nodes'])} nodes)")
    return failed


if __name__ == "__main__":  # pragma: no cover
    sys.exit(1 if check_files(sys.argv[1:]) else 0)
