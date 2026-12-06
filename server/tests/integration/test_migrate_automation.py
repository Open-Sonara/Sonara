"""Sonara Migration (Phase 38, builder MC) with a database, through the engine with a fake Lidarr-like source:
imported monitoring created paused (artists, releases, labels, a suggested monitoring profile, a disabled playlist
subscription that never syncs) and staying paused through other monitoring paths, caps becoming review items, the
"Review imported monitoring" preview and its staggered activation, quality profiles imported for review with safe
defaults and their incompatible rules flagged, quality analysis requested in bounded batches, the four automation
policies counted (``allow_all`` only when given at approval) and a deferred follow-up replayed to the chosen
workflows only, the enrollment, music video and discovery gates before and after the follow-up review, two sources
migrating at once under their own policies, Flow's Migration actions and conditions (a workflow starts only what a
person approved and can't approve), and applying plan templates."""

from __future__ import annotations

import itertools
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import sonara
from sonara.core.errors import Conflict, Forbidden
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    AudioFile,
    Collection,
    CollectionProfile,
    ExternalCatalogReference,
    Favorite,
    FlowEvent,
    FlowExecution,
    FollowedArtist,
    ListeningEvent,
    MigrationDeferredEvent,
    MigrationJob,
    MigrationJobStage,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSourceMapping,
    MonitoringTarget,
    MusicVideo,
    Notification,
    QualityProfile,
    ReleaseGroup,
    ScheduledTask,
    SourceSubscription,
    Track,
    TrackArtist,
    TrackVideoLink,
    User,
    VideoPreferences,
)
from sonara.providers.catalog.base import Capability, Provider
from sonara.services.migrate import (
    automation,
    engine,
    journal,
    monitoring,
    plans,
    quality,
    sources,
    templates,
)
from sonara.services.migrate import flow as migrate_flow
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    Page,
    Scope,
    Support,
)
from sonara.services.migrate.records import MonitorRecord, QualityProfileRecord
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import build_library, make_user, one_action
from tests.integration.flow_helpers import create, drain, graph, node

pytestmark = pytest.mark.integration
API = "/api/v1"
YOUTUBE_LIST = "https://www.youtube.com/playlist?list=PLmigratedlist123"
LIDARR_PROFILE = {
    "upgradeAllowed": True,
    "cutoff": 1005,
    "items": [
        {"quality": {"id": 1, "name": "MP3-192"}, "allowed": False},
        {"name": "High lossy", "id": 1001, "allowed": True,
         "items": [{"quality": {"id": 2, "name": "MP3-320"}, "allowed": True}]},
        {"quality": {"id": 4, "name": "MP3-VBR-V0"}, "allowed": True},
        {"name": "Lossless", "id": 1005, "allowed": True, "items": [{"quality": {"id": 6, "name": "FLAC"}, "allowed": True}]},
    ],
}  # fmt: skip
CLEAN_PROFILE = {"upgradeAllowed": False, "items": [{"quality": {"id": 6, "name": "FLAC"}, "allowed": True}]}


# --- a fake source and a stand-in favorites writer ----------------------------------------------------------------


@dataclass(slots=True)
class LikeRecord:
    source_id: str
    entity_type: str
    entity_id: uuid.UUID


class _Lidarr(BaseAdapter):
    """A server source that never contacts anything: its records per category (or ``<source name>:<category>``)."""

    id: ClassVar[str] = "test_lidarr"
    name: ClassVar[str] = "Old Lidarr"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    categories: ClassVar[dict[str, Support]] = {c: Support("full") for c in ("monitoring", "collections",
                                                                             "quality_profiles", "favorites")}  # fmt: skip
    records: ClassVar[dict[str, list[Any]]] = {}

    def _records(self, ctx: AdapterContext, category: str) -> list[Any]:
        return list(self.records.get(f"{ctx.source.name}:{category}", self.records.get(category, [])))

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        return CategoryEstimate(category=category, records=len(self._records(ctx, category)))

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        yield Page(self._records(ctx, category))


@pytest.fixture
def lidarr() -> Iterator[type[_Lidarr]]:
    registry.register(_Lidarr())
    _Lidarr.records = {}
    try:
        yield _Lidarr
    finally:
        registry.unregister("test_lidarr")
        _Lidarr.records = {}


@pytest.fixture
def likes() -> Iterator[None]:
    """A stand-in ``favorites`` writer (ML builds the real one): a favorite per record, journaled with the table's
    key as the gates expect, and ``track.liked`` for tracks (through ``hooks.emit``, like the real services)."""
    from sonara.services import hooks

    engine.handlers()  # load the builders' modules first so they don't replace this one later
    previous = engine._HANDLERS.get("favorites")

    def estimate(pctx: engine.PreviewContext) -> CategoryEstimate:
        return pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)

    def apply(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            sctx.db.add(
                Favorite(user_id=sctx.user_id, entity_type=record.entity_type, entity_id=record.entity_id)
            )
            sctx.db.flush()
            sctx.journal("created", "favorites", f"{sctx.user_id}:{record.entity_type}:{record.entity_id}")
            if record.entity_type == "track":
                hooks.emit(sctx.db, "track.liked", {"track_id": str(record.entity_id)}, user_id=sctx.user_id)
            result.imported += 1
        return result

    engine.register_category("favorites", estimate=estimate, apply=apply, batch_size=50)
    try:
        yield
    finally:
        if previous is not None:
            engine._HANDLERS["favorites"] = previous
        else:
            engine.unregister_category("favorites")


class _MusicBrainz(Provider):
    """MusicBrainz's label lookups (no request leaves the test)."""

    id = "musicbrainz"
    name = "MusicBrainz"
    capabilities = frozenset({Capability.LABEL_RELEASES})

    def get_label(self, mbid: str) -> dict[str, Any]:
        return {"id": mbid, "name": "Night Records", "country": "DE", "type": "Original Production"}


@pytest.fixture
def mb(monkeypatch: pytest.MonkeyPatch) -> _MusicBrainz:
    from sonara.providers.catalog import registry as catalog_registry

    fake, real = _MusicBrainz(), catalog_registry.get
    monkeypatch.setattr(catalog_registry, "get", lambda pid: fake if pid == "musicbrainz" else real(pid))
    return fake


@pytest.fixture
def listened(monkeypatch: pytest.MonkeyPatch) -> None:
    """Flow records the events used here (no event webhooks or modules subscribe)."""
    from sonara.services import hooks
    from sonara.services.flow import intake

    types = frozenset({"track.liked", "migration.completed", "migration.partially_completed"})
    monkeypatch.setattr(intake, "listened_types", lambda db: types)
    monkeypatch.setattr(hooks, "_subscribed_types", lambda db: frozenset())


# --- helpers ------------------------------------------------------------------------------------------------------


def _user(db: Session, name: str = "admin") -> User:
    found = db.scalar(select(User).where(User.username == name))
    assert found is not None
    return found


def _monitoring_on(admin: ApiClient, **extra: Any) -> None:
    current = admin.get(f"{API}/settings/collections").json()
    r = admin.put(f"{API}/settings/collections", json={**current, "monitoring_enabled": True, **extra})
    assert r.status_code == 200, r.text


def _artist(db: Session, name: str) -> Artist:
    row = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=uuid.uuid4())
    db.add(row)
    db.flush()
    return row


