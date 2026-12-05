"""Sonara Collections (Phase 35, B2): following is monitoring — modes, inheritance with sources, limits, release
monitoring, upcoming releases, personal preferences, exclusion rules and person decisions, and follow/unfollow
staying compatible. Nothing here deletes or moves music."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    ExternalCatalogReference,
    FollowedArtist,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
    Track,
    User,
)
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


@pytest.fixture
def people(app: Any, client: TestClient) -> dict[str, Any]:
    admin = complete_setup(client)
    for name, role in (("sam", "user"), ("lea", "library_manager")):
        r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                              "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
    return {"admin": admin}


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any], uuid.UUID | None]]:
    from sonara.services import hooks

    seen: list[tuple[str, dict[str, Any], uuid.UUID | None]] = []
    original = hooks.emit

    def spy(
        db: Session, event_type: str, payload: dict[str, Any], *, user_id: uuid.UUID | None = None
    ) -> int:
        seen.append((event_type, payload, user_id))
        return original(db, event_type, payload, user_id=user_id)

    monkeypatch.setattr(hooks, "emit", spy)
    return seen


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    c = TestClient(app, base_url="http://testserver")
    c.__enter__()
    return c, login(c, name, f"{name}-password-1")


def turn_on(admin: ApiClient, **extra: Any) -> dict[str, Any]:
    settings = admin.get("/api/v1/settings/collections").json()
    r = admin.put("/api/v1/settings/collections", json={**settings, "monitoring_enabled": True, **extra})
    assert r.status_code == 200, r.text
    return settings


def artist(db: Session, name: str = "Band", *, mbid: bool = True) -> Artist:
    row = Artist(
        name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=uuid.uuid4() if mbid else None
    )
    db.add(row)
    db.commit()
    return row


def album(db: Session, title: str, by: Artist) -> Album:
    row = Album(title=title, title_normalized=title.lower(), album_artist_id=by.id)
    db.add(row)
    db.commit()
    return row


def user(db: Session, name: str) -> User:
    row = db.scalar(select(User).where(User.username == name))
    assert row is not None
    return row


def test_monitoring_is_off_until_an_administrator_turns_it_on(
    app: Any, people: dict[str, Any], db: Session
) -> None:
    band = artist(db)
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.post(f"/api/v1/artists/{band.id}/monitor", json={})
        assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "monitoring_disabled"
        got = sam.get(f"/api/v1/artists/{band.id}/monitoring").json()
        assert (
            got["monitored"] is False
            and got["followed"] is False
            and got["server"]["monitoring_enabled"] is False
        )
        # what monitoring would use: inherited from the server
        assert got["settings"]["mode"] == {"value": "full", "source": "server"}
        assert db.scalar(select(func.count()).select_from(FollowedArtist)) == 0
        assert sam.get(f"/api/v1/artists/{uuid.uuid4()}/monitoring").status_code == 404
    finally:
        sam_c.__exit__(None, None, None)


def test_monitor_an_artist(app: Any, people: dict[str, Any], db: Session, emitted: list[Any],
                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.collections import acquire

    turn_on(people["admin"])
    band = artist(db)
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.post(f"/api/v1/artists/{band.id}/monitor", json={})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["followed"] and body["monitored"] and body["collection_id"]
        assert body["settings"]["mode"] == {"value": "full", "source": "server"}
        assert body["settings"]["existing"] == {"value": True, "source": "mode"}
        assert body["settings"]["release_types"] == {"value": ["album", "ep"], "source": "server"}
        assert body["overrides"] == {} and body["server"]["monitored_artists"] == 1
        assert [i["provider"] for i in body["catalog"]["identities"]] == ["musicbrainz"]
        assert body["catalog"]["identities"][0]["next_refresh_at"] is not None  # refreshed soon
        sam_user = user(db, "sam")
        follow = db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == sam_user.id))
        assert (
            follow is not None
            and follow.monitoring == "full"
            and follow.musicbrainz_artist_id == band.musicbrainz_id
        )
        collection = db.get(Collection, uuid.UUID(body["collection_id"]))
        assert collection is not None and collection.kind == "artist" and collection.owner_id == sam_user.id
        assert collection.monitoring == "full" and collection.definition["release_types"] == ["album", "ep"]
        ref = db.get(ExternalCatalogReference, ("musicbrainz", "artist", str(band.musicbrainz_id)))
        assert ref is not None and ref.artist_id == band.id and ref.state == "pending"
        names = [e[0] for e in emitted]
        assert "artist.followed" in names and "artist.monitoring_enabled" in names
        enabled = next(e for e in emitted if e[0] == "artist.monitoring_enabled")
        assert enabled[1]["mode"] == "full" and enabled[1]["followed_artist_id"] == str(follow.id)
        assert enabled[2] == sam_user.id
        assert db.scalar(
            select(CollectionHistory.action).where(CollectionHistory.action == "artist_monitored")
        )
        # following keeps working: the follow is listed as before
        assert [f["name"] for f in sam.get("/api/v1/me/following").json()["items"]] == ["Band"]

        # a toggle against the mode makes it custom; null brings the inherited value back
        r = sam.patch(f"/api/v1/artists/{band.id}/monitoring", json={"alternatives": True})
        assert r.json()["settings"]["mode"] == {"value": "custom", "source": "artist"}
        assert r.json()["settings"]["alternatives"] == {"value": True, "source": "artist"}
        r = sam.patch(f"/api/v1/artists/{band.id}/monitoring", json={"alternatives": None})
        assert r.json()["settings"]["mode"]["value"] == "full" and r.json()["overrides"] == {}
        r = sam.patch(f"/api/v1/artists/{band.id}/monitoring", json={"mode": "studio"})
        assert r.json()["settings"]["release_types"] == {"value": ["album"], "source": "mode"}
        db.expire_all()
        assert collection.monitoring == "studio" and collection.definition["release_types"] == ["album"]
        assert sam.patch(f"/api/v1/artists/{band.id}/monitoring", json={"mode": "always"}).status_code == 422
        assert (
            sam.patch(f"/api/v1/artists/{band.id}/monitoring", json={"release_types": ["vinyl"]}).status_code
            == 422
        )

        # people without acquisition.request never get more than the wishlist
        monkeypatch.setattr(
            acquire, "check_collection_mode", lambda *a, **k: None
        )  # B3's check, not built here
        r = sam.patch(f"/api/v1/artists/{band.id}/monitoring", json={"acquisition_mode": "auto"})
        assert r.json()["settings"]["acquisition_mode"] == {"value": "wishlist", "source": "artist",
                                                            "limited": "acquisition_permission"}  # fmt: skip
        db.expire_all()
        assert collection.acquisition_mode == "wishlist" and follow.acquisition_mode == "wishlist"

        listed = sam.get("/api/v1/me/monitored-artists").json()
        assert [(i["name"], i["mode"], i["catalog_state"]) for i in listed["items"]] == [
            ("Band", "studio", "pending")
        ]
        assert listed["items"][0]["collection_id"] == str(collection.id)
    finally:
        sam_c.__exit__(None, None, None)


def test_limits_and_selected_releases(app: Any, people: dict[str, Any], db: Session) -> None:
    turn_on(people["admin"], max_monitored_artists_per_user=1)
    one, two = artist(db, "One"), artist(db, "Two")
    sam_c, sam = _as(app, "sam")
    try:
        assert sam.post(f"/api/v1/artists/{one.id}/monitor", json={"mode": "future"}).status_code == 200
        r = sam.post(f"/api/v1/artists/{two.id}/monitor", json={})
        assert (
            r.status_code == 409 and r.json()["error"]["details"]["limit"] == "max_monitored_artists_per_user"
        )
        # monitoring the same artist again changes it, it isn't a second one
        assert sam.post(f"/api/v1/artists/{one.id}/monitor", json={"mode": "full"}).status_code == 200
        # "selected": releases are monitored one by one, so the artist collection is archived
        r = sam.patch(f"/api/v1/artists/{one.id}/monitoring", json={"mode": "selected"})
        assert r.status_code == 200 and r.json()["monitored"] is True
        collection = db.scalar(select(Collection).where(Collection.artist_id == one.id))
        assert (
            collection is not None and collection.state == "archived" and collection.monitoring == "disabled"
        )
        # an artist collection can't use "selected" itself
        r = sam.patch(f"/api/v1/collections/{collection.id}", json={"monitoring": "selected"})
        assert r.status_code in (409, 422)
    finally:
        sam_c.__exit__(None, None, None)


def test_unmonitor_and_unfollow_keep_music(
    app: Any, people: dict[str, Any], db: Session, emitted: list[Any]
) -> None:
    turn_on(people["admin"])
    band = artist(db)
    track = Track(title="Song", title_normalized="song", search_text="song")
    db.add(track)
    db.commit()
    sam_c, sam = _as(app, "sam")
    try:
        cid = sam.post(f"/api/v1/artists/{band.id}/monitor", json={"mode": "existing"}).json()[
            "collection_id"
        ]
        assert sam.delete(f"/api/v1/artists/{band.id}/monitor").status_code == 204
        got = sam.get(f"/api/v1/artists/{band.id}/monitoring").json()
        assert got["followed"] is True and got["monitored"] is False
        collection = db.get(Collection, uuid.UUID(cid))
        assert (
            collection is not None and collection.state == "archived" and collection.monitoring == "disabled"
        )
        disabled = [e for e in emitted if e[0] == "artist.monitoring_disabled"]
        assert len(disabled) == 1 and disabled[0][1]["previous_mode"] == "existing"
        assert (
            sam.delete(f"/api/v1/artists/{band.id}/monitor").status_code == 204
        )  # already off: nothing happens
        # monitoring again brings the same collection back, with what was set for the artist before
        assert sam.post(f"/api/v1/artists/{band.id}/monitor", json={}).json()["collection_id"] == cid
        db.expire_all()
        assert collection.state == "active" and collection.monitoring == "existing"
        # Phase 37: unfollowing a monitored artist keeps monitoring it (decisions 1); stopping monitoring then
        # removes the row, which is neither followed nor monitored
        follow_id = got["followed_artist_id"]
        assert sam.delete(f"/api/v1/me/following/{follow_id}").status_code == 204
        assert len([e for e in emitted if e[0] == "artist.monitoring_disabled"]) == 1
        got = sam.get(f"/api/v1/artists/{band.id}/monitoring").json()
        assert got["followed"] is False and got["monitored"] is True
        db.expire_all()
        assert collection.state == "active"
        assert sam.delete(f"/api/v1/artists/{band.id}/monitor").status_code == 204
        assert len([e for e in emitted if e[0] == "artist.monitoring_disabled"]) == 2
        db.expire_all()
        assert db.get(FollowedArtist, uuid.UUID(follow_id)) is None and collection.state == "archived"
        assert db.get(Track, track.id) is not None  # nothing acquired or owned is ever removed
        from sonara.services.collections import monitoring

        assert str(band.id) in monitoring.declined(
            db, user(db, "sam").id
        )  # never enrolled again automatically
    finally:
        sam_c.__exit__(None, None, None)


def test_library_defaults_and_profiles_are_inherited(app: Any, people: dict[str, Any], db: Session) -> None:
    turn_on(people["admin"])
    band = artist(db)
    sam_c, sam = _as(app, "sam")
    try:
        cid = sam.post(f"/api/v1/artists/{band.id}/monitor", json={}).json()["collection_id"]
        r = sam.put(
            "/api/v1/me/collection-preferences", json={"defaults": {"mode": "future", "notify": False}}
        )
        assert r.status_code == 200 and r.json()["defaults"] == {"mode": "future", "notify": False}
        got = sam.get(f"/api/v1/artists/{band.id}/monitoring").json()
        assert got["settings"]["mode"] == {"value": "future", "source": "library"}
        assert got["settings"]["notify"] == {"value": False, "source": "library"}
        db.expire_all()
        assert db.get(Collection, uuid.UUID(cid)).monitoring == "future"  # type: ignore[union-attr]
        profile = sam.post(
            "/api/v1/collection-profiles", json={"name": "Mine", "settings": {"mode": "completionist"}}
        )
        assert profile.status_code == 201, profile.text
        pid = profile.json()["id"]
        r = sam.patch(f"/api/v1/artists/{band.id}/monitoring", json={"profile_id": pid})
        assert r.json()["settings"]["mode"] == {"value": "completionist", "source": "profile"}
        assert r.json()["profile"]["id"] == pid
        assert db.get(Collection, uuid.UUID(cid)).profile_id == uuid.UUID(pid)  # type: ignore[union-attr]
        r = sam.patch(f"/api/v1/artists/{band.id}/monitoring", json={"profile_id": None})
        assert r.json()["settings"]["mode"]["source"] == "library" and r.json()["profile"] is None
        # someone else's personal profile can't be used
        lea_c, lea = _as(app, "lea")
        try:
            r = lea.post(f"/api/v1/artists/{band.id}/monitor", json={"profile_id": pid})
            assert r.status_code == 404
        finally:
            lea_c.__exit__(None, None, None)
    finally:
        sam_c.__exit__(None, None, None)


def _group(db: Session, title: str, by: Artist, *, date: str | None = None, mb: bool = False,
           owned: Album | None = None) -> tuple[ReleaseGroup, ReleaseEdition]:  # fmt: skip
    group = ReleaseGroup(title=title, title_key=title.lower(), artist_id=by.id, artist_name=by.name,
                         primary_type="album", first_release_date=date,
                         first_release_year=int(date[:4]) if date else None,
                         musicbrainz_release_group_id=uuid.uuid4() if mb else None)  # fmt: skip
    db.add(group)
    db.flush()
    edition = ReleaseEdition(release_group_id=group.id, album_id=owned.id if owned else None, title=title,
                             release_date=date)  # fmt: skip
    db.add(edition)
    db.commit()
    return group, edition


def test_monitor_releases(app: Any, people: dict[str, Any], db: Session) -> None:
    turn_on(people["admin"])
    band = artist(db)
    first, second, loose = album(db, "First", band), album(db, "Second", band), album(db, "Loose", band)
    group, edition = _group(db, "First", band, date="2020-01-01", mb=True, owned=first)
    _group(db, "Second", band, owned=second)
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.post(f"/api/v1/albums/{first.id}/monitor", json={})
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["kind"] == "release_group" and body["release_group_id"] == str(group.id)
        assert body["edition_id"] == str(edition.id) and body["monitoring"] == "selected"
        got = sam.get(f"/api/v1/albums/{first.id}/monitoring").json()
        assert (
            got["monitored"] and got["preferred_edition_id"] == str(edition.id) and got["mode"] == "selected"
        )
        assert got["settings"]["mode"] == {"value": "selected", "source": "release"}
        # the monitored release group is refreshed soon (its MusicBrainz reference is created)
        ref = db.scalar(
            select(ExternalCatalogReference).where(ExternalCatalogReference.release_group_id == group.id)
        )
        assert ref is not None and ref.kind == "release_group" and ref.next_refresh_at is not None
        # monitoring again updates the same collection
        again = sam.post(f"/api/v1/albums/{first.id}/monitor", json={"mode": "full"}).json()
        assert again["id"] == body["id"] and again["monitoring"] == "full"
        assert sam.post(f"/api/v1/albums/{first.id}/monitor", json={"mode": "studio"}).status_code == 422
        listed = sam.get("/api/v1/me/monitored-releases").json()["items"]
        assert [(i["name"], i["album_id"], i["mode"]) for i in listed] == [("First", str(first.id), "full")]
        # no release group known yet: the album itself is monitored
        loose_body = sam.post(f"/api/v1/albums/{loose.id}/monitor", json={}).json()
        assert loose_body["kind"] == "release" and loose_body["album_id"] == str(loose.id)
        people["admin"].put("/api/v1/settings/collections", json={
            **people["admin"].get("/api/v1/settings/collections").json(), "max_monitored_releases_per_user": 2})  # fmt: skip
        r = sam.post(f"/api/v1/albums/{second.id}/monitor", json={})
        assert (
            r.status_code == 409
            and r.json()["error"]["details"]["limit"] == "max_monitored_releases_per_user"
        )
        assert sam.delete(f"/api/v1/albums/{first.id}/monitor").status_code == 204
        db.expire_all()
        collection = db.get(Collection, uuid.UUID(body["id"]))
        assert (
            collection is not None and collection.state == "archived" and collection.monitoring == "disabled"
        )
        assert sam.delete(f"/api/v1/albums/{first.id}/monitor").status_code == 404
        assert sam.get(f"/api/v1/albums/{first.id}/monitoring").json()["monitored"] is False
    finally:
        sam_c.__exit__(None, None, None)


def test_upcoming_releases(app: Any, people: dict[str, Any], db: Session) -> None:
    turn_on(people["admin"])
    band, other = artist(db), artist(db, "Other")
    _group(db, "Later", band, date="2099-05-01")
    _group(db, "Next year", band, date="2099")
    _group(db, "Old", band, date="2001-01-01")
    _group(db, "Not mine", other, date="2099-01-01")
    sam_c, sam = _as(app, "sam")
    try:
        assert sam.get("/api/v1/releases/upcoming").json() == {"items": [], "next_cursor": None}
        sam.post(f"/api/v1/artists/{band.id}/monitor", json={})
        # Sonara Watch's upcoming query since Phase 37 (WX33): a year-only date sorts after the dated releases of its
        # year, not before them
        page = sam.get("/api/v1/releases/upcoming", params={"limit": 1}).json()
        assert [(i["title"], i["date_precision"], i["announced"]) for i in page["items"]] == [
            ("Later", "day", True)
        ]
        assert page["items"][0]["artist_name"] == "Band" and page["items"][0]["editions"] == 1
        rest = sam.get("/api/v1/releases/upcoming", params={"cursor": page["next_cursor"]}).json()
        assert [i["title"] for i in rest["items"]] == ["Next year"] and rest["next_cursor"] is None
        assert rest["items"][0]["date_precision"] == "year"
        assert sam.get("/api/v1/releases/upcoming", params={"cursor": "not-a-cursor"}).status_code == 400
    finally:
        sam_c.__exit__(None, None, None)


def test_personal_preferences(app: Any, people: dict[str, Any], db: Session) -> None:
    sam_c, sam = _as(app, "sam")
    try:
        got = sam.get("/api/v1/me/collection-preferences").json()
        assert got["digest_frequency"] is None and got["effective_digest_frequency"] == "daily"
        assert len(got["events"]) == 13 and all(e["enabled"] for e in got["events"])
        # release news is Sonara Watch's (Phase 37): upcoming releases aren't a Collections choice for a person, and
        # new_release here means new editions of monitored releases
        labels = {e["key"]: e["label"] for e in got["events"]}
        assert (
            "upcoming_release" not in labels
            and labels["new_release"] == "New editions of releases you monitor"
        )
        r = sam.put("/api/v1/me/collection-preferences", json={"events": {"upcoming_release": False}})
        assert r.status_code == 200 and "upcoming_release" not in {e["key"] for e in r.json()["events"]}
        assert got["enrollment"]["enabled"] is False and got["server"]["monitoring_enabled"] is False
        assert (
            got["server"]["monitoring_defaults"]["mode"] == "full" and got["usage"]["monitored_artists"] == 0
        )
        r = sam.put("/api/v1/me/collection-preferences", json={"digest_frequency": "instant",
                                                                "events": {"new_release": False}})  # fmt: skip
        assert r.status_code == 200
        assert (
            r.json()["digest_frequency"] == "instant" and r.json()["effective_digest_frequency"] == "instant"
        )
        assert next(e for e in r.json()["events"] if e["key"] == "new_release")["enabled"] is False
        for bad, field in (({"enrollment": {"enabled": True, "playlist_ids": [str(uuid.uuid4())]}},
                            "enrollment.playlist_ids"),
                           ({"enrollment": {"min_albums": 1}}, "enrollment.min_albums"),
                           ({"events": {"nope": True}}, "events"), ({"digest_frequency": "hourly"}, "digest_frequency")):  # fmt: skip
            r = sam.put("/api/v1/me/collection-preferences", json=bad)
            assert r.status_code == 422 and field in r.json()["error"]["details"]["fields"], (bad, r.text)
        r = sam.put("/api/v1/me/collection-preferences", json={"enrollment": {"enabled": True, "favorites": True,
                                                                               "genres": [" Rock ", "Rock"]}})  # fmt: skip
        assert r.json()["enrollment"]["genres"] == ["Rock"] and r.json()["enrollment"]["favorites"] is True
        # the app's own preferences don't drop these (server-managed)
        prefs = sam.get("/api/v1/me/preferences").json()
        assert (
            sam.put("/api/v1/me/preferences", json={"theme": prefs.get("theme", "dark")}).status_code == 200
        )
        kept = sam.get("/api/v1/me/collection-preferences").json()
        assert kept["digest_frequency"] == "instant" and kept["enrollment"]["favorites"] is True
        # back to the server's default
        r = sam.put("/api/v1/me/collection-preferences", json={"digest_frequency": None})
        assert r.json()["digest_frequency"] is None
    finally:
        sam_c.__exit__(None, None, None)


def _requirement(db: Session, collection: Collection, title: str, *, slot: ReleaseEditionTrack | None = None,
                 source: str = "catalog") -> CollectionRequirement:  # fmt: skip
    row = CollectionRequirement(collection_id=collection.id, requirement_key=f"k:{title}", identity_key=f"pos:{collection.id}:{title}",
                                kind="edition_track", title=title, source=source,
                                edition_id=slot.edition_id if slot else None, edition_track_id=slot.id if slot else None)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def test_exclusions_rules_and_decisions(app: Any, people: dict[str, Any], db: Session) -> None:
    from sonara.services.collections import completeness, exclusions
    from sonara.services.collections.base import NotSupported

    band = artist(db)
    group, edition = _group(db, "Album", band, date="2020-01-01")
    slots = []
    for n, (title, bonus) in enumerate(
        (("Song", False), ("Song (Karaoke Version)", False), ("Extra", True)), 1
    ):
        slot = ReleaseEditionTrack(
            edition_id=edition.id, position=n, title=title, is_bonus=bonus, identity_key=f"p{n}"
        )
        db.add(slot)
        slots.append(slot)
    db.commit()
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.post("/api/v1/collections", json={"kind": "release_group", "name": "Album", "definition": {
            "release_group_id": str(group.id), "exclusions": {"presets": ["karaoke"]}}})  # fmt: skip
        assert r.status_code == 201, r.text
        assert r.json()["definition"]["exclusions"] == {"presets": ["karaoke"]}
        bad = sam.patch(f"/api/v1/collections/{r.json()['id']}", json={"definition": {
            "release_group_id": str(group.id), "exclusions": {"presets": ["everything"]}}})  # fmt: skip
        assert bad.status_code == 422 and "definition.exclusions" in bad.json()["error"]["details"]["fields"]
        collection = db.get(Collection, uuid.UUID(r.json()["id"]))
        assert collection is not None
        song, karaoke, extra = (_requirement(db, collection, s.title, slot=s) for s in slots)
        by_hand = _requirement(db, collection, "Mine (Karaoke)", source="user")
        db.commit()
        assert exclusions.evaluate(db, collection) == 1
        db.commit()
        assert (karaoke.state, karaoke.exclusion_reason) == ("excluded", "preset:karaoke")
        assert (
            song.state == "eligible" and extra.state == "eligible"
        )  # not monitored: no mode rules (bonus stays)
        assert by_hand.state == "eligible"  # rules never touch requirements a person added
        base = f"/api/v1/collections/{collection.id}/requirements/actions"
        r = sam.post(base, json={"requirement_ids": [str(karaoke.id)], "action": "restore"})
        assert r.json()["items"] == [
            {"requirement_id": str(karaoke.id), "ok": True, "state": "eligible", "message": None}
        ]
        db.expire_all()
        assert exclusions.evaluate(db, collection) == 0  # a person's decision is kept
        assert karaoke.state == "eligible" and karaoke.decided_by_id == user(db, "sam").id
        r = sam.post(base, json={"requirement_ids": [str(song.id), str(uuid.uuid4())], "action": "exclude",
                                 "reason": "duplicate"})  # fmt: skip
        assert [i["ok"] for i in r.json()["items"]] == [True, False]
        r = sam.post(base, json={"requirement_ids": [str(extra.id)], "action": "ignore"})
        assert r.json()["items"][0]["state"] == "ignored"
        db.expire_all()
        assert (song.state, song.exclusion_reason, extra.state) == ("excluded", "duplicate", "ignored")
        assert sam.post(base, json={"requirement_ids": [str(song.id)], "action": "delete"}).status_code == 422
        actions = set(
            db.scalars(
                select(CollectionHistory.action).where(CollectionHistory.collection_id == collection.id)
            )
        )
        assert {"requirement_excluded", "requirement_restored"} <= actions
        # excluded and ignored requirements leave the denominator
        eligible = db.scalar(select(func.count()).select_from(CollectionRequirement).where(
            CollectionRequirement.collection_id == collection.id, CollectionRequirement.state == "eligible"))  # fmt: skip
        assert eligible == 2
        try:
            completeness.recompute(db, collection)
        except NotSupported:  # B1 computes the statistics; checked at integration
            pass
        else:
            db.refresh(collection)
            assert collection.eligible_count == 2
        # view-only people can't decide
        lea_c, lea = _as(app, "lea")
        try:
            assert (
                lea.post(base, json={"requirement_ids": [str(song.id)], "action": "restore"}).status_code
                == 404
            )
        finally:
            lea_c.__exit__(None, None, None)
    finally:
        sam_c.__exit__(None, None, None)


def test_follow_remembers_the_musicbrainz_artist(app: Any, people: dict[str, Any], db: Session) -> None:
    band = artist(db)
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.post("/api/v1/me/following", json={"artist_id": str(band.id)})
        assert r.status_code == 201
        again = sam.post("/api/v1/me/following", json={"name": "band"})
        assert again.json()["id"] == r.json()["id"]
        follow = db.get(FollowedArtist, uuid.UUID(r.json()["id"]))
        assert (
            follow is not None
            and follow.musicbrainz_artist_id == band.musicbrainz_id
            and follow.monitoring == "disabled"
        )
        assert sam.delete(f"/api/v1/me/following/{follow.id}").status_code == 204
    finally:
        sam_c.__exit__(None, None, None)
