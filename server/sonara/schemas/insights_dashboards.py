"""Sonara Insights: what dashboards and widgets look like in the API (Phase 43, builder IE). What a widget is, is
``services/insights/widgets.py``: one schema for the API and for everything that is stored."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import ConfigDict, Field

from sonara.schemas.common import Schema, UTCDateTime, Written
from sonara.schemas.insights import InsightsResult, InsightsSpan
from sonara.services.insights.query.schema import Compare, Period


class _In(Written):
    model_config = ConfigDict(extra="forbid")


# --- widgets --------------------------------------------------------------------------------------------------------------


class WidgetSize(Schema):
    w: int
    h: int


class WidgetPresetOut(Schema):
    """A ready-made widget this person may use: ``key`` goes into a widget's ``preset``."""

    key: str
    title: str
    description: str
    type: str
    group: str
    group_label: str
    query: dict[str, Any]
    size: WidgetSize
    options: dict[str, Any]


class WidgetPresetList(Schema):
    items: list[WidgetPresetOut]


class WidgetError(Schema):
    """Why a widget shows nothing: ``code`` as of any error of the API (``forbidden``, ``validation_error``,
    ``query_too_heavy`` with ``details.can_queue``…), or ``module_gone``, ``module_off``, ``module_not_allowed`` (the
    person hasn't turned it on), ``module_failed``."""

    code: str
    message: str
    details: dict[str, Any] | None = None


class WidgetMissing(Schema):
    """Something a filter names that is no longer in the library (or that this person may not see). ``widget`` null: in
    the page's own filter."""

    widget: str | None = None
    field: str
    entity: str
    id: str


class ModuleContent(Schema):
    """What a module answered for these days. ``blocks``: as in a module's own pages (``docs/API.md``, "Modules"), and
    ``{type: "chart", chart, title, result}`` with an answer like the query engine's. ``stale``: an older answer; a new one
    is on its way."""

    model_config = ConfigDict(extra="ignore")

    module_id: str
    module_name: str | None
    key: str
    kind: str | None
    label: str | None
    status: str
    title: str | None
    blocks: list[dict[str, Any]]
    from_: str = Field(alias="from")
    to: str
    computed_at: UTCDateTime | None
    stale: bool
    warning: dict[str, Any] | None
    job_id: uuid.UUID | None


class WidgetAnswer(Schema):
    """What a widget shows. ``state`` ``waiting``: there was no time left; ask again for it (with a ``module``: once the
    job ``module.job_id`` is done). ``query``: the complete
    question, with the page's period, comparison and filters in it (it opens in the builder as it is). ``reasons``: why the answer
    can't be drawn the way the widget says, though it could when it was saved: show a table. ``notes``: sentences to
    show with it."""

    id: str
    type: str
    title: str
    state: Literal["ready", "waiting", "failed"]
    query: dict[str, Any] | None
    result: InsightsResult | None
    module: ModuleContent | None
    error: WidgetError | None
    notes: list[str]
    missing: list[WidgetMissing]
    reasons: list[str]


# --- dashboards -----------------------------------------------------------------------------------------------------------


class DashboardSummary(Schema):
    """``administrative``: it shows numbers that need a permission. ``version`` goes along with every change."""

    id: uuid.UUID
    name: str
    description: str
    icon: str | None
    position: int
    is_default: bool
    template_key: str | None
    version: int
    widgets: int
    administrative: bool
    created_at: UTCDateTime
    updated_at: UTCDateTime


class DashboardList(Schema):
    """``limit``: how many a person can keep."""

    items: list[DashboardSummary]
    limit: int


class DashboardOut(DashboardSummary):
    """``config``: ``{sections: [{title, widgets}], period?, compare?, filters?, columns}``. ``titles``: what each widget is
    called (its own title, its preset's, or one made from its question). ``labels``: names of the ids in its filters."""

    config: dict[str, Any]
    titles: dict[str, str]
    labels: dict[str, str]
    missing: list[WidgetMissing]
    origin: dict[str, Any] | None


class DashboardIn(_In):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    icon: str | None = Field(default=None, max_length=40)
    config: dict[str, Any] = Field(default_factory=dict)


class DashboardUpdate(_In):
    """``version``: the one this was made from. A field that isn't given stays; ``icon`` null takes it away."""

    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    icon: str | None = Field(default=None, max_length=40)
    config: dict[str, Any] | None = None


class DashboardOrder(_In):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


class DashboardDefault(_In):
    on: bool = True


class DashboardCopy(_In):
    name: str | None = Field(default=None, min_length=1, max_length=200)


class _Asked(_In):
    widgets: list[str] | None = Field(default=None, max_length=40, description="Only these widgets")
    period: Period | None = None
    compare: Literal["none"] | Compare | Period | None = None
    filters: dict[str, Any] | None = Field(default=None, description="More conditions, for this time")


class DashboardAsk(_Asked):
    """All of it is optional: an empty body answers the dashboard as it is. ``fresh``: count again instead of taking it from
    the cache."""

    fresh: bool = False


class DashboardPreview(_Asked):
    """A definition that isn't saved (yet)."""

    config: dict[str, Any]


class DashboardData(Schema):
    """``waiting``: the widgets to ask for again. ``period``: the days the page is about (a widget may have its own)."""

    dashboard_id: uuid.UUID | None
    version: int | None
    period: InsightsSpan
    widgets: list[WidgetAnswer]
    waiting: list[str]


class LeftOut(Schema):
    title: str
    reason: str


class DashboardTemplateOut(Schema):
    """A built-in template. ``widgets``: the titles of what this person would get; ``left_out``: what isn't there, and
    why."""

    key: str
    name: str
    description: str
    icon: str
    available: bool
    widgets: list[str]
    left_out: list[LeftOut]


class DashboardTemplateList(Schema):
    items: list[DashboardTemplateOut]


class DashboardFromTemplate(_In):
    template: str = Field(min_length=1, max_length=64)
    name: str | None = Field(default=None, min_length=1, max_length=200)


class DashboardMade(Schema):
    dashboard: DashboardOut
    left_out: list[LeftOut]


class PortableLeftOut(Schema):
    """What stays here when a definition leaves: the condition on ``field`` is in the file, but not what it was set to."""

    widget: str | None
    title: str | None
    field: str
    kind: str | None


class PortableOut(Schema):
    """``file``: save it as ``filename``. ``left_out``: what isn't in it."""

    file: dict[str, Any]
    filename: str
    left_out: list[PortableLeftOut]


class PortableIn(_In):
    """``file``: the contents of a file that was exported. ``preview``: only say what would happen."""

    file: dict[str, Any]
    name: str | None = Field(default=None, min_length=1, max_length=200)
    preview: bool = False


class PortableUnmatched(Schema):
    """``reason``: ``missing`` (not in this library), ``several`` (more than one has that name) or ``private`` (it belongs to the
    person or the server the file comes from). The condition matches nothing until something is chosen."""

    widget: str | None
    title: str | None
    field: str | None
    kind: str | None
    name: str | None
    reason: Literal["missing", "several", "private"]


class PortableProblem(Schema):
    widget: str
    title: str
    reason: str


class PortableReview(Schema):
    name: str
    widgets: int
    unmatched: list[PortableUnmatched]
    problems: list[PortableProblem]


class DashboardImported(Schema):
    """``dashboard`` null: it was only a preview."""

    dashboard: DashboardOut | None
    review: PortableReview
