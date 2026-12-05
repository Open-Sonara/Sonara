"""Sonara Watch (Phase 37), release intelligence (WR): release groups of the shared catalog with their lifecycle,
date (with precision and confidence), date history, changes and regional availability. Restrictions apply;
per-person fields are yours only."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query

from sonara.api.deps import DB
from sonara.api.watch_common import DEFAULT, Cursor, Limit, Listener, out
from sonara.services.watch import availability, changes, releases

router = APIRouter(prefix="/watch", tags=["watch"])
Many = Annotated[list[str] | None, Query(max_length=20)]


@router.get("/releases")
def watch_releases(db: DB, user: Listener, lifecycle: Many = None, upcoming: bool | None = None,
                   confirmed: bool | None = None, primary_type: Many = None, secondary_type: Many = None,
                   followed: bool | None = None, monitored: bool | None = None, owned: bool | None = None,
                   missing: bool | None = None, artist_id: uuid.UUID | None = None,
                   musicbrainz_artist_id: uuid.UUID | None = None, album_id: uuid.UUID | None = None,
                   label: Annotated[str | None, Query(max_length=200)] = None,
                   genre: Annotated[str | None, Query(max_length=64)] = None, date_from: date | None = None,
                   date_to: date | None = None, q: Annotated[str | None, Query(max_length=200)] = None,
                   sort: Literal["date", "-date", "title", "changed"] = "-date", limit: Limit = DEFAULT,
                   cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """Release groups you may see, filtered (lifecycle, confirmed or provisional, type, followed, monitored,
    owned, missing, artist, album, label, genre, dates, text)."""
    filters = releases.ReleaseFilters(
        lifecycle=lifecycle or [], upcoming=upcoming, confirmed=confirmed, primary_type=primary_type or [],
        secondary_types=secondary_type or [], followed=followed, monitored=monitored, owned=owned, missing=missing,
        artist_id=artist_id, musicbrainz_artist_id=musicbrainz_artist_id, album_id=album_id, label=label,
        genre=genre, date_from=date_from, date_to=date_to, q=q, sort=sort,
    )  # fmt: skip
    return out(releases.list_releases(db, user, filters, limit=limit, cursor=cursor))  # type: ignore[no-any-return]


@router.get("/releases/{release_group_id}")
def watch_release(release_group_id: uuid.UUID, db: DB, user: Listener) -> dict[str, Any]:
    """One release group: lifecycle, date, editions, sources, history, tracks and where you stand with it."""
    return out(releases.detail(db, user, release_group_id))  # type: ignore[no-any-return]


@router.get("/releases/{release_group_id}/history")
def watch_release_history(release_group_id: uuid.UUID, db: DB, user: Listener,
                          limit: Limit = DEFAULT) -> dict[str, Any]:  # fmt: skip
    """The release's date history (oldest first) and its catalog changes (newest first)."""
    return {"dates": out(changes.date_history(db, user, release_group_id)),
            "changes": out(changes.for_release(db, user, release_group_id, limit=limit))}  # fmt: skip


@router.get("/releases/{release_group_id}/availability")
def watch_release_availability(release_group_id: uuid.UUID, db: DB, user: Listener) -> dict[str, Any]:
    """Where the release is available, by region (your regions first; unknown regions aren't listed)."""
    return {"items": out(availability.for_release(db, user, release_group_id))}
