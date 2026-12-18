"""What modules add to Sonara Insights, as the API shows it (Phase 43, builder IG)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from pydantic import ConfigDict, Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.insights import InsightsResult, InsightsWarning

ExtensionKind = Literal["metric", "dimension", "report", "widget", "billing", "export"]


class InsightsExtensionInput(Schema):
    """Totals an extension would like to have about the person (or the library)."""

    id: str
    label: str
    description: str


class InsightsExtensionOut(Schema):
    """Something a module adds. ``id``: its name in queries and dashboards (``module:<module id>:<key>``). ``personal``: it
    is asked only for people who turn it on (``allowed``), with the ``inputs`` they tick (``chosen_inputs``) and their
    ``settings`` (the form is ``fields``, like a module's config_schema). ``problem``: ``disabled`` or ``permission`` when it can't
    be used now. ``computed_at``: when it last answered (numbers, labels and charges)."""

    id: str
    module_id: str
    module_name: str
    key: str
    kind: ExtensionKind
    kind_label: str
    label: str
    description: str
    personal: bool
    inputs: list[InsightsExtensionInput]
    fields: dict[str, dict[str, Any]]
    allowed: bool
    chosen_inputs: list[str]
    settings: dict[str, Any]
    available: bool
    problem: Literal["disabled", "permission"] | None
    unit: str | None
    file: str | None
    can_refresh: bool
    computed_at: UTCDateTime | None
    warning: InsightsWarning | None


class InsightsExtensionList(Schema):
    items: list[InsightsExtensionOut]


class InsightsExtensionChoiceIn(Schema):
    """Turn a personal extension on, or change what it may have: the totals it gets and its settings."""

    model_config = ConfigDict(extra="forbid")

    inputs: list[str] = Field(default_factory=list, max_length=8)
    settings: dict[str, Any] = Field(default_factory=dict)


class InsightsExtensionDays(Schema):
    """Ask again: for a widget or report the days it is about (both included)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: date | None = Field(default=None, alias="from")
    to: date | None = None


class InsightsExtensionBlock(Schema):
    """One part of what a widget or report shows: the fields of a module block of this ``type`` (docs/API.md, "Modules"), or
    a ``chart`` with ``chart`` (line, area, bar, donut, radar or table) and its numbers as an InsightsResult."""

    model_config = ConfigDict(extra="allow")

    type: str
    chart: str | None = None
    title: str | None = None
    result: InsightsResult | None = None


class InsightsExtensionContent(Schema):
    """What a module's widget or report says for some days. ``status``: ``ready`` (``stale``: an older answer while the module
    is asked again), ``waiting`` (``job_id`` is asking), ``failed`` (``warning`` says so), ``not_allowed`` (not turned on),
    ``off`` (the module is turned off) or ``gone``."""

    module_id: str
    module_name: str | None
    key: str
    kind: Literal["widget", "report"] | None
    label: str | None
    status: Literal["ready", "waiting", "failed", "not_allowed", "off", "gone"]
    title: str | None
    blocks: list[InsightsExtensionBlock]
    from_: date = Field(alias="from")
    to: date
    computed_at: UTCDateTime | None
    stale: bool
    warning: InsightsWarning | None
    job_id: uuid.UUID | None


class InsightsReportedCharge(Schema):
    """What a module says a storage provider charged. Reported by the module, never checked by Sonara."""

    module_id: str
    module_name: str
    key: str
    label: str
    provider: uuid.UUID
    from_: date = Field(alias="from")
    to: date
    amount: float
    currency: str
    final: bool
    computed_at: UTCDateTime


class InsightsReportedCharges(Schema):
    items: list[InsightsReportedCharge]
