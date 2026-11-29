"""Sonara Flow expressions: the grammar, filters, templates, limits, and hostile input."""

from __future__ import annotations

import random
import time
from typing import Any

import pytest

from sonara.services.flow import expr
from sonara.services.flow.context import RootScope, TriggerMapping
from sonara.services.flow.expr import ExprError, ExprSyntaxError, LazyMapping, evaluate, render

SCOPE: dict[str, Any] = {
    "trigger": {"track": {"title": "Midnight City", "artist": "M83", "genres": ["Synthpop", "Electronic"],
                          "duration": 243, "plays": 3}, "tags": ["b", "a", "b"], "empty": "", "n": None},
    "vars": {"count": 4, "ratio": 0.5, "name": "Gym", "flag": True, "nested": {"list": [{"k": 1}, {"k": 2}]}},
    "nodes": {"find": {"items": [3, 1, 2]}},
}  # fmt: skip


def ev(text: str, scope: Any = SCOPE) -> Any:
    return evaluate(text, scope)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("trigger.track.title", "Midnight City"),
        ("trigger.track.genres[0]", "Synthpop"),
        ("trigger.track.genres[-1]", "Electronic"),
        ('trigger["track"]["artist"]', "M83"),
        ("vars.nested.list[1].k", 2),
        ("vars.count + 1", 5),
        ("vars.count * vars.ratio", 2.0),
        ("10 / 4", 2.5),
        ("10 / 5", 2),
        ("7 % 3", 1),
        ("-vars.count", -4),
        ("(1 + 2) * 3", 9),
        ("1 + 2 * 3", 7),
        ("'a' + 'b'", "ab"),
        ("'n=' + vars.count", "n=4"),
        ("vars.count > 3 and vars.flag", True),
        ("vars.count < 3 or vars.name", "Gym"),
        ("not vars.flag", False),
        ("vars.count == 4.0", True),
        ("vars.flag == 1", False),  # booleans aren't numbers
        ("'b' > 'a'", True),
        ("vars.count > 'a'", False),  # incomparable is false, not an error
        ("trigger.missing.deep.path", None),
        ("trigger.n.x", None),
        ("null", None),
        ("[1, 2, 'x']", [1, 2, "x"]),
        ("[1] + [2]", [1, 2]),
        ("1 / 0", None),
        ("vars.name - 1", None),
    ],
)
def test_expressions(text: str, expected: Any) -> None:
    assert ev(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("trigger.track.title | lower", "midnight city"),
        ("trigger.track.title | upper", "MIDNIGHT CITY"),
        ("'  x  ' | trim", "x"),
        ("trigger.track.genres | length", 2),
        ("trigger.n | default('none')", "none"),
        ("trigger.empty | default('none')", "none"),
        ("trigger.track.genres | join(' / ')", "Synthpop / Electronic"),
        ("trigger.track.genres | first", "Synthpop"),
        ("trigger.track.genres | last", "Electronic"),
        ("2 * 1.4 | round", 2),  # a filter applies to the value just before it
        ("(2 * 1.4) | round", 3),
        ("2.5 | round", 2),
        ("trigger.track.title | truncate(8)", "Midnigh…"),
        ("'2026-03-04T05:06:07Z' | date('%Y/%m/%d %H:%M')", "2026/03/04 05:06"),
        ("'42' | number", 42),
        ("'4.5' | number", 4.5),
        ("'abc' | number", None),
        ("vars.count | text", "4"),
        ("'off' | bool", False),
        ("'yes' | bool", True),
        ("trigger.tags | unique", ["b", "a"]),
        ("nodes.find.items | sort", [1, 2, 3]),
        ("vars.nested.list | sort('k') | first", {"k": 1}),
        ("'a, b,c' | split(',')", ["a", "b", "c"]),
        ("'a-b' | replace('-', '+')", "a+b"),
        ("nodes.find.items | sum", 6),
        ("-3 | abs", 3),
    ],
)
def test_filters(text: str, expected: Any) -> None:
    assert ev(text) == expected


def test_templates_typed_and_text() -> None:
    assert render("{{ trigger.track.genres }}", SCOPE) == ["Synthpop", "Electronic"]
    assert render("  {{vars.count}} ", SCOPE) == 4
    assert render("{{ trigger.missing }}", SCOPE) is None
    assert (
        render("Imported {{track.title}} by {{track.artist}}.", RootScope(SCOPE))
        == "Imported Midnight City by M83."
    )
    assert render("x {{ trigger.missing }} y", SCOPE) == "x  y"
    assert render("{{ trigger.track.genres }} !", SCOPE) == "Synthpop, Electronic !"
    assert render("{{ vars.flag }}/{{ vars.nested.list[0] }}", SCOPE) == 'true/{"k":1}'
    assert render("no expressions", SCOPE) == "no expressions"
    assert render("{{ '}}' + 'x' }}", SCOPE) == "}}x"
    assert render("{{ vars.count }}", SCOPE, typed=False) == "4"


