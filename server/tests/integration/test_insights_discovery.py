"""Phase 43 (§58.14): what was played for the first time, where it was found and whether it stayed. The expected numbers are
counted by hand from the plays above them."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.models import Album, PreferenceChange, User
from sonara.services.analytics.catalog import TrackFacts
from sonara.services.insights import query as engine
from sonara.services.insights.discovery import firsts, offers, pages
from sonara.services.insights.discovery.offers import Offer
from sonara.services.insights.query import ItemsRequest, Period
from tests import insights_helpers as h
from tests.helpers import complete_setup, login
from tests.insights_helpers import NOW, Listen

pytestmark = pytest.mark.integration

MARCH = (date(2026, 3, 1), date(2026, 3, 18))
PERIOD = Period(from_=MARCH[0], to=MARCH[1])


def _page(db: Session, user: User, period: Period = PERIOD, compare: Any = None) -> dict[str, Any]:
    return pages.discovery_page(engine.context(db, user, now=NOW), period, compare)


def _recommended(db: Session, user: User, period: Period = PERIOD, compare: Any = None) -> dict[str, Any]:
    return pages.recommendations_page(engine.context(db, user, now=NOW), period, compare)


def _via(kind: str | None, ref: str | None = None) -> dict[str, Any]:
    return {"source_kind": kind, "source_ref": ref} if kind else {}


def test_new_music_is_judged_by_its_release_date_or_not_at_all() -> None:
    track = uuid.uuid4()

    def new(first_play: date, year: int | None = None, day: date | None = None) -> bool | None:
        return firsts.is_new_music(TrackFacts(track, year=year, release_date=day), first_play)

    play = date(2026, 3, 10)
    assert new(play, 2026, date(2026, 1, 5)) is True
    assert new(play, 2025, date(2025, 3, 10)) is True  # exactly a year
    assert new(play, 2025, date(2025, 3, 9)) is False
    assert new(play, 2026) is True and new(play, 2024) is False
    assert new(play, 2025) is None  # some day of 2025: both are possible
    assert new(play) is None and firsts.is_new_music(None, play) is None


@pytest.mark.parametrize("stored", [False, True])
def test_first_plays_by_where_they_were_started(db: Session, stored: bool) -> None:
    """Seven songs: three from a mix, one from search, one imported, one that doesn't say, one that isn't new."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    a, b = "One", "Two"
    first = h.make_album(db, "First", a)
    mix = [h.song(db, f"Mix {n}", artist=first.album_artist, album=first) for n in range(3)]
    found = h.song(db, "Searched", artist=b)
    old = h.song(db, "Old", artist=first.album_artist, album=first)
    silent, brought = h.song(db, "Silent", artist="Three"), h.song(db, "Brought", artist="Four")
    h.listen(db, ana, Listen(old, datetime(2025, 12, 1, 10)))
    h.listen(
        db, ana,
        Listen(mix[0], datetime(2026, 3, 2, 10), more=_via("mix", "daily-1")),
        Listen(mix[0], datetime(2026, 3, 5, 10), more=_via("search")),  # came back to it
        Listen(mix[1], datetime(2026, 3, 2, 11), more=_via("mix", "discover")),
        Listen(mix[1], datetime(2026, 3, 2, 12)),  # the same day says nothing
        Listen(mix[2], datetime(2026, 3, 3, 11), 4_000, more=_via("search")),  # a skip is no play
        Listen(mix[2], datetime(2026, 3, 4, 11), more=_via("mix", "daily-1")),
        Listen(found, datetime(2026, 3, 4, 12), more=_via("search")),
        Listen(old, datetime(2026, 3, 4, 13), more=_via("mix", "daily-1")),
        Listen(silent, datetime(2026, 3, 6, 9)),
    )  # fmt: skip
    h.imported(db, ana, h.make_source(db, ana), brought, date(2026, 3, 7))
    h.listen(db, ben, Listen(found, datetime(2026, 1, 1, 10)))  # somebody else knew it already
    db.add(PreferenceChange(user_id=ana.id, kind="liked", entity_type="track", entity_id=found.id, track_id=found.id,
                            source="native", date_known=True, occurred_at=datetime(2026, 3, 4, 12, 5, tzinfo=UTC)))  # fmt: skip
    db.commit()
    if stored:
        h.rebuild_now(db, ana, now=NOW)
    ds: dict[str, Any] = {"dataset": "discovery", "period": MARCH}
    by = h.ask(
        db, ana, ["new_tracks", "new_artists", "new_albums", "played_again", "liked"], ["source"], **ds
    )
    assert h.rows(by, "new_tracks") == {"mix": 3, "search": 1, None: 2}
    assert h.rows(by, "new_artists") == {
        "mix": 0,
        "search": 1,
        None: 2,
    }  # One was known, Two, Three and Four are new
    assert h.totals(by) == {"new_tracks": 6, "new_artists": 3, "new_albums": 0, "played_again": 1, "liked": 1}
    assert h.rows(by, "played_again") == {"mix": 1, "search": 0, None: 0}
    source = next(c for c in by["coverage"] if c["key"] == "source")
    assert (source["known"], source["total"], source["since"]) == (4, 6, "2026-03-02")
    assert h.rows(h.ask(db, ana, ["new_tracks"], ["algorithm"], **ds), "new_tracks") == {
        "daily_mix": 2,
        "discover_mix": 1,
        None: 3,
    }
    assert h.rows(h.ask(db, ana, ["new_tracks"], ["origin"], **ds), "new_tracks") == {
        "sonara": 5,
        "imported": 1,
    }
    days = h.rows(h.ask(db, ana, ["new_tracks"], ["day"], **ds), "new_tracks")
    assert {d: n for d, n in days.items() if n} == {
        "2026-03-02": 2,
        "2026-03-04": 2,
        "2026-03-06": 1,
        "2026-03-07": 1,
    }
    behind = h.tracks_behind(db, ana, ItemsRequest(dataset="discovery", period=PERIOD, filters={"field": "source", "op": "eq", "value": "mix"}))  # fmt: skip
    assert [i["title"] for i in behind["items"]] == ["Mix 2", "Mix 1", "Mix 0"] and behind["total"] == 3


