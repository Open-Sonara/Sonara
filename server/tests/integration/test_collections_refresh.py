"""Sonara Collections (Phase 35, B2): the batched catalog refresh and the new-release flow (a fake catalog provider;
the identity and acquisition parts it calls are stood in for), budgets, backoff and provider outages, release day,
monitoring paused beyond a lowered limit, Discover's stored new releases, automatic enrollment and digests."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    ExternalCatalogReference,
    Favorite,
    FollowedArtist,
    Notification,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
    User,
)
from sonara.providers.catalog.base import Capability, ExternalCollection, NotFoundError, Unavailable
from sonara.services.collections import monitoring, refresh
from sonara.services.watch import clock
from tests.helpers import complete_setup

pytestmark = pytest.mark.integration


@dataclass
class FakeCatalog:
    id: str = "musicbrainz"
    discography: list[ExternalCollection] = field(default_factory=list)
    fail: Exception | None = None
    calls: int = 0
    capabilities: frozenset[Capability] = frozenset(
        {Capability.ARTIST_DISCOGRAPHY, Capability.RELEASE_GROUPS}
    )

    def available(self) -> bool:
        return True

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities

    def get_artist_discography(self, artist_id: str, *, release_types: Any = None, limit: int = 100,
                               offset: int = 0) -> list[ExternalCollection]:  # fmt: skip
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.discography[offset : offset + limit]

    def get_release_group(self, group_id: str) -> ExternalCollection:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return next(g for g in self.discography if g.id == group_id)

    def get_upcoming_releases(self, artist_id: str, *, limit: int = 50) -> list[ExternalCollection]:
        return []


def release(ident: str, title: str, when: str | None, kind: str = "album", secondary: list[str] | None = None,
            editions: int = 1) -> ExternalCollection:  # fmt: skip
    return ExternalCollection(provider="musicbrainz", kind="release_group", id=ident, name=title, release_date=when,
                              release_type=kind, secondary_types=secondary or [],
                              editions=[ExternalCollection(provider="musicbrainz", kind="album", id=f"{ident}-e{n}",
                                                           name=title, release_date=when) for n in range(editions)])  # fmt: skip


@dataclass
class Stand:
    """What the identity (B1) and acquisition (B3) parts did when the refresh called them."""

    budget: int = 100
    rebuilt: list[uuid.UUID] = field(default_factory=list)
    completed: list[tuple[uuid.UUID, list[uuid.UUID]]] = field(default_factory=list)
    fetched: list[uuid.UUID] = field(default_factory=list)


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeCatalog, Stand]:
    from sonara.providers.catalog import registry
    from sonara.services.collections import acquire, limits, requirements
    from sonara.services.collections import catalog as catalog_service

    fake, stand = FakeCatalog(), Stand()
    monkeypatch.setattr(registry, "get", lambda provider_id: fake if provider_id == "musicbrainz" else None)

    def store(
        db: Session, provider: str, found: ExternalCollection, *, artist_id: uuid.UUID | None = None
    ) -> ReleaseGroup:
        ref = db.get(ExternalCatalogReference, (provider, "release_group", found.id))
        group = (
            db.get(ReleaseGroup, ref.release_group_id) if ref is not None and ref.release_group_id else None
        )
        if group is None:
            group = ReleaseGroup(title=found.name, title_key=found.name.lower(), artist_id=artist_id,
                                 primary_type=found.release_type, secondary_types=found.secondary_types,
                                 first_release_date=found.release_date,
                                 first_release_year=int(found.release_date[:4]) if found.release_date else None)  # fmt: skip
            db.add(group)
            db.flush()
            db.add(ExternalCatalogReference(provider=provider, kind="release_group", external_id=found.id,
                                            release_group_id=group.id, state="ok"))  # fmt: skip
        for edition in found.editions:
            if db.scalar(select(ReleaseEdition.id).where(ReleaseEdition.title == edition.id)) is None:
                db.add(
                    ReleaseEdition(
                        release_group_id=group.id, title=edition.id, release_date=edition.release_date
                    )
                )
        db.flush()
        return group

    def fetch(db: Session, edition: ReleaseEdition, *, budget: Any) -> bool:
        stand.fetched.append(edition.id)
        edition.catalog_state = "complete"
        return bool(budget.take(1))

    def rebuild(db: Session, collection: Collection) -> dict[str, int]:
        stand.rebuilt.append(collection.id)
        db.add(CollectionRequirement(collection_id=collection.id, requirement_key=f"k{len(stand.rebuilt)}",
                                     identity_key=f"i{len(stand.rebuilt)}", kind="recording", title="New song"))  # fmt: skip
        db.flush()
        return {"added": 1}

    def complete(db: Session, user: User, collection: Collection, *, preview_job_id: Any = None,
                 requirement_ids: list[uuid.UUID] | None = None) -> Any:  # fmt: skip
        stand.completed.append((collection.id, list(requirement_ids or [])))

    def budget(db: Session) -> Any:
        return limits.CatalogBudget(run_left=stand.budget, day_left=1000)

    monkeypatch.setattr(catalog_service, "store_release_group", store)
    monkeypatch.setattr(catalog_service, "fetch_release", fetch)
    monkeypatch.setattr(requirements, "rebuild", rebuild)
    monkeypatch.setattr(acquire, "complete", complete)
    monkeypatch.setattr(acquire, "check_collection_mode", lambda *a, **k: None)
    monkeypatch.setattr(limits, "catalog_budget", budget)
    monkeypatch.setattr(limits, "spend_catalog", lambda db, b, n=1, **kw: b.take(n))
    return fake, stand


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    seen: list[tuple[str, dict[str, Any]]] = []
    original = hooks.emit

    def spy(
        db: Session, event_type: str, payload: dict[str, Any], *, user_id: uuid.UUID | None = None
    ) -> int:
        seen.append((event_type, payload))
        return original(db, event_type, payload, user_id=user_id)

    monkeypatch.setattr(hooks, "emit", spy)
    return seen


@pytest.fixture
def server(app: Any, client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    for name in ("sam", "lea"):
        r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                              "display_name": name.title(), "roles": ["user"]})  # fmt: skip
        assert r.status_code == 201, r.text
    settings = admin.get("/api/v1/settings/collections").json()
    r = admin.put("/api/v1/settings/collections", json={**settings, "monitoring_enabled": True})
    assert r.status_code == 200
    return {"admin": admin, "settings": {**settings, "monitoring_enabled": True}}


def person(db: Session, name: str) -> User:
    row = db.scalar(select(User).where(User.username == name))
    assert row is not None
    return row


def band(db: Session, name: str = "Band") -> Artist:
    row = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=uuid.uuid4())
    db.add(row)
    db.commit()
    return row


def monitor(db: Session, who: str, artist: Artist, **values: Any) -> FollowedArtist:
    user = person(db, who)
    monitoring.monitor_artist(db, user, artist.id, values)
    db.commit()
    follow = monitoring.find_follow(db, user.id, artist)
    assert follow is not None
    return follow


def ref_of(db: Session, artist: Artist) -> ExternalCatalogReference:
    ref = db.get(ExternalCatalogReference, ("musicbrainz", "artist", str(artist.musicbrainz_id)))
    assert ref is not None
    return ref


def due(db: Session, artist: Artist) -> None:
    ref_of(db, artist).next_refresh_at = utcnow() - timedelta(minutes=1)
    db.commit()


def instant(db: Session, who: str, *categories: str) -> None:
    """The person gets these notification categories at once (default ``collections``; release announcements are
    Sonara Watch's ``watch`` category since Phase 37, held for its digest unless the person chose instant)."""
    from sonara.services import notifications

    for category in categories or ("collections",):
        notifications.set_frequency(db, person(db, who), category, "instant")
    db.commit()


def test_first_refresh_records_the_discography_and_a_new_release_runs_the_whole_flow(
    server: dict[str, Any], db: Session, catalog: tuple[FakeCatalog, Stand], emitted: list[Any]
) -> None:
    fake, stand = catalog
    artist = band(db)
    follow = monitor(db, "sam", artist, acquisition_mode="wishlist")
    later = (date.today() + timedelta(days=60)).isoformat()
    fake.discography = [release("g1", "One", "2010-01-01"), release("g2", "Two", "2014-05-02"),
                        release("g3", "Live", "2015-01-01", secondary=["live"]), release("g4", "Soon", later)]  # fmt: skip
    instant(db, "sam", "collections", "watch")
    result = refresh.run_due(db)
    db.commit()
    assert (result["artists"], result["baseline"], result["upcoming"], result["new_releases"]) == (1, 1, 1, 0)
    assert db.scalar(select(func.count()).select_from(ReleaseGroup)) == 4
    ref = ref_of(db, artist)
    assert ref.state == "ok" and ref.fetched_at is not None and ref.failures == 0
    # Phase 37: an active artist (a release ahead) is checked weekly, with ±15% jitter so artists spread out
    assert timedelta(hours=142) < ref.next_refresh_at - utcnow() < timedelta(hours=194)  # type: ignore[operator]
    updated = [p for e, p in emitted if e == "artist.discography_updated"]
    assert updated == [{"artist_id": str(artist.id), "name": "Band", "musicbrainz_artist_id": str(artist.musicbrainz_id),
                        "release_groups": 4, "new_release_groups": 4, "provider": "musicbrainz"}]  # fmt: skip
    # the existing discography isn't announced; only the release dated after today, as upcoming
    discovered = [p for e, p in emitted if e == "release.discovered"]
    assert [(p["title"], p["upcoming"]) for p in discovered] == [("Soon", True)]
    assert stand.rebuilt == []  # announced releases are placeholders: no requirements yet
    sam = person(db, "sam")
    notes = list(db.scalars(select(Notification).where(Notification.user_id == sam.id)))
    # Phase 37: announcements are Sonara Watch notifications (category watch, kind release_announced, sent once per
    # person and release through its ledger); the Collections event name is kept as ``upcoming``
    assert [n.title for n in notes] == ["Band announced Soon"]
    assert (notes[0].category, notes[0].data["event"], notes[0].data["upcoming"]) == (
        "watch",
        "release_announced",
        True,
    )

    # a release published later goes through the whole flow
    emitted.clear()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    fake.discography.append(release("g5", "Fresh", yesterday))
    due(db, artist)
    result = refresh.run_due(db)
    db.commit()
    assert result["new_releases"] == 1 and result["notified"] == 1 and result["rebuilt"] == 1
    assert [p["title"] for e, p in emitted if e == "release.discovered"] == ["Fresh"]
    fresh = db.scalar(select(ReleaseGroup).where(ReleaseGroup.title == "Fresh"))
    assert fresh is not None
    assert len(stand.fetched) == 1  # its tracklist first, so requirements are exact
    assert stand.rebuilt == [follow.collection_id]
    # the acquisition mode (wishlist) is applied to the new missing requirements through the pipeline
    assert (
        len(stand.completed) == 1 and stand.completed[0][0] == follow.collection_id and stand.completed[0][1]
    )
    note = db.scalar(
        select(Notification).where(
            Notification.user_id == sam.id, Notification.title == "New release from Band"
        )
    )
    assert (
        # Phase 37: Watch merges a day's announcements per artist, in the person's day (UTC when unset)
        note is not None
        and note.group_key == f"watch:release_announced:{artist.id}:{clock.today_utc().isoformat()}"
    )
    history = db.scalar(select(CollectionHistory).where(CollectionHistory.action == "release_discovered",
                                                        CollectionHistory.details["title"].astext == "Fresh"))  # fmt: skip
    assert history is not None and history.user_id == sam.id


def test_eligibility_and_exclusions_per_monitor(server: dict[str, Any], db: Session,
                                                catalog: tuple[FakeCatalog, Stand]) -> None:  # fmt: skip
    fake, _ = catalog
    artist = band(db)
    monitor(db, "sam", artist, mode="studio")
    monitor(db, "lea", artist, mode="full", release_types=["album", "live"])
    instant(db, "sam", "collections", "watch")
    instant(db, "lea", "collections", "watch")
    refresh.run_due(db)  # baseline
    db.commit()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    fake.discography = [release("g1", "On Stage", yesterday, secondary=["live"])]
    due(db, artist)
    result = refresh.run_due(db)
    db.commit()
    assert result["new_releases"] == 1 and result["ineligible"] == 1 and result["notified"] == 1
    titles = {(n.user_id, n.title) for n in db.scalars(select(Notification))}
    assert titles == {
        (person(db, "lea").id, "New release from Band")
    }  # a studio monitor doesn't want live albums


def test_a_profiles_actions_map_decides_per_release_type(server: dict[str, Any], db: Session,
                                                         catalog: tuple[FakeCatalog, Stand]) -> None:  # fmt: skip
    """Sonara Watch's per-type actions (§53.3) govern the Collections pass: ignore (not told), notify (told, nothing
    requested), wishlist, ask, and auto lowered to what the acquisition mode (ask) allows."""
    from sonara.models import CollectionProfile, MissingRecording
    from sonara.services.collections import acquire

    fake, stand = catalog
    r = server["admin"].post("/api/v1/users", json={"username": "kim", "password": "kim-password-1",
                                                    "display_name": "Kim", "roles": ["library_manager"]})  # fmt: skip
    assert r.status_code == 201, r.text
    kim = person(db, "kim")  # may request acquisitions, so ask isn't lowered to wishlist
    profile = CollectionProfile(owner_id=kim.id, created_by_id=kim.id, scope="personal", name="Picky", origin="user",
                                settings={"actions": {"single": "ignore", "ep": "notify", "album": "wishlist",
                                                      "live": "ask", "compilation": "auto"}})  # fmt: skip
    db.add(profile)
    db.commit()
    artist = band(db)
    follow = monitor(db, "kim", artist, mode="full", acquisition_mode="ask", profile_id=str(profile.id),
                     release_types=["album", "single", "ep", "live", "compilation"])  # fmt: skip
    instant(db, "kim", "collections", "watch")
    refresh.run_due(db)  # baseline
    db.commit()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    fake.discography = [release("s", "Single", yesterday, "single"), release("e", "EP", yesterday, "ep"),
                        release("a", "Album", yesterday), release("l", "On Stage", yesterday, secondary=["live"]),
                        release("c", "Best Of", yesterday, secondary=["compilation"])]  # fmt: skip
    due(db, artist)
    result = refresh.run_due(db)
    db.commit()
    assert result["new_releases"] == 5 and result["ignored"] == 1 and result["notified"] == 4, result
    acted = {h.details["title"]: h.details["action"] for h in db.scalars(select(CollectionHistory).where(
        CollectionHistory.action == "release_discovered", CollectionHistory.user_id == kim.id))}  # fmt: skip
    assert acted == {
        "Single": "ignore",
        "EP": "notify",
        "Album": "wishlist",
        "On Stage": "ask",
        "Best Of": "ask",
    }
    assert stand.rebuilt == [follow.collection_id]
    # requirements of those releases: requested through the collection's mode (ask), sent to the wishlist, or neither
    collection = db.get(Collection, follow.collection_id)
    assert collection is not None and collection.acquisition_mode == "ask"
    found: dict[str, tuple[CollectionRequirement, MissingRecording]] = {}
    for title in ("Single", "EP", "Album", "On Stage", "Best Of"):
        edition = db.scalar(select(ReleaseEdition).join(ReleaseGroup, ReleaseGroup.id == ReleaseEdition.release_group_id)
                            .where(ReleaseGroup.title == title))  # fmt: skip
        assert edition is not None
        missing = MissingRecording(
            identity_key=f"missing:{title}", title=f"{title} song", edition_id=edition.id
        )
        db.add(missing)
        db.flush()
        requirement = CollectionRequirement(collection_id=collection.id, requirement_key=f"req:{title}",
                                            identity_key=missing.identity_key, kind="recording", title=missing.title,
                                            edition_id=edition.id, missing_recording_id=missing.id)  # fmt: skip
        db.add(requirement)
        db.flush()
        found[title] = (requirement, missing)
    through, wished = acquire.split_by_action(db, collection, [req.id for req, _ in found.values()])
    assert set(through) == {found["On Stage"][0].id, found["Best Of"][0].id}
    assert [m.title for m in wished] == ["Album song"]
    modes = {title: acquire.effective_mode(db, collection, m) for title, (_, m) in found.items()}
    assert modes == {"Single": ("disabled", "actions"), "EP": ("disabled", "actions"),
                     "Album": ("wishlist", "actions"), "On Stage": ("ask", "collection"),
                     "Best Of": ("ask", "collection")}  # fmt: skip
    # without an actions map anywhere in the chain, Collections' behaviour stays: the mode alone decides
    collection_profile = db.get(CollectionProfile, profile.id)
    assert collection_profile is not None
    collection_profile.settings = {}
    db.flush()
    assert acquire.profile_action(db, collection, missing=found["Single"][1]) is None
    assert acquire.effective_mode(db, collection, found["Single"][1]) == ("ask", "collection")
    assert acquire.split_by_action(db, collection, [found["Single"][0].id]) == ([found["Single"][0].id], [])


def test_budget_caps_a_run_and_a_cut_short_refresh_retries_soon(server: dict[str, Any], db: Session,
                                                                catalog: tuple[FakeCatalog, Stand]) -> None:  # fmt: skip
    fake, stand = catalog
    one, two = band(db, "One"), band(db, "Two")
    monitor(db, "sam", one)
    monitor(db, "sam", two)
    fake.discography = [release(f"g{n}", f"Album {n}", "2000-01-01") for n in range(150)]
    stand.budget = 1
    result = refresh.run_due(db)
    db.commit()
    assert fake.calls == 1 and result["deferred"] >= 1
    refs = [ref_of(db, one), ref_of(db, two)]
    started = [r for r in refs if r.last_attempt_at is not None]
    assert len(started) == 1 and started[0].fetched_at is None and started[0].state == "pending"
    assert timedelta(minutes=50) < started[0].next_refresh_at - utcnow() < timedelta(minutes=70)  # type: ignore[operator]
    assert db.scalar(select(func.count()).select_from(ReleaseGroup)) == 100  # the first page is kept
    stand.budget = 10
    result = refresh.run_due(db)  # the other artist (due) is refreshed completely
    db.commit()
    assert result["artists"] == 1 and sum(r.fetched_at is not None for r in refs) == 1


def test_provider_outage_keeps_the_last_verified_catalog(server: dict[str, Any], db: Session,
                                                         catalog: tuple[FakeCatalog, Stand]) -> None:  # fmt: skip
    fake, _ = catalog
    artist = band(db)
    monitor(db, "sam", artist)
    instant(db, "sam")
    fake.discography = [release("g1", "One", "2010-01-01")]
    refresh.run_due(db)
    db.commit()
    ref = ref_of(db, artist)
    fetched = ref.fetched_at
    fake.fail = Unavailable("MusicBrainz is down")
    for attempt in range(1, 4):
        due(db, artist)
        result = refresh.run_due(db)
        db.commit()
        db.refresh(ref)
        assert result["failed"] == 1 and ref.failures == attempt and ref.last_error == "MusicBrainz is down"
        assert ref.state == "ok" and ref.fetched_at == fetched  # what was verified stays
        backoff = ref.next_refresh_at - utcnow()  # type: ignore[operator]
        assert (
            timedelta(hours=2 ** (attempt - 1)) - timedelta(minutes=5)
            < backoff
            <= timedelta(hours=2 ** (attempt - 1))
        )
    assert (
        db.scalar(select(func.count()).select_from(ReleaseGroup)) == 1
    )  # nothing removed, nothing "missing"
    sam = person(db, "sam")
    note = db.scalar(select(Notification).where(Notification.user_id == sam.id))
    assert (
        note is not None
        and note.title == "Couldn't check Band's releases"
        and note.data["event"] == "provider_unavailable"
    )
    assert db.scalar(
        select(CollectionHistory.action).where(CollectionHistory.action == "provider_unavailable")
    )
    fake.fail = NotFoundError("gone")
    due(db, artist)
    refresh.run_due(db)
    db.commit()
    db.refresh(ref)
    assert ref.state == "not_found"


def test_manual_monitoring_refreshes_only_when_asked(server: dict[str, Any], app: Any, db: Session,
                                                     catalog: tuple[FakeCatalog, Stand]) -> None:  # fmt: skip
    from tests.helpers import login

    fake, _ = catalog
    artist = band(db)
    monitor(db, "sam", artist, mode="manual")
    fake.discography = [release("g1", "One", "2010-01-01")]
    assert refresh.run_due(db)["artists"] == 1  # once at the start, to list what's missing
    db.commit()
    due(db, artist)
    assert refresh.run_due(db)["artists"] == 0
    db.commit()
    with TestClient(app, base_url="http://testserver") as c:
        sam = login(c, "sam", "sam-password-1")
        r = sam.post(f"/api/v1/artists/{artist.id}/refresh-discography")
        assert r.status_code == 202 and r.json()["job"]["kind"] == "refresh"
        again = sam.post(f"/api/v1/artists/{artist.id}/refresh-discography")
        assert again.json()["job"]["id"] == r.json()["job"]["id"]  # one refresh per artist at a time
        nameless = Artist(name="Unknown", sort_name="Unknown", name_normalized="unknown")
        db.add(nameless)
        db.commit()
        r2 = sam.post(f"/api/v1/artists/{nameless.id}/refresh-discography")
        assert r2.status_code == 409 and r2.json()["error"]["details"]["reason"] == "no_catalog_identity"
    from sonara.models import CollectionJob

    job = db.get(CollectionJob, uuid.UUID(r.json()["job"]["id"]))
    assert job is not None
    calls = fake.calls
    assert refresh._run_job(db, job)["skipped"] == 1  # refreshed minutes ago: nothing to do
    ref_of(db, artist).fetched_at = utcnow() - timedelta(hours=1)
    assert refresh._run_job(db, job)["artists"] == 1 and fake.calls == calls + 1


def test_monitoring_beyond_a_lowered_limit_is_paused(server: dict[str, Any], db: Session,
                                                     catalog: tuple[FakeCatalog, Stand]) -> None:  # fmt: skip
    from sonara.services.settings import CollectionSettings, get_group, put_group

    artists = [band(db, f"A{n}") for n in range(3)]
    follows = [monitor(db, "sam", a) for a in artists]
    instant(db, "sam")
    cfg = get_group(db, "collections", CollectionSettings)
    put_group(db, "collections", cfg.model_copy(update={"max_monitored_artists_per_user": 2}))
    db.commit()
    result = refresh.run_due(db)
    db.commit()
    for f in follows:
        db.refresh(f)
    assert result["paused"] == 1 and follows[2].monitoring_paused_at is not None  # the newest
    assert follows[2].monitoring != "disabled"  # paused, not stopped; nothing removed
    note = db.scalar(select(Notification).where(Notification.title == "Monitoring paused"))
    assert note is not None and note.data["event"] == "monitoring_paused"
    put_group(db, "collections", cfg.model_copy(update={"max_monitored_artists_per_user": 5}))
    db.commit()
    assert refresh.run_due(db)["resumed"] == 1


def test_release_day_brings_requirements_back(server: dict[str, Any], db: Session,
                                              catalog: tuple[FakeCatalog, Stand]) -> None:  # fmt: skip
    artist = band(db)
    follow = monitor(db, "sam", artist)
    collection = db.get(Collection, follow.collection_id)
    assert collection is not None
    group = ReleaseGroup(title="Out today", title_key="out today", artist_id=artist.id, primary_type="album",
                         first_release_date=date.today().isoformat())  # fmt: skip
    db.add(group)
    db.flush()
    edition = ReleaseEdition(
        release_group_id=group.id, title="Out today", release_date=date.today().isoformat()
    )
    db.add(edition)
    db.flush()
    req = CollectionRequirement(collection_id=collection.id, requirement_key="pos", identity_key="pos", kind="edition_track",
                                title="Track", edition_id=edition.id, state="excluded",
                                exclusion_reason="mode:not_released_yet")  # fmt: skip
    db.add(req)
    db.commit()
    result = refresh.run_due(db)
    db.commit()
    db.refresh(req)
    assert result["release_day"] == 1 and req.state == "eligible" and req.exclusion_reason is None


def test_discover_reads_stored_new_releases(server: dict[str, Any], db: Session) -> None:
    from sonara.services.external_discovery import engine

    artist, other = band(db), band(db, "Other")
    sam = person(db, "sam")
    follow = monitor(db, "sam", artist)
    plain = monitor(db, "sam", other)
    ref = ref_of(db, artist)
    ref.state, ref.fetched_at = "ok", utcnow()
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    group = ReleaseGroup(title="Fresh", title_key="fresh", artist_id=artist.id, primary_type="album",
                         first_release_date=yesterday, first_release_year=date.today().year)  # fmt: skip
    old = ReleaseGroup(title="Old", title_key="old", artist_id=artist.id, primary_type="album",
                       first_release_date="2001-01-01")  # fmt: skip
    db.add_all([group, old])
    db.flush()
    edition = ReleaseEdition(
        release_group_id=group.id, title="Fresh", artwork_url="https://example.test/a.jpg"
    )
    db.add(edition)
    db.flush()
    for n in range(1, 5):
        db.add(ReleaseEditionTrack(edition_id=edition.id, position=n, title=f"Song {n}", identity_key=f"x{n}",
                                   musicbrainz_recording_id=uuid.uuid4()))  # fmt: skip
    db.commit()
    assert refresh.covered(db, [follow, plain]) == {follow.id}
    stored = refresh.stored_new_releases(db, [follow], days=30)
    assert [t.title for _, t in stored] == ["Song 1", "Song 2", "Song 3"]
    assert {t.provider for _, t in stored} == {"musicbrainz"} and stored[0][1].album == "Fresh"
    found = engine._collect(db, sam, engine.taste(db, sam), [], engine.config(db))
    assert [(f.section, f.track.title) for f in found] == [("new_releases", f"Song {n}") for n in (1, 2, 3)]


def test_enrollment_is_off_by_default_and_stays_within_limits(server: dict[str, Any], db: Session,
                                                              catalog: tuple[FakeCatalog, Stand]) -> None:  # fmt: skip
    from sonara.services.collections import enroll
    from sonara.services.settings import CollectionSettings, get_group, put_group

    assert enroll.run(db) == {"skipped": "enrollment_disabled"}
    cfg = get_group(db, "collections", CollectionSettings)
    put_group(db, "collections", cfg.model_copy(update={"enrollment_enabled": True}))
    sam = person(db, "sam")
    liked = [band(db, f"Liked {n}") for n in range(3)]
    for a in liked:
        db.add(Favorite(user_id=sam.id, entity_type="artist", entity_id=a.id))
    various = band(db, "Various Artists")
    for n in range(3):
        db.add(Album(title=f"Comp {n}", title_normalized=f"comp {n}", album_artist_id=various.id))
    db.commit()
    assert enroll.run(db)["people"] == 0  # nobody opted in
    monitoring.decline(db, sam.id, liked[2].id)  # unfollowed earlier: never enrolled again
    data = monitoring.prefs(db, sam.id)
    data["enrollment"] = {"enabled": True, "favorites": True, "min_albums": 2, "mode": "future"}
    monitoring.save_prefs(db, sam.id, data)
    instant(db, "sam")
    result = enroll.run(db)
    db.commit()
    assert result["enrolled"] == 2 and result["people"] == 1
    follows = {
        f.artist_id: f for f in db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == sam.id))
    }
    assert set(follows) == {liked[0].id, liked[1].id}  # not the declined one, never "Various Artists"
    assert all(f.monitoring == "future" for f in follows.values())
    origins = {c.origin for c in db.scalars(select(Collection).where(Collection.owner_id == sam.id))}
    assert origins == {"enrollment"}
    monitored = db.scalars(
        select(CollectionHistory).where(CollectionHistory.action == "artist_monitored")
    ).all()
    assert all(h.actor_id is None and h.details["origin"] == "enrollment" for h in monitored)
    note = db.scalar(select(Notification).where(Notification.user_id == sam.id))
    assert note is not None and note.title == "Sonara started monitoring 2 artists"
    # within the person's limit
    lea = person(db, "lea")
    put_group(
        db,
        "collections",
        cfg.model_copy(update={"enrollment_enabled": True, "max_monitored_artists_per_user": 1}),
    )
    for a in liked:
        db.add(Favorite(user_id=lea.id, entity_type="artist", entity_id=a.id))
    monitoring.save_prefs(db, lea.id, {"enrollment": {"enabled": True, "favorites": True}})
    db.commit()
    result = enroll.run(db)
    db.commit()
    assert result["enrolled"] == 1 and result["limited"] == 1


