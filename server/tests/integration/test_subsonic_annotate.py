"""Phase 39 (Subsonic apps), B3: ``star``, ``unstar``, ``setRating``, ``scrobble``, ``reportPlayback`` and
``getNowPlaying`` — in JSON and XML, with permissions, restrictions (hidden songs answer 70 and never show), plays
counted once whether an app scrobbles, reports playback or both, history switched off, and now playing privacy."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import (
    Device,
    Favorite,
    ListeningEvent,
    PublicProfile,
    Role,
    Track,
    User,
    UserRating,
    UserTrackStatistics,
)
from sonara.services import connect
from sonara.services.subsonic import nowplaying
from tests.integration.subsonic_helpers import (
    Account,
    Library,
    Subsonic,
    find,
    find_all,
    make_account,
)

pytestmark = pytest.mark.integration


# --- helpers ------------------------------------------------------------------------------------------------------


def _without_stream(db: Session, account: Account) -> None:
    """Give the account a role with ``subsonic.use`` and ``library.view`` only (no ``library.stream``)."""
    from sonara.models import Permission

    role = db.scalar(select(Role).where(Role.code == "browse_only"))
    if role is None:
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


def _favorites(db: Session, account: Account) -> set[tuple[str, uuid.UUID]]:
    db.expire_all()
    rows = db.execute(
        select(Favorite.entity_type, Favorite.entity_id).where(Favorite.user_id == account.user_id)
    )
    return {(t, i) for t, i in rows}


def _plays(db: Session, account: Account, track_id: uuid.UUID) -> int:
    db.expire_all()
    stats = db.get(UserTrackStatistics, (account.user_id, track_id))
    return stats.play_count if stats is not None else 0


def _events(db: Session, account: Account) -> list[ListeningEvent]:
    db.expire_all()
    return list(
        db.scalars(
            select(ListeningEvent)
            .where(ListeningEvent.user_id == account.user_id)
            .order_by(ListeningEvent.started_at)
        )
    )


def _age(db: Session, account: Account, seconds: float, client: str = "pytest") -> None:
    """As if ``seconds`` had passed: the app's now-playing session and the person's recorded plays move that far
    into the past."""
    key = nowplaying.session_key(account.user_id, client)
    session = nowplaying.Session.load(get_redis().get(key))
    assert session is not None
    shift = int(seconds * 1000)
    session.updated_ms -= shift
    session.started_ms -= shift
    get_redis().set(key, session.dump(), keepttl=True)
    back = timedelta(milliseconds=shift)
    db.execute(
        update(ListeningEvent)
        .where(ListeningEvent.user_id == account.user_id)
        .values(started_at=ListeningEvent.started_at - back, ended_at=ListeningEvent.ended_at - back)
    )
    db.commit()


def _session(account: Account, client: str = "pytest") -> nowplaying.Session | None:
    return nowplaying.Session.load(get_redis().get(nowplaying.session_key(account.user_id, client)))


def _duration(db: Session, track_id: uuid.UUID) -> int:
    track = db.get(Track, track_id)
    assert track is not None and track.duration_ms
    return track.duration_ms


def _report(s: Subsonic, track_id: uuid.UUID, state: str, position: int = 0, **extra: str | bool) -> None:
    s.ok("reportPlayback", {"mediaId": str(track_id), "mediaType": "song", "positionMs": position,
                            "state": state, **extra})  # fmt: skip


# --- star, unstar, setRating --------------------------------------------------------------------------------------


def test_star_and_unstar_songs_albums_and_artists(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    alpha, first, artist_b = lib.tracks["Alpha"], lib.albums["First"], lib.artists["Artist B"]
    # ``id`` takes songs, albums (folders) and artists; albumId and artistId; JSON and XML answer an empty ok
    doc, root = s.both("star", {"id": [str(alpha), str(first)], "artistId": str(artist_b)})
    assert set(doc) == {"status", "version", "type", "serverVersion", "openSubsonic"} and list(root) == []
    assert _favorites(db, fan) == {("track", alpha), ("album", first), ("artist", artist_b)}
    s.ok("star", {"albumId": str(lib.albums["Second"]), "id": str(lib.virtual)}, form=True)  # formPost
    assert ("album", lib.albums["Second"]) in _favorites(db, fan) and ("track", lib.virtual) in _favorites(
        db, fan
    )
    s.ok("unstar", {"id": [str(alpha), str(artist_b)], "albumId": str(first)})
    assert _favorites(db, fan) == {("album", lib.albums["Second"]), ("track", lib.virtual)}
    s.ok("unstar", {"id": str(alpha)})  # already not starred: still ok
    # nothing given → 10; unknown or malformed → 70, and nothing changes
    assert s.error("star")[0] == 10
    assert s.error("star", {"id": str(uuid.uuid4())}) == (70, "Song, album or artist not found.")
    assert s.error("star", {"id": [str(alpha), "nope"]})[0] == 70
    assert s.error("star", {"albumId": str(alpha)}) == (70, "Album not found.")
    assert s.error("star", {"artistId": str(first)}) == (70, "Artist not found.")
    assert ("track", alpha) not in _favorites(db, fan)


def test_star_and_rating_respect_restrictions_and_permissions(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    clean = Subsonic(client, make_account(db, "clean", restrictions_={"hide_explicit": True}))
    bravo = str(lib.tracks["Bravo"])
    assert clean.error("star", {"id": bravo})[0] == 70  # hidden explicit song: like an unknown id
    assert clean.error("setRating", {"id": bravo, "rating": 4}) == (70, "Song not found.")
    main_only = make_account(db, "main", restrictions_={"library_root_ids": [str(lib.roots["Main"].id)]})
    limited = Subsonic(client, main_only)
    assert limited.error("star", {"id": str(lib.tracks["Delta"])})[0] == 70  # another library folder
    assert limited.error("star", {"albumId": str(lib.albums["Third"])})[0] == 70
    assert limited.error("star", {"artistId": str(lib.artists["Artist C"])})[0] == 70
    # an unavailable song can't be starred either
    db.execute(update(Track).where(Track.id == lib.tracks["Alpha"]).values(available=False))
    db.commit()
    assert limited.error("star", {"id": str(lib.tracks["Alpha"])})[0] == 70
    db.execute(update(Track).where(Track.id == lib.tracks["Alpha"]).values(available=True))
    db.commit()
    # library.stream is needed (like /me/favorites and /me/ratings)
    browser = make_account(db, "browser")
    _without_stream(db, browser)
    b = Subsonic(client, browser)
    for name, params in (("star", {"id": bravo}), ("unstar", {"id": bravo}),
                         ("setRating", {"id": bravo, "rating": 3})):  # fmt: skip
        assert b.error(name, params)[0] == 50, name


def test_set_rating(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    alpha = lib.tracks["Alpha"]

    def rating() -> int | None:
        db.expire_all()
        row = db.get(UserRating, (fan.user_id, alpha))
        return row.rating if row is not None else None

    s.both("setRating", {"id": str(alpha), "rating": 4})
    assert rating() == 4
    s.ok("setRating", {"id": str(alpha), "rating": 5})
    assert rating() == 5
    s.ok("setRating", {"id": str(alpha), "rating": 0})  # 0 removes the rating
    assert rating() is None
    assert s.error("setRating", {"id": str(alpha), "rating": 6})[0] == 10
    assert s.error("setRating", {"id": str(alpha), "rating": -1})[0] == 10
    assert s.error("setRating", {"id": str(alpha), "rating": "high"})[0] == 10
    assert s.error("setRating", {"id": str(alpha)}) == (10, "Required parameter is missing: rating")
    assert s.error("setRating", {"rating": 3}) == (10, "Required parameter is missing: id")
    # Sonara rates songs only
    assert s.error("setRating", {"id": str(lib.albums["First"]), "rating": 3}) == (
        0,
        "Sonara rates songs only.",
    )
    assert s.error("setRating", {"id": str(lib.artists["Artist A"]), "rating": 3})[0] == 0
    assert s.error("setRating", {"id": str(uuid.uuid4()), "rating": 3}) == (70, "Song not found.")


# --- scrobble -----------------------------------------------------------------------------------------------------


def test_scrobble_counts_a_play_once(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan, client_name="DSub")
    alpha, charlie = lib.tracks["Alpha"], lib.tracks["Charlie"]
    when = int((utcnow() - timedelta(minutes=10)).timestamp() * 1000)
    s.both("scrobble", {"id": str(alpha), "time": when})  # JSON then XML: the retry counts once
    assert _plays(db, fan, alpha) == 1
    events = _events(db, fan)
    assert len(events) == 1
    event = events[0]
    assert event.counted and event.completed and event.device_label == "DSub"
    assert event.played_ms == _duration(db, alpha)
    assert abs(event.started_at.timestamp() * 1000 - when) < 2
    assert event.client_event_id.startswith("sub:")
    # several ids with their times; a later play of the same song counts again
    later = int((utcnow() - timedelta(minutes=5)).timestamp() * 1000)
    s.ok("scrobble", {"id": [str(alpha), str(charlie)], "time": [later, later + 4000]}, form=True)
    assert _plays(db, fan, alpha) == 2 and _plays(db, fan, charlie) == 1
    # no time: the play ended now; a time that is "now" (apps that send when they scrobble) still counts
    s.ok("scrobble", {"id": str(lib.tracks["Delta"])})
    assert _plays(db, fan, lib.tracks["Delta"]) == 1
    s.ok("scrobble", {"id": str(lib.tracks["Bravo"]), "time": int(utcnow().timestamp() * 1000)})
    assert _plays(db, fan, lib.tracks["Bravo"]) == 1
    # an app that was offline for long: the play keeps its date (Phase 43), and it's known which client told it
    old = int((utcnow() - timedelta(days=90)).timestamp() * 1000)
    s.ok("scrobble", {"id": str(lib.virtual), "time": old})
    assert _plays(db, fan, lib.virtual) == 1
    oldest = _events(db, fan)[0]
    assert oldest.track_id == lib.virtual and abs(oldest.started_at.timestamp() * 1000 - old) < 2
    assert oldest.client == "subsonic:DSub"
    # a time from before there were apps is no date: the play counts as one that ended now
    s.ok("scrobble", {"id": str(lib.virtual), "time": 1000})
    assert _plays(db, fan, lib.virtual) == 2
    assert _events(db, fan)[-1].started_at > utcnow() - timedelta(minutes=1)
    # wrong parameters
    assert s.error("scrobble") == (10, "Required parameter is missing: id")
    assert s.error("scrobble", {"id": [str(alpha), str(charlie)], "time": when})[0] == 10
    assert s.error("scrobble", {"id": str(alpha), "time": "yesterday"})[0] == 10
    assert s.error("scrobble", {"id": str(alpha), "submission": "maybe"})[0] == 10
    assert s.error("scrobble", {"id": str(uuid.uuid4())}) == (70, "Song not found.")


def test_scrobble_with_history_off_records_nothing(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    quiet = make_account(db, "quiet")
    db.execute(update(User).where(User.id == quiet.user_id).values(history_enabled=False))
    db.commit()
    s = Subsonic(client, quiet)
    s.both("scrobble", {"id": str(lib.tracks["Alpha"])})
    _report(s, lib.tracks["Charlie"], "starting")
    _report(s, lib.tracks["Charlie"], "playing")
    _age(db, quiet, 5)
    _report(s, lib.tracks["Charlie"], "stopped", 3000)
    assert _events(db, quiet) == [] and _plays(db, quiet, lib.tracks["Alpha"]) == 0


def test_scrobble_restrictions_and_permission(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    clean = make_account(db, "clean", restrictions_={"hide_explicit": True})
    s = Subsonic(client, clean)
    assert s.error("scrobble", {"id": str(lib.tracks["Bravo"])}) == (70, "Song not found.")
    assert s.error("scrobble", {"id": str(lib.tracks["Bravo"]), "submission": False})[0] == 70
    assert s.error("reportPlayback", {"mediaId": str(lib.tracks["Bravo"]), "mediaType": "song",
                                      "positionMs": 0, "state": "playing"})[0] == 70  # fmt: skip
    assert _events(db, clean) == []
    # a batch (plays kept offline) skips what can't be used: the hidden song and an unknown id, not the rest
    s.ok("scrobble", {"id": [str(lib.tracks["Alpha"]), str(lib.tracks["Bravo"]), str(uuid.uuid4()), "nope"]})
    assert len(_events(db, clean)) == 1
    browser = make_account(db, "browser")
    _without_stream(db, browser)
    b = Subsonic(client, browser)
    assert b.error("scrobble", {"id": str(lib.tracks["Alpha"])})[0] == 50
    assert b.error("reportPlayback", {"mediaId": str(lib.tracks["Alpha"]), "mediaType": "song",
                                      "positionMs": 0, "state": "playing"})[0] == 50  # fmt: skip
    assert b.error("getNowPlaying")[0] == 50


# --- reportPlayback -----------------------------------------------------------------------------------------------


def test_report_playback_measures_playing_time(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan, client_name="Symfonium")
    alpha = lib.tracks["Alpha"]
    duration = _duration(db, alpha)
    _report(s, alpha, "starting")
    session = _session(fan, "Symfonium")
    assert session is not None and session.state == "starting" and session.played_ms == 0
    _age(db, fan, 20, "Symfonium")  # buffering doesn't count
    _report(s, alpha, "playing")
    _age(db, fan, 1, "Symfonium")
    _report(s, alpha, "paused", 1000)
    _age(db, fan, 100, "Symfonium")  # paused time doesn't count
    _report(s, alpha, "playing", 1000)
    session = _session(fan, "Symfonium")
    assert session is not None and 1000 <= session.played_ms < 1500
    _age(db, fan, duration / 1000, "Symfonium")
    assert _events(db, fan) == []  # nothing before stopped
    _report(s, alpha, "stopped", duration)
    assert _session(fan, "Symfonium") is None
    events = _events(db, fan)
    assert len(events) == 1 and events[0].counted and events[0].completed
    assert events[0].device_label == "Symfonium" and events[0].client_event_id.startswith("rp:")
    assert _plays(db, fan, alpha) == 1
    _report(s, alpha, "stopped", duration)  # a repeated stop changes nothing
    assert len(_events(db, fan)) == 1


def test_report_playback_track_changes_skips_and_repeats(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    alpha, charlie = lib.tracks["Alpha"], lib.tracks["Charlie"]
    duration = _duration(db, alpha)
    # starting twice without playing records nothing
    _report(s, alpha, "starting")
    _report(s, alpha, "starting")
    assert _events(db, fan) == []
    # a short listen, then another song: the first is recorded as a skip, not a play
    _report(s, alpha, "playing")
    _age(db, fan, 0.5)
    _report(s, charlie, "starting")
    events = _events(db, fan)
    assert len(events) == 1 and not events[0].counted and events[0].skipped and events[0].track_id == alpha
    # the second song plays through; a report about it without "starting" first works too
    _report(s, charlie, "playing")
    _age(db, fan, duration / 1000 + 0.5)
    # repeat one: "starting" the same song again ends its play and begins another
    _report(s, charlie, "starting")
    assert _plays(db, fan, charlie) == 1
    _report(s, charlie, "playing")
    _age(db, fan, duration / 1000 + 0.5)
    _report(s, alpha, "playing")  # another song without "starting": the previous one ends
    assert _plays(db, fan, charlie) == 2
    # ignoreScrobble: now playing only, nothing recorded
    _age(db, fan, duration / 1000 + 0.5)
    _report(s, alpha, "stopped", duration, ignoreScrobble=True)
    assert _plays(db, fan, alpha) == 0
    _report(s, alpha, "playing", 0, ignoreScrobble=True)
    _age(db, fan, duration / 1000 + 0.5)
    _report(s, charlie, "starting")
    assert _plays(db, fan, alpha) == 0


def test_report_playback_parameters(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    s = Subsonic(client, make_account(db, "fan"))
    base = {"mediaId": str(lib.tracks["Alpha"]), "mediaType": "song", "positionMs": 0, "state": "playing"}
    s.both("reportPlayback", base)
    s.ok("reportPlayback", {**base, "playbackRate": "1.5"}, form=True)
    for name in ("mediaId", "mediaType", "positionMs", "state"):
        params = {k: v for k, v in base.items() if k != name}
        assert s.error("reportPlayback", params) == (10, f"Required parameter is missing: {name}")
    assert s.error("reportPlayback", {**base, "mediaType": "podcast"}) == (0, "Sonara doesn't have podcasts.")
    assert s.error("reportPlayback", {**base, "mediaType": "video"})[0] == 10
    assert s.error("reportPlayback", {**base, "state": "rewinding"})[0] == 10
    assert s.error("reportPlayback", {**base, "positionMs": "soon"})[0] == 10
    for rate in ("fast", "0", "-1", "nan", "100"):
        assert s.error("reportPlayback", {**base, "playbackRate": rate})[0] == 10, rate
    assert s.error("reportPlayback", {**base, "ignoreScrobble": "perhaps"})[0] == 10
    assert s.error("reportPlayback", {**base, "mediaId": str(uuid.uuid4())}) == (70, "Song not found.")


def test_an_app_that_reports_and_scrobbles_counts_once(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    alpha, charlie = lib.tracks["Alpha"], lib.tracks["Charlie"]
    duration = _duration(db, alpha)
    # report first, then a scrobble with the start time (the device's clock a few seconds behind the server's)
    _report(s, alpha, "starting")
    _report(s, alpha, "playing")
    _age(db, fan, duration / 1000)
    started = _session(fan)
    assert started is not None
    _report(s, alpha, "stopped", duration)
    s.ok("scrobble", {"id": str(alpha), "time": started.started_ms - 2500})
    s.ok("scrobble", {"id": str(alpha)})  # and without a time
    assert _plays(db, fan, alpha) == 1
    # scrobble first (at half the song, as Last.fm-minded apps do), then the report ends
    _report(s, charlie, "starting")
    _report(s, charlie, "playing")
    _age(db, fan, duration / 2000)
    s.ok("scrobble", {"id": str(charlie)})
    _age(db, fan, duration / 2000 + 0.5)
    _report(s, charlie, "stopped", duration)
    assert _plays(db, fan, charlie) == 1
    assert sum(1 for e in _events(db, fan) if e.counted) == 2


# --- getNowPlaying ------------------------------------------------------------------------------------------------


def _entries(doc: dict[str, object]) -> list[dict[str, object]]:
    now_playing = doc["nowPlaying"]
    assert isinstance(now_playing, dict)
    entries = now_playing["entry"]
    assert isinstance(entries, list)
    return entries


def test_now_playing_shows_my_apps_and_players(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan, client_name="Feishin")
    doc, root = s.both("getNowPlaying")
    assert doc["nowPlaying"] == {"entry": []} and find(root, "nowPlaying") is not None
    # a playback report: Child + username, minutesAgo, playerId, playerName, state, positionMs, playbackRate
    _report(s, lib.tracks["Alpha"], "paused", 1000, playbackRate="1.25")  # paused: the same in JSON and XML
    # another app announcing a song with scrobble submission=false
    Subsonic(client, fan, client_name="DSub").ok("scrobble", {"id": str(lib.tracks["Charlie"]),
                                                             "submission": False})  # fmt: skip
    # Sonara's own player (the Connect state of one of the person's devices)
    device = Device(user_id=fan.user_id, name="Kitchen speaker", device_type="speaker")
    db.add(device)
    db.commit()
    connect.save_state(fan.user_id, device.id, {"track_id": str(lib.tracks["Delta"]), "position_ms": 500,
                                                "duration_ms": 3000, "playing": False})  # fmt: skip
    doc, root = s.both("getNowPlaying")
    entries = {e["title"]: e for e in _entries(doc)}
    assert set(entries) == {"Alpha", "Charlie", "Delta"}
    alpha = entries["Alpha"]
    assert alpha["id"] == str(lib.tracks["Alpha"]) and alpha["isDir"] is False and alpha["albumId"]
    assert (alpha["username"], alpha["playerName"], alpha["state"], alpha["playbackRate"]) == (
        "fan", "Feishin", "paused", 1.25)  # fmt: skip
    assert alpha["positionMs"] == 1000 and alpha["minutesAgo"] == 0
    assert isinstance(alpha["playerId"], int) and 0 <= alpha["playerId"] < 2**31
    charlie = entries["Charlie"]
    assert charlie["playerName"] == "DSub" and "state" not in charlie and "positionMs" not in charlie
    assert charlie["playerId"] != alpha["playerId"]
    delta = entries["Delta"]
    assert (delta["playerName"], delta["state"], delta["positionMs"], delta["playbackRate"]) == (
        "Kitchen speaker", "paused", 500, 1.0)  # fmt: skip
    xml_entries = find_all(find(root, "nowPlaying"), "entry")  # type: ignore[arg-type]
    assert sorted(e.get("title") or "" for e in xml_entries) == ["Alpha", "Charlie", "Delta"]
    # playing: the server's clock moves the position at the reported rate; minutesAgo follows the session's start
    _report(s, lib.tracks["Alpha"], "playing", 1000, playbackRate="1.25")
    _age(db, fan, 125, "Feishin")
    alpha = {e["title"]: e for e in _entries(s.ok("getNowPlaying"))}["Alpha"]
    assert alpha["state"] == "playing" and alpha["minutesAgo"] == 2
    assert alpha["positionMs"] == _duration(db, lib.tracks["Alpha"])  # 1000 + 125 s x 1.25, kept at the end
    _report(s, lib.tracks["Alpha"], "stopped", 2000)
    assert {e["title"] for e in _entries(s.ok("getNowPlaying"))} == {"Charlie", "Delta"}
    # getNowPlaying never counts a play
    assert {e.track_id for e in _events(db, fan)} == {lib.tracks["Alpha"]}
    assert _plays(db, fan, lib.tracks["Charlie"]) == 0 and _plays(db, fan, lib.tracks["Delta"]) == 0


def test_now_playing_of_other_people_follows_their_public_profile(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    me = Subsonic(client, make_account(db, "myself"))
    friend = make_account(db, "friend")
    f = Subsonic(client, friend, client_name="play:Sub")
    _report(f, lib.tracks["Alpha"], "playing", 0)

    def others() -> list[dict[str, object]]:
        return [e for e in _entries(me.ok("getNowPlaying")) if e["username"] != "myself"]

    assert others() == []  # no public profile: private
    profile = PublicProfile(
        user_id=friend.user_id, now_playing=True, hidden_artist_ids=[], hidden_playlist_ids=[]
    )
    db.add(profile)
    db.commit()
    shown = others()
    assert [e["title"] for e in shown] == ["Alpha"] and shown[0]["username"] == "friend"
    assert "playerName" not in shown[0]  # what device or app someone uses stays theirs
    assert shown[0]["state"] == "playing"
    # explicit songs stay out while the profile hides them (the default), and in when it doesn't
    _report(f, lib.tracks["Bravo"], "starting")
    assert others() == []
    db.execute(
        update(PublicProfile).where(PublicProfile.user_id == friend.user_id).values(hide_explicit=False)
    )
    db.commit()
    assert [e["title"] for e in others()] == ["Bravo"]
    # hidden artists
    db.execute(update(PublicProfile).where(PublicProfile.user_id == friend.user_id)
               .values(hidden_artist_ids=[lib.artists["Guest"]]))  # fmt: skip
    db.commit()
    assert others() == []
    # Sonara's own players follow the same rules
    device = Device(user_id=friend.user_id, name="Phone", device_type="mobile")
    db.add(device)
    db.commit()
    connect.save_state(friend.user_id, device.id, {"track_id": str(lib.tracks["Charlie"]), "playing": True,
                                                   "position_ms": 0})  # fmt: skip
    assert [(e["title"], "playerName" in e) for e in others()] == [("Charlie", False)]
    # a private listening session hides everything
    db.execute(update(PublicProfile).where(PublicProfile.user_id == friend.user_id)
               .values(private_until=utcnow() + timedelta(minutes=30)))  # fmt: skip
    db.commit()
    assert others() == []
    db.execute(
        update(PublicProfile).where(PublicProfile.user_id == friend.user_id).values(private_until=None)
    )
    db.commit()
    # what the caller can't see stays out: another library folder, or explicit songs hidden from the caller
    connect.save_state(friend.user_id, device.id, {"track_id": str(lib.tracks["Delta"]), "playing": True})
    main_only = Subsonic(client, make_account(db, "mainonly",
                                              restrictions_={"library_root_ids": [str(lib.roots["Main"].id)]}))  # fmt: skip
    assert [e for e in _entries(main_only.ok("getNowPlaying")) if e["username"] == "friend"] == []
    assert [e["title"] for e in others()] == ["Delta"]
    # a disabled account shows nothing
    db.execute(update(User).where(User.id == friend.user_id).values(is_active=False))
    db.commit()
    assert others() == []


def test_now_playing_sessions_expire(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    s.ok("scrobble", {"id": str(lib.tracks["Alpha"]), "submission": False})
    key = nowplaying.session_key(fan.user_id, "pytest")
    ttl = get_redis().ttl(key)
    duration_s = _duration(db, lib.tracks["Alpha"]) / 1000
    assert duration_s + 299 <= ttl <= duration_s + 301  # the song's duration and five minutes
    _report(s, lib.tracks["Alpha"], "paused", 0)
    assert 30 * 60 <= get_redis().ttl(key) <= 30 * 60 + duration_s + 1  # 30 minutes past the planned end
    get_redis().delete(key)  # expired
    assert _entries(s.ok("getNowPlaying")) == []
    assert get_redis().zscore(nowplaying.INDEX_KEY, key) is None  # the index forgets it
    # a now-playing scrobble after a playback report of another song ends that song's play
    _report(s, lib.tracks["Charlie"], "playing", 0)
    _age(db, fan, 10)
    s.ok("scrobble", {"id": str(lib.tracks["Alpha"]), "submission": False})
    assert _plays(db, fan, lib.tracks["Charlie"]) == 1
    session = _session(fan)
    assert session is not None and session.kind == "scrobble"
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 1


def test_playback_reports_keep_and_end_stream_leases(
    client: TestClient, subsonic_library: Library, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like Sonara's own players' reports, an app's reports keep the stream lease of what it plays alive and end it
    with the play (Phase 34 allowances)."""
    from sonara.services.storage import enforce

    calls: list[tuple[uuid.UUID, bool]] = []
    monkeypatch.setattr(enforce, "heartbeat_playback",
                        lambda db, user, track_id, *, final: calls.append((track_id, final)))  # fmt: skip
    lib = subsonic_library
    fan = make_account(db, "fan")
    s = Subsonic(client, fan)
    alpha, charlie = lib.tracks["Alpha"], lib.tracks["Charlie"]
    _report(s, alpha, "starting")
    _report(s, alpha, "playing")
    assert calls == [(alpha, False), (alpha, False)]
    calls.clear()
    _age(db, fan, 2)
    _report(s, charlie, "playing")  # another song: Alpha's play ends (recorded), Charlie's lease goes on
    assert (alpha, True) in calls and calls[-1] == (charlie, False)
    calls.clear()
    _report(s, charlie, "stopped", 0, ignoreScrobble=True)  # nothing recorded, the lease still ends
    assert calls == [(charlie, True)]
    calls.clear()
    _report(s, alpha, "stopped")  # no session: the lease of that song ends anyway
    assert calls == [(alpha, True)]
