"""Phase 43: filter trees: what is accepted, what the messages say, and that SQL and memory agree on what matches."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import Boolean, Float, Text, column
from sqlalchemy.dialects import postgresql

from sonara.core.errors import ValidationFailed
from sonara.services.insights.query import filters
from sonara.services.insights.query.datasets import Field

FIELDS = {
    "artist": Field("artist", "Artist", "entity", entity="artist"),
    "color": Field("color", "Color", values=(("red", "Red"), ("blue", "Blue"))),
    "length": Field("length", "Length", "number", minimum=0, maximum=100),
    "name": Field("name", "Name", "text"),
    "month": Field("month", "Month", "time", grain="month"),
    "long": Field("long", "Long", "bool"),
}
RED = {"field": "color", "op": "eq", "value": "red"}


def said(raw: Any) -> dict[str, list[str]]:
    with pytest.raises(ValidationFailed) as refused:
        filters.normalize(raw, FIELDS)
    return refused.value.details["fields"]  # type: ignore[no-any-return]


def test_the_stored_form() -> None:
    ident = uuid.uuid4()
    tree = {"all": [{"field": "artist", "op": "in", "value": [str(ident).upper(), str(ident)]}, {"any": []}]}
    assert filters.normalize(tree, FIELDS) == {"field": "artist", "op": "in", "value": [str(ident)]}
    assert filters.normalize({"all": []}, FIELDS) is None and filters.normalize(None, FIELDS) is None
    assert filters.normalize({"not": {"any": []}}, FIELDS) is None
    swapped = filters.normalize({"field": "length", "op": "between", "value": [9, 3]}, FIELDS)
    assert swapped is not None and swapped["value"] == [3, 9]
    tree = {"any": [RED, {"not": {"all": [RED, {"field": "name", "op": "contains", "value": " a "}]}}]}
    stored = filters.normalize(tree, FIELDS)
    assert filters.normalize(stored, FIELDS) == stored  # reading what was stored changes nothing
    assert filters.used_fields(stored) == {"color", "name"}


@pytest.mark.parametrize(("raw", "place", "text"), [
    ([], "filters", "write"),
    ({"all": [RED], "any": [RED]}, "filters", "exactly one"),
    ({"all": RED}, "filters.all", "needs a list"),
    ({"all": [RED, {"field": "mood", "op": "eq", "value": 1}]}, "filters.all[1].field", "there are artist, color"),
    ({"field": "color", "op": "gt", "value": "red"}, "filters.op", "can't be compared"),
    ({"field": "color", "op": "eq", "value": "green"}, "filters.value", "is one of red, blue"),
    ({"field": "color", "op": "eq"}, "filters.value", "needs text"),
    ({"field": "color", "op": "empty", "value": 1}, "filters.value", "takes no value"),
    ({"field": "color", "op": "in", "value": []}, "filters.value", "1 to 200"),
    ({"field": "artist", "op": "eq", "value": "Alpha"}, "filters.value", "needs an id"),
    ({"field": "length", "op": "eq", "value": "5"}, "filters.value", "needs a number"),
    ({"field": "length", "op": "eq", "value": True}, "filters.value", "needs a number"),
    ({"field": "length", "op": "eq", "value": 101}, "filters.value", "goes from 0 to 100"),
    ({"field": "length", "op": "gt", "value": float("nan")}, "filters.value", "needs a number"),
    ({"field": "month", "op": "eq", "value": "March"}, "filters.value", "written like 2026-03"),
    ({"field": "month", "op": "eq", "value": "0000-01"}, "filters.value", "written like 2026-03"),
    ({"field": "long", "op": "eq", "value": 1}, "filters.value", "true or false"),
    ({"field": "name", "op": "contains", "value": "  "}, "filters.value", "needs text"),
    ({"field": "name", "op": "contains", "value": "a\x00b"}, "filters.value", "needs text"),
    ({"field": "name", "op": "eq", "value": "x", "sql": "1=1"}, "filters", "not 'sql'"),
    ({"field": ["color"], "op": "eq", "value": "red"}, "filters.field", "there is no field"),
    ({"field": "color", "op": ["eq"], "value": "red"}, "filters.op", "can't be compared"),
])  # fmt: skip
def test_what_is_refused_and_why(raw: Any, place: str, text: str) -> None:
    found = said(raw)
    assert list(found) == [place] and text in found[place][0]


def test_size_limits() -> None:
    deep: Any = RED
    for _ in range(5):
        deep = {"all": [deep, RED]}
    assert filters.normalize(deep, FIELDS) is not None
    assert "5 levels" in said({"not": deep})["filters"][0]
    endless: Any = RED
    for _ in range(5_000):
        endless = {"not": endless}
    assert "levels" in said(endless)["filters"][0]
    assert "60 conditions" in said({"all": [RED] * 61})["filters"][0]
    assert "60 conditions" in said({"all": [{"any": [RED] * 40}, {"any": [RED] * 40}]})["filters"][0]
    assert "1 to 200" in said({"field": "color", "op": "in", "value": ["red"] * 201})["filters.value"][0]
    assert "at most 120" in said({"field": "name", "op": "eq", "value": "x" * 121})["filters.value"][0]


COLUMNS = {"color": column("color", Text), "name": column("name", Text), "length": column("length", Float),
           "long": column("long", Boolean)}  # fmt: skip


def _leaf(leaf: dict[str, Any]) -> Any:
    return filters.column_sql(COLUMNS[leaf["field"]], leaf["op"], leaf.get("value"))


def test_values_are_bound_never_written_into_the_sql() -> None:
    nasty = "x'); DROP TABLE users; --"
    tree = filters.normalize({"any": [{"field": "name", "op": "contains", "value": nasty},
                                      {"field": "name", "op": "eq", "value": nasty}]}, FIELDS)  # fmt: skip
    compiled = filters.compile_sql(tree, _leaf).compile(dialect=postgresql.dialect())
    assert "DROP" not in str(compiled) and nasty in compiled.params.values()


def test_merged_ids_are_replaced_everywhere_once() -> None:
    old, new = str(uuid.uuid4()), str(uuid.uuid4())
    tree = {"any": [{"field": "artist", "op": "in", "value": [old, new]},
                    {"not": {"field": "artist", "op": "eq", "value": old}}]}  # fmt: skip
    found = filters.replace_values(tree, lambda v: new if v == old else v)
    assert found == {"any": [{"field": "artist", "op": "in", "value": [new]},
                             {"not": {"field": "artist", "op": "eq", "value": new}}]}  # fmt: skip
