"""Sonara Insights (Phase 43), what modules add (decisions §16): who is asked and what is sent (people who turned an
extension on, the totals they ticked, nothing else), what is kept of an answer, numbers and labels in queries, widgets,
reports, charges and files, and that a module that fails or misbehaves takes nothing with it."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    InsightsExtensionResult,
    InsightsJob,
    Module,
    ModuleHealthRecord,
    ModulePermission,
    StorageProvider,
    Track,
    User,
)
from sonara.schemas.insights import InsightsResult
from sonara.services.insights import exports, extension_data, extensions, jobs, preferences, tick
from sonara.services.insights.query import ItemsRequest, engine
from tests import infrastructure_helpers as infra
from tests import insights_helpers as h
from tests.insights_automation_helpers import (
    MODULE_ID,
    FakeInsightsModule,
    extension,
    install,
    module,
    turn_on,
)

__all__ = ["module"]

pytestmark = pytest.mark.integration

TODAY = utcnow().date()
Queue = list[tuple[str, dict[str, Any]]]


def day(back: int) -> str:
    return (TODAY - timedelta(days=back)).isoformat()


def noon(back: int, minutes: int = 0) -> datetime:
    return datetime.combine(TODAY - timedelta(days=back), time(12), tzinfo=UTC) + timedelta(minutes=minutes)


def metric(key: str) -> str:
    return f"module:{MODULE_ID}:{key}"


def stored(db: Session, key: str, user: User | None = None) -> list[InsightsExtensionResult]:
    db.expire_all()
    table = InsightsExtensionResult
    return list(db.scalars(
        select(table).where(table.extension_key == key, table.user_id == user.id if user else table.user_id.is_(None))
        .order_by(table.params_hash)))  # fmt: skip


def log(db: Session) -> str:
    """What the module's log says."""
    return " | ".join(
        d for d in db.scalars(select(ModuleHealthRecord.detail)) if d is not None and "answer" in d
    )


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


# --- who is asked, and what is sent ---------------------------------------------------------------------------------


