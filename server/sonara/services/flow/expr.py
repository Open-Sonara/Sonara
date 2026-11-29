"""The Flow expression language: a small, restricted language of our own (never ``eval``, Jinja or ``ast``).

A hand-written tokenizer and recursive-descent parser turn the text into a tree of :class:`Node` objects, and an
evaluator walks that tree over plain JSON values. Nothing in here can reach Python objects: values are only
``None``, booleans, numbers, strings, lists, dicts and :class:`LazyMapping` (values that load on first access,
like ``trigger.track``). Attribute access is a dictionary lookup, never ``getattr``.

Grammar (lowest precedence first)::

    expr     := or
    or       := and ("or" and)*
    and      := not ("and" not)*
    not      := "not" not | compare
    compare  := sum (("==" | "!=" | "<" | "<=" | ">" | ">=") sum)?
    sum      := product (("+" | "-") product)*
    product  := unary (("*" | "/" | "%") unary)*
    unary    := filtered
    filtered := "-"* postfix ("|" NAME ("(" [expr ("," expr)*] ")")?)*
    postfix  := primary ("." NAME | "[" expr "]")*
    primary  := NUMBER | STRING | "true" | "false" | "null" | NAME | "(" expr ")" | "[" [expr ("," expr)*] "]"

A filter applies to the value just before it: ``a + b | round`` rounds ``b``; write ``(a + b) | round``.

Limits that keep hostile input harmless: 1,000 characters per expression, brackets nested at most 32 deep, a parse
tree at most 100 levels deep,
10,000 evaluation steps per evaluation (filters over lists count each element), text results of at most
100,000 characters, lists of at most 10,000 items and integers within ±2^53 (larger ones become floats; infinite
results are errors). Names starting with ``_`` are refused. Missing paths evaluate to ``null`` and never raise.

Templates: ``{{ expr }}`` inside text. A value that is exactly one ``{{ expr }}`` (surrounding spaces allowed) is
*typed*: it evaluates to the expression's value (a list stays a list); otherwise each expression is rendered into
the text (``null`` renders as empty text).
"""

from __future__ import annotations

import json
import math
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

MAX_EXPRESSION = 1000
MAX_STEPS = 10_000
MAX_DEPTH = 100
MAX_VALUE_DEPTH = 64  # nesting of lists and objects in values
MAX_NESTING = 32  # brackets, parentheses and filter arguments inside each other
MAX_TEXT = 100_000
MAX_LIST = 10_000
MAX_INT = 2**53
MAX_EXPRESSIONS_PER_TEMPLATE = 200


class ExprError(Exception):
    """An expression that can't be parsed or evaluated. ``position`` is a 0-based offset in the expression."""

    def __init__(self, message: str, position: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.position = position


class ExprSyntaxError(ExprError):
    pass


class LazyMapping(ABC):
    """A mapping whose values are computed on access (entities, node outputs, system values)."""

    @abstractmethod
    def get(self, key: str) -> Any: ...

    def keys(self) -> list[str]:
        return []

    def materialize(self) -> dict[str, Any]:
        return {key: self.get(key) for key in self.keys()}


# --- tokens ----------------------------------------------------------------------------------------------------

_KEYWORDS = {"and", "or", "not", "true", "false", "null"}
_TWO = ("==", "!=", "<=", ">=")
_ONE = "<>+-*/%()[].,|"
_NAME_START = re.compile(r"[A-Za-z_]")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER = re.compile(r"\d+(\.\d+)?([eE][+-]?\d+)?")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "/": "/"}


@dataclass(frozen=True, slots=True)
class Token:
    kind: str  # num, str, name, kw, op, end
    value: Any
    pos: int


