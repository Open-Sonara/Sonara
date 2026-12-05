"""WS: label targets (§53.2). MusicBrainz browses a label's releases (strict page caps, within the budget); release
groups are stored through WR's store functions (``collections/catalog.py``) so lifecycle, date history and change
events apply; the change events carry ``source_kind`` label and ``source_id`` the label MBID, which is how each target
owner gets their matches (Discovery Inbox kind ``label_release``).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import ExternalCatalogReference, MonitoringTarget, User
from sonara.services.watch.base import not_built
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import RequestBudget


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"musicbrainz_label_id"}`` (or ``{"name"}`` resolved to one label); ``filters``: release
    types, date window. Returns the draft with the label's name."""
    not_built("Label monitoring")


def search(db: Session, q: str, *, limit: int = 10) -> list[dict[str, Any]]:
    """Labels matching ``q`` for the create form: ``[{musicbrainz_label_id, name, country, disambiguation}]``."""
    not_built("Label monitoring")


def check(
    db: Session, ref: ExternalCatalogReference, targets: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Browse the label's releases since the reference's last check and store them; returns new matches."""
    not_built("Label monitoring")


__all__ = ["check", "prepare", "search"]
