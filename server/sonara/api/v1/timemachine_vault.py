"""Sonara Time Machine (Phase 41) routes owned by BV (vault): playlist time travel (``/timemachine/playlists``), the
historical library (``/timemachine/library``: recovery points with ``vault.use``, or the approximation from when files
were added) and historical Rewind (``/timemachine/rewind``: generate, save, list saved).

Playlist versions and recovery points are Sonara Vault's: those routes also need ``vault.use``, refuse demo guests
(as ``/vault`` does) and are closed to API keys. Restoring stays Vault's (``/vault/revisions``, ``/vault/recycle-bin``,
``/vault/restores``): nothing here restores or changes the original.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import Depends, Query, Response
from fastapi.responses import JSONResponse

from sonara.api.deps import DB, no_demo, require
from sonara.api.timemachine_common import (
    DEFAULT,
    Cursor,
    Limit,
    TMUser,
    accepted,
    obj,
    period,
    scope,
    timemachine_router,
    visible_job,
)
from sonara.models import TimeMachineJob
from sonara.schemas.timemachine_vault import (
    PlaylistVersionSaveIn,
    PointPlaylistIn,
    RewindGenerateIn,
    RewindSaveIn,
)
from sonara.services.timemachine import library, playlists, preferences, rewind

router = timemachine_router()

VAULT = [Depends(require("vault.use")), Depends(no_demo("vault"))]
CREATE = [*VAULT, Depends(require("playlists.create"))]
Offset = Annotated[int, Query(ge=0, le=100_000)]
Search = Annotated[str | None, Query(max_length=200)]
Kind = Literal["tracks", "albums", "artists", "playlists"]


def _accepted(job: TimeMachineJob) -> JSONResponse:
    return JSONResponse(status_code=202, content=obj(accepted(job)))


# --- playlist time travel -------------------------------------------------------------------------------------------


@router.get("/playlists", dependencies=VAULT)
def playlists_list(
    db: DB, user: TMUser, q: Search = None, limit: Limit = DEFAULT, offset: Offset = 0
) -> dict[str, Any]:
    return obj(playlists.list_playlists(db, user, q=q, limit=limit, offset=offset))


@router.get("/playlists/{playlist_id}/versions", dependencies=VAULT)
def playlist_versions(playlist_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    return obj(playlists.versions(db, user, playlist_id))


@router.get("/playlists/{playlist_id}/versions/{revision_id}/items", dependencies=VAULT)
def playlist_version_items(playlist_id: uuid.UUID, revision_id: uuid.UUID, db: DB, user: TMUser,
                           limit: Limit = 200, offset: Offset = 0) -> dict[str, Any]:  # fmt: skip
    return obj(playlists.version_items(db, user, playlist_id, revision_id, limit=limit, offset=offset))


@router.get("/playlists/{playlist_id}/at", dependencies=VAULT)
def playlist_at(
    playlist_id: uuid.UUID,
    db: DB,
    user: TMUser,
    day: Annotated[date | None, Query(alias="date")] = None,
    at: datetime | None = None,
    limit: Limit = 200,
    offset: Offset = 0,
) -> dict[str, Any]:
    return obj(playlists.at(db, user, playlist_id, day=day, instant=at, limit=limit, offset=offset))


@router.get("/playlists/{playlist_id}/removed", dependencies=VAULT)
def playlist_removed(playlist_id: uuid.UUID, db: DB, user: TMUser, limit: Limit = 200,
                     offset: Offset = 0) -> dict[str, Any]:  # fmt: skip
    return obj(playlists.removed(db, user, playlist_id, limit=limit, offset=offset))


@router.post("/playlists/{playlist_id}/versions/{revision_id}/save", status_code=201, dependencies=CREATE)
def playlist_version_save(playlist_id: uuid.UUID, revision_id: uuid.UUID, body: PlaylistVersionSaveIn, db: DB,
                          user: TMUser) -> dict[str, Any]:  # fmt: skip
    return obj(playlists.save_version(db, user, playlist_id, revision_id, name=body.name))


# --- historical library ---------------------------------------------------------------------------------------------


@router.get("/library/around")
def library_around(db: DB, user: TMUser, day: Annotated[date, Query(alias="date")], limit: Limit = DEFAULT,
                   cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    return obj(library.around(db, user, preferences.zone_name(db, user), day, limit=limit, cursor=cursor))


@router.get("/library/points", dependencies=VAULT)
def library_points(db: DB, user: TMUser, limit: Limit = DEFAULT, cursor: Cursor = None) -> dict[str, Any]:
    return obj(library.list_points(db, user, limit=limit, cursor=cursor))


@router.post("/library/points/{point_id}/open", dependencies=VAULT)
def library_point_open(point_id: uuid.UUID, db: DB, user: TMUser, response: Response) -> dict[str, Any]:
    answer = library.open_point(db, user, point_id)
    if answer["state"] != "ready":
        response.status_code = 202
    return obj(answer)


@router.get("/library/points/{point_id}/contents", dependencies=VAULT)
def library_point_contents(
    point_id: uuid.UUID,
    db: DB,
    user: TMUser,
    kind: Kind | None = None,
    q: Search = None,
    album_id: Annotated[str | None, Query(max_length=64)] = None,
    artist_id: Annotated[str | None, Query(max_length=64)] = None,
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    return obj(library.contents(db, user, point_id, kind=kind, q=q, album_id=album_id, artist_id=artist_id,
                                cursor=cursor, limit=limit))  # fmt: skip


@router.get("/library/points/{point_id}/contents/{kind}/{entity_id}", dependencies=VAULT)
def library_point_detail(
    point_id: uuid.UUID, kind: Kind, entity_id: str, db: DB, user: TMUser
) -> dict[str, Any]:
    return obj(library.detail(db, user, point_id, kind, entity_id[:64]))


@router.post("/library/points/{point_id}/playlist", status_code=201, dependencies=CREATE)
def library_point_playlist(
    point_id: uuid.UUID, body: PointPlaylistIn, db: DB, user: TMUser
) -> dict[str, Any]:
    return obj(library.create_playlist(db, user, point_id, source=body.source, ids=body.ids,
                                       entity_id=body.entity_id, name=body.name))  # fmt: skip


# --- historical Rewind ----------------------------------------------------------------------------------------------


@router.post("/rewind/generate", response_model=None)
def rewind_generate(body: RewindGenerateIn, db: DB, user: TMUser) -> dict[str, Any] | JSONResponse:
    found = rewind.generate(db, user, period(db, scope(db, user), body.period))
    if isinstance(found, TimeMachineJob):
        return _accepted(found)
    return obj(found)


@router.post("/rewind/save", status_code=201, response_model=None)
def rewind_save(body: RewindSaveIn, db: DB, user: TMUser) -> dict[str, Any] | JSONResponse:
    chosen = period(db, scope(db, user), body.period)
    from_job = visible_job(db, user, body.job_id) if body.job_id is not None else None
    found = rewind.save_or_job(db, user, chosen, body.label, replace_id=body.replace_id,
                               confirm_replace=body.confirm_replace, from_job=from_job)  # fmt: skip
    if isinstance(found, TimeMachineJob):
        return _accepted(found)
    return obj(rewind.get(db, user, found.id))


@router.get("/rewind")
def rewind_list(db: DB, user: TMUser, limit: Limit = DEFAULT, offset: Offset = 0) -> dict[str, Any]:
    return obj(rewind.list_saved(db, user, limit=limit, offset=offset))


@router.get("/rewind/{report_id}")
def rewind_get(report_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    return obj(rewind.get(db, user, report_id))


@router.delete("/rewind/{report_id}", status_code=204)
def rewind_delete(report_id: uuid.UUID, db: DB, user: TMUser) -> Response:
    rewind.delete(db, user, report_id)
    return Response(status_code=204)
