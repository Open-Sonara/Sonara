"""Phase 43: what the query engine answers is what the server draws. Every kind of question is asked of the real engine, its
suggested chart is drawn, each other kind is drawn or refused with a sentence for the person, and all of it goes into one
PDF.

The website draws the same answers: ``web/src/lib/insights/chart/engine-answers.json`` holds them. Write it again after
changing what an answer looks like: ``SONARA_WRITE_ANSWERS=1 uv run pytest tests/integration/test_insights_render_answers.py``.
"""

from __future__ import annotations

import io
import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader
from sqlalchemy.orm import Session

from sonara.services.insights.render.charts import chart
from sonara.services.insights.render.pdf import Chart, Document, Heading, pdf, table_from_result
from sonara.services.insights.render.results import from_result, suggest
from sonara.services.insights.render.spec import KINDS, ChartSpec, describe
from tests import insights_helpers as h
from tests.insights_helpers import Fact, ask

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).parents[3] / "web/src/lib/insights/chart/engine-answers.json"
D = date(2026, 3, 10)
FACTS = (
    Fact(D, "red", 10, 2_000, ("a", "b")),
    Fact(D, "blue", 6, 1_000, ("a",)),
    Fact(D + timedelta(days=2), "green", 4, 1_000, ("b",), size="large"),
    Fact(D + timedelta(days=2), "pink", 4, 5_000, size="large", who="ben", hour=3),
    Fact(D + timedelta(days=3), None, 5, 100),
    Fact(date(2026, 2, 12), "red", 30, 900, ("a",)),
    Fact(date(2026, 2, 13), "gold", 3, 900, ("a",)),
)
PREVIOUS = {"compare": "previous", "period": "month"}
QUESTIONS: dict[str, dict[str, Any]] = {
    "number": {},
    "number compared": PREVIOUS,
    "several numbers": {"metrics": ("plays", "time", "people", "rate")},
    "ranking": {"dimensions": ("color",)},
    "ranking, two measures": {"metrics": ("plays", "time"), "dimensions": ("color",)},
    "ranking cut off": {"metrics": ("plays", "people"), "dimensions": ("color",), "limit": 2, "other": True},
    "ranking compared": {"dimensions": ("color",), **PREVIOUS},
    "overlapping rows": {"dimensions": ("tag",), "limit": 1, "other": True},
    "rate": {"metrics": ("rate",), "dimensions": ("color",)},
    "distinct count by day": {"metrics": ("people",), "dimensions": ("day",)},
    "days": {"dimensions": ("day",)},
    "days compared": {"dimensions": ("day",), **PREVIOUS},
    "weeks": {"dimensions": ("week",)},
    "months": {"dimensions": ("month",)},
    "hours": {"dimensions": ("hour",)},
    "ranges": {"dimensions": ("size",)},
    "days and ranges": {"dimensions": ("day", "size")},
    "days and hours": {"dimensions": ("day", "hour"), "period": (date(2026, 3, 9), date(2026, 3, 14))},
    "ranges and hours": {"dimensions": ("size", "hour")},
    "two groupings": {"dimensions": ("color", "size")},
    "before the first play": {"dimensions": ("color",), "period": (date(2019, 1, 1), date(2019, 2, 1))},
}
LISTENING: dict[str, dict[str, Any]] = {
    "listening": {},
    "listening days": {"dimensions": ("day",)},
    "listening months": {"dimensions": ("month",), "period": "year"},
    "listening days compared": {"dimensions": ("day",), **PREVIOUS},
}


def _answers(db: Session) -> dict[str, dict[str, Any]]:
    admin = h.make_user(db, "root", role="admin")
    defaults = {"metrics": ("plays",), "dataset": "test_facts", "period": "last_30", "compare": None}
    with h.facts(*FACTS):
        found = {name: ask(db, admin, **{**defaults, **q}) for name, q in QUESTIONS.items()}
    h.days(db, admin, {date(2026, 3, d): d % 5 for d in range(1, 18)})
    return {**found, **{name: ask(db, admin, **q) for name, q in LISTENING.items()}}


def _spec(answer: dict[str, Any], kind: str, title: str) -> ChartSpec | str:
    try:
        return from_result(answer, kind=kind, title=title)
    except ValueError as error:
        return str(error)


def test_every_answer_is_drawn_or_refused_with_a_reason(db: Session) -> None:
    answers = _answers(db)
    if os.environ.get("SONARA_WRITE_ANSWERS"):
        text = json.dumps(answers, ensure_ascii=False, separators=(",", ":"), default=str)
        FIXTURE.write_text(text.replace('},"', '},\n"') + "\n", encoding="utf-8", newline="\n")
    blocks: list[Any] = []
    for name, answer in answers.items():
        first = suggest(answer)
        for kind in KINDS:
            spec = _spec(answer, kind, name)
            if isinstance(spec, str):
                assert kind != first and re.fullmatch(r"[A-Z][^\n]+\.", spec), (name, kind, spec)
                continue
            drawn = chart(spec, width=520)
            assert drawn.svg().data and describe(spec), (name, kind)
            if kind == first:
                assert drawn.png(1).data.startswith(b"\x89PNG")
                blocks += [Heading(name), Chart(spec)]
        blocks.append(table_from_result(answer))
    made = pdf(Document(title="Answers", created=datetime(2026, 12, 18, tzinfo=UTC), blocks=blocks))
    written = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(made.data)).pages)
    assert all(name in written for name in answers)


def test_the_websites_copy_has_the_shape_of_todays_answers(db: Session) -> None:
    """The website's tests draw these answers; a field that was added or renamed here must reach them."""

    def shape(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: shape(v) for k, v in value.items()}
        return (
            sorted({json.dumps(shape(v), sort_keys=True) for v in value}) if isinstance(value, list) else None
        )

    kept = json.loads(FIXTURE.read_text(encoding="utf-8"))
    today = json.loads(json.dumps(_answers(db), default=str))
    assert shape(kept) == shape(today), (
        "run this file with SONARA_WRITE_ANSWERS=1 and check the website's charts"
    )
