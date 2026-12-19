"""Filter trees: checking them, and turning them into SQL or into a test of one row.

A tree is JSON: ``{"all": [node, …]}``, ``{"any": [node, …]}``, ``{"not": node}`` or a condition ``{"field", "op",
"value"}``; at most :data:`MAX_DEPTH` levels and :data:`MAX_CONDITIONS` conditions. :func:`normalize` checks one against
the fields of a dataset and returns it in its stored form: ids lower-case, lists without repeats, groups of one opened.
Messages name the place (``filters.all[2].value``) and say what is allowed.

Operators: ``eq ne in not_in gt gte lt lte between contains not_contains empty not_empty``. Opposites are exact: ``ne``,
``not_in``, ``not_contains`` and ``not`` also match where the value isn't known (as in smart playlists).

**Nothing a person writes becomes SQL.** :func:`compile_sql` asks the dataset for an expression per condition, built from
its own columns; values are always bound parameters.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Collection, Iterator, Mapping
from datetime import date
from typing import Any

from sqlalchemy import ColumnElement, and_, false, func, not_, or_, true

from sonara.core.errors import ValidationFailed
from sonara.services.insights.query import periods
from sonara.services.insights.query.datasets import Field

__all__ = [
    "MAX_CONDITIONS",
    "MAX_DEPTH",
    "MAX_LIST",
    "both",
    "column_sql",
    "compile_sql",
    "leaves",
    "matches",
    "normalize",
    "replace_values",
    "used_fields",
]

MAX_DEPTH = 5
MAX_CONDITIONS = 60
MAX_GROUPS = 60
MAX_LIST = 200
MAX_TEXT = 200
_CODE = re.compile(r"^[^\x00-\x1f\ud800-\udfff]{1,120}$")
_PRINTABLE = re.compile(r"^[^\x00-\x1f\ud800-\udfff]+$")
_LARGE = 2**53  # beyond it a number isn't exact in JSON; infinity and what isn't a number are out, too
_WORDS = {
    "eq": "is", "ne": "is not", "in": "is one of", "not_in": "is none of", "gt": "is more than", "gte": "is at least",
    "lt": "is less than", "lte": "is at most", "between": "is between", "contains": "contains",
    "not_contains": "doesn't contain", "empty": "isn't known", "not_empty": "is known",
}  # fmt: skip
Node = dict[str, Any]


def _fail(path: str, message: str) -> ValidationFailed:
    return ValidationFailed({path: [message]})


# --- checking -----------------------------------------------------------------------------------------------------------


def _uuid(value: Any) -> str:
    return str(uuid.UUID(str(value)))


def _number(spec: Field, value: Any) -> float | int:
    if isinstance(value, bool) or not isinstance(value, int | float) or not -_LARGE <= value <= _LARGE:
        raise ValueError("needs a number")
    if (spec.minimum is not None and value < spec.minimum) or (
        spec.maximum is not None and value > spec.maximum
    ):
        low = f"{spec.minimum:g}" if spec.minimum is not None else "any number"
        high = f"{spec.maximum:g}" if spec.maximum is not None else "any number"
        raise ValueError(f"goes from {low} to {high}")
    return value


def _value(spec: Field, value: Any) -> Any:
    """One value in its stored form; ValueError with the end of a sentence that starts with the field's name."""
    if spec.check is not None:
        return spec.check(value)
    if spec.kind == "number":
        return _number(spec, value)
    if spec.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError("is true or false")
        return value
    if not isinstance(value, str) or not _CODE.fullmatch(value):
        raise ValueError("needs text of at most 120 characters" if spec.kind != "entity" else "needs an id")
    if spec.kind == "entity":
        try:
            return _uuid(value)
        except ValueError:
            raise ValueError("needs an id") from None
    if spec.kind == "time":
        assert spec.grain is not None
        try:
            periods.bucket_span(spec.grain, value)
        except (ValueError, OverflowError):
            example = {"day": "2026-03-02", "week": "2026-03-02, its first day", "month": "2026-03",
                       "quarter": "2026-Q1", "year": "2026"}[spec.grain]  # fmt: skip
            raise ValueError(f"is written like {example}") from None
        return value
    if spec.values and value not in {code for code, _ in spec.values}:
        codes = [code for code, _ in spec.values]
        shown = ", ".join(codes[:12]) + (" …" if len(codes) > 12 else "")
        raise ValueError(f"is one of {shown}")
    return value


