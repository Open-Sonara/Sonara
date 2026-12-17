"""What the taste routes of Sonara Blend take (``api/v1/blends_taste.py``; Phase 42)."""

from __future__ import annotations

from pydantic import Field, StrictBool, model_validator

from sonara.schemas.blend import Body
from sonara.services.blend.config import Sharing
from sonara.services.blend.taste.exchange import DEFAULT_DAYS, MAX_DAYS


class TasteIncludes(Body):
    """What goes into the document. Everything that isn't said stays out."""

    artists: StrictBool = False
    tracks: StrictBool = False
    genres: StrictBool = False  # with moods, languages, decades and sound
    history: StrictBool = False  # what they played; off: only likes, ratings and choices
    historical: StrictBool = False  # also from more than 12 months ago
    explicit_preference: StrictBool = False

    @model_validator(mode="after")
    def _something(self) -> TasteIncludes:
        if not (self.artists or self.tracks or self.genres):
            raise ValueError("choose at least one of artists, tracks and genres")
        return self

    def sharing(self) -> Sharing:
        """As switches: what the document can't hold anyway is off in its ``consent``."""
        off = dict.fromkeys(Sharing.model_fields, False)
        return Sharing(**{**off, **self.model_dump()})


class TasteExportIn(Body):
    """``days``: how long the document is valid; after that no Sonara reads it."""

    include: TasteIncludes
    days: int = Field(default=DEFAULT_DAYS, ge=1, le=MAX_DAYS)
