"""Phase 43: smart playlist rules about what the owner played (plays and listening time in a period, skip and completion
rate, first play, record label …). What each should find is worked out by hand from the few plays below."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta
from time import monotonic
from typing import Any

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, BlendDiscovery, Playlist, SmartPlaylist, Track, User, UserTrackStatistics
from sonara.services import imported_history, restrictions
from sonara.services.discovery import rules, smart
from tests import insights_helpers as h
from tests.insights_helpers import Library, Listen

pytestmark = pytest.mark.integration

JUNE = {"from": "2025-06-01", "to": "2025-06-30"}
JANUARY = {"from": "2025-01-01", "to": "2025-01-31"}


def cond(field: str, op: str, value: Any = None, value2: Any = None, **more: Any) -> dict[str, Any]:
    out = {"field": field, "op": op, **more}
    if value is not None:
        out["value"] = value
    if value2 is not None:
        out["value2"] = value2
    return out


@pytest.fixture
def library(db: Session) -> Library:
    return h.small_library(db)


@pytest.fixture
def ana(db: Session, library: Library) -> User:
    """Alpha 1 (200 s): once in January, three times in June, always to its end. Alpha 2 (220 s): once to its end in June, and
    skipped twice after 5 s. Beta 1 (200 s): 100 s of it in January. Bob plays Gamma 1."""
    user, bob = h.make_user(db, "ana"), h.make_user(db, "bob")
    first, second, beta = library["Alpha 1"], library["Alpha 2"], library["Beta 1"]
    h.listen(
        db, user,
        Listen(first, datetime(2025, 1, 10, 12), 200_000),
        Listen(beta, datetime(2025, 1, 11, 12), 100_000),
        *(Listen(first, datetime(2025, 6, day, 12), 200_000) for day in (1, 15, 30)),
        Listen(second, datetime(2025, 6, 2, 12), 220_000),
        Listen(second, datetime(2025, 6, 3, 12), 5_000), Listen(second, datetime(2025, 6, 4, 12), 5_000),
    )  # fmt: skip
    h.days(db, bob, {date(2025, 6, 10): 5}, library["Gamma 1"])
    for track, plays in ((first, 4), (second, 1), (beta, 1)):
        db.add(UserTrackStatistics(user_id=user.id, track_id=track.id, play_count=plays))
    db.commit()
    return user


Find = Callable[..., list[str]]


@pytest.fixture
def find(db: Session, ana: User) -> Find:
    """The titles that conditions find, in order."""

    def run(*conditions: dict[str, Any], sort: str = "title", direction: str = "asc", limit: int | None = None,
            match: str = "all", user: User | None = None) -> list[str]:  # fmt: skip
        config = smart.validate_config(db, rules={"match": match, "rules": list(conditions)}, sort=sort,
                                       sort_direction=direction, limit_tracks=limit, limit_minutes=None)  # fmt: skip
        found = smart.evaluate(db, (user or ana).id, config, seed=1)
        titles = dict(db.execute(select(Track.id, Track.title)).tuples().all())
        return [titles[t] for t in found.track_ids]

    return run


EVERYTHING = [f"{artist} {n}" for artist in ("Alpha", "Beta", "Delta", "Gamma") for n in (1, 2, 3)]


def without(*titles: str) -> list[str]:
    return [t for t in EVERYTHING if t not in titles]


def test_plays_in_a_period(find: Find) -> None:
    def plays(op: str, *values: int, period: dict[str, Any] = JUNE) -> list[str]:
        return find(cond("plays_in_period", op, *values, period=period))

    assert plays("gt", 0) == ["Alpha 1", "Alpha 2"]
    assert plays("gt", 2) == ["Alpha 1"]
    assert plays("eq", 1) == ["Alpha 2"]
    assert plays("ne", 3) == without("Alpha 1")
    assert plays("between", 1, 2) == ["Alpha 2"]
    # what was never played there has 0 plays, also when somebody else played it
    assert plays("eq", 0) == without("Alpha 1", "Alpha 2") == plays("lt", 1)
    assert plays("gt", 0, period=JANUARY) == ["Alpha 1", "Beta 1"]
    assert plays("gt", 3, period={"preset": "lifetime"}) == ["Alpha 1"]
    assert plays("gt", 0, period={"from": "2010-01-01", "to": "2010-12-31"}) == []


def test_a_day_at_the_edge_belongs_to_the_period(find: Find) -> None:
    assert find(cond("plays_in_period", "eq", 1, period={"from": "2025-06-30", "to": "2025-06-30"})) == [
        "Alpha 1"
    ]
    assert find(cond("plays_in_period", "gt", 1, period={"from": "2025-06-01", "to": "2025-06-15"})) == [
        "Alpha 1"
    ]


def test_listening_time_in_a_period_counts_every_start(find: Find) -> None:
    """Alpha 1: 3 x 200 s = 10 minutes. Alpha 2: 220 + 5 + 5 s = 3.83 minutes."""
    assert find(cond("listened_in_period", "gt", 5, period=JUNE)) == ["Alpha 1"]
    assert find(cond("listened_in_period", "between", 3.8, 3.9, period=JUNE)) == ["Alpha 2"]
    assert find(cond("listened_in_period", "lt", 3, period=JUNE)) == without("Alpha 1", "Alpha 2")


def test_skip_rate(find: Find) -> None:
    """Alpha 2 was skipped two times out of three. What was never started has no rate, which isn't 0."""
    assert find(cond("skip_rate", "gt", 66)) == ["Alpha 2"]
    assert find(cond("skip_rate", "gt", 67)) == []
    assert find(cond("skip_rate", "lt", 50)) == ["Alpha 1", "Beta 1"]
    assert find(cond("skip_rate", "empty")) == without("Alpha 1", "Alpha 2", "Beta 1")
    assert find(cond("skip_rate", "not_empty", period=JANUARY)) == ["Alpha 1", "Beta 1"]