def _track(db: Session, title: str, artist: Artist) -> Track:
    track = Track(title=title, title_normalized=title.lower(), available=True, search_text=title.lower())
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.flush()
    return track


def _group(db: Session, title: str, artist: Artist) -> ReleaseGroup:
    row = ReleaseGroup(title=title, title_key=title.lower(), artist_id=artist.id, artist_name=artist.name,
                       musicbrainz_release_group_id=uuid.uuid4(), lifecycle="released", primary_type="album")  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _job(db: Session, admin: User, categories: list[str], *, policy: dict[str, Any] | None = None,
         name: str = "Old Lidarr", options: dict[str, dict[str, Any]] | None = None) -> MigrationJob:  # fmt: skip
    source = sources.create(db, admin, adapter="test_lidarr", scope="server", name=name)
    chosen = {c: {"enabled": True, "options": (options or {}).get(c, {})} for c in categories}
    plan = plans.create(db, admin, source_id=source.id, categories=chosen, automation_policy=policy)
    job = engine.create_job(db, plan, admin)
    db.commit()
    return job


def _approve(db: Session, job_id: uuid.UUID, admin: User, *, policy: dict[str, Any] | None = None,
             start: bool = True) -> MigrationJob:  # fmt: skip
    assert engine.run(job_id) == "ready"
    db.expire_all()
    job = db.get(MigrationJob, job_id)
    assert job is not None
    engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint, automation_policy=policy,
                   start=start)  # fmt: skip
    db.commit()
    return job


def _fresh(db: Session, job_id: uuid.UUID) -> MigrationJob:
    db.expire_all()
    job = db.get(MigrationJob, job_id)
    assert job is not None
    return job


def _migrate(db: Session, admin: User, categories: list[str], *, policy: dict[str, Any] | None = None,
             approve_policy: dict[str, Any] | None = None, name: str = "Old Lidarr",
             options: dict[str, dict[str, Any]] | None = None) -> MigrationJob:  # fmt: skip
    job = _job(db, admin, categories, policy=policy, name=name, options=options)
    _approve(db, job.id, admin, policy=approve_policy)
    assert engine.run(job.id) in ("completed", "completed_with_errors")
    return _fresh(db, job.id)


def _reviews(db: Session, job: MigrationJob, kind: str) -> list[MigrationReviewItem]:
    return list(db.scalars(select(MigrationReviewItem).where(MigrationReviewItem.job_id == job.id,
                                                             MigrationReviewItem.kind == kind)
                           .order_by(MigrationReviewItem.source_key)))  # fmt: skip


def _mapping(db: Session, job: MigrationJob, entity_type: str, key: str) -> MigrationSourceMapping:
    found = db.scalar(select(MigrationSourceMapping).where(MigrationSourceMapping.source_id == job.source_id,
                                                           MigrationSourceMapping.entity_type == entity_type,
                                                           MigrationSourceMapping.source_entity_id == key))  # fmt: skip
    assert found is not None, key
    return found


def _follow(db: Session, user: User, mbid: uuid.UUID | None) -> FollowedArtist:
    found = db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == user.id,
                                                   FollowedArtist.musicbrainz_artist_id == mbid))  # fmt: skip
    assert found is not None
    return found


def _routes(app: Any) -> None:
    """Mount the MC router (the lead registers it in ``api/v1/__init__.py`` at merge)."""
    from sonara.api.v1 import migrate_automation

    if f"{API}/migration/jobs/{{job_id}}/monitoring" not in {getattr(r, "path", "") for r in app.routes}:
        app.include_router(migrate_automation.router, prefix=API)


# --- monitoring ---------------------------------------------------------------------------------------------------


