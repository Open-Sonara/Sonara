"""The dataset ``listening`` (Phase 43): random questions about random histories give the same from the plays themselves, from the
rollups and from a plain count written from the definitions (``listening_questions.py``)."""

from __future__ import annotations

import json
import random
from datetime import UTC, date, datetime
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.services.insights import query as engine
from sonara.services.insights.listening.dataset import Listening
from sonara.services.insights.query import InsightsQuery, Period, Plan, datasets
from sonara.services.insights.query.periods import Span
from sonara.services.insights.scope import as_person
from tests.listening_questions import Question, about, answer, question
from tests.listening_worlds import NOW, World, world
from tests.timemachine_helpers import forget_rollups, rebuild_now

pytestmark = pytest.mark.integration


def counted(db: Session, w: World, q: Question) -> dict[tuple[str | None, ...], dict[str, Any]]:
    """The dataset's own rows, as the engine gets them."""
    ds = datasets.get("listening")
    assert isinstance(ds, Listening)
    ctx = engine.context(db, w.user, now=NOW)
    with as_person(db, w.user):
        prepared = engine.prepare(ctx, InsightsQuery.model_validate({
            "dataset": "listening", "metrics": q.metrics, "dimensions": q.dimensions, "filters": q.filters,
            "period": Period.model_validate({"from": q.span[0], "to": q.span[1]})}))  # fmt: skip
        span = Span(q.span[0], q.span[1], q.span[1], "range", "")
        found = ds.run(ctx, Plan(tuple(q.metrics), tuple(q.dimensions), span, prepared.filters))
    rows = {row.ids: dict(row.values) for row in found.rows}
    assert len(rows) == len(found.rows)
    return rows


def close(got: Any, want: Any) -> bool:
    if got is None or want is None:
        return got is want
    return abs(got - want) <= (0.011 if isinstance(want, float) else 0)


def same(got: dict[Any, dict[str, Any]], want: dict[Any, dict[str, Any]], q: Question, how: str) -> None:
    asked = f"{how}: {q.metrics} by {q.dimensions} {q.span[0]}..{q.span[1]} where {json.dumps(q.filters)}"
    assert got.keys() == want.keys(), f"{asked}: rows {sorted(map(str, got.keys() ^ want.keys()))[:4]}"
    for ids, values in want.items():
        for metric, value in values.items():
            assert close(got[ids][metric], value), (
                f"{asked}: {metric} of {ids} is {got[ids][metric]}, not {value}"
            )


@pytest.mark.parametrize("seed", range(12))
def test_both_ways_and_a_plain_count_agree(db: Session, seed: int) -> None:
    w = world(db, seed, events=260)
    music = about(db, w)
    rng = random.Random(1000 + seed)
    asked = [question(rng, music) for _ in range(80)]
    wanted = [answer(w, music, q) for q in asked]
    forget_rollups(db, w.user)
    for q, want in zip(asked, wanted, strict=True):
        same(counted(db, w, q), want, q, "plays")
    rebuild_now(db, w.user, now=NOW)
    for q, want in zip(asked, wanted, strict=True):
        same(counted(db, w, q), want, q, "rollups")


_ = (UTC, date, datetime)
