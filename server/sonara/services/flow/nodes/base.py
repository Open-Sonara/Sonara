"""The node type interface: what every trigger, logic node, transform and action declares and implements.

A node type is a subclass of :class:`NodeType` whose class attributes describe it to the editor (the catalogue,
contract §4) and to the engine (permission, scopes, destructive, idempotent, emits, dry run), and whose
:meth:`NodeType.run` does the work. Register an instance with :func:`sonara.services.flow.nodes.register` (or
decorate the class with ``@node``). The developer guide is in ``sonara/services/flow/__init__.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import User
    from sonara.services.flow.runtime import RunContext

Category = Literal[
    "trigger", "condition", "action", "logic", "transform", "variable", "delay", "approval", "subflow"
]
FieldType = Literal[
    "text", "textarea", "number", "boolean", "select", "multiselect", "duration", "cron", "datetime", "template",
    "condition", "track", "album", "artist", "playlist", "playlist_folder", "user", "role", "library_root", "device",
    "genre", "mood", "version_type", "event", "workflow", "notification_webhook", "variable_name", "key_value", "list",
    "users", "subscription", "storage_location", "collection", "collection_profile", "quality_profile",
    "release_group", "monitoring_target", "migration_source", "migration_job", "vault_policy", "vault_destination",
    "vault_recovery_point", "blend", "insights_report", "insights_dashboard", "visualizer_preset",
    "visualizer_collection", "visualizer_light",
]  # fmt: skip
Scope = Literal["personal", "shared", "system"]
DryRun = Literal["simulated", "safe", "skipped"]
ALL_SCOPES: tuple[Scope, ...] = ("personal", "shared", "system")
# entity pickers: the value is an id (or a template that renders one)
ENTITY_FIELDS = frozenset({"track", "album", "artist", "playlist", "playlist_folder", "user", "role", "library_root",
                           "device", "genre", "mood", "version_type", "workflow", "notification_webhook",
                           "subscription", "storage_location", "collection", "collection_profile",
                           "quality_profile", "release_group", "monitoring_target", "migration_source",
                           "migration_job", "vault_policy", "vault_destination", "vault_recovery_point",
                           "blend", "insights_report", "insights_dashboard", "visualizer_preset",
                           "visualizer_collection", "visualizer_light"})  # fmt: skip
# a list of people (user ids, or templates that render one): the editor's multi-person picker
MAX_USERS = 100


@dataclass(frozen=True, slots=True)
class Option:
    value: str
    label: str


@dataclass(frozen=True, slots=True)
class Field:
    """A configuration field. ``expressions`` allows ``{{ }}`` in its value; ``secret`` values are stored encrypted
    and never returned (the API answers ``"__set__"``); ``show_if`` hides it unless another field has a value."""

    key: str
    label: str
    type: FieldType
    required: bool = False
    expressions: bool = True
    help: str | None = None
    default: Any = None
    options: tuple[Option, ...] | None = None
    min: float | None = None
    max: float | None = None
    placeholder: str | None = None
    secret: bool = False
    show_if: dict[str, Any] | None = None

    def out(self) -> dict[str, Any]:
        return {
            "key": self.key, "label": self.label, "type": self.type, "required": self.required,
            "expressions": self.expressions, "help": self.help, "default": self.default,
            "options": [{"value": o.value, "label": o.label} for o in self.options] if self.options else None,
            "min": self.min, "max": self.max, "placeholder": self.placeholder, "secret": self.secret,
            "show_if": self.show_if,
        }  # fmt: skip

    def shown(self, config: dict[str, Any]) -> bool:
        if not self.show_if:
            return True
        return config.get(self.show_if.get("field", "")) == self.show_if.get("equals")


@dataclass(frozen=True, slots=True)
class Port:
    id: str
    label: str
    optional: bool = False

    def out(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "label": self.label}
        if self.optional:
            data["optional"] = True
        return data


@dataclass(frozen=True, slots=True)
class Produced:
    """A value the node outputs (or, for triggers, a ``trigger.*`` path) for the editor's autocomplete."""

    path: str
    type: str
    label: str

    def out(self) -> dict[str, Any]:
        return {"path": self.path, "type": self.type, "label": self.label}


@dataclass(slots=True)
class Wait:
    """Park the step: ``until`` wakes it by time (``None``: an approval decision or a sub-workflow wakes it).
    ``data`` is kept on the step and handed to :meth:`NodeType.resume`. ``approval`` marks the execution as
    awaiting approval instead of waiting."""

    until: datetime | None
    data: dict[str, Any] = field(default_factory=dict)
    approval: bool = False


