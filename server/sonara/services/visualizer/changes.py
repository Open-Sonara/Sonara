"""What is different between two documents, for a person to read: what an update brings, what they changed on an installed
preset, what an earlier version looked like. A list of ``{path, code, label}``: ``path`` as in ``overrides``, ``code`` added,
removed, changed or moved, ``label`` words from the engine's catalog ("Bars: Gap"). Never a value: one can be shader text."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sonara.services.visualizer import catalog, overrides

__all__ = ["MAX", "between", "of"]

MAX = 200
_META = {
    "name": "Name",
    "description": "Description",
    "author": "Author",
    "license": "License",
    "category": "Category",
    "tags": "Tags",
    "version": "Version",
    "homepage": "Homepage",
    "based_on": "Based on",
}
_SCENE = {
    "background": "Background",
    "effects": "Effects",
    "palette": "Colors",
    "camera": "Camera",
    "graph": "Nodes",
    "mappings": "What the sound moves",
    "layers": "Layers",
    "speed": "Speed",
    "transition": "Transition",
}


def _find(items: Any, ident: str) -> Mapping[str, Any]:
    found = (i for i in items or () if isinstance(i, Mapping) and i.get("id") == ident)
    return next(found, {})


def _layer(scene: Mapping[str, Any], ident: str) -> tuple[str, catalog.Kind | None]:
    layer = _find(scene.get("layers"), ident)
    kind = catalog.catalog().layers.get(str(layer.get("type")))
    return (str(layer.get("name") or "") or (kind.label if kind else "Layer")), kind


def _label(document: Mapping[str, Any], path: str) -> str:
    """Words for a path of this document."""
    head, _, rest = path.partition(".")
    if head == "meta":
        return _META.get(rest.partition(".")[0], "Details")
    if head == "accessibility":
        return {"flashing": "How much it flashes", "motion": "How much it moves"}.get(rest, "Accessibility")
    if head == "controls":
        control = _find(document.get("controls"), rest.partition(".")[0])
        return f"Control “{control['label']}”" if control.get("label") else "Controls"
    if head not in ("scene", "fallback"):
        return "Details"
    scene: Mapping[str, Any] = document.get(head) or {}
    words = _in_scene(scene, rest)
    return f"Simple picture: {words}" if head == "fallback" and rest else words


def _in_scene(scene: Mapping[str, Any], path: str) -> str:
    part, _, rest = path.partition(".")
    if part == "layers" and rest:
        ident, _, inside = rest.partition(".")
        name, kind = _layer(scene, ident)
        key = inside.removeprefix("params.").partition(".")[0]
        if not inside:
            return name
        specs = {**catalog.catalog().layer, **(kind.params if kind else {})}
        if key in specs:
            return f"{name}: {specs[key].get('label') or key}"
        return f"{name}: {key.replace('_', ' ')}"
    if part == "mappings" and rest:
        mapping = _find(scene.get("mappings"), rest.partition(".")[0])
        source = catalog.catalog().sources.get(str(mapping.get("source")), {})
        target = str(mapping.get("target") or "")
        if source and target:
            return f"{source.get('label') or mapping['source']} moves {_in_scene(scene, target)}"
    if part == "graph" and rest:
        return "Nodes"
    return _SCENE.get(part, "Picture")


def _said(document: Mapping[str, Any], path: str, code: str) -> dict[str, str]:
    return {"path": path, "code": code, "label": _label(document, path)}


def _there(document: Mapping[str, Any], path: str) -> bool:
    node: Any = document
    for step in path.split("."):
        node = overrides._child(node, step)
        if node is overrides._MISSING:
            return False
    return True


def of(before: Mapping[str, Any], after: Mapping[str, Any], found: Mapping[str, Any] | None) -> list[dict[str, str]]:  # fmt: skip
    """The changes ``overrides.diff`` found, with words."""
    if not found:
        return []
    listed = [_said(after, p, "changed" if _there(before, p) else "added") for p in found.get("set") or {}]
    listed += [_said(before, p, "removed") for p in found.get("unset") or ()]
    listed += [_said(after, p, "moved") for p in found.get("order") or {}]
    return listed[:MAX]


def between(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[dict[str, str]]:
    """Everything that is different, also what is always the publisher's (its author, how much it flashes)."""
    listed = of(before, after, overrides.diff(before, after))
    for part in ("meta", "accessibility"):
        old, new = before.get(part) or {}, after.get(part) or {}
        for key in dict.fromkeys([*old, *new]):
            path = f"{part}.{key}"
            if (part == "accessibility" or path in overrides.PUBLISHED) and old.get(key) != new.get(key):
                code = "added" if key not in old else "removed" if key not in new else "changed"
                listed.append(_said(after, path, code))
    return listed[:MAX]
