"""Request bodies of Sonara Blend's notification routes (Phase 42, BA)."""

from __future__ import annotations

from typing import Literal

from pydantic import StrictBool

from sonara.schemas.blend import Body


class BlendNotificationsIn(Body):
    """``PUT /blends/{id}/notifications``: only what is sent changes. A kind set to null follows your preferences."""

    muted: StrictBool | None = None
    kinds: dict[str, StrictBool | None] | None = None


class BlendDigestIn(Body):
    """``PUT /blends/digest``: how Blend notifications reach you (null: the server's default)."""

    frequency: Literal["instant", "daily", "weekly"] | None = None
