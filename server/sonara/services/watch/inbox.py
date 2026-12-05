"""WD: the Discovery Inbox (§53.26): one aggregated, per-person view over the sources in :data:`SOURCES` (each an
``InboxSource``: ``(db, user, *, since, limit) -> list[InboxItem]``; a source raising NotSupported is skipped and
named in ``unavailable``) plus Collections review (acquisition opportunities and approvals, adapted by WD). Decisions
(dismiss, snooze, ignore, done) live in ``watch_inbox_state`` by stable ``item_key`` (WX19). Every action calls the
existing service, which checks permissions again; restrictions apply (WX22); reasons are the owner's only (WX37).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import Page, not_built
from sonara.services.watch.types import InboxItem

# (module under sonara.services.watch, function): the sources, in this order
SOURCES = (
    ("changes", "inbox_items"),  # WR: announcements, new releases, additions, older releases, upcoming
    ("targets", "inbox_items"),  # WS: label releases, versions, search matches, feed announcements
    ("collaborations", "inbox_items"),  # WS: collaborations, proposed collaborators
    ("videos", "inbox_items"),  # WM
    ("playlists", "inbox_items"),  # WM
    ("schedule", "inbox_items"),  # WE: monitoring issues, enrollment proposals
)
Decision = Literal["dismiss", "snooze", "ignore", "done", "restore"]


@dataclass(slots=True)
class InboxFilters:
    kinds: list[str] = field(default_factory=list)  # INBOX_KINDS
    state: Literal["open", "snoozed", "dismissed", "ignored", "done", "all"] = "open"
    sort: Literal["chronological", "relevance"] | None = None  # None: the person's default
    artist_id: uuid.UUID | None = None
    since: datetime | None = None
    q: str | None = None


@dataclass(slots=True)
class InboxPage:
    items: list[InboxItem] = field(default_factory=list)
    next_cursor: str | None = None
    counts: dict[str, int] = field(default_factory=dict)  # open items per kind
    unavailable: list[str] = field(default_factory=list)  # sources not built or failing


def items(
    db: Session, user: User, filters: InboxFilters, *, limit: int = 50, cursor: str | None = None
) -> InboxPage:
    """``GET /watch/discoveries``."""
    not_built("The Discovery Inbox")


def item(db: Session, user: User, item_key: str) -> InboxItem:
    """``GET /watch/discoveries/{item_key}`` (NotFound when it isn't the person's)."""
    not_built("The Discovery Inbox")


def decide(db: Session, user: User, item_key: str, decision: Decision, *,
           snooze_until: datetime | None = None) -> InboxItem:  # fmt: skip
    """``POST /watch/discoveries/{item_key}/dismiss|snooze|ignore|done|restore``."""
    not_built("The Discovery Inbox")


def act(
    db: Session, user: User, item_key: str, action: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """``POST /watch/discoveries/{item_key}/approve`` and the other ``INBOX_ACTIONS``: call the existing service
    (acquire, wishlist, monitor, add to playlist …); returns its result."""
    not_built("The Discovery Inbox")


def bulk(db: Session, user: User, item_keys: list[str], action: str,
         params: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """``POST /watch/discoveries/actions``: one action on up to 100 items: ``{done: [keys], failed: [{key,
    error}]}``."""
    not_built("The Discovery Inbox")


def page(items_: list[InboxItem], next_cursor: str | None) -> Page[InboxItem]:
    """A plain page of items (helper for sources and tests)."""
    return Page(items=items_, next_cursor=next_cursor)


__all__ = [
    "SOURCES",
    "Decision",
    "InboxFilters",
    "InboxPage",
    "act",
    "bulk",
    "decide",
    "item",
    "items",
    "page",
]
