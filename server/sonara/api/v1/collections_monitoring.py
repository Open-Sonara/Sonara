"""Sonara Collections (Phase 35), monitoring (B2): artist and release monitoring, discography refreshes, upcoming
releases and personal Collections preferences. Following an artist (``/me/following``) stays as it is; monitoring is
a mode on the same follow."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Response, status

from sonara.api.deps import DB, require
from sonara.core.pagination import MAX_LIMIT
from sonara.models import User
from sonara.schemas.collections import MonitorIn, MonitorPatch, ReleaseMonitorIn
from sonara.services.collections import monitoring, refresh

router = APIRouter(tags=["collections"])
Member = Annotated[User, Depends(require("collections.use"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


@router.get("/artists/{artist_id}/monitoring")
def artist_monitoring(artist_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """Your monitoring of an artist: effective settings and where each comes from."""
    return monitoring.artist_monitoring(db, user, artist_id)


@router.post("/artists/{artist_id}/monitor")
def artist_monitor(artist_id: uuid.UUID, body: MonitorIn, db: DB, user: Member) -> dict[str, Any]:
    return monitoring.monitor_artist(db, user, artist_id, body.model_dump(exclude_none=True))


@router.patch("/artists/{artist_id}/monitoring")
def artist_monitoring_update(
    artist_id: uuid.UUID, body: MonitorPatch, db: DB, user: Member
) -> dict[str, Any]:
    return monitoring.update_artist(db, user, artist_id, body.model_dump(exclude_unset=True))


@router.delete("/artists/{artist_id}/monitor", status_code=status.HTTP_204_NO_CONTENT)
def artist_unmonitor(artist_id: uuid.UUID, db: DB, user: Member) -> Response:
    """Stop monitoring (the follow stays; nothing acquired is removed)."""
    monitoring.unmonitor_artist(db, user, artist_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/artists/{artist_id}/refresh-discography", status_code=status.HTTP_202_ACCEPTED)
def artist_refresh_discography(artist_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """Refresh the artist's catalog soon, within the catalog request budget."""
    found = refresh.refresh_artist(db, user, artist_id)
    if isinstance(found, dict):
        return found
    from sonara.api.v1.collections import job_out

    return {"job": job_out(found).model_dump(mode="json")}


@router.get("/albums/{album_id}/monitoring")
def album_monitoring(album_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """Whether you monitor the album's release, and its effective settings."""
    return monitoring.release_monitoring(db, user, album_id)


@router.post("/albums/{album_id}/monitor", status_code=status.HTTP_201_CREATED)
def album_monitor(album_id: uuid.UUID, body: ReleaseMonitorIn, db: DB, user: Member) -> dict[str, Any]:
    """Monitor the album's release group (a ``release_group`` collection with a preferred edition)."""
    from sonara.api.v1.collections import collection_out

    collection = monitoring.monitor_release(db, user, album_id, body.model_dump(exclude_unset=True))
    return collection_out(db, collection, "owner").model_dump(mode="json")


@router.delete("/albums/{album_id}/monitor", status_code=status.HTTP_204_NO_CONTENT)
def album_unmonitor(album_id: uuid.UUID, db: DB, user: Member) -> Response:
    monitoring.unmonitor_release(db, user, album_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me/monitored-artists")
def monitored_artists(db: DB, user: Member, limit: Limit = 50, cursor: str | None = None) -> dict[str, Any]:
    items, nxt = monitoring.monitored_artists(db, user, limit=limit, cursor=cursor)
    return {"items": items, "next_cursor": nxt}


@router.get("/me/monitored-releases")
def monitored_releases(db: DB, user: Member, limit: Limit = 50, cursor: str | None = None) -> dict[str, Any]:
    items, nxt = monitoring.monitored_releases(db, user, limit=limit, cursor=cursor)
    return {"items": items, "next_cursor": nxt}


@router.get("/releases/upcoming")
def upcoming_releases(db: DB, user: Member, limit: Limit = 50, cursor: str | None = None) -> dict[str, Any]:
    """Announced releases of artists you monitor (not available recordings)."""
    items, nxt = monitoring.upcoming(db, user, limit=limit, cursor=cursor)
    return {"items": items, "next_cursor": nxt}


@router.get("/me/collection-preferences")
def collection_preferences(db: DB, user: Member) -> dict[str, Any]:
    return monitoring.preferences(db, user)


@router.put("/me/collection-preferences")
def collection_preferences_put(
    db: DB, user: Member, body: Annotated[dict[str, Any], Body()]
) -> dict[str, Any]:
    return monitoring.set_preferences(db, user, body)
