"""Sonara Collections (Phase 35): collection definitions, their requirements, statistics, history, jobs, sharing,
import and export (``/api/v1/collections``, ``/api/v1/collection-jobs``).

Thin: ``services.collections`` decides who may do what (``access``). Everything needs ``collections.use`` (system
collections and shared ones managed with ``collections.manage``). Parts of Phase 35 that aren't built yet answer
``501 not_supported``.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Response, status
from sqlalchemy import select

from sonara.api.deps import DB, ClientIP, require
from sonara.core.pagination import MAX_LIMIT
from sonara.models import Collection, CollectionJob, User
from sonara.schemas.collections import (
    CleanupIn,
    CollectionConfig,
    CollectionDeleted,
    CollectionIn,
    CollectionOut,
    CollectionPage,
    CollectionPatch,
    CompleteIn,
    JobOut,
    PortableIn,
    PreviewIn,
    ReplicateIn,
    RequirementActionIn,
    RequirementsIn,
    SharesIn,
)
from sonara.services import audit
from sonara.services.collections import (
    access,
    acquire,
    completeness,
    exclusions,
    history,
    jobs,
    lifecycle,
    listen,
    milestones,
    missing,
    overview,
    portable,
    preview,
    requirements,
    review,
    service,
    sharing,
)
from sonara.services.collections import storage as collection_storage
from sonara.services.collections import videos as collection_videos

router = APIRouter(tags=["collections"])
Member = Annotated[User, Depends(require("collections.use"))]
CollectionId = Annotated[uuid.UUID, Path()]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


def collection_out(
    db: DB, collection: Collection, level: str, names: dict[uuid.UUID, str] | None = None
) -> CollectionOut:
    owner_name = None
    if collection.owner_id is not None:
        if names is not None:
            owner_name = names.get(collection.owner_id)
        else:
            owner = db.get(User, collection.owner_id)
            owner_name = (owner.display_name or owner.username) if owner else None
    return CollectionOut(
        id=collection.id, kind=collection.kind, name=collection.name, description=collection.description,
        scope=collection.scope, owner_id=collection.owner_id, owner_name=owner_name, access=level,
        state=collection.state, state_changed_at=collection.state_changed_at,
        definition=collection.definition, artist_id=collection.artist_id, album_id=collection.album_id,
        release_group_id=collection.release_group_id, edition_id=collection.edition_id,
        profile_id=collection.profile_id, monitoring=collection.monitoring,
        acquisition_mode=collection.acquisition_mode, artwork_id=collection.artwork_id,
        artwork_url=collection.artwork_url, origin=collection.origin, needs_review=collection.needs_review,
        stats=service.stats_out(collection), refreshed_at=collection.refreshed_at,
        created_at=collection.created_at, updated_at=collection.updated_at,
    )  # fmt: skip


def job_out(job: CollectionJob) -> JobOut:
    return JobOut.model_validate(job)


def _accepted(job: CollectionJob) -> dict[str, Any]:
    return {"job": job_out(job).model_dump(mode="json")}


# --- static paths first (before /collections/{id}) ----------------------------------------------------------------


@router.get("/collections/config")
def collections_config(db: DB, _: Member) -> CollectionConfig:
    """The server's Collections switches (whether monitoring, automatic acquisition and enrollment are on)."""
    return CollectionConfig.model_validate(service.configured(db))


@router.get("/collections/overview")
def collections_overview(db: DB, user: Member) -> dict[str, Any]:
    """B5: the dashboard's counts and recent activity."""
    return overview.overview(db, user)


@router.get("/collections/milestones")
def collections_milestones(db: DB, user: Member) -> dict[str, Any]:
    """B5: your collection milestones."""
    return {"items": milestones.list_for(db, user)}


