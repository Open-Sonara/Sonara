"""Sonara Watch (Phase 37), the engine (WE): following and monitoring artists by catalog identity (follow and
monitor are independent), monitored releases (owned or not), pausing, refreshes, provider status and usage, and
automatic enrollment previews. The existing routes keep working: ``/me/following`` (Discover),
``/artists/{id}/monitor*``, ``/albums/{id}/monitor*``, ``/me/monitored-*``."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response, status

from sonara.api.deps import DB
from sonara.api.watch_common import DEFAULT, Cursor, Limit, Listener, Manager, Member, accepted, out
from sonara.schemas.watch import WatchFollowIn, WatchFollowPatch, WatchReleaseMonitorIn
from sonara.services.watch import monitors, providers, usage

router = APIRouter(prefix="/watch", tags=["watch"])


@router.get("/artists")
def watch_artists(db: DB, user: Listener, followed: bool | None = None, monitored: bool | None = None,
                  paused: bool | None = None, q: Annotated[str | None, Query(max_length=200)] = None,
                  limit: Limit = DEFAULT, cursor: Cursor = None, artist_id: uuid.UUID | None = None,
                  musicbrainz_artist_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Artists you follow or monitor (by name), with their monitoring state (``artist_id`` /
    ``musicbrainz_artist_id``: one artist's row)."""
    page = monitors.list_follows(db, user, followed=followed, monitored=monitored, paused=paused, q=q, limit=limit,
                                 cursor=cursor, artist_id=artist_id,
                                 musicbrainz_artist_id=musicbrainz_artist_id)  # fmt: skip
    return out(page)  # type: ignore[no-any-return]


@router.post("/artists", status_code=status.HTTP_201_CREATED)
def watch_artist_add(body: WatchFollowIn, db: DB, user: Listener) -> dict[str, Any]:
    """Follow an artist (in the library or not), and optionally monitor it (monitoring needs collections.use)."""
    identity = monitors.ArtistIdentity(artist_id=body.artist_id, musicbrainz_artist_id=body.musicbrainz_artist_id,
                                       provider=body.provider, external_id=body.external_id, name=body.name)  # fmt: skip
    settings = body.monitor.model_dump(exclude_none=True) if body.monitor is not None else None
    if body.follow:
        view = monitors.follow(db, user, identity, monitor=settings is not None, settings=settings)
    else:
        view = monitors.monitor(db, user, identity, settings or {})
    return out(view)  # type: ignore[no-any-return]


@router.get("/artists/{follow_id}")
def watch_artist(follow_id: uuid.UUID, db: DB, user: Listener) -> dict[str, Any]:
    return out(monitors.get_follow(db, user, follow_id))  # type: ignore[no-any-return]


@router.patch("/artists/{follow_id}")
def watch_artist_update(
    follow_id: uuid.UUID, body: WatchFollowPatch, db: DB, user: Listener
) -> dict[str, Any]:
    """Change following, notifications or monitoring (``monitoring.mode`` ``disabled`` stops monitoring; the follow
    stays)."""
    changes = body.model_dump(exclude_unset=True)
    if body.monitoring is not None:
        changes["monitoring"] = body.monitoring.model_dump(exclude_unset=True)
    return out(monitors.update(db, user, follow_id, changes))  # type: ignore[no-any-return]


@router.delete("/artists/{follow_id}", status_code=status.HTTP_204_NO_CONTENT)
def watch_artist_remove(follow_id: uuid.UUID, db: DB, user: Listener) -> Response:
    """Stop following and monitoring (nothing acquired is removed)."""
    monitors.remove(db, user, follow_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/artists/{follow_id}/pause")
def watch_artist_pause(follow_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """Pause monitoring (nothing is checked or notified; nothing is removed)."""
    return out(monitors.pause(db, user, follow_id))  # type: ignore[no-any-return]


@router.post("/artists/{follow_id}/resume")
def watch_artist_resume(follow_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    return out(monitors.resume(db, user, follow_id))  # type: ignore[no-any-return]


@router.post("/artists/{follow_id}/refresh", status_code=status.HTTP_202_ACCEPTED)
def watch_artist_refresh(follow_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """Refresh this artist's catalog soon, within the request budget."""
    return accepted(monitors.refresh(db, user, follow_id))


@router.post("/releases/{release_group_id}/monitor", status_code=status.HTTP_201_CREATED)
def watch_release_monitor(release_group_id: uuid.UUID, body: WatchReleaseMonitorIn, db: DB,
                          user: Member) -> dict[str, Any]:  # fmt: skip
    """Monitor a release group, owned or not (a ``release_group`` collection)."""
    from sonara.api.v1.collections import collection_out

    collection = monitors.monitor_release(db, user, release_group_id, body.model_dump(exclude_unset=True))
    return collection_out(db, collection, "owner").model_dump(mode="json")


@router.get("/releases/{release_group_id}/monitoring")
def watch_release_monitoring(release_group_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """Whether you monitor this release group on its own, whether an artist you monitor covers it, and its checks."""
    return out(monitors.release_monitoring(db, user, release_group_id))  # type: ignore[no-any-return]


@router.delete("/releases/{release_group_id}/monitor", status_code=status.HTTP_204_NO_CONTENT)
def watch_release_unmonitor(release_group_id: uuid.UUID, db: DB, user: Member) -> Response:
    monitors.unmonitor_release(db, user, release_group_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/releases/{release_group_id}/pause")
def watch_release_pause(release_group_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    from sonara.api.v1.collections import collection_out

    return collection_out(db, monitors.pause_release(db, user, release_group_id), "owner").model_dump(
        mode="json"
    )


@router.post("/releases/{release_group_id}/resume")
def watch_release_resume(release_group_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    from sonara.api.v1.collections import collection_out

    return collection_out(db, monitors.resume_release(db, user, release_group_id), "owner").model_dump(
        mode="json"
    )


@router.post("/releases/{release_group_id}/refresh", status_code=status.HTTP_202_ACCEPTED)
def watch_release_refresh(release_group_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    return accepted(monitors.refresh_release(db, user, release_group_id))


@router.get("/providers")
def watch_providers(db: DB, user: Member) -> dict[str, Any]:
    """Catalog providers: capabilities, what each can't do, health, today's use and blocks."""
    return {"items": out(providers.status(db))}


@router.get("/provider-usage")
def watch_provider_usage(
    db: DB, user: Manager, days: Annotated[int, Query(ge=1, le=90)] = 7
) -> dict[str, Any]:
    """Monitoring requests per provider and day (server-wide)."""
    return {"items": out(usage.summary(db, days=days))}


@router.get("/enrollment/candidates")
def watch_enrollment_candidates(db: DB, user: Member, limit: Limit = DEFAULT) -> dict[str, Any]:
    """Preview of automatic enrollment for you: who would be enrolled or proposed, and why (nothing changes)."""
    return {"items": out(monitors.enrollment_candidates(db, user, limit=limit))}
