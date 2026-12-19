"""What expressions, conditions and nodes see while a workflow runs.

* :data:`current_origin` — set while a step runs; :func:`sonara.services.hooks.emit` copies it onto the events
  that step causes, which is how recursion is detected (contract §6).
* :class:`RootScope` — the expression roots (``trigger``, ``vars``, ``nodes``, ``item``, ``index``, ``execution``,
  ``user``, ``now``, ``system``) plus the shortcuts: any other root reads ``trigger.<root>``, so
  ``{{track.title}}`` is ``{{trigger.track.title}}``.
* :class:`TriggerMapping` — the event payload; ``trigger.track`` loads the entity named by ``track_id``.
* :func:`system_value` — registers lazy ``system.*`` values (``system.free_bytes`` …).
* :class:`EvalContext` — the bundle conditions and field loaders get.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.flow.entities import ENTITIES, KEYS, Entities, LazyDict, named_together
from sonara.services.flow.expr import LazyMapping


@dataclass(frozen=True, slots=True)
class Origin:
    """The running step's execution, copied onto the events it causes."""

    execution_id: uuid.UUID
    workflow_id: uuid.UUID
    correlation_id: uuid.UUID
    depth: int
    ancestry: tuple[uuid.UUID, ...]
    test: bool = False


current_origin: ContextVar[Origin | None] = ContextVar("flow_origin", default=None)


# Phase 38 (Sonara Migration): the automation policy of the migration whose work is running.
MIGRATION_POLICIES = ("suppress", "defer", "allow_selected", "allow_all")


@dataclass(slots=True)
class MigrationContext:
    """The migration job whose work is running (set by ``services/migrate/context.inside``; persisted on
    ``migration_jobs.context`` and restored by every migration task). :func:`sonara.services.hooks.emit` marks the
    events it causes (``payload.migration`` and the envelope's ``migration``: ``{job_id, historical, bulk}``) and
    applies ``policy`` (decisions §9): ``suppress`` (default) keeps them from Flow, modules and webhooks; ``defer``
    keeps Flow-bound ones for a follow-up preview (Sonara Migration's automation part; counted like ``suppress``
    until it is built); ``allow_selected`` lets only ``workflow_ids`` see them; ``allow_all`` lets everything see them
    (approved explicitly). ``historical`` events (imported listening history) never reach automation under any
    policy. Events of type ``migration.*`` are about the migration itself and always pass. ``suppressed`` counts what
    was held back per event type (the job flushes it into its counters)."""

    job_id: uuid.UUID
    source_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    historical: bool = False
    bulk: bool = True
    policy: str = "suppress"
    workflow_ids: tuple[uuid.UUID, ...] = ()
    suppressed: dict[str, int] = field(default_factory=dict)
    deferred: dict[str, int] = field(default_factory=dict)

    def marker(self) -> dict[str, Any]:
        """What events caused by this migration carry (module protocol: ``migration``)."""
        return {"job_id": str(self.job_id), "historical": self.historical, "bulk": self.bulk}

    def count(self, event_type: str, n: int = 1) -> None:
        self.suppressed[event_type] = self.suppressed.get(event_type, 0) + n

    def reaches_outward(self) -> bool:
        """Whether modules and webhooks receive this migration's events (only ``allow_all``, never history)."""
        return self.policy == "allow_all" and not self.historical


current_migration: ContextVar[MigrationContext | None] = ContextVar("migration_context", default=None)


# --- system.* values -------------------------------------------------------------------------------------------

SystemLoader = Callable[["EvalContext"], Any]
SYSTEM_VALUES: dict[str, SystemLoader] = {}


def system_value(name: str) -> Callable[[SystemLoader], SystemLoader]:
    """Register ``system.<name>``, computed on first use in a step."""

    def decorator(loader: SystemLoader) -> SystemLoader:
        SYSTEM_VALUES[name] = loader
        return loader

    return decorator


class SystemMapping(LazyMapping):
    def __init__(self, ctx: EvalContext) -> None:
        self.ctx = ctx
        self._cache: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        loader = SYSTEM_VALUES.get(key)
        if loader is None:
            return None
        if key not in self._cache:
            self._cache[key] = loader(self.ctx)
        return self._cache[key]

    def keys(self) -> list[str]:
        return sorted(SYSTEM_VALUES)


# --- trigger ---------------------------------------------------------------------------------------------------


class TriggerMapping(LazyMapping):
    """The trigger's data; ``<kind>`` keys resolve entities from ``<kind>_id`` (``track`` from ``track_id``)."""

    def __init__(self, data: Mapping[str, Any], entities: Entities | None) -> None:
        self.data = data
        self.entities = entities

    def get(self, key: str) -> Any:
        if key in self.data and not (key in ENTITIES and isinstance(self.data[key], str)):
            return self.data[key]
        if self.entities is not None and key in ENTITIES:
            for name in ENTITIES[key].keys:
                if self.data.get(name):
                    return self.entities.get(key, self.data[name])
            if key in self.data:  # an entity given by id under its own name ({"track": "<id>"})
                return self.entities.get(key, self.data[key])
            if ENTITIES[key].together:
                return self.entities.named_by(key, self.data)
            if key == "library":  # an imported track's library
                track = self.get("track")
                if isinstance(track, Mapping):
                    return track.get("library")
        return None

    def keys(self) -> list[str]:
        names = set(self.data)
        names.update(KEYS[k] for k in self.data if k in KEYS)
        names.update(named_together(self.data))
        return sorted(names)


# --- the root scope --------------------------------------------------------------------------------------------

ROOTS = ("trigger", "vars", "nodes", "item", "index", "execution", "user", "now", "system")


class RootScope(LazyMapping):
    """Expression roots. Unknown roots fall back to ``trigger.<root>`` (``track``, ``library``, ``playlist`` …)."""

    def __init__(self, roots: dict[str, Any]) -> None:
        self.roots = roots

    def get(self, key: str) -> Any:
        if key in self.roots:
            return self.roots[key]
        if key in ROOTS:
            return None
        trigger = self.roots.get("trigger")
        if isinstance(trigger, LazyMapping | Mapping):
            return trigger.get(key)
        return None

    def keys(self) -> list[str]:
        return sorted(self.roots)

    def child(self, extra: dict[str, Any]) -> RootScope:
        return RootScope({**self.roots, **extra})


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


@dataclass
class EvalContext:
    """What conditions and catalogue fields read: the roots, the owner, entities and the current entities.

    ``overrides`` replaces the trigger's entities for a kind (``logic.filter`` treats each item as the track)."""

    db: Session | None
    owner: User | None
    now: datetime
    roots: RootScope
    entities: Entities | None
    overrides: dict[str, Any] = field(default_factory=dict)
    timezone: str = "UTC"

    def entity(self, kind: str) -> dict[str, Any] | None:
        if kind in self.overrides:
            value = self.overrides[kind]
            if isinstance(value, LazyDict) or (isinstance(value, dict) and set(value) - {"id"}):
                return value
            return self.entities.get(kind, value) if self.entities is not None else None
        value = self.roots.get(kind) if kind not in ROOTS else None
        if isinstance(value, LazyMapping):
            value = value.materialize()
        return value if isinstance(value, dict) else None

    def local_now(self) -> datetime:
        return self.now.astimezone(zone(self.timezone))

    def derive(
        self, *, extra: dict[str, Any] | None = None, overrides: dict[str, Any] | None = None
    ) -> EvalContext:
        return replace(
            self,
            roots=self.roots.child(extra) if extra else self.roots,
            overrides={**self.overrides, **(overrides or {})},
        )
