"""Charts from answers of the query engine, in exactly the shape ``services/insights/query/result.py`` builds."""

from __future__ import annotations

from typing import Any

import pytest

from sonara.services.insights.render.charts import chart
from sonara.services.insights.render.fonts import bundled
from sonara.services.insights.render.results import coverage_notes, from_result, kind_for, suggest
from sonara.services.insights.render.scene import Text
from sonara.services.insights.render.spec import KINDS, ChartSpec, describe
from tests.unit.test_insights_render_charts import check_layout

DIMENSIONS: dict[str, dict[str, Any]] = {
    "day": {"label": "Day", "type": "time", "grain": "day"},
    "week": {"label": "Week", "type": "time", "grain": "week"},
    "month": {"label": "Month", "type": "time", "grain": "month"},
    "quarter": {"label": "Quarter", "type": "time", "grain": "quarter"},
    "year": {"label": "Year", "type": "time", "grain": "year"},
    "hour": {"label": "Hour", "type": "cyclic"},
    "weekday": {"label": "Weekday", "type": "cyclic"},
    "tempo": {"label": "Tempo", "type": "bucket", "basis": "estimated"},
    "artist": {"label": "Artist", "type": "entity", "entity": "artist", "additive": False},
    "track": {"label": "Track", "type": "entity", "entity": "track"},
    "genre": {"label": "Genre", "type": "choice"},
}
METRICS: dict[str, dict[str, Any]] = {
    "plays": {"label": "Plays", "unit": "count"},
    "listened_ms": {"label": "Listening time", "unit": "ms"},
    "completion": {"label": "Finished", "unit": "percent", "additive": False},
    "per_day": {"label": "Plays per active day", "unit": "ratio", "additive": False},
    "cost": {"label": "Cost", "unit": "money", "currency": "EUR"},
}


def answer(dims: str, metrics: str, rows: list[tuple[Any, ...]], **more: Any) -> dict[str, Any]:
    """``rows``: an id (or a whole key) for each dimension, then a value (or ``(value, earlier value)``) for each metric."""
    names, measures = dims.split(), metrics.split()
    columns = [{"key": d, "kind": "dimension", "unit": None, "entity": None, "grain": None, "basis": "measured",
                "definition": None, "additive": True} | DIMENSIONS[d] for d in names]  # fmt: skip
    columns += [{"key": m, "kind": "metric", "type": None, "entity": None, "grain": None, "basis": "measured",
                 "definition": None, "additive": True} | METRICS[m] for m in measures]  # fmt: skip
    return {
        "query": {}, "labels": {}, "period": {"label": "2026", "running": False}, "comparison": None, "columns": columns,
        "rows": [line(names, measures, r) for r in rows], "other": [], "totals": {m: {"value": None} for m in measures},
        "total_rows": len(rows), "coverage": [], "basis": "measured", "warnings": [],
    } | more  # fmt: skip


def line(names: list[str], measures: list[str], row: tuple[Any, ...]) -> dict[str, Any]:
    keys = [k if isinstance(k, dict) else {"id": k, "label": f"{k} in full" if k else "Not known", "image": None, "detail": None}
            for k in row[: len(names)]]  # fmt: skip
    cells = [{"value": v[0], "previous": v[1], "change": None, "percent": None, "new": False} if isinstance(v, tuple) else {"value": v}
             for v in row[len(names) :]]  # fmt: skip
    return {"keys": dict(zip(names, keys, strict=True)), "values": dict(zip(measures, cells, strict=True)), "drill": None,
            "rank": None, "rank_change": None}  # fmt: skip


def key(ident: str | None, label: str, image: str | None = None, detail: str | None = None) -> dict[str, Any]:
    return {"id": ident, "label": label, "image": image, "detail": detail}


def texts(spec: ChartSpec) -> list[str]:
    scene = chart(spec, fonts=bundled())
    check_layout(scene)
    return [e.text for e in scene.elements if isinstance(e, Text)]


COMPARED = {"comparison": {"period": {"label": "2025"}, "enough_data": True, "same_part": False}}


