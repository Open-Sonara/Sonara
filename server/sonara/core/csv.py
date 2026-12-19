"""Writing files people open in spreadsheets: cells that never run as formulas, and CSV, JSON and JSON Lines written row
by row, so that an export of a million rows needs no more memory than one of ten.

A spreadsheet takes a cell that starts with ``=``, ``+``, ``-`` or ``@`` for a formula, also after spaces and in the
full-width letters of East Asian keyboards. Track titles, names and messages can hold anything, so :func:`safe_cell` puts
an apostrophe before such text, which spreadsheets show as text. Numbers are passed as numbers and stay numbers.
:func:`plain_cell` takes that apostrophe away again when Sonara reads its own files.
"""

from __future__ import annotations

import csv
import json
import math
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

__all__ = [
    "csv_line",
    "csv_lines",
    "encoded",
    "json_array",
    "json_document",
    "json_lines",
    "plain_cell",
    "safe_cell",
]

_FORMULA = frozenset("=+-@\uff1d\uff0b\uff0d\uff20")
_STARTS = ("\t", "\r", "\n")
# what no text file should hold (tabs and line breaks may stay: the CSV writer quotes them)
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# JSON allows these inside text, but programs that split a file into lines break there
_LINE_ENDS = str.maketrans({"\u2028": "\\u2028", "\u2029": "\\u2029", "\x85": "\\u0085"})
CHUNK = 64 * 1024


def _runs(text: str) -> bool:
    """Whether a spreadsheet could take the text for a formula."""
    if text[:1].isalnum():  # (nearly every cell)
        return False
    if text.startswith(_STARTS):
        return True
    for c in text:
        if c in _FORMULA:
            return True
        if not (c.isspace() or unicodedata.category(c) == "Cf"):
            return False
    return False


def safe_cell(value: Any) -> str:
    """A CSV cell that a spreadsheet won't run as a formula. Numbers stay numbers (``-3.5``), ``None`` and numbers that
    aren't any (NaN) are empty, times are ISO 8601, lists and objects JSON; text that starts like a formula gets a
    leading apostrophe. A cell that went through here already stays as it is."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float | Decimal):
        return str(value) if math.isfinite(value) else ""
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Mapping | list | tuple):
        value = _dumps(value, sort_keys=True)
    text = _CONTROL.sub("", str(value))
    return f"'{text}" if _runs(text) else text


def plain_cell(text: str) -> str:
    """The text :func:`safe_cell` was given: without the apostrophe, when it's one of ours."""
    return text[1:] if text.startswith("'") and _runs(text[1:]) else text


class _Line:
    """Somewhere to write to that hands the line back: ``writerow`` returns what ``write`` does."""

    def write(self, line: str) -> str:
        return line


def csv_line(values: Iterable[Any]) -> str:
    """One protected CSV line."""
    line: Any = csv.writer(_Line(), lineterminator="\r\n").writerow([safe_cell(v) for v in values])
    return str(line)


def csv_lines(columns: Sequence[str], rows: Iterable[Mapping[str, Any] | Sequence[Any]]) -> Iterator[str]:
    """A CSV file line by line: the header, then each row (a mapping by column name, or the values in order)."""
    yield csv_line(columns)
    for row in rows:
        yield csv_line([row.get(c) for c in columns] if isinstance(row, Mapping) else row)


def _default(value: Any) -> Any:
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, set | frozenset):
        return sorted(value, key=str)
    return str(value)


def _known(value: Any) -> Any:
    """The same without numbers JSON has no word for."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {k: _known(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_known(v) for v in value]
    return value


# made once: ``json.dumps`` makes a new one for every row
_ENCODERS = {sort_keys: json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), default=_default, allow_nan=False,
                                         sort_keys=sort_keys) for sort_keys in (False, True)}  # fmt: skip


def _dumps(value: Any, *, sort_keys: bool = False) -> str:
    encoder = _ENCODERS[sort_keys]
    try:
        text = encoder.encode(value)
    except ValueError:  # NaN or infinity: not known
        text = encoder.encode(_known(value))
    if "\u2028" in text or "\u2029" in text or "\x85" in text:
        return text.translate(_LINE_ENDS)
    return text


def json_lines(rows: Iterable[Any]) -> Iterator[str]:
    """JSON Lines: one row as one line of JSON."""
    for row in rows:
        yield _dumps(row) + "\n"


def json_array(rows: Iterable[Any]) -> Iterator[str]:
    """A JSON array, row by row."""
    yield "["
    first = True
    for row in rows:
        yield _dumps(row) if first else "," + _dumps(row)
        first = False
    yield "]"


def json_document(head: Mapping[str, Any], key: str, rows: Iterable[Any]) -> Iterator[str]:
    """A JSON object with ``head``'s fields and then ``key``: the rows, written one by one."""
    yield "{" + "".join(f"{_dumps(k)}:{_dumps(v)}," for k, v in head.items() if k != key) + _dumps(key) + ":"
    yield from json_array(rows)
    yield "}"


def encoded(parts: Iterable[str], *, size: int = CHUNK) -> Iterator[bytes]:
    """The text as UTF-8 in pieces of about ``size`` bytes: thousands of small ones would slow a download down."""
    buffer: list[bytes] = []
    held = 0
    for part in parts:
        data = part.encode("utf-8", "replace")
        buffer.append(data)
        held += len(data)
        if held >= size:
            yield b"".join(buffer)
            buffer, held = [], 0
    if buffer:
        yield b"".join(buffer)
