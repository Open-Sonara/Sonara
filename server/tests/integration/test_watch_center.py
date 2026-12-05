"""Sonara Watch (Phase 37), the center (WX) with a database: the overview's metrics (an owner that isn't built is left
out and named, never faked; WX's own counts from Collections and Quality), the catalog's state on a local-only
server, the dashboard panel and the sidebar pin; the activity feed (filters by kind, artist and date, the merged
cursor, privacy between two people, content restrictions inside subqueries); the Monitored artists and Monitored
releases lists (follow and monitor combinations, artists outside the library, the effective policy with its sources,
the latest and upcoming release, the last successful check, permissions, restrictions)."""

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
    CatalogChangeEvent,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    ExternalCatalogReference,
    FollowedArtist,
    MissingRecording,
    MonitoringTarget,
    RecordingQualityStatus,
    ReleaseEdition,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
)
from sonara.services.watch import calendar, overview, usage
from sonara.services.watch.base import NotSupported, not_built
from sonara.services.watch.types import METRICS
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class _As:
    def __init__(self, app: Any, name: str) -> None:
        self.client = TestClient(app, base_url="http://testserver")
        self.client.__enter__()
        self.api = login(self.client, name, f"{name}-password-1")

    def __enter__(self) -> ApiClient:
        return self.api

    def __exit__(self, *exc: object) -> None:
        self.client.__exit__(None, None, None)


def _people(client: TestClient, *people: tuple[str, str]) -> ApiClient:
    admin = complete_setup(client)
    for name, role in people:
        r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                             "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
    return admin


def _user(db: Session, name: str) -> User:
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _track(db: Session, title: str, *, artist: Artist | None = None, explicit: bool = False) -> Track:
    track = Track(title=title, title_normalized=title.lower(), available=True, search_text=title.lower(),
                  explicit=explicit)  # fmt: skip
    db.add(track)
    db.flush()
    if artist is not None:
        db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
        db.flush()
    return track


def _artist(db: Session, name: str, *, explicit_only: bool = False, mbid: uuid.UUID | None = None) -> Artist:
    """A library artist with one credited track (explicit when ``explicit_only``, so hide_explicit hides them)."""
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=mbid)
    db.add(artist)
    db.flush()
    _track(db, f"{name} song", artist=artist, explicit=explicit_only)
    return artist


def _group(db: Session, title: str, *, artist: Artist | None = None, mbid: uuid.UUID | None = None,
           date: str | None = None, lifecycle: str = "released", precision: str = "day") -> ReleaseGroup:  # fmt: skip
    group = ReleaseGroup(title=title, title_key=title.lower(), artist_id=artist.id if artist else None,
                         artist_name=artist.name if artist else None, musicbrainz_artist_id=mbid,
                         first_release_date=date, lifecycle=lifecycle,
                         date_precision=precision if date else "unknown")  # fmt: skip
    db.add(group)
    db.flush()
    return group


def _follow(db: Session, user: User, name: str, *, artist: Artist | None = None, mbid: uuid.UUID | None = None,
            followed: bool = True, monitoring: str = "disabled", paused: bool = False,
            **kw: Any) -> FollowedArtist:  # fmt: skip
    row = FollowedArtist(user_id=user.id, name=name, name_key=name.lower(), artist_id=artist.id if artist else None,
                         musicbrainz_artist_id=mbid, followed=followed, followed_at=NOW if followed else None,
                         monitoring=monitoring,
                         monitoring_started_at=NOW - timedelta(days=30) if monitoring != "disabled" else None,
                         monitoring_paused_at=NOW if paused else None,
                         monitoring_paused_reason="person" if paused else None, **kw)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _history(db: Session, user: User, action: str, at: datetime, **kw: Any) -> CollectionHistory:
    row = CollectionHistory(user_id=user.id, actor_id=user.id, action=action, created_at=at,
                            details=kw.pop("details", {}), **kw)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _change(db: Session, change_type: str, at: datetime, **kw: Any) -> CatalogChangeEvent:
    row = CatalogChangeEvent(change_type=change_type, subject_kind=kw.pop("subject_kind", "release_group"),
                             observed_at=at, dedupe_key=str(uuid.uuid4()), **kw)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _collection(db: Session, owner: User, name: str, kind: str = "recording_set", **kw: Any) -> Collection:
    row = Collection(owner_id=owner.id, scope="personal", kind=kind, name=name, **kw)
    db.add(row)
    db.flush()
    return row


