"""Sonara Watch (Phase 37) music video monitoring with a database: a channel's feed read through ``core/outbound``
(recorded answer, conditional requests, server-side request forgery refused), classification and filters per person,
each person's policy (notify, saved for later, an automatic copy only of the kinds chosen and within the video and
acquisition limits, waiting and retried), association with recordings, shared change events, artists' videos one
recording at a time (never bulk searches) within the budget, and the routes."""

from __future__ import annotations

import socket
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.errors import Conflict, ValidationFailed
from sonara.models import (
    Artist,
    CatalogChangeEvent,
    CollectionHistory,
    DownloadJob,
    ExternalCatalogReference,
    FollowedArtist,
    MonitoringTarget,
    MusicVideo,
    Track,
    TrackArtist,
    TrackVideoLink,
    User,
    WatchVideoDiscovery,
)
from sonara.providers.acquisition import youtube
from sonara.providers.acquisition.base import CollectionInfo
from sonara.services.collections import limits
from sonara.services.collections import videos as collection_videos
from sonara.services.watch import base, clock, events, notify, videos
from sonara.services.watch.types import ReferenceKey
from tests.helpers import ApiClient, login
from tests.integration.fakes import V1, V2, FakeProvider, grant

pytestmark = pytest.mark.integration

API = "/api/v1"
CH = "UCkestrelkestrelkestrel1"
FEED = Path(__file__).resolve().parents[1] / "fixtures" / "youtube_channel_feed.xml"
STARTED = datetime(
    2026, 12, 5, tzinfo=UTC
)  # when the targets started watching (the feed's uploads are just before)


class FeedServer:
    """YouTube's feed endpoint, answering from a recorded feed (ETag, 304 when unchanged)."""

    def __init__(self) -> None:
        self.content = FEED.read_bytes()
        self.etag = '"v1"'
        self.status = 200
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("host") != "www.youtube.com" or request.url.path != "/feeds/videos.xml":
            return httpx.Response(404)
        if self.status != 200:
            return httpx.Response(self.status)
        if request.headers.get("if-none-match") == self.etag:
            return httpx.Response(304)
        return httpx.Response(200, content=self.content,
                              headers={"etag": self.etag, "content-type": "application/atom+xml"})  # fmt: skip


def _resolve_to(address: str) -> Any:
    return lambda host, port, **_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]


@pytest.fixture
def feed(monkeypatch: pytest.MonkeyPatch) -> FeedServer:
    server = FeedServer()
    monkeypatch.setattr(outbound, "resolver", _resolve_to("142.250.0.1"))
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(server.handle))
    return server


class Budget:
    """A request budget: so many requests per provider."""

    def __init__(self, **left: int) -> None:
        self.counts = dict(left)
        self.spent: list[str] = []

    def spend(self, provider: str, n: int = 1) -> bool:
        if self.counts.get(provider, 0) < n:
            return False
        self.counts[provider] -= n
        self.spent += [provider] * n
        return True

    def left(self, provider: str) -> int:
        return self.counts.get(provider, 0)

    def blocked(self, provider: str) -> bool:
        return False

    @property
    def empty(self) -> bool:
        return not any(self.counts.values())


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
def system_events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    real = events.emit_system

    def emit(db: Session, event_type: str, payload: dict[str, Any]) -> None:
        seen.append((event_type, payload))
        real(db, event_type, payload)

    monkeypatch.setattr(events, "emit_system", emit)
    return seen


def _person(admin: ApiClient, name: str, role: str = "user") -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return raw, login(raw, name, f"{name}-password-1")


def _artist(db: Session, name: str) -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower())
    db.add(artist)
    db.flush()
    return artist


def _track(db: Session, title: str, artist: Artist, *, minutes: int = 0, duration_ms: int = 210_000) -> Track:
    track = Track(title=title, title_normalized=title.lower(), available=True, search_text=title.lower(),
                  duration_ms=duration_ms, added_at=STARTED + timedelta(minutes=minutes))  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    return track


def _reference(db: Session) -> ExternalCatalogReference:
    ref = ExternalCatalogReference(provider="youtube", kind="channel", external_id=CH, name="Kestrel")
    db.add(ref)
    db.flush()
    return ref


