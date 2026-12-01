"""Phase 34: transfer allowances and usage protection (``/api/v1/storage/allowances``, ``/api/v1/storage/protection``).

Everything needs ``storage.manage``; changes are refused to demo guests. The playback limits, proxied transfer bounds
and abnormal usage detection settings live in the ``storage_protection`` group (``/settings/storage_protection``).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.models import StorageProtectiveAction, User
from sonara.schemas.common import Items
from sonara.schemas.storage_protection import (
    AllowanceIn,
    AllowanceOut,
    AllowancePatch,
    CounterOut,
    ExtendIn,
    GrantIn,
    LocationModeOut,
    ProtectionStatusOut,
    ProtectiveActionIn,
    ProtectiveActionOut,
    RemainingOut,
    StreamOut,
    StreamsOut,
)
from sonara.services.storage import allowances, enforce, protection, quota, streams

router = APIRouter(prefix="/storage", tags=["storage"])
Manager = Annotated[User, Depends(require("storage.manage"))]
NO_DEMO = [Depends(no_demo("outbound"))]


# --- allowances -----------------------------------------------------------------------------------------------------


@router.get("/allowances", response_model=Items[AllowanceOut])
def list_allowances(db: DB, _: Manager) -> Items[AllowanceOut]:
    """Every allowance, with this period's counters (live from Redis where it has them)."""
    return Items(items=[AllowanceOut.model_validate(a) for a in allowances.listing(db)])


@router.post(
    "/allowances", response_model=AllowanceOut, status_code=status.HTTP_201_CREATED, dependencies=NO_DEMO
)
def create_allowance(body: AllowanceIn, db: DB, user: Manager, ip: ClientIP) -> AllowanceOut:
    row = allowances.create(db, body.model_dump(), actor=user, ip_address=ip)
    return AllowanceOut.model_validate(allowances.out(db, row))


@router.get("/allowances/remaining", response_model=RemainingOut)
def remaining(
    db: DB,
    _: Manager,
    user_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    period: Literal["day", "week", "month", "billing", "all"] = "all",
) -> RemainingOut:
    """What the allowances that apply to an account or a location (all of them without either) have left now."""
    return RemainingOut.model_validate(
        quota.remaining(db, user_id=user_id, location_id=location_id, period=period)
    )


@router.get("/allowances/{allowance_id}", response_model=AllowanceOut)
def get_allowance(allowance_id: uuid.UUID, db: DB, _: Manager) -> AllowanceOut:
    return AllowanceOut.model_validate(allowances.out(db, quota.get_allowance(db, allowance_id)))


@router.patch("/allowances/{allowance_id}", response_model=AllowanceOut, dependencies=NO_DEMO)
def update_allowance(
    allowance_id: uuid.UUID, body: AllowancePatch, db: DB, user: Manager, ip: ClientIP
) -> AllowanceOut:
    row = quota.get_allowance(db, allowance_id)
    row = allowances.update(db, row, body.model_dump(exclude_unset=True), actor=user, ip_address=ip)
    return AllowanceOut.model_validate(allowances.out(db, row))


@router.delete("/allowances/{allowance_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=NO_DEMO)
def delete_allowance(allowance_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> Response:
    allowances.delete(db, quota.get_allowance(db, allowance_id), actor=user, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/allowances/{allowance_id}/usage", response_model=Items[CounterOut])
def allowance_usage(
    allowance_id: uuid.UUID, db: DB, _: Manager, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> Items[CounterOut]:
    """This period's counters, approvals waiting first, then the busiest."""
    row = quota.get_allowance(db, allowance_id)
    return Items(items=[CounterOut.model_validate(c) for c in quota.counters_of(db, row, limit=limit)])


@router.post("/allowances/{allowance_id}/grant", response_model=CounterOut, dependencies=NO_DEMO)
def grant(allowance_id: uuid.UUID, body: GrantIn, db: DB, user: Manager, ip: ClientIP) -> CounterOut:
    """Add bytes to one counter for the rest of this period (an approval). It ends with the period."""
    row = quota.get_allowance(db, allowance_id)
    return CounterOut.model_validate(allowances.grant(db, row, subject=body.subject, nbytes=body.bytes, actor=user,
                                                      ip_address=ip))  # fmt: skip


# --- protective actions -----------------------------------------------------------------------------------------------


@router.get("/protection", response_model=ProtectionStatusOut)
def protection_status(db: DB, _: Manager) -> ProtectionStatusOut:
    in_force = protection.active(db)
    return ProtectionStatusOut(
        active=enforce.active(db),
        detection_enabled=protection.settings(db).detection_enabled,
        cloud_suspended=any(a.action == "suspend_cloud" and a.user_id is None for a in in_force),
        budget_suspended=protection.budget_suspended(db),
        locations=[LocationModeOut.model_validate(m) for m in enforce.location_modes(db)],
        active_streams=streams.active_streams(),
        remote_streams=streams.active_streams(remote_only=True),
        flagged=[
            {"user_id": str(f["user_id"]), "windows": f["windows"]} for f in protection.recent_flags(db)
        ],
        allowances=len(quota.rules(db)),
        actions_in_force=len(in_force),
    )


@router.get("/protection/actions", response_model=Items[ProtectiveActionOut])
def list_actions(db: DB, _: Manager, include_ended: bool = False) -> Items[ProtectiveActionOut]:
    return Items(items=[ProtectiveActionOut.model_validate(a)
                        for a in protection.listing(db, include_ended=include_ended)])  # fmt: skip


@router.post("/protection/actions", response_model=ProtectiveActionOut, status_code=status.HTTP_201_CREATED,
             dependencies=NO_DEMO)  # fmt: skip
def take_action(body: ProtectiveActionIn, db: DB, user: Manager, ip: ClientIP) -> ProtectiveActionOut:
    """Take a protective action now (it ends by itself after ``minutes``)."""
    row = protection.take(db, user_id=body.user_id, action=body.action, minutes=body.minutes,
                          reason=body.reason.strip() or "Taken by an administrator.", actor=user, value=body.value,
                          ip_address=ip)  # fmt: skip
    return ProtectiveActionOut.model_validate(protection.out(db, row))


def _action(db: DB, action_id: uuid.UUID) -> StorageProtectiveAction:
    from sonara.core.errors import NotFound

    row = db.get(StorageProtectiveAction, action_id)
    if row is None:
        raise NotFound("Protective action not found.")
    return row


@router.post("/protection/actions/{action_id}/lift", response_model=ProtectiveActionOut, dependencies=NO_DEMO)
def lift_action(action_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> ProtectiveActionOut:
    _action(db, action_id)
    return ProtectiveActionOut.model_validate(protection.out(db, protection.lift(db, action_id, actor=user,
                                                                                 ip_address=ip)))  # fmt: skip


@router.post(
    "/protection/actions/{action_id}/extend", response_model=ProtectiveActionOut, dependencies=NO_DEMO
)
def extend_action(
    action_id: uuid.UUID, body: ExtendIn, db: DB, user: Manager, ip: ClientIP
) -> ProtectiveActionOut:
    _action(db, action_id)
    row = protection.extend(db, action_id, minutes=body.minutes, actor=user, ip_address=ip)
    return ProtectiveActionOut.model_validate(protection.out(db, row))


@router.get("/protection/streams", response_model=StreamsOut)
def active_streams(_: Manager, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> StreamsOut:
    """Streams playing now (one per device), newest lease first."""
    return StreamsOut(active=streams.active_streams(), remote=streams.active_streams(remote_only=True),
                      items=[StreamOut.model_validate(s) for s in streams.listing(limit=limit)])  # fmt: skip
