"""Sonara Watch (Phase 37), the engine (WE): following and monitoring are independent and work by catalog identity
(outside the library too), pausing, caps, monitored releases owned or not, the pass (one reference at a time, a
failing reference isolated, a shared reference fetched once, leases after a restart, rebuilds over the per-run cap
kept for later), adaptive scheduling, batched
detection through ListenBrainz (a mock transport, never the network), per-provider caps and 429 blocks that defer
instead of failing, provider status and usage, and automatic enrollment with previews and a confirmation threshold.
Nothing here deletes music."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import (
    Artist,
    Collection,
    CollectionHistory,
    DiscoveryFeedback,
    ExternalCatalogReference,
    Favorite,
    FollowedArtist,
    ReleaseEdition,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
    UserTrackStatistics,
)
from sonara.providers.catalog.base import Capability, ExternalCollection, Unavailable
from sonara.services.collections import monitoring, refresh
from sonara.services.external_discovery import following
from sonara.services.watch import clock, detect, schedule, usage
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"


# --- fixtures ----------------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_usage() -> None:
    usage._pending.clear()


@pytest.fixture
def people(app: Any, client: TestClient) -> dict[str, Any]:
    admin = complete_setup(client)
    for name in ("sam", "lea"):
        r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                             "display_name": name.title(), "roles": ["user"]})  # fmt: skip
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


def turn_on(admin: ApiClient, **extra: Any) -> None:
    settings = admin.get(f"{API}/settings/collections").json()
    r = admin.put(f"{API}/settings/collections", json={**settings, "monitoring_enabled": True, **extra})
    assert r.status_code == 200, r.text


def watch_settings(admin: ApiClient, **changes: Any) -> None:
    settings = admin.get(f"{API}/settings/watch").json()
    r = admin.put(f"{API}/settings/watch", json={**settings, **changes})
    assert r.status_code == 200, r.text


def artist(db: Session, name: str = "Band") -> Artist:
    row = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=uuid.uuid4())
    db.add(row)
    db.commit()
    return row


def person(db: Session, name: str) -> User:
    row = db.scalar(select(User).where(User.username == name))
    assert row is not None
    return row


def ref_for(db: Session, mbid: uuid.UUID | None) -> ExternalCatalogReference:
    db.expire_all()
    ref = db.get(ExternalCatalogReference, ("musicbrainz", "artist", str(mbid)))
    assert ref is not None
    return ref


def actions(db: Session, user_id: uuid.UUID, *names: str) -> list[CollectionHistory]:
    return list(db.scalars(select(CollectionHistory).where(
        CollectionHistory.user_id == user_id, CollectionHistory.action.in_(names)).order_by(CollectionHistory.created_at)))  # fmt: skip


# --- following and monitoring by catalog identity ----------------------------------------------------------------


def test_follow_and_monitor_are_independent(app: Any, people: dict[str, Any], db: Session,
                                            emitted: list[Any]) -> None:  # fmt: skip
    turn_on(people["admin"])
    band = artist(db)
    sam_c, sam = _as(app, "sam")
    lea_c, lea = _as(app, "lea")
    try:
        # follow only
        r = sam.post(f"{API}/watch/artists", json={"artist_id": str(band.id)})
        assert r.status_code == 201, r.text
        view = r.json()
        assert view["followed"] is True and view["monitoring_state"] == "off" and view["in_library"] is True
        fid = view["id"]
        # follow and monitor: the same row (one per identity)
        r = sam.post(f"{API}/watch/artists", json={"artist_id": str(band.id), "monitor": {"mode": "future"}})
        assert r.status_code == 201 and r.json()["id"] == fid and r.json()["monitoring_state"] == "active"
        assert r.json()["followed"] is True and r.json()["next_check_at"] is not None
        one = sam.get(f"{API}/watch/artists", params={"artist_id": str(band.id)}).json()["items"]
        assert [f["id"] for f in one] == [fid]  # an artist page finds its row
        # unfollowing keeps monitoring
        r = sam.patch(f"{API}/watch/artists/{fid}", json={"followed": False})
        assert (
            r.status_code == 200
            and r.json()["followed"] is False
            and r.json()["monitoring_state"] == "active"
        )
        assert sam.get(f"{API}/me/following").json()["items"] == []  # Discover's list: follows only
        assert sam.get(f"{API}/artists/{band.id}/monitoring").json()["monitored"] is True
        # following again, then stopping monitoring keeps the follow
        assert sam.patch(f"{API}/watch/artists/{fid}", json={"followed": True}).json()["followed"] is True
        r = sam.patch(f"{API}/watch/artists/{fid}", json={"monitoring": {"mode": "disabled"}})
        assert r.json()["followed"] is True and r.json()["monitoring_state"] == "off"
        assert [f["id"] for f in sam.get(f"{API}/me/following").json()["items"]] == [fid]
        # both off: the row goes (the answer is its last state)
        r = sam.patch(f"{API}/watch/artists/{fid}", json={"followed": False})
        assert (
            r.status_code == 200 and r.json()["followed"] is False and r.json()["monitoring_state"] == "off"
        )
        assert sam.get(f"{API}/watch/artists/{fid}").status_code == 404
        # monitoring without following, outside the library (a MusicBrainz artist)
        mbid = uuid.uuid4()
        r = sam.post(f"{API}/watch/artists", json={"musicbrainz_artist_id": str(mbid), "name": "Elsewhere",
                                                   "follow": False, "monitor": {"mode": "future"}})  # fmt: skip
        assert r.status_code == 201, r.text
        outside = r.json()
        assert outside["followed"] is False and outside["in_library"] is False
        assert outside["monitoring_state"] == "active" and outside["musicbrainz_artist_id"] == str(mbid)
        ref = ref_for(db, mbid)
        assert ref.artist_id is None and ref.next_refresh_at is not None and ref.priority == schedule.EXPLICIT
        listed = sam.get(f"{API}/watch/artists", params={"monitored": "true"}).json()["items"]
        assert [f["name"] for f in listed] == ["Elsewhere"]
        assert sam.get(f"{API}/watch/artists", params={"followed": "true"}).json()["items"] == []
        assert [f["name"] for f in sam.get(f"{API}/watch/artists", params={"q": "ELSE"}).json()["items"]] == [
            "Elsewhere"
        ]
        # one person's follows are never another's
        assert lea.get(f"{API}/watch/artists/{outside['id']}").status_code == 404
        assert lea.get(f"{API}/watch/artists").json()["items"] == []
        assert lea.patch(f"{API}/watch/artists/{outside['id']}", json={"followed": True}).status_code == 404
        # removing stops both (nothing acquired is removed)
        assert sam.delete(f"{API}/watch/artists/{outside['id']}").status_code == 204
        assert db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == person(db, "sam").id)) is None
        sam_id = person(db, "sam").id
        assert [h.action for h in actions(db, sam_id, "followed", "unfollowed")] == [
            "followed", "unfollowed", "followed", "unfollowed"]  # fmt: skip
        assert len([e for e in emitted if e[0] == "artist.followed"]) == 2
    finally:
        sam_c.__exit__(None, None, None)
        lea_c.__exit__(None, None, None)


def test_pause_resume_and_the_monitoring_cap(app: Any, people: dict[str, Any], db: Session,
                                             emitted: list[Any]) -> None:  # fmt: skip
    turn_on(people["admin"], max_monitored_artists_per_user=1)
    one, two = artist(db, "One"), artist(db, "Two")
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.post(f"{API}/watch/artists", json={"artist_id": str(one.id), "follow": False,
                                                   "monitor": {"mode": "future"}})  # fmt: skip
        assert r.status_code == 201, r.text
        fid = r.json()["id"]
        r = sam.post(f"{API}/watch/artists/{fid}/pause")
        assert r.status_code == 200, r.text
        assert r.json()["monitoring_state"] == "paused" and r.json()["monitoring_paused_reason"] == "person"
        assert r.json()["next_check_at"] is None
        # a paused artist isn't refreshed (its reference isn't claimed), nothing is removed
        ref = ref_for(db, one.musicbrainz_id)
        claimable = db.scalar(select(ExternalCatalogReference.external_id).where(
            ExternalCatalogReference.external_id == ref.external_id, refresh.monitored_clause(automatic=False)))  # fmt: skip
        assert claimable is None
        # a paused artist still counts toward the limit
        r = sam.post(f"{API}/watch/artists", json={"artist_id": str(two.id), "monitor": {"mode": "future"}})
        assert (
            r.status_code == 409 and r.json()["error"]["details"]["limit"] == "max_monitored_artists_per_user"
        )
        r = sam.post(f"{API}/watch/artists/{fid}/resume")
        assert r.status_code == 200 and r.json()["monitoring_state"] == "active"
        sam_id = person(db, "sam").id
        logged = actions(db, sam_id, "monitoring_paused", "monitoring_resumed")
        assert [(h.action, h.details["reason"]) for h in logged] == [("monitoring_paused", "person"),
                                                                    ("monitoring_resumed", "person")]  # fmt: skip
        assert [e[0] for e in emitted if e[0].startswith("watch.monitoring_")] == [
            "watch.monitoring_paused", "watch.monitoring_resumed"]  # fmt: skip
        # a pause the limit made resumes only when there's room
        row = db.get(FollowedArtist, uuid.UUID(fid))
        assert row is not None
        row.monitoring_paused_at, row.monitoring_paused_reason = clock.now(), "cap"
        db.add(FollowedArtist(user_id=sam_id, name="Three", name_key="three", musicbrainz_artist_id=uuid.uuid4(),
                              monitoring="future", followed=False))  # fmt: skip
        db.commit()
        r = sam.post(f"{API}/watch/artists/{fid}/resume")
        assert (
            r.status_code == 409 and r.json()["error"]["details"]["limit"] == "max_monitored_artists_per_user"
        )
    finally:
        sam_c.__exit__(None, None, None)


def test_the_follow_cap_counts_follows_only(app: Any, people: dict[str, Any], db: Session) -> None:
    turn_on(people["admin"])
    watch_settings(people["admin"], max_followed_artists_per_user=1)
    one, two = artist(db, "One"), artist(db, "Two")
    sam_c, sam = _as(app, "sam")
    try:
        assert sam.post(f"{API}/me/following", json={"artist_id": str(one.id)}).status_code == 201
        r = sam.post(f"{API}/watch/artists", json={"artist_id": str(two.id)})
        assert (
            r.status_code == 409 and r.json()["error"]["details"]["limit"] == "max_followed_artists_per_user"
        )
        # monitoring without following isn't a follow
        r = sam.post(f"{API}/watch/artists", json={"artist_id": str(two.id), "follow": False, "monitor": {}})
        assert r.status_code == 201 and r.json()["followed"] is False
        # following it now would pass the limit
        r = sam.patch(f"{API}/watch/artists/{r.json()['id']}", json={"followed": True})
        assert r.status_code == 409
    finally:
        sam_c.__exit__(None, None, None)


def test_monitoring_a_release_group_owned_or_not(app: Any, people: dict[str, Any], db: Session) -> None:
    turn_on(people["admin"])
    group = ReleaseGroup(title="Someday", title_key="someday", musicbrainz_release_group_id=uuid.uuid4(),
                         primary_type="album", first_release_date="2027-03-01")  # fmt: skip
    db.add(group)
    db.flush()
    edition = ReleaseEdition(release_group_id=group.id, title="Someday")
    db.add(edition)
    db.commit()
    sam_c, sam = _as(app, "sam")
    lea_c, lea = _as(app, "lea")
    try:
        r = sam.post(f"{API}/watch/releases/{group.id}/monitor",
                     json={"preferred_edition_id": str(edition.id)})  # fmt: skip
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["kind"] == "release_group" and body["name"] == "Someday" and body["state"] == "active"
        ref = db.get(ExternalCatalogReference,
                     ("musicbrainz", "release_group", str(group.musicbrainz_release_group_id)))  # fmt: skip
        assert ref is not None and ref.next_refresh_at is not None
        state = sam.get(f"{API}/watch/releases/{group.id}/monitoring").json()
        assert state["monitored"] is True and state["mode"] == "selected" and state["state"] == "active"
        assert state["covered_by"] is None and state["next_check_at"] is not None
        assert lea.get(f"{API}/watch/releases/{group.id}/monitoring").json()["monitored"] is False
        assert sam.post(f"{API}/watch/releases/{group.id}/pause").json()["state"] == "paused"
        assert sam.post(f"{API}/watch/releases/{group.id}/resume").json()["state"] == "active"
        r = sam.post(f"{API}/watch/releases/{group.id}/refresh")
        assert r.status_code == 202 and r.json()["job"]["kind"] == "refresh"
        assert lea.post(f"{API}/watch/releases/{group.id}/pause").status_code == 404  # not hers
        assert sam.post(f"{API}/watch/releases/{uuid.uuid4()}/monitor", json={}).status_code == 404
        assert sam.delete(f"{API}/watch/releases/{group.id}/monitor").status_code == 204
        db.expire_all()
        collection = db.get(Collection, uuid.UUID(body["id"]))
        assert (
            collection is not None and collection.state == "archived" and collection.monitoring == "disabled"
        )
        # monitoring again brings the same collection back
        assert sam.post(f"{API}/watch/releases/{group.id}/monitor", json={}).json()["id"] == body["id"]
    finally:
        sam_c.__exit__(None, None, None)
        lea_c.__exit__(None, None, None)


# --- provider status and usage -----------------------------------------------------------------------------------


def test_a_release_the_persons_restrictions_hide_isnt_found_for_monitoring(app: Any, people: dict[str, Any],
                                                                            db: Session) -> None:  # fmt: skip
    turn_on(people["admin"])
    group = ReleaseGroup(
        title="Rough", title_key="rough", primary_type="album", first_release_date="2027-03-01"
    )
    db.add(group)
    db.flush()
    db.add(ReleaseEdition(release_group_id=group.id, title="Rough", edition_kinds=["explicit"]))
    lea_user = person(db, "lea")
    lea_user.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    sam_c, sam = _as(app, "sam")
    lea_c, lea = _as(app, "lea")
    try:
        # every edition is explicit and lea hides explicit music: as if it didn't exist (the release routes' rule)
        assert lea.get(f"{API}/watch/releases/{group.id}/monitoring").status_code == 404
        assert lea.post(f"{API}/watch/releases/{group.id}/monitor", json={}).status_code == 404
        assert db.scalar(select(Collection).where(Collection.owner_id == lea_user.id)) is None
        assert sam.get(f"{API}/watch/releases/{group.id}/monitoring").json()["monitored"] is False
        assert sam.post(f"{API}/watch/releases/{group.id}/monitor", json={}).status_code == 201
    finally:
        sam_c.__exit__(None, None, None)
        lea_c.__exit__(None, None, None)


def test_follow_and_monitoring_changes_refresh_the_persons_smart_playlists(
    app: Any, people: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Smart playlists may filter on "Artist you follow", "Artist you monitor" and "Composition you monitor"."""
    from sonara.models import MonitoringTarget
    from sonara.services.discovery import smart
    from sonara.services.watch import targets

    turn_on(people["admin"])
    band = artist(db)
    sam_user = person(db, "sam")
    dirty: list[uuid.UUID | None] = []
    real = smart.mark_dirty
    monkeypatch.setattr(smart, "mark_dirty",
                        lambda d, *, owner_id=None: dirty.append(owner_id) or real(d, owner_id=owner_id))  # fmt: skip
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.post(f"{API}/watch/artists", json={"artist_id": str(band.id)})
        assert r.status_code == 201 and dirty == [sam_user.id], (r.text, dirty)  # followed
        fid = r.json()["id"]
        dirty.clear()
        r = sam.patch(f"{API}/watch/artists/{fid}", json={"monitoring": {"mode": "future"}})
        assert r.json()["monitoring_state"] == "active" and sam_user.id in dirty  # monitoring started
        dirty.clear()
        r = sam.patch(f"{API}/watch/artists/{fid}", json={"monitoring": {"mode": "disabled"}})
        assert r.json()["monitoring_state"] == "off" and sam_user.id in dirty  # monitoring stopped
        dirty.clear()
        assert sam.patch(f"{API}/watch/artists/{fid}", json={"followed": False}).status_code == 200
        assert sam_user.id in dirty  # unfollowed
    finally:
        sam_c.__exit__(None, None, None)
    # a composition target paused or resumed
    target = MonitoringTarget(user_id=sam_user.id, kind="composition", ref_provider="musicbrainz", ref_kind="work",
                              ref_external_id=str(uuid.uuid4()), name="A song")  # fmt: skip
    db.add(target)
    db.commit()
    dirty.clear()
    targets.pause(db, sam_user, target.id)
    assert dirty == [sam_user.id]


