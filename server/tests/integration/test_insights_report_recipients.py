"""Phase 43: what the people who get somebody's report read. Never the owner's own numbers: what the owner keeps from others
(private sessions, hidden artists and playlists) is in none of them. ``world`` has a twin who never played those things, so a
report of both must say the same to a third person."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.models import (
    InsightsReport,
    InsightsReportRun,
    Notification,
    TimeMachineChapter,
    TimeMachineEra,
    User,
)
from sonara.services import now_playing
from sonara.services.insights import (
    exports,
    flow,
    frozen,
    outside,
    playlists,
    preferences,
    report_runs,
    reports,
)
from sonara.services.insights.query import context
from tests import insights_helpers as h
from tests.insights_sharing_helpers import NOW, World, at, world

pytestmark = pytest.mark.integration
Dispatched = list[tuple[str, dict[str, Any]]]

ALL = {"from": "2026-01-01", "to": "2026-03-18"}
MARCH = {"from": "2026-03-01", "to": "2026-03-18"}


def stat(**query: Any) -> dict[str, Any]:
    return {"id": "a", "type": "stat", "query": {"dataset": "history_days", "metrics": ["plays"], **query}}


BY_MONTH = {**stat(dimensions=["month"]), "id": "b", "type": "bar"}


@pytest.fixture
def ben(db: Session) -> User:
    return h.make_user(db, "ben")


@pytest.fixture(autouse=True)
def _nothing_left(db: Session) -> Iterator[None]:
    yield
    db.rollback()


def send(
    db: Session, owner: User, reader: User, dispatched: Dispatched, *widgets: dict[str, Any], **config: Any
) -> InsightsReportRun:
    """A report of ``owner`` that goes to ``reader``, made and delivered."""
    ctx = context(db, owner, now=NOW)
    row = reports.create(ctx, name="Mine", config={"widgets": list(widgets), "period": ALL, **config})
    reports.add_recipient(ctx, row.id, reader.id)
    db.commit()
    return again(db, owner, row, dispatched)


def again(db: Session, owner: User, row: InsightsReport, dispatched: Dispatched) -> InsightsReportRun:
    started = report_runs.start(db, owner, row, deliver=True, as_of=NOW)
    db.commit()
    h.run_jobs_inline(dispatched)  # (with the recounts that the plays have asked for)
    db.expire_all()
    assert started.run.status == "ready", started.run.error
    return started.run


def read(db: Session, reader: User, run: InsightsReportRun) -> dict[str, Any]:
    return report_runs.out(db, reader, report_runs.open_run(db, reader, run.id))


def number(page: dict[str, Any]) -> dict[str, Any]:
    return {w["id"]: w["result"]["totals"]["plays"]["value"] for w in page["widgets"] if w.get("result")}


def told(db: Session, user: User) -> int:
    return len(db.scalars(select(Notification).where(Notification.user_id == user.id)).all())


def test_what_is_kept_from_others_is_in_no_number(db: Session, ben: User, dispatched: Dispatched) -> None:
    w = world(db)
    run = send(db, w.ana, ben, dispatched, stat(), BY_MONTH)
    own, theirs = read(db, w.ana, run), read(db, ben, run)
    assert number(own)["a"] > 100  # everything Ana played
    assert number(theirs) == {
        "a": 66,
        "b": 66,
    }  # 61, four explicit ones (Ben's own setting) and an imported one
    assert theirs["for_others"] is None and "Secret" not in json.dumps(theirs, default=str)
    said = own["for_others"]
    assert said["open"] and said["left_out"] == []
    assert "The artists you hide." in said["hidden"] and "Explicit tracks." not in said["hidden"]
    assert told(db, ben) == 1
    assert flow.run_values(db, run.id, ben)["a"]["plays"] == 66  # type: ignore[index]
    assert flow.run_values(db, run.id, w.ana)["a"]["plays"] == number(own)["a"]  # type: ignore[index]


def test_the_twins_report_says_the_same(db: Session, ben: User, dispatched: Dispatched) -> None:
    w = world(db)
    h.listen(db, w.twin, *[h.Listen(w.lib["Delta 3"], at(2, 5, 23))] * 4)
    h.listen(db, w.twin, h.Listen(w.lib["Alpha 1"], at(1, 2), source=h.make_source(db, w.twin)))
    h.forget_rollups(db, w.twin)
    h.rebuild_now(db, w.twin, now=NOW)
    shown = []
    for user in (w.ana, w.twin):
        page = read(
            db, ben, send(db, user, ben, dispatched, stat(), BY_MONTH, compare="previous", period=MARCH)
        )
        for widget in page["widgets"]:
            widget["result"] |= {"computed_at": None, "cached": False}
        shown.append(
            json.dumps({k: page[k] for k in ("widgets", "sections", "warnings")}, default=str, sort_keys=True)
        )
    assert shown[0] == shown[1]


def test_files_and_playlists_hold_what_the_reader_got(db: Session, ben: User, dispatched: Dispatched) -> None:
    w = world(db)
    run = send(db, w.ana, ben, dispatched, stat(), BY_MONTH)
    ctx = context(db, ben, now=NOW)
    made = exports.create(
        ctx, exports.Ask.model_validate({"kind": "report", "format": "json", "run_id": run.id})
    )
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    path, _, _ = exports.download(db, ben, made.id)
    text = path.read_text(encoding="utf-8")
    assert "66" in text and str(number(read(db, w.ana, run))["a"]) not in text
    with pytest.raises(Conflict):  # nothing in it lists tracks: asked of Ben's copy, not of Ana's
        playlists.create(ctx, playlists.Ask(run_id=run.id, widget="a"))


def test_what_is_the_owners_alone_stays_out(db: Session, ben: User, dispatched: Dispatched) -> None:
    w = world(db)
    with h.facts(h.Fact(NOW.date())):
        mine = {
            "id": "m",
            "type": "stat",
            "title": "Taste",
            "query": {"dataset": "test_facts", "metrics": ["plays"]},
        }
        run = send(db, w.ana, ben, dispatched, stat(), mine)
        assert number(read(db, w.ana, run)).keys() == {"a", "m"}
        theirs = read(db, ben, run)
        assert number(theirs).keys() == {"a"} and [s["widgets"] for s in theirs["sections"]] == [["a"]]
        (left,) = read(db, w.ana, run)["for_others"]["left_out"]
        assert (left["widget"], left["title"], left["code"]) == ("m", "Taste", "personal")
        # nothing at all for others: nobody is told about it
        before = told(db, ben)
        empty = send(db, w.ana, ben, dispatched, mine)
        assert told(db, ben) == before and number(read(db, ben, empty)) == {}


def test_hiding_something_more_closes_it(db: Session, ben: User, dispatched: Dispatched) -> None:
    w = world(db)
    row = None
    for _ in range(2):
        run = send(db, w.ana, ben, dispatched, stat())
        row = db.get(InsightsReport, run.report_id)
    assert row is not None
    assert len(report_runs.listing(db, ben)) == 2
    profile = now_playing.profile(db, w.ana.id)
    profile.hidden_artist_ids = [*profile.hidden_artist_ids, w.lib["Beta 1"].artist_links[0].artist_id]
    db.commit()
    with pytest.raises(NotFound):
        report_runs.open_run(db, ben, run.id)
    assert report_runs.listing(db, ben) == [] and all(
        r["last_run"] is None for r in reports.received(db, ben)
    )
    own = read(db, w.ana, run)
    assert own["for_others"]["open"] is False and number(own)["a"] > 100
    fresh = again(db, w.ana, row, dispatched)  # the next one is right again
    assert number(read(db, ben, fresh)) == {"a": 46}
    assert [r.id for r in report_runs.listing(db, ben, limit=1)] == [fresh.id]
    older = send(db, w.twin, ben, dispatched, stat())
    assert [r.id for r in report_runs.listing(db, ben, limit=2)] == [
        older.id,
        fresh.id,
    ]  # past the closed ones
    assert [r.id for r in report_runs.listing(db, ben, limit=20)] == [older.id, fresh.id]


def test_deleted_listening_closes_what_rests_on_it(db: Session, ben: User, dispatched: Dispatched) -> None:
    """Also when it is only the earlier period that a report compares with."""
    w = world(db)
    march = send(db, w.ana, ben, dispatched, stat(), period=MARCH)
    compared = send(db, w.ana, ben, dispatched, stat(), period=MARCH, compare="previous")
    assert number(read(db, ben, compared)) == {"a": 11}
    outside.history_deleted(db, w.ana.id, until=at(2, 20))
    db.commit()
    db.expire_all()
    assert number(read(db, ben, march)) == {"a": 11}
    with pytest.raises(NotFound):
        report_runs.open_run(db, ben, compared.id)
    assert read(db, w.ana, compared)["for_others"] is None
    outside.history_deleted(db, w.ana.id)
    db.commit()
    db.expire_all()
    with pytest.raises(NotFound):
        report_runs.open_run(db, ben, march.id)


def test_a_report_for_nobody_else_is_counted_once(db: Session, dispatched: Dispatched) -> None:
    w: World = world(db)
    row = reports.create(
        context(db, w.ana, now=NOW), name="Mine", config={"widgets": [stat()], "period": ALL}
    )
    db.commit()
    run = again(db, w.ana, row, dispatched)
    assert "others" not in (run.data or {}) and read(db, w.ana, run)["for_others"] is None
    assert frozen.numbers(report_runs.answers_of(run, None)).keys() == {"a"}


def test_what_the_owner_is_told_about_the_run_is_for_the_owner(
    db: Session, ben: User, dispatched: Dispatched
) -> None:
    """The days of "all time" start at the first play others may know of, and what went wrong with a part they don't get
    (or that listening was deleted) is said to nobody else."""
    w = world(db)
    h.listen(db, w.ana, h.Listen(w.secret["own"], at(1, 1, 7)))  # before everything others may know of
    h.forget_rollups(db, w.ana)
    h.rebuild_now(db, w.ana, now=NOW)
    with h.facts(h.Fact(NOW.date())):
        taste = {"id": "m", "type": "stat", "title": "My taste", "query": {"dataset": "test_facts", "metrics": ["plays"]}}  # fmt: skip
        early = {**stat(), "period": {"from": "2026-01-01", "to": "2026-01-31"}}
        run = send(db, w.ana, ben, dispatched, early, BY_MONTH, taste, period={"preset": "lifetime"})
        report_runs.history_deleted(db, w.ana.id, first=NOW.date(), last=NOW.date())
    db.commit()
    db.expire_all()
    run = db.get_one(InsightsReportRun, run.id)
    own, theirs = read(db, w.ana, run), read(db, ben, run)
    assert own["period"]["from"] == "2026-01-01" and own["warnings"]
    (received,), (listed,) = reports.received(db, ben), report_runs.listing(db, ben)
    for shown in (theirs, received["last_run"], reports.run_summary(listed, ben.id)):
        assert shown is not None and shown["period"]["from"] == "2026-01-02"
        assert shown["period"] == theirs["widgets"][1]["result"]["period"] and shown["warnings"] == []
    said = flow.run_values(db, run.id, ben)
    assert said is not None and (said["from"], said["warnings"]) == ("2026-01-02", 0)
    assert "My taste" not in json.dumps([theirs, received], default=str)


def test_periods_with_a_name_are_days_for_others(db: Session, ben: User, dispatched: Dispatched) -> None:
    """Eras are named after what somebody listened to, chapters by the person themselves."""
    w = world(db)
    era = TimeMachineEra(
        user_id=w.ana.id, start_day=date(2026, 2, 1), end_day=date(2026, 3, 10), title="Secret era"
    )
    chapter = TimeMachineChapter(user_id=w.ana.id, title="Divorce", start_day=date(2026, 1, 10), end_day=date(2026, 1, 31))  # fmt: skip
    db.add_all([era, chapter])
    db.commit()
    named = {"period": {"spec": f"era:{era.id}"}, "compare": {"spec": f"chapter:{chapter.id}"}}
    run = send(db, w.ana, ben, dispatched, stat(), {**BY_MONTH, **named}, **named)
    own, theirs = read(db, w.ana, run), read(db, ben, run)
    assert own["period"]["label"] == "Secret era"
    result = theirs["widgets"][0]["result"]
    assert (result["period"]["from"], result["period"]["to"]) == ("2026-02-01", "2026-03-10")
    assert result["period"]["label"] == theirs["period"]["label"] == "1 February to 10 March 2026"
    assert result["comparison"]["period"]["label"] == "10 to 31 January 2026"
    shown = json.dumps([theirs, reports.received(db, ben)], default=str)
    for hidden in ("Secret", "Divorce", str(era.id), str(chapter.id)):
        assert hidden not in shown


@pytest.mark.parametrize(
    ("schedule", "says"),
    [
        ({"mode": "monthly", "time": "06:00", "day_of_month": 1}, "Every month"),
        ({"mode": "weekly", "time": "23:30", "days": ["mon"]}, "Every week"),
        ({"mode": "weekly", "time": "23:30", "days": ["mon", "thu"]}, "Several times a week"),
        ({"mode": "cron", "cron": "15 4 * * *"}, "On a schedule"),
        (None, None),
    ],
)
def test_others_read_how_often_it_comes_and_no_hour(
    db: Session, ben: User, schedule: dict[str, Any] | None, says: str | None
) -> None:
    owner = h.make_user(db, "ana")
    ctx = context(db, owner, now=NOW)
    if schedule is not None:
        schedule = {**schedule, "timezone": "Asia/Kathmandu"}
    row = reports.create(
        ctx, name="Mine", config={"widgets": [stat()], "period": {"preset": "last_month"}}, schedule=schedule
    )
    reports.add_recipient(ctx, row.id, ben.id)
    db.flush()
    assert [r["schedule_text"] for r in reports.received(db, ben)] == [says]
    if schedule is not None:
        assert "Asia/Kathmandu" in reports.summary(db, row)["schedule_text"]


def test_an_owner_who_stops_closes_it(db: Session, ben: User, dispatched: Dispatched) -> None:
    """Like a share: nobody reads a report whose owner turned Insights off or whose account is."""
    w = world(db)
    run = send(db, w.ana, ben, dispatched, stat())
    assert number(read(db, ben, run)) == {"a": 66}

    def closed() -> bool:
        db.commit()
        db.expire_all()
        assert report_runs.listing(db, ben) == []
        assert all(r["last_run"] is None for r in reports.received(db, ben))
        with pytest.raises(NotFound):
            report_runs.open_run(db, ben, run.id)
        return True

    preferences.update(db, w.ana, {"enabled": False})
    assert closed()
    preferences.update(db, w.ana, {"enabled": True})
    db.commit()
    assert number(read(db, ben, run)) == {"a": 66}
    w.ana.is_active = False
    assert closed()
