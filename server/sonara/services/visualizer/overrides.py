"""Somebody's changes to an installed preset, kept apart from what was published, so an update keeps them.

``diff(base, document)`` gives the changes, ``apply(base, changes)`` the document again, also on a newer ``base``; what no
longer fits there (a layer the new version doesn't have) comes back as lost paths instead of an error. Changes are plain data
(``visualizer_presets.overrides``)::

    {"set": {"scene.layers.bars.params.gap": 0.1, "scene.layers.stars": {…}},
     "unset": ["scene.layers.haze"],
     "order": {"scene.layers": ["stars", "bars"]}}

A path goes down by keys, joined by dots. Lists whose items have ids (layers, mappings, controls, nodes) go down by id, so a
change stays with its layer when the order changes; other lists (colors, tags, effects, edges) are one value, taken whole.
The result isn't checked here: ``documents.check`` looks at every document that is stored.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

__all__ = ["MAX_CHANGES", "apply", "diff", "empty", "paths"]

MAX_CHANGES = 2000
# what an update always takes from the new version, whatever the person changed
PUBLISHED = frozenset(
    {
        "format",
        "version",
        "meta.author",
        "meta.license",
        "meta.version",
        "meta.homepage",
        "meta.based_on",
        "accessibility",
    }
)
_FOLLOWS = re.compile(
    r"controls\.[^.]+\.default"
)  # where a control stands comes from the scene: no change of its own
_MISSING = object()


def _keyed(value: Any) -> dict[str, Any] | None:
    """A list whose items all have an id of their own, by id."""
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(i, dict) and isinstance(i.get("id"), str) for i in value)
    ):
        return None
    found = {i["id"]: i for i in value}
    return found if len(found) == len(value) else None


def _both_keyed(old: Any, new: Any) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Both sides by id; an empty list goes with either kind."""
    if old == [] and new == []:
        return None
    before = {} if old == [] else _keyed(old)
    after = {} if new == [] else _keyed(new)
    return None if before is None or after is None else (before, after)


def _compare(path: str, old: Any, new: Any, found: dict[str, Any]) -> None:
    if old == new and type(old) is type(new):
        return
    lists = _both_keyed(old, new)
    if lists is not None:
        before, after = lists
        kept = [i for i in before if i in after]
        # items that were added are put behind the others by ``apply``: only another order has to be remembered
        if list(after) != [*kept, *(i for i in after if i not in before)]:
            found["order"][path] = list(after)
        old, new = before, after
    if isinstance(old, dict) and isinstance(new, dict):
        for key in old:
            if key not in new and f"{path}.{key}".lstrip(".") not in PUBLISHED:
                found["unset"].append(f"{path}.{key}".lstrip("."))
        for key, value in new.items():
            at = f"{path}.{key}".lstrip(".")
            if at in PUBLISHED or _FOLLOWS.fullmatch(at):
                continue
            if key in old:
                _compare(at, old[key], value, found)
            else:
                found["set"][at] = deepcopy(value)
        return
    found["set"][path] = deepcopy(new)


def diff(base: Mapping[str, Any], document: Mapping[str, Any]) -> dict[str, Any]:
    """What changed from ``base`` to ``document``, without what is always the publisher's (:data:`PUBLISHED`)."""
    found: dict[str, Any] = {"set": {}, "unset": [], "order": {}}
    _compare("", dict(base), dict(document), found)
    return {k: v for k, v in found.items() if v}


def empty(changes: Mapping[str, Any] | None) -> bool:
    return not changes or not any(changes.get(k) for k in ("set", "unset", "order"))


def paths(changes: Mapping[str, Any] | None) -> list[str]:
    """The paths that were changed, for "what you changed"."""
    if not changes:
        return []
    return list(
        dict.fromkeys(
            [*(changes.get("set") or {}), *(changes.get("unset") or ()), *(changes.get("order") or {})]
        )
    )


def _child(node: Any, key: str) -> Any:
    if isinstance(node, dict):
        return node.get(key, _MISSING)
    if isinstance(node, list):
        return next((i for i in node if isinstance(i, dict) and i.get("id") == key), _MISSING)
    return _MISSING


def _parent(document: dict[str, Any], path: str) -> tuple[Any, str]:
    *above, key = path.split(".")
    node: Any = document
    for step in above:
        node = _child(node, step)
        if node is _MISSING:
            break
    return node, key


def _put(node: Any, key: str, value: Any) -> bool:
    """Whether ``value`` could be put under ``key``."""
    if isinstance(node, dict):
        node[key] = deepcopy(value)
        return True
    if not isinstance(node, list):
        return False
    there = next((n for n, i in enumerate(node) if isinstance(i, dict) and i.get("id") == key), None)
    if there is not None:
        node[there] = deepcopy(value)
    elif isinstance(value, dict) and value.get("id") == key:
        node.append(deepcopy(value))
    else:
        return False
    return True


def apply(base: Mapping[str, Any], changes: Mapping[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """``base`` with the changes, and the paths that no longer fit. Taking away what isn't there any more loses nothing."""
    document, lost = deepcopy(dict(base)), []
    if empty(changes) or changes is None:
        return document, []
    for path in changes.get("unset") or ():
        node, key = _parent(document, str(path))
        if isinstance(node, dict):
            node.pop(key, None)
        elif isinstance(node, list):
            node[:] = [i for i in node if not (isinstance(i, dict) and i.get("id") == key)]
    # shorter paths first: a layer that was added comes before a change inside it
    for path, value in sorted((changes.get("set") or {}).items(), key=lambda item: item[0].count(".")):
        node, key = _parent(document, path)
        if path in PUBLISHED or node is _MISSING or not _put(node, key, value):
            lost.append(path)
    for path, wanted in (changes.get("order") or {}).items():
        node, key = _parent(document, path)
        items = _child(node, key) if node is not _MISSING else _MISSING
        if isinstance(items, list):
            place = {ident: n for n, ident in enumerate(wanted)}
            # what the new version added stays behind the item it follows there
            last, order = -1.0, {}
            for n, item in enumerate(items):
                last = float(place[item["id"]]) if item.get("id") in place else last
                order[id(item)] = (last, n if item.get("id") not in place else -1)
            items.sort(key=lambda item: order[id(item)])
    return document, lost
