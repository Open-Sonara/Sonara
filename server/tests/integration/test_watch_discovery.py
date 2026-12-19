"""Sonara Watch (Phase 37, WD) with a database: the smart-playlist rule fields Watch adds (release dates with their
precision and the person's own day, follows, monitoring, monitored songs), Release Radar (what goes in, what stays
beside it, its settings, personalization, privacy between two people), refresh periods and the ``watch.radar``
pass, generated playlists (on, off, kept, deleted, found again), one copy per recording, and the Radar archive with
its retention."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.models import (
    Album,
    Artist,
    Composition,
    FollowedArtist,
    MonitoringTarget,
    Playlist,
    PlaylistEntry,
    RecommendationHide,
    RecommendationOffer,
    RecordingRelationship,
    ReleaseEdition,
    ReleaseGroup,
    SmartPlaylist,
    Track,
    TrackArtist,
    User,
    UserPreferences,
    UserTrackStatistics,
)
from sonara.services.discovery import rules as rule_engine
from sonara.services.discovery import smart
from sonara.services.watch import clock, generated, preferences, radar
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
TODAY = NOW.date()


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> datetime:
    monkeypatch.setattr(clock, "now", lambda: NOW)
    return NOW


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str = "user") -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _artist(db: Session, name: str, mbid: uuid.UUID | None = None) -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=mbid)
    db.add(artist)
    db.flush()
    return artist


def _album(db: Session, title: str, artist: Artist, **kw: Any) -> Album:
    album = Album(title=title, title_normalized=title.lower(), album_artist_id=artist.id, **kw)
    db.add(album)
    db.flush()
    return album


def _track(db: Session, title: str, artist: Artist, *, released: date | None = None, year: int | None = None,
           album: Album | None = None, **kw: Any) -> Track:  # fmt: skip
    if album is None and (released is not None or year is not None):
        album = _album(db, f"{title} (release)", artist, release_date=released,
                       release_year=year if year is not None else (released.year if released else None))  # fmt: skip
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None, available=True,
                  search_text=title.lower(), **kw)  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    return track


def _follow(db: Session, user: User, artist: Artist | None = None, *, mbid: uuid.UUID | None = None,
            followed: bool = True, monitoring: str = "disabled", name: str | None = None) -> FollowedArtist:  # fmt: skip
    label = name or (artist.name if artist else "Someone")
    row = FollowedArtist(user_id=user.id, name=label, name_key=label.lower(), artist_id=artist.id if artist else None,
                         musicbrainz_artist_id=mbid, followed=followed, monitoring=monitoring)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _ids(db: Session, owner: User, rules: dict[str, Any], *, sort: str = "release_date") -> set[uuid.UUID]:
    config = smart.Config(rule_engine.validate(rules, db), sort, "desc", None, None)
    return set(smart.evaluate(db, owner.id, config, 0).track_ids)


def _rule(name: str, op: str, value: Any = None) -> dict[str, Any]:
    return {"match": "all", "rules": [generated._c(name, op, value)]}


def _radar_on(api: ApiClient, **settings: Any) -> dict[str, Any]:
    if settings:
        r = api.put(f"{API}/watch/preferences", json={"radar": {"enabled": True, **settings}})
        assert r.status_code == 200, r.text
    r = api.put(f"{API}/watch/playlists/generated/release_radar", json={"enabled": True})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _entries(db: Session, playlist_id: Any) -> list[uuid.UUID]:
    db.expire_all()
    return [t for t in db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == uuid.UUID(str(playlist_id)))
                                  .order_by(PlaylistEntry.position)) if t is not None]  # fmt: skip


# --- rule fields --------------------------------------------------------------------------------------------------


def test_release_date_windows_honour_precision_and_the_persons_day(db: Session, client: TestClient,
                                                                   frozen: datetime) -> None:  # fmt: skip
    complete_setup(client)
    owner = _user(db)
    band = _artist(db, "Band")
    recent = _track(db, "Recent", band, released=date(2026, 12, 8))
    older = _track(db, "Older", band, released=date(2026, 10, 1))
    coming = _track(db, "Coming", band, released=date(2026, 12, 20))
    this_year = _track(db, "This year", band, year=2026)
    last_year = _track(db, "Last year", band, year=2025)
    reissue = _track(db, "Reissue", band, album=_album(db, "Reissue", band, release_date=date(2026, 12, 1),
                                                       release_year=2026, original_year=1999))  # fmt: skip
    unknown = _track(db, "Unknown", band)
    tomorrow_there = _track(db, "Tomorrow", band, released=date(2026, 12, 11))
    db.commit()
    # a week: only a day inside it (a year-only date never fits a week; a reissue counts by its original year)
    assert _ids(db, owner, _rule("release_date", "in_last", 7)) == {recent.id}
    # a long window: a whole year that lies inside counts
    assert _ids(db, owner, _rule("release_date", "in_last", 800)) == {recent.id, older.id, last_year.id}
    assert _ids(db, owner, _rule("release_date", "not_in_last", 365)) == {reissue.id}
    assert _ids(db, owner, _rule("release_date", "before", "2026-01-01")) == {last_year.id, reissue.id}
    assert _ids(db, owner, _rule("release_date", "after", "2026-12-09")) == {coming.id, tomorrow_there.id}
    assert _ids(db, owner, _rule("release_date", "empty")) == {unknown.id}
    assert this_year.id not in _ids(db, owner, _rule("release_date", "in_last", 30))
    # "today" is the person's: at 12:00 UTC it's already the 11th on Kiritimati (UTC+14)
    row = db.get(UserPreferences, owner.id) or UserPreferences(user_id=owner.id)
    row.timezone = "Pacific/Kiritimati"
    db.add(row)
    db.commit()
    assert _ids(db, owner, _rule("release_date", "in_last", 7)) == {recent.id, tomorrow_there.id}
    # sorting by release date: newest day first
    config = smart.Config(rule_engine.validate(_rule("release_date", "in_last", 90), db), "release_date", "desc",
                          None, None)  # fmt: skip
    assert smart.evaluate(db, owner.id, config, 0).track_ids[:3] == [tomorrow_there.id, recent.id, older.id]


def test_follow_monitor_and_song_fields_read_only_the_owners_rows(db: Session, client: TestClient) -> None:
    admin = complete_setup(client)
    _person(admin, "sam")
    owner, sam = _user(db), _user(db, "sam")
    followed, monitored, other = (
        _artist(db, "Followed"),
        _artist(db, "Monitored", uuid.uuid4()),
        _artist(db, "Other"),
    )
    a = _track(db, "A", followed)
    b = _track(db, "B", monitored)
    c = _track(db, "C", other)
    _follow(db, owner, followed)
    _follow(db, owner, mbid=monitored.musicbrainz_id, followed=False, monitoring="future", name="Monitored")
    _follow(db, sam, other)  # someone else's follow never counts
    song = Composition(title="Song", title_normalized="song")
    db.add(song)
    db.flush()
    db.add(
        RecordingRelationship(track_id=c.id, kind="recording_of", composition_id=song.id, status="confirmed")
    )
    db.add(MonitoringTarget(user_id=owner.id, kind="composition", ref_provider="musicbrainz", ref_kind="work",
                            ref_external_id="w1", name="Song", composition_id=song.id))  # fmt: skip
    db.commit()
    assert _ids(db, owner, _rule("artist_followed", "eq", True), sort="added") == {a.id}
    assert _ids(db, owner, _rule("artist_monitored", "eq", True), sort="added") == {b.id}  # by MusicBrainz id
    assert _ids(db, owner, _rule("artist_followed", "eq", False), sort="added") == {b.id, c.id}
    assert _ids(db, owner, _rule("composition_monitored", "eq", True), sort="added") == {c.id}
    assert _ids(db, sam, _rule("artist_followed", "eq", True), sort="added") == {c.id}
    assert _ids(db, sam, _rule("composition_monitored", "eq", True), sort="added") == set()
    # the catalog the smart editor reads offers them (not as listening data) and the new sort
    r = admin.get(f"{API}/smart-playlists/fields")
    fields = {f["name"]: f for f in r.json()["fields"]}
    assert fields["release_date"]["ops"] == list(rule_engine.DATE_OPS)
    assert fields["artist_followed"]["personal"] is False and "release_date" in r.json()["sorts"]


# --- Release Radar ------------------------------------------------------------------------------------------------


def test_radar_lists_new_owned_music_and_keeps_the_rest_beside_it(db: Session, client: TestClient,
                                                                  frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    followed, monitored, stranger = _artist(db, "Followed"), _artist(db, "Monitored"), _artist(db, "Stranger")
    new_a = _track(db, "New A", followed, released=date(2026, 12, 7))
    new_a2 = _track(db, "New A two", followed, released=date(2026, 12, 6), explicit=True)
    old_a = _track(db, "Old A", followed, released=date(2026, 9, 1))
    new_b = _track(db, "New B", monitored, released=date(2026, 12, 5))
    new_c = _track(db, "New C", stranger, released=date(2026, 12, 8))
    loud_mbid = (
        uuid.uuid4()
    )  # an artist whose library music is all explicit, known to Radar by MusicBrainz id
    _track(db, "Loud song", _artist(db, "Loud", loud_mbid), released=date(2026, 9, 1), explicit=True)
    _follow(db, owner, followed)
    _follow(db, owner, mbid=loud_mbid, name="Loud")
    _follow(db, owner, monitored, followed=False, monitoring="future")
    not_owned = ReleaseGroup(title="Out Friday", title_key="out friday", artist_id=followed.id, artist_name="Followed",
                             first_release_date="2026-12-04", date_precision="day", lifecycle="released")  # fmt: skip
    vague = ReleaseGroup(title="Sometime", title_key="sometime", artist_id=followed.id, artist_name="Followed",
                         first_release_date="2026-12", date_precision="month", lifecycle="announced")  # fmt: skip
    rude = ReleaseGroup(title="Rude Friday", title_key="rude friday", artist_id=followed.id, artist_name="Followed",
                        first_release_date="2026-12-03", date_precision="day", lifecycle="released")  # fmt: skip
    loud = ReleaseGroup(title="Loud Friday", title_key="loud friday", artist_id=None, artist_name="Loud",
                        musicbrainz_artist_id=loud_mbid, first_release_date="2026-12-02", date_precision="day",
                        lifecycle="released")  # fmt: skip
    db.add_all([not_owned, vague, rude, loud])
    db.flush()
    db.add(ReleaseEdition(release_group_id=rude.id, title="Rude Friday", edition_kinds=["explicit"]))
    db.commit()
    r = admin.get(f"{API}/watch/radar")
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["playlist_id"] is None
    view = _radar_on(admin)
    assert view["enabled"] is True and view["playlist_id"] and view["refresh_hours"] == 24
    radar_view = admin.get(f"{API}/watch/radar").json()
    entries = [uuid.UUID(e["track_id"]) for e in radar_view["entries"]]
    assert set(entries) == {new_a.id, new_a2.id, new_b.id} and entries[0] == new_a.id  # newest first
    assert old_a.id not in entries and new_c.id not in entries
    assert _entries(db, radar_view["playlist_id"]) == entries
    offered = db.scalars(select(RecommendationOffer)).all()  # Phase 43: remembered for Insights
    assert {o.recording_key for o in offered if o.algorithm == "release_radar"} == {f"t:{i}" for i in entries}
    assert {(o.surface, tuple(o.sets)) for o in offered if o.algorithm == "release_radar"} == {
        ("watch", ("radar",))
    }
    first = radar_view["entries"][0]
    assert {"code": "follows_artist", "text": "You follow Followed."} in first["reasons"]
    assert first["release_date"] == "2026-12-07" and first["date_precision"] == "day"
    by_b = next(e for e in radar_view["entries"] if e["track_id"] == str(new_b.id))
    assert by_b["reasons"][0]["code"] == "monitors_artist"
    # not in the library: beside it, never an entry (and a month-only date isn't placed in the window)
    suggestions = radar_view["suggestions"]
    assert [s["title"] for s in suggestions] == ["Out Friday", "Rude Friday", "Loud Friday"]
    assert suggestions[0]["playable"] is False and suggestions[0]["item_key"] == f"rg:{not_owned.id}"
    assert suggestions[0]["date_precision"] == "day" and suggestions[0]["owned"] is False
    assert not db.scalars(select(PlaylistEntry).where(PlaylistEntry.external_recording_id.isnot(None))).all()
    settings = radar_view["settings"]
    assert (
        settings["size"] == 50
        and settings["age_days"] == 14
        and settings["external_playback"]["available"] is False
    )
    assert "Spotify" in settings["external_playback"]["reason"]
    # Radar without explicit music leaves out a release that's only explicit; hidden explicit music hides its
    # artist's releases too, by MusicBrainz id
    assert (
        admin.put(
            f"{API}/watch/preferences", json={"radar": {"enabled": True, "explicit": False}}
        ).status_code
        == 200
    )
    titles = [s["title"] for s in admin.get(f"{API}/watch/radar").json()["suggestions"]]
    assert titles == ["Out Friday", "Loud Friday"]
    owner.restrictions = {"hide_explicit": True}
    db.commit()
    assert (
        admin.put(f"{API}/watch/preferences", json={"radar": {"enabled": True, "explicit": True}}).status_code
        == 200
    )
    assert [s["title"] for s in admin.get(f"{API}/watch/radar").json()["suggestions"]] == ["Out Friday"]
    owner.restrictions = {}
    db.commit()
    # settings honoured: explicit off, one per artist, no suggestions; changed on the preferences page, picked up
    r = admin.put(f"{API}/watch/preferences", json={"radar": {"enabled": True, "explicit": False, "max_per_artist": 1,
                                                              "include_suggestions": False, "size": 10}})  # fmt: skip
    assert r.status_code == 200, r.text
    radar_view = admin.get(f"{API}/watch/radar").json()
    assert {e["track_id"] for e in radar_view["entries"]} == {str(new_a.id), str(new_b.id)}
    assert radar_view["suggestions"] == [] and radar_view["settings"]["size"] == 10
    sp = db.get(SmartPlaylist, uuid.UUID(radar_view["playlist_id"]))
    assert (
        sp is not None
        and sp.limit_tracks == 10
        and sp.generator == "release_radar"
        and sp.generated_for_id == owner.id
    )
    # rejected recommendations stay out; a played recording too when asked
    db.add(RecommendationHide(user_id=owner.id, entity_type="artist", entity_id=monitored.id))
    db.add(UserTrackStatistics(user_id=owner.id, track_id=new_a.id, play_count=2))
    db.commit()
    admin.put(f"{API}/watch/preferences", json={"radar": {"enabled": True, "exclude_played": True}})
    radar_view = admin.post(f"{API}/watch/radar/refresh").json()
    assert [e["track_id"] for e in radar_view["entries"]] == [str(new_a2.id)]
    # its rules come from the settings: editing them as a smart playlist is refused
    r = admin.put(
        f"{API}/smart-playlists/{radar_view['playlist_id']}", json={"rules": _rule("title", "contains", "x")}
    )
    assert r.status_code == 409 and r.json()["error"]["details"]["generator"] == "release_radar"


def test_radar_personalization_listening_and_privacy(db: Session, client: TestClient, app: Any,
                                                     frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "sam")
    sam_api = _as(app, "sam")
    owner, sam = _user(db), _user(db, "sam")
    loved, followed = _artist(db, "Loved"), _artist(db, "Followed")
    old = _track(db, "Old Loved", loved, released=date(2024, 1, 1))
    new_loved = _track(db, "New Loved", loved, released=date(2026, 12, 8))
    new_followed = _track(db, "New Followed", followed, released=date(2026, 12, 8))
    db.add(UserTrackStatistics(user_id=sam.id, track_id=old.id, play_count=40))  # sam's listening only
    _follow(db, owner, followed)
    db.commit()
    _radar_on(admin)
    _radar_on(sam_api)
    mine = admin.get(f"{API}/watch/radar").json()
    theirs = sam_api.get(f"{API}/watch/radar").json()
    # sam's plays shape sam's Radar only
    assert [e["track_id"] for e in mine["entries"]] == [str(new_followed.id)]
    assert {e["track_id"] for e in theirs["entries"]} == {str(new_loved.id)}
    assert {"code": "listens_often", "text": "You play Loved often."} in theirs["entries"][0]["reasons"]
    assert "Loved" not in str(mine) and "Followed" not in str(theirs["entries"])
    # one person can't open the other's Radar
    assert sam_api.get(f"{API}/playlists/{mine['playlist_id']}").status_code == 404
    assert admin.get(f"{API}/playlists/{theirs['playlist_id']}").status_code == 404
    # personalization off: no listening inputs, no reason citing listening
    r = sam_api.put(f"{API}/watch/preferences", json={"personalization": False})
    assert r.status_code == 200
    theirs = sam_api.get(f"{API}/watch/radar").json()
    assert theirs["entries"] == [] and theirs["settings"]["personalization"] is False
    assert not {r["code"] for r in theirs["reasons"]} & {"listens_often", "likes_artist", "favourite_genre"}


def test_refresh_periods_and_the_radar_pass(db: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch,
                                            frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    band = _artist(db, "Band")
    first = _track(db, "First", band, released=date(2026, 12, 8))
    _follow(db, owner, band)
    db.commit()
    view = _radar_on(admin)
    playlist_id = uuid.UUID(view["playlist_id"])
    sp = db.get(SmartPlaylist, playlist_id)
    assert sp is not None and sp.refresh_hours == 24
    sp.refreshed_at = datetime.now(UTC)  # ensure_fresh reads the real clock
    db.commit()
    later = _track(db, "Later", band, released=date(2026, 12, 9))
    db.commit()
    smart.mark_dirty(db, owner_id=owner.id)
    db.commit()
    playlist = db.get(Playlist, playlist_id)
    assert playlist is not None
    smart.ensure_fresh(db, playlist)  # a library change doesn't refresh it before its period
    assert _entries(db, playlist_id) == [first.id]
    sp.refreshed_at = NOW  # the pass reads Watch's clock
    db.commit()
    # the scheduled smart refresh leaves generated playlists with a period to watch.radar
    due = set(db.scalars(select(SmartPlaylist.playlist_id).where(smart.due_clause())))
    assert playlist_id not in due
    monkeypatch.setattr(clock, "now", lambda: NOW + timedelta(hours=2))
    assert radar.run_due(db)["refreshed"] == 0
    db.commit()
    assert _entries(db, playlist_id) == [first.id]
    monkeypatch.setattr(clock, "now", lambda: NOW + timedelta(hours=25))
    assert radar.run_due(db) == {"refreshed": 1, "released": 0, "snapshots": 0, "failed": 0}
    db.commit()
    assert _entries(db, playlist_id) == [later.id, first.id]
    # an ordinary smart playlist with a period of its own is the scheduled refresh's, once its period passed
    ordinary = admin.post(
        f"{API}/smart-playlists", json={"name": "Mine", "rules": _rule("title", "contains", "t")}
    )
    assert ordinary.status_code == 201, ordinary.text
    own = db.get(SmartPlaylist, uuid.UUID(ordinary.json()["playlist"]["id"]))
    assert own is not None
    own.refresh_hours, own.dirty, own.refreshed_at = 48, True, datetime.now(UTC) - timedelta(hours=1)
    db.commit()
    assert own.playlist_id not in set(db.scalars(select(SmartPlaylist.playlist_id).where(smart.due_clause())))
    own.refreshed_at = datetime.now(UTC) - timedelta(hours=49)
    db.commit()
    assert own.playlist_id in set(db.scalars(select(SmartPlaylist.playlist_id).where(smart.due_clause())))
    # turning Radar off in the preferences keeps the playlist as an ordinary smart playlist at once (and the pass
    # finds nothing left to release)
    admin.put(f"{API}/watch/preferences", json={"radar": {"enabled": False}})
    assert radar.run_due(db)["released"] == 0
    db.commit()
    db.expire_all()
    kept = db.get(SmartPlaylist, playlist_id)
    assert kept is not None and kept.generator is None and kept.generated_for_id is None
    assert admin.post(f"{API}/watch/radar/refresh").status_code == 409


def test_generated_playlists_on_off_kept_deleted_and_found_again(db: Session, client: TestClient,
                                                                frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    band = _artist(db, "Band")
    mbid = uuid.uuid4()
    single = _track(db, "Song (single)", band, released=date(2026, 12, 1), musicbrainz_recording_id=mbid)
    on_album = _track(db, "Song", band, released=date(2026, 11, 20), musicbrainz_recording_id=mbid)
    other = _track(db, "Other", band, released=date(2026, 11, 15), isrc="USAAA2600001")
    same_isrc = _track(db, "Other (edit)", band, released=date(2026, 11, 14), isrc="usaaa2600001")
    db.commit()
    listed = admin.get(f"{API}/watch/playlists/generated").json()["items"]
    assert [i["key"] for i in listed] == list(preferences.GENERATED_PLAYLISTS)
    assert all(i["enabled"] is False and i["playlist_id"] is None and i["available"] for i in listed)
    assert (
        next(i for i in listed if i["key"] == "older_discoveries")["label"]
        == "Recently Discovered Older Music"
    )
    r = admin.put(f"{API}/watch/playlists/generated/new_releases", json={"enabled": True})
    assert r.status_code == 200, r.text
    first_id = r.json()["playlist_id"]
    assert r.json()["enabled"] is True and r.json()["distinct_recordings"] is True
    # one copy of each recording (the same MusicBrainz recording or ISRC), the newest release first
    assert _entries(db, first_id) == [single.id, other.id]
    assert preferences.get(db, owner).generated_playlists == {"new_releases": True}
    r = admin.put(
        f"{API}/watch/playlists/generated/new_releases", json={"enabled": True, "distinct_recordings": False}
    )
    assert r.json()["distinct_recordings"] is False
    assert _entries(db, first_id) == [single.id, on_album.id, other.id, same_isrc.id]
    # deleted from the playlists page while it's on: found missing and made again
    assert admin.delete(f"{API}/playlists/{first_id}").status_code == 204
    again = next(
        i for i in admin.get(f"{API}/watch/playlists/generated").json()["items"] if i["key"] == "new_releases"
    )
    assert again["enabled"] is True and again["playlist_id"] not in (None, first_id)
    # off, kept: an ordinary smart playlist of the person's; on again: a new one
    r = admin.put(f"{API}/watch/playlists/generated/new_releases", json={"enabled": False})
    assert r.json()["enabled"] is False and r.json()["playlist_id"] is None
    kept = db.get(SmartPlaylist, uuid.UUID(again["playlist_id"]))
    db.refresh(kept)
    assert kept is not None and kept.generator is None and db.get(Playlist, kept.playlist_id) is not None
    r = admin.put(
        f"{API}/watch/playlists/generated/new_releases", json={"enabled": True, "refresh_hours": 12}
    )
    third = r.json()["playlist_id"]
    assert third != again["playlist_id"] and r.json()["refresh_hours"] == 12
    # off, not kept: deleted (music untouched)
    r = admin.put(f"{API}/watch/playlists/generated/new_releases", json={"enabled": False, "keep": False})
    assert r.status_code == 200
    db.expire_all()
    assert db.get(Playlist, uuid.UUID(third)) is None and db.get(Track, single.id) is not None
    assert admin.put(f"{API}/watch/playlists/generated/nope", json={"enabled": True}).status_code == 404
    assert admin.post(f"{API}/watch/playlists/generated/this_week/refresh").status_code == 409
    # a generated playlist (not Radar) stays customizable as a smart playlist
    r = admin.put(f"{API}/watch/playlists/generated/this_week", json={"enabled": True})
    custom = admin.put(
        f"{API}/smart-playlists/{r.json()['playlist_id']}",
        json={"rules": _rule("title", "contains", "Song"), "sort": "release_date"},
    )
    assert custom.status_code == 200, custom.text
    assert set(_entries(db, r.json()["playlist_id"])) == {single.id}


def test_radar_archive_takes_weekly_snapshots_and_keeps_them_n_weeks(db: Session, client: TestClient,
                                                                     monkeypatch: pytest.MonkeyPatch,
                                                                     frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    band = _artist(db, "Band")
    track = _track(db, "New", band, released=date(2026, 12, 8))
    _follow(db, owner, band)
    db.commit()
    view = _radar_on(admin, snapshots=True, snapshot_weeks=2)
    other = admin.post(f"{API}/playlists", json={"name": "Keep me"}).json()
    monkeypatch.setattr(clock, "now", lambda: NOW + timedelta(hours=25))
    db.expire_all()  # the test's session keeps what it loaded (expire_on_commit is off); the pass gets a fresh one
    first_pass = radar.run_due(db)
    assert first_pass["snapshots"] == 1, first_pass
    db.commit()
    assert radar.run_due(db)["snapshots"] == 0  # once a week
    db.commit()
    snaps = admin.get(f"{API}/watch/radar/snapshots").json()["items"]
    assert (
        len(snaps) == 1 and snaps[0]["entries"] == 1 and snaps[0]["week"] == "2026-12-07"
    )  # weeks start Monday
    snap = db.get(Playlist, uuid.UUID(snaps[0]["playlist_id"]))
    assert snap is not None and snap.kind == "snapshot" and snap.name == "Release Radar, week of 2026-12-07"
    entry = db.scalar(select(PlaylistEntry).where(PlaylistEntry.playlist_id == snap.id))
    assert entry is not None and entry.track_id == track.id and entry.title_snapshot == "New"
    assert entry.artist_snapshot == "Band"
    # a snapshot is fixed: nothing is added to it
    r = admin.post(f"{API}/playlists/{snap.id}/tracks", json={"track_ids": [str(track.id)]})
    assert r.status_code in (400, 403, 409, 422)
    monkeypatch.setattr(clock, "now", lambda: NOW + timedelta(days=7, hours=1))
    assert radar.run_due(db)["snapshots"] == 1
    db.commit()
    assert len(radar.snapshots(db, owner)) == 2
    # retention: older than the person's two weeks goes, nothing else does
    snap.created_at = NOW - timedelta(weeks=3)
    db.commit()
    monkeypatch.setattr(clock, "now", lambda: NOW)
    assert radar.cleanup_snapshots(db, keep_weeks=8) == 1
    db.commit()
    db.expire_all()
    assert db.get(Playlist, snap.id) is None and db.get(Playlist, uuid.UUID(other["id"])) is not None
    assert (
        db.get(Playlist, uuid.UUID(view["playlist_id"])) is not None and len(radar.snapshots(db, owner)) == 1
    )


def test_radar_refresh_is_rate_limited_and_needs_radar_on(
    db: Session, client: TestClient, frozen: datetime
) -> None:
    admin = complete_setup(client)
    assert admin.post(f"{API}/watch/radar/refresh").status_code == 409
    _radar_on(admin)
    codes = [admin.post(f"{API}/watch/radar/refresh").status_code for _ in range(7)]
    assert codes[:6] == [200] * 6 and codes[6] == 429


def test_turning_radar_on_with_a_period_outside_its_range_fails_cleanly(
    db: Session, client: TestClient
) -> None:
    admin = complete_setup(client)
    r = admin.put(
        f"{API}/watch/playlists/generated/release_radar", json={"enabled": True, "refresh_hours": 500}
    )
    assert r.status_code == 422
    assert generated.row(db, _user(db).id, "release_radar") is None
    with pytest.raises(Conflict):
        generated.refresh(db, _user(db), "new_releases")


def test_radar_suggestions_respect_restrictions_and_discover_choices(db: Session, client: TestClient, app: Any,
                                                                     frozen: datetime) -> None:  # fmt: skip
    from sonara.models import DiscoveryCandidate, ExternalRecording

    admin = complete_setup(client)
    _person(admin, "kid", "restricted")
    kid = _user(db, "kid")
    kid.restrictions = {"hide_explicit": True}
    clean, rude = _artist(db, "Clean"), _artist(db, "Rude")
    _track(db, "Fine", clean, released=date(2020, 1, 1), explicit=False)
    _track(db, "Rude Song", rude, released=date(2020, 1, 1), explicit=True)
    _follow(db, kid, clean)
    _follow(db, kid, rude)
    for artist, title in ((clean, "Clean Single"), (rude, "Rude Single")):
        db.add(ReleaseGroup(title=title, title_key=title.lower(), artist_id=artist.id, artist_name=artist.name,
                            first_release_date="2026-12-08", date_precision="day", lifecycle="released"))  # fmt: skip
    shown = ExternalRecording(
        title="Clean Remix", artists=["Clean"], title_key="clean remix", artist_key="clean"
    )
    explicit = ExternalRecording(title="Rude Remix", artists=["Someone"], title_key="rude remix", artist_key="someone",
                                 explicit=True)  # fmt: skip
    weekly = ExternalRecording(title="Weekly", artists=["Clean"], title_key="weekly", artist_key="clean")
    db.add_all([shown, explicit, weekly])
    db.flush()
    reason = [{"code": "followed_release", "text": "New from Clean, an artist you follow."}]
    db.add_all([
        DiscoveryCandidate(user_id=kid.id, recording_id=shown.id, section="new_releases", score=1, reasons=reason),
        DiscoveryCandidate(user_id=kid.id, recording_id=explicit.id, section="new_releases", score=0.9, reasons=reason),
        DiscoveryCandidate(user_id=kid.id, recording_id=weekly.id, section="this_week", score=0.5,
                           reasons=[{"code": "played", "text": "An artist you play often."}]),
    ])  # fmt: skip
    db.commit()
    kid_api = _as(app, "kid")
    _radar_on(kid_api)
    view = kid_api.get(f"{API}/watch/radar").json()
    titles = [s["title"] for s in view["suggestions"]]
    assert titles == [
        "Clean Single",
        "Clean Remix",
        "Weekly",
    ]  # the explicit-only artist and explicit music hidden
    remix = view["suggestions"][1]
    assert (
        remix["kind"] == "recording" and remix["item_key"] == f"ext:{shown.id}" and remix["playable"] is False
    )
    assert remix["reasons"] == reason
    # personalization off: Discover's listening-based section and its reasons go
    kid_api.put(f"{API}/watch/preferences", json={"personalization": False})
    titles = [s["title"] for s in kid_api.get(f"{API}/watch/radar").json()["suggestions"]]
    assert titles == ["Clean Single", "Clean Remix"]