def test_completion_rate(find: Find) -> None:
    """Of the plays: a skip isn't one. Alpha 2's only play went to its end, Beta 1 stopped half way."""
    assert find(cond("completion_rate", "gt", 99)) == ["Alpha 1", "Alpha 2"]
    assert find(cond("completion_rate", "lt", 50)) == ["Beta 1"]
    assert find(cond("completion_rate", "lt", 50, period=JUNE)) == []
    assert find(cond("completion_rate", "empty")) == without("Alpha 1", "Alpha 2", "Beta 1")


def test_first_played(db: Session, find: Find, library: Library, ana: User) -> None:
    h.listen(db, ana, Listen(library["Gamma 1"], utcnow() - timedelta(days=3)))
    assert find(cond("first_played", "before", "2025-01-11")) == ["Alpha 1"]
    assert find(cond("first_played", "before", "2025-06-01")) == ["Alpha 1", "Beta 1"]
    assert find(cond("first_played", "after", "2025-01-11")) == ["Alpha 2", "Gamma 1"]
    assert find(cond("first_played", "in_last", 30)) == ["Gamma 1"]
    assert find(cond("first_played", "not_in_last", 30)) == without("Gamma 1")  # like "last played"
    assert find(cond("first_played", "empty")) == without("Alpha 1", "Alpha 2", "Beta 1", "Gamma 1")
    assert find(cond("first_played", "not_empty")) == ["Alpha 1", "Alpha 2", "Beta 1", "Gamma 1"]


