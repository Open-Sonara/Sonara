"""Rewinds of one artist or genre (Phase 43, spec 58.34): the same cards counted from that part of the listening, stored
beside the ordinary Rewind, and never seen by anyone else."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Artist, Genre, RewindReport, Track, TrackGenre, User
from sonara.services import statistics
from sonara.services.rewind import report, scopes
from tests.helpers import ApiClient, complete_setup
from tests.timemachine_helpers import Play, make_artist, make_track, seed_events, set_timezone

pytestmark = pytest.mark.integration


def daily(track: Any, first: date, days: int, **options: Any) -> list[Play]:
    return [Play(datetime(first.year, first.month, first.day, 15, tzinfo=UTC) + timedelta(days=n), track, **options)
            for n in range(days)]  # fmt: skip


def card(data: dict[str, Any], kind: str) -> dict[str, Any] | None:
    return next((c for c in data["cards"] if c["type"] == kind), None)


@pytest.fixture
def ana(client: TestClient, db: Session) -> dict[str, Any]:
    """2024: a duet, solo songs of both artists and somebody else's; 2023: some of it."""
    api = complete_setup(client)
    user = db.scalar(select(User))
    assert user is not None
    set_timezone(db, user, "Europe/Berlin")
    solo = make_track(db, "Solo", artist="Ida", album="Alone")
    duet = make_track(db, "Duet", artist="Ida", featured=["Per"], album="Together")
    other = make_track(db, "Other", artist="Per", album="His")
    rest = make_track(db, "Rest", artist="Someone")
    house, deep, folk = (
        Genre(name="Pier House", slug="pier-house"),
        Genre(name="Deep Pier House", slug="deep-pier-house"),
        Genre(name="Pier Folk", slug="pier-folk"),
    )
    db.add_all([house, folk])
    db.flush()
    deep.parent_id = house.id
    db.add(deep)
    db.flush()
    for track, genre in ((solo, deep), (duet, house), (other, folk), (rest, folk)):
        db.add(TrackGenre(track_id=track.id, genre_id=genre.id, source="file"))
    db.commit()
    seed_events(db, user, [
        *daily(solo, date(2023, 6, 1), 6, played_ms=60_000),
        *daily(solo, date(2024, 2, 1), 10, played_ms=120_000), *daily(duet, date(2024, 2, 5), 8, played_ms=120_000),
        *daily(duet, date(2024, 2, 20), 1, played_ms=5_000, counted=False, skipped=True),
        *daily(other, date(2024, 3, 1), 4), *daily(rest, date(2024, 4, 1), 18),
    ])  # fmt: skip
    ids = {a.name: a.id for a in db.scalars(select(Artist))}
    return {
        "api": api,
        "user": user,
        "artists": ids,
        "house": house.id,
        "folk": folk.id,
        "tracks": (solo, duet, other, rest),
    }


def open_(ana: dict[str, Any], period: str, scope: str, *, again: bool = False) -> dict[str, Any]:
    api: ApiClient = ana["api"]
    url = f"/api/v1/rewind/{period}{'/regenerate' if again else ''}?scope={scope}"
    found = api.post(url) if again else api.get(url)
    assert found.status_code == 200, found.text
    return found.json()


def test_a_rewind_of_one_artist(ana: dict[str, Any], db: Session) -> None:
    ida = f"artist:{ana['artists']['Ida']}"
    data = open_(ana, "2024", ida)
    assert data["scope"] == {
        "kind": "artist",
        "id": str(ana["artists"]["Ida"]),
        "name": "Ida",
        "artwork_id": None,
    }
    t = data["totals"]
    # both songs, the duet too, and the time of the one that was skipped
    assert (t["plays"], t["tracks"], t["listening_ms"], t["skips"]) == (18, 2, 18 * 120_000 + 5_000, 1)
    share = card(data, "share_of_listening")
    assert share is not None and (share["plays"], share["of_plays"], share["place"], share["among"]) == (
        18,
        40,
        2,  # somebody else's as many plays took longer
        3,
    )
    new = card(data, "tracks_discovered")
    assert new is not None and (new["count"], new["of"]) == (1, 2)
    first = card(data, "first_listen")
    assert first is not None and (first["track"]["title"], first["date"], first["in_period"]) == (
        "Solo",
        "2023-06-01",
        False,
    )
    time = card(data, "listening_time")
    assert time is not None and (time["minutes"], time["previous_minutes"]) == (36, 6)
    top = card(data, "top_track")
    assert top is not None and top["track"]["title"] == "Solo" and len(top["runners_up"]) == 1
    # what is about all of somebody's listening isn't in it
    assert card(data, "top_artist") is None and card(data, "new_favorites") is None
    assert data["personality"] is None and "collection_insights" not in data and "watch_insights" not in data
    # Per's: the duet counts for both
    per = open_(ana, "2024", f"artist:{ana['artists']['Per']}")
    assert per["totals"]["plays"] == 12
    # the parts of two artists of a duet overlap: each is its own share of all plays
    assert card(per, "share_of_listening")["place"] == 3  # type: ignore[index]


