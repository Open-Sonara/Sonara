"""Phase 39 B1 (Subsonic apps): browsing on ``/rest`` — getMusicFolders, getIndexes, getArtists, getMusicDirectory,
getArtist, getAlbum, getSong, getGenres, getArtistInfo(2), getAlbumInfo(2), getSimilarSongs(2) and getTopSongs, in
JSON and XML, with restrictions (hidden explicit tracks, library folder limits) that never leak, permissions, unknown
ids and missing parameters. Also the restriction fix for album artists no track credits ("Various Artists")."""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import (
    Album,
    Artist,
    Favorite,
    Genre,
    Permission,
    Role,
    Track,
    TrackArtist,
    User,
    UserTrackStatistics,
)
from sonara.services.discovery import library_index, recommend
from sonara.services.metadata import genres as genre_service
from tests.helpers import login
from tests.integration.subsonic_helpers import (
    ACCOUNT_PASSWORD,
    Library,
    Subsonic,
    find,
    find_all,
    make_account,
)

pytestmark = pytest.mark.integration


def add_album(
    db: Session,
    artist: str,
    title: str,
    songs: list[str],
    *,
    sort_name: str | None = None,
    year: int | None = None,
    explicit: bool | None = None,
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """An album with tracks that have no file (visible to people without folder limits)."""
    found = db.scalar(select(Artist).where(Artist.name == artist))
    if found is None:
        found = Artist(name=artist, sort_name=sort_name or artist.lower(), name_normalized=artist.lower())
        db.add(found)
        db.flush()
    album = Album(title=title, title_normalized=title.lower(), album_artist_id=found.id, release_year=year)
    db.add(album)
    db.flush()
    track_ids = []
    for number, name in enumerate(songs, start=1):
        track = Track(title=name, title_normalized=name.lower(), search_text=name.lower(), album_id=album.id,
                      track_number=number, duration_ms=60000, explicit=explicit)  # fmt: skip
        db.add(track)
        db.flush()
        db.add(TrackArtist(track_id=track.id, artist_id=found.id, role="primary", position=0))
        track_ids.append(track.id)
    db.commit()
    return album.id, track_ids


def accounts(db: Session, lib: Library) -> dict[str, Any]:
    return {
        "fan": make_account(db, "fan"),
        "clean": make_account(db, "clean", restrictions_={"hide_explicit": True}),
        "main": make_account(db, "mainonly", restrictions_={"library_root_ids": [str(lib.roots["Main"].id)]}),
        "kids": make_account(db, "kidsonly", restrictions_={"library_root_ids": [str(lib.roots["Kids"].id)]}),
    }


def role_with(db: Session, code: str, permissions: list[str]) -> str:
    db.add(Role(code=code, name=code, permissions=[db.get(Permission, p) for p in permissions]))
    db.commit()
    return code


def names(items: list[dict[str, Any]], key: str = "name") -> list[str]:
    return [i[key] for i in items]


def index_of(doc: dict[str, Any], key: str) -> dict[str, list[str]]:
    return {i["name"]: names(i["artist"]) for i in doc[key].get("index", [])}


# --- folders and indexes ------------------------------------------------------------------------------------------


def test_music_folders(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    main, kids = lib.roots["Main"].folder_number, lib.roots["Kids"].folder_number
    doc, root = Subsonic(client, people["fan"]).both("getMusicFolders")
    assert doc["musicFolders"]["musicFolder"] == [{"id": main, "name": "Main"}, {"id": kids, "name": "Kids"}]
    folders = find_all(find(root, "musicFolders"), "musicFolder")  # type: ignore[arg-type]
    assert [(f.get("id"), f.get("name")) for f in folders] == [(str(main), "Main"), (str(kids), "Kids")]
    doc, _ = Subsonic(client, people["main"]).both("getMusicFolders")
    assert doc["musicFolders"]["musicFolder"] == [{"id": main, "name": "Main"}]


def test_indexes_group_album_artists(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    add_album(db, "The Beatles", "Abbey Road", ["Come Together"], sort_name="the beatles")
    add_album(db, "Émile", "Chansons", ["Une"])
    add_album(db, "123 Band", "Numbers", ["One"])
    add_album(db, "Дельта", "Кино", ["Песня"])
    add_album(db, "Zed", "Last", ["Z"])
    s = Subsonic(client, people["fan"])
    doc, root = s.both("getIndexes")
    indexes = doc["indexes"]
    assert indexes["ignoredArticles"] == "The El La Los Las Le Les"
    assert indexes["shortcut"] == [] and indexes["child"] == []
    assert [i["name"] for i in indexes["index"]] == ["A", "B", "E", "Z", "Д", "#"]
    grouped = index_of(doc, "indexes")
    assert grouped["A"] == ["Artist A", "Artist B", "Artist C"]  # "Guest" is no one's album artist
    assert grouped["B"] == ["The Beatles"] and grouped["#"] == ["123 Band"] and grouped["E"] == ["Émile"]
    first = indexes["index"][0]["artist"][0]
    assert first["id"] == str(lib.artists["Artist A"]) and first["albumCount"] == 1
    xml_indexes = find(root, "indexes")
    assert xml_indexes is not None and xml_indexes.get("ignoredArticles") == "The El La Los Las Le Les"
    assert [i.get("name") for i in find_all(xml_indexes, "index")] == ["A", "B", "E", "Z", "Д", "#"]
    assert int(xml_indexes.get("lastModified", "0")) == indexes["lastModified"] > 0

    # nothing changed since: only the time and the articles
    since = s.ok("getIndexes", {"ifModifiedSince": indexes["lastModified"]})["indexes"]
    assert set(since) == {"ignoredArticles", "lastModified"}
    assert "index" in s.ok("getIndexes", {"ifModifiedSince": indexes["lastModified"] - 1})["indexes"]

    # a music folder; restrictions
    kids = lib.roots["Kids"].folder_number
    assert index_of(s.ok("getIndexes", {"musicFolderId": kids}), "indexes") == {"A": ["Artist C"]}
    assert s.error("getIndexes", {"musicFolderId": 999})[0] == 70
    assert s.error("getIndexes", {"musicFolderId": "x"})[0] == 10
    kid = Subsonic(client, people["kids"])
    assert index_of(kid.ok("getIndexes"), "indexes") == {"A": ["Artist C"]}
    assert kid.error("getIndexes", {"musicFolderId": lib.roots["Main"].folder_number}) == (
        70,
        "Music folder not found.",
    )


def test_artists(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    add_album(db, "Los Lobos", "Kiko", ["Dream"], sort_name="los lobos")
    add_album(db, "Rude", "Only explicit", ["Bad"], explicit=True)
    doc, root = Subsonic(client, people["fan"]).both("getArtists")
    assert doc["artists"]["ignoredArticles"] == "The El La Los Las Le Les"
    assert index_of(doc, "artists") == {"A": ["Artist A", "Artist B", "Artist C"], "L": ["Los Lobos"],
                                        "R": ["Rude"]}  # fmt: skip
    entry = doc["artists"]["index"][0]["artist"][1]
    assert (
        entry["name"] == "Artist B"
        and entry["albumCount"] == 2
        and entry["roles"] == ["albumartist", "artist"]
    )
    assert find(root, "artists") is not None
    assert index_of(Subsonic(client, people["clean"]).ok("getArtists"), "artists") == {
        "A": ["Artist A", "Artist B", "Artist C"], "L": ["Los Lobos"]}  # fmt: skip
    assert index_of(Subsonic(client, people["main"]).ok("getArtists"), "artists") == {
        "A": ["Artist A", "Artist B"]
    }
    kids = lib.roots["Kids"].folder_number
    assert index_of(Subsonic(client, people["fan"]).ok("getArtists", {"musicFolderId": kids}), "artists") == {
        "A": ["Artist C"]}  # fmt: skip


# --- directories, artists, albums, songs --------------------------------------------------------------------------


def test_music_directory(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    fan = Subsonic(client, people["fan"])
    db.add(Favorite(user_id=people["fan"].user_id, entity_type="album", entity_id=lib.albums["First"]))
    db.commit()
    doc, root = fan.both("getMusicDirectory", {"id": str(lib.artists["Artist B"])})
    directory = doc["directory"]
    assert directory["id"] == str(lib.artists["Artist B"]) and directory["name"] == "Artist B"
    assert [(c["title"], c["isDir"], c["parent"]) for c in directory["child"]] == [
        ("Second", True, str(lib.artists["Artist B"])), ("Second Parts", True, str(lib.artists["Artist B"]))]  # fmt: skip
    xml_dir = find(root, "directory")
    assert xml_dir is not None and [c.get("isDir") for c in find_all(xml_dir, "child")] == ["true", "true"]

    doc, _ = fan.both("getMusicDirectory", {"id": str(lib.albums["First"])})
    directory = doc["directory"]
    assert directory["name"] == "First" and directory["parent"] == str(lib.artists["Artist A"])
    assert "starred" in directory and directory["playCount"] == 0
    assert [(c["title"], c["isDir"]) for c in directory["child"]] == [("Alpha", False), ("Bravo", False)]

    clean = Subsonic(client, people["clean"])
    assert names(clean.ok("getMusicDirectory", {"id": str(lib.albums["First"])})["directory"]["child"],
                 "title") == ["Alpha"]  # fmt: skip
    kids = Subsonic(client, people["kids"])
    assert kids.error("getMusicDirectory", {"id": str(lib.artists["Artist A"])}) == (
        70,
        "Directory not found.",
    )
    assert kids.error("getMusicDirectory", {"id": str(lib.albums["First"])})[0] == 70
    assert fan.error("getMusicDirectory", {"id": "nope"}) == (70, "Directory not found.")
    assert fan.error("getMusicDirectory")[0] == 10


def test_artist_album_and_song(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    fan, clean = Subsonic(client, people["fan"]), Subsonic(client, people["clean"])
    main, kids = Subsonic(client, people["main"]), Subsonic(client, people["kids"])

    doc, root = fan.both("getArtist", {"id": str(lib.artists["Artist B"])})
    artist = doc["artist"]
    assert artist["name"] == "Artist B" and artist["albumCount"] == 2
    assert names(artist["album"]) == ["Second", "Second Parts"]  # by year (2010, then none)
    assert [a.get("name") for a in find_all(find(root, "artist"), "album")] == ["Second", "Second Parts"]  # type: ignore[arg-type]
    guest = fan.ok("getArtist", {"id": str(lib.artists["Guest"])})[
        "artist"
    ]  # credited, nobody's album artist
    assert names(guest["album"]) == ["First"] and guest["albumCount"] == 1
    assert clean.error("getArtist", {"id": str(lib.artists["Guest"])}) == (70, "Artist not found.")
    first = clean.ok("getArtist", {"id": str(lib.artists["Artist A"])})["artist"]["album"][0]
    assert first["songCount"] == 1 and first["explicitStatus"] == "clean"
    assert kids.error("getArtist", {"id": str(lib.artists["Artist A"])})[0] == 70

    doc, root = fan.both("getAlbum", {"id": str(lib.albums["First"])})
    album = doc["album"]
    assert album["name"] == "First" and album["songCount"] == 2 and album["year"] == 2001
    assert names(album["song"], "title") == ["Alpha", "Bravo"]
    assert [s.get("title") for s in find_all(find(root, "album"), "song")] == ["Alpha", "Bravo"]  # type: ignore[arg-type]
    assert names(clean.ok("getAlbum", {"id": str(lib.albums["First"])})["album"]["song"], "title") == [
        "Alpha"
    ]
    assert kids.error("getAlbum", {"id": str(lib.albums["First"])}) == (70, "Album not found.")
    assert names(main.ok("getAlbum", {"id": str(lib.albums["Second Parts"])})["album"]["song"], "title") == [
        "Charlie (part)"]  # fmt: skip
    assert fan.error("getAlbum", {"id": "nope"}) == (70, "Album not found.")
    assert fan.error("getAlbum")[0] == 10

    doc, _ = fan.both("getSong", {"id": str(lib.tracks["Alpha"])})
    assert doc["song"]["title"] == "Alpha" and doc["song"]["albumId"] == str(lib.albums["First"])
    assert clean.error("getSong", {"id": str(lib.tracks["Bravo"])}) == (70, "Song not found.")
    assert main.error("getSong", {"id": str(lib.tracks["Delta"])})[0] == 70
    assert main.ok("getSong", {"id": str(lib.virtual)})["song"]["title"] == "Charlie (part)"
    assert kids.error("getSong", {"id": str(lib.virtual)})[0] == 70
    db.execute(update(Track).where(Track.id == lib.tracks["Delta"]).values(available=False))
    db.commit()
    assert fan.error("getSong", {"id": str(lib.tracks["Delta"])})[0] == 70
    assert fan.error("getAlbum", {"id": str(lib.albums["Third"])})[0] == 70
    assert fan.error("getSong")[0] == 10


def test_album_artist_nobody_credits_stays_visible_under_restrictions(
    app: Any, client: TestClient, subsonic_library: Library, db: Session
) -> None:
    """A compilation's album artist ("Various Artists") is credited on none of its tracks: under restrictions the
    album and its artist still show, on /rest and on the website (the album artist used to be hidden, which broke
    every list with such an album)."""
    lib = subsonic_library
    people = accounts(db, lib)
    various = Artist(name="Various Artists", sort_name="various artists", name_normalized="various artists")
    db.add(various)
    db.flush()
    album = Album(title="Hits", title_normalized="hits", album_artist_id=various.id)
    db.add(album)
    db.flush()
    track = Track(title="Hit", title_normalized="hit", search_text="hit", album_id=album.id, track_number=1,
                  explicit=False)  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=lib.artists["Artist B"], role="primary", position=0))
    db.commit()
    clean = Subsonic(client, people["clean"])
    doc, _ = clean.both("getAlbum", {"id": str(album.id)})
    assert doc["album"]["artist"] == "Various Artists" and doc["album"]["artistId"] == str(various.id)
    assert "Hits" in names(
        clean.ok("getAlbumList2", {"type": "alphabeticalByName", "size": 50})["albumList2"]["album"]
    )
    assert clean.ok("getArtist", {"id": str(various.id)})["artist"]["albumCount"] == 1
    with TestClient(app) as browser:
        web = login(browser, "clean", ACCOUNT_PASSWORD)
        assert web.get(f"/api/v1/albums/{album.id}").json()["artist"]["name"] == "Various Artists"
        assert web.get("/api/v1/albums", params={"sort": "title"}).status_code == 200
        assert web.get(f"/api/v1/artists/{various.id}").status_code == 200


# --- genres -------------------------------------------------------------------------------------------------------


def test_genres(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    rock = db.scalar(select(Genre.id).where(Genre.name == "Rock"))
    assert rock is not None
    genre_service.set_user_genres(db, lib.tracks["Bravo"], [rock])
    db.commit()
    doc, root = Subsonic(client, people["fan"]).both("getGenres")
    assert doc["genres"]["genre"] == [{"songCount": 1, "albumCount": 1, "value": "Jazz"},
                                      {"songCount": 2, "albumCount": 1, "value": "Rock"}]  # fmt: skip
    xml_genres = find_all(find(root, "genres"), "genre")  # type: ignore[arg-type]
    assert [(g.text, g.get("songCount")) for g in xml_genres] == [("Jazz", "1"), ("Rock", "2")]
    assert Subsonic(client, people["clean"]).ok("getGenres")["genres"]["genre"][1] == {
        "songCount": 1, "albumCount": 1, "value": "Rock"}  # fmt: skip
    doc, root = Subsonic(client, people["kids"]).both("getGenres")
    assert doc["genres"] == {"genre": []} and not list(find(root, "genres"))  # type: ignore[arg-type]

    # a person's own choice replaces the automatic genres of that track
    jazz = db.scalar(select(Genre.id).where(Genre.name == "Jazz"))
    assert jazz is not None
    genre_service.set_user_genres(db, lib.tracks["Alpha"], [jazz])
    db.commit()
    assert Subsonic(client, people["fan"]).ok("getGenres")["genres"]["genre"] == [
        {"songCount": 2, "albumCount": 2, "value": "Jazz"}, {"songCount": 1, "albumCount": 1, "value": "Rock"}]  # fmt: skip


# --- artist and album information ---------------------------------------------------------------------------------


def test_artist_info(
    client: TestClient, subsonic_library: Library, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    db.execute(update(Artist).where(Artist.id == lib.artists["Artist A"]).values(biography="From the north."))
    db.commit()
    related = [(lib.artists["Guest"], 0.9, []), (lib.artists["Artist C"], 0.8, []), (lib.artists["Artist B"], 0.5, []),
               (uuid.uuid4(), 0.4, [])]  # fmt: skip
    monkeypatch.setattr(recommend, "related_artists", lambda db, artist_id, *, limit=12: related[:limit])
    fan = Subsonic(client, people["fan"])
    doc, root = fan.both("getArtistInfo2", {"id": str(lib.artists["Artist A"])})
    info = doc["artistInfo2"]
    assert info["biography"] == "From the north." and info["musicBrainzId"] == ""
    assert names(info["similarArtist"]) == ["Guest", "Artist C", "Artist B"]
    for key, size in (("smallImageUrl", 64), ("mediumImageUrl", 256), ("largeImageUrl", 512)):
        assert info[key].startswith("http://testserver/api/v1/public/artwork/") and info[key].endswith(
            f"&size={size}"
        )
    link = urlsplit(info["mediumImageUrl"])
    image = client.get(f"{link.path}?{link.query}")  # a signed link: works without signing in
    assert image.status_code == 200 and image.headers["content-type"].startswith("image/")
    assert [a.get("name") for a in find_all(find(root, "artistInfo2"), "similarArtist")] == [  # type: ignore[arg-type]
        "Guest", "Artist C", "Artist B"]  # fmt: skip
    # XML: the text fields are elements, as Subsonic writes them (DSub reads <biography> and <largeImageUrl>)
    xml_info = find(root, "artistInfo2")
    assert xml_info is not None and "biography" not in xml_info.attrib
    biography, large = find(xml_info, "biography"), find(xml_info, "largeImageUrl")
    assert biography is not None and biography.text == "From the north."
    assert large is not None and large.text == info["largeImageUrl"]
    assert "artistInfo" in fan.ok("getArtistInfo", {"id": str(lib.artists["Artist A"])})
    assert names(fan.ok("getArtistInfo2", {"id": str(lib.artists["Artist A"]), "count": 2})["artistInfo2"][
        "similarArtist"]) == ["Guest", "Artist C"]  # fmt: skip
    # an album or a song id means its artist
    for item in (lib.albums["First"], lib.tracks["Bravo"]):
        assert fan.ok("getArtistInfo2", {"id": str(item)})["artistInfo2"]["biography"] == "From the north."
    no_art = fan.ok("getArtistInfo2", {"id": str(lib.artists["Artist B"])})["artistInfo2"]
    assert "smallImageUrl" not in no_art and no_art["biography"] == ""
    # similar artists the person can't see are dropped
    clean = Subsonic(client, people["clean"]).ok("getArtistInfo2", {"id": str(lib.artists["Artist A"])})
    assert names(clean["artistInfo2"]["similarArtist"]) == ["Artist C", "Artist B"]
    main = Subsonic(client, people["main"]).ok("getArtistInfo2", {"id": str(lib.artists["Artist A"])})
    assert names(main["artistInfo2"]["similarArtist"]) == ["Guest", "Artist B"]
    assert Subsonic(client, people["kids"]).error("getArtistInfo2", {"id": str(lib.artists["Artist A"])}) == (
        70, "Artist not found.")  # fmt: skip
    assert fan.error("getArtistInfo2", {"id": "nope"})[0] == 70
    assert fan.error("getArtistInfo2")[0] == 10

    monkeypatch.setattr(get_settings(), "public_url", "https://music.example/sonara")
    info = fan.ok("getArtistInfo2", {"id": str(lib.artists["Artist A"])})["artistInfo2"]
    assert info["largeImageUrl"].startswith("https://music.example/sonara/api/v1/public/artwork/")


def test_album_info(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    fan = Subsonic(client, people["fan"])
    doc, root = fan.both("getAlbumInfo2", {"id": str(lib.albums["First"])})
    info = doc["albumInfo"]
    assert info["notes"] == "" and info["musicBrainzId"] == ""
    assert info["smallImageUrl"].endswith("&size=64") and "/api/v1/public/artwork/" in info["largeImageUrl"]
    xml_info = find(root, "albumInfo")
    assert xml_info is not None and xml_info.attrib == {} and find(xml_info, "notes") is not None
    assert fan.ok("getAlbumInfo", {"id": str(lib.tracks["Alpha"])})["albumInfo"] == info
    assert set(fan.ok("getAlbumInfo2", {"id": str(lib.albums["Second"])})["albumInfo"]) == {
        "notes",
        "musicBrainzId",
    }
    assert Subsonic(client, people["kids"]).error("getAlbumInfo2", {"id": str(lib.albums["First"])}) == (
        70, "Album not found.")  # fmt: skip
    assert fan.error("getAlbumInfo2")[0] == 10


# --- similar and top songs ----------------------------------------------------------------------------------------


def test_similar_songs_from_the_discovery_index(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    library_index.clear_cache()
    fan = Subsonic(client, make_account(db, "fan"))
    for item in (lib.tracks["Alpha"], lib.artists["Artist A"], lib.albums["First"]):
        doc, _ = fan.both("getSimilarSongs2", {"id": str(item)})
        found = [s["id"] for s in doc["similarSongs2"].get("song", [])]
        assert str(lib.tracks["Alpha"]) not in found or item != lib.tracks["Alpha"]  # never the song itself
        assert set(found) <= {str(t) for t in lib.tracks.values()}
    library_index.clear_cache()


def test_similar_songs_drop_what_the_person_cannot_see(
    client: TestClient, subsonic_library: Library, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    radio = [lib.tracks["Bravo"], lib.tracks["Delta"], lib.tracks["Charlie"], lib.virtual, uuid.uuid4()]
    calls: list[tuple[str, uuid.UUID, set[uuid.UUID] | None]] = []

    def track_radio(db: Session, user: User, track_id: uuid.UUID, *, limit: int = 50,
                    exclude: set[uuid.UUID] | None = None) -> list[uuid.UUID]:  # fmt: skip
        calls.append(("track", track_id, exclude))
        return radio[:limit]

    def artist_radio(db: Session, user: User, artist_id: uuid.UUID, *, limit: int = 50,
                     exclude: set[uuid.UUID] | None = None) -> list[uuid.UUID]:  # fmt: skip
        calls.append(("artist", artist_id, exclude))
        return radio[:limit]

    monkeypatch.setattr(recommend, "track_radio", track_radio)
    monkeypatch.setattr(recommend, "artist_radio", artist_radio)
    fan = Subsonic(client, people["fan"])
    doc, root = fan.both("getSimilarSongs2", {"id": str(lib.tracks["Alpha"])})
    assert names(doc["similarSongs2"]["song"], "title") == ["Bravo", "Delta", "Charlie", "Charlie (part)"]
    assert len(find_all(find(root, "similarSongs2"), "song")) == 4  # type: ignore[arg-type]
    assert calls[-1] == ("track", lib.tracks["Alpha"], {lib.tracks["Alpha"]})  # without the song itself
    assert "similarSongs" in fan.ok("getSimilarSongs", {"id": str(lib.artists["Artist A"]), "count": 2})
    assert calls[-1][:2] == ("artist", lib.artists["Artist A"])
    fan.ok("getSimilarSongs2", {"id": str(lib.albums["Second"])})
    assert calls[-1][:2] == ("track", lib.tracks["Charlie"])  # an album: like its first song
    assert (
        len(fan.ok("getSimilarSongs2", {"id": str(lib.tracks["Alpha"]), "count": 2})["similarSongs2"]["song"])
        == 2
    )
    clean = Subsonic(client, people["clean"]).ok("getSimilarSongs2", {"id": str(lib.tracks["Alpha"])})
    assert names(clean["similarSongs2"]["song"], "title") == ["Delta", "Charlie", "Charlie (part)"]
    main = Subsonic(client, people["main"]).ok("getSimilarSongs2", {"id": str(lib.tracks["Alpha"])})
    assert names(main["similarSongs2"]["song"], "title") == ["Bravo", "Charlie", "Charlie (part)"]
    assert Subsonic(client, people["clean"]).error("getSimilarSongs2", {"id": str(lib.tracks["Bravo"])}) == (
        70, "Item not found.")  # fmt: skip
    assert fan.error("getSimilarSongs2", {"id": str(uuid.uuid4())})[0] == 70
    assert fan.error("getSimilarSongs2")[0] == 10


def test_top_songs(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    people = accounts(db, lib)
    other = make_account(db, "other")
    db.add_all([
        UserTrackStatistics(user_id=other.user_id, track_id=lib.tracks["Bravo"], play_count=5),
        UserTrackStatistics(user_id=other.user_id, track_id=lib.tracks["Alpha"], play_count=2),
        UserTrackStatistics(user_id=people["fan"].user_id, track_id=lib.tracks["Alpha"], play_count=2),
    ])  # fmt: skip
    db.commit()
    fan = Subsonic(client, people["fan"])
    doc, root = fan.both("getTopSongs", {"artist": "artist a"})
    assert names(doc["topSongs"]["song"], "title") == [
        "Bravo",
        "Alpha",
    ]  # 5 plays on the server, then 4 (tie → mine)
    assert [s.get("title") for s in find_all(find(root, "topSongs"), "song")] == ["Bravo", "Alpha"]  # type: ignore[arg-type]
    assert names(fan.ok("getTopSongs", {"id": str(lib.artists["Artist A"])})["topSongs"]["song"], "title") == [
        "Bravo", "Alpha"]  # fmt: skip
    assert names(fan.ok("getTopSongs", {"id": str(lib.artists["Artist A"]), "artist": "Artist B",
                                        "count": 1})["topSongs"]["song"], "title") == ["Bravo"]  # fmt: skip
    assert names(fan.ok("getTopSongs", {"artist": "Guest"})["topSongs"]["song"], "title") == ["Bravo"]
    clean = Subsonic(client, people["clean"])
    assert names(clean.ok("getTopSongs", {"artist": "Artist A"})["topSongs"]["song"], "title") == ["Alpha"]
    assert clean.ok("getTopSongs", {"artist": "Guest"})["topSongs"] == {"song": []}
    doc, root = fan.both("getTopSongs", {"artist": "Nobody"})
    assert doc["topSongs"] == {"song": []} and not list(find(root, "topSongs"))  # type: ignore[arg-type]
    assert fan.error("getTopSongs", {"id": "nope"}) == (70, "Artist not found.")
    assert clean.error("getTopSongs", {"id": str(lib.artists["Guest"])})[0] == 70
    assert fan.error("getTopSongs") == (10, "Required parameter is missing: artist")


# --- permissions --------------------------------------------------------------------------------------------------


def test_browsing_needs_library_view_and_similar_songs_library_stream(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    viewer = make_account(db, "viewer", roles=(role_with(db, "viewer", ["subsonic.use", "library.view"]),))
    blind = make_account(db, "blind", roles=(role_with(db, "blind", ["subsonic.use"]),))
    s = Subsonic(client, viewer)
    assert s.ok("getAlbum", {"id": str(lib.albums["First"])})["album"]["name"] == "First"
    assert s.error("getSimilarSongs2", {"id": str(lib.tracks["Alpha"])})[0] == 50
    nobody = Subsonic(client, blind)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("getMusicFolders", {}), ("getIndexes", {}), ("getArtists", {}), ("getGenres", {}),
        ("getMusicDirectory", {"id": str(lib.albums["First"])}), ("getArtist", {"id": str(lib.artists["Artist A"])}),
        ("getAlbum", {"id": str(lib.albums["First"])}), ("getSong", {"id": str(lib.tracks["Alpha"])}),
        ("getArtistInfo2", {"id": str(lib.artists["Artist A"])}), ("getAlbumInfo2", {"id": str(lib.albums["First"])}),
        ("getTopSongs", {"artist": "Artist A"}),
    ]  # fmt: skip
    for method, params in calls:
        assert nobody.error(method, params)[0] == 50, method


def test_legacy_clients_get_no_contributors(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    """DSub's XML parsers take any nested <artist> for the directory itself: the OpenSubsonic ``contributors`` are
    left out for it, as Navidrome's LegacyClients do."""
    lib = subsonic_library
    people = accounts(db, lib)
    alpha = str(lib.tracks["Alpha"])
    assert "contributors" in Subsonic(client, people["fan"]).ok("getSong", {"id": alpha})["song"]
    dsub = Subsonic(client, people["fan"], client_name="DSub").ok("getSong", {"id": alpha})["song"]
    assert "contributors" not in dsub and dsub["title"] == "Alpha" and dsub["artists"]
