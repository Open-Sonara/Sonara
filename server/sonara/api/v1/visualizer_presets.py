"""Sonara Visualizer (Phase 44), presets: the list of all a person can use, one with its document, making, changing and
deleting their own, copies, files, updates of installed ones and the way back, and what they mark about any of them.

A preset is named by its reference (``builtin:aurora``, ``preset:<uuid>``). API keys with ``visualizer:read`` read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from fastapi import Path, Query, Response

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizReader,
    VizUser,
    body_limit,
    limit_imports,
    limit_reads,
    limit_writes,
    refuse_demo,
    visualizer_router,
)
from sonara.api.visualizer_out import attachment, changes_out, notes_out, package_out
from sonara.models import User
from sonara.schemas.common import Storable
from sonara.schemas.visualizer import (
    Flashing,
    Motion,
    VisualizerMarksIn,
    VisualizerMarksOut,
    VisualizerPresetCreate,
    VisualizerPresetDetail,
    VisualizerPresetOut,
    VisualizerPresetPage,
    VisualizerPresetSaved,
    VisualizerPresetUpdate,
)
from sonara.schemas.visualizer_files import (
    VisualizerCopyIn,
    VisualizerPresetCheck,
    VisualizerPresetCheckIn,
    VisualizerPresetImport,
    VisualizerPresetUpdated,
    VisualizerResetIn,
    VisualizerUpdateIn,
)
from sonara.services.visualizer import (
    changes,
    controls,
    documents,
    images,
    overrides,
    packages,
    portable,
    presets,
    refs,
    registry,
)

router = visualizer_router()

PresetRef = Annotated[
    str, Path(max_length=refs.LENGTH, description="``builtin:aurora`` or ``preset:<uuid>``")
]


def preset_out(
    found: presets.Found, user: User, known: Mapping[str, str] | None = None
) -> VisualizerPresetOut:
    """A preset as a list shows it. ``known``: ``packages.latest()``, for a list that asked already."""
    return VisualizerPresetOut(**_fields(found, user, known))


def preset_detail(found: presets.Found, user: User) -> VisualizerPresetDetail:
    """A preset with its document."""
    row = found.row
    changed = overrides.paths(row.overrides) if row is not None else []
    said = (
        changes.of(row.base, row.document, row.overrides) if row is not None and row.base is not None else []
    )
    return VisualizerPresetDetail(
        **_fields(found, user, None),
        document=dict(found.document),
        changed=changed,
        changes=changes_out(said),
    )


def saved(found: presets.Found, user: User, notes: list[documents.Note]) -> VisualizerPresetSaved:
    """The answer of a route that saved one."""
    return VisualizerPresetSaved(preset=preset_detail(found, user), notes=notes_out(notes))


def _fields(found: presets.Found, user: User, known: Mapping[str, str] | None) -> dict[str, Any]:
    row, meta = found.row, found.document["meta"]
    package = None
    if row is not None and row.ref:
        mine = row.user_id == user.id  # only whoever installed it can update it
        package = package_out(
            row.ref,
            row.ref_version,
            row.origin,
            {} if not mine else packages.latest() if known is None else known,
        )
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
        "package": package,
        "version": row.version if row is not None else 1,
        "created_at": row.created_at if row is not None else None,
        "updated_at": row.updated_at if row is not None else None,
        "marks": _marks(found),
    }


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
    known = packages.latest() if any(f.row is not None and f.row.ref for f in found) else {}
    return VisualizerPresetPage(items=[preset_out(f, user, known) for f in found], next_cursor=following)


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
    """Change one of yours: its document, its name and description, its picture, or who sees it."""
    limit_writes(limiter, user)
    if body.visibility == "server":
        refuse_demo(user, "public_sharing")
    meta = body.model_dump(include={"name", "description", "category", "tags"}, exclude_none=True)
    _, notes = presets.update(
        db, user, ref, version=body.version, document=body.document, meta=meta, visibility=body.visibility,
        preview_image_id=body.preview_image_id,
        clear_preview="preview_image_id" in body.model_fields_set and body.preview_image_id is None,
    )  # fmt: skip
    return saved(presets.get(db, user, ref), user, notes)


@router.delete("/presets/{ref}", status_code=204)
def visualizer_preset_delete(ref: PresetRef, db: DB, user: VizEditor, limiter: Limiter) -> Response:
    """Put one of yours in the recycle bin. Collections and rules that name it skip it until it's back."""
    limit_writes(limiter, user)
    presets.delete(db, user, ref)
    return Response(status_code=204)


