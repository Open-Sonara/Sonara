"""Sonara Watch (Phase 37, WP): monitoring profiles (effective settings with their sources, administrator limits
winning, the person's default profile, copying an official), the release and monitoring target entities, Watch's
Flow actions delegating to the services their routes call (with the person's permissions, unbuilt parts failing
honestly), recursion protection and personal events, Rewind's Watch cards from fixtures, and the privacy export and
delete of a person's Watch data."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    CollectionHistory,
    CollectionJob,
    CollectionProfile,
    Favorite,
    FlowExecution,
    FollowedArtist,
    ListeningEvent,
    MonitoringTarget,
    MusicVideo,
    Playlist,
    ReleaseEdition,
    ReleaseGroup,
    ReleaseReminder,
    Role,
    RolePermission,
    User,
    UserPreferences,
    WatchCalendarFeed,
    WatchInboxState,
    WatchNotificationLedger,
    WatchVideoDiscovery,
)
from sonara.services import hooks
from sonara.services.collections import monitoring
from sonara.services.flow.entities import Entities
from sonara.services.rewind import report as rewind_report
from sonara.services.watch import clock, insights, preferences
from sonara.services.watch import profiles as watch_profiles
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import build_library, make_user, one_action
from tests.integration.flow_helpers import create, drain, graph, node

pytestmark = pytest.mark.integration
API = "/api/v1"
PROFILES = f"{API}/collection-profiles"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _user(db: Session, name: str) -> User:
    found = db.scalar(select(User).where(User.username == name))
    assert found is not None
    return found


def _profile(db: Session, owner: User, name: str, settings: dict[str, Any], **kw: Any) -> CollectionProfile:
    row = CollectionProfile(owner_id=owner.id, created_by_id=owner.id, scope="personal", name=name,
                            settings=settings, origin="user", **kw)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _artist(db: Session, name: str = "Nova Lines") -> Artist:
    row = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=uuid.uuid4())
    db.add(row)
    db.flush()
    return row


def _group(db: Session, title: str, *, artist: Artist | None = None, day: str | None = None,
           precision: str = "day", lifecycle: str = "announced", **kw: Any) -> ReleaseGroup:  # fmt: skip
    row = ReleaseGroup(title=title, title_key=title.lower(), artist_id=artist.id if artist else None,
                       artist_name=artist.name if artist else None, first_release_date=day, date_precision=precision,
                       lifecycle=lifecycle, primary_type=kw.pop("primary_type", "album"), **kw)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _follow(db: Session, user: User, artist: Artist | None = None, **kw: Any) -> FollowedArtist:
    name = artist.name if artist else kw.pop("name", "Someone")
    row = FollowedArtist(user_id=user.id, name=name, name_key=name.lower(), artist_id=artist.id if artist else None,
                         followed=kw.pop("followed", True), followed_at=kw.pop("followed_at", utcnow()), **kw)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _target(db: Session, user: User, kind: str = "label", **kw: Any) -> MonitoringTarget:
    row = MonitoringTarget(user_id=user.id, kind=kind, ref_provider="musicbrainz",
                           ref_kind={"composition": "work"}.get(kind, kind), ref_external_id=str(uuid.uuid4()),
                           name=kw.pop("name", f"A {kind}"), **kw)  # fmt: skip
    db.add(row)
    db.flush()
    return row


class Recorder:
    """A stand-in for another builder's service function: records its calls (people as ids), returns
    ``result(...)``."""

    def __init__(self, result: Any = None) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.result = result

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        # people by id: the step's session is gone once the step finishes
        self.calls.append((tuple(a.id if isinstance(a, User) else a for a in args), kwargs))
        return self.result(*args, **kwargs) if callable(self.result) else self.result


# --- monitoring profiles -------------------------------------------------------------------------------------------


def test_copy_an_official_profile_and_edit_it(admin: ApiClient, client: TestClient, db: Session) -> None:
    sam, _ = make_user(admin, client, "sam")
    lea, _ = make_user(admin, client, "lea", ["library_manager"])
    kid, _ = make_user(admin, client, "kid", ["restricted"])
    officials = {p["official_key"]: p for p in sam.get(PROFILES).json()["items"]}
    release_day = officials["release_day_collector"]
    assert release_day["settings"]["actions"]["album"] == "auto" and not release_day["editable"]
    r = sam.post(f"{PROFILES}/{release_day['id']}/copy", json={})
    assert r.status_code == 201, r.text
    mine = r.json()
    assert (mine["name"], mine["scope"], mine["editable"], mine["official_key"]) == (
        "Release Day Collector (copy)", "personal", True, None)  # fmt: skip
    assert mine["settings"] == release_day["settings"]
    r = sam.patch(f"{PROFILES}/{mine['id']}", json={"name": "My release days", "settings": {
        **mine["settings"], "actions": {"album": "ask", "single": "notify"}, "reminder_offsets": [3, 0],
        "version_types": ["cover"]}})  # fmt: skip
    assert r.status_code == 200, r.text
    edited = r.json()["settings"]
    assert edited["actions"] == {"album": "ask", "single": "notify"} and edited["versions"] == ["cover"]
    assert edited["reminder_offsets"] == [3, 0]
    # the official stays as it was; another person can't see or copy the copy; a restricted person can't copy
    assert sam.get(f"{PROFILES}/{release_day['id']}").json()["settings"]["actions"]["album"] == "auto"
    assert lea.post(f"{PROFILES}/{mine['id']}/copy", json={}).status_code == 404
    assert kid.post(f"{PROFILES}/{release_day['id']}/copy", json={}).status_code == 403
    r = sam.post(f"{PROFILES}/{mine['id']}/copy", json={"name": "Again"})
    assert r.status_code == 201 and r.json()["name"] == "Again"
    # Watch's keys in the editor's options
    options = sam.get(f"{PROFILES}/options").json()["watch"]
    assert "album" in options["action_types"] and options["actions"] == ["auto", "ask", "wishlist", "notify",
                                                                         "ignore"]  # fmt: skip
    assert options["defaults"]["video_policy"] == "notify" and options["defaults"]["actions"] == {}


def test_a_copy_of_a_profile_that_needs_review_needs_review(admin: ApiClient, client: TestClient,
                                                            db: Session) -> None:  # fmt: skip
    make_user(admin, client, "sam")
    sam_user = _user(db, "sam")
    imported = _profile(
        db, sam_user, "Imported", {"mode": "full", "storage": {"replicate": True}}, needs_review=True
    )
    db.commit()
    copied = watch_profiles.copy(db, sam_user, imported.id)
    assert copied.needs_review is True and copied.settings == {"mode": "full", "storage": {"replicate": True}}


def test_effective_settings_follow_the_chain_and_admin_limits_win(admin: ApiClient, client: TestClient,
                                                                  db: Session) -> None:  # fmt: skip
    sam, _ = make_user(admin, client, "sam")
    lea, _ = make_user(admin, client, "lea", ["library_manager"])
    sam_user, lea_user = _user(db, "sam"), _user(db, "lea")
    wanted = {"acquisition_mode": "auto", "actions": {"album": "auto", "single": "ask", "cover": "wishlist"},
              "video_policy": "acquire", "max_acquisitions_per_week": 30, "reminder_offsets": [5]}  # fmt: skip
    default = _profile(db, sam_user, "Everything", wanted)
    lea_default = _profile(db, lea_user, "Everything", wanted)
    preferences.update(db, sam_user, {"default_profile_id": default.id})
    preferences.update(db, lea_user, {"default_profile_id": lea_default.id})
    db.commit()

    # sam can't request acquisitions: everything automatic becomes a wishlist entry, and says why
    out = sam.get(f"{PROFILES}/effective").json()
    eff = out["settings"]
    assert out["profile_id"] == str(default.id)
    assert eff["acquisition_mode"] == {"value": "wishlist", "source": "default_profile",
                                       "limited": "acquisition_permission"}  # fmt: skip
    assert eff["actions"]["value"] == {"album": "wishlist", "cover": "wishlist", "single": "wishlist"}
    assert eff["actions"]["limited"] == "acquisition_permission"
    assert eff["video_policy"] == {"value": "wishlist", "source": "default_profile",
                                   "limited": "acquisition_permission"}  # fmt: skip
    # the profile's offsets win over the person's Watch preferences (the library level)
    assert eff["reminder_offsets"] == {"value": [5], "source": "default_profile"}
    assert eff["reminders"] == {"value": True, "source": "library"}
    assert eff["max_versions"] == eff["max_versions_per_composition"]  # Watch's name too
    assert [e["level"] for e in out["chain"]] == ["default_profile", "library", "server"]
    # lea may request, but automatic acquisition is off on the server: ask, never auto
    eff = lea.get(f"{PROFILES}/effective").json()["settings"]
    assert eff["acquisition_mode"] == {"value": "ask", "source": "default_profile",
                                       "limited": "auto_acquire_disabled"}  # fmt: skip
    assert eff["actions"]["value"] == {"album": "ask", "cover": "wishlist", "single": "ask"}
    assert (
        eff["video_policy"]["value"] == "wishlist"
        and eff["video_policy"]["limited"] == "auto_acquire_disabled"
    )
    # the administrator lowers the weekly cap below the profile's: the server wins
    settings = admin.get(f"{API}/settings/collections").json()
    r = admin.put(f"{API}/settings/collections", json={**settings, "auto_acquire_enabled": True,
                                                       "max_auto_acquisitions_per_user_week": 10})  # fmt: skip
    assert r.status_code == 200, r.text
    eff = lea.get(f"{PROFILES}/effective").json()["settings"]
    assert eff["acquisition_mode"] == {"value": "auto", "source": "default_profile"}
    assert eff["actions"]["value"]["album"] == "auto" and eff["video_policy"]["value"] == "acquire"
    assert eff["max_acquisitions_per_week"] == {
        "value": 10,
        "source": "default_profile",
        "limited": "server_limit",
    }

    # a follow: its overrides, then its profile, then the default
    artist = _artist(db)
    follow_profile = _profile(db, sam_user, "Albums only", {"release_types": ["album"], "notify": False})
    follow = _follow(
        db, sam_user, artist, profile_id=follow_profile.id, overrides={"actions": {"album": "notify"}}
    )
    target = _target(db, sam_user, priority=5, acquisition_mode="suggest")
    db.commit()
    out = sam.get(f"{PROFILES}/effective", params={"follow_id": str(follow.id)}).json()
    eff = out["settings"]
    assert out["subject"]["kind"] == "follow" and out["profile_id"] == str(follow_profile.id)
    assert eff["actions"]["value"]["album"] == "notify" and eff["actions"]["source"] == "follow"
    assert eff["release_types"] == {"value": ["album"], "source": "follow_profile"}
    assert eff["notify"]["value"] is False and eff["acquisition_mode"]["source"] == "default_profile"
    assert watch_profiles.action_for(watch_profiles.resolve(db, sam_user, follow=follow), "ep") == "notify"
    # a target's own columns: priority and its acquisition mode (suggest caps every action at notify)
    eff = sam.get(f"{PROFILES}/effective", params={"target_id": str(target.id)}).json()["settings"]
    assert eff["refresh_priority"] == {"value": 5, "source": "target"}
    assert eff["acquisition_mode"]["value"] == "suggest" and eff["acquisition_mode"]["source"] == "target"
    assert (
        set(eff["actions"]["value"].values()) == {"notify"}
        and eff["actions"]["limited"] == "acquisition_mode"
    )
    # other people's follows and targets are private; one id at a time
    assert lea.get(f"{PROFILES}/effective", params={"follow_id": str(follow.id)}).status_code == 404
    assert lea.get(f"{PROFILES}/effective", params={"target_id": str(target.id)}).status_code == 404
    both = {"follow_id": str(follow.id), "target_id": str(target.id)}
    assert sam.get(f"{PROFILES}/effective", params=both).status_code == 422
    # Collections' own effective settings get the person's default profile as a level too
    eff_c = monitoring.effective_for_follow(db, sam_user, None)
    assert eff_c["acquisition_mode"].source == "default_profile"
    # a profile that needs review is skipped (and said so)
    review = _profile(db, sam_user, "Imported", {"release_types": ["single"]}, needs_review=True)
    follow.profile_id = review.id
    db.commit()
    out = sam.get(f"{PROFILES}/effective", params={"follow_id": str(follow.id)}).json()
    assert {"level": "follow_profile", "skipped": "needs_review"}.items() <= next(
        e for e in out["chain"] if e["level"] == "follow_profile").items()  # fmt: skip
    assert out["settings"]["release_types"]["source"] != "follow_profile"


def test_a_new_default_profile_reresolves_what_the_person_monitors(admin: ApiClient, client: TestClient,
                                                                    db: Session) -> None:  # fmt: skip
    from sonara.models import SmartPlaylist

    sam, _ = make_user(admin, client, "sam")
    sam_user = _user(db, "sam")
    follow = _follow(db, sam_user, _artist(db), monitoring="future", overrides={"mode": "future"})
    quiet = _profile(db, sam_user, "Quiet", {"notify": False, "release_types": ["album"]})
    db.commit()
    assert follow.notify is True
    r = sam.put(f"{API}/watch/preferences", json={"default_profile_id": str(quiet.id)})
    assert r.status_code == 200, r.text
    db.expire_all()
    stored = db.get(FollowedArtist, follow.id)
    assert stored is not None and stored.notify is False and stored.release_types == ["album"]
    assert stored.monitoring == "future"  # the person's own choice stays
    # back to no default profile: the library defaults again
    assert sam.put(f"{API}/watch/preferences", json={"default_profile_id": None}).status_code == 200
    db.expire_all()
    stored = db.get(FollowedArtist, follow.id)
    assert stored is not None and stored.notify is True

    # generated playlists turned on or off in the preferences follow at once (off: kept as ordinary smart playlists)
    r = sam.put(f"{API}/watch/preferences", json={"generated_playlists": {"new_releases": True}})
    assert r.status_code == 200, r.text
    made = db.scalar(select(SmartPlaylist).where(SmartPlaylist.generated_for_id == sam_user.id,
                                                 SmartPlaylist.generator == "new_releases"))  # fmt: skip
    assert made is not None
    playlist_id = made.playlist_id
    assert (
        sam.put(f"{API}/watch/preferences", json={"generated_playlists": {"new_releases": False}}).status_code
        == 200
    )
    db.expire_all()
    kept = db.scalar(select(SmartPlaylist).where(SmartPlaylist.playlist_id == playlist_id))
    assert kept is not None and kept.generator is None and db.get(Playlist, playlist_id) is not None
    # Release Radar the same way
    assert sam.put(f"{API}/watch/preferences", json={"radar": {"enabled": True}}).status_code == 200
    radar_row = db.scalar(select(SmartPlaylist).where(SmartPlaylist.generated_for_id == sam_user.id,
                                                      SmartPlaylist.generator == "release_radar"))  # fmt: skip
    assert radar_row is not None
    radar_playlist = radar_row.playlist_id
    assert sam.put(f"{API}/watch/preferences", json={"radar": {"enabled": False}}).status_code == 200
    db.expire_all()
    kept = db.scalar(select(SmartPlaylist).where(SmartPlaylist.playlist_id == radar_playlist))
    assert kept is not None and kept.generator is None


# --- the release and monitoring target entities --------------------------------------------------------------------


def test_release_and_target_entities(admin: ApiClient, client: TestClient, db: Session) -> None:
    make_user(admin, client, "sam")
    make_user(admin, client, "lea", ["library_manager"])
    make_user(admin, client, "kid", ["restricted"])
    sam_user, lea_user, kid_user = _user(db, "sam"), _user(db, "lea"), _user(db, "kid")
    artist = _artist(db)
    soon = (clock.today_for(db, sam_user) + timedelta(days=3)).isoformat()
    group = _group(db, "Neon Rain", artist=artist, day=soon, date_confidence="official", genres=["synthwave"],
                   secondary_types=["live"])  # fmt: skip
    vague = _group(db, "Someday", artist=artist, day="2031-04", precision="month", lifecycle="unconfirmed",
                   date_confidence="unconfirmed")  # fmt: skip
    _follow(db, sam_user, artist)
    target = _target(db, sam_user, "composition", state="paused", priority=2)
    db.commit()
    seen = Entities(db, sam_user).get("release", group.id)
    assert seen is not None
    assert (seen["title"], seen["type"], seen["release_date"], seen["date_precision"]) == ("Neon Rain", "live", soon,
                                                                                         "day")  # fmt: skip
    assert seen["types"] == ["album", "live"] and seen["upcoming"] is True and seen["confirmed"] is True
    assert (seen["days_until"], seen["followed"], seen["monitored"], seen["in_library"]) == (
        3,
        True,
        False,
        False,
    )
    other = Entities(db, sam_user).get("release", vague.id)
    assert other is not None and other["days_until"] is None and other["release_date"] == "2031-04"
    assert other["confirmed"] is False
    # lea doesn't follow the artist; a person without collections.use doesn't see releases at all
    assert Entities(db, lea_user).get("release", group.id)["followed"] is False  # type: ignore[index]
    assert Entities(db, kid_user).get("release", group.id) is None
    # the release routes' visibility rule: a release whose every edition is explicit is hidden from someone who
    # hides explicit music (collections.use alone isn't enough)
    rough, clean = _group(db, "Rough", day=soon), _group(db, "Clean", day=soon)
    db.add(ReleaseEdition(release_group_id=rough.id, title="Rough", edition_kinds=["explicit"]))
    db.add(ReleaseEdition(release_group_id=clean.id, title="Clean", edition_kinds=["explicit"]))
    db.add(ReleaseEdition(release_group_id=clean.id, title="Clean (clean)", edition_kinds=["clean"]))
    lea_user.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    assert Entities(db, lea_user).get("release", rough.id) is None
    assert Entities(db, lea_user).get("release", clean.id) is not None  # one edition isn't explicit
    assert Entities(db, sam_user).get("release", rough.id) is not None
    # a monitoring target is its owner's only (and system workflows')
    assert Entities(db, sam_user).get("monitoring_target", target.id)["paused"] is True  # type: ignore[index]
    assert Entities(db, lea_user).get("monitoring_target", target.id) is None
    assert Entities(db, None).get("monitoring_target", target.id) is not None
    # the artist entity's followed field reads only follows (not monitoring alone)
    assert Entities(db, sam_user).get("artist", artist.id)["followed"] is True  # type: ignore[index]


# --- Flow actions --------------------------------------------------------------------------------------------------


def _view(**kw: Any) -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), **kw)


def test_actions_delegate_to_the_services_their_routes_call(admin: ApiClient, client: TestClient, db: Session,
                                                            dispatched: list[Any],
                                                            monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.watch import inbox, monitors, reminders, targets

    sam, sam_id = make_user(admin, client, "sam")
    sam_user = _user(db, "sam")
    artist = _artist(db)
    group = _group(db, "Neon Rain", artist=artist, day="2031-05-01")
    mine = _target(db, sam_user)
    db.commit()

    follow = Recorder(lambda db_, user, identity, **kw: _view(artist_id=identity.artist_id, followed=True,
                                                              monitoring="disabled"))  # fmt: skip
    monkeypatch.setattr(monitors, "follow", follow)
    step = one_action(sam, dispatched, "action.watch.follow_artist", artist_id=str(artist.id))
    assert step["state"] == "completed", step
    (_, user, identity), kw = follow.calls[0]
    assert (
        user == sam_user.id and identity.artist_id == artist.id and kw == {"monitor": False, "settings": None}
    )
    assert step["output"]["artist_id"] == str(artist.id) and step["output"]["followed"] is True

    watched = Recorder(_view())
    monkeypatch.setattr(monitors, "monitor_release", watched)
    step = one_action(sam, dispatched, "action.watch.monitor_release", release_group_id=str(group.id),
                      acquisition_mode="ask")  # fmt: skip
    assert step["state"] == "completed", step
    assert watched.calls[0][0][2] == group.id and watched.calls[0][0][3]["acquisition_mode"] == "ask"

    made = Recorder(lambda db_, user, data, **kw: _view(name=data.get("name") or "Song"))
    monkeypatch.setattr(targets, "create", made)
    composition = uuid.uuid4()
    step = one_action(sam, dispatched, "action.watch.monitor_composition", composition_id=str(composition),
                      version_types=["cover"], min_confidence=0.8)  # fmt: skip
    assert step["state"] == "completed", step
    assert made.calls[0][0][2] == {"kind": "composition", "subject": {"composition_id": str(composition)},
                                   "filters": {"types": ["cover"], "min_confidence": 0.8}}  # fmt: skip
    assert made.calls[0][1] == {"origin": "flow"}  # targets a workflow makes say so
    step = one_action(sam, dispatched, "action.watch.create_search", name="Synthwave EPs",
                      filters='{"genre": "synthwave", "types": ["ep"]}')  # fmt: skip
    assert step["state"] == "completed", step
    assert made.calls[1][0][2]["kind"] == "search" and made.calls[1][0][2]["filters"]["genre"] == "synthwave"

    reminded = Recorder(lambda db_, user, rg, **kw: [_view(), _view()])
    monkeypatch.setattr(reminders, "create", reminded)
    step = one_action(sam, dispatched, "action.watch.create_reminder", release_group_id=str(group.id),
                      offsets="0, 7, 1")  # fmt: skip
    assert step["state"] == "completed" and step["output"]["count"] == 2, step
    assert reminded.calls[0][1] == {"offsets": [7, 1, 0], "origin": "flow"}

    wished = Recorder({"wishlist_id": "x"})
    monkeypatch.setattr(inbox, "act", wished)
    step = one_action(sam, dispatched, "action.watch.discovery_wishlist", item_key=f"rg:{group.id}")
    assert step["state"] == "completed", step
    assert wished.calls[0][0][2:] == (f"rg:{group.id}", "wishlist")

    paused = Recorder(lambda db_, user, target_id: _view(state="paused"))
    monkeypatch.setattr(targets, "pause", paused)
    step = one_action(sam, dispatched, "action.watch.pause", what="target", target_id=str(mine.id))
    assert step["state"] == "completed" and step["output"]["state"] == "paused", step
    # another person's target is not found (and never reaches the service)
    lea, _ = make_user(admin, client, "lea", ["library_manager"])
    step = one_action(lea, dispatched, "action.watch.pause", what="target", target_id=str(mine.id))
    assert step["error"]["code"] == "not_found" and len(paused.calls) == 1
    # a refresh answers with the service's job
    refreshed = Recorder({"checked_at": "now"})
    monkeypatch.setattr(targets, "refresh", refreshed)
    step = one_action(sam, dispatched, "action.watch.refresh", what="target", target_id=str(mine.id))
    assert step["state"] == "completed" and step["output"]["state"] == "recently_checked", step

    # apply a profile as the default for real: stored in the person's Watch preferences
    official = next(
        p["id"] for p in sam.get(PROFILES).json()["items"] if p["official_key"] == "casual_listener"
    )
    step = one_action(sam, dispatched, "action.watch.apply_profile", what="default", profile_id=official)
    assert step["state"] == "completed", step
    db.expire_all()
    assert preferences.get(db, sam_user).default_profile_id == uuid.UUID(official)
    assert sam_id


def test_unbuilt_parts_and_missing_permissions_fail_honestly(admin: ApiClient, client: TestClient, db: Session,
                                                             dispatched: list[Any],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.watch import monitors
    from sonara.services.watch.base import NotSupported

    sam, _ = make_user(admin, client, "sam")
    group = _group(db, "Neon Rain", day="2031-05-01")
    db.commit()

    def unbuilt(*args: Any, **kwargs: Any) -> Any:
        raise NotSupported("Monitoring releases")

    # a part of Watch not on this server: the step says so (patched, so it holds once every part is built)
    monkeypatch.setattr(monitors, "monitor_release", unbuilt)
    step = one_action(sam, dispatched, "action.watch.monitor_release", release_group_id=str(group.id))
    assert step["error"]["code"] == "not_supported", step
    # a release nobody can see: not found before any service is asked
    step = one_action(sam, dispatched, "action.watch.create_reminder", release_group_id=str(uuid.uuid4()))
    assert step["error"]["code"] == "not_found", step
    # nor one the person's content restrictions hide (every edition explicit, explicit music hidden)
    rough = _group(db, "Rough", day="2031-05-01")
    db.add(ReleaseEdition(release_group_id=rough.id, title="Rough", edition_kinds=["explicit"]))
    _user(db, "sam").restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    for kind in ("action.watch.create_reminder", "action.watch.monitor_release"):
        step = one_action(sam, dispatched, kind, release_group_id=str(rough.id))
        assert step["error"]["code"] == "not_found", step
    # without collections.use, monitoring actions fail with permission_missing
    user_role = db.scalar(select(Role).where(Role.code == "user"))
    assert user_role is not None
    db.execute(delete(RolePermission).where(RolePermission.role_id == user_role.id,
                                            RolePermission.permission_code == "collections.use"))  # fmt: skip
    db.commit()
    try:
        step = one_action(sam, dispatched, "action.watch.monitor_release", release_group_id=str(group.id))
        assert step["error"]["code"] == "permission_missing", step
        step = one_action(sam, dispatched, "action.watch.report", period="week")
        assert step["error"]["code"] == "permission_missing", step
        # a reminder needs only library.stream, as its route does (the release isn't looked up as a Collections one)
        step = one_action(sam, dispatched, "action.watch.create_reminder", release_group_id=str(group.id),
                          offsets="0")  # fmt: skip
        assert step["state"] == "completed" and step["output"]["count"] == 1, step
    finally:  # roles are seed data the database cleanup keeps: put the grant back
        db.rollback()
        db.add(RolePermission(role_id=user_role.id, permission_code="collections.use"))
        db.commit()


def test_system_workflows_act_for_the_person_they_name(admin: ApiClient, client: TestClient, db: Session,
                                                       dispatched: list[Any]) -> None:  # fmt: skip
    _, kid_id = make_user(admin, client, "kid", ["restricted"])
    group = _group(db, "Neon Rain", day="2031-05-01")
    db.commit()
    # kid may not monitor: the system workflow acting for kid fails, it doesn't act as the administrator
    step = one_action(admin, dispatched, "action.watch.monitor_release", scope="system",
                      release_group_id=str(group.id), as_user=kid_id)  # fmt: skip
    assert step["error"]["code"] == "permission_missing", step
    # a system workflow that doesn't name the person can't be published
    g = graph([node("start", "trigger.manual"), node("act", "action.watch.monitor_release",
                                                     release_group_id=str(group.id))], [("start", "act")])  # fmt: skip
    r = admin.post(f"{API}/flow/workflows", json={"name": "Nobody", "scope": "system", "graph": g})
    assert r.status_code == 201, r.text
    r = admin.post(f"{API}/flow/workflows/{r.json()['id']}/publish")
    assert r.status_code == 422 and r.json()["error"]["details"]["errors"][0]["field"] == "as_user"


def test_monitoring_report_job_keeps_its_origin(admin: ApiClient, client: TestClient, db: Session,
                                                dispatched: list[Any]) -> None:  # fmt: skip
    from sonara.services.collections import jobs

    sam, _ = make_user(admin, client, "sam")
    sam_user = _user(db, "sam")
    artist = _artist(db)
    _follow(db, sam_user, artist)
    soon = (clock.today_for(db, sam_user) + timedelta(days=10)).isoformat()
    upcoming = _group(db, "Neon Rain", artist=artist, day=soon)
    found = _group(db, "Low Tide", artist=artist, day="2025-01-01", lifecycle="released")
    db.add(CollectionHistory(user_id=sam_user.id, action="release_discovered", release_group_id=found.id))
    db.commit()
    step = one_action(sam, dispatched, "action.watch.report", period="week")
    assert step["state"] == "completed", step
    job = db.scalar(select(CollectionJob).where(CollectionJob.kind == "watch_report"))
    assert job is not None and job.job_key == f"watch:report:{sam_user.id}:week"
    assert job.origin is not None and job.origin["workflow_id"] == step["workflow"]["id"]
    assert jobs.run(job.id) == "completed"
    db.expire_all()
    result = db.get(CollectionJob, job.id).result  # type: ignore[union-attr]
    assert [u["title"] for u in result["upcoming"]] == ["Neon Rain"] and upcoming.id
    assert [d["title"] for d in result["discovered"]] == ["Low Tide"]
    assert "1 upcoming release" in result["text"]
    # the person's content restrictions apply (releases.visible_clause): a release whose every edition is explicit
    # is neither listed nor counted for someone who hides explicit music
    from sonara.models import Track, TrackArtist

    track = Track(title="Song", title_normalized="song", available=True, search_text="song")
    db.add(track)
    db.flush()
    db.add(
        TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0)
    )  # the artist is visible
    db.add(ReleaseEdition(release_group_id=found.id, title="Low Tide", edition_kinds=["explicit"]))
    sam_user.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    hidden = insights.report(db, sam_user, "week")
    assert [u["title"] for u in hidden["upcoming"]] == ["Neon Rain"]
    assert hidden["discovered"] == [] and hidden["discovered_count"] == 0
    assert "discovered" not in hidden["text"]


# --- recursion and privacy of events --------------------------------------------------------------------------------


def test_personal_events_reach_only_their_person(admin: ApiClient, client: TestClient, db: Session,
                                                 dispatched: list[Any]) -> None:  # fmt: skip
    sam, _ = make_user(admin, client, "sam")
    lea, _ = make_user(admin, client, "lea", ["library_manager"])
    sam_user = _user(db, "sam")
    g = graph([node("start", "trigger.watch.release_approaching"),
               node("note", "action.notify.in_app", title="Soon", body="{{trigger.title}}")], [("start", "note")])  # fmt: skip
    sam_wf = create(sam, g, name="Mine")
    lea_wf = create(lea, g, name="Hers")
    group = _group(db, "Neon Rain", day="2031-05-01")
    hooks.emit(db, "watch.release_approaching", {"release_group_id": str(group.id), "title": "Neon Rain",
                                                 "days_until": 3}, user_id=sam_user.id)  # fmt: skip
    db.commit()
    drain(dispatched)
    db.expire_all()
    ran = {str(w): n for w, n in db.execute(select(FlowExecution.workflow_id, func.count())
                                            .group_by(FlowExecution.workflow_id)).all()}  # fmt: skip
    assert ran.get(sam_wf["id"]) == 1 and lea_wf["id"] not in ran


def test_watch_actions_cannot_start_their_own_workflow_again(admin: ApiClient, client: TestClient, db: Session,
                                                             dispatched: list[Any],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.watch import reminders

    sam, _ = make_user(admin, client, "sam")
    sam_user = _user(db, "sam")
    group = _group(db, "Neon Rain", day="2031-05-01")
    db.commit()

    def remind(db_: Session, user: User, release_group_id: uuid.UUID, **kw: Any) -> list[Any]:
        hooks.emit(
            db_, "watch.release_approaching", {"release_group_id": str(release_group_id)}, user_id=user.id
        )
        return [_view()]

    monkeypatch.setattr(reminders, "create", remind)
    # an approaching release makes a reminder, whose service announces an approaching release again
    g = graph([node("start", "trigger.watch.release_approaching"),
               node("act", "action.watch.create_reminder", release_group_id="{{trigger.release_group_id}}")],
              [("start", "act")])  # fmt: skip
    wf = create(sam, g, options={"chain_events": True})
    hooks.emit(db, "watch.release_approaching", {"release_group_id": str(group.id)}, user_id=sam_user.id)
    db.commit()
    drain(dispatched)
    db.expire_all()
    executions = list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(wf["id"]))
                                 .order_by(FlowExecution.created_at)))  # fmt: skip
    assert [e.state for e in executions] == ["completed", "skipped"]
    assert executions[1].reason == "loop_prevented"


# --- Rewind --------------------------------------------------------------------------------------------------------


def test_rewind_watch_cards_from_verified_data_only(admin: ApiClient, client: TestClient, db: Session,
                                                    music_dir: Path) -> None:  # fmt: skip
    lib = build_library(admin, db, music_dir)
    make_user(admin, client, "sam")
    make_user(admin, client, "lea", ["library_manager"])
    sam_user, lea_user = _user(db, "sam"), _user(db, "lea")
    today = utcnow().date()  # the windows are UTC days (zone=UTC), whatever the machine's zone
    start, end = today - timedelta(days=30), today
    # nobody used Watch: no section at all
    assert insights.rewind_cards(db, sam_user.id, start, end, zone=UTC) is None
    artist = db.scalar(select(Artist).where(Artist.name == "Band A"))
    assert artist is not None
    released = (today - timedelta(days=5)).isoformat()
    first = _group(
        db, "First", artist=artist, day=released, lifecycle="released", genres=["synthwave", "pop"]
    )
    second = _group(db, "Second", artist=artist, day=released, lifecycle="released", genres=["synthwave"])
    album_id = uuid.UUID(lib["albums"]["First"]["id"])
    db.add(ReleaseEdition(release_group_id=first.id, album_id=album_id, title="First"))
    _follow(db, sam_user, artist, followed_at=utcnow() - timedelta(days=10))
    discovered_at = datetime.combine(today - timedelta(days=6), datetime.min.time(), tzinfo=UTC)
    for group in (first, second):
        db.add(CollectionHistory(user_id=sam_user.id, action="release_discovered", release_group_id=group.id,
                                 created_at=discovered_at))  # fmt: skip
    composition_target = _target(db, sam_user, "composition")
    db.add(CollectionHistory(user_id=sam_user.id, action="target_matched", count=3,
                             details={"target_id": str(composition_target.id)}))  # fmt: skip
    db.add(CollectionHistory(user_id=sam_user.id, action="video_discovered", count=2))
    track = lib["tracks"]["Alpha"]
    db.add(Favorite(user_id=sam_user.id, entity_type="track", entity_id=uuid.UUID(track["id"])))
    played = datetime.combine(today - timedelta(days=4), datetime.min.time(), tzinfo=UTC) + timedelta(
        hours=12
    )
    db.add(ListeningEvent(user_id=sam_user.id, track_id=uuid.UUID(track["id"]), client_event_id="p1",
                          started_at=played, played_ms=60000, counted=True))  # fmt: skip
    db.commit()
    section = insights.rewind_cards(db, sam_user.id, start, end, zone=UTC)
    assert section is not None and set(section) == {"discovery", "acquisition", "playback"}
    cards = {c["type"]: c for part in section.values() for c in part}
    assert cards["watch_artists_followed"]["count"] == 1
    assert cards["watch_releases_discovered"]["count"] == 2
    assert cards["watch_most_active_artist"]["artist"]["name"] == "Band A"
    assert cards["watch_versions_discovered"]["count"] == 3 and cards["watch_videos_discovered"]["count"] == 2
    assert cards["watch_genres"]["genres"][0] == {"genre": "synthwave", "releases": 2}
    assert cards["watch_new_favorites"]["count"] == 1
    assert cards["watch_release_to_listen"]["fastest"]["days"] == 1
    # nothing verified was acquired: no acquisition cards (an unverified row doesn't count)
    assert section["acquisition"] == []
    # a month or year date never counts days
    db.execute(ReleaseGroup.__table__.update().where(ReleaseGroup.id == first.id)
               .values(date_precision="month", first_release_date=released[:7]))  # fmt: skip
    db.commit()
    db.expire_all()
    section = insights.rewind_cards(db, sam_user.id, start, end, zone=UTC)
    assert section is not None
    assert "watch_release_to_listen" not in {c["type"] for c in section["playback"]}
    # someone else's Watch is theirs alone
    assert insights.rewind_cards(db, lea_user.id, start, end, zone=UTC) is None
    # cards the person turned off are left out of the report
    row = db.get(UserPreferences, sam_user.id) or UserPreferences(user_id=sam_user.id)
    row.preferences = {**(row.preferences or {}), "rewind": {"hidden_cards": ["watch_genres", "nope"]}}
    db.merge(row)
    db.commit()
    db.refresh(sam_user)
    assert rewind_report.hidden_cards(sam_user) == {"watch_genres"}
    shown = rewind_report._present(sam_user, {"watch_insights": section})
    assert "watch_genres" not in {c["type"] for c in shown["watch_insights"]["discovery"]}


def test_watch_cards_and_reports_leave_out_what_restrictions_hide(admin: ApiClient, client: TestClient,
                                                                  db: Session) -> None:  # fmt: skip
    make_user(admin, client, "kid")
    kid = _user(db, "kid")
    today = utcnow().date()  # the windows are UTC days (zone=UTC), whatever the machine's zone
    start, end = today - timedelta(days=30), today
    released, soon = (today - timedelta(days=5)).isoformat(), (today + timedelta(days=20)).isoformat()
    mbid = uuid.uuid4()  # an artist the library doesn't have: their releases aren't library content
    clean = _group(db, "Clean", day=released, lifecycle="released", musicbrainz_artist_id=mbid)
    rude = _group(db, "Rude", day=released, lifecycle="released", musicbrainz_artist_id=mbid)
    _group(db, "Soon", day=soon, musicbrainz_artist_id=mbid)
    soon_rude = _group(db, "Soon Rude", day=soon, musicbrainz_artist_id=mbid)
    for group in (rude, soon_rude):  # their only edition is explicit
        db.add(ReleaseEdition(release_group_id=group.id, title=group.title, edition_kinds=["explicit"]))
    _follow(db, kid, name="Nova Lines", musicbrainz_artist_id=mbid)
    at = datetime.combine(today - timedelta(days=6), datetime.min.time(), tzinfo=UTC)
    for group in (clean, rude):
        db.add(CollectionHistory(user_id=kid.id, action="release_discovered", release_group_id=group.id,
                                 created_at=at))  # fmt: skip
    db.commit()

    def seen() -> tuple[int, list[str], list[str]]:
        section = insights.rewind_cards(db, kid.id, start, end, zone=UTC)
        assert section is not None
        cards = {c["type"]: c for part in section.values() for c in part}
        report = insights.report(db, kid, "month")
        return (cards["watch_releases_discovered"]["count"], [g["title"] for g in report["upcoming"]],
                sorted(g["title"] for g in report["discovered"]))  # fmt: skip

    assert seen() == (2, ["Soon", "Soon Rude"], ["Clean", "Rude"])
    kid.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    db.refresh(kid)
    assert seen() == (1, ["Soon"], ["Clean"])


# --- privacy -------------------------------------------------------------------------------------------------------


def test_privacy_export_and_delete(admin: ApiClient, client: TestClient, db: Session) -> None:
    sam, _ = make_user(admin, client, "sam")
    make_user(admin, client, "lea", ["library_manager"])
    sam_user, lea_user = _user(db, "sam"), _user(db, "lea")
    group = _group(db, "Neon Rain", day="2031-05-01")
    video = MusicVideo(title="Neon Rain (Official Video)", source_kind="youtube", source_ref="abc123def45")
    db.add(video)
    db.flush()
    for person in (sam_user, lea_user):
        _follow(db, person, name="Nova Lines")
        _target(db, person)
        db.add(ReleaseReminder(user_id=person.id, release_group_id=group.id, offset_days=1, state="pending"))
        db.add(ReleaseReminder(user_id=person.id, release_group_id=group.id, offset_days=7, state="sent",
                               sent_at=utcnow()))  # fmt: skip
        db.add(
            WatchNotificationLedger(
                user_id=person.id, subject_key=f"rg:{group.id}", event="watch.release_due"
            )
        )
        db.add(WatchInboxState(user_id=person.id, item_key=f"rg:{group.id}", state="dismissed"))
        db.add(
            WatchVideoDiscovery(
                user_id=person.id, music_video_id=video.id, source="artist", state="wishlisted"
            )
        )
        db.add(
            WatchCalendarFeed(
                user_id=person.id, name="Phone", token_hash=uuid.uuid4().bytes * 2, prefix="abc"
            )
        )
        db.add(CollectionHistory(user_id=person.id, action="followed", details={"name": "Nova Lines"}))
        db.add(CollectionHistory(user_id=person.id, action="completed", verified=True))  # not Watch's
        db.add(Playlist(owner_id=person.id, name="Radar snapshot", kind="snapshot", position="a0"))
        preferences.update(db, person, {"reminder_offsets": [2]})
    db.commit()

    data = sam.get(f"{API}/me/export").json()
    watch = data["watch"]
    assert [f["name"] for f in watch["follows"]] == ["Nova Lines"] and len(watch["targets"]) == 1
    assert sorted(r["state"] for r in watch["reminders"]) == ["pending", "sent"]
    assert watch["notifications_sent"][0]["event"] == "watch.release_due"
    assert watch["discovery_inbox"][0]["state"] == "dismissed"
    assert [(v["music_video_id"], v["state"]) for v in watch["video_discoveries"]] == [
        (str(video.id), "wishlisted")
    ]
    feed = watch["calendar_feeds"][0]
    assert feed["name"] == "Phone" and not {"token", "token_hash", "token_encrypted", "prefix"} & set(feed)
    assert [h["action"] for h in watch["history"]] == ["followed"]
    assert watch["preferences"]["reminder_offsets"] == [2]
    assert "secret" not in json.dumps(watch)

    # the history only: what they follow and pending reminders stay
    r = sam.delete(f"{API}/me/watch-data", params={"scope": "history"})
    assert r.status_code == 200, r.text
    deleted = r.json()["deleted"]
    assert (deleted["history"], deleted["reminders"], deleted["notifications_sent"], deleted["discovery_inbox"],
            deleted["video_discoveries"], deleted["radar_snapshots"]) == (1, 1, 1, 1, 1, 1)  # fmt: skip
    db.expire_all()

    def count(model: Any, person: User, *where: Any) -> int:
        return int(
            db.scalar(select(func.count()).select_from(model).where(model.user_id == person.id, *where)) or 0
        )

    assert count(FollowedArtist, sam_user) == 1 and count(ReleaseReminder, sam_user) == 1
    assert count(CollectionHistory, sam_user) == 1  # Collections' own history stays
    assert (
        count(WatchVideoDiscovery, lea_user) == 1 and db.get(MusicVideo, video.id) is not None
    )  # the video stays
    # everything
    r = sam.delete(f"{API}/me/watch-data", params={"scope": "all"})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"]["follows"] == 1 and r.json()["deleted"]["calendar_feeds"] == 1
    db.expire_all()
    for model in (FollowedArtist, MonitoringTarget, ReleaseReminder, WatchCalendarFeed, WatchInboxState,
                  WatchNotificationLedger, WatchVideoDiscovery):  # fmt: skip
        assert count(model, sam_user) == 0, model
        assert count(model, lea_user) >= 1, model  # lea's stay
    assert "watch" not in (db.get(UserPreferences, sam_user.id).preferences or {})  # type: ignore[union-attr]
    assert preferences.get(db, lea_user).reminder_offsets == [2]
    assert sam.delete(f"{API}/me/watch-data", params={"scope": "everything"}).status_code == 422