@router.get("/collections/review")
def collections_review(db: DB, user: Member, kind: str | None = None, limit: Limit = 50,
                       cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """B3: what waits for your decision (matches, candidates, approvals, imports)."""
    items, nxt = review.queue(db, user, kind=kind, limit=limit, cursor=cursor)
    return {"items": items, "next_cursor": nxt}


@router.get("/collections/review/counts")
def collections_review_counts(db: DB, user: Member) -> dict[str, int]:
    """B3: review queue counts per kind."""
    return review.counts(db, user)


@router.post("/collections/import", status_code=status.HTTP_201_CREATED)
def collections_import(body: PortableIn, db: DB, user: Member) -> dict[str, Any]:
    """B5: import a collection file, a playlist file (CSV, M3U, text, playlist JSON) or a link to a service's playlist
    or album. Created paused, with monitoring and acquisition off, for review."""
    if body.content is not None:
        collection, report = portable.import_file(db, user, body.content, origin="import", name=body.name)
    else:
        from sonara.api.v1.providers import _structured

        with _structured():
            collection, report = portable.import_source(db, user, text=body.text, filename=body.filename,
                                                        url=body.url, name=body.name)  # fmt: skip
    level = access.access(db, user, collection) or "owner"
    return {"collection": collection_out(db, collection, level).model_dump(mode="json"), "review": report}


@router.get("/collections/videos")
def collections_videos(
    db: DB,
    user: Member,
    state: Literal["missing", "suggested", "no_copy", "all"] = "missing",
    kind: list[str] | None = Query(default=None),
    collection_id: uuid.UUID | None = None,
    artist_id: uuid.UUID | None = None,
    q: str | None = Query(default=None, max_length=200),
    limit: Limit = 50,
    cursor: str | None = None,
) -> dict[str, Any]:
    """B5: owned recordings and their music videos: missing ones, suggestions to review, videos without a local
    copy (§51.16)."""
    items, nxt = collection_videos.page(db, user, state=state, kinds=kind, collection_id=collection_id,
                                        artist_id=artist_id, q=q, limit=limit, cursor=cursor)  # fmt: skip
    return {"items": items, "next_cursor": nxt}


@router.get("/collections/videos/summary")
def collections_videos_summary(db: DB, user: Member, kind: list[str] | None = Query(default=None),
                               collection_id: uuid.UUID | None = None,
                               artist_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """B5: video completeness (separate from audio completeness) and the video limits."""
    return collection_videos.summary(db, user, kinds=kind, collection_id=collection_id, artist_id=artist_id)


@router.post("/collections/videos/{video_id}/download", status_code=status.HTTP_202_ACCEPTED)
def collections_video_download(video_id: uuid.UUID, db: DB,
                               user: Annotated[User, Depends(require("acquisition.request"))]) -> dict[str, Any]:  # fmt: skip
    """B5: keep a local copy of a confirmed video, within the video limits (authorized sources only)."""
    if not user.has_permission("collections.use"):
        from sonara.core.errors import Forbidden

        raise Forbidden("Collections need collections.use.", details={"missing": ["collections.use"]})
    return collection_videos.download(db, user, video_id)


# --- collections --------------------------------------------------------------------------------------------------


@router.get("/collections")
def collections_list(
    db: DB,
    user: Member,
    scope: Literal["all", "mine", "personal", "shared", "system"] = "all",
    state: Literal["active", "paused", "archived", "current", "all"] = "current",
    kind: str | None = Query(default=None, max_length=64),
    q: str | None = Query(default=None, max_length=200),
    sort: Literal["name", "updated", "completion"] = "name",
    limit: Limit = 50,
    cursor: str | None = None,
) -> CollectionPage:
    """Collections you can see: yours, the ones shared with you, and system collections. ``state=current`` (default)
    means active and paused."""
    page = service.list_page(
        db, user, scope=scope, state=state, kind=kind, q=q, sort=sort, limit=limit, cursor=cursor
    )
    owners = {c.owner_id for c, _ in page.items if c.owner_id}
    names = (
        {u.id: (u.display_name or u.username) for u in db.scalars(select(User).where(User.id.in_(owners)))}
        if owners
        else {}
    )
    return CollectionPage(
        items=[collection_out(db, c, level, names) for c, level in page.items], next_cursor=page.next_cursor
    )


@router.post("/collections", status_code=status.HTTP_201_CREATED)
def collections_create(body: CollectionIn, db: DB, user: Member, ip: ClientIP) -> CollectionOut:
    collection = service.create(db, user, kind=body.kind, name=body.name, description=body.description,
                                scope=body.scope, definition=body.definition, profile_id=body.profile_id,
                                monitoring=body.monitoring, acquisition_mode=body.acquisition_mode,
                                artwork_url=body.artwork_url)  # fmt: skip
    if collection.scope == "system":
        audit.record(db, "collections.create", actor=user, target_type="collection", target_id=collection.id,
                     ip_address=ip, details={"name": collection.name, "kind": collection.kind})  # fmt: skip
    return collection_out(db, collection, access.access(db, user, collection) or "owner")


@router.get("/collections/{collection_id}")
def collections_get(collection_id: CollectionId, db: DB, user: Member) -> CollectionOut:
    collection, level = access.get_collection(db, user, collection_id)
    return collection_out(db, collection, level)


@router.patch("/collections/{collection_id}")
def collections_update(
    collection_id: CollectionId, body: CollectionPatch, db: DB, user: Member
) -> CollectionOut:
    collection, level = access.get_collection(db, user, collection_id, "edit")
    service.update(db, user, collection, level, body.model_dump(exclude_unset=True))
    return collection_out(db, collection, level)


@router.delete("/collections/{collection_id}")
def collections_delete(collection_id: CollectionId, db: DB, user: Member, ip: ClientIP) -> CollectionDeleted:
    """Delete the definition. Recordings, playlists, favorites and listening history are never touched."""
    collection, _ = access.get_collection(db, user, collection_id, "manage")
    system = collection.scope == "system"
    result = service.delete(db, user, collection)
    if system:
        audit.record(db, "collections.delete", actor=user, target_type="collection", target_id=collection_id,
                     ip_address=ip, details={"name": result["name"]})  # fmt: skip
    return CollectionDeleted(id=collection_id, **result)


@router.post("/collections/{collection_id}/archive")
def collections_archive(collection_id: CollectionId, db: DB, user: Member) -> CollectionOut:
    collection, level = access.get_collection(db, user, collection_id, "manage")
    return collection_out(db, service.archive(db, user, collection), level)


@router.post("/collections/{collection_id}/restore")
def collections_restore(collection_id: CollectionId, db: DB, user: Member) -> CollectionOut:
    collection, level = access.get_collection(db, user, collection_id, "manage")
    return collection_out(db, service.restore(db, user, collection), level)


@router.post("/collections/{collection_id}/pause")
def collections_pause(collection_id: CollectionId, db: DB, user: Member) -> CollectionOut:
    """Pause monitoring and automatic work for this collection."""
    collection, level = access.get_collection(db, user, collection_id, "manage")
    return collection_out(db, service.pause(db, user, collection), level)


@router.post("/collections/{collection_id}/resume")
def collections_resume(collection_id: CollectionId, db: DB, user: Member) -> CollectionOut:
    collection, level = access.get_collection(db, user, collection_id, "manage")
    return collection_out(db, service.resume(db, user, collection), level)


# --- requirements and statistics (B1, B2) ---------------------------------------------------------------------


@router.get("/collections/{collection_id}/requirements")
def collections_requirements(
    collection_id: CollectionId,
    db: DB,
    user: Member,
    state: Literal["eligible", "excluded", "ignored"] | None = None,
    satisfaction: Literal["owned", "owned_quality_fail", "unverified", "missing"] | None = None,
    q: str | None = Query(default=None, max_length=200),
    edition_id: uuid.UUID | None = None,
    quality: Literal[
        "preferred",
        "acceptable",
        "temporary",
        "below_minimum",
        "unknown",
        "upgrade_available",
        "unavailable",
        "review",
    ]
    | None = None,
    limit: Limit = 50,
    cursor: str | None = None,
) -> dict[str, Any]:
    """B1: the collection's requirements (Phase 36: ``quality`` filters by Sonara Quality's state, §52.29)."""
    collection, _ = access.get_collection(db, user, collection_id)
    items, nxt = requirements.page(db, user, collection, state=state, satisfaction=satisfaction, q=q,
                                   edition_id=edition_id, quality=quality, limit=limit, cursor=cursor)  # fmt: skip
    return {"items": items, "next_cursor": nxt}


@router.post("/collections/{collection_id}/requirements", status_code=status.HTTP_201_CREATED)
def collections_requirements_add(
    collection_id: CollectionId, body: RequirementsIn, db: DB, user: Member
) -> dict[str, Any]:
    """B1: add requirements by hand."""
    collection, _ = access.get_collection(db, user, collection_id, "edit")
    added = requirements.add(db, user, collection, [i.model_dump() for i in body.items], source="user")
    return {"added": len(added), "requirement_ids": [str(r.id) for r in added]}


@router.delete(
    "/collections/{collection_id}/requirements/{requirement_id}", status_code=status.HTTP_204_NO_CONTENT
)
def collections_requirement_remove(
    collection_id: CollectionId, requirement_id: uuid.UUID, db: DB, user: Member
) -> Response:
    """B1: remove a requirement added by hand."""
    collection, _ = access.get_collection(db, user, collection_id, "edit")
    requirements.remove(db, user, collection, requirement_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/collections/{collection_id}/requirements/actions")
def collections_requirement_actions(
    collection_id: CollectionId, body: RequirementActionIn, db: DB, user: Member
) -> dict[str, Any]:
    """B2: exclude, ignore or restore requirements."""
    collection, _ = access.get_collection(db, user, collection_id, "edit")
    return exclusions.apply(db, user, collection, body.requirement_ids, body.action, reason=body.reason)


@router.get("/collections/{collection_id}/statistics")
def collections_statistics(collection_id: CollectionId, db: DB, user: Member) -> dict[str, Any]:
    """B1: the independent completeness measures."""
    collection, _ = access.get_collection(db, user, collection_id)
    return completeness.statistics(db, user, collection)


@router.post("/collections/{collection_id}/scan", status_code=status.HTTP_202_ACCEPTED)
def collections_scan(collection_id: CollectionId, db: DB, user: Member) -> dict[str, Any]:
    """B1: rebuild requirements and re-check what satisfies them (a job)."""
    collection, _ = access.get_collection(db, user, collection_id, "edit")
    return _accepted(requirements.scan(db, user, collection))


# --- history, missing, acquisition, storage (B5, B3, B4) ------------------------------------------------------


@router.get("/collections/{collection_id}/history")
def collections_history(collection_id: CollectionId, db: DB, user: Member, limit: Limit = 50, cursor: str | None = None,
                        action: list[str] | None = Query(default=None)) -> dict[str, Any]:  # fmt: skip
    """B5: what happened to the collection, newest first."""
    collection, _ = access.get_collection(db, user, collection_id)
    rows, nxt = history.page(db, collection, limit=limit, cursor=cursor, actions=action)
    return {"items": history.out(db, rows), "next_cursor": nxt}


@router.get("/collections/{collection_id}/missing")
def collections_missing(collection_id: CollectionId, db: DB, user: Member, status_filter: str | None = Query(default="open", alias="status"),
                        q: str | None = Query(default=None, max_length=200), sort: str = "priority", limit: Limit = 50,
                        cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """B3: the collection's missing recordings."""
    collection, _ = access.get_collection(db, user, collection_id)
    items, nxt = missing.page(db, user, status=status_filter, collection_id=collection.id, q=q, sort=sort, limit=limit,
                              cursor=cursor)  # fmt: skip
    return {"items": items, "next_cursor": nxt}


@router.post("/collections/{collection_id}/preview", status_code=status.HTTP_202_ACCEPTED)
def collections_preview(collection_id: CollectionId, body: PreviewIn, db: DB, user: Member) -> dict[str, Any]:
    """B3: estimate what completing the collection would mean (a preview job)."""
    collection, _ = access.get_collection(db, user, collection_id, "manage")
    return _accepted(preview.create(db, user, collection, body.model_dump()))


@router.post("/collections/{collection_id}/complete", status_code=status.HTTP_202_ACCEPTED)
def collections_complete(
    collection_id: CollectionId, body: CompleteIn, db: DB, user: Member
) -> dict[str, Any]:
    """B3: request the missing recordings through the collection's acquisition mode."""
    collection, _ = access.get_collection(db, user, collection_id, "manage")
    return _accepted(acquire.complete(db, user, collection, preview_job_id=body.preview_job_id,
                                      requirement_ids=body.requirement_ids))  # fmt: skip


@router.post("/collections/{collection_id}/replicate", status_code=status.HTTP_202_ACCEPTED)
def collections_replicate(
    collection_id: CollectionId, body: ReplicateIn, db: DB, user: Member
) -> dict[str, Any]:
    """B4: replicate the collection's owned recordings to a storage location with Sonara Storage (``storage.manage``):
    a replication job, estimated first, that the person starts from Settings → Storage → Replications."""
    collection, _ = access.get_collection(db, user, collection_id, "manage")
    return collection_storage.replicate(
        db, user, collection, location_id=body.location_id, options=body.options
    )


@router.get("/collections/{collection_id}/replication")
def collections_replication(collection_id: CollectionId, db: DB, user: Member) -> dict[str, Any]:
    """B4: replication completeness, apart from ownership: owned recordings, those with a verified copy elsewhere
    (and in the cloud), per location, and the latest replications asked for it."""
    collection, _ = access.get_collection(db, user, collection_id)
    return collection_storage.replication(db, collection)


# --- sharing, export, listening, matrix, cleanup (B5) ---------------------------------------------------------


@router.get("/collections/{collection_id}/shares")
def collections_shares(collection_id: CollectionId, db: DB, user: Member) -> dict[str, Any]:
    collection, _ = access.get_collection(db, user, collection_id, "manage")
    return {"items": sharing.shares(db, user, collection)}


@router.put("/collections/{collection_id}/shares")
def collections_set_shares(
    collection_id: CollectionId, body: SharesIn, db: DB, user: Member
) -> dict[str, Any]:
    collection, _ = access.get_collection(db, user, collection_id, "manage")
    return {"items": sharing.set_shares(db, user, collection, [s.model_dump() for s in body.shares])}


@router.get("/collections/{collection_id}/export", response_model=None)
def collections_export(collection_id: CollectionId, db: DB, user: Member,
                       format: Literal["json", "csv"] = "json", public: bool = True) -> dict[str, Any] | Response:  # fmt: skip
    """B5: the collection as a portable file (``public``: without this server's ids; ``public=false`` is a backup
    for this server), or its requirements as CSV. Never file paths, storage keys, signed URLs or credentials."""
    collection, level = access.get_collection(db, user, collection_id)
    if not public and not access.can_manage(level):
        from sonara.core.errors import Forbidden

        raise Forbidden("Backups with this server's ids are for the collection's owner and managers.",
                        details={"access": level})  # fmt: skip
    name = portable.export_filename(collection, format)
    disposition = {"Content-Disposition": f'attachment; filename="{name}"'}
    if format == "csv":
        return Response(portable.export_csv(db, user, collection), media_type="text/csv; charset=utf-8",
                        headers=disposition)  # fmt: skip
    return portable.export(db, user, collection, public=public)


@router.get("/collections/{collection_id}/listen")
def collections_listen(collection_id: CollectionId, db: DB, user: Member, mode: str = "in_order",
                       limit: Annotated[int, Query(ge=1, le=2000)] = 500) -> dict[str, Any]:  # fmt: skip
    """B5: owned, available recordings in a listening mode's order."""
    collection, _ = access.get_collection(db, user, collection_id)
    return listen.tracks(db, user, collection, mode=mode, limit=limit)


@router.get("/collections/{collection_id}/matrix")
def collections_matrix(collection_id: CollectionId, db: DB, user: Member, release_type: str | None = None,
                       status_filter: str | None = Query(default=None, alias="status"),
                       limit: Annotated[int, Query(ge=1, le=100)] = 20, cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    collection, _ = access.get_collection(db, user, collection_id)
    return overview.matrix(db, user, collection, release_type=release_type, status=status_filter, limit=limit,
                           cursor=cursor)  # fmt: skip


@router.post("/collections/{collection_id}/cleanup-preview", status_code=status.HTTP_202_ACCEPTED)
def collections_cleanup_preview(collection_id: CollectionId, db: DB, user: Member) -> dict[str, Any]:
    """B5: which of the collection's recordings could be removed (a preview job; nothing is removed)."""
    collection, _ = access.get_collection(db, user, collection_id, "manage")
    return _accepted(lifecycle.cleanup_preview(db, user, collection))


@router.post("/collections/{collection_id}/cleanup")
def collections_cleanup(collection_id: CollectionId, body: CleanupIn, db: DB, user: Member) -> dict[str, Any]:
    """B5: move confirmed unreferenced recordings to quarantine (restorable)."""
    collection, _ = access.get_collection(db, user, collection_id, "manage")
    return lifecycle.cleanup(
        db, user, collection, preview_job_id=body.preview_job_id, track_ids=body.track_ids
    )


# --- jobs ---------------------------------------------------------------------------------------------------------


@router.get("/collections/{collection_id}/jobs")
def collections_jobs(collection_id: CollectionId, db: DB, user: Member, limit: Limit = 20) -> dict[str, Any]:
    """The collection's recent jobs, newest first."""
    collection, _ = access.get_collection(db, user, collection_id)
    rows = db.scalars(select(CollectionJob).where(CollectionJob.collection_id == collection.id)
                      .order_by(CollectionJob.created_at.desc()).limit(limit))  # fmt: skip
    return {"items": [job_out(j).model_dump(mode="json") for j in rows]}


@router.get("/collection-jobs/{job_id}")
def collection_job(job_id: uuid.UUID, db: DB, user: Member) -> JobOut:
    return job_out(jobs.get(db, user, job_id))


@router.post("/collection-jobs/{job_id}/cancel")
def collection_job_cancel(job_id: uuid.UUID, db: DB, user: Member) -> JobOut:
    return job_out(jobs.cancel(db, user, jobs.get(db, user, job_id)))


@router.post("/collection-jobs/{job_id}/confirm", status_code=status.HTTP_202_ACCEPTED)
def collection_job_confirm(job_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """B3: confirm a ready completion preview."""
    return _accepted(preview.confirm(db, user, jobs.get(db, user, job_id)))
