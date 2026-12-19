"""Small SQL helpers."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterable
from typing import Any

from sqlalchemy import ColumnElement, Dialect, TypeDecorator, Uuid, any_, bindparam
from sqlalchemy.dialects.postgresql import ARRAY

# Above this many values, ``= ANY(array)`` with one array parameter beats ``IN (...)`` with one parameter per
# value: the driver doesn't have to parse a statement with thousands of placeholders.
_ARRAY_THRESHOLD = 200


def uuid_array(values: Iterable[Any]) -> str:
    """Ids as PostgreSQL writes an array of them, for ``CAST(:ids AS uuid[])``. The driver looks at each id of a list on its
    own, and takes eight times as long."""

    def other(value: Any) -> str:
        return "NULL" if value is None else str(uuid.UUID(str(value)))

    return "{" + ",".join([v.hex if isinstance(v, uuid.UUID) else other(v) for v in values]) + "}"


class _Ids(TypeDecorator[Any]):
    """An array of ids that :func:`uuid_array` writes."""

    impl = ARRAY(Uuid())
    cache_ok = True

    def bind_processor(self, dialect: Dialect) -> Callable[[Any], str]:
        return uuid_array


def in_values(column: Any, values: Collection[Any]) -> ColumnElement[bool]:
    """``column IN values``, sent as a single array parameter for long lists."""
    if len(values) <= _ARRAY_THRESHOLD:
        return column.in_(list(values))  # type: ignore[no-any-return]
    kind: Any = _Ids() if isinstance(column.type, Uuid) else ARRAY(column.type)
    return column == any_(bindparam(None, list(values), type_=kind))  # type: ignore[no-any-return]