def test_imported_monitoring_is_created_paused_and_stays_paused(
    client: TestClient, db: Session, lidarr: type[_Lidarr], mb: _MusicBrainz,
    dispatched: list[tuple[str, dict[str, Any]]],
) -> None:  # fmt: skip
    from sonara.services.collections import monitoring as collection_monitoring
    from sonara.services.watch import targets

    admin_api = complete_setup(client)
    _monitoring_on(admin_api)
    admin = _user(db)
    nova = _artist(db, "Nova Lines")
    group = _group(db, "Neon Rain", nova)
    far, label = uuid.uuid4(), uuid.uuid4()
    db.commit()
    lidarr.records = {
        "monitoring": [
            MonitorRecord("1", "artist", "Nova Lines", musicbrainz_id=str(nova.musicbrainz_id), profile_source_id="7",
                          options={"monitor_new_items": "all", "monitor_existing": True, "release_types": ["Album"]}),
            MonitorRecord("2", "artist", "Far Away", musicbrainz_id=str(far),
                          options={"monitor_new_items": "new", "followed": True}),
            MonitorRecord("3", "artist", "Not Monitored", musicbrainz_id=str(uuid.uuid4()), monitored=False),
            MonitorRecord("10", "release", "Neon Rain", musicbrainz_id=str(group.musicbrainz_release_group_id)),
            MonitorRecord("11", "release", "Never Heard Of", musicbrainz_id=str(uuid.uuid4())),
            MonitorRecord("20", "label", "Night Records", musicbrainz_id=str(label)),
        ],
        "collections": [
            MonitorRecord("root:1", "collection", "Lidarr defaults",
                          options={"profile": {"name": "Lidarr: Standard", "monitor_option": "future",
                                               "monitor_new_items": "all", "primary_types": ["Album", "EP"]}}),
            MonitorRecord("list:1", "collection", "Morning list",
                          options={"subscription": {"url": YOUTUBE_LIST, "name": "Morning list"}}),
        ],
    }  # fmt: skip
    dispatched.clear()
    job = _migrate(db, admin, ["monitoring", "collections"])
    assert job.state == "completed_with_errors"  # the unknown release waits for review
    stage = db.scalar(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id,
                                                      MigrationJobStage.category == "monitoring",
                                                      MigrationJobStage.stage == "apply"))  # fmt: skip
    assert stage is not None
    assert (stage.counters["imported"], stage.counters["skipped"], job.counters["review"]) == (4, 1, 1)
    assert job.counters["failed"] == 0

    # artists: monitored, paused "imported", automatic acquisition off; followed only when the source said so
    mine = _follow(db, admin, nova.musicbrainz_id)
    assert (
        mine.monitoring == "full"
        and mine.monitoring_paused_reason == "imported"
        and mine.monitoring_paused_at
    )
    assert mine.acquisition_mode == "disabled" and mine.followed is False and mine.release_types == ["album"]
    artist_collection = db.get(Collection, mine.collection_id)
    assert artist_collection is not None and artist_collection.state == "paused"
    assert artist_collection.origin == "migration"
    away = _follow(db, admin, far)
    assert (
        away.followed is True and away.monitoring == "future" and away.monitoring_paused_reason == "imported"
    )
    # nothing is due: no catalog request until a person resumes it
    refs = db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.kind == "artist",
                                                             ExternalCatalogReference.external_id.in_(
                                                                 [str(nova.musicbrainz_id), str(far)]))).all()  # fmt: skip
    assert refs and all(r.next_refresh_at is None for r in refs)
    # the release: a paused release-group collection; the unknown one a review item, never a made-up release
    release = db.scalar(
        select(Collection).where(Collection.release_group_id == group.id, Collection.owner_id == admin.id)
    )
    assert release is not None and release.state == "paused" and release.acquisition_mode == "disabled"
    unknown = _reviews(db, job, "unsupported_monitoring_rule")
    # Retry once its artist's discography is known (a search has nothing to choose a release from here)
    assert [r.payload["name"] for r in unknown] == ["Never Heard Of"] and unknown[0].actions == [
        "retry", "skip", "defer", "dismiss"]  # fmt: skip
    # the label: a Watch target created paused
    target = db.scalar(select(MonitoringTarget).where(MonitoringTarget.user_id == admin.id,
                                                      MonitoringTarget.ref_external_id == str(label)))  # fmt: skip
    assert target is not None and (target.state, target.paused_reason, target.origin) == ("paused", "imported",
                                                                                           "migration")  # fmt: skip
    # Lidarr's defaults: a suggested monitoring profile to review; nothing acquires on its own
    profile = db.scalar(select(CollectionProfile).where(CollectionProfile.origin == "migration"))
    assert profile is not None and profile.needs_review and profile.settings["acquisition_mode"] == "suggest"
    assert profile.settings["release_types"] == ["album", "ep"]
    # the playlist subscription: created disabled, acquisition none, never synced or scheduled
    sub = db.scalar(select(SourceSubscription).where(SourceSubscription.owner_id == admin.id))
    assert sub is not None and sub.enabled is False and sub.acquisition_mode == "none"
    assert not any(name.startswith("subscriptions.") for name, _ in dispatched)
    assert db.scalar(select(ScheduledTask).where(ScheduledTask.entity_id == sub.id)) is None
    assert _mapping(db, job, "monitor", "artist:1").state == "exact"

    # other ways of monitoring the same things leave the import's pause alone
    collection_monitoring.monitor_artist(db, admin, nova.id, {"mode": "future"}, origin="enrollment", actor_id=None,
                                         follow=False)  # fmt: skip
    targets.create(
        db, admin, {"kind": "label", "subject": {"musicbrainz_label_id": str(label)}}, origin="flow"
    )
    db.commit()
    assert _follow(db, admin, nova.musicbrainz_id).monitoring_paused_reason == "imported"
    refreshed = db.get(MonitoringTarget, target.id)
    assert refreshed is not None and refreshed.state == "paused" and refreshed.paused_reason == "imported"
    summary = monitoring.imported_summary(db, job)
    assert summary == {
        "artists": 2,
        "releases": 1,
        "collections": 0,
        "targets": 1,
        "subscriptions": 1,
        "profiles": 1,
    }

    # a run again recognizes what it imported: nothing is duplicated
    engine.retry(db, job, admin)
    db.commit()
    assert engine.run(job.id) in ("completed", "completed_with_errors")
    assert (
        db.scalar(select(func.count()).select_from(FollowedArtist).where(FollowedArtist.user_id == admin.id))
        == 2
    )
    assert db.scalar(select(func.count()).select_from(SourceSubscription)) == 1


