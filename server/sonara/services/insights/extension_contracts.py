"""What a module is asked and what it may answer, for each kind of ``insights_extensions`` (decisions §16; the manifest
section is in ``services/modules/manifest.py``, who asks and when in ``extensions.py``).

Every call is ``POST /sonara/v1/insights/<key>/<operation>`` with ``{version, kind, scope, config, …}``. The kinds, each with
its operation, what it is sent besides those four, and what it answers:

* ``metric`` (``values``): ``{from, to, inputs, withheld}`` → ``{values: [{day, value}], currency?}``. Days are the person's (the
  server's: UTC). A day that is left out, or whose value is null, isn't known: it is never shown as 0. ``currency`` is
  needed for the unit ``money``.
* ``dimension`` (``labels``): ``{recordings: [{ref, title, artists, album, year, duration_ms, isrc,
  musicbrainz_recording_id}]}`` →
  ``{values: [{id, label}], labels: {ref: [id]}}``. At most 50 labels for the whole library, at most 5 for a recording, one
  unless the manifest says ``multiple``. A recording that is left out has no label.
* ``widget`` (``content``) and ``report`` (``document``): ``{from, to, inputs, withheld}`` → ``{title?, blocks}``: plain blocks
  (:data:`BLOCKS`), without links, buttons or anything that runs, and ``chart``, numbers that Sonara draws
  (:class:`Chart`).
* ``billing`` (``charges``): ``{from, to, providers: [{ref, kind, flavor}]}`` → ``{charges: [{provider, from, to, amount, currency,
  final}]}``. ``ref`` is the provider's id, as *Storage* shows it, so a module with several accounts can tell them apart by
  its own settings.
* ``export`` (``file``): ``{title, period, columns, rows, totals, currency}`` → ``{text}`` or ``{base64}``: the file, at most
  :data:`MAX_FILE_BYTES`. Sonara names it and says what it is, from the manifest.

**Strict.** An answer that doesn't fit is dropped whole; what was known before stays. Text becomes plain text. Numbers
are finite.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from sonara.core.text import plain_text
from sonara.core.timeutil import utc_iso
from sonara.services.insights import registry
from sonara.services.insights.query import periods
from sonara.services.modules import extensions as module_blocks
from sonara.services.modules.manifest import INSIGHTS_UNITS

__all__ = [
    "BLOCKS",
    "MAX_FILE_BYTES",
    "MAX_LABELS",
    "MAX_LABELS_EACH",
    "BadAnswer",
    "Charge",
    "Chart",
    "Labels",
    "Values",
    "chart_result",
    "most_series",
    "read_charges",
    "read_content",
    "read_file",
    "read_labels",
    "read_values",
    "shown_blocks",
]

MAX_LABELS, MAX_LABELS_EACH = 50, 5
MAX_BLOCKS = {"widget": 6, "report": 40}
MAX_CHARTS = {"widget": 2, "report": 12}
MAX_POINTS = {"name": 50, "time": 1000}
MAX_SERIES = 6
ONE_SERIES = ("donut",)  # it draws one measure, so a module sends no more than it shows
MAX_CHARGES = 200
MAX_AMOUNT = 1e15
# a module's answer is at most 1 MB of JSON (client.MAX_BYTES), and base64 needs a third more than the file
MAX_FILE_BYTES = 700_000
LABEL_ID = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
CURRENCY = r"^[A-Z]{3}$"


class BadAnswer(Exception):
    """An answer that doesn't fit, with what is wrong with it (for the module's log, never with its content)."""


class _Shape(BaseModel):
    """Unknown keys are ignored, so a newer module can say more; wrong types and numbers without an end are refused."""

    model_config = ConfigDict(extra="ignore", strict=True, allow_inf_nan=False)


def _parse[T: BaseModel](shape: type[T], answer: Mapping[str, Any]) -> T:
    try:
        return shape.model_validate(dict(answer))
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False, include_context=False)[0]
        raise BadAnswer(f"{'.'.join(str(p) for p in first['loc']) or 'answer'}: {first['msg']}") from None


def _day(value: str) -> date:
    """A day written like 2026-12-18. ValueError otherwise."""
    if len(value) != 10:
        raise ValueError("a day like 2026-12-18")
    return date.fromisoformat(value)


# --- metric -----------------------------------------------------------------------------------------------------------


class _Value(_Shape):
    day: str = Field(max_length=10)
    value: float | None = Field(ge=-MAX_AMOUNT, le=MAX_AMOUNT)


class _Values(_Shape):
    values: list[_Value] = Field(max_length=4000)
    currency: str | None = Field(default=None, pattern=CURRENCY)


@dataclass(frozen=True)
class Values:
    """``values``: only the days with a number."""

    values: dict[str, float]
    currency: str | None = None


def read_values(answer: Mapping[str, Any], *, first: date, last: date, unit: str) -> Values:
    found = _parse(_Values, answer)
    if unit == "money" and found.currency is None:
        raise BadAnswer("currency: needed for amounts of money")
    out: dict[str, float] = {}
    seen: set[str] = set()
    for index, item in enumerate(found.values):
        try:
            day = _day(item.day)
        except ValueError:
            raise BadAnswer(f"values.{index}.day: a day like 2026-12-18") from None
        if not first <= day <= last:
            raise BadAnswer(f"values.{index}.day: a day that wasn't asked for")
        if item.day in seen:
            raise BadAnswer(f"values.{index}.day: a day is there twice")
        seen.add(item.day)
        if item.value is not None:
            out[item.day] = item.value
    return Values(out, found.currency if unit == "money" else None)


# --- dimension --------------------------------------------------------------------------------------------------------


class _Label(_Shape):
    id: str = Field(pattern=LABEL_ID)
    label: str = Field(min_length=1, max_length=200)


class _Labels(_Shape):
    values: list[_Label] = Field(default_factory=list, max_length=MAX_LABELS)
    labels: dict[str, list[str]] = Field(default_factory=dict, max_length=1000)


@dataclass(frozen=True)
class Labels:
    """``values``: id → name, the ones known before included. ``labels``: ids per recording that was sent."""

    values: dict[str, str]
    labels: dict[str, list[str]]


def read_labels(
    answer: Mapping[str, Any], *, refs: Sequence[str], known: Mapping[str, str], multiple: bool
) -> Labels:
    found = _parse(_Labels, answer)
    values = dict(known)
    for index, item in enumerate(found.values):
        name = plain_text(item.label, 60)
        if not name:
            raise BadAnswer(f"values.{index}.label: empty")
        values[item.id] = name
    if len(values) > MAX_LABELS:
        raise BadAnswer(f"values: at most {MAX_LABELS} labels for the whole library")
    sent = set(refs)
    most = MAX_LABELS_EACH if multiple else 1
    for ref, ids in found.labels.items():
        if ref not in sent:
            raise BadAnswer("labels: a recording that wasn't sent")
        if len(ids) > most or len(set(ids)) != len(ids):
            raise BadAnswer(
                f"labels: at most {most} different label{'s' if most > 1 else ''} for a recording"
            )
        if any(i not in values for i in ids):
            raise BadAnswer("labels: a label that isn't in values")
    return Labels(values, {ref: list(found.labels.get(ref, ())) for ref in refs})


# --- widget and report ------------------------------------------------------------------------------------------------


class _Series(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    label: str = Field(min_length=1, max_length=60)
    values: list[float | None] = Field(max_length=MAX_POINTS["time"])


class Chart(BaseModel):
    """Numbers that Sonara draws like its own charts. ``along``: what ``points`` are: names, or days, weeks (their first day),
    months (2026-12), quarters (2026-Q4) or years in their order. Each series has one value per point; null: not known."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    type: Literal["chart"]
    chart: Literal["line", "area", "bar", "donut", "radar", "table"]
    title: str | None = Field(default=None, max_length=100)
    unit: str = "count"
    currency: str | None = Field(default=None, pattern=CURRENCY)
    estimated: bool = False
    along: Literal["name", "day", "week", "month", "quarter", "year"] = "name"
    points: list[str] = Field(min_length=1, max_length=MAX_POINTS["time"])
    series: list[_Series] = Field(min_length=1, max_length=MAX_SERIES)

    @field_validator("unit")
    @classmethod
    def _unit(cls, value: str) -> str:
        if value not in INSIGHTS_UNITS:
            raise ValueError(f"one of {', '.join(INSIGHTS_UNITS)}")
        return value

    @model_validator(mode="after")
    def _fits(self) -> Chart:
        timed = self.along != "name"
        kind = registry.WIDGET_TYPES[self.chart]
        if len(self.points) > MAX_POINTS["time" if timed else "name"]:
            raise ValueError(f"at most {MAX_POINTS['name']} names")
        if len(set(self.points)) != len(self.points):
            raise ValueError("a point is there twice")
        if timed:
            for point in self.points:
                periods.bucket_span(self.along, point)  # type: ignore[arg-type]
            if self.points != sorted(self.points):
                raise ValueError("points along time are in their order")
        elif any(not 1 <= len(p) <= 100 for p in self.points):
            raise ValueError("a name has 1 to 100 characters")
        if kind.time and not timed:
            raise ValueError(f"a {self.chart} chart runs along time")
        if len(self.series) > (most := most_series(self.chart)):
            raise ValueError(f"a {self.chart} chart has {most} series")
        if any(len(s.values) != len(self.points) for s in self.series):
            raise ValueError("each series has one value per point")
        if any(v is not None and abs(v) > MAX_AMOUNT for s in self.series for v in s.values):
            raise ValueError("a value is too large")
        if kind.parts and any(v is not None and v < 0 for s in self.series for v in s.values):
            raise ValueError("parts of a whole can't be negative")
        if self.unit == "money" and self.currency is None:
            raise ValueError("amounts of money need a currency")
        return self