def test_digest_holds_notifications_and_sends_one_summary(server: dict[str, Any], db: Session) -> None:
    from sonara.services import notifications
    from sonara.services.collections import digest, history
    from sonara.services.settings import CollectionSettings, get_group, put_group

    sam = person(db, "sam")
    release_collection = Collection(owner_id=sam.id, scope="personal", kind="release_group", name="Album")
    db.add(release_collection)
    db.flush()
    # the server's default is a daily digest: what it counts is held
    assert notifications.frequency(db, sam.id, "collections") == "daily"
    assert digest.notify(db, sam.id, "acquisition_failed", "A download failed") is False
    for _ in range(2):
        history.record(
            db, None, "release_discovered", user_id=sam.id, details={"title": "X", "upcoming": False}
        )
    history.record(db, release_collection, "completed", details={"kind": "release_group"})
    history.record(db, None, "requirement_discovered", user_id=sam.id, details={"count": 7})
    # Phase 37: release and monitoring news is Sonara Watch's digest's (WX29); here it isn't held, so never lost
    assert digest.notify(db, sam.id, "new_release", "New release from Band") is True
    assert (
        digest.notify(db, sam.id, "approval_required", "Waiting for approval") is True
    )  # never counted: not held
    db.execute(delete(Notification).where(Notification.user_id == sam.id))
    db.commit()
    result = digest.run(db)
    db.commit()
    assert result == {"people": 1, "sent": 1, "empty": 0}
    notes = list(db.scalars(select(Notification).where(Notification.user_id == sam.id)))
    assert len(notes) == 1 and notes[0].title == "Your collections today"
    assert notes[0].body == "7 missing recordings found · 1 album completed"  # releases aren't counted here
    assert (
        notes[0].group_key == f"collections-digest:{date.today().isoformat()}"
        and notes[0].data["digest"] is True
    )
    assert digest.run(db)["people"] == 0  # not again within the day
    # events turned off are left out; an empty period sends nothing
    db.execute(delete(CollectionHistory))
    data = monitoring.prefs(db, sam.id)
    data["digest_sent_at"] = (utcnow() - timedelta(days=2)).isoformat()
    data["events_off"] = ["album_completed"]
    monitoring.save_prefs(db, sam.id, data)
    history.record(db, release_collection, "completed", details={"kind": "release_group"})
    history.record(db, None, "release_discovered", user_id=sam.id, details={"title": "Y"})  # Watch's now
    db.commit()
    assert digest.summary(db, sam.id, utcnow() - timedelta(hours=1)) == {}
    assert digest.run(db) == {"people": 1, "sent": 0, "empty": 1}
    # weekly people get one a week
    notifications.set_frequency(db, sam, "collections", "weekly")
    data = monitoring.prefs(db, sam.id)
    data["digest_sent_at"] = (utcnow() - timedelta(days=3)).isoformat()
    monitoring.save_prefs(db, sam.id, data)
    db.commit()
    assert digest.run(db)["people"] == 0
    # with digests off on the server, everything is instant and the pass does nothing
    cfg = get_group(db, "collections", CollectionSettings)
    put_group(db, "collections", cfg.model_copy(update={"digest_frequency": "off"}))
    db.commit()
    assert notifications.frequency(db, sam.id, "collections") == "instant"
    assert digest.notify(db, sam.id, "acquisition_failed", "A download failed") is True
    assert digest.notify(db, sam.id, "album_completed", "Muted event") is False  # turned off by the person
    assert digest.run(db) == {"skipped": "digests_off"}
