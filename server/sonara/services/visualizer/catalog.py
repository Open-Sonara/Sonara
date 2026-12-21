"""What the engine can draw, as data: layers, effects, nodes and their parameters (``catalog.json``), and the presets that
come with Sonara (``builtin.json``). Both files are written by the web engine's export script
(``web/scripts/visualizer-lab/export-catalog.mjs``), and a test there fails when they're stale: change the engine, not
the files. Read once per process.

A parameter is described by a ``ParamSpec``: ``{key, label, type, default, min?, max?, step?, unit?, choices?, animatable?,
flash?}``. ``flash`` (0 to 1) says how much a jump over the whole range changes the brightness of the picture; the
accessibility floor uses it (``documents.floor``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from importlib import resources
from typing import Any

from sonara.services.visualizer import refs

__all__ = [
    "Catalog",
    "Kind",
    "Spec",
    "builtin",
    "builtin_documents",
    "catalog",
    "default_ref",
    "etag",
    "with_kinds",
]

Spec = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Kind:
    """A type of layer, effect or node."""

    type: str
    label: str
    params: Mapping[str, Spec]
    raw: Mapping[str, Any]
    group: str = ""
    backends: tuple[str, ...] = ()
    flashing: str = "none"
    motion: str = "still"
    cost: float = 0.0
    coverage: float = 1.0  # layers: how much of the picture one usually covers, 0 to 1
    inputs: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)  # nodes: port id -> port
    outputs: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Catalog:
    version: int
    limits: Mapping[str, int]
    categories: Mapping[str, Mapping[str, Any]]
    sources: Mapping[str, Mapping[str, Any]]
    blends: frozenset[str]
    masks: frozenset[str]
    curves: frozenset[str]
    transitions: Mapping[str, Mapping[str, Any]]
    layers: Mapping[str, Kind]
    effects: Mapping[str, Kind]
    nodes: Mapping[str, Kind]
    camera: Mapping[str, Spec]
    transform: Mapping[str, Spec]
    background: Mapping[str, Spec]
    layer: Mapping[str, Spec]  # what every layer has beside its own parameters: visible, opacity
    scene: Mapping[str, Spec]  # speed
    palette: Mapping[str, Spec]  # shift, speed
    palette_sources: frozenset[str]
    palette_behaviors: frozenset[str]
    builtin: tuple[Mapping[str, Any], ...]  # what a list shows of each, in the order they are shown
    raw: Mapping[str, Any]


def _number(
    key: str, label: str, default: float, low: float, high: float, flash: float, moves: bool = True
) -> Spec:
    return {"key": key, "label": label, "type": "number", "default": default, "min": low, "max": high, "step": 0.01,
            "flash": flash, "animatable": moves}  # fmt: skip


# What the engine's scene/common.ts says of these, for a catalog that doesn't list them
_LAYER: tuple[Spec, ...] = (
    {"key": "visible", "label": "Show", "type": "boolean", "default": True, "flash": 0.6, "animatable": True},
    _number("opacity", "Opacity", 1, 0, 1, 1),
)
_SCENE: tuple[Spec, ...] = (_number("speed", "Speed", 1, 0.1, 3, 0),)
_PALETTE: tuple[Spec, ...] = (
    _number("shift", "Turn the colors", 0, 0, 1, 0.15),
    _number("speed", "How fast the colors move", 0.3, 0, 1, 0, moves=False),
)


def _ident(item: Any) -> str:
    return str(item["id"]) if isinstance(item, Mapping) else str(item)


def _by_id(items: Any) -> dict[str, Mapping[str, Any]]:
    return {_ident(i): i if isinstance(i, Mapping) else {"id": i, "label": str(i)} for i in items or ()}


def _specs(items: Any) -> dict[str, Spec]:
    return {str(s["key"]): s for s in items or ()}


def _kind(item: Mapping[str, Any]) -> Kind:
    return Kind(
        type=str(item["type"]),
        label=str(item.get("label") or item["type"]),
        params=_specs(item.get("params")),
        raw=item,
        group=str(item.get("group") or ""),
        backends=tuple(item.get("backends") or ()),
        flashing=str(item.get("flashing") or "none"),
        motion=str(item.get("motion") or "still"),
        cost=float(item.get("cost") or 0),
        coverage=float(item.get("coverage", 1)),
        inputs=_by_id(item.get("inputs")),
        outputs=_by_id(item.get("outputs")),
    )


def _kinds(items: Any) -> dict[str, Kind]:
    return {str(i["type"]): _kind(i) for i in items or ()}


def _read(name: str) -> Any:
    return json.loads(
        resources.files("sonara.services.visualizer").joinpath(name).read_text(encoding="utf-8")
    )


def with_kinds(cat: Catalog, layers: Any, effects: Any) -> Catalog:
    """The catalog with other layers and effects, for checks that mustn't depend on the ones there are."""
    return replace(cat, layers=_kinds(layers), effects=_kinds(effects))


@lru_cache(maxsize=1)
def catalog() -> Catalog:
    raw = _read("catalog.json")
    if raw.get("format") != "sonara.visualizer.catalog":
        raise RuntimeError("catalog.json isn't the visualizer's catalog")
    palette = raw.get("palette") or {}
    return Catalog(
        version=int(raw["version"]),
        limits=raw["limits"],
        categories=_by_id(raw["categories"]),
        sources=_by_id(raw["sources"]),
        blends=frozenset(map(_ident, raw["blends"])),
        masks=frozenset(map(_ident, raw["masks"])),
        curves=frozenset(map(_ident, raw["curves"])),
        transitions=_by_id(raw["transitions"]),
        layers=_kinds(raw["layers"]),
        effects=_kinds(raw["effects"]),
        nodes=_kinds(raw.get("nodes")),
        camera=_specs(raw.get("camera")),
        transform=_specs(raw.get("transform")),
        background=_specs(raw.get("background")),
        layer=_specs(raw.get("layer") or _LAYER),
        scene=_specs(raw.get("scene") or _SCENE),
        palette=_specs(palette.get("params") or _PALETTE),
        palette_sources=frozenset(map(_ident, palette.get("sources") or ())),
        palette_behaviors=frozenset(map(_ident, palette.get("behaviors") or ())),
        builtin=tuple(raw["builtin"]),
        raw=raw,
    )


@lru_cache(maxsize=1)
def builtin_documents() -> Mapping[str, dict[str, Any]]:
    """Built-in preset id → its document. Shared: copy one before changing it."""
    return {str(k): v for k, v in _read("builtin.json").items()}


def builtin(ident: str) -> Mapping[str, Any] | None:
    """A built-in preset's entry of the catalog, None when there is none (any more)."""
    if ident not in builtin_documents():
        return None
    return next((b for b in catalog().builtin if b["id"] == ident), None)


def default_ref() -> str:
    """What is shown to somebody who never chose anything: the first built-in preset."""
    return refs.builtin(str(catalog().builtin[0]["id"]))


@lru_cache(maxsize=1)
def etag() -> str:
    """Changes with the engine's catalog or the built-in presets."""
    blob = json.dumps([catalog().raw, dict(builtin_documents())], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:20]
