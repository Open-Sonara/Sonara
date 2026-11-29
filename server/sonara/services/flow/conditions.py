"""Condition trees: ``{"all": [...]}``, ``{"any": [...]}``, ``{"not": {...}}`` and comparisons
``{"field": "track.genre", "op": "contains", "value": "Rock"}``.

``field`` is a catalogue field (:mod:`sonara.services.flow.fields`) or ``expr:`` + an expression. ``value`` may
hold templates. Text comparisons ignore case. Operators allowed per type are in ``fields.OPERATORS``; ``expr:``
fields compare by the runtime type of their value.

``matches`` is a **glob**, not a regular expression: ``*`` is any run of characters (also none), ``?`` exactly
one, everything else is literal, case-insensitive. It's matched by :func:`glob_match`, a two-pointer matcher that
only ever remembers the *last* ``*`` to retry from. A later ``*`` can absorb whatever an earlier one would have,
so retrying earlier stars never finds a match the last one missed; there is no recursion and no regex engine.
Its work is bounded by ``len(pattern) * len(text)``, and both are capped (200 and 10,000 characters), so a hostile
pattern costs at most a couple of million character comparisons — milliseconds — never an endless backtrack
like a regular expression can.

``in_last`` / ``not_in_last`` take a duration: seconds, or text like ``90``, ``45m``, ``12h``, ``7d``, ``2w``,
``1d12h``. A date that's missing is never "in the last" anything (so ``not_in_last`` is true).
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from sonara.services.flow import expr
from sonara.services.flow.context import EvalContext
from sonara.services.flow.fields import ALL_OPERATORS, FIELDS, OPERATORS

MAX_DEPTH = 10
MAX_COMPARISONS = 100
MAX_CHILDREN = 50
MAX_PATTERN = 200
MAX_MATCH_TEXT = 10_000
MAX_DURATION_S = 10 * 366 * 86400
NO_VALUE = ("exists", "not_exists", "empty", "not_empty")
_DURATION = re.compile(r"\s*(\d{1,9})\s*(w|d|h|m|s)?\s*", re.IGNORECASE)
_UNITS = {"w": 7 * 86400, "d": 86400, "h": 3600, "m": 60, "s": 1, None: 1}


class ConditionError(Exception):
    def __init__(self, message: str, path: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.path = path


def parse_duration(value: Any) -> int | None:
    """Seconds from a number or text like ``1d12h``; ``None`` when it isn't a duration."""
    if expr.is_number(value):
        seconds = int(value)
        return seconds if 0 <= seconds <= MAX_DURATION_S else None
    if not isinstance(value, str) or not value.strip() or len(value) > 40:
        return None
    total, pos, text = 0, 0, value.strip()
    while pos < len(text):
        match = _DURATION.match(text, pos)
        if match is None or match.end() == pos:
            return None
        total += int(match.group(1)) * _UNITS[(match.group(2) or "").lower() or None]
        pos = match.end()
    return total if 0 <= total <= MAX_DURATION_S else None


def glob_match(pattern: str, text: str) -> bool:
    """Case-insensitive ``*`` / ``?`` glob (see the module docstring for why this can't blow up)."""
    p, t = pattern.casefold()[: MAX_PATTERN * 2], text.casefold()[: MAX_MATCH_TEXT * 2]
    pi = ti = 0
    star, mark = -1, 0
    while ti < len(t):
        if pi < len(p) and (p[pi] == "?" or p[pi] == t[ti]):
            pi += 1
            ti += 1
        elif pi < len(p) and p[pi] == "*":
            star, mark = pi, ti
            pi += 1
        elif star >= 0:
            pi = star + 1
            mark += 1
            ti = mark
        else:
            return False
    while pi < len(p) and p[pi] == "*":
        pi += 1
    return pi == len(p)


# --- validation ------------------------------------------------------------------------------------------------


def validate(tree: Any, *, allow_empty: bool = False) -> list[ConditionError]:
    """Problems in a condition tree (empty list when it's fine)."""
    problems: list[ConditionError] = []
    if tree is None or tree == {}:
        if not allow_empty:
            problems.append(ConditionError("Add at least one condition."))
        return problems
    counter = [0]
    _validate(tree, "", 0, counter, problems)
    return problems


