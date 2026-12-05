"""Sonara Watch (Phase 37), media and playlists (WM): discovered music videos (by discovery date) with their kind and
policy, and your external playlist subscriptions as Watch sees them (change history, notifications, behaviours).
Watched channels are monitoring targets of kind ``channel`` (``/watch/targets``)."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter

from sonara.api.deps import DB
from sonara.api.watch_common import DEFAULT, Cursor, Importer, Limit, Listener, out
from sonara.schemas.watch import WatchPlaylistPatch, WatchVideoActionIn
from sonara.services.watch import playlists, videos

router = APIRouter(prefix="/watch", tags=["watch"])


@router.get("/videos")
def watch_videos(db: DB, user: Listener, kind: str | None = None, state: str | None = None,
                 artist_id: uuid.UUID | None = None, limit: Limit = DEFAULT,
                 cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """Music videos discovered for what you monitor, newest discovery first."""
    page = videos.list_videos(
        db, user, kind=kind, state=state, artist_id=artist_id, limit=limit, cursor=cursor
    )
    return out(page)  # type: ignore[no-any-return]


@router.post("/videos/{video_id}/action")
def watch_video_action(
    video_id: uuid.UUID, body: WatchVideoActionIn, db: DB, user: Listener
) -> dict[str, Any]:
    """Link a video to a recording, add it to the wishlist, acquire it (with the video permissions) or dismiss it."""
    return out(videos.act(db, user, video_id, body.action, body.params))  # type: ignore[no-any-return]


@router.get("/playlists/external")
def watch_external_playlists(
    db: DB, user: Importer, limit: Limit = DEFAULT, cursor: Cursor = None
) -> dict[str, Any]:
    """Your external playlist subscriptions with their last changes, and ``watched: {count, maximum}`` (the ones Watch
    acts on, against ``watch.max_monitored_playlists_per_user``)."""
    page = out(playlists.list_watched(db, user, limit=limit, cursor=cursor))
    return {**page, "watched": playlists.usage(db, user)}


@router.patch("/playlists/external/{subscription_id}")
def watch_external_playlist_update(subscription_id: uuid.UUID, body: WatchPlaylistPatch, db: DB,
                                   user: Importer) -> dict[str, Any]:  # fmt: skip
    """Notifications, acquisition behaviour and the separate discovery playlist of one subscription."""
    view = playlists.update(db, user, subscription_id, body.model_dump(exclude_unset=True))
    return out(view)  # type: ignore[no-any-return]


@router.get("/playlists/external/{subscription_id}/changes")
def watch_external_playlist_changes(subscription_id: uuid.UUID, db: DB, user: Importer, limit: Limit = 20,
                                    cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """What changed in each sync (added, removed, reordered, newly available, metadata changed, replaced)."""
    return out(playlists.changes(db, user, subscription_id, limit=limit, cursor=cursor))  # type: ignore[no-any-return]
