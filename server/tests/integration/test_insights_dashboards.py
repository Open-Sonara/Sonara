"""Phase 43: dashboards. Making, changing, ordering, copying; the limits; what is checked when one is saved and what only
shows softly later; the data of all widgets in one go; templates; files for another person or server."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.models import Artist, InsightsDashboard, User
from sonara.services.insights import dashboards, merges, widget_answers, widgets
from sonara.services.insights.query import Context, Period, context
from tests import insights_helpers as h
from tests.insights_helpers import NOW, Fact

pytestmark = pytest.mark.integration

D = date(2026, 3, 10)
PLAYS = {"dataset": "test_facts", "metrics": ["plays"]}
STAT = {"id": "a", "type": "stat", "query": PLAYS}
COLORS = {"id": "b", "type": "bar", "query": {**PLAYS, "dimensions": ["color"]}}
FACTS = (Fact(D, "red", 3), Fact(D, "blue", 2, size="large"), Fact(date(2026, 1, 5), "red", 40))


def page(*shown: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"sections": [{"title": "One", "widgets": list(shown)}], "period": {"preset": "last_30"}, **more}


def ctx_of(db: Session, user: User, **more: Any) -> Context:
    return context(db, user, now=NOW, **more)


def made(db: Session, user: User, *shown: dict[str, Any], **more: Any) -> InsightsDashboard:
    row = dashboards.create(ctx_of(db, user), name="Mine", config=page(*(shown or (STAT, COLORS)), **more))
    db.commit()
    return row


def fields(exc: pytest.ExceptionInfo[ValidationFailed]) -> dict[str, list[str]]:
    return (exc.value.details or {})["fields"]


def shown(answer: dict[str, Any]) -> dict[str, Any]:
    return {w["id"]: w for w in answer["widgets"]}


def plays(widget: dict[str, Any]) -> Any:
    return widget["result"]["totals"]["plays"]["value"]


# --- making and changing --------------------------------------------------------------------------------------------------


def test_made_changed_ordered_copied_and_deleted(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    with h.facts(*FACTS), h.recorded_signals() as seen:
        ctx = ctx_of(db, ana)
        one, two = made(db, ana), made(db, ana, STAT)
        assert (one.position, two.position, one.version, one.is_default) == (0, 1, 1, False)
        changed = dashboards.update_dashboard(
            ctx, one.id, version=1, name="  My   month ", config=page(COLORS, STAT)
        )
        assert changed.version == 2 and changed.name == "My month"
        assert [w["id"] for w in changed.config["sections"][0]["widgets"]] == ["b", "a"]
        with pytest.raises(Conflict) as stale:  # another device had the first version open
            dashboards.update_dashboard(ctx, one.id, version=1, name="Old")
        assert stale.value.details == {"current_version": 2}

        dashboards.set_default(ctx, one.id)
        dashboards.set_default(ctx, two.id)
        db.expire_all()
        assert [d.is_default for d in dashboards.listing(db, ana)] == [False, True]
        assert [d.id for d in dashboards.order(ctx, [two.id])] == [two.id, one.id]
        copy = dashboards.duplicate(ctx, one.id)
        assert copy.name == "My month (copy)" and copy.config == one.config and copy.position == 2
        assert copy.id != one.id and not copy.is_default

        for theirs in (lambda: dashboards.get(db, ben, one.id), lambda: dashboards.delete(ctx_of(db, ben), one.id),
                       lambda: dashboards.duplicate(ctx_of(db, ben), one.id)):  # fmt: skip
            with pytest.raises(NotFound):
                theirs()
        assert dashboards.listing(db, ben) == []
        dashboards.delete(ctx, one.id)
        assert [d.id for d in dashboards.listing(db, ana)] == [two.id, copy.id]
        assert [s.version for s in seen.of("dashboard_updated")][:3] == [1, 1, 2]
        assert seen.of("dashboard_updated")[-1].deleted


def test_limits(db: Session) -> None:
    ana = h.make_user(db, "ana")
    h.set_settings(db, max_dashboards=2)
    with h.facts():
        first = made(db, ana)
        made(db, ana)
        for again in (lambda: made(db, ana), lambda: dashboards.duplicate(ctx_of(db, ana), first.id),
                      lambda: dashboards.from_template(ctx_of(db, ana), "personal_overview")):  # fmt: skip
            with pytest.raises(Conflict, match="You can keep 2 dashboards"):
                again()
        many = [{**STAT, "id": f"w{n}"} for n in range(41)]
        with pytest.raises(ValidationFailed, match="at most 40 widgets"):
            dashboards.read_config({"sections": [{"widgets": many[:20]}, {"widgets": many[20:]}]})
        assert len(dashboards.read_config({"sections": [{"widgets": many[:40]}]}).widgets) == 40


def test_what_is_wrong_is_named_with_its_widget(db: Session) -> None:
    ana = h.make_user(db, "ana")
    nobody = str(uuid.uuid4())
    artist = {"field": "artist", "op": "eq", "value": nobody}
    with h.facts():
        for config, place in (
            (page(STAT, {**COLORS, "query": {**PLAYS, "dimensions": ["mood"]}}), "config.sections[0].widgets[1].query.dimensions[0]"),
            (page({**COLORS, "type": "donut", "query": {**PLAYS, "dimensions": ["tag"]}}), "config.sections[0].widgets[0].type"),
            (page({**STAT, "query": {"dataset": "storage_of_ana", "metrics": ["x"]}}), "config.sections[0].widgets[0].query.dataset"),
            (page({"id": "c", "type": "bar", "preset": "nope"}), "config.sections[0].widgets[0].preset"),
            (page({**STAT, "filters": artist}), "config.sections[0].widgets[0].filters"),
            (page({**STAT, "query": {**PLAYS, "filters": artist}}), "config.sections[0].widgets[0].query.filters"),
            (page({**STAT, "filters": {"all": [{"field": "length", "op": "gt", "value": "x"}]}}), "config.sections[0].widgets[0].filters.all[0].value"),
            (page({**STAT, "period": {"from": "2999-01-01", "to": "2999-01-02"}}), "config.sections[0].widgets[0].period"),
            (page({**STAT, "options": {"metric": "time"}}), "config.sections[0].widgets[0].options.metric"),
            (page(STAT, {**COLORS, "id": "a"}), "config.sections[0].widgets[1].id"),
            (page(STAT, filters={"field": "nope", "op": "eq", "value": 1}), "config.filters"),
            (page(STAT, filters={"all": [{"field": "size", "op": "eq", "value": "small"}, artist]}), "config.filters.all[1]"),
            (page(STAT, columns=5), "config.columns"),
        ):  # fmt: skip
            with pytest.raises(ValidationFailed) as exc:
                dashboards.create(ctx_of(db, ana), name="x", config=config)
            assert list(fields(exc)) == [place], config
        with pytest.raises(ValidationFailed) as unnamed:
            dashboards.create(ctx_of(db, ana), name="   ")
        assert list(fields(unnamed)) == ["name"]
        with pytest.raises(Forbidden, match="Secret"):
            dashboards.create(
                ctx_of(db, ana), name="x", config=page({**STAT, "query": {**PLAYS, "metrics": ["secret"]}})
            )
    assert db.scalars(select(InsightsDashboard)).all() == []


def test_a_widget_that_stopped_working_does_not_keep_the_others_from_moving(db: Session) -> None:
    """An artist is deleted: the widget about them stays as it is and says so, and the dashboard can still be changed."""
    ana = h.make_user(db, "ana")
    alpha = h.make_artist(db, "Alpha")
    about = {
        "id": "c",
        "type": "stat",
        "filters": {"field": "artist", "op": "eq", "value": str(alpha.id)},
        "query": PLAYS,
    }
    with h.facts(Fact(D, n=2, artist=str(alpha.id)), Fact(D, n=5)):
        row = made(db, ana, STAT, about)
        assert plays(shown(dashboards.data(ctx_of(db, ana), row))["c"]) == 2
        assert dashboards.out(ctx_of(db, ana), row)["labels"] == {str(alpha.id): "Alpha"}
        db.delete(db.get(Artist, alpha.id))
        db.commit()
        seen = dashboards.out(ctx_of(db, ana), row)
        gone = {"field": "artist", "entity": "artist", "id": str(alpha.id)}
        assert seen["missing"] == [{"widget": "c", **gone}] and seen["labels"] == {}
        answer = shown(dashboards.data(ctx_of(db, ana), row, fresh=True))["c"]
        assert answer["state"] == "ready" and answer["missing"] == [gone]
        moved = dashboards.update_dashboard(ctx_of(db, ana), row.id, version=1, config=page(about, STAT))
        assert moved.version == 2
        wider = {
            **about,
            "filters": {"all": [about["filters"], {"field": "size", "op": "eq", "value": "small"}]},
        }
        with pytest.raises(ValidationFailed, match="no longer in your library"):  # changed: checked again
            dashboards.update_dashboard(ctx_of(db, ana), row.id, version=2, config=page(wider, STAT))


def test_ids_follow_a_merge(db: Session) -> None:
    ana = h.make_user(db, "ana")
    old, new = h.make_artist(db, "Alfa"), h.make_artist(db, "Alpha")
    with h.facts():
        row = made(db, ana, {**STAT, "filters": {"field": "artist", "op": "eq", "value": str(old.id)}})
        merges.merged(db, "artist", old.id, new.id)
        db.commit()
        db.refresh(row)
        assert row.config["sections"][0]["widgets"][0]["filters"]["value"] == str(new.id) and row.version == 1


# --- the data -------------------------------------------------------------------------------------------------------------


def test_all_widgets_in_one_go_each_with_its_own_error(db: Session) -> None:
    ana = h.make_user(db, "ana")
    text = {"id": "t", "type": "text", "options": {"text": "**Hello**"}}
    secret = {"id": "s", "type": "stat", "query": {**PLAYS, "metrics": ["secret"]}}
    with h.facts(*FACTS) as ds:
        row = made(db, ana, STAT, COLORS, text)
        row.config = page(STAT, secret, COLORS, text, {"id": "p", "type": "bar", "preset": "gone"},
                          {**STAT, "id": "x", "query": {"dataset": "not_there", "metrics": ["n"]}})  # fmt: skip
        answer = dashboards.data(ctx_of(db, ana), row)
        found = shown(answer)
        assert [w["id"] for w in answer["widgets"]] == ["a", "s", "b", "t", "p", "x"] and answer[
            "waiting"
        ] == []
        assert plays(found["a"]) == 5  # 3 red and 2 blue in March, not the 40 of January
        assert h.rows(found["b"]["result"], "plays") == {"red": 3, "blue": 2}
        assert found["t"]["state"] == "ready" and found["t"]["result"] is None
        assert found["t"]["title"] == "" != found["b"]["title"]  # only its own title stands above a text
        assert {k: found[k]["error"]["code"] for k in "spx"} == {
            "s": "forbidden", "p": "validation_error", "x": "validation_error"}  # fmt: skip
        assert answer["period"]["from"] == "2026-02-17" and answer["period"]["to"] == "2026-03-18"

        runs = ds.runs
        again = shown(dashboards.data(ctx_of(db, ana), row))
        assert ds.runs == runs and again["a"]["result"]["cached"] and not found["a"]["result"]["cached"]
        dashboards.data(ctx_of(db, ana), row, fresh=True)
        assert ds.runs > runs


def test_period_comparison_and_filters_of_the_page_and_of_a_widget(db: Session) -> None:
    ana = h.make_user(db, "ana")
    h.set_preferences(db, ana, default_period="lifetime")
    own = {**STAT, "id": "o", "period": {"from": "2026-01-01", "to": "2026-01-31"}, "compare": "none",
           "filters": {"field": "color", "op": "eq", "value": "red"}}  # fmt: skip
    small = {"field": "size", "op": "eq", "value": "small"}
    with h.facts(*FACTS):
        row = dashboards.create(ctx_of(db, ana), name="x", config={"sections": [{"widgets": [STAT, own]}]})
        assert (
            plays(shown(dashboards.data(ctx_of(db, ana), row))["a"]) == 45
        )  # no period: what their pages open with
        found = shown(
            dashboards.data(
                ctx_of(db, ana), row, period=Period(preset="last_30"), compare="previous", also=small
            )
        )
        assert plays(found["a"]) == 3 and found["a"]["result"]["totals"]["plays"]["previous"] == 0
        assert plays(found["o"]) == 40 and "previous" not in found["o"]["result"]["totals"]["plays"]
        assert found["o"]["query"]["filters"] == {"all": [own["filters"], small]}


def test_a_filter_some_widgets_do_not_know(db: Session) -> None:
    """Listening per day knows no color: that widget shows all its days and says that the filter doesn't apply."""
    ana = h.make_user(db, "ana")
    h.days(db, ana, {D: 4})
    per_day = {"id": "d", "type": "stat", "query": {"dataset": "history_days", "metrics": ["plays"]}}
    with h.facts(*FACTS):
        row = made(db, ana, STAT, per_day, filters={"field": "color", "op": "eq", "value": "red"})
        found = shown(dashboards.data(ctx_of(db, ana), row))
        assert plays(found["a"]) == 3 and found["a"]["notes"] == []
        assert plays(found["d"]) == 4
        assert found["d"]["notes"] == [
            "The filter by Color doesn't apply here: Listening per day doesn't know it."
        ]


