"""Sonara Visualizer (Phase 44), presets: the list of all a person can use, one with its document, making, changing and
deleting their own, and what they mark about any of them. Import, export, copies, updates and restoring are builder S1's.

A preset is named by its reference (``builtin:aurora``, ``preset:<uuid>``). API keys with ``visualizer:read`` read.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Path, Query, Response

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizReader,
    VizUser,
    body_limit,
    limit_writes,
    refuse_demo,
    visualizer_router,
)
from sonara.models import User
from sonara.schemas.common import Storable
from sonara.schemas.visualizer import (
    Flashing,
    Motion,
    VisualizerMarksIn,
    VisualizerMarksOut,
    VisualizerNoteOut,
    VisualizerPackageOut,
    VisualizerPresetCreate,
    VisualizerPresetDetail,
    VisualizerPresetOut,
    VisualizerPresetPage,
    VisualizerPresetSaved,
    VisualizerPresetUpdate,
)
from sonara.services.visualizer import controls, documents, overrides, presets, refs, registry

router = visualizer_router()

PresetRef = Annotated[
    str, Path(max_length=refs.LENGTH, description="``builtin:aurora`` or ``preset:<uuid>``")
]


def preset_out(found: presets.Found, user: User) -> VisualizerPresetOut:
    """A preset as a list shows it."""
    return VisualizerPresetOut(**_fields(found, user))


def preset_detail(found: presets.Found, user: User) -> VisualizerPresetDetail:
    """A preset with its document."""
    changed = overrides.paths(found.row.overrides) if found.row is not None else []
    return VisualizerPresetDetail(**_fields(found, user), document=dict(found.document), changed=changed)


def saved(found: presets.Found, user: User, notes: list[documents.Note]) -> VisualizerPresetSaved:
    """The answer of a route that saved one."""
    said = [VisualizerNoteOut(path=n.path, code=n.code, message=n.message) for n in notes]
    return VisualizerPresetSaved(preset=preset_detail(found, user), notes=said)


def _fields(found: presets.Found, user: User) -> dict[str, Any]:
    row, meta = found.row, found.document["meta"]
    return {
        "ref": found.ref,
        **{k: meta[k] for k in ("name", "description", "author", "license", "category", "tags")},
        "origin": row.origin if row is not None else "builtin",
        "mine": row is not None and row.user_id == user.id,
        "shared_by": found.owner,
        "visibility": row.visibility if row is not None else "server",
        "flashing": found.flashing,
        "motion": found.motion,
        "requirements": found.requirements,
        "preview_url": presets.preview_url(found),
        "source_format": row.source_format if row is not None else None,
        "package": VisualizerPackageOut(id=row.ref, version=row.ref_version) if row is not None and row.ref else None,
        "version": row.version if row is not None else 1,
        "created_at": row.created_at if row is not None else None,
        "updated_at": row.updated_at if row is not None else None,
        "marks": _marks(found),
    }  # fmt: skip


def _marks(found: presets.Found) -> VisualizerMarksOut:
    mark = found.mark
    if mark is None:
        return VisualizerMarksOut()
    return VisualizerMarksOut(
        favorite=mark.favorite, skip_rotation=mark.skip_rotation, uses=mark.uses, last_used_at=mark.last_used_at,
        controls=controls.fitting(found.document, mark.overrides) if mark.overrides else {},
    )  # fmt: skip


# --- reading --------------------------------------------------------------------------------------------------------------


@router.get("/presets")
def visualizer_presets_list(
    db: DB,
    user: VizReader,
    q: Annotated[Storable, Query(max_length=100, description="In names, descriptions, authors and tags")] = "",
    category: Annotated[Storable | None, Query(max_length=40)] = None,
    tag: Annotated[Storable | None, Query(max_length=40)] = None,
    origin: Annotated[
        str | None,
        Query(pattern=f"^({'|'.join(presets.LIST_ORIGINS)})$",
              description="``mine``, ``shared`` (by others here), ``builtin``, or how it came: ``import`` …"),
    ] = None,
    flashing: Annotated[Flashing | None, Query(description="At most this much")] = None,
    motion: Annotated[Motion | None, Query(description="At most this much")] = None,
    favorite: bool = False,
    recent: Annotated[bool, Query(description="Only used ones, the last one first")] = False,
    disabled: Annotated[bool, Query(description="Also categories you switched off")] = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 60,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
) -> VisualizerPresetPage:  # fmt: skip
    """All presets you can use: those that come with Sonara, yours, and what others here share."""
    asked = presets.Query(q=q, category=category, tag=tag, origin=origin, flashing=flashing, motion=motion,
                          favorite=favorite, recent=recent, disabled=disabled, limit=limit, cursor=cursor)  # fmt: skip
    found, following = presets.listing(db, user, asked)
    return VisualizerPresetPage(items=[preset_out(f, user) for f in found], next_cursor=following)


@router.get("/presets/{ref}")
def visualizer_preset(ref: PresetRef, db: DB, user: VizReader) -> VisualizerPresetDetail:
    """One preset with its document."""
    return preset_detail(presets.get(db, user, ref), user)


# --- making and changing --------------------------------------------------------------------------------------------------


@router.post("/presets", status_code=201)
@body_limit(registry.BODY_DOCUMENT)
def visualizer_preset_create(
    body: VisualizerPresetCreate, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerPresetSaved:
    """Save a new preset. It's checked first; ``notes`` say what was changed (keys this version doesn't know, or it flashes
    more than it said)."""
    limit_writes(limiter, user)
    row, notes = presets.create(db, user, body.document)
    return saved(presets.get(db, user, refs.to_row(row.id)), user, notes)


@router.patch("/presets/{ref}")
@body_limit(registry.BODY_DOCUMENT)
def visualizer_preset_update(
    ref: PresetRef, body: VisualizerPresetUpdate, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerPresetSaved:
    """Change one of yours: its document, its name and description, or who sees it."""
    limit_writes(limiter, user)
    if body.visibility == "server":
        refuse_demo(user, "public_sharing")
    meta = body.model_dump(include={"name", "description", "category", "tags"}, exclude_none=True)
    _, notes = presets.update(db, user, ref, version=body.version, document=body.document, meta=meta,
                              visibility=body.visibility)  # fmt: skip
    return saved(presets.get(db, user, ref), user, notes)


@router.delete("/presets/{ref}", status_code=204)
def visualizer_preset_delete(ref: PresetRef, db: DB, user: VizEditor, limiter: Limiter) -> Response:
    """Delete one of yours. Collections and rules that name it skip it."""
    limit_writes(limiter, user)
    presets.delete(db, user, ref)
    return Response(status_code=204)


@router.patch("/presets/{ref}/marks")
def visualizer_preset_mark(
    ref: PresetRef, body: VisualizerMarksIn, db: DB, user: VizUser, limiter: Limiter
) -> VisualizerPresetOut:
    """A favorite, not in rotations, or your own values of its controls: also for presets that aren't yours."""
    limit_writes(limiter, user)
    return preset_out(presets.mark(db, user, ref, body.model_dump(exclude_unset=True)), user)
