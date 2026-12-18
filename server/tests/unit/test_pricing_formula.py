"""Own pricing formulas (Phase 43, §58.27): what can be written, what is refused and how, and that nothing written there
does anything but calculate."""

from __future__ import annotations

import ast
import math
import random
import string
from pathlib import Path

import pytest

from sonara.services.storage import formula
from sonara.services.storage.formula import FormulaError, check, evaluate

USED = {
    "stored_gb": 1500.0,
    "download_gb": 2000.0,
    "upload_gb": 10.0,
    "write_requests": 5000.0,
    "days": 30.0,
    "prices": 12.5,
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1 + 2 * 3", 7),
        ("(1 + 2) * 3", 9),
        ("10 - 4 - 3", 3),  # from the left
        ("24 / 4 / 2", 3),
        ("2 - -3", 5),
        ("-(2 - 5)", 3),
        (".5 + 1e2", 100.5),
        ("max(1, 5, 3) + min(4, 2)", 7),
        ("max(6.99, stored_gb * 0.00699)", 10.485),
        ("max(0, download_gb - stored_gb) * 0.01", 5),
        ("prices * 1.19", 14.875),
        ("write_requests / 1000 * 0.005", 0.025),
        ("4.90", 4.9),
        ("stored_gb - download_gb", 0),  # a charge is never below 0
        ("list_requests", 0),  # not used at all
        ("5 / list_requests", 0),
    ],
)
def test_what_formulas_come_to(text: str, expected: float) -> None:
    assert evaluate(text, USED) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "Enter a formula."),
        ("   ", "Enter a formula."),
        ("1 +", "The formula ends too early."),
        ("(1 + 2", "Character 7: ) is missing."),
        ("1 2", "Character 3: 2 is in the wrong place."),
        ("2 ** 3", "Character 4: * is in the wrong place."),
        ("stored_gb ^ 2", "Character 11: ^ can't be used in a formula."),
        ("price * 2", "Character 1: price isn't known."),
        ("min", "Character 4: ( is missing."),
        ("max(1)", "Character 1: max needs at least two values"),
        ("stored_gb(2)", "Character 10: ( is in the wrong place."),
        ("1e13", "Character 1: the number is too large."),
        ("1e999", "Character 1: the number is too large."),
        ("10 / download_gb", "The formula divides by 0 when nothing was used."),
        ("1" + "+1" * 250, "Use at most 500 characters."),
        ("(" * 25 + "1" + ")" * 25, "At most 20 parentheses can be inside each other."),
        ("-" * 400 + "1", "At most 20 parentheses"),
    ],
)
def test_what_is_wrong_is_said(text: str, message: str) -> None:
    with pytest.raises(FormulaError) as error:
        check(text)
    assert str(error.value).startswith(message)


@pytest.mark.parametrize(
    "text",
    ["__import__('os')", "stored_gb.__class__", "lambda: 1", "[1][0]", "{1}", "a if b else c", "exec(1)", "1;2",
     "stored_gb = 1", "'x' * 10", "max.__self__", "print(1)", "\uff11+1", "9**9**9", "0x10", "1_000", "\x00"],
)  # fmt: skip
def test_nothing_but_the_language_is_read(text: str) -> None:
    with pytest.raises(FormulaError):
        check(text)


def test_never_by_python_itself() -> None:
    tree = ast.parse(Path(formula.__file__).read_text(encoding="utf-8"))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not names & {"eval", "exec", "compile", "getattr", "globals", "__import__"}


def test_stays_finite() -> None:
    text = " * ".join(["1e12"] * 40)
    assert evaluate(text, {}) == formula.LIMIT
    assert evaluate("stored_gb - stored_gb", {"stored_gb": math.inf}) == 0
    assert evaluate("stored_gb + 1", {"stored_gb": math.nan}) == 1


def test_any_text_gives_a_number_or_a_sentence() -> None:
    rng = random.Random(43)
    pieces = [
        *formula.VARIABLES,
        *formula.FUNCTIONS,
        *"+-*/(),",
        "1",
        "0",
        "2.5",
        "1e12",
        ".",
        " ",
        "e",
        "é",
        "__",
    ]
    for n in range(6000):
        if n % 2:
            text = " ".join(rng.choice(pieces) for _ in range(rng.randint(0, 30)))
        else:
            text = "".join(rng.choice(string.printable) for _ in range(rng.randint(0, 60)))
        values = {name: rng.choice([0.0, 1.0, 1e-9, 1e17, 1234.5]) for name in formula.VARIABLES}
        result, said = 0.0, ""
        try:
            result = evaluate(text, values)
        except FormulaError as error:
            said = str(error)
        assert not said or (said.endswith(".") and len(said) < 300)
        assert math.isfinite(result) and 0 <= result <= formula.LIMIT


def test_well_formed_formulas_agree_with_python() -> None:
    """Random formulas built from a tree, compared with Python's own arithmetic on the same numbers."""
    rng = random.Random(7)

    def build(depth: int) -> tuple[str, float]:
        if depth == 0 or rng.random() < 0.25:
            if rng.random() < 0.5:
                name = rng.choice(["stored_gb", "download_gb", "prices"])
                return name, USED[name]
            number = round(rng.uniform(0, 50), 3)
            return str(number), number
        kind = rng.choice(["+", "-", "*", "/", "min", "max", "negative"])
        a, x = build(depth - 1)
        if kind == "negative":
            return f"-({a})", -x
        b, y = build(depth - 1)
        if kind in ("min", "max"):
            return f"{kind}({a}, {b})", min(x, y) if kind == "min" else max(x, y)
        if kind == "/":
            return f"({a}) / ({b})", x / y if y else 0.0
        return f"({a}) {kind} ({b})", {"+": x + y, "-": x - y, "*": x * y}[kind]

    compared = 0
    for _ in range(400):
        text, expected = build(4)
        if len(text) > formula.MAX_LENGTH:
            continue
        compared += 1
        assert evaluate(text, USED) == pytest.approx(max(0.0, expected), rel=1e-9, abs=1e-9)
    assert compared > 200
