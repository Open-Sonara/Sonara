"""Shared Sonara Insights API shapes (Phase 43): answers of the query engine, jobs, preferences and saved filters. What a
query looks like is ``services/insights/query/schema.py``: one schema for the API and for everything that is stored. Each
builder adds its own schemas in its own module (``schemas/insights_<area>.py``)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import ConfigDict, Field

from sonara.schemas.common import Schema, UTCDateTime, Written

Value = float | int | str | None
Basis = Literal["measured", "estimated", "incomplete"]


# --- an answer ------------------------------------------------------------------------------------------------------


class InsightsSpan(Schema):
    """Days of a period in the person's time zone, both included. ``to`` is the last day that has come, ``end`` the day
    the period ends (later while it is ``running``)."""

    from_: str = Field(alias="from")
    to: str
    end: str
    days: int
    kind: str
    label: str
    running: bool


class InsightsComparison(Schema):
    """``enough_data``: both periods have the 20 plays percentages need. ``same_part``: only the first part of the earlier
    period is compared, because this one isn't over."""

    period: InsightsSpan
    enough_data: bool
    same_part: bool


class InsightsColumn(Schema):
    key: str
    label: str
    kind: Literal["dimension", "metric"]
    unit: str | None
    type: str | None
    entity: str | None
    grain: str | None
    basis: Basis
    definition: str | None
    additive: bool
    external: str | None = Field(
        default=None, description="The module that reports it (its name): not counted by Sonara"
    )


class InsightsKey(Schema):
    """A row's value of a dimension. ``id`` None: not known (or the row "Other")."""

    id: str | None
    label: str
    image: str | None
    detail: str | None


class InsightsValue(Schema):
    """``value`` None: not known, never 0. The rest is only there when the question compares: ``previous`` None: not
    known then; ``percent`` None: too little data, or the earlier value was 0 (``new``)."""

    value: Value
    previous: Value = None
    change: float | int | None = None
    percent: float | None = None
    new: bool = False


class InsightsRow(Schema):
    """``drill``: the filter that leads to what is behind the row. ``rank_change``: places gained since the earlier
    period."""

    keys: dict[str, InsightsKey]
    values: dict[str, InsightsValue]
    drill: dict[str, Any] | None
    rank: int | None
    rank_change: int | None


class InsightsCoverage(Schema):
    key: str
    known: int
    total: int
    of: str
    since: str | None


class InsightsWarning(Schema):
    model_config = ConfigDict(extra="allow")

    code: str
    message: str


class InsightsResult(Schema):
    """The answer to a question (``docs/API.md``, "Insights")."""

    query: dict[str, Any]
    labels: dict[str, str]
    period: InsightsSpan
    comparison: InsightsComparison | None
    columns: list[InsightsColumn]
    rows: list[InsightsRow]
    other: list[InsightsRow]
    totals: dict[str, InsightsValue]
    total_rows: int | None
    coverage: list[InsightsCoverage]
    currency: str | None
    basis: Basis
    warnings: list[InsightsWarning]
    computed_at: str
    data_through: str
    calculation_version: int
    cached: bool


# --- jobs ---------------------------------------------------------------------------------------------------------------


class InsightsJobOut(Schema):
    """A job (``insights_jobs``) as the person it is for sees it: never its parameters or its worker. ``result``: ids
    and codes of what it made; a counted query has ``has_result`` and is read with ``GET /insights/jobs/{id}/result``."""

    id: uuid.UUID
    kind: str
    label: str
    status: Literal["queued", "running", "waiting", "completed", "failed", "cancelled"]
    origin: str
    step: str | None
    waiting_for: str | None
    percent: float | None
    result: dict[str, Any]
    has_result: bool
    error: str | None
    cancel_requested: bool
    next_attempt_at: UTCDateTime | None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None


class InsightsJobAccepted(Schema):
    """The 202 answer of a route that started (or found) a job: follow it with ``GET /insights/jobs/{id}`` or the
    real-time ``insights.job_updated``."""

    job: InsightsJobOut


class InsightsJobList(Schema):
    items: list[InsightsJobOut]


# --- what people set ------------------------------------------------------------------------------------------------------


class InsightsPreferencesIn(Schema):
    """``PUT /insights/preferences``: any subset; a field given replaces the stored one. ``session_gap_min`` and
    ``week_starts`` are the same values Time Machine uses, ``timezone`` the person's own for all of Sonara. Checked by
    the services (422 with a message per field)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    default_period: str | None = Field(default=None, max_length=16)
    diversity_score: bool | None = None
    achievements: bool | None = None
    achievement_notifications: bool | None = None
    record_outcomes: bool | None = None
    learn_from_outcomes: bool | None = None
    diagnostics: bool | None = None
    device_names: bool | None = None
    share_plays_with_services: bool | None = None
    quiet_hours: dict[str, Any] | None = None
    session_gap_min: int | None = None
    week_starts: str | None = Field(default=None, max_length=8)
    timezone: str | None = Field(default=None, max_length=64)


class InsightsFilterIn(Written):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    dataset: str = Field(min_length=1, max_length=64)
    filters: dict[str, Any]


class InsightsFilterUpdate(Written):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    filters: dict[str, Any] | None = None


class InsightsFilterOut(Schema):
    """``available`` false: its data isn't there any more, or not for this person. ``missing``: things it names that are no
    longer in the library (they match nothing). ``labels``: names of the rest."""

    id: uuid.UUID
    name: str
    dataset: str
    filters: dict[str, Any]
    available: bool
    missing: list[dict[str, str]]
    labels: dict[str, str]
    created_at: UTCDateTime
    updated_at: UTCDateTime


class InsightsFilterList(Schema):
    items: list[InsightsFilterOut]
