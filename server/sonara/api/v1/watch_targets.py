"""Sonara Watch (Phase 37), sources and targets (WS): your monitoring targets (labels, compositions, credit roles,
video channels, announcement feeds, discovery searches, module target types), what they found, and an artist's
activity. Many people watching the same thing share one fetch; each sees only their own targets and matches."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response, status

from sonara.api.deps import DB
from sonara.api.watch_common import DEFAULT, Cursor, Limit, Listener, Member, accepted, out
from sonara.schemas.watch import TargetKindIn, WatchTargetIn, WatchTargetPatch
from sonara.services.watch import collaborations, labels, targets

router = APIRouter(prefix="/watch", tags=["watch"])


@router.get("/target-kinds")
def watch_target_kinds(db: DB, user: Member) -> dict[str, Any]:
    """Every kind of target (and installed module target type): available or why not, your count and the cap."""
    return {"items": out(targets.kinds(db, user))}


@router.get("/labels/search")
def watch_label_search(db: DB, user: Member, q: Annotated[str, Query(min_length=1, max_length=200)],
                       limit: Annotated[int, Query(ge=1, le=25)] = 10) -> dict[str, Any]:  # fmt: skip
    """Labels for a label target's form (one MusicBrainz search)."""
    return {"items": labels.search(db, q, limit=limit)}


@router.get("/targets")
def watch_targets(db: DB, user: Member, kind: TargetKindIn | None = None,
                  state: Literal["active", "paused", "archived"] | None = None,
                  q: Annotated[str | None, Query(max_length=200)] = None, limit: Limit = DEFAULT,
                  cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """Your monitoring targets (archived ones only when asked), newest first."""
    page = targets.list_targets(db, user, kind=kind, state=state, q=q, limit=limit, cursor=cursor)
    return out(page)  # type: ignore[no-any-return]


@router.post("/targets", status_code=status.HTTP_201_CREATED)
def watch_target_create(body: WatchTargetIn, db: DB, user: Member) -> dict[str, Any]:
    return out(targets.create(db, user, body.model_dump()))  # type: ignore[no-any-return]


@router.get("/targets/{target_id}")
def watch_target(target_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    return out(targets.get(db, user, target_id))  # type: ignore[no-any-return]


@router.patch("/targets/{target_id}")
def watch_target_update(target_id: uuid.UUID, body: WatchTargetPatch, db: DB, user: Member) -> dict[str, Any]:
    return out(targets.update(db, user, target_id, body.model_dump(exclude_unset=True)))  # type: ignore[no-any-return]


@router.delete("/targets/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
def watch_target_delete(target_id: uuid.UUID, db: DB, user: Member) -> Response:
    """Archive the target (nothing acquired is removed)."""
    targets.archive(db, user, target_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/targets/{target_id}/pause")
def watch_target_pause(target_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    return out(targets.pause(db, user, target_id))  # type: ignore[no-any-return]


@router.post("/targets/{target_id}/resume")
def watch_target_resume(target_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    return out(targets.resume(db, user, target_id))  # type: ignore[no-any-return]


@router.post("/targets/{target_id}/refresh", status_code=status.HTTP_202_ACCEPTED)
def watch_target_refresh(target_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    """Check the target soon, within the request budget."""
    return accepted(targets.refresh(db, user, target_id))


@router.get("/targets/{target_id}/matches")
def watch_target_matches(target_id: uuid.UUID, db: DB, user: Member, limit: Limit = DEFAULT,
                         cursor: Cursor = None) -> dict[str, Any]:  # fmt: skip
    """What the target found, newest first."""
    return out(targets.matches(db, user, target_id, limit=limit, cursor=cursor))  # type: ignore[no-any-return]


@router.get("/artist-activity")
def watch_artist_activity(db: DB, user: Listener, artist_id: uuid.UUID | None = None,
                          musicbrainz_artist_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """An artist's releases, appearances on other releases (compilations apart) and collaborators, from stored
    data."""
    from sonara.core.errors import ValidationFailed

    if artist_id is None and musicbrainz_artist_id is None:
        raise ValidationFailed({"artist_id": ["give artist_id or musicbrainz_artist_id"]})
    view = collaborations.activity(db, user, artist_id=artist_id, musicbrainz_artist_id=musicbrainz_artist_id)
    return out(view)  # type: ignore[no-any-return]
