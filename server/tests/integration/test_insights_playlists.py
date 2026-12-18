"""Phase 43: playlists and collections made of what Insights found. Which tracks, in which order, which are left out and why;
filling one again; playlists that keep themselves up to date, by rules or by asking once a day; what a report or a
dashboard's snapshot lists; whose they are. The dataset ``test_tracks`` is plays of tracks in memory, added up by hand."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, QueryTooHeavy, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Collection,
    InsightsJob,
    InsightsReportRun,
    Permission,
    Playlist,
    PlaylistActivity,
    PlaylistEntry,
    Role,
    SmartPlaylist,
    Track,
    User,
    VaultRevision,
)
from sonara.services import privacy
from sonara.services.discovery import smart
from sonara.services.insights import dashboards, playlists, report_runs, reports
from sonara.services.insights.playlists import Ask, Made
from sonara.services.insights.query import (
    Context,
    Dataset,
    Dimension,
    Item,
    Items,
    Metric,
    Plan,
    Row,
    Table,
    context,
    datasets,
    filters,
)
from tests import insights_helpers as h
from tests.helpers import complete_setup, login
from tests.insights_helpers import NOW, Library

pytestmark = pytest.mark.integration

URL = "/api/v1/insights/playlists"
MARCH = {"from": "2026-03-01", "to": "2026-03-31"}
MAY = {"from": "2026-05-01", "to": "2026-05-31"}
ITEMS = {"dataset": "test_tracks", "period": MARCH}
BY_TRACK = {"dataset": "test_tracks", "metrics": ["plays"], "dimensions": ["track"], "period": MARCH}


class Tracks(Dataset):
    """``test_tracks``: so many plays of a track (its id, or ``x:…`` of a recording that isn't here) on a day."""

    key = "test_tracks"
    label = "Test tracks"
    evidence = "plays"
    has_items = True
    metrics = (Metric("plays", "Plays"),)
    dimensions = (
        Dimension("track", "Track", "entity", entity="track", subject="music"),
        Dimension("artist", "Artist", "entity", entity="artist", subject="music"),
        Dimension("day", "Day", "time", grain="day"),
    )

    def __init__(self) -> None:
        self.plays: list[tuple[date, str, int]] = []
        self.cost = 0
        self.asked = 0

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return self.cost

    def version(self, ctx: Context) -> str:
        return str(hash(tuple(self.plays)))

    def first_day(self, ctx: Context) -> date | None:
        return min((day for day, _, _ in self.plays), default=None)

    def _counted(self, plan: Plan) -> Counter[str]:
        self.asked += 1
        found: Counter[str] = Counter()
        for day, track, n in self.plays:
            facts = {"track": track, "day": day.isoformat()}
            if plan.span.first <= day <= plan.span.last and filters.matches(plan.filters, facts.get):
                found[track] += n
        return found

    def run(self, ctx: Context, plan: Plan) -> Table:
        found = self._counted(plan)
        if not plan.dimensions:
            return Table([Row((), {"plays": sum(found.values())})])
        only = plan.only.get("track")
        return Table([Row((t,), {"plays": n}) for t, n in found.items() if only is None or t in only])

    def items(self, ctx: Context, plan: Plan) -> Items:
        found = self._counted(plan).most_common()
        page = found[plan.offset : plan.offset + (plan.limit or 50)]
        shown = []
        for key, n in page:
            elsewhere = ":" in key
            shown.append(Item(key, None if elsewhere else key, "Elsewhere" if elsewhere else None,
                              "Nobody" if elsewhere else None, values={"plays": n}))  # fmt: skip
        return Items(shown, len(found))


@pytest.fixture
def library(db: Session) -> Library:
    return h.small_library(db)


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


@pytest.fixture
def ben(db: Session) -> User:
    return h.make_user(db, "ben")


@pytest.fixture
def heard(library: Library) -> Iterator[Tracks]:
    """March: Alpha 1 five times, Beta 1 three times, Gamma 1 twice, Delta 1 once. April: Delta 1 nine times."""
    ds = Tracks()
    for title, n in (("Alpha 1", 5), ("Beta 1", 3), ("Gamma 1", 2), ("Delta 1", 1)):
        ds.plays.append((date(2026, 3, 10), str(library[title].id), n))
    ds.plays.append((date(2026, 4, 10), str(library["Delta 1"].id), 9))
    datasets.load()
    datasets.register(ds)
    yield ds
    datasets.unregister(ds.key)


def make(db: Session, user: User, **wanted: Any) -> Made:
    made = playlists.create(context(db, user), Ask.model_validate(wanted))
    db.commit()
    return made


def smart_of(db: Session, made: Made) -> tuple[Playlist, SmartPlaylist]:
    db.expire_all()
    assert made.playlist_id is not None
    return db.get_one(Playlist, made.playlist_id), db.get_one(SmartPlaylist, made.playlist_id)


def titles(db: Session, playlist_id: uuid.UUID | None) -> list[str]:
    stmt = (
        select(func.coalesce(Track.title, PlaylistEntry.title_snapshot)).select_from(PlaylistEntry)
        .outerjoin(Track, Track.id == PlaylistEntry.track_id)
        .where(PlaylistEntry.playlist_id == playlist_id).order_by(PlaylistEntry.position)
    )  # fmt: skip
    return [t or "?" for t in db.scalars(stmt)]


def reason(caught: pytest.ExceptionInfo[Conflict]) -> Any:
    return (caught.value.details or {}).get("reason")


def allow(db: Session, user: User, *more: str, without: tuple[str, ...] = ()) -> None:
    """Their own role with these permissions besides what they have, and without those."""
    codes = [c for c in {*user.permission_codes, *more} if c not in without]
    role = Role(code=f"t-{uuid.uuid4().hex[:12]}", name="Test role")
    role.permissions = list(db.scalars(select(Permission).where(Permission.code.in_(codes))))
    user.roles = [role]
    db.commit()


# --- an ordinary playlist -------------------------------------------------------------------------------------------------


def test_the_recordings_behind_an_answer(db: Session, ana: User, heard: Tracks) -> None:
    made = make(db, ana, items=ITEMS)
    assert titles(db, made.playlist_id) == ["Alpha 1", "Beta 1", "Gamma 1", "Delta 1"]
    assert made.name.startswith("Test tracks, ")
    assert made.out() == {
        "kind": "static", "name": made.name, "playlist_id": made.playlist_id, "collection_id": None, "created": True,
        "changed": True, "added": 4, "without_file": 0, "hidden": 0, "skipped": 0, "rules": None,
    }  # fmt: skip
    playlist = db.get_one(Playlist, made.playlist_id)
    assert (playlist.owner_id, playlist.visibility, playlist.kind) == (ana.id, "private", "custom")
    named = make(db, ana, name="Mine", description="From March", limit=2, items=ITEMS)
    assert (named.name, titles(db, named.playlist_id)) == ("Mine", ["Alpha 1", "Beta 1"])
    assert db.get_one(Playlist, named.playlist_id).description == "From March"


def test_a_question_ranked_by_track(db: Session, ana: User, heard: Tracks, library: Library) -> None:
    upwards = {
        **BY_TRACK,
        "sort": [{"by": "plays", "direction": "asc"}],
        "compare": "previous",
        "limit": 1,
    }
    made = make(db, ana, query=upwards)
    assert titles(db, made.playlist_id) == ["Delta 1", "Gamma 1", "Beta 1", "Alpha 1"]  # the limit is its own
    no_alpha = {"field": "track", "op": "ne", "value": str(library["Alpha 1"].id)}
    without = make(db, ana, query={**BY_TRACK, "filters": no_alpha})
    assert titles(db, without.playlist_id) == ["Beta 1", "Gamma 1", "Delta 1"]
    for dimensions, what in (([], "by track"), (["day"], "by track"), (["artist", "track"], "track alone")):
        with pytest.raises(ValidationFailed) as caught:
            make(db, ana, query={**BY_TRACK, "dimensions": dimensions})
        assert what in str(caught.value.details)


def test_more_rows_than_one_question_returns(db: Session, ana: User, heard: Tracks) -> None:
    for n in range(620):
        heard.plays.append((date(2026, 3, 11), str(h.song(db, f"More {n:03d}", artist="Many").id), 2000 - n))
    expected = [f"More {n:03d}" for n in range(620)]
    assert titles(db, make(db, ana, limit=620, query=BY_TRACK).playlist_id) == expected
    assert titles(db, make(db, ana, limit=620, items=ITEMS).playlist_id) == expected


def test_what_has_no_file(db: Session, ana: User, heard: Tracks, library: Library) -> None:
    """A recording that isn't here keeps its place with its title; ``playable`` leaves it out, and what can't be played."""
    elsewhere = h.make_external(db, "Elsewhere", ["Nobody"])
    heard.plays.append((date(2026, 3, 12), f"x:{elsewhere.id}", 4))
    library["Beta 1"].available = False
    db.commit()
    made = make(db, ana, items=ITEMS)
    assert titles(db, made.playlist_id) == ["Alpha 1", "Elsewhere", "Beta 1", "Gamma 1", "Delta 1"]
    assert (made.added, made.without_file) == (5, 1)
    playable = make(db, ana, playable=True, items=ITEMS)
    assert titles(db, playable.playlist_id) == ["Alpha 1", "Gamma 1", "Delta 1"]
    assert (playable.added, playable.without_file, playable.skipped) == (3, 0, 2)


def test_what_an_account_may_not_see_is_left_out(db: Session, library: Library, heard: Tracks) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    allow(db, kid, "playlists.create", "insights.use", "library.stream")
    heard.plays.append((date(2026, 3, 12), str(library["Delta 3"].id), 99))  # explicit
    for wanted in ({"items": ITEMS}, {"query": BY_TRACK}, {"kind": "smart", "query": BY_TRACK}):
        made = make(db, kid, **wanted)
        assert titles(db, made.playlist_id) == ["Alpha 1", "Beta 1", "Gamma 1", "Delta 1"], wanted
        assert made.hidden == (0 if made.kind == "smart" else 1)
    heard.plays[:] = heard.plays[-1:]
    for wanted in ({"items": ITEMS}, {"query": BY_TRACK}):
        with pytest.raises(Conflict) as caught:
            make(db, kid, **wanted)
        assert reason(caught) == "nothing_left" and "Delta 3" not in caught.value.message
        db.rollback()
    only = {"field": "track", "op": "eq", "value": str(library["Delta 3"].id)}
    with pytest.raises(ValidationFailed):  # for them it is something that doesn't exist
        make(db, kid, kind="smart", query={**BY_TRACK, "filters": only})


def test_nothing_there(db: Session, ana: User, heard: Tracks) -> None:
    for wanted in (
        {"items": {**ITEMS, "period": MAY}},
        {"query": {**BY_TRACK, "period": MAY}},
        {"kind": "collection", "items": {"dataset": "history_days", "period": {"preset": "lifetime"}}},
    ):
        with pytest.raises(Conflict) as caught:
            make(db, ana, **wanted)
        assert reason(caught) == "no_recordings"
    assert db.scalar(select(func.count()).select_from(Playlist).where(Playlist.owner_id == ana.id)) == 0


def test_what_is_wrong_with_an_ask(db: Session, ana: User, heard: Tracks) -> None:
    nothing = {"field": "nothing", "op": "eq", "value": 1}
    for wanted, where in (
        ({}, "items"),
        ({"items": ITEMS, "query": BY_TRACK}, "items"),
        ({"items": ITEMS, "widget": "a"}, "widget"),
        ({"items": ITEMS, "kind": "smart", "into": str(uuid.uuid4())}, "into"),
        ({"items": ITEMS, "kind": "collection", "playable": True}, "playable"),
        ({"items": {**ITEMS, "dataset": "nothing"}}, "dataset"),
        ({"items": {**ITEMS, "filters": nothing}}, "filters"),
        ({"items": {**ITEMS, "filters": nothing}, "kind": "smart"}, "filters"),
    ):
        with pytest.raises(ValidationFailed) as caught:
            make(db, ana, **wanted)
        assert where in str(caught.value.details), wanted
    for bad in ({"items": ITEMS, "limit": 0}, {"items": ITEMS, "limit": 5001}, {"items": ITEMS, "more": 1}):
        with pytest.raises(ValidationError):
            Ask.model_validate(bad)


def test_without_the_permission(db: Session, ana: User, heard: Tracks) -> None:
    allow(db, ana, without=("playlists.create", "collections.use"))
    for kind, missing in (
        ("static", "playlists.create"),
        ("smart", "playlists.create"),
        ("collection", "collections.use"),
    ):
        with pytest.raises(Forbidden) as caught:
            make(db, ana, kind=kind, items=ITEMS)
        assert (caught.value.details or {})["missing"] == [missing]


# --- filling one again ----------------------------------------------------------------------------------------------------


def test_filling_a_playlist_again(db: Session, ana: User, heard: Tracks, library: Library) -> None:
    first = make(db, ana, name="Mine", items=ITEMS)
    again = make(db, ana, name="Other", items=ITEMS, into=first.playlist_id)
    assert (again.created, again.changed, again.name) == (False, False, "Mine")
    assert again.playlist_id == first.playlist_id
    heard.plays.append((date(2026, 3, 20), str(library["Gamma 2"].id), 50))
    heard.plays.pop(0)  # Alpha 1 was taken away
    again = make(db, ana, items=ITEMS, into=first.playlist_id)
    assert (again.created, again.changed, again.added) == (False, True, 4)
    assert titles(db, first.playlist_id) == ["Gamma 2", "Beta 1", "Gamma 1", "Delta 1"]
    db.expire_all()
    assert db.get_one(Playlist, first.playlist_id).entry_count == 4
    activity = select(PlaylistActivity.action).where(PlaylistActivity.playlist_id == first.playlist_id)
    assert list(db.scalars(activity)).count("insights_updated") == 1
    kept = select(VaultRevision.state).where(VaultRevision.entity_id == str(first.playlist_id))
    assert [len(state["entries"]) for state in db.scalars(kept)] == [4]  # what it had before
    with pytest.raises(Conflict) as caught:  # nothing this time: it stays as it was
        make(db, ana, items={**ITEMS, "period": MAY}, into=first.playlist_id)
    assert reason(caught) == "no_recordings"
    db.rollback()
    assert len(titles(db, first.playlist_id)) == 4


def test_only_ones_own_ordinary_playlists_are_filled(
    db: Session, ana: User, ben: User, heard: Tracks
) -> None:
    mine, kept = make(db, ana, items=ITEMS), make(db, ana, kind="smart", items=ITEMS)
    for into in (mine.playlist_id, uuid.uuid4()):
        with pytest.raises(NotFound):
            make(db, ben, items=ITEMS, into=into)
    with pytest.raises(Conflict) as caught:
        make(db, ana, items=ITEMS, into=kept.playlist_id)
    assert reason(caught) == "not_fillable"


# --- a collection ---------------------------------------------------------------------------------------------------------


def test_a_collection_wants_what_is_missing(db: Session, ana: User, heard: Tracks) -> None:
    elsewhere = h.make_external(db, "Elsewhere", ["Nobody"])
    heard.plays += [(date(2026, 3, 12), f"x:{elsewhere.id}", 4), (date(2026, 3, 12), "n:only names", 1)]
    made = make(db, ana, kind="collection", name="Wanted", items=ITEMS)
    assert (made.added, made.without_file, made.skipped, made.playlist_id, made.rules) == (
        5,
        1,
        1,
        None,
        None,
    )
    row = db.get_one(Collection, made.collection_id)
    assert (row.name, row.kind, row.owner_id) == ("Wanted", "recording_set", ana.id)


# --- one that keeps itself up to date -------------------------------------------------------------------------------------


def test_rules_when_they_say_the_same(db: Session, ana: User, library: Library) -> None:
    """What was played in a period is a rule of smart playlists: the playlist can be edited like any other."""
    for title, plays in (("Alpha 1", 1), ("Beta 1", 3), ("Gamma 1", 2)):
        h.days(db, ana, {date(2026, 3, 10): plays}, library[title])
    played = {"dataset": "history_days", "period": MARCH}
    made = make(db, ana, kind="smart", limit=2, items=played)
    assert (made.rules, made.added, made.kind) == (True, 2, "smart")
    assert made.name.startswith("Most played, ")
    assert titles(db, made.playlist_id) == ["Beta 1", "Gamma 1"]
    _, sp = smart_of(db, made)
    assert (sp.question, sp.refresh_hours, sp.sort, sp.sort_direction, sp.limit_tracks) == (
        None,
        None,
        "plays_in_period",
        "desc",
        2,
    )
    rule = {"field": "plays_in_period", "op": "gt", "value": 0.0, "period": MARCH}
    assert sp.rules == {"match": "all", "rules": [rule]}
    listed = make(db, ana, items=played)
    assert titles(db, listed.playlist_id) == ["Beta 1", "Gamma 1", "Alpha 1"]  # the same, in the same order


def test_a_question_is_asked_again_once_a_day(
    db: Session, ana: User, heard: Tracks, library: Library
) -> None:
    no_beta = {"field": "track", "op": "ne", "value": str(library["Beta 1"].id)}
    made = make(db, ana, kind="smart", name="Asked", items={**ITEMS, "filters": no_beta})
    assert (made.rules, made.added, made.name) == (False, 3, "Asked")
    assert titles(db, made.playlist_id) == ["Alpha 1", "Gamma 1", "Delta 1"]
    playlist, sp = smart_of(db, made)
    assert (sp.refresh_hours, sp.rules, sp.error) == (24, {"match": "all", "rules": []}, None)
    assert sp.question == {"items": {**ITEMS, "filters": no_beta}}
    heard.plays.append((date(2026, 3, 20), str(library["Gamma 2"].id), 50))
    asked = heard.asked
    smart.mark_dirty(db)
    db.commit()
    smart.ensure_fresh(db, playlist, ana)
    assert smart.refresh_due() == 0
    assert heard.asked == asked  # neither opening it nor a change of the library asks again
    db.execute(update(SmartPlaylist).values(refreshed_at=utcnow() - timedelta(hours=25)))
    db.commit()
    assert smart.refresh_due() == 1
    db.expire_all()
    assert titles(db, made.playlist_id) == ["Gamma 2", "Alpha 1", "Gamma 1", "Delta 1"]
    library["Alpha 1"].available = False  # what can't be played leaves; what isn't here was never in it
    heard.plays.append((date(2026, 3, 21), f"x:{uuid.uuid4()}", 50))
    db.commit()
    assert smart.refresh(db, *smart_of(db, made))
    assert titles(db, made.playlist_id) == ["Gamma 2", "Gamma 1", "Delta 1"]


def test_a_ranked_question_is_kept_without_its_limits(db: Session, ana: User, heard: Tracks) -> None:
    asked = {**BY_TRACK, "limit": 1, "offset": 1, "compare": "previous"}
    made = make(db, ana, kind="smart", limit=3, query=asked)
    assert titles(db, made.playlist_id) == ["Alpha 1", "Beta 1", "Gamma 1"]
    kept = smart_of(db, made)[1].question
    assert kept is not None and not {"limit", "compare"} & set(kept["query"])
    assert kept["query"].get("offset", 0) == 0
    said = playlists.summary(db, ana, kept)
    assert "track" in said.lower() and "March 2026" in said.replace("Mar ", "March ")


def test_it_stays_as_it_is_when_it_cannot_ask(
    db: Session, ana: User, heard: Tracks, library: Library
) -> None:
    only = {"field": "track", "op": "eq", "value": str(library["Gamma 1"].id)}
    made = make(db, ana, kind="smart", items=ITEMS)
    filtered = make(db, ana, kind="smart", items={**ITEMS, "filters": only})

    def again(found: Made) -> str | None:
        playlist, sp = smart_of(db, found)
        assert not smart.refresh(db, playlist, sp, background=True)
        db.commit()
        return sp.error

    assert again(made) is None
    h.set_settings(db, enabled=False)
    assert again(made) == playlists.OFF
    h.set_settings(db, enabled=True)
    h.set_preferences(db, ana, enabled=False)
    assert again(made) == playlists.OFF
    h.set_preferences(db, ana, enabled=True)
    allow(db, ana, without=("insights.use",))
    assert again(made) == playlists.NOT_ALLOWED
    allow(db, ana, "insights.use")
    assert again(made) is None
    assert again(filtered) is None
    db.delete(db.get_one(Track, library["Gamma 1"].id))
    db.commit()
    assert again(filtered) == playlists.GONE
    datasets.unregister("test_tracks")
    try:
        assert "isn't on this server any more" in str(again(made))
        assert playlists.summary(db, ana, smart_of(db, made)[1].question or {}).startswith("Something")
    finally:
        datasets.register(heard)
    assert titles(db, made.playlist_id) == [
        "Alpha 1",
        "Beta 1",
        "?",
        "Delta 1",
    ]  # nothing but the deleted track


def test_one_that_takes_long_is_counted_later(db: Session, ana: User, heard: Tracks) -> None:
    heard.cost = 10**9
    made = make(db, ana, kind="smart", items=ITEMS)
    _, sp = smart_of(db, made)
    assert (made.added, sp.error, sp.refreshed_at) == (0, smart.COUNTING, None)
    assert smart.refresh_due() == 1
    assert (len(titles(db, made.playlist_id)), smart_of(db, made)[1].error) == (4, None)


def test_its_question_has_no_rules_to_edit(db: Session, ana: User, heard: Tracks) -> None:
    made = make(db, ana, kind="smart", items=ITEMS)
    config = smart.validate_config(db, rules={"match": "all", "rules": []}, sort="added", sort_direction="desc",
                                   limit_tracks=5, limit_minutes=None)  # fmt: skip
    with pytest.raises(Conflict) as caught:
        smart.update_config(db, *smart_of(db, made), config)
    assert reason(caught) == "question"


# --- of a report ----------------------------------------------------------------------------------------------------------

BEST = {"dataset": "test_tracks", "metrics": ["plays"], "dimensions": ["track"], "limit": 3}
TABLE = {"id": "top", "type": "table", "title": "Most played", "query": BEST}
TOTAL = {"id": "sum", "type": "stat", "query": {"dataset": "test_tracks", "metrics": ["plays"]}}
CONFIG = {"widgets": [TOTAL, TABLE], "period": {"preset": "month"}}


def finished(db: Session, started: Any, dispatched: Any) -> InsightsReportRun:
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    run = db.get_one(InsightsReportRun, started.run.id)
    assert run.status == "ready"
    return run


@pytest.fixture
def run(db: Session, ana: User, heard: Tracks, dispatched: Any) -> InsightsReportRun:
    report = reports.create(context(db, ana, now=NOW), name="My month", config=CONFIG)
    return finished(db, report_runs.start(db, ana, report, as_of=NOW), dispatched)


def test_what_a_report_listed_then(
    db: Session, ana: User, ben: User, run: InsightsReportRun, heard: Tracks
) -> None:
    heard.plays.clear()  # what is true today doesn't matter: the report says what it was
    made = playlists.from_run(db, ana, run)
    assert titles(db, made.playlist_id) == ["Alpha 1", "Beta 1", "Gamma 1"]
    assert made.name.startswith("Most played, ")
    again = playlists.from_run(db, ana, run, "top", name="x", into=made.playlist_id, limit=2)
    assert (again.created, again.added, again.name) == (False, 2, made.name)
    with pytest.raises(Conflict) as caught:
        playlists.from_run(db, ana, run, "sum")
    assert reason(caught) == "no_recordings"
    with pytest.raises(NotFound):
        playlists.from_run(db, ana, run, "nope")
    with pytest.raises(NotFound):
        playlists.from_run(db, ben, run)
    run.status = "running"
    with pytest.raises(Conflict) as not_ready:
        playlists.from_run(db, ana, run)
    assert reason(not_ready) == "not_ready"


def test_a_playlist_that_follows_a_widget(db: Session, ana: User, run: InsightsReportRun) -> None:
    """Its question goes on with the report's own period: "this month" is another month later."""
    made = make(db, ana, kind="smart", run_id=str(run.id), widget="top")
    kept = (smart_of(db, made)[1].question or {})["query"]
    assert (
        kept["period"] == {"preset": "month"}
        and kept["dimensions"] == ["track"]
        and kept.get("limit") is None
    )


def test_of_a_dashboards_snapshot(db: Session, ana: User, heard: Tracks, dispatched: Any) -> None:
    board = dashboards.create(
        context(db, ana, now=NOW),
        name="Board",
        config={"sections": [{"widgets": [TOTAL, TABLE]}], "period": MARCH},
    )
    run = finished(db, report_runs.snapshot(db, ana, board), dispatched)
    made = playlists.from_run(db, ana, run)
    assert titles(db, made.playlist_id) == ["Alpha 1", "Beta 1", "Gamma 1"]


# --- in a job -------------------------------------------------------------------------------------------------------------


def test_in_a_job(db: Session, ana: User, heard: Tracks, dispatched: Any) -> None:
    ctx = context(db, ana)
    heard.cost = 10**9
    ask = Ask.model_validate({"items": ITEMS})
    with pytest.raises(QueryTooHeavy):
        playlists.create(ctx, ask)
    assert not playlists.waits(ask)
    assert playlists.waits(ask.model_copy(update={"kind": "collection", "limit": 201}))
    job = playlists.later(ctx, ask)
    db.commit()
    assert h.run_jobs_inline(dispatched) == ["completed"]
    db.expire_all()
    result = db.get_one(InsightsJob, job.id).result
    assert result is not None and result["added"] == 4 and "name" not in result
    assert titles(db, uuid.UUID(result["playlist_id"])) == ["Alpha 1", "Beta 1", "Gamma 1", "Delta 1"]


# --- what else knows about them -------------------------------------------------------------------------------------------


def test_in_the_persons_own_data(db: Session, ana: User, heard: Tracks) -> None:
    make(db, ana, kind="smart", name="Asked", items=ITEMS)
    exported = json.loads("".join(privacy.export(db, ana.id)))
    found = next(p for p in exported["playlists"] if p["name"] == "Asked")
    assert found["rules"]["question"] == {"items": ITEMS}


def test_migration_takes_its_tracks_along(db: Session, ana: User, heard: Tracks) -> None:
    """What it asks names things of this server, so another one gets an ordinary playlist."""
    from sonara.services.migrate import sonara_data

    make(db, ana, kind="smart", name="Asked", items=ITEMS)
    found = next(
        r for r in sonara_data.Reader(db, instance="here").smart_playlists(ana.id) if r.name == "Asked"
    )
    assert (found.format, [i.track.title for i in found.items]) == (
        "insights",
        ["Alpha 1", "Beta 1", "Gamma 1", "Delta 1"],
    )


# --- the API --------------------------------------------------------------------------------------------------------------


@pytest.fixture
def api(client: TestClient, app: Any, db: Session, ana: User, library: Library) -> Any:
    complete_setup(client)
    for title, plays in (("Alpha 1", 1), ("Beta 1", 3)):
        h.days(db, ana, {date(2026, 3, 10): plays}, library[title])
    return login(TestClient(app), "ana", h.PASSWORD)


PLAYED = {"dataset": "history_days", "period": MARCH}
TUESDAYS = {**PLAYED, "filters": {"field": "weekday", "op": "in", "value": ["2"]}}  # 10 March 2026 was one


def test_the_route(api: Any, dispatched: Any) -> None:
    made = api.post(URL, json={"name": "March", "items": PLAYED})
    assert made.status_code == 201, made.text
    body = made.json()
    assert (body["status"], body["job_id"], body["added"], body["name"], body["kind"]) == (
        "ready",
        None,
        2,
        "March",
        "static",
    )
    entries = api.get(f"/api/v1/playlists/{body['playlist_id']}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Beta 1", "Alpha 1"]
    many = api.post(URL, json={"kind": "collection", "limit": 300, "items": PLAYED})
    assert many.status_code == 202, many.text
    assert (many.json()["status"], many.json()["kind"], many.json()["added"]) == (
        "queued",
        "collection",
        None,
    )
    assert h.run_jobs_inline(dispatched) == ["completed"]
    job = api.get(f"/api/v1/insights/jobs/{many.json()['job_id']}").json()
    assert (job["status"], job["result"]["added"]) == ("completed", 2) and job["result"]["collection_id"]
    nothing = api.post(URL, json={"items": {**PLAYED, "period": {"from": "2020-01-01", "to": "2020-01-02"}}})
    assert nothing.status_code == 409 and nothing.json()["error"]["details"]["reason"] == "no_recordings"
    assert api.post(URL, json={}).status_code == 422
    assert api.post(URL, json={"items": PLAYED, "limit": 5001}).status_code == 422


def test_what_the_smart_playlist_page_shows(api: Any) -> None:
    smart_url = "/api/v1/smart-playlists"
    ruled = api.post(URL, json={"kind": "smart", "items": PLAYED}).json()
    assert ruled["rules"] is True
    shown = api.get(f"{smart_url}/{ruled['playlist_id']}").json()
    assert (shown["insights"], shown["sort"], shown["uses_listening_data"]) == (None, "plays_in_period", True)
    asked = api.post(URL, json={"kind": "smart", "items": TUESDAYS})
    assert asked.status_code == 201, asked.text
    assert asked.json()["rules"] is False and asked.json()["added"] == 2
    ident = asked.json()["playlist_id"]
    shown = api.get(f"{smart_url}/{ident}").json()
    assert (
        shown["insights"]["question"]["items"]["dataset"] == "history_days" and shown["rules"]["rules"] == []
    )
    assert shown["insights"]["summary"].endswith(", with a filter")
    assert shown["uses_listening_data"] is True
    rules = {"match": "all", "rules": [{"field": "favorite", "op": "eq", "value": True}]}
    changed = api.put(f"{smart_url}/{ident}", json={"rules": rules})
    assert changed.status_code == 409 and changed.json()["error"]["details"]["reason"] == "question"
    assert api.post(f"{smart_url}/{ident}/refresh").status_code == 200


def test_vault_brings_a_question_back(api: Any, db: Session) -> None:
    ident = api.post(URL, json={"kind": "smart", "name": "Asked", "items": TUESDAYS}).json()["playlist_id"]
    assert api.patch(f"/api/v1/playlists/{ident}", json={"name": "Renamed"}).status_code == 200
    asked = {"entity_type": "smart_playlist", "entity_id": ident}
    revisions = api.get("/api/v1/vault/revisions", params=asked).json()["items"]
    assert [r["name"] for r in revisions] == ["Asked"]
    back = api.post(f"/api/v1/vault/revisions/{revisions[0]['id']}/restore", json={"mode": "duplicate"})
    assert back.status_code == 200, back.text
    copied = db.get_one(SmartPlaylist, uuid.UUID(back.json()["playlist_id"]))
    assert copied.question == {"items": TUESDAYS} and copied.refresh_hours == 24
    back = api.post(f"/api/v1/vault/revisions/{revisions[0]['id']}/restore", json={})
    assert back.status_code == 200, back.text
    db.expire_all()
    assert db.get_one(Playlist, uuid.UUID(ident)).name == "Asked"
    assert db.get_one(SmartPlaylist, uuid.UUID(ident)).question == {"items": TUESDAYS}


def test_others_learn_nothing_about_what_it_asks(api: Any, app: Any, db: Session, ben: User) -> None:
    ident = api.post(URL, json={"kind": "smart", "items": TUESDAYS}).json()["playlist_id"]
    other = login(TestClient(app), "ben", h.PASSWORD)
    assert other.get(f"/api/v1/smart-playlists/{ident}").status_code == 404
    assert api.patch(f"/api/v1/playlists/{ident}", json={"visibility": "authenticated"}).status_code == 200
    shown = other.get(f"/api/v1/smart-playlists/{ident}")
    if shown.status_code == 200:
        assert shown.json()["insights"] == {"summary": None, "question": None}


def test_the_route_is_not_for_keys_or_strangers(api: Any, app: Any, db: Session, ana: User) -> None:
    body = {"items": PLAYED}
    key = api.post(
        "/api/v1/me/api-keys", json={"name": "k", "scopes": ["statistics:read", "playlists:write"]}
    )
    assert key.status_code == 201, key.text
    refused = TestClient(app).post(URL, json=body, headers={"Authorization": f"Bearer {key.json()['token']}"})
    assert refused.status_code == 403, refused.text
    assert TestClient(app).post(URL, json=body).status_code in (401, 403)
    allow(db, ana, without=("insights.use",))
    assert api.post(URL, json=body).status_code == 403
    assert db.scalar(select(func.count()).select_from(Playlist).where(Playlist.owner_id == ana.id)) == 0


def test_a_day_is_the_persons_day(db: Session, library: Library) -> None:
    """Played at 23:30 on 31 March in New York, which is April in UTC."""
    user = h.make_user(db, "nina", tz="America/New_York")
    h.listen(db, user, h.Listen(library["Alpha 1"], datetime(2026, 3, 31, 23, 30)))
    for kind in ("static", "smart"):
        assert titles(db, make(db, user, kind=kind, items=PLAYED).playlist_id) == ["Alpha 1"]