def _validate(node: Any, path: str, depth: int, counter: list[int], problems: list[ConditionError]) -> None:
    if depth > MAX_DEPTH:
        problems.append(ConditionError(f"Conditions can be nested at most {MAX_DEPTH} levels deep.", path))
        return
    if not isinstance(node, dict):
        problems.append(ConditionError("A condition must be an object.", path))
        return
    groups = [key for key in ("all", "any", "not") if key in node]
    if groups:
        if len(node) != 1:
            problems.append(ConditionError("A group has exactly one of all, any or not.", path))
            return
        key = groups[0]
        if key == "not":
            _validate(node["not"], f"{path}.not" if path else "not", depth + 1, counter, problems)
            return
        children = node[key]
        if not isinstance(children, list):
            problems.append(ConditionError(f"“{key}” must be a list of conditions.", path))
            return
        if len(children) > MAX_CHILDREN:
            problems.append(ConditionError(f"A group can hold at most {MAX_CHILDREN} conditions.", path))
            return
        for i, child in enumerate(children):
            _validate(child, f"{path}.{key}[{i}]" if path else f"{key}[{i}]", depth + 1, counter, problems)
        return
    counter[0] += 1
    if counter[0] > MAX_COMPARISONS:
        if counter[0] == MAX_COMPARISONS + 1:
            problems.append(
                ConditionError(f"A condition can have at most {MAX_COMPARISONS} comparisons.", path)
            )
        return
    unknown = set(node) - {"field", "op", "value"}
    if unknown:
        problems.append(ConditionError(f"Unknown keys: {', '.join(sorted(unknown))}.", path))
    field_id, op = node.get("field"), node.get("op")
    if not isinstance(field_id, str) or not field_id:
        problems.append(ConditionError("Choose a field.", path))
        return
    if op not in ALL_OPERATORS:
        problems.append(ConditionError(f"Unknown operator {op!r}.", path))
        return
    if field_id.startswith("expr:"):
        source = field_id[5:].strip()
        try:
            expr.parse(source)
        except expr.ExprSyntaxError as exc:
            problems.append(ConditionError(f"Expression: {exc.message}", path))
    else:
        spec = FIELDS.get(field_id)
        if spec is None:
            problems.append(ConditionError(f"Unknown field “{field_id}”.", path))
            return
        if op not in spec.operators:
            problems.append(ConditionError(f"“{spec.label}” can't use the operator {op}.", path))
            return
    value = node.get("value")
    if op in NO_VALUE:
        return
    if value is None:
        problems.append(ConditionError("Enter a value to compare with.", path))
        return
    _validate_templates(value, path, problems)
    if op == "between" and not (isinstance(value, list) and len(value) == 2):
        problems.append(ConditionError("“between” needs two values: [from, to].", path))
    if op in ("in_last", "not_in_last") and not _template(value) and parse_duration(value) is None:
        problems.append(ConditionError("Enter a duration such as 7d, 12h or 30m.", path))
    if op == "matches" and isinstance(value, str) and len(value) > MAX_PATTERN:
        problems.append(ConditionError(f"A pattern can be at most {MAX_PATTERN} characters.", path))


def _template(value: Any) -> bool:
    return isinstance(value, str) and expr.has_expressions(value)


def _validate_templates(value: Any, path: str, problems: list[ConditionError]) -> None:
    if isinstance(value, str):
        error = expr.check_template(value)
        if error is not None:
            problems.append(ConditionError(f"Value: {error.message}", path))
    elif isinstance(value, list):
        for item in value[:MAX_CHILDREN]:
            _validate_templates(item, path, problems)


# --- evaluation ------------------------------------------------------------------------------------------------


def evaluate(tree: Any, ctx: EvalContext) -> bool:
    """Whether the tree holds. An empty tree holds. Raises ConditionError for trees that don't validate."""
    if tree is None or tree == {}:
        return True
    return _evaluate(tree, ctx, 0)


def _evaluate(node: Any, ctx: EvalContext, depth: int) -> bool:
    if depth > MAX_DEPTH or not isinstance(node, dict):
        raise ConditionError("This condition isn't valid.")
    if "all" in node:
        return all(_evaluate(child, ctx, depth + 1) for child in node["all"])
    if "any" in node:
        return any(_evaluate(child, ctx, depth + 1) for child in node["any"])
    if "not" in node:
        return not _evaluate(node["not"], ctx, depth + 1)
    return compare(node, ctx)


def field_value(field_id: str, ctx: EvalContext) -> tuple[Any, str | None]:
    """The value of a field and its declared type (``None`` for ``expr:`` fields)."""
    if field_id.startswith("expr:"):
        return expr.evaluate(field_id[5:].strip(), ctx.roots), None
    spec = FIELDS.get(field_id)
    if spec is None:
        raise ConditionError(f"Unknown field “{field_id}”.")
    return expr.to_json(spec.loader(ctx)), spec.type


def compare(node: dict[str, Any], ctx: EvalContext) -> bool:
    op = node.get("op")
    if op not in ALL_OPERATORS:
        raise ConditionError(f"Unknown operator {op!r}.")
    actual, declared = field_value(str(node.get("field") or ""), ctx)
    if declared is not None and op not in OPERATORS[declared]:
        raise ConditionError(f"The operator {op} doesn't apply to this field.")
    value = expr.render_value(node.get("value"), ctx.roots)
    return apply(str(op), actual, value, declared, ctx)


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _fold(value: Any) -> str:
    return expr.to_text(value).casefold()