def test_rows_over_a_persons_caps_wait_in_the_review_queue(
    client: TestClient, db: Session, lidarr: type[_Lidarr], dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    admin_api = complete_setup(client)
    _monitoring_on(admin_api, max_monitored_artists_per_user=1)
    admin = _user(db)
    lidarr.records = {"monitoring": [
        *(MonitorRecord(str(i), "artist", f"Band {i}", musicbrainz_id=str(uuid.uuid4())) for i in range(3)),
        MonitorRecord("9", "artist", "Just Listed", musicbrainz_id=str(uuid.uuid4()), monitored=False),
    ]}  # fmt: skip
    # the plan's option: follow every artist the source lists (monitoring still waits paused, within the caps)
    job = _migrate(db, admin, ["monitoring"], options={"monitoring": {"follow_artists": True}})
    assert job.state == "completed_with_errors" and job.counters["failed"] == 0
    over = _reviews(db, job, "over_limit")
    assert len(over) == 2 and {r.payload["limit"] for r in over} == {"monitored artists"}
    # over a limit: Retry monitors it once there's room (there is no suggestion to confirm)
    assert all(r.actions == ["retry", "skip", "defer", "dismiss"] and r.state == "open" for r in over)
    monitored = db.scalar(select(func.count()).select_from(FollowedArtist).where(
        FollowedArtist.user_id == admin.id, FollowedArtist.monitoring != "disabled"))  # fmt: skip
    assert monitored == 1
    followed = db.scalars(select(FollowedArtist.name).where(FollowedArtist.user_id == admin.id,
                                                            FollowedArtist.followed.is_(True))).all()  # fmt: skip
    assert sorted(followed) == ["Band 0", "Band 1", "Band 2", "Just Listed"]


def test_reviewing_imported_monitoring_starts_it_staggered(
    client: TestClient, app: Any, db: Session, lidarr: type[_Lidarr], mb: _MusicBrainz,
    dispatched: list[tuple[str, dict[str, Any]]],
) -> None:  # fmt: skip
    _routes(app)
    admin_api = complete_setup(client)
    _monitoring_on(admin_api, catalog_requests_per_day=4)
    admin = _user(db)
    bands = [uuid.uuid4() for _ in range(3)]
    lidarr.records = {
        "monitoring": [*(MonitorRecord(str(i), "artist", f"Band {i}", musicbrainz_id=str(m)) for i, m in enumerate(bands)),
                       MonitorRecord("20", "label", "Night Records", musicbrainz_id=str(uuid.uuid4()))],
        "collections": [MonitorRecord("list:1", "collection", "Morning list", options={"subscription": {"url": YOUTUBE_LIST}})],
    }  # fmt: skip
    job = _migrate(db, admin, ["monitoring", "collections"])
    assert job.state == "completed"

    r = admin_api.get(f"{API}/migration/jobs/{job.id}/monitoring")
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["items"]["artists"] == 3 and preview["items"]["targets"] == 1
    assert preview["items"]["subscriptions"] == 1 and preview["can_activate"] is True
    # 3 artists x 2 requests + 1 target; half of 4 requests a day: spread over 84 hours (within a week's refresh)
    assert preview["requests"]["first_checks"] == 7 and preview["requests"]["estimate"] is True
    assert preview["stagger"]["window_hours"] == 84
    assert preview["acquisition"]["automatic"] is False and preview["acquisition"]["acquiring"] == 0
    assert preview["limits"][0]["waiting"] == 3 and preview["limits"][0]["over_limit"] == 0
    # someone else's job is not theirs to see
    sam, _ = make_user(admin_api, client, "sam")
    assert sam.get(f"{API}/migration/jobs/{job.id}/monitoring").status_code == 404

    before = utcnow()
    r = admin_api.post(f"{API}/migration/jobs/{job.id}/monitoring", json={"kinds": ["artists", "targets"]})
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["activated"] == {
        "artists": 3,
        "releases": 0,
        "targets": 1,
        "subscriptions": 0,
        "collections": 0,
    }
    assert result["remaining"] == 0 and result["failed"] == [] and result["window_hours"] == 84
    db.expire_all()
    assert all(_follow(db, admin, m).monitoring_paused_at is None for m in bands)
    # first checks spread evenly over the window (4 rows: one every 21 hours, starting halfway into the first slot)
    times = sorted(r.next_refresh_at for r in db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.kind == "artist", ExternalCatalogReference.external_id.in_([str(m) for m in bands]))))  # fmt: skip
    assert len(times) == 3 and all(t is not None for t in times)
    assert before + timedelta(hours=10) < times[0] < before + timedelta(hours=11)
    for earlier, later in itertools.pairwise(times):
        assert abs((later - earlier).total_seconds() - 21 * 3600) < 120
    sub = db.scalar(select(SourceSubscription).where(SourceSubscription.owner_id == admin.id))
    assert sub is not None and sub.enabled is False  # not chosen this time

    anchor = _fresh(db, job.id).intent["monitoring_activation"]["anchor"]
    r = admin_api.post(f"{API}/migration/jobs/{job.id}/monitoring", json={})
    assert r.status_code == 200 and r.json()["activated"]["subscriptions"] == 1
    job = _fresh(db, job.id)
    assert (
        job.intent["monitoring_activation"]["anchor"] == anchor
        and job.intent["monitoring_activation"]["done"] == 5
    )
    sub = db.get(SourceSubscription, sub.id)
    assert sub is not None and sub.enabled is True and sub.acquisition_mode == "none"
    assert monitoring.activation_preview(db, job, admin)["can_activate"] is False
    assert (
        admin_api.post(f"{API}/migration/jobs/{job.id}/monitoring", json={"kinds": ["nope"]}).status_code
        == 422
    )


# --- quality ------------------------------------------------------------------------------------------------------


