"""Sonara Watch (Phase 37) external playlists with a database: each sync's changes (added, removed, reordered, newly
available, metadata changed, replaced, the playlist gone and back) detected, recorded and told only while watched;
the separate discovery playlist kept; the wishlist behaviour and automatic acquisition through the shared limiter;
syncing into your own playlist without ever deleting media; Deezer with recorded answers; TIDAL needing the server's
credentials; Spotify read with each owner's own connection."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Artist,
    DownloadJob,
    Notification,
    Playlist,
    SourceSubscription,
    SourceSyncRun,
    SubscriptionEntry,
    Track,
    TrackArtist,
    User,
    WishlistItem,
)
from sonara.providers import spotify
from sonara.providers.acquisition import youtube
from sonara.providers.acquisition.base import AcquisitionError, CollectionInfo
from sonara.providers.catalog import http
from sonara.services import spotify as spotify_service
from sonara.services import subscriptions
from sonara.services.collections import limits
from sonara.services.watch import clock, events, notify, playlists
from tests.helpers import ApiClient, login
from tests.integration.fakes import PLAYLIST, V1, V2, V3, FakeProvider, grant

pytestmark = pytest.mark.integration

API = "/api/v1"
V4, V5 = "ddddddddddd", "eeeeeeeeeee"
URL = f"https://www.youtube.com/playlist?list={PLAYLIST}"
DEEZER = "https://www.deezer.com/en/playlist/908622995"
SPOTIFY = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
SECOND_URL = (
    "https://www.youtube.com/playlist?list=PLsecondplaylist45"  # the fake provider answers any playlist
)


def set_source(fake: FakeProvider, *ids: str, title: str = "Fresh Finds") -> None:
    fake.collection = CollectionInfo(ref=youtube.playlist(PLAYLIST), title=title, uploader="Me",
                                     entries=[fake.media[i] for i in ids])  # fmt: skip


def run_syncs(db: Session) -> list[str]:
    db.expire_all()
    ids = list(db.scalars(select(SourceSyncRun.id).where(SourceSyncRun.state == "queued")))
    return [subscriptions.run_sync(i) for i in ids]


def sync(api: ApiClient, db: Session, sub_id: str) -> str:
    assert api.post(f"{API}/subscriptions/{sub_id}/sync").status_code in (200, 202)
    [state] = run_syncs(db)
    db.expire_all()
    return state


def slots(api: ApiClient, playlist_id: str) -> list[str]:
    items = api.get(f"{API}/playlists/{playlist_id}/entries").json()["items"]
    return [e["track"]["title"] if e["track"] else f"<{e['unavailable_title']}>" for e in items]


def subscribe(api: ApiClient, url: str = URL, **body: Any) -> dict[str, Any]:
    r = api.post(f"{API}/subscriptions", json={"url": url, "name": "Fresh Finds", **body})
    assert r.status_code == 201, r.text
    return r.json()


def changes(api: ApiClient, sub_id: str) -> list[dict[str, Any]]:
    r = api.get(f"{API}/watch/playlists/external/{sub_id}/changes")
    assert r.status_code == 200, r.text
    return r.json()["items"]  # type: ignore[no-any-return]


def watched(api: ApiClient, sub_id: str) -> dict[str, Any]:
    items = api.get(f"{API}/watch/playlists/external").json()["items"]
    return next(i for i in items if i["subscription_id"] == sub_id)


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _track(db: Session, title: str, artist_name: str) -> Track:
    artist = Artist(name=artist_name, sort_name=artist_name, name_normalized=artist_name.lower())
    db.add(artist)
    db.flush()
    track = Track(title=title, title_normalized=title.lower(), available=True, search_text=title.lower(),
                  duration_ms=200_000, added_at=datetime(2026, 12, 5, tzinfo=UTC))  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    return track


def _entry(db: Session, item_id: str) -> SubscriptionEntry:
    db.expire_all()
    entry = db.scalar(select(SubscriptionEntry).where(SubscriptionEntry.item_id == item_id))
    assert entry is not None
    return entry


def _subscription_notices(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(Notification)
                         .where(Notification.category == "subscriptions", Notification.title.contains("new item"))) or 0)  # fmt: skip


@pytest.fixture
def catalog(fake: FakeProvider) -> FakeProvider:
    fake.add(V1, "Midnight City", uploader="M83 - Topic", artist="M83", track="Midnight City", duration_s=200)
    fake.add(V2, "Nova Lines - Afterglow", uploader="Nova Lines")
    fake.add(V3, "Kestrel - Low Tide (Official Audio)", uploader="Kestrel")
    fake.add(V4, "Aurora Fields - Paper Boats", uploader="Aurora Fields")
    fake.add(V5, "Hollow Pines - Hollow", uploader="Hollow Pines", availability="private")
    return fake


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Watch notifications sent (WN's ``notify.send`` stands in here)."""
    sent: list[dict[str, Any]] = []

    def send(db: Session, user: Any, kind: str, **kw: Any) -> object:
        sent.append({"user_id": getattr(user, "id", user), "kind": kind, **kw})
        return object()

    monkeypatch.setattr(notify, "send", send)
    return sent