def test_provider_status_and_usage(app: Any, people: dict[str, Any], db: Session) -> None:
    usage.record("musicbrainz", requests=3, errors=1)
    usage.rollup(db)
    db.commit()
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.get(f"{API}/watch/providers")
        assert r.status_code == 200, r.text
        listed = [p["provider"] for p in r.json()["items"]]
        assert len(listed) == len(
            set(listed)
        )  # one row each (ListenBrainz is also the history import's provider)
        items = {p["provider"]: p for p in r.json()["items"]}
        mb = items["musicbrainz"]
        assert (mb["requests_today"], mb["errors_today"], mb["cap_today"]) == (3, 1, 2000)
        assert "artist_discography" in mb["capabilities"] and mb["health"] in ("ok", "degraded")
        assert any(u["capability"] == "event_notifications" for u in mb["unavailable"])
        assert items["listenbrainz"]["capabilities"] == ["upcoming_releases"]
        assert items["spotify"]["unavailable"]  # what it can't do is said, not hidden
        assert sam.get(f"{API}/watch/provider-usage").status_code == 403
    finally:
        sam_c.__exit__(None, None, None)
    rows = people["admin"].get(f"{API}/watch/provider-usage").json()["items"]
    assert [(u["provider"], u["requests"], u["errors"], u["cap"]) for u in rows] == [
        ("musicbrainz", 3, 1, 2000)
    ]


