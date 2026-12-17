"""Getting music a Blend found (decisions §11.2, §11.3; builder BL). Always as the person who asks, with their permission,
limits and quality rules, through Sonara's existing requests."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from sonara.models import Blend, BlendDiscovery, User


@dataclass(frozen=True)
class Requested:
    """What became of a request. ``id``: the acquisition request, the wishlist entry or the track that is there."""

    state: Literal["requested", "already_requested", "wishlist", "in_library"]
    id: uuid.UUID | None = None


def request(db: Session, blend: Blend, discovery: BlendDiscovery, user: User) -> Requested:
    """Ask for a discovery that isn't in the library (someone without ``acquisition.request`` gets a wishlist entry)."""
    raise NotImplementedError("BL (library) builds blend.acquire.request")