def test_an_import_of_older_plays_moves_a_discovery(db: Session) -> None:
    ana = h.make_user(db, "ana")
    track = h.song(db, "Known for long")
    h.listen(db, ana, Listen(track, datetime(2026, 3, 2, 10), more=_via("mix", "daily-1")))
    question: dict[str, Any] = {"dataset": "discovery", "period": MARCH}
    assert h.totals(h.ask(db, ana, ["new_tracks"], **question)) == {"new_tracks": 1}
    h.imported(db, ana, h.make_source(db, ana), track, date(2019, 5, 1))
    assert h.totals(h.ask(db, ana, ["new_tracks"], **question)) == {"new_tracks": 0}


def test_new_artists_of_a_blend_and_genres_of_weekends(db: Session) -> None:
    """Two of the reports of §58.38: "Artists discovered through Blend" and "Most discovered genres during weekends"."""
    ana = h.make_user(db, "ana")
    known, fresh, guest = (h.make_artist(db, n) for n in ("Known", "Fresh", "Guest"))
    old = h.song(db, "Old", artist=known)
    other = h.song(db, "Other", artist=known, genres=["Rock"])
    duet = h.song(db, "Duet", artist=fresh, featured=[guest], genres=["Jazz"])
    searched = h.song(db, "Searched", artist=guest, genres=["Jazz"])
    h.listen(
        db, ana,
        Listen(old, datetime(2026, 2, 1, 10)),
        Listen(other, datetime(2026, 3, 7, 10), more=_via("blend", "b")),  # a Saturday
        Listen(duet, datetime(2026, 3, 8, 10), more=_via("blend", "b")),  # a Sunday
        Listen(searched, datetime(2026, 3, 9, 10), more=_via("search")),  # a Monday
    )  # fmt: skip
    ds: dict[str, Any] = {"dataset": "discovery", "period": MARCH}
    blend = h.ask(
        db,
        ana,
        ["new_artists", "new_tracks"],
        ["artist"],
        filters={"field": "source", "op": "eq", "value": "blend"},
        **ds,
    )
    assert h.rows(blend, "new_artists") == {str(known.id): 0, str(fresh.id): 1, str(guest.id): 1}
    assert h.rows(blend, "new_tracks") == {str(known.id): 1, str(fresh.id): 1, str(guest.id): 1}
    assert h.totals(blend) == {"new_artists": 2, "new_tracks": 2}
    weekend = {"field": "weekday", "op": "in", "value": ["6", "7"]}
    genres = h.ask(db, ana, ["new_tracks"], ["genre"], filters=weekend, **ds)
    assert sorted(h.rows(genres, "new_tracks").values()) == [1, 1] and h.totals(genres) == {"new_tracks": 2}
    days = h.rows(h.ask(db, ana, ["new_tracks"], ["weekday"], **ds), "new_tracks")
    assert {d for d, n in days.items() if n} == {"1", "6", "7"}


