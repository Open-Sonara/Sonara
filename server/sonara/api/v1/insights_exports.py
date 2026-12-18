"""Sonara Insights (Phase 43, builder IE): files of a history, an answer, a report, a dashboard, a comparison or a taste
profile, and their download (``services/insights/exports.py``); playlists and collections made of an answer
(``services/insights/playlists.py``).

API keys don't reach these routes. Files are sent as attachments, never shown as a page of this server.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Query, Response
from fastapi.responses import FileResponse

from sonara.api.deps import DB, Limiter
from sonara.api.insights_common import (
    Asking,
    InsightsEditor,
    InsightsUser,
    insights_router,
    limit_exports,
    limit_reports,
    next_time_cursor,
    refuse_demo,
    time_cursor,
)
from sonara.core.errors import QueryTooHeavy
from sonara.schemas.insights_exports import (
    ExportFormatList,
    ExportIn,
    ExportList,
    ExportOut,
    PlaylistIn,
    PlaylistMade,
)
from sonara.services.insights import config, exports, playlists

router = insights_router()


@router.get("/exports")
def insights_exports(
    db: DB, user: InsightsUser, cursor: str | None = None, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> ExportList:
    """Your files, the newest first."""
    rows = exports.listing(db, user, before=time_cursor(cursor), limit=limit)
    kept = config.settings(db)
    return ExportList.model_validate({
        "items": [exports.out(db, row) for row in rows], "next_cursor": next_time_cursor(rows, limit),
        "kept_days": kept.retention.exports, "limit": kept.max_exports,
    })  # fmt: skip


@router.post("/exports", status_code=201)
def insights_export_create(
    body: ExportIn, ctx: Asking, user: InsightsEditor, limiter: Limiter, response: Response
) -> ExportOut:
    """Make a file. A small one is there at once (201, ``ready``); a long history, a dashboard and every PDF are made in a job
    (202, ``queued``). 409 when three of your files are still being made."""
    refuse_demo(user)
    limit_exports(limiter, user)
    row = exports.create(ctx, body.ask(), at_once=True, notify=body.notify, actor_id=user.id)
    if row.status != "ready":
        response.status_code = 202
    return ExportOut.model_validate(exports.out(ctx.db, row))


@router.get("/exports/formats")
def insights_export_formats(db: DB, user: InsightsUser) -> ExportFormatList:
    """File formats that modules add, for an answer (``format`` ``module`` with ``module``)."""
    return ExportFormatList.model_validate({"items": exports.formats(db, user)})


@router.get("/exports/{export_id}")
def insights_export(export_id: uuid.UUID, db: DB, user: InsightsUser) -> ExportOut:
    """One of your files, and how far it is."""
    return ExportOut.model_validate(exports.out(db, exports.get(db, user, export_id)))


@router.get("/exports/{export_id}/file", response_class=FileResponse)
def insights_export_download(export_id: uuid.UUID, db: DB, user: InsightsUser) -> FileResponse:
    """The file itself. 403 when you no longer hold a permission its numbers needed, 409 while it's being made or when what
    your account may see has changed, 404 when it is gone."""
    path, name, media_type = exports.download(db, user, export_id)
    return FileResponse(path, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox",
    })  # fmt: skip


@router.delete("/exports/{export_id}", status_code=204)
def insights_export_delete(export_id: uuid.UUID, db: DB, user: InsightsEditor) -> None:
    """Delete one of your files now. One that is still being made is stopped."""
    exports.delete(db, user, export_id)


# --- playlists --------------------------------------------------------------------------------------------------------------


@router.post("/playlists", status_code=201)
def insights_playlist_create(
    body: PlaylistIn, ctx: Asking, user: InsightsEditor, limiter: Limiter, response: Response
) -> PlaylistMade:
    """Make a playlist or a collection of the recordings behind an answer, of a question ranked by track, or of what a report
    lists. What takes longer is made in a job (202, ``queued``; its result has the same fields). 409 with ``details.reason``
    when there is nothing to put into it."""
    refuse_demo(user)
    limit_reports(limiter, user)
    ask = body.ask()
    if not playlists.waits(ask):
        try:
            return PlaylistMade.model_validate(
                {"status": "ready", "job_id": None, **playlists.create(ctx, ask).out()}
            )
        except QueryTooHeavy:
            pass  # nothing was written yet: a job has more time to count
    job = playlists.later(ctx, ask, actor_id=user.id)
    response.status_code = 202
    return PlaylistMade(status="queued", job_id=job.id, kind=ask.kind)
