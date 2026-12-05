"""WS: announcement feeds (§53.22). RSS/Atom items without audio enclosures become change events of type
``announcement`` with confidence ``unconfirmed`` — never release groups until a catalog provider confirms. Deduped by
guid (or link hash); titles and summaries through ``core/text.plain_text`` with length caps; conditional requests
(ETag/Last-Modified kept on the reference); every fetch through ``core/outbound`` (administrator network rules,
private addresses and redirects refused); nothing in an item is executed or followed. Parsing is stdlib only and safe
against entity expansion (``providers/catalog/feeds.py``, WS).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import ExternalCatalogReference, MonitoringTarget, User
from sonara.services.watch.base import not_built
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import RequestBudget


@dataclass(slots=True, frozen=True)
class FeedItem:
    """One parsed item (plain text, capped)."""

    guid: str
    title: str
    summary: str | None
    link: str | None  # shown as text with the source; never fetched
    published: str | None  # ISO date when given


def validate_url(url: str) -> str:
    """A feed URL as stored (https or http, no credentials, allowed by ``core/outbound``); ValidationFailed
    otherwise."""
    not_built("Announcement feeds")


def parse(content: bytes, *, max_items: int = 50) -> list[FeedItem]:
    """Items of an RSS or Atom document (audio enclosures skipped); raises ValueError for anything else."""
    not_built("Announcement feeds")


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"url"}``; ``filters``: optional keywords that an item must contain."""
    not_built("Announcement feeds")


def check(
    db: Session, ref: ExternalCatalogReference, targets: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Fetch (conditionally) and record new items; returns new matches."""
    not_built("Announcement feeds")


__all__ = ["FeedItem", "check", "parse", "prepare", "validate_url"]