def test_a_rewind_of_a_genre_includes_those_below_it(ana: dict[str, Any], db: Session) -> None:
    data = open_(ana, "2024", f"genre:{ana['house']}")
    assert data["totals"]["plays"] == 18 and data["scope"]["name"] == "Pier House"
    share = card(data, "share_of_listening")
    assert share is not None and (share["place"], share["share"]) == (None, 0.45)
    assert card(data, "top_artist")["artist"]["name"] == "Ida"  # type: ignore[index]
    assert card(data, "top_genre") is None and card(data, "genre_shift") is None
    live = open_(ana, "2024-02-01..2024-02-10", f"genre:{ana['house']}")
    assert live["totals"]["plays"] == 16 and live["stored"] is False


def test_stored_beside_the_ordinary_one(
    ana: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    api: ApiClient = ana["api"]
    ida, house = f"artist:{ana['artists']['Ida']}", f"genre:{ana['house']}"
    whole = api.get("/api/v1/rewind/2024").json()
    assert whole["scope"] is None and whole["totals"]["plays"] == 40
    assert open_(ana, "2024", ida)["stored"] and open_(ana, "2024", house)["stored"]
    assert api.get("/api/v1/rewind/2024").json()["totals"]["plays"] == 40
    rows = {r.scope_key: r for r in db.scalars(select(RewindReport).where(RewindReport.period_key == "2024"))}
    assert set(rows) == {"", ida, house}
    assert rows[""].collections and rows[ida].collections is None  # playlists belong to the ordinary one
    assert [i["scope"] for i in api.get("/api/v1/rewind/archive").json()["items"]] == [None]
    listed = api.get("/api/v1/rewind/archive?scoped=true").json()["items"]
    assert {i["scope"]["name"] for i in listed} == {"Ida", "Pier House"} and all(
        i["plays"] == 18 for i in listed
    )
    # it stays as it was until it's counted again
    seed_events(db, ana["user"], daily(ana["tracks"][0], date(2024, 5, 1), 2))
    assert open_(ana, "2024", ida)["totals"]["plays"] == 18
    assert open_(ana, "2024", ida, again=True)["totals"]["plays"] == 20
    assert api.get("/api/v1/rewind/2024").json()["totals"]["plays"] == 40
    # only so many are kept: the oldest goes
    monkeypatch.setattr(report, "MAX_SCOPED", 2)
    open_(ana, "2023", ida)
    db.expire_all()
    left = set(db.scalars(select(RewindReport.period_key + "|" + RewindReport.scope_key)
                          .where(RewindReport.scope_key != "")))  # fmt: skip
    assert left == {f"2024|{ida}", f"2023|{ida}"}


def test_an_artist_the_person_may_no_longer_see(ana: dict[str, Any], db: Session) -> None:
    """A Rewind stored before a content restriction hid its artist can't be opened or found in the list."""
    api: ApiClient = ana["api"]
    ida, per = (f"artist:{ana['artists'][name]}" for name in ("Ida", "Per"))
    assert open_(ana, "2024", ida)["stored"] and open_(ana, "2024", per)["stored"]
    for track in ana["tracks"][:2]:  # everything Ida is credited on
        db.get(Track, track.id).explicit = True  # type: ignore[union-attr]
    user = db.get(User, ana["user"].id)
    assert user is not None
    user.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    assert api.get(f"/api/v1/rewind/2024?scope={ida}").status_code == 404
    listed = api.get("/api/v1/rewind/archive?scoped=true").json()["items"]
    assert [i["scope"]["name"] for i in listed] == ["Per"]


def test_what_cant_be_a_scope(ana: dict[str, Any], db: Session) -> None:
    api: ApiClient = ana["api"]
    for bad in ("artist:nobody", "album:" + str(uuid.uuid4()), "genre", "artist:"):
        assert api.get(f"/api/v1/rewind/2024?scope={bad}").status_code == 422, bad
    for gone in (f"artist:{uuid.uuid4()}", f"genre:{uuid.uuid4()}"):
        assert api.get(f"/api/v1/rewind/2024?scope={gone}").status_code == 404, gone
    # an artist nobody played
    silent = make_artist(db, "Silent")
    db.commit()
    empty = open_(ana, "2024", f"artist:{silent.id}")
    assert (empty["available"], empty["cards"], empty["stored"], empty["totals"]["plays"]) == (
        False,
        [],
        False,
        0,
    )


def test_parts_add_up_with_the_statistics(ana: dict[str, Any], db: Session) -> None:
    """An artist's Rewind says what the top lists say of them."""
    user = ana["user"]
    _, p = report.parse(db, user, "2024", report.user_zone(db, user))
    for row in statistics.top_artists(db, user, p):
        scope = scopes.find(db, f"artist:{row['artist'].id}")
        assert scope is not None
        part = report.build(db, user, "year", p, scope=scope)["totals"]
        assert (part["plays"], part["listening_ms"], part["tracks"]) == (
            row["plays"],
            row["listening_ms"],
            row["tracks"],
        )