@dataclass(slots=True)
class NodeResult:
    """What a run produced: the output port taken and the node's output (``nodes.<id>`` downstream).

    ``wait`` parks the step instead; ``stop`` ends the execution (``logic.stop``)."""

    port: str | None = "out"
    output: Any = None
    wait: Wait | None = None
    simulated: bool = False
    stop: dict[str, Any] | None = None


class StepError(Exception):
    """A node failure with a stable ``code`` (``permission_missing``, ``not_found``, ``config_invalid`` …).

    ``retry=False`` fails at once, without the node's retry policy (bad configuration won't fix itself)."""

    def __init__(self, code: str, message: str, *, retry: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry = retry


ERROR_PORT = Port("error", "Failed", optional=True)


class NodeType:
    """Base class of node types. Override the class attributes, then :meth:`run` (and :meth:`simulate` for
    actions whose dry run should describe what they'd do)."""

    type: str
    category: Category
    group: str = "General"
    label: str
    description: str = ""
    icon: str | None = None
    inputs: tuple[str, ...] = ("in",)
    outputs: tuple[Port, ...] = (Port("out", "Done"),)
    fields: tuple[Field, ...] = ()
    produces: tuple[Produced, ...] = ()
    # the Sonara permission the acting user must hold when the node runs (None: nothing beyond flow.use)
    permission: str | None = None
    scopes: tuple[Scope, ...] = ALL_SCOPES
    destructive: bool = False
    # safe to run again after a crash mid-run (a node whose effects are all in the step's transaction is)
    idempotent: bool = False
    # event types the node can cause (static recursion warnings)
    emits: tuple[str, ...] = ()
    dry_run: DryRun = "simulated"
    module: dict[str, str] | None = None
    # counted against a per-workflow daily quota (``engine.QUOTAS``: "acquisition", "insights")
    quota: str | None = None
    # how long a running step may take before it's considered interrupted
    lease_s: int = 600
    # fields whose shape check() validates instead of the generic per-type checks
    custom_fields: tuple[str, ...] = ()

    # --- description -------------------------------------------------------------------------------------------

    def input_ports(self) -> tuple[str, ...]:
        return () if self.category == "trigger" else self.inputs

    def output_ports(self, config: dict[str, Any] | None = None) -> list[Port]:
        """The ports for this configuration (``logic.switch`` has one per case). Actions get ``error``."""
        ports = list(self.outputs)
        if self.category == "action" and not any(p.id == "error" for p in ports):
            ports.append(ERROR_PORT)
        return ports

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        """Whether ``user`` may use this node type now (permission, a configured integration …)."""
        if self.permission and user is not None and not user.has_permission(self.permission):
            return False, f"Needs the permission {self.permission}."
        return True, None

    def out(self, available: bool = True, reason: str | None = None) -> dict[str, Any]:
        return {
            "type": self.type, "category": self.category, "group": self.group, "label": self.label,
            "description": self.description, "icon": self.icon, "inputs": list(self.input_ports()),
            "outputs": [p.out() for p in self.output_ports(None)], "fields": [f.out() for f in self.fields],
            "produces": [p.out() for p in self.produces], "permission": self.permission,
            "scopes": list(self.scopes), "destructive": self.destructive, "idempotent": self.idempotent,
            "emits": list(self.emits), "available": available, "unavailable_reason": reason,
            "module": self.module, "dry_run": self.dry_run,
        }  # fmt: skip

    def summarize(self, config: dict[str, Any]) -> str:
        """A short sentence for lists ("When a track is imported", "Every day at 08:00")."""
        return self.label

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        """Extra validation beyond the declared fields: ``[(field key or None, message)]``."""
        return []

    # --- running -----------------------------------------------------------------------------------------------

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        raise NotImplementedError

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        """A dry run (``dry_run = "simulated"``): change nothing and say what would happen."""
        return NodeResult(output={"simulated": True, "would": self.describe(ctx, config)}, simulated=True)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        """What the node would do with this (resolved) configuration, for dry runs: "Add 'Song' to 'Gym'"."""
        return self.label

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        """Continue a parked step (``data`` is the :class:`Wait` data plus ``woken_by``: time, decision, child)."""
        raise StepError("not_resumable", "This node can't wait.", retry=False)
