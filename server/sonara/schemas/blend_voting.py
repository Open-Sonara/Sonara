"""What people send to vote, leave things out, suggest and curate in a Blend (Phase 42, builder BV). The answers are the
objects ``api/v1/blends_voting.py`` describes."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StringConstraints, model_validator

from sonara.schemas.blend import Body

Key = Annotated[str, StringConstraints(min_length=3, max_length=80)]
NoteText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class FeedbackIn(Body):
    """``value`` null takes it back. ``anonymous``: without the person's name; it then counts with the next update.
    ``apply_globally``: once, for the person's own recommendations too."""

    recording_key: Key
    aspect: Literal["reaction", "steer", "veto", "approval"]
    value: Literal["like", "love", "dislike", "skip", "more", "less", "veto", "approve", "reject"] | None = (
        None
    )
    anonymous: StrictBool = False
    apply_globally: StrictBool = False


class ExclusionIn(Body):
    """``for``: ``me`` (the person's own, nobody else sees it) or ``blend`` (needs ``configure``). ``ref``: a recording
    key; a song's id or the key of one of its recordings; an artist's or genre's id; a language code; a version type.
    Nothing for ``explicit``. ``until``: the last day it counts; null: always."""

    kind: Literal["recording", "work", "artist", "genre", "language", "version_type", "explicit"]
    ref: str | None = Field(default=None, max_length=120)
    scope: Literal["me", "blend"] = Field(default="me", alias="for")
    until: date | None = None


class SuggestionIn(Body):
    """``replaces_key``: suggest the recording as another version of this track of the playlist."""

    recording_key: Key
    replaces_key: Key | None = None
    note: NoteText | None = None
    hide_name: StrictBool = False


class DecisionIn(Body):
    """Only for Blends that vote on suggestions: cast the vote without the person's name."""

    anonymous: StrictBool = False


class CuratedIn(Body):
    """``position``: where in the added tracks (0 is the first); null: at the end."""

    recording_keys: list[Key] = Field(min_length=1, max_length=100)
    position: int | None = Field(default=None, ge=0, le=1000)
    note: NoteText | None = None
    hide_name: StrictBool = False


class OrderIn(Body):
    """The whole order of the added tracks, as the person sees them."""

    expected_version: int
    order: list[Key] = Field(max_length=500)


class CuratedUpdate(Body):
    """At least one. ``note`` null removes it."""

    note: NoteText | None = None
    hide_name: StrictBool | None = None

    @model_validator(mode="after")
    def _something(self) -> CuratedUpdate:
        if not self.model_fields_set:
            raise ValueError("say what to change")
        if "hide_name" in self.model_fields_set and self.hide_name is None:
            raise ValueError("hide_name is true or false")
        return self


class PinIn(Body):
    hide_name: StrictBool = False


class NoteIn(Body):
    text: NoteText


class PlaylistIn(Body):
    """``share_with``: participants by member id (people with an account whose name is shown in the Blend)."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    description: str = Field(default="", max_length=2000)
    share_with: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    role: Literal["viewer", "collaborator"] = "viewer"