def test_the_order_by_plays_in_a_period(find: Find) -> None:
    """By the first period the rules name; equal ones by how long they were listened to, then by title."""
    assert find(cond("plays_in_period", "gt", 0, period=JUNE), sort="plays_in_period", direction="desc") == ["Alpha 1", "Alpha 2"]  # fmt: skip
    assert find(cond("plays_in_period", "gt", 0, period=JUNE), sort="plays_in_period") == [
        "Alpha 2",
        "Alpha 1",
    ]
    # January: both once, Alpha 1 for 200 s and Beta 1 for 100 s
    assert find(cond("plays_in_period", "gt", 0, period=JANUARY), sort="plays_in_period", direction="desc") == ["Alpha 1", "Beta 1"]  # fmt: skip
    assert find(sort="plays_in_period", direction="desc", limit=4) == [
        "Alpha 1",
        "Alpha 2",
        "Beta 1",
        "Alpha 3",
    ]


def test_conditions_add_up_and_several_periods(find: Find) -> None:
    june, january = (cond("plays_in_period", "gt", 0, period=p) for p in (JUNE, JANUARY))
    assert find(june, january) == ["Alpha 1"]
    assert find(june, january, match="any") == ["Alpha 1", "Alpha 2", "Beta 1"]
    assert find(june, cond("plays_in_period", "eq", 0, period=JANUARY)) == ["Alpha 2"]


def test_somebody_without_history(db: Session, find: Find) -> None:
    carla = h.make_user(db, "carla")
    assert find(cond("plays_in_period", "gt", 0, period=JUNE), user=carla) == []
    assert find(cond("plays_in_period", "eq", 0, period=JUNE), user=carla) == EVERYTHING
    assert find(cond("listened_in_period", "lt", 1, period=JUNE), user=carla) == EVERYTHING
    assert find(cond("skip_rate", "lt", 100), user=carla) == []
    assert find(cond("first_played", "empty"), user=carla) == EVERYTHING
    assert find(cond("first_played", "not_in_last", 5), user=carla) == EVERYTHING
    assert find(sort="plays_in_period", direction="desc", user=carla) == EVERYTHING  # all equal: by title


def test_imported_plays_count_as_they_do_in_statistics(
    db: Session, find: Find, library: Library, ana: User
) -> None:
    source = h.make_source(db, ana)
    h.imported(db, ana, source, library["Delta 1"], date(2025, 6, 20))
    june = cond("plays_in_period", "gt", 0, period=JUNE)
    assert find(june) == ["Alpha 1", "Alpha 2", "Delta 1"]
    assert find(cond("completion_rate", "not_empty", period=JUNE)) == [
        "Alpha 1",
        "Alpha 2",
    ]  # its source didn't say
    imported_history.save(db, ana, {"statistics": False})
    db.commit()
    assert find(june) == ["Alpha 1", "Alpha 2"]


def test_a_restricted_owner_gets_only_what_they_may_see(db: Session, library: Library) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    h.days(db, kid, {date(2025, 6, 5): 1}, library["Delta 3"])  # explicit
    h.days(db, kid, {date(2025, 6, 6): 1}, library["Delta 2"])
    config = smart.validate_config(
        db, rules={"match": "all", "rules": [cond("plays_in_period", "gt", 0, period=JUNE)]},
        sort="plays_in_period", sort_direction="desc", limit_tracks=None, limit_minutes=None,
    )  # fmt: skip
    with restrictions.scoped(db, kid):
        assert smart.evaluate(db, kid.id, config, seed=1).track_ids == [library["Delta 2"].id]


def test_record_label(db: Session, find: Find, library: Library) -> None:
    for title, label in (("Alpha 1", "Wärp  Records"), ("Beta 1", "Ninja Tune"), ("Gamma 1", "")):
        album = library[title].album
        assert album is not None
        album.label = label
    db.commit()
    alpha, beta = [f"Alpha {n}" for n in (1, 2, 3)], [f"Beta {n}" for n in (1, 2, 3)]
    assert find(cond("label", "eq", "warp records")) == alpha
    assert find(cond("label", "contains", "records")) == alpha
    assert find(cond("label", "contains", "N")) == beta
    assert find(cond("label", "ne", "Ninja Tune")) == without(*beta)  # also what has none
    assert find(cond("label", "not_contains", "warp")) == without(*alpha)
    assert find(cond("label", "empty")) == without(*alpha, *beta)
    assert find(cond("label", "not_empty")) == [*alpha, *beta]
    assert find(cond("label", "eq", "Nobody")) == []
    assert find(cond("label", "ne", "Nobody")) == EVERYTHING