def _target(db: Session, user: User, *, filters: dict[str, Any] | None = None, artist: Artist | None = None,
            acquisition_mode: str = "disabled") -> MonitoringTarget:  # fmt: skip
    target = MonitoringTarget(user_id=user.id, kind="channel", ref_provider="youtube", ref_kind="channel",
                              ref_external_id=CH, name="Kestrel", filters=filters or {},
                              artist_id=artist.id if artist else None, acquisition_mode=acquisition_mode,
                              created_at=STARTED)  # fmt: skip
    db.add(target)
    db.flush()
    return target


def _discoveries(db: Session) -> dict[tuple[uuid.UUID, str], WatchVideoDiscovery]:
    db.expire_all()
    rows = db.execute(select(WatchVideoDiscovery, MusicVideo.source_ref)
                      .join(MusicVideo, MusicVideo.id == WatchVideoDiscovery.music_video_id)).all()  # fmt: skip
    return {(row.user_id, ref): row for row, ref in rows}


def _video(db: Session, ref: str) -> MusicVideo:
    video = db.scalar(
        select(MusicVideo).where(MusicVideo.source_kind == "youtube", MusicVideo.source_ref == ref)
    )
    assert video is not None
    return video


# --- channels -------------------------------------------------------------------------------------------------------


def test_channel_feed_is_read_through_outbound_and_never_reaches_private_addresses(
    setup: dict[str, Any], db: Session, feed: FeedServer, fake: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = _user(db, "admin")
    draft = videos.prepare_channel(db, admin, {"channel_url": f"https://www.youtube.com/channel/{CH}"},
                                   {"policy": "notify", "kinds": ["official"]})  # fmt: skip
    assert draft.kind == "channel" and draft.reference == ReferenceKey("youtube", "channel", CH)
    assert (draft.name, draft.reference_url) == ("Kestrel", f"https://www.youtube.com/channel/{CH}")
    assert draft.filters == {"kinds": ["official"], "policy": "notify"}
    request = feed.requests[-1]
    # the checked address is contacted, with the real host for the certificate and the Host header
    assert request.url.host == "142.250.0.1" and request.headers["host"] == "www.youtube.com"
    assert request.url.params["channel_id"] == CH

    # an @handle is looked up once through the YouTube provider that's already there
    fake.add(V1, "Kestrel - Low Tide", uploader="Kestrel", channel_id=CH)
    fake.collection = CollectionInfo(ref=youtube.channel("@kestrel"), title="Kestrel", uploader="Kestrel",
                                     entries=[fake.media[V1]])  # fmt: skip
    found = videos.prepare_channel(db, admin, {"channel_url": "https://www.youtube.com/@kestrel"}, {})
    assert found.reference.external_id == CH

    for subject in ({"channel_url": "https://www.youtube.com/watch?v=abcdefghijk"}, {"channel_id": "not-a-channel"},
                    {"channel_url": "https://example.com/channel/UCkestrelkestrelkestrel1"}, {}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            videos.prepare_channel(db, admin, subject, {})
    with pytest.raises(ValidationFailed):  # no Storage rule copies new videos anywhere
        videos.prepare_channel(db, admin, {"channel_id": CH}, {"policy": "replicate"})

    # server-side request forgery: a name that resolves to this server, a private network or the cloud metadata
    # address is never contacted
    before = len(feed.requests)
    ref = _reference(db)
    for address in ("127.0.0.1", "10.0.0.8", "169.254.169.254"):
        monkeypatch.setattr(outbound, "resolver", _resolve_to(address))
        with pytest.raises(ValidationFailed):
            videos.prepare_channel(db, admin, {"channel_id": CH}, {})
        with pytest.raises(outbound.UnsafeDestination):
            videos.check_channel(db, ref, [], Budget(youtube=1))
    assert len(feed.requests) == before

    # turned off on the server: no new channels, no checks
    off = base.settings(db).model_copy(update={"channel_feeds_enabled": False})
    monkeypatch.setattr(base, "settings", lambda _db: off)
    with pytest.raises(Conflict):
        videos.prepare_channel(db, admin, {"channel_id": CH}, {})
    assert videos.check_channel(db, ref, [], Budget(youtube=1)) == 0


def test_channel_check_filters_classifies_and_applies_each_persons_policy(
    app: Any, setup: dict[str, Any], db: Session, feed: FeedServer, told: list[dict[str, Any]],
    system_events: list[tuple[str, dict[str, Any]]],
) -> None:  # fmt: skip
    api: ApiClient = setup["admin"]
    grant(api, "provider")  # an administrator authorized YouTube for acquisition
    for name in ("sam", "lee", "kim"):
        _person(api, name)
    admin, sam, lee, kim = (_user(db, n) for n in ("admin", "sam", "lee", "kim"))
    kestrel = _artist(db, "Kestrel")
    low_tide = _track(db, "Low Tide", kestrel)
    _track(db, "Harbour Lights", kestrel)
    ref = _reference(db)
    mine = _target(db, admin, filters={"policy": "acquire"}, artist=kestrel)
    sams = _target(db, sam, filters={"policy": "notify"}, artist=kestrel)
    lees = _target(db, lee, filters={"policy": "wishlist", "kinds": ["official", "lyric"]})
    db.commit()

    budget = Budget(youtube=5)
    assert videos.check_channel(db, ref, [mine, sams, lees], budget) == 3 + 3 + 2
    db.commit()
    assert budget.spent == ["youtube"]  # one request, however many people watch the channel
    rows = _discoveries(db)
    # shorts, interviews, teasers and promos reach no one; the old upload is from before anyone watched
    assert {ref_ for _user_id, ref_ in rows} == {"offic1al001", "lyr1cvideo1", "l1veat00001"}
    # notify: told about each
    assert {r.state for (u, _), r in rows.items() if u == sam.id} == {"notified"}
    assert sorted(t["kind"] for t in told if t["user_id"] == sam.id) == ["music_video"] * 3
    assert all(t["link"] == "/watch/videos" for t in told)
    # saved for later, only the kinds lee chose
    assert {r_: r.state for (u, r_), r in rows.items() if u == lee.id} == {"offic1al001": "wishlisted",
                                                                          "lyr1cvideo1": "wishlisted"}  # fmt: skip
    # acquire: only the official video is copied (never every upload); the others say why
    acquired = {r_: r for (u, r_), r in rows.items() if u == admin.id}
    assert acquired["offic1al001"].state == "acquiring"
    assert acquired["lyr1cvideo1"].state == "new" and "only official" in (
        acquired["lyr1cvideo1"].message or ""
    )
    assert acquired["l1veat00001"].state == "new"
    job = db.get(DownloadJob, acquired["offic1al001"].download_job_id)
    assert job is not None and job.media == "video" and job.automatic and job.origin["kind"] == "watch_video"
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 1

    # one shared change event per video, whoever watches; one system event each
    changes = list(db.scalars(select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "video")))
    assert len(changes) == 3
    assert {(c.provider, c.source_kind, c.source_id) for c in changes} == {("youtube", "channel", CH)}
    assert [e for e, _payload in system_events].count("watch.music_video_discovered") == 3
    assert all("url" not in payload for _e, payload in system_events)
    # recordings: the official video of Low Tide is linked and confirmed; the lyric video waits for review; the live
    # video of a song only in the library as a studio recording isn't linked
    official, lyric, live = (_video(db, r) for r in ("offic1al001", "lyr1cvideo1", "l1veat00001"))
    link = db.get(TrackVideoLink, (low_tide.id, official.id))
    assert link is not None and link.status == "confirmed"
    suggested = db.get(TrackVideoLink, (low_tide.id, lyric.id))
    assert suggested is not None and suggested.status == "suggested"
    assert db.scalar(select(TrackVideoLink).where(TrackVideoLink.video_id == live.id)) is None
    assert official.kind == "official" and lyric.kind == "lyric" and live.kind == "live"
    assert db.scalar(select(func.count()).select_from(CollectionHistory).where(
        CollectionHistory.action == "video_discovered")) == 8  # fmt: skip

    # the next check asks conditionally: unchanged, nothing new
    assert videos.check_channel(db, ref, [mine, sams, lees], Budget(youtube=5)) == 0
    assert feed.requests[-1].headers["if-none-match"] == '"v1"'
    # monitoring targets need Collections: a person without collections.use (a restricted account) gets nothing
    _person(api, "rita", "restricted")
    ritas = _target(db, _user(db, "rita"))
    db.commit()
    assert videos.check_channel(db, ref, [ritas], Budget(youtube=1)) == 0
    assert not [key for key in _discoveries(db) if key[0] == ritas.user_id]
    # someone who starts watching the same channel gets its recent uploads from the shared copy
    kims = _target(db, kim)
    db.commit()
    assert videos.check_channel(db, ref, [kims], Budget(youtube=1)) == 3
    # an empty budget: nothing is asked and the reference stays due
    count = len(feed.requests)
    assert videos.check_channel(db, ref, [kims], Budget(youtube=0)) == 0 and len(feed.requests) == count
    # YouTube asking to slow down marks the reference failed (the caller isolates it)
    feed.status = 429
    with pytest.raises(videos.ChannelFeedError):
        videos.check_channel(db, ref, [kims], Budget(youtube=1))
    db.rollback()

    raw, sams_api = _as(app, "sam")
    try:
        page = sams_api.get(f"{API}/watch/videos").json()
        items = page["items"]
        assert {i["title"] for i in items} == {"Kestrel - Low Tide (Official Video)", "Kestrel - Low Tide (Lyric Video)",
                                               "Kestrel - Harbour Lights (Live at Paradiso)"}  # fmt: skip
        assert len(items) == 3 and all(
            i["dated_by"] == "discovery" and i["origin"] == "channel" for i in items
        )
        first = next(i for i in items if i["kind"] == "official")
        assert first["url"] == "https://www.youtube.com/watch?v=offic1al001"
        assert first["track_ids"] == [str(low_tide.id)] and first["link_statuses"] == {
            str(low_tide.id): "confirmed"
        }
        assert "link" not in first["actions"]  # linking needs metadata.edit
        assert (
            sams_api.get(f"{API}/watch/videos", params={"kind": "lyric"}).json()["items"][0]["kind"]
            == "lyric"
        )
        r = sams_api.post(f"{API}/watch/videos/{first['id']}/action", json={"action": "dismiss"})
        assert r.status_code == 200 and r.json()["state"] == "dismissed"
        assert len(sams_api.get(f"{API}/watch/videos").json()["items"]) == 2
        assert len(sams_api.get(f"{API}/watch/videos", params={"state": "all"}).json()["items"]) == 3
        r = sams_api.post(f"{API}/watch/videos/{first['id']}/action",
                          json={"action": "link", "params": {"track_id": str(low_tide.id)}})  # fmt: skip
        assert r.status_code == 403
        # another person's video isn't there for you
        lees_only = _discoveries(db)[(lee.id, "offic1al001")]
        assert lees_only is not None
        r = sams_api.post(f"{API}/watch/videos/{uuid.uuid4()}/action", json={"action": "dismiss"})
        assert r.status_code == 404
        # paging, newest discovery first
        page = sams_api.get(f"{API}/watch/videos", params={"state": "all", "limit": 2}).json()
        rest = sams_api.get(f"{API}/watch/videos", params={"state": "all", "limit": 2,
                                                           "cursor": page["next_cursor"]}).json()  # fmt: skip
        assert len(page["items"]) == 2 and len(rest["items"]) == 1 and rest["next_cursor"] is None
    finally:
        raw.__exit__(None, None, None)

    # the Discovery Inbox source: open videos, keyed video:<id>, with why they're shown
    items = videos.inbox_items(db, lee, since=None, limit=10)
    assert items == []  # saved for later is a decision, not an open item
    items = videos.inbox_items(db, admin, since=None, limit=10)
    assert {i.item_key for i in items} == {f"video:{lyric.id}", f"video:{live.id}"}
    assert all(i.kind == "music_video" and i.reasons[0].code == "watches_channel" for i in items)
    assert all("acquire" in i.actions and "wishlist" in i.actions for i in items)


def test_video_copies_wait_for_the_limits_and_are_tried_again(
    setup: dict[str, Any],
    db: Session,
    feed: FeedServer,
    told: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    grant(setup["admin"], "provider")
    admin = _user(db, "admin")
    ref = _reference(db)
    mine = _target(db, admin, filters={"policy": "acquire", "kinds": ["official", "lyric", "live"]})
    db.commit()
    real_room = limits.count_room
    full = limits.Room(0, "daily_acquisitions", None, "user", 5, 5,
                       "Automatic acquisition reached this person's limit for today (5).")  # fmt: skip
    monkeypatch.setattr(limits, "count_room", lambda db, **kw: full)
    assert videos.check_channel(db, ref, [mine], Budget(youtube=1)) == 3
    db.commit()
    rows = list(_discoveries(db).values())
    assert {r.state for r in rows} == {"deferred"}
    assert all("limit for today" in (r.message or "") for r in rows)
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 0  # no failed jobs piled up
    notices = {(t["subject_key"], t["variant"]) for t in told if t["kind"] == "monitoring_problem"}
    assert notices == {
        ("videos-deferred", clock.today_utc().isoformat())
    }  # one notice a day (the ledger dedupes)

    # the limit lifts: the next check tries the waiting ones again, a few per check
    monkeypatch.setattr(limits, "count_room", real_room)
    monkeypatch.setattr(videos, "ACQUIRE_PER_CHECK", 2)
    assert videos.check_channel(db, ref, [mine], Budget(youtube=1)) == 0
    db.commit()
    states = sorted(r.state for r in _discoveries(db).values())
    assert states == ["acquiring", "acquiring", "deferred"]
    # the video storage quota is used up: the rest keeps waiting
    monkeypatch.setattr(collection_videos, "limits", lambda db: {"enabled": True, "quota_bytes": 10, "used_bytes": 10,
                                                                 "downloaded_bytes": 0, "collections_cap_bytes": None})  # fmt: skip
    videos.check_channel(db, ref, [mine], Budget(youtube=1))
    db.commit()
    waiting = [r for r in _discoveries(db).values() if r.state == "deferred"]
    assert len(waiting) == 1 and waiting[0].message == "The video storage quota is used up."


# --- artists' videos ------------------------------------------------------------------------------------------------


def test_artist_videos_come_one_recording_at_a_time_never_from_bulk_searches(
    setup: dict[str, Any], db: Session, fake: FakeProvider, told: list[dict[str, Any]]
) -> None:
    _person(setup["admin"], "sam")
    _person(setup["admin"], "lee")
    sam, lee = _user(db, "sam"), _user(db, "lee")
    nova = _artist(db, "Nova Lines")
    songs = [_track(db, f"Song {i}", nova, minutes=i) for i in range(6)]
    afterglow = _track(db, "Afterglow", nova, minutes=60)  # the newest
    db.add(FollowedArtist(user_id=sam.id, name="Nova Lines", name_key="nova lines", artist_id=nova.id,
                          monitoring="future", monitor_videos=True))  # fmt: skip
    # lee follows the artist without videos: nothing for lee
    db.add(FollowedArtist(user_id=lee.id, name="Nova Lines", name_key="nova lines", artist_id=nova.id,
                          monitoring="future", monitor_videos=False))  # fmt: skip
    # rita may not use Collections (a restricted account), max may only see another library folder: nothing for
    # either (monitoring needs collections.use; nobody hears of a recording their restrictions hide)
    _person(setup["admin"], "rita", "restricted")
    _person(setup["admin"], "max")
    rita, max_ = _user(db, "rita"), _user(db, "max")
    max_.restrictions = {"hide_explicit": False, "library_root_ids": [str(uuid.uuid4())]}
    for other in (rita, max_):
        db.add(FollowedArtist(user_id=other.id, name="Nova Lines", name_key="nova lines", artist_id=nova.id,
                              monitoring="future", monitor_videos=True))  # fmt: skip
    db.commit()
    fake.add(V2, "Nova Lines - Afterglow (Official Video)", uploader="Nova Lines", duration_s=212)
    fake.search_results["nova lines afterglow official video"] = [V2]

    assert videos.discover_for_artists(db, Budget(youtube=3), limit=20) == 1
    db.commit()
    # one bounded search per recording (newest first), never a search for everything by the artist
    assert len(fake.searches) == 3
    assert fake.searches[0] == "Nova Lines Afterglow official video"
    assert all(q.endswith(" official video") and q != "Nova Lines official video" for q in fake.searches)
    video = _video(db, V2)
    link = db.get(TrackVideoLink, (afterglow.id, video.id))
    assert link is not None and link.status == "confirmed"
    rows = _discoveries(db)
    assert set(rows) == {(sam.id, V2)} and rows[(sam.id, V2)].source == "artist"
    assert rows[(sam.id, V2)].state == "notified" and rows[(sam.id, V2)].track_id == afterglow.id
    change = db.scalar(select(CatalogChangeEvent).where(CatalogChangeEvent.music_video_id == video.id))
    assert change is not None and change.artist_id == nova.id and change.track_id == afterglow.id

    # the next pass goes on with other recordings (each looked up at most once a month)
    videos.discover_for_artists(db, Budget(youtube=10), limit=2)
    assert len(fake.searches) == 5 and len(set(fake.searches)) == 5
    # the budget is spent: nothing is asked
    assert videos.discover_for_artists(db, Budget(youtube=0), limit=20) == 0 and len(fake.searches) == 5
    # paused monitoring: nothing is asked either
    for follow in db.scalars(select(FollowedArtist)):
        follow.monitoring_paused_at = clock.now()
    db.commit()
    assert videos.discover_for_artists(db, Budget(youtube=10), limit=20) == 0 and len(fake.searches) == 5
    assert len(songs) == 6