def tokenize(text: str) -> list[Token]:
    if len(text) > MAX_EXPRESSION:
        raise ExprSyntaxError(f"An expression can be at most {MAX_EXPRESSION} characters.", MAX_EXPRESSION)
    tokens: list[Token] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch in "'\"":
            start = i
            value, i = _string(text, i)
            tokens.append(Token("str", value, start))
            continue
        if ch.isdigit():
            match = _NUMBER.match(text, i)
            assert match is not None
            raw = match.group(0)
            if len(raw) > 40:
                raise ExprSyntaxError("This number is too long.", i)
            number: int | float = float(raw) if any(c in raw for c in ".eE") else int(raw)
            if isinstance(number, float) and not math.isfinite(number):
                raise ExprSyntaxError("This number is too large.", i)
            tokens.append(Token("num", _clamp_number(number), i))
            i = match.end()
            continue
        if _NAME_START.match(ch):
            match = _NAME.match(text, i)
            assert match is not None
            word = match.group(0)
            tokens.append(Token("kw" if word in _KEYWORDS else "name", word, i))
            i = match.end()
            continue
        if text.startswith(_TWO, i):
            tokens.append(Token("op", text[i : i + 2], i))
            i += 2
            continue
        if ch in _ONE:
            tokens.append(Token("op", ch, i))
            i += 1
            continue
        raise ExprSyntaxError(f"Unexpected character {ch!r}.", i)
    tokens.append(Token("end", None, n))
    return tokens


def _string(text: str, start: int) -> tuple[str, int]:
    quote = text[start]
    out: list[str] = []
    i = start + 1
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            if i + 1 >= len(text):
                break
            nxt = text[i + 1]
            if nxt not in _ESCAPES:
                raise ExprSyntaxError(f"Unknown escape \\{nxt}.", i)
            out.append(_ESCAPES[nxt])
            i += 2
            continue
        if ch == quote:
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    raise ExprSyntaxError("This text is missing its closing quote.", start)


# --- parse tree ------------------------------------------------------------------------------------------------


class Node:
    """A parse tree node: ``kind`` plus its arguments; ``depth`` is the height of the subtree."""

    __slots__ = ("args", "depth", "kind")
    kind: str
    args: tuple[Any, ...]
    depth: int

    def __init__(self, kind: str, *args: Any) -> None:
        self.kind = kind
        self.args = args
        children = [a for a in args if isinstance(a, Node)]
        for a in args:
            if isinstance(a, list):
                children.extend(x for x in a if isinstance(x, Node))
        self.depth = 1 + max((c.depth for c in children), default=0)
        if self.depth > MAX_DEPTH:
            raise ExprSyntaxError("This expression is nested too deeply.")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Node({self.kind!r}, {', '.join(map(repr, self.args))})"