def test_the_page_about_discovery(db: Session) -> None:
    """24 new songs in March: 20 from a mix (12 of them played again, 4 liked), 4 from search."""
    ana = h.make_user(db, "ana")
    fresh, ancient = h.make_album(db, "Fresh", "New band"), h.make_album(db, "Ancient", "Old band")
    fresh.release_date, fresh.release_year = date(2026, 2, 1), 2026
    ancient.release_date, ancient.release_year = date(1991, 1, 1), 1991
    albums = [fresh if n < 6 else ancient for n in range(22)]
    songs = [h.song(db, f"Song {n:02d}", artist=a.album_artist, album=a) for n, a in enumerate(albums)]
    songs += [h.song(db, f"Undated {n}", artist="Nobody") for n in range(2)]
    for track in songs:
        track.added_at = datetime(2026, 2, 20, 10, tzinfo=UTC)
    db.commit()
    start = datetime(2026, 3, 2, 10)
    h.listen(db, ana, *(Listen(t, start + timedelta(hours=n), more=_via("mix", "daily-1") if n < 20 else _via("search"))
                        for n, t in enumerate(songs)))  # fmt: skip
    h.listen(
        db,
        ana,
        *(Listen(t, datetime(2026, 3, 12, 8) + timedelta(minutes=5 * n)) for n, t in enumerate(songs[:12])),
    )
    for track in songs[:4]:
        db.add(PreferenceChange(user_id=ana.id, kind="liked", entity_type="track", entity_id=track.id, track_id=track.id,
                                source="native", date_known=True, occurred_at=datetime(2026, 3, 12, 20, tzinfo=UTC)))  # fmt: skip
    db.commit()
    page = _page(db, ana, compare="previous")
    assert page["totals"]["new_tracks"]["value"] == 24 and page["totals"]["recordings"] == 24
    assert page["totals"]["plays"] == 36 and page["totals"]["new_share"]["value"] == 100.0
    assert page["totals"]["days_with_new"]["value"] == 2  # 2 March from 10:00 for 14 hours, then 3 March
    assert page["totals"]["new_tracks"]["previous"] is None  # February is before anything was recorded
    assert "comparison_before_history" in [w["code"] for w in page["warnings"]]
    assert (
        page["released"]["new"]["tracks"],
        page["released"]["older"]["tracks"],
        page["released"]["unknown"],
    ) == (6, 16, 2)
    assert page["released"]["new_share"] == round(100 * 6 / 22, 1)
    sources = {s["id"]: s for s in page["sources"]}
    assert (sources["mix"]["new_tracks"], sources["mix"]["played_again_rate"], sources["mix"]["share"]) == (
        20,
        60.0,
        83.3,
    )
    assert (sources["search"]["new_tracks"], sources["search"]["played_again_rate"], sources["search"]["enough_data"]) == (4, None, False)  # fmt: skip
    assert [s["id"] for s in page["best_sources"]["items"]] == ["mix"]
    after = page["after"]
    assert (after["discovered"], after["played_again"], after["liked"]) == (24, {"tracks": 12, "rate": 50.0}, {"tracks": 4, "rate": 16.7})  # fmt: skip
    # from 20 February 10:00 to 2 March 10:00 is 10 days, then an hour more for each: the middle of 24 is 11.5 hours later
    assert page["time_to_first_play"]["since_added"] == {
        "median_days": 10.5,
        "tracks": 24,
        "enough_data": True,
    }
    assert page["time_to_first_play"]["since_recommended"] == {
        "median_days": None,
        "tracks": 0,
        "enough_data": False,
    }
    assert [c["key"] for c in page["coverage"]] == ["new_music"]
    assert (
        sum(i["new_tracks"] for i in page["over_time"]["items"]) == 24 and page["over_time"]["grain"] == "day"
    )
    assert page["newest"][0]["title"] == "Undated 1" and page["newest"][0]["source_label"] == "Search"
    artists = [(a["name"], a["day"]) for a in page["newest_artists"]]
    assert artists == [("Nobody", "2026-03-03"), ("Old band", "2026-03-02"), ("New band", "2026-03-02")]


