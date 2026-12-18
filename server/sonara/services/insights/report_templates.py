"""The built-in report templates: the examples of spec 58.38, each ready to be made, changed or scheduled.

They are built like the dashboards' (``dashboard_templates.py``): a widget over data this server doesn't have, or that isn't for
this person, is left out with the reason; a template of which nothing is left says why. The spec's questions are kept as they
are, with what helps to read the answer beside them (how many in all, how it went over time).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sonara.services.insights.dashboard_templates import Built, Slot, ask, fill
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Period
from sonara.services.insights.widgets import Frame

__all__ = ["TEMPLATES", "ReportTemplate", "build", "get"]

MONTHLY: Mapping[str, Any] = {"mode": "monthly", "time": "06:00", "day_of_month": 1}
WEEKLY: Mapping[str, Any] = {"mode": "weekly", "time": "06:00", "days": ["mon"]}
YEARLY: Mapping[str, Any] = {"mode": "yearly", "time": "06:00", "day_of_month": 1, "month": 1}


@dataclass(frozen=True)
class ReportTemplate:
    """``schedule``: what it suggests when somebody lets it run by itself. ``period`` None: what had just ended."""

    key: str
    name: str
    description: str
    slots: tuple[Slot, ...]
    period: str | None = None
    compare: str | None = "previous"
    schedule: Mapping[str, Any] = field(default_factory=lambda: dict(MONTHLY))


def _where(*conditions: tuple[str, str, Any]) -> dict[str, Any]:
    found = [{"field": f, "op": op, "value": value} for f, op, value in conditions]
    return found[0] if len(found) == 1 else {"all": found}


L = "listening"
_NIGHTCORE = _where(("version_type", "eq", "nightcore"), ("network", "eq", "remote"))
_WEEKEND = _where(("weekday", "in", ["6", "7"]))
_UNHEARD = _where(("lossless", "eq", True), ("played", "eq", False))
_VIDEOS = _where(("media_kind", "eq", "video"), ("provider", "eq", "s3"))
_BLEND = _where(("source_kind", "eq", "blend"))

TEMPLATES: tuple[ReportTemplate, ...] = (
    ReportTemplate(
        "nightcore_remote", "Top 20 nightcore tracks listened to remotely",
        "The nightcore versions you played most away from home.",
        (
            Slot("Top 20 nightcore tracks", "table", (ask(L, "plays listened_ms", "track", limit=20, sort="plays",
                                                          filters=_NIGHTCORE),), (4, 2)),
            Slot("Nightcore listened to remotely", "stat", (ask(L, "listened_ms plays", filters=_NIGHTCORE),), (2, 1)),
        ),
    ),
    ReportTemplate(
        "weekend_genres", "Most discovered genres during weekends",
        "Which genres your discoveries on Saturdays and Sundays belong to.",
        (
            Slot("Genres discovered at weekends", "bar", (ask("discovery", "tracks", "genre", limit=15, filters=_WEEKEND),), (4, 1)),
            Slot("Tracks discovered at weekends", "stat", (ask("discovery", "tracks artists", filters=_WEEKEND),)),
        ),
    ),
    ReportTemplate(
        "lossless_unheard", "Lossless tracks that have never been played",
        "Lossless recordings in the library that you haven't played yet.",
        (
            Slot("Lossless tracks never played", "table", (ask("library", "tracks", "track", limit=100, filters=_UNHEARD),
                                                           ask("library", "tracks", "album", limit=100, filters=_UNHEARD)), (4, 2)),
            Slot("How many", "stat", (ask("library", "tracks", filters=_UNHEARD),), (1, 1)),
            Slot("By artist", "bar", (ask("library", "tracks", "artist", limit=15, filters=_UNHEARD),)),
        ),
        compare=None,
    ),
    ReportTemplate(
        "video_bandwidth", "S3 bandwidth consumed by music videos",
        "How much your object storage sent for music videos.",
        (
            Slot("Sent for music videos", "line", (ask("traffic", "bytes", "day", filters=_VIDEOS),
                                                   ask("traffic", "bytes", "day", filters=_where(("category", "eq", "video")))),
                 (4, 1)),
            Slot("In all", "stat", (ask("traffic", "bytes", filters=_VIDEOS),
                                    ask("traffic", "bytes", filters=_where(("category", "eq", "video")))), (1, 1)),
            Slot("By location", "bar", (ask("traffic", "bytes", "location", limit=10, filters=_VIDEOS),
                                        ask("traffic", "bytes", "location", limit=10,
                                            filters=_where(("category", "eq", "video"))))),
        ),
    ),
    ReportTemplate(
        "blend_artists", "Artists discovered through Blend",
        "The artists you first heard in a Blend during the last year.",
        (
            Slot("Artists discovered through Blend", "table", (ask("discovery", "tracks plays", "artist", limit=100, filters=_BLEND),
                                                               ask("discovery", "tracks", "artist", limit=100, filters=_BLEND)), (4, 2)),
            Slot("How many artists", "stat", (ask("discovery", "artists", filters=_BLEND),), (1, 1)),
            Slot("Over the year", "line", (ask("discovery", "artists", "month", filters=_BLEND),
                                           ask("discovery", "tracks", "month", filters=_BLEND))),
        ),
        period="last_year", schedule=YEARLY,
    ),
    ReportTemplate(
        "provider_completion", "Recommendation providers with the highest completion rates",
        "Whose recommendations you hear to the end.",
        (
            Slot("Heard to the end, by provider", "table", (
                ask("recommendations", "completion_rate played completed", "provider", limit=20, sort="completion_rate"),
                ask("recommendations", "completion_rate", "provider", limit=20, sort="completion_rate"),
            ), (4, 1)),
            Slot("Offered and played", "bar", (ask("recommendations", "offered played", "provider", limit=10),)),
        ),
        period="last_90",
    ),
)  # fmt: skip


def get(key: str) -> ReportTemplate | None:
    return next((t for t in TEMPLATES if t.key == key), None)


def build(ctx: Context, template: ReportTemplate) -> Built:
    """The template's definition for this person, and what had to be left out."""
    period = Period.model_validate({"preset": template.period}) if template.period else None
    frame = Frame(period or Period(preset="last_month"))
    out = Built({"widgets": []})
    if period is not None:
        out.config["period"] = period.dump()
    if template.compare is not None:
        out.config["compare"] = template.compare
    for number, slot in enumerate(template.slots, 1):
        widget, reason, forbidden = fill(ctx, slot, frame, f"w{number}")
        if widget is None:
            out.left_out.append({"title": slot.title, "reason": reason})
            out.forbidden = out.forbidden or forbidden
        else:
            out.widgets.append(widget)
    out.config["widgets"] = out.widgets
    return out
