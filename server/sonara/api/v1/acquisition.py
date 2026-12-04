"""Download manager, authorized sources, and YouTube playlist imports."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import Field

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.core.errors import Forbidden, ValidationFailed
from sonara.models import AcquisitionSource, DownloadJob, User
from sonara.providers.acquisition import registry
from sonara.providers.acquisition.base import AcquisitionError, InvalidSource
from sonara.providers.acquisition.youtube import guess_artist_title
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.services import acquisition as svc
from sonara.services.compilations import downloads as split_downloads
from sonara.services.imports import service as import_service
from sonara.services.imports.parsers import ImportedEntry, ImportedPlaylist

router = APIRouter(tags=["acquisition"])
Requester = Annotated[User, Depends(require("acquisition.request"))]
Approver = Annotated[User, Depends(require("acquisition.approve"))]
Manager = Annotated[User, Depends(require("acquisition.manage"))]
Importer = Annotated[User, Depends(require("imports.create"))]

JobState = Literal[
    "queued", "awaiting_approval", "resolving", "downloading", "paused", "verifying", "importing",
    "completed", "failed", "cancelled", "skipped",
]  # fmt: skip


class SplitOut(Schema):
    """Phase 35: the download is a whole album or mix, split into tracks once it's in the library."""

    state: Literal["waiting", "processing", "review", "done", "failed", "cancelled", "skipped"] = Field(
        description="waiting (for the download), processing (making the tracks), review (the chapters need a look: "
        "nothing was cut), done, failed, cancelled, or skipped (it stays one track; message says why)."
    )
    replace_in_playlist: bool = Field(
        description="The tracks take the recording's place in the download's playlist."
    )
    same_artist: bool = Field(
        description="Every song without an artist of its own is by the recording's artist."
    )
    import_id: uuid.UUID | None = Field(description="The compilation import (GET /compilations/{id}).")
    message: str | None


class DownloadOut(Schema):
    id: uuid.UUID
    state: JobState
    failure_kind: str | None
    provider: str
    source_id: str
    source_url: str
    title: str | None
    artist: str | None
    uploader: str | None
    duration_s: int | None
    priority: int
    progress: float | None
    bytes_done: int | None
    bytes_total: int | None
    speed_bps: float | None
    eta_s: int | None
    attempts: int
    max_attempts: int
    next_attempt_at: UTCDateTime | None
    message: str | None
    result_track_id: uuid.UUID | None
    import_entry_id: uuid.UUID | None
    target_playlist_id: uuid.UUID | None
    split: SplitOut | None = None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None

    @classmethod
    def from_job(cls, j: DownloadJob) -> DownloadOut:
        split = split_downloads.public(j.split)
        return cls(
            id=j.id, state=j.state, failure_kind=j.failure_kind, provider=j.provider,
            source_id=j.source_id, source_url=j.source_url, title=j.title, artist=j.artist, uploader=j.uploader,
            duration_s=j.duration_s, priority=j.priority, progress=j.progress, bytes_done=j.bytes_done,
            bytes_total=j.bytes_total, speed_bps=j.speed_bps, eta_s=j.eta_s, attempts=j.attempts,
            max_attempts=j.max_attempts, next_attempt_at=j.next_attempt_at, message=j.message,
            result_track_id=j.result_track_id, import_entry_id=j.import_entry_id,
            target_playlist_id=j.target_playlist_id, split=SplitOut(**split) if split else None,
            created_at=j.created_at, started_at=j.started_at, finished_at=j.finished_at,
        )  # fmt: skip


class DownloadsOut(Schema):
    items: list[DownloadOut]
    counts: dict[str, int]
    paused: bool


class SplitIn(Schema):
    replace_in_playlist: bool = Field(
        default=True,
        description="With playlist_id: the tracks take the recording's place in that playlist, in order, and no "
        "extra playlist is made.",
    )
    same_artist: bool = Field(
        default=False, description="Every song is by the recording's artist (an album rather than a mix)."
    )