def test_a_ranking() -> None:
    found = answer(
        "track", "plays",
        [(key("1", "Jóga", "/a/1", "Björk"), (20, 12)), (key("2", "Ночь", None, "Кино"), (9, 0)), (key("3", "Third", None, "X"), (4, 2))],
        **COMPARED,
    )  # fmt: skip
    for n, row in enumerate(found["rows"], 1):
        row["rank"] = n
    found["rows"][0]["rank_change"] = 2
    assert suggest(found) == "list"
    spec = from_result(found, title="Tracks", subtitle="2026")
    assert (spec.kind, spec.labels, spec.values, spec.unit) == (
        "list",
        ("Jóga", "Ночь", "Third"),
        (20, 9, 4),
        "plays",
    )
    assert spec.details == ("Björk", "Кино", "X")
    assert spec.pictures == ("/a/1", None, None)
    assert spec.moves == (2, "new", None)  # no earlier place, though it was played then: not known, not new
    assert spec.ranks == (1, 2, 3)
    assert {"20 plays", "Björk"} <= set(texts(spec))


def test_numbers_of_a_list_are_the_ranks_of_the_answer() -> None:
    found = answer("genre", "plays", [("a", 9), ("b", 4), (None, 5)], total_rows=13)
    found["rows"][0]["rank"], found["rows"][1]["rank"] = 11, 12  # the second page
    shown = texts(from_result(found, kind="list", title="Genres"))
    assert {"11", "12", "Not known"} <= set(shown) and not {"1", "2", "3", "13"} & set(shown)
    by_name = answer("genre", "plays", [("a", 4), ("b", 9)])  # in the order of the names nothing is first
    assert not {"1", "2"} & set(texts(from_result(by_name, kind="list")))


def test_only_the_estimated_one_of_several_measures_says_so() -> None:
    found = answer("genre", "plays completion", [("a", 9, 50)], basis="estimated",
                   totals={"plays": {"value": 9}, "completion": {"value": 50}})  # fmt: skip
    found["columns"][2]["basis"] = "estimated"
    assert from_result(found, metric="plays").estimated is False
    assert from_result(found, metric="completion").estimated is True
    table = from_result(found, kind="table")
    assert [s.label for s in table.series] == ["Plays", "Finished (estimated)"] and table.estimated is False
    assert {"Plays", "Finished (estimated)", "9", "50%"} <= set(texts(table))
    found["columns"][1]["basis"] = "estimated"
    table = from_result(found, kind="table")
    assert [s.label for s in table.series] == ["Plays", "Finished"] and table.estimated is True
    whole = answer("genre", "plays", [("a", 9)], basis="estimated")  # nothing but the answer says so
    assert from_result(whole).estimated is True


def test_several_numbers_without_groups_are_a_table() -> None:
    totals = {"plays": {"value": 9}, "listened_ms": {"value": 60_000}}
    spec = from_result(answer("", "plays listened_ms", [], totals=totals))
    assert spec.kind == "table" and {"All", "9", "1 min"} <= set(texts(spec))
    assert describe(spec) == "Table. Plays: 9 plays. Listening time: 1 min."
    rows = [("a", 9, 60_000), ("b", 4, 120_000)]
    assert describe(from_result(answer("genre", "plays listened_ms", rows))) == (
        "Table. Plays: at most 9 plays (a in full). Listening time: at most 2 min (b in full)."
    )


@pytest.mark.parametrize(
    ("grain", "ids", "first", "last", "running", "notes"),
    [
        ("month", ("2026-02", "2026-03"), "2026-02-17", "2026-03-18", False,
         "The first and the last month are only partly in this period."),
        ("month", ("2026-01", "2026-03"), "2026-01-01", "2026-03-18", True, "The last month isn't over yet."),
        ("month", ("2026-01", "2026-03"), "2026-01-01", "2026-03-31", True, ""),
        ("month", ("2026-02", "2026-02"), "2026-02-03", "2026-02-20", False, "The month is only partly in this period."),
        ("month", ("2026-02", "2026-12"), "2026-02-01", "2026-12-30", False, "The last month is only partly in this period."),
        ("week", ("2026-02-16", "2026-03-16"), "2026-02-17", "2026-03-22", False,
         "The first week is only partly in this period."),
        ("quarter", ("2025-Q4", "2026-Q1"), "2025-10-01", "2026-03-31", False, ""),
        ("quarter", ("2025-Q4", "2026-Q1"), "2025-10-02", "2026-03-31", False,
         "The first quarter is only partly in this period."),
        ("year", ("2024", "2026"), "2024-01-01", "2026-03-18", True, "The last year isn't over yet."),
        ("day", ("2026-03-17", "2026-03-18"), "2026-03-17", "2026-03-18", True, ""),
    ],
)  # fmt: skip
def test_a_part_of_a_month_is_not_a_bad_month(
    grain: str, ids: tuple[str, str], first: str, last: str, running: bool, notes: str
) -> None:
    period = {"label": "", "from": first, "to": last, "running": running}
    rows = [(i, 3) for i in dict.fromkeys(ids)]
    assert " ".join(coverage_notes(answer(grain, "plays", rows, period=period))) == notes