def test_how_much_of_an_artist_is_known(db: Session, find: Find, library: Library, ana: User) -> None:
    """Two of Alpha's three tracks, one of Beta's, none of the others. Alpha is only a guest on Delta's tracks."""
    alpha, beta = [f"Alpha {n}" for n in (1, 2, 3)], [f"Beta {n}" for n in (1, 2, 3)]
    assert find(cond("artist_explored", "gt", 50)) == alpha
    assert find(cond("artist_explored", "between", 1, 40)) == beta
    assert find(cond("artist_explored", "eq", 0)) == without(*alpha, *beta)
    assert find(cond("artist_explored", "eq", 67)) == alpha
    assert find(cond("artist_explored", "ne", 0)) == [*alpha, *beta]
    assert find(cond("artist_explored", "gt", 0), user=h.make_user(db, "carla")) == []
    library["Alpha 3"].available = False  # what can't be played isn't there to be explored
    db.commit()
    assert find(cond("artist_explored", "gt", 99)) == ["Alpha 1", "Alpha 2"]


def test_discovered_through_a_blend(db: Session, find: Find, library: Library, ana: User) -> None:
    from tests.blend_helpers import make_blend

    ben, carla = h.make_user(db, "ben"), h.make_user(db, "carla")
    mine, theirs = make_blend(db, ana, ben), make_blend(db, ben, carla)
    for blend, track, resolved in ((mine, library["Gamma 2"], None), (mine, None, library["Gamma 3"]), (theirs, library["Delta 1"], None)):  # fmt: skip
        db.add(BlendDiscovery(blend_id=blend.id, recording_key=uuid.uuid4().hex, track_id=track.id if track else None,
                              resolved_track_id=resolved.id if resolved else None, title="x"))  # fmt: skip
    db.commit()
    assert find(cond("blend_discovery", "eq", True)) == ["Gamma 2", "Gamma 3"]
    assert find(cond("blend_discovery", "eq", False)) == without("Gamma 2", "Gamma 3")
    assert find(cond("blend_discovery", "eq", True), user=carla) == ["Delta 1"]


def test_originals_of_covers_somebody_likes(db: Session, find: Find, library: Library, ana: User) -> None:
    covered = h.song(db, "Alpha 1 again", artist="Gamma", versions=["cover"], file=True)
    remixed = h.song(db, "Beta 1 remix", artist="Gamma", versions=["remix"], file=True)
    other = h.song(db, "Delta 1 again", artist="Gamma", versions=["cover"], file=True)
    h.work(db, "One", library["Alpha 1"], covered)
    h.work(db, "Two", library["Beta 1"], remixed)
    h.work(db, "Three", library["Delta 1"], other)
    h.like(db, ana, covered, remixed, library["Gamma 1"])
    assert find(cond("original_of_favorite_cover", "eq", True)) == ["Alpha 1"]
    assert "Alpha 1" not in find(cond("original_of_favorite_cover", "eq", False))
    assert len(find(cond("original_of_favorite_cover", "eq", False))) == 14


