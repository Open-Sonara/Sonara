"""Counting facts that are in memory: what the datasets of this package and of ``taste`` have in common. A fact can have
several values for one field (the genres of a song): it counts in a row for each, and a filter needs one of them."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from itertools import product
from typing import Any

from sonara.services.insights.query import filters
from sonara.services.insights.query.datasets import Plan

__all__ = ["grouped", "matching"]

Values = tuple[Any, ...]  # empty: not known
NONE_OF = ("ne", "not_in", "not_contains")  # true only when it is true of every value


def matches(node: dict[str, Any] | None, values_of: Callable[[str], Values]) -> bool:
    """``filters.matches`` for facts with several values."""
    if not node:
        return True
    if "not" in node:
        return not matches(node["not"], values_of)
    if "all" in node:
        return all(matches(child, values_of) for child in node["all"])
    if "any" in node:
        return any(matches(child, values_of) for child in node["any"])
    found = values_of(str(node["field"])) or (None,)
    test = all if node["op"] in NONE_OF else any
    return test(filters.matches(node, lambda _, v=value: v) for value in found)  # type: ignore[misc]


def matching[F](
    facts: Iterable[F], node: dict[str, Any] | None, values_of: Callable[[F, str], Values]
) -> list[F]:
    return [f for f in facts if matches(node, lambda field, f=f: values_of(f, field))]  # type: ignore[misc]


def grouped[F, S](
    facts: Iterable[F], plan: Plan, values_of: Callable[[F, str], Values], new: Callable[[], S],
    add: Callable[[S, F], None],
) -> dict[tuple[str | None, ...], S]:  # fmt: skip
    """``{ids of the dimensions: sum}`` of the facts that match the plan's filters (no dimensions: one sum, always)."""
    out: dict[tuple[str | None, ...], S] = {}
    if not plan.dimensions:
        out[()] = new()
    for fact in matching(facts, plan.filters, values_of):
        for ids in product(*((values_of(fact, key) or (None,)) for key in plan.dimensions)):
            if all(ids[plan.dimension(key)] in only for key, only in plan.only.items()):
                found = out.get(ids)
                if found is None:
                    found = out[ids] = new()
                add(found, fact)
    return out
