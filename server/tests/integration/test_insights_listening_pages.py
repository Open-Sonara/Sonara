"""The pages about listening (Phase 43) on small histories counted by hand: rankings, heatmaps, sessions, the history, one artist,
album and track, favorites without a play, and periods beside each other. Now is Wednesday, 18 March 2026, 12:00 UTC."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, NotFound, ValidationFailed
from sonara.models import (
    Album,
    Artist,
    Favorite,
    Playlist,
    PlaylistEntry,
    PreferenceChange,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
    UserTrackStatistics,
)
from sonara.services.insights import compare as comparisons
from sonara.services.insights import query as engine
from sonara.services.insights.listening import (
    albums,
    artists,
    asking,
    comparing,
    heatmaps,
    overview,
    plays,
    rankings,
    session_pages,
    tracks,
)
from sonara.services.insights.listening.asking import SESSIONS, Asked, both
from sonara.services.insights.query import CompareRequest, Period
from tests import insights_helpers as h
from tests.insights_helpers import NOW, Library, Listen

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def nothing_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every page is counted anew: these tests write plays without telling anybody."""
    monkeypatch.setattr(asking.cache, "get", lambda key: None)


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


@pytest.fixture
def music(db: Session) -> Library:
    found = h.small_library(db)
    found.artists.update((name, i) for i, name in db.execute(select(Artist.id, Artist.name)))
    db.execute(update(Track).values(search_text=func.lower(Track.title)))  # the scanner writes it
    db.commit()
    return found


def ctx(db: Session, user: User) -> engine.Context:
    return engine.context(db, user, now=NOW)


def between(first: date, last: date) -> Period:
    return Period(from_=first, to=last)