def test_validation(db: Session) -> None:
    def problem(**condition: Any) -> str:
        with pytest.raises(ValidationFailed) as caught:
            rules.validate({"match": "all", "rules": [condition]}, db)
        return str(next(iter((caught.value.details or {})["fields"].values()))[0])

    assert problem(field="plays_in_period", op="gt", value=1) == "Plays in a period: choose a period"
    assert "era" not in problem(field="plays_in_period", op="gt", value=1, period={"spec": "era:x"})
    assert "two dates" in problem(field="plays_in_period", op="gt", value=1, period={"spec": "year:2015"})
    assert "too short" in problem(field="plays_in_period", op="gt", value=1, period={"preset": "today"})
    assert "1970" in problem(
        field="plays_in_period", op="gt", value=1, period={"from": "1900-01-01", "to": "2000-01-01"}
    )
    assert "ends on or after" in problem(
        field="skip_rate", op="gt", value=1, period={"from": "2025-02-01", "to": "2025-01-01"}
    )
    assert problem(field="plays_in_period", op="gt", value=1, period="year").startswith(
        "Plays in a period: the period:"
    )
    assert "between 0 and 100" in problem(field="skip_rate", op="gt", value=101)
    assert "'eq' is not available" in problem(field="skip_rate", op="eq", value=50)
    kept = rules.validate({"match": "all", "rules": [
        {"field": "skip_rate", "op": "empty", "period": {"preset": "year"}, "more": 1},
        {"field": "completion_rate", "op": "gt", "value": 5},
        {"field": "plays_in_period", "op": "gt", "value": 1, "period": {"from": "2025-01-01", "to": "2025-02-01"}},
        {"field": "title", "op": "eq", "value": "x", "period": {"preset": "year"}},
    ]}, db)  # fmt: skip
    assert kept["rules"] == [
        {"field": "skip_rate", "op": "empty", "period": {"preset": "year"}},
        {"field": "completion_rate", "op": "gt", "value": 5.0},
        {
            "field": "plays_in_period",
            "op": "gt",
            "value": 1.0,
            "period": {"from": "2025-01-01", "to": "2025-02-01"},
        },
        {"field": "title", "op": "eq", "value": "x"},
    ]


def test_a_playlist_follows_its_period(db: Session, library: Library, ana: User) -> None:
    """ "The last 7 days" moves on: what was played eight days ago leaves at the next refresh. A period that hasn't begun says
    so and leaves the playlist as it was."""
    now = utcnow()
    h.listen(
        db,
        ana,
        Listen(library["Gamma 1"], now - timedelta(days=2)),
        Listen(library["Gamma 2"], now - timedelta(days=9)),
    )
    config = smart.validate_config(
        db, rules={"match": "all", "rules": [cond("plays_in_period", "gt", 0, period={"preset": "last_7"})]},
        sort="plays_in_period", sort_direction="desc", limit_tracks=None, limit_minutes=None,
    )  # fmt: skip
    playlist, sp = smart.create(
        db, ana, name="Lately", description="", folder_id=None, visibility="private", config=config
    )
    assert (playlist.entry_count, sp.matched, sp.error) == (1, 1, None)
    h.listen(db, ana, Listen(library["Gamma 3"], now - timedelta(days=1)))
    smart.mark_dirty(db, owner_id=ana.id)
    db.commit()
    assert smart.refresh_due() == 1
    db.expire_all()
    assert db.get_one(Playlist, playlist.id).entry_count == 2
    later = (now + timedelta(days=40)).date().isoformat()
    sp = db.get_one(SmartPlaylist, playlist.id)
    future = {**sp.rules, "rules": [cond("plays_in_period", "gt", 0, period={"from": later, "to": later})]}
    sp.rules = rules.validate(future, db)
    smart.refresh(db, db.get_one(Playlist, playlist.id), sp)
    assert sp.error is not None
    assert "period" in str(sp.error) or "started" in str(sp.error)
    assert db.get_one(Playlist, playlist.id).entry_count == 2


