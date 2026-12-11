"""Phase 39 (Subsonic apps), B3: the play queue (``savePlayQueue``, ``getPlayQueue`` and the ``indexBasedQueue``
pair) on Sonara's own remembered queue — the round trip with the website's ``/playback/queue`` both ways — and
bookmarks (``getBookmarks``, ``createBookmark``, ``deleteBookmark``), in JSON and XML, with restrictions and
permissions."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.models import PlaybackQueue, Role, SubsonicBookmark, Track, User
from tests.helpers import ApiClient, login
from tests.integration.subsonic_helpers import (
    ACCOUNT_PASSWORD,
    Account,
    Library,
    Subsonic,
    assert_xml_matches,
    find,
    find_all,
    make_account,
)

pytestmark = pytest.mark.integration


def _website(client: TestClient, account: Account) -> ApiClient:
    return login(client, account.username, ACCOUNT_PASSWORD)


def _version(db: Session, account: Account) -> int:
    db.expire_all()
    queue = db.get(PlaybackQueue, account.user_id)
    assert queue is not None
    return queue.version


def _without_stream(db: Session, account: Account) -> None:
    from sonara.models import Permission

    role = Role(code="browse_only", name="Browse only")
    role.permissions = list(
        db.scalars(select(Permission).where(Permission.code.in_(["subsonic.use", "library.view"])))
    )
    db.add(role)
    db.flush()
    user = db.get(User, account.user_id)
    assert user is not None
    user.roles = [role]
    db.commit()


# --- play queue ---------------------------------------------------------------------------------------------------


def test_play_queue_round_trip_with_the_website(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan, client_name="Symfonium")
    alpha, bravo, charlie = (str(lib.tracks[t]) for t in ("Alpha", "Bravo", "Charlie"))
    # nothing saved yet: ok without a playQueue
    doc, root = s.both("getPlayQueue")
    assert "playQueue" not in doc and find(root, "playQueue") is None
    # the website's shuffle and repeat stay as they are when an app saves
    web = _website(client, fan)
    r = web.patch("/api/v1/playback/queue", json={"shuffle": True, "repeat_mode": "all"})
    assert r.status_code == 200, r.text
    doc, root = s.both("savePlayQueue", {"id": [alpha, bravo, charlie], "current": bravo, "position": 1234})
    assert "playQueue" not in doc and list(root) == []
    seen = web.get("/api/v1/playback/queue").json()
    assert [t["title"] for t in seen["tracks"]] == ["Alpha", "Bravo", "Charlie"]
    assert (seen["current_index"], seen["position_ms"], seen["shuffle"], seen["repeat_mode"]) == (
        1,
        1234,
        True,
        "all",
    )
    doc, root = s.both("getPlayQueue")
    queue = doc["playQueue"]
    assert (queue["current"], queue["position"], queue["username"], queue["changedBy"]) == (bravo, 1234, "fan",
                                                                                            "Symfonium")  # fmt: skip
    assert queue["changed"].endswith("Z") and [e["id"] for e in queue["entry"]] == [alpha, bravo, charlie]
    xml_queue = find(root, "playQueue")
    assert xml_queue is not None and xml_queue.get("current") == bravo
    assert [e.get("title") for e in find_all(xml_queue, "entry")] == ["Alpha", "Bravo", "Charlie"]
    # the website saves: the app sees it, changed by "Sonara"
    r = web.put("/api/v1/playback/queue", json={"track_ids": [charlie, alpha], "current_index": 1, "position_ms": 99,
                                                 "shuffle": False, "repeat_mode": "off"})  # fmt: skip
    assert r.status_code == 200, r.text
    queue = s.ok("getPlayQueue")["playQueue"]
    assert (queue["current"], queue["position"], queue["changedBy"]) == (alpha, 99, "Sonara")
    assert [e["title"] for e in queue["entry"]] == ["Charlie", "Alpha"]
    # no ids clears the queue
    s.ok("savePlayQueue", form=True)
    assert web.get("/api/v1/playback/queue").json()["tracks"] == []
    assert "playQueue" not in s.ok("getPlayQueue")


def test_saving_the_same_songs_moves_only_the_position(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    ids = [str(lib.tracks[t]) for t in ("Alpha", "Charlie")]
    s.ok("savePlayQueue", {"id": ids, "current": ids[0], "position": 10})
    version = _version(db, fan)
    s.ok("savePlayQueue", {"id": ids, "current": ids[0], "position": 2000})  # periodic position save
    assert _version(db, fan) == version  # Sonara's players don't see a new queue
    s.ok("savePlayQueue", {"id": ids, "current": ids[1]})  # another song: position 0 (missing position)
    assert _version(db, fan) == version + 1
    queue = s.ok("getPlayQueue")["playQueue"]
    assert (queue["current"], queue["position"]) == (ids[1], 0)
    s.ok("savePlayQueue", {"id": list(reversed(ids)), "current": ids[1]})  # other order: a new queue
    assert _version(db, fan) == version + 2
    assert [e["id"] for e in s.ok("getPlayQueue")["playQueue"]["entry"]] == list(reversed(ids))


def test_save_play_queue_parameters_and_restrictions(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    clean = make_account(db, "clean", restrictions_={"hide_explicit": True})
    s = Subsonic(client, clean)
    alpha, bravo = str(lib.tracks["Alpha"]), str(lib.tracks["Bravo"])
    assert s.error("savePlayQueue", {"id": [alpha]}) == (10, "Required parameter is missing: current")
    assert s.error("savePlayQueue", {"id": [alpha], "current": str(lib.tracks["Charlie"])}) == (
        10, "Parameter current must be one of the ids.")  # fmt: skip
    assert s.error("savePlayQueue", {"id": [alpha], "current": "nope"})[0] == 10
    assert s.error("savePlayQueue", {"id": [alpha], "current": alpha, "position": "end"})[0] == 10
    # what can't be played is left out (an app's cached queue), and the current song moves to the next one kept
    unknown = str(uuid.uuid4())
    s.ok("savePlayQueue", {"id": [unknown, bravo, alpha, "nope"], "current": bravo})  # bravo is hidden
    queue = s.ok("getPlayQueue")["playQueue"]
    assert [e["id"] for e in queue["entry"]] == [alpha] and queue["current"] == alpha
    s.ok("savePlayQueue", {"id": [unknown], "current": unknown})  # nothing playable: cleared
    assert "playQueue" not in s.ok("getPlayQueue")
    db.execute(update(Track).where(Track.id == lib.tracks["Charlie"]).values(available=False))
    db.commit()
    charlie = str(lib.tracks["Charlie"])
    s.ok(
        "savePlayQueue", {"id": [alpha, charlie], "current": charlie}
    )  # unavailable: the last one kept plays
    queue = s.ok("getPlayQueue")["playQueue"]
    assert [e["id"] for e in queue["entry"]] == [alpha] and queue["current"] == alpha
    # longer than Sonara's queue: 2000 songs around the current one
    long = [alpha] * 2500
    s.ok("savePlayQueueByIndex", {"id": long, "currentIndex": 2400}, form=True)
    queue = s.ok("getPlayQueueByIndex")["playQueueByIndex"]
    assert len(queue["entry"]) == 2000 and queue["currentIndex"] == 1900
    # permission: library.stream, like /playback/queue
    browser = make_account(db, "browser")
    _without_stream(db, browser)
    b = Subsonic(client, browser)
    for name, params in (("savePlayQueue", {}), ("getPlayQueue", {}), ("savePlayQueueByIndex", {}),
                         ("getPlayQueueByIndex", {}), ("getBookmarks", {}),
                         ("createBookmark", {"id": alpha, "position": 1}),
                         ("deleteBookmark", {"id": alpha})):  # fmt: skip
        assert b.error(name, params)[0] == 50, name


def test_play_queue_by_index(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan, client_name="Supersonic")
    alpha, charlie = str(lib.tracks["Alpha"]), str(lib.tracks["Charlie"])
    doc, root = s.both("getPlayQueueByIndex")
    assert "playQueueByIndex" not in doc and list(root) == []
    # repeats are fine: the index says which one plays
    s.both("savePlayQueueByIndex", {"id": [alpha, charlie, alpha], "currentIndex": 2, "position": 777})
    doc, root = s.both("getPlayQueueByIndex")
    queue = doc["playQueueByIndex"]
    assert (queue["currentIndex"], queue["position"], queue["changedBy"], queue["username"]) == (
        2, 777, "Supersonic", "fan")  # fmt: skip
    assert [e["id"] for e in queue["entry"]] == [alpha, charlie, alpha]
    assert_xml_matches(queue, find(root, "playQueueByIndex"), "playQueueByIndex")  # type: ignore[arg-type]
    web = _website(client, fan).get("/api/v1/playback/queue").json()
    assert ([t["id"] for t in web["tracks"]], web["current_index"]) == ([alpha, charlie, alpha], 2)
    # the other shape of the same queue: current is the song at that index
    assert s.ok("getPlayQueue")["playQueue"]["current"] == alpha
    # ranges: 0 to length - 1; required with ids; not allowed without
    for bad in (3, -1):
        assert s.error("savePlayQueueByIndex", {"id": [alpha, charlie], "currentIndex": bad}) == (
            10, "Parameter currentIndex is out of range.")  # fmt: skip
    assert s.error("savePlayQueueByIndex", {"id": [alpha]}) == (
        10,
        "Required parameter is missing: currentIndex",
    )
    assert s.error("savePlayQueueByIndex", {"currentIndex": 0})[0] == 10
    assert s.error("savePlayQueueByIndex", {"id": [alpha], "currentIndex": "first"})[0] == 10
    s.ok("savePlayQueueByIndex", {"id": [alpha, "nope", charlie], "currentIndex": 1})  # "nope" is left out
    queue = s.ok("getPlayQueueByIndex")["playQueueByIndex"]
    assert ([e["id"] for e in queue["entry"]], queue["currentIndex"]) == ([alpha, charlie], 1)
    # no parameters: cleared
    s.ok("savePlayQueueByIndex")
    assert "playQueueByIndex" not in s.ok("getPlayQueueByIndex")


def test_a_queue_hides_what_the_person_may_not_see(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    alpha, delta = str(lib.tracks["Alpha"]), str(lib.tracks["Delta"])
    s.ok("savePlayQueue", {"id": [alpha, delta], "current": alpha})
    # later limited to the Main folder (an administrator's change): Delta drops out of what the app sees
    db.execute(update(User).where(User.id == fan.user_id)
               .values(restrictions={"library_root_ids": [str(lib.roots["Main"].id)]}))  # fmt: skip
    db.commit()
    queue = s.ok("getPlayQueue")["playQueue"]
    assert [e["title"] for e in queue["entry"]] == ["Alpha"] and queue["current"] == alpha


# --- bookmarks ----------------------------------------------------------------------------------------------------


def test_bookmarks(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    alpha, charlie = str(lib.tracks["Alpha"]), str(lib.tracks["Charlie"])
    doc, root = s.both("getBookmarks")
    assert doc["bookmarks"] == {"bookmark": []} and find(root, "bookmarks") is not None
    s.both("createBookmark", {"id": alpha, "position": 1500, "comment": "Chorus"})
    s.ok("createBookmark", {"id": charlie, "position": 42}, form=True)
    s.ok("createBookmark", {"id": alpha, "position": 2500, "comment": "Bridge"})  # one per song: replaced
    doc, root = s.both("getBookmarks")
    marks = doc["bookmarks"]["bookmark"]
    assert [m["entry"]["title"] for m in marks] == ["Alpha", "Charlie"]  # latest change first
    by_title = {m["entry"]["title"]: m for m in marks}
    a = by_title["Alpha"]
    assert (a["position"], a["comment"], a["username"]) == (2500, "Bridge", "fan")
    assert (
        a["entry"]["bookmarkPosition"] == 2500 and a["created"].endswith("Z") and a["changed"].endswith("Z")
    )
    assert by_title["Charlie"]["comment"] == ""
    xml_marks = find_all(find(root, "bookmarks"), "bookmark")  # type: ignore[arg-type]
    assert sorted(m.get("position") or "" for m in xml_marks) == ["2500", "42"]
    assert all(find(m, "entry") is not None for m in xml_marks)
    db.expire_all()
    assert (
        db.scalar(
            select(SubsonicBookmark.position_ms).where(SubsonicBookmark.track_id == lib.tracks["Alpha"])
        )
        == 2500
    )
    s.both("deleteBookmark", {"id": alpha})
    assert [m["entry"]["title"] for m in s.ok("getBookmarks")["bookmarks"]["bookmark"]] == ["Charlie"]
    s.ok("deleteBookmark", {"id": alpha})  # already gone: ok
    # wrong parameters
    assert s.error("createBookmark", {"id": alpha}) == (10, "Required parameter is missing: position")
    assert s.error("createBookmark", {"position": 5}) == (10, "Required parameter is missing: id")
    assert s.error("createBookmark", {"id": alpha, "position": "middle"})[0] == 10
    assert s.error("createBookmark", {"id": alpha, "position": 1, "comment": "x" * 501})[0] == 10
    assert s.error("createBookmark", {"id": str(uuid.uuid4()), "position": 1}) == (70, "Song not found.")
    assert s.error("deleteBookmark") == (10, "Required parameter is missing: id")
    assert s.error("deleteBookmark", {"id": "nope"})[0] == 70


def test_bookmarks_follow_restrictions(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    s.ok("createBookmark", {"id": str(lib.tracks["Bravo"]), "position": 10})
    s.ok("createBookmark", {"id": str(lib.tracks["Alpha"]), "position": 20})
    db.execute(update(User).where(User.id == fan.user_id).values(restrictions={"hide_explicit": True}))
    db.commit()
    assert [m["entry"]["title"] for m in s.ok("getBookmarks")["bookmarks"]["bookmark"]] == ["Alpha"]
    assert s.error("createBookmark", {"id": str(lib.tracks["Bravo"]), "position": 30})[0] == 70
    assert s.error("deleteBookmark", {"id": str(lib.tracks["Bravo"])})[0] == 70
    db.execute(update(Track).where(Track.id == lib.tracks["Alpha"]).values(available=False))
    db.commit()
    assert s.ok("getBookmarks")["bookmarks"]["bookmark"] == []  # unavailable songs aren't listed
