"""Phase 43: what the query engine does for every dataset: ranks, "Other", totals, comparison, missing days, coverage,
labels, drilling, limits, the cache, and that asking never writes. Counted from the facts of ``insights_helpers``."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from sonara.core.errors import QueryTooHeavy, ValidationFailed
from sonara.models import User
from sonara.services.insights import query as insights_query
from sonara.services.insights.query import InsightsQuery, datasets, engine, result
from tests import insights_helpers as h
from tests.insights_helpers import Fact, ask, rows, totals

D = date(2026, 3, 10)
FACTS = (
    Fact(D, "red", 10, 2_000, ("a", "b")),
    Fact(D, "blue", 6, 1_000, ("a",)),
    Fact(D + timedelta(days=2), "green", 4, 1_000, ("b",), size="large"),
    Fact(D + timedelta(days=2), "pink", 4, 5_000, size="large", who="ben"),
    Fact(D + timedelta(days=3), None, 5, 100),
)


def q(metrics: tuple[str, ...] = ("plays",), dimensions: tuple[str, ...] = (), **more: Any) -> dict[str, Any]:
    return {
        "metrics": metrics,
        "dimensions": dimensions,
        "dataset": "test_facts",
        "period": "last_30",
        **more,
    }


@pytest.fixture
def admin(db: Session) -> User:
    return h.make_user(db, "root", role="admin")


def test_amounts_say_their_currency(db: Session, admin: User) -> None:
    class Costs(datasets.Dataset):
        key, label, description, timeless = "test_costs", "Costs", "What storage costs.", True
        metrics = (datasets.Metric("cost", "Cost", "money", description="An amount."),
                   datasets.Metric("bills", "Bills", description="How many."))  # fmt: skip
        dimensions = (datasets.Dimension("provider", "Provider"),)

        def run(self, ctx: Any, plan: datasets.Plan) -> datasets.Table:
            values = {"cost": 3.2, "bills": 2}
            row = datasets.Row(("b2",) if plan.dimensions else (), {m: values[m] for m in plan.metrics})
            return datasets.Table([row], currency="EUR", basis="estimated")

    datasets.load()
    datasets.register(Costs())
    try:
        ask_costs = {"dataset": "test_costs", "dimensions": ["provider"]}
        found = insights_query.run(db, admin, InsightsQuery(metrics=["cost"], **ask_costs))
        assert (found["currency"], totals(found), found["basis"]) == ("EUR", {"cost": 3.2}, "estimated")
        assert (
            insights_query.run(db, admin, InsightsQuery(metrics=["bills"], **ask_costs))["currency"] is None
        )
    finally:
        datasets.unregister("test_costs")


def test_ranks_totals_and_what_is_not_known(db: Session, admin: User) -> None:
    with h.facts(*FACTS):
        found = ask(db, admin, **q(("plays", "time"), ("color",)))
    assert list(rows(found, "plays").items()) == [
        ("red", 10),
        ("blue", 6),
        ("pink", 4),
        ("green", 4),
        (None, 5),
    ]
    assert [r["rank"] for r in found["rows"]] == [1, 2, 3, 4, None]  # pink before green: more time
    assert found["rows"][-1]["keys"]["color"]["label"] == "Not known"
    assert totals(found) == {"plays": 29, "time": 20_000 + 6_000 + 4_000 + 20_000 + 500}
    assert found["coverage"] == [{"key": "color", "known": 24, "total": 29, "of": "plays", "since": None}]
    assert found["basis"] == "incomplete" and found["total_rows"] == 5
    assert [c["key"] for c in found["columns"]] == ["color", "plays", "time"]
    assert found["columns"][2]["unit"] == "ms" and found["columns"][2]["definition"] == "listened_ms"
    assert found["rows"][0]["drill"] == {"field": "color", "op": "eq", "value": "red"}
    assert found["rows"][-1]["drill"] == {"field": "color", "op": "empty"}


def test_other_is_what_is_left_for_things_that_add_up(db: Session, admin: User) -> None:
    with h.facts(*FACTS) as ds:
        for ds.big in (False, True):
            found = ask(db, admin, **q(("plays", "people"), ("color",), limit=2, other=True))
            assert list(rows(found, "plays").values()) == [10, 6]
            other = found["other"][0]
            assert other["values"]["plays"]["value"] == 13 and other["keys"]["color"]["label"] == "Other"
            assert other["values"]["people"]["value"] is None  # different people can't be subtracted
            assert totals(found) == {"plays": 29, "people": 2} and found["total_rows"] == 5
        tags = ask(db, admin, **q(("plays",), ("tag",), limit=1, other=True))
    assert rows(tags, "plays") == {"a": 16}
    assert tags["other"] == [] and [w["code"] for w in tags["warnings"]] == ["other_overlaps"]
    assert totals(tags) == {"plays": 29}  # counted on its own: a play with two tags is one play


def test_pages_and_sorting(db: Session, admin: User) -> None:
    with h.facts(*FACTS) as ds:
        for ds.big in (False, True):
            second = ask(db, admin, **q(("plays",), ("color",), limit=2, offset=2))
            assert [r["rank"] for r in second["rows"]] == [3, 4]
        ds.big = False
        by_name = ask(db, admin, **q(("plays",), ("color",), sort=[{"by": "color", "direction": "asc"}]))
        assert list(rows(by_name, "plays")) == ["blue", "green", "pink", "red", None]
        least = ask(
            db, admin, **q(("plays", "time"), ("color",), sort=[{"by": "time", "direction": "asc"}], limit=1)
        )
        assert list(rows(least, "time")) == ["green"]
        with pytest.raises(ValidationFailed) as refused:
            ask(db, admin, **q(("plays",), ("color",), sort=[{"by": "time"}]))
    assert refused.value.details["fields"]["sort[0].by"] == ["sort by something the query has: plays, color"]


def test_missing_days_are_filled_and_days_in_order(db: Session, admin: User) -> None:
    with h.facts(*FACTS):
        found = ask(
            db, admin, **q(("plays", "rate"), ("day",), period=(D - timedelta(days=3), D + timedelta(days=3)))
        )
        assert list(rows(found, "plays").values()) == [
            16,
            0,
            8,
            5,
        ]  # the first fact is of the 10th: nothing before it
        assert rows(found, "rate")["2026-03-11"] is None  # a rate of nothing isn't 0
        assert all(r["rank"] is None for r in found["rows"])
        hours = ask(db, admin, **q(("plays",), ("hour",)))
        assert len(hours["rows"]) == 24 and rows(hours, "plays")["12"] == 29
        latest = ask(
            db, admin, **q(("plays",), ("day",), sort=[{"by": "day"}], period=(D, D + timedelta(days=3)))
        )
        assert next(iter(rows(latest, "plays"))) == "2026-03-13"
        best = ask(
            db, admin, **q(("plays",), ("day",), sort=[{"by": "plays"}], limit=2)
        )  # days ranked by plays
    assert list(rows(best, "plays").items()) == [("2026-03-10", 16), ("2026-03-12", 8)]
    assert [r["rank"] for r in best["rows"]] == [1, 2]


def test_two_dimensions(db: Session, admin: User) -> None:
    with h.facts(*FACTS):
        found = ask(
            db,
            admin,
            **q(("plays",), ("color", "day"), limit=2, other=True, period=(D, D + timedelta(days=3))),
        )
    cells = rows(found, "plays")
    assert (
        cells[("red", "2026-03-10")] == 10
        and cells[("red", "2026-03-11")] == 0
        and cells[("blue", "2026-03-10")] == 6
    )
    assert len(cells) == 2 * 4 and found["total_rows"] == 5
    other = {r["keys"]["day"]["id"]: r["values"]["plays"]["value"] for r in found["other"]}
    assert other == {"2026-03-12": 8, "2026-03-13": 5}
    assert found["rows"][0]["drill"] == {"all": [{"field": "color", "op": "eq", "value": "red"},
                                                 {"field": "day", "op": "eq", "value": "2026-03-10"}]}  # fmt: skip


def test_comparison_changes_ranks_and_new_rows(db: Session, admin: User) -> None:
    before = D - timedelta(days=28)  # February
    facts = [*FACTS, Fact(before, "red", 5), Fact(before, "pink", 20), Fact(before, "grey", 30)]
    with h.facts(*facts) as ds:
        for ds.big in (False, True):
            found = ask(
                db, admin, **q(("plays", "rate"), ("color",), period="month", compare="previous", limit=3)
            )
            by = {r["keys"]["color"]["id"]: r for r in found["rows"]}
            assert by["red"]["values"]["plays"] == {
                "value": 10,
                "previous": 5,
                "change": 5,
                "percent": 100.0,
                "new": False,
            }
            assert (by["red"]["rank"], by["red"]["rank_change"]) == (1, 2)  # third then
            assert by["blue"]["values"]["plays"]["new"] and by["blue"]["values"]["plays"]["percent"] is None
            assert by["blue"]["rank_change"] is None
            assert found["totals"]["plays"]["previous"] == 55 and found["totals"]["plays"]["change"] == -26
            assert found["totals"]["rate"]["percent"] is None  # a rate changes in points
            assert found["totals"]["rate"]["change"] == pytest.approx(27.6)
        comparison = found["comparison"]
        assert (
            comparison["enough_data"]
            and comparison["same_part"]
            and comparison["period"]["to"] == "2026-02-18"
        )
        days = ask(db, admin, **q(("plays",), ("day",), period="month", compare="previous"))
    assert {r["keys"]["day"]["id"]: r["values"]["plays"]["previous"] for r in days["rows"]}[
        "2026-03-10"
    ] == 55


def test_too_little_to_compare(db: Session, admin: User) -> None:
    facts = [Fact(D, "red", 30), Fact(D - timedelta(days=28), "red", 3)]
    with h.facts(*facts):
        found = ask(db, admin, **q(("plays",), ("color",), period="month", compare="previous"))
        red = found["rows"][0]["values"]["plays"]
        assert red["change"] == 27 and red["percent"] is None and not found["comparison"]["enough_data"]
        assert "comparison_too_little_data" in [w["code"] for w in found["warnings"]]
        few = ask(db, admin, **q(("time",), ("color",), period=(date(2026, 2, 1), date(2026, 2, 28))))
    assert "too_little_data" in [w["code"] for w in few["warnings"]]


def test_things_are_named_and_what_is_gone_or_hidden_is_left_out(db: Session, admin: User) -> None:
    alpha, gone = h.make_artist(db, "Alpha").id, str(uuid.uuid4())
    with h.facts(Fact(D, n=3, artist=str(alpha)), Fact(D, n=9, artist=gone), Fact(D, n=1)):
        found = ask(db, admin, **q(("plays",), ("artist",)))
        named = ask(db, admin, **q(filters={"field": "artist", "op": "in", "value": [str(alpha), gone]}))
    assert [r["keys"]["artist"]["label"] for r in found["rows"]] == ["Alpha", "Not known"]
    hidden = next(w for w in found["warnings"] if w["code"] == "hidden")
    assert hidden["count"] == 1 and gone not in str(found)
    assert named["labels"] == {str(alpha): "Alpha"} and totals(named) == {"plays": 12}


def test_filters_of_every_kind_reach_the_dataset(db: Session, admin: User) -> None:
    facts = [Fact(D, "red", 1, length=10), Fact(D, "blue", 2, length=60), Fact(D, None, 4)]
    cases: list[tuple[dict[str, Any], int]] = [
        ({"field": "color", "op": "ne", "value": "red"}, 6),  # not known isn't red
        ({"not": {"field": "color", "op": "eq", "value": "red"}}, 6),
        ({"field": "length", "op": "between", "value": [5, 20]}, 1),
        ({"field": "length", "op": "empty"}, 4),
        ({"field": "long", "op": "eq", "value": True}, 2),
        ({"any": [{"field": "color", "op": "eq", "value": "blue"}, {"field": "length", "op": "empty"}]}, 6),
        ({"field": "month", "op": "gt", "value": "2026-03"}, 0),
    ]
    with h.facts(*facts):
        for tree, plays in cases:
            found = ask(db, admin, **q(filters=tree))
            assert totals(found) == {"plays": plays}, tree
        assert found["query"]["filters"] == cases[-1][0]


# --- limits -------------------------------------------------------------------------------------------------------------


def test_asking_never_writes_and_the_session_goes_on(db: Session, admin: User) -> None:
    ctx = insights_query.context(db, admin)
    with pytest.raises(DBAPIError, match="read-only"), insights_query.read_only(ctx):
        db.execute(text("UPDATE users SET username = 'other'"))
    before = db.scalar(text("SHOW statement_timeout"))
    with insights_query.read_only(ctx):
        assert db.scalar(text("SHOW transaction_read_only")) == "on"
        assert db.scalar(text("SHOW statement_timeout")) != before
    assert db.scalar(text("SHOW transaction_read_only")) == "off"
    assert db.scalar(text("SHOW statement_timeout")) == before
    admin.display_name = "Still works"
    db.commit()
    assert db.scalar(select(User.display_name).where(User.id == admin.id)) == "Still works"


def test_a_slow_question_is_cancelled(db: Session, admin: User) -> None:
    h.set_settings(db, query_timeout_s=1)
    with h.facts(*FACTS) as ds:
        ds.sleep_s = 5
        with pytest.raises(QueryTooHeavy) as slow:
            ask(db, admin, **q())
        assert slow.value.details == {"reason": "timeout", "can_queue": True}
        assert db.scalar(select(User.id).where(User.id == admin.id)) == admin.id  # the session is fine
        ds.sleep_s = 0
        assert totals(ask(db, admin, **q())) == {"plays": 29}


def test_a_big_question_is_not_even_started(db: Session, admin: User) -> None:
    with h.facts(*FACTS) as ds:
        ds.cost = engine.MAX_COST
        assert totals(ask(db, admin, **q())) == {"plays": 29}
        runs = ds.runs
        with pytest.raises(QueryTooHeavy) as big:
            ask(db, admin, **q(compare="previous"))
        assert big.value.details == {"reason": "size", "can_queue": True} and ds.runs == runs
        assert totals(ask(db, admin, **q(compare="previous"), background=True)) == {"plays": 29}


def test_too_many_buckets_and_rows(db: Session, admin: User, monkeypatch: pytest.MonkeyPatch) -> None:
    with h.facts(*FACTS):
        with pytest.raises(ValidationFailed) as many:
            ask(db, admin, **q(("plays",), ("day",), period=(date(2020, 1, 1), D)))
        assert "choose a longer step" in many.value.details["fields"]["dimensions"][0]
        monkeypatch.setattr(result, "MAX_CELLS", 3)
        found = ask(db, admin, **q(("plays",), ("size", "hour")))
    assert len(found["rows"]) <= 3


def test_the_cache(db: Session, admin: User) -> None:
    other = h.make_user(db, "other", role="admin")
    with h.facts(*FACTS) as ds:
        first = ask(db, admin, **q(), fresh=False)
        runs = ds.runs
        again = ask(db, admin, **q(), fresh=False)
        assert again == {**first, "cached": True} and not first["cached"] and ds.runs == runs
        ask(db, other, **q(), fresh=False)
        assert ds.runs == runs + 1  # never somebody else's
        ds.facts.append(Fact(D, "red", 1))  # the data changed
        assert totals(ask(db, admin, **q(), fresh=False)) == {"plays": 30}
        runs = ds.runs
        insights_query.forget(admin.id)
        ask(db, admin, **q(), fresh=False)
        assert ds.runs == runs + 1
        h.set_timezone(db, admin, "Asia/Tokyo")
        ask(db, admin, **q(), fresh=False)
        assert ds.runs == runs + 2


# --- the register -------------------------------------------------------------------------------------------------------


def test_a_dataset_is_checked_when_it_is_registered(db: Session) -> None:
    class Wrong(datasets.Dataset):
        key = "wrong"
        label = "Wrong"
        metrics = (datasets.Metric("plays", "Plays", "furlongs"),)

    with pytest.raises(ValueError, match="unknown unit"):
        datasets.register(Wrong())
    Wrong.metrics = (datasets.Metric("plays", "Plays"),)
    Wrong.scope = "administrative"
    with pytest.raises(ValueError, match="permission of its own"):
        datasets.register(Wrong())
    Wrong.scope, Wrong.key = "personal", "history_days"
    with pytest.raises(ValueError, match="registered already"):
        datasets.register(Wrong())
    assert "wrong" not in {d.key for d in datasets.all_datasets()}


def test_the_stored_form_of_a_query_reads_back(db: Session) -> None:
    asked = InsightsQuery.model_validate({
        "dataset": "history_days", "metrics": ["plays"], "period": {"from": "2026-01-01", "to": "2026-01-31"},
        "compare": {"preset": "last_month"}, "filters": {"field": "weekday", "op": "in", "value": ["6", "7"]},
    })  # fmt: skip
    assert InsightsQuery.model_validate(asked.dump()) == asked and "from" in asked.dump()["period"]
