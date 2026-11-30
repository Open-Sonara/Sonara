"""The listener's equalizer (Phase 32): saved presets and songs' own EQs. The default EQ is in the preferences."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from sonara.api.deps import DB, require
from sonara.api.v1._tracks import track_outs
from sonara.core.pagination import DEFAULT_LIMIT
from sonara.models import User
from sonara.schemas.common import Items, Page, Schema
from sonara.schemas.library import TrackOut
from sonara.schemas.sound import EqPresetIn, EqPresetOut, EqPresetUpdateIn, TrackEqIn, TrackEqOut
from sonara.services import sound as svc

router = APIRouter(tags=["equalizer"])
Listener = Annotated[User, Depends(require("library.stream"))]


class TrackEqItemOut(Schema):
    track: TrackOut
    eq: TrackEqOut


class TrackEqPage(Page[TrackEqItemOut]):
    total: int


# --- presets ---------------------------------------------------------------------------------------------------


@router.get("/me/eq-presets", response_model=Items[EqPresetOut])
def list_presets(db: DB, user: Listener) -> Items[EqPresetOut]:
    return Items(items=[EqPresetOut.model_validate(p) for p in svc.presets(db, user)])


@router.post("/me/eq-presets", response_model=EqPresetOut, status_code=status.HTTP_201_CREATED)
def create_preset(body: EqPresetIn, db: DB, user: Listener) -> EqPresetOut:
    return EqPresetOut.model_validate(
        svc.create_preset(db, user, name=body.name, bands=body.bands, preamp_db=body.preamp_db)
    )


@router.patch("/me/eq-presets/{preset_id}", response_model=EqPresetOut)
def update_preset(preset_id: uuid.UUID, body: EqPresetUpdateIn, db: DB, user: Listener) -> EqPresetOut:
    return EqPresetOut.model_validate(
        svc.update_preset(db, user, preset_id, name=body.name, bands=body.bands, preamp_db=body.preamp_db)
    )


@router.delete("/me/eq-presets/{preset_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_preset(preset_id: uuid.UUID, db: DB, user: Listener) -> Response:
    svc.delete_preset(db, user, preset_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- songs' own EQ ---------------------------------------------------------------------------------------------


@router.get("/me/track-eq", response_model=TrackEqPage)
def list_track_eq(
    db: DB,
    user: Listener,
    limit: Annotated[int, Query(ge=1, le=100)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> TrackEqPage:
    """Songs with their own EQ, most recently changed first."""
    rows, next_cursor = svc.listing(db, user, limit=limit, cursor=cursor)
    outs = track_outs(db, user, [track for _, track in rows])
    items = [
        TrackEqItemOut(track=out, eq=TrackEqOut.model_validate(eq))
        for (eq, _), out in zip(rows, outs, strict=True)
    ]
    return TrackEqPage(items=items, next_cursor=next_cursor, total=svc.count(db, user))


@router.get("/me/track-eq/lookup", response_model=Items[TrackEqOut])
def lookup_track_eq(
    db: DB, user: Listener, ids: Annotated[list[uuid.UUID], Query(max_length=svc.MAX_LOOKUP)]
) -> Items[TrackEqOut]:
    """The EQs of these songs (up to 50); songs that use the default EQ are left out."""
    return Items(items=[TrackEqOut.model_validate(eq) for eq in svc.lookup(db, user, ids)])


@router.put("/me/track-eq/{track_id}", response_model=TrackEqOut)
def put_track_eq(track_id: uuid.UUID, body: TrackEqIn, db: DB, user: Listener) -> TrackEqOut:
    return TrackEqOut.model_validate(
        svc.put_track_eq(db, user, track_id, mode=body.mode, bands=body.bands, preamp_db=body.preamp_db)
    )


@router.delete("/me/track-eq/{track_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_track_eq(track_id: uuid.UUID, db: DB, user: Listener) -> Response:
    svc.delete_track_eq(db, user, track_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
