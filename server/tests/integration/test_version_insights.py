"""Phase 33d: statistics and Rewind credit the actual performance and count songs by confirmed links; Rewind's
version insights; smart playlists prefer and spread versions; folder templates read versions from the database."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Artist, RecordingRelationship, User
from sonara.services import statistics as stats
from sonara.services.rewind import report
from tests.helpers import ApiClient
from tests.integration.test_versions import lib, rel  # noqa: F401  (the shared library of versions)

pytestmark = pytest.mark.integration


def _play(admin: ApiClient, track_id: uuid.UUID, n: int, *, label: str, played_ms: int = 150_000) -> None:
    now = datetime.now(UTC)
    for i in range(n):
        res = admin.post("/api/v1/playback/events", json={
            "client_event_id": f"{label}-{i}", "track_id": str(track_id),
            "started_at": (now - timedelta(minutes=300 - len(label) * 7 - i * 4)).isoformat(),
            "played_ms": played_ms, "final": True})  # fmt: skip
        assert res.status_code == 200, res.text


def _confirm(admin: ApiClient, db: Session, track_id: uuid.UUID) -> None:
    for kind in ("recording_of", "derived_from"):
        for row in rel(db, track_id, kind):
            if row.status != "confirmed":
                res = admin.patch(f"/api/v1/relationships/{row.id}", json={"status": "confirmed"})
                assert res.status_code == 200, res.text
    db.expire_all()


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _artist_plays(db: Session, user: User) -> dict[str, int]:
    p = stats.period(db, user, range_="all")
    return {row["artist"].name: row["plays"] for row in stats.top_artists(db, user, p)}


def test_artist_statistics_credit_the_performance(lib: dict[str, Any], db: Session) -> None:  # noqa: F811
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    user = _admin(db)
    _play(admin, ids["nightcore"], 3, label="nc")
    # Before the link is confirmed the edit is the channel's (that's all Sonara knows).
    assert _artist_plays(db, user) == {"NightcoreReality": 3}

    # Confirmed as derived from the original: the plays go to the original performers, never to the editor.
    _confirm(admin, db, ids["nightcore"])
    assert _artist_plays(db, user) == {"Bag Raiders": 3}
    p = stats.period(db, user, range_="all")
    assert stats.totals(db, user, p)["artists"] == 1
    assert [d["artist"].name for d in stats.discoveries(db, user, p)] == ["Bag Raiders"]
    assert stats.new_artist_count(db, user, p) == 1
    api = admin.get("/api/v1/statistics/artists", params={"range": "all"}).json()["items"]
    assert [a["artist"]["name"] for a in api] == ["Bag Raiders"]
    # The editor stays credited as the editor.
    credits = {
        (c["role"], c["name"])
        for c in admin.get(f"/api/v1/tracks/{ids['nightcore']}/versions").json()["credits"]
    }
    assert ("editor", "NightcoreReality") in credits

    # Rejecting the link gives the plays back to the file's artist (credits Sonara derived from it stop counting).
    derived = rel(db, ids["nightcore"], "derived_from")[0]
    assert admin.patch(f"/api/v1/relationships/{derived.id}", json={"status": "rejected"}).status_code == 200
    db.expire_all()
    assert _artist_plays(db, user) == {"NightcoreReality": 3}

    # Performer credits someone set win: a recording credited to another library artist counts for that artist.
    _play(admin, ids["drive"], 2, label="drive")
    res = admin.put(f"/api/v1/tracks/{ids['drive']}/credits", json={"credits": [
        {"name": "Other Band", "role": "performer"}, {"name": "Neon Coast", "role": "editor"}]})  # fmt: skip
    assert res.status_code == 200, res.text
    assert _artist_plays(db, user) == {"NightcoreReality": 3, "Other Band": 2}
    # Rewind's playlist of favorite artists follows the same credits.
    from sonara.services.rewind import collections

    ids_for_other = db.scalars(stats.artist_track_ids(
        db.scalar(select(Artist.id).where(Artist.name == "Other Band")))).all()  # fmt: skip
    assert ids["drive"] in ids_for_other and ids["other_band"] in ids_for_other
    assert ids["drive"] in collections._build_raw(db, user, "lifetime", p, "favorite_artists")


def test_songs_count_confirmed_links_only(lib: dict[str, Any], db: Session) -> None:  # noqa: F811
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    user = _admin(db)
    (acoustic,) = rel(db, ids["acoustic"])
    assert acoustic.status == "suggested"
    _play(admin, ids["original"], 2, label="orig")
    _play(admin, ids["acoustic"], 4, label="acoustic")
    # The acoustic cover's link is only a suggestion: neither statistics nor Rewind count it for the song.
    top = admin.get("/api/v1/statistics/compositions", params={"range": "all"}).json()["items"]
    assert top[0]["plays"] == 2 and len(top[0]["recordings"]) == 1
    p = stats.period(db, user, range_="all")
    cards = {c["type"]: c for c in report.version_cards(db, user, p)}
    assert "top_composition" not in cards
    # Once confirmed, both count it.
    _confirm(admin, db, ids["acoustic"])
    top = admin.get("/api/v1/statistics/compositions", params={"range": "all"}).json()["items"]
    assert top[0]["plays"] == 6
    cards = {c["type"]: c for c in report.version_cards(db, user, p)}
    assert cards["top_composition"]["plays"] == 6 and cards["top_composition"]["versions"] == 2


def test_rewind_version_insights(lib: dict[str, Any], db: Session) -> None:  # noqa: F811
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    user = _admin(db)
    # A cover that only names its original artist is a suggestion (text alone never confirms): confirm it too.
    for key in ("nightcore", "acoustic", "named_cover"):
        _confirm(admin, db, ids[key])
    # Another band's song, marked as a remix by hand with its remixer.
    assert (
        admin.put(f"/api/v1/tracks/{ids['other_band']}/version-types", json={"types": ["remix"]}).status_code
        == 200
    )
    assert admin.put(f"/api/v1/tracks/{ids['other_band']}/credits", json={"credits": [
        {"name": "Other Band", "role": "performer"}, {"name": "DJ Test", "role": "remixer"}]}).status_code == 200  # fmt: skip
    _play(admin, ids["original"], 2, label="o")
    _play(admin, ids["nightcore"], 3, label="nc", played_ms=60_000)
    _play(admin, ids["named_cover"], 2, label="named")
    _play(admin, ids["acoustic"], 1, label="ac")
    _play(admin, ids["other_band"], 2, label="remix")
    # Liking the remaster in the period counts it among the song's versions you collected.
    assert admin.put(f"/api/v1/me/favorites/track/{ids['remaster']}").status_code in (200, 204)

    p = stats.period(db, user, range_="all")
    cards = {c["type"]: c for c in report.version_cards(db, user, p)}
    # Share of listening by listening time: 3 x 60 s nightcore + 3 x 150 s covers + 2 x 150 s remix of 1,230 s.
    mix = cards["version_mix"]
    assert mix["basis"] == "listening_time" and mix["alternative_share"] == round((180 + 450 + 300) / 1230, 3)
    assert mix["favorite_type"]["slug"] == "nightcore" and mix["favorite_type"]["name"] == "Nightcore"
    cover_artist = cards["favorite_cover_artist"]
    assert (
        cover_artist["artist"]["name"] == "Jane Doe"
        and cover_artist["plays"] == 3
        and cover_artist["covers"] == 2
    )
    remix = cards["favorite_remix"]
    assert (
        remix["track"]["id"] == str(ids["other_band"])
        and remix["plays"] == 2
        and remix["remixers"] == ["DJ Test"]
    )
    assert cards["favorite_remixer"]["name"] == "DJ Test"
    # The song with the most versions you played or liked in the period (the suggested live version doesn't count).
    most = cards["most_versions"]
    assert (
        most["title"] == "Shooting Stars"
        and most["played"] == 4
        and most["liked"] == 1
        and most["count"] == 5
    )
    assert cards["top_original"]["track"]["id"] == str(ids["original"])

    # Version insights can be turned off one by one; reports keep them, so turning them back on shows them again.
    prefs = admin.get("/api/v1/me/preferences").json()
    rewind = {"hidden_cards": ["favorite_remix", "top_track"]}
    assert admin.put("/api/v1/me/preferences", json={**prefs, "preferences": {**prefs["preferences"],
                                                                            "rewind": rewind}}).status_code == 200  # fmt: skip
    data = admin.get("/api/v1/rewind/all").json()
    types = {c["type"] for c in data["cards"]}
    assert "favorite_remix" not in types and "favorite_cover_artist" in types
    assert "top_track" in types and data["hidden_cards"] == [
        "favorite_remix"
    ]  # only version insights can be hidden
    shown = {**prefs, "preferences": {**prefs["preferences"], "rewind": {"hidden_cards": []}}}
    assert admin.put("/api/v1/me/preferences", json=shown).status_code == 200
    assert "favorite_remix" in {c["type"] for c in admin.get("/api/v1/rewind/all").json()["cards"]}


def test_smart_playlists_prefer_and_spread_versions(lib: dict[str, Any], db: Session) -> None:  # noqa: F811
    from sonara.models import SmartPlaylist
    from sonara.services.discovery import smart

    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    _confirm(admin, db, ids["nightcore"])
    rules = {"match": "all", "rules": [{"field": "title", "op": "contains", "value": "shooting stars"}]}
    created = admin.post("/api/v1/smart-playlists", json={"name": "Stars", "rules": rules, "sort": "title",
                                                          "sort_direction": "asc"})  # fmt: skip
    assert created.status_code == 201, created.text
    playlist_id = created.json()["playlist"]["id"]

    def entries() -> list[str]:
        return [
            e["track"]["id"] for e in admin.get(f"/api/v1/playlists/{playlist_id}/entries").json()["items"]
        ]

    everything = entries()
    assert str(ids["original"]) in everything and str(ids["nightcore"]) in everything
    # Preferring nightcore: of the song's confirmed recordings only the nightcore edit stays (at the first one's place).
    saved = admin.put(
        "/api/v1/me/version-preferences", json={"mode": "prefer_types", "preferred_types": ["nightcore"]}
    )
    assert saved.status_code == 200
    now = entries()
    confirmed = {str(r.track_id) for r in db.scalars(select(RecordingRelationship).where(
        RecordingRelationship.composition_id == rel(db, ids["original"])[0].composition_id,
        RecordingRelationship.status == "confirmed"))}  # fmt: skip
    assert str(ids["nightcore"]) in now and not (confirmed - {str(ids["nightcore"])}) & set(now)
    assert str(ids["other_band"]) in now and str(ids["acoustic"]) in now  # other songs and suggestions stay
    # Rules that mention version types turn the preference off.
    versioned = {
        "match": "all",
        "rules": [*rules["rules"], {"field": "version_type", "op": "ne", "value": "live"}],
    }
    assert admin.put(f"/api/v1/smart-playlists/{playlist_id}", json={"rules": versioned}).status_code == 200
    assert str(ids["original"]) in entries()

    # Shuffled with "separate versions" on: recordings of one song are kept apart, nothing is dropped.
    order = [ids["original"], ids["remaster"], ids["named_cover"], ids["drive"], ids["other_band"]]
    spread = smart.spread_versions(db, order, gap=3)
    assert sorted(spread) == sorted(order) and spread[:3] == [
        ids["original"],
        ids["drive"],
        ids["other_band"],
    ]
    assert smart.spread_versions(db, [ids["drive"], ids["original"]]) == [ids["drive"], ids["original"]]
    sp = db.get(SmartPlaylist, uuid.UUID(playlist_id))
    assert sp is not None
    config = smart.Config(rules, "random", "desc", None, None)
    user = _admin(db)
    assert admin.put("/api/v1/me/version-preferences", json={"mode": "include_all", "preferred_types": [],
                                                             "separate_versions": False}).status_code == 200  # fmt: skip
    plain = smart.evaluate(db, user.id, config, sp.random_seed).track_ids
    assert admin.put("/api/v1/me/version-preferences", json={"separate_versions": True}).status_code == 200
    db.expire_all()
    shuffled = smart.evaluate(db, user.id, config, sp.random_seed).track_ids
    assert shuffled == smart.spread_versions(db, plain) and sorted(shuffled) == sorted(plain)
    assert ids["other_band"] in shuffled[:2]  # the only other song comes right after the first version
    # Sorted (not shuffled) playlists keep their order.
    ordered = smart.Config(rules, "title", "asc", None, None)
    assert smart.evaluate(db, user.id, ordered, 1).track_ids == [uuid.UUID(t) for t in everything]


def test_folder_templates_read_versions_from_the_database(lib: dict[str, Any], db: Session) -> None:  # noqa: F811
    from sonara.models import AudioFile, LibraryRoot, Track
    from sonara.services.inbox import routing
    from sonara.services.library import organize, relocate
    from sonara.services.settings import InboxSettings
    from sonara.services.versions.upload_source import EditSource

    admin: ApiClient = lib["admin"]
    ids = lib["ids"]

    def values(key: str) -> dict[str, str]:
        db.expire_all()
        track = db.get(Track, ids[key])
        assert track is not None
        return organize.version_values(db, track)

    # Before the edit's links are confirmed, only its title is known: no original artist, the channel performs.
    before = values("nightcore")
    assert before["version_type"] == "Nightcore" and before["original_artist"] == ""
    assert before["performing_artist"] == "NightcoreReality" and before["composition_id"] == ""
    _confirm(admin, db, ids["nightcore"])
    after = values("nightcore")
    comp = rel(db, ids["original"])[0].composition_id
    assert after == {"version_type": "Nightcore", "version_slug": "nightcore", "original_artist": "Bag Raiders",
                     "original_title": "Shooting Stars", "performing_artist": "Bag Raiders",
                     "remix_artist": "", "editor": "NightcoreReality", "composition_id": str(comp)}  # fmt: skip
    _confirm(admin, db, ids["named_cover"])  # text alone only suggests its link to the song
    cover = values("named_cover")
    assert cover["version_type"] == "Cover" and cover["original_artist"] == "Bag Raiders"
    assert cover["performing_artist"] == "Jane Doe" and cover["composition_id"] == str(comp)
    original = values("original")
    assert (
        original["version_type"] == ""
        and original["original_artist"] == ""
        and original["composition_id"] == str(comp)
    )
    # A type someone rejected isn't read back from the title.
    assert admin.put(f"/api/v1/tracks/{ids['live']}/version-types", json={"types": []}).status_code == 200
    assert values("live")["version_type"] == ""

    # Version types can have their own folders; the template is checked like any other.
    settings = admin.get("/api/v1/settings/library").json()
    bad = admin.put(
        "/api/v1/settings/library", json={**settings, "version_templates": {"nightcore": "{nope}/{title}"}}
    )
    assert bad.status_code == 422
    bad = admin.put(
        "/api/v1/settings/library", json={**settings, "version_templates": {"Night Core": "{title}"}}
    )
    assert bad.status_code == 422
    saved = admin.put("/api/v1/settings/library", json={**settings, "version_templates": {
        "nightcore": "{original_artist}/Nightcore/{title}", "cover": ""}})  # fmt: skip
    assert saved.status_code == 200 and saved.json()["version_templates"] == {
        "nightcore": "{original_artist}/Nightcore/{title}"}  # fmt: skip

    # Organizing plans use it (nothing moves until someone organizes a file).
    root = db.scalar(select(LibraryRoot))
    assert root is not None
    assert admin.patch(f"/api/v1/library/roots/{root.id}", json={"managed": True}).status_code == 200
    db.expire_all()
    nightcore = db.get(Track, ids["nightcore"])
    plain = db.get(Track, ids["original"])
    assert nightcore is not None and plain is not None
    plan = relocate.plan(db, nightcore)
    assert plan.relative == "Bag Raiders/Nightcore/Shooting Stars (Nightcore).mp3" and not plan.unchanged
    assert relocate.plan(db, plain).relative == "Bag Raiders/Bag Raiders album/01 - Shooting Stars.mp3"
    audio = db.get(AudioFile, nightcore.primary_audio_file_id)
    assert audio is not None and audio.relative_path == "nightcore.mp3"  # still where it was

    # Downloads: the edit's original artist and channel are known before the track exists.
    edit = EditSource(kind="nightcore", title="Sweet but Psycho", artist="Ava Max", evidence="title")
    download = organize.upload_values(
        "Sweet but Psycho (Nightcore)", "Ava Max", edit, "Nightcore Hub - Topic"
    )
    assert download["original_artist"] == "Ava Max" and download["editor"] == "Nightcore Hub"
    assert download["version_slug"] == "nightcore" and download["original_title"] == "Sweet but Psycho"
    template = organize.template_for_version({"nightcore": "{original_artist}/Nightcore/{title}"},
                                             download["version_slug"], "{artist}/{title}")  # fmt: skip
    rendered = organize.render(template, organize.template_values(
        artist="Ava Max", album_artist=None, album=None, title="Sweet but Psycho (Nightcore)", versions=download), "opus")  # fmt: skip
    assert rendered == "Ava Max/Nightcore/Sweet but Psycho (Nightcore).opus"

    # The Inbox: a file whose title names a version type with a template uses it.
    facts = routing.Facts(title="Shooting Stars (Nightcore)", artists=["NightcoreReality"])
    templates = {"nightcore": "{original_artist}/Nightcore/{title}"}
    assert routing.template_for(InboxSettings(), facts, templates) == ("version", templates["nightcore"])
    assert (
        routing.template_for(InboxSettings(), routing.Facts(title="Shooting Stars"), templates)[0]
        != "version"
    )
    unknown = routing.Facts(title="Shooting Stars (Nightcore)", identified=False)
    assert routing.template_for(InboxSettings(), unknown, templates)[0] == "unidentified"