def test_a_request_that_runs_out_of_time_gives_what_it_has(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    ana = h.make_user(db, "ana")
    with h.facts(*FACTS) as ds:
        row = made(db, ana)
        dashboards.data(ctx_of(db, ana), row, ids=["b"])
        clock = SimpleNamespace(monotonic=iter([0.0, 100.0]).__next__)
        monkeypatch.setattr(widget_answers, "time", clock)
        answer = widget_answers.answers(ctx_of(db, ana), dashboards.stored(row).widgets,
                                        dashboards.frame_of(ctx_of(db, ana), dashboards.stored(row)), budget_s=1)  # fmt: skip
        monkeypatch.undo()
        assert [w["state"] for w in answer] == [
            "waiting",
            "ready",
        ]  # the cached one is there although it is the second
        ds.cost = 10**9
        big = shown(dashboards.data(ctx_of(db, ana), row, fresh=True))["a"]
        assert big["error"]["code"] == "query_too_heavy" and big["error"]["details"]["can_queue"]


def test_a_dataset_that_breaks_takes_only_its_widget_along(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    ana = h.make_user(db, "ana")
    h.days(db, ana, {D: 4})
    with h.facts(*FACTS) as ds:
        row = made(
            db,
            ana,
            STAT,
            {"id": "d", "type": "stat", "query": {"dataset": "history_days", "metrics": ["plays"]}},
        )

        def broken(*_: Any) -> None:
            raise RuntimeError("secret detail")

        monkeypatch.setattr(ds, "run", broken)
        found = shown(dashboards.data(ctx_of(db, ana), row))
        assert found["a"]["error"] == {
            "code": "internal_error",
            "message": widget_answers.NOT_COUNTED,
            "details": None,
        }
        assert plays(found["d"]) == 4


def test_each_person_sees_their_own_plays_and_nobody_elses(db: Session) -> None:
    """Also an administrator. A person without any play has no zeros; totals stay theirs under library restrictions (the
    tracks behind them don't, see ``test_insights_query_security.py``)."""
    library = h.small_library(db)
    child, admin = (
        h.make_user(db, "kim", role="restricted", hide_explicit=True),
        h.make_user(db, "root", role="admin"),
    )
    h.listen(
        db, child, h.Listen(library["Delta 1"], D), h.Listen(library["Delta 3"], D)
    )  # the second is explicit
    per_day = {"id": "d", "type": "stat", "query": {"dataset": "history_days", "metrics": ["plays"]}}
    for person, expected in ((child, 2), (admin, None)):
        row = made(db, person, per_day)
        assert plays(shown(dashboards.data(ctx_of(db, person), row))["d"]) == expected


# --- templates ------------------------------------------------------------------------------------------------------------


def test_templates_give_what_is_there_and_say_what_is_not(db: Session) -> None:
    ana, admin = h.make_user(db, "ana"), h.make_user(db, "root", role="admin")
    h.days(db, ana, {D: 4})
    found = {t["key"]: t for t in dashboards.templates(ctx_of(db, ana))}
    personal = found["personal_overview"]
    assert personal["available"] and {"Listening time", "Plays", "Listening calendar"} <= set(
        personal["widgets"]
    )
    row, left_out = dashboards.from_template(ctx_of(db, ana), "personal_overview", "Me")
    assert row.name == "Me" and row.template_key == "personal_overview"
    assert {w["title"] for w in left_out} == {w["title"] for w in personal["left_out"]}
    answer = shown(dashboards.data(ctx_of(db, ana), row))
    assert all(w["state"] == "ready" for w in answer.values()) and len(answer) == len(personal["widgets"])
    assert 4 in [plays(w) for w in answer.values() if "plays" in (w["result"] or {}).get("totals", {})]
    for key, template in {t["key"]: t for t in dashboards.templates(ctx_of(db, admin))}.items():
        for missing in template["left_out"]:
            assert missing["reason"].endswith("."), (key, missing)
    with pytest.raises(NotFound):
        dashboards.from_template(ctx_of(db, ana), "nope")


# --- files ----------------------------------------------------------------------------------------------------------------


def test_a_file_names_music_and_never_people_devices_or_ids(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    alpha, beta = h.make_artist(db, "Alpha"), h.make_artist(db, "Beta")
    device = h.make_device(db, ana, "Ana's phone")
    with h.facts(Fact(D, n=2, artist=str(alpha.id))) as ds:
        ds.fields = (*ds.fields, widgets.datasets.Field("device", "Device", "entity", entity="device"))
        either = {"field": "artist", "op": "in", "value": [str(alpha.id), str(beta.id)]}
        row = made(db, ana, {**STAT, "filters": {"all": [either, {"field": "device", "op": "eq", "value": str(device.id)}]}},
                   COLORS, filters={"field": "artist", "op": "eq", "value": str(alpha.id)})  # fmt: skip
        file, left_out = dashboards.export_file(ctx_of(db, ana), row.id)
        text = str(file)
        for private in (ana.id, ben.id, alpha.id, beta.id, device.id, "phone", ana.username):
            assert str(private) not in text
        assert sorted(e["name"] for e in file["entities"].values() if e["name"]) == ["Alpha", "Beta"]
        assert left_out == [{"widget": "a", "title": "Plays", "field": "device", "kind": "device"}]

        # another library: it has Alpha under another id, and no Beta
        db.delete(db.get(Artist, beta.id))
        db.commit()
        none, review = dashboards.import_file(ctx_of(db, ben), file, preview=True)
        assert none is None and dashboards.listing(db, ben) == []
        assert {(u["field"], u["name"], u["reason"]) for u in review["unmatched"]} == {
            ("artist", "Beta", "missing"), ("device", None, "private")}  # fmt: skip
        theirs, _ = dashboards.import_file(ctx_of(db, ben), file, name="Theirs")
        assert theirs is not None and theirs.user_id == ben.id and theirs.origin == {"from": "file"}
        assert theirs.config["filters"]["value"] == str(alpha.id)
        missing = dashboards.out(ctx_of(db, ben), theirs)["missing"]
        assert [(m["widget"], m["field"]) for m in missing] == [("a", "artist"), ("a", "device")]
        # the condition that stands for nothing matches nothing: no wider numbers than the widget says
        assert plays(shown(dashboards.data(ctx_of(db, ben), theirs))["a"]) == 0


def test_files_that_are_no_dashboard(db: Session) -> None:
    ana = h.make_user(db, "ana")
    with h.facts():
        file, _ = dashboards.export_file(ctx_of(db, ana), made(db, ana).id)
        for bad in ({}, {**file, "format": "x"}, {**file, "format_version": 99}, {**file, "kind": "report"},
                    {**file, "config": {"sections": [{"widgets": [{"type": "nope"}]}]}}, {**file, "owner": "ana"},
                    {**file, "entities": {"@1": {"kind": "artist", "name": "A", "id": 5}}}):  # fmt: skip
            with pytest.raises(ValidationFailed):
                dashboards.import_file(ctx_of(db, ana), bad)
        # data this server doesn't have: it is made, and says so
        strange = {"type": "stat", "query": {"dataset": "storage_of_mars", "metrics": ["x"]}}
        row, review = dashboards.import_file(ctx_of(db, ana), {**file, "config": page(strange)})
        assert (
            row is not None
            and review["problems"][0]["reason"] == "This server has no data called “storage_of_mars”."
        )