def test_a_person_without_a_history(db: Session) -> None:
    ana = h.make_user(db, "ana")
    page = _page(db, ana, Period(preset="last_30"), "previous")
    assert page["totals"]["new_tracks"]["value"] == 0 and page["totals"]["new_share"]["value"] is None
    assert (
        page["sources"] == [] and not page["best_sources"]["enough_data"] and page["over_time"]["items"] == []
    )
    assert {"before_history", "too_little_data"} <= {w["code"] for w in page["warnings"]}
    empty = _recommended(db, ana, Period(preset="lifetime"))
    assert empty["algorithms"] == [] and empty["recording"]["since"] is None
    assert empty["totals"]["offered"]["value"] == 0 and empty["totals"]["chosen_rate"]["value"] is None


def test_restrictions_apply_to_discoveries(db: Session) -> None:
    ana = h.make_user(db, "ana", hide_explicit=True)
    clean, explicit = h.song(db, "Clean"), h.song(db, "Secret", explicit=True, artist="Hidden")
    h.listen(db, ana, Listen(clean, datetime(2026, 3, 2, 10)), Listen(explicit, datetime(2026, 3, 2, 11)))
    page = _page(db, ana)
    assert page["totals"]["new_tracks"]["value"] == 1 and page["totals"]["new_artists"]["value"] == 1
    assert "Secret" not in str(page) and "hidden" in [w["code"] for w in page["warnings"]]


