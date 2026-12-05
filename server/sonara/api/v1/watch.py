"""Sonara Watch (Phase 37), the center (WX): the overview, the activity feed, the Monitored artists and Monitored
releases lists, and a person's Watch preferences. Every area has its own router (``watch_engine``,
``watch_releases``, ``watch_targets``, ``watch_media``, ``watch_calendar``, ``watch_discovery``); profile copies stay
on ``/collection-profiles`` and the calendar feed on ``/public``. Routes answer ``not_supported`` (501) while their
part isn't built."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query

from sonara.api.deps import DB
from sonara.api.watch_common import DEFAULT, Cursor, Limit, Listener, Member, out
from sonara.schemas.watch import WatchPreferencesIn
from sonara.services.watch import activity, monitored, overview, preferences

router = APIRouter(prefix="/watch", tags=["watch"])
Search = Annotated[str | None, Query(max_length=200)]


@router.get("/overview")
def watch_overview(db: DB, user: Listener) -> dict[str, Any]:
    """Your Watch overview: the available metrics, the ones not available on this server, the built pages."""
    return out(overview.summary(db, user))  # type: ignore[no-any-return]


@router.get("/activity")
def watch_activity(db: DB, user: Listener, kind: Annotated[list[str] | None, Query(max_length=30)] = None,
                   artist_id: uuid.UUID | None = None, release_group_id: uuid.UUID | None = None,
                   since: datetime | None = None, until: datetime | None = None, limit: Limit = DEFAULT,
                   cursor: Cursor = None, musicbrainz_artist_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Your Watch activity: your own history and catalog changes about what you follow or monitor, newest first."""
    filters = activity.ActivityFilters(kinds=kind or [], artist_id=artist_id, release_group_id=release_group_id,
                                       since=since, until=until, musicbrainz_artist_id=musicbrainz_artist_id)  # fmt: skip
    return out(activity.feed(db, user, filters, limit=limit, cursor=cursor))  # type: ignore[no-any-return]


@router.get("/monitoring/artists")
def watch_monitored_artists(db: DB, user: Listener,
                            filter: Literal["all", "followed", "monitored", "paused"] = "all", q: Search = None,
                            limit: Limit = DEFAULT, cursor: Cursor = None, artist_id: uuid.UUID | None = None,
                            musicbrainz_artist_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Artists you follow or monitor (by name; or one artist), each with its effective monitoring policy and where
    each value comes from, its latest and upcoming release and its last successful catalog check; ``catalog`` says
    whether this server checks catalogs at all."""
    page = monitored.monitored_artists(db, user, filter=filter, q=q, limit=limit, cursor=cursor, artist_id=artist_id,
                                       musicbrainz_artist_id=musicbrainz_artist_id)  # fmt: skip
    return {**out(page), "catalog": overview.catalog_state(db)}


@router.get("/monitoring/releases")
def watch_monitored_releases(db: DB, user: Member, filter: Literal["all", "active", "paused"] = "all",
                             q: Search = None, limit: Limit = DEFAULT, cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """Releases you monitor (by name), each with its lifecycle and date, effective policy and last catalog check;
    ``catalog`` says whether this server checks catalogs at all."""
    page = monitored.monitored_releases(db, user, filter=filter, q=q, limit=limit, cursor=cursor)
    return {**out(page), "catalog": overview.catalog_state(db)}


@router.get("/preferences")
def watch_preferences(db: DB, user: Listener) -> dict[str, Any]:
    """Your Watch preferences (defaults when you haven't chosen)."""
    return preferences.get(db, user).model_dump(mode="json")


@router.put("/preferences")
def watch_preferences_update(body: WatchPreferencesIn, db: DB, user: Listener) -> dict[str, Any]:
    """Change some of your Watch preferences (fields left out keep their value)."""
    return preferences.update(db, user, body.model_dump(exclude_unset=True)).model_dump(mode="json")
