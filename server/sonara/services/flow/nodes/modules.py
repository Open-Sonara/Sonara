"""Module-provided nodes (spec §49.1): the triggers and actions modules declare in their manifest's ``automation``.

* ``module.<module id>.<action id>`` — an action step. Sonara calls the module, signed like every call to a module
  (``services/modules/client.py``), at ``POST /sonara/v1/automation/actions/<action id>`` with
  ``{action, config, context}``; ``context`` is ``{execution_id, workflow_id, node_id, step_id, attempt, test,
  dry_run, scope, user_id}`` (``user_id``: the workflow's owner, ``None`` for system workflows). The module answers
  ``{"outputs": {...}}`` (the step's output, ``nodes.<id>.*``), optionally with ``"would"`` (what a dry run would
  do), or ``{"error": {"code", "message", "retry"}}``. Answers are JSON objects of at most :data:`MAX_RESPONSE`.
  Timeouts come from the action's ``timeout_ms``; retries follow the node's retry policy (timeouts, unreachable
  modules, HTTP 429 and 5xx, and errors with ``retry: true`` are retried).
* Test runs: an action that declares ``dry_run: true`` is called with ``context.dry_run = true`` and must not change
  anything; otherwise Sonara skips it in test runs.
* A condition is an action whose output holds a boolean, followed by an If node.
* ``trigger.module.<module id>.<trigger id>`` — a trigger; the module fires it through
  ``services/modules/automation.py`` (event type ``module.<module id>.<trigger id>``).

Node types exist while the module is enabled and holds ``automation:actions`` (actions) or ``automation:triggers``
(triggers). Otherwise the catalogue lists them as unavailable, with the reason, and the resolver doesn't know them:
drafts get a warning, publishing and enabling fail, and a run's step fails. The modules' declarations are cached for
a few seconds per process and dropped when modules change (``hooks.forget_targets``).
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.models import Module, ModulePermission
from sonara.services.flow.nodes import (
    ALL_SCOPES,
    Field,
    NodeResult,
    NodeType,
    Option,
    Produced,
    StepError,
    register_dynamic,
)
from sonara.services.modules import manifest as mf

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import User
    from sonara.services.flow.runtime import RunContext

ACTION_PREFIX = "module."
TRIGGER_PREFIX = "trigger.module."
ACTIONS_PATH = "/automation/actions/{action_id}"
MAX_RESPONSE = 256 * 1024
_CACHE_S = 10.0
_ERROR_CODE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
_GRANTS = ("automation:actions", "automation:triggers")


@dataclass(frozen=True, slots=True)
class ModuleSpec:
    """What Sonara knows about one module's automation (from its stored manifest and permission decisions)."""

    id: str
    name: str
    version: str
    status: str
    granted: frozenset[str]
    triggers: tuple[dict[str, Any], ...]
    actions: tuple[dict[str, Any], ...]

    def reason(self, permission: str) -> str | None:
        """Why this module's nodes can't be used now (``None``: they can)."""
        if self.status != "enabled":
            return f"The module {self.name} isn't enabled."
        if permission not in self.granted:
            return f"The module {self.name} hasn't been granted {permission}."
        return None

    @property
    def ref(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name, "version": self.version}


_cache: tuple[float, dict[str, ModuleSpec]] | None = None
_lock = threading.Lock()
OFFLINE = False  # no database (checking workflow files on the command line): no module nodes


def forget() -> None:
    """Drop the cached declarations (after a module is registered, updated, enabled, disabled or reviewed)."""
    global _cache
    with _lock:
        _cache = None


def _load(db: Session) -> dict[str, ModuleSpec]:
    rows = db.execute(select(Module.id, Module.name, Module.version, Module.status, Module.manifest)).all()
    granted: dict[str, set[str]] = {}
    for module_id, permission in db.execute(
        select(ModulePermission.module_id, ModulePermission.permission).where(
            ModulePermission.status == "granted", ModulePermission.permission.in_(_GRANTS)
        )
    ):
        granted.setdefault(module_id, set()).add(permission)
    out: dict[str, ModuleSpec] = {}
    for module_id, name, version, status, manifest in rows:
        automation = (manifest or {}).get("automation") or {}
        triggers = tuple(t for t in automation.get("triggers") or [] if isinstance(t, dict))
        actions = tuple(a for a in automation.get("actions") or [] if isinstance(a, dict))
        if triggers or actions:
            out[module_id] = ModuleSpec(module_id, name, version, status, frozenset(granted.get(module_id, ())),
                                        triggers, actions)  # fmt: skip
    return out


