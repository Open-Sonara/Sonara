"""Phase 39 B1 (Subsonic apps): lists on ``/rest`` — getAlbumList(2) of every type, getRandomSongs,
getSongsByGenre and getStarred(2), in JSON and XML: orderings, paging and the 500 cap, ``musicFolderId``, the
person's own plays, ratings and favorites only, restrictions that never leak (orderings included), permissions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    Favorite,
    Genre,
    Permission,
    Role,
    Track,
    TrackArtist,
    UserRating,
    UserTrackStatistics,
)
from sonara.services.metadata import genres as genre_service
from tests.integration.subsonic_helpers import Account, Library, Subsonic, find, find_all, make_account

pytestmark = pytest.mark.integration


def day(month: int, year: int = 2026) -> datetime:
    return datetime(year, month, 1, tzinfo=UTC)


def people(db: Session, lib: Library) -> dict[str, Account]:
    return {
        "fan": make_account(db, "fan"),
        "clean": make_account(db, "clean", restrictions_={"hide_explicit": True}),
        "main": make_account(db, "mainonly", restrictions_={"library_root_ids": [str(lib.roots["Main"].id)]}),
        "kids": make_account(db, "kidsonly", restrictions_={"library_root_ids": [str(lib.roots["Kids"].id)]}),
    }


def album_list(s: Subsonic, kind: str, **params: Any) -> list[str]:
    """The album names of one page (JSON and XML checked to agree, except for random pages, which differ)."""
    if kind == "random":
        doc = s.ok("getAlbumList2", {"type": kind, **params})
        xml_list = find(s.xml("getAlbumList2", {"type": kind, **params}), "albumList2")
        assert xml_list is not None and len(find_all(xml_list, "album")) == len(doc["albumList2"]["album"])
    else:
        doc, _ = s.both("getAlbumList2", {"type": kind, **params})
    return [a["name"] for a in doc["albumList2"]["album"]]


def titles(doc: dict[str, Any], key: str) -> list[str]:
    return [s["title"] for s in doc[key]["song"]]


def genre_id(db: Session, name: str) -> uuid.UUID:
    found = db.scalar(select(Genre.id).where(Genre.name == name))
    assert found is not None, name
    return found


# --- getAlbumList2 ------------------------------------------------------------------------------------------------


def test_alphabetical_lists_and_paging(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    p = people(db, lib)
    fan = Subsonic(client, p["fan"])
    assert album_list(fan, "alphabeticalByName") == ["First", "Second", "Second Parts", "Third"]
    assert album_list(fan, "alphabeticalByName", size=2, offset=1) == ["Second", "Second Parts"]
    assert album_list(fan, "alphabeticalByName", offset=10) == []
    assert album_list(fan, "alphabeticalByName", size=0) == []
    # by album artist, then year (none first), then title
    assert album_list(fan, "alphabeticalByArtist") == ["First", "Second Parts", "Second", "Third"]
    kids = lib.roots["Kids"].folder_number
    assert album_list(fan, "alphabeticalByName", musicFolderId=kids) == ["Third"]
    assert album_list(Subsonic(client, p["main"]), "alphabeticalByName") == [
        "First",
        "Second",
        "Second Parts",
    ]
    assert album_list(Subsonic(client, p["kids"]), "alphabeticalByArtist") == ["Third"]
    first = fan.ok("getAlbumList2", {"type": "alphabeticalByName", "size": 1})["albumList2"]["album"][0]
    assert first["songCount"] == 2 and first["artistId"] == str(lib.artists["Artist A"])
    clean = Subsonic(client, p["clean"]).ok("getAlbumList2", {"type": "alphabeticalByName", "size": 1})
    assert clean["albumList2"]["album"][0]["songCount"] == 1  # the explicit song isn't counted

    # getAlbumList: directories
    doc, _ = fan.both("getAlbumList", {"type": "alphabeticalByName", "size": 2})
    assert [(a["title"], a["isDir"], a["parent"]) for a in doc["albumList"]["album"]] == [
        ("First", True, str(lib.artists["Artist A"])), ("Second", True, str(lib.artists["Artist B"]))]  # fmt: skip


def test_size_is_capped_at_500(client: TestClient, subsonic_library: Library, db: Session) -> None:
    artist = Artist(name="Bulk", sort_name="bulk", name_normalized="bulk")
    db.add(artist)
    db.flush()
    albums = [{"id": uuid.uuid4(), "title": f"Bulk {n:03}", "title_normalized": f"bulk {n:03}",
               "album_artist_id": artist.id} for n in range(505)]  # fmt: skip
    db.execute(insert(Album), albums)
    tracks = [
        {"id": uuid.uuid4(), "title": "Song", "title_normalized": "song", "album_id": a["id"]} for a in albums
    ]
    db.execute(insert(Track), tracks)
    db.execute(insert(TrackArtist), [{"track_id": t["id"], "artist_id": artist.id, "role": "primary",
                                      "position": 0} for t in tracks])  # fmt: skip
    db.commit()
    fan = Subsonic(client, make_account(db, "fan"))
    found = album_list(fan, "alphabeticalByName", size=1000)
    assert len(found) == 500 and found[0] == "Bulk 000" and found[-1] == "Bulk 499"
    assert album_list(fan, "alphabeticalByName", size=500, offset=500)[:5] == [
        "Bulk 500", "Bulk 501", "Bulk 502", "Bulk 503", "Bulk 504"]  # fmt: skip
    assert len(fan.ok("getRandomSongs", {"size": 1000})["randomSongs"]["song"]) == 500


def test_by_year_and_by_genre(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    p = people(db, lib)
    fan, clean = Subsonic(client, p["fan"]), Subsonic(client, p["clean"])
    assert album_list(fan, "byYear", fromYear=2000, toYear=2010) == ["First", "Second"]
    assert album_list(fan, "byYear", fromYear=2015, toYear=2000) == [
        "Third",
        "Second",
        "First",
    ]  # newest first
    assert album_list(fan, "byYear", fromYear=1990, toYear=1999) == []
    assert album_list(Subsonic(client, p["kids"]), "byYear", fromYear=2000, toYear=2020) == ["Third"]

    assert album_list(fan, "byGenre", genre="rock") == ["First"]
    assert album_list(fan, "byGenre", genre="Jazz") == ["Second"]
    assert album_list(fan, "byGenre", genre="No such genre") == []
    # a sub-genre counts for its parent; a person's own choice replaces the automatic genres
    genre_service.set_user_genres(db, lib.tracks["Charlie"], [genre_id(db, "Indie rock")])
    genre_service.set_user_genres(db, lib.tracks["Alpha"], [genre_id(db, "Jazz")])
    genre_service.set_user_genres(db, lib.tracks["Bravo"], [genre_id(db, "Rock")])
    db.commit()
    assert album_list(fan, "byGenre", genre="Rock") == ["First", "Second"]
    assert album_list(fan, "byGenre", genre="Jazz") == ["First"]
    assert album_list(clean, "byGenre", genre="Rock") == [
        "Second"
    ]  # only the explicit song of "First" is Rock
    assert album_list(fan, "byGenre", genre="Rock", musicFolderId=lib.roots["Kids"].folder_number) == []


def test_newest(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    p = people(db, lib)
    added = {
        "Alpha": day(1),
        "Bravo": day(4),
        "Charlie": day(2),
        "Delta": day(3),
        "Charlie (part)": day(6, 2025),
    }
    for title, when in added.items():
        db.execute(update(Track).where(Track.id == lib.tracks[title]).values(added_at=when))
    db.commit()
    assert album_list(Subsonic(client, p["fan"]), "newest") == ["First", "Third", "Second", "Second Parts"]
    # the hidden explicit song doesn't move its album
    assert album_list(Subsonic(client, p["clean"]), "newest") == ["Third", "Second", "First", "Second Parts"]
    assert album_list(Subsonic(client, p["main"]), "newest", size=2) == ["First", "Second"]


def test_personal_lists_use_only_the_persons_own_rows(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    p = people(db, lib)
    other = make_account(db, "other")
    t = lib.tracks

    def stats(account: Account, title: str, plays: int, last: datetime | None = None) -> UserTrackStatistics:
        return UserTrackStatistics(
            user_id=account.user_id, track_id=t[title], play_count=plays, last_played_at=last
        )

    db.add_all([
        stats(p["fan"], "Delta", 5, day(1)), stats(p["fan"], "Alpha", 1, day(5)), stats(p["fan"], "Bravo", 2, day(2)),
        stats(p["fan"], "Charlie", 2, day(6)), stats(other, "Charlie (part)", 100, day(7)),
        stats(p["clean"], "Alpha", 1, day(1)), stats(p["clean"], "Bravo", 9, day(9)),
        stats(p["clean"], "Charlie", 2, day(2)), stats(p["main"], "Delta", 4, day(3)),
        stats(p["main"], "Alpha", 1, day(1)),
        UserRating(user_id=p["fan"].user_id, track_id=t["Charlie"], rating=5),
        UserRating(user_id=p["fan"].user_id, track_id=t["Alpha"], rating=3),
        UserRating(user_id=p["fan"].user_id, track_id=t["Bravo"], rating=4),
        UserRating(user_id=other.user_id, track_id=t["Delta"], rating=5),
        UserRating(user_id=p["clean"].user_id, track_id=t["Alpha"], rating=2),
        UserRating(user_id=p["clean"].user_id, track_id=t["Bravo"], rating=5),
        Favorite(user_id=p["fan"].user_id, entity_type="album", entity_id=lib.albums["Third"], created_at=day(1)),
        Favorite(user_id=p["fan"].user_id, entity_type="album", entity_id=lib.albums["First"], created_at=day(2)),
        Favorite(user_id=other.user_id, entity_type="album", entity_id=lib.albums["Second"], created_at=day(3)),
        Favorite(user_id=p["main"].user_id, entity_type="album", entity_id=lib.albums["Third"], created_at=day(3)),
        Favorite(user_id=p["main"].user_id, entity_type="album", entity_id=lib.albums["First"], created_at=day(1)),
    ])  # fmt: skip
    db.commit()
    fan, clean, main = Subsonic(client, p["fan"]), Subsonic(client, p["clean"]), Subsonic(client, p["main"])
    assert album_list(fan, "frequent") == [
        "Third",
        "First",
        "Second",
    ]  # 5, 1 + 2, 2 (another person's 100 don't)
    assert album_list(clean, "frequent") == ["Second", "First"]  # the hidden song's 9 plays don't count
    assert album_list(main, "frequent") == ["First"]  # Delta isn't in the person's folders
    assert album_list(fan, "frequent", size=1, offset=1) == ["First"]
    assert album_list(fan, "recent") == ["Second", "First", "Third"]
    assert album_list(clean, "recent") == ["Second", "First"]
    assert album_list(fan, "highest") == [
        "Second",
        "First",
    ]  # 5, then (3 + 4) / 2; Delta: someone else's rating
    assert album_list(clean, "highest") == ["First"]
    assert album_list(fan, "starred") == ["First", "Third"]
    assert album_list(main, "starred") == ["First"]  # "Third" isn't in the person's folders
    assert album_list(fan, "starred", musicFolderId=lib.roots["Kids"].folder_number) == ["Third"]
    assert album_list(Subsonic(client, p["kids"]), "starred") == []
    assert len(album_list(fan, "random", size=3)) == 3
    assert sorted(album_list(fan, "random")) == ["First", "Second", "Second Parts", "Third"]
    assert sorted(album_list(clean, "random")) == ["First", "Second", "Second Parts", "Third"]
    assert sorted(album_list(main, "random")) == ["First", "Second", "Second Parts"]


def test_album_list_errors_and_permissions(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    fan = Subsonic(client, make_account(db, "fan"))
    assert fan.error("getAlbumList2") == (10, "Required parameter is missing: type")
    code, message = fan.error("getAlbumList2", {"type": "bogus"})
    assert code == 10 and message.startswith("Parameter type must be one of random, newest, highest")
    assert fan.error("getAlbumList2", {"type": "byYear", "fromYear": 2000}) == (
        10, "Required parameter is missing: toYear")  # fmt: skip
    assert fan.error("getAlbumList", {"type": "byGenre"}) == (10, "Required parameter is missing: genre")
    assert fan.error("getAlbumList2", {"type": "newest", "size": "many"})[0] == 10
    assert fan.error("getAlbumList2", {"type": "newest", "musicFolderId": 99})[0] == 70

    db.add(Role(code="viewer", name="viewer", permissions=[db.get(Permission, "subsonic.use"),
                                                            db.get(Permission, "library.view")]))  # fmt: skip
    db.add(Role(code="blind", name="blind", permissions=[db.get(Permission, "subsonic.use")]))
    db.commit()
    viewer = Subsonic(client, make_account(db, "viewer", roles=("viewer",)))
    assert album_list(viewer, "alphabeticalByName", size=1) == ["First"]
    for kind in ("highest", "frequent", "recent", "starred"):
        assert viewer.error("getAlbumList2", {"type": kind})[0] == 50, kind
    assert viewer.error("getStarred2")[0] == 50
    assert viewer.error("getStarred")[0] == 50
    assert len(viewer.ok("getRandomSongs")["randomSongs"]["song"]) == 5
    assert viewer.ok("getSongsByGenre", {"genre": "Rock"})["songsByGenre"]["song"][0]["title"] == "Alpha"
    blind = Subsonic(client, make_account(db, "blind", roles=("blind",)))
    for method, params in (("getAlbumList2", {"type": "newest"}), ("getAlbumList", {"type": "random"}),
                           ("getRandomSongs", {}), ("getSongsByGenre", {"genre": "Rock"})):  # fmt: skip
        assert blind.error(method, params)[0] == 50, method


# --- songs --------------------------------------------------------------------------------------------------------


def test_random_songs(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    p = people(db, lib)
    fan = Subsonic(client, p["fan"])
    doc = fan.ok("getRandomSongs")
    xml_songs = find(fan.xml("getRandomSongs"), "randomSongs")
    assert xml_songs is not None and sorted(s.get("title", "") for s in find_all(xml_songs, "song")) == sorted(
        titles(doc, "randomSongs"))  # fmt: skip
    everything = {"Alpha", "Bravo", "Charlie", "Delta", "Charlie (part)"}
    assert set(titles(doc, "randomSongs")) == everything and len(titles(doc, "randomSongs")) == 5
    assert len(titles(fan.ok("getRandomSongs", {"size": 2}), "randomSongs")) == 2
    assert fan.ok("getRandomSongs", {"size": 0})["randomSongs"] == {"song": []}
    assert titles(fan.ok("getRandomSongs", {"genre": "rock"}), "randomSongs") == ["Alpha"]
    assert fan.ok("getRandomSongs", {"genre": "No such genre"})["randomSongs"] == {"song": []}
    assert set(titles(fan.ok("getRandomSongs", {"fromYear": 2010, "toYear": 2010}), "randomSongs")) == {
        "Charlie", "Charlie (part)"}  # fmt: skip
    assert titles(fan.ok("getRandomSongs", {"fromYear": 2011}), "randomSongs") == ["Delta"]
    assert set(titles(fan.ok("getRandomSongs", {"toYear": 2001}), "randomSongs")) == {"Alpha", "Bravo"}
    main = lib.roots["Main"].folder_number
    assert set(titles(fan.ok("getRandomSongs", {"musicFolderId": main}), "randomSongs")) == everything - {
        "Delta"
    }
    assert set(titles(Subsonic(client, p["clean"]).ok("getRandomSongs"), "randomSongs")) == everything - {
        "Bravo"
    }
    assert set(titles(Subsonic(client, p["main"]).ok("getRandomSongs"), "randomSongs")) == everything - {
        "Delta"
    }
    assert titles(Subsonic(client, p["kids"]).ok("getRandomSongs"), "randomSongs") == ["Delta"]
    assert Subsonic(client, p["kids"]).error("getRandomSongs", {"musicFolderId": main})[0] == 70


def test_songs_by_genre(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    p = people(db, lib)
    fan = Subsonic(client, p["fan"])
    doc, _ = fan.both("getSongsByGenre", {"genre": "Rock"})
    assert titles(doc, "songsByGenre") == ["Alpha"]
    genre_service.set_user_genres(db, lib.tracks["Bravo"], [genre_id(db, "Rock")])
    genre_service.set_user_genres(db, lib.tracks["Charlie"], [genre_id(db, "Indie rock")])
    genre_service.set_user_genres(db, lib.tracks["Delta"], [genre_id(db, "Rock")])
    db.commit()
    everything = titles(fan.ok("getSongsByGenre", {"genre": "ROCK", "count": 500}), "songsByGenre")
    assert sorted(everything) == ["Alpha", "Bravo", "Charlie", "Delta"]
    assert everything.index("Alpha") + 1 == everything.index("Bravo")  # album, then track order
    pages = [titles(fan.ok("getSongsByGenre", {"genre": "Rock", "count": 3, "offset": offset}), "songsByGenre")
             for offset in (0, 3)]  # fmt: skip
    assert pages[0] + pages[1] == everything and len(pages[0]) == 3
    assert titles(fan.ok("getSongsByGenre", {"genre": "Indie rock"}), "songsByGenre") == ["Charlie"]
    assert titles(fan.ok("getSongsByGenre", {"genre": "Rock", "musicFolderId": lib.roots["Kids"].folder_number}),
                  "songsByGenre") == ["Delta"]  # fmt: skip
    clean = titles(Subsonic(client, p["clean"]).ok("getSongsByGenre", {"genre": "Rock"}), "songsByGenre")
    assert sorted(clean) == ["Alpha", "Charlie", "Delta"]
    assert sorted(titles(Subsonic(client, p["main"]).ok("getSongsByGenre", {"genre": "Rock"}), "songsByGenre")) == [
        "Alpha", "Bravo", "Charlie"]  # fmt: skip
    doc, _ = fan.both("getSongsByGenre", {"genre": "No such genre"})
    assert doc["songsByGenre"] == {"song": []}
    assert fan.error("getSongsByGenre") == (10, "Required parameter is missing: genre")


# --- starred ------------------------------------------------------------------------------------------------------


def test_starred(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    p = people(db, lib)
    other = make_account(db, "other")
    rows: list[tuple[str, uuid.UUID, int]] = [
        ("artist", lib.artists["Artist A"], 1), ("artist", lib.artists["Guest"], 2),
        ("artist", lib.artists["Artist C"], 3), ("album", lib.albums["First"], 1), ("album", lib.albums["Third"], 2),
        ("track", lib.tracks["Bravo"], 1), ("track", lib.tracks["Delta"], 2), ("track", lib.virtual, 3),
        ("track", lib.tracks["Alpha"], 4),
    ]  # fmt: skip
    for account in (p["fan"], p["clean"], p["main"]):
        db.add_all(Favorite(user_id=account.user_id, entity_type=kind, entity_id=item, created_at=day(month))
                   for kind, item, month in rows)  # fmt: skip
    db.add(Favorite(user_id=other.user_id, entity_type="album", entity_id=lib.albums["Second"]))
    db.commit()

    def starred(account: Account, method: str = "getStarred2", **params: Any) -> dict[str, list[str]]:
        doc, _ = Subsonic(client, account).both(method, params)
        found = doc["starred2" if method == "getStarred2" else "starred"]
        return {"artist": [a["name"] for a in found["artist"]],
                "album": [a.get("name") or a["title"] for a in found["album"]],
                "song": [s["title"] for s in found["song"]]}  # fmt: skip

    assert starred(p["fan"]) == {"artist": ["Artist C", "Guest", "Artist A"], "album": ["Third", "First"],
                                 "song": ["Alpha", "Charlie (part)", "Delta", "Bravo"]}  # fmt: skip
    assert starred(p["fan"], "getStarred") == starred(p["fan"])
    album = Subsonic(client, p["fan"]).ok("getStarred")["starred"]["album"][0]
    assert album["isDir"] is True and album["title"] == "Third"
    assert starred(p["clean"]) == {"artist": ["Artist C", "Artist A"], "album": ["Third", "First"],
                                   "song": ["Alpha", "Charlie (part)", "Delta"]}  # fmt: skip
    assert starred(p["main"]) == {"artist": ["Guest", "Artist A"], "album": ["First"],
                                  "song": ["Alpha", "Charlie (part)", "Bravo"]}  # fmt: skip
    assert starred(p["fan"], musicFolderId=lib.roots["Kids"].folder_number) == {
        "artist": ["Artist C"], "album": ["Third"], "song": ["Delta"]}  # fmt: skip
    assert starred(p["kids"]) == {"artist": [], "album": [], "song": []}
    doc, root = Subsonic(client, p["kids"]).both("getStarred2")
    assert doc["starred2"] == {"artist": [], "album": [], "song": []} and len(root) == 1 and not list(root[0])