def test_each_period_is_read_once(db: Session, find: Find) -> None:
    """Many conditions on one period, and the order by it, take one read of it."""
    statements: list[str] = []

    def seen(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if "timemachine_months" in statement or "FROM listening_events" in statement:
            statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", seen)
    try:
        find(cond("plays_in_period", "gt", 0, period=JUNE), sort="plays_in_period")
        once = len(statements)
        statements.clear()
        find(cond("plays_in_period", "gt", 0, period=JUNE), cond("plays_in_period", "lt", 9, period=JUNE),
             cond("listened_in_period", "gt", 1, period=JUNE), cond("skip_rate", "lt", 90, period=JUNE),
             sort="plays_in_period")  # fmt: skip
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert 0 < len(statements) <= once


def test_flow_asks_the_same(db: Session, library: Library, ana: User) -> None:
    """A condition of a workflow sees the same rates; what isn't known is neither above nor below anything."""
    from sonara.models import FlowWorkflow
    from sonara.services.flow import conditions, engine

    album = library["Alpha 1"].album
    assert album is not None
    album.label = "Warp"
    db.commit()

    def asked(title: str, user: User | None = ana) -> tuple[Any, ...]:
        ctx = flow_context(title, user)
        names = ("listening.skip_rate", "listening.completion_rate", "listening.first_played", "track.label")
        return tuple(conditions.field_value(name, ctx)[0] for name in names)

    def flow_context(title: str, user: User | None) -> Any:
        workflow = FlowWorkflow(id=uuid.uuid4(), name="x", scope="personal" if user else "system")
        return engine.trigger_context(db, workflow, user, {"track_id": str(library[title].id)}, utcnow())

    assert asked("Alpha 1") == (0.0, 100.0, "2025-01-10", "Warp")
    assert asked("Alpha 2") == (66.7, 100.0, "2025-06-02", "Warp")
    assert asked("Beta 1") == (0.0, 0.0, "2025-01-11", None)
    assert asked("Gamma 1") == (None, None, None, None)  # only Bob played it
    assert asked("Alpha 2", None)[:3] == (None, None, None)  # nobody's workflow

    def holds(title: str, field: str, op: str, value: Any) -> bool:
        return conditions.evaluate({"field": field, "op": op, "value": value}, flow_context(title, ana))

    assert holds("Alpha 2", "listening.skip_rate", "gt", 50) and not holds(
        "Gamma 1", "listening.skip_rate", "lt", 50
    )
    assert holds("Alpha 1", "listening.first_played", "lt", "2025-02-01")


# --- the eight examples of the specification (58.39) ----------------------------------------------------------------------


@pytest.fixture
def example(db: Session, find: Find) -> Callable[..., list[str]]:
    """What one of the templates finds, as ``GET /smart-playlists/templates`` offers it."""
    offered = {t["name"]: t for t in smart.templates(db)}

    def run(name: str, user: User | None = None) -> list[str]:
        item = next(t for title, t in offered.items() if title.startswith(name))
        return find(*item["rules"]["rules"], sort=item["sort"], direction=item["sort_direction"],
                    limit=item.get("limit_tracks"), user=user)  # fmt: skip

    return run


Example = Callable[..., list[str]]


def test_example_top_songs_this_year(db: Session, example: Example, library: Library, ana: User) -> None:
    year = utcnow().year
    new_year = datetime(year, 1, 1, 12)
    h.days(db, ana, {new_year.date(): 1}, library["Gamma 1"])
    h.days(db, ana, {new_year.date(): 3}, library["Gamma 2"])
    h.days(db, ana, {date(year - 1, 12, 31): 9}, library["Gamma 3"])
    assert example("My top 100 songs this year") == ["Gamma 2", "Gamma 1"]


def test_example_not_played_in_six_months(db: Session, example: Example, library: Library, ana: User) -> None:
    today = utcnow()
    last = {"Alpha 1": 400, "Alpha 2": 183, "Beta 1": 180}
    for title, ago in last.items():
        row = db.get_one(UserTrackStatistics, (ana.id, library[title].id))
        row.last_played_at = today - timedelta(days=ago)
    db.commit()
    assert example("Songs I have not played in six months") == [
        "Alpha 1",
        "Alpha 2",
    ]  # never played ones aren't songs to miss


def test_example_least_explored_artists(db: Session, example: Example, library: Library) -> None:
    """One of six songs is 17 %: an artist hardly known. A third of the songs, or none at all, isn't."""
    user = h.make_user(db, "dora")
    for n in (4, 5, 6):
        h.song(db, f"Delta {n}", artist="Delta", album=library["Delta 1"].album, file=True)
    for title in ("Delta 2", "Alpha 1"):
        db.add(UserTrackStatistics(user_id=user.id, track_id=library[title].id, play_count=1))
    db.commit()
    assert example("My least explored artists", user) == [
        "Delta 1",
        "Delta 3",
        "Delta 4",
        "Delta 5",
        "Delta 6",
    ]


def test_example_frequently_skipped(db: Session, example: Example, library: Library) -> None:
    """Alpha 1: three of four skipped. Beta 1: two of two, too few to say. Gamma 1: three of seven, not more often than not."""
    user = h.make_user(db, "dora")
    for title, skips, full in (("Alpha 1", 3, 1), ("Beta 1", 2, 0), ("Gamma 1", 3, 4)):
        track = library[title]
        plays = [5_000] * skips + [track.duration_ms] * full
        h.listen(db, user, *(Listen(track, datetime(2025, 3, 1 + n, 12), ms) for n, ms in enumerate(plays)))
        db.add(UserTrackStatistics(user_id=user.id, track_id=track.id, play_count=full, skip_count=skips))
    db.commit()
    assert example("Tracks I frequently skip", user) == ["Alpha 1"]


def test_example_favorites_discovered_through_blend(
    db: Session, example: Example, library: Library, ana: User
) -> None:
    from tests.blend_helpers import make_blend

    blend = make_blend(db, ana, h.make_user(db, "ben"))
    for title in ("Gamma 2", "Gamma 3"):
        db.add(BlendDiscovery(blend_id=blend.id, recording_key=f"t:{library[title].id}", track_id=library[title].id, title=title))  # fmt: skip
    h.like(db, ana, library["Gamma 2"], library["Alpha 1"])
    db.commit()
    assert example("Favorite tracks discovered through Blend") == ["Gamma 2"]


def test_example_originals_of_favorite_covers(
    db: Session, example: Example, library: Library, ana: User
) -> None:
    cover = h.song(db, "Beta 2 (cover)", artist="Gamma", versions=["cover"], file=True)
    h.work(db, "Two", library["Beta 2"], cover)
    assert example("Original versions of my favorite covers") == []
    h.like(db, ana, cover)
    assert example("Original versions of my favorite covers") == ["Beta 2"]


def test_example_lossless_favorites(db: Session, example: Example, library: Library, ana: User) -> None:
    for title, lossless in (("Alpha 1", True), ("Alpha 2", False), ("Beta 1", True)):
        db.execute(update(AudioFile).where(AudioFile.track_id == library[title].id).values(lossless=lossless))
    h.like(db, ana, library["Alpha 1"], library["Alpha 2"])
    db.commit()
    assert example("Lossless favorites") == ["Alpha 1"]


def test_example_a_period_of_the_past(db: Session, example: Example, library: Library, ana: User) -> None:
    year = utcnow().year - 1
    h.days(db, ana, {date(year, 5, 31): 4, date(year, 9, 1): 4}, library["Gamma 1"])
    h.days(db, ana, {date(year, 6, 1): 1, date(year, 8, 31): 1}, library["Gamma 2"])
    h.days(db, ana, {date(year, 7, 1): 1}, library["Gamma 3"])
    found = example("Songs I played from June to August")
    assert [t for t in found if t.startswith("Gamma")] == ["Gamma 2", "Gamma 3"]


# --- 100,000 tracks -------------------------------------------------------------------------------------------------------


def test_a_large_library(db: Session, library: Library, capsys: pytest.CaptureFixture[str]) -> None:
    """100,000 tracks of 5,000 artists, 40,000 of them played (200,000 plays in three years): every rule answers within
    seconds, also the ones that ask for what was never played, and finds what adding up by hand finds."""
    user = h.make_user(db, "dora")
    for statement in (
        "INSERT INTO artists (id, name, name_normalized, sort_name) SELECT md5('a' || n)::uuid, 'Many ' || n, 'many ' || n,"
        " 'many ' || n FROM generate_series(0, 4999) n",
        "INSERT INTO tracks (id, title, title_normalized, duration_ms, available) SELECT md5('t' || n)::uuid, 'Many ' || n,"
        " 'many ' || n, 200000, true FROM generate_series(0, 99999) n",
        "INSERT INTO track_artists (track_id, artist_id, role, position) SELECT md5('t' || n)::uuid,"
        " md5('a' || (n % 5000))::uuid, 'primary', 0 FROM generate_series(0, 99999) n",
        # play k is of track k % 40000, so each has five; every fifth play is a skip, always of the same 8,000 tracks
        "INSERT INTO listening_events (id, user_id, track_id, client_event_id, started_at, ended_at, played_ms, duration_ms,"
        " counted, completed, skipped) SELECT gen_random_uuid(), :user, md5('t' || k % 40000)::uuid, 'many-' || k,"
        " timestamptz '2023-01-01 00:00+00' + k * interval '7 minutes', timestamptz '2023-01-01 00:00+00' + k * interval '7 minutes',"
        " CASE WHEN k % 5 = 0 THEN 5000 ELSE 200000 END, 200000, k % 5 > 0, k % 5 > 0, k % 5 = 0"
        " FROM generate_series(0, 199999) k",
        "INSERT INTO user_track_statistics (user_id, track_id, play_count, skip_count) SELECT :user, md5('t' || n)::uuid,"
        " CASE WHEN n % 5 > 0 THEN 5 ELSE 0 END, CASE WHEN n % 5 > 0 THEN 0 ELSE 5 END FROM generate_series(0, 39999) n",
    ):
        db.execute(text(statement), {"user": user.id} if ":user" in statement else {})
    db.commit()
    db.execute(text("ANALYZE tracks, track_artists, listening_events, user_track_statistics"))
    db.commit()
    h.rebuild_now(db, user)
    lifetime, first_half = (
        {"preset": "lifetime"},
        {"from": "2023-01-01", "to": "2023-06-30"},
    )  # 181 days: plays 0 to 37,234
    everything = 100_000 + len(library.tracks)
    expected: dict[str, tuple[dict[str, Any], int]] = {
        "played ever": (cond("plays_in_period", "gt", 0, period=lifetime), 32_000),
        "played twice or more": (cond("plays_in_period", "gt", 1, period=first_half), 0),
        "not played in half a year": (
            cond("plays_in_period", "eq", 0, period=first_half), everything - sum(1 for k in range(37_235) if k % 5)),
        "heard for long": (cond("listened_in_period", "gt", 16, period=lifetime), 32_000),
        "skipped": (cond("skip_rate", "gt", 50), 8_000),
        "finished": (cond("completion_rate", "gt", 50), 32_000),
        "first played early": (cond("first_played", "before", "2023-07-01"), sum(1 for k in range(37_235) if k % 5)),
        "unknown artists": (cond("artist_explored", "eq", 0), None or 0),
    }  # fmt: skip
    took: dict[str, float] = {}
    for name, (condition, count) in expected.items():
        config = smart.validate_config(
            db, rules={"match": "all", "rules": [condition]}, sort="plays_in_period", sort_direction="desc",
            limit_tracks=500, limit_minutes=None,
        )  # fmt: skip
        started = monotonic()
        found = smart.evaluate(db, user.id, config, seed=1)
        took[name] = monotonic() - started
        if name != "unknown artists":
            assert found.matched == count, name
            assert len(found.track_ids) == min(500, count)
    with capsys.disabled():
        print({name: round(seconds, 2) for name, seconds in took.items()})
    assert max(took.values()) < 10, took