class DownloadRequestIn(Schema):
    url: str = Field(min_length=1, max_length=2048)
    playlist_id: uuid.UUID | None = None
    priority: int = Field(default=0, ge=-10, le=10)
    split: SplitIn | None = Field(
        default=None,
        description="Phase 35: it's a whole album or mix. Once downloaded it's split into tracks with the compilation "
        "importer (needs imports.create; otherwise it stays one track and split.state is skipped).",
    )


class PriorityIn(Schema):
    priority: int = Field(ge=-10, le=10)


class BulkIn(Schema):
    """Act on the picked downloads (``ids``) or on every download in some states (``states``, a whole tab)."""

    action: Literal["cancel", "retry", "remove", "approve"]
    ids: list[uuid.UUID] | None = Field(default=None, max_length=1000)
    states: list[JobState] | None = Field(default=None, max_length=11)


class BulkOut(Schema):
    affected: int


class SourceOut(Schema):
    id: uuid.UUID
    provider: str
    scope_type: Literal["video", "track", "playlist", "channel", "provider"]
    scope_value: str
    label: str
    notes: str
    created_at: UTCDateTime

    @classmethod
    def from_source(cls, s: AcquisitionSource) -> SourceOut:
        return cls(id=s.id, provider=s.provider, scope_type=s.scope_type, scope_value=s.scope_value,
                   label=s.label, notes=s.notes, created_at=s.created_at)  # fmt: skip


class SourceIn(Schema):
    scope_type: Literal["video", "track", "playlist", "channel", "provider"]
    url: str | None = Field(default=None, max_length=2048)
    provider: Literal["youtube", "jamendo", "internet_archive", "soundcloud", "feeds"] = Field(
        default="youtube", description="With scope_type provider: which provider to authorize entirely."
    )
    label: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=2000)
    confirm_all: bool = False


class StatusOut(Schema):
    enabled: bool
    paused: bool
    require_approval: bool
    destination: str | None
    destination_error: str | None
    providers: list[dict[str, object]]
    counts: dict[str, int]


class YouTubeImportIn(Schema):
    url: str = Field(min_length=1, max_length=2048)
    name: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=500, ge=1, le=5000)
    after_match: Literal["match", "find", "download"] = "match"


class AcquireEntriesIn(Schema):
    entry_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5000)
    all_unmatched: bool = False


class AcquireEntriesOut(Schema):
    queued: int
    already_present: int
    not_authorized: int
    jobs: list[DownloadOut]


# --- downloads ----------------------------------------------------------------------------------------------