def _kind(actual: Any, declared: str | None) -> str:
    if declared is not None:
        return declared
    if isinstance(actual, bool):
        return "boolean"
    if expr.is_number(actual):
        return "number"
    if isinstance(actual, list):
        return "list"
    if isinstance(actual, dict):
        return "object"
    return "text"


def apply(op: str, actual: Any, value: Any, declared: str | None, ctx: EvalContext) -> bool:
    """One comparison of ``actual`` (a field's value) with ``value`` (already rendered)."""
    if op == "exists":
        return actual is not None
    if op == "not_exists":
        return actual is None
    if op == "empty":
        return _empty(actual)
    if op == "not_empty":
        return not _empty(actual)
    if op == "ne":
        return not apply("eq", actual, value, declared, ctx)
    if op == "not_contains":
        return not apply("contains", actual, value, declared, ctx)
    if op == "not_in_last":
        return not apply("in_last", actual, value, declared, ctx)
    if op == "in_last":
        moment = expr.parse_date(actual)
        seconds = parse_duration(value)
        if moment is None or seconds is None:
            return False
        return ctx.now - timedelta(seconds=seconds) <= moment <= ctx.now + timedelta(seconds=60)
    if actual is None:
        return False
    kind = _kind(actual, declared)
    if op == "matches":
        if not isinstance(value, str):
            return False
        if kind == "list":
            return any(glob_match(value, expr.to_text(item)) for item in actual[:1000])
        return glob_match(value, expr.to_text(actual))
    if op == "contains":
        needles = value if isinstance(value, list) else [value]
        if kind == "list":
            haystack = [_fold(item) for item in actual[:10000]]
            return any(_fold(needle) in haystack for needle in needles)
        text = _fold(actual)
        return any(_fold(needle) in text for needle in needles if needle is not None)
    if op == "starts_with":
        return _fold(actual).startswith(_fold(value))
    if op == "ends_with":
        return _fold(actual).endswith(_fold(value))
    if op == "eq":
        return _equal(kind, actual, value)
    if op == "between":
        if not (isinstance(value, list) and len(value) == 2):
            return False
        low, high = _order(kind, actual, value[0]), _order(kind, actual, value[1])
        return low is not None and high is not None and low >= 0 and high <= 0
    sign = _order(kind, actual, value)
    if sign is None:
        return False
    return {"gt": sign > 0, "lt": sign < 0, "gte": sign >= 0, "lte": sign <= 0}.get(op, False)


def _equal(kind: str, actual: Any, value: Any) -> bool:
    if kind in ("number", "duration", "bytes"):
        a, b = expr.to_number(actual), expr.to_number(value if kind != "duration" else _seconds(value))
        return a is not None and b is not None and a == b
    if kind == "boolean":
        return bool(actual) == expr.to_bool(value)
    if kind == "date":
        a_date, b_date = expr.parse_date(actual), expr.parse_date(value)
        return a_date is not None and b_date is not None and a_date == b_date
    if kind in ("list", "object"):
        return bool(expr.to_json(actual) == expr.to_json(value))
    return _fold(actual) == _fold(value)


def _seconds(value: Any) -> Any:
    seconds = parse_duration(value)
    return value if seconds is None else seconds


class _Incomparable(Exception):
    pass


def _order(kind: str, actual: Any, value: Any) -> int | None:
    """-1, 0 or 1, or ``None`` when the two can't be ordered (then every ordering comparison is false)."""
    try:
        return _order_or_raise(kind, actual, value)
    except _Incomparable:
        return None


def _order_or_raise(kind: str, actual: Any, value: Any) -> int:
    if kind in ("number", "duration", "bytes"):
        a = expr.to_number(actual)
        b = expr.to_number(_seconds(value) if kind == "duration" else value)
        if a is None or b is None:
            raise _Incomparable
        return (a > b) - (a < b)
    if kind == "date" or (kind == "text" and expr.parse_date(actual) and expr.parse_date(value)
                          and isinstance(actual, str) and len(actual) >= 10):  # fmt: skip
        a_date, b_date = expr.parse_date(actual), expr.parse_date(value)
        if a_date is None or b_date is None:
            raise _Incomparable
        return (a_date > b_date) - (a_date < b_date)
    if kind in ("text", "enum"):
        if value is None:
            raise _Incomparable
        if expr.is_number(value) or expr.is_number(actual):
            a_number, b_number = expr.to_number(actual), expr.to_number(value)
            if a_number is None or b_number is None:
                raise _Incomparable
            return (a_number > b_number) - (a_number < b_number)
        a_text, b_text = _fold(actual), _fold(value)
        return (a_text > b_text) - (a_text < b_text)
    raise _Incomparable