def specs(db: Session | None = None) -> dict[str, ModuleSpec]:
    """Every module with automation, by id (cached for a few seconds; ``db`` is used to refresh when given)."""
    global _cache
    if OFFLINE:
        return {}
    with _lock:
        if _cache is not None and time.monotonic() - _cache[0] < _CACHE_S:
            return _cache[1]
    if db is not None:
        loaded = _load(db)
    else:
        from sonara.db.session import session_scope

        with session_scope() as session:
            loaded = _load(session)
    with _lock:
        _cache = (time.monotonic(), loaded)
    return loaded


def split(type_name: str) -> tuple[str, str, str] | None:
    """``("action" | "trigger", module id, item id)`` of a module node type, or ``None``."""
    if type_name.startswith(TRIGGER_PREFIX):
        kind, rest = "trigger", type_name[len(TRIGGER_PREFIX) :]
    elif type_name.startswith(ACTION_PREFIX):
        kind, rest = "action", type_name[len(ACTION_PREFIX) :]
    else:
        return None
    module_id, _, item_id = rest.rpartition(".")
    if not mf.ID.fullmatch(module_id) or not re.fullmatch(mf.AUTOMATION_ID, item_id):
        return None
    return kind, module_id, item_id


def is_module_type(type_name: Any) -> bool:
    return isinstance(type_name, str) and (
        type_name.startswith(TRIGGER_PREFIX) or type_name.startswith(ACTION_PREFIX)
    )


# --- node types --------------------------------------------------------------------------------------------------


def _field(raw: dict[str, Any]) -> Field:
    options = raw.get("options")
    show_if = raw.get("show_if")
    return Field(
        str(raw["key"]), str(raw.get("label") or raw["key"]), raw.get("type", "text"),
        required=bool(raw.get("required")), expressions=bool(raw.get("expressions", True)), help=raw.get("help"),
        default=raw.get("default"),
        options=tuple(Option(str(o["value"]), str(o["label"])) for o in options) if options else None,
        min=raw.get("min"), max=raw.get("max"), placeholder=raw.get("placeholder"), secret=bool(raw.get("secret")),
        show_if=dict(show_if) if isinstance(show_if, dict) else None,
    )  # fmt: skip


def _produced(items: Any) -> tuple[Produced, ...]:
    return tuple(Produced(str(p["path"]), str(p.get("type") or "text"), str(p.get("label") or p["path"]))
                 for p in items or [] if isinstance(p, dict) and p.get("path"))  # fmt: skip


