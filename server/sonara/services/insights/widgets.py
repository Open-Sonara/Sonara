"""Ready-made widgets (decisions §14.1): a question with a title and a way to draw it, for dashboards, reports and
shares. Every builder registers those of its area at import time, next to the dataset they ask::

    widgets.preset(
        "top_artists", "Most played artists", "bar",
        {"dataset": "listening", "metrics": ["plays"], "dimensions": ["artist"], "limit": 10},
        group="listening", description="The ten artists you played most.",
    )

The question says neither a period nor a comparison: those are the dashboard's or the report's. Who may use a preset
follows from the question (its dataset's, metrics' and dimensions' permissions); :func:`available` asks for one person.

:func:`reasons` says why a question can't be drawn in some way. What a stored widget looks like, and everything else
about dashboards, is the dashboards' work.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sonara.core.errors import Forbidden
from sonara.services.insights import registry
from sonara.services.insights.query import datasets, engine
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import InsightsQuery, Period, parse

__all__ = ["MAX_SIZE", "Preset", "all_presets", "available", "get", "preset", "reasons"]

MAX_SIZE = (4, 3)  # columns, rows
_THEIRS = ("period", "compare")  # what the dashboard or report says


@dataclass(frozen=True)
class Preset:
    """``type``: one of ``registry.WIDGET_TYPES``; ``group``: one of ``registry.GROUPS``; ``size``: columns (1 to 4) and
    rows (1 to 3); ``options``: how to draw it, as the widget type has them."""

    key: str
    title: str
    type: str
    query: Mapping[str, Any]
    group: str
    description: str
    size: tuple[int, int] = (2, 1)
    options: Mapping[str, Any] = field(default_factory=dict)

    def question(self, period: Period | None = None, **changes: Any) -> InsightsQuery:
        """What it asks, for a period (default: the engine's, the last 30 days)."""
        asked = {**self.query, **changes}
        return parse(InsightsQuery, asked if period is None else {**asked, "period": period.dump()}, self.key)


_presets: dict[str, Preset] = {}


def preset(
    key: str,
    title: str,
    type: str,
    query: Mapping[str, Any],
    *,
    group: str,
    description: str,
    size: tuple[int, int] = (2, 1),
    options: Mapping[str, Any] | None = None,
) -> Preset:
    """Add a ready-made widget (see the module). A key again must be the same one. Keys are stored in dashboards and
    reports: never rename one. The question itself is checked by ``tests/unit/test_insights_foundation.py``, because its
    dataset may not be imported yet."""
    if type not in registry.WIDGET_TYPES or not registry.WIDGET_TYPES[type].query:
        raise ValueError(f"{key}: {type!r} isn't a widget that shows a question")
    if group not in registry.GROUPS:
        raise ValueError(f"{key}: unknown group {group!r}")
    if not (1 <= size[0] <= MAX_SIZE[0] and 1 <= size[1] <= MAX_SIZE[1]):
        raise ValueError(f"{key}: a widget has 1 to {MAX_SIZE[0]} columns and 1 to {MAX_SIZE[1]} rows")
    if set(_THEIRS) & set(query):
        raise ValueError(f"{key}: the period and the comparison are the dashboard's")
    found = Preset(key, title, type, dict(query), group, description, size, dict(options or {}))
    if _presets.get(key, found) != found:
        raise ValueError(f"the widget {key!r} is registered already")
    _presets[key] = found
    return found


def all_presets() -> list[Preset]:
    """Every one, in the order of the groups and then as they were registered."""
    datasets.load()
    order = list(registry.GROUPS)
    return sorted(_presets.values(), key=lambda p: order.index(p.group))


def get(key: str) -> Preset | None:
    datasets.load()
    return _presets.get(key)


def available(ctx: Context) -> list[Preset]:
    """The ones this person may use."""
    found = []
    for item in all_presets():
        try:
            engine.prepare(ctx, item.question())
        except Forbidden:
            continue
        found.append(item)
    return found


def reasons(type: str, query: InsightsQuery) -> list[str]:
    """Why this question can't be drawn that way, in words for people (none: it can). The question itself has to be one
    the dataset can answer (``engine.prepare``)."""
    kind = registry.WIDGET_TYPES[type]
    if not kind.query:
        return [f"{kind.label} shows no numbers."]
    out = []
    for what, limits, given in (
        ("grouping", kind.dimensions, len(query.dimensions)),
        ("number", kind.metrics, len(query.metrics)),
    ):
        if not limits[0] <= given <= limits[1]:
            out.append(f"{kind.label} takes {_amount(what, *limits)}, not {given}.")
    ds = datasets.get(query.dataset)
    if ds is None:
        return out
    dimensions = [d for key in query.dimensions if (d := ds.dimension(key)) is not None]
    metrics = [m for key in query.metrics if (m := ds.metric(key)) is not None]
    if kind.time and dimensions and dimensions[0].kind != "time":
        out.append(f"{kind.label} runs along time, so its first grouping is days, weeks, months or years.")
    if kind.parts:
        out += [
            f"{kind.label} shows parts of a whole, and {m.label} can't be added up."
            for m in metrics
            if not m.additive
        ]
        out += [f"{kind.label} shows parts of a whole, and one play can count for several of {d.label}."
                for d in dimensions if d.overlaps]  # fmt: skip
    return out


def _amount(what: str, least: int, most: int) -> str:
    if most == 0:
        return f"no {what}"
    amount = f"{least}" if least == most else f"{least} to {most}"
    return f"{amount} {what}{'' if least == most == 1 else 's'}"


# --- the foundation's ---------------------------------------------------------------------------------------------------

preset("listening_calendar", "Listening calendar", "calendar",
       {"dataset": "history_days", "metrics": ["listened_ms"], "dimensions": ["day"]},
       group="listening", description="How long you listened on each day.", size=(4, 1))  # fmt: skip
preset("listening_weekdays", "Days of the week", "bar",
       {"dataset": "history_days", "metrics": ["listened_ms"], "dimensions": ["weekday"]},
       group="time", description="How long you listened on Mondays, Tuesdays and so on.")  # fmt: skip