def test_quality_profiles_are_imported_for_review_with_safe_defaults(
    client: TestClient, db: Session, lidarr: type[_Lidarr], dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    from sonara.services.quality import profiles

    complete_setup(client)
    admin = _user(db)
    official = profiles.OFFICIAL["strict_audiophile"][2]
    lidarr.records = {"quality_profiles": [
        QualityProfileRecord("1", "Lossless", raw=LIDARR_PROFILE),
        QualityProfileRecord("2", "Only VBR", raw={"items": [{"quality": {"id": 4, "name": "MP3-VBR-V2"}, "allowed": True}]}),
        QualityProfileRecord("3", "From Sonara", raw={"format": profiles.FORMAT, "version": profiles.FORMAT_VERSION,
                                                      "name": "From Sonara", "settings": official}),
    ]}  # fmt: skip
    job = _migrate(db, admin, ["quality_profiles"])
    assert job.state == "completed_with_errors"  # two rules wait for review
    imported = {
        p.name: p for p in db.scalars(select(QualityProfile).where(QualityProfile.origin == "migration"))
    }
    assert set(imported) == {"Lossless", "From Sonara"}
    for profile in imported.values():
        # server-wide for an administrator, to review; nothing upgrades, replaces without a backup or unprotects
        assert profile.scope == "system" and profile.needs_review
        settings = profile.settings
        assert (
            settings["monitoring"]["enabled"] is False and settings["improvement"]["require_approval"] is True
        )
        assert (
            settings["replacement"] == "replace_with_backup"
            and settings["retention"]["protection"] == "protected"
        )
    assert [t["kind"] for t in imported["Lossless"].settings["tiers"]] == [
        "preferred",
        "temporary",
        "rejected",
    ]
    rules = _reviews(db, job, "unsupported_quality_rule")
    assert sorted(r.payload["profile"] for r in rules) == ["Lossless", "Only VBR"]
    assert all("VBR" in r.payload["reason"] and r.actions == ["confirm", "dismiss", "defer"] for r in rules)
    lossless_rule = next(r for r in rules if r.payload["profile"] == "Lossless")
    assert lossless_rule.payload["profile_id"] == str(imported["Lossless"].id)
    assert _mapping(db, job, "quality_profile", "1").state == "review"  # imported, with a rule to look at
    assert _mapping(db, job, "quality_profile", "2").dest_id is None  # nothing Sonara could express
    sonara_mapping = _mapping(db, job, "quality_profile", "3")
    assert sonara_mapping.state == "verified" and sonara_mapping.dest_id == imported["From Sonara"].id
    assert any(c.get("field") == "monitoring.enabled" or "monitoring" in str(c)
               for c in sonara_mapping.details["turned_off"])  # fmt: skip
    assert journal.summary(db, job.id) == {"quality_profiles": {"created": 2}}


def test_quality_analysis_of_imported_media_is_requested_in_bounded_batches(
    client: TestClient, app: Any, db: Session, lidarr: type[_Lidarr], music_dir: Any,
    dispatched: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.quality import analysis, decoding

    _routes(app)
    admin_api = complete_setup(client)
    library = build_library(admin_api, db, music_dir)
    admin = _user(db)
    lidarr.records = {"quality_profiles": [QualityProfileRecord("1", "Clean", raw=CLEAN_PROFILE)]}
    job = _migrate(db, admin, ["quality_profiles"])
    journal.record(db, job, "linked", "library_roots", library["root"]["id"])
    db.commit()
    present = sorted(db.scalars(select(AudioFile.id).where(AudioFile.status == "present")))
    assert len(present) == 5

    calls: list[list[uuid.UUID]] = []
    monkeypatch.setattr(decoding, "available", lambda: True)
    monkeypatch.setattr(analysis, "request", lambda db_, user, ids, **kw: calls.append(list(ids)))
    assert quality.request_analysis(db, job, admin, batch=2) == 5
    assert [len(c) for c in calls] == [2, 2, 1] and sorted(i for c in calls for i in c) == present
    state = job.intent["quality_analysis"]
    assert state["requested"] == 5 and state["files"] == 5 and state["after"] == str(present[-1])
    assert (
        quality.request_analysis(db, job, admin, batch=2) == 0
    )  # asking again continues after the last file
    db.commit()
    r = admin_api.post(f"{API}/migration/jobs/{job.id}/quality-analysis", json={"batch": 1000})
    assert r.status_code == 202 and r.json()["requested"] == 0 and r.json()["analysis"]["requested"] == 5
    assert (
        admin_api.post(f"{API}/migration/jobs/{job.id}/quality-analysis", json={"batch": 5000}).status_code
        == 422
    )

    monkeypatch.setattr(decoding, "available", lambda: False)
    r = admin_api.post(f"{API}/migration/jobs/{job.id}/quality-analysis", json={})
    assert r.status_code == 503 and r.json()["error"]["code"] == "ffmpeg_missing"
    monkeypatch.setattr(decoding, "available", lambda: True)
    unapproved = _job(db, admin, ["quality_profiles"], name="Not yet")
    with pytest.raises(Conflict) as caught:
        quality.request_analysis(db, unapproved, admin)
    assert caught.value.details == {"reason": "no_media"}


# --- automation policies and the follow-up ------------------------------------------------------------------------


def _liked_graph(title: str) -> dict[str, Any]:
    return graph([node("liked", "trigger.track.liked"), node("tell", "action.notify.in_app", title=title)],
                 [("liked", "tell")])  # fmt: skip


def _runs(db: Session, workflow_id: str) -> int:
    return int(db.scalar(select(func.count()).select_from(FlowExecution).where(
        FlowExecution.workflow_id == uuid.UUID(workflow_id))) or 0)  # fmt: skip


def _liked_events(db: Session) -> list[FlowEvent]:
    return list(
        db.scalars(select(FlowEvent).where(FlowEvent.event_type == "track.liked").order_by(FlowEvent.id))
    )


def test_automation_policies_are_counted_and_a_deferred_followup_replays(
    client: TestClient, db: Session, lidarr: type[_Lidarr], likes: None, listened: None,
    dispatched: list[tuple[str, dict[str, Any]]],
) -> None:  # fmt: skip
    admin_api = complete_setup(client)
    admin = _user(db)
    artist = _artist(db, "Nova Lines")
    tracks = [_track(db, f"Song {i}", artist) for i in range(6)]
    db.commit()
    chosen = create(admin_api, _liked_graph("Chosen"), name="Chosen")
    other = create(admin_api, _liked_graph("Other"), name="Other")
    drain(dispatched)

    def like(*indexes: int) -> None:
        lidarr.records = {"favorites": [LikeRecord(f"t{i}", "track", tracks[i].id) for i in indexes]}

    # suppress (the default): held back and counted
    like(0)
    job = _migrate(db, admin, ["favorites"], policy={"mode": "suppress"}, name="One")
    assert job.counters["suppressed"] == {"track.liked": 1} and _liked_events(db) == []
    # allow_all in a plan counts only when the approver says it again
    like(1)
    job = _migrate(db, admin, ["favorites"], policy={"mode": "allow_all"}, name="Two")
    assert job.context["policy"] == "suppress" and job.counters["suppressed"] == {"track.liked": 1}
    assert _liked_events(db) == []
    # allow_selected: only the chosen workflow runs
    like(2)
    job = _migrate(db, admin, ["favorites"], policy={"mode": "allow_selected", "workflow_ids": [chosen["id"]]},
                   name="Three")  # fmt: skip
    events = _liked_events(db)
    assert len(events) == 1 and events[0].payload["migration"]["workflow_ids"] == [chosen["id"]]
    drain(dispatched)
    assert (_runs(db, chosen["id"]), _runs(db, other["id"])) == (1, 0)
    # allow_all given at approval: every listening workflow runs, the events marked as a migration's
    like(3)
    job = _migrate(db, admin, ["favorites"], approve_policy={"mode": "allow_all"}, name="Four")
    assert "suppressed" not in job.counters or not job.counters["suppressed"]
    assert _liked_events(db)[-1].payload["migration"]["job_id"] == str(job.id)
    drain(dispatched)
    assert (_runs(db, chosen["id"]), _runs(db, other["id"])) == (2, 1)

    # defer: kept for the follow-up, never an unprocessed intake row
    like(4, 5)
    job = _migrate(db, admin, ["favorites"], policy={"mode": "defer"}, name="Five")
    assert job.counters["deferred"] == {"track.liked": 2} and len(_liked_events(db)) == 2
    kept = db.scalars(select(MigrationDeferredEvent).where(MigrationDeferredEvent.job_id == job.id)).all()
    assert len(kept) == 2 and all(k.replayed_at is None and k.user_id == admin.id for k in kept)
    assert automation.followup_pending(db, admin.id)
    r = admin_api.get(f"{API}/migration/jobs/{job.id}/followup")
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["policy"] == "defer" and preview["can_review"] is True and preview["reviewed_at"] is None
    assert preview["events"]["stored"] == 2 and preview["events"]["pending"] == 2
    assert preview["events"]["deferred"] == {"track.liked": 2}
    assert preview["event_types"] == [{"event_type": "track.liked", "label": "Track liked", "pending": 2,
                                       "people": 1}]  # fmt: skip
    listed = {w["name"]: w for w in preview["workflows"]}
    assert set(listed) == {"Chosen", "Other"} and listed["Chosen"]["events"] == 2
    assert listed["Chosen"]["can_approve"] is True and listed["Chosen"]["notifies"] is True
    assert listed["Chosen"]["acquires"] is False

    r = admin_api.post(
        f"{API}/migration/jobs/{job.id}/followup", json={"selection": {"workflow_ids": [chosen["id"]]}}
    )
    assert r.status_code == 200, r.text
    assert r.json()["replayed"] == 2 and r.json()["remaining"] == 0 and r.json()["followup_reviewed_at"]
    replayed = _liked_events(db)[-2:]
    assert all(e.payload["migration"]["replayed"] is True and e.payload["migration"]["workflow_ids"] == [chosen["id"]]
               for e in replayed)  # fmt: skip
    drain(dispatched)
    assert (_runs(db, chosen["id"]), _runs(db, other["id"])) == (4, 1)  # the other workflow never saw them
    # the earlier jobs' follow-ups still wait (whatever their policy, decisions §9); reviewing them ends the wait
    assert automation.followup_pending(db, admin.id)
    for earlier in db.scalars(select(MigrationJob).where(MigrationJob.id != job.id)):
        assert automation.followup_approve(db, earlier, admin, {"workflow_ids": []})["replayed"] == 0
    assert not automation.followup_pending(db, admin.id)
    reviewed = _fresh(db, job.id).followup_reviewed_at
    again = automation.followup_approve(db, _fresh(db, job.id), admin, {})
    assert again["replayed"] == 0 and again["followup_reviewed_at"] == reviewed
    bad = admin_api.post(f"{API}/migration/jobs/{job.id}/followup",
                         json={"selection": {"workflow_ids": [str(uuid.uuid4())]}})  # fmt: skip
    assert bad.status_code == 422


def test_imported_favorites_wait_for_the_followup_review_before_automation_uses_them(
    client: TestClient, db: Session, lidarr: type[_Lidarr], likes: None, listened: None,
    dispatched: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.collections import enroll
    from sonara.services.external_discovery import engine as discovery_engine
    from sonara.services.external_discovery import following, quota
    from sonara.services.videos import service as video_service

    complete_setup(client)
    admin = _user(db)
    imported_artist, native_artist = _artist(db, "Imported Like"), _artist(db, "Native Like")
    song = _track(db, "Imported song", imported_artist)
    db.add(Favorite(user_id=admin.id, entity_type="artist", entity_id=native_artist.id))
    video = MusicVideo(title="Imported song (Official Video)", source_kind="youtube", source_ref="vidMigrated01",
                       official=True)  # fmt: skip
    db.add(video)
    db.flush()
    db.add(TrackVideoLink(track_id=song.id, video_id=video.id, status="confirmed"))
    db.add(VideoPreferences(user_id=admin.id, auto_acquire="liked"))
    db.commit()
    lidarr.records = {
        "favorites": [LikeRecord("t1", "track", song.id), LikeRecord("a1", "artist", imported_artist.id)]
    }
    job = _migrate(db, admin, ["favorites"], policy={"mode": "defer"})

    requested: list[uuid.UUID] = []
    monkeypatch.setattr(video_service, "request_download", lambda db_, user, v: requested.append(v.id))
    monkeypatch.setattr(discovery_engine, "preferences", lambda db_, user: SimpleNamespace(auto_acquire=True))
    monkeypatch.setattr(quota, "problem", lambda db_, extra_bytes=0: None)
    rule: Any = SimpleNamespace(id=uuid.uuid4(), kind="recommendations", config={"limit_per_week": 5})

    # before the follow-up review: enrollment, the "liked" video pass and discovery rules leave the import out
    assert [c.name for c in enroll.found(db, admin, {"favorites": True})] == ["Native Like"]
    assert video_service.auto_acquire(db) == 0 and requested == []
    assert following.run_rule(db, rule) == {"people": 0, "requested": 0, "skipped": 0, "followup_pending": 1}

    automation.followup_approve(db, job, admin, {})
    db.commit()
    # after it: imported likes count like the person's own
    assert {c.name for c in enroll.found(db, admin, {"favorites": True})} == {"Native Like", "Imported Like"}
    assert video_service.auto_acquire(db) == 1 and requested == [video.id]
    assert following.run_rule(db, rule) == {"people": 1, "requested": 0, "skipped": 0}

    # imported listening never enrolls: with imported plays, only plays made here count
    elsewhere, here = _artist(db, "Played Elsewhere"), _artist(db, "Played Here")
    far_track, near_track = _track(db, "Elsewhere", elsewhere), _track(db, "Here", here)
    now = utcnow()
    for i in range(5):
        db.add(ListeningEvent(user_id=admin.id, track_id=far_track.id, client_event_id=f"imported-{i}",
                              started_at=now - timedelta(days=i + 1), played_ms=200_000, counted=True,
                              origin="migration", migration_job_id=job.id))  # fmt: skip
    db.add(ListeningEvent(user_id=admin.id, track_id=near_track.id, client_event_id="native-1", started_at=now,
                          played_ms=200_000, counted=True))  # fmt: skip
    db.commit()
    assert automation.has_imported_listening(db, admin.id)
    assert [c.name for c in enroll.found(db, admin, {"min_plays": 1})] == ["Played Here"]
    assert [c.name for c in enroll.found(db, admin, {"min_minutes": 3})] == ["Played Here"]


def test_two_sources_migrate_at_once_each_under_its_own_policy(
    client: TestClient, db: Session, lidarr: type[_Lidarr], likes: None, listened: None,
    dispatched: list[tuple[str, dict[str, Any]]],
) -> None:  # fmt: skip
    complete_setup(client)
    admin = _user(db)
    artist = _artist(db, "Nova Lines")
    tracks = [_track(db, f"Song {i}", artist) for i in range(4)]
    db.commit()
    lidarr.records = {"Left:favorites": [LikeRecord(f"t{i}", "track", tracks[i].id) for i in (0, 1)],
                      "Right:favorites": [LikeRecord(f"t{i}", "track", tracks[i].id) for i in (2, 3)]}  # fmt: skip
    left = _job(db, admin, ["favorites"], policy={"mode": "defer"}, name="Left")
    right = _job(db, admin, ["favorites"], policy={"mode": "suppress"}, name="Right")
    # one job per source at a time
    left_plan = db.get(MigrationPlan, left.plan_id)
    assert left_plan is not None
    with pytest.raises(Conflict) as caught:
        engine.create_job(db, left_plan, admin)
    assert caught.value.details["reason"] == "job_active"
    db.rollback()
    _approve(db, left.id, admin)
    _approve(db, right.id, admin)

    outcomes: dict[uuid.UUID, str] = {}
    errors: list[BaseException] = []

    def work(job_id: uuid.UUID) -> None:
        try:
            outcomes[job_id] = engine.run(job_id, worker_id=f"w-{job_id}")
        except BaseException as exc:  # reported by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(j,)) for j in (left.id, right.id)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert not errors and outcomes == {left.id: "completed", right.id: "completed"}
    left_job, right_job = _fresh(db, left.id), _fresh(db, right.id)
    assert left_job.counters["deferred"] == {"track.liked": 2} and not left_job.counters.get("suppressed")
    assert right_job.counters["suppressed"] == {"track.liked": 2} and not right_job.counters.get("deferred")
    kept = db.scalars(select(MigrationDeferredEvent.job_id)).all()
    assert kept == [left.id, left.id] and _liked_events(db) == []
    assert db.scalar(select(func.count()).select_from(Favorite).where(Favorite.user_id == admin.id)) == 4


# --- Flow ---------------------------------------------------------------------------------------------------------


def test_flow_starts_only_what_a_person_approved_and_reads_the_migration(
    client: TestClient, db: Session, lidarr: type[_Lidarr], dispatched: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.flow import intake
    from sonara.services.migrate import reports

    admin_api = complete_setup(client)
    admin = _user(db)
    condition = {"all": [{"field": "migration.state", "op": "eq", "value": "completed"},
                         {"field": "migration.imported", "op": "gt", "value": 0},
                         {"field": "migration.followup_pending", "op": "eq", "value": True},
                         {"field": "migration.adapter", "op": "eq", "value": "test_lidarr"}]}  # fmt: skip
    watcher = create(admin_api, graph([
        node("done", "trigger.migration.completed"), node("check", "logic.if", condition=condition),
        node("tell", "action.migration.notify", migration_job_id="{{trigger.migration_job_id}}",
             title="Imported from {{trigger.migration.source_name}}", message="{{trigger.migration.imported}} new"),
    ], [("done", "check"), ("check", "tell", "true")]), name="Migration watcher")  # fmt: skip
    intake.invalidate()
    lidarr.records = {"quality_profiles": [QualityProfileRecord("1", "Clean", raw=CLEAN_PROFILE)]}
    job = _job(db, admin, ["quality_profiles"])
    assert engine.run(job.id) == "ready"

    # a workflow can't start (or approve) a migration no person approved
    step = one_action(admin_api, dispatched, "action.migration.start", migration_job_id=str(job.id))
    assert step["state"] == "failed" and step["error"]["code"] == "not_approved", step
    job = _fresh(db, job.id)
    assert job.state == "ready" and job.approved_at is None
    with pytest.raises(Conflict) as caught:
        engine.start(db, job, admin)
    assert caught.value.details == {"reason": "not_approved"}
    db.rollback()
    values = migrate_flow.job_values(db, job)
    assert (
        values["approved"] is False and values["followup_pending"] is False and values["match_rate"] is None
    )

    # approved to start later: a workflow starts, pauses and resumes it
    engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint, start=False)
    db.commit()
    assert _fresh(db, job.id).state == "paused"
    step = one_action(admin_api, dispatched, "action.migration.start", migration_job_id=str(job.id))
    assert step["state"] == "completed" and step["output"]["state"] == "queued", step
    step = one_action(admin_api, dispatched, "action.migration.pause", migration_job_id=str(job.id))
    assert step["output"]["state"] == "paused", step
    step = one_action(admin_api, dispatched, "action.migration.report", migration_job_id=str(job.id))
    assert step["error"]["code"] == "not_finished", step
    step = one_action(admin_api, dispatched, "action.migration.resume", migration_job_id=str(job.id))
    assert step["output"]["state"] == "queued", step

    assert engine.run(job.id) == "completed"
    job = _fresh(db, job.id)
    values = migrate_flow.job_values(db, job)
    from sonara.services.flow.nodes import triggers

    assert {path for path, _, _ in triggers.ENTITY_PRODUCES["migration"]} <= set(values)
    assert (values["state"], values["adapter"], values["source_name"], values["imported"]) == (
        "completed", "test_lidarr", "Old Lidarr", 1)  # fmt: skip
    assert values["match_rate"] == 100.0 and values["followup_pending"] is True
    assert values["rollback_available"] is True and values["storage_permits"] in (True, False, None)
    # the migration.completed workflow saw the job through its conditions
    drain(dispatched)
    note = db.scalar(select(Notification).where(Notification.user_id == admin.id,
                                                Notification.title == "Imported from Old Lidarr"))  # fmt: skip
    assert note is not None and note.category == "migration" and note.data["job_id"] == str(job.id)
    assert note.body == "1 new"
    assert _runs(db, watcher["id"]) == 1

    monkeypatch.setattr(reports, "build", lambda db_, job_: {"state": job_.state, "imported": 1})
    step = one_action(admin_api, dispatched, "action.migration.report", migration_job_id=str(job.id))
    assert step["output"]["report"] == {"state": "completed", "imported": 1}, step
    assert step["output"]["url"] == f"/migration/jobs/{job.id}"
    # another person can't reach it
    sam, _ = make_user(admin_api, client, "sam")
    step = one_action(sam, dispatched, "action.migration.pause", migration_job_id=str(job.id))
    assert step["error"]["code"] == "not_found", step


def test_flow_suggests_monitoring_from_imported_data_without_monitoring(
    client: TestClient, db: Session, lidarr: type[_Lidarr], likes: None, listened: None,
    dispatched: list[tuple[str, dict[str, Any]]],
) -> None:  # fmt: skip
    from sonara.models import CollectionHistory

    admin_api = complete_setup(client)
    _monitoring_on(admin_api)
    admin = _user(db)
    liked = _artist(db, "Liked There")
    various = Artist(name="Various Artists", sort_name="Various Artists", name_normalized="various artists")
    db.add(various)
    db.flush()
    lidarr.records = {
        "favorites": [LikeRecord("a1", "artist", liked.id), LikeRecord("a2", "artist", various.id)]
    }
    db.commit()
    job = _migrate(db, admin, ["favorites"], policy={"mode": "defer"})
    step = one_action(
        admin_api, dispatched, "action.migration.suggest_monitoring", migration_job_id=str(job.id)
    )
    assert step["state"] == "completed", step
    assert (step["output"]["suggested"], step["output"]["skipped"]) == (1, 1), (
        step
    )  # Various Artists isn't one
    proposals = db.scalars(
        select(CollectionHistory).where(CollectionHistory.action == "enrollment_proposed")
    ).all()
    assert len(proposals) == 1 and proposals[0].details["artist_id"] == str(liked.id)
    assert proposals[0].details["rule"] == "migration" and proposals[0].details["migration_job_id"] == str(
        job.id
    )
    assert (
        db.scalar(
            select(func.count()).select_from(FollowedArtist).where(FollowedArtist.monitoring != "disabled")
        )
        == 0
    )
    # suggested once in 30 days
    assert monitoring.suggest(db, _fresh(db, job.id), admin) == {"suggested": 0, "skipped": 2}


def test_quality_analysis_and_notify_actions(
    client: TestClient, db: Session, lidarr: type[_Lidarr], dispatched: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.quality import decoding

    admin_api = complete_setup(client)
    admin = _user(db)
    lidarr.records = {"quality_profiles": [QualityProfileRecord("1", "Clean", raw=CLEAN_PROFILE)]}
    job = _migrate(db, admin, ["quality_profiles"])
    monkeypatch.setattr(decoding, "available", lambda: True)
    step = one_action(admin_api, dispatched, "action.migration.quality_analysis", migration_job_id=str(job.id),
                      batch=100)  # fmt: skip
    assert step["state"] == "completed" and step["output"]["requested"] == 0, step  # no media in this one
    step = one_action(admin_api, dispatched, "action.migration.notify", migration_job_id=str(job.id),
                      title="Check the migration", message="It finished.", to="owner")  # fmt: skip
    assert step["state"] == "completed", step
    note = db.scalar(select(Notification).where(Notification.title == "Check the migration"))
    assert (
        note is not None
        and note.user_id == admin.id
        and note.data == {"job_id": str(job.id), "event": "flow"}
    )


# --- plan templates -----------------------------------------------------------------------------------------------

PRESET = {
    "format": "sonara-migration-plan", "format_version": 1, "name": "Lidarr Collection Migration",
    "version": "1.0.0", "author": "Zoey Hart", "min_sonara": "1.10.0",
    "plan": {"adapters": ["lidarr"], "mode": "advanced",
             "categories": {"monitoring": {"enabled": True}, "collections": {"enabled": True},
                            "quality_profiles": {"enabled": True}},
             "automation_policy": {"mode": "defer"}, "sync": {"mode": "manual"}},
}  # fmt: skip


def test_plan_templates_make_drafts_and_apply_to_plans(
    client: TestClient, db: Session, lidarr: type[_Lidarr], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services import templates as template_service
    from sonara.services.templates import TemplateManifest

    admin_api = complete_setup(client)
    monkeypatch.setattr(sonara, "__version__", "1.10.0")
    admin = _user(db)
    ref = "io.github.open-sonara.plan.lidarr-collection-migration"
    draft = templates.create_draft(db, admin, PRESET, name="From the registry", ref=ref)
    assert draft.source_id is None and draft.wizard_step == "source" and draft.state == "draft"
    assert (
        draft.template_ref == ref and draft.automation_policy["mode"] == "defer" and draft.mode == "advanced"
    )
    assert {k for k, v in draft.categories.items() if v["enabled"]} == {"monitoring", "collections",
                                                                        "quality_profiles"}  # fmt: skip

    # through the registry's template kind
    manifest = TemplateManifest.model_validate({"id": ref, "kind": "migration_plan", "name": "Lidarr", "version": "1.0.0",
                                                "content": PRESET})  # fmt: skip
    applied = template_service.apply(db, admin, manifest, name="Mine")
    assert (
        applied["kind"] == "migration_plan"
        and db.get(MigrationPlan, uuid.UUID(applied["plan_id"])) is not None
    )

    # applied to a draft of a source (the route checks the preset first)
    source = sources.create(db, admin, adapter="test_lidarr", scope="server")
    plan = plans.create(db, admin, source_id=source.id, categories={"favorites": {"enabled": True}})
    db.commit()
    r = admin_api.post(
        f"{API}/migration/plans/{plan.id}/template", json={"content": PRESET, "ref": f"{ref}@1.0.0"}
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    changed = db.get(MigrationPlan, plan.id)
    assert changed is not None and changed.template_ref == f"{ref}@1.0.0"
    assert {k for k, v in changed.categories.items() if v["enabled"]} >= {"monitoring", "quality_profiles"}
    leaky = {**PRESET, "plan": {**PRESET["plan"], "matching": {"api_key": "x"}}}
    r = admin_api.post(f"{API}/migration/plans/{plan.id}/template", json={"content": leaky})
    assert r.status_code == 422 and "content.plan.matching.api_key" in r.json()["error"]["details"]["fields"]

    # someone without migration.manage keeps the server-wide categories off
    make_user(admin_api, client, "sam")
    sam = _user(db, "sam")
    theirs = templates.create_draft(db, sam, PRESET, name="Mine")
    assert (
        theirs.categories["quality_profiles"]["enabled"] is False
        and theirs.categories["monitoring"]["enabled"]
    )
    assert theirs.media_mode is None
    # templates apply to drafts only
    plan_row = db.get(MigrationPlan, plan.id)
    assert plan_row is not None
    plan_row.state = "archived"
    with pytest.raises(Conflict):
        templates.apply_template(db, admin, plan_row, PRESET)
    db.rollback()
    with pytest.raises(Forbidden):
        templates.apply_template(db, sam, draft, PRESET)
