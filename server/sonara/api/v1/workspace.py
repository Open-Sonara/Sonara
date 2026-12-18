"""Workspace customization: the library sidebar, pins, shortcuts, layouts and panel preferences (Phase 17)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Response, status

from sonara.api.deps import DB, CurrentUser, require
from sonara.models import User
from sonara.schemas.common import Items
from sonara.schemas.workspace import (
    DestinationOut,
    DividerIn,
    LayoutCreateIn,
    LayoutOut,
    LayoutUpdateIn,
    LibraryItemOut,
    LibraryOut,
    LikedOut,
    LikeIn,
    MoveIn,
    PresetOut,
    WorkspaceOut,
)
from sonara.services import workspace as svc

router = APIRouter(tags=["workspace"])
ItemKey = Annotated[str, Query(max_length=120)]


def _layout(layout: Any) -> LayoutOut:
    return LayoutOut(id=layout.id, name=layout.name, preset=layout.preset, active=layout.active,
                     config=svc.layout_config(layout), updated_at=layout.updated_at)  # fmt: skip


@router.get("/me/library", response_model=LibraryOut)
def get_library(
    db: DB,
    user: CurrentUser,
    filter: Annotated[
        str, Query(description="all, playlists, albums, artists, genres, folders, downloads, smart")
    ] = "all",
    sort: Annotated[
        str, Query(description="custom, recent_played, recent_added, alphabetical, creator, most_played")
    ] = "custom",
    q: Annotated[str | None, Query(max_length=200)] = None,
    include_hidden: bool = False,
) -> LibraryOut:
    """Your Library: pinned entries first, then the rest in the chosen order (folder contents carry ``folder_id``)."""
    items = svc.library(db, user, flt=filter, sort=sort, query=q, include_hidden=include_hidden)
    return LibraryOut(filter=filter, sort=sort, items=[LibraryItemOut.from_item(i) for i in items])


@router.get("/me/library/recent", response_model=Items[LibraryItemOut])
def recent_collections(
    db: DB, user: CurrentUser, limit: Annotated[int, Query(ge=1, le=50)] = 12
) -> Items[LibraryItemOut]:
    return Items(items=[LibraryItemOut.from_item(i) for i in svc.recent(db, user, limit)])


@router.get("/me/library/destinations", response_model=Items[DestinationOut])
def list_destinations(db: DB, user: CurrentUser) -> Items[DestinationOut]:
    """Pages you may add to the sidebar (only those your permissions allow), and whether they are added."""
    added = {i.key for i in svc.library(db, user, include_hidden=True) if i.kind == "page"}
    return Items(
        items=[
            DestinationOut.from_destination(d, f"page:{d.id}" in added) for d in svc.destinations(user, db)
        ]
    )


@router.post("/me/library/move", status_code=status.HTTP_204_NO_CONTENT)
def move_item(body: MoveIn, db: DB, user: CurrentUser) -> Response:
    """Reorder any entry among its siblings (custom order), move your playlist or folder into a folder, or pin
    and unpin by moving into or out of the pinned group (``pinned``)."""
    svc.move(db, user, body.key, before=body.before, after=body.after, folder_id=body.folder_id,
             change_folder="folder_id" in body.model_fields_set, pinned=body.pinned)  # fmt: skip
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/me/library/dividers", response_model=LibraryItemOut, status_code=status.HTTP_201_CREATED)
def add_divider(body: DividerIn, db: DB, user: CurrentUser) -> LibraryItemOut:
    """Add a divider line to Your Library (top level): before or after an entry, or above the first unpinned one.
    Move it like any entry; remove it with ``DELETE /me/library/items?key=divider:<id>``."""
    return LibraryItemOut.from_item(svc.add_divider(db, user, before=body.before, after=body.after))


@router.post("/me/library/liked", response_model=LikedOut)
def like_tracks(body: LikeIn, db: DB, user: Annotated[User, Depends(require("library.stream"))]) -> LikedOut:
    """Add tracks or an album's tracks to Liked Songs (dropping them on Liked Songs in the sidebar)."""
    return LikedOut(added=svc.like_tracks(db, user, track_ids=body.track_ids, album_id=body.album_id))


