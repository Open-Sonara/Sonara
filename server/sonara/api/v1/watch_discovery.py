"""Sonara Watch (Phase 37), Radar, generated playlists and the Discovery Inbox (WD). The Inbox is one per-person view
over release discoveries, targets' matches, collaborations, videos, playlist changes, acquisition opportunities,
approvals and monitoring issues; items have stable keys and every action calls the existing service. Reasons are
shown to their owner only."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query

from sonara.api.deps import DB
from sonara.api.watch_common import DEFAULT, Cursor, Limit, Listener, out
from sonara.schemas.watch import WatchGeneratedPlaylistIn, WatchInboxActionIn, WatchInboxBulkIn, WatchSnoozeIn
from sonara.services.watch import generated, inbox, radar

router = APIRouter(prefix="/watch", tags=["watch"])
ItemKey = Annotated[str, Path(min_length=3, max_length=200)]
GeneratedKey = Annotated[str, Path(pattern=r"^[a-z_]{1,40}$")]


@router.get("/radar")
def watch_radar(db: DB, user: Listener) -> dict[str, Any]:
    """Your Release Radar (off until you turn it on in your Watch preferences)."""
    return out(radar.get(db, user))  # type: ignore[no-any-return]


@router.post("/radar/refresh")
def watch_radar_refresh(db: DB, user: Listener) -> dict[str, Any]:
    return out(radar.refresh(db, user))  # type: ignore[no-any-return]


@router.get("/radar/snapshots")
def watch_radar_snapshots(db: DB, user: Listener) -> dict[str, Any]:
    """Weekly Radar snapshots you kept, newest first."""
    return {"items": out(radar.snapshots(db, user))}


@router.get("/playlists/generated")
def watch_generated_playlists(db: DB, user: Listener) -> dict[str, Any]:
    """Playlists Watch can keep for you (New Releases, From Followed Artists …) and whether they're on."""
    return {"items": out(generated.list_generated(db, user))}


@router.put("/playlists/generated/{key}")
def watch_generated_playlist_set(key: GeneratedKey, body: WatchGeneratedPlaylistIn, db: DB,
                                 user: Listener) -> dict[str, Any]:  # fmt: skip
    """Turn a generated playlist on or off (off keeps it as an ordinary smart playlist unless ``keep`` is false)."""
    view = generated.set_enabled(db, user, key, body.enabled, keep=body.keep, refresh_hours=body.refresh_hours,
                                 distinct_recordings=body.distinct_recordings)  # fmt: skip
    return out(view)  # type: ignore[no-any-return]


@router.post("/playlists/generated/{key}/refresh")
def watch_generated_playlist_refresh(key: GeneratedKey, db: DB, user: Listener) -> dict[str, Any]:
    return out(generated.refresh(db, user, key))  # type: ignore[no-any-return]


@router.get("/discoveries")
def watch_discoveries(db: DB, user: Listener, kind: Annotated[list[str] | None, Query(max_length=20)] = None,
                      state: Literal["open", "snoozed", "dismissed", "ignored", "done", "all"] = "open",
                      sort: Literal["chronological", "relevance"] | None = None, since: datetime | None = None,
                      artist_id: uuid.UUID | None = None, release_group_id: uuid.UUID | None = None,
                      q: Annotated[str | None, Query(max_length=200)] = None,
                      limit: Limit = DEFAULT, cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """Your Discovery Inbox (open items by default; your default sort unless ``sort`` is given; ``artist_id``: items
    about one artist, for the artist page; ``release_group_id``: items about one release, for the release page)."""
    filters = inbox.InboxFilters(kinds=kind or [], state=state, sort=sort, artist_id=artist_id,
                                 release_group_id=release_group_id, since=since, q=q)  # fmt: skip
    return out(inbox.items(db, user, filters, limit=limit, cursor=cursor))  # type: ignore[no-any-return]


@router.post("/discoveries/actions")
def watch_discoveries_bulk(body: WatchInboxBulkIn, db: DB, user: Listener) -> dict[str, Any]:
    """One action on up to 100 items: which were done and which failed (and why)."""
    params = dict(body.params)
    if body.snooze_until is not None:
        params["snooze_until"] = body.snooze_until
    return out(inbox.bulk(db, user, body.item_keys, body.action, params))  # type: ignore[no-any-return]


@router.get("/discoveries/{item_key}")
def watch_discovery(item_key: ItemKey, db: DB, user: Listener) -> dict[str, Any]:
    return out(inbox.item(db, user, item_key))  # type: ignore[no-any-return]


@router.post("/discoveries/{item_key}/approve")
def watch_discovery_approve(
    item_key: ItemKey, body: WatchInboxActionIn, db: DB, user: Listener
) -> dict[str, Any]:
    """Approve the item's pending action (acquisition from an authorized source, a proposal …)."""
    return out(inbox.act(db, user, item_key, "approve", body.params))  # type: ignore[no-any-return]


@router.post("/discoveries/{item_key}/dismiss")
def watch_discovery_dismiss(item_key: ItemKey, db: DB, user: Listener) -> dict[str, Any]:
    return out(inbox.decide(db, user, item_key, "dismiss"))  # type: ignore[no-any-return]


@router.post("/discoveries/{item_key}/snooze")
def watch_discovery_snooze(item_key: ItemKey, body: WatchSnoozeIn, db: DB, user: Listener) -> dict[str, Any]:
    return out(inbox.decide(db, user, item_key, "snooze", snooze_until=body.until))  # type: ignore[no-any-return]


@router.post("/discoveries/{item_key}/ignore")
def watch_discovery_ignore(item_key: ItemKey, db: DB, user: Listener) -> dict[str, Any]:
    """Never show this item again (other items about the same artist still show)."""
    return out(inbox.decide(db, user, item_key, "ignore"))  # type: ignore[no-any-return]


@router.post("/discoveries/{item_key}/done")
def watch_discovery_done(item_key: ItemKey, db: DB, user: Listener) -> dict[str, Any]:
    return out(inbox.decide(db, user, item_key, "done"))  # type: ignore[no-any-return]


@router.post("/discoveries/{item_key}/restore")
def watch_discovery_restore(item_key: ItemKey, db: DB, user: Listener) -> dict[str, Any]:
    """Open a dismissed, snoozed, ignored or done item again."""
    return out(inbox.decide(db, user, item_key, "restore"))  # type: ignore[no-any-return]