def test_one_number_with_its_earlier_value() -> None:
    found = answer("", "plays", [], totals={"plays": {"value": 30, "previous": 20}}, **COMPARED)
    spec = from_result(found)
    assert (spec.kind, spec.values, spec.previous, spec.compared) == ("stat", (30,), (20,), "2025")
    assert "+10 plays (50%) from 2025" in texts(spec)
    found["comparison"]["enough_data"] = False  # too few plays for percentages
    assert "+10 plays from 2025" in texts(from_result(found))


def test_a_course_of_days_is_a_line_with_short_names() -> None:
    found = answer(
        "day", "listened_ms", [(f"2026-09-{n:02d}", (n * 60_000, None)) for n in range(1, 31)], **COMPARED
    )
    assert suggest(found) == "line"
    spec = from_result(found)
    assert spec.labels[0] == "1 Sep"
    assert spec.ordered
    assert spec.previous == ()
    grid = from_result(found, kind="calendar")
    assert grid.labels[0] == "2026-09-01"
    over = answer("day", "plays", [("2025-12-31", 1), ("2026-01-01", 2)])
    assert from_result(over, kind="line").labels == ("31 Dec 2025", "1 Jan 2026")


@pytest.mark.parametrize(
    ("grain", "ids", "names"),
    [
        ("week", ("2026-09-07", "2026-09-14"), ("7 Sep", "14 Sep")),
        ("month", ("2026-09", "2026-10"), ("Sep", "Oct")),
        ("month", ("2025-12", "2026-01"), ("Dec 2025", "Jan 2026")),
        ("quarter", ("2026-Q1", "2026-Q2"), ("Q1", "Q2")),
        ("year", ("2025", "2026"), ("2025 in full", "2026 in full")),
    ],
)
def test_time_is_named_shortly_on_an_axis(grain: str, ids: tuple[str, ...], names: tuple[str, ...]) -> None:
    found = answer(grain, "plays", [(i, 3) for i in ids])
    assert suggest(found) == "bars"
    assert from_result(found).labels == names


def test_every_hour_of_every_weekday() -> None:
    found = answer("weekday hour", "plays", [("2", "13", 4), ("7", "0", 1), (None, None, 2)])
    assert suggest(found) == "heatmap"
    spec = from_result(found)
    assert spec.labels == (
        *(f"{h:02d}:00" for h in range(24)),
        "Not known",
    )  # hours run along it, whatever was asked first
    assert [s.label for s in spec.series] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Not known"]
    assert spec.series[1].values[13] == 4
    assert spec.series[0].values[0] == 0  # plays are counted, so nothing there means none
    assert [s.label for s in from_result(found, week_start=6).series][:2] == ["Sun", "Mon"]
    rates = from_result(answer("weekday hour", "completion", [("2", "13", 80.0)]))
    assert rates.series[0].values[0] is None  # a rate of nothing isn't 0


def test_weekdays_without_a_play_are_still_there() -> None:
    spec = from_result(answer("weekday", "plays", [("3", 5)]))
    assert spec.labels == ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    assert spec.values == (0, 0, 5, 0, 0, 0, 0)


def test_groups_over_time() -> None:
    rows = [
        (month, f"g{g}", g + 1)
        for g in range(12)
        for month in ("2026-02", "2026-01")
        if (g, month) != (3, "2026-01")
    ]
    found = answer("month genre", "plays", rows)
    assert suggest(found) == "stacked"
    spec = from_result(found)
    assert spec.labels == ("Jan", "Feb")  # in their order, not in the rows'
    assert len(spec.series) == 8
    assert spec.series[-1].label == "Other"
    assert [sum(s.values[n] or 0 for s in spec.series) for n in (0, 1)] == [74, 78]
    texts(spec)
    turned = answer("genre month", "plays", [(g, m, n) for m, g, n in rows])
    assert from_result(turned).labels == ("Jan", "Feb")


def test_what_is_left_over_and_what_is_not_known_are_two_things() -> None:
    found = answer("month genre", "plays", [("2026-01", "rock", 5), ("2026-01", None, 2)],
                   other=[line(["month", "genre"], ["plays"], ("2026-01", key(None, "Other"), 9))])  # fmt: skip
    spec = from_result(found, kind="stacked")
    assert [(s.label, s.values) for s in spec.series] == [
        ("rock in full", (5,)),
        ("Other", (9,)),
        ("Not known", (2,)),
    ]