# name -> (minimum, maximum) number of arguments
FILTERS: dict[str, tuple[int, int]] = {
    "lower": (0, 0), "upper": (0, 0), "trim": (0, 0), "length": (0, 0), "default": (1, 1), "join": (0, 1),
    "first": (0, 0), "last": (0, 0), "round": (0, 1), "truncate": (1, 1), "date": (0, 1), "number": (0, 0),
    "text": (0, 0), "bool": (0, 0), "unique": (0, 0), "sort": (0, 1), "split": (0, 1), "replace": (2, 2),
    "sum": (0, 0), "abs": (0, 0),
}  # fmt: skip
_COMPARE = ("==", "!=", "<", "<=", ">", ">=")


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens = tokenize(text)
        self.i = 0
        self.nesting = 0

    @property
    def tok(self) -> Token:
        return self.tokens[self.i]

    def take(self) -> Token:
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def accept(self, kind: str, value: Any = None) -> Token | None:
        tok = self.tok
        if tok.kind == kind and (value is None or tok.value == value):
            self.i += 1
            return tok
        return None

    def expect(self, kind: str, value: str, what: str) -> Token:
        tok = self.accept(kind, value)
        if tok is None:
            raise ExprSyntaxError(f"Expected {what}.", self.tok.pos)
        return tok

    def parse(self) -> Node:
        if self.tok.kind == "end":
            raise ExprSyntaxError("The expression is empty.", 0)
        node = self.expr()
        if self.tok.kind != "end":
            raise ExprSyntaxError(f"Unexpected {_describe(self.tok)}.", self.tok.pos)
        return node

    def expr(self) -> Node:
        return self.or_()

    def or_(self) -> Node:
        node = self.and_()
        while self.accept("kw", "or"):
            node = Node("or", node, self.and_())
        return node

    def and_(self) -> Node:
        node = self.not_()
        while self.accept("kw", "and"):
            node = Node("and", node, self.not_())
        return node

    def not_(self) -> Node:
        count = 0
        while self.accept("kw", "not"):
            count += 1
        node = self.compare()
        for _ in range(count):
            node = Node("not", node)
        return node

    def compare(self) -> Node:
        node = self.sum()
        if self.tok.kind == "op" and self.tok.value in _COMPARE:
            op = self.take().value
            node = Node("cmp", op, node, self.sum())
            if self.tok.kind == "op" and self.tok.value in _COMPARE:
                raise ExprSyntaxError("Comparisons can't be chained; join them with “and”.", self.tok.pos)
        return node

    def sum(self) -> Node:
        node = self.product()
        while self.tok.kind == "op" and self.tok.value in ("+", "-"):
            op = self.take().value
            node = Node("bin", op, node, self.product())
        return node

    def product(self) -> Node:
        node = self.unary()
        while self.tok.kind == "op" and self.tok.value in ("*", "/", "%"):
            op = self.take().value
            node = Node("bin", op, node, self.unary())
        return node

    def unary(self) -> Node:
        """Minus binds tighter than filters (``-3 | abs`` is 3), like Jinja."""
        count = 0
        while self.accept("op", "-"):
            count += 1
        node = self.postfix()
        for _ in range(count):
            node = Node("neg", node)
        return self.filters(node)

    def nest(self) -> None:
        self.nesting += 1
        if self.nesting > MAX_NESTING:
            raise ExprSyntaxError("This expression is nested too deeply.", self.tok.pos)

    def filters(self, node: Node) -> Node:
        while self.accept("op", "|"):
            tok = self.take()
            if tok.kind != "name" or tok.value not in FILTERS:
                raise ExprSyntaxError(
                    f"Unknown filter {tok.value!r}." if tok.kind == "name" else "Expected a filter name.",
                    tok.pos,
                )
            args: list[Node] = []
            if self.accept("op", "(") and not self.accept("op", ")"):
                self.nest()
                args.append(self.expr())
                while self.accept("op", ","):
                    args.append(self.expr())
                self.expect("op", ")", "“)” after the filter's arguments")
                self.nesting -= 1
            low, high = FILTERS[tok.value]
            if not low <= len(args) <= high:
                expected = str(low) if low == high else f"{low} to {high}"
                raise ExprSyntaxError(f"The filter {tok.value} takes {expected} argument(s).", tok.pos)
            node = Node("filter", node, tok.value, args)
        return node

    def postfix(self) -> Node:
        node = self.primary()
        while True:
            if self.accept("op", "."):
                tok = self.take()
                if tok.kind not in ("name", "kw"):
                    raise ExprSyntaxError("Expected a name after “.”.", tok.pos)
                _check_name(tok.value, tok.pos)
                node = Node("get", node, Node("lit", tok.value))
            elif self.accept("op", "["):
                start = self.tok.pos
                self.nest()
                key = self.expr()
                self.nesting -= 1
                if key.kind == "lit" and isinstance(key.args[0], str):
                    _check_name(key.args[0], start)
                self.expect("op", "]", "“]”")
                node = Node("get", node, key)
            else:
                return node

    def primary(self) -> Node:
        tok = self.take()
        if tok.kind in ("num", "str"):
            return Node("lit", tok.value)
        if tok.kind == "kw" and tok.value in ("true", "false", "null"):
            return Node("lit", {"true": True, "false": False, "null": None}[tok.value])
        if tok.kind == "name":
            _check_name(tok.value, tok.pos)
            return Node("root", tok.value)
        if tok.kind == "op" and tok.value == "(":
            self.nest()
            node = self.expr()
            self.expect("op", ")", "“)”")
            self.nesting -= 1
            return node
        if tok.kind == "op" and tok.value == "[":
            self.nest()
            items: list[Node] = []
            if not self.accept("op", "]"):
                items.append(self.expr())
                while self.accept("op", ","):
                    items.append(self.expr())
                self.expect("op", "]", "“]” to close the list")
            self.nesting -= 1
            return Node("list", items)
        raise ExprSyntaxError(f"Unexpected {_describe(tok)}.", tok.pos)


def _describe(tok: Token) -> str:
    if tok.kind == "end":
        return "end of expression"
    return f"“{tok.value}”"


def _check_name(name: str, pos: int) -> None:
    if name.startswith("_"):
        raise ExprSyntaxError("Names starting with “_” aren't allowed.", pos)


@lru_cache(maxsize=4096)
def parse(text: str) -> Node:
    """Parse one expression (the text between ``{{`` and ``}}``). Raises :class:`ExprSyntaxError`."""
    return _Parser(text).parse()