class ModuleAction(NodeType):
    """``module.<module>.<action>``: calls the module (see the module docstring)."""

    category = "action"
    icon = "puzzle"

    def __init__(self, spec: ModuleSpec, action: dict[str, Any]) -> None:
        self.spec = spec
        self.action_id = str(action["id"])
        self.type = f"{ACTION_PREFIX}{spec.id}.{self.action_id}"
        self.group = spec.name
        self.label = str(action.get("label") or self.action_id)
        self.description = str(action.get("description") or f"An action of the module {spec.name}.")
        self.fields = tuple(_field(f) for f in action.get("fields") or [] if isinstance(f, dict))
        self.produces = _produced(action.get("produces"))
        self.permission = action.get("permission")
        scopes = tuple(s for s in ALL_SCOPES if s in (action.get("scopes") or ALL_SCOPES))
        self.scopes = scopes or ALL_SCOPES
        self.destructive = bool(action.get("destructive"))
        self.idempotent = bool(action.get("idempotent"))
        self.dry_run = "simulated" if action.get("dry_run") else "skipped"
        self.module = spec.ref
        self.timeout_s = int(action.get("timeout_ms") or mf.AUTOMATION_TIMEOUT_MS[2]) / 1000
        self.lease_s = max(600, int(self.timeout_s) + 60)
        self.unavailable = spec.reason("automation:actions")

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        if self.unavailable:
            return False, self.unavailable
        return super().availability(db, user)

    def summarize(self, config: dict[str, Any]) -> str:
        return f"{self.spec.name}: {self.label}"

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Call {self.spec.name}: {self.label}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        answer = self._call(ctx, config, dry_run=False)
        return NodeResult(output=answer["outputs"])

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        answer = self._call(ctx, config, dry_run=True)
        would = answer.get("would")
        output = {**answer["outputs"], "simulated": True,
                  "would": str(would)[:500] if isinstance(would, str) and would.strip() else self.describe(ctx, config)}  # fmt: skip
        return NodeResult(output=output, simulated=True)

    def _call(self, ctx: RunContext, config: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
        settings = {k: v for k, v in config.items() if k != "retry"}
        body = {
            "action": self.action_id,
            "config": settings,
            "context": {
                "execution_id": str(ctx.execution.id), "workflow_id": str(ctx.workflow.id), "node_id": ctx.node_id,
                "step_id": str(ctx.step.id), "attempt": ctx.step.attempt, "test": ctx.test, "dry_run": dry_run,
                "scope": ctx.scope, "user_id": str(ctx.owner.id) if ctx.owner is not None else None,
            },
        }  # fmt: skip
        return invoke(self.spec.id, self.action_id, body, timeout_s=self.timeout_s,
                      user_id=ctx.owner.id if ctx.owner is not None else None)  # fmt: skip


def invoke(module_id: str, action_id: str, body: dict[str, Any], *, timeout_s: float,
           user_id: Any = None) -> dict[str, Any]:  # fmt: skip
    """Call a module action and return ``{"outputs": {...}, "would"?: str}``, or raise :class:`StepError`.

    The call and its log entry use their own transaction, so the module's health record is kept whatever the step
    does (and a failing module is paused after repeated failures, like for any call)."""
    from sonara.db.session import session_scope
    from sonara.services.flow import expr
    from sonara.services.modules import client
    from sonara.services.modules.service import granted

    failure: StepError | None = None
    data: dict[str, Any] = {}
    with session_scope() as db:
        module = db.get(Module, module_id)
        if module is None or module.status != "enabled":
            failure = StepError("module_unavailable", f"The module {module_id} isn't enabled.", retry=False)
        elif "automation:actions" not in granted(db, module_id):
            failure = StepError("module_unavailable",
                                f"The module {module.name} hasn't been granted automation:actions.", retry=False)  # fmt: skip
        else:
            try:
                data = client.call(db, module, "POST", ACTIONS_PATH.format(action_id=action_id), body,
                                   kind="automation", timeout=timeout_s, user_id=user_id, max_bytes=MAX_RESPONSE)  # fmt: skip
            except client.ModuleCallError as exc:
                failure = _call_error(exc)
    if failure is not None:
        raise failure
    error = data.get("error")
    if error is not None:
        if not isinstance(error, dict):
            error = {"message": str(error)}
        code = str(error.get("code") or "module_error")
        raise StepError(code if _ERROR_CODE.fullmatch(code) else "module_error",
                        str(error.get("message") or "The module reported an error.")[:500],
                        retry=error.get("retry") is True)  # fmt: skip
    outputs = data.get("outputs", {})
    if not isinstance(outputs, dict):
        raise StepError("module_bad_response", "The module's outputs must be a JSON object.", retry=False)
    try:
        clean = expr.to_json(outputs)
    except expr.ExprError as exc:
        raise StepError("module_bad_response", f"The module's outputs can't be stored: {exc.message}",
                        retry=False) from exc  # fmt: skip
    answer: dict[str, Any] = {"outputs": clean}
    if isinstance(data.get("would"), str):
        answer["would"] = data["would"]
    return answer


def _call_error(exc: Any) -> StepError:
    if exc.code in ("disabled", "static"):
        return StepError("module_unavailable", exc.message, retry=False)
    if exc.code == "timeout":
        return StepError("module_timeout", exc.message, retry=True)
    if exc.code in ("unreachable", "paused"):
        return StepError(f"module_{exc.code}", exc.message, retry=True)
    if exc.code == "too_large":
        return StepError(
            "module_bad_response", f"{exc.message} (at most {MAX_RESPONSE // 1024} KB)", retry=False
        )
    if exc.code == "refused":
        status = exc.status or 0
        return StepError("module_error", exc.message, retry=status == 429 or status >= 500)
    return StepError("module_bad_response", exc.message, retry=False)


class ModuleTrigger(NodeType):
    """``trigger.module.<module>.<trigger>``: starts a run when the module fires the trigger."""

    category = "trigger"
    icon = "puzzle"
    idempotent = True
    dry_run = "safe"
    fields = (
        Field("filter", "Only when", "condition", expressions=False,
              help="Optional: events that don't match never start a run (nothing is recorded)."),
    )  # fmt: skip

    def __init__(self, spec: ModuleSpec, trigger: dict[str, Any]) -> None:
        self.spec = spec
        self.trigger_id = str(trigger["id"])
        self.type = f"{TRIGGER_PREFIX}{spec.id}.{self.trigger_id}"
        self.event_type = f"module.{spec.id}.{self.trigger_id}"
        self.group = spec.name
        self.label = str(trigger.get("label") or self.trigger_id)
        self.description = str(trigger.get("description") or f"When the module {spec.name} reports it.")
        self.produces = (
            *_produced(trigger.get("produces")),
            Produced("user_id", "text", "Person (when the event is about one)"),
            Produced("event.id", "text", "Event id"),
            Produced("event.at", "date", "Event time"),
        )
        self.module = spec.ref
        self.unavailable = spec.reason("automation:triggers")

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        if self.unavailable:
            return False, self.unavailable
        return super().availability(db, user)

    def summarize(self, config: dict[str, Any]) -> str:
        return f"When {self.spec.name}: {self.label.lower()}" + (
            " (filtered)" if config.get("filter") else ""
        )

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output=ctx.execution.trigger_data)