def test_aliases_resolve_to_trigger() -> None:
    roots = RootScope(
        {"trigger": TriggerMapping({"library": {"name": "Main"}, "playlist": {"name": "Gym"}}, None)}
    )
    assert render("{{library.name}} / {{playlist.name}}", roots) == "Main / Gym"
    assert render("{{ vars }}", roots) is None  # known roots never fall back


class Lazy(LazyMapping):
    def __init__(self) -> None:
        self.loaded: list[str] = []

    def get(self, key: str) -> Any:
        self.loaded.append(key)
        return {"title": "Lazy"} if key == "track" else None

    def keys(self) -> list[str]:
        return ["track"]


def test_lazy_mappings_load_on_access() -> None:
    lazy = Lazy()
    assert ev("t.track.title", {"t": lazy}) == "Lazy"
    assert lazy.loaded == ["track"]
    assert ev("t", {"t": lazy}) == {"track": {"title": "Lazy"}}


@pytest.mark.parametrize(
    ("text", "position"),
    [
        ("", 0),
        ("a +", 3),
        ("a..b", 2),
        ("(a", 2),
        ("a | nosuch", 4),
        ("a | join(1, 2)", 4),
        ("'unclosed", 0),
        ("a == b == c", 7),
        ("a $ b", 2),
        ("a.__class__", 2),
        ("_private", 0),
        ("a['__globals__']", 2),
        ("a.b._x", 4),
    ],
)
def test_syntax_errors_have_positions(text: str, position: int) -> None:
    with pytest.raises(ExprSyntaxError) as info:
        expr.parse(text)
    assert info.value.position == position


def test_template_errors_report_the_position_in_the_template() -> None:
    error = expr.check_template("Hello {{ a + }} there")
    assert error is not None and error.position == 12
    assert expr.check_template("Hello {{ a") is not None
    assert expr.check_template("fine {{ a }}") is None


def test_no_python_reachable() -> None:
    hostile = [
        "().__class__", "''.__class__.__mro__", "vars.__dict__", "trigger.track.title.upper",
        "trigger['track'].__init__", "eval('1')", "__import__('os')", "open('/etc/passwd')",
        "trigger.track.title.format", "[].append", "vars.count.real",
    ]  # fmt: skip
    for text in hostile:
        try:
            result = ev(text)
        except ExprError:
            continue
        assert result is None or isinstance(result, str | int | float | bool | list | dict)
        assert result in (None,), text


def test_limits() -> None:
    with pytest.raises(ExprSyntaxError):
        expr.parse("1" + " + 1" * 400)  # too long
    with pytest.raises(ExprSyntaxError):
        expr.parse("(" * 150 + "1" + ")" * 150)  # too deep
    with pytest.raises(ExprSyntaxError):
        expr.parse("- " * 200 + "1")  # each minus is a level of the tree
    with pytest.raises(ExprSyntaxError):
        expr.parse("not " * 150 + "1")
    with pytest.raises(ExprSyntaxError):
        expr.parse("[" * 40 + "]" * 40)
    with pytest.raises(ExprSyntaxError):
        expr.parse("a" + " | default(a" * 40 + ")" * 40)
    with pytest.raises(ExprSyntaxError):
        expr.parse("9" * 50)
    big = ev("9007199254740993 * 1000000")
    assert isinstance(big, float)
    with pytest.raises(ExprError):
        ev("1e300 * 1e300")
    long_text = {"t": "x" * 60_000}
    with pytest.raises(ExprError):
        ev("t + t", long_text)
    with pytest.raises(ExprError):
        ev("t | replace('x', 'yy')", long_text)
    many = {"items": list(range(9000))}
    with pytest.raises(ExprError):  # more than 10,000 steps
        ev("items | sort | unique | join(',')", many)
    with pytest.raises(ExprError):
        ev("items + items", many)
    with pytest.raises(ExprSyntaxError):
        expr.parse_template("{{a}}" * 201)


def test_random_input_never_hangs_or_escapes() -> None:
    alphabet = "ab_.[]()'\"|+-*/%<>=!,0123456789 {}andornotdefaultjoin__"
    rng = random.Random(1234)
    started = time.monotonic()
    for _ in range(3000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
        try:
            value = render("{{" + text + "}}", SCOPE)
        except ExprError:
            continue
        except RecursionError:  # pragma: no cover - would be a bug
            pytest.fail(f"recursion on {text!r}")
        assert value is None or isinstance(value, str | int | float | bool | list | dict)
    assert time.monotonic() - started < 20


def test_paths_for_pick() -> None:
    assert expr.parse_path('value.tracks[0]["the title"]') == ["value", "tracks", 0, "the title"]
    with pytest.raises(ExprSyntaxError):
        expr.parse_path("value.a + 1")


def test_references() -> None:
    refs = expr.references("{{ nodes.find.items }} and {{ vars.x | default(nodes['other'].y) }}")
    assert ("nodes", "find") in refs and ("nodes", "other") in refs and ("vars", "x") in refs
