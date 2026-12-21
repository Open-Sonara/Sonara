"""Sonara Visualizer (Phase 44), collections: presets that take turns (``/visualizer/collections``), their files and what of
them can be shown. Which comes next is the player's: it asks once (``GET …/resolved``) and goes on by itself, also offline.
API keys with ``visualizer:read`` read.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from fastapi import Query, Response

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizReader,
    body_limit,
    limit_imports,
    limit_writes,
    refuse_demo,
    visualizer_router,
)
from sonara.api.visualizer_out import attachment, brief_out, changes_out, notes_out, package_out
from sonara.models import User
from sonara.schemas.common import Storable
from sonara.schemas.visualizer_collections import (
    VisualizerCollectionCreate,
    VisualizerCollectionDetail,
    VisualizerCollectionImport,
    VisualizerCollectionOut,
    VisualizerCollectionPage,
    VisualizerCollectionResolved,
    VisualizerCollectionSaved,
    VisualizerCollectionUpdate,
    VisualizerCollectionUpdated,
    VisualizerPlayable,
    VisualizerSkippedPreset,
)
from sonara.schemas.visualizer_files import VisualizerCopyIn, VisualizerResetIn, VisualizerUpdateIn
from sonara.services.visualizer import collection_files, collections, devices, packages, presets, registry

router = visualizer_router()
_PREVIEWS = 4


def _fields(seen: collections.Seen, known: Mapping[str, str] | None = None) -> dict[str, Any]:
    row, config = seen.row, seen.config
    package = None
    if row.ref:
        known = {} if not seen.mine else packages.latest() if known is None else known
        package = package_out(row.ref, row.ref_version, row.origin, known)
    return {
        **{k: getattr(row, k) for k in ("id", "name", "description", "origin", "visibility", "version", "created_at",
                                        "updated_at")},
        "mine": seen.mine, "shared_by": seen.owner, "rotation": seen.rotation, "count": len(config.items),
        "order": config.order, "switch": config.switch.model_dump(),
        "previews": [brief_out(seen.presets[ref]) for ref in config.refs if ref in seen.presets][:_PREVIEWS],
        "devices": config.devices, "device_types": config.device_types, "themes": config.themes, "package": package,
    }  # fmt: skip


def _detail(db: DB, seen: collections.Seen) -> VisualizerCollectionDetail:
    row = seen.row
    changed = packages.collection_changes(row) if seen.mine else []
    return VisualizerCollectionDetail(
        **_fields(seen), config=seen.config.model_dump(mode="json"),
        presets={ref: brief_out(b) for ref, b in seen.presets.items()},
        missing=[ref for ref in seen.config.refs if ref not in seen.presets],
        hidden_from_others=collections.unseen_by_others(db, seen) if seen.mine else [], changes=changes_out(changed),
    )  # fmt: skip


def _saved(db: DB, user: User, collection_id: uuid.UUID) -> VisualizerCollectionDetail:
    return _detail(db, collections.get(db, user, collection_id))


# --- reading --------------------------------------------------------------------------------------------------------------


@router.get("/collections")
def visualizer_collections_list(
    db: DB,
    user: VizReader,
    q: Annotated[Storable, Query(max_length=100, description="In names and descriptions")] = "",
    origin: Annotated[
        Literal["mine", "shared"] | None, Query(description="``shared``: by others here")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 60,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
) -> VisualizerCollectionPage:
    """Your collections and those others here share, the one changed last first."""
    found, following = collections.listing(db, user, q=q, origin=origin, limit=limit, cursor=cursor)
    known = packages.latest() if any(s.row.ref for s in found) else {}
    return VisualizerCollectionPage(
        items=[VisualizerCollectionOut(**_fields(s, known)) for s in found], next_cursor=following
    )


@router.get("/collections/{collection_id}")
def visualizer_collection(collection_id: uuid.UUID, db: DB, user: VizReader) -> VisualizerCollectionDetail:
    """One collection with its presets."""
    return _saved(db, user, collection_id)


@router.get("/collections/{collection_id}/resolved")
def visualizer_collection_resolved(
    collection_id: uuid.UUID,
    db: DB,
    user: VizReader,
    device_id: Annotated[uuid.UUID | None, Query(description="Your device: whether strong effects are allowed there")] = None,
) -> VisualizerCollectionResolved:  # fmt: skip
    """What of a collection can be shown to you here, in its order, and what is skipped and why."""
    seen = collections.get(db, user, collection_id)
    strong = devices.strong_allowed(db, user, device_id)
    playable, skipped = collections.resolved(db, user, seen.config, strong=strong)
    items = []
    for p in playable:
        brief = presets.short(p.found)
        items.append(VisualizerPlayable(
            **brief_out(brief).model_dump(), weight=p.weight, requirements=p.found.requirements,
            version=p.found.row.version if p.found.row is not None else 1,
        ))  # fmt: skip
    return VisualizerCollectionResolved(
        id=seen.row.id, name=seen.row.name, version=seen.row.version, order=seen.config.order,
        switch=seen.config.switch.model_dump(),
        transition=seen.config.transition.model_dump() if seen.config.transition is not None else None, items=items,
        skipped=[VisualizerSkippedPreset.model_validate(s, from_attributes=True) for s in skipped],
    )  # fmt: skip


@router.get("/collections/{collection_id}/export", response_class=Response)
def visualizer_collection_export(collection_id: uuid.UUID, db: DB, user: VizReader) -> Response:
    """A collection as a file, with its presets and their pictures. 409 when that is too large for a file."""
    return attachment(collection_files.export(db, user, collection_id))


# --- making and changing --------------------------------------------------------------------------------------------------


@router.post("/collections", status_code=201)
def visualizer_collection_create(
    body: VisualizerCollectionCreate, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerCollectionDetail:
    """A new collection."""
    limit_writes(limiter, user)
    row = collections.create(db, user, name=body.name, description=body.description, config=body.config)
    return _saved(db, user, row.id)


@router.post("/collections/import", status_code=201)
@body_limit(registry.BODY_IMPORT)
def visualizer_collection_import(
    body: VisualizerCollectionImport, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerCollectionSaved:
    """Keep a file: its presets become yours (one you have already isn't made twice), and the collection."""
    refuse_demo(user, "uploads")
    limit_imports(limiter, user)
    row, notes = collection_files.import_file(db, user, body.collection, name=body.name)
    return VisualizerCollectionSaved(collection=_saved(db, user, row.id), notes=notes_out(notes))


@router.patch("/collections/{collection_id}")
@body_limit(registry.BODY_DOCUMENT)
def visualizer_collection_update(
    collection_id: uuid.UUID, body: VisualizerCollectionUpdate, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerCollectionDetail:
    """Change one of yours: its presets and how they take turns, where it plays by itself, who sees it."""
    limit_writes(limiter, user)
    if body.visibility == "server":
        refuse_demo(user, "public_sharing")
    collections.update(db, user, collection_id, version=body.version, name=body.name, description=body.description,
                       config=body.config, visibility=body.visibility, rotation=body.rotation)  # fmt: skip
    return _saved(db, user, collection_id)


@router.delete("/collections/{collection_id}", status_code=204)
def visualizer_collection_delete(
    collection_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter
) -> Response:
    """Put one of yours in the recycle bin. Its presets stay."""
    limit_writes(limiter, user)
    collections.delete(db, user, collection_id)
    return Response(status_code=204)


@router.post("/collections/{collection_id}/copy", status_code=201)
def visualizer_collection_copy(
    collection_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter, body: VisualizerCopyIn | None = None
) -> VisualizerCollectionDetail:
    """Your own copy of a collection you can see. It names the same presets."""
    limit_writes(limiter, user)
    row = collections.copy(db, user, collection_id, name=body.name if body is not None else None)
    return _saved(db, user, row.id)


# --- installed ones -------------------------------------------------------------------------------------------------------


@router.post("/collections/{collection_id}/update")
def visualizer_collection_take_update(
    collection_id: uuid.UUID,
    db: DB,
    user: VizEditor,
    limiter: Limiter,
    body: VisualizerUpdateIn | None = None,
) -> VisualizerCollectionUpdated:
    """Take a newer version of an installed collection, with the presets it brings. What you changed stays."""
    limit_writes(limiter, user)
    asked = body or VisualizerUpdateIn()
    done = packages.update_collection(db, user, collection_id, version=asked.version, dry_run=asked.dry_run,
                                      show=lambda session: _saved(session, user, collection_id))  # fmt: skip
    return VisualizerCollectionUpdated(
        collection=done.result, previous_version=done.previous_version, version=done.version,
        changes=changes_out(done.changes), lost=changes_out(done.lost), dry_run=asked.dry_run,
    )  # fmt: skip


@router.post("/collections/{collection_id}/reset")
def visualizer_collection_reset(
    collection_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter, body: VisualizerResetIn | None = None
) -> VisualizerCollectionDetail:
    """Put an installed collection back to how it was published. Its presets are put back one by one."""
    limit_writes(limiter, user)
    collections.reset(db, user, collection_id, version=body.version if body is not None else None)
    return _saved(db, user, collection_id)