# --- automatic enrollment ----------------------------------------------------------------------------------------


def test_enrollment_previews_and_proposes_above_the_threshold(app: Any, people: dict[str, Any],
                                                              db: Session) -> None:  # fmt: skip
    from sonara.services.collections import enroll

    turn_on(people["admin"], enrollment_enabled=True)
    sam_id = person(db, "sam").id
    liked = [artist(db, f"Liked {n}") for n in range(3)]
    for a in liked:
        db.add(Favorite(user_id=sam_id, entity_type="artist", entity_id=a.id))
    monitoring.save_prefs(db, sam_id, {"enrollment": {"enabled": True, "favorites": True}})
    db.commit()
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.get(f"{API}/watch/enrollment/candidates")
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        assert {i["name"] for i in items} == {"Liked 0", "Liked 1", "Liked 2"}
        assert {(i["rule"], i["action"]) for i in items} == {("favorites", "enroll")}
        assert all(i["reason"] for i in items)
        # above the confirmation threshold a run proposes instead
        watch_settings(people["admin"], enrollment_confirm_over=2)
        assert {i["action"] for i in sam.get(f"{API}/watch/enrollment/candidates").json()["items"]} == {
            "propose"
        }
    finally:
        sam_c.__exit__(None, None, None)
    result = enroll.run(db)
    db.commit()
    assert result["proposed"] == 3 and result["enrolled"] == 0
    assert monitoring.monitored_artist_ids(db, sam_id) == set()
    sam_user = person(db, "sam")
    inbox = schedule.inbox_items(db, sam_user, since=None, limit=50)
    assert sorted(i.title for i in inbox if i.kind == "artist_proposal") == ["Liked 0", "Liked 1", "Liked 2"]
    assert all("monitor_artist" in i.actions for i in inbox if i.kind == "artist_proposal")
    assert enroll.run(db)["proposed"] == 0  # proposed once, not every day
    db.commit()
    # within the threshold, enrollment monitors without following
    watch_settings(people["admin"], enrollment_confirm_over=10)
    result = enroll.run(db)
    db.commit()
    assert result["enrolled"] == 3
    rows = list(db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == sam_id)))
    assert len(rows) == 3 and all(not f.followed and f.monitoring != "disabled" for f in rows)
    assert len(actions(db, sam_id, "enrolled")) == 3
    assert [
        i for i in schedule.inbox_items(db, sam_user, since=None, limit=50) if i.kind == "artist_proposal"
    ] == []


