"""What requests to ``api/v1/blends_library.py`` may send (Phase 42, builder BL): collections of a Blend, its watchlist,
missing music and covers. Answers are objects built in the router: what a person sees depends on who asks."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import Field, StrictBool, model_validator

from sonara.schemas.blend import Body
from sonara.services.blend.library import ROLES

__all__ = [
    "ArtworkIn",
    "BlendCollectionIn",
    "BlendDesignIn",
    "BlendSaveIn",
    "KeysIn",
    "WatchlistIn",
]

MAX_KEYS = 200
Key = Annotated[str, Field(min_length=3, max_length=200)]
Keys = Annotated[list[Key], Field(min_length=1, max_length=MAX_KEYS)]


class BlendCollectionIn(Body):
    """Make a collection for ``role``, or link one of the owner's own (``collection_id``). ``albums``, ``artists`` and
    ``genre`` need what they are about."""

    role: str = Field(max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    collection_id: uuid.UUID | None = None
    album_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    genre_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one(self) -> BlendCollectionIn:
        if self.role not in ROLES:
            raise ValueError(f"role: one of {', '.join(ROLES)}")
        about = {"albums": self.album_id, "artists": self.artist_id, "genre": self.genre_id}
        if self.collection_id is not None and (self.name is not None or any(about.values())):
            raise ValueError(
                "a collection you link keeps its name and contents: send only role and collection_id"
            )
        if any(value is not None for role, value in about.items() if role != self.role):
            raise ValueError("album_id, artist_id and genre_id belong to the roles albums, artists and genre")
        return self


class KeysIn(Body):
    """Recording keys (``key`` of a track anywhere in the Blend)."""

    keys: Keys


class BlendSaveIn(Body):
    """Save recordings to one of your own collections, or to a new one called ``name`` (without either: called like the
    Blend)."""

    keys: Keys
    collection_id: uuid.UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _one(self) -> BlendSaveIn:
        if self.collection_id is not None and self.name is not None:
            raise ValueError("send collection_id or name, not both")
        return self


class WatchlistIn(Body):
    mode: Literal["off", "suggest", "wishlist", "ask", "auto"]


class ArtworkIn(Body):
    """Any of them. ``mode``: ``auto`` (the mosaic), ``generated`` (``layout``) or ``template`` (``design_id``: one of
    your designs, which the Blend gets a copy of; without it the design it has). ``show_title``: the Blend's name on the
    cover."""

    mode: Literal["auto", "generated", "template"] | None = None
    layout: Literal["mosaic", "initials", "artists", "gradient"] | None = None
    show_title: StrictBool | None = None
    design_id: uuid.UUID | None = None


class BlendDesignIn(Body):
    """A cover design file (``format`` ``sonara.blend_artwork``), as templates of the kind ``blend_artwork`` hold it."""

    content: dict[str, Any]
    name: str | None = Field(default=None, min_length=1, max_length=100)
