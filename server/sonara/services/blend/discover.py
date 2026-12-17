"""Music new to every participant (decisions §7.6; builder BG): job kind ``discover`` (key ``discover:<blend id>``), rows in
``blend_discoveries``, signals ``discovery_created``."""

from __future__ import annotations

from typing import Any

from sonara.services.blend.jobs import JobContext


def run(ctx: JobContext) -> dict[str, Any]:
    """The ``discover`` job."""
    raise NotImplementedError("BG (generation) builds blend.discover.run")