def test_enrollment_rules_listening_recommendations_and_follows(app: Any, people: dict[str, Any],
                                                                db: Session) -> None:  # fmt: skip
    from sonara.services.collections import enroll

    turn_on(people["admin"], enrollment_enabled=True)
    sam = person(db, "sam")
    alpha, quiet = artist(db, "Alpha"), artist(db, "Quiet")
    artist(db, "Beta")  # liked in Discover
    for who, minutes in ((alpha, 40), (quiet, 5)):
        track = Track(title=f"{who.name} song", title_normalized=f"{who.name.lower()} song",
                      search_text=who.name.lower())  # fmt: skip
        db.add(track)
        db.flush()
        db.add(TrackArtist(track_id=track.id, artist_id=who.id, role="primary"))
        db.add(UserTrackStatistics(user_id=sam.id, track_id=track.id, play_count=minutes,
                                   total_listened_ms=minutes * 60_000))  # fmt: skip
    db.add(DiscoveryFeedback(user_id=sam.id, subject="artist", subject_key="beta", action="like"))
    gamma = uuid.uuid4()
    db.add(FollowedArtist(user_id=sam.id, name="Gamma", name_key="gamma", musicbrainz_artist_id=gamma,
                          followed=True, followed_at=clock.now()))  # fmt: skip
    db.commit()
    rules = {"enabled": True, "min_minutes": 30, "recommendations": True, "followed": True}
    found = enroll.preview(db, sam, rules=rules)
    assert {(i["name"], i["rule"], i["action"]) for i in found} == {
        ("Alpha", "min_minutes", "enroll"), ("Beta", "recommendations", "enroll"), ("Gamma", "followed", "enroll")}  # fmt: skip
    assert next(i for i in found if i["name"] == "Gamma")["musicbrainz_artist_id"] == gamma
    assert [i["name"] for i in enroll.preview(db, sam, rules={"top_artists": 1})] == ["Alpha"]
    with pytest.raises(ValidationFailed):
        enroll.preview(db, sam, rules={"min_minutes": 0})
    # an artist followed outside the library is enrolled by its MusicBrainz id
    monitoring.save_prefs(db, sam.id, {"enrollment": {"enabled": True, "followed": True}})
    db.commit()
    assert enroll.run(db)["enrolled"] == 1
    db.commit()
    row = db.scalar(select(FollowedArtist).where(FollowedArtist.musicbrainz_artist_id == gamma))
    assert row is not None and row.followed and row.monitoring != "disabled"
    assert ref_for(db, gamma).artist_id is None


