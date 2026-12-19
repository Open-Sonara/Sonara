"""Deleting listening history and what Insights keeps, how long it is kept, and what is known about a person's data (Phase
43, ``docs/API.md``, "Insights: your data")."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field

from sonara.schemas.common import Schema, Storable, UTCDateTime
from sonara.schemas.insights import InsightsJobOut

Name = Annotated[Storable, Field(min_length=1, max_length=200)]


class HistorySelectionIn(Schema):
    """The plays a person chose. Kinds narrow each other, values of one kind add up; everything that names music is one
    kind. An unknown parameter is refused: a misspelled one would choose more than was meant."""

    model_config = ConfigDict(extra="forbid")

    since: datetime | None = None
    until: datetime | None = None
    first_day: date | None = None
    last_day: date | None = None
    tracks: list[uuid.UUID] = Field(default_factory=list)
    artists: list[uuid.UUID] = Field(default_factory=list)
    albums: list[uuid.UUID] = Field(default_factory=list)
    recordings: list[Name] = Field(default_factory=list)
    devices: list[Name] = Field(default_factory=list)
    clients: list[Name] = Field(default_factory=list)
    sources: list[Name] = Field(default_factory=list)
    sessions: list[uuid.UUID] = Field(default_factory=list)


class HistoryDeleteIn(HistorySelectionIn):
    """``confirm``: the ``events`` the preview showed. Needed for everything but the whole history and the history since
    a moment."""

    confirm: int | None = Field(default=None, ge=0)


class GoneCount(Schema):
    code: str
    count: int
    text: str


class StaysNote(Schema):
    code: str
    count: int | None
    text: str


class HistoryDeletionOut(Schema):
    """What deleting takes (or would take: ``preview``). ``events``: every started play, the number to ``confirm``;
    ``plays``: those that count. ``summarized``: plays of these that are no longer kept one by one. ``recordings`` null:
    not known, because of those. ``also``: what was made from these plays and goes, or is made again; ``stays``: what
    doesn't, and why; ``backups``: what recovery points still hold."""

    preview: bool
    events: int
    plays: int
    listened_ms: int
    recordings: int | None
    first_day: date | None
    last_day: date | None
    summarized: int
    imported_totals: int
    also: list[GoneCount]
    stays: list[StaysNote]
    backups: str
    downloaded_files: str


# --- what is known, and whether it is right -------------------------------------------------------------------------------


class CoverageMonth(Schema):
    month: date
    known: int
    total: int


class CoverageField(Schema):
    """Of ``total`` started plays ``known`` say this about themselves; ``since``: the first month in which one did."""

    key: str
    label: str
    known: int
    total: int
    since: date | None
    months: list[CoverageMonth]


class CoverageOut(Schema):
    total: int
    fields: list[CoverageField]


class CheckOut(Schema):
    """What a check last found. ``state``: ``unchecked`` (it hasn't run yet; the numbers are null), ``good``,
    ``repaired`` (it was wrong and is right now) or ``found`` (``means`` says what it is and what can be done; nothing is
    taken out by itself). ``details``: days, months, hours or ids of what was found, at most 20. ``drill``: the filter that
    opens those plays."""

    key: str
    label: str
    means: str
    state: Literal["unchecked", "good", "repaired", "found"]
    text: str | None
    looked_at: int | None
    found: int | None
    repaired: int | None
    details: dict[str, Any]
    drill: dict[str, Any] | None
    checked_at: UTCDateTime | None
    found_at: UTCDateTime | None


class ValidationOut(Schema):
    """``job``: the check or recount that is running now."""

    checks: list[CheckOut]
    checked_at: UTCDateTime | None
    job: InsightsJobOut | None


class KeptOut(Schema):
    """What is kept of this person's history. ``summarized_before``: plays of earlier days are only there as sums.
    ``details_before``: of plays before this day devices, pauses and jumps aren't kept."""

    summarized_before: date | None
    details_before: date | None


class InsightsDataOut(ValidationOut):
    """The page "Data quality"."""

    timezone: str
    calculation_version: int
    coverage: CoverageOut
    kept: KeptOut


# --- how long it is kept ---------------------------------------------------------------------------------------------------


class RetentionRuleOut(Schema):
    """``days`` null: kept for good. ``after``: what no longer works for what is older; ``stays``: what isn't touched."""

    key: str
    label: str
    days: int | None
    after: list[str]
    stays: str


class RetentionOut(Schema):
    """``may_change``: this person sets the limits (``PUT /settings/insights``)."""

    rules: list[RetentionRuleOut]
    mine: KeptOut
    may_change: bool


class RetentionPreviewIn(Schema):
    """Limits to look at before saving them; one that isn't given is the saved one."""

    model_config = ConfigDict(extra="forbid")

    play_details: int | None = Field(default=None, ge=30, le=36500)
    raw_plays: int | None = Field(default=None, ge=400, le=36500)
    sessions: int | None = Field(default=None, ge=90, le=36500)
    transfers: int | None = Field(default=None, ge=30, le=36500)
    report_runs: int | None = Field(default=None, ge=7, le=36500)
    exports: int | None = Field(default=None, ge=1, le=90)
    offers: int | None = Field(default=None, ge=30, le=3650)
    metrics: int | None = Field(default=None, ge=30, le=36500)
    acquisition: int | None = Field(default=None, ge=30, le=36500)


class RetentionFoundOut(RetentionRuleOut):
    """``before``: what is older goes at the next run. ``count`` and ``people``: of everybody together (null: not counted)."""

    before: date | None
    count: int | None
    people: int | None
    text: str


class RetentionPreviewOut(Schema):
    items: list[RetentionFoundOut]
    last_run: InsightsJobOut | None


# --- "Delete all my analytics" ---------------------------------------------------------------------------------------------


class AnalyticsDeletionOut(Schema):
    """What goes (``also``) and what stays, as in :class:`HistoryDeletionOut`."""

    preview: bool
    dashboards: bool
    also: list[GoneCount]
    stays: list[StaysNote]
    backups: str
    downloaded_files: str


__all__ = [
    "AnalyticsDeletionOut",
    "CheckOut",
    "CoverageOut",
    "GoneCount",
    "HistoryDeleteIn",
    "HistoryDeletionOut",
    "HistorySelectionIn",
    "InsightsDataOut",
    "KeptOut",
    "RetentionFoundOut",
    "RetentionOut",
    "RetentionPreviewIn",
    "RetentionPreviewOut",
    "RetentionRuleOut",
    "StaysNote",
    "ValidationOut",
]