def _requirement(db: Session, collection: Collection, *, track: Track | None = None,
                 missing: MissingRecording | None = None) -> None:  # fmt: skip
    ident = (
        f"track:{track.id}" if track is not None else (missing.identity_key if missing else str(uuid.uuid4()))
    )
    db.add(CollectionRequirement(
        collection_id=collection.id, requirement_key=ident, identity_key=ident, kind="recording",
        title=track.title if track is not None else "Wanted", state="eligible",
        satisfaction="owned" if track is not None else "missing",
        satisfied_track_id=track.id if track is not None else None,
        missing_recording_id=missing.id if missing is not None else None, source="user"))  # fmt: skip
    db.flush()


def _missing(db: Session, collection: Collection, status: str) -> MissingRecording:
    row = MissingRecording(identity_key="mbrec:" + str(uuid.uuid4()), title=f"Wanted {status}", status=status)
    db.add(row)
    db.flush()
    _requirement(db, collection, missing=row)
    return row


def _names(page: dict[str, Any]) -> list[str]:
    return [item["name"] for item in page["items"]]


# --- overview -----------------------------------------------------------------------------------------------------


def test_overview_counts_every_metric_and_names_an_owner_that_cant_answer(app: Any, client: TestClient, db: Session,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = _people(client, ("sam", "user"))
    sam_user, admin_user = _user(db, "sam"), _user(db, "admin")
    mine = _collection(db, sam_user, "Mine")
    for status in ("awaiting_approval", "awaiting_approval", "candidate_found", "queued"):
        _missing(db, mine, status)
    theirs = _collection(db, admin_user, "Theirs")  # admin's private collection: never counted for sam
    _missing(db, theirs, "awaiting_approval")
    _missing(db, theirs, "candidate_found")
    kept, other, fine = _track(db, "Kept"), _track(db, "Other"), _track(db, "Fine")
    _requirement(db, mine, track=kept)
    _requirement(db, mine, track=fine)
    _requirement(db, theirs, track=other)
    db.add_all([RecordingQualityStatus(track_id=kept.id, temporary=True),
                RecordingQualityStatus(track_id=fine.id, temporary=False),
                RecordingQualityStatus(track_id=other.id, temporary=True)])  # fmt: skip
    db.commit()
    with _As(app, "sam") as sam:
        got = sam.get(f"{API}/watch/overview").json()
        # every owner is built: each metric is there, in METRICS order, and nothing is named unavailable
        assert list(got["metrics"]) == list(METRICS) and got["unavailable"] == []
        assert {k: got["metrics"][k] for k in ("pending_approvals", "acquisition_opportunities",
                                               "temporary_quality_fallbacks")} == {"pending_approvals": 2,
                                                                                  "acquisition_opportunities": 1,
                                                                                  "temporary_quality_fallbacks": 1}  # fmt: skip
        assert got["metrics"]["monitored_artists"] == 0 and got["metrics"]["upcoming_releases"] == 0
        # request usage is {used, cap}: the server's daily catalog budget
        cap = admin.get(f"{API}/settings/collections").json()["catalog_requests_per_day"]
        assert got["metrics"]["monitoring_request_usage"] == {"used": 0, "cap": cap}
        assert got["pages"] == list(overview.PAGE_PARTS)
        assert got["catalog"]["local_only"] is True and got["catalog"]["monitoring_enabled"] is False
        assert got["pinned"] is False and got["widgets"]["widgets"][0] == "monitored_artists"

        # an owner that can't answer (NotSupported) is left out and named, never faked as zero
        def unbuilt(db: Session, user: User) -> dict[str, Any]:
            raise NotSupported("Monitoring usage isn't built yet.")

        monkeypatch.setattr(usage, "metrics", unbuilt)
        got = sam.get(f"{API}/watch/overview").json()
        assert got["unavailable"] == ["monitored_artists", "active_monitoring_jobs", "provider_failures",
                                      "deferred_jobs", "monitoring_request_usage"]  # fmt: skip
        assert list(got["metrics"]) == [k for k in METRICS if k in got["metrics"]]
        assert got["metrics"]["pending_approvals"] == 2 and "monitored_artists" not in got["metrics"]

        # a page whose part isn't built leaves the quick links (the same test as Quality's: a stub only says so)
        def not_yet(db: Session, user: User, *args: Any, **kwargs: Any) -> Any:
            not_built("The release calendar")

        monkeypatch.setattr(calendar, "releases", not_yet)
        got = sam.get(f"{API}/watch/overview").json()
        assert "calendar" not in got["pages"] and "radar" in got["pages"]
        # the dashboard panel and the sidebar pin are the person's own
        r = sam.put(f"{API}/me/workspace/panels/watch_dashboard",
                    json={"widgets": ["pending_approvals", "monitored_artists"], "hidden": ["deferred_jobs"]})  # fmt: skip
        assert r.status_code == 200, r.text
        assert sam.put(f"{API}/me/library/items", params={"key": "page:watch"}).status_code == 204
        assert sam.put(f"{API}/me/library/pins", params={"key": "page:watch"}).status_code == 204
        got = sam.get(f"{API}/watch/overview").json()
        assert got["widgets"] == {
            "widgets": ["pending_approvals", "monitored_artists"],
            "hidden": ["deferred_jobs"],
        }
        assert got["pinned"] is True
    # admin sees their own counts (their private collection), not sam's pin
    got = admin.get(f"{API}/watch/overview").json()
    assert got["metrics"]["pending_approvals"] == 1 and got["metrics"]["acquisition_opportunities"] == 1
    assert got["metrics"]["temporary_quality_fallbacks"] == 1 and got["pinned"] is False


def test_overview_says_when_the_server_checks_no_catalog(client: TestClient) -> None:
    admin = _people(client)
    assert admin.get(f"{API}/watch/overview").json()["catalog"]["local_only"] is True
    current = admin.get(f"{API}/settings/collections").json()
    r = admin.put(f"{API}/settings/collections", json={**current, "monitoring_enabled": True})
    assert r.status_code == 200, r.text
    catalog = admin.get(f"{API}/watch/overview").json()["catalog"]
    assert catalog["local_only"] is False and catalog["monitoring_enabled"] is True
    assert (
        "MusicBrainz" in catalog["providers"]
        and catalog["requests_per_day"] == current["catalog_requests_per_day"]
    )
    # no daily budget: nothing is checked, so the server is local-only again
    r = admin.put(f"{API}/settings/collections",
                  json={**current, "monitoring_enabled": True, "catalog_requests_per_day": 0})  # fmt: skip
    assert r.status_code == 200, r.text
    catalog = admin.get(f"{API}/watch/overview").json()["catalog"]
    assert catalog["local_only"] is True and catalog["monitoring_enabled"] is True


# --- activity -----------------------------------------------------------------------------------------------------


@pytest.fixture
def feed(client: TestClient, db: Session) -> dict[str, Any]:
    """Sam follows library artist Aurora and Cirrus (MusicBrainz only) and watches a label; Ivy follows Boards."""
    _people(client, ("sam", "user"), ("ivy", "user"))
    sam, ivy = _user(db, "sam"), _user(db, "ivy")
    cirrus = uuid.uuid4()
    aurora = _artist(db, "Aurora", mbid=uuid.uuid4())
    boards = _artist(db, "Boards")
    rg_a = _group(db, "Northern", artist=aurora, mbid=aurora.musicbrainz_id, date="2026-05-28")
    rg_c = _group(db, "Soon", mbid=cirrus, date="2026-09", lifecycle="announced", precision="month")
    rg_b = _group(db, "Boards album", artist=boards, date="2026-05-01")
    rg_x = _group(db, "Nobody's", date="2026-05-30")
    _follow(db, sam, "Aurora", artist=aurora)
    _follow(db, sam, "Cirrus", mbid=cirrus, followed=False, monitoring="future")
    _follow(db, ivy, "Boards", artist=boards)
    db.add(MonitoringTarget(user_id=sam.id, kind="label", ref_provider="musicbrainz", ref_kind="label",
                            ref_external_id="label-1", name="Label One"))  # fmt: skip
    rows = {
        "followed": _history(db, sam, "followed", NOW - timedelta(days=5),
                             details={"artist_id": str(aurora.id), "name": "Aurora"}),
        "announced": _history(db, sam, "release_announced", NOW - timedelta(days=3), release_group_id=rg_c.id,
                              details={"name": "Soon", "musicbrainz_artist_id": str(cirrus)}),
        "reminder": _history(db, sam, "reminder_created", NOW - timedelta(days=1), details={"title": "Soon"}),
        "ivy_followed": _history(db, ivy, "followed", NOW - timedelta(days=2), details={"artist_id": str(boards.id)}),
        "new_release": _change(db, "addition", NOW - timedelta(days=4), release_group_id=rg_a.id,
                               artist_id=aurora.id, title="Northern", is_new_release=True),
        "lifecycle": _change(db, "lifecycle", NOW - timedelta(days=3), release_group_id=rg_c.id,
                             musicbrainz_artist_id=cirrus, title="Soon", field="lifecycle",
                             old_value="unconfirmed", new_value="announced"),
        "label": _change(db, "announcement", NOW - timedelta(hours=6), subject_kind="release_group",
                         provider="musicbrainz", source_kind="label", source_id="label-1", title="Label news"),
        "boards": _change(db, "update", NOW - timedelta(days=2), release_group_id=rg_b.id, artist_id=boards.id,
                          title="Boards album"),
        "nobody": _change(db, "addition", NOW - timedelta(days=1), release_group_id=rg_x.id, title="Nobody's"),
    }  # fmt: skip
    db.commit()
    return {"rows": {k: str(v.id) for k, v in rows.items()}, "aurora": aurora.id, "cirrus": cirrus,
            "rg_c": rg_c.id}  # fmt: skip


def test_activity_merges_history_and_changes_newest_first(app: Any, feed: dict[str, Any]) -> None:
    ids = feed["rows"]
    with _As(app, "sam") as sam:
        got = sam.get(f"{API}/watch/activity").json()
        # the same instant: the history row first, then the change (the cursor's tie-break)
        assert [e["id"] for e in got["items"]] == [ids["label"], ids["reminder"], ids["announced"], ids["lifecycle"],
                                                   ids["new_release"], ids["followed"]]  # fmt: skip
        assert got["next_cursor"] is None
        by_id = {e["id"]: e for e in got["items"]}
        assert (
            by_id[ids["new_release"]]["title"] == "New release"
            and by_id[ids["new_release"]]["source"] == "change"
        )
        assert (
            by_id[ids["followed"]]["title"] == "Artist followed"
            and by_id[ids["followed"]]["subtitle"] == "Aurora"
        )
        assert by_id[ids["label"]]["title"] == "Announcement (unconfirmed)"
        assert by_id[ids["lifecycle"]]["details"]["new_value"] == "announced"
        # pages of two walk the merge without repeating or skipping an entry
        seen: list[str] = []
        cursor = None
        for _ in range(5):
            params: dict[str, Any] = {"limit": 2}
            if cursor:
                params["cursor"] = cursor
            page = sam.get(f"{API}/watch/activity", params=params).json()
            seen += [e["id"] for e in page["items"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert seen == [e["id"] for e in got["items"]]


def test_activity_filters_by_kind_artist_release_and_date(app: Any, feed: dict[str, Any]) -> None:
    ids = feed["rows"]

    def kinds_of(api: ApiClient, **params: Any) -> list[str]:
        r = api.get(f"{API}/watch/activity", params=params)
        assert r.status_code == 200, r.text
        return [e["id"] for e in r.json()["items"]]

    with _As(app, "sam") as sam:
        assert kinds_of(sam, kind="addition") == [ids["new_release"]]
        assert kinds_of(sam, kind=["followed", "lifecycle"]) == [ids["lifecycle"], ids["followed"]]
        # an artist in the library: their history rows (details) and changes about them or their release groups
        assert kinds_of(sam, artist_id=str(feed["aurora"])) == [ids["new_release"], ids["followed"]]
        # an artist outside the library, by MusicBrainz artist
        assert kinds_of(sam, musicbrainz_artist_id=str(feed["cirrus"])) == [
            ids["announced"],
            ids["lifecycle"],
        ]
        assert kinds_of(sam, release_group_id=str(feed["rg_c"])) == [ids["announced"], ids["lifecycle"]]
        since, until = NOW - timedelta(days=3, seconds=1), NOW - timedelta(days=1)
        assert kinds_of(sam, since=since.isoformat(), until=until.isoformat()) == [ids["reminder"], ids["announced"],
                                                                                   ids["lifecycle"]]  # fmt: skip
        # unknown kinds, a reversed range and a broken cursor are refused
        assert sam.get(f"{API}/watch/activity", params={"kind": "nope"}).status_code == 422
        assert sam.get(f"{API}/watch/activity", params={"since": until.isoformat(),
                                                        "until": since.isoformat()}).status_code == 422  # fmt: skip
        assert sam.get(f"{API}/watch/activity", params={"cursor": "garbage"}).status_code == 400


def test_activity_is_one_persons_own(app: Any, feed: dict[str, Any]) -> None:
    ids = feed["rows"]
    with _As(app, "ivy") as ivy:
        got = [e["id"] for e in ivy.get(f"{API}/watch/activity").json()["items"]]
        # Ivy's own history and the change about the artist she follows; nothing of Sam's, nothing unrelated
        assert got == [ids["ivy_followed"], ids["boards"]] or got == [ids["boards"], ids["ivy_followed"]]
        assert set(got) == {ids["ivy_followed"], ids["boards"]}
        assert ids["nobody"] not in got
        # filtering by Sam's artist finds nothing of Sam's
        assert (
            ivy.get(f"{API}/watch/activity", params={"artist_id": str(feed["aurora"])}).json()["items"] == []
        )
    with _As(app, "sam") as sam:
        got = [e["id"] for e in sam.get(f"{API}/watch/activity").json()["items"]]
        assert ids["ivy_followed"] not in got and ids["boards"] not in got and ids["nobody"] not in got


def test_activity_applies_content_restrictions(app: Any, client: TestClient, db: Session) -> None:
    _people(client, ("kid", "restricted"))
    kid = _user(db, "kid")
    hidden = _artist(db, "Shouty", explicit_only=True, mbid=uuid.uuid4())
    clean = _artist(db, "Calm")
    rg_hidden = _group(db, "Loud", artist=hidden, date="2026-05-01")
    rg_clean = _group(db, "Quiet", artist=clean, date="2026-05-02")
    rg_rude = _group(db, "Rude Edit", artist=clean, date="2026-05-03")  # its only edition is explicit
    db.add(ReleaseEdition(release_group_id=rg_rude.id, title="Rude Edit", edition_kinds=["explicit"]))
    explicit_track = db.scalar(select(Track).where(Track.title == "Shouty song"))
    assert explicit_track is not None
    _follow(db, kid, "Shouty", artist=hidden)
    _follow(db, kid, "Calm", artist=clean)
    visible = {
        _change(db, "addition", NOW - timedelta(days=1), release_group_id=rg_clean.id, artist_id=clean.id).id,
        _history(db, kid, "followed", NOW - timedelta(days=2), details={"artist_id": str(clean.id)}).id,
        _history(db, kid, "reminder_created", NOW - timedelta(days=3), release_group_id=rg_clean.id).id,
    }
    restricted = {
        _change(db, "addition", NOW - timedelta(days=1), release_group_id=rg_hidden.id, artist_id=hidden.id).id,
        _change(db, "update", NOW - timedelta(days=4), release_group_id=rg_hidden.id).id,  # the group's artist
        _change(db, "addition", NOW - timedelta(days=5), subject_kind="recording", artist_id=clean.id,
                track_id=explicit_track.id).id,  # a hidden track of a visible artist
        _history(db, kid, "release_announced", NOW - timedelta(days=2), release_group_id=rg_hidden.id).id,
        # the full rule: an explicit-only release of a visible artist, an event naming the artist by MusicBrainz id
        _change(db, "addition", NOW - timedelta(days=6), release_group_id=rg_rude.id, artist_id=clean.id).id,
        _history(db, kid, "release_announced", NOW - timedelta(days=6), release_group_id=rg_rude.id).id,
        _change(db, "update", NOW - timedelta(days=7), subject_kind="artist",
                musicbrainz_artist_id=hidden.musicbrainz_id).id,
    }  # fmt: skip
    db.commit()
    with _As(app, "kid") as api:
        assert {e["id"] for e in api.get(f"{API}/watch/activity").json()["items"]} == {
            str(i) for i in visible | restricted
        }
    kid.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    with _As(app, "kid") as api:
        assert {e["id"] for e in api.get(f"{API}/watch/activity").json()["items"]} == {
            str(i) for i in visible
        }
        assert api.get(f"{API}/watch/activity", params={"artist_id": str(hidden.id)}).json()["items"] == []


# --- monitored artists and releases -------------------------------------------------------------------------------


def test_monitored_artists_list_combinations_policy_and_catalog(
    app: Any, client: TestClient, db: Session
) -> None:
    _people(client, ("sam", "user"), ("ivy", "user"), ("kid", "restricted"))
    sam, ivy, kid = _user(db, "sam"), _user(db, "ivy"), _user(db, "kid")
    cirrus = uuid.uuid4()
    aurora, boards, delta = _artist(db, "Aurora"), _artist(db, "Boards"), _artist(db, "Delta")
    _follow(db, sam, "Aurora", artist=aurora)  # followed, not monitored
    _follow(
        db,
        sam,
        "Boards",
        artist=boards,
        monitoring="future",
        overrides={"mode": "future", "acquisition_mode": "wishlist"},
    )  # followed and monitored
    _follow(
        db, sam, "Cirrus", mbid=cirrus, followed=False, monitoring="future", overrides={"mode": "future"}
    )  # monitored only, outside the library
    _follow(db, sam, "Delta", artist=delta, monitoring="future", paused=True, overrides={"mode": "future"})
    _follow(db, ivy, "Aurora", artist=aurora, monitoring="future")
    _follow(db, kid, "Boards", artist=boards, monitoring="future", overrides={"mode": "future"})
    _group(db, "Older", mbid=cirrus, date="2020-01-01")
    _group(db, "Latest", mbid=cirrus, date="2025-05-01")
    _group(db, "Next", mbid=cirrus, date="2027-02", lifecycle="announced", precision="month")
    _group(db, "Later", mbid=cirrus, date="2028", lifecycle="announced", precision="year")
    _group(db, "Gone", mbid=cirrus, date="2026-01-01", lifecycle="cancelled")
    checked = NOW - timedelta(days=1)
    db.add_all([
        ExternalCatalogReference(provider="musicbrainz", kind="artist", external_id=str(cirrus), state="ok",
                                 checked_at=checked, fetched_at=checked - timedelta(days=7),
                                 next_refresh_at=NOW + timedelta(days=6)),
        ExternalCatalogReference(provider="musicbrainz", kind="artist", external_id=str(uuid.uuid4()),
                                 artist_id=delta.id, state="error", last_error="Not reachable",
                                 fetched_at=NOW - timedelta(days=10), next_refresh_at=NOW + timedelta(hours=1)),
    ])  # fmt: skip
    db.commit()
    with _As(app, "sam") as api:
        url = f"{API}/watch/monitoring/artists"
        page = api.get(url).json()
        assert _names(page) == ["Aurora", "Boards", "Cirrus", "Delta"]  # never Ivy's follows
        rows = {item["name"]: item for item in page["items"]}
        assert _names(api.get(url, params={"filter": "followed"}).json()) == ["Aurora", "Boards", "Delta"]
        assert _names(api.get(url, params={"filter": "monitored"}).json()) == ["Boards", "Cirrus", "Delta"]
        assert _names(api.get(url, params={"filter": "paused"}).json()) == ["Delta"]
        assert _names(api.get(url, params={"q": "CIR"}).json()) == ["Cirrus"]
        assert page["catalog"]["local_only"] is True  # the page says nothing is checked on this server
        # one artist, as the artist page asks: by library artist, or by MusicBrainz artist outside the library
        assert _names(api.get(url, params={"artist_id": str(boards.id)}).json()) == ["Boards"]
        assert _names(api.get(url, params={"musicbrainz_artist_id": str(cirrus)}).json()) == ["Cirrus"]
        first = api.get(url, params={"limit": 2}).json()
        assert _names(first) == ["Aurora", "Boards"] and first["next_cursor"]
        assert _names(api.get(url, params={"limit": 2, "cursor": first["next_cursor"]}).json()) == [
            "Cirrus",
            "Delta",
        ]
        # followed only: no monitoring, no policy
        a = rows["Aurora"]
        assert a["followed"] is True and a["state"] == "off" and a["policy"] == {} and a["in_library"] is True
        # followed and monitored: each value with where it comes from
        b = rows["Boards"]
        assert b["state"] == "active" and b["followed"] is True
        # where each value comes from: WP's resolver names the follow's own override "follow"
        assert b["policy"]["mode"] == {"value": "future", "source": "follow"}
        assert b["policy"]["acquisition_mode"] == {"value": "wishlist", "source": "follow"}
        assert b["policy"]["refresh_interval_hours"] == {"value": 168, "source": "server"}
        assert set(b["policy"]) == {
            "mode",
            "release_types",
            "acquisition_mode",
            "notify",
            "refresh_interval_hours",
        }
        # monitored only, outside the library: the shared catalog's latest and soonest releases, the last check
        c = rows["Cirrus"]
        assert c["followed"] is False and c["in_library"] is False and c["artist_id"] is None
        assert c["musicbrainz_artist_id"] == str(cirrus) and c["state"] == "active"
        assert c["latest_release"]["title"] == "Latest" and c["upcoming_release"]["title"] == "Next"
        assert (
            c["upcoming_release"]["date"] == "2027-02" and c["upcoming_release"]["date_precision"] == "month"
        )
        assert datetime.fromisoformat(c["last_success_at"]) == checked
        assert datetime.fromisoformat(c["next_check_at"]) == NOW + timedelta(days=6)
        assert c["catalog_state"] == "ok" and c["last_error"] is None
        # paused: why, no next check; a failed check shows its error and the last success it had
        d = rows["Delta"]
        assert d["state"] == "paused" and d["paused_reason"] == "person" and d["next_check_at"] is None
        assert (
            d["last_error"] == "Not reachable" and d["catalog_state"] == "ok"
        )  # fetched before (Collections)
        assert datetime.fromisoformat(d["last_success_at"]) == NOW - timedelta(days=10)
    # a listener without collections.use sees their follows but no policy, and no monitored releases
    with _As(app, "kid") as api:
        page = api.get(f"{API}/watch/monitoring/artists").json()
        assert _names(page) == ["Boards"] and page["items"][0]["policy"] == {}
        assert api.get(f"{API}/watch/monitoring/releases").status_code == 403
    with _As(app, "ivy") as api:
        assert _names(api.get(f"{API}/watch/monitoring/artists").json()) == ["Aurora"]


def test_monitored_releases_list_and_restrictions(app: Any, client: TestClient, db: Session) -> None:
    _people(client, ("sam", "user"), ("ivy", "user"))
    sam, ivy = _user(db, "sam"), _user(db, "ivy")
    clean, loud = _artist(db, "Calm"), _artist(db, "Shouty", explicit_only=True, mbid=uuid.uuid4())
    rg_one = _group(db, "Album One", artist=clean, date="2025-03-01")
    rg_two = _group(db, "Album Two", artist=clean, date="2027-01-15", lifecycle="scheduled")
    rg_loud = _group(db, "Loud", artist=loud, date="2025-01-01")
    # known only by the MusicBrainz id of the hidden artist; a clean artist's release whose only edition is explicit
    rg_mb = _group(db, "Loud Too", mbid=loud.musicbrainz_id, date="2025-02-01")
    rg_rude = _group(db, "Rude Edit", artist=clean, date="2025-04-01")
    db.add(ReleaseEdition(release_group_id=rg_rude.id, title="Rude Edit", edition_kinds=["explicit"]))
    _collection(
        db,
        sam,
        "Album One",
        "release_group",
        release_group_id=rg_one.id,
        monitoring="future",
        eligible_count=10,
        satisfied_count=5,
    )
    _collection(
        db, sam, "Album Two", "release_group", release_group_id=rg_two.id, monitoring="future", state="paused"
    )
    _collection(db, sam, "Loud", "release_group", release_group_id=rg_loud.id, monitoring="future")
    _collection(db, sam, "Loud Too", "release_group", release_group_id=rg_mb.id, monitoring="future")
    _collection(db, sam, "Rude Edit", "release_group", release_group_id=rg_rude.id, monitoring="future")
    _collection(
        db,
        sam,
        "Archived",
        "release_group",
        release_group_id=rg_one.id,
        monitoring="future",
        state="archived",
    )
    _collection(db, sam, "Not monitored", "release_group", release_group_id=rg_one.id)
    _collection(db, sam, "A set", monitoring="future")
    _collection(db, ivy, "Ivy's", "release_group", release_group_id=rg_one.id, monitoring="future")
    db.add(ExternalCatalogReference(provider="musicbrainz", kind="release_group", external_id=str(uuid.uuid4()),
                                    release_group_id=rg_one.id, state="ok", checked_at=NOW,
                                    next_refresh_at=NOW + timedelta(days=7)))  # fmt: skip
    db.commit()
    with _As(app, "sam") as api:
        url = f"{API}/watch/monitoring/releases"
        page = api.get(url).json()
        assert _names(page) == ["Album One", "Album Two", "Loud", "Loud Too", "Rude Edit"]
        rows = {item["name"]: item for item in page["items"]}
        one = rows["Album One"]
        assert one["completion"] == 50.0 and one["eligible"] == 10 and one["satisfied"] == 5
        assert one["release"]["lifecycle"] == "released" and one["release"]["date"] == "2025-03-01"
        # the release collection's own setting: "collection" in WP's resolver
        assert one["artist_name"] == "Calm" and one["policy"]["mode"] == {
            "value": "future",
            "source": "collection",
        }
        assert datetime.fromisoformat(one["last_success_at"]) == NOW
        assert rows["Album Two"]["state"] == "paused" and rows["Album Two"]["next_check_at"] is None
        assert rows["Album Two"]["release"]["lifecycle"] == "scheduled"
        assert _names(api.get(url, params={"filter": "paused"}).json()) == ["Album Two"]
        assert _names(api.get(url, params={"filter": "active"}).json()) == ["Album One", "Loud", "Loud Too",
                                                                            "Rude Edit"]  # fmt: skip
        assert _names(api.get(url, params={"q": "two"}).json()) == ["Album Two"]
        assert rows["Loud"]["release"]["title"] == "Loud"
    sam.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    with _As(app, "sam") as api:
        rows = {item["name"]: item for item in api.get(f"{API}/watch/monitoring/releases").json()["items"]}
        # the collection is the person's own; the release group whose artist is hidden from them isn't shown
        assert rows["Loud"]["release"] is None and rows["Loud"]["release_group_id"] is None
        assert rows["Loud"]["artist_name"] is None
        # the full rule (releases.visible_clause): by MusicBrainz id, and a release that's only explicit
        assert rows["Loud Too"]["release"] is None and rows["Loud Too"]["release_group_id"] is None
        assert rows["Rude Edit"]["release"] is None and rows["Rude Edit"]["release_group_id"] is None
        assert rows["Album One"]["release"]["title"] == "Album One"
    with _As(app, "ivy") as api:
        assert _names(api.get(f"{API}/watch/monitoring/releases").json()) == ["Ivy's"]


# --- artist activity ----------------------------------------------------------------------------------------------


def test_artist_activity_leaves_out_releases_the_person_may_not_see(app: Any, client: TestClient,
                                                                    db: Session) -> None:  # fmt: skip
    _people(client, ("kid", "restricted"))
    kid = _user(db, "kid")
    hidden = _artist(db, "Shouty", explicit_only=True, mbid=uuid.uuid4())
    calm = _artist(db, "Calm", mbid=uuid.uuid4())
    _group(db, "Quiet", artist=calm, date="2026-05-02")
    rude = _group(db, "Rude Edit", artist=calm, date="2026-05-03")  # its only edition is explicit
    db.add(ReleaseEdition(release_group_id=rude.id, title="Rude Edit", edition_kinds=["explicit"]))
    duet = _group(db, "Duet", artist=hidden, date="2026-04-01")  # Calm on a hidden artist's release
    summer = _group(db, "Summer", mbid=uuid.uuid4(), date="2026-04-02")
    for group in (duet, rude, summer):
        _change(db, "collaboration", NOW - timedelta(days=3), source_kind="credits",
                source_id=str(calm.musicbrainz_id), release_group_id=group.id, artist_id=calm.id,
                title=group.title, details={"role": "featured", "date": group.first_release_date})  # fmt: skip
    db.commit()

    def seen() -> tuple[set[str], set[str]]:
        with _As(app, "kid") as api:
            r = api.get(f"{API}/watch/artist-activity", params={"artist_id": str(calm.id)})
            assert r.status_code == 200, r.text
            body = r.json()
        return {g["title"] for g in body["releases"]}, {a["title"] for a in body["appearances"]}

    assert seen() == ({"Quiet", "Rude Edit"}, {"Duet", "Rude Edit", "Summer"})
    kid.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    assert seen() == ({"Quiet"}, {"Summer"})
