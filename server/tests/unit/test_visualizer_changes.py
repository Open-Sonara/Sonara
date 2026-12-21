"""What is different between two presets, in words (Phase 44): never a value, always something a person can read."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from sonara.services.visualizer import catalog, changes, overrides
from tests.visualizer_helpers import document, layer_with, moving


def _changed(before: dict[str, Any], after: dict[str, Any]) -> dict[str, tuple[str, str]]:
    return {
        c["path"]: (c["code"], c["label"]) for c in changes.of(before, after, overrides.diff(before, after))
    }


def test_what_somebody_changed() -> None:
    kind, spec = moving()
    before = document("Night")
    after = deepcopy(before)
    after["meta"]["name"] = "Mine"
    after["scene"]["speed"] = 0.25
    after["scene"]["layers"][0]["params"][spec["key"]] = spec["max"]
    after["scene"]["layers"].append({**deepcopy(before["scene"]["layers"][0]), "id": "two", "name": "Second"})
    after["controls"][0]["label"] = "How much"
    found = _changed(before, after)
    assert found["meta.name"] == ("changed", "Name") and found["scene.speed"] == ("changed", "Speed")
    assert found[f"scene.layers.main.params.{spec['key']}"] == (
        "added",  # the test's layer leaves it at its default
        f"{kind.label}: {spec.get('label') or spec['key']}",
    )
    assert found["scene.layers.two"] == ("added", "Second")
    assert found["controls.amount.label"] == ("changed", "Control “How much”")


def test_what_is_gone_and_moved() -> None:
    before = document()
    before["scene"]["layers"].append({**deepcopy(before["scene"]["layers"][0]), "id": "two"})
    after = deepcopy(before)
    after["scene"]["layers"].reverse()
    moved = _changed(before, after)
    assert moved == {"scene.layers": ("moved", "Layers")}
    after["scene"]["layers"] = after["scene"]["layers"][:1]
    gone = _changed(before, after)
    assert gone["scene.layers.main"][0] == "removed"


def test_a_mapping_says_what_moves_what() -> None:
    kind, _ = moving()
    before = document()
    after = deepcopy(before)
    after["scene"]["mappings"][0]["attack"] = 50
    ((path, (code, label)),) = _changed(before, after).items()
    source = catalog.catalog().sources["bass"]["label"]
    assert (path, code) == ("scene.mappings.m1.attack", "changed") and label.startswith(
        f"{source} moves {kind.label}"
    )


def test_between_versions_also_what_is_the_publishers() -> None:
    before = document()
    after = deepcopy(before)
    after["meta"]["author"], after["meta"]["version"] = "Someone else", "2.0.0"
    after["accessibility"]["flashing"] = "mild"
    found = {c["path"]: c["code"] for c in changes.between(before, after)}
    assert found == {"meta.author": "changed", "meta.version": "changed", "accessibility.flashing": "changed"}
    assert _changed(before, after) == {}  # nobody's own change: an update always takes them


def test_never_a_value() -> None:
    """Shader text, a name, a color: none of it is in what is said."""
    kind, spec = layer_with("code") if _has("code") else moving()
    before = document("A name nobody may read")
    after = deepcopy(before)
    after["meta"]["name"] = "Another secret name"
    after["scene"]["palette"]["colors"] = ["#123456", "#654321"]
    after["scene"]["layers"].append(
        {"id": "code", "type": kind.type, "params": {spec["key"]: "void main() { secret(); }"}}
    )
    said = json.dumps(changes.between(before, after))
    for value in ("secret", "#123456", "void main"):
        assert value not in said, value
    assert kind.label in said


def test_at_most_so_many() -> None:
    before = document()
    after = deepcopy(before)
    after["meta"]["tags"] = []
    after["scene"]["layers"] = [{**deepcopy(before["scene"]["layers"][0]), "id": f"l{n}"} for n in range(300)]
    assert len(changes.between(before, after)) == changes.MAX


def _has(kind: str) -> bool:
    try:
        layer_with(kind)
    except LookupError:
        return False
    return True
