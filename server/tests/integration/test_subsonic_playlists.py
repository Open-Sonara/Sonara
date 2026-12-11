"""Phase 39 (Subsonic apps), B3: ``getPlaylists``, ``getPlaylist``, ``createPlaylist``, ``updatePlaylist`` and
``deletePlaylist`` — in JSON and XML, with Sonara's playlist rules (owners, collaborators, viewers, read-only smart,
source-managed and snapshot playlists, demo guests), ``playlists.create``, and restrictions (hidden songs never listed,
never added; indexes count only what the app sees)."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import SonaraError
from sonara.db.session import get_sessionmaker
from sonara.models import Permission, Playlist, PlaylistEntry, Role, Track, User
from sonara.services import demo, playlists
from sonara.services.subsonic.errors import from_sonara
from tests.integration.subsonic_helpers import (
    Account,
    Library,
    Subsonic,
    find,
    find_all,
    make_account,
    make_ctx,
)

pytestmark = pytest.mark.integration


def _user(db: Session, account: Account) -> User:
    user = db.get(User, account.user_id)
    assert user is not None
    return user


def _playlist(db: Session, owner: Account, name: str, tracks: list[uuid.UUID], **kw: str) -> uuid.UUID:
    playlist = playlists.create_playlist(db, _user(db, owner), name=name, **kw)
    if tracks:
        playlists.add_tracks(db, playlist, _user(db, owner), track_ids=tracks)
    db.commit()
    return playlist.id


def _titles(db: Session, playlist_id: uuid.UUID) -> list[str | None]:
    db.expire_all()
    return [
        title
        for (title,) in db.execute(
            select(Track.title)
            .select_from(PlaylistEntry)
            .outerjoin(Track, Track.id == PlaylistEntry.track_id)
            .where(PlaylistEntry.playlist_id == playlist_id)
            .order_by(PlaylistEntry.position)
        )
    ]


def _without(db: Session, account: Account, permission: str) -> None:
    """Replace the account's roles with one holding everything ``user`` has except ``permission``."""
    user = _user(db, account)
    codes = sorted(user.permission_codes - {permission})
    role = Role(code=f"no_{permission.replace('.', '_')}"[:32], name=f"Without {permission}")
    role.permissions = list(db.scalars(select(Permission).where(Permission.code.in_(codes))))
    db.add(role)
    db.flush()
    user.roles = [role]
    db.commit()