# --- the pass ----------------------------------------------------------------------------------------------------


@dataclass
class FakeCatalog:
    id: str = "musicbrainz"
    name: str = "MusicBrainz"
    discography: list[ExternalCollection] = field(default_factory=list)
    fail: Exception | None = None
    asked: list[str] = field(default_factory=list)
    capabilities: frozenset[Capability] = frozenset(
        {Capability.ARTIST_DISCOGRAPHY, Capability.RELEASE_GROUPS, Capability.UPCOMING_RELEASES}
    )

    def available(self) -> bool:
        return True

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities

    def get_artist_discography(self, artist_id: str, *, release_types: Any = None, limit: int = 100,
                               offset: int = 0) -> list[ExternalCollection]:  # fmt: skip
        self.asked.append(artist_id)
        if self.fail is not None:
            raise self.fail
        return self.discography[offset : offset + limit]

    def get_upcoming_releases(self, artist_id: str, *, limit: int = 50) -> list[ExternalCollection]:
        self.asked.append(f"upcoming:{artist_id}")
        return []


def release(ident: str, title: str, when: str) -> ExternalCollection:
    return ExternalCollection(provider="musicbrainz", kind="release_group", id=ident, name=title, release_date=when,
                              release_type="album", secondary_types=[], editions=[])  # fmt: skip


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> FakeCatalog:
    from sonara.providers.catalog import registry
    from sonara.services.collections import acquire, requirements
    from sonara.services.collections import catalog as catalog_service

    fake = FakeCatalog()
    monkeypatch.setattr(registry, "get", lambda provider_id: fake if provider_id == "musicbrainz" else None)

    def store(db: Session, provider: str, found: ExternalCollection, *,
              artist_id: uuid.UUID | None = None) -> ReleaseGroup:  # fmt: skip
        ref = db.get(ExternalCatalogReference, (provider, "release_group", found.id))
        group = (
            db.get(ReleaseGroup, ref.release_group_id) if ref is not None and ref.release_group_id else None
        )
        if group is None:
            group = ReleaseGroup(title=found.name, title_key=found.name.lower(), artist_id=artist_id,
                                 primary_type=found.release_type, first_release_date=found.release_date)  # fmt: skip
            db.add(group)
            db.flush()
            db.add(ExternalCatalogReference(provider=provider, kind="release_group", external_id=found.id,
                                            release_group_id=group.id, state="ok"))  # fmt: skip
            db.flush()
        return group

    monkeypatch.setattr(catalog_service, "store_release_group", store)
    monkeypatch.setattr(catalog_service, "fetch_release", lambda db, edition, *, budget: True)
    monkeypatch.setattr(requirements, "rebuild", lambda db, collection: {"added": 0})
    monkeypatch.setattr(acquire, "complete", lambda *a, **k: None)
    monkeypatch.setattr(acquire, "check_collection_mode", lambda *a, **k: None)
    return fake


@pytest.fixture
def server(app: Any, client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    for name in ("sam", "lea"):
        r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                             "display_name": name.title(), "roles": ["user"]})  # fmt: skip
        assert r.status_code == 201, r.text
    turn_on(admin)
    return {"admin": admin}


def monitor(db: Session, who: str, band: Artist) -> FollowedArtist:
    user = person(db, who)
    monitoring.monitor_artist(db, user, band.id, {"mode": "future"}, follow=False)
    db.commit()
    row = monitoring.find_follow(db, user.id, band)
    assert row is not None
    return row


def monitor_outside(db: Session, who: str, mbid: uuid.UUID, name: str) -> FollowedArtist:
    user = person(db, who)
    row = following.monitor_row(db, user, musicbrainz_artist_id=mbid, name=name)
    monitoring.monitor_follow(db, user, row, {"mode": "future"})
    db.commit()
    return row


def checked(db: Session, mbid: uuid.UUID | None, *, due_in: timedelta = timedelta(days=7)) -> None:
    """The reference was fetched before and isn't due."""
    ref = ref_for(db, mbid)
    ref.fetched_at, ref.state, ref.next_refresh_at = (
        clock.now() - timedelta(days=1),
        "ok",
        clock.now() + due_in,
    )
    db.commit()


