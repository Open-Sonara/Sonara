"""The dataset ``listening`` (Phase 43): random questions about random histories give the same from the plays themselves, from the
rollups and from a plain count written from the definitions (``listening_questions.py``)."""

from __future__ import annotations

import json
import random
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.services.insights import query as engine
from sonara.services.insights.listening.dataset import Listening
from sonara.services.insights.query import InsightsQuery, Period, Plan, datasets
from sonara.services.insights.query.periods import Span
from sonara.services.insights.scope import as_person
from tests.listening_questions import METRICS, Question, about, answer, question
from tests.listening_worlds import NOW, World, world
from tests.timemachine_helpers import forget_rollups, rebuild_now

pytestmark = pytest.mark.integration


def counted(db: Session, w: World, q: Question, **page: Any) -> dict[tuple[str | None, ...], dict[str, Any]]:
    """The dataset's own rows, as the engine gets them."""
    ds = datasets.get("listening")
    assert isinstance(ds, Listening)
    ctx = engine.context(db, w.user, now=NOW)
    with as_person(db, w.user):
        prepared = engine.prepare(ctx, InsightsQuery.model_validate({
            "dataset": "listening", "metrics": q.metrics, "dimensions": q.dimensions, "filters": q.filters,
            "period": Period.model_validate({"from": q.span[0], "to": q.span[1]})}))  # fmt: skip
        span = Span(q.span[0], q.span[1], q.span[1], "range", "")
        found = ds.run(ctx, Plan(tuple(q.metrics), tuple(q.dimensions), span, prepared.filters, **page))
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


RATES = {"completion_rate": ("completed", "partial"), "replay_rate": ("plays",), "average_per_active_day": ("plays",),
         "plays_per_active_day": ("plays",)}  # fmt: skip


@pytest.mark.parametrize("seed", range(20, 26))
def test_a_ranking_has_the_best_rows_in_order(db: Session, seed: int) -> None:
    """What isn't known last, rates of fewer than five plays after the others, ties by listening time; each page the next."""
    w = world(db, seed, events=260)
    music = about(db, w)
    if seed % 2:
        rebuild_now(db, w.user, now=NOW)
    else:
        forget_rollups(db, w.user)
    rng = random.Random(seed)
    for _ in range(40):
        q = question(rng, music)
        q.dimensions = [
            rng.choice(
                ("track", "artist", "genre", "album", "label", "client", "source_kind", "version_type")
            )
        ]
        by, down = (
            rng.choice([m for m in METRICS if m not in ("skips", "skip_rate", "starts")]),
            rng.random() < 0.8,
        )
        q.metrics = list(dict.fromkeys((by, "plays", "listened_ms", "completed", "partial", "recent_plays")))
        want = answer(w, music, q)

        def place(
            ids: tuple[str | None, ...], want: Any = want, by: str = by, down: bool = down
        ) -> tuple[Any, ...]:
            row = want[ids]
            few = by in RATES and sum(row[m] for m in RATES[by]) < 5
            return (
                ids == (None,),
                row[by] is None,
                few,
                (-1 if down else 1) * (row[by] or 0),
                -row["listened_ms"],
            )

        ordered = sorted(want, key=place)
        size = rng.choice((2, 5))
        for start in (0, size, len(ordered)):
            found = counted(db, w, q, sort=((by, "desc" if down else "asc"),), limit=size, offset=start)
            page = ordered[start : start + size]
            how = f"{q.dimensions} by {by} {'down' if down else 'up'} from {start}"
            assert [place(ids) for ids in found] == [place(ids) for ids in page], how
            same(found, {ids: want[ids] for ids in found}, q, how)