def test_get_playlists_and_get_playlist(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan, friend, other = make_account(db, "fan"), make_account(db, "friend"), make_account(db, "other")
    alpha, bravo, charlie = lib.tracks["Alpha"], lib.tracks["Bravo"], lib.tracks["Charlie"]
    mix = _playlist(db, fan, "Mix", [alpha, charlie, alpha], description="Road trip")
    _playlist(db, fan, "Empty", [])
    shared = _playlist(db, friend, "For fan", [bravo], visibility="shared")
    playlists.set_member(db, db.get(Playlist, shared), _user(db, friend), fan.user_id, role="viewer")  # type: ignore[arg-type]
    public = _playlist(db, other, "Everyone", [charlie], visibility="authenticated")
    _playlist(db, other, "Secret", [alpha])
    db.commit()
    s = Subsonic(client, fan)
    doc, root = s.both("getPlaylists")
    names = [p["name"] for p in doc["playlists"]["playlist"]]
    assert names == ["Mix", "Empty", "For fan", "Everyone"]  # own, shared with me, visible to everyone
    assert [e.get("name") for e in find_all(find(root, "playlists"), "playlist")] == names  # type: ignore[arg-type]
    by_name = {p["name"]: p for p in doc["playlists"]["playlist"]}
    m = by_name["Mix"]
    assert (m["id"], m["songCount"], m["comment"], m["owner"], m["public"], m["readonly"]) == (
        str(mix), 3, "Road trip", "fan", False, False)  # fmt: skip
    assert by_name["For fan"]["readonly"] is True and by_name["For fan"]["public"] is True
    assert by_name["Everyone"]["owner"] == "other"
    # getPlaylist: entries in playlist order, repeats kept
    doc, root = s.both("getPlaylist", {"id": str(mix)})
    assert doc["playlist"]["name"] == "Mix"
    assert [e["title"] for e in doc["playlist"]["entry"]] == ["Alpha", "Charlie", "Alpha"]
    entries = find_all(find(root, "playlist"), "entry")  # type: ignore[arg-type]
    assert [e.get("title") for e in entries] == ["Alpha", "Charlie", "Alpha"]
    assert s.ok("getPlaylist", {"id": str(public)})["playlist"]["entry"][0]["title"] == "Charlie"
    empty = s.ok("getPlaylist", {"id": by_name["Empty"]["id"]})["playlist"]
    assert empty["entry"] == [] and empty["songCount"] == 0
    # someone else's private playlist, unknown, malformed → 70; missing → 10
    secret = db.scalar(select(Playlist.id).where(Playlist.name == "Secret"))
    for value in (str(secret), str(uuid.uuid4()), "nope"):
        assert s.error("getPlaylist", {"id": value}) == (70, "Playlist not found.")
    assert s.error("getPlaylist") == (10, "Required parameter is missing: id")


def test_get_playlists_of_another_person(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan, other = make_account(db, "fan"), make_account(db, "other")
    boss = make_account(db, "boss", roles=("admin",))
    _playlist(db, fan, "Mine", [])
    _playlist(db, other, "Public", [lib.tracks["Alpha"]], visibility="authenticated")
    _playlist(db, other, "Private", [lib.tracks["Alpha"]])
    s = Subsonic(client, fan)
    assert [p["name"] for p in s.ok("getPlaylists", {"username": "FAN"})["playlists"]["playlist"]] == [
        "Mine",
        "Public",
    ]  # their own name: as without it
    assert s.error("getPlaylists", {"username": "other"})[0] == 50
    b = Subsonic(client, boss)
    listed = b.ok("getPlaylists", {"username": "other"})["playlists"]["playlist"]
    assert [p["name"] for p in listed] == ["Public"]  # only what the administrator can open
    assert b.error("getPlaylists", {"username": "nobody"}) == (70, "User not found.")


def test_playlists_never_show_hidden_songs(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    owner = make_account(db, "owner")
    clean = make_account(db, "clean", restrictions_={"hide_explicit": True})
    alpha, bravo = lib.tracks["Alpha"], lib.tracks["Bravo"]
    mix = _playlist(db, owner, "Mix", [alpha, bravo, alpha, lib.tracks["Delta"]], visibility="authenticated")
    c = Subsonic(client, clean)
    doc, _ = c.both("getPlaylist", {"id": str(mix)})
    assert [e["title"] for e in doc["playlist"]["entry"]] == ["Alpha", "Alpha", "Delta"]
    assert doc["playlist"]["songCount"] == 3
    listed = {p["name"]: p for p in c.ok("getPlaylists")["playlists"]["playlist"]}
    assert listed["Mix"]["songCount"] == 3
    # an unavailable song isn't listed to anyone (nor counted)
    db.execute(update(Track).where(Track.id == lib.tracks["Delta"]).values(available=False))
    db.commit()
    o = Subsonic(client, owner)
    assert [e["title"] for e in o.ok("getPlaylist", {"id": str(mix)})["playlist"]["entry"]] == [
        "Alpha", "Bravo", "Alpha"]  # fmt: skip
    # hidden songs can't be added
    mine = _playlist(db, clean, "Clean", [alpha])
    assert c.error("updatePlaylist", {"playlistId": str(mine), "songIdToAdd": str(bravo)}) == (
        70,
        "Song not found.",
    )
    assert c.error("createPlaylist", {"name": "New", "songId": [str(alpha), str(bravo)]})[0] == 70
    assert c.error("createPlaylist", {"playlistId": str(mine), "songId": str(bravo)})[0] == 70
    assert o.error("createPlaylist", {"name": "Gone", "songId": str(lib.tracks["Delta"])})[0] == 70
    db.expire_all()
    assert db.scalar(select(Playlist.id).where(Playlist.name.in_(["New", "Gone"]))) is None
    assert _titles(db, mine) == ["Alpha"]


def test_create_playlist(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    alpha, charlie = lib.tracks["Alpha"], lib.tracks["Charlie"]
    doc = s.ok("createPlaylist", {"name": "Fresh", "songId": [str(charlie), str(alpha), str(charlie)]})
    created = doc["playlist"]
    assert created["name"] == "Fresh" and created["owner"] == "fan" and created["public"] is False
    assert [e["title"] for e in created["entry"]] == ["Charlie", "Alpha", "Charlie"] and created[
        "readonly"
    ] is False
    root = s.xml("createPlaylist", {"name": "Fresh XML"})
    assert find(root, "playlist") is not None and find(root, "playlist").get("name") == "Fresh XML"  # type: ignore[union-attr]
    fresh = uuid.UUID(created["id"])
    assert _titles(db, fresh) == ["Charlie", "Alpha", "Charlie"]
    # playlistId replaces the songs (and renames with a name)
    doc = s.ok("createPlaylist", {"playlistId": str(fresh), "name": "Renamed", "songId": str(lib.virtual)})
    assert doc["playlist"]["name"] == "Renamed" and [e["title"] for e in doc["playlist"]["entry"]] == [
        "Charlie (part)"]  # fmt: skip
    assert _titles(db, fresh) == ["Charlie (part)"]
    s.ok("createPlaylist", {"playlistId": str(fresh)}, form=True)  # no songs: emptied
    assert _titles(db, fresh) == []
    # wrong parameters
    assert s.error("createPlaylist") == (10, "Required parameter is missing: name")
    assert s.error("createPlaylist", {"name": "x" * 201})[0] == 10
    assert s.error("createPlaylist", {"playlistId": str(uuid.uuid4())})[0] == 70
    # creating needs playlists.create (the website's rule)
    maker = make_account(db, "maker")
    _without(db, maker, "playlists.create")
    assert Subsonic(client, maker).error("createPlaylist", {"name": "Nope"})[0] == 50


def test_replacing_keeps_what_the_app_cannot_see(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    mix = _playlist(db, fan, "Mix", [lib.tracks["Alpha"], lib.tracks["Delta"], lib.tracks["Charlie"]])
    db.execute(update(Track).where(Track.id == lib.tracks["Delta"]).values(available=False))
    db.commit()
    s = Subsonic(client, fan)
    s.ok("createPlaylist", {"playlistId": str(mix), "songId": [str(lib.tracks["Bravo"])]})
    assert _titles(db, mix) == ["Delta", "Bravo"]  # the unavailable slot stays where it was


def test_update_playlist(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    alpha, bravo, charlie = lib.tracks["Alpha"], lib.tracks["Bravo"], lib.tracks["Charlie"]
    mix = _playlist(db, fan, "Mix", [alpha, bravo, charlie, alpha], description="Old")
    s = Subsonic(client, fan)
    doc, root = s.both("updatePlaylist", {"playlistId": str(mix), "name": "New name", "comment": "New words"})
    assert list(root) == [] and "playlist" not in doc
    db.expire_all()
    playlist = db.get(Playlist, mix)
    assert playlist is not None and (playlist.name, playlist.description) == ("New name", "New words")
    s.ok("updatePlaylist", {"playlistId": str(mix), "comment": ""})  # sent empty: cleared
    db.expire_all()
    assert db.get(Playlist, mix).description == ""  # type: ignore[union-attr]
    # indexes into the list getPlaylist returns, read before the change; then songs are appended
    s.ok(
        "updatePlaylist",
        {"playlistId": str(mix), "songIndexToRemove": [3, 1, 3], "songIdToAdd": str(lib.virtual)},
    )
    assert _titles(db, mix) == ["Alpha", "Charlie", "Charlie (part)"]
    assert s.error("updatePlaylist", {"playlistId": str(mix), "songIndexToRemove": 3}) == (
        10, "Parameter songIndexToRemove is out of range.")  # fmt: skip
    assert s.error("updatePlaylist", {"playlistId": str(mix), "songIndexToRemove": -1})[0] == 10
    assert s.error("updatePlaylist", {"playlistId": str(mix), "songIndexToRemove": "first"})[0] == 10
    assert _titles(db, mix) == ["Alpha", "Charlie", "Charlie (part)"]
    # public: true → everyone signed in; false → private, unless shared with chosen people
    s.ok("updatePlaylist", {"playlistId": str(mix), "public": True})
    db.expire_all()
    assert db.get(Playlist, mix).visibility == "authenticated"  # type: ignore[union-attr]
    s.ok("updatePlaylist", {"playlistId": str(mix), "public": False})
    db.expire_all()
    assert db.get(Playlist, mix).visibility == "private"  # type: ignore[union-attr]
    db.execute(update(Playlist).where(Playlist.id == mix).values(visibility="shared"))
    db.commit()
    s.ok("updatePlaylist", {"playlistId": str(mix), "public": False})
    db.expire_all()
    assert db.get(Playlist, mix).visibility == "shared"  # type: ignore[union-attr]
    assert s.error("updatePlaylist", {"name": "x"}) == (10, "Required parameter is missing: playlistId")
    assert s.error("updatePlaylist", {"playlistId": str(uuid.uuid4()), "name": "x"})[0] == 70
    assert s.error("updatePlaylist", {"playlistId": str(mix), "public": "sometimes"})[0] == 10


def test_indexes_count_only_visible_songs(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    clean = make_account(db, "clean", restrictions_={"hide_explicit": True})
    mix = _playlist(db, clean, "Mix", [])
    owner = db.get(Playlist, mix)
    assert owner is not None
    # the explicit song got in before the restriction (added through the service, which doesn't apply it)
    playlists.add_tracks(db, owner, _user(db, clean),
                         track_ids=[lib.tracks["Alpha"], lib.tracks["Bravo"], lib.tracks["Charlie"]])  # fmt: skip
    db.commit()
    s = Subsonic(client, clean)
    assert [e["title"] for e in s.ok("getPlaylist", {"id": str(mix)})["playlist"]["entry"]] == [
        "Alpha",
        "Charlie",
    ]
    s.ok("updatePlaylist", {"playlistId": str(mix), "songIndexToRemove": 1})  # "Charlie" in what the app sees
    assert _titles(db, mix) == ["Alpha", "Bravo"]


def test_who_may_change_a_playlist(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    owner, helper, viewer, stranger = (make_account(db, n) for n in ("owner", "helper", "viewer", "stranger"))
    alpha, charlie = lib.tracks["Alpha"], lib.tracks["Charlie"]
    mix = _playlist(db, owner, "Mix", [alpha, charlie], visibility="shared")
    playlist = db.get(Playlist, mix)
    assert playlist is not None
    playlists.set_member(db, playlist, _user(db, owner), helper.user_id, role="collaborator")
    playlists.set_member(db, playlist, _user(db, owner), viewer.user_id, role="viewer")
    db.commit()
    h = Subsonic(client, helper)
    # a collaborator adds songs and removes the ones they added, but not others' (without can_remove)
    assert h.ok("getPlaylists")["playlists"]["playlist"][0]["readonly"] is False
    h.ok("updatePlaylist", {"playlistId": str(mix), "songIdToAdd": str(lib.virtual)})
    assert _titles(db, mix) == ["Alpha", "Charlie", "Charlie (part)"]
    h.ok("updatePlaylist", {"playlistId": str(mix), "songIndexToRemove": 2})
    assert h.error("updatePlaylist", {"playlistId": str(mix), "songIndexToRemove": 0})[0] == 50
    assert h.error("updatePlaylist", {"playlistId": str(mix), "name": "Mine now"})[0] == 50
    assert (
        h.error("createPlaylist", {"playlistId": str(mix), "songId": str(alpha)})[0] == 50
    )  # replace: remove any
    assert h.error("deletePlaylist", {"id": str(mix)})[0] == 50
    # a viewer reads only; a stranger doesn't see it at all
    v = Subsonic(client, viewer)
    assert v.ok("getPlaylist", {"id": str(mix)})["playlist"]["readonly"] is True
    assert v.error("updatePlaylist", {"playlistId": str(mix), "songIdToAdd": str(alpha)})[0] == 50
    assert v.error("updatePlaylist", {"playlistId": str(mix), "public": True})[0] == 50
    x = Subsonic(client, stranger)
    assert x.error("updatePlaylist", {"playlistId": str(mix), "name": "x"})[0] == 70
    assert x.error("deletePlaylist", {"id": str(mix)})[0] == 70
    assert _titles(db, mix) == ["Alpha", "Charlie"]
    # smart, source-managed and snapshot playlists are read-only (details still change where the website allows)
    o = Subsonic(client, owner)
    for kind in ("smart", "source_managed", "snapshot"):
        fixed = _playlist(db, owner, kind, [alpha])
        db.execute(update(Playlist).where(Playlist.id == fixed).values(kind=kind))
        db.commit()
        assert o.ok("getPlaylist", {"id": str(fixed)})["playlist"]["readonly"] is True
        assert o.error("updatePlaylist", {"playlistId": str(fixed), "songIdToAdd": str(charlie)})[0] == 50, (
            kind
        )
        assert o.error("updatePlaylist", {"playlistId": str(fixed), "songIndexToRemove": 0})[0] == 50, kind
        assert o.error("createPlaylist", {"playlistId": str(fixed), "songId": str(charlie)})[0] == 50, kind
        assert _titles(db, fixed) == ["Alpha"]
    source_managed = db.scalar(select(Playlist.id).where(Playlist.name == "source_managed"))
    o.ok("updatePlaylist", {"playlistId": str(source_managed), "public": True})  # sharing: allowed
    assert o.error("updatePlaylist", {"playlistId": str(source_managed), "name": "x"})[0] == 50
    snapshot = db.scalar(select(Playlist.id).where(Playlist.name == "snapshot"))
    assert o.error("updatePlaylist", {"playlistId": str(snapshot), "songIdToAdd": str(charlie)}) == (
        50, "This playlist is a snapshot: its songs can't be changed.")  # fmt: skip


def test_delete_playlist(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    gone = _playlist(db, fan, "Gone", [lib.tracks["Alpha"]])
    s = Subsonic(client, fan)
    s.ok("deletePlaylist", {"id": str(gone)})
    db.expire_all()
    assert db.get(Playlist, gone) is None
    assert s.error("deletePlaylist", {"id": str(gone)}) == (70, "Playlist not found.")
    xml_gone = _playlist(db, fan, "Gone too", [])
    root = s.xml("deletePlaylist", {"id": str(xml_gone)})
    assert root.get("status") == "ok" and list(root) == []
    assert s.error("deletePlaylist") == (10, "Required parameter is missing: id")
    source = _playlist(db, fan, "Synced", [])
    db.execute(update(Playlist).where(Playlist.id == source).values(kind="source_managed"))
    db.commit()
    assert s.error("deletePlaylist", {"id": str(source)})[0] == 50


def test_demo_guests_cannot_make_playlists_public(subsonic_library: Library, db: Session) -> None:
    """Demo guests can't sign in on /rest at all (the foundation's rule); the playlist service's own refusal still
    holds underneath and maps to 50."""
    from sonara.api.subsonic import playlists as handlers

    guest = make_account(db, "guest-1")
    mix = _playlist(db, guest, "Mix", [])
    db.execute(update(User).where(User.id == guest.user_id).values(kind=demo.GUEST_KIND))
    db.commit()
    with get_sessionmaker()() as session:
        user = session.get(User, guest.user_id)
        assert user is not None
        ctx = make_ctx(session, user, {"playlistId": str(mix), "public": True})
        with pytest.raises(SonaraError) as err:
            handlers.update_playlist(ctx)
        assert from_sonara(err.value).code == 50
        session.rollback()