def test_parts_of_a_whole_show_the_whole() -> None:
    found = answer(
        "genre", "plays", [("rock", 50), ("pop", 30)], totals={"plays": {"value": 100}}, total_rows=9
    )
    spec = from_result(found, kind="donut")
    assert (spec.labels, spec.values) == (("rock in full", "pop in full", "Other"), (50, 30, 20))
    assert {"50%", "20%"} <= set(texts(spec))
    found["other"] = [line(["genre"], ["plays"], (key(None, "Other"), 20))]
    assert from_result(found, kind="donut").values == (50, 30, 20)
    assert from_result(
        answer("genre", "plays", [("rock", 50)], totals={"plays": {"value": 50}}), kind="donut"
    ).values == (50,)


@pytest.mark.parametrize(
    ("dims", "metrics", "kind", "reason"),
    [
        ("artist", "plays", "donut", "A donut .* one play can count for more than one artist.$"),
        ("genre", "completion", "donut", "can't be added up"),
        ("month artist", "plays", "stacked", "more than one artist"),
        ("month genre", "completion", "area", "can't be added up"),
        ("month", "plays", "donut", "not a course over time"),
        ("genre", "plays", "line", "runs in order"),
        ("genre", "plays", "histogram", "ranges"),
        ("month", "plays", "calendar", "each day"),
        ("genre", "plays", "heatmap", "two groupings"),
        ("genre track", "plays", "bars", "one grouping"),
        ("genre track month", "plays", "line", "two groupings at most"),
        ("", "plays", "bars", "only a number"),
        ("genre", "plays", "stat", "one value"),
        ("genre", "per_day", "progress", "a whole or a goal"),
        ("genre", "plays", "text", "isn't a chart"),
    ],
)
def test_what_a_chart_can_not_show_is_refused_with_the_reason(
    dims: str, metrics: str, kind: str, reason: str
) -> None:
    ids = {"month": "2026-01"}
    found = answer(dims, metrics, [(*(ids.get(d, "a") for d in dims.split()), 3)] if dims else [])
    with pytest.raises(ValueError, match=reason):
        from_result(found, kind=kind)
    with pytest.raises(ValueError, match="no measure 'nope'"):
        from_result(found, metric="nope")


def test_the_limits_of_a_chart_are_refused_in_one_sentence() -> None:
    losses = answer("genre", "plays", [("rock", -5), ("pop", 8)])
    with pytest.raises(ValueError, match=r"^Parts of a whole can't be below 0\.$"):
        from_result(losses, kind="donut")


def test_more_lines_than_colors_are_refused_or_put_together() -> None:
    rates = answer("month genre", "completion", [("2026-01", f"g{g}", 50.0) for g in range(9)])
    with pytest.raises(ValueError, match=r"^At most 8 groups"):
        from_result(rates, kind="line")
    artists = answer("month artist", "plays", [("2026-01", f"g{g}", 5) for g in range(9)])
    with pytest.raises(ValueError, match=r"^At most 8 groups"):
        from_result(artists, kind="line")
    genres = answer("month genre", "plays", [("2026-01", f"g{g}", 5) for g in range(9)])
    assert from_result(genres, kind="line").series[-1].values == (10,)


def test_a_table_has_every_measure_in_its_unit() -> None:
    found = answer(
        "track genre", "plays listened_ms completion per_day cost",
        [(key("1", "Jóga", None, "Björk"), "rock", 1, 7_200_000, None, 2.5, 3.2)],
        other=[line(["track", "genre"], ["plays", "listened_ms", "completion", "per_day", "cost"], (key(None, "Other"), "rock", 40, None, None, None, None))],
    )  # fmt: skip
    assert suggest(found) == "table"
    spec = from_result(found)
    assert spec.labels == ("Jóga · Björk · rock in full", "Other · rock in full")
    assert spec.header == "Track · Genre"
    shown = texts(spec)
    assert {"1", "2 h", "no value", "2.5", "3.20 EUR", "40", "not recorded"} <= set(shown)
    assert [s.label for s in from_result(found, metric="plays").series] == ["Plays"]
    whole = from_result(
        answer("", "plays listened_ms", [], totals={"plays": {"value": 5}, "listened_ms": {"value": 60_000}}),
        kind="table",
    )
    assert whole.labels == ("All",)