def due(db: Session, mbid: uuid.UUID | None, *, ago: timedelta = timedelta(minutes=1)) -> None:
    ref = ref_for(db, mbid)
    ref.next_refresh_at = clock.now() - ago
    db.commit()


def test_one_failing_reference_doesnt_stop_the_pass_and_a_shared_one_is_fetched_once(
    server: dict[str, Any], db: Session, catalog: FakeCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = artist(db, "One"), artist(db, "Two")
    monitor(db, "sam", one)
    monitor(db, "lea", one)  # two people, one reference
    monitor(db, "sam", two)
    catalog.discography = [release("g1", "Old", "2001-01-01")]
    original = refresh._refresh_reference

    def flaky(
        db: Session, ref: ExternalCatalogReference, budget: Any, result: dict[str, Any], **kw: Any
    ) -> Any:
        if ref.external_id == str(two.musicbrainz_id):
            raise RuntimeError("boom")
        return original(db, ref, budget, result, **kw)

    monkeypatch.setattr(refresh, "_refresh_reference", flaky)
    result = refresh.run_due(db)
    db.commit()
    assert catalog.asked == [
        str(one.musicbrainz_id)
    ]  # once for both people; no separate upcoming browse (WC8)
    assert result["failed"] == 1
    good, bad = ref_for(db, one.musicbrainz_id), ref_for(db, two.musicbrainz_id)
    assert good.fetched_at is not None and good.failures == 0 and good.checked_at is not None
    assert bad.failures == 1 and bad.fetched_at is None and "RuntimeError" in (bad.last_error or "")
    assert timedelta(minutes=55) < bad.next_refresh_at - clock.now() <= timedelta(minutes=60)  # type: ignore[operator]


def test_an_artist_outside_the_library_is_refreshed_by_identity_and_a_dead_pass_releases_its_lease(
    server: dict[str, Any], db: Session, catalog: FakeCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    mbid = uuid.uuid4()
    monitor_outside(db, "sam", mbid, "Elsewhere")
    announced: list[tuple[Any, list[str]]] = []
    monkeypatch.setattr(refresh, "announce_releases",
                        lambda db, artist_id, groups, **kw: announced.append((artist_id, [g.title for g in groups])))  # fmt: skip
    catalog.discography = [release("g1", "Far Away", "2003-01-01"), release("g2", "Soon", "2099-01-01")]
    refresh.run_due(db)
    db.commit()
    assert catalog.asked == [str(mbid)]
    assert announced == [
        (None, ["Soon"])
    ]  # the first refresh is a baseline: only what's upcoming is announced
    ref = ref_for(db, mbid)
    assert ref.fetched_at is not None and ref.artist_id is None
    # a pass that claimed the reference and died: it isn't asked again until the lease ends
    now = clock.now()
    ref.next_refresh_at = now + refresh.LEASE
    db.commit()
    refresh.run_due(db)
    db.commit()
    assert catalog.asked == [str(mbid)]
    monkeypatch.setattr(clock, "now", lambda: now + refresh.LEASE + timedelta(minutes=1))
    refresh.run_due(db)
    db.commit()
    assert catalog.asked == [str(mbid), str(mbid)]


def test_a_release_of_an_artist_outside_the_library_is_announced_through_watch(
    server: dict[str, Any], db: Session, catalog: FakeCatalog
) -> None:
    """``announce_releases`` with ``artist_id`` None (no stand-in): the monitor is told through Watch's notify.send,
    and the history names no library artist."""
    from sonara.models import Notification
    from sonara.services import notifications

    mbid = uuid.uuid4()
    monitor_outside(db, "sam", mbid, "Elsewhere")
    sam_user = person(db, "sam")
    notifications.set_frequency(db, sam_user, "watch", "instant")
    db.commit()
    catalog.discography = [release("g1", "Far Away", "2003-01-01"), release("g2", "Soon", "2099-01-01")]
    result = refresh.run_due(db)
    db.commit()
    assert result["upcoming"] == 1, result
    rows = actions(db, sam_user.id, "release_discovered")
    assert [r.details["title"] for r in rows] == ["Soon"] and rows[0].details["artist_id"] is None
    notes = list(db.scalars(select(Notification).where(Notification.user_id == sam_user.id)))
    assert [(n.category, n.title) for n in notes] == [("watch", "Elsewhere announced Soon")]
    assert notes[0].data["release_group_id"] == rows[0].details["release_group_id"]
    assert notes[0].data["artist_id"] is None


def test_adaptive_schedule(server: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    now = clock.now()
    today = now.date()
    ref = ExternalCatalogReference(provider="musicbrainz", kind="artist", external_id="x", failures=0)
    monkeypatch.setattr(schedule.random, "uniform", lambda a, b: 0.0)

    def every(**kw: Any) -> float:
        kw.setdefault("upcoming", None)
        kw.setdefault("last_release", None)
        return (schedule.next_refresh_at(db, ref, now=now, **kw) - now) / timedelta(hours=1)

    assert every(upcoming=today + timedelta(days=2)) == 4  # around release day
    assert every(upcoming=today - timedelta(days=1), last_release=today - timedelta(days=1)) == 4
    assert every(upcoming=today + timedelta(days=20)) == 24  # announced, near
    assert every(upcoming=today + timedelta(days=60)) == 168  # active: something announced
    assert every(last_release=today - timedelta(days=100)) == 168  # active: released recently
    assert every(last_release=today - timedelta(days=400)) == 336  # inactive
    assert every() == 336
    assert every(wanted=timedelta(hours=72)) == 72  # what the monitors chose replaces the steady interval
    assert (
        every(upcoming=today + timedelta(days=2), wanted=timedelta(hours=72)) == 4
    )  # release days never wait
    monkeypatch.setattr(schedule.random, "uniform", lambda a, b: b)
    assert every(last_release=today - timedelta(days=100)) == pytest.approx(168 * 1.15)
    # failures back off without jitter, and never before a provider's 429 block ends
    for failures, hours in ((1, 1), (2, 2), (3, 4), (20, 168)):
        ref.failures = failures
        assert every(failed=True) == hours
    usage.block(db, "musicbrainz", now + timedelta(hours=10))
    ref.failures = 1
    assert every(failed=True) == pytest.approx(10)


def test_batched_detection_marks_monitored_artists_with_something_new(
    server: dict[str, Any], db: Session, catalog: FakeCatalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.providers.catalog import http

    alpha, beta, other = artist(db, "Alpha"), artist(db, "Beta"), artist(db, "Other")
    monitor(db, "sam", alpha)
    monitor(db, "sam", beta)
    gamma = uuid.uuid4()
    monitor_outside(db, "lea", gamma, "Gamma")
    for mbid in (alpha.musicbrainz_id, beta.musicbrainz_id, gamma):
        checked(db, mbid)
    known = uuid.uuid4()
    db.add(ReleaseGroup(title="Known", title_key="known", musicbrainz_release_group_id=known))
    db.commit()

    def entry(artists: list[Any], group: uuid.UUID, title: str = "New <b>One</b>") -> dict[str, Any]:
        return {"artist_mbids": [str(a) for a in artists], "release_group_mbid": str(group),
                "release_mbid": str(uuid.uuid4()), "release_name": title, "release_date": "2026-12-04",
                "release_group_primary_type": "Album"}  # fmt: skip

    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"payload": {"releases": [
            entry([alpha.musicbrainz_id], uuid.uuid4()), entry([gamma, other.musicbrainz_id], uuid.uuid4()),
            entry([beta.musicbrainz_id], known), entry([uuid.uuid4()], uuid.uuid4()), {"artist_mbids": []},
        ]}})  # fmt: skip

    monkeypatch.setattr(http, "transport", httpx.MockTransport(answer))
    result = detect.run(db)
    db.commit()
    assert len(requests) == 1 and requests[0].url.path == "/1/explore/fresh-releases/"
    assert requests[0].url.params["days"] == "30" and requests[0].url.params["future"] == "true"
    assert result == {"fetched": 4, "matched": 2, "marked": 2}
    for mbid in (alpha.musicbrainz_id, gamma):
        ref = ref_for(db, mbid)
        assert ref.priority == schedule.DETECTED and ref.next_refresh_at <= clock.now()  # type: ignore[operator]
    assert ref_for(db, beta.musicbrainz_id).priority == schedule.EXPLICIT  # its release was known already
    assert db.get(ExternalCatalogReference, ("musicbrainz", "artist", str(other.musicbrainz_id))) is None
    assert usage.today(db)["listenbrainz"]["requests"] == 1
    # detected artists are checked first; afterwards they're back to normal priority
    due(db, beta.musicbrainz_id, ago=timedelta(days=2))
    monkeypatch.setattr(refresh, "ARTISTS_PER_RUN", 2)
    monkeypatch.setattr(refresh, "announce_releases", lambda *a, **k: None)
    refresh.run_due(db)
    db.commit()
    assert sorted(catalog.asked) == sorted([str(alpha.musicbrainz_id), str(gamma)])
    assert ref_for(db, alpha.musicbrainz_id).priority == schedule.EXPLICIT


def test_batched_detection_failures_count_and_a_429_blocks_listenbrainz(
    server: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.providers.catalog import listenbrainz

    alpha = artist(db, "Alpha")
    monitor(db, "sam", alpha)

    def busy(*, days: int, around: Any = None) -> Any:
        raise Unavailable("listenbrainz is busy (HTTP 429)")

    monkeypatch.setattr(listenbrainz, "fresh_releases", busy)
    assert detect.run(db) == {"fetched": 0, "matched": 0, "marked": 0, "failed": 1}
    db.commit()
    until = usage.blocked_until(db, "listenbrainz")
    assert until is not None and until > clock.now() + timedelta(minutes=55)
    assert usage.today(db)["listenbrainz"]["throttled"] == 1
    # blocked: nothing is asked, the run is deferred
    assert detect.run(db) == {"fetched": 0, "matched": 0, "marked": 0, "deferred": 1}


def test_provider_caps_and_429_blocks_defer_without_failing(
    server: dict[str, Any], db: Session, catalog: FakeCatalog, emitted: list[Any]
) -> None:
    watch_settings(server["admin"], provider_requests_per_day={"musicbrainz": 1, "listenbrainz": 24})
    one, two = artist(db, "One"), artist(db, "Two")
    monitor(db, "sam", one)
    monitor(db, "sam", two)
    catalog.discography = [release("g1", "Old", "2001-01-01")]
    result = refresh.run_due(db)
    db.commit()
    assert len(catalog.asked) == 1 and result["deferred"] == 1 and result["failed"] == 0
    waiting = [
        r for r in (ref_for(db, one.musicbrainz_id), ref_for(db, two.musicbrainz_id)) if r.fetched_at is None
    ]
    assert len(waiting) == 1 and waiting[0].failures == 0 and waiting[0].next_refresh_at <= clock.now()  # type: ignore[operator]
    quota = list(db.scalars(select(CollectionHistory).where(CollectionHistory.action == "quota_reached")))
    assert len(quota) == 1 and quota[0].user_id is None
    assert (
        quota[0].details["quota"] == "provider_requests_per_day"
        and quota[0].details["provider"] == "musicbrainz"
    )
    assert [e[1]["quota"] for e in emitted if e[0] == "watch.quota_reached"] == ["provider_requests_per_day"]
    refresh.run_due(db)  # still capped today: nothing asked, reported once a day
    db.commit()
    assert len(catalog.asked) == 1
    assert (
        len(list(db.scalars(select(CollectionHistory).where(CollectionHistory.action == "quota_reached"))))
        == 1
    )
    # a 429 blocks the provider: references wait for the block instead of failing again and again
    watch_settings(server["admin"], provider_requests_per_day={"musicbrainz": 100, "listenbrainz": 24})
    catalog.fail = Unavailable("MusicBrainz is busy (HTTP 429)")
    result = refresh.run_due(db)
    db.commit()
    assert result["failed"] == 1 and len(catalog.asked) == 2
    until = usage.blocked_until(db, "musicbrainz")
    assert until is not None and until > clock.now() + timedelta(minutes=55)
    failing = waiting[0].external_id
    catalog.fail = None
    due(db, uuid.UUID(failing))
    result = refresh.run_due(db)
    db.commit()
    assert len(catalog.asked) == 2 and result["deferred"] == 1 and result["failed"] == 0
    assert ref_for(db, uuid.UUID(failing)).next_refresh_at == until


def test_a_profiles_refresh_priority_goes_first_when_the_budget_runs_out(
    server: dict[str, Any], db: Session, catalog: FakeCatalog
) -> None:
    """``refresh_priority``: among the artists a pass claims, those whose monitors' resolved profiles rank higher are
    refreshed first (after batched detection's finds), whatever has been due longer."""
    from sonara.models import CollectionProfile

    watch_settings(server["admin"], provider_requests_per_day={"musicbrainz": 1, "listenbrainz": 24})
    early, ranked = artist(db, "Due Longer"), artist(db, "Ranked Higher")
    monitor(db, "sam", early)
    follow = monitor(db, "lea", ranked)
    lea = person(db, "lea")
    profile = CollectionProfile(owner_id=lea.id, created_by_id=lea.id, scope="personal", name="Mine first",
                                settings={"refresh_priority": 50}, origin="user")  # fmt: skip
    db.add(profile)
    db.flush()
    follow.profile_id = profile.id
    db.commit()
    due(db, early.musicbrainz_id, ago=timedelta(hours=5))
    due(db, ranked.musicbrainz_id, ago=timedelta(minutes=1))
    refs = [ref_for(db, early.musicbrainz_id), ref_for(db, ranked.musicbrainz_id)]
    assert refresh._profile_priority(db, refs[0]) == 0 and refresh._profile_priority(db, refs[1]) == 50
    catalog.discography = [release("g1", "Old", "2001-01-01")]
    result = refresh.run_due(db)
    db.commit()
    assert catalog.asked == [str(ranked.musicbrainz_id)] and result["deferred"] == 1, result
    # batched detection's finds still come first
    detected = ref_for(db, early.musicbrainz_id)
    detected.priority = schedule.DETECTED
    db.commit()
    ordered = refresh._by_profile_priority(db, [(ref_for(db, ranked.musicbrainz_id), None), (detected, None)])
    assert [r.external_id for r, _ in ordered] == [str(early.musicbrainz_id), str(ranked.musicbrainz_id)]


def test_rebuilds_over_the_per_run_cap_wait_for_the_next_passes_never_dropped(
        people: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """WC7: a refresh that changes more monitored collections than ``REBUILDS_PER_RUN`` rebuilds the rest later."""
    sam = person(db, "sam")
    collections = [Collection(kind="artist", owner_id=sam.id, name=f"C{i}", monitoring="future", state="active")
                   for i in range(3)]  # fmt: skip
    db.add_all(collections)
    ref = ExternalCatalogReference(
        provider="musicbrainz", kind="artist", external_id=str(uuid.uuid4()), name="Band"
    )
    db.add(ref)
    db.flush()
    rebuilt: list[uuid.UUID] = []

    def fake_rebuild(db: Session, collection: Collection, result: dict[str, Any], **_: Any) -> None:
        rebuilt.append(collection.id)
        collection.refreshed_at = clock.now()

    monkeypatch.setattr(refresh, "rebuild", fake_rebuild)
    monkeypatch.setattr(refresh, "REBUILDS_PER_RUN", 1)
    refresh._mark_rebuild(ref, clock.now(), [str(c.id) for c in collections])
    db.commit()
    for _ in range(3):
        refresh._rebuild_deferred(db, {})
        db.commit()
    assert sorted(rebuilt) == sorted(c.id for c in collections)  # each once, none dropped
    db.expire_all()
    stored = db.get(ExternalCatalogReference, (ref.provider, ref.kind, ref.external_id))
    assert stored is not None and "rebuild_after" not in (stored.details or {})
    refresh._rebuild_deferred(db, {})
    assert len(rebuilt) == 3  # the marker is gone: nothing rebuilt twice
