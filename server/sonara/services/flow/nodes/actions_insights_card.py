"""The workflow action "Make a statistics card" (Phase 43, decisions §15 and §16, spec 58.46).

The rules are ``actions_insights.py``'s. Cards are about a person's own listening, so only personal workflows make them.
Making one shares nothing: ``services/insights/cards.py`` keeps it as it is now and draws it, and it stands on the person's own
page. The newest hundred that workflows made stay.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sonara.services.flow import expr
from sonara.services.flow.nodes import Field, NodeResult, Option, Produced, node
from sonara.services.flow.nodes.actions_insights import PERIODS, _Action, _errors, _id, _key, _person

if TYPE_CHECKING:
    from sonara.services.flow.nodes.base import Scope
    from sonara.services.flow.runtime import RunContext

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
        Field("notify", "Send the notification", "boolean", default=False, expressions=False,
              help="“Your statistics card is ready”, with your webhooks and quiet hours."),
    )  # fmt: skip
    produces = (Produced("card_id", "text", "Card's id"), Produced("url", "text", "Page"),
                Produced("size_bytes", "bytes", "Size"))  # fmt: skip

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        if config.get("kind") == "blend_numbers" and not config.get("blend_id"):
            problems.append(("blend_id", "Choose a Blend."))
        return problems

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.insights import cards

        user = _person(ctx, config)
        kind = str(config.get("kind") or "top_tracks")
        subject = None
        if kind == "achievement":
            subject = _id(config.get("achievement_id"), "an achievement")
        elif kind == "blend_numbers":
            subject = _id(config.get("blend_id"), "a Blend")
        with _errors():
            card = cards.make(
                ctx.db, user, kind=kind, period={"preset": str(config.get("period") or "last_month")},
                design=expr.to_text(config.get("design")).strip() or None,
                image="svg" if config.get("image") == "svg" else "png",
                subject_id=subject, by="flow", notify=bool(config.get("notify")), key=_key(ctx), actor_id=user.id,
            )  # fmt: skip
        return NodeResult(output={"card_id": str(card.id), "url": card.url, "size_bytes": card.size_bytes})

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        _person(ctx, config)
        kind = str(config.get("kind") or "top_tracks")
        label = next((o.label for o in KINDS if o.value == kind), kind)
        return f"Draw a statistics card: {label.lower()}"
