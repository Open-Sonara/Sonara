"""Sonara Storage (Phase 31): the local cache of remote media (``/api/v1/storage/cache``).

Everything needs ``storage.manage``; changes are refused to demo guests. The settings live in the ``storage_cache``
group (``/settings/storage_cache``)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.models import User
from sonara.schemas.common import Items, Page
from sonara.schemas.storage_cache import (
    EntryOut,
    EvictIn,
    EvictOut,
    PinIn,
    PinOut,
    PolicyIn,
    PolicyOut,
    PolicyPatch,
    PrefetchOut,
    SummaryOut,
    UnpinOut,
)
from sonara.services.storage import cache, cache_admin

router = APIRouter(prefix="/storage/cache", tags=["storage"])
Manager = Annotated[User, Depends(require("storage.manage"))]
NO_DEMO = [Depends(no_demo("outbound"))]


@router.get("", response_model=SummaryOut)
def summary(db: DB, _: Manager) -> SummaryOut:
    return SummaryOut.model_validate(cache.summary(db))


@router.get("/entries", response_model=Page[EntryOut])
def entries(
    db: DB,
    _: Manager,
    pinned: bool | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> Page[EntryOut]:
    items, next_cursor = cache_admin.list_entries(db, pinned=pinned, q=q, cursor=cursor, limit=limit)
    return Page(items=[EntryOut.model_validate(i) for i in items], next_cursor=next_cursor)


@router.post("/pin", response_model=PinOut, dependencies=NO_DEMO)
def pin(body: PinIn, db: DB, user: Manager, ip: ClientIP) -> PinOut:
    result = cache_admin.pin_selection(db, body.model_dump(), actor=user, ip_address=ip)
    return PinOut(pinned=result.pinned, queued=result.queued)


@router.post("/unpin", response_model=UnpinOut, dependencies=NO_DEMO)
def unpin(body: PinIn, db: DB, user: Manager, ip: ClientIP) -> UnpinOut:
    return UnpinOut(unpinned=cache_admin.unpin_selection(db, body.model_dump(), actor=user, ip_address=ip))


@router.post("/evict", response_model=EvictOut, dependencies=NO_DEMO)
def evict(body: EvictIn, db: DB, user: Manager, ip: ClientIP) -> EvictOut:
    result = cache_admin.evict(
        db, entry_ids=body.entry_ids, unpinned=body.unpinned, actor=user, ip_address=ip
    )
    return EvictOut(evicted=result.evicted, freed_bytes=result.freed_bytes)


@router.post("/prefetch", response_model=PrefetchOut, dependencies=NO_DEMO)
def prefetch(db: DB, _: Manager) -> PrefetchOut:
    """Queue what the enabled policies ask for now (even when scheduled prefetching is off)."""
    if not cache.settings(db).enabled:
        raise cache.CacheDisabled(
            "The storage cache is turned off. Turn it on in Settings → Storage → Cache first."
        )
    return PrefetchOut(queued=cache.prefetch(db))


@router.get("/policies", response_model=Items[PolicyOut])
def list_policies(db: DB, _: Manager) -> Items[PolicyOut]:
    return Items(
        items=[PolicyOut.model_validate(cache_admin.policy_out(db, p)) for p in cache_admin.list_policies(db)]
    )


@router.post("/policies", response_model=PolicyOut, status_code=status.HTTP_201_CREATED, dependencies=NO_DEMO)
def create_policy(body: PolicyIn, db: DB, user: Manager, ip: ClientIP) -> PolicyOut:
    policy = cache_admin.create_policy(db, body.model_dump(), actor=user, ip_address=ip)
    db.refresh(policy)
    return PolicyOut.model_validate(cache_admin.policy_out(db, policy))


@router.patch("/policies/{policy_id}", response_model=PolicyOut, dependencies=NO_DEMO)
def update_policy(policy_id: uuid.UUID, body: PolicyPatch, db: DB, user: Manager, ip: ClientIP) -> PolicyOut:
    policy = cache_admin.get_policy(db, policy_id)
    changes = body.model_dump(exclude_unset=True)
    if body.params is not None:
        changes["params"] = body.params.model_dump()
    cache_admin.update_policy(db, policy, changes, actor=user, ip_address=ip)
    return PolicyOut.model_validate(cache_admin.policy_out(db, policy))


@router.delete("/policies/{policy_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=NO_DEMO)
def delete_policy(policy_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> Response:
    cache_admin.delete_policy(db, cache_admin.get_policy(db, policy_id), actor=user, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
