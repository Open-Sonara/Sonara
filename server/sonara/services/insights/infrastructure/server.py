"""The dataset ``server``: what this server does (spec §58.26, §58.45), from its own daily counters (:mod:`sonara.services.metrics`):
streams at the same time, conversions, stream requests, what players reported about starting and interruptions, background tasks
and the queues they wait in, and the pictures of the Visualizer that failed.

Nothing in it is about a person, a title or a file. Each number has groupings of its own (a codec says nothing about a background
task), so :meth:`Server.check` refuses the others with the ones that fit."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import func, select

from sonara.core.errors import ValidationFailed
from sonara.models import ServerMetricDay
from sonara.services import metrics as counted
from sonara.services.insights.infrastructure.cells import (
    DAY_WEEK_MONTH,
    DAYS,
    UTC_DAYS,
    Cell,
    Cells,
    Found,
    Measure,
    rate,
    ratio,
    total,
)
from sonara.services.insights.infrastructure.traffic import DELIVERIES, MEDIA, NETWORKS
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Dimension, Label, Metric, Plan, register

__all__ = ["CLIENTS", "DRAWINGS", "ERRORS", "FAMILIES", "Server"]

CLIENTS = (("web", "Website"), ("desktop", "Sonara Desktop"), ("subsonic", "External app"), ("module", "Module"),
           ("other", "Other"), ("unknown", "Not known"))  # fmt: skip
WAYS = (*DELIVERIES, ("stream", "Sent by this server"), ("client_cache", "The app's own copy"), ("other", "Other"),
        ("unknown", "Not known"))  # fmt: skip
ERRORS = (
    ("load", "Couldn't be loaded"),
    ("decode", "Couldn't be decoded"),
    ("transcode", "Couldn't be converted"),
    ("network", "Connection lost"),
    ("unavailable", "File not available"),
    ("denied", "Not allowed"),
    ("unsupported", "Format not supported"),
    ("stalled", "Stopped waiting for data"),
    ("other", "Other"),
    ("unknown", "Not known"),
)
NETWORK = (*NETWORKS, ("other", "Other"), ("unknown", "Not known"))
CODECS = (
    ("opus", "Opus"),
    ("aac", "AAC"),
    ("mp3", "MP3"),
    ("flac", "FLAC"),
    ("other", "Other"),
    ("unknown", "Not known"),
)
CONVERSIONS = (("cache", "Kept in the cache"), ("live", "While it is sent"), ("variant", "Stored variant"),
               ("other", "Other"), ("unknown", "Not known"))  # fmt: skip
SCOPES = (("all", "All streams"), ("remote", "Remote streams"))
DRAWINGS = (("webgl2", "WebGL"), ("canvas2d", "Canvas"), ("lite", "Simple picture"), ("other", "Other"),
            ("unknown", "Not known"))  # fmt: skip

# what each of the counters calls the groupings used here
FAMILIES: dict[str, dict[str, str]] = {
    "streams": {"scope": "scope"},
    "transcode": {"codec": "codec", "conversion": "kind"},
    "task": {"task": "name"},
    "queue_depth": {"queue": "queue"},
    "range_request": {"media": "media", "delivery": "delivery"},
    "playback_start": {"client": "client", "delivery": "delivery", "network": "network"},
    "playback_stall": {"client": "client", "delivery": "delivery", "network": "network"},
    "playback_error": {"client": "client", "delivery": "delivery", "error": "code"},
    "visualizer": {"client": "client", "drawing": "backend"},
}
Rows = list[dict[str, Any]]


def _split(prefix: str, by: str, *known: str) -> Callable[[dict[str, Any]], dict[str, float]]:
    """The count and the time of a row under the name of its outcome."""

    def sums(row: dict[str, Any]) -> dict[str, float]:
        value = str(row[by]) if row[by] in known else "other"
        return {f"{prefix}_{value}": row["count"], f"{prefix}_{value}_ms": row["sum_ms"]}

    return sums


def _plain(prefix: str) -> Callable[[dict[str, Any]], dict[str, float]]:
    return lambda row: {prefix: row["count"], f"{prefix}_ms": row["sum_ms"], f"{prefix}_top": row["max_ms"]}


# the counter's own grouping a number is split by, and how a row becomes inputs
_READ: dict[str, tuple[tuple[str, ...], Callable[[dict[str, Any]], dict[str, float]]]] = {
    "streams": ((), _plain("streams")),
    "queue_depth": ((), _plain("queue")),
    "transcode": (("outcome",), _split("transcode", "outcome", *counted.TRANSCODE_OUTCOMES)),
    "task": (("outcome",), _split("task", "outcome", *counted.TASK_OUTCOMES)),
    "range_request": (("kind",), _split("request", "kind", "range", "full")),
    "playback_start": ((), _plain("start")),
    "playback_stall": ((), _plain("stall")),
    "playback_error": ((), _plain("error")),
    "visualizer": (("event",), _split("visualizer", "event", *counted.VISUALIZER_EVENTS)),
}
_TRANSCODE_BAD = ("transcode_failed", "transcode_timeout", "transcode_busy")
_VISUALIZER_BAD = ("visualizer_error", "visualizer_stopped", "visualizer_context_lost")
# metric: the counters it needs, and how it follows from them
_METRICS: dict[str, tuple[tuple[str, ...], Measure]] = {
    "streams_average": (("streams",), ratio("streams_ms", "streams", digits=2)),
    "streams_peak": (("streams",), total("streams_top")),
    "transcodes": (("transcode",), total("transcode_made", *_TRANSCODE_BAD)),
    "transcode_failures": (("transcode",), total(*_TRANSCODE_BAD)),
    "transcode_hits": (("transcode",), total("transcode_hit")),
    "transcode_hit_rate": (("transcode",), rate("transcode_hit", "transcode_made")),
    "transcode_success_rate": (("transcode",), rate("transcode_made", *_TRANSCODE_BAD)),
    "transcode_time": (("transcode",), ratio("transcode_made_ms", "transcode_made", digits=0)),
    "tasks": (("task",), total("task_succeeded", "task_failed")),
    "task_failures": (("task",), total("task_failed")),
    "task_retries": (("task",), total("task_retried")),
    "task_success_rate": (("task",), rate("task_succeeded", "task_failed")),
    "task_time": (("task",), ratio("task_succeeded_ms", "task_succeeded", digits=0)),
    "queue_average": (("queue_depth",), ratio("queue_ms", "queue", digits=2)),
    "queue_peak": (("queue_depth",), total("queue_top")),
    "stream_requests": (("range_request",), total("request_range", "request_full")),
    "range_requests": (("range_request",), total("request_range")),
    "starts": (("playback_start",), total("start")),
    "start_time": (("playback_start",), ratio("start_ms", "start", digits=0)),
    "stalls": (("playback_stall",), total("stall")),
    "stall_time": (("playback_stall",), total("stall_ms")),
    "stalls_per_100": (("playback_stall", "playback_start"), lambda s: _per_100(s, "stall")),
    "errors": (("playback_error",), total("error")),
    "errors_per_100": (("playback_error", "playback_start"), lambda s: _per_100(s, "error")),
    "visualizer_starts": (("visualizer",), total("visualizer_started")),
    "visualizer_errors": (("visualizer",), total("visualizer_error")),
    "visualizer_stops": (("visualizer",), total("visualizer_stopped")),
    "visualizer_lost": (("visualizer",), total("visualizer_context_lost")),
    "visualizer_fallbacks": (("visualizer",), total("visualizer_fallback")),
    "visualizer_problems_per_100": (
        ("visualizer",),
        lambda s: _per_100(s, *_VISUALIZER_BAD, of="visualizer_started"),
    ),
}


def _per_100(sums: Any, *names: str, of: str = "start") -> float | None:
    starts = sums.get(of) or 0
    return round(100 * sum(sums.get(n, 0) for n in names) / starts, 1) if starts else None


class Server(Cells):
    key = "server"
    label = "Server"
    description = (
        "What this server does: streams at the same time, conversions, playback problems, background tasks, queues and the "
        "Visualizer's failures. "
        f"{UTC_DAYS}"
    )
    permission = "system.view"
    scope = "administrative"
    metrics = (
        Metric("streams_average", "Streams at the same time", "ratio", additive=False,
               description="Average of a count taken once a minute."),
        Metric("streams_peak", "Most streams at once", additive=False,
               description="The highest of the counts taken once a minute."),
        Metric("transcodes", "Conversions", description="Files converted to another format or quality, or tried to."),
        Metric("transcode_failures", "Failed conversions",
               description="Conversions that failed, took too long or found no free place."),
        Metric("transcode_hits", "Conversions reused",
               description="Plays that used a converted file from the cache, counted once per file and ten minutes."),
        Metric("transcode_hit_rate", "Conversion cache hit rate", "percent", additive=False,
               description="Plays that found the converted file in the cache, of those and the conversions made."),
        Metric("transcode_success_rate", "Conversions that worked", "percent", additive=False,
               description="Of all conversions that were started or asked for."),
        Metric("transcode_time", "Time per conversion", "ms", additive=False, description="Average of those that worked."),
        Metric("tasks", "Background tasks", description="Tasks that ended, well or not."),
        Metric("task_failures", "Failed background tasks", description="Tasks that gave up."),
        Metric("task_retries", "Retried background tasks", description="Attempts that were put back to try again."),
        Metric("task_success_rate", "Background tasks that worked", "percent", additive=False,
               description="Of the tasks that ended. A retried attempt isn't an end."),
        Metric("task_time", "Time per background task", "ms", additive=False, description="Average of those that worked."),
        Metric("queue_average", "Tasks waiting per queue", "ratio", additive=False,
               description="Average of a count taken once a minute, per queue."),
        Metric("queue_peak", "Most tasks waiting in a queue", additive=False,
               description="The highest of the counts taken once a minute."),
        Metric("stream_requests", "Stream requests", description="Requests for music and videos that Sonara answered."),
        Metric("range_requests", "Range requests", description="Stream requests for a part of a file."),
        Metric("starts", "Playback starts", definition="", description="As players reported them."),
        Metric("start_time", "Time until sound", "ms", additive=False, description="Average, as players measured it."),
        Metric("stalls", "Interruptions", description="Pauses to wait for data, as players reported them."),
        Metric("stall_time", "Time spent interrupted", "ms", description="All interruptions together."),
        Metric("stalls_per_100", "Interruptions per 100 starts", "ratio", additive=False,
               description="As players reported them."),
        Metric("errors", "Playback errors", description="Plays that failed, as players reported them."),
        Metric("errors_per_100", "Errors per 100 starts", "ratio", additive=False, description="As players reported them."),
        Metric("visualizer_starts", "Visualizers opened", description="How often a Visualizer was opened and drew a picture."),
        Metric("visualizer_errors", "Pictures that couldn't be drawn",
               description="Presets of the Visualizer that failed, as players reported them."),
        Metric("visualizer_stops", "Pictures that were too slow",
               description="Presets that were stopped because a device couldn't keep up with them."),
        Metric("visualizer_lost", "Graphics lost", description="How often a device's graphics driver took the picture away."),
        Metric("visualizer_fallbacks", "Drawn a simpler way",
               description="How often a device changed to a simpler way of drawing by itself."),
        Metric("visualizer_problems_per_100", "Picture problems per 100 starts", "ratio", additive=False,
               description="Pictures that failed, were too slow or got lost, for every 100 times a Visualizer was opened."),
    )  # fmt: skip
    dimensions = (
        *DAY_WEEK_MONTH,
        Dimension("scope", "Streams", "choice", values=SCOPES, description="Remote streams are part of all streams.",
                  overlaps=True),
        Dimension("codec", "Converted to", "choice", values=CODECS),
        Dimension("conversion", "Kind of conversion", "choice", values=CONVERSIONS),
        Dimension("task", "Background task", "choice"),
        Dimension("queue", "Queue", "choice"),
        Dimension("media", "Kind of file", "choice", values=(*MEDIA, ("unknown", "Not known"))),
        Dimension("client", "App", "choice", values=CLIENTS),
        Dimension("delivery", "Way", "choice", values=WAYS),
        Dimension("network", "Network", "choice", values=NETWORK),
        Dimension("error", "What went wrong", "choice", values=ERRORS),
        Dimension("drawing", "Drawn with", "choice", values=DRAWINGS),
    )  # fmt: skip
    measures = {key: measure for key, (_, measure) in _METRICS.items()}
    peaks = frozenset({"streams_top", "queue_top"})

    def first_day(self, ctx: Context) -> date | None:
        """Flow's runs are in the same table from before it was counted there, so only these counters say since when."""
        table = ServerMetricDay
        stored = ctx.db.scalar(select(func.min(table.day)).where(table.metric.in_(tuple(FAMILIES))))
        return stored or min((d for f in FAMILIES if (d := counted.first_day(ctx.db, f))), default=None)

    def families(self, plan: Plan) -> list[str]:
        return list(dict.fromkeys(f for m in plan.metrics for f in _METRICS[m][0]))

    def check(self, ctx: Context, plan: Plan) -> None:
        for family in self.families(plan):
            fits = FAMILIES[family]
            wrong = [k for k in self.needed(plan) if k not in fits]
            if not wrong:
                continue
            metric = next(m for m in self.metrics if m.key in plan.metrics and family in _METRICS[m.key][0])
            names = [d.label for d in self.dimensions if d.key in fits or d.key in DAYS]
            asked = next(d.label for d in self.dimensions if d.key == wrong[0])
            where = "dimensions" if wrong[0] in plan.dimensions else "filters"
            raise ValidationFailed(
                {where: [f"“{metric.label}” isn't known by “{asked}”; it is by {', '.join(names)}"]}
            )

    def estimate(self, ctx: Context, plan: Plan) -> int:
        days = self.known(ctx, plan.span)
        return 0 if days is None else 50 * ((days[1] - days[0]).days + 1) * len(self.families(plan))

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        out: list[Cell] = []
        for family in self.families(plan):
            names = FAMILIES[family]
            split, sums = _READ[family]
            where = {"scope": "all"} if family == "streams" and "scope" not in keys else None
            by = list(dict.fromkeys(("day", *(names[k] for k in keys), *split)))
            for row in counted.days(ctx.db, family, since, until, group_by=by, where=where):
                out.append(Cell(row["day"], {k: str(row[names[k]]) for k in keys}, sums(row)))
        labels: dict[tuple[str, str], Label] = {}
        if "task" in keys:
            labels = {("task", str(c.keys["task"])): Label(task_label(str(c.keys["task"]))) for c in out}
        if "queue" in keys:
            labels = {("queue", str(c.keys["queue"])): Label(str(c.keys["queue"]).capitalize()) for c in out}
        return Found(out, labels=labels)


def task_label(name: str) -> str:
    """``storage.usage_flush`` as words, as the administration pages write it: "Storage · usage flush"."""
    area, _, what = name.partition(".")
    words = what.replace("_", " ").replace(".", " ")
    return " · ".join(p for p in (area.replace("_", " ").capitalize(), words) if p)


register(Server())
