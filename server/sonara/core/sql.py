"""Small SQL helpers."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sqlalchemy import ColumnElement, any_, bindparam
from sqlalchemy.dialects.postgresql import ARRAY

# Above this many values, ``= ANY(array)`` with one array parameter beats ``IN (...)`` with one parameter per
# value: the driver doesn't have to parse a statement with thousands of placeholders.
_ARRAY_THRESHOLD = 200


def in_values(column: Any, values: Collection[Any]) -> ColumnElement[bool]:
    """``column IN values``, sent as a single array parameter for long lists."""
    if len(values) <= _ARRAY_THRESHOLD:
        return column.in_(list(values))  # type: ignore[no-any-return]
    return column == any_(bindparam(None, list(values), type_=ARRAY(column.type)))  # type: ignore[no-any-return]
