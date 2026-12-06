"""Imported play counts (builder MH; decisions §10, spec §54.22): ``imported_play_statistics`` rows ("150 plays stay
150 plays"), never events; the combination rule in ``privacy.rebuild_track_statistics`` (never a sum of sources).
MH registers ``play_counts``.
"""

from __future__ import annotations

from typing import Any

from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import BatchResult, StageContext


def write_aggregates(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Upsert ``AggregateRecord`` s as ``imported_play_statistics`` rows for ``ctx.scope.user_id``."""
    not_built("Migrating play counts")


__all__ = ["write_aggregates"]