def test_progress_is_of_something() -> None:
    assert from_result(answer("genre", "completion", [("a", 50.0)]), kind="progress").target == 100
    assert (
        from_result(
            answer("genre", "plays", [("a", 5)], totals={"plays": {"value": 20}}), kind="progress"
        ).target
        == 20
    )
    assert from_result(answer("genre", "plays", [("a", 5)]), kind="progress", target=10).target == 10
    one = answer("", "completion", [], totals={"completion": {"value": 71.5}})
    assert {"Finished", "72%"} <= set(texts(from_result(one, kind="progress")))
    with pytest.raises(ValueError, match="a whole or a goal"):
        from_result(answer("", "plays", [], totals={"plays": {"value": 5}}), kind="progress")


def test_several_measures_are_a_line_each_when_they_share_a_scale() -> None:
    METRICS["skips"] = {"label": "Skips", "unit": "count"}
    spec = from_result(answer("month", "plays skips", [("2026-01", 9, 2), ("2026-02", 7, None)]), kind="line")
    assert [(s.label, s.values) for s in spec.series] == [("Plays", (9, 7)), ("Skips", (2, None))]
    assert spec.unit == ""
    texts(spec)
    with pytest.raises(ValueError, match=r"^Plays and listening time have different units"):
        from_result(answer("month", "plays listened_ms", [("2026-01", 9, 2)]), kind="line")
    assert (
        from_result(
            answer("month", "plays listened_ms", [("2026-01", 9, 2)]), kind="line", metric="listened_ms"
        ).unit
        == "ms"
    )


def test_bars_with_two_groupings_are_stacked_where_they_are_parts() -> None:
    assert from_result(answer("month genre", "plays", [("2026-01", "rock", 5)]), kind="bar").kind == "stacked"
    assert from_result(answer("month artist", "plays", [("2026-01", "1", 5)]), kind="bar").kind == "table"
    assert from_result(answer("genre track", "plays", [("rock", "1", 5)]), kind="treemap").kind == "table"


def test_ranges_stand_in_their_order() -> None:
    spec = from_result(
        answer("genre tempo", "plays", [("a", "120..130", 1), ("b", "90..100", 2), ("b", "120..130", 1)]),
        kind="heatmap",
    )
    assert spec.labels == ("90..100 in full", "120..130 in full")
    assert spec.estimated is True


def test_how_complete_an_answer_is_stands_below_the_chart() -> None:
    found = answer(
        "month", "plays listened_ms", [("2026-01", 3, 4)], basis="incomplete", period={"running": True},
        coverage=[{"key": "listened_ms", "known": 812, "total": 1204, "of": "plays", "since": "2026-03-05"},
                  {"key": "plays", "known": 5, "total": 5, "of": "plays", "since": None},
                  {"key": "skips", "known": 1, "total": 5, "of": "starts", "since": None}],
        warnings=[{"code": "stale", "message": "Newer plays aren't counted yet."}],
    )  # fmt: skip
    notes = coverage_notes(found)
    assert notes == (
        "Listening time: known for 812 of 1,204 plays, recorded since 5 March 2026.",
        "Known for 1 of 5 starts.",
        "The last month isn't over yet.",
        "Newer plays aren't counted yet.",
    )
    assert from_result(found, metric="plays").notes == notes
    assert from_result(found, metric="plays", notes=False).notes == ()
    assert coverage_notes(answer("", "plays", [], basis="incomplete")) == (
        "Incomplete: not everything was recorded.",
    )


def test_an_average_of_nothing_has_no_value_rather_than_not_being_recorded() -> None:
    spec = from_result(answer("", "per_day", [], totals={"per_day": {"value": None}}))
    assert "No value." in describe(spec)
    month = from_result(answer("month", "completion", [("2026-01", None), ("2026-02", 50.0)]), kind="table")
    assert "no value" in texts(month) and "1 place with no value." in describe(month)
    both = answer("month", "plays completion", [("2026-01", None, None), ("2026-02", 3, 50.0)])
    assert "1 value not recorded. 1 place with no value." in describe(from_result(both, kind="table"))


@pytest.mark.parametrize("dims", ["genre", "month", "weekday", "month genre", "weekday hour", ""])
def test_an_empty_answer_draws(dims: str) -> None:
    assert "Nothing recorded" in texts(from_result(answer(dims, "plays", [])))


def test_every_type_of_widget_with_numbers_has_a_drawing() -> None:
    widgets = ("stat", "line", "area", "bar", "stacked", "donut", "scatter", "histogram", "heatmap", "treemap", "radar", "sankey",
               "table", "timeline", "calendar", "progress")  # fmt: skip
    assert all(kind_for(w) in KINDS for w in widgets)
    for other in ("text", "module"):
        with pytest.raises(ValueError, match="isn't a chart"):
            kind_for(other)