def most_series(chart: str) -> int:
    return 1 if chart in ONE_SERIES else min(MAX_SERIES, registry.WIDGET_TYPES[chart].metrics[1])


_PLAIN = (module_blocks.Heading, module_blocks.Text, module_blocks.Stats, module_blocks.ListBlock, module_blocks.Table,
          module_blocks.Badge, module_blocks.Divider, module_blocks.Chips, module_blocks.Properties, module_blocks.Progress,
          module_blocks.Callout)  # fmt: skip
Block = Annotated[
    module_blocks.Heading | module_blocks.Text | module_blocks.Stats | module_blocks.ListBlock | module_blocks.Table
    | module_blocks.Badge | module_blocks.Divider | module_blocks.Chips | module_blocks.Properties
    | module_blocks.Progress | module_blocks.Callout | Chart,
    Field(discriminator="type"),
]  # fmt: skip
BLOCKS: tuple[str, ...] = (*(b.model_fields["type"].annotation.__args__[0] for b in _PLAIN), "chart")  # type: ignore[union-attr]
_BLOCKS: TypeAdapter[list[Any]] = TypeAdapter(list[Block])
_LEADS_AWAY = ("href", "track_id")  # links and tracks: what is stored may be shared, printed and sent


class _Content(_Shape):
    title: str | None = Field(default=None, max_length=100)
    blocks: list[dict[str, Any]] = Field(min_length=1, max_length=max(MAX_BLOCKS.values()))


