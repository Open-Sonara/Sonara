"""Phase 43: nothing leaks through the query engine: permissions on every part of a question, API keys, people and music
kept apart, hostile input, and a person's restrictions and sources in every answer."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.models import User
from sonara.services.insights import query as insights_query
from sonara.services.insights import widgets
from sonara.services.insights.query import engine
from sonara.services.insights.query.schema import CompareRequest, InsightsQuery, ItemsRequest, parse
from tests import insights_helpers as h
from tests.insights_helpers import Fact, Listen, ask, rows, totals

D = date(2026, 3, 10)
FACT = Fact(D, "red", 25)


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


@pytest.fixture
def admin(db: Session) -> User:
    return h.make_user(db, "root", role="admin")


def q(**more: Any) -> dict[str, Any]:
    return {"dataset": "test_facts", **more}


@pytest.mark.parametrize("question", [
    q(metrics=("plays", "secret")),
    q(dimensions=("vault",)),
    q(dimensions=("listener",)),
    q(filters={"field": "listener", "op": "eq", "value": "ben"}),
    q(filters={"any": [{"field": "color", "op": "eq", "value": "red"},
                       {"not": {"field": "note", "op": "contains", "value": "x"}}]}),
    q(dataset="test_admin"),
    q(dataset="test_admin", compare="previous"),
])  # fmt: skip
def test_every_part_of_a_question_needs_its_permission(
    db: Session, ana: User, admin: User, question: dict[str, Any]
) -> None:
    with h.facts(FACT) as ds, h.facts(FACT, admin=True) as hidden:
        with pytest.raises(Forbidden):
            ask(db, ana, **question)
        assert ds.runs == hidden.runs == 0  # refused before anything is counted
        ask(db, admin, **question)
        with pytest.raises(Forbidden) as by_key:
            ask(db, admin, **question, via_key=True)
        assert by_key.value.details == {"api_key": True}  # a key reads its owner's listening, nothing else


def test_what_one_may_not_use_is_not_listed(db: Session, ana: User, admin: User) -> None:
    with h.facts(FACT), h.facts(FACT, admin=True):
        seen = {d["key"]: d for d in insights_query.available(insights_query.context(db, ana))}
        everything = {d["key"]: d for d in insights_query.available(insights_query.context(db, admin))}
        keys = {
            d["key"]: d for d in insights_query.available(insights_query.context(db, admin, via_key=True))
        }
        with pytest.raises(ValidationFailed) as unknown:
            ask(db, ana, dataset="nothing")
    assert "test_admin" not in seen and "test_admin" not in keys and "test_admin" in everything
    for found in (seen["test_facts"], keys["test_facts"]):
        assert "secret" not in [m["key"] for m in found["metrics"]]
        assert not {"vault", "listener"} & {d["key"] for d in found["dimensions"]}
        assert not {"vault", "listener", "note"} & {f["key"] for f in found["fields"]}
    assert "test_admin" not in str(unknown.value.details)


def test_the_permissions_an_answer_needs_are_known(db: Session, admin: User) -> None:
    with h.facts(FACT):
        asked = InsightsQuery.model_validate(
            {"dataset": "test_facts", "metrics": ["plays", "secret"], "dimensions": ["vault"],
             "filters": {"not": {"field": "note", "op": "empty"}}}
        )  # fmt: skip
        stored, needed = insights_query.check(insights_query.context(db, admin), asked)
    assert needed == ["storage.manage", "system.view", "vault.manage"] and stored.filters is not None


def test_what_an_answer_is_cached_for_depends_on_permissions(db: Session, admin: User) -> None:
    """The same question by key and by hand, or after losing a permission, is checked again, not taken from the cache."""
    with h.facts(FACT):
        ask(db, admin, ("secret",), dataset="test_facts", fresh=False)
        with pytest.raises(Forbidden):
            ask(db, admin, ("secret",), dataset="test_facts", fresh=False, via_key=True)


def test_people_and_music_are_never_combined(db: Session, admin: User) -> None:
    artist = str(h.make_artist(db, "Alpha").id)
    with h.facts(Fact(D, artist=artist)):
        for question in (
            q(dimensions=("listener", "artist")),
            q(dimensions=("listener",), filters={"field": "artist", "op": "eq", "value": artist}),
            q(dimensions=("artist",), filters={"not": {"field": "listener", "op": "eq", "value": "ana"}}),
        ):
            with pytest.raises(ValidationFailed) as refused:
                ask(db, admin, **question)
            assert "private" in str(refused.value.details)
        assert totals(ask(db, admin, **q(dimensions=("listener",)))) == {"plays": 1}


@pytest.mark.parametrize("raw", [
    {"metrics": ["plays; DROP TABLE users"]},
    {"metrics": ["plays"], "dimensions": ["color\" FROM users --"]},
    {"metrics": ["plays"] * 2},
    {"metrics": [f"m{i}" for i in range(7)]},
    {"metrics": ["plays"], "dimensions": ["a", "b", "c", "d"]},
    {"metrics": ["plays"], "limit": 501},
    {"metrics": ["plays"], "limit": 0},
    {"metrics": ["plays"], "offset": 10**9},
    {"metrics": ["plays"], "offset": -1},
    {"metrics": ["plays"], "sort": [{"by": "plays", "direction": "desc; --"}]},
    {"metrics": ["plays"], "sort": [{"by": "plays"}] * 4},
    {"metrics": ["plays"], "dataset": "__class__"},
    {"metrics": ["plays"], "period": {"spec": "x" * 101}},
    {"metrics": ["plays"], "user_id": "somebody"},
    {"metrics": ["plays"], "filters": []},
    {"metrics": [{"plays": 1}]},
])  # fmt: skip
def test_hostile_questions_are_refused_by_the_schema(raw: dict[str, Any]) -> None:
    with pytest.raises(ValidationFailed):
        parse(InsightsQuery, {"dataset": "test_facts", **raw})


def test_names_that_do_not_exist_are_answered_with_what_does(db: Session, ana: User) -> None:
    with h.facts(FACT):
        with pytest.raises(ValidationFailed) as metric:
            ask(db, ana, ("bytes",), dataset="test_facts")
        with pytest.raises(ValidationFailed) as dimension:
            ask(db, ana, dimensions=("user",), dataset="test_facts")
        with pytest.raises(ValidationFailed) as field:
            ask(db, ana, dataset="test_facts", filters={"field": "user", "op": "eq", "value": "x"})
    assert "there are plays, time, people, rate" in metric.value.details["fields"]["metrics[0]"][0]
    assert "dimensions[0]" in dimension.value.details["fields"]
    for found in (metric, dimension, field):  # what needs a permission they lack isn't advertised
        assert "secret" not in str(found.value.details) and "vault" not in str(found.value.details)


def test_text_that_looks_like_sql_is_text(db: Session, admin: User) -> None:
    nasty = "'; DROP TABLE users; --"
    with h.facts(FACT):
        found = ask(db, admin, **q(filters={"field": "note", "op": "contains", "value": nasty}))
        assert totals(found) == {"plays": 0}
        with pytest.raises(ValidationFailed):
            ask(db, admin, **q(filters={"field": "artist", "op": "eq", "value": nasty}))
    with pytest.raises(ValidationFailed):
        ask(db, admin, period={"spec": nasty})


# --- a person's own history ------------------------------------------------------------------------------------------------


def test_one_never_sees_somebody_elses_listening(db: Session, ana: User, admin: User) -> None:
    ben = h.make_user(db, "ben")
    h.days(db, ana, {D: 3})
    assert totals(ask(db, ana)) == {"plays": 3}
    for other in (ben, admin):  # whatever their role
        found = ask(db, other)
        assert totals(found) == {"plays": None} and found["rows"] == []
        listed = h.tracks_behind(db, other, ItemsRequest(dataset="history_days"))
        assert listed["items"] == []


def test_explicit_songs_are_hidden_from_restricted_people(db: Session) -> None:
    kid = h.make_user(db, "kid", hide_explicit=True)
    clean, explicit = (
        h.song(db, "Clean", artist="Alpha"),
        h.song(db, "Dirty words", artist="Beta", explicit=True),
    )
    h.listen(db, kid, Listen(clean, datetime(2026, 3, 10, 12)), Listen(explicit, datetime(2026, 3, 10, 13)),
             Listen(explicit, datetime(2026, 3, 10, 14)))  # fmt: skip
    listed = h.tracks_behind(db, kid, ItemsRequest(dataset="history_days"))
    assert [i["title"] for i in listed["items"]] == ["Clean"]
    assert (listed["total"], listed["hidden"]) == (1, 1)
    assert "Dirty" not in str(listed)
    named = ask(db, kid, dataset="history_days")
    assert "Dirty" not in str(named)


def test_imported_plays_follow_the_persons_choice(db: Session, ana: User) -> None:
    from sonara.services import imported_history

    source = h.make_source(db, ana)
    track = h.days(db, ana, {D: 2})
    for minute in range(3):
        h.imported(db, ana, source, track, datetime(2026, 3, 11, 12, 10 * minute), 100_000)
    with_imports = totals(ask(db, ana, fresh=False))
    prefs = imported_history.get(db, ana)
    imported_history.save(db, ana, {"statistics": not prefs.statistics})
    db.commit()
    without = totals(ask(db, ana, fresh=False))  # at once: the choice is part of the cache key
    assert {with_imports["plays"], without["plays"]} == {5, 2}


def test_private_sessions_never_appear(db: Session, ana: User) -> None:
    h.days(db, ana, {D: 1})
    h.private_session(db, ana, datetime(2026, 3, 11, 10), datetime(2026, 3, 11, 12))
    assert next(iter(rows(ask(db, ana, dimensions=("day",)), "plays"))) == "2026-03-10"


def test_a_comparison_request_is_strict_too() -> None:
    parse(CompareRequest, {"period": {"preset": "month"}})
    for raw in (
        {"period": {"preset": "month"}, "user": "ben"},
        {"period": {"preset": "month"}, "sections": ["x"] * 31},
    ):
        with pytest.raises(ValidationFailed):
            parse(CompareRequest, raw)


def test_the_cost_gate_cannot_be_talked_out_of(db: Session, ana: User) -> None:
    with pytest.raises(ValidationFailed):  # background is how it runs, not something a query says
        parse(InsightsQuery, {"dataset": "history_days", "metrics": ["plays"], "background": True})
    assert engine.MAX_COST < 10_000_000


def test_ready_made_widgets_are_offered_to_whom_their_question_would_be_answered(
    db: Session, ana: User, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(widgets, "_presets", {})
    for key, dataset, metric in (("open", "test_facts", "plays"), ("secret", "test_facts", "secret"),
                                 ("server", "test_admin", "plays")):  # fmt: skip
        widgets.preset(key, key.title(), "stat", {"dataset": dataset, "metrics": [metric]}, group="server",
                       description="A test.")  # fmt: skip
    with h.facts(FACT), h.facts(FACT, admin=True):
        assert [p.key for p in widgets.available(insights_query.context(db, ana))] == ["open"]
        assert [p.key for p in widgets.available(insights_query.context(db, admin))] == [
            "open",
            "secret",
            "server",
        ]
        by_key = insights_query.context(db, admin, via_key=True)
        assert [p.key for p in widgets.available(by_key)] == ["open"]