# --- copies and files -----------------------------------------------------------------------------------------------------


@router.post("/presets/check")
@body_limit(registry.BODY_IMPORT)
def visualizer_preset_check(
    body: VisualizerPresetCheckIn, db: DB, user: VizUser, limiter: Limiter
) -> VisualizerPresetCheck:
    """What a file is, without keeping it: its name, how much it flashes and moves, and what a browser needs. 422 names what
    is wrong with it."""
    limit_reads(limiter, user)
    checked = portable.check(body.document)
    shown = {k: checked.meta[k] for k in ("name", "description", "author", "license", "category", "tags")}
    return VisualizerPresetCheck(**shown, flashing=checked.flashing, motion=checked.motion,
                                 requirements=checked.requirements, notes=notes_out(checked.notes))  # fmt: skip


@router.post("/presets/import", status_code=201)
@body_limit(registry.BODY_IMPORT)
def visualizer_preset_import(
    body: VisualizerPresetImport, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerPresetSaved:
    """Keep a file as one of your presets, its pictures with it."""
    refuse_demo(user, "uploads")
    limit_imports(limiter, user)
    row, notes = portable.import_file(db, user, body.document, name=body.name, source_format=body.source_format,
                                      source_text=body.source_text)  # fmt: skip
    return saved(presets.get(db, user, refs.to_row(row.id)), user, notes)


@router.get("/presets/{ref}/export", response_class=Response)
def visualizer_preset_export(
    ref: PresetRef,
    db: DB,
    user: VizReader,
    format: Annotated[
        Literal["sonara", "original"],
        Query(description="``original``: the file of another program it came from"),
    ] = "sonara",
) -> Response:
    """A preset as a file, its pictures inside. It has no ids and nothing about you."""
    return attachment(portable.export(db, user, ref, original=format == "original"))


@router.post("/presets/{ref}/copy", status_code=201)
def visualizer_preset_copy(
    ref: PresetRef, db: DB, user: VizEditor, limiter: Limiter, body: VisualizerCopyIn | None = None
) -> VisualizerPresetSaved:
    """Your own copy of any preset you can see. ``based_on`` in it says what it was made from; its license stays."""
    limit_writes(limiter, user)
    row = portable.copy(db, user, ref, name=body.name if body is not None else None)
    return saved(presets.get(db, user, refs.to_row(row.id)), user, [])


# --- installed ones -------------------------------------------------------------------------------------------------------


@router.post("/presets/{ref}/update")
def visualizer_preset_take_update(
    ref: PresetRef, db: DB, user: VizEditor, limiter: Limiter, body: VisualizerUpdateIn | None = None
) -> VisualizerPresetUpdated:
    """Take a newer version of an installed preset. What you changed stays on top; ``lost`` names what no longer fits.
    ``dry_run`` only says what would change."""
    limit_writes(limiter, user)
    asked = body or VisualizerUpdateIn()

    def show(session: DB) -> VisualizerPresetDetail:
        found = preset_detail(presets.get(session, user, ref), user)
        if asked.dry_run:  # its new pictures go with the rest, so they come along
            found.document = images.put_in(session, found.document)
        return found

    done = packages.update_preset(db, user, ref, version=asked.version, dry_run=asked.dry_run, show=show)
    return VisualizerPresetUpdated(
        preset=done.result, previous_version=done.previous_version, version=done.version,
        changes=changes_out(done.changes), lost=changes_out(done.lost), dry_run=asked.dry_run,
    )  # fmt: skip


@router.post("/presets/{ref}/reset")
def visualizer_preset_reset(
    ref: PresetRef, db: DB, user: VizEditor, limiter: Limiter, body: VisualizerResetIn | None = None
) -> VisualizerPresetSaved:
    """Put an installed preset back to how it was published, or only some of what you changed."""
    limit_writes(limiter, user)
    asked = body or VisualizerResetIn()
    _, notes = packages.reset_preset(db, user, ref, version=asked.version, paths=asked.paths)
    return saved(presets.get(db, user, ref), user, notes)


# --- marks ----------------------------------------------------------------------------------------------------------------


@router.patch("/presets/{ref}/marks")
def visualizer_preset_mark(
    ref: PresetRef, body: VisualizerMarksIn, db: DB, user: VizUser, limiter: Limiter
) -> VisualizerPresetOut:
    """A favorite, not in rotations, or your own values of its controls: also for presets that aren't yours."""
    limit_writes(limiter, user)
    return preset_out(presets.mark(db, user, ref, body.model_dump(exclude_unset=True)), user)
