"""The node registry: every node type the engine can run and the catalogue serves (``GET /flow/nodes``).

Built-in node types live in the modules listed in :data:`BUILTIN_MODULES`; each registers its types when
imported (``register(MyNode())`` or the ``@node`` class decorator). Node types that come and go at runtime
(module-provided nodes) are added with :func:`register_dynamic`.
"""

from __future__ import annotations

import importlib
import threading
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from sonara.services.flow.nodes.base import (
    ALL_SCOPES,
    ENTITY_FIELDS,
    ERROR_PORT,
    Field,
    NodeResult,
    NodeType,
    Option,
    Port,
    Produced,
    StepError,
    Wait,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import User

__all__ = [
    "ALL_SCOPES",
    "BUILTIN_MODULES",
    "ENTITY_FIELDS",
    "ERROR_PORT",
    "Field",
    "NodeResult",
    "NodeType",
    "Option",
    "Port",
    "Produced",
    "StepError",
    "Wait",
    "all_nodes",
    "catalogue",
    "get",
    "node",
    "register",
    "register_dynamic",
]

# Modules whose import registers built-in node types. Builders add theirs here.
BUILTIN_MODULES = [
    "sonara.services.flow.nodes.triggers",
    "sonara.services.flow.nodes.logic",
    "sonara.services.flow.nodes.transform",
    "sonara.services.flow.nodes.actions",
    "sonara.services.flow.nodes.actions_library",
    "sonara.services.flow.nodes.actions_discovery",
    "sonara.services.flow.nodes.actions_acquisition",
    "sonara.services.flow.nodes.actions_playlists",
    "sonara.services.flow.nodes.actions_playback",
    "sonara.services.flow.nodes.actions_notify",
    "sonara.services.flow.nodes.actions_system",
    "sonara.services.flow.nodes.actions_storage",  # Sonara Storage (Phase 31)
    "sonara.services.flow.nodes.actions_storage_cloud",  # bandwidth and cost protection (Phase 34)
    "sonara.services.flow.nodes.actions_versions",  # recording relationships (Phase 33)
    "sonara.services.flow.nodes.actions_collections",  # Sonara Collections (Phase 35)
    "sonara.services.flow.nodes.actions_quality",  # Sonara Quality (Phase 36)
    "sonara.services.flow.nodes.actions_watch",  # Sonara Watch (Phase 37)
    "sonara.services.flow.nodes.actions_migrate",  # Sonara Migration (Phase 38; no nodes until MC builds them)
    "sonara.services.flow.nodes.actions_vault",  # Sonara Vault (Phase 40)
    "sonara.services.flow.nodes.actions_timemachine",  # Sonara Time Machine (Phase 41)
    "sonara.services.flow.nodes.actions_blend",  # Sonara Blend (Phase 42)
    "sonara.services.flow.nodes.actions_insights",  # Sonara Insights (Phase 43)
    "sonara.services.flow.nodes.actions_insights_card",
    "sonara.services.flow.nodes.actions_visualizer",  # Sonara Visualizer (Phase 44)
    "sonara.services.flow.nodes.modules",  # module-provided triggers and actions (register_dynamic)
]

NODES: dict[str, NodeType] = {}
# (list all, resolve one) for node types known only at runtime (module nodes)
_DYNAMIC: list[
    tuple[Callable[[Session], Iterable[NodeType]], Callable[[Session | None, str], NodeType | None]]
] = []
_loaded = False
_lock = threading.Lock()


def register(node_type: NodeType) -> NodeType:
    """Add a node type instance (its ``type`` must be unique)."""
    if node_type.type in NODES and type(NODES[node_type.type]) is not type(node_type):
        raise ValueError(f"node type {node_type.type} is registered twice")
    NODES[node_type.type] = node_type
    return node_type


def node[N: type[NodeType]](cls: N) -> N:
    """Class decorator: register one instance of the class."""
    register(cls())
    return cls


def register_dynamic(
    lister: Callable[[Session], Iterable[NodeType]],
    resolver: Callable[[Session | None, str], NodeType | None],
) -> None:
    """Node types known at runtime: ``lister`` lists them for the catalogue, ``resolver`` finds one by type."""
    _DYNAMIC.append((lister, resolver))


def _ensure_loaded() -> None:
    global _loaded
    if _loaded:
        return
    with _lock:
        if _loaded:
            return
        for module in BUILTIN_MODULES:
            importlib.import_module(module)
        _loaded = True


def get(type_name: str, db: Session | None = None) -> NodeType | None:
    _ensure_loaded()
    found = NODES.get(type_name)
    if found is not None:
        return found
    for _, resolver in _DYNAMIC:
        found = resolver(db, type_name)
        if found is not None:
            return found
    return None


def all_nodes(db: Session | None = None) -> list[NodeType]:
    _ensure_loaded()
    out = list(NODES.values())
    if db is not None:
        for lister, _ in _DYNAMIC:
            out.extend(lister(db))
    return out


def catalogue(db: Session, user: User) -> dict[str, Any]:
    """``GET /flow/nodes``: every node type with its availability for ``user``, plus fields and operators."""
    from sonara.services.flow import expr, fields

    items = []
    for node_type in sorted(all_nodes(db), key=lambda n: (n.category, n.group, n.label)):
        available, reason = node_type.availability(db, user)
        items.append(node_type.out(available, reason))
    return {
        "nodes": items,
        "fields": fields.catalogue(),
        "operators": {kind: list(ops) for kind, ops in fields.OPERATORS.items()},
        "filters": sorted(expr.FILTERS),
    }
