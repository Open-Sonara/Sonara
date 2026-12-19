"""What can be asked: the query, its filters and its period (decisions §8).

One schema for the website, saved filters, dashboards, reports, exports, Flow and API keys. It is strict: unknown keys
and wrong types are refused, never ignored. What a query means for its dataset (does the metric exist, may this person
use it) is checked in ``engine.prepare``; filter trees in ``filters.py``, where every message names the place in the tree.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

from sonara.core.errors import ValidationFailed
from sonara.core.text import storable

__all__ = [
    "MAX_DIMENSIONS",
    "MAX_LIMIT",
    "MAX_METRICS",
    "MAX_OFFSET",
    "PRESETS",
    "Compare",
    "CompareRequest",
    "InsightsQuery",
    "ItemsRequest",
    "Period",
    "Preset",
    "Sort",
    "parse",
    "problems",
]

MAX_METRICS = 6
MAX_DIMENSIONS = 3
MAX_LIMIT = 500
MAX_OFFSET = 100_000
DEFAULT_LIMIT = 20

Preset = Literal["today", "yesterday", "last_7", "last_30", "last_90", "last_365", "week", "month", "quarter", "year",
                 "last_week", "last_month", "last_quarter", "last_year", "lifetime"]  # fmt: skip
PRESETS: tuple[str, ...] = get_args(Preset)
Compare = Literal["previous", "year_before"]
# a metric or a dimension; ``module:<module id>:<key>`` is one a module adds
Key = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^([a-z][a-z0-9_.]{0,63}|module:[a-z0-9._-]{3,64}:[a-z][a-z0-9_]{1,31})$",
    ),
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)


class Period(_Strict):
    """Exactly one of: a preset; two dates (both included); a Time Machine period (``year:2015``, ``month:2017-06``,
    ``season:2017-summer``, ``era:<id>``…). Days are the person's, in their time zone."""

    preset: Preset | None = None
    from_: date | None = Field(default=None, alias="from")
    to: date | None = None
    spec: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def _one(self) -> Period:
        dates = self.from_ is not None or self.to is not None
        if sum((self.preset is not None, dates, self.spec is not None)) != 1:
            raise ValueError("give one of: a preset, from and to, or a spec such as year:2015")
        if dates:
            if self.from_ is None or self.to is None:
                raise ValueError("a period of dates needs both from and to")
            if self.to < self.from_:
                raise ValueError("a period ends on or after the day it starts")
        return self

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


class Sort(_Strict):
    """``by`` is one of the query's metrics or dimensions (a dimension sorts by its name)."""

    by: Key
    direction: Literal["asc", "desc"] = "desc"


class InsightsQuery(_Strict):
    """One question. With one dimension ``limit`` counts rows. With more, it counts the values of the first dimension
    that is ranked (an artist, not a day), and each comes with all its values of the others."""

    dataset: Key
    metrics: list[Key] = Field(min_length=1, max_length=MAX_METRICS)
    dimensions: list[Key] = Field(default_factory=list, max_length=MAX_DIMENSIONS)
    filters: Annotated[dict[str, Any], AfterValidator(storable)] | None = Field(
        default=None,
        description='{"all": [...]}, {"any": [...]}, {"not": ...} or {"field", "op", "value"}; at most 5 levels and 60 conditions',
    )
    period: Period = Field(default_factory=lambda: Period(preset="last_30"))
    compare: Compare | Period | None = None
    sort: list[Sort] = Field(default_factory=list, max_length=3)
    limit: int | None = Field(default=None, ge=1, le=MAX_LIMIT)
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET)
    other: bool = Field(default=False, description="Add a row for everything below the last one shown")

    @model_validator(mode="after")
    def _distinct(self) -> InsightsQuery:
        for name in ("metrics", "dimensions"):
            values = getattr(self, name)
            if len(set(values)) != len(values):
                raise ValueError(f"{name} names something twice")
        return self

    def dump(self) -> dict[str, Any]:
        """As it was asked, ready to be stored."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True, exclude_defaults=False)


class ItemsRequest(_Strict):
    """The tracks behind a filter: for "show these tracks", playlists and exports of a row."""

    dataset: Key
    filters: Annotated[dict[str, Any], AfterValidator(storable)] | None = None
    period: Period = Field(default_factory=lambda: Period(preset="last_30"))
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=MAX_OFFSET)


class CompareRequest(_Strict):
    """Two to four periods side by side (58.20). ``more``: up to two others ``period`` is compared with besides ``to``.
    ``sections``: only these (default: every one this person may see)."""

    period: Period
    to: Compare | Period = "previous"
    more: list[Period] = Field(default_factory=list, max_length=2)
    sections: list[Key] | None = Field(default=None, max_length=30)


def problems(exc: ValidationError, prefix: str = "") -> dict[str, list[str]]:
    """Pydantic's errors as ``{field: [message]}``, the place of each written like ``period.from``."""
    fields: dict[str, list[str]] = {}
    for err in exc.errors():
        parts = [
            str(p)
            for p in err["loc"]
            if not (isinstance(p, str) and (p[:1].isupper() or p.startswith("literal[")))
        ]
        name = ".".join([*([prefix] if prefix else []), *parts]) or "query"
        message = str(err["msg"]).removeprefix("Value error, ")
        if err["type"] == "extra_forbidden":
            message = "is not something a query has"
        if message not in fields.setdefault(name, []):
            fields[name].append(message)
    return fields


def parse[M: BaseModel](model: type[M], raw: Any, prefix: str = "") -> M:
    """Read a stored or nested definition; ValidationFailed names what is wrong with it."""
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise ValidationFailed(problems(exc, prefix)) from exc