@pytest.fixture
def user_events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, uuid.UUID, dict[str, Any]]]:
    seen: list[tuple[str, uuid.UUID, dict[str, Any]]] = []
    real = events.emit_user

    def emit(db: Session, event_type: str, user_id: uuid.UUID, payload: dict[str, Any]) -> None:
        seen.append((event_type, user_id, payload))
        real(db, event_type, user_id, payload)

    monkeypatch.setattr(events, "emit_user", emit)
    return seen


# --- changes --------------------------------------------------------------------------------------------------------


def test_playlist_changes_are_detected_recorded_and_told(
    setup: dict[str, Any], catalog: FakeProvider, db: Session, told: list[dict[str, Any]],
    user_events: list[tuple[str, uuid.UUID, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    api: ApiClient = setup["admin"]
    admin = _user(db, "admin")
    set_source(catalog, V1, V2, V3)
    sub = subscribe(api)
    sid, mirror = sub["id"], sub["playlist_id"]
    assert run_syncs(db) == ["completed"]
    # not watched yet: the Subscriptions page's notification as before, nothing from Watch
    assert _subscription_notices(db) == 1
    assert not [t for t in told if t["kind"] == "playlist_changed"]
    payloads = [p for e, _u, p in user_events if e == "watch.playlist_changed"]
    assert (
        len(payloads) == 1 and payloads[0]["added"] == 3
    )  # the event goes to the owner's webhooks and workflows

    r = api.patch(
        f"{API}/watch/playlists/external/{sid}", json={"notify_changes": True, "discovery_playlist": True}
    )
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["behaviours"] == ["notify", "import", "discovery_playlist"]
    assert view["discovery_playlist_name"] == "Fresh Finds: new finds" and view["available"] is True
    assert view["limits"] == playlists.LIMITS["youtube"] and view["last_changes"]["added"] == 3
    discovery = view["discovery_playlist_id"]
    assert slots(api, discovery) == ["<Afterglow>", "<Low Tide>"]  # what isn't in the library yet

    # Low Tide leaves and Paper Boats takes its place, Afterglow is retitled, a private video joins, and the playlist
    # is renamed at the source
    catalog.add(V2, "Nova Lines - Afterglow (Extended Mix)", uploader="Nova Lines")
    set_source(catalog, V1, V2, V4, V5, title="Fresh Finds Weekly")
    assert sync(api, db, sid) == "completed"
    latest = changes(api, sid)[0]
    assert latest["counts"] == {"added": 2, "removed": 1, "reordered": 0, "newly_available": 0,
                                "metadata_changed": 2, "replaced": 1}  # fmt: skip
    assert latest["state"] == "completed" and latest["trigger"] == "manual"
    kinds = sorted(i["kind"] for i in latest["items"])
    assert kinds == ["added", "added", "metadata_changed", "metadata_changed", "removed", "replaced"]
    replaced = next(i for i in latest["items"] if i["kind"] == "replaced")
    assert (replaced["title"], replaced["old_title"]) == ("Paper Boats", "Low Tide")
    renamed = next(i for i in latest["items"] if i.get("field") == "playlist_title")
    assert (renamed["old_title"], renamed["title"]) == ("Fresh Finds", "Fresh Finds Weekly")
    edited = next(i for i in latest["items"] if i["kind"] == "metadata_changed" and "field" not in i)
    assert edited["old_title"] == "Afterglow" and edited["title"] != "Afterglow"
    history = api.get(f"{API}/subscriptions/{sid}/history").json()["items"][0]
    assert (history["replaced"], history["metadata_changed"], history["newly_available"]) == (1, 2, 0)
    # told once, in plain words, and not by the Subscriptions page as well
    [changed] = [t for t in told if t["kind"] == "playlist_changed"]
    assert changed["subject_key"] == f"playlist:{sid}" and changed["link"] == "/watch/playlists"
    assert changed["body"] == "2 added, 1 removed, 2 edited, 1 replaced."
    assert _subscription_notices(db) == 1
    payload = [p for e, _u, p in user_events if e == "watch.playlist_changed"][-1]
    assert (payload["added"], payload["removed"], payload["replaced"], payload["metadata_changed"]) == (
        2,
        1,
        1,
        2,
    )
    # the discovery playlist gets the new songs that aren't in the library (the private one isn't playable yet)
    assert slots(api, discovery) == ["<Afterglow>", "<Low Tide>", "<Paper Boats>"]
    # the Discovery Inbox shows the watched playlist's songs that aren't in the library
    keys = {i.item_key for i in playlists.inbox_items(db, admin, since=None, limit=20)}
    assert keys == {f"entry:{_entry(db, V2).id}", f"entry:{_entry(db, V4).id}"}

    # the private video is public now
    catalog.add(V5, "Hollow Pines - Hollow", uploader="Hollow Pines")
    set_source(catalog, V1, V2, V4, V5, title="Fresh Finds Weekly")
    assert sync(api, db, sid) == "completed"
    latest = changes(api, sid)[0]
    assert latest["counts"]["newly_available"] == 1 and sum(latest["counts"].values()) == 1
    assert [i["kind"] for i in latest["items"]] == ["newly_available"]
    assert told[-1]["body"] == "1 available again."
    assert slots(api, discovery)[-1] == "<Hollow>"

    # a song arrives in the library: its slot in the discovery playlist fills in
    boats = _track(db, "Paper Boats", "Aurora Fields")
    db.commit()
    subscriptions.link_acquired(db, _entry(db, V4).id, boats.id)
    db.commit()
    assert slots(api, discovery) == ["<Afterglow>", "<Low Tide>", "Paper Boats", "<Hollow>"]
    assert "Paper Boats" in slots(api, mirror)

    # the playlist is gone at the source (private or deleted): told once, and nothing in the library changes
    before = slots(api, mirror)
    gone = {"now": True}
    real = catalog.enumerate

    def enumerate_(ref: Any, *, limit: int) -> CollectionInfo:
        if gone["now"]:
            raise AcquisitionError("This playlist is private or was deleted.", "unavailable")
        return real(ref, limit=limit)

    monkeypatch.setattr(catalog, "enumerate", enumerate_)
    assert sync(api, db, sid) == "failed"
    latest = changes(api, sid)[0]
    assert (latest["state"], latest["availability"]) == ("failed", "unavailable")
    assert told[-1]["title"] == "“Fresh Finds” isn't available any more"
    assert [p for e, _u, p in user_events if e == "watch.playlist_changed"][-1]["available"] is False
    assert watched(api, sid)["available"] is False
    assert slots(api, mirror) == before and db.get(Track, boats.id) is not None
    count = len(told)
    assert sync(api, db, sid) == "failed"
    assert len(told) == count  # still gone: not told again

    gone["now"] = False
    assert sync(api, db, sid) == "completed"
    assert changes(api, sid)[0]["availability"] == "available_again"
    assert told[-1]["title"] == "“Fresh Finds” is available again" and told[-1]["body"] is None
    assert watched(api, sid)["available"] is True

    # stop watching: the Subscriptions page tells about new items again; Watch only sends its event
    api.patch(
        f"{API}/watch/playlists/external/{sid}", json={"notify_changes": False, "discovery_playlist": False}
    )
    catalog.add(V3, "Kestrel - Low Tide (Official Audio)", uploader="Kestrel")
    set_source(catalog, V1, V2, V4, V5, V3, title="Fresh Finds Weekly")
    count = len(told)
    assert sync(api, db, sid) == "completed"
    assert len(told) == count and _subscription_notices(db) == 2
    assert (
        db.get(Playlist, uuid.UUID(discovery)) is not None
    )  # the discovery playlist stays, as an ordinary one


# --- behaviours -----------------------------------------------------------------------------------------------------


def test_wishlist_behaviour_saves_missing_songs_once_and_downloads_nothing(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    api: ApiClient = setup["admin"]
    set_source(catalog, V1, V2, V3)
    sub = subscribe(api)
    sid = sub["id"]
    run_syncs(db)
    r = api.patch(f"{API}/watch/playlists/external/{sid}", json={"acquisition_mode": "wishlist"})
    assert r.status_code == 200, r.text
    assert (r.json()["acquisition_mode"], r.json()["acquisition_origin"]) == ("wishlist", "watch")
    assert "wishlist" in r.json()["behaviours"]
    assert sync(api, db, sid) == "completed"
    wished = api.get(f"{API}/subscriptions/{sid}/entries", params={"status": "wishlisted"}).json()["items"]
    assert sorted(e["title"] for e in wished) == ["Afterglow", "Low Tide"]
    rows = list(db.scalars(select(WishlistItem)))
    assert sorted((w.title, tuple(w.artists), w.origin) for w in rows) == [
        ("Afterglow", ("Nova Lines",), "playlist"), ("Low Tide", ("Kestrel",), "playlist")]  # fmt: skip
    assert all(w.note == "From “Fresh Finds”" for w in rows)
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 0
    # the next sync adds nothing twice; the subscription reads as usual on the Subscriptions page
    assert sync(api, db, sid) == "completed"
    assert db.scalar(select(func.count()).select_from(WishlistItem)) == 2
    info = api.get(f"{API}/subscriptions/{sid}").json()
    assert info["acquisition_mode"] == "wishlist" and info["counts"] == {"matched": 1, "wishlisted": 2}
    # a new song with no artist named can't go to the wishlist, and says so
    catalog.add(V4, "Paper Boats", uploader="Somebody")
    set_source(catalog, V1, V2, V3, V4)
    assert sync(api, db, sid) == "completed"
    assert "no artist" in (_entry(db, V4).message or "")


def test_the_wishlist_behaviour_needs_no_acquisition_permission(
    app: Any, setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    api: ApiClient = setup["admin"]
    r = api.post(f"{API}/users", json={"username": "sam", "password": "sam-password-1", "display_name": "Sam",
                                       "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    set_source(catalog, V1, V2, V3)
    with TestClient(app, base_url="http://testserver") as raw:
        sams_api = login(raw, "sam", "sam-password-1")
        sub = subscribe(sams_api)
        run_syncs(db)
        # downloading needs the acquisition permission, in Watch as on the Subscriptions page
        r = sams_api.patch(
            f"{API}/watch/playlists/external/{sub['id']}", json={"acquisition_mode": "automatic"}
        )
        assert r.status_code == 403
        assert (
            sams_api.patch(
                f"{API}/subscriptions/{sub['id']}", json={"acquisition_mode": "wishlist"}
            ).status_code
            == 200
        )
        r = sams_api.patch(
            f"{API}/watch/playlists/external/{sub['id']}", json={"acquisition_mode": "wishlist"}
        )
        assert r.status_code == 200, r.text
        # the Subscriptions page saved again by someone without the acquisition permission keeps the wishlist
        for body in ({"name": "Fresh Finds, renamed"}, {"acquisition_mode": "wishlist", "max_entries": 300}):
            r = sams_api.patch(f"{API}/subscriptions/{sub['id']}", json=body)
            assert r.status_code == 200, r.text
            assert r.json()["acquisition_mode"] == "wishlist"
        assert watched(sams_api, sub["id"])["acquisition_origin"] == "watch"
        assert sync(sams_api, db, sub["id"]) == "completed"
        sam = _user(db, "sam")
        assert (
            db.scalar(select(func.count()).select_from(WishlistItem).where(WishlistItem.user_id == sam.id))
            == 2
        )
        assert db.scalar(select(func.count()).select_from(DownloadJob)) == 0


def test_automatic_acquisition_chosen_in_watch_goes_through_the_shared_limiter(
    setup: dict[str, Any], catalog: FakeProvider, db: Session, told: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    api: ApiClient = setup["admin"]
    grant(api, "playlist", URL)
    set_source(catalog, V1, V2, V3, V4)
    sub = subscribe(api)
    sid = sub["id"]
    run_syncs(db)
    r = api.patch(f"{API}/watch/playlists/external/{sid}", json={"acquisition_mode": "automatic"})
    assert r.status_code == 200, r.text
    assert r.json()["acquisition_origin"] == "watch"
    one_left = limits.Room(1, None, None, "user", 4, 5, None)
    monkeypatch.setattr(limits, "count_room", lambda db, **kw: one_left)
    assert sync(api, db, sid) == "completed"
    [job] = db.scalars(select(DownloadJob))
    assert job.automatic and job.origin is not None
    assert (job.origin["kind"], job.origin["subscription_id"]) == ("watch_playlist", sid)
    waiting = [
        e for e in api.get(f"{API}/subscriptions/{sid}/entries").json()["items"] if e["status"] == "unmatched"
    ]
    assert len(waiting) == 2 and all("limit" in (e["message"] or "") for e in waiting)
    run = db.scalar(select(SourceSyncRun).order_by(SourceSyncRun.created_at.desc()).limit(1))
    assert run is not None and run.report["deferred"] == 2
    notices = [t for t in told if t["kind"] == "monitoring_problem"]
    assert [(t["subject_key"], t["variant"]) for t in notices] == [(f"playlist-deferred:{sid}",
                                                                    clock.today_utc().isoformat())]  # fmt: skip

    # the limit is reached: nothing more is queued
    full = limits.Room(0, "daily_acquisitions", None, "user", 5, 5,
                       "Automatic acquisition reached this person's limit for today (5).")  # fmt: skip
    monkeypatch.setattr(limits, "count_room", lambda db, **kw: full)
    assert sync(api, db, sid) == "completed"
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 1
    assert "limit for today" in (_entry(db, V3).message or "")

    # saving the Subscriptions page with the mode it already has (or without it) keeps Watch's choice and the limiter
    r = api.patch(
        f"{API}/subscriptions/{sid}", json={"acquisition_mode": "automatic", "name": "Fresh Finds 2"}
    )
    assert r.status_code == 200, r.text
    assert api.patch(f"{API}/subscriptions/{sid}", json={"max_entries": 400}).status_code == 200
    db.expire_all()
    stored = db.get(SourceSubscription, uuid.UUID(sid))
    assert stored is not None and (stored.acquisition_mode, stored.acquisition_origin) == (
        "automatic",
        "watch",
    )
    # changed on the Subscriptions page: today's behaviour (the subscription's own downloads)
    assert (
        api.patch(f"{API}/subscriptions/{sid}", json={"acquisition_mode": "manual_approval"}).status_code
        == 200
    )
    r = api.patch(f"{API}/subscriptions/{sid}", json={"acquisition_mode": "automatic"})
    assert r.status_code == 200, r.text
    db.expire_all()
    stored = db.get(SourceSubscription, uuid.UUID(sid))
    assert stored is not None and stored.acquisition_origin == "subscription"
    assert sync(api, db, sid) == "completed"
    jobs = list(db.scalars(select(DownloadJob)))
    assert len(jobs) == 3 and sum(1 for j in jobs if j.automatic) == 1


def test_watched_playlists_have_a_cap_per_person(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    api: ApiClient = setup["admin"]
    group = api.get(f"{API}/settings/watch").json()
    assert group["max_monitored_playlists_per_user"] == 25
    assert (
        api.put(f"{API}/settings/watch", json={**group, "max_monitored_playlists_per_user": 1}).status_code
        == 200
    )
    set_source(catalog, V1, V2)
    first = subscribe(api)["id"]
    second = subscribe(api, SECOND_URL, name="Second")["id"]
    run_syncs(db)
    listed = api.get(f"{API}/watch/playlists/external").json()
    assert listed["watched"] == {"count": 0, "maximum": 1}  # subscribing alone doesn't count
    assert (
        api.patch(f"{API}/watch/playlists/external/{first}", json={"notify_changes": True}).status_code == 200
    )
    # Watch behaviour on a second playlist: refused with the shape of the other Watch caps; nothing changed
    for body in ({"notify_changes": True}, {"discovery_playlist": True}, {"acquisition_mode": "wishlist"}):
        r = api.patch(f"{API}/watch/playlists/external/{second}", json=body)
        assert r.status_code == 409, r.text
        assert r.json()["error"]["details"] == {"limit": "max_monitored_playlists_per_user", "maximum": 1}
    other = watched(api, second)
    assert (other["notify_changes"], other["discovery_playlist_id"], other["acquisition_mode"]) == (
        False,
        None,
        "none",
    )
    # what is already watched needs no room; turning everything off frees it
    assert (
        api.patch(f"{API}/watch/playlists/external/{first}", json={"discovery_playlist": True}).status_code
        == 200
    )
    assert api.get(f"{API}/watch/playlists/external").json()["watched"] == {"count": 1, "maximum": 1}
    assert api.patch(f"{API}/watch/playlists/external/{first}",
                     json={"notify_changes": False, "discovery_playlist": False}).status_code == 200  # fmt: skip
    assert (
        api.patch(f"{API}/watch/playlists/external/{second}", json={"notify_changes": True}).status_code
        == 200
    )
    assert api.get(f"{API}/watch/playlists/external").json()["watched"] == {"count": 1, "maximum": 1}


def test_a_monitoring_profiles_playlist_behaviour_applies_when_subscribing(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    from sonara.models import CollectionProfile

    api: ApiClient = setup["admin"]
    set_source(catalog, V1, V2, V3)
    # no profile chosen: subscribing works as it always did (the server's default changes nothing)
    assert api.get(f"{API}/subscriptions/defaults").json()["behaviours"] == []
    plain = subscribe(api)
    assert plain["acquisition_mode"] == "none"
    assert watched(api, plain["id"])["behaviours"] == ["import"]
    assert api.delete(f"{API}/subscriptions/{plain['id']}").status_code == 204

    admin = _user(db, "admin")
    profile = CollectionProfile(owner_id=admin.id, created_by_id=admin.id, scope="personal", name="Playlist watcher",
                                settings={"playlist_behaviour": ["notify", "wishlist", "discovery_playlist"]},
                                origin="user")  # fmt: skip
    db.add(profile)
    db.commit()
    assert (
        api.put(f"{API}/watch/preferences", json={"default_profile_id": str(profile.id)}).status_code == 200
    )
    defaults = api.get(f"{API}/subscriptions/defaults").json()
    assert (defaults["behaviours"], defaults["acquisition_mode"]) == (["notify", "discovery_playlist", "wishlist"],
                                                                      "wishlist")  # fmt: skip
    # left out, the acquisition mode is the profile's (Watch's choice); notifications and the discovery playlist on
    sub = subscribe(api)
    view = watched(api, sub["id"])
    assert (view["acquisition_mode"], view["acquisition_origin"], view["notify_changes"]) == (
        "wishlist",
        "watch",
        True,
    )
    assert view["discovery_playlist_id"] is not None
    assert sync(api, db, sub["id"]) == "completed"
    assert db.scalar(select(func.count()).select_from(WishlistItem)) == 2
    # a mode chosen on the Subscriptions page wins over the profile's
    other = subscribe(api, SECOND_URL, name="Chosen", acquisition_mode="none")
    assert (watched(api, other["id"])["acquisition_mode"], watched(api, other["id"])["notify_changes"]) == (
        "none",
        True,
    )


def test_syncing_into_your_own_playlist_adds_once_and_never_deletes_media(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    api: ApiClient = setup["admin"]
    m83 = db.scalar(select(Track).where(Track.title == "Midnight City"))
    assert m83 is not None
    r = api.post(f"{API}/playlists", json={"name": "Road trip", "track_ids": [str(m83.id)]})
    assert r.status_code == 201, r.text
    road = r.json()["id"]
    set_source(catalog, V1, V2)
    sub = subscribe(api)
    sid, mirror = sub["id"], sub["playlist_id"]
    run_syncs(db)
    assert slots(api, mirror) == ["Midnight City", "<Afterglow>"]

    # a synchronized playlist (or a smart or generated one) can't be chosen, nor someone else's
    other = api.post(f"{API}/playlists", json={"name": "Another mirror"}).json()["id"]
    other_row = db.get(Playlist, uuid.UUID(other))
    assert other_row is not None
    other_row.kind = "source_managed"
    db.commit()
    assert api.patch(f"{API}/watch/playlists/external/{sid}", json={"playlist_id": other}).status_code == 422
    assert api.patch(f"{API}/watch/playlists/external/{sid}",
                     json={"playlist_id": str(uuid.uuid4())}).status_code == 404  # fmt: skip
    r = api.patch(f"{API}/watch/playlists/external/{sid}", json={"playlist_id": road})
    assert r.status_code == 200, r.text
    view = r.json()
    assert view["playlist_name"] == "Road trip" and view["syncs_into_own_playlist"] is True
    assert view["removal_policy"] == "keep" and "sync" in view["behaviours"]
    # the earlier synchronized copy stays as an ordinary playlist; a song already there isn't added twice
    db.expire_all()
    old = db.get(Playlist, uuid.UUID(mirror))
    assert old is not None and old.kind == "custom"
    assert slots(api, road) == ["Midnight City"]

    # a song arrives: appended once
    afterglow = _track(db, "Afterglow", "Nova Lines")
    db.commit()
    subscriptions.link_acquired(db, _entry(db, V2).id, afterglow.id)
    db.commit()
    assert slots(api, road) == ["Midnight City", "Afterglow"]
    assert sync(api, db, sid) == "completed"
    assert slots(api, road) == ["Midnight City", "Afterglow"]
    # the person takes it out: the sync doesn't put it back
    entries = api.get(f"{API}/playlists/{road}/entries").json()["items"]
    slot = next(e["id"] for e in entries if e["track"] and e["track"]["title"] == "Afterglow")
    assert api.delete(f"{API}/playlists/{road}/entries/{slot}").status_code == 200
    assert sync(api, db, sid) == "completed"
    assert slots(api, road) == ["Midnight City"]

    # with removal_policy unlink, only what the sync added leaves when the source drops it; never the person's own
    # songs, never the audio
    assert api.patch(f"{API}/subscriptions/{sid}", json={"removal_policy": "unlink"}).status_code == 200
    set_source(catalog, V1, V2, V4)
    assert sync(api, db, sid) == "completed"
    boats = _track(db, "Paper Boats", "Aurora Fields")
    db.commit()
    subscriptions.link_acquired(db, _entry(db, V4).id, boats.id)
    db.commit()
    assert slots(api, road) == ["Midnight City", "Paper Boats"]
    set_source(catalog, V2)  # Midnight City and Paper Boats leave the source
    assert sync(api, db, sid) == "completed"
    assert slots(api, road) == ["Midnight City"]
    db.expire_all()
    assert db.get(Track, boats.id) is not None and db.get(Track, m83.id) is not None
    assert (setup["managed"].parent / "Existing" / "m83.mp3").exists()
    # it comes back: added again
    set_source(catalog, V2, V4)
    assert sync(api, db, sid) == "completed"
    assert slots(api, road) == ["Midnight City", "Paper Boats"]

    # unsubscribing without keeping "the playlist" never deletes the person's own playlist
    assert api.delete(f"{API}/subscriptions/{sid}", params={"keep_playlist": "false"}).status_code == 204
    db.expire_all()
    assert db.get(Playlist, uuid.UUID(road)) is not None and slots(api, road) == [
        "Midnight City",
        "Paper Boats",
    ]


# --- providers ------------------------------------------------------------------------------------------------------


def deezer_track(
    tid: int, title: str, artist: str, album: str = "Somewhere", seconds: int = 200
) -> dict[str, Any]:
    return {"id": tid, "title": title, "duration": seconds, "isrc": None, "link": f"https://www.deezer.com/track/{tid}",
            "artist": {"name": artist}, "album": {"title": album}, "explicit_lyrics": False}  # fmt: skip


class DeezerAnswers:
    """api.deezer.com, answering from recorded playlist answers (and Deezer's error 800 when it's gone)."""

    def __init__(self) -> None:
        self.tracks = [deezer_track(1, "Midnight City", "M83", "Hurry Up"), deezer_track(2, "Afterglow", "Nova Lines"),
                       deezer_track(3, "Low Tide", "Kestrel")]  # fmt: skip
        self.title = "Road Trip"
        self.gone = False
        self.calls: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.url.host}{request.url.path}")
        if (
            request.url.host == "api.deezer.com"
            and request.url.path == "/playlist/908622995"
            and not self.gone
        ):
            return httpx.Response(200, json={
                "id": 908622995, "title": self.title, "creator": {"name": "someone"}, "nb_tracks": len(self.tracks),
                "link": "https://www.deezer.com/playlist/908622995", "tracks": {"data": self.tracks}})  # fmt: skip
        return httpx.Response(
            200, json={"error": {"type": "DataException", "message": "no data", "code": 800}}
        )


def test_deezer_playlists_sync_from_recorded_answers_and_tidal_needs_credentials(
    setup: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch, told: list[dict[str, Any]]
) -> None:
    deezer = DeezerAnswers()
    monkeypatch.setattr(http, "transport", httpx.MockTransport(deezer.handle))
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    api: ApiClient = setup["admin"]
    # Deezer tracks are found on YouTube: authorizing Deezer itself isn't a thing
    r = api.post(f"{API}/subscriptions", json={"url": DEEZER, "name": "Road Trip", "authorize_source": True})
    assert r.status_code == 422
    sub = subscribe(api, DEEZER)
    assert (sub["provider"], sub["source_url"]) == ("deezer", "https://www.deezer.com/playlist/908622995")
    assert run_syncs(db) == ["completed"]
    assert deezer.calls == ["api.deezer.com/playlist/908622995"]
    assert slots(api, sub["playlist_id"]) == ["Midnight City", "<Afterglow>", "<Low Tide>"]
    assert watched(api, sub["id"])["limits"] == playlists.LIMITS["deezer"]
    api.patch(f"{API}/watch/playlists/external/{sub['id']}", json={"notify_changes": True})

    # Afterglow leaves and Paper Boats comes in at its place; the other two swap
    deezer.tracks = [deezer.tracks[2], deezer_track(4, "Paper Boats", "Aurora Fields"), deezer.tracks[0]]
    assert sync(api, db, sub["id"]) == "completed"
    counts = changes(api, sub["id"])[0]["counts"]
    assert (counts["added"], counts["removed"], counts["replaced"]) == (1, 1, 1)
    assert counts["reordered"] >= 1
    assert slots(api, sub["playlist_id"]) == ["<Low Tide>", "<Paper Boats>", "Midnight City"]
    assert told[-1]["kind"] == "playlist_changed"

    # the playlist was deleted or made private on Deezer
    deezer.gone = True
    assert sync(api, db, sub["id"]) == "failed"
    latest = changes(api, sub["id"])[0]
    assert latest["availability"] == "unavailable" and "Deezer" in (latest["error"] or "")
    assert slots(api, sub["playlist_id"]) == ["<Low Tide>", "<Paper Boats>", "Midnight City"]

    # TIDAL reads public playlists with this server's app credentials: without them, it says so
    r = api.post(
        f"{API}/subscriptions",
        json={"url": "https://tidal.com/browse/playlist/0a1b2c3d-1111-2222-3333-444455556666"},
    )
    assert r.status_code == 422 and "isn't set up" in r.text


class FakeSpotify:
    """A Spotify client for one owner: it reads only that owner's own playlists."""

    def __init__(self, owner: uuid.UUID, mine: set[uuid.UUID], calls: list[uuid.UUID]) -> None:
        self.owner, self.mine, self.calls = owner, mine, calls

    def playlist(self, playlist_id: str, *, max_tracks: int = 5000) -> spotify.SpotifyPlaylist:
        self.calls.append(self.owner)
        if self.owner not in self.mine:
            raise spotify.SpotifyError("Spotify says this playlist doesn't exist.", status=404)
        track = spotify.SpotifyTrack("4uLU6hMCjMI75M1A2tKUQC", "Midnight City", ["M83"], "Hurry Up", 200_000, None,
                                     False, "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC")  # fmt: skip
        return spotify.SpotifyPlaylist(
            playlist_id, "Mine", "me", "Me", False, False, 1, None, SPOTIFY, [track]
        )


def test_spotify_playlists_are_read_with_each_owners_own_connection(
    app: Any, setup: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    api: ApiClient = setup["admin"]
    r = api.post(f"{API}/users", json={"username": "sam", "password": "sam-password-1", "display_name": "Sam",
                                       "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    admin, sam = _user(db, "admin"), _user(db, "sam")
    calls: list[uuid.UUID] = []
    monkeypatch.setattr(spotify_service, "account", lambda db, user: object())
    monkeypatch.setattr(spotify_service, "client_for",
                        lambda db, user_id: FakeSpotify(user_id, {admin.id}, calls))  # fmt: skip
    mine = subscribe(api, SPOTIFY)
    with TestClient(app, base_url="http://testserver") as raw:
        sams_api = login(raw, "sam", "sam-password-1")
        theirs = sams_api.post(f"{API}/subscriptions", json={"url": SPOTIFY, "name": "Not mine"})
        assert theirs.status_code == 201, theirs.text
        assert sorted(run_syncs(db)) == ["completed", "failed"]
        # each subscription was read with its owner's connection, never shared
        assert sorted(map(str, calls)) == sorted([str(admin.id), str(sam.id)])
        assert slots(api, mine["playlist_id"]) == ["Midnight City"]
        latest = changes(sams_api, theirs.json()["id"])[0]
        assert latest["availability"] == "unavailable"
        view = watched(sams_api, theirs.json()["id"])
        assert view["available"] is False and "own or collaborate" in view["limits"]
        # another person's subscription isn't there for you
        assert sams_api.get(f"{API}/watch/playlists/external/{mine['id']}/changes").status_code == 404
        assert sams_api.patch(f"{API}/watch/playlists/external/{mine['id']}",
                              json={"notify_changes": True}).status_code == 404  # fmt: skip
