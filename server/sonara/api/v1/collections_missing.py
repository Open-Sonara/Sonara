"""Sonara Collections (Phase 35), acquisition (B3): the missing recordings manager
(``/api/v1/library/missing-recordings``), next to ``/library/missing-originals``. Cursor pagination with a separate
counts call, and the acquisition history. Each action checks its own permission in the service (``acquire``:
``acquisition.request``, otherwise a wishlist entry; ``approve``: ``acquisition.approve`` for downloads awaiting
approval; deciding for everyone who wants a recording: a manager, or someone who can edit every collection that
wants it)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query

from sonara.api.deps import DB, require
from sonara.core.pagination import MAX_LIMIT
from sonara.models import User
from sonara.schemas.collections import MissingActionIn, MissingPatch
from sonara.services.collections import missing

router = APIRouter(prefix="/library/missing-recordings", tags=["collections"])
Member = Annotated[User, Depends(require("collections.use"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Action = Literal["search", "acquire", "approve", "reject", "ignore", "restore", "wishlist"]


@router.get("")
def missing_list(db: DB, user: Member, status: str | None = "open", collection_id: uuid.UUID | None = None,
                 q: str | None = Query(default=None, max_length=200),
                 sort: Literal["priority", "discovered", "title"] = "priority", limit: Limit = 50,
                 cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    items, nxt = missing.page(db, user, status=status, collection_id=collection_id, q=q, sort=sort, limit=limit,
                              cursor=cursor)  # fmt: skip
    return {"items": items, "next_cursor": nxt}


@router.get("/counts")
def missing_counts(db: DB, user: Member, collection_id: uuid.UUID | None = None) -> dict[str, int]:
    return missing.counts(db, user, collection_id=collection_id)


@router.get("/history")
def missing_history(db: DB, user: Member, collection_id: uuid.UUID | None = None, limit: Limit = 50,
                    cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Acquisitions for collections you can see: requested, acquired (verified), failed, duplicates avoided."""
    items, nxt = missing.history_page(db, user, collection_id=collection_id, limit=limit, cursor=cursor)
    return {"items": items, "next_cursor": nxt}


@router.post("/actions")
def missing_bulk(body: MissingActionIn, db: DB, user: Member) -> dict[str, Any]:
    return missing.bulk(db, user, body.ids, body.action)


@router.get("/{missing_id}")
def missing_get(missing_id: uuid.UUID, db: DB, user: Member) -> dict[str, Any]:
    return missing.get(db, user, missing_id)


@router.patch("/{missing_id}")
def missing_patch(missing_id: uuid.UUID, body: MissingPatch, db: DB, user: Member) -> dict[str, Any]:
    """A manual priority override (``collections.use`` on a collection that wants it)."""
    return missing.set_priority(db, user, missing_id, body.priority_override)


@router.post("/{missing_id}/{action}")
def missing_action(missing_id: uuid.UUID, action: Action, db: DB, user: Member) -> dict[str, Any]:
    return missing.act(db, user, missing_id, action)
