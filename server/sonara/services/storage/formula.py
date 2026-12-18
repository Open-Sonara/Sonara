"""Own pricing formulas (Phase 43, spec §58.27): what a provider charges for a billing period, for prices the fields of a
profile can't say::

    max(6.99, stored_gb * 0.00699) + max(0, download_gb - stored_gb) * 0.01

A small language of its own with nothing else in it: numbers, the variables of :data:`VARIABLES`, ``+ - * /``,
parentheses, ``min`` and ``max``. Text is split into tokens, read into a tree and the tree is calculated here; no part of
it ever reaches Python (no ``eval``), there are no names but the list's and no powers. Every value stays finite
(:data:`LIMIT`), dividing by 0 gives 0 (a formula that does so before anything was used is refused when it's saved), and
the result is at least 0.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

MAX_LENGTH = 500
MAX_DEPTH = 20  # parentheses, min/max and signs inside each other
MAX_NUMBER = 1e12
LIMIT = 1e18

# What a formula may use: always what the billing period came to so far, over the provider's locations.
VARIABLES: dict[str, str] = {
    "stored_gb": "GB-months stored (a GB stored for the whole billing period is 1)",
    "download_gb": "GB downloaded",
    "upload_gb": "GB uploaded",
    "write_requests": "Write requests (PUT, COPY, POST)",
    "list_requests": "List requests",
    "read_requests": "Read requests (GET, HEAD)",
    "restore_requests": "Archive restore requests",
    "gateway_requests": "Requests a gateway answered",
    "days": "Days in the billing period",
    "prices": "What the other prices of the profile come to",
}
FUNCTIONS: dict[str, str] = {"min": "The smallest of its values", "max": "The largest of its values"}

_TOKEN = re.compile(
    r"(?P<number>(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<sign>[-+*/(),])"
)
_SPACE = re.compile(r"[ \t\r\n]+")

# ("number", value) | ("variable", name) | ("negative", node) | ("+-*/", a, b) | ("min" | "max", [nodes])
_Node = tuple[Any, ...]
_Token = tuple[str, str, int]  # kind, text, position (from 1)

__all__ = ["FUNCTIONS", "MAX_LENGTH", "VARIABLES", "FormulaError", "check", "evaluate"]


class FormulaError(ValueError):
    """What is wrong with a formula, as a sentence for the person who wrote it."""


def _tokens(text: str) -> list[_Token]:
    out: list[_Token] = []
    at = 0
    while at < len(text):
        if space := _SPACE.match(text, at):
            at = space.end()
            continue
        match = _TOKEN.match(text, at)
        if match is None:
            shown = text[at] if text[at].isprintable() else "a character"
            raise FormulaError(f"Character {at + 1}: {shown} can't be used in a formula.")
        out.append((str(match.lastgroup), match.group(), at + 1))
        at = match.end()
    return out


class _Reader:
    """Recursive descent: sum := product (+|- product)*, product := value (*|/ value)*."""

    def __init__(self, tokens: list[_Token], length: int) -> None:
        self.tokens, self.at, self.end, self.depth = tokens, 0, length + 1, 0

    def peek(self) -> str:
        return self.tokens[self.at][1] if self.at < len(self.tokens) else ""

    def take(self) -> _Token:
        if self.at >= len(self.tokens):
            raise FormulaError("The formula ends too early.")
        self.at += 1
        return self.tokens[self.at - 1]

    def expect(self, sign: str) -> None:
        position = self.tokens[self.at][2] if self.at < len(self.tokens) else self.end
        if self.peek() != sign:
            raise FormulaError(f"Character {position}: {sign} is missing.")
        self.at += 1

    def sum(self) -> _Node:
        node = self.product()
        while self.peek() in ("+", "-"):
            node = (self.take()[1], node, self.product())
        return node

    def product(self) -> _Node:
        node = self.value()
        while self.peek() in ("*", "/"):
            node = (self.take()[1], node, self.value())
        return node

    def value(self) -> _Node:
        kind, text, position = self.take()
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FormulaError(f"At most {MAX_DEPTH} parentheses can be inside each other.")
        try:
            if kind == "number":
                number = float(text)
                if not math.isfinite(number) or number > MAX_NUMBER:
                    raise FormulaError(f"Character {position}: the number is too large.")
                return ("number", number)
            if kind == "name":
                return self.name(text, position)
            if text == "(":
                node = self.sum()
                self.expect(")")
                return node
            if text in ("-", "+"):
                node = self.value()
                return ("negative", node) if text == "-" else node
        finally:
            self.depth -= 1
        raise FormulaError(f"Character {position}: {text} is in the wrong place.")

    def name(self, text: str, position: int) -> _Node:
        if text in FUNCTIONS:
            self.expect("(")
            values = [self.sum()]
            while self.peek() == ",":
                self.take()
                values.append(self.sum())
            self.expect(")")
            if len(values) < 2:
                raise FormulaError(
                    f"Character {position}: {text} needs at least two values, with a comma between."
                )
            return (text, tuple(values))
        if text in VARIABLES:
            return ("variable", text)
        raise FormulaError(
            f"Character {position}: {text[:40]} isn't known. Use {', '.join(VARIABLES)}, min or max."
        )


@lru_cache(maxsize=256)
def _parse(text: str) -> _Node:
    if len(text) > MAX_LENGTH:
        raise FormulaError(f"Use at most {MAX_LENGTH} characters.")
    tokens = _tokens(text)
    if not tokens:
        raise FormulaError("Enter a formula.")
    reader = _Reader(tokens, len(text))
    node = reader.sum()
    if reader.at < len(tokens):
        _, rest, position = tokens[reader.at]
        raise FormulaError(f"Character {position}: {rest[:40]} is in the wrong place.")
    return node


def _bounded(value: float) -> float:
    if value != value:  # no step below gives NaN from finite values; a wrong input could
        return 0.0
    return max(-LIMIT, min(LIMIT, value))


def _calculate(node: _Node, values: Mapping[str, float], strict: bool) -> float:
    match node[0]:
        case "number":
            return float(node[1])
        case "variable":
            return _bounded(float(values.get(node[1]) or 0.0))
        case "negative":
            return -_calculate(node[1], values, strict)
        case "min" | "max":
            results = [_calculate(n, values, strict) for n in node[1]]
            return min(results) if node[0] == "min" else max(results)
    a, b = _calculate(node[1], values, strict), _calculate(node[2], values, strict)
    match node[0]:
        case "+":
            return _bounded(a + b)
        case "-":
            return _bounded(a - b)
        case "*":
            return _bounded(a * b)
    if b == 0:
        if strict:
            raise FormulaError(
                "The formula divides by 0 when nothing was used. Use max(…, 1) for what it divides by."
            )
        return 0.0
    return _bounded(a / b)


def evaluate(text: str, values: Mapping[str, float]) -> float:
    """The charge a formula gives, at least 0. Raises :class:`FormulaError` only for text that isn't a formula."""
    return max(0.0, _calculate(_parse(text), values, strict=False))


def check(text: str) -> str:
    """The formula as it's stored. Raises :class:`FormulaError` with what is wrong."""
    text = text.strip()
    _calculate(_parse(text), {"days": 30.0}, strict=True)
    return text
