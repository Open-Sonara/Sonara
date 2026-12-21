"""Sonara Visualizer (Phase 44) on other pages: what is used while a playlist, a Collection, a Blend, or an era or chapter of
Time Machine plays, and the colors that fit it. Builder S5. Who may call, limits and sizes: ``api/visualizer_common.py``.
"""

from __future__ import annotations

import uuid

from fastapi import Response

from sonara.api.deps import DB, Limiter
from sonara.api.timemachine_common import check_enabled as check_time_machine
from sonara.api.visualizer_common import VizEditor, VizReader, limit_writes, visualizer_router
from sonara.schemas.visualizer_neighbors import (
    NeighborKind,
    VisualizerNeighborColors,
    VisualizerNeighborIn,
    VisualizerNeighborOut,
    VisualizerNeighborRule,
)
from sonara.services.visualizer import neighbors

router = visualizer_router()
_TIME = ("era", "chapter")


def _out(found: neighbors.Neighbor) -> VisualizerNeighborOut:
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
    )  # fmt: skip


@router.get("/for/{kind}/{thing_id}")
def visualizer_neighbor(
    kind: NeighborKind, thing_id: uuid.UUID, db: DB, user: VizReader
) -> VisualizerNeighborOut:
    """What you chose for this, and colors that fit it. 404 for something you can't see."""
    if kind in _TIME:
        check_time_machine(db, user)
    return _out(neighbors.look(db, user, kind, thing_id))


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
    return _out(neighbors.look(db, user, kind, thing_id))


@router.delete("/for/{kind}/{thing_id}", status_code=204)
def visualizer_neighbor_clear(
    kind: NeighborKind, thing_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter
) -> Response:
    """Nothing special for this any more. Your other rules stay."""
    limit_writes(limiter, user)
    neighbors.clear(db, user, kind, thing_id)
    return Response(status_code=204)