def test_a_module_is_asked_about_somebody_only_after_they_turned_it_on(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    ben = h.make_user(db, "ben")
    install(db, extension("metric", "mood", inputs=["listening_days", "top_tracks"], first_days=3))
    module.answers["mood"] = {"values": [{"day": day(0), "value": 3.5}]}
    tick.run(only="extensions.due")
    assert h.run_jobs_inline(dispatched) == []
    assert module.calls == []

    turn_on(db, ana, "mood", "listening_days")
    assert h.run_jobs_inline(dispatched) == ["completed"]
    (call,) = module.calls
    assert call["path"] == "/sonara/v1/insights/mood/values"
    assert call["user"] == str(ana.id)
    assert call["body"] == {
        "version": 1, "kind": "metric", "scope": "personal", "config": {}, "from": day(2), "to": day(0),
        "inputs": {"listening_days": []}, "withheld": ["top_tracks"],
    }  # fmt: skip
    assert len(stored(db, "mood", ana)) == 1
    assert not stored(db, "mood", ben)


def test_what_is_sent_are_totals_the_person_chose_and_may_see(
    db: Session, module: FakeInsightsModule, dispatched: Queue
) -> None:
    """Two visible songs and an explicit one that the account hides, played 2, 1 and 4 times."""
    cleo = h.make_user(db, "cleo", role="restricted", hide_explicit=True)
    rock = h.genre(db, "Rock")
    one = h.song(db, "One", artist="Anna", genres=[rock], duration_ms=200_000)
    two = h.song(db, "Two", artist="Bert", duration_ms=200_000)
    rude = h.song(db, "Rude", artist="Curse", genres=[rock], duration_ms=200_000, explicit=True)
    h.listen(db, cleo, h.Listen(one, noon(1), 180_000), h.Listen(one, noon(1, 10), 100_000),
             h.Listen(two, noon(2), 60_000), *(h.Listen(rude, noon(2, 10 + n), 180_000) for n in range(4)))  # fmt: skip
    wanted = ["listening_days", "top_artists", "top_tracks", "top_genres"]
    install(db, extension("metric", "taste", inputs=wanted, first_days=5))
    module.answers["taste"] = {"values": []}
    turn_on(db, cleo, "taste", *wanted)
    assert h.run_jobs_inline(dispatched) == ["completed"]
    inputs = module.calls[0]["body"]["inputs"]
    assert set(inputs) == set(wanted)
    artists = [(a["name"], a["plays"], a["listened_ms"]) for a in inputs["top_artists"]]
    assert artists == [("Anna", 2, 280_000), ("Bert", 1, 60_000)]
    tracks = [(t["title"], t["artists"], t["plays"]) for t in inputs["top_tracks"]]
    assert tracks == [("One", ["Anna"], 2), ("Two", ["Bert"], 1)]
    assert inputs["top_genres"] == [{"name": "Rock", "plays": 2, "listened_ms": 280_000}]
    assert [d["day"] for d in inputs["listening_days"]] == [day(2), day(1)]
    said = module.calls[0]["raw"]
    for secret in ("Rude", "Curse", "cleo", str(one.id), str(two.id), noon(1).isoformat()[:13]):
        assert secret not in said


def test_numbers_of_a_module_are_asked_like_any_other(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    """Steps: 10, (unknown), 20, 0 on four days. A day the module said nothing about isn't 0."""
    ben = h.make_user(db, "ben")
    install(
        db, extension("metric", "steps", label="Steps", first_days=10),
        extension("metric", "mood", unit="score", combine="average", first_days=10),
        extension("metric", "weight", unit="ratio", combine="last", first_days=10),
    )  # fmt: skip
    module.answers["steps"] = {"values": [{"day": day(3), "value": 10}, {"day": day(2), "value": None},
                                          {"day": day(1), "value": 20}, {"day": day(0), "value": 0}]}  # fmt: skip
    module.answers["mood"] = {"values": [{"day": day(3), "value": 50}, {"day": day(0), "value": 100}]}
    module.answers["weight"] = {"values": [{"day": day(3), "value": 70.5}, {"day": day(1), "value": 69}]}
    for key in ("steps", "mood", "weight"):
        turn_on(db, ana, key)
    assert h.run_jobs_inline(dispatched) == ["completed"] * 3

    span = (TODAY - timedelta(days=4), TODAY)
    keys = [metric(k) for k in ("steps", "mood", "weight")]
    answer = h.ask(db, ana, keys, ["day"], dataset="module_metrics", period=span, now=None)
    assert h.rows(answer, keys[0]) == {day(3): 10, day(2): None, day(1): 20, day(0): 0}
    assert h.totals(answer) == {keys[0]: 30, keys[1]: 75, keys[2]: 69}
    assert [(c["key"], c["known"], c["total"], c["of"]) for c in answer["coverage"]] == [
        (keys[0], 3, 5, "days"), (keys[1], 2, 5, "days"), (keys[2], 2, 5, "days")]  # fmt: skip
    assert answer["basis"] == "incomplete"
    column = answer["columns"][1]
    assert (column["label"], column["external"], column["additive"]) == ("Steps", "Insight", True)
    assert answer["columns"][0]["external"] is None
    InsightsResult.model_validate(answer)
    # nothing is known of the five days before, which isn't 0 either
    before = h.ask(db, ana, keys[:1], dataset="module_metrics", period=span, now=None, compare="previous")
    assert before["totals"][keys[0]] == {
        "value": 30, "previous": None, "change": None, "percent": None, "new": False}  # fmt: skip

    with pytest.raises(ValidationFailed):  # nobody else has these numbers, or learns that there are any
        h.ask(db, ben, keys[:1], dataset="module_metrics", period=span, now=None)
    assert "module_metrics" in {d["key"] for d in engine.available(engine.context(db, ana))}
    assert "module_metrics" not in {d["key"] for d in engine.available(engine.context(db, ben))}


def test_amounts_have_one_currency_per_answer(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    install(db, *(extension("metric", key, unit="money") for key in ("rent", "power", "water")))
    for key, currency in (("rent", "EUR"), ("power", "EUR"), ("water", "USD")):
        module.answers[key] = {"values": [{"day": day(0), "value": 12.5}], "currency": currency}
        turn_on(db, ana, key)
    h.run_jobs_inline(dispatched)
    asked = {"dataset": "module_metrics", "period": "last_7", "now": None}
    same = h.ask(db, ana, [metric("rent"), metric("power")], **asked)
    assert (same["currency"], h.totals(same)) == ("EUR", {metric("rent"): 12.5, metric("power"): 12.5})
    with pytest.raises(ValidationFailed):
        h.ask(db, ana, [metric("rent"), metric("water")], **asked)


def test_turning_it_off_deletes_what_the_module_said(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    city = {"type": "string", "title": "City", "required": True}
    install(db, extension("metric", "mood", fields={"city": city}))
    with pytest.raises(ValidationFailed) as refused:
        turn_on(db, ana, "mood")
    assert "settings.city" in str(refused.value.details)
    db.rollback()
    module.answers["mood"] = {"values": [{"day": day(0), "value": 1}]}
    turn_on(db, ana, "mood", city="Bern")
    h.run_jobs_inline(dispatched)
    assert module.calls[0]["body"]["config"] == {"city": "Bern"}
    turn_on(db, ana, "mood", city="Bern")  # the same again asks nothing
    assert h.run_jobs_inline(dispatched) == []
    assert stored(db, "mood", ana)
    turn_on(db, ana, "mood", city="Rome")  # something else is asked anew
    assert not stored(db, "mood", ana)
    assert h.run_jobs_inline(dispatched) == ["completed"]

    extensions.withdraw(db, ana, MODULE_ID, "mood")
    db.commit()
    assert not stored(db, "mood", ana)
    assert preferences.get(db, ana).extensions == {}
    tick.run(only="extensions.due")
    assert h.run_jobs_inline(dispatched) == []


def test_an_answer_that_comes_after_it_was_turned_off_is_dropped(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    install(db, extension("metric", "slow"))

    def meanwhile(body: dict[str, Any]) -> dict[str, Any]:
        extensions.withdraw(db, ana, MODULE_ID, "slow")
        db.commit()
        return {"values": [{"day": day(0), "value": 1}]}

    module.answers["slow"] = meanwhile
    turn_on(db, ana, "slow")
    assert h.run_jobs_inline(dispatched) == ["failed"]
    assert len(module.calls) == 1
    assert not stored(db, "slow", ana)


def test_an_answer_about_a_history_that_was_deleted_meanwhile_is_dropped(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    install(db, extension("metric", "mood"), extension("widget", "card"))
    gone = {"values": [{"day": day(0), "value": 1}]}

    def meanwhile(body: dict[str, Any]) -> dict[str, Any]:
        extensions.forget(db, ana.id)
        jobs.start_over(db, ana.id)
        db.commit()
        module.answers["mood"] = {"values": [{"day": day(0), "value": 2}]}
        return gone

    module.answers["mood"] = meanwhile
    turn_on(db, ana, "mood")
    assert h.run_jobs_inline(dispatched)[-1] == "completed"  # the same job, from the beginning
    assert len(module.calls) == 2
    (row,) = stored(db, "mood", ana)
    assert row.data is not None and row.data["values"] == {day(0): 2}

    def again(body: dict[str, Any]) -> dict[str, Any]:
        extensions.forget(db, ana.id)
        db.commit()
        return {"blocks": [{"type": "text", "text": "You played it 9 times"}]}

    module.answers["card"] = again
    turn_on(db, ana, "card")
    shown = extensions.fetch(db, ana, MODULE_ID, "card", TODAY, TODAY)
    assert (shown["status"], shown["blocks"]) == ("failed", [])
    assert not stored(db, "card", ana)


def test_what_was_said_under_other_restrictions_is_not_shown(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    """A module may have written names into its answer that somebody's account may not see any more."""
    install(db, extension("widget", "card", inputs=["top_artists"]), extension("metric", "mood"))
    module.answers = {"card": {"blocks": [{"type": "text", "text": "Mostly Rude Band"}]},
                      "mood": {"values": [{"day": day(0), "value": 1}]}}  # fmt: skip
    turn_on(db, ana, "card", "top_artists")
    turn_on(db, ana, "mood")
    h.run_jobs_inline(dispatched)
    assert extensions.fetch(db, ana, MODULE_ID, "card", TODAY, TODAY)["status"] == "ready"

    def content() -> dict[str, Any]:
        db.expire_all()
        return extensions.content(db, ana, MODULE_ID, "card", TODAY, TODAY, ask=False)

    assert content()["status"] == "ready"
    ana.restrictions = {"hide_explicit": True}
    db.commit()
    assert (content()["status"], content()["blocks"]) == ("waiting", [])
    assert extensions.row(db, extensions.offered(db, "metric")[0], ana.id, "values") is None
    module.answers["card"] = {"blocks": [{"type": "text", "text": "Nobody yet"}]}
    assert extensions.fetch(db, ana, MODULE_ID, "card", TODAY, TODAY)["blocks"][0]["text"] == "Nobody yet"
    assert len(stored(db, "card", ana)) == 1  # the earlier one is gone
    tick.run(only="extensions.due")
    assert h.run_jobs_inline(dispatched) == ["completed"]
    assert len(stored(db, "mood", ana)) == 1

    def meanwhile(body: dict[str, Any]) -> dict[str, Any]:
        user = db.get(User, ana.id, populate_existing=True)
        assert user is not None
        user.restrictions = {}
        db.commit()
        return {"blocks": [{"type": "text", "text": "Asked as somebody else"}]}

    module.answers["card"] = meanwhile
    yesterday = TODAY - timedelta(days=1)
    assert extensions.fetch(db, ana, MODULE_ID, "card", yesterday, yesterday)["status"] == "failed"


def test_permissions_of_the_module_and_of_the_person(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    admin = h.make_user(db, "root", role="admin")
    install(
        db, extension("metric", "mine", inputs=["top_artists"]), extension("metric", "plain"),
        extension("metric", "heat", scope="server", permission="storage.manage"), granted=("insights:extend",),
    )  # fmt: skip
    found = {e.key: e for e in extensions.declared(db)}
    assert (found["mine"].problem, found["plain"].problem) == ("permission", None)
    with pytest.raises(ValidationFailed):
        extensions.allow(db, ana, MODULE_ID, "mine", inputs=[], settings={})
    with pytest.raises(ValidationFailed):  # not something it asks for
        extensions.allow(db, ana, MODULE_ID, "plain", inputs=["top_artists"], settings={})
    with pytest.raises(NotFound):  # about the server: ana doesn't even hear of it
        extensions.allow(db, ana, MODULE_ID, "heat", inputs=[], settings={})
    assert {e["key"] for e in extensions.listing(db, ana)} == {"mine", "plain"}
    assert {e["key"] for e in extensions.listing(db, admin)} == {"mine", "plain", "heat"}

    module.answers["heat"] = {"values": [{"day": day(0), "value": 41}]}
    tick.run(only="extensions.due")
    assert h.run_jobs_inline(dispatched) == ["completed"]
    (call,) = module.calls
    assert call["user"] is None
    assert (call["body"]["scope"], call["body"]["inputs"]) == ("server", {})
    asked: dict[str, Any] = {"dataset": "module_server_metrics", "period": "last_7", "now": None}
    assert h.totals(h.ask(db, admin, [metric("heat")], **asked)) == {metric("heat"): 41}
    with pytest.raises(Forbidden):
        h.ask(db, ana, [metric("heat")], **asked)
    with pytest.raises(Forbidden):
        h.ask(db, admin, [metric("heat")], via_key=True, **asked)


def test_library_totals_are_the_only_thing_about_the_library_a_number_gets(
    db: Session, module: FakeInsightsModule, dispatched: Queue
) -> None:
    h.small_library(db)
    install(db, extension("metric", "size", scope="server", inputs=["library_totals"]))
    tick.run(only="extensions.due")
    h.run_jobs_inline(dispatched)
    totals = module.calls[0]["body"]["inputs"]["library_totals"]
    # three tracks of 200, 220 and 240 s for each of four artists
    assert totals == {"tracks": 12, "albums": 4, "artists": 4, "duration_ms": 4 * 660_000}


# --- modules that fail ------------------------------------------------------------------------------------------------


def test_a_module_that_fails_keeps_its_last_answer_and_is_asked_less_often(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    install(db, extension("metric", "mood", refresh_hours=1))
    module.answers["mood"] = {"values": [{"day": day(1), "value": 7}]}
    turn_on(db, ana, "mood")
    assert h.run_jobs_inline(dispatched) == ["completed"]
    assert tick.run(only="extensions.due")["extensions.due"] == 0  # not due yet

    module.answers["mood"] = 500
    pauses = []
    for n in range(3):
        (row,) = stored(db, "mood", ana)
        row.expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
        assert tick.run(only="extensions.due")["extensions.due"] == 1
        assert h.run_jobs_inline(dispatched) == ["failed"]
        (row,) = stored(db, "mood", ana)
        assert row.data is not None
        assert row.error is not None
        assert row.error["failures"] == n + 1
        assert row.expires_at is not None
        pauses.append(round((row.expires_at - utcnow()).total_seconds() / 60))
    assert pauses == [15, 30, 60]
    job = db.scalar(select(InsightsJob).order_by(InsightsJob.created_at.desc()).limit(1))
    assert job is not None
    assert job.error == "Insight didn't give an answer."
    answer = h.ask(db, ana, [metric("mood")], dataset="module_metrics", now=None)
    assert h.totals(answer) == {metric("mood"): 7}
    (listed,) = extensions.listing(db, ana)
    assert listed["warning"]["code"] == "module_failed"
    assert listed["computed_at"] is not None


@pytest.mark.parametrize(
    ("spec", "answer", "said"),
    [
        ({}, {"values": [{"day": "yesterday", "value": 1}]}, "values.0.day"),
        ({}, {"values": [{"day": "1999-01-01", "value": 1}]}, "wasn't asked for"),
        ({}, {"values": [{"day": day(0), "value": "7"}]}, "values.0.value"),
        ({}, {"values": [{"day": day(0), "value": 1}, {"day": day(0), "value": 2}]}, "twice"),
        ({"unit": "money"}, {"values": [{"day": day(0), "value": 1}]}, "currency"),
        ({}, {"answer": 42}, "values"),
        ({}, f'{{"values": [{{"day": "{day(0)}", "value": NaN}}]}}'.encode(), "values.0.value"),
        ({}, b"<html>", "not JSON"),
    ],
)
def test_an_answer_that_does_not_fit_is_dropped_whole(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue, spec: dict[str, Any], answer: Any, said: str
) -> None:  # fmt: skip
    install(db, extension("metric", "bad", **spec))
    module.answers["bad"] = answer
    turn_on(db, ana, "bad")
    assert h.run_jobs_inline(dispatched) == ["failed"]
    (row,) = stored(db, "bad", ana)
    assert row.data is None
    assert row.error is not None
    assert said in log(db)
    found = h.ask(db, ana, [metric("bad")], dataset="module_metrics", now=None)
    assert h.totals(found) == {metric("bad"): None}


def test_a_module_is_never_asked_inside_a_transaction(
    db: Session, ana: User, module: FakeInsightsModule
) -> None:
    install(db, extension("widget", "card"), extension("export", "sheet"))
    turn_on(db, ana, "card")
    turn_on(db, ana, "sheet")
    ana.display_name = "Changed"
    db.flush()
    with pytest.raises(RuntimeError, match="commit before"):
        extensions.fetch(db, ana, MODULE_ID, "card", TODAY, TODAY)
    with pytest.raises(RuntimeError, match="commit before"):
        extensions.make_file(db, ana, MODULE_ID, "sheet", {}, title="x")
    assert module.calls == []


def test_nothing_is_asked_while_insights_or_the_module_is_off(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    row = install(db, extension("metric", "mood"), extension("dimension", "tempo"))
    h.song(db, "One")
    turn_on(db, ana, "mood")
    h.set_preferences(db, ana, enabled=False)
    assert h.run_jobs_inline(dispatched) == ["cancelled"]
    h.set_preferences(db, ana, enabled=True)
    row.status = "disabled"
    db.commit()
    assert tick.run(only="extensions.due")["extensions.due"] == 0
    row.status = "enabled"
    db.commit()
    h.set_settings(db, enabled=False)
    assert tick.run(only="extensions.due") == {}
    assert module.calls == []


# --- labels -------------------------------------------------------------------------------------------------------------


def by_title(**labels: Any) -> Any:
    """An answer that gives recordings labels by their title: ``One="fast"``; titles that aren't there get none."""
    given = {title.replace("_", " "): [v] if isinstance(v, str) else v for title, v in labels.items()}
    names = sorted({i for ids in given.values() for i in ids})

    def answer(body: dict[str, Any]) -> dict[str, Any]:
        return {
            "values": [{"id": n, "label": n.capitalize()} for n in names],
            "labels": {r["ref"]: given[r["title"]] for r in body["recordings"] if r["title"] in given},
        }

    return answer


def label_now(dispatched: Queue) -> list[str]:
    tick.run(only="extensions.due")
    return h.run_jobs_inline(dispatched)


def test_labels_of_a_module_group_listening_and_the_library(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    """Fast: One (2 plays) and Two (1); slow: Three (4 plays, hidden from Cleo); Four has no label (1 play)."""
    cleo = h.make_user(db, "cleo", role="restricted", hide_explicit=True)
    songs = {
        t: h.song(db, t, artist=f"By {t}", duration_ms=200_000, explicit=t == "Three")
        for t in ("One", "Two", "Three", "Four")
    }
    for user in (ana, cleo):
        h.listen(
            db, user, h.Listen(songs["One"], noon(1), 180_000), h.Listen(songs["One"], noon(1, 5), 100_000),
            h.Listen(songs["Two"], noon(1, 10), 60_000), h.Listen(songs["Four"], noon(1, 15), 50_000),
            *(h.Listen(songs["Three"], noon(2, 5 * n), 200_000) for n in range(4)),
        )  # fmt: skip
    install(db, extension("dimension", "tempo", label="Tempo"))
    with pytest.raises(ValidationFailed):  # nothing has a label yet
        h.ask(db, ana, dataset="listening_labels", now=None)
    module.answers["tempo"] = by_title(One="fast", Two="fast", Three="slow")
    assert label_now(dispatched) == ["completed"]

    (call,) = module.calls
    assert call["user"] is None
    assert len(call["body"]["recordings"]) == 4
    one = next(r for r in call["body"]["recordings"] if r["title"] == "One")
    assert {k: v for k, v in one.items() if k != "ref"} == {
        "title": "One", "artists": ["By One"], "album": None, "year": None, "duration_ms": 200_000, "isrc": None,
        "musicbrainz_recording_id": None,
    }  # fmt: skip
    assert all(str(s.id) not in call["raw"] for s in songs.values())

    tempo = metric("tempo")
    span = (TODAY - timedelta(days=6), TODAY)
    asked: dict[str, Any] = {"dataset": "listening_labels", "period": span, "now": None}
    answer = h.ask(db, ana, ["plays", "listened_ms", "recordings"], [tempo], **asked)
    assert h.rows(answer, "plays") == {"slow": 4, "fast": 3, None: 1}
    assert h.rows(answer, "listened_ms") == {"slow": 800_000, "fast": 340_000, None: 50_000}
    assert h.rows(answer, "recordings") == {"slow": 1, "fast": 2, None: 1}
    assert h.totals(answer) == {"plays": 8, "listened_ms": 1_190_000, "recordings": 4}
    assert answer["rows"][1]["keys"][tempo]["label"] == "Fast"
    assert answer["columns"][0]["external"] == "Insight"
    assert answer["coverage"] == [{"key": tempo, "known": 7, "total": 8, "of": "plays", "since": None}]

    hers = h.ask(db, cleo, ["plays"], [tempo], **asked)
    assert h.rows(hers, "plays") == {"fast": 3, None: 1}
    assert h.totals(hers) == {"plays": 4}
    assert [w["count"] for w in hers["warnings"] if w["code"] == "hidden"] == [1]

    fast = {"field": tempo, "op": "eq", "value": "fast"}
    by_month = h.ask(db, ana, ["plays"], ["month"], filters=fast, **asked)
    assert sum(v or 0 for v in h.rows(by_month, "plays").values()) == 3
    behind = h.tracks_behind(db, ana, ItemsRequest.model_validate(
        {"dataset": "listening_labels", "filters": fast, "period": {"preset": "last_7"}}), now=None)  # fmt: skip
    assert [(i["title"], i["values"]["plays"]) for i in behind["items"]] == [("One", 2), ("Two", 1)]

    library = h.ask(db, ana, ["tracks", "duration_ms"], [tempo], dataset="library_labels", now=None)
    assert h.rows(library, "tracks") == {"fast": 2, "slow": 1, None: 1}
    assert h.rows(library, "duration_ms") == {"fast": 400_000, "slow": 200_000, None: 200_000}
    hers = h.ask(db, cleo, ["tracks"], [tempo], dataset="library_labels", now=None)
    assert h.rows(hers, "tracks") == {"fast": 2, None: 1}
    unlabelled = {"dataset": "library_labels", "filters": {"field": tempo, "op": "empty"}}
    behind = h.tracks_behind(db, ana, ItemsRequest.model_validate(unlabelled), now=None)
    assert [i["title"] for i in behind["items"]] == ["Four"]


def test_a_recording_can_have_several_labels_when_the_manifest_says_so(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    for title in ("One", "Two"):
        h.song(db, title)
    install(db, extension("dimension", "mood", multiple=True), extension("dimension", "single"))
    module.answers["mood"] = by_title(One=["calm", "dark"], Two="calm")
    module.answers["single"] = by_title(One=["calm", "dark"])
    assert sorted(label_now(dispatched)) == ["completed", "failed"]
    assert "at most 1 different label for a recording" in log(db)
    mood = metric("mood")

    def tracks(*dimensions: str, **query: Any) -> dict[str, Any]:
        return h.ask(db, ana, ["tracks"], dimensions, dataset="library_labels", now=None, **query)

    answer = tracks(mood)
    assert h.rows(answer, "tracks") == {"calm": 2, "dark": 1}
    assert h.totals(answer) == {"tracks": 2}
    calm, dark = ({"field": mood, "op": "eq", "value": v} for v in ("calm", "dark"))
    assert h.totals(tracks(filters=dark)) == {"tracks": 1}
    assert h.totals(tracks(filters={"all": [calm, {"not": dark}]})) == {"tracks": 1}
    assert h.totals(tracks(filters={"field": mood, "op": "ne", "value": "dark"})) == {"tracks": 1}


def test_labels_follow_the_library_and_are_asked_again_in_rounds(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extensions, "LABEL_BATCH", 2)
    songs = [h.song(db, f"Song {n}") for n in range(5)]
    install(db, extension("dimension", "tempo", refresh_hours=48))
    module.answers["tempo"] = by_title(**{f"Song_{n}": "fast" for n in range(5)})
    assert label_now(dispatched) == ["completed"]
    assert [len(b["recordings"]) for b in module.asked("tempo")] == [2, 2, 1]
    tempo = next(e for e in extensions.offered(db) if e.key == "tempo")
    assert len(extension_data.labels_of(db, tempo)) == 5

    def names() -> InsightsExtensionResult:
        return next(r for r in stored(db, "tempo") if r.params_hash == "labels")

    module.calls.clear()
    assert label_now(dispatched) == []  # nothing is due for an hour
    late, gone = h.song(db, "Late"), songs[0].id
    db.delete(db.get(Track, gone))
    names().expires_at = utcnow()
    db.commit()
    assert label_now(dispatched) == ["completed"]
    assert [r["title"] for b in module.asked("tempo") for r in b["recordings"]] == ["Late"]
    found = extension_data.labels_of(db, tempo)
    assert found[str(late.id)] == []
    assert str(gone) not in found
    assert len(found) == 5

    module.calls.clear()  # two days later everything is asked again, and has other names
    row = names()
    row.data = {**(row.data or {}), "until": (utcnow() - timedelta(minutes=1)).isoformat()}
    row.expires_at = utcnow()
    db.commit()
    module.answers["tempo"] = by_title(**{f"Song_{n}": "quick" for n in range(5)}, Late="quick")
    assert label_now(dispatched) == ["completed"]
    assert sum(len(b["recordings"]) for b in module.asked("tempo")) == 5
    answer = h.ask(db, ana, ["tracks"], [metric("tempo")], dataset="library_labels", now=None)
    assert h.rows(answer, "tracks") == {"quick": 5}
    assert extension_data.dimensions(db)[metric("tempo")][1].values == (("quick", "Quick"),)


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ({"values": [{"id": "a", "label": "A"}], "labels": {"r99": ["a"]}}, "wasn't sent"),
        ({"labels": {"r1": ["nobody"]}}, "isn't in values"),
        ({"values": [{"id": f"v{n}", "label": f"V{n}"} for n in range(51)]}, "values"),
        ({"values": [{"id": "Not An Id", "label": "A"}]}, "values.0.id"),
        ({"values": [{"id": "a", "label": "<b></b>"}]}, "empty"),
    ],
)
def test_labels_that_do_not_fit(
    db: Session, module: FakeInsightsModule, dispatched: Queue, answer: dict[str, Any], said: str
) -> None:
    h.song(db, "One")
    install(db, extension("dimension", "tempo"))
    module.answers["tempo"] = answer
    assert label_now(dispatched) == ["failed"]
    assert said in log(db)
    assert extension_data.dimensions(db) == {}


def test_a_large_library_is_labelled_a_part_at_a_time(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3,000 recordings in jobs of at most 2,000, and a question about all of them."""
    made = [{"id": uuid.uuid4(), "title": f"T{n}", "title_normalized": f"t{n}", "duration_ms": 1000} for n in range(3000)]  # fmt: skip
    db.execute(Track.__table__.insert(), made)
    db.commit()
    monkeypatch.setattr(extensions, "MAX_PER_JOB", 2000)
    install(db, extension("dimension", "half"))
    module.answers["half"] = lambda body: {
        "values": [{"id": "even", "label": "Even"}, {"id": "odd", "label": "Odd"}],
        "labels": {r["ref"]: ["odd" if int(r["title"][1:]) % 2 else "even"] for r in body["recordings"]},
    }
    assert label_now(dispatched) == ["completed"]
    assert len(module.calls) == 10
    half = metric("half")
    partly = h.ask(db, ana, ["tracks"], [half], dataset="library_labels", now=None)
    assert h.totals(partly) == {"tracks": 3000}
    assert partly["coverage"][0]["known"] == 2000
    assert label_now(dispatched) == ["completed"]
    assert len(module.calls) == 15
    done = h.ask(db, ana, ["tracks"], [half], dataset="library_labels", now=None)
    assert h.rows(done, "tracks") == {"even": 1500, "odd": 1500}
    assert done["coverage"] == []
    assert (db.scalar(select(func.count()).select_from(InsightsExtensionResult)) or 0) <= 257


# --- widgets and reports --------------------------------------------------------------------------------------------------

CHART: dict[str, Any] = {
    "type": "chart", "chart": "line", "title": "Sleep", "unit": "ms", "along": "day",
    "points": [day(2), day(1), day(0)], "series": [{"label": "Asleep", "values": [28_800_000, None, 25_200_000]}],
}  # fmt: skip


def test_a_widget_is_waiting_then_there_then_stale(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    install(db, extension("widget", "sleep", label="Sleep", refresh_hours=1))
    first, last = TODAY - timedelta(days=6), TODAY

    def look() -> dict[str, Any]:
        found = extensions.content(db, ana, MODULE_ID, "sleep", first, last)
        db.commit()
        return found

    assert look()["status"] == "not_allowed"
    turn_on(db, ana, "sleep")
    waiting = look()
    assert (waiting["status"], waiting["blocks"]) == ("waiting", [])
    assert waiting["job_id"] is not None
    assert look()["job_id"] == waiting["job_id"]  # asked once
    stats = {"type": "stats", "items": [{"label": "Average", "value": "7 h 30 min"}]}
    module.answers["sleep"] = {"title": "How <b>you</b> slept", "blocks": [stats, CHART]}
    assert h.run_jobs_inline(dispatched) == ["completed"]
    assert module.calls[0]["body"] == {
        "version": 1, "kind": "widget", "scope": "personal", "config": {}, "from": day(6), "to": day(0), "inputs": {},
        "withheld": [],
    }  # fmt: skip

    ready = look()
    shown = {k: ready[k] for k in ("status", "stale", "title", "job_id", "warning")}
    assert shown == {
        "status": "ready", "stale": False, "title": "How you slept", "job_id": None, "warning": None}  # fmt: skip
    assert ready["blocks"][0]["items"][0]["value"] == "7 h 30 min"
    result = InsightsResult.model_validate(ready["blocks"][1]["result"])
    assert [r.values["series_0"].value for r in result.rows] == [28_800_000, None, 25_200_000]
    assert (result.columns[0].grain, result.columns[1].unit, result.columns[1].external) == ("day", "ms", "Insight")  # fmt: skip

    (row,) = stored(db, "sleep", ana)
    row.expires_at = utcnow()
    db.commit()
    module.answers["sleep"] = httpx.ConnectError("down")
    stale = look()
    assert (stale["status"], stale["stale"]) == ("ready", True)
    assert h.run_jobs_inline(dispatched) == ["failed"]
    failed = look()
    assert (failed["status"], failed["job_id"]) == ("ready", None)
    assert failed["warning"]["code"] == "module_failed"
    db.execute(ModulePermission.__table__.delete())
    db.commit()
    off = look()
    assert (off["status"], off["blocks"]) == ("off", [])
    db.delete(db.get(Module, MODULE_ID))
    db.commit()
    assert look()["status"] == "gone"
    assert not stored(db, "sleep", ana)


def test_a_report_that_is_being_made_has_the_module_asked_at_once(
    db: Session, ana: User, module: FakeInsightsModule
) -> None:
    admin = h.make_user(db, "root", role="admin")
    install(db, extension("report", "power", scope="server", permission="system.manage"))
    module.answers["power"] = {"blocks": [{"type": "text", "text": "All\nwell"}]}

    def fetch(user: User, back: int = 0) -> dict[str, Any]:
        return extensions.fetch(db, user, MODULE_ID, "power", TODAY - timedelta(days=back), TODAY)

    db.commit()
    made = fetch(admin)
    assert (made["status"], made["blocks"]) == ("ready", [{"type": "text", "text": "All\nwell"}])
    assert fetch(admin)["status"] == "ready"
    assert [c["path"] for c in module.calls] == ["/sonara/v1/insights/power/document"]
    assert fetch(ana)["status"] == "not_allowed"
    module.answers["power"] = 503
    other = fetch(admin, back=1)
    assert (other["status"], other["warning"]["code"]) == ("failed", "module_failed")


NAMES = {**CHART, "along": "name", "chart": "donut"}


@pytest.mark.parametrize(
    ("block", "said"),
    [
        ({"type": "link", "text": "Go", "href": "https://example.com"}, "blocks.0"),
        ({"type": "button", "text": "Go", "action": "x"}, "blocks.0"),
        ({"type": "list", "items": [{"title": "One", "href": "https://example.com"}]}, "no links"),
        ({"type": "list", "items": [{"title": "One", "track_id": str(uuid.uuid4())}]}, "no track ids"),
        ({**CHART, "along": "name"}, "along time"),
        ({**CHART, "points": [day(0), day(1), day(2)]}, "in their order"),
        ({**CHART, "series": [{"label": "A", "values": [1]}]}, "one value per point"),
        ({**CHART, "unit": "bananas"}, "one of"),
        ({**NAMES, "series": [{"label": "A", "values": [1, -1, 2]}]}, "negative"),
        ({**NAMES, "series": [{"label": "A", "values": [1, 1, 2]}, {"label": "B", "values": [1, 1, 2]}]}, "1 series"),
        ({"type": "chart", "chart": "script", "points": ["a"], "series": []}, "blocks.0"),
    ],
)  # fmt: skip
def test_blocks_that_have_no_place_in_a_report(
    db: Session, ana: User, module: FakeInsightsModule, block: dict[str, Any], said: str
) -> None:
    install(db, extension("report", "bad"))
    turn_on(db, ana, "bad")
    module.answers["bad"] = {"blocks": [block]}
    assert extensions.fetch(db, ana, MODULE_ID, "bad", TODAY, TODAY)["status"] == "failed"
    assert said in log(db)


# --- charges ----------------------------------------------------------------------------------------------------------------


def test_charges_are_kept_as_the_module_reports_them(
    db: Session, module: FakeInsightsModule, dispatched: Queue
) -> None:
    provider = StorageProvider(
        name="Backblaze of Ana", kind="s3", flavor="b2", endpoint_url="https://secret.example"
    )
    db.add(provider)
    install(db, extension("billing", "bills"))
    ref = str(provider.id)
    module.answers["bills"] = {"charges": [
        {"provider": ref, "from": day(40), "to": day(11), "amount": 4.2, "currency": "USD", "final": True},
        {"provider": ref, "from": day(10), "to": day(0), "amount": 1.25, "currency": "USD"}]}  # fmt: skip
    tick.run(only="extensions.due")
    assert h.run_jobs_inline(dispatched) == ["completed"]
    (call,) = module.calls
    assert call["body"]["providers"] == [{"ref": ref, "kind": "s3", "flavor": "b2"}]
    assert "Backblaze" not in call["raw"]
    assert "secret" not in call["raw"]
    found = [
        (c["from"], c["amount"], c["currency"], c["final"], c["module_name"]) for c in extensions.billing(db)
    ]
    assert found == [(day(10), 1.25, "USD", False, "Insight"), (day(40), 4.2, "USD", True, "Insight")]

    (row,) = stored(db, "bills")
    row.expires_at = utcnow()
    db.commit()
    unknown = {"provider": str(uuid.uuid4()), "from": day(1), "to": day(0), "amount": 1, "currency": "USD"}
    module.answers["bills"] = {"charges": [unknown]}
    tick.run(only="extensions.due")
    assert h.run_jobs_inline(dispatched) == ["failed"]
    assert len(extensions.billing(db)) == 2  # what was known stays


# --- files ------------------------------------------------------------------------------------------------------------------


def test_a_module_writes_a_file_of_what_the_person_sees(
    db: Session, ana: User, module: FakeInsightsModule
) -> None:
    track = h.song(db, "One", duration_ms=200_000)
    h.listen(db, ana, h.Listen(track, noon(1)), h.Listen(track, noon(1, 5)))
    install(db, extension("export", "sheet", file="xlsx", label="Spreadsheet"))
    result = h.ask(db, ana, ["plays"], ["day"], period="last_7", now=None)
    db.commit()
    assert [(f["key"], f["file"], f["allowed"]) for f in extensions.export_formats(db, ana)] == [
        ("sheet", "xlsx", False)
    ]

    def make(
        answer: Any = None, title: str = "My <i>week</i>", table: Any = result
    ) -> extensions.ExportedFile:
        module.answers["sheet"] = answer
        return extensions.make_file(db, ana, MODULE_ID, "sheet", table, title=title)

    with pytest.raises(Forbidden):
        make()
    assert module.calls == []
    turn_on(db, ana, "sheet")
    made = make({"base64": base64.b64encode(b"PK\x03\x04").decode()})
    assert (made.content, made.extension) == (b"PK\x03\x04", "xlsx")
    assert "spreadsheet" in made.media_type
    body = module.calls[0]["body"]
    assert (body["title"], body["totals"]) == ("My week", {"plays": 2})
    assert [c["label"] for c in body["columns"]] == ["Day", "Plays"]
    assert [row[1] for row in body["rows"]] == [2, 0]  # from the first known play on
    assert str(track.id) not in json.dumps(body)
    assert make({"text": "a,b"}).content == b"a,b"

    for answer in ({}, {"text": "a", "base64": "YQ=="}, {"base64": "%%"}, {"text": ""}):
        with pytest.raises(extensions.ExtensionFailed):
            make(answer)


@pytest.mark.parametrize("names", [False, True])
def test_a_module_writes_no_file_about_other_people(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue, names: bool
) -> None:
    """Who received how much, on which of their devices, and what one of them received: not for a module, with names or
    with Person 1 instead. What the server sent in all may go."""
    boss = h.make_user(db, "boss", role="admin")
    infra.sent(
        db, infra.D, user=ana, device=h.make_device(db, ana, "Pocket", "mobile").id, exact=3 * infra.MB
    )
    install(db, extension("export", "sheet", file="csv", label="Spreadsheet"))
    turn_on(db, boss, "sheet")
    module.answers["sheet"] = {"text": "a,b"}
    week = {
        "dataset": "traffic",
        "metrics": ["bytes"],
        "period": {"from": infra.day(6).isoformat(), "to": infra.D.isoformat()},
    }
    about_ana = {"all": [{"not": {"field": "person", "op": "ne", "value": str(ana.id)}}]}

    def ask(**more: Any) -> tuple[Any, exports.Ask]:
        query = {**week, **more}
        wanted = {"kind": "query", "format": "module", "query": query, "names": names,
                  "module": {"module_id": MODULE_ID, "key": "sheet"}}  # fmt: skip
        return engine.context(db, boss, now=h.NOW), exports.Ask.model_validate(wanted)

    for more in ({"dimensions": ["person"]}, {"dimensions": ["day", "device"]},
                 {"dimensions": ["day"], "filters": about_ana}):  # fmt: skip
        with pytest.raises(Forbidden, match="other people"):
            exports.create(*ask(**more))
        ctx, asked = ask(**more)
        assert asked.query is not None
        answer = engine.answer(ctx, asked.query)
        db.commit()
        with pytest.raises(Forbidden, match="other people"):
            extensions.make_file(db, boss, MODULE_ID, "sheet", answer, title="Week")
    assert module.calls == []

    row = exports.create(*ask(dimensions=["day"]))
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.refresh(row)
    assert (row.status, len(module.calls)) == ("ready", 1)


# --- cleaning up ------------------------------------------------------------------------------------------------------------


def test_what_nobody_needs_is_forgotten(
    db: Session, ana: User, module: FakeInsightsModule, dispatched: Queue
) -> None:
    kept = [extension("metric", "mood"), extension("widget", "card")]
    row = install(db, *kept, extension("metric", "other"))
    module.answers = {
        "mood": {"values": []}, "other": {"values": []}, "card": {"blocks": [{"type": "divider"}]}}  # fmt: skip
    for key in ("mood", "other", "card"):
        turn_on(db, ana, key)
    h.run_jobs_inline(dispatched)
    extensions.fetch(db, ana, MODULE_ID, "card", TODAY, TODAY)
    assert tick.run(only="extensions.tidy")["extensions.tidy"] == 0
    (card,) = stored(db, "card", ana)
    card.computed_at = utcnow() - timedelta(days=15)
    row.manifest = {"insights_extensions": kept}
    db.commit()
    assert tick.run(only="extensions.tidy")["extensions.tidy"] == 2
    assert stored(db, "mood", ana)
    assert not stored(db, "card", ana)
    assert not stored(db, "other", ana)
    assert extensions.forget(db, ana.id) == 1


def test_days_are_the_persons(db: Session, module: FakeInsightsModule, dispatched: Queue) -> None:
    """Somebody fourteen hours ahead is asked about their today."""
    eve = h.make_user(db, "eve", tz="Pacific/Kiritimati")
    install(db, extension("metric", "mood", first_days=1))
    turn_on(db, eve, "mood")
    h.run_jobs_inline(dispatched)
    today = utcnow().astimezone(ZoneInfo("Pacific/Kiritimati")).date()
    assert module.calls[0]["body"]["to"] == today.isoformat()