def at(month: int, day: int, hour: int = 12, minute: int = 0, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def all_time() -> Asked:
    return Asked(Period(preset="lifetime"))


def week(**more: Any) -> Asked:
    return Asked(Period(preset="last_7"), "previous", **more)


def value(page: Mapping[str, Any], key: str, what: str = "value") -> Any:
    return next(f for f in page["figures"] if f["key"] == key)[what]


def places(page: Mapping[str, Any], metric: str = "plays") -> list[tuple[str, Any, Any]]:
    """``(name, value, change of rank)`` of a ranking's rows."""
    return [
        (next(iter(r["keys"].values()))["label"], r["values"][metric]["value"], r["rank_change"])
        for r in page["answer"]["rows"]
    ]


# --- rankings ---------------------------------------------------------------------------------------------------------------


def test_rankings_and_how_places_changed(db: Session, ana: User, music: Library) -> None:
    h.listen(
        db, ana,
        *(Listen(music["Alpha 1"], at(3, 16, 9 + n)) for n in range(3)), *(Listen(music["Beta 1"], at(3, 17, 9 + n)) for n in range(2)),
        Listen(music["Delta 1"], at(3, 17, 20)),  # with Alpha on it: a play for both
        *(Listen(music["Beta 1"], at(3, 10, 9 + n)) for n in range(3)), Listen(music["Alpha 1"], at(3, 10, 20)),
    )  # fmt: skip
    c = ctx(db, ana)
    assert places(rankings.ranking(c, week(), "tracks")) == [
        ("Alpha 1", 3, 1),
        ("Beta 1", 2, -1),
        ("Delta 1", 1, None),
    ]
    assert places(rankings.ranking(c, week(), "artists")) == [
        ("Alpha", 4, 1),
        ("Beta", 2, -1),
        ("Delta", 1, None),
    ]
    assert places(rankings.ranking(c, week(), "genres")) == [("Test rock", 4, 1), ("Test electronic", 3, -1)]
    assert places(rankings.ranking(c, week(), "decades"))[0][:2] == ("1990s", 3)
    first = rankings.ranking(c, week(), "tracks", limit=2)
    assert first["next_offset"] == 2 and len(first["answer"]["rows"]) == 2
    rest = rankings.ranking(c, week(), "tracks", limit=2, offset=2)
    assert rest["next_offset"] is None and [p[0] for p in places(rest)] == ["Delta 1"]
    assert first["request"] == {"dataset": "listening", "filters": None, "period": {"preset": "last_7"}}


def test_a_corrected_credit_moves_no_rank(db: Session, ana: User, music: Library) -> None:
    """Both periods are counted with today's credits (IL19): the plays move in both."""
    h.listen(db, ana, *(Listen(music["Alpha 1"], at(3, 16, 9 + n)) for n in range(3)), Listen(music["Beta 1"], at(3, 17)),
             *(Listen(music["Alpha 1"], at(3, 9, 9 + n)) for n in range(3)), Listen(music["Beta 1"], at(3, 10)))  # fmt: skip
    assert places(rankings.ranking(ctx(db, ana), week(), "artists")) == [("Alpha", 3, 0), ("Beta", 1, 0)]
    db.execute(
        update(TrackArtist)
        .where(TrackArtist.track_id == music["Alpha 1"].id)
        .values(artist_id=music.artists["Gamma"])
    )
    db.commit()
    assert places(rankings.ranking(ctx(db, ana), week(), "artists")) == [("Gamma", 3, 0), ("Beta", 1, 0)]


def test_every_kind_in_every_order(db: Session, ana: User, music: Library) -> None:
    h.listen(db, ana, Listen(music["Beta 3"], at(3, 17)), Listen(music["Gamma 1"], at(3, 17, 13)))
    c = ctx(db, ana)
    for kind in rankings.KINDS:
        for order in rankings.ORDERS:
            page = rankings.ranking(c, week(), kind, order=order)
            assert page["answer"]["query"]["sort"][0]["by"] == order, (kind, order)
    assert places(rankings.ranking(c, week(), "versions"))[0][:2] == ("Remix", 1)
    with pytest.raises(NotFound):
        rankings.ranking(c, week(), "moons")
    for wrong in (
        {"order": "length"},
        {"metrics": ("plays", "starts", "skips", "completed", "partial", "rating", "sessions")},
    ):
        with pytest.raises(ValidationFailed):
            rankings.ranking(c, week(), "tracks", **wrong)  # type: ignore[arg-type]


# --- heatmaps ---------------------------------------------------------------------------------------------------------------


def test_when_somebody_listens(db: Session, ana: User, music: Library) -> None:
    h.set_timezone(db, ana, h.EAST)
    source = h.make_source(db, ana)
    h.listen(db, ana, Listen(music["Alpha 1"], datetime(2026, 3, 9, 8)), Listen(music["Beta 1"], datetime(2026, 3, 9, 8, 30)),
             Listen(music["Alpha 1"], datetime(2026, 3, 16, 8)), Listen(music["Alpha 1"], datetime(2026, 3, 17, 22)))  # fmt: skip
    h.imported(db, ana, source, music["Alpha 2"], date(2026, 3, 17))
    c, asked = ctx(db, ana), Asked(Period(preset="last_30"))
    page = heatmaps.heatmap(c, asked, "hour_weekday", metric="plays")
    cells = {
        (r["keys"]["weekday"]["id"], r["keys"]["hour"]["id"]): r["values"]["plays"]["value"]
        for r in page["answer"]["rows"]
    }
    assert (
        cells[("1", "8")] == 3
        and cells[("2", "22")] == 1
        and cells[("2", None)] == 1
        and sum(cells.values()) == 5
    )
    assert page["busiest"][0]["keys"]["hour"]["label"] == "08:00" and len(page["busiest"]) == 2
    days = {d["keys"]["weekday"]: d["days"] for d in page["days"]}
    assert (
        days["1"] == 2 and days["4"] == 2 and days["5"] == 1
    )  # from the first play, a Monday, to Thursday: it is the 19th there
    # what is behind a cell: its plays, and its recordings
    monday = next(
        r for r in page["answer"]["rows"] if r["keys"]["hour"]["id"] == "8" and r["values"]["plays"]["value"]
    )
    behind = plays.history_page(c, Asked(asked.period, filters=monday["drill"]))
    assert [(p["title"], p["day"]) for p in behind["items"]] == [("Alpha 1", "2026-03-16"), ("Beta 1", "2026-03-09"),
                                                                 ("Alpha 1", "2026-03-09")]  # fmt: skip
    only = heatmaps.heatmap(
        c, Asked(asked.period, filters=asking.is_("artist", str(music.artists["Beta"]))), "weekday"
    )
    assert only["answer"]["totals"]["plays"]["value"] == 1
    for kind in heatmaps.KINDS:
        found = heatmaps.heatmap(c, asked, kind)
        assert found["answer"]["totals"]["plays"]["value"] == 5, kind
    for wrong in ({"kind": "moon"}, {"kind": "hour", "metric": "rating"}):
        with pytest.raises(ValidationFailed):
            heatmaps.heatmap(c, asked, **wrong)


def test_days_that_never_were_have_no_cell(db: Session, ana: User, music: Library) -> None:
    h.listen(db, ana, Listen(music["Alpha 1"], at(2, 3)), Listen(music["Alpha 1"], at(11, 5, year=2025)))
    page = heatmaps.heatmap(ctx(db, ana), Asked(Period(preset="lifetime")), "years", metric="plays")
    cells = {(r["keys"]["year"]["id"], r["keys"]["month_of_year"]["id"]) for r in page["answer"]["rows"]}
    assert ("2025", "11") in cells and ("2026", "2") in cells
    assert ("2025", "10") not in cells and ("2026", "4") not in cells  # before the first play, and not yet


# --- sessions -----------------------------------------------------------------------------------------------------------------


@pytest.fixture
def evenings(db: Session, ana: User, music: Library) -> list[str]:
    """Monday evening: Alpha 1 to the end, Alpha 2 in part, Alpha 1 again, Beta 1 skipped. Tuesday morning: Beta 1, Alpha 1."""
    monday = h.listen(db, ana, Listen(music["Alpha 1"], at(3, 16, 20)), Listen(music["Alpha 2"], at(3, 16, 20, 4)),
                      Listen(music["Alpha 1"], at(3, 16, 20, 8)), Listen(music["Beta 1"], at(3, 16, 20, 12), 5_000))  # fmt: skip
    tuesday = h.listen(
        db, ana, Listen(music["Beta 1"], at(3, 17, 8)), Listen(music["Alpha 1"], at(3, 17, 8, 4))
    )
    return [str(monday[0]), str(tuesday[0])]


def test_the_list_of_sessions(db: Session, ana: User, evenings: list[str]) -> None:
    c = ctx(db, ana)
    asked = Asked(Period(preset="last_30"), dataset=SESSIONS)
    page = session_pages.session_list(c, asked)
    tuesday, monday = page["items"]
    assert [monday["id"], tuesday["id"]] == evenings
    assert (monday["starts"], monday["plays"], monday["skips"], monday["completed"], monday["tracks"]) == (
        4,
        3,
        1,
        2,
        3,
    )
    assert monday["length_ms"] == 725_000 and monday["listened_ms"] == 545_000  # 20:00:00 to 20:12:05
    assert [(a["label"], a["plays"]) for a in monday["artists"]] == [("Alpha", 3)] and monday[
        "different_artists"
    ] == 1
    assert [(g["label"], g["plays"]) for g in tuesday["genres"]] in (
        [("Test rock", 1), ("Test electronic", 1)], [("Test electronic", 1), ("Test rock", 1)])  # fmt: skip
    assert (
        page["totals"]["sessions"] == 2
        and page["totals"]["longest_ms"] == 725_000
        and page["totals"]["plays"] == 5
    )
    for order, first in (("newest", 1), ("longest", 0), ("most_music", 0), ("most_plays", 0)):
        one = session_pages.session_list(c, asked, order=order, limit=1)
        two = session_pages.session_list(c, asked, order=order, limit=1, cursor=one["next_cursor"])
        assert [one["items"][0]["id"], two["items"][0]["id"]] == [evenings[first], evenings[1 - first]], order
        assert two["next_cursor"] is None and two["totals"] is None
    with pytest.raises(BadRequest):
        session_pages.session_list(
            c, asked, order="longest", cursor=session_pages.session_list(c, asked, limit=1)["next_cursor"]
        )
    short = Asked(
        Period(preset="last_30"), dataset=SESSIONS, filters={"field": "plays", "op": "lt", "value": 3}
    )
    assert [s["id"] for s in session_pages.session_list(c, short)["items"]] == [evenings[1]]


def test_one_session_and_two_beside_each_other(
    db: Session, ana: User, music: Library, evenings: list[str]
) -> None:
    c = ctx(db, ana)
    page = session_pages.session(c, uuid.UUID(evenings[0]))
    assert page["outcomes"]["pattern"] == ["completed", "partial", "completed", "skipped"]
    assert [(r["title"], r["plays"]) for r in page["repeated"]] == [("Alpha 1", 2)]
    assert page["energy"]["mean"] == 0.8 and [p["energy"] for p in page["energy"]["points"]] == [
        0.8,
        0.8,
        0.8,
    ]
    assert [p["title"] for p in page["plays"]] == ["Alpha 1", "Alpha 2", "Alpha 1", "Beta 1"]
    assert page["track_ids"] == [
        str(music[t].id) for t in ("Alpha 1", "Alpha 2", "Alpha 1")
    ]  # to play it again
    share = page["breakdowns"]["artists"]
    assert [(v["label"], v["share"]) for v in share["values"]] == [("Alpha", 100.0)] and share["part_of"] == 3
    both_ = session_pages.compare(c, [uuid.UUID(i) for i in evenings])
    common = {name: [i["label"] for i in found["items"]] for name, found in both_["common"].items()}
    assert common == {"tracks": ["Alpha 1"], "artists": ["Alpha"], "genres": ["Test rock"]}
    bob = h.make_user(db, "bob")
    with pytest.raises(NotFound):
        session_pages.session(ctx(db, bob), uuid.UUID(evenings[0]))
    with pytest.raises(ValidationFailed):
        session_pages.compare(c, [uuid.UUID(evenings[0])] * 2)


# --- the history --------------------------------------------------------------------------------------------------------------


def test_the_history_page_by_page(db: Session, ana: User, music: Library, evenings: list[str]) -> None:
    source = h.make_source(db, ana, "Old player")
    h.imported(db, ana, source, None, date(2026, 3, 15), title="Lost Song", artist="Nobody")
    c, asked = ctx(db, ana), Asked(Period(preset="last_30"))
    seen: list[dict[str, Any]] = []
    cursor = None
    while True:
        page = plays.history_page(c, asked, cursor=cursor, limit=3)
        if cursor is None:
            assert page["totals"] == {"starts": 7, "plays": 6, "listened_ms": 905_000}
        else:
            assert page["totals"] is None
        seen += page["items"]
        if (cursor := page["next_cursor"]) is None:
            break
    assert [p["title"] for p in seen] == [
        "Alpha 1",
        "Beta 1",
        "Beta 1",
        "Alpha 1",
        "Alpha 2",
        "Alpha 1",
        "Lost Song",
    ]
    lost = seen[-1]
    assert (
        lost["track_id"] is None and lost["played_ms"] is None and lost["outcome"] is None
    )  # not known, not 0
    assert lost["time_precision"] == "day" and lost["imported_from"]["label"] == "Old player"
    skipped = plays.history_page(c, Asked(asked.period, filters=asking.is_("outcome", "skipped")))
    assert [p["title"] for p in skipped["items"]] == ["Beta 1"]
    for words, titles in (
        ("alpha 2", ["Alpha 2"]),
        ("lost", ["Lost Song"]),
        ("nobody song", ["Lost Song"]),
        ("%", []),
        ("zzz", []),
    ):
        assert [p["title"] for p in plays.history_page(c, asked, q=words)["items"]] == titles, words
    with pytest.raises(BadRequest):
        plays.history_page(c, asked, cursor="nonsense")


# --- one artist ------------------------------------------------------------------------------------------------------------------


@pytest.fixture
def year(db: Session, ana: User, music: Library) -> None:
    """2025: Alpha 1 on 5, 6 and 7 January, Beta 1 four times on the 20th, Alpha 2 twice in February, Delta 1 (with Alpha) on
    1 March. 2026: Alpha 1 yesterday. Eleven plays."""
    h.listen(
        db, ana, *(Listen(music["Alpha 1"], at(1, d, year=2025)) for d in (5, 6, 7)),
        *(Listen(music["Beta 1"], at(1, 20, 12 + n, year=2025)) for n in range(4)),
        *(Listen(music["Alpha 2"], at(2, 10, 12 + n, year=2025)) for n in range(2)),
        Listen(music["Delta 1"], at(3, 1, year=2025)), Listen(music["Alpha 1"], at(3, 17)),
    )  # fmt: skip


def test_one_artist(db: Session, ana: User, music: Library, year: None) -> None:
    page = artists.artist(ctx(db, ana), all_time(), music.artists["Alpha"])
    assert page["artist"]["label"] == "Alpha" and value(page, "plays") == 7 and page["plays_ever"] == 7
    assert value(page, "share_plays") == 63.64  # 7 of 11
    assert (
        page["first_listen"]["day"] == "2025-01-05"
        and page["first_listen"]["recording"]["title"] == "Alpha 1"
    )
    assert page["last_listen"]["day"] == "2026-03-17" and page["last_listen"]["days_ago"] == 1
    assert (page["peak"]["from"], page["peak"]["to"], page["peak"]["plays"]) == (
        "2025-01-01",
        "2025-03-31",
        6,
    )
    assert (page["streak"]["days"], page["streak"]["from"], page["streak"]["to"]) == (
        3,
        "2025-01-05",
        "2025-01-07",
    )
    assert page["streak"]["current"] == 1 and page["streak"]["active_days"] == 6
    library = page["library"]  # Alpha 1 to 3, and Delta 1 to 3 they are on
    assert (library["tracks"], library["tracks_played"], library["tracks_heard"]) == (6, 3, 2)
    assert (library["albums"], library["albums_started"], library["albums_heard"]) == (2, 2, 0)
    assert [(a["label"], a["tracks_heard"], a["state"]) for a in library["albums_list"]] == [
        ("Alpha album", 1, "partly"), ("Delta album", 1, "partly")]  # fmt: skip
    (after,) = page["found_after"]  # Beta came after them too, and sounds like something else
    assert after["label"] == "Delta" and after["first_day"] == "2025-03-01" and set(after["reasons"]) == {
        "same_genres", "same_recordings"}  # fmt: skip
    assert [r["keys"]["track"]["label"] for r in page["tracks"]["rows"]] == ["Alpha 1", "Alpha 2", "Delta 1"]
    with pytest.raises(NotFound):
        artists.artist(ctx(db, ana), all_time(), uuid.uuid4())


def test_an_artist_in_one_period_against_another(db: Session, ana: User, music: Library, year: None) -> None:
    asked = Asked(between(date(2025, 2, 1), date(2025, 2, 28)), between(date(2025, 1, 1), date(2025, 1, 31)))
    page = artists.artist(ctx(db, ana), asked, music.artists["Alpha"])
    assert (value(page, "plays"), value(page, "plays", "previous")) == (2, 3)
    assert (value(page, "share_plays"), value(page, "share_plays", "previous")) == (100.0, 42.86)
    assert (
        value(page, "plays", "percent") is None and not page["comparison"]["enough_data"]
    )  # far from 20 plays
    assert page["plays_ever"] == 7 and page["first_listen"]["day"] == "2025-01-05"  # whatever the period


def test_artists_beside_each_other(db: Session, ana: User, music: Library, year: None) -> None:
    ids = [music.artists[n] for n in ("Alpha", "Delta", "Beta", "Gamma")]
    page = artists.compare(ctx(db, ana), all_time(), ids)
    assert [i["artist"]["label"] for i in page["items"]] == ["Alpha", "Delta", "Beta", "Gamma"]
    assert [value(i, "plays") for i in page["items"]] == [7, 1, 4, 0] and page["tracks_together"] == 0
    assert page["items"][3]["first_listen"] is None and page["items"][3]["peak"] is None
    assert artists.compare(ctx(db, ana), all_time(), ids[:2])["tracks_together"] == 3
    for wrong in (ids[:1], [ids[0], ids[0]], [uuid.uuid4() for _ in range(6)]):
        with pytest.raises(ValidationFailed):
            artists.compare(ctx(db, ana), all_time(), wrong)


# --- one album --------------------------------------------------------------------------------------------------------------------


def make_record(
    db: Session, title: str, count: int, *, group: ReleaseGroup | None = None
) -> tuple[Album, list[Track]]:
    """An album of ``count`` numbered tracks of 200 seconds."""
    album = h.make_album(db, title, "Echo")
    album.release_group_id = group.id if group is not None else None
    songs = [h.song(db, f"{title} {n}", artist="Echo", album=album, file=True) for n in range(1, count + 1)]
    for n, track in enumerate(songs, start=1):
        track.disc_number, track.track_number = 1, n
    db.commit()
    return album, songs


def in_a_row(songs: list[Track], start: datetime, ms: int = 200_000) -> list[Listen]:
    return [Listen(t, start + n * timedelta(milliseconds=ms + 2_000), ms) for n, t in enumerate(songs)]


def test_one_album(db: Session, ana: User) -> None:
    group = ReleaseGroup(title="Waves", title_key="waves")
    db.add(group)
    db.flush()
    waves, (one, two, three, four) = make_record(db, "Waves", 4, group=group)
    deluxe, extra = make_record(db, "Waves Deluxe", 2, group=group)
    source = h.make_source(db, ana)
    h.listen(
        db, ana, *in_a_row([one, two, three], at(3, 10, 20)),  # a run of three
        *in_a_row([one, two], at(3, 11, 20)),  # two are none
        Listen(one, at(3, 12, 20)), Listen(two, at(3, 12, 20, 30)), Listen(three, at(3, 12, 20, 40)),  # with a break
        Listen(two, at(3, 13), 5_000), Listen(two, at(3, 14), 5_000), Listen(three, at(3, 14), 5_000),
        Listen(extra[0], at(3, 14, 18)),
    )  # fmt: skip
    h.imported(db, ana, source, four, at(1, 5))  # nobody knows whether it was heard to the end
    page = albums.album(ctx(db, ana), all_time(), waves.id)
    assert (
        value(page, "plays") == 9 and value(page, "completion_rate") == 100.0
    )  # of the 8 that say how they ended
    heard = page["heard"]
    assert (heard["tracks"], heard["tracks_played"], heard["tracks_heard"], heard["tracks_not_known"]) == (
        4,
        4,
        3,
        1,
    )
    assert heard["state"] == "unknown" and heard["share_heard"] == 75.0
    rows = {t["title"]: t for t in page["tracks"]}
    assert list(rows) == ["Waves 1", "Waves 2", "Waves 3", "Waves 4"] and [
        t["number"] for t in page["tracks"]
    ] == [1, 2, 3, 4]
    assert [(t["plays"], t["skips"], t["heard"]) for t in rows.values()] == [
        (3, 0, True),
        (3, 2, True),
        (2, 1, True),
        (1, 0, None),
    ]
    assert rows["Waves 2"]["skip_rate"] == 40.0 and rows["Waves 4"]["completion_rate"] is None
    order = page["in_order"]
    assert (order["runs"], order["full"], order["last_full"]) == (1, 0, None)
    assert order["longest"] == {"tracks": 3, "day": "2026-03-10"} and order["untimed_plays"] == 0
    assert page["most_skipped"] == [str(two.id), str(three.id)] and page["most_repeated"][:2] == [
        str(two.id),
        str(one.id),
    ]
    assert page["unplayed"] == [] and page["unfinished"] == []
    (other,) = page["editions"]  # on its own, never added up
    assert other["id"] == str(deluxe.id) and (other["plays"], other["tracks_heard"], other["state"]) == (
        1,
        1,
        "partly",
    )
    assert page["first_listen"]["day"] == "2026-01-05" and page["last_listen"]["day"] == "2026-03-12"
    h.listen(db, ana, *in_a_row([one, two, three, four], at(3, 15, 9)))
    again = albums.album(ctx(db, ana), all_time(), waves.id)
    assert (
        again["heard"]["state"] == "full"
        and again["in_order"]["full"] == 1
        and again["in_order"]["last_full"] == "2026-03-15"
    )


def test_album_tracks_that_are_not_played(db: Session, ana: User) -> None:
    """What isn't played is there with 0, what becomes of it can become a playlist."""
    album, (one, two, three) = make_record(db, "Stones", 3)
    h.listen(db, ana, Listen(one, at(3, 10)), Listen(two, at(3, 10, 13), 100_000))
    for track in (one, two):  # what playing in Sonara also writes: the library's numbers rest on it
        db.add(UserTrackStatistics(user_id=ana.id, track_id=track.id, play_count=1))
    db.commit()
    c = ctx(db, ana)
    page = albums.album(c, all_time(), album.id)
    assert page["heard"]["state"] == "partly" and page["unplayed"] == [str(three.id)]
    assert page["unfinished"] == [str(two.id), str(three.id)]
    behind = h.tracks_behind(db, ana, engine.ItemsRequest.model_validate(page["requests"]["unplayed"]))
    assert [i["track_id"] for i in behind["items"]] == [str(three.id)]
    skipped = h.tracks_behind(db, ana, engine.ItemsRequest.model_validate(page["requests"]["skipped"]))
    assert skipped["items"] == []
    assert page["missing"]["owned"] == 3


def test_albums_never_heard_in_full(db: Session, ana: User) -> None:
    _, a = make_record(db, "Almost", 4)
    begun, b = make_record(db, "Begun", 4)
    _, done = make_record(db, "Done", 2)
    _, p = make_record(db, "Perhaps", 2)
    make_record(db, "Never", 3)
    source = h.make_source(db, ana)
    h.listen(
        db,
        ana,
        *(
            Listen(t, at(3, 10, n))
            for n, t in enumerate((a[0], a[1], a[2], b[0], b[0], b[0], b[0], *done, p[0]))
        ),
    )
    h.imported(db, ana, source, p[1], at(1, 5))
    c = ctx(db, ana)
    page = albums.unfinished(c)
    assert [(i["label"], i["tracks_heard"]) for i in page["items"]] == [("Almost", 3), ("Begun", 1)]
    assert page["items"][0]["unfinished"] == [str(a[3].id)] and page["items"][1]["unfinished"] == [
        str(t.id) for t in b[1:]
    ]
    assert (page["total"], page["heard_in_full"], page["not_known"]) == (2, 1, 1)
    assert [i["label"] for i in albums.unfinished(c, order="most_plays")["items"]] == ["Begun", "Almost"]
    assert albums.unfinished(c, limit=1)["next_offset"] == 1
    assert [i["id"] for i in albums.unfinished(c, limit=1, offset=1)["items"]] == [str(begun.id)]


# --- one track ---------------------------------------------------------------------------------------------------------------------


def story(page: Mapping[str, Any]) -> list[tuple[str, str]]:
    return [(e["kind"], e["day"]) for e in page["timeline"] if e["kind"] != "added"]


def test_the_story_of_a_track(db: Session, ana: User, music: Library) -> None:
    track = music["Alpha 2"]
    h.listen(
        db, ana, Listen(track, at(1, 5, year=2024), 100_000), Listen(track, at(1, 6, year=2024), 220_000),
        *(Listen(track, at(3, 1 + n, year=2024)) for n in range(12)), *(Listen(track, at(4, 1 + n, year=2024)) for n in range(10)),
        Listen(track, at(1, 10, year=2025)), *(Listen(track, at(1, 10, 18, n, year=2025)) for n in range(0, 20, 5)),
    )  # fmt: skip
    changes = (
        ("liked", at(4, 2, year=2024), {}),
        ("unliked", at(5, 2, year=2024), {}),
        ("rated", at(6, 2, year=2024), {"new": 4}),
    )
    for kind, when, more in changes:
        db.add(PreferenceChange(user_id=ana.id, kind=kind, entity_type="track", entity_id=track.id, track_id=track.id,
                                occurred_at=when, **more))  # fmt: skip
    mine = Playlist(owner_id=ana.id, name="Mornings", position="a")
    db.add(mine)
    db.flush()
    db.add(
        PlaylistEntry(
            playlist_id=mine.id,
            track_id=track.id,
            position="a",
            added_by_id=ana.id,
            added_at=at(2, 1, year=2024),
        )
    )
    db.commit()
    page = tracks.track(ctx(db, ana), all_time(), str(track.id))
    assert story(page) == [
        ("peak", "2024-01-01"), ("first_listen", "2024-01-05"), ("first_completed", "2024-01-06"), ("playlist_added", "2024-02-01"),
        ("on_repeat", "2024-03-01"), ("liked", "2024-04-02"), ("unliked", "2024-05-02"), ("rated", "2024-06-02"),
        ("came_back", "2025-01-10"),
    ]  # fmt: skip
    told = {e["kind"]: e for e in page["timeline"]}
    assert (told["peak"]["plays"], told["peak"]["to"]) == (14, "2024-03-31")
    assert (told["on_repeat"]["plays"], told["on_repeat"]["to"]) == (22, "2024-04-30")
    assert (
        told["came_back"]["days"] == 275
        and told["rated"]["new"] == 4
        and told["playlist_added"]["playlist"]["label"] == "Mornings"
    )
    assert page["best_day"] == {"day": "2025-01-10", "plays": 5} and page["changes_since"] == "2024-04-02"
    assert (
        page["track"]["album"]["label"] == "Alpha album" and page["plays_ever"] == value(page, "plays") == 29
    )
    assert page["lately"]["less"] is False and page["lately"]["plays"] == 0


def test_less_often_lately_is_only_said_when_it_is_known(db: Session, ana: User, music: Library) -> None:
    track = music["Alpha 1"]
    h.listen(db, ana, Listen(music["Beta 1"], at(1, 1, year=2025)), *(Listen(track, at(11, n, year=2025)) for n in range(1, 9)),
             *(Listen(track, at(2, n)) for n in range(1, 4)))  # fmt: skip
    page = tracks.track(ctx(db, ana), all_time(), str(track.id))
    assert page["lately"] == {"days": 90, "from": "2025-12-19", "plays": 3, "before": 8, "less": True}
    assert ("less_often", "2025-12-19") in story(page)
    assert not any("dislike" in e["label"].lower() for e in page["timeline"])
    h.listen(db, ana, Listen(track, at(2, 4)))  # half is not fewer than half
    assert tracks.track(ctx(db, ana), all_time(), str(track.id))["lately"]["less"] is False
    db.execute(update(User).where(User.id == ana.id).values(history_enabled=False))
    db.commit()
    db.refresh(ana)
    page = tracks.track(ctx(db, ana), all_time(), str(track.id))  # plays may be missing
    assert page["lately"]["less"] is None and "less_often" not in dict(story(page))


def test_versions_of_a_song(db: Session, ana: User) -> None:
    original = h.song(db, "Glow", artist="Nova")
    fast = h.song(db, "Glow (Nightcore)", artist="Nova", versions=["nightcore"])
    live = h.song(db, "Glow (Live)", artist="Nova", versions=["live"])
    h.work(db, "Glow", original, fast, live)
    h.listen(db, ana, *(Listen(original, at(5, n, year=2024)) for n in range(1, 6)), *(Listen(fast, at(5, n, year=2025)) for n in range(1, 7)),
             *(Listen(original, at(6, n, year=2025)) for n in range(1, 3)))  # fmt: skip
    for key in (original, fast):
        page = tracks.track(ctx(db, ana), Asked(between(date(2025, 1, 1), date(2025, 12, 31))), str(key.id))
        assert [(v["title"], v["plays"], v["plays_ever"], v["this"]) for v in page["versions"]] == [
            ("Glow (Nightcore)", 6, 6, key is fast), ("Glow", 2, 7, key is original), ("Glow (Live)", 0, 0, False)]  # fmt: skip
        assert page["versions"][0]["types"] == [{"id": "nightcore", "label": "Nightcore"}]
        (switch,) = [e for e in page["timeline"] if e["kind"] == "version_switch"]
        assert switch["day"] == "2025-01-01" and switch["plays"] == 6
        assert (switch["versions"]["from"]["title"], switch["versions"]["to"]["title"]) == (
            "Glow",
            "Glow (Nightcore)",
        )


def test_a_recording_that_is_not_in_the_library(db: Session, ana: User, music: Library) -> None:
    from sonara.services.timemachine import keys

    source = h.make_source(db, ana)
    key = keys.snapshot_key("Lost Song", "Nobody")
    for day in (4, 5):
        h.imported(db, ana, source, None, date(2025, 5, day), title="Lost Song", artist="Nobody")
    page = tracks.track(ctx(db, ana), all_time(), key)
    assert (
        page["track"]["title"] == "Lost Song"
        and page["track"]["track_id"] is None
        and not page["track"]["in_library"]
    )
    assert (
        value(page, "plays") == 2 and value(page, "completion_rate") is None and page["streak"]["days"] == 2
    )
    assert (
        story(page) == [("first_listen", "2025-05-04")]
        and page["timeline"][0]["at"] is None
        and page["timeline"][0]["imported"]
    )
    bob = h.make_user(db, "bob")
    for wrong in (key, keys.snapshot_key("Other", "Nobody"), "s:../../etc", str(uuid.uuid4())):
        with pytest.raises(NotFound):
            tracks.track(ctx(db, bob), all_time(), wrong)


def test_a_favorite_whose_date_an_import_did_not_know(db: Session, ana: User, music: Library) -> None:
    db.add(
        Favorite(
            user_id=ana.id,
            entity_type="track",
            entity_id=music["Alpha 1"].id,
            created_at=at(3, 1),
            date_known=False,
        )
    )
    db.commit()
    (liked,) = [
        e
        for e in tracks.track(ctx(db, ana), all_time(), str(music["Alpha 1"].id))["timeline"]
        if e["kind"] == "liked"
    ]
    assert not liked["date_known"] and liked["at"] is None and liked["imported"]


def test_favorites_without_a_play_for_long(db: Session, ana: User, music: Library) -> None:
    today = NOW.date()
    old, recent, never, older, fine = (
        music[t] for t in ("Alpha 1", "Alpha 2", "Alpha 3", "Beta 1", "Beta 2")
    )
    h.days(db, ana, {today - timedelta(days=400): 3}, track=old)
    h.days(db, ana, {today - timedelta(days=1): 1}, track=recent)
    h.days(db, ana, {today - timedelta(days=500): 5}, track=older)
    h.like(db, ana, old, recent, older)
    h.rate(db, ana, never, 5)
    h.rate(db, ana, fine, 3)
    c = ctx(db, ana)
    page = tracks.unplayed_favorites(c)
    assert page["days"] == 365 and [i["title"] for i in page["items"]] == ["Beta 1", "Alpha 1", "Alpha 3"]
    assert (page["total"], page["never_played"], page["favorites"]) == (3, 1, 4) and page["uncertain"] is None
    assert (
        page["items"][0]["days_ago"] == 500
        and page["items"][0]["liked"]
        and page["items"][0]["rating"] is None
    )
    assert page["items"][2]["last_day"] is None and page["items"][2]["rating"] == 5
    assert page["track_ids"] == [str(t.id) for t in (older, old, never)]
    assert [i["title"] for i in tracks.unplayed_favorites(c, order="longest_ago", limit=1)["items"]] == [
        "Beta 1"
    ]
    assert [i["title"] for i in tracks.unplayed_favorites(c, days=450)["items"]] == ["Beta 1", "Alpha 3"]


# --- periods beside each other --------------------------------------------------------------------------------------------------------


@pytest.fixture
def months(db: Session, ana: User, music: Library) -> None:
    """December: Gamma 1 once. January: Alpha 1 twelve times, Beta 1 ten. February: Alpha 1 six, Delta 1 (with Alpha) six,
    Gamma 1 ten."""
    h.listen(
        db, ana, Listen(music["Gamma 1"], at(12, 20, year=2025)),
        *(Listen(music["Alpha 1"], at(1, 1 + n)) for n in range(12)), *(Listen(music["Beta 1"], at(1, 1 + n, 18)) for n in range(10)),
        *(Listen(music["Alpha 1"], at(2, 1 + n)) for n in range(6)), *(Listen(music["Delta 1"], at(2, 1 + n, 18)) for n in range(6)),
        *(Listen(music["Gamma 1"], at(2, 10 + n)) for n in range(10)),
    )  # fmt: skip


FEBRUARY, JANUARY = between(date(2026, 2, 1), date(2026, 2, 28)), between(date(2026, 1, 1), date(2026, 1, 31))
DECEMBER = between(date(2025, 12, 1), date(2025, 12, 31))


def sections(page: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    assert [(s["key"], s["status"]) for s in page["sections"] if s["status"] not in ("ready", "empty")] == []
    return {s["key"]: s for s in page["sections"]}


def test_two_periods_beside_each_other(
    db: Session, ana: User, music: Library, months: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(comparing, "MIN_PLAYS", 12)  # a genre is known of 12 plays in February
    found = {
        k: s["data"]
        for k, s in sections(
            comparisons.page(ctx(db, ana), CompareRequest(period=FEBRUARY, to=JANUARY))
        ).items()
    }
    who = found["artists"]
    assert [(i["label"], i["plays"], i["previous_plays"]) for i in who["new"]["items"]] == [("Delta", 6, 0)]
    assert [(i["label"], i["plays"]) for i in who["returning"]["items"]] == [("Gamma", 10)]  # in December
    assert [(i["label"], i["plays"], i["previous_plays"]) for i in who["gone"]["items"]] == [("Beta", 0, 10)]
    assert who["stayed"] == 1 and [r["keys"]["artist"]["label"] for r in who["top"]["rows"]] == [
        "Alpha",
        "Gamma",
        "Delta",
    ]
    what = found["tracks"]
    assert (what["different"]["value"], what["different"]["previous"]) == (3, 2) and what["new"] == {
        "value": 1,
        "previous": 2,
    }
    assert (what["discovery_rate"]["value"], what["discovery_rate"]["change"]) == (33.33, -66.67)
    assert what["discovery_rate"]["percent"] is None  # points, not percent of percent
    shifts = found["genres"]["shifts"]
    assert shifts["part_of"] == {"value": 12, "previous": 22}  # nothing is known of Gamma
    assert [(i["label"], i["value"], i["previous"], i["change"]) for i in shifts["items"]] == [
        ("Test rock", 100.0, 54.55, 45.45), ("Test electronic", 50.0, 45.45, 4.55)]  # fmt: skip
    sound = {f["key"]: f for f in found["sound"]["figures"]}
    assert (sound["bpm"]["value"], sound["bpm"]["previous"], sound["bpm"]["percent"]) == (107.5, 123.6, None)
    assert (sound["bpm"]["coverage"]["known"], sound["bpm"]["coverage"]["total"]) == (12, 22) and sound[
        "loudness"
    ]["value"] is None
    sat = found["sessions"]["totals"]["totals"]["sessions"]
    assert (sat["value"], sat["previous"]) == (22, 22)
    assert found["library"]["growth"]["totals"]["tracks"]["value"] is None  # no day of it was counted
    assert found["albums"]["top"]["rows"][0]["keys"]["album"]["label"] == "Gamma album"


def test_what_is_known_of_few_plays_or_not_at_all_is_not_compared(
    db: Session, ana: User, music: Library, months: None
) -> None:
    page = comparisons.page(ctx(db, ana), CompareRequest(period=FEBRUARY, to=JANUARY, sections=["genres"]))
    shifts = sections(page)["genres"]["data"]["shifts"]
    assert shifts == {
        "part_of": {"value": 12, "previous": 22},
        "items": [],
    }  # 12 plays say little about genres
    november = between(date(2025, 11, 1), date(2025, 11, 30))  # before the first known play
    page = comparisons.page(ctx(db, ana), CompareRequest(period=FEBRUARY, to=november, sections=["tracks"]))
    different = sections(page)["tracks"]["data"]["different"]
    assert (different["value"], different["previous"], different["change"], different["new"]) == (
        3,
        None,
        None,
        False,
    )


def test_up_to_four_periods(db: Session, ana: User, music: Library, months: None) -> None:
    request = CompareRequest(period=FEBRUARY, to=JANUARY, more=[DECEMBER], sections=["listening", "artists"])
    page = comparisons.page(ctx(db, ana), request)
    assert [p["period"]["from"] for p in page["more"]] == ["2025-12-01"]
    found = sections(page)
    (listened,) = found["listening"]["more"]
    assert listened["status"] == "ready" and listened["data"]["totals"]["plays"] == {
        "value": 22, "previous": 1, "change": 21, "percent": None, "new": False}  # fmt: skip
    (who,) = (m["data"] for m in found["artists"]["more"])  # February against December
    assert [i["label"] for i in who["new"]["items"]] == ["Delta"] and [
        i["label"] for i in who["returning"]["items"]
    ] == ["Alpha"]
    assert who["stayed"] == 1 and who["gone"]["total"] == 0
    with pytest.raises(ValueError, match="more"):
        CompareRequest(period=FEBRUARY, more=[DECEMBER, JANUARY, FEBRUARY])


def test_another_version_of_a_song_leads(db: Session, ana: User) -> None:
    original, fast = h.song(db, "Glow"), h.song(db, "Glow (Nightcore)", versions=["nightcore"])
    h.work(db, "Glow", original, fast)
    h.listen(db, ana, *(Listen(original, at(1, 1 + n)) for n in range(20)), *(Listen(fast, at(2, 1 + n)) for n in range(18)),
             *(Listen(original, at(2, 20, 12 + n)) for n in range(2)))  # fmt: skip
    data = sections(
        comparisons.page(ctx(db, ana), CompareRequest(period=FEBRUARY, to=JANUARY, sections=["versions"]))
    )["versions"]["data"]
    (song,) = data["switched"]
    assert song["work"]["label"] == "Glow" and (song["before"]["title"], song["before"]["plays"]) == (
        "Glow",
        20,
    )
    assert (song["now"]["title"], song["now"]["plays"]) == ("Glow (Nightcore)", 18)


# --- whoever asks ------------------------------------------------------------------------------------------------------------------------

Every = dict[str, Callable[[engine.Context], dict[str, Any]]]


def every_page(music: Library) -> Every:
    who, album = music.artists["Alpha"], music["Alpha 1"].album_id
    assert album is not None
    sat = Asked(Period(preset="lifetime"), dataset=SESSIONS)
    return {
        "overview": lambda c: overview.overview(c, all_time()),
        **{f"ranking {k}": lambda c, k=k: rankings.ranking(c, all_time(), k) for k in rankings.KINDS},
        **{f"heatmap {k}": lambda c, k=k: heatmaps.heatmap(c, all_time(), k) for k in heatmaps.KINDS},
        "history": lambda c: plays.history_page(c, all_time()),
        **{f"sessions {o}": lambda c, o=o: session_pages.session_list(c, sat, order=o) for o in session_pages.ORDERS},
        "artist": lambda c: artists.artist(c, all_time(), who),
        "artists": lambda c: artists.compare(c, all_time(), [who, music.artists["Beta"]]),
        "album": lambda c: albums.album(c, all_time(), album),
        "unfinished": albums.unfinished,
        "track": lambda c: tracks.track(c, all_time(), str(music["Alpha 1"].id)),
        "favorites": tracks.unplayed_favorites,
        "comparison": lambda c: comparisons.page(c, CompareRequest(period=FEBRUARY, to=JANUARY, more=[DECEMBER])),
    }  # fmt: skip


def without_time(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: without_time(v) for k, v in value.items() if k not in ("computed_at", "data_through", "cached")
        }
    return [without_time(v) for v in value] if isinstance(value, list) else value


def test_nobody_sees_what_another_person_played(db: Session, ana: User, music: Library, months: None) -> None:
    pages = every_page(music)
    before = {name: without_time(page(ctx(db, ana))) for name, page in pages.items()}
    bob = h.make_user(db, "bob", role="admin")
    h.listen(db, bob, *(Listen(t, at(2, 1 + n, 12)) for n, t in enumerate(music.tracks.values())),
             *(Listen(music["Alpha 1"], at(1, 1 + n, 20)) for n in range(20)))  # fmt: skip
    h.like(db, bob, *music.tracks.values())
    h.rate(db, bob, music["Alpha 1"], 1)
    db.add(PreferenceChange(user_id=bob.id, kind="unliked", entity_type="track", entity_id=music["Alpha 1"].id,
                            track_id=music["Alpha 1"].id, occurred_at=at(2, 2)))  # fmt: skip
    db.commit()
    for name, page in pages.items():
        assert without_time(page(ctx(db, ana))) == before[name], name


def test_a_person_without_a_history(db: Session, ana: User, music: Library) -> None:
    for name, page in every_page(music).items():
        found = page(ctx(db, ana))
        if name.startswith(("ranking", "heatmap")):
            assert not any(r["values"]["plays"]["value"] for r in found["answer"]["rows"]), name
        elif name == "artist":
            assert (
                found["first_listen"] is None
                and found["peak"] is None
                and found["streak"] is None
                and found["plays_ever"] == 0
            )
            assert value(found, "share_plays") is None and found["found_after"] == []
        elif name == "album":
            assert found["heard"]["state"] == "untouched" and found["in_order"]["longest"] is None
        elif name == "track":
            assert story(found) == [] and found["lately"]["less"] is None
        elif name == "comparison":
            assert {s["status"] for s in found["sections"]} <= {"ready", "empty"}


def test_what_the_account_may_not_see_is_not_named(db: Session, music: Library) -> None:
    eve = h.make_user(db, "eve", hide_explicit=True)
    secret = music["Delta 3"]  # explicit
    (first, *_) = h.listen(
        db,
        eve,
        Listen(secret, at(3, 16, 20)),
        Listen(music["Alpha 1"], at(3, 16, 20, 5)),
        Listen(secret, at(3, 16, 20, 10)),
    )
    h.like(db, eve, secret)
    c = ctx(db, eve)
    for name, page in every_page(music).items():
        found = page(c)
        assert "Delta 3" not in str(found) and str(secret.id) not in str(found), name
    ranked = rankings.ranking(c, all_time(), "tracks")
    assert places(ranked) == [("Alpha 1", 1, None)] and "hidden" in [w["code"] for w in ranked["warnings"]]
    one = session_pages.session(c, first)
    assert (
        one["session"]["plays"] == 3
        and one["hidden"] == 2
        and [p["title"] for p in one["plays"]] == ["Alpha 1"]
    )
    with pytest.raises(NotFound):
        tracks.track(c, all_time(), str(secret.id))
    delta = db.scalars(select(Album).where(Album.title == "Delta album")).one()
    assert [t["title"] for t in albums.album(c, all_time(), delta.id)["tracks"]] == ["Delta 1", "Delta 2"]


def test_the_overview_and_the_rankings_agree(db: Session, ana: User, music: Library, year: None) -> None:
    c = ctx(db, ana)
    page = overview.overview(c, all_time())
    for key, kind in (("favorite_artist", "artists"), ("favorite_track", "tracks")):
        best = rankings.ranking(c, all_time(), kind)["answer"]["rows"][0]
        assert value(page, key, "about")["id"] == next(iter(best["keys"].values()))["id"]
        assert value(page, key) == best["values"]["plays"]["value"]
    filtered = rankings.ranking(c, Asked(Period(preset="lifetime"), filters=both(asking.is_("artist", str(music.artists["Alpha"])),
                                                                                 asking.is_("month", "2025-01"))), "tracks")  # fmt: skip
    assert places(filtered) == [("Alpha 1", 3, None)]


def test_the_most_active_day_against_the_one_before(db: Session, ana: User, music: Library) -> None:
    """Its percentage needs 20 plays in both periods, like those of the page's other figures."""
    days = ((2, 3, 12), (2, 9, 9), (3, 4, 15), (3, 10, 7))
    h.listen(
        db, ana, *(Listen(music["Alpha 1"], at(month, day, 12, 4 * n)) for month, day, plays in days for n in range(plays))
    )  # fmt: skip
    before = between(date(2026, 2, 1), date(2026, 2, 14))
    page = overview.overview(ctx(db, ana), Asked(between(date(2026, 3, 1), date(2026, 3, 14)), before))
    assert page["comparison"]["enough_data"] and value(page, "plays", "percent") == 4.8
    assert value(page, "most_active_day", "about")["id"] == "2026-03-04"
    assert value(page, "most_active_day", "previous_about")["id"] == "2026-02-03"
    assert value(page, "most_active_day", "percent") == 25.0
