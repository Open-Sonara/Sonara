"""Sonara Insights (Phase 43, builder IC): the library in numbers: what it holds, how complete its metadata is, its audio
quality and how much of it is used. Who may call and what answers look like: ``api/insights_common.py``."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import Depends, Query, status
from sqlalchemy import select

from sonara.api.deps import DB
from sonara.api.insights_common import Asking, accepted, holder, insights_router, obj, refuse_demo
from sonara.api.v1._tracks import track_outs
from sonara.core.sql import in_values
from sonara.models import Track, User
from sonara.schemas.insights import InsightsJobAccepted
from sonara.schemas.insights_library import (
    LibraryDuplicatesOut,
    LibraryHealthOut,
    LibraryItemsOut,
    LibraryListItem,
    LibraryQualityOut,
    LibraryStatisticsOut,
    LibraryUtilizationOut,
    LibraryUtilizationServerOut,
)
from sonara.schemas.library import artwork_url
from sonara.services.insights.library import pages, snapshots

router = insights_router()
Manager = Annotated[User, Depends(holder("library.manage"))]
Editor = Annotated[User, Depends(holder("metadata.edit"))]
QualityUser = Annotated[User, Depends(holder("quality.use"))]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=100_000)]


@router.get("/library", response_model=LibraryStatisticsOut)
def library_statistics(ctx: Asking) -> LibraryStatisticsOut:
    """What the library holds."""
    return LibraryStatisticsOut.model_validate(obj(pages.statistics_page(ctx)))


@router.get("/library/health", response_model=LibraryHealthOut)
def library_health(
    ctx: Asking, days: Annotated[int, Query(ge=1, le=pages.HISTORY_DAYS)] = 90
) -> LibraryHealthOut:
    """How complete and consistent its metadata is. ``days``: how much of the score's history comes along."""
    return LibraryHealthOut.model_validate(obj(pages.health_page(ctx, days=days)))


@router.get("/library/items", response_model=LibraryItemsOut)
def library_items(
    ctx: Asking, check: Annotated[str, Query(max_length=40)], artist: uuid.UUID | None = None,
    album: uuid.UUID | None = None, genre: uuid.UUID | None = None, folder: uuid.UUID | None = None,
    sort: Annotated[str | None, Query(max_length=16)] = None, limit: Limit = 50, offset: Offset = 0,
) -> LibraryItemsOut:  # fmt: skip
    """The tracks a check finds, read now."""
    narrowed = {"artist": artist, "album": album, "genre": genre, "folder": folder}
    head, page = pages.check_items(ctx, check, narrowed=narrowed, sort=sort, limit=limit, offset=offset)
    rows = ctx.db.scalars(select(Track).where(in_values(Track.id, [f.id for f in page.found]))).all()
    tracks = {t.id: t for t in track_outs(ctx.db, ctx.user, rows)}
    items = [LibraryListItem(track=tracks[f.id], size_bytes=f.size_bytes, plays=f.plays, last_played_at=f.last_played_at,
                             notes=list(f.notes)) for f in page.found if f.id in tracks]  # fmt: skip
    return LibraryItemsOut.model_validate({**head, "items": items})


@router.get("/library/duplicates", response_model=LibraryDuplicatesOut)
def library_duplicates(
    ctx: Asking, _: Editor, kind: Literal["artists", "albums"], limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Offset = 0,
) -> LibraryDuplicatesOut:  # fmt: skip
    """Artists or albums that may be in the library twice, to be compared and merged by a person."""
    found = pages.duplicates(ctx, kind, limit=limit, offset=offset)
    for entry in (e for group in found["groups"] for e in group["entries"]):
        entry["artwork_url"] = artwork_url(entry.pop("artwork_id"))
    return LibraryDuplicatesOut.model_validate(found)


@router.get("/library/utilization", response_model=LibraryUtilizationOut)
def library_utilization(ctx: Asking) -> LibraryUtilizationOut:
    """How much of the library you use."""
    return LibraryUtilizationOut.model_validate(obj(pages.utilization_page(ctx)))


@router.get("/library/utilization/server", response_model=LibraryUtilizationServerOut)
def library_utilization_server(ctx: Asking, _: Manager) -> LibraryUtilizationServerOut:
    """How much of it anybody uses, as numbers without names."""
    return LibraryUtilizationServerOut.model_validate(obj(pages.utilization_server(ctx)))


@router.post("/library/check", response_model=InsightsJobAccepted, status_code=status.HTTP_202_ACCEPTED)
def library_check(db: DB, user: Manager) -> InsightsJobAccepted:
    """Count the library again now."""
    refuse_demo(user)
    return accepted(snapshots.start(db, origin="user", actor_id=user.id)[0])


@router.get("/quality", response_model=LibraryQualityOut)
def library_quality(ctx: Asking, _: QualityUser) -> LibraryQualityOut:
    """The library's audio quality, per recording and per file."""
    return LibraryQualityOut.model_validate(obj(pages.quality_page(ctx)))
