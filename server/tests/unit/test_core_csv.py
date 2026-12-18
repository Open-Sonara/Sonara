"""Files for spreadsheets (``core/csv.py``): no cell runs as a formula, numbers stay numbers, and rows are written one by
one."""

from __future__ import annotations

import csv
import io
import json
import random
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from sonara.core.csv import (
    csv_line,
    csv_lines,
    encoded,
    json_array,
    json_document,
    json_lines,
    plain_cell,
    safe_cell,
)

FORMULAS = [
    "=1+2",
    "+SUM(A1)",
    "-2+3",
    "@cmd",
    '=HYPERLINK("http://evil.example","x")',
    "  =1",
    "\u00a0=1",
    "\u3000=1",
    "\ufeff=1",
    "\u200b=1",
    "\t=1",
    "\tplain",
    "\rplain",
    "\nplain",
    "\uff1d1+1",
    "\uff0b1",
    "\uff0d1",
    "\uff20A1",
    "\x00=1",
    "\x1b=1",
    "-3.5",  # text: a number written as text can't be told from a formula
]


@pytest.mark.parametrize("text", FORMULAS)
def test_text_like_a_formula_is_protected_and_reads_back(text: str) -> None:
    cell = safe_cell(text)
    assert cell.startswith("'")
    assert plain_cell(cell) == "".join(c for c in text if c not in "\x00\x1b")


@pytest.mark.parametrize(
    ("value", "cell"),
    [
        (None, ""),
        (True, "true"),
        (False, "false"),
        (0, "0"),
        (-42, "-42"),
        (-14.2, "-14.2"),
        (Decimal("-0.0012"), "-0.0012"),
        (float("nan"), ""),
        (float("-inf"), ""),
        (date(2026, 12, 18), "2026-12-18"),
        (datetime(2026, 12, 18, 9, 5, tzinfo=UTC), "2026-12-18T09:05:00+00:00"),
        (uuid.UUID(int=7), "00000000-0000-0000-0000-000000000007"),
        ("", ""),
        ("'Til I Collapse", "'Til I Collapse"),
        ("'", "'"),
        ("Björk", "Björk"),
        ("a=b", "a=b"),
        ("1 - 2", "1 - 2"),
        ("bell\x07", "bell"),
        ({"b": -1, "a": "=x"}, '{"a":"=x","b":-1}'),
        (["=x", float("nan")], '["=x",null]'),
    ],
)
def test_everything_else_stays_as_it_is(value: Any, cell: str) -> None:
    assert safe_cell(value) == cell
    if isinstance(value, str) and "\x07" not in value:
        assert plain_cell(cell) == value


def test_any_text_reads_back_and_never_starts_a_formula() -> None:
    rng = random.Random(43)
    alphabet = "=+-@' \t\r\n\u00a0\u3000\ufeff\u200b\uff1dab1,\";"
    for _ in range(3000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randrange(8)))
        cell = safe_cell(text)
        assert safe_cell(cell) == cell  # protecting twice does nothing more
        assert plain_cell(cell) == (plain_cell(text) if cell == text else text)
        assert not cell.startswith(("\t", "\r", "\n"))
        assert not cell.lstrip(" \t\r\n\u00a0\u3000\ufeff\u200b").startswith(("=", "+", "-", "@", "\uff1d"))
        assert next(csv.reader(io.StringIO(csv_line([cell, "x"]), newline=""))) == [cell, "x"]


def test_a_csv_file_takes_mappings_and_lists() -> None:
    lines = list(
        csv_lines(["title", "plays"], [{"title": "=A", "plays": -1, "other": 1}, ["B", None], {"plays": 2}])
    )
    assert lines == ["title,plays\r\n", "'=A,-1\r\n", "B,\r\n", ",2\r\n"]


def _many(seen: list[int]) -> Iterator[dict[str, Any]]:
    for i in range(1000):
        seen.append(i)
        yield {"n": i, "name": "Zoë\u2028", "share": float("nan") if i == 1 else 0.5}


def test_json_is_written_row_by_row_and_parses() -> None:
    seen: list[int] = []
    parts = json_lines(_many(seen))
    first = next(parts)
    assert seen == [0]  # nothing is read ahead
    assert first.endswith("}\n") and len(first.splitlines()) == 1 and json.loads(first)["name"] == "Zoë\u2028"
    rest = [json.loads(line) for line in parts]
    assert len(rest) == 999 and rest[0]["share"] is None

    assert json.loads("".join(json_array([]))) == []
    document = "".join(
        json_document({"format": "x", "made": date(2026, 1, 2), "rows": "head"}, "rows", _many([]))
    )
    assert (
        list(json.loads(document)) == ["format", "made", "rows"] and len(json.loads(document)["rows"]) == 1000
    )
    assert json.loads("".join(json_document({}, "rows", [{"tags": {"b", "a"}, "cost": Decimal("1.5")}]))) == {
        "rows": [{"tags": ["a", "b"], "cost": 1.5}]
    }


def test_pieces_for_a_download() -> None:
    pieces = list(encoded(("ä" * 100 for _ in range(10)), size=500))
    assert [len(p) for p in pieces] == [600, 600, 600, 200]
    assert b"".join(pieces).decode() == "ä" * 1000
    assert list(encoded([])) == []
    assert list(encoded(["bad \ud800"])) == [b"bad ?"]
