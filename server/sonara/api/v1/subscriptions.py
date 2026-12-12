"""Source subscriptions (monitored playlists/channels)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import Field

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.models import SourceSubscription, SourceSyncRun, SubscriptionEntry, User
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.services import audit
from sonara.services import subscriptions as svc

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])
Subscriber = Annotated[User, Depends(require("imports.create"))]
Admin = Annotated[User, Depends(require("system.manage"))]

Schedule = Literal["hourly", "every_6_hours", "every_12_hours", "daily", "weekly", "manual", "custom"]
Mode = Literal["sync", "snapshot", "metadata_only"]
# "wishlist" (Phase 37): eligible entries go to the owner's wishlist instead of being downloaded
AcquisitionMode = Literal["none", "manual_approval", "automatic", "wishlist"]
EntryStatus = Literal[
    "pending",
    "matched",
    "unmatched",
    "acquiring",
    "awaiting_approval",
    "unavailable",
    "filtered",
    "failed",
    "removed",
    "wishlisted",
]


class SubscriptionOut(Schema):
    id: uuid.UUID
    name: str
    provider: str
    source_kind: str
    source_id: str
    source_url: str
    mode: Mode
    acquisition_mode: AcquisitionMode
    schedule: Schedule
    cron: str | None
    enabled: bool
    playlist_id: uuid.UUID | None
    min_duration_s: int | None
    max_duration_s: int | None
    max_entries: int
    removal_policy: Literal["keep", "unlink"]
    last_sync_at: UTCDateTime | None
    last_success_at: UTCDateTime | None
    last_error: str | None
    next_sync_at: UTCDateTime | None
    counts: dict[str, int]
    created_at: UTCDateTime

    @classmethod
    def build(cls, db: DB, s: SourceSubscription) -> SubscriptionOut:
        next_at = svc.next_run_at(db, s)
        return cls(
            id=s.id, name=s.name, provider=s.provider, source_kind=s.source_kind, source_id=s.source_id,
            source_url=s.source_url, mode=s.mode, acquisition_mode=s.acquisition_mode,
            schedule=s.schedule, cron=s.cron, enabled=s.enabled, playlist_id=s.playlist_id,
            min_duration_s=s.min_duration_s, max_duration_s=s.max_duration_s, max_entries=s.max_entries,
            removal_policy=s.removal_policy, last_sync_at=s.last_sync_at,
            last_success_at=s.last_success_at, last_error=s.last_error,
            next_sync_at=next_at if isinstance(next_at, datetime) else None,
            counts=svc.status_counts(db, s), created_at=s.created_at,
        )  # fmt: skip


class SubscriptionIn(Schema):
    url: str = Field(min_length=1, max_length=2048)
    name: str | None = Field(default=None, max_length=200)
    mode: Mode = "sync"
    # Left out: your monitoring profile's playlist behaviour (Sonara Watch: "acquire" or "wishlist"), else "none".
    acquisition_mode: AcquisitionMode | None = None
    # Left out: the server's default schedule (Settings → Subscriptions).
    schedule: Schedule | None = None
    cron: str | None = Field(default=None, max_length=128)
    removal_policy: Literal["keep", "unlink"] = "unlink"
    min_duration_s: int | None = Field(default=None, ge=0, le=6 * 3600)
    max_duration_s: int | None = Field(default=None, ge=1, le=6 * 3600)
    max_entries: int = Field(default=500, ge=1, le=5000)
    authorize_source: bool = False
    # Where the mirrored playlist goes: one of the user's folders, or a top-level folder by name (made if missing).
    folder_id: uuid.UUID | None = None
    folder_name: str | None = Field(default=None, max_length=100)


class SubscriptionUpdateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    mode: Mode | None = None
    acquisition_mode: AcquisitionMode | None = None
    schedule: Schedule | None = None
    cron: str | None = Field(default=None, max_length=128)
    enabled: bool | None = None
    removal_policy: Literal["keep", "unlink"] | None = None
    min_duration_s: int | None = Field(default=None, ge=0, le=6 * 3600)
    max_duration_s: int | None = Field(default=None, ge=1, le=6 * 3600)
    max_entries: int | None = Field(default=None, ge=1, le=5000)


class SyncRunOut(Schema):
    id: uuid.UUID
    trigger: str
    state: Literal["queued", "running", "completed", "failed"]
    added: int
    removed: int
    reordered: int
    matched: int
    queued: int
    unavailable: int
    videos_linked: int = 0
    # Phase 37 (Sonara Watch): entries edited at the source, replaced, available again
    metadata_changed: int = 0
    replaced: int = 0
    newly_available: int = 0
    error: str | None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None

    @classmethod
    def from_run(cls, r: SourceSyncRun) -> SyncRunOut:
        report = r.report if isinstance(r.report, dict) else {}
        return cls(
            id=r.id, trigger=r.trigger, state=r.state, added=r.added, removed=r.removed,
            reordered=r.reordered, matched=r.matched, queued=r.queued, unavailable=r.unavailable,
            videos_linked=int(report.get("videos_linked") or 0), metadata_changed=r.metadata_changed,
            replaced=r.replaced, newly_available=r.newly_available, error=r.error,
            created_at=r.created_at, started_at=r.started_at, finished_at=r.finished_at,
        )  # fmt: skip


class FoundCandidateOut(Schema):
    url: str
    title: str
    artist: str | None = None
    channel: str | None = None
    duration_s: int | None = None
    score: int
    factors: dict[str, Any] = Field(default_factory=dict)


class SubscriptionEntryOut(Schema):
    id: uuid.UUID
    item_id: str
    source_url: str
    position: int
    title: str
    artists: list[str]
    album: str | None
    duration_ms: int | None
    isrc: str | None
    status: EntryStatus
    track_id: uuid.UUID | None
    score: int | None
    download_job_id: uuid.UUID | None
    message: str | None
    found_url: str | None
    found_score: int | None
    found_candidates: list[FoundCandidateOut]
    first_seen_at: UTCDateTime
    removed_at: UTCDateTime | None

    @classmethod
    def from_entry(cls, e: SubscriptionEntry) -> SubscriptionEntryOut:
        return cls(
            id=e.id, item_id=e.item_id, source_url=e.source_url, position=e.position, title=e.title,
            artists=list(e.artists or []), album=e.album, duration_ms=e.duration_ms, isrc=e.isrc,
            status=e.status, track_id=e.track_id, score=e.score, download_job_id=e.download_job_id,
            message=e.message, found_url=e.found_url, found_score=e.found_score,
            found_candidates=[FoundCandidateOut.model_validate(c) for c in (e.found_candidates or [])],
            first_seen_at=e.first_seen_at, removed_at=e.removed_at,
        )  # fmt: skip


class DefaultsOut(Schema):
    schedule: Schedule
    cron: str | None
    # Sonara Watch: what your monitoring profile's playlist behaviours turn on when you subscribe (empty: none
    # chosen), and the acquisition mode a subscription gets when the request leaves ``acquisition_mode`` out
    behaviours: list[Literal["notify", "discovery_playlist", "wishlist", "acquire"]] = []
    acquisition_mode: AcquisitionMode | None = None


class ApplyScheduleIn(Schema):
    schedule: Schedule
    cron: str | None = Field(default=None, max_length=128)


class SyncAllOut(Schema):
    queued: int
    running: int = Field(description="Subscriptions already being checked.")


class AcquireEntryIn(Schema):
    url: str = Field(min_length=1, max_length=2048)


@router.get("", response_model=Items[SubscriptionOut])
def list_subscriptions(db: DB, user: Subscriber) -> Items[SubscriptionOut]:
    return Items(items=[SubscriptionOut.build(db, s) for s in svc.list_subscriptions(db, user)])


@router.get("/defaults", response_model=DefaultsOut)
def subscription_defaults(db: DB, user: Subscriber) -> DefaultsOut:
    """The schedule new subscriptions start with (Settings → Subscriptions), and what your monitoring profile turns
    on for them (Sonara Watch)."""
    from sonara.services.watch import playlists as watch_playlists

    schedule, cron = svc.defaults(db)
    behaviours = watch_playlists.profile_behaviours(db, user)
    return DefaultsOut.model_validate({"schedule": schedule, "cron": cron, "behaviours": behaviours,
                                       "acquisition_mode": watch_playlists.profile_acquisition(user, behaviours)})  # fmt: skip


@router.post("/sync-all", response_model=SyncAllOut, status_code=status.HTTP_202_ACCEPTED,
             dependencies=[Depends(no_demo("outbound"))])  # fmt: skip
def sync_all(db: DB, user: Subscriber) -> SyncAllOut:
    """Check every one of your subscriptions now (turned-off ones and snapshots excepted)."""
    queued, running = svc.sync_all(db, user)
    return SyncAllOut(queued=queued, running=running)


@router.post("/apply-schedule", response_model=dict[str, int])
def apply_schedule(body: ApplyScheduleIn, db: DB, admin: Admin, ip: ClientIP) -> dict[str, int]:
    """Give every subscription on the server this schedule (each can still be changed on its own afterwards)."""
    changed = svc.apply_schedule(db, body.schedule, body.cron)
    audit.record(db, "subscriptions.apply_schedule", actor=admin, ip_address=ip,
                 details={"schedule": body.schedule, "cron": body.cron or "", "changed": str(changed)})  # fmt: skip
    return {"updated": changed}


@router.post(
    "",
    response_model=SubscriptionOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(no_demo("outbound"))],
)
def create_subscription(body: SubscriptionIn, db: DB, user: Subscriber, ip: ClientIP) -> SubscriptionOut:
    schedule, cron = (body.schedule, body.cron) if body.schedule is not None else svc.defaults(db)
    sub = svc.create(
        db, user, url=body.url, name=body.name, mode=body.mode, acquisition_mode=body.acquisition_mode,
        schedule=schedule, cron=cron, removal_policy=body.removal_policy,
        min_duration_s=body.min_duration_s, max_duration_s=body.max_duration_s, max_entries=body.max_entries,
        authorize_source=body.authorize_source, ip_address=ip, folder_id=body.folder_id, folder_name=body.folder_name,
    )  # fmt: skip
    return SubscriptionOut.build(db, sub)


@router.get("/{sub_id}", response_model=SubscriptionOut)
def get_subscription(sub_id: uuid.UUID, db: DB, user: Subscriber) -> SubscriptionOut:
    return SubscriptionOut.build(db, svc.get(db, user, sub_id))


@router.patch("/{sub_id}", response_model=SubscriptionOut, dependencies=[Depends(no_demo("outbound"))])
def update_subscription(
    sub_id: uuid.UUID, body: SubscriptionUpdateIn, db: DB, user: Subscriber
) -> SubscriptionOut:
    sub = svc.get(db, user, sub_id)
    fields = {k: getattr(body, k) for k in body.model_fields_set}
    return SubscriptionOut.build(db, svc.update_subscription(db, user, sub, fields))


@router.delete("/{sub_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_subscription(
    sub_id: uuid.UUID, db: DB, user: Subscriber, keep_playlist: Annotated[bool, Query()] = True
) -> Response:
    svc.delete_subscription(db, svc.get(db, user, sub_id), keep_playlist=keep_playlist, actor=user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{sub_id}/sync",
    response_model=SyncRunOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(no_demo("outbound"))],
)
def sync_now(sub_id: uuid.UUID, db: DB, user: Subscriber) -> SyncRunOut:
    run, _created = svc.request_sync(db, svc.get(db, user, sub_id), trigger="manual")
    db.flush()
    db.refresh(run)
    return SyncRunOut.from_run(run)


@router.get("/{sub_id}/history", response_model=Items[SyncRunOut])
def sync_history(sub_id: uuid.UUID, db: DB, user: Subscriber) -> Items[SyncRunOut]:
    return Items(items=[SyncRunOut.from_run(r) for r in svc.history(db, svc.get(db, user, sub_id))])


@router.get("/{sub_id}/entries", response_model=Items[SubscriptionEntryOut])
def list_entries(
    sub_id: uuid.UUID,
    db: DB,
    user: Subscriber,
    status_filter: Annotated[EntryStatus | None, Query(alias="status")] = None,
) -> Items[SubscriptionEntryOut]:
    sub = svc.get(db, user, sub_id)
    return Items(
        items=[SubscriptionEntryOut.from_entry(e) for e in svc.entries(db, sub, status=status_filter)]
    )


@router.post(
    "/{sub_id}/entries/{entry_id}/acquire",
    status_code=status.HTTP_201_CREATED,
    response_model=SubscriptionEntryOut,
)
def acquire_entry(
    sub_id: uuid.UUID,
    entry_id: uuid.UUID,
    body: AcquireEntryIn,
    db: DB,
    user: Annotated[User, Depends(require("acquisition.request"))],
) -> SubscriptionEntryOut:
    """Download a chosen candidate for an item the sync could not acquire automatically."""
    sub = svc.get(db, user, sub_id)
    return SubscriptionEntryOut.from_entry(svc.acquire_entry(db, user, sub, entry_id, body.url))
