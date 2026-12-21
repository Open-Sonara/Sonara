"""Sonara Visualizer (Phase 44), what a person used: the presets they saw last (always, for "Recent"), and numbers by day when
they switched them on (``privacy.usage``). Nothing of it in a private session, and never for anybody else: also not for an
administrator, and never by an API key.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Path, Query

from sonara.api.deps import DB, Limiter
from sonara.api.v1.visualizer_presets import preset_out
from sonara.api.visualizer_common import VizPerson, VizUser, limit_reads, limit_writes, visualizer_router
from sonara.schemas.visualizer_usage import (
    VisualizerUsageDeleted,
    VisualizerUsageOut,
    VisualizerUsedIn,
    VisualizerUsedOut,
)
from sonara.services.visualizer import presets, refs, usage

router = visualizer_router()


@router.post("/presets/{ref}/used")
def visualizer_preset_used(
    ref: Annotated[str, Path(max_length=refs.LENGTH)], db: DB, user: VizUser, limiter: Limiter,
    body: VisualizerUsedIn | None = None,
) -> VisualizerUsedOut:  # fmt: skip
    """A preset was started, or shown for a while. Say it when it starts and when it ends."""
    limit_reads(limiter, user)
    said = body or VisualizerUsedIn()
    _, counted = usage.used(db, user, ref, starts=said.starts, seconds=said.seconds)
    return VisualizerUsedOut(marks=preset_out(presets.get(db, user, ref), user, {}).marks, counted=counted)


@router.get("/usage")
def visualizer_usage(
    db: DB, user: VizPerson, limiter: Limiter, days: Annotated[int, Query(ge=1, le=366)] = 30
) -> VisualizerUsageOut:
    """Your numbers of the last days."""
    limit_reads(limiter, user)
    return VisualizerUsageOut.model_validate(usage.numbers(db, user, days))


@router.delete("/usage")
def visualizer_usage_delete(
    db: DB,
    user: VizPerson,
    limiter: Limiter,
    recent: Annotated[bool, Query(description="Also which presets you used last")] = False,
) -> VisualizerUsageDeleted:
    """Delete your numbers. Switching them off deletes them too."""
    limit_writes(limiter, user)
    return VisualizerUsageDeleted(deleted=usage.forget(db, user, recent=recent))
