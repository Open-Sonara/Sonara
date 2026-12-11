"""Phase 39 B1 (Subsonic apps): search on ``/rest`` — search3 and search2 with words (Sonara's own search) and with an
empty query (everything the person can see, paged per kind, for apps that sync whole libraries), the old ``search``
(code 0), in JSON and XML, with ``musicFolderId``, restrictions and permissions; and an empty library everywhere."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.models import Permission, Role
from tests.helpers import complete_setup
from tests.integration.subsonic_helpers import Account, Library, Subsonic, make_account

pytestmark = pytest.mark.integration


def people(db: Session, lib: Library) -> dict[str, Account]:
    return {
        "fan": make_account(db, "fan"),
        "clean": make_account(db, "clean", restrictions_={"hide_explicit": True}),
        "main": make_account(db, "mainonly", restrictions_={"library_root_ids": [str(lib.roots["Main"].id)]}),
        "kids": make_account(db, "kidsonly", restrictions_={"library_root_ids": [str(lib.roots["Kids"].id)]}),
    }


def found(s: Subsonic, method: str = "search3", **params: Any) -> dict[str, list[str]]:
    """Names per kind (JSON and XML checked to agree)."""
    doc, _ = s.both(method, params)
    result = doc["searchResult3" if method == "search3" else "searchResult2"]
    return {"artist": [a["name"] for a in result["artist"]],
            "album": [a.get("name") or a["title"] for a in result["album"]],
            "song": [s["title"] for s in result["song"]]}  # fmt: skip


def test_search_with_words(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    p = people(db, lib)
    fan = Subsonic(client, p["fan"])
    assert found(fan, query="alpha") == {"artist": [], "album": [], "song": ["Alpha"]}
    words = found(fan, query="artist")
    assert sorted(words["artist"]) == ["Artist A", "Artist B", "Artist C"]
    assert sorted(found(fan, query="second")["album"]) == ["Second", "Second Parts"]
    assert found(fan, query="guest")["artist"] == ["Guest"]
    assert found(fan, query="nothing like it") == {"artist": [], "album": [], "song": []}

    # counts and offsets per kind; 0 leaves a kind out
    assert len(found(fan, query="artist", artistCount=1)["artist"]) == 1
    assert found(fan, query="artist", artistCount=2, artistOffset=1)["artist"] == words["artist"][1:3]
    assert found(fan, query="artist", artistOffset=5)["artist"] == []
    assert found(fan, query="charlie", songCount=0)["song"] == []
    assert sorted(found(fan, query="charlie")["song"]) == ["Charlie", "Charlie (part)"]

    # restrictions and music folders
    clean, main, kids = (Subsonic(client, p[k]) for k in ("clean", "main", "kids"))
    assert found(clean, query="bravo")["song"] == [] and found(clean, query="guest")["artist"] == []
    assert found(main, query="delta") == {"artist": [], "album": [], "song": []}
    assert found(main, query="third")["album"] == []
    assert found(kids, query="alpha")["song"] == [] and found(kids, query="delta")["song"] == ["Delta"]
    assert sorted(found(main, query="artist")["artist"]) == ["Artist A", "Artist B"]
    kids_folder, main_folder = lib.roots["Kids"].folder_number, lib.roots["Main"].folder_number
    assert found(fan, query="artist", musicFolderId=kids_folder)["artist"] == ["Artist C"]
    assert found(fan, query="third", musicFolderId=main_folder)["album"] == []
    assert sorted(found(fan, query="charlie", musicFolderId=main_folder)["song"]) == [
        "Charlie",
        "Charlie (part)",
    ]
    assert kids.error("search3", {"query": "delta", "musicFolderId": main_folder})[0] == 70

    # search2: albums as directories
    doc, _ = fan.both("search2", {"query": "first"})
    album = doc["searchResult2"]["album"][0]
    assert (
        album["title"] == "First"
        and album["isDir"] is True
        and album["parent"] == str(lib.artists["Artist A"])
    )


def test_an_empty_query_pages_through_everything(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    p = people(db, lib)
    fan = Subsonic(client, p["fan"])
    everything = found(fan, query="", songCount=500)
    assert everything["artist"] == ["Artist A", "Artist B", "Artist C", "Guest"]  # by sort name
    assert everything["album"] == ["First", "Second", "Second Parts", "Third"]
    assert sorted(everything["song"]) == ["Alpha", "Bravo", "Charlie", "Charlie (part)", "Delta"]
    assert everything["song"].index("Alpha") + 1 == everything["song"].index(
        "Bravo"
    )  # album, then track order
    assert found(fan, query='""', songCount=500) == everything
    assert found(fan, songCount=500) == everything  # no query at all
    pages = [found(fan, query="", artistCount=0, albumCount=0, songCount=2, songOffset=offset)["song"]
             for offset in (0, 2, 4, 6)]  # fmt: skip
    assert [len(page) for page in pages] == [2, 2, 1, 0] and [
        s for page in pages for s in page
    ] == everything["song"]
    assert found(fan, query="", artistCount=2, artistOffset=1, albumCount=1, albumOffset=3, songCount=0) == {
        "artist": ["Artist B", "Artist C"], "album": ["Third"], "song": []}  # fmt: skip

    assert found(Subsonic(client, p["clean"]), query="") == {
        "artist": ["Artist A", "Artist B", "Artist C"], "album": ["First", "Second", "Second Parts", "Third"],
        "song": [s for s in everything["song"] if s != "Bravo"]}  # fmt: skip
    assert found(Subsonic(client, p["main"]), query="") == {
        "artist": ["Artist A", "Artist B", "Guest"], "album": ["First", "Second", "Second Parts"],
        "song": [s for s in everything["song"] if s != "Delta"]}  # fmt: skip
    expected_kids = {"artist": ["Artist C"], "album": ["Third"], "song": ["Delta"]}
    assert found(Subsonic(client, p["kids"]), query="") == expected_kids
    assert found(fan, "search2", query="", musicFolderId=lib.roots["Kids"].folder_number) == expected_kids


def test_old_search_and_permissions(client: TestClient, db: Session) -> None:
    complete_setup(client)
    fan = Subsonic(client, make_account(db, "fan"))
    assert fan.error("search", {"any": "alpha"}) == (0, "Use search3.")
    assert fan.error("search3", {"query": "alpha", "songCount": "lots"})[0] == 10
    db.add(Role(code="blind", name="blind", permissions=[db.get(Permission, "subsonic.use")]))
    db.commit()
    blind = Subsonic(client, make_account(db, "blind", roles=("blind",)))
    assert blind.error("search3", {"query": "alpha"})[0] == 50
    assert blind.error("search2", {"query": ""})[0] == 50


def test_an_empty_library_answers_empty_lists(client: TestClient, db: Session) -> None:
    complete_setup(client)
    s = Subsonic(client, make_account(db, "fan"))
    assert s.both("getMusicFolders")[0]["musicFolders"] == {"musicFolder": []}
    indexes = s.both("getIndexes")[0]["indexes"]
    assert indexes["index"] == [] and indexes["lastModified"] == 0
    assert s.both("getArtists")[0]["artists"] == {"ignoredArticles": "The El La Los Las Le Les", "index": []}
    assert s.both("getGenres")[0]["genres"] == {"genre": []}
    for kind in ("alphabeticalByName", "newest", "random", "frequent", "starred"):
        assert s.both("getAlbumList2", {"type": kind})[0]["albumList2"] == {"album": []}
    assert s.both("getAlbumList2", {"type": "byYear", "fromYear": 1900, "toYear": 2100})[0]["albumList2"] == {
        "album": []}  # fmt: skip
    assert s.both("getRandomSongs")[0]["randomSongs"] == {"song": []}
    assert s.both("getSongsByGenre", {"genre": "Rock"})[0]["songsByGenre"] == {"song": []}
    assert s.both("getStarred2")[0]["starred2"] == {"artist": [], "album": [], "song": []}
    assert s.both("getTopSongs", {"artist": "Anyone"})[0]["topSongs"] == {"song": []}
    assert found(s, query="") == {"artist": [], "album": [], "song": []}
    assert found(s, query="anything") == {"artist": [], "album": [], "song": []}
    assert s.both("getScanStatus")[0]["scanStatus"] == {"scanning": False, "count": 0}
    assert s.error("getAlbum", {"id": "al-unknown"})[0] == 70


def test_empty_query_pages_go_beyond_500(
    client: TestClient, subsonic_library: Library, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Apps syncing the whole library ask for 1000 songs or more per page (Symfonium): the empty query allows up to
    10,000 per kind, a search with words 500."""
    from sonara.services.subsonic import listing

    seen: dict[str, tuple[int, int, int]] = {}
    real = listing.search

    def spy(ctx: Any, query: str | None, **pages: Any) -> Any:
        seen[query or ""] = (pages["artists"].count, pages["albums"].count, pages["songs"].count)
        return real(ctx, query, **pages)

    monkeypatch.setattr(listing, "search", spy)
    fan = Subsonic(client, make_account(db, "fan"))
    everything = fan.ok("search3", {"query": '""', "songCount": 1000, "albumCount": 20000, "artistCount": 0})
    assert seen['""'] == (0, 10_000, 1000) and len(everything["searchResult3"]["song"]) > 0
    fan.ok("search3", {"query": "alpha", "songCount": 1000})
    assert seen["alpha"][2] == 500
