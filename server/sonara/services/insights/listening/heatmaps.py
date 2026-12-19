"""When somebody listens (spec 58.7): seven ways to lay out the clock and the calendar, for everything or for one artist, album,
track, genre or device.

A cell is a row of an ordinary answer. What is behind it is the page's filter and the cell's (``drill``) together: its plays
(``GET /insights/history``), its tracks (``POST /insights/items``) and a playlist of them.

A month or weekday the period doesn't have, or that was over before the first known play, has no cell: nothing is known about
it, and 0 would say otherwise. ``days`` tells how often each weekday, month… was there, because five Mondays have more plays than
four.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sonara.core.errors import ValidationFailed
from sonara.services.insights.listening import asking
from sonara.services.insights.listening.asking import Asked, Page
from sonara.services.insights.listening.measures import METRICS
from sonara.services.insights.listening.reading import DAILY
from sonara.services.insights.query import periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Value

__all__ = ["DEFAULT_PERIOD", "KINDS", "heatmap"]

# What each is called, and its dimensions
KINDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "hour_weekday": ("Hours and weekdays", ("weekday", "hour")),
    "hour": ("Hours of the day", ("hour",)),
    "weekday": ("Weekdays", ("weekday",)),
    "day_of_month": ("Days of the month", ("day_of_month",)),
    "month": ("Months of the year", ("month_of_year",)),
    "calendar": ("Calendar", ("day",)),
    "years": ("Months and years", ("year", "month_of_year")),
}
DEFAULT_PERIOD = {
    "calendar": "last_365",
    "years": "lifetime",
}  # the others: the one the person's pages open with
MEASURES = ("listened_ms", "plays", "starts", "completed", "skips", "completion_rate", "skip_rate", "unique_tracks",
            "unique_artists")  # fmt: skip
BUSIEST = 3


def heatmap(ctx: Context, asked: Asked, kind: str, *, metric: str = "listened_ms") -> dict[str, Any]:
    if kind not in KINDS:
        raise ValidationFailed({"kind": [f"there are {', '.join(KINDS)}"]})
    if metric not in MEASURES:
        raise ValidationFailed({"metric": [f"there are {', '.join(MEASURES)}"]})
    label, dimensions = KINDS[kind]
    labels = {m.key: m.label for m in METRICS}

    def build(page: Page) -> Mapping[str, Any]:
        metrics = list(dict.fromkeys((metric, "plays", "listened_ms")))
        found = page.ask(page.question(metrics, dimensions))
        daily = [d for d in dimensions if d in (*DAILY, *periods.GRAINS)]
        there = page.read.calendar(page.plays(), daily) if daily else {}
        if daily:
            found["rows"] = [
                r for r in found["rows"] if _ids(r, daily) in there or r["values"]["plays"]["value"]
            ]
        return {
            "kind": kind, "label": label, "kinds": [{"id": k, "label": name} for k, (name, _) in KINDS.items()],
            "metric": metric, "metrics": [{"id": m, "label": labels[m]} for m in MEASURES], "answer": found,
            "busiest": _busiest(found["rows"], metric),
            "days": [{"keys": dict(zip(daily, ids, strict=True)), "days": days} for ids, (days, _) in sorted(there.items())]
            if kind != "calendar" else [],
            "request": page.request(),
        }  # fmt: skip

    return asking.answer(ctx, "heatmap", asked, build, also=(kind, metric))


def _ids(row: Mapping[str, Any], dimensions: list[str]) -> tuple[str, ...]:
    return tuple(row["keys"][d]["id"] for d in dimensions)


def _busiest(rows: list[dict[str, Any]], metric: str) -> list[dict[str, Any]]:
    """The cells with the most. A rate says little about a cell with few plays, so it is ranked among the others only."""
    known = [r for r in rows if all(key["id"] is not None for key in r["keys"].values())]

    def value(row: dict[str, Any], key: str) -> Value:
        return row["values"][key]["value"] or 0

    return sorted((r for r in known if value(r, metric)), key=lambda r: (value(r, metric), value(r, "plays")),
                  reverse=True)[:BUSIEST]  # fmt: skip
