"""Sonara Time Machine (Phase 41) routes owned by BR (rediscovery): Forgotten Favorites
(``/timemachine/forgotten-favorites``: list, dismiss, restore, exclude, recompute), milestones and first known
listens (``/timemachine/milestones``, ``/timemachine/first-listens``), missing recordings
(``/timemachine/missing-recordings``: list, ignore, wishlist) and artists (``/timemachine/artists``,
``/timemachine/artists/{id}/journey``, ``/timemachine/artists/{id}/has-history``).

``library.stream`` and one's own data only (``TMUser``). API keys with ``statistics:read`` may read; the routes that
change something need a signed-in session (``services/api_keys.py``). Recording keys in paths are ``t:``/``x:``/``s:``
keys (``keys.parse``); anything else answers 404.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import Path, Query

from sonara.api import timemachine_common as tc
from sonara.api.deps import DB, Auth
from sonara.api.timemachine_common import (
    DEFAULT,
    Limit,
    PeriodSpec,
    TMUser,
    accepted,
    obj,
    scope,
    timemachine_router,
)
from sonara.core.errors import ValidationFailed
from sonara.schemas.timemachine import TimeMachineJobAccepted
from sonara.services import audit
from sonara.services.timemachine import artists, forgotten, milestones, missing, registry

router = timemachine_router()

RecordingKey = Annotated[str, Path(min_length=3, max_length=80, description="A recording key (t:, x: or s:)")]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]
OptionalPeriod = Annotated[str | None, Query(min_length=1, max_length=400, description="A period spec")]


# --- forgotten favorites --------------------------------------------------------------------------------------------


@router.get("/forgotten-favorites")
def timemachine_forgotten(
    db: DB,
    user: TMUser,
    auth: Auth,
    period: OptionalPeriod = None,
    state: Literal["active", "candidate", "surfaced", "rediscovered", "dismissed"] = "active",
    uncertain: bool | None = None,
    limit: Limit = DEFAULT,
    offset: Offset = 0,
) -> dict[str, Any]:
    """Your forgotten favorites, best first, with their evidence and state (``active``: candidates and those already
    shown; ``period``: their peak overlaps it). Showing them marks candidates ``surfaced`` (not for API keys)."""
    sc = scope(db, user)
    p = tc.period(db, sc, period) if period else None
    return obj(forgotten.list_page(db, user, sc, period=p, state=state, uncertain=uncertain, limit=limit,
                                   offset=offset, mark_surfaced=auth.api_key is None))  # fmt: skip


@router.post("/forgotten-favorites/recompute", status_code=202)
def timemachine_forgotten_recompute(db: DB, user: TMUser) -> TimeMachineJobAccepted:
    """Recompute your forgotten favorites now (a ``forgotten`` job; the active one when it's already queued)."""
    job = forgotten.recompute(db, user)
    if job is None:
        tc.refuse_off(db, user)
    return accepted(job)


@router.post("/forgotten-favorites/{key}/dismiss")
def timemachine_forgotten_dismiss(key: RecordingKey, db: DB, user: TMUser) -> dict[str, Any]:
    """Don't suggest this recording again (until you restore it)."""
    return obj(forgotten.out(forgotten.dismiss(db, user, key)))


@router.post("/forgotten-favorites/{key}/restore")
def timemachine_forgotten_restore(key: RecordingKey, db: DB, user: TMUser) -> dict[str, Any]:
    """Undo a dismissal."""
    return obj(forgotten.out(forgotten.restore(db, user, key)))


@router.post("/forgotten-favorites/{key}/exclude")
def timemachine_forgotten_exclude(key: RecordingKey, db: DB, user: TMUser) -> dict[str, Any]:
    """Keep this recording out of Time Machine altogether (an exclusion: its plays leave every Time Machine
    answer until you remove it)."""
    row = forgotten.exclude(db, user, key)
    audit.record(db, "timemachine.exclusion.create", actor=user, target_type="timemachine_exclusion",
                 target_id=row.id, details={"kind": row.kind, "reason": row.reason})  # fmt: skip
    return obj({"recording_key": key, "excluded": True, "exclusion_id": row.id})


# --- milestones and first known listens -----------------------------------------------------------------------------


@router.get("/milestones")
def timemachine_milestones(
    db: DB,
    user: TMUser,
    period: OptionalPeriod = None,
    kind: str | None = Query(default=None, max_length=400, description="Comma list of milestone kinds"),
    limit: Limit = DEFAULT,
    offset: Offset = 0,
) -> dict[str, Any]:
    """Your milestones, oldest first: first known listens, play counts, your busiest day and longest session."""
    kinds = [k.strip() for k in kind.split(",") if k.strip()] if kind else None
    unknown = sorted(set(kinds or ()) - set(registry.MILESTONE_KINDS))
    if unknown:
        raise ValidationFailed({"kind": [f"unknown milestone kinds: {', '.join(unknown)}"]})
    sc = scope(db, user)
    p = tc.period(db, sc, period) if period else None
    return obj(milestones.list_page(db, user, sc, period=p, kinds=kinds, limit=limit, offset=offset))


@router.get("/first-listens")
def timemachine_first_listens(
    db: DB,
    user: TMUser,
    period: PeriodSpec,
    kind: Literal["tracks", "albums", "artists"] = "tracks",
    limit: Limit = DEFAULT,
    offset: Offset = 0,
) -> dict[str, Any]:
    """The recordings, albums or artists you first listened to in a period, as far as Sonara knows (played in it,
    never before it), in order of their first known listen."""
    sc = scope(db, user)
    return obj(milestones.first_listens(db, user, sc, tc.period(db, sc, period), kind=kind, limit=limit,
                                        offset=offset))  # fmt: skip


# --- missing recordings ---------------------------------------------------------------------------------------------


@router.get("/missing-recordings")
def timemachine_missing(
    db: DB,
    user: TMUser,
    auth: Auth,
    period: OptionalPeriod = None,
    reason: Literal["deleted", "file_missing", "storage_unavailable", "not_imported", "unmatched_reference",
                    "version_missing"] | None = None,
    limit: Limit = DEFAULT,
    offset: Offset = 0,
) -> dict[str, Any]:  # fmt: skip
    """Recordings you played that can't be played now (in a period, or in all your history), most played first,
    with the reason and what you can do about each."""
    sc = scope(db, user)
    p = tc.period(db, sc, period) if period else None
    return obj(missing.list_missing(db, user, period=p, limit=limit, offset=offset, reason=reason,
                                    api_key=auth.api_key is not None))  # fmt: skip


@router.post("/missing-recordings/{key}/ignore")
def timemachine_missing_ignore(key: RecordingKey, db: DB, user: TMUser) -> dict[str, Any]:
    """Leave this recording out of your missing recordings (its plays still count everywhere else)."""
    row = missing.ignore(db, user, key)
    audit.record(db, "timemachine.exclusion.create", actor=user, target_type="timemachine_exclusion",
                 target_id=row.id, details={"kind": row.kind, "reason": row.reason})  # fmt: skip
    return obj({"recording_key": key, "ignored": True, "exclusion_id": row.id})


@router.post("/missing-recordings/{key}/wishlist", status_code=201)
def timemachine_missing_wishlist(key: RecordingKey, db: DB, user: TMUser) -> dict[str, Any]:
    """Add this recording to your wishlist (nothing is searched for or acquired: do that from the wishlist)."""
    item = missing.add_to_wishlist(db, user, key)
    return obj({"recording_key": key, "wishlist": {"id": item.id, "title": item.title, "artists": item.artists,
                                                   "album": item.album, "status": item.status,
                                                   "origin": item.origin}})  # fmt: skip


# --- artists --------------------------------------------------------------------------------------------------------


@router.get("/artists")
def timemachine_artists(db: DB, user: TMUser, period: OptionalPeriod = None, limit: Limit = DEFAULT,
                        offset: Offset = 0) -> dict[str, Any]:  # fmt: skip
    """Your most played artists in a period (or in all your history)."""
    sc = scope(db, user)
    p = tc.period(db, sc, period) if period else None
    return obj(artists.top_artists(db, user, sc, p, limit=limit, offset=offset))


@router.get("/artists/{artist_id}/journey")
def timemachine_artist_journey(artist_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    """Your history with one artist: first known listen, plays per month, top recordings and albums, peak quarter,
    forgotten favorites, releases since your last listen, and release vs discovery order."""
    return obj(artists.journey(db, user, artist_id))


@router.get("/artists/{artist_id}/has-history")
def timemachine_artist_has_history(artist_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    """Whether you have played the artist (a journey to show), without building the journey: the artist page's
    "Your history" link."""
    return obj(artists.has_history(db, user, artist_id))
