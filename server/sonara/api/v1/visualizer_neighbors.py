"""Sonara Visualizer (Phase 44) on other pages: what is used while a playlist, a Collection, a Blend, or an era or chapter of
Time Machine plays, and the colors that fit it. Builder S5. Who may call, limits and sizes: ``api/visualizer_common.py``.

A Blend also shares a look with everybody in it (``/for/blend/{id}/shared``, ``services/visualizer/blend_theme.py``): who may
change the Blend's settings sets it, everybody can turn it off for themselves.
"""

from __future__ import annotations

import uuid

from fastapi import Response
from sqlalchemy.orm import Session

from sonara.api.blend_common import check_enabled as check_blends
from sonara.api.deps import DB, Limiter
from sonara.api.timemachine_common import check_enabled as check_time_machine
from sonara.api.visualizer_common import VizEditor, VizReader, VizUser, limit_writes, visualizer_router
from sonara.models import User
from sonara.schemas.visualizer_neighbors import (
    NeighborKind,
    VisualizerBlendSetBy,
    VisualizerBlendShared,
    VisualizerBlendSharedIn,
    VisualizerBlendSharedOff,
    VisualizerNeighborColors,
    VisualizerNeighborIn,
    VisualizerNeighborOut,
    VisualizerNeighborRule,
)
from sonara.services import audit
from sonara.services.visualizer import blend_theme, neighbors

router = visualizer_router()
_TIME = ("era", "chapter")


def _shared(found: blend_theme.Shared) -> VisualizerBlendShared:
    preset, who = found.preset, found.set_by
    return VisualizerBlendShared(
        action=found.action, then=found.then, preset=preset.name if preset is not None else None,
        preset_preview_url=preset.preview_url if preset is not None else None, collection=found.collection,
        problem=found.problem, set_by=VisualizerBlendSetBy(name=who["name"], you=who["you"]) if who else None,
        updated_at=found.updated_at, off=found.off, can_change=found.can_change,
    )  # fmt: skip


def _out(found: neighbors.Neighbor, shared: blend_theme.Shared | None = None) -> VisualizerNeighborOut:
    shown, rule = found.rule, None
    if shown is not None:
        row, preset = shown.rule.row, shown.preset
        rule = VisualizerNeighborRule(
            id=row.id, name=row.name, enabled=row.enabled, action=row.action, then=shown.then,
            preset=preset.name if preset is not None else None,
            preset_preview_url=preset.preview_url if preset is not None else None, collection=shown.collection,
            problem=shown.problem,
        )  # fmt: skip
    return VisualizerNeighborOut(
        kind=found.kind, id=found.id, name=found.name, rules_available=found.rules_available, rule=rule,
        other_rules=found.others,
        colors=VisualizerNeighborColors.model_validate(found.colors) if found.colors is not None else None,
        shared=_shared(shared) if shared is not None else None,
    )  # fmt: skip


def _answer(db: Session, user: User, kind: NeighborKind, thing_id: uuid.UUID) -> VisualizerNeighborOut:
    found = neighbors.look(db, user, kind, thing_id)
    return _out(found, blend_theme.look(db, user, thing_id) if kind == "blend" else None)


@router.get("/for/{kind}/{thing_id}")
def visualizer_neighbor(
    kind: NeighborKind, thing_id: uuid.UUID, db: DB, user: VizReader
) -> VisualizerNeighborOut:
    """What you chose for this, and colors that fit it. 404 for something you can't see."""
    if kind in _TIME:
        check_time_machine(db, user)
    return _answer(db, user, kind, thing_id)


@router.put("/for/{kind}/{thing_id}")
def visualizer_neighbor_put(
    kind: NeighborKind,
    thing_id: uuid.UUID,
    body: VisualizerNeighborIn,
    db: DB,
    user: VizEditor,
    limiter: Limiter,
) -> VisualizerNeighborOut:
    """Use a preset, a collection or other colors whenever this plays. It makes a rule of yours, before your others, or
    changes the one this page made; nobody else sees it."""
    limit_writes(limiter, user)
    if kind in _TIME:
        check_time_machine(db, user)
    neighbors.put(db, user, kind, thing_id, action=body.action, enabled=body.enabled)
    return _answer(db, user, kind, thing_id)


@router.delete("/for/{kind}/{thing_id}", status_code=204)
def visualizer_neighbor_clear(
    kind: NeighborKind, thing_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter
) -> Response:
    """Nothing special for this any more. Your other rules stay."""
    limit_writes(limiter, user)
    neighbors.clear(db, user, kind, thing_id)
    return Response(status_code=204)


# --- what a Blend shares ---------------------------------------------------------------------------------------------


@router.put("/for/blend/{blend_id}/shared")
def visualizer_blend_shared_put(
    blend_id: uuid.UUID, body: VisualizerBlendSharedIn, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerNeighborOut:
    """Share a preset, a collection or colors with everybody in the Blend: they see it while they play from it and none of
    their own rules fits. Whoever may change the Blend's settings; what everybody here can see (shared with the server)."""
    limit_writes(limiter, user)
    check_blends(db)
    blend = blend_theme.put(db, user, blend_id, action=body.action)
    audit.record(db, "blend.update", actor=user, target_type="blend", target_id=blend.id,
                 details={"fields": ["visualizer"]})  # fmt: skip
    return _answer(db, user, "blend", blend_id)


@router.delete("/for/blend/{blend_id}/shared", status_code=204)
def visualizer_blend_shared_clear(blend_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter) -> Response:
    """Share no look any more (whoever may change the Blend's settings). 404 when it shares none."""
    limit_writes(limiter, user)
    check_blends(db)
    blend = blend_theme.clear(db, user, blend_id)
    audit.record(db, "blend.update", actor=user, target_type="blend", target_id=blend.id,
                 details={"fields": ["visualizer"]})  # fmt: skip
    return Response(status_code=204)


@router.put("/for/blend/{blend_id}/shared/me")
def visualizer_blend_shared_mine(
    blend_id: uuid.UUID, body: VisualizerBlendSharedOff, db: DB, user: VizUser, limiter: Limiter
) -> VisualizerNeighborOut:
    """Turn the Blend's look off for yourself (``off`` true), or on again. Everybody in the Blend."""
    limit_writes(limiter, user)
    check_blends(db)
    blend_theme.set_off(db, user, blend_id, off=body.off)
    return _answer(db, user, "blend", blend_id)
