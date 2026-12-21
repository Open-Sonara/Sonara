"""What the look of Sonara a person chose says about the Visualizer (``components.now_playing.visualizer_*`` of a theme): the
preset it starts with, where colors come from and how presets change. It counts where the person set nothing themselves.

A theme names a preset that comes with Sonara, or a template in its ``suggests``. Installing a theme installs no template for
anybody, so that one counts once the person has it, or somebody here shares it; until then ``suggested`` names it and a page
can offer it.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Theme, User, VisualizerPreset
from sonara.services import themes
from sonara.services.visualizer import catalog, presets, refs

__all__ = ["Look", "chosen", "of"]


@dataclass(frozen=True, slots=True)
class Look:
    """``theme`` None: Sonara's own look, which sets nothing."""

    theme: str | None = None
    preset: str | None = None
    suggested: str | None = None
    palette: str | None = None
    transition: str | None = None


def chosen(user: User) -> str | None:
    """The id of the theme this person uses."""
    return user.preferences.theme_id if user.preferences is not None else None


def of(db: Session, user: User, theme_id: str | None = None) -> Look:
    """``theme_id``: another one than theirs (the one a device shows)."""
    wanted = theme_id or chosen(user)
    theme = db.get(Theme, wanted) if wanted else None
    if theme is None or not theme.enabled:
        return Look()
    shown = themes.components(theme).get("now_playing") or {}
    named, preset, suggested = shown.get("visualizer_preset"), None, None
    if isinstance(named, str) and named.startswith(refs.builtin("")):
        preset = named if catalog.builtin(named.partition(":")[2]) is not None else None
    elif isinstance(named, str):
        row = VisualizerPreset
        stmt = (
            select(row.id)
            .where(row.ref == named, presets.visible(user))
            .order_by((row.user_id == user.id).desc())
        )
        found = db.scalar(stmt.limit(1))
        preset, suggested = (
            refs.to_row(found) if found is not None else None,
            named if found is None else None,
        )
    return Look(
        theme.id, preset, suggested, shown.get("visualizer_palette"), shown.get("visualizer_transition")
    )
