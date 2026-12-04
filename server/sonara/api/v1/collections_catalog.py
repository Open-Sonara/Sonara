"""Sonara Collections (Phase 35), identity (B1): artist discographies, album completeness and editions, release
groups and editions, and recording match review. Reads stored catalog rows only (no provider call while serving).

Paths under ``/artists/{id}/…`` and ``/albums/{id}/…`` sit next to the library's own and never shadow them.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status

from sonara.api.deps import DB, require
from sonara.core.pagination import MAX_LIMIT
from sonara.models import User
from sonara.schemas.collections import MatchIn
from sonara.services.collections import catalog, completeness, matching, requirements

router = APIRouter(tags=["collections"])
Viewer = Annotated[User, Depends(require("library.view"))]
Reviewer = Annotated[User, Depends(require("metadata.edit"))]
Member = Annotated[User, Depends(require("collections.use"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


@router.get("/artists/{artist_id}/discography")
def artist_discography(
    artist_id: uuid.UUID,
    db: DB,
    user: Viewer,
    release_type: str | None = Query(default=None, max_length=24),
    ownership: Literal["owned", "partial", "missing"] | None = None,
    completion: Literal["complete", "incomplete"] | None = None,
    year: Annotated[int | None, Query(ge=1000, le=2200)] = None,
    monitored: bool | None = None,
    limit: Limit = 50,
    cursor: str | None = None,
) -> dict[str, Any]:
    """The artist's releases from the catalog next to the owned ones (lazy-loaded, stored rows only)."""
    return catalog.discography(db, user, artist_id, release_type=release_type, ownership=ownership,
                               completion=completion, year=year, monitored=monitored, limit=limit, cursor=cursor)  # fmt: skip


@router.get("/albums/{album_id}/completeness")
def album_completeness(album_id: uuid.UUID, db: DB, user: Viewer) -> dict[str, Any]:
    return completeness.album_completeness(db, user, album_id)


@router.post("/albums/{album_id}/completeness/refresh", status_code=status.HTTP_202_ACCEPTED)
def album_completeness_refresh(album_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """Link the album to its catalog edition, fetch the edition's tracklist when a provider knows it (within the
    catalog request budget) and recompute its completeness (a job)."""
    from sonara.api.v1.collections import job_out

    return {"job": job_out(requirements.scan_album(db, user, album_id)).model_dump(mode="json")}


@router.get("/library/album-completeness")
def album_completeness_list(db: DB, user: Viewer,
                            state: Literal["complete", "incomplete", "unknown", "all"] = "incomplete",
                            q: str | None = Query(default=None, max_length=200),
                            sort: Literal["completion", "title"] = "completion", limit: Limit = 50,
                            cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Owned albums with their completeness (Collections → Albums), from stored statistics."""
    return completeness.album_list(db, user, state=state, q=q, sort=sort, limit=limit, cursor=cursor)


@router.post("/library/album-completeness/check", status_code=status.HTTP_202_ACCEPTED)
def album_completeness_check(db: DB, user: Member) -> dict[str, Any]:
    """Evaluate every owned album now (a job; no provider requests: tracklists come from refreshes)."""
    from sonara.api.v1.collections import job_out

    return {"job": job_out(requirements.scan_albums(db, user)).model_dump(mode="json")}


@router.get("/albums/{album_id}/missing")
def album_missing(album_id: uuid.UUID, db: DB, user: Viewer) -> dict[str, Any]:
    return {"items": completeness.album_missing(db, user, album_id)}


@router.get("/albums/{album_id}/editions")
def album_editions(album_id: uuid.UUID, db: DB, user: Viewer) -> dict[str, Any]:
    return catalog.album_editions(db, user, album_id)


@router.get("/release-groups/{group_id}")
def release_group(group_id: uuid.UUID, db: DB, user: Viewer) -> dict[str, Any]:
    return catalog.release_group(db, user, group_id)


@router.get("/release-editions/compare")
def release_editions_compare(db: DB, user: Viewer,
                             ids: Annotated[list[uuid.UUID], Query(min_length=2, max_length=6)]) -> dict[str, Any]:  # fmt: skip
    return catalog.compare_editions(db, user, ids)


@router.get("/release-editions/{edition_id}")
def release_edition(edition_id: uuid.UUID, db: DB, user: Viewer) -> dict[str, Any]:
    return catalog.edition(db, user, edition_id)


@router.get("/recording-matches")
def recording_matches(db: DB, user: Reviewer, state: Literal["review", "possible", "conflicting"] = "review",
                      collection_id: uuid.UUID | None = None, limit: Limit = 50, cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Matches waiting for review (``metadata.edit``)."""
    items, nxt = matching.review_page(
        db, user, state=state, collection_id=collection_id, limit=limit, cursor=cursor
    )
    return {"items": items, "next_cursor": nxt}


@router.post("/recording-matches", status_code=status.HTTP_201_CREATED)
def recording_match_manual(body: MatchIn, db: DB, user: Member) -> dict[str, Any]:
    """Say an owned track is an expected recording (your collections; shared ones need ``collections.manage`` or
    ``metadata.edit``, checked by the service)."""
    match = matching.manual(db, user, identity_key=body.identity_key, track_id=body.track_id,
                            requirement_id=body.requirement_id)  # fmt: skip
    return {"id": str(match.id), "state": match.state}


@router.post("/recording-matches/{match_id}/confirm")
def recording_match_confirm(match_id: uuid.UUID, db: DB, user: Reviewer) -> dict[str, Any]:
    match = matching.confirm(db, user, match_id)
    return {"id": str(match.id), "state": match.state}


@router.post("/recording-matches/{match_id}/reject")
def recording_match_reject(match_id: uuid.UUID, db: DB, user: Reviewer) -> dict[str, Any]:
    match = matching.reject(db, user, match_id)
    return {"id": str(match.id), "state": match.state}