# --- values ----------------------------------------------------------------------------------------------------


def _clamp_number(value: int | float) -> int | float:
    if isinstance(value, int) and not isinstance(value, bool):
        return value if -MAX_INT <= value <= MAX_INT else float(value)
    if not math.isfinite(value):
        raise ExprError("A number is out of range.")
    return value


def is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def truthy(value: Any) -> bool:
    if isinstance(value, LazyMapping):
        return True
    return bool(value)


def to_text(value: Any, budget: Budget | None = None) -> str:
    """How a value reads in text: ``null`` is empty, lists are joined with ", ", objects are JSON."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    if isinstance(value, str):
        return value
    plain = to_json(value, budget)
    if isinstance(plain, list):
        text = ", ".join(to_text(item, budget) for item in plain)
    else:
        text = json.dumps(plain, ensure_ascii=False, separators=(",", ":"))
    return _cap_text(text)


def _cap_text(text: str) -> str:
    if len(text) > MAX_TEXT:
        raise ExprError(f"Text can be at most {MAX_TEXT} characters.")
    return text


class Budget:
    def __init__(self, limit: int = MAX_STEPS) -> None:
        self.left = limit

    def spend(self, n: int = 1) -> None:
        self.left -= n
        if self.left < 0:
            raise ExprError(f"The expression took more than {MAX_STEPS} steps.")


def to_json(value: Any, budget: Budget | None = None, depth: int = 0) -> Any:
    """A plain JSON value: lazy mappings are loaded, tuples become lists, anything else becomes text."""
    budget = budget or Budget()
    budget.spend()
    if depth > MAX_VALUE_DEPTH:
        raise ExprError(f"A value can be nested at most {MAX_VALUE_DEPTH} levels deep.")
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int | float):
        return _clamp_number(value)
    if isinstance(value, LazyMapping):
        value = value.materialize()
    if isinstance(value, Mapping):
        return {str(k): to_json(v, budget, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        if len(value) > MAX_LIST:
            raise ExprError(f"A list can have at most {MAX_LIST} items.")
        return [to_json(v, budget, depth + 1) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def get_path(value: Any, key: Any) -> Any:
    """``value[key]`` for JSON values; anything missing (or a name starting with ``_``) is ``None``."""
    if isinstance(key, str):
        if key.startswith("_"):
            return None
        if isinstance(value, LazyMapping):
            return value.get(key)
        if isinstance(value, Mapping):
            return value.get(key)
        return None
    if isinstance(key, int) and not isinstance(key, bool):
        if isinstance(value, list | tuple | str):
            if -len(value) <= key < len(value):
                return value[key]
            return None
        if isinstance(value, Mapping | LazyMapping):
            return get_path(value, str(key))
    if isinstance(key, float) and key.is_integer():
        return get_path(value, int(key))
    return None


def _equal(a: Any, b: Any, budget: Budget) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if is_number(a) and is_number(b):
        return bool(a == b)
    if isinstance(a, LazyMapping | Mapping | list | tuple) or isinstance(
        b, LazyMapping | Mapping | list | tuple
    ):
        return bool(to_json(a, budget) == to_json(b, budget))
    return bool(a == b)


def _compare(op: str, a: Any, b: Any, budget: Budget) -> bool:
    if op == "==":
        return _equal(a, b, budget)
    if op == "!=":
        return not _equal(a, b, budget)
    if not ((is_number(a) and is_number(b)) or (isinstance(a, str) and isinstance(b, str))):
        return False
    if op == "<":
        return bool(a < b)
    if op == "<=":
        return bool(a <= b)
    if op == ">":
        return bool(a > b)
    return bool(a >= b)


def arith(op: str, a: Any, b: Any, budget: Budget) -> Any:
    if op == "+":
        if is_number(a) and is_number(b):
            return _clamp_number(a + b)
        if isinstance(a, list | tuple) and isinstance(b, list | tuple):
            if len(a) + len(b) > MAX_LIST:
                raise ExprError(f"A list can have at most {MAX_LIST} items.")
            budget.spend(len(a) + len(b))
            return [*a, *b]
        if isinstance(a, str) or isinstance(b, str):
            return _cap_text(to_text(a, budget) + to_text(b, budget))
        return None
    if not (is_number(a) and is_number(b)):
        return None
    if op == "-":
        return _clamp_number(a - b)
    if op == "*":
        return _clamp_number(a * b)
    if b == 0:
        return None
    if op == "/":
        if isinstance(a, int) and isinstance(b, int) and a % b == 0:
            return _clamp_number(a // b)
        return _clamp_number(a / b)
    return _clamp_number(a % b)


# --- filters ---------------------------------------------------------------------------------------------------

_DATE_FORMAT = re.compile(r"(?:[^%]|%[aAbBdHIjmMpSyYzZ%])*")


def parse_date(value: Any) -> datetime | None:
    """An ISO 8601 text or a Unix time as an aware datetime (UTC when no zone is given)."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if is_number(value):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and 0 < len(value) <= 64:
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def format_date(value: Any, fmt: str | None = None) -> str | None:
    moment = parse_date(value)
    if moment is None:
        return None
    if not fmt:
        return moment.isoformat()
    if len(fmt) > 64 or not _DATE_FORMAT.fullmatch(fmt):
        raise ExprError("Date formats may use %Y %m %d %H %M %S %I %p %a %A %b %B %j %y %z %Z and %%.")
    try:
        return moment.strftime(fmt)
    except ValueError:
        return None


