"""Shared basics of Sonara Watch: its "not built yet" error, its settings and a page of results."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NoReturn

from sqlalchemy.orm import Session

from sonara.services.collections.base import NotSupported as CollectionsNotSupported
from sonara.services.settings import WatchSettings, get_group


class NotSupported(CollectionsNotSupported):
    """A part of Sonara Watch that isn't built on this server yet (API code ``not_supported``, HTTP 501). A subclass
    of Collections' error, so the passes that already tolerate an unbuilt Collections part (``except NotSupported``)
    tolerate an unbuilt Watch part the same way. Callers of another builder's function handle it honestly: the
    route, node or page says the part is unavailable, never fakes it."""


def not_built(feature: str) -> NoReturn:
    """Raise :class:`NotSupported` for a part of Watch that isn't built yet (``details.feature`` names it)."""
    raise NotSupported(f"{feature} isn't built yet.", details={"feature": feature})


def settings(db: Session) -> WatchSettings:
    """The ``watch`` settings group (validated defaults when nothing is stored)."""
    return get_group(db, "watch", WatchSettings)


@dataclass(slots=True)
class Page[T]:
    """One page of a list, newest or best first; ``next_cursor`` is opaque (``core.pagination``) and None at the end."""

    items: list[T] = field(default_factory=list)
    next_cursor: str | None = None


__all__ = ["NotSupported", "Page", "not_built", "settings"]