def _condition(raw: Node, path: str, fields: Mapping[str, Field], listed: Collection[str]) -> Node:
    unknown = sorted(set(raw) - {"field", "op", "value"})
    if unknown:
        raise _fail(
            path, f"a condition has a field, an op and a value, not {', '.join(map(repr, unknown[:3]))}"
        )
    name, op = raw.get("field"), raw.get("op")
    spec = fields.get(name) if isinstance(name, str) else None
    if spec is None:
        known = ", ".join(sorted(listed)[:40])
        raise _fail(
            f"{path}.field", f"there is no field {str(name)[:64]!r} here; there are {known or 'none'}"
        )
    if op not in spec.operators:
        words = ", ".join(f"{o} ({_WORDS[o]})" for o in spec.operators)
        raise _fail(f"{path}.op", f"{spec.label} can't be compared with {str(op)[:32]!r}; use {words}")
    value = raw.get("value")
    if op in ("empty", "not_empty"):
        if value is not None:
            raise _fail(f"{path}.value", f"{_WORDS[op]!r} takes no value")
        return {"field": name, "op": op}
    try:
        if op in ("in", "not_in"):
            if not isinstance(value, list) or not 1 <= len(value) <= MAX_LIST:
                raise ValueError(f"needs a list of 1 to {MAX_LIST} values")
            checked: Any = list(dict.fromkeys(_value(spec, v) for v in value))
        elif op == "between":
            if not isinstance(value, list) or len(value) != 2:
                raise ValueError("needs two values, from and to")
            checked = [_value(spec, v) for v in value]
            if checked[0] > checked[1]:
                checked.reverse()
        elif op in ("contains", "not_contains"):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > MAX_TEXT
                or not _PRINTABLE.match(value)
            ):
                raise ValueError(f"needs text of at most {MAX_TEXT} characters")
            checked = value.strip()
        else:
            checked = _value(spec, value)
    except ValueError as exc:
        raise _fail(f"{path}.value", f"{spec.label} {exc}") from None
    return {"field": name, "op": op, "value": checked}


def normalize(
    raw: Any, fields: Mapping[str, Field], *, path: str = "filters", listed: Collection[str] | None = None
) -> Node | None:
    """Check a tree; None when it filters nothing. ValidationFailed names the place. ``listed``: the fields a message may
    name (the ones this person may use)."""
    if raw is None:
        return None
    conditions = groups = 0

    def walk(node: Any, where: str, depth: int) -> Node | None:
        nonlocal conditions, groups
        if not isinstance(node, dict):
            raise _fail(where, 'write {"all": […]}, {"any": […]}, {"not": …} or {"field", "op", "value"}')
        if "field" in node or "op" in node:
            conditions += 1
            if conditions > MAX_CONDITIONS:
                raise _fail(path, f"at most {MAX_CONDITIONS} conditions")
            return _condition(node, where, fields, fields if listed is None else listed)
        if len(node) != 1 or not set(node) <= {"all", "any", "not"}:
            raise _fail(where, 'a group is exactly one of "all", "any" and "not"')
        groups += 1
        if depth > MAX_DEPTH:
            raise _fail(path, f"groups can be nested at most {MAX_DEPTH} levels deep")
        if groups > MAX_GROUPS:
            raise _fail(path, f"at most {MAX_GROUPS} groups")
        kind, content = next(iter(node.items()))
        if kind == "not":
            inner = walk(content, f"{where}.not", depth + 1)
            return None if inner is None else {"not": inner}
        if not isinstance(content, list):
            raise _fail(f"{where}.{kind}", "needs a list")
        if len(content) > MAX_CONDITIONS:
            raise _fail(path, f"at most {MAX_CONDITIONS} conditions")
        found = [c for i, item in enumerate(content) if (c := walk(item, f"{where}.{kind}[{i}]", depth + 1))]
        if not found:
            return None  # an empty group says nothing
        return found[0] if len(found) == 1 else {kind: found}

    return walk(raw, path, 1)


# --- reading --------------------------------------------------------------------------------------------------------------


def leaves(node: Node | None) -> Iterator[Node]:
    """Every condition of a tree."""
    if not node:
        return
    if "field" in node:
        yield node
        return
    for kind in ("all", "any"):
        for child in node.get(kind) or ():
            yield from leaves(child)
    if "not" in node:
        yield from leaves(node["not"])