def _build(spec: ModuleSpec, kind: str, item: dict[str, Any]) -> NodeType | None:
    try:
        return ModuleAction(spec, item) if kind == "action" else ModuleTrigger(spec, item)
    except (
        KeyError,
        TypeError,
        ValueError,
    ):  # a stored manifest from an older version: skip what's unreadable
        return None


def list_nodes(db: Session) -> list[NodeType]:
    """Every module node type, available or not (the catalogue shows the reason)."""
    out: list[NodeType] = []
    for spec in sorted(specs(db).values(), key=lambda s: s.name):
        for kind, items in (("trigger", spec.triggers), ("action", spec.actions)):
            for item in items:
                built = _build(spec, kind, item)
                if built is not None:
                    out.append(built)
    return out


def resolve(db: Session | None, type_name: str) -> NodeType | None:
    """The node type, only while its module is enabled and granted the automation permission."""
    parts = split(type_name)
    if parts is None:
        return None
    kind, module_id, item_id = parts
    spec = specs(db).get(module_id)
    if spec is None or spec.reason("automation:actions" if kind == "action" else "automation:triggers"):
        return None
    for item in spec.actions if kind == "action" else spec.triggers:
        if item.get("id") == item_id:
            return _build(spec, kind, item)
    return None


def missing_module(db: Session | None, type_name: str) -> str | None:
    """Why a module node type isn't available (for validation messages), or ``None``."""
    parts = split(type_name)
    if parts is None:
        return None
    kind, module_id, item_id = parts
    spec = specs(db).get(module_id)
    if spec is None:
        return f"The module {module_id} isn't installed."
    reason = spec.reason("automation:actions" if kind == "action" else "automation:triggers")
    if reason:
        return reason
    items = spec.actions if kind == "action" else spec.triggers
    if not any(item.get("id") == item_id for item in items):
        return f"The module {spec.name} has no {kind} “{item_id}” (anymore)."
    return None


register_dynamic(list_nodes, resolve)
