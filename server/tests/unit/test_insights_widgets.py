"""Phase 43: widgets. What can be drawn how (the website decides the same from an answer: ``chart-types.json`` beside the
engine's answers holds what it offers for each), what a stored widget may say, and how a page's filter applies."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.insights import registry, widgets
from sonara.services.insights.query import InsightsQuery, Period, datasets
from sonara.services.insights.widgets import Frame, Widget
from tests import insights_helpers as h

CHARTS = Path(__file__).parents[3] / "web/src/lib/insights/chart"
DEEP: dict[str, Any] = {}
for _ in range(8):
    DEEP = {"not": DEEP}
MONTH = Frame(Period(preset="last_30"))


def _read(**raw: Any) -> Widget:
    return widgets.read({"type": "stat", "query": {"dataset": "test_facts", "metrics": ["plays"]}, **raw})


def _fields(**raw: Any) -> dict[str, list[str]]:
    with pytest.raises(ValidationFailed) as exc:
        _read(**raw)
    return (exc.value.details or {})["fields"]


# --- what can be drawn how ----------------------------------------------------------------------------------------------


# what only the rows of an answer decide: too many series, too few spokes, a ranking with a single row
BY_ITS_ROWS = {
    "ranking cut off": {"radar"},
    "overlapping rows": {"radar"},
    "hours": {"radar"},
    "ranges": {"radar"},
    "days and hours": {"line", "area", "bar", "stacked"},
    "ranges and hours": {"line", "area", "bar", "stacked", "radar"},
}


def test_the_website_and_the_server_agree_on_what_can_be_drawn() -> None:
    """The server never refuses what the website offers (but for a single row, which is a number there), and allows more only
    where the rows decide."""
    answers = json.loads((CHARTS / "engine-answers.json").read_text(encoding="utf-8"))
    offered = json.loads((CHARTS / "chart-types.json").read_text(encoding="utf-8"))
    assert set(offered) == set(answers)
    drawn = [key for key, kind in registry.WIDGET_TYPES.items() if kind.query]
    with h.facts():
        for name, types in offered.items():
            asked = InsightsQuery.model_validate(answers[name]["query"])
            fits = {t for t in drawn if not widgets.reasons(t, asked)}
            single = {"stat"} if len(answers[name]["rows"]) <= 1 and asked.dimensions else set()
            assert set(types) - fits <= single, name
            assert fits - set(types) == BY_ITS_ROWS.get(name, set()), name


def test_reasons_name_what_to_change() -> None:
    def reasons(kind: str, metrics: str, dimensions: str = "", **query: Any) -> list[str]:
        asked = InsightsQuery(
            dataset="test_facts", metrics=metrics.split(), dimensions=dimensions.split(), **query
        )
        return widgets.reasons(kind, asked)

    with h.facts():
        assert reasons("bar", "plays time", "color") == [
            "Bar chart has one scale, and these numbers have different units."
        ]
        assert reasons("donut", "plays", "tag") == [
            "Donut shows parts of a whole, and one play can count for several of Tag."
        ]
        assert reasons("donut", "plays", "day") == ["Donut shows parts, not how something went over time."]
        assert reasons("calendar", "plays", "month") == [
            "Calendar needs one value per day, so it is grouped by day."
        ]
        assert reasons("line", "plays", "day", sort=[{"by": "plays"}]) == [
            "Line chart needs every day in order, and this asks for the highest only."
        ]
        assert reasons("progress", "plays") == [
            "Progress needs a whole: a percentage, a second number with the same unit, or parts that add up."
        ]
        assert (
            reasons("progress", "rate")
            == reasons("progress", "plays people")
            == reasons("progress", "plays", "color")
            == []
        )
        # one of several numbers is drawn, so the others may be anything
        asked = InsightsQuery(dataset="test_facts", metrics=["plays", "time"], dimensions=["color", "size"])
        assert widgets.reasons("heatmap", asked) == ["Heatmap takes 1 number, not 2."]
        assert widgets.reasons("heatmap", asked, "time") == widgets.reasons("bar", asked, "time") == []


# --- a stored widget ----------------------------------------------------------------------------------------------------


def test_a_widget_reads_back_as_it_was_stored() -> None:
    raw = {
        "id": "w1", "type": "bar", "title": "Colors", "size": {"w": 3, "h": 2}, "options": {"metric": "plays"},
        "query": {"dataset": "test_facts", "metrics": ["plays", "time"], "dimensions": ["color"], "limit": 5},
        "filters": {"field": "size", "op": "eq", "value": "small"}, "period": {"preset": "year"}, "compare": "none",
    }  # fmt: skip
    read = widgets.read(raw)
    assert widgets.read(read.dump()) == read and read.dump()["period"] == {"preset": "year"}
    assert "period" not in read.dump()["query"] and "compare" not in read.dump()["query"]
    plain = _read()
    assert plain.size.w == 2 and len(plain.id) == 8  # an id is made when none is given


@pytest.mark.parametrize(
    ("raw", "place"),
    [
        ({"type": "pie"}, "widget.type"),
        ({"size": {"w": 5}}, "widget.size.w"),
        ({"nope": 1}, "widget.nope"),
        ({"preset": "listening_calendar"}, "widget"),
        ({"query": None}, "widget"),
        ({"type": "text", "options": {"text": "Hi"}}, "widget"),
        ({"type": "text", "query": None}, "widget"),
        ({"query": {"dataset": "test_facts"}}, "widget.query.metrics"),
        ({"query": {"dataset": "x", "metrics": ["plays"], "period": {"preset": "year"}}}, "widget.query.period"),
        ({"query": {"dataset": "x", "metrics": ["plays"], "user_id": "me"}}, "widget.query.user_id"),
        ({"filters": {"some": []}}, "widget.filters"),
        ({"filters": {"all": [{"field": "color", "op": "eq", "sql": "1=1"}]}}, "widget.filters.all[0]"),
        ({"filters": DEEP}, "widget.filters.not.not.not.not.not.not"),
        ({"options": {"text": "x"}}, "widget"),
        ({"id": "no spaces"}, "widget.id"),
    ],
)  # fmt: skip
def test_what_is_wrong_is_said_in_its_place(raw: dict[str, Any], place: str) -> None:
    assert list(_fields(**raw)) == [place]


def test_module_settings_are_small_and_their_key_does_not_depend_on_the_order() -> None:
    with pytest.raises(ValidationFailed):
        widgets.read(
            {
                "type": "module",
                "options": {"module": {"module_id": "a", "key": "b", "params": {"x": "y" * 5000}}},
            }
        )
    assert widgets.params_hash({"a": 1, "b": 2}) == widgets.params_hash({"b": 2, "a": 1}) != ""
    assert widgets.params_hash({}) == widgets.params_hash(None) == ""


# --- on a page ----------------------------------------------------------------------------------------------------------


def test_the_filter_of_a_page_is_added_where_it_is_known() -> None:
    small, rock = (
        {"field": "size", "op": "eq", "value": "small"},
        {"field": "genre", "op": "eq", "value": "x"},
    )
    red = {"field": "color", "op": "eq", "value": "red"}
    widget = _read(filters=red)
    with h.facts():
        for shared, expected, unknown in (
            (None, red, []),
            (small, {"all": [red, small]}, []),
            (
                {"all": [small, rock]},
                {"all": [red, small]},
                ["genre"],
            ),  # what isn't known is left out, and said
            ({"any": [small, rock]}, red, ["genre"]),  # half of an "or" would mean something else
            ({"not": rock}, red, ["genre"]),
        ):
            asked, left = widgets.question(widget, MONTH.changed(filters=shared))
            assert asked.filters == expected and left == unknown


def test_period_and_comparison_of_a_widget_go_before_those_of_the_page() -> None:
    page = Frame(Period(preset="year"), "previous")
    assert widgets.question(_read(), page)[0].compare == "previous"
    asked, _ = widgets.question(_read(period={"preset": "last_7"}, compare="none"), page)
    assert asked.compare is None and asked.period.preset == "last_7"


def test_what_is_there_now_has_no_earlier_period() -> None:
    ds = datasets.get("history_days")
    assert ds is not None
    with h.facts() as facts:
        facts.timeless = True
        assert widgets.question(_read(), Frame(Period(preset="year"), "previous"))[0].compare is None


def test_titles() -> None:
    with h.facts():
        assert widgets.title_of(_read(title=" Mine ")) == "Mine"
        assert widgets.title_of(_read()) == "Plays"
        by = {"dataset": "test_facts", "metrics": ["plays", "time"], "dimensions": ["day", "color"]}
        assert widgets.title_of(_read(type="table", query=by)) == "Plays and Time by day and color"
    assert (
        widgets.title_of(widgets.read({"type": "calendar", "preset": "listening_calendar"}))
        == "Listening calendar"
    )
    assert widgets.title_of(widgets.read({"type": "bar", "preset": "gone"})) == "Bar chart"
