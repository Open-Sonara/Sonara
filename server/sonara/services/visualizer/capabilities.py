"""What this server offers a person of the Visualizer (``GET /visualizer/capabilities``): pages show only what is here.

A part says itself whether it's there, so nothing is offered that isn't built or that an administrator switched off::

    @capabilities.provides("stored_analysis")
    def _stored(db: Session, user: User) -> bool:
        return config.settings(db).stored_analysis and ffmpeg.available()

A part nobody provides is off.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.visualizer import catalog, config, documents, registry

__all__ = ["PARTS", "of", "provides"]

# stored_analysis: the server prepares the sound of a song · displays: another screen can follow a player · overlays: pages
# for streaming software · external_streams: programs with a key can follow · lights: there is one this person may use ·
# usage: this person may have the presets they use counted
PARTS = ("stored_analysis", "displays", "overlays", "external_streams", "lights", "usage")
Provider = Callable[[Session, User], bool]
_providers: dict[str, Provider] = {}


def provides(part: str) -> Callable[[Provider], Provider]:
    if part not in PARTS:
        raise ValueError(f"unknown part {part!r}")

    def register(fn: Provider) -> Provider:
        if part in _providers:
            raise RuntimeError(f"{part} is provided twice")
        _providers[part] = fn
        return fn

    return register


def of(db: Session, user: User) -> dict[str, Any]:
    """Everything a page needs to know before it shows anything."""
    from sonara.services.visualizer import theming

    registry.load()
    look = theming.of(db, user)
    server, cat = config.settings(db), catalog.catalog()
    can_edit = user.has_permission(registry.USE)
    return {
        **{part: part in _providers and _providers[part](db, user) for part in PARTS},
        "can_edit": can_edit,
        "can_manage": user.has_permission(registry.MANAGE),
        "formats": {"preset": documents.VERSION, "catalog": cat.version, "catalog_etag": catalog.etag()},
        "default_preset": catalog.default_ref(),
        # with their names, so a list of presets needs nothing of the engine
        "categories": [{"id": key, "label": str(c.get("label") or key), "description": str(c.get("description") or "")}
                       for key, c in cat.categories.items()],
        "limits": {"max_hz": server.max_hz, "max_presets": server.max_presets, "max_images": server.max_images,
                   "document": dict(cat.limits)},
        "theme": {"theme": look.theme, "preset": look.preset, "suggested": look.suggested, "palette": look.palette,
                  "transition": look.transition},
    }  # fmt: skip
