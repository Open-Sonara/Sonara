"""Sonara Watch (Phase 37, WD) with a database: the Discovery Inbox over stubbed sources (merging, unbuilt sources
named, decisions that survive regeneration, snoozes that run out, filters, counts, the relevance sort), its actions
calling the existing services (wishlist, playlists, Collections' missing recordings, WE's monitoring through a
stand-in until it's built) one at a time and in bulk, the Collections review part, restrictions on catalog items,
privacy between two people, and the relevance rule (explicit monitoring ranks above anything speculative; nothing
cites listening with personalization off)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import (
    Artist,
    CollectionHistory,
    Composition,
    ExternalRecording,
    Favorite,
    FollowedArtist,
    MissingRecording,
    MonitoringTarget,
    MusicVideo,
    PlaylistEntry,
    ReleaseEdition,
    ReleaseGroup,
    SourceSubscription,
    SubscriptionEntry,
    Track,
    TrackArtist,
    User,
    UserTrackStatistics,
    WatchInboxState,
    WatchVideoDiscovery,
    WishlistItem,
)
from sonara.services.watch import changes, clock, inbox, preferences, relevance, videos
from sonara.services.watch.types import InboxItem, InboxReason, item_key
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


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


def _track(db: Session, title: str, artist: Artist, **kw: Any) -> Track:
    track = Track(
        title=title, title_normalized=title.lower(), available=True, search_text=title.lower(), **kw
    )
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    return track


def _recording(db: Session, title: str, artist: str) -> ExternalRecording:
    rec = ExternalRecording(title=title, artists=[artist], title_key=title.lower(), artist_key=artist.lower())
    db.add(rec)
    db.flush()
    return rec


def _group(db: Session, title: str, date: str = "2027-01-15", *, explicit_only: bool = False,
           artist: Artist | None = None) -> ReleaseGroup:  # fmt: skip
    """A release group (still to come on the frozen day by default; ``explicit_only`` gives it one explicit edition)."""
    group = ReleaseGroup(title=title, title_key=title.lower(), first_release_date=date, date_precision="day",
                         artist_id=artist.id if artist else None, artist_name=artist.name if artist else None,
                         lifecycle="announced")  # fmt: skip
    db.add(group)
    db.flush()
    if explicit_only:
        db.add(ReleaseEdition(release_group_id=group.id, title=title, edition_kinds=["explicit"]))
        db.flush()
    return group


def _item(key: str, kind: str = "new_release", *, hours: float = 1, **kw: Any) -> InboxItem:
    return InboxItem(item_key=key, kind=kind, title=kw.pop("title", key), subtitle=kw.pop("subtitle", None),
                     source=kw.pop("source", "changes"), observed_at=NOW - timedelta(hours=hours), **kw)  # fmt: skip


def _source(monkeypatch: pytest.MonkeyPatch, module: Any, make: Any) -> list[dict[str, Any]]:
    """Stand in for a source (a new list of new objects on every call: items are regenerated)."""
    calls: list[dict[str, Any]] = []

    def fake(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
        calls.append({"user": user.username, "since": since, "limit": limit})
        return list(make(user))

    monkeypatch.setattr(module, "inbox_items", fake)
    return calls


def _keys(page: dict[str, Any]) -> list[str]:
    return [i["item_key"] for i in page["items"]]


# --- the view and decisions ---------------------------------------------------------------------------------------


def test_inbox_merges_sources_and_decisions_survive_regeneration(db: Session, client: TestClient,
                                                                 monkeypatch: pytest.MonkeyPatch,
                                                                 frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    band = _artist(db, "Band")
    big, teaser = _group(db, "Big Album"), _group(db, "Teaser")
    db.commit()
    rg, other = item_key("rg", big.id), item_key("rg", teaser.id)
    video = item_key("video", uuid.uuid4())
    calls = _source(monkeypatch, changes, lambda user: [
        _item(rg, title="Big Album", subtitle="Band", artist_id=band.id, actions=["remind", "monitor_release"],
              release_group_id=big.id, reasons=[InboxReason("follows_artist", "You follow Band.")]),
        _item(other, "announcement", hours=30, title="Teaser", actions=["remind"], release_group_id=teaser.id),
    ])  # fmt: skip
    _source(monkeypatch, videos, lambda user: [
        _item(video, "music_video", hours=2, source="videos", title="Big Video", actions=["view_source"]),
        _item(rg, source="videos", actions=["play"], playable=True,
              reasons=[InboxReason("recent", "New this week.")]),  # the same release from another source
    ])  # fmt: skip
    page = admin.get(f"{API}/watch/discoveries").json()
    assert _keys(page) == [rg, video, other]  # newest first
    merged = page["items"][0]
    assert merged["actions"][:3] == ["remind", "monitor_release", "play"] and merged["playable"] is True
    assert [r["code"] for r in merged["reasons"]] == ["follows_artist", "recent"]
    assert merged["actions"][-4:] == ["dismiss", "snooze", "ignore", "done"] and merged["state"] is None
    assert page["unavailable"] == []  # every source answers
    assert page["counts"] == {"new_release": 1, "announcement": 1, "music_video": 1, "total": 3}
    assert calls[-1]["user"] == "admin" and calls[-1]["limit"] == inbox.PER_SOURCE
    # decisions survive the sources making the items again
    r = admin.post(f"{API}/watch/discoveries/{rg.replace(':', '%3A')}/dismiss")
    assert r.status_code == 200 and r.json()["state"] == "dismissed" and r.json()["actions"][-1] == "restore"
    assert _keys(admin.get(f"{API}/watch/discoveries").json()) == [video, other]
    assert _keys(admin.get(f"{API}/watch/discoveries", params={"state": "dismissed"}).json()) == [rg]
    # a snooze hides it until its time, then it's back by itself
    r = admin.post(
        f"{API}/watch/discoveries/{video}/snooze", json={"until": (NOW + timedelta(days=1)).isoformat()}
    )
    assert r.status_code == 200 and r.json()["state"] == "snoozed"
    assert _keys(admin.get(f"{API}/watch/discoveries").json()) == [other]
    assert admin.post(f"{API}/watch/discoveries/{video}/snooze",
                      json={"until": (NOW - timedelta(hours=1)).isoformat()}).status_code == 422  # fmt: skip
    monkeypatch.setattr(clock, "now", lambda: NOW + timedelta(days=2))
    assert _keys(admin.get(f"{API}/watch/discoveries").json()) == [video, other]
    r = admin.post(f"{API}/watch/discoveries/{rg}/restore")
    assert r.json()["state"] is None
    assert db.scalar(select(WatchInboxState).where(WatchInboxState.item_key == rg)) is None
    # filters
    assert _keys(admin.get(f"{API}/watch/discoveries", params={"kind": "announcement"}).json()) == [other]
    assert _keys(admin.get(f"{API}/watch/discoveries", params={"q": "big"}).json()) == [rg, video]
    assert _keys(admin.get(f"{API}/watch/discoveries", params={"artist_id": str(band.id)}).json()) == [rg]
    since = (NOW - timedelta(hours=10)).isoformat()
    assert _keys(admin.get(f"{API}/watch/discoveries", params={"since": since}).json()) == [rg, video]
    assert admin.get(f"{API}/watch/discoveries", params={"kind": "nope"}).status_code == 422
    one = admin.get(f"{API}/watch/discoveries", params={"limit": 1}).json()
    assert len(one["items"]) == 1 and one["next_cursor"]
    rest = admin.get(f"{API}/watch/discoveries", params={"limit": 5, "cursor": one["next_cursor"]}).json()
    assert _keys(rest) == [video, other] and rest["next_cursor"] is None
    # one item; one that isn't the person's
    assert admin.get(f"{API}/watch/discoveries/{video}").json()["title"] == "Big Video"
    assert admin.get(f"{API}/watch/discoveries/rg:{uuid.uuid4()}").status_code == 404
    # the relevance sort sets a score; the chronological one doesn't
    ranked = admin.get(f"{API}/watch/discoveries", params={"sort": "relevance"}).json()["items"]
    assert ranked[0]["item_key"] == rg and all(i["score"] is not None for i in ranked)
    assert all(i["score"] is None for i in admin.get(f"{API}/watch/discoveries").json()["items"])
    preferences.update(db, _user(db), {"default_sort": "relevance"})
    db.commit()
    assert admin.get(f"{API}/watch/discoveries").json()["items"][0]["score"] is not None


def test_a_failing_source_is_named_and_the_rest_still_shows(db: Session, client: TestClient,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)

    def broken(user: User) -> list[InboxItem]:
        raise RuntimeError("provider exploded")

    _source(monkeypatch, changes, broken)
    _source(monkeypatch, videos, lambda user: [_item("video:1", "music_video", source="videos")])
    page = admin.get(f"{API}/watch/discoveries").json()
    assert _keys(page) == ["video:1"] and "changes" in page["unavailable"]


# --- actions ------------------------------------------------------------------------------------------------------


def test_actions_call_the_existing_services_one_by_one_and_in_bulk(db: Session, client: TestClient,
                                                                   monkeypatch: pytest.MonkeyPatch,
                                                                   frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    band = _artist(db, "Band", uuid.uuid4())
    track = _track(db, "Owned", band)
    rec_a, rec_b = _recording(db, "Found A", "Band"), _recording(db, "Found B", "Band")
    db.commit()
    ext_a, ext_b = item_key("ext", rec_a.id), item_key("ext", rec_b.id)
    owned, about = item_key("rg", uuid.uuid4()), item_key("artist", band.musicbrainz_id)
    _source(monkeypatch, changes, lambda user: [
        _item(ext_a, "alternative_version", actions=["wishlist", "add_to_playlist", "play"], external_recording_id=rec_a.id),
        _item(ext_b, "alternative_version", actions=["wishlist"], external_recording_id=rec_b.id),
        _item(owned, actions=["add_to_playlist", "play"], track_id=track.id, playable=True),
        _item(about, "artist_proposal", actions=["monitor_artist", "approve"], artist_id=band.id,
              musicbrainz_artist_id=band.musicbrainz_id, details={"artist_name": "Band"}),
    ])  # fmt: skip
    mix = admin.post(f"{API}/playlists", json={"name": "Mix"}).json()
    # add to playlist: the playlists service (an owned track; a recording outside the library as an external entry)
    r = admin.post(f"{API}/watch/discoveries/actions",
                   json={"item_keys": [owned, ext_a], "action": "add_to_playlist", "params": {"playlist_id": mix["id"]}})  # fmt: skip
    assert r.status_code == 200 and r.json() == {"done": [owned, ext_a], "failed": []}
    entries = db.scalars(select(PlaylistEntry).where(PlaylistEntry.playlist_id == uuid.UUID(mix["id"]))).all()
    assert {e.track_id for e in entries} == {track.id, None} and {
        e.external_recording_id for e in entries
    } == {None, rec_a.id}
    # wishlist in bulk: Discover's wishlist; done with afterwards. An unknown key and a refused action fail alone.
    r = admin.post(
        f"{API}/watch/discoveries/actions",
        json={"item_keys": [ext_a, ext_b, "rg:gone"], "action": "wishlist"},
    )
    body = r.json()
    assert body["done"] == [ext_a, ext_b] and body["failed"] == [
        {"key": "rg:gone", "error": "not_found", "message": "That item isn't in your Discovery Inbox."}
    ]
    wished = {
        w.recording_id for w in db.scalars(select(WishlistItem).where(WishlistItem.user_id == owner.id))
    }
    assert wished == {rec_a.id, rec_b.id}
    assert _keys(admin.get(f"{API}/watch/discoveries", params={"state": "done"}).json()) == [ext_a, ext_b]
    r = admin.post(f"{API}/watch/discoveries/actions", json={"item_keys": [owned], "action": "wishlist"})
    assert r.json()["failed"][0]["error"] == "validation_error"
    # in-app actions aren't the server's
    r = admin.post(f"{API}/watch/discoveries/actions", json={"item_keys": [owned], "action": "play"})
    assert r.json()["failed"][0]["error"] == "validation_error"
    # monitoring an artist is Watch's monitors service: with monitoring off on the server it says so
    r = admin.post(
        f"{API}/watch/discoveries/actions", json={"item_keys": [about], "action": "monitor_artist"}
    )
    assert r.json()["failed"][0]["error"] == "conflict"
    assert admin.post(f"{API}/watch/discoveries/{about}/approve", json={}).status_code == 409
    # the service is called with the artist's identity and the item is done
    from sonara.services.watch import monitors

    seen: list[Any] = []

    def monitor(db: Session, user: User, identity: Any, settings: dict[str, Any]) -> Any:
        seen.append(
            (user.username, identity.artist_id, identity.musicbrainz_artist_id, identity.name, settings)
        )
        return type("View", (), {"id": uuid.uuid4()})()

    monkeypatch.setattr(monitors, "monitor", monitor)
    r = admin.post(
        f"{API}/watch/discoveries/{about}/approve", json={"params": {"settings": {"mode": "future"}}}
    )
    assert r.status_code == 200 and r.json()["state"] == "done" and r.json()["result"]["follow_id"]
    assert seen == [("admin", band.id, band.musicbrainz_id, "Band", {"mode": "future"})]
    # bulk dismiss and snooze; unknown actions are refused as a whole
    r = admin.post(f"{API}/watch/discoveries/actions",
                   json={"item_keys": [owned], "action": "snooze", "snooze_until": (NOW + timedelta(days=3)).isoformat()})  # fmt: skip
    assert r.json()["done"] == [owned]
    assert db.scalar(select(WatchInboxState.state).where(WatchInboxState.item_key == owned)) == "snoozed"
    assert (
        admin.post(
            f"{API}/watch/discoveries/actions", json={"item_keys": [owned], "action": "explode"}
        ).status_code
        == 422
    )


def test_collections_review_shows_as_opportunities_and_approvals(db: Session, client: TestClient, app: Any,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "sam")
    _person(admin, "kid", "restricted")
    owner = _user(db)
    found = MissingRecording(identity_key="mb:found", title="Found Song", artist_name="Band", status="candidate_found",
                             candidate_confidence=0.95,
                             source_candidates=[{"provider": "qobuz", "url": "https://example.test/x", "title": "Found Song"}])  # fmt: skip
    waiting = MissingRecording(identity_key="mb:waiting", title="Waiting Song", status="awaiting_approval")
    nobody = MissingRecording(identity_key="mb:nobody", title="Not Yours", status="candidate_found")
    db.add_all([found, waiting, nobody])
    db.flush()
    for m in (found, waiting):
        db.add(WishlistItem(user_id=owner.id, title=m.title, artists=["Band"], missing_recording_id=m.id,
                            origin="collection"))  # fmt: skip
    db.commit()
    page = admin.get(
        f"{API}/watch/discoveries", params={"kind": ["acquisition_opportunity", "approval"]}
    ).json()
    by_key = {i["item_key"]: i for i in page["items"]}
    assert set(by_key) == {f"missing:{found.id}", f"missing:{waiting.id}"}
    opportunity = by_key[f"missing:{found.id}"]
    assert opportunity["kind"] == "acquisition_opportunity" and opportunity["source"] == "review"
    assert opportunity["actions"][:3] == ["acquire", "wishlist", "view_source"]
    assert opportunity["details"]["link"] == f"/collections/missing?focus={found.id}"
    assert "url" not in str(opportunity["details"])  # ids and names only, never source links
    assert (
        by_key[f"missing:{waiting.id}"]["kind"] == "approval"
        and by_key[f"missing:{waiting.id}"]["actions"][0] == "approve"
    )
    # the action is Collections' (stand-in: the real one searches providers)
    from sonara.services.collections import missing

    calls: list[tuple[str, uuid.UUID, str]] = []

    def act(db: Session, user: User, missing_id: uuid.UUID, action: str, **_: Any) -> dict[str, Any]:
        calls.append((user.username, missing_id, action))
        return {"id": str(missing_id), "status": "queued", "message": "Requested."}

    monkeypatch.setattr(missing, "act", act)
    r = admin.post(
        f"{API}/watch/discoveries/actions", json={"item_keys": [f"missing:{found.id}"], "action": "acquire"}
    )
    assert r.json()["done"] == [f"missing:{found.id}"] and calls == [("admin", found.id, "acquire")]
    r = admin.post(f"{API}/watch/discoveries/missing:{waiting.id}/approve", json={})
    assert r.status_code == 200 and calls[-1] == ("admin", waiting.id, "approve")
    # someone else's wishlist isn't theirs; without collections.use there's no review part at all
    sam, kid = _as(app, "sam"), _as(app, "kid")
    assert _keys(sam.get(f"{API}/watch/discoveries").json()) == []
    assert sam.get(f"{API}/watch/discoveries/missing:{found.id}").status_code == 404
    assert _keys(kid.get(f"{API}/watch/discoveries").json()) == []


def test_only_actions_that_can_work_are_offered(db: Session, client: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    band = _artist(db, "Band")
    track = _track(db, "Owned", band)
    soon, out = _group(db, "Soon"), _group(db, "Out", "2026-11-01")
    out.lifecycle = "released"
    song, kept = (Composition(title=t, title_normalized=t.lower()) for t in ("Song", "Kept"))
    db.add_all([song, kept])
    db.flush()
    db.add(MonitoringTarget(user_id=owner.id, kind="composition", ref_provider="musicbrainz", ref_kind="work",
                            ref_external_id=str(uuid.uuid4()), name="Kept", composition_id=kept.id))  # fmt: skip
    video = MusicVideo(title="Clip", source_kind="youtube", source_ref="abc123def45")
    db.add(video)
    db.commit()
    _source(monkeypatch, changes, lambda user: [
        _item("rg:soon", actions=["remind", "monitor_release"], release_group_id=soon.id),
        _item("rg:out", actions=["remind", "monitor_release"], release_group_id=out.id),  # already out
        _item("rg:nothing", actions=["remind"]),  # no release behind it
        _item("ext:song", "alternative_version", actions=["monitor_composition"],
              details={"composition_id": str(song.id)}),
        _item("ext:kept", "alternative_version", actions=["monitor_composition"],
              details={"composition_id": str(kept.id)}),  # monitored already
        _item("ext:unknown", "alternative_version", actions=["monitor_composition"]),  # no song named
        _item("rg:owned", actions=["play"], track_id=track.id, playable=True),
    ])  # fmt: skip
    _source(monkeypatch, videos, lambda user: [
        _item(f"video:{video.id}", "music_video", source="videos", actions=["view_source"], track_id=track.id,
              music_video_id=video.id),
    ])  # fmt: skip
    got = {i["item_key"]: i["actions"][:-4] for i in admin.get(f"{API}/watch/discoveries").json()["items"]}
    assert got["rg:soon"] == ["remind", "monitor_release"]
    assert got["rg:out"] == ["monitor_release"] and got["rg:nothing"] == []
    assert got["ext:song"] == ["monitor_composition"] and got["ext:kept"] == got["ext:unknown"] == []
    assert got["rg:owned"] == ["play", "add_to_playlist"]  # a recording to add, whichever source made it
    assert got[f"video:{video.id}"] == ["view_source"]  # a video isn't a playlist entry


def test_video_items_are_kept_or_downloaded_through_watch_videos(db: Session, client: TestClient,
                                                                 monkeypatch: pytest.MonkeyPatch,
                                                                 frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    video = MusicVideo(title="Clip", source_kind="youtube", source_ref="abc123def45")
    db.add(video)
    db.flush()
    db.add(WatchVideoDiscovery(user_id=owner.id, music_video_id=video.id, source="artist", state="new"))
    db.commit()
    key = f"video:{video.id}"
    _source(monkeypatch, videos, lambda user: [
        _item(key, "music_video", source="videos", actions=["view_source", "wishlist", "acquire"],
              music_video_id=video.id),
    ])  # fmt: skip
    r = admin.post(f"{API}/watch/discoveries/actions", json={"item_keys": [key], "action": "wishlist"})
    assert r.json() == {"done": [key], "failed": []}
    row = db.scalar(select(WatchVideoDiscovery).where(WatchVideoDiscovery.user_id == owner.id))
    assert row is not None and row.state == "wishlisted"
    # downloading is the video rules' (stand-in: the real one queues a download job)
    calls: list[tuple[uuid.UUID, str]] = []

    def act(db: Session, user: User, video_id: uuid.UUID, action: str, params: Any = None) -> Any:
        calls.append((video_id, action))
        return type("View", (), {"id": video_id, "state": "acquiring"})()

    monkeypatch.setattr(videos, "act", act)
    r = admin.post(f"{API}/watch/discoveries/actions", json={"item_keys": [key], "action": "acquire"})
    assert r.json() == {"done": [key], "failed": []} and calls == [(video.id, "acquire")]


def test_items_of_one_release_and_review_items_name_their_release(db: Session, client: TestClient,
                                                                  monkeypatch: pytest.MonkeyPatch,
                                                                  frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    album, other = _group(db, "Album"), _group(db, "Other")
    edition = ReleaseEdition(release_group_id=album.id, title="Album")
    db.add(edition)
    db.flush()
    found = MissingRecording(identity_key="mb:found", title="Found Song", artist_name="Band",
                             status="candidate_found", edition_id=edition.id)  # fmt: skip
    db.add(found)
    db.flush()
    db.add(WishlistItem(user_id=owner.id, title="Found Song", artists=["Band"], missing_recording_id=found.id,
                        origin="collection"))  # fmt: skip
    db.commit()
    _source(monkeypatch, changes, lambda user: [
        _item(item_key("rg", album.id), release_group_id=album.id),
        _item(item_key("rg", other.id), release_group_id=other.id),
    ])  # fmt: skip
    page = admin.get(f"{API}/watch/discoveries", params={"release_group_id": str(album.id)}).json()
    assert set(_keys(page)) == {item_key("rg", album.id), f"missing:{found.id}"}
    assert all(i["release_group_id"] == str(album.id) for i in page["items"])
    assert admin.get(f"{API}/watch/discoveries", params={"release_group_id": "nope"}).status_code == 422


def test_proposed_artists_are_monitored_by_their_own_name(db: Session, client: TestClient,
                                                          monkeypatch: pytest.MonkeyPatch,
                                                          frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    nova, partner = uuid.uuid4(), uuid.uuid4()
    # automatic monitoring proposed one (above the confirmation threshold); a collaborator proposed by credits
    db.add(CollectionHistory(user_id=owner.id, action="enrollment_proposed", created_at=NOW - timedelta(hours=1),
                             details={"musicbrainz_artist_id": str(nova), "artist": "Nova Lines",
                                      "rule": "listens_often", "reason": "You play Nova Lines often."}))  # fmt: skip
    db.commit()
    from sonara.services.watch import collaborations

    _source(monkeypatch, collaborations, lambda user: [
        _item(item_key("artist", partner), "artist_proposal", source="collaborations", title="Partner",
              subtitle="Worked with Band on Big Album", actions=["monitor_artist"], musicbrainz_artist_id=partner,
              details={"proposed_from": "collaboration"}),
    ])  # fmt: skip
    page = admin.get(f"{API}/watch/discoveries", params={"kind": "artist_proposal"}).json()
    by_key = {i["item_key"]: i for i in page["items"]}
    proposal = by_key[item_key("artist", nova)]
    assert proposal["title"] == "Nova Lines" and proposal["source"] == "engine"
    assert proposal["actions"][0] == "monitor_artist" and proposal["reasons"][0]["code"] == "listens_often"
    current = admin.get(f"{API}/settings/collections").json()
    assert (
        admin.put(f"{API}/settings/collections", json={**current, "monitoring_enabled": True}).status_code
        == 200
    )
    keys = [item_key("artist", nova), item_key("artist", partner)]
    r = admin.post(f"{API}/watch/discoveries/actions", json={"item_keys": keys, "action": "monitor_artist"})
    assert r.json() == {"done": keys, "failed": []}
    rows = {f.musicbrainz_artist_id: f for f in db.scalars(select(FollowedArtist).where(
        FollowedArtist.user_id == owner.id))}  # fmt: skip
    assert rows[nova].name == "Nova Lines" and rows[partner].name == "Partner"  # never the subtitle
    assert rows[nova].monitoring != "disabled" and rows[nova].followed is False
    # monitored now: the proposal is gone
    assert item_key("artist", nova) not in _keys(
        admin.get(f"{API}/watch/discoveries", params={"kind": "artist_proposal"}).json()
    )


def test_playlist_entries_can_be_dismissed_and_snoozed(db: Session, client: TestClient,
                                                       frozen: datetime) -> None:  # fmt: skip
    admin = complete_setup(client)
    owner = _user(db)
    sub = SourceSubscription(owner_id=owner.id, name="Daily mix", provider="spotify", source_kind="playlist",
                             source_id="37i9dQZF1DX0XUsuxWHRQd", notify_changes=True,
                             source_url="https://open.spotify.com/playlist/37i9dQZF1DX0XUsuxWHRQd")  # fmt: skip
    db.add(sub)
    db.flush()
    entries = [SubscriptionEntry(subscription_id=sub.id, item_id=f"t{n}", source_url=f"https://example.test/{n}",
                                 position=n, title=f"New {n}", artists=["Band"], status="unmatched",
                                 first_seen_at=NOW - timedelta(hours=n + 1)) for n in range(2)]  # fmt: skip
    db.add_all(entries)
    db.commit()
    keys = [item_key("entry", e.id) for e in entries]
    page = admin.get(f"{API}/watch/discoveries", params={"kind": "playlist_change"}).json()
    assert _keys(page) == keys
    first = page["items"][0]
    assert first["actions"] == ["view_source", "dismiss", "snooze", "ignore", "done"]
    assert first["details"]["subscription_id"] == str(sub.id)
    assert admin.post(f"{API}/watch/discoveries/{keys[0]}/dismiss").json()["state"] == "dismissed"
    r = admin.post(f"{API}/watch/discoveries/{keys[1]}/snooze",
                   json={"until": (NOW + timedelta(days=1)).isoformat()})  # fmt: skip
    assert r.status_code == 200 and r.json()["state"] == "snoozed"
    assert _keys(admin.get(f"{API}/watch/discoveries", params={"kind": "playlist_change"}).json()) == []


# --- restrictions and privacy -------------------------------------------------------------------------------------


def test_restrictions_hide_catalog_items_and_each_person_sees_only_their_own(db: Session, client: TestClient,
                                                                             app: Any,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "kid", "restricted")
    _person(admin, "sam")
    kid_user = _user(db, "kid")
    kid_user.restrictions = {"hide_explicit": True}
    clean_band, explicit_band = _artist(db, "Clean", uuid.uuid4()), _artist(db, "Rude", uuid.uuid4())
    _track(db, "Fine", clean_band, explicit=False)
    rude = _track(db, "Rude Song", explicit_band, explicit=True)
    shouty = _recording(db, "Shouty", "Elsewhere")
    shouty.explicit = True
    edit = _group(db, "Rude Edit", explicit_only=True, artist=clean_band)
    db.commit()

    def made(user: User) -> list[InboxItem]:
        shared = [
            _item("rg:clean", artist_id=clean_band.id),
            _item("rg:rude", artist_id=explicit_band.id),  # a release of an artist the kid can't see
            _item("rg:rude-mb", musicbrainz_artist_id=explicit_band.musicbrainz_id),
            _item("ext:explicit", "alternative_version", external_recording_id=shouty.id),
            _item("rg:edit", release_group_id=edit.id),  # its only edition is explicit
            _item("rg:track", track_id=rude.id),
            _item(
                "rg:elsewhere", musicbrainz_artist_id=uuid.uuid4()
            ),  # not in the library: not restricted content
        ]
        return [
            *shared,
            _item(f"rg:only-{user.username}", reasons=[InboxReason("listens_often", "You play X often.")]),
        ]

    _source(monkeypatch, changes, made)
    kid, sam = _as(app, "kid"), _as(app, "sam")
    assert set(_keys(kid.get(f"{API}/watch/discoveries").json())) == {
        "rg:clean",
        "rg:elsewhere",
        "rg:only-kid",
    }
    assert len(_keys(admin.get(f"{API}/watch/discoveries").json())) == 8
    assert kid.get(f"{API}/watch/discoveries/rg:rude").status_code == 404
    # decisions and reasons are per person
    assert admin.post(f"{API}/watch/discoveries/rg:clean/dismiss").status_code == 200
    assert "rg:clean" in _keys(sam.get(f"{API}/watch/discoveries").json())
    assert sam.post(f"{API}/watch/discoveries/rg:only-admin/dismiss").status_code == 404
    assert sam.get(f"{API}/watch/discoveries/rg:only-admin").status_code == 404
    rows = db.scalars(select(WatchInboxState)).all()
    assert [(r.user_id, r.item_key) for r in rows] == [(_user(db).id, "rg:clean")]
    # personalization off: no reason cites listening
    sam.put(f"{API}/watch/preferences", json={"personalization": False})
    mine = next(
        i for i in sam.get(f"{API}/watch/discoveries").json()["items"] if i["item_key"] == "rg:only-sam"
    )
    assert mine["reasons"] == []
    theirs = next(
        i for i in admin.get(f"{API}/watch/discoveries").json()["items"] if i["item_key"] == "rg:only-admin"
    )
    assert theirs["reasons"][0]["code"] == "listens_often"


# --- relevance ----------------------------------------------------------------------------------------------------


def test_explicit_monitoring_ranks_above_anything_speculative(
    db: Session, client: TestClient, frozen: datetime
) -> None:
    complete_setup(client)
    owner = _user(db)
    loved, followed = _artist(db, "Loved"), _artist(db, "Followed")
    for n in range(3):
        song = _track(db, f"Loved {n}", loved)
        db.add(UserTrackStatistics(user_id=owner.id, track_id=song.id, play_count=500))
    db.add(Favorite(user_id=owner.id, entity_type="artist", entity_id=loved.id))
    db.add(FollowedArtist(user_id=owner.id, name="Followed", name_key="followed", artist_id=followed.id))
    db.commit()
    speculative = _item("rg:spec", "search_match", hours=1, artist_id=loved.id,
                        details={"confidence": 1.0, "lossless": True, "provider": "musicbrainz"})  # fmt: skip
    chosen = _item("rg:chosen", "new_release", hours=24 * 60, artist_id=followed.id)
    scored = relevance.score(db, owner, [speculative, chosen])
    (spec_score, spec_reasons), (chosen_score, chosen_reasons) = scored
    assert chosen_score >= 1.0 > spec_score  # the rule, however strong the speculative one is
    assert {r.code for r in spec_reasons} >= {
        "listens_often",
        "likes_artist",
        "high_confidence",
        "lossless_source",
    }
    assert chosen_reasons[0] == InboxReason("follows_artist", "You follow Followed.")
    # the person may weigh monitoring to nothing: then it's the factors alone
    preferences.update(db, owner, {"relevance_weights": {"monitoring_priority": 0}})
    spec_score, _ = relevance.score(db, owner, [speculative])[0]
    chosen_score, _ = relevance.score(db, owner, [chosen])[0]
    assert spec_score > chosen_score
    # personalization off: listening weighs nothing and is never cited
    preferences.update(db, owner, {"personalization": False, "relevance_weights": {}})
    assert all(relevance.weights(db, owner)[f] == 0 for f in preferences.LISTENING_FACTORS)
    (_, reasons), _ = relevance.score(db, owner, [speculative, chosen])
    assert not {r.code for r in reasons} & relevance.LISTENING_REASONS
