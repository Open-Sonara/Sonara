"""Phase 43, IP: Insights' answers about listening whose older plays are only left as sums (``services/timemachine/sealing.py``).
Random questions about random histories still say what a plain count of all plays says (``listening_questions.py``), or that
something isn't known any more; never a smaller number that looks like the whole. And the pages say what they said before."""

from __future__ import annotations

import random
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.services.insights import query as engine
from sonara.services.insights.query import InsightsQuery, Period, Plan, datasets
from sonara.services.insights.query.datasets import Gap, Table
from sonara.services.insights.query.periods import Span, bucket_span
from sonara.services.insights.scope import as_person
from sonara.services.timemachine import sealing
from tests import listening_questions as questions
from tests.integration.test_insights_listening_dataset import close, same
from tests.listening_questions import GRAINS, MUSIC, Question, about, answer, question
from tests.listening_worlds import NOW, World, world
from tests.timemachine_helpers import rebuild_now

pytestmark = pytest.mark.integration

# What a play says about itself besides its day, its source and its recording: gone together with the single play
DETAILS = (
    "hour",
    "context_type",
    "source_kind",
    "client",
    "device",
    "device_group",
    "quality",
    "network",
    "outcome",
)
NAMED = ("unique_tracks", "unique_artists", "unique_albums", "unique_genres", "replay_rate", "rating")
EDGES = (date(2025, 4, 1), date(2025, 8, 1), date(2025, 11, 1), date(2026, 3, 1))


def sum_up(db: Session, w: World, edge: date) -> None:
    """The months before ``edge`` are only left as sums."""
    while (month := sealing.first_open_month(db, w.user.id, edge)) is not None:
        assert sealing.seal(db, w.user, month).status == "sealed"
        db.commit()
    db.expire_all()


def asked(db: Session, w: World, q: Question) -> tuple[Table, Gap | None]:
    ds = datasets.get("listening")
    assert ds is not None
    ctx = engine.context(db, w.user, now=NOW)
    with as_person(db, w.user):
        prepared = engine.prepare(ctx, InsightsQuery.model_validate({
            "dataset": "listening", "metrics": q.metrics, "dimensions": q.dimensions, "filters": q.filters,
            "period": Period.model_validate({"from": q.span[0], "to": q.span[1]})}))  # fmt: skip
        span = Span(q.span[0], q.span[1], q.span[1], "range", "")
        plan = Plan(tuple(q.metrics), tuple(q.dimensions), span, prepared.filters)
        return ds.run(ctx, plan), ds.gap(ctx, plan)


def fields(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        if "field" in node:
            yield node["field"]
        for value in node.values():
            yield from fields(value)
    elif isinstance(node, list):
        for value in node:
            yield from fields(value)


def lost(names: set[str], *, recordings: bool = False) -> bool:
    """Whether the sums can't tell this: the days know a source, the hours every detail but how a play ended, and a
    recording its days."""
    details = names & set(DETAILS)
    return "outcome" in details or bool(details and (recordings or names & {*MUSIC, "liked", "released"}))


@contextmanager
def forgotten(edge: date) -> Iterator[None]:
    """The plain count as if the plays before ``edge`` said nothing about themselves."""
    with pytest.MonkeyPatch.context() as patch:
        for name in DETAILS:
            said = questions.SAID[name]
            patch.setitem(questions.SAID, name, lambda e, m, said=said: () if e.day < edge else said(e, m))
        yield


def begins(q: Question, ids: tuple[str | None, ...]) -> date:
    firsts = [bucket_span(d, i)[0] for d, i in zip(q.dimensions, ids, strict=True) if d in GRAINS and i]  # type: ignore[arg-type]
    return max([q.span[0], *firsts])


@pytest.mark.parametrize("seed", range(40, 52))
def test_the_same_or_not_known(db: Session, seed: int) -> None:
    w = world(db, seed, events=260)
    music = about(db, w)
    rng = random.Random(seed)
    wanted = [question(rng, music) for _ in range(90)]
    edge = EDGES[seed % len(EDGES)]
    rebuild_now(db, w.user, now=NOW)
    sum_up(db, w, edge)
    seen = dict.fromkeys(("all", "rest", "nothing", "rows", "metrics"), 0)
    for q in wanted:
        table, gap = asked(db, w, q)
        got = {row.ids: dict(row.values) for row in table.rows}
        asks = {*q.dimensions, *fields(q.filters)}
        assert (gap is not None) == ("summarized" in table.warnings) == (table.basis == "incomplete")
        if gap is None:
            same(got, answer(w, music, q), q, "all of it")
            seen["all"] += 1
            continue
        assert gap.day == edge and q.span[0] < edge
        if gap.counted:
            assert set(fields(q.filters)) & set(DETAILS) and lost(asks)
            if q.span[1] < edge:
                assert got == ({} if q.dimensions else {(): dict.fromkeys(q.metrics)})
                seen["nothing"] += 1
                continue
            since = replace(q, span=(max(q.span[0], edge), q.span[1]))
            if not q.dimensions and all(v is None for v in got[()].values()):
                continue  # the days of the filter were all before
            same(got, answer(w, music, since), q, "what is left")
            seen["rest"] += 1
        elif gap.metrics:
            assert lost(asks, recordings=True) and gap.metrics == set(q.metrics) & set(NAMED)
            for ids, values in answer(w, music, q).items():
                for metric, value in values.items():
                    if metric in gap.metrics and begins(q, ids) < edge:
                        assert got[ids][metric] is None
                    else:
                        assert close(got[ids][metric], value), (metric, ids, q)
            seen["metrics"] += 1
        else:
            assert lost(asks) and not set(fields(q.filters)) & set(DETAILS)
            with forgotten(edge):
                same(got, answer(w, music, q), q, "not known")
            seen["rows"] += 1
    assert seen["all"] >= 30 and seen["rest"] + seen["nothing"] and seen["rows"], seen