def to_number(value: Any) -> int | float | None:
    if is_number(value):
        return _clamp_number(value)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str) and len(value) <= 40:
        text = value.strip()
        try:
            return _clamp_number(int(text))
        except ValueError:
            pass
        try:
            number = float(text)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def to_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false", "0", "no", "off", "null")
    return truthy(value)


def _sort_key(item: Any, budget: Budget) -> tuple[int, Any]:
    if is_number(item):
        return (0, item)
    if isinstance(item, str):
        return (1, item.casefold())
    return (2, to_text(item, budget).casefold())


def _as_list(value: Any) -> list[Any] | None:
    if isinstance(value, list | tuple):
        return list(value)
    return None


def apply_filter(name: str, value: Any, args: list[Any], budget: Budget) -> Any:
    if name == "lower":
        return None if value is None else to_text(value, budget).lower()
    if name == "upper":
        return None if value is None else to_text(value, budget).upper()
    if name == "trim":
        return None if value is None else to_text(value, budget).strip()
    if name == "length":
        if isinstance(value, LazyMapping):
            return len(value.keys())
        return len(value) if isinstance(value, str | list | tuple | Mapping) else 0
    if name == "default":
        return args[0] if value is None or value == "" else value
    if name == "join":
        items = _as_list(value)
        if items is None:
            return None if value is None else to_text(value, budget)
        budget.spend(len(items))
        sep = to_text(args[0], budget) if args else ", "
        return _cap_text(sep.join(to_text(item, budget) for item in items))
    if name in ("first", "last"):
        if isinstance(value, list | tuple | str) and value:
            return value[0] if name == "first" else value[-1]
        return None
    if name == "round":
        number = to_number(value)
        if number is None:
            return None
        digits = to_number(args[0]) if args else 0
        digits = int(max(0, min(10, digits or 0)))
        return round(number) if digits == 0 else round(float(number), digits)
    if name == "truncate":
        if value is None:
            return None
        text = to_text(value, budget)
        limit = to_number(args[0])
        limit = int(max(0, min(MAX_TEXT, limit or 0)))
        return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"
    if name == "date":
        return format_date(value, to_text(args[0], budget) if args and args[0] is not None else None)
    if name == "number":
        return to_number(value)
    if name == "text":
        return to_text(value, budget)
    if name == "bool":
        return to_bool(value)
    if name == "unique":
        items = _as_list(value)
        if items is None:
            return value
        budget.spend(len(items))
        seen: set[str] = set()
        out = []
        for item in items:
            key = json.dumps(to_json(item, budget), sort_keys=True, default=str)
            if key not in seen:
                seen.add(key)
                out.append(item)
        return out
    if name == "sort":
        items = _as_list(value)
        if items is None:
            return value
        budget.spend(len(items) * max(1, int(math.log2(len(items) + 1))))
        if args:
            key = to_text(args[0], budget)
            return sorted(items, key=lambda item: _sort_key(get_path(item, key), budget))
        return sorted(items, key=lambda item: _sort_key(item, budget))
    if name == "split":
        if value is None:
            return None
        text = to_text(value, budget)
        sep = to_text(args[0], budget) if args else ","
        parts = text.split(sep) if sep else list(text)
        if len(parts) > MAX_LIST:
            raise ExprError(f"A list can have at most {MAX_LIST} items.")
        budget.spend(len(parts))
        return [part.strip() for part in parts]
    if name == "replace":
        if value is None:
            return None
        old, new = to_text(args[0], budget), to_text(args[1], budget)
        text = to_text(value, budget)
        if not old:
            return text
        if text.count(old) * max(len(new), 1) > MAX_TEXT:
            raise ExprError(f"Text can be at most {MAX_TEXT} characters.")
        return _cap_text(text.replace(old, new))
    if name == "sum":
        items = _as_list(value)
        if items is None:
            return None
        budget.spend(len(items))
        total: int | float = 0
        for item in items:
            number = to_number(item)
            if number is not None:
                total = _clamp_number(total + number)
        return total
    if name == "abs":
        number = to_number(value)
        return None if number is None else abs(number)
    raise ExprError(f"Unknown filter {name}.")  # pragma: no cover - the parser refuses unknown filters


