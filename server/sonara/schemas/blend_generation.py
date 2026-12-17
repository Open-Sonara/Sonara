"""What the routes for making playlists accept (``api/v1/blends_generation.py``, Phase 42). The rules themselves are validated
by ``services/blend/config.py``, which also writes the messages."""

from __future__ import annotations

import uuid
from typing import Any, Self

from pydantic import Field, StrictBool, model_validator

from sonara.schemas.blend import Body


class GenerateIn(Body):
    """``preview``: make a playlist only to look at. Only then may ``mode``, ``weighting`` and ``rules`` (what differs from
    the Blend's own) be sent: the Blend's playlist always follows its saved settings."""

    preview: StrictBool = False
    mode: str | None = Field(default=None, max_length=32)
    weighting: str | None = Field(default=None, max_length=32)
    rules: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _only_for_previews(self) -> Self:
        if not self.preview and self.changes:
            raise ValueError("save the new settings first, or ask for a preview")
        return self

    @property
    def changes(self) -> dict[str, Any]:
        return {
            name: value
            for name, value in (("mode", self.mode), ("weighting", self.weighting), ("rules", self.rules))
            if value is not None
        }


class SnapshotSave(Body):
    """``snapshot_id``: an older playlist to keep (left out: the current one, as it is now)."""

    title: str | None = Field(default=None, max_length=200)
    snapshot_id: uuid.UUID | None = None


class PlaylistSave(Body):
    name: str | None = Field(default=None, min_length=1, max_length=200)


class DiscoveryReject(Body):
    """``for_blend``: it isn't offered here again. ``for_me``: nor suggested to you anywhere in Sonara."""

    for_blend: StrictBool = True
    for_me: StrictBool = False

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not (self.for_blend or self.for_me):
            raise ValueError("say whether it's for the Blend, for you, or both")
        return self


class KeepIn(Body):
    """``remove`` (when turning it off): delete the playlist (it goes to your recycle bin). Otherwise it stays as an
    ordinary playlist."""

    keep: StrictBool
    remove: StrictBool = False
