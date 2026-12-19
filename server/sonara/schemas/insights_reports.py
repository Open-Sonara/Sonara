"""Sonara Insights: saved reports, their runs and who gets them, in the API (Phase 43, builder IE). What a widget is, is
``services/insights/widgets.py``; what a report is, ``services/insights/reports.py``."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import ConfigDict, Field

from sonara.schemas.common import Schema, UTCDateTime, Written
from sonara.schemas.insights import InsightsJobOut, InsightsSpan
from sonara.schemas.insights_dashboards import (
    LeftOut,
    PortableProblem,
    PortableUnmatched,
    WidgetAnswer,
    WidgetMissing,
    WidgetSize,
)

ReportFormat = Literal["pdf", "csv", "json", "jsonl"]


class _In(Written):
    model_config = ConfigDict(extra="forbid")


class ReportPerson(Schema):
    id: uuid.UUID
    username: str
    display_name: str


# --- when it runs ---------------------------------------------------------------------------------------------------------


class ReportScheduleIn(_In):
    """When a report runs by itself. ``daily``: ``time``; ``weekly``: ``days`` (``mon`` to ``sun``) and ``time``;
    ``monthly``: ``day_of_month`` and ``time`` (a day the month doesn't have is its last one); ``quarterly``: also
    ``month_of_quarter``; ``yearly``: also ``month``; ``cron``: five fields, once an hour at most. ``timezone`` null: the
    person's own, also when they change it."""

    mode: Literal["daily", "weekly", "monthly", "quarterly", "yearly", "cron"]
    time: str | None = Field(default=None, max_length=5)
    days: list[str] | None = Field(default=None, max_length=7)
    day_of_month: int | None = None
    month_of_quarter: int | None = None
    month: int | None = None
    cron: str | None = Field(default=None, max_length=120)
    timezone: str | None = Field(default=None, max_length=64)


# --- runs -----------------------------------------------------------------------------------------------------------------


class ReportError(Schema):
    """What went wrong, and ``advice``: what to do about it."""

    code: str
    message: str
    advice: str
    at: str | None = None


class RunWarning(Schema):
    """A widget that couldn't be made: ``message`` says why."""

    model_config = ConfigDict(extra="ignore")

    code: str
    message: str
    widget: str | None = None
    title: str | None = None
    reason: str | None = None


class ReportRunSummary(Schema):
    """A run in a list. ``report_id`` null: a dashboard's snapshot (``dashboard_id``), or its report was deleted. ``warnings``:
    the parts that couldn't be made. ``keep``: it isn't deleted with the older ones."""

    id: uuid.UUID
    report_id: uuid.UUID | None
    dashboard_id: uuid.UUID | None
    title: str
    scope: Literal["personal", "administrative"]
    status: Literal["queued", "running", "ready", "failed", "cancelled"]
    period: InsightsSpan | None
    warnings: list[RunWarning]
    error: ReportError | None
    keep: bool
    origin: str
    created_at: UTCDateTime
    finished_at: UTCDateTime | None


class RunSection(Schema):
    title: str
    widgets: list[str]


class RunWidget(WidgetAnswer):
    """What a widget showed when the report was made, with its size and its words. For somebody who got the report ``query`` has
    no filters and rows have no ``drill``: they lead to the owner's listening."""

    size: WidgetSize | None = None
    text: str | None = None
    note: str | None = None
    metric: str | None = None


class RunLeftOut(Schema):
    widget: str
    title: str
    code: str
    message: str


class RunForOthers(Schema):
    """What the people who got a run read of it. ``open``: false once you hide something that is still in it. ``left_out``: the
    parts they don't have, with the reason. ``hidden``: what is in none of their numbers, as sentences."""

    open: bool
    left_out: list[RunLeftOut]
    hidden: list[str]


class ReportRunOut(ReportRunSummary):
    """A run to read, as it was made. What the reader's account may not see has no name in it ("Not visible to you"). ``as_of``:
    the time it is about. ``calculation_version`` smaller than the current one: later runs count differently."""

    own: bool
    owner: ReportPerson | None
    as_of: UTCDateTime | None
    for_others: RunForOthers | None
    sections: list[RunSection]
    widgets: list[RunWidget]
    calculation_version: int
    current_calculation_version: int
    job_id: uuid.UUID | None


class ReportRunList(Schema):
    items: list[ReportRunSummary]
    next_cursor: str | None


class ReportRunAsk(_In):
    """``deliver``: also to the people who get this report. ``notify``: tell you when it's done. ``keep``: don't delete it with
    the older ones."""

    deliver: bool = False
    notify: bool = False
    keep: bool = False


class SnapshotIn(_In):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    notify: bool = False
    keep: bool = False


class ReportRunStarted(Schema):
    """202. ``created`` false: this run was being made already."""

    run: ReportRunSummary
    job: InsightsJobOut | None
    created: bool


class ReportRunKeep(_In):
    keep: bool


# --- reports --------------------------------------------------------------------------------------------------------------


class ReportDelivery(Schema):
    notify: bool


class ReportSummary(Schema):
    """A saved report. ``last_good_run`` stays when a later one fails; ``last_error`` is about the last one and goes with the
    next that works. ``formats``: files made with every scheduled run. ``recipients``: how many others get it."""

    id: uuid.UUID
    name: str
    description: str
    scope: Literal["personal", "administrative"]
    widgets: int
    schedule: dict[str, Any] | None
    schedule_text: str | None
    next_run_at: UTCDateTime | None
    enabled: bool
    delivery: ReportDelivery
    formats: list[str]
    keep_runs: int
    recipients: int
    last_run: ReportRunSummary | None
    last_good_run: ReportRunSummary | None
    last_run_at: UTCDateTime | None
    last_error: ReportError | None
    version: int
    created_at: UTCDateTime
    updated_at: UTCDateTime


class ReportReceived(Schema):
    """Somebody else's report that this person gets, or declined (``status``). ``last_run``: the newest they can open."""

    id: uuid.UUID
    name: str
    description: str
    owner: ReportPerson
    scope: Literal["personal", "administrative"]
    status: Literal["active", "declined"]
    added_at: UTCDateTime
    schedule_text: str | None
    last_run: ReportRunSummary | None


class ReportList(Schema):
    """``limit``: how many a person can keep."""

    items: list[ReportSummary]
    received: list[ReportReceived]
    limit: int


class ReportOut(ReportSummary):
    """``config``: ``{widgets, period?, compare?, filters?}``. No ``period``: what had just ended when it runs;
    ``automatic_period`` says which that is now. ``titles``, ``labels`` and ``missing`` as for dashboards."""

    config: dict[str, Any]
    automatic_period: dict[str, Any]
    titles: dict[str, str]
    labels: dict[str, str]
    missing: list[WidgetMissing]


class ReportIn(_In):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    config: dict[str, Any]
    schedule: ReportScheduleIn | None = None
    enabled: bool = True
    notify: bool = True
    formats: list[ReportFormat] = Field(default_factory=list, max_length=4)
    keep_runs: int = Field(default=12, ge=1, le=500)


class ReportUpdate(_In):
    """``version``: the one this was made from. A field that isn't given stays; ``schedule`` null: only on request."""

    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    config: dict[str, Any] | None = None
    schedule: ReportScheduleIn | None = None
    enabled: bool | None = None
    notify: bool | None = None
    formats: list[ReportFormat] | None = Field(default=None, max_length=4)
    keep_runs: int | None = Field(default=None, ge=1, le=500)


class ReportCopy(_In):
    name: str | None = Field(default=None, min_length=1, max_length=200)


# --- templates and files --------------------------------------------------------------------------------------------------


class ReportTemplateOut(Schema):
    """``available`` false: this server has none of the numbers yet. ``schedule``: when it would run by itself."""

    key: str
    name: str
    description: str
    schedule: dict[str, Any]
    available: bool
    widgets: list[str]
    left_out: list[LeftOut]


class ReportTemplateList(Schema):
    items: list[ReportTemplateOut]


class ReportFromTemplate(_In):
    template: str = Field(min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    scheduled: bool = False


class ReportMade(Schema):
    report: ReportOut
    left_out: list[LeftOut]


class ReportImportReview(Schema):
    name: str
    widgets: int
    unmatched: list[PortableUnmatched]
    problems: list[PortableProblem]
    schedule: dict[str, Any] | None


class ReportImported(Schema):
    """``report`` null: it was only a look (``preview``)."""

    report: ReportOut | None
    review: ReportImportReview


# --- who gets it ----------------------------------------------------------------------------------------------------------


class ReportRecipientOut(Schema):
    """``can_open`` false: their account may not see these numbers (now), so it isn't delivered to them."""

    user: ReportPerson
    status: Literal["active", "declined"]
    can_open: bool
    added_at: UTCDateTime


class ReportRecipientList(Schema):
    """``limit``: how many people one report can go to."""

    items: list[ReportRecipientOut]
    limit: int


class ReportRecipientIn(_In):
    user_id: uuid.UUID


class ReportAnswer(_In):
    """``accept`` false: you don't want this report any more."""

    accept: bool