@router.put("/me/library/items", status_code=status.HTTP_204_NO_CONTENT)
def add_item(db: DB, user: CurrentUser, key: ItemKey) -> Response:
    """Add to the library: a genre or page shortcut, a saved album/artist/playlist, or show a hidden entry again."""
    svc.add(db, user, key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/me/library/items", status_code=status.HTTP_204_NO_CONTENT)
def remove_item(db: DB, user: CurrentUser, key: ItemKey) -> Response:
    """Remove from the library sidebar (never deletes music or playlists)."""
    svc.remove(db, user, key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/me/library/pins", status_code=status.HTTP_204_NO_CONTENT)
def pin_item(db: DB, user: CurrentUser, key: ItemKey) -> Response:
    svc.pin(db, user, key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/me/library/pins", status_code=status.HTTP_204_NO_CONTENT)
def unpin_item(db: DB, user: CurrentUser, key: ItemKey) -> Response:
    svc.unpin(db, user, key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- layouts and panels ---------------------------------------------------------------------------------------


def _workspace(db: DB, user: CurrentUser) -> WorkspaceOut:
    active = svc.active_layout(db, user)
    return WorkspaceOut(
        layout=svc.live_config(db, user),
        active_layout_id=active.id if active else None,
        layouts=[_layout(lay) for lay in svc.layouts(db, user)],
        presets=[PresetOut.from_preset(p) for p in svc.presets()],
        panels=svc.panels(db, user),
        insights=svc.insights_on(db, user),
    )


@router.get("/me/workspace", response_model=WorkspaceOut)
def get_workspace(db: DB, user: CurrentUser) -> WorkspaceOut:
    return _workspace(db, user)


@router.patch("/me/workspace/layout", response_model=WorkspaceOut)
def update_active_layout(
    db: DB, user: CurrentUser, config: Annotated[dict[str, Any], Body()]
) -> WorkspaceOut:
    """Change the live layout with a partial config (e.g. {"left": {"width": 360}}); saved layouts stay."""
    svc.update_active(db, user, config)
    return _workspace(db, user)


@router.post("/me/workspace/presets/{preset}/apply", response_model=WorkspaceOut)
def apply_preset(preset: str, db: DB, user: CurrentUser) -> WorkspaceOut:
    svc.apply_preset(db, user, preset)
    return _workspace(db, user)


@router.post("/me/workspace/layouts", response_model=LayoutOut, status_code=status.HTTP_201_CREATED)
def create_layout(body: LayoutCreateIn, db: DB, user: CurrentUser) -> LayoutOut:
    """Save a layout (from a preset, a given config, or the current layout)."""
    return _layout(svc.create_layout(db, user, name=body.name, preset=body.preset, config=body.config,
                                     activate=body.activate))  # fmt: skip


@router.patch("/me/workspace/layouts/{layout_id}", response_model=LayoutOut)
def update_layout(layout_id: uuid.UUID, body: LayoutUpdateIn, db: DB, user: CurrentUser) -> LayoutOut:
    return _layout(svc.update_layout(db, user, layout_id, name=body.name, config=body.config))


@router.post("/me/workspace/layouts/{layout_id}/activate", response_model=LayoutOut)
def activate_layout(layout_id: uuid.UUID, db: DB, user: CurrentUser) -> LayoutOut:
    return _layout(svc.activate_layout(db, user, layout_id))


@router.delete("/me/workspace/layouts/{layout_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_layout(layout_id: uuid.UUID, db: DB, user: CurrentUser) -> Response:
    svc.delete_layout(db, user, layout_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/me/workspace/panels/{panel}", response_model=dict[str, Any])
def set_panel(
    panel: str, db: DB, user: CurrentUser, settings: Annotated[dict[str, Any], Body()]
) -> dict[str, Any]:
    """Remember a panel's state: ``library`` (filter, sort, expanded folders), ``mobile_nav`` (tabs), ``top_nav``."""
    return svc.set_panel(db, user, panel, settings)
