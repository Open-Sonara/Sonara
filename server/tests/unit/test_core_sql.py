"""Long lists of ids in a statement: how they are written for PostgreSQL."""

from __future__ import annotations

import uuid

from sqlalchemy.dialects import postgresql

from sonara.core.sql import in_values, uuid_array
from sonara.models import Track

ONE, TWO = uuid.UUID("01a28c45-bf31-70ca-aa8a-0a51667579b2"), uuid.UUID(int=7)


def test_ids_as_an_array() -> None:
    assert uuid_array([ONE, TWO]) == "{01a28c45bf3170caaa8a0a51667579b2,00000000000000000000000000000007}"
    assert uuid_array([str(ONE), None]) == "{01a28c45-bf31-70ca-aa8a-0a51667579b2,NULL}"
    assert uuid_array([]) == "{}"


def test_only_ids_get_in() -> None:
    for bad in ("x", "{}", f"{ONE},{TWO}", 5):
        try:
            uuid_array([bad])
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} was taken for an id")


def test_long_lists_are_one_parameter() -> None:
    short, long = [uuid.uuid4() for _ in range(3)], [uuid.uuid4() for _ in range(300)]
    dialect = postgresql.psycopg.dialect()  # type: ignore[attr-defined]
    few = in_values(Track.id, short).compile(dialect=dialect)
    many = in_values(Track.id, long).compile(dialect=dialect)
    assert " IN " in str(few) and "ANY" not in str(few)
    assert "= ANY (" in str(many) and "::UUID[]" in str(many) and len(many.params) == 1
    names = in_values(Track.title, [str(n) for n in range(300)]).compile(dialect=dialect)
    assert "= ANY (" in str(names) and len(names.params) == 1