def _leads_away(value: Any) -> bool:
    if isinstance(value, dict):
        return any(value.get(k) is not None for k in _LEADS_AWAY) or any(
            _leads_away(v) for v in value.values()
        )
    return isinstance(value, list) and any(_leads_away(v) for v in value)


def _plain(value: Any, key: str = "") -> Any:
    """The same with every text as plain text (lines of a longer text stay lines)."""
    if isinstance(value, str):
        if key in ("type", "chart", "along", "tone", "unit", "currency"):
            return value
        lines = (plain_text(line, 2000) for line in value.split("\n"))
        return "\n".join(lines).strip() if key == "text" else plain_text(value, 2000)
    if isinstance(value, dict):
        return {k: _plain(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v, key) for v in value]
    return value


def read_content(answer: Mapping[str, Any], *, kind: str) -> dict[str, Any]:
    """``{title, blocks}`` as it is stored."""
    found = _parse(_Content, answer)
    if len(found.blocks) > MAX_BLOCKS[kind]:
        raise BadAnswer(f"blocks: at most {MAX_BLOCKS[kind]} in a {kind}")
    try:
        blocks = [b.model_dump(mode="json", exclude_none=True) for b in _BLOCKS.validate_python(found.blocks)]
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False, include_context=False)[0]
        raise BadAnswer(f"blocks.{'.'.join(str(p) for p in first['loc'])}: {first['msg']}") from None
    if sum(b["type"] == "chart" for b in blocks) > MAX_CHARTS[kind]:
        raise BadAnswer(f"blocks: at most {MAX_CHARTS[kind]} charts in a {kind}")
    if _leads_away(blocks):
        raise BadAnswer("blocks: no links and no track ids here")
    return {"title": plain_text(found.title, 100) or None, "blocks": _plain(blocks)}


