"""The dataset ``history_days``: plays and listening time per day, from the day rollups alone.

It is what the Overview opens with and the smallest real example of a dataset: it reads one function of the history
reader (``timemachine.history.days``), which answers from rollups where they are built and from the plays themselves
otherwise, and groups the days in memory (a person has a few thousand at most).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from datetime import date, timedelta

from sonara.core.errors import ValidationFailed
from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Item,
    Items,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)
from sonara.services.timemachine import history
from sonara.services.timemachine.history import DayTotals, RecordingRow
from sonara.services.timemachine.keys import NATIVE

__all__ = ["WEEKDAYS", "HistoryDays"]

WEEKDAYS = (("1", "Monday"), ("2", "Tuesday"), ("3", "Wednesday"), ("4", "Thursday"), ("5", "Friday"),
            ("6", "Saturday"), ("7", "Sunday"))  # fmt: skip
ORIGINS = (("sonara", "Played in Sonara"), ("imported", "Imported"))
MAX_STRETCHES = 40  # "every Monday of a year" is 52 separate days: too many single reads


class HistoryDays(Dataset):
    key = "history_days"
    label = "Listening per day"
    description = "Plays and listening time of each day, from your whole history."
    listening = True
    evidence = "plays"
    has_items = True
    metrics = (
        Metric("listened_ms", "Listening time", "ms"),
        Metric("plays", "Plays"),
        Metric("starts", "Starts"),
        Metric("completed", "Completed plays"),
        Metric("skips", "Skips"),
        # a day with both native and imported plays counts for both origins, so they don't add up
        Metric("active_days", "Active days", "days", additive=False, zero=True),
        Metric("average_per_active_day", "Average per active day", "ms", additive=False),
    )
    dimensions = (
        Dimension("day", "Day", "time", grain="day"),
        Dimension("week", "Week", "time", grain="week"),
        Dimension("month", "Month", "time", grain="month"),
        Dimension("quarter", "Quarter", "time", grain="quarter"),
        Dimension("year", "Year", "time", grain="year"),
        Dimension("weekday", "Weekday", "cyclic", values=WEEKDAYS),
        Dimension("origin", "Where it was played", "choice", values=ORIGINS),
    )

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return plan.span.days

    def run(self, ctx: Context, plan: Plan) -> Table:
        groups: dict[tuple[str | None, ...], _Sum] = defaultdict(_Sum)
        if not plan.dimensions:
            groups[()] = _Sum()
        known = total = 0
        for row in self._days(ctx, plan):
            total += row.events
            known += row.events - row.unknown_duration
            ids = tuple(_value(ctx, row, key) for key in plan.dimensions)
            if all(ids[plan.dimension(key)] in only for key, only in plan.only.items()):
                groups[ids].add(row)
        return Table(
            [Row(ids, found.values(plan.metrics)) for ids, found in groups.items()],
            coverage=[Coverage("listened_ms", known, total, "starts")] if known < total else (),
        )

    def _days(self, ctx: Context, plan: Plan) -> Iterator[DayTotals]:
        for row in history.days(ctx.db, ctx.history, plan.span.first, plan.span.last):
            if filters.matches(plan.filters, lambda field, r=row: _value(ctx, r, field)):  # type: ignore[misc]
                yield row

    def items(self, ctx: Context, plan: Plan) -> Items:
        if "origin" in filters.used_fields(plan.filters):
            raise ValidationFailed(
                {"filters": ["tracks can be listed by day, not by where they were played"]}
            )
        found: dict[str, RecordingRow] = {}
        for first, last in _stretches(sorted({row.day for row in self._days(ctx, plan)})):
            for row in history.recordings(ctx.db, ctx.history, first, last):
                if row.key in found:
                    found[row.key].merge(row)
                else:
                    found[row.key] = row
        library = history.visible_rows(ctx.db, ctx.history, list(found.values())).tracks
        # A track that isn't there may be gone, or out of the person's sight. Only without restrictions it must be gone.
        restricted = ctx.history.restrictions.active
        rows = [r for r in found.values() if r.track_id is None or r.track_id in library or not restricted]
        rows.sort(key=lambda r: (-r.plays, -r.listened_ms, r.key))
        page = rows[plan.offset :] if plan.limit is None else rows[plan.offset : plan.offset + plan.limit]
        return Items([_item(r, r.track_id in library) for r in page], len(rows), len(found) - len(rows))


class _Sum:
    def __init__(self) -> None:
        self.starts = self.plays = self.completed = self.skips = self.listened_ms = 0
        self.days: set[date] = set()

    def add(self, row: DayTotals) -> None:
        self.starts += row.events
        self.plays += row.plays
        self.completed += row.completed
        self.skips += row.skipped
        self.listened_ms += row.listened_ms
        if row.plays:
            self.days.add(row.day)

    def values(self, wanted: tuple[str, ...]) -> dict[str, Value]:
        days = len(self.days)
        average = round(self.listened_ms / days) if days else None
        found: dict[str, Value] = {
            "starts": self.starts, "plays": self.plays, "completed": self.completed, "skips": self.skips,
            "listened_ms": self.listened_ms, "active_days": days, "average_per_active_day": average,
        }  # fmt: skip
        return {key: found[key] for key in wanted}


def _value(ctx: Context, row: DayTotals, field: str) -> str:
    if field == "weekday":
        return str(row.day.isoweekday())
    if field == "origin":
        return "sonara" if row.source_key == NATIVE else "imported"
    assert field in periods.GRAINS
    return periods.bucket(field, row.day, ctx.week_starts)


def _stretches(days: list[date]) -> list[tuple[date, date]]:
    """Days without a gap between them, joined."""
    out: list[tuple[date, date]] = []
    for day in days:
        if out and out[-1][1] == day - timedelta(days=1):
            out[-1] = (out[-1][0], day)
        else:
            out.append((day, day))
    if len(out) > MAX_STRETCHES:
        raise ValidationFailed({"filters": ["these are too many separate days; choose a shorter period"]})
    return out


def _item(row: RecordingRow, playable: bool) -> Item:
    return Item(row.key, str(row.track_id) if playable else None, row.title, row.artist, row.album,
                {"plays": row.plays, "listened_ms": row.listened_ms})  # fmt: skip


register(HistoryDays())