def used_fields(node: Node | None) -> set[str]:
    return {str(leaf["field"]) for leaf in leaves(node)}


def both(*nodes: Node | None) -> Node | None:
    """All of these trees together."""
    kept = [n for n in nodes if n]
    return None if not kept else kept[0] if len(kept) == 1 else {"all": kept}


def replace_values(node: Any, change: Callable[[str], str]) -> Any:
    """The tree with every text value passed through ``change`` (``merges.py``); lists lose what became equal."""
    if not isinstance(node, dict):
        return node
    if "field" in node:
        value = node.get("value")
        if isinstance(value, str):
            return {**node, "value": change(value)}
        if isinstance(value, list):
            return {
                **node,
                "value": list(dict.fromkeys(change(v) if isinstance(v, str) else v for v in value)),
            }
        return node
    out: Node = {}
    for kind, content in node.items():
        out[kind] = ([replace_values(c, change) for c in content] if isinstance(content, list)
                     else replace_values(content, change))  # fmt: skip
    return out


# --- into SQL ---------------------------------------------------------------------------------------------------------------


def column_sql(column: ColumnElement[Any] | Any, op: str, value: Any = None) -> ColumnElement[bool]:
    """One condition on one column or expression. Opposites also match NULL."""
    if op == "eq":
        return column == value  # type: ignore[no-any-return]
    if op == "ne":
        return column.is_distinct_from(value)
    if op == "in":
        return column.in_(value)
    if op == "not_in":
        return or_(column.not_in(value), column.is_(None))
    if op == "gt":
        return column > value  # type: ignore[no-any-return]
    if op == "gte":
        return column >= value  # type: ignore[no-any-return]
    if op == "lt":
        return column < value  # type: ignore[no-any-return]
    if op == "lte":
        return column <= value  # type: ignore[no-any-return]
    if op == "between":
        return column.between(value[0], value[1])
    if op == "contains":
        return column.icontains(value, autoescape=True)
    if op == "not_contains":
        return or_(not_(column.icontains(value, autoescape=True)), column.is_(None))
    if op == "empty":
        return column.is_(None)
    if op == "not_empty":
        return column.is_not(None)
    raise ValueError(f"unknown operator {op!r}")


def compile_sql(node: Node | None, condition: Callable[[Node], ColumnElement[bool]]) -> ColumnElement[bool]:
    """A normalized tree as one SQL condition. ``condition`` gives the expression of a single one, usually
    ``lambda leaf: column_sql(COLUMNS[leaf["field"]], leaf["op"], leaf.get("value"))``."""
    if not node:
        return true()
    if "field" in node:
        return condition(node)
    if "not" in node:  # what isn't known doesn't match the inner condition, so it matches its opposite
        return not_(func.coalesce(compile_sql(node["not"], condition), false()))
    if "all" in node:
        return and_(*(compile_sql(child, condition) for child in node["all"]))
    return or_(*(compile_sql(child, condition) for child in node["any"]))


# --- over rows in memory ------------------------------------------------------------------------------------------------------


def _test(found: Any, op: str, value: Any) -> bool:
    if op == "empty":
        return found is None
    if op == "not_empty":
        return found is not None
    if found is None:
        return op in ("ne", "not_in", "not_contains")
    if isinstance(found, date):
        found = found.isoformat()
    if op == "eq":
        return bool(found == value)
    if op == "ne":
        return bool(found != value)
    if op == "in":
        return found in value
    if op == "not_in":
        return found not in value
    if op == "between":
        return bool(value[0] <= found <= value[1])
    if op in ("contains", "not_contains"):
        return (str(value).casefold() in str(found).casefold()) == (op == "contains")
    return bool({"gt": found > value, "gte": found >= value, "lt": found < value, "lte": found <= value}[op])


def matches(node: Node | None, value_of: Callable[[str], Any]) -> bool:
    """Whether a row matches a normalized tree. ``value_of(field)`` is its value (None: not known)."""
    if not node:
        return True
    if "field" in node:
        return _test(value_of(str(node["field"])), str(node["op"]), node.get("value"))
    if "not" in node:
        return not matches(node["not"], value_of)
    if "all" in node:
        return all(matches(child, value_of) for child in node["all"])
    return any(matches(child, value_of) for child in node["any"])