def chart_result(chart: Mapping[str, Any], *, computed_at: datetime, external: str) -> dict[str, Any]:
    """A stored chart as an answer of the query engine (``schemas.insights.InsightsResult``), so everything that draws one
    draws it: the website, pictures, PDF files. ``external``: the module it comes from."""
    along, points = str(chart.get("along", "name")), [str(p) for p in chart["points"]]
    basis = "estimated" if chart.get("estimated") else "measured"
    timed = along != "name"
    column = {"entity": None, "definition": None, "basis": basis, "external": external}
    columns: list[dict[str, Any]] = [
        {**column, "key": "point", "label": "Period" if timed else "Name", "kind": "dimension", "unit": None,
         "type": "time" if timed else "choice", "grain": along if timed else None, "additive": True}
    ]  # fmt: skip
    additive = registry.WIDGET_TYPES[str(chart["chart"])].parts
    series = list(chart["series"])
    columns += [
        {**column, "key": f"series_{n}", "label": s["label"], "kind": "metric", "unit": chart.get("unit", "count"),
         "type": None, "grain": None, "additive": additive}
        for n, s in enumerate(series)
    ]  # fmt: skip
    rows = [
        {"keys": {"point": {"id": point, "label": periods.bucket_label(along, point) if timed else point,  # type: ignore[arg-type]
                            "image": None, "detail": None}},
         "values": {f"series_{n}": {"value": s["values"][i]} for n, s in enumerate(series)},
         "drill": None, "rank": None, "rank_change": None}
        for i, point in enumerate(points)
    ]  # fmt: skip
    if timed:
        first, end = periods.bucket_span(along, points[0])[0], periods.bucket_span(along, points[-1])[1]  # type: ignore[arg-type]
        period = periods.Span(first, end, end, "range", "").out()
    else:
        day = computed_at.date()
        period = periods.Span(day, day, day, "day", "").out()
    totals = {
        f"series_{n}": {"value": sum(v for v in s["values"] if v is not None) if additive else None}
        for n, s in enumerate(series)
    }
    return {
        "query": {}, "labels": {}, "period": period, "comparison": None, "columns": columns, "rows": rows, "other": [],
        "totals": totals, "total_rows": len(rows), "coverage": [], "currency": chart.get("currency"),
        "basis": basis, "warnings": [], "computed_at": utc_iso(computed_at), "data_through": period["to"],
        "calculation_version": registry.CALCULATION_VERSION, "cached": True,
    }  # fmt: skip


def shown_blocks(
    content: Mapping[str, Any], *, computed_at: datetime, external: str
) -> Iterator[dict[str, Any]]:
    """Stored blocks as they are shown: a chart as ``{type: "chart", chart, title, result}``."""
    for block in content.get("blocks") or ():
        if block.get("type") == "chart":
            yield {"type": "chart", "chart": block["chart"], "title": block.get("title"),
                   "result": chart_result(block, computed_at=computed_at, external=external)}  # fmt: skip
        else:
            yield dict(block)


# --- billing ----------------------------------------------------------------------------------------------------------


class _Charge(_Shape):
    provider: str = Field(max_length=64)
    from_: str = Field(alias="from", max_length=10)
    to: str = Field(max_length=10)
    amount: float = Field(ge=0, le=1e9)
    currency: str = Field(pattern=CURRENCY)
    final: bool = False


class _Charges(_Shape):
    charges: list[_Charge] = Field(max_length=MAX_CHARGES)


@dataclass(frozen=True)
class Charge:
    """What a provider charged for some days (both included). ``final``: the bill is closed."""

    provider: str
    first: date
    last: date
    amount: float
    currency: str
    final: bool

    def out(self) -> dict[str, Any]:
        return {"provider": self.provider, "from": self.first.isoformat(), "to": self.last.isoformat(),
                "amount": self.amount, "currency": self.currency, "final": self.final}  # fmt: skip


def read_charges(answer: Mapping[str, Any], *, providers: Sequence[str]) -> list[Charge]:
    found = _parse(_Charges, answer)
    out: list[Charge] = []
    seen = set()
    for index, item in enumerate(found.charges):
        if item.provider not in providers:
            raise BadAnswer(f"charges.{index}.provider: a provider that wasn't sent")
        try:
            first, last = _day(item.from_), _day(item.to)
        except ValueError:
            raise BadAnswer(f"charges.{index}: days like 2026-12-18") from None
        if last < first or (last - first).days > 366:
            raise BadAnswer(f"charges.{index}: a charge is for 1 to 366 days")
        if (item.provider, first, last) in seen:
            raise BadAnswer(f"charges.{index}: the same days are there twice")
        seen.add((item.provider, first, last))
        out.append(Charge(item.provider, first, last, round(item.amount, 6), item.currency, item.final))
    return out


# --- export -----------------------------------------------------------------------------------------------------------


class _File(_Shape):
    text: str | None = None
    base64: str | None = None


def read_file(answer: Mapping[str, Any]) -> bytes:
    found = _parse(_File, answer)
    if (found.text is None) == (found.base64 is None):
        raise BadAnswer("file: exactly one of text and base64")
    if found.text is not None:
        content = found.text.encode("utf-8", "replace")
    else:
        try:
            content = base64.b64decode(re.sub(r"\s+", "", found.base64 or ""), validate=True)
        except (binascii.Error, ValueError):
            raise BadAnswer("base64: can't be read") from None
    if not content:
        raise BadAnswer("file: empty")
    if len(content) > MAX_FILE_BYTES:
        raise BadAnswer(f"file: at most {MAX_FILE_BYTES:,} bytes")
    return content
