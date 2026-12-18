"""The workflow action "Make a statistics card" (Phase 43, decisions §15 and §16, spec 58.46).

**Not connected yet.** It isn't in ``nodes.BUILTIN_MODULES``, so nobody sees it: what it calls
(``services/insights/cards.py``) belongs to the part of Insights that shares statistics. To connect it, :class:`Cards`
has to be that module's ``make`` (or ``_cards`` an adapter to what it has instead) and this module goes into the list.

The rules are ``actions_insights.py``'s. Cards are about a person's own listening, so only personal workflows make them.
Making one shares nothing: it's a picture on the person's own page.
"""

from __future__ import annotations

import importlib
import uuid
from typing import TYPE_CHECKING, Any, Protocol, cast

from sonara.services.flow import expr
from sonara.services.flow.nodes import Field, NodeResult, Option, Produced, node
from sonara.services.flow.nodes.actions_insights import NOTIFY, PERIODS, _Action, _errors, _id, _key, _person

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import User
    from sonara.services.flow.nodes.base import Scope
    from sonara.services.flow.runtime import RunContext

SERVICE = "sonara.services.insights.cards"


class Card(Protocol):
    """What was made: the id of the picture, where the person sees it, and its size."""

    id: uuid.UUID
    url: str
    size_bytes: int


class Cards(Protocol):
    """What this needs of the service."""

    def make(
        self,
        db: Session,
        user: User,
        *,
        kind: str,
        period: dict[str, Any],
        design: str | None,
        image: str,
        subject_id: uuid.UUID | None = None,
        by: str = "user",
        notify: bool = False,
        key: str | None = None,
        actor_id: uuid.UUID | None = None,
    ) -> Card:
        """Draw a card and keep the picture for ``user``. ``kind``: one of :data:`KINDS`. ``period`` as queries take it.
        ``design``: the key of a design Sonara comes with or the id of a saved one (None: the person's usual one).
        ``image``: png or svg. ``subject_id``: the achievement or the Blend it is about. ``key``: the same key gives the
        same card. Refusals are SonaraErrors: nothing to show for this time (Conflict, ``details.reason`` ``empty``), an
        achievement that isn't theirs (NotFound)."""
        ...


def _cards() -> Cards:
    return cast("Cards", importlib.import_module(SERVICE))


# spec 58.40, named like the content builders in services/insights/render/cards.py
KINDS = (
    Option("favorite_track", "Favorite track"), Option("favorite_artist", "Favorite artist"),
    Option("top_tracks", "Top tracks"), Option("top_artists", "Top artists"),
    Option("listening_time", "Listening time"), Option("genre_distribution", "Genres"),
    Option("heatmap", "When you listen"), Option("discovery", "Discoveries"),
    Option("taste_profile", "Taste profile"), Option("achievement", "An achievement"), Option("blend_numbers", "A Blend"),
)  # fmt: skip


@node
class StatisticsCard(_Action):
    type = "action.insights.card"
    label = "Make a statistics card"
    description = "Draws a picture with your statistics and keeps it in Insights. It isn't shared: you do that yourself."  # fmt: skip
    icon = "image"
    scopes: tuple[Scope, ...] = ("personal",)
    fields = (
        Field("kind", "Shows", "select", default="top_tracks", expressions=False, options=KINDS),
        Field("achievement_id", "Achievement", "text", default="{{trigger.achievement_id}}",
              show_if={"field": "kind", "equals": "achievement"}),
        Field("blend_id", "Blend", "blend", show_if={"field": "kind", "equals": "blend_numbers"}),
        Field("period", "Time", "select", default="last_month", expressions=False, options=PERIODS),
        Field("design", "Design", "text", placeholder="ink",
              help="The name of one of Sonara's designs, or the id of yours. Empty: the one you use."),
        Field("image", "Format", "select", default="png", expressions=False,
              options=(Option("png", "PNG picture"), Option("svg", "SVG picture"))),
        NOTIFY,
    )  # fmt: skip
    produces = (Produced("card_id", "text", "Card's id"), Produced("url", "text", "Page"),
                Produced("size_bytes", "bytes", "Size"))  # fmt: skip

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        if config.get("kind") == "blend_numbers" and not config.get("blend_id"):
            problems.append(("blend_id", "Choose a Blend."))
        return problems

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        user = _person(ctx, config)
        kind = str(config.get("kind") or "top_tracks")
        subject = None
        if kind == "achievement":
            subject = _id(config.get("achievement_id"), "an achievement")
        elif kind == "blend_numbers":
            subject = _id(config.get("blend_id"), "a Blend")
        with _errors():
            card = _cards().make(
                ctx.db, user, kind=kind, period={"preset": str(config.get("period") or "last_month")},
                design=expr.to_text(config.get("design")).strip() or None, image=str(config.get("image") or "png"),
                subject_id=subject, by="flow", notify=bool(config.get("notify")), key=_key(ctx), actor_id=user.id,
            )  # fmt: skip
        return NodeResult(output={"card_id": str(card.id), "url": card.url, "size_bytes": card.size_bytes})

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        _person(ctx, config)
        kind = str(config.get("kind") or "top_tracks")
        label = next((o.label for o in KINDS if o.value == kind), kind)
        return f"Draw a statistics card: {label.lower()}"
