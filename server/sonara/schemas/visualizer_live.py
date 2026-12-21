"""Shapes of ``/visualizer/sessions``, ``/visualizer/overlays`` and an overlay's own page (Phase 44, builder S3). What goes over
the socket is described in ``services/visualizer/live/messages.py``."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from pydantic import Field, model_validator

from sonara.schemas.common import Schema, UTCDateTime, Written

Basis = Literal["measured", "estimated", "stored", "simulated", "none"]


# --- sessions ---------------------------------------------------------------------------------------------------------------


class PlayerOut(Schema):
    """A device that could be followed. ``active``: Sonara Connect's active device, which "automatic" follows. ``live``: its page
    is connected, so there are frames."""

    session: uuid.UUID
    name: str
    device_type: str
    online: bool
    active: bool
    live: bool
    playing: bool
    track_id: uuid.UUID | None
    basis: Basis
    mode: Literal["off", "view", "immersive", "ambient"]
    preset_ref: str | None
    followers: int


class CompanionOut(Schema):
    """Something that follows a player. ``session``: whom it follows now; ``automatic``: whatever plays, not one that was chosen.
    ``same_browser``: a display in the player's own browser."""

    id: uuid.UUID
    role: Literal["display", "overlay", "reader"]
    name: str | None
    session: uuid.UUID | None
    automatic: bool
    same_browser: bool
    since: UTCDateTime
    preset_ref: str | None
    basis: Basis | None
    streams: list[str]
    hz: float
    overlay_id: uuid.UUID | None  # of an overlay
    api_key_id: uuid.UUID | None  # of a program


class SessionsOut(Schema):
    """``limits``: how many of each kind may be connected at once."""

    players: list[PlayerOut]
    companions: list[CompanionOut]
    limits: dict[str, int]
    server_time: UTCDateTime


class DisplayPatch(Written):
    """What to tell a display; only what is there. ``session`` null: whatever plays. ``preset_ref`` null: what the player shows."""

    name: str | None = Field(default=None, min_length=1, max_length=60)
    session: uuid.UUID | None = None
    preset_ref: str | None = Field(default=None, max_length=100)
    brightness: float | None = Field(default=None, ge=0.05, le=1.0)
    reload: bool = False


class EndedOut(Schema):
    ended: int


class ReportIn(Written):
    """What became of the picture on a device, in codes (without a socket)."""

    device_id: uuid.UUID
    client: Literal["web", "desktop", "module"] = "web"
    event: Literal["started", "ended", "preset", "fallback", "slow", "error", "context_lost"]
    preset_ref: str | None = Field(default=None, max_length=100)
    previous_preset_ref: str | None = Field(default=None, max_length=100)
    mode: Literal["view", "immersive", "ambient"] = "view"
    backend: Literal["webgl2", "canvas2d", "lite"] | None = None
    cause: Literal["person", "rule", "rotation", "flow", "theme", "timeline", "fallback"] = "person"
    code: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,40}$")
    seconds: int | None = Field(default=None, ge=0, le=7 * 24 * 3600)


# --- overlays ---------------------------------------------------------------------------------------------------------------


class OverlayIn(Written):
    """``options``: ``services/visualizer/overlays.py`` ``Options``; what is left out has its default."""

    name: str = Field(default="", max_length=100)
    options: dict[str, Any] = Field(default_factory=dict)


class OverlayPatch(Written):
    """``options`` takes the place of all it had."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    options: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _something(self) -> OverlayPatch:
        if self.name is None and self.options is None:
            raise ValueError("send a name, options or both")
        return self


class OverlayOut(Schema):
    """``state``: ``active``; ``off`` with the reason (``server``, ``person``, ``permission``, ``recovery``); ``revoked``: it came
    back with a restored backup and needs a new address. ``url`` needs the server's public address; ``path`` works on this
    server."""

    id: uuid.UUID
    name: str
    state: Literal["active", "off", "revoked"]
    reason: Literal["server", "person", "permission", "recovery"] | None
    options: dict[str, Any]
    path: str | None
    url: str | None
    connected: int  # pages that show it now
    created_at: UTCDateTime
    last_used_on: date | None


class OverlayListOut(Schema):
    items: list[OverlayOut]
    limit: int


# --- an overlay's own page --------------------------------------------------------------------------------------------------


class OverlayPreset(Schema):
    ref: str
    name: str
    flashing: str
    motion: str
    document: dict[str, Any]
    controls: dict[str, Any]


class OverlayPageOut(Schema):
    """Everything the page needs before it connects. ``state`` and ``track`` as in the socket's message ``state``: null when nothing
    plays or it may not be shown."""

    id: uuid.UUID
    name: str
    options: dict[str, Any]
    preset: OverlayPreset
    safety: dict[str, Any]
    state: dict[str, Any] | None
    track: dict[str, Any] | None
    palette: dict[str, Any] | None
    server_time: int
