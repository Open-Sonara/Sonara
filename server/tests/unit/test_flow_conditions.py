"""Sonara Flow conditions: operators per type, globs, durations, the field catalogue, validation."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sonara.services.flow import conditions, fields
from sonara.services.flow.conditions import evaluate, glob_match, parse_duration, validate
from sonara.services.flow.context import EvalContext, RootScope

NOW = datetime(2026, 11, 30, 9, 30, tzinfo=UTC)  # a Monday


def ctx(trigger: dict[str, Any] | None = None, **roots: Any) -> EvalContext:
    data = {"trigger": trigger or {}, "vars": {}, **roots}
    return EvalContext(None, None, NOW, RootScope(data), None)


TRACK = {"track": {"id": "1", "title": "Midnight City", "artist": "M83", "album": "Hurry Up, We're Dreaming",
                   "genres": ["Synthpop", "Electronic"], "duration": 243}}  # fmt: skip


@pytest.mark.parametrize(
    ("cmp", "expected"),
    [
        ({"field": "track.title", "op": "eq", "value": "midnight city"}, True),
        ({"field": "track.title", "op": "ne", "value": "Other"}, True),
        ({"field": "track.title", "op": "contains", "value": "NIGHT"}, True),
        ({"field": "track.title", "op": "not_contains", "value": "day"}, True),
        ({"field": "track.title", "op": "starts_with", "value": "mid"}, True),
        ({"field": "track.title", "op": "ends_with", "value": "city"}, True),
        ({"field": "track.title", "op": "matches", "value": "mid*c?ty"}, True),
        ({"field": "track.title", "op": "matches", "value": "*day*"}, False),
        ({"field": "track.title", "op": "exists"}, True),
        ({"field": "track.title", "op": "not_empty"}, True),
        ({"field": "track.genre", "op": "contains", "value": "synthpop"}, True),
        ({"field": "track.genre", "op": "contains", "value": ["Rock", "Electronic"]}, True),
        ({"field": "track.genre", "op": "not_contains", "value": "Rock"}, True),
        ({"field": "track.genre", "op": "matches", "value": "elec*"}, True),
        ({"field": "track.duration", "op": "gt", "value": 200}, True),
        ({"field": "track.duration", "op": "between", "value": [240, 250]}, True),
        ({"field": "track.duration", "op": "lte", "value": "3m"}, False),  # durations accept 3m
        ({"field": "track.duration", "op": "eq", "value": "4m3s"}, True),
        ({"field": "track.album", "op": "contains", "value": "{{trigger.track.artist | lower}}"}, False),
        ({"field": "track.artist", "op": "eq", "value": "{{trigger.track.artist}}"}, True),
        ({"field": "system.day_of_week", "op": "eq", "value": "mon"}, True),
        ({"field": "system.time_of_day", "op": "between", "value": ["09:00", "10:00"]}, True),
        ({"field": "system.time_of_day", "op": "lt", "value": "09:00"}, False),
    ],
)
def test_catalogue_fields(cmp: dict[str, Any], expected: bool) -> None:
    assert evaluate(cmp, ctx(TRACK)) is expected


@pytest.mark.parametrize(
    ("value", "op", "operand", "expected"),
    [
        (5, "gt", 3, True),
        (5, "eq", "5", True),
        (True, "eq", "true", True),
        (None, "exists", None, False),
        (None, "not_exists", None, True),
        (None, "empty", None, True),
        ([], "empty", None, True),
        ("x", "eq", None, False),
        (None, "eq", "x", False),
        (None, "ne", "x", True),
        ("2026-11-29T09:30:00Z", "in_last", "1d", True),
        ("2026-11-20T09:30:00Z", "in_last", "7d", False),
        ("2026-11-20T09:30:00Z", "not_in_last", "7d", True),
        (None, "not_in_last", "7d", True),
        (None, "in_last", "7d", False),
        ("2026-11-20T09:30:00Z", "lt", "2026-11-21", True),
        ({"a": 1}, "eq", {"a": 1}, True),
        ("abc", "gt", 5, False),  # incomparable: false, never an error
    ],
)
def test_expression_fields(value: Any, op: str, operand: Any, expected: bool) -> None:
    cmp: dict[str, Any] = {"field": "expr:vars.v", "op": op}
    if operand is not None:
        cmp["value"] = operand
    assert evaluate(cmp, ctx(vars={"v": value})) is expected


def test_groups() -> None:
    tree = {"all": [
        {"field": "track.genre", "op": "contains", "value": "Electronic"},
        {"any": [{"field": "track.duration", "op": "gt", "value": 600},
                 {"not": {"field": "track.artist", "op": "eq", "value": "Someone"}}]},
    ]}  # fmt: skip
    assert evaluate(tree, ctx(TRACK)) is True
    assert evaluate({"any": []}, ctx()) is False
    assert evaluate({"all": []}, ctx()) is True
    assert evaluate(None, ctx()) is True


def test_overrides_make_track_fields_read_an_item() -> None:
    base = ctx(TRACK)
    item = {"id": "2", "title": "Other", "genres": ["Rock"]}
    assert evaluate(
        {"field": "track.title", "op": "eq", "value": "Other"}, base.derive(overrides={"track": item})
    )


def test_glob_is_literal_and_bounded() -> None:
    assert glob_match("a*b?c", "AxxxbYc")
    assert not glob_match("a*b?c", "axxxbc")
    assert glob_match("*", "")
    assert glob_match("[ab]", "[ab]")  # brackets are literal, not a class
    assert glob_match("a.c", "a.c") and not glob_match("a.c", "abc")
    assert glob_match("**a**", "xxa")
    started = time.monotonic()
    assert not glob_match("*a" * 100 + "b", "a" * 10_000)  # the classic regex blow-up
    assert time.monotonic() - started < 5


def test_durations() -> None:
    assert parse_duration(90) == 90
    assert parse_duration("90") == 90
    assert parse_duration("45m") == 2700
    assert parse_duration("1d12h") == 129600
    assert parse_duration("2w") == 1209600
    assert parse_duration("1 h 30 m") == 5400
    assert parse_duration("soon") is None
    assert parse_duration(-5) is None
    assert parse_duration("99999w") is None


def test_validation() -> None:
    assert validate({"field": "track.title", "op": "eq", "value": "x"}) == []
    assert validate(None)[0].message == "Add at least one condition."
    assert validate(None, allow_empty=True) == []
    problems = [p.message for p in validate({"field": "track.genre", "op": "gt", "value": 1})]
    assert problems == ["“Genre” can't use the operator gt."]
    assert "Unknown field" in validate({"field": "nope", "op": "eq", "value": 1})[0].message
    assert "Unknown operator" in validate({"field": "track.title", "op": "like", "value": 1})[0].message
    assert "Expression" in validate({"field": "expr:a +", "op": "eq", "value": 1})[0].message
    assert "two values" in validate({"field": "track.duration", "op": "between", "value": 3})[0].message
    assert "duration" in validate({"field": "expr:x", "op": "in_last", "value": "soon"})[0].message
    assert validate({"field": "track.title", "op": "exists"}) == []
    assert validate({"field": "track.title", "op": "eq"})[0].message == "Enter a value to compare with."
    deep: dict[str, Any] = {"field": "track.title", "op": "exists"}
    for _ in range(12):
        deep = {"not": deep}
    assert "nested" in validate(deep)[0].message
    wide = {"all": [{"field": "track.title", "op": "exists"}] * 49 + [{"any": [{"field": "track.title", "op":
                                                                                 "exists"}] * 49}] * 1}  # fmt: skip
    assert validate(wide) == []
    too_many = {"all": [{"any": [{"field": "track.title", "op": "exists"}] * 50}] * 3}
    assert any("at most 100" in p.message for p in validate(too_many))
    paths = [p.path for p in validate({"all": [{"field": "track.title", "op": "eq", "value": "{{ a + }}"}]})]
    assert paths == ["all[0]"]


def test_field_registry_is_one_function() -> None:
    @fields.field("test.answer", "Answer", group="Test", type="number")
    def _answer(c: EvalContext) -> Any:
        return 42

    try:
        assert evaluate({"field": "test.answer", "op": "eq", "value": 42}, ctx())
        assert any(f["id"] == "test.answer" for f in fields.catalogue())
    finally:
        fields.FIELDS.pop("test.answer")
    with pytest.raises(ValueError, match="unknown field type"):
        fields.field("x", "X", group="G", type="nope")  # type: ignore[arg-type]


def test_invalid_trees_raise_condition_errors() -> None:
    with pytest.raises(conditions.ConditionError):
        evaluate({"field": "track.genre", "op": "gt", "value": 1}, ctx(TRACK))
    with pytest.raises(conditions.ConditionError):
        evaluate(["not", "a", "tree"], ctx())


def test_in_last_respects_now() -> None:
    recent = (NOW - timedelta(hours=1)).isoformat()
    assert evaluate({"field": "expr:vars.t", "op": "in_last", "value": "2h"}, ctx(vars={"t": recent}))
    assert not evaluate({"field": "expr:vars.t", "op": "in_last", "value": "30m"}, ctx(vars={"t": recent}))