def test_the_page_about_recommendations(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    songs = [h.song(db, f"Song {n}") for n in range(25)]
    at = datetime(2026, 3, 10, 8, tzinfo=UTC)
    outside = h.make_external(db, "Outside", artists=["Out"])
    offers.record(db, ana, "mix", [Offer(f"t:{t.id}", "daily_mix", "daily-1") for t in songs], now=at)
    offers.record(
        db,
        ana,
        "discover",
        [Offer(f"x:{outside.id}", "new_for_you", "new_for_you", ("deezer", "mod_gone"))],
        now=at,
    )
    offers.record(db, ana, "autoplay", [Offer(f"t:{songs[0].id}", "autoplay", "track:1")], now=at)
    offers.shown(db, ana, [("mix", "daily-1")], now=at)
    h.listen(db, ana, *(Listen(t, at + timedelta(minutes=5 * n + 1), more=_via("mix", "daily-1")) for n, t in enumerate(songs[:10])))  # fmt: skip
    page = _recommended(db, ana)
    daily, auto, new = (
        next(a for a in page["algorithms"] if a["id"] == k) for k in ("daily_mix", "autoplay", "new_for_you")
    )
    assert (daily["offered"], daily["shown"], daily["selected"], daily["chosen_rate"], daily["sample"]) == (
        25,
        25,
        10,
        40.0,
        25,
    )
    assert (auto["shown"], auto["has_list"], auto["sample"], auto["enough_data"]) == (None, False, 1, False)
    assert new["label"] == "New music for you" and new["chosen_rate"] is None
    assert {p["id"]: (p["label"], p["offered"]) for p in page["providers"]} == {
        "sonara": ("Sonara", 26), "deezer": ("Deezer", 1), "mod_gone": ("Module gone", 1)}  # fmt: skip
    assert page["unsuccessful"]["tracks"] == 15
    assert page["recording"] == {
        "on": True,
        "server": True,
        "learning": False,
        "since": "2026-03-10",
        "kept_days": 180,
    }
    assert _recommended(db, ben)["algorithms"] == []


def test_the_pages_through_the_api(client: TestClient, app: Any, db: Session) -> None:
    complete_setup(client)
    ana = h.make_user(db, "ana")
    h.days(db, ana, {(datetime.now(UTC) - timedelta(days=1)).date(): 3})
    api = login(TestClient(app), "ana", h.PASSWORD)
    for name in ("discovery", "recommendations"):
        url = f"/api/v1/insights/{name}"
        body = api.get(url)
        assert body.status_code == 200, body.text
        assert body.json()["period"]["kind"] == "rolling" and not body.json()["cached"]
        assert api.get(url).json()["cached"]
        assert (
            api.get(url, params={"period": "year:2025", "compare": "year_before"}).json()["period"]["label"]
            == "2025"
        )
        assert api.get(url, params={"from": "2026-01-01", "to": "2026-01-31"}).status_code == 200
        for wrong in (
            {"from": "2026-01-01"},
            {"from": "2026-02-01", "to": "2026-01-01"},
            {"period": "nonsense"},
            {"compare": "x"},
        ):
            assert api.get(url, params=wrong).status_code == 422, wrong
    found = api.get("/api/v1/insights/discovery").json()
    assert found["totals"]["new_tracks"]["value"] == 1


def test_the_switches_of_recommendations_are_those_of_now_also_from_the_cache(
    client: TestClient, app: Any, db: Session
) -> None:
    complete_setup(client)
    h.make_user(db, "ana")
    api = login(TestClient(app), "ana", h.PASSWORD)

    def shown() -> dict[str, Any]:
        recording: dict[str, Any] = api.get("/api/v1/insights/recommendations").json()["recording"]
        return {k: recording[k] for k in ("on", "learning")}

    assert shown() == {"on": True, "learning": False}
    for changes in (
        {"learn_from_outcomes": True},
        {"record_outcomes": False},
        {"learn_from_outcomes": False, "record_outcomes": True},
    ):
        before = shown()
        assert api.put("/api/v1/insights/preferences", json=changes).status_code == 200
        now = shown()
        assert now == {
            "on": changes.get("record_outcomes", before["on"]),
            "learning": changes.get("learn_from_outcomes", before["learning"]),
        }


def test_a_year_old_album_is_dated_like_the_library_does(db: Session) -> None:
    ana = h.make_user(db, "ana")
    track = h.song(db, "Reissue", album="Reissue", year=1991)
    album = db.get(Album, track.album_id)
    assert album is not None
    h.listen(db, ana, Listen(track, datetime(2026, 3, 2, 10)))
    answer = h.ask(db, ana, ["new_tracks", "new_music"], ["release"], dataset="discovery", period=MARCH)
    assert h.rows(answer, "new_tracks") == {"older": 1}
