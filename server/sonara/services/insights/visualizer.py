"""The dataset ``visualizer_usage`` (Phase 44, Sonara Visualizer): which pictures a person watched and for how long, by day. Only
for people who switched that on (Visualizer, Settings, Privacy), while the server allows it; for everybody else there is nothing
in it, and it isn't offered.

It holds a day, a preset, how often it was opened and for how many seconds: no song, no device, no time of day. What the server
counts about pictures that failed is in the dataset ``server`` and names nobody."""

from __future__ import annotations

from datetime import date
from typing import ClassVar

from sqlalchemy import func, select

from sonara.models import VisualizerUsage
from sonara.services.insights.infrastructure.cells import DAY_WEEK_MONTH, Cell, Cells, Found, Measure, total
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Dataset, Dimension, Label, Metric, Plan, register
from sonara.services.insights.widgets import preset

__all__ = ["VisualizerNumbers"]

GONE = "A preset that isn't there any more"


class VisualizerNumbers(Cells):
    key = "visualizer_usage"
    label = "Visualizer"
    description = "Which pictures you watched and for how long, counted since you switched that on in the Visualizer's settings."
    dynamic = True
    metrics = (
        Metric("shown_ms", "Time watched", "ms", description="How long a picture was on your screens."),
        Metric("opened", "Times shown", description="How often a picture was opened or came up."),
        Metric("presets", "Different presets", additive=False, zero=True,
               description="How many different presets you watched."),
    )  # fmt: skip
    dimensions = (*DAY_WEEK_MONTH, Dimension("preset", "Preset", "choice"))
    measures: ClassVar[dict[str, Measure]] = {
        "shown_ms": total("shown_ms"),
        "opened": total("opened"),
        "presets": lambda sums: sum(1 for name in sums if name.startswith("preset:")),
    }

    def for_context(self, ctx: Context) -> Dataset | None:
        from sonara.services.visualizer import config, preferences

        counted = config.settings(ctx.db).usage_statistics
        return self if counted and preferences.get(ctx.db, ctx.user).privacy.usage else None

    def recorded_until(self, ctx: Context) -> date:
        return ctx.today  # days are the person's own here

    def first_day(self, ctx: Context) -> date | None:
        table = VisualizerUsage
        return ctx.db.scalar(select(func.min(table.day)).where(table.user_id == ctx.user_id))

    def version(self, ctx: Context) -> str:
        """Deleting the numbers must show at once."""
        table = VisualizerUsage
        found = ctx.db.execute(
            select(func.count(), func.max(table.day), func.sum(table.seconds), func.sum(table.starts))
            .where(table.user_id == ctx.user_id)
        ).one()  # fmt: skip
        return ":".join(str(v) for v in found)

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        from sonara.services.visualizer import presets

        table = VisualizerUsage
        rows = ctx.db.execute(
            select(table.day, table.preset_ref, table.starts, table.seconds)
            .where(table.user_id == ctx.user_id, table.day >= since, table.day <= until)
            .order_by(table.day, table.preset_ref)
        ).tuples().all()  # fmt: skip
        labels: dict[tuple[str, str], Label] = {}
        if "preset" in keys:
            refs = {ref for _, ref, _, _ in rows}
            names = presets.brief(ctx.db, ctx.user, refs)
            for ref in refs:
                brief = names.get(ref)
                labels["preset", ref] = Label(brief.name, brief.preview_url) if brief else Label(GONE)
        cells = [Cell(day, {"preset": ref}, {"shown_ms": seconds * 1000, "opened": starts, f"preset:{ref}": 1})
                 for day, ref, starts, seconds in rows]  # fmt: skip
        return Found(cells, labels=labels)


register(VisualizerNumbers())
preset("visualizer_watched", "Pictures you watched", "bar",
       {"dataset": "visualizer_usage", "metrics": ["shown_ms"], "dimensions": ["preset"], "limit": 10},
       group="listening", description="The Visualizer's presets you watched the longest.")  # fmt: skip
preset("visualizer_time", "Time with the Visualizer", "line",
       {"dataset": "visualizer_usage", "metrics": ["shown_ms"], "dimensions": ["day"]},
       group="listening", description="How long the Visualizer was on your screens on each day.", size=(4, 1))  # fmt: skip