# --- evaluation ------------------------------------------------------------------------------------------------

Roots = Mapping[str, Any] | LazyMapping | Callable[[str], Any]


def _root(roots: Roots, name: str) -> Any:
    if isinstance(roots, LazyMapping | Mapping):
        return roots.get(name)
    return roots(name)


def _eval(node: Node, roots: Roots, budget: Budget) -> Any:
    budget.spend()
    kind, args = node.kind, node.args
    if kind == "lit":
        return args[0]
    if kind == "root":
        return _root(roots, args[0])
    if kind == "get":
        base = _eval(args[0], roots, budget)
        if base is None:
            return None
        return get_path(base, _eval(args[1], roots, budget))
    if kind == "and":
        left = _eval(args[0], roots, budget)
        return _eval(args[1], roots, budget) if truthy(left) else left
    if kind == "or":
        left = _eval(args[0], roots, budget)
        return left if truthy(left) else _eval(args[1], roots, budget)
    if kind == "not":
        return not truthy(_eval(args[0], roots, budget))
    if kind == "cmp":
        return _compare(args[0], _eval(args[1], roots, budget), _eval(args[2], roots, budget), budget)
    if kind == "bin":
        return arith(args[0], _eval(args[1], roots, budget), _eval(args[2], roots, budget), budget)
    if kind == "neg":
        value = _eval(args[0], roots, budget)
        return _clamp_number(-value) if is_number(value) else None
    if kind == "filter":
        value = _eval(args[0], roots, budget)
        return apply_filter(args[1], value, [_eval(a, roots, budget) for a in args[2]], budget)
    if kind == "list":
        if len(args[0]) > MAX_LIST:
            raise ExprError(f"A list can have at most {MAX_LIST} items.")
        return [_eval(item, roots, budget) for item in args[0]]
    raise ExprError(f"Unknown expression part {kind}.")  # pragma: no cover


def evaluate(text: str, roots: Roots) -> Any:
    """Evaluate one expression to a plain JSON value."""
    budget = Budget()
    return to_json(_eval(parse(text), roots, budget), budget)


# --- templates -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Template:
    parts: tuple[str | tuple[str, int], ...]  # literal text, or (expression, offset of the expression)
    whole: bool  # exactly one expression and nothing else but spaces

    @property
    def expressions(self) -> list[tuple[str, int]]:
        return [part for part in self.parts if isinstance(part, tuple)]


def _scan(text: str) -> Iterator[tuple[int, int]]:
    """(start of ``{{``, end after ``}}``) for each expression; quotes inside expressions may contain ``}}``."""
    i = 0
    while True:
        start = text.find("{{", i)
        if start < 0:
            return
        j = start + 2
        quote: str | None = None
        while j < len(text):
            ch = text[j]
            if quote:
                if ch == "\\":
                    j += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in "'\"":
                quote = ch
            elif text.startswith("}}", j):
                break
            j += 1
        else:
            raise ExprSyntaxError("“{{” is missing its closing “}}”.", start)
        yield start, j + 2
        i = j + 2


