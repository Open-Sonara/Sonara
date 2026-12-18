"""The dataset ``acquisition``: downloads and files that modules delivered, step by step (spec §58.30), from
:mod:`sonara.services.acquisition_log`.

Whoever manages downloads sees all of them; everybody else who may request some sees only their own requests. It starts with the day
the log began: what is known from before was put together from what was left on the server, without most failures, and
rates from that would be too good.

A success rate is completed of completed and failed. Many failures never get as far as starting, so starts say nothing about it. An
upgrade that completed was handed to the quality upgrade that asked for it, which may still refuse the file."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import ColumnElement, case, func, select

from sonara.core.errors import ValidationFailed
from sonara.models import AcquisitionLog
from sonara.services.insights.infrastructure.cells import (
    DAY_WEEK_MONTH,
    Cell,
    Cells,
    Found,
    rate,
    ratio,
    rows_in,
    total,
)
from sonara.services.insights.infrastructure.names import labels_for
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Dimension, Field, Label, Metric, Plan, register

__all__ = ["FAILURES", "MANAGE", "ORIGINS", "Acquisition", "own_only", "source_name"]

MANAGE = "acquisition.manage"
ORIGINS = (
    ("person", "A person"),
    ("import", "An import"),
    ("subscription", "A followed playlist"),
    ("collection", "A collection"),
    ("watch_playlist", "Watch: a playlist"),
    ("watch_video", "Watch: a video"),
    ("quality_upgrade", "A quality upgrade"),
    ("flow", "Sonara Flow"),
    ("module", "A module"),
    ("automatic", "Sonara itself"),
    ("other", "Something else"),
    ("unknown", "Not known"),
)
FAILURES = (
    ("transient", "Temporary problem"),
    ("unavailable", "Not available at the source"),
    ("policy", "Not allowed by the server's rules"),
    ("invalid", "Not a usable file"),
    ("disk_full", "Not enough space"),
    ("internal", "Problem in Sonara"),
    ("cancelled", "Cancelled"),
)
QUALITIES = (("lossless", "Lossless"), ("lossy", "Lossy"))
MEDIA = (("audio", "Music"), ("video", "Music videos"))

_LOG = AcquisitionLog
_COLUMNS: dict[str, ColumnElement[Any]] = {
    "provider": _LOG.provider.expression,
    "module": _LOG.module_id.expression,
    "media": _LOG.media.expression,
    "origin": _LOG.origin_kind.expression,
    "failure": _LOG.failure_kind.expression,
    "codec": func.lower(_LOG.quality["codec"].astext),
    "quality": case(
        (_LOG.quality["lossless"].astext == "true", "lossless"), (_LOG.quality["lossless"].astext == "false", "lossy")
    ),
    "person": _LOG.requester_id.expression,
    "track": _LOG.track_id.expression,
}  # fmt: skip


def own_only(ctx: Context) -> bool:
    """Whether this person may only see what they asked for themselves."""
    return not ctx.has(MANAGE)


class Acquisition(Cells):
    key = "acquisition"
    label = "Downloads"
    description = "What was asked for, what arrived and what failed, by source, reason and quality. Yours, or everybody's for those who manage downloads."  # fmt: skip
    permission = (MANAGE, "acquisition.request")
    scope = "administrative"
    metrics = (
        Metric("requested", "Requested", description="Downloads asked for, by people or by Sonara for them."),
        Metric("completed", "Completed", definition="", description="Files that arrived."),
        Metric("failed", "Failed", description="Downloads that were given up."),
        Metric("skipped", "Already there", description="Requests for something the library already had, so nothing was downloaded."),
        Metric("cancelled", "Cancelled", description="Stopped by somebody, or because what asked for it has ended."),
        Metric("retries", "Retries", description="Attempts that failed and were tried again."),
        Metric("success_rate", "Success rate", "percent", additive=False,
               description="Completed, of those that completed or failed."),
        Metric("average_time", "Time per download", "ms", additive=False,
               description="From the start of the last attempt to the file's arrival, of completed downloads."),
        Metric("received_bytes", "Data received", "bytes", description="Size of the files that arrived."),
    )  # fmt: skip
    dimensions = (
        *DAY_WEEK_MONTH,
        Dimension("provider", "Source"),
        Dimension("module", "Module", description="Only for files a module delivered."),
        Dimension("media", "Kind of file", "choice", values=MEDIA),
        Dimension("origin", "Asked for by", "choice", values=ORIGINS),
        Dimension("failure", "Reason", "choice", values=FAILURES, description="Only failures and retries have one."),
        Dimension("codec", "Format", description="Only known for what arrived."),
        Dimension("quality", "Quality", "choice", values=QUALITIES, description="Only known for what arrived."),
        Dimension("person", "Person", "entity", entity="account", subject="person", permission=MANAGE),
    )  # fmt: skip
    fields = (Field("track", "Track", "entity", entity="track", subject="music"),)
    measures = {
        "requested": total("requested"),
        "completed": total("completed"),
        "failed": total("failed"),
        "skipped": total("skipped"),
        "cancelled": total("cancelled"),
        "retries": total("retried"),
        "success_rate": rate("completed", "failed"),
        "average_time": ratio("ms", "timed", digits=0),
        "received_bytes": total("bytes"),
    }

    def recorded_until(self, ctx: Context) -> date:
        return ctx.today  # every step has its moment, so these are the person's own days

    def first_day(self, ctx: Context) -> date | None:
        at = ctx.db.scalar(select(func.min(_LOG.at)).where(_LOG.basis == "recorded"))
        return None if at is None else _local(ctx, at)

    def check(self, ctx: Context, plan: Plan) -> None:
        if "success_rate" in plan.metrics and {"codec", "quality"} & set(self.needed(plan)):
            raise ValidationFailed(
                {
                    "metrics": [
                        "the success rate isn't known by format or quality: only files that arrived have one"
                    ]
                }
            )

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return rows_in(ctx.db, _LOG.__tablename__)

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        start, end = plan.span.instants(ctx.tz)
        day = func.date(func.timezone(ctx.tz, _LOG.at))
        columns = [_COLUMNS[k] for k in keys]
        completed = _LOG.event == "completed"
        stmt = select(
            day, _LOG.event, *columns, func.count(), func.sum(_LOG.bytes).filter(completed),
            func.sum(_LOG.seconds).filter(completed), func.count(_LOG.seconds).filter(completed),
        ).where(_LOG.at >= start, _LOG.at < end, _LOG.basis == "recorded")  # fmt: skip
        if own_only(ctx):
            stmt = stmt.where(_LOG.requester_id == ctx.user_id)
        cells = []
        for found, event, *values, count, size, seconds, timed in ctx.db.execute(
            stmt.group_by(day, _LOG.event, *columns)
        ):
            named = {k: None if v is None else str(v) for k, v in zip(keys, values, strict=True)}
            sums = {event: count, "bytes": int(size or 0), "ms": 1000 * int(seconds or 0), "timed": timed}
            cells.append(Cell(found, named, sums))
        labels: dict[tuple[str, str], Label] = {}
        if "person" in keys:
            labels |= labels_for(
                ctx, "person", "account", {c.keys["person"] for c in cells}, "Deleted account"
            )
        if "provider" in keys:
            labels |= {
                ("provider", p): Label(source_name(p)) for c in cells if (p := c.keys["provider"]) is not None
            }
        if "codec" in keys:
            labels |= {
                ("codec", c.keys["codec"]): Label(str(c.keys["codec"]).upper())
                for c in cells
                if c.keys["codec"]
            }
        return Found(cells, labels=labels)


def _local(ctx: Context, at: datetime) -> date:
    from zoneinfo import ZoneInfo

    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(ZoneInfo(ctx.tz)).date()


def source_name(provider: str) -> str:
    """What a provider's code is called on the Downloads page."""
    from sonara.providers.catalog import registry

    found = registry.get(provider)
    return found.name if found is not None else "A module" if provider == "module" else provider


register(Acquisition())
