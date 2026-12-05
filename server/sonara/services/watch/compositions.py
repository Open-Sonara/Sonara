"""WS: composition targets and alternative versions (§53.19). A composition target watches for versions of one
composition (``composition_id``; reference the MB work or the local composition): types from :data:`VERSION_TYPES`,
a confidence threshold, version and acquisition limits. Candidates come from ``external_discovery/reverse._search``
with the composition as an explicit seed and are validated by the Phase 33 relationship engine; related versions are
never treated as duplicates. Shared search results are cached per query. Matches are change events of type
``version`` (Discovery Inbox kind ``alternative_version``).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import ExternalCatalogReference, MonitoringTarget, User
from sonara.services.watch.base import not_built
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import RequestBudget

VERSION_TYPES = ("cover", "nightcore", "daycore", "remix", "acoustic", "instrumental", "live", "slowed", "sped_up",
                 "alternate_mix", "remaster", "re_recording")  # fmt: skip


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"composition_id"}`` (one the person can see); ``filters``: ``{"types": [VERSION_TYPES],
    "min_confidence": 0-1, "max_versions": n}``."""
    not_built("Composition monitoring")


def check(
    db: Session, ref: ExternalCatalogReference, targets: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Search for new versions of the work (one shared search per reference), validate, record; returns new
    matches."""
    not_built("Composition monitoring")


__all__ = ["VERSION_TYPES", "check", "prepare"]