@router.get("/downloads", response_model=DownloadsOut)
def list_downloads(
    db: DB,
    _: Requester,
    state: Annotated[list[JobState] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> DownloadsOut:
    jobs = svc.list_jobs(db, states=list(state) if state else None, limit=limit)
    return DownloadsOut(
        items=[DownloadOut.from_job(j) for j in jobs], counts=svc.counts(db), paused=svc.settings(db).paused
    )


@router.post("/downloads", response_model=DownloadOut, status_code=status.HTTP_201_CREATED)
def request_download(body: DownloadRequestIn, db: DB, user: Requester) -> DownloadOut:
    result = svc.request(db, user, body.url, target_playlist_id=body.playlist_id, priority=body.priority,
                         split=body.split.model_dump() if body.split else None)  # fmt: skip
    return DownloadOut.from_job(result.job)


@router.get("/downloads/{job_id}", response_model=DownloadOut)
def get_download(job_id: uuid.UUID, db: DB, _: Requester) -> DownloadOut:
    return DownloadOut.from_job(svc.get_job(db, job_id))


@router.post("/downloads/{job_id}/approve", response_model=DownloadOut)
def approve_download(job_id: uuid.UUID, db: DB, _: Approver) -> DownloadOut:
    return DownloadOut.from_job(svc.approve(db, svc.get_job(db, job_id)))


@router.post("/downloads/{job_id}/cancel", response_model=DownloadOut)
def cancel_download(job_id: uuid.UUID, db: DB, _: Requester) -> DownloadOut:
    return DownloadOut.from_job(svc.cancel(db, svc.get_job(db, job_id)))


@router.post("/downloads/{job_id}/retry", response_model=DownloadOut)
def retry_download(job_id: uuid.UUID, db: DB, _: Requester) -> DownloadOut:
    return DownloadOut.from_job(svc.retry(db, svc.get_job(db, job_id)))


@router.patch("/downloads/{job_id}/priority", response_model=DownloadOut)
def set_priority(job_id: uuid.UUID, body: PriorityIn, db: DB, _: Requester) -> DownloadOut:
    job = svc.get_job(db, job_id)
    job.priority = body.priority
    db.flush()
    return DownloadOut.from_job(job)


@router.post("/downloads/retry-failed", response_model=Items[DownloadOut])
def retry_failed(db: DB, _: Requester) -> Items[DownloadOut]:
    svc.retry_failed(db)
    return Items(items=[DownloadOut.from_job(j) for j in svc.list_jobs(db, states=["queued"], limit=200)])


@router.post("/downloads/clear", status_code=status.HTTP_204_NO_CONTENT)
def clear_finished(db: DB, _: Requester) -> Response:
    svc.clear_finished(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/downloads/bulk", response_model=BulkOut)
def bulk_downloads(body: BulkIn, db: DB, user: Requester) -> BulkOut:
    """Cancel, retry, remove or approve many downloads at once; downloads an action doesn't apply to are left as
    they are (``affected`` counts the rest)."""
    if (body.ids is None) == (body.states is None):
        raise ValidationFailed({"ids": ["give either ids or states"]})
    if body.action == "approve" and not user.has_permission("acquisition.approve"):
        raise Forbidden("You don't have permission to approve downloads.")
    states: list[str] | None = [str(s) for s in body.states] if body.states is not None else None
    return BulkOut(affected=svc.bulk(db, body.action, ids=body.ids, states=states))


@router.post("/downloads/clear-all", status_code=status.HTTP_204_NO_CONTENT)
def clear_all(db: DB, _: Manager) -> Response:
    """Cancel running downloads and remove every other one from the list (files in the library stay)."""
    svc.clear_all(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/downloads/pause", response_model=StatusOut)
def pause(db: DB, user: Manager) -> StatusOut:
    svc.set_paused(db, user, True)
    return acquisition_status(db, user)


@router.post("/downloads/resume", response_model=StatusOut)
def resume(db: DB, user: Manager) -> StatusOut:
    svc.set_paused(db, user, False)
    return acquisition_status(db, user)


# --- policy & status ------------------------------------------------------------------------------------------


@router.get("/acquisition/status", response_model=StatusOut)
def acquisition_status(db: DB, _: Requester) -> StatusOut:
    cfg = svc.settings(db)
    destination, error = None, None
    try:
        destination = svc.destination_root(db, cfg).name
    except ValidationFailed as exc:
        error = exc.message
    return StatusOut(
        enabled=cfg.enabled,
        paused=cfg.paused,
        require_approval=cfg.require_approval,
        destination=destination,
        destination_error=error,
        providers=[p.health() for p in registry.all_providers()],
        counts=svc.counts(db),
    )


@router.get("/acquisition/sources", response_model=Items[SourceOut])
def list_sources(db: DB, _: Requester) -> Items[SourceOut]:
    return Items(items=[SourceOut.from_source(s) for s in svc.list_sources(db)])


@router.post("/acquisition/sources", response_model=SourceOut, status_code=status.HTTP_201_CREATED)
def grant_source(body: SourceIn, db: DB, user: Manager, ip: ClientIP) -> SourceOut:
    if body.scope_type == "provider" and not body.confirm_all:
        raise ValidationFailed(
            {"confirm_all": ["authorizing every item from a provider requires explicit confirmation"]}
        )
    return SourceOut.from_source(
        svc.grant_source(
            db,
            user,
            url=body.url,
            scope_type=body.scope_type,
            label=body.label,
            notes=body.notes,
            ip=ip,
            provider=body.provider,
        )
    )


@router.delete("/acquisition/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_source(source_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> Response:
    svc.revoke_source(db, user, source_id, ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- YouTube playlist import ----------------------------------------------------------------------------------


@router.post(
    "/imports/youtube", status_code=status.HTTP_201_CREATED, dependencies=[Depends(no_demo("outbound"))]
)
def import_youtube(body: YouTubeImportIn, db: DB, user: Importer) -> dict[str, object]:
    from sonara.api.v1.imports import ImportOut
    from sonara.providers.acquisition.youtube import parse_source

    try:
        # A watch URL with list=… means the playlist, not the single video.
        ref = parse_source(body.url, prefer="playlist")
        provider = registry.get(ref.provider)
    except InvalidSource as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    if ref.kind not in ("playlist", "channel"):
        raise ValidationFailed({"url": ["link a playlist or channel (single videos go to Downloads)"]})
    try:
        collection = provider.enumerate(ref, limit=body.limit)
    except AcquisitionError as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    entries = []
    for media in collection.entries:
        artist: str | None
        if media.track and media.artist:
            artist, title = media.artist.split(",")[0].strip(), media.track
        else:
            artist, title = guess_artist_title(media.title, media.uploader, artist=media.artist)
        entries.append(
            ImportedEntry(
                title=title[:500],
                artists=[artist[:500]] if artist else [],
                album=media.album,
                duration_ms=media.duration_s * 1000 if media.duration_s else None,
                source_id=media.ref.key,
                source_url=media.ref.canonical_url,
            )
        )
    if not entries:
        raise ValidationFailed({"url": ["no playable entries were found in this playlist"]})
    playlist = ImportedPlaylist(body.name or collection.title, "", "youtube", entries)
    batch = import_service.create_batch(db, user, playlist, source_ref=ref.canonical_url)
    batch.options = {"provider": provider.id, "kind": ref.kind, "id": ref.id}
    db.flush()
    from sonara.services.imports import after_match

    after_match.plan(db, batch, user, body.after_match)
    return ImportOut.from_batch(batch).model_dump(mode="json")


class AcquireEntryIn(Schema):
    url: str = Field(min_length=1, max_length=2048)


@router.post(
    "/imports/{batch_id}/entries/{entry_id}/acquire",
    response_model=DownloadOut,
    status_code=status.HTTP_201_CREATED,
)
def acquire_entry(
    batch_id: uuid.UUID, entry_id: uuid.UUID, body: AcquireEntryIn, db: DB, user: Requester
) -> DownloadOut:
    """Download a specific candidate (e.g. one of the YouTube matches found for this entry)."""
    from sonara.core.errors import NotFound
    from sonara.models import ImportEntry

    batch = import_service.get_batch(db, user, batch_id)
    entry = db.get(ImportEntry, entry_id)
    if entry is None or entry.batch_id != batch.id:
        raise NotFound("Import entry not found.")
    entry.found_url = body.url
    result = svc.request(db, user, body.url, import_entry_id=entry.id, title_hint=entry.title,
                         artist_hint=entry.artists[0] if entry.artists else None)  # fmt: skip
    return DownloadOut.from_job(result.job)


@router.post("/imports/{batch_id}/acquire", response_model=AcquireEntriesOut)
def acquire_entries(
    batch_id: uuid.UUID, body: AcquireEntriesIn, db: DB, user: Requester
) -> AcquireEntriesOut:
    from sonara.services.imports import after_match

    batch = import_service.get_batch(db, user, batch_id)
    result = after_match.acquire_entries(db, batch, user, entry_ids=list(body.entry_ids),
                                         all_unmatched=body.all_unmatched)  # fmt: skip
    return AcquireEntriesOut(queued=result.queued, already_present=result.already_present,
                             not_authorized=result.not_authorized, jobs=[DownloadOut.from_job(j) for j in result.jobs])  # fmt: skip
