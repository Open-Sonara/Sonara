"""The dataset ``sessions``: how often, how long and when a person sat down to listen (decisions §3, spec 58.8).

A session is what ``timemachine/sessions.py`` says it is: plays on one device with at most the person's gap between them. It
belongs to the day and hour it began in. Plays known only to the day are in none, so their part of the listening is the coverage.
What was in a session (its music) is read for one at a time: ``session_detail.py``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from typing import Any, cast
from zoneinfo import ZoneInfo

from sonara.services.insights import registry
from sonara.services.insights.listening import reading as readings
from sonara.services.insights.listening.clients import client_labels
from sonara.services.insights.listening.facets import FACETS
from sonara.services.insights.query import filters
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Field,
    Label,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)
from sonara.services.timemachine import spread
from sonara.services.timemachine.keys import NATIVE
from sonara.services.timemachine.sessions import SessionRow, SessionTotals

__all__ = ["LENGTHS", "PER_SESSION", "Sessions", "grouped", "rows"]

registry.define(
    registry.Definition(
        "session_length", "Session length", "ms",
        "The time from the first note of a session to the last, with the pauses in between.",
        "Plays with a time of day; where a play's length isn't known, the session is counted as shorter than it was.",
        group="time",
    ),
)  # fmt: skip

# Minutes: from (included), to (not included)
_STEPS = ((0, 15, "Under 15 minutes"), (15, 30, "15 to 30 minutes"), (30, 60, "30 minutes to an hour"),
          (60, 120, "1 to 2 hours"), (120, 240, "2 to 4 hours"), (240, None, "4 hours and more"))  # fmt: skip
LENGTHS = tuple((str(low), label) for low, _, label in _STEPS)

# What a session can be grouped and filtered by: what the listening dataset calls the same
SESSION = "The session"  # what a filter's fields about it stand under
PER_SESSION = ("day", "week", "month", "quarter", "year", "hour", "weekday", "day_of_month", "month_of_year", "client",
               "device", "device_group", "import_source", "origin")  # fmt: skip


def _length(row: SessionRow) -> str:
    minutes = row.length_ms / 60_000
    return next(str(low) for low, high, _ in _STEPS if high is None or minutes < high)


def value(read: readings.Reading, row: SessionRow, field: str) -> Any:
    """What a dimension or filter field says of one session (None: not known, or nothing)."""
    if field == "length":
        return _length(row)
    if field == "minutes":
        return row.length_ms / 60_000
    if field == "plays":
        return row.plays
    if field == "hour":
        return str(row.started_at.astimezone(ZoneInfo(read.sc.tz)).hour)
    if field == "client":
        return row.client_key or None
    if field == "device":
        device = row.client_key[2:] if row.client_key.startswith("d:") else None
        return device if device in read.devices else None
    if field == "device_group":
        return read.devices.get(row.client_key[2:], ("", None))[1]
    if field == "import_source":
        return row.source_key if row.source_key != NATIVE else None
    if field == "origin":
        return "sonara" if row.source_key == NATIVE else "imported"
    return read.day_value(field, row.day)


def rows(read: readings.Reading, plan: Plan) -> tuple[list[SessionRow], int]:
    """The sessions that began in the period and fit the filters, and on how many of its days they aren't known yet."""
    found = read.sessions(plan.span.first, plan.span.last)
    node = filters.both(
        plan.filters, *({"field": d, "op": "in", "value": list(ids)} for d, ids in plan.only.items())
    )
    kept = [r for r in found.rows if r.plays and filters.matches(node, lambda f, r=r: value(read, r, f))]  # type: ignore[misc]
    return kept, _days(found.missing)


def _days(spans: Sequence[tuple[date, date]]) -> int:
    return sum((b - a).days + 1 for a, b in spans)


def grouped(read: readings.Reading, plan: Plan) -> tuple[dict[tuple[str | None, ...], list[SessionRow]], int]:
    """:func:`rows` by the plan's dimensions."""
    kept, missing = rows(read, plan)
    out: dict[tuple[str | None, ...], list[SessionRow]] = defaultdict(list)
    if not plan.dimensions:
        out[()] = []
    for row in kept:
        out[tuple(cast("str | None", value(read, row, d)) for d in plan.dimensions)].append(row)
    return dict(out), missing


def _rate(part: int, whole: int) -> float | None:
    return round(min(100 * part / whole, 100.0), 2) if whole else None


