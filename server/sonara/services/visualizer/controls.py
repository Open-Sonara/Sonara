"""The controls of a preset (``document["controls"]``): the few sliders and switches somebody sees who only listens, and the
values a person chose for them. Those are kept with their marks (``visualizer_marks.overrides``: control id → value), so they
work for presets that aren't theirs, and an update of the preset keeps those that still fit."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sonara.core.errors import ValidationFailed
from sonara.services.visualizer import documents

__all__ = ["fitting", "merged", "specs"]


def specs(document: Mapping[str, Any]) -> dict[str, documents.Spec]:
    """Control id → what it takes, as a ``ParamSpec``."""
    scene = document["scene"]
    return {c["id"]: documents.control_spec(scene, c) for c in document.get("controls") or ()}


def merged(document: Mapping[str, Any], before: Mapping[str, Any], changes: Any) -> dict[str, Any] | None:
    """The stored values with some changed (null: back to the preset's own; ``changes`` null: all of them). ValidationFailed
    for a control the preset doesn't have or a value it doesn't take. None when nothing is left to keep."""
    if changes is None:
        return None
    known = specs(document)
    if not isinstance(changes, Mapping):
        raise ValidationFailed({"controls": ["has to be an object"]})
    found, problems = fitting(document, before), {}
    for name, value in list(changes.items())[: documents.MAX_PROBLEMS]:
        if name not in known:
            problems[f"controls.{str(name)[:40]}"] = ["this preset has no such control"]
        elif value is None:
            found.pop(name, None)
        else:
            try:
                found[name] = documents.value(known[name], value, f"controls.{name}")
            except ValidationFailed as exc:
                problems |= (exc.details or {})["fields"]
    if problems:
        raise ValidationFailed(problems)
    return found or None


def fitting(document: Mapping[str, Any], stored: Mapping[str, Any] | None) -> dict[str, Any]:
    """The stored values that this version of the preset still takes."""
    known, found = specs(document), {}
    for name, value in (stored or {}).items():
        try:
            if name in known:
                found[name] = documents.value(known[name], value, name)
        except ValidationFailed:
            continue
    return found
