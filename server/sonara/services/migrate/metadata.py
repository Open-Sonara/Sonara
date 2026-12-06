"""Metadata conflicts (builder MI; decisions §7, spec §54.16): source metadata as ``track_sources`` rows
``mig:<adapter>`` (unverified unless identifier-backed), the metadata policies with per-field rules, manual edits and
locks protected, applied through ``metadata_change_sets`` (undoable), never file tags; artwork only when better.
MI registers the ``metadata`` and ``artwork`` categories.
"""

from __future__ import annotations

from typing import Any

from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import BatchResult, StageContext


def apply_metadata(ctx: StageContext, items: list[tuple[Any, Any]]) -> BatchResult:
    """Apply source metadata of ``(TrackRecord, Resolution)`` pairs under the plan's ``metadata_policy`` (journaled
    with ``change_set_id``); conflicts the policy can't settle become review items."""
    not_built("Migrating metadata")


__all__ = ["apply_metadata"]