def _measure(key: str, found: Sequence[SessionRow]) -> Value:
    count = len(found)
    if key == "sessions":
        return count
    if key in ("length_ms", "plays", "listened_ms"):
        return sum(cast(int, getattr(r, key)) for r in found)
    if not count:
        return None
    if key == "average_length_ms":
        return round(sum(r.length_ms for r in found) / count)
    if key == "longest_ms":
        return max(r.length_ms for r in found)
    if key == "plays_per_session":
        return round(sum(r.plays for r in found) / count, 2)
    if key == "completion_rate":
        return _rate(sum(r.completed for r in found), sum(r.known_plays for r in found))
    assert key == "skip_rate"
    return _rate(sum(r.skipped for r in found), sum(r.known_outcome for r in found))


def _measure_totals(key: str, t: SessionTotals) -> Value:
    """:func:`_measure` of sessions that were added up already."""
    if key in ("sessions", "length_ms", "plays", "listened_ms"):
        return cast(int, getattr(t, key))
    if not t.sessions:
        return None
    if key == "average_length_ms":
        return round(t.length_ms / t.sessions)
    if key == "longest_ms":
        return t.longest.length_ms if t.longest is not None else None
    if key == "plays_per_session":
        return round(t.plays / t.sessions, 2)
    if key == "completion_rate":
        return _rate(t.completed, t.known_plays)
    assert key == "skip_rate"
    return _rate(t.skipped, t.known_outcome)


class Sessions(Dataset):
    key = "sessions"
    label = "Listening sessions"
    description = "How often, how long and when you sat down to listen."
    listening = True
    evidence = "plays"
    tiebreak = "listened_ms"
    metrics = (
        Metric("sessions", "Sessions", definition="session"),
        Metric("average_length_ms", "Average session", "ms", additive=False, definition="session_length"),
        Metric("longest_ms", "Longest session", "ms", additive=False, definition="session_length"),
        Metric("length_ms", "Time in sessions", "ms", definition="session_length"),
        Metric("plays", "Plays"),
        Metric("listened_ms", "Listening time", "ms"),
        Metric("plays_per_session", "Plays per session", "ratio", additive=False,
               description="Plays divided by the number of sessions."),
        Metric("completion_rate", "Completion rate", "percent", additive=False),
        Metric("skip_rate", "Skip rate", "percent", additive=False),
    )  # fmt: skip
    dimensions = (
        *(FACETS[key].dimension for key in PER_SESSION),
        Dimension("length", "Length", "bucket", values=LENGTHS, group=SESSION,
                  description="From the first note to the last."),
    )  # fmt: skip
    fields = (
        Field("minutes", "Length in minutes", "number", minimum=0, maximum=100_000, group=SESSION),
        Field("plays", "Plays in the session", "number", minimum=0, maximum=1_000_000, group=SESSION),
    )

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return plan.span.days * 4

    def run(self, ctx: Context, plan: Plan) -> Table:
        read = readings.of(ctx)
        if not plan.dimensions and plan.filters is None and not plan.only:
            whole = read.session_totals(plan.span.first, plan.span.last)
            values = {key: _measure_totals(key, whole) for key in plan.metrics}
            return Table([Row((), values)], coverage=coverage(read, plan, _days(whole.missing)))
        groups, missing = grouped(read, plan)
        drop = {i for i, d in enumerate(plan.dimensions) if d in FACETS and not FACETS[d].unknown}
        shown = {ids: found for ids, found in groups.items() if all(ids[i] is not None for i in drop)}
        out = [Row(ids, {key: _measure(key, found) for key in plan.metrics}) for ids, found in shown.items()]
        return Table(out, labels=labels(read, plan.dimensions, shown), coverage=coverage(read, plan, missing))


def labels(read: readings.Reading, dimensions: Sequence[str], ids: Any) -> dict[tuple[str, str], Label]:
    """Names only this dataset and ``listening`` know: apps, and imports whose source was removed."""
    out: dict[tuple[str, str], Label] = {}
    for index, dimension in enumerate(dimensions):
        values = {row[index] for row in ids if row[index] is not None}
        if dimension == "client":
            out.update({(dimension, k): label for k, label in client_labels(read.devices, values).items()})
        elif dimension == "import_source" and "imported" in values:
            out[(dimension, "imported")] = Label("Removed import")
    return out


def coverage(read: readings.Reading, plan: Plan, missing: int) -> list[Coverage]:
    """The plays that have a time of day at all, and the days whose sessions are counted."""
    n = read.narrow(plan.span.first, plan.span.last, None)
    found = spread.counts(read.db, read.sc, n.first, n.last, [], names=("plays", "events", "day_precision"))
    whole = found.get((), {"plays": 0, "events": 0, "day_precision": 0})
    out = [Coverage("sessions", whole["events"] - whole["day_precision"], whole["events"], "starts")]
    if missing:
        out.append(Coverage("sessions", plan.span.days - missing, plan.span.days, "days"))
    return out


register(Sessions())