@lru_cache(maxsize=4096)
def parse_template(text: str) -> Template:
    """Split a template into text and expressions, parsing every expression. Raises :class:`ExprSyntaxError`
    with the position in the whole template."""
    parts: list[str | tuple[str, int]] = []
    last = 0
    for count, (start, end) in enumerate(_scan(text), start=1):
        if count > MAX_EXPRESSIONS_PER_TEMPLATE:
            raise ExprSyntaxError(
                f"A value can hold at most {MAX_EXPRESSIONS_PER_TEMPLATE} expressions.", start
            )
        if start > last:
            parts.append(text[last:start])
        inner = text[start + 2 : end - 2]
        offset = start + 2
        try:
            parse(inner.strip())
        except ExprSyntaxError as exc:
            lead = len(inner) - len(inner.lstrip())
            raise ExprSyntaxError(exc.message, offset + lead + (exc.position or 0)) from None
        parts.append((inner.strip(), offset))
        last = end
    if last < len(text):
        parts.append(text[last:])
    expressions = [p for p in parts if isinstance(p, tuple)]
    whole = len(expressions) == 1 and all(isinstance(p, tuple) or not p.strip() for p in parts)
    return Template(tuple(parts), whole)


def has_expressions(text: str) -> bool:
    return "{{" in text


def render(text: str, roots: Roots, *, typed: bool = True) -> Any:
    """Render a template. With ``typed``, a whole-value expression keeps its type (missing: ``None``)."""
    if "{{" not in text:
        return text
    template = parse_template(text)
    budget = Budget()
    if typed and template.whole:
        expression = template.expressions[0][0]
        return to_json(_eval(parse(expression), roots, budget), budget)
    out: list[str] = []
    size = 0
    for part in template.parts:
        piece = to_text(_eval(parse(part[0]), roots, budget), budget) if isinstance(part, tuple) else part
        size += len(piece)
        if size > MAX_TEXT:
            raise ExprError(f"Text can be at most {MAX_TEXT} characters.")
        out.append(piece)
    return "".join(out)


def render_value(value: Any, roots: Roots, *, depth: int = 0) -> Any:
    """Render every string inside a JSON value (lists and objects of templates)."""
    if depth > 20:
        raise ExprError("This value is nested too deeply.")
    if isinstance(value, str):
        return render(value, roots)
    if isinstance(value, list):
        return [render_value(v, roots, depth=depth + 1) for v in value]
    if isinstance(value, dict):
        return {k: render_value(v, roots, depth=depth + 1) for k, v in value.items()}
    return value


def check_template(text: str) -> ExprSyntaxError | None:
    """The syntax error of a template, if any (for validation)."""
    try:
        parse_template(text)
    except ExprSyntaxError as exc:
        return exc
    return None


def references(text: str) -> set[tuple[str, str | None]]:
    """Static ``(root, first key)`` references of a template, e.g. ``("nodes", "n2")`` for ``{{nodes.n2.x}}``."""
    found: set[tuple[str, str | None]] = set()

    def walk(node: Node) -> None:
        if node.kind == "get" and node.args[0].kind == "root":
            key = node.args[1]
            found.add((node.args[0].args[0], key.args[0] if key.kind == "lit" and isinstance(key.args[0], str)
                       else None))  # fmt: skip
        elif node.kind == "root":
            found.add((node.args[0], None))
        for arg in node.args:
            if isinstance(arg, Node):
                walk(arg)
            elif isinstance(arg, list):
                for item in arg:
                    if isinstance(item, Node):
                        walk(item)

    try:
        template = parse_template(text)
    except ExprSyntaxError:
        return found
    for expression, _ in template.expressions:
        walk(parse(expression))
    return found


def parse_path(path: str) -> list[str | int]:
    """A path like ``a.b[0]["c d"]`` as keys, using the expression grammar (for ``transform.pick``)."""
    path = path.strip()
    if not path:
        return []
    node = parse(path)
    keys: list[str | int] = []
    while node.kind == "get":
        key = node.args[1]
        if key.kind != "lit" or not isinstance(key.args[0], str | int) or isinstance(key.args[0], bool):
            raise ExprSyntaxError("A path is names, numbers in [ ] and quoted keys only.")
        keys.append(key.args[0])
        node = node.args[0]
    if node.kind != "root":
        raise ExprSyntaxError("A path is names, numbers in [ ] and quoted keys only.")
    keys.append(node.args[0])
    return list(reversed(keys))
