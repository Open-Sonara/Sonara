"""Files made of answers (58.42): one answer, or a page of them (a report, a dashboard, a comparison), as CSV, JSON, JSON
Lines, PDF or a picture. What is in them is documented in ``docs/API.md`` ("Files").

* **One answer as CSV or JSON Lines**: a line for each row, with ``rank``, then each grouping with its name and its id
  (``artist``, ``artist_id``), then each measure as a plain number in its unit (``listened_ms``), with ``_before``,
  ``_change`` and ``_percent`` beside it when the answer compares. "Other" comes last.
* **A page as CSV or JSON Lines**: one long list, a line for each measure of each row of each part.
* **JSON**: the answers as the API gives them, with what they rest on.
* **PDF and pictures** are drawn by ``render/``. What it has no drawing for is shown as something else, and :attr:`Made.notes`
  says so.

A cell that a spreadsheet would run as a formula is made text by ``core/csv.py``, through which everything here is written.
Other people's names are left out unless they're asked for (:func:`without_names`): files are passed on.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sonara.core.csv import csv_lines, encoded, json_document, json_lines
from sonara.core.timeutil import utc_iso
from sonara.services.insights.query import datasets, filters

__all__ = ["MEDIA_TYPES", "NOT_FOR_MODULES", "Made", "Page", "Part", "about_people", "answer_file", "answer_rows", "days_of",
           "page_file", "page_of", "page_rows", "picture", "without_names"]  # fmt: skip

MEDIA_TYPES = {
    "csv": "text/csv; charset=utf-8", "json": "application/json", "jsonl": "application/x-ndjson",
    "png": "image/png", "svg": "image/svg+xml", "pdf": "application/pdf",
}  # fmt: skip
VERSION = 1
NOT_FOR_MODULES = "This is about other people on this server, so a module doesn't get it. Choose one of Sonara's own formats."
_PEOPLE = frozenset({"account", "listener_device"})
_INSTEAD = {
    "treemap": "a donut",
    "scatter": "a table",
    "radar": "a table",
    "sankey": "a table",
    "timeline": "a table",
}
PAGE_COLUMNS = ("section", "part", "title", "rank", "group_1", "value_1", "id_1", "group_2", "value_2", "id_2",
                "group_3", "value_3", "id_3", "measure", "unit", "value", "before", "change", "percent")  # fmt: skip


@dataclass
class Part:
    """One widget of a page. ``result``: an answer of the query engine; ``blocks``: what a module said; ``error``: why it has
    neither; ``data``: what else a section said (JSON files only)."""

    title: str = ""
    type: str = "table"
    id: str = ""
    result: dict[str, Any] | None = None
    text: str | None = None
    note: str | None = None
    metric: str | None = None
    blocks: Sequence[Mapping[str, Any]] = ()
    error: str | None = None
    data: Any = None


@dataclass
class Page:
    """``name``: what kind of page (``report``, ``dashboard``, ``comparison``, ``taste``). ``sections``: ``(title, parts)``.
    ``lines``: small lines under the title. ``data``: more for the JSON file."""

    title: str
    name: str
    sections: Sequence[tuple[str, Sequence[Part]]]
    period: Mapping[str, Any] | None = None
    lines: Sequence[str] = ()
    as_of: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)

    @property
    def parts(self) -> Iterator[tuple[str, Part]]:
        for title, parts in self.sections:
            for part in parts:
                yield title, part


@dataclass
class Made:
    """A file in pieces. ``notes``: what to tell the person about it, complete when all pieces are read."""

    pieces: Iterable[bytes]
    notes: list[str] = field(default_factory=list)


# --- people's names -------------------------------------------------------------------------------------------------------


def without_names(results: Sequence[dict[str, Any] | None]) -> tuple[list[dict[str, Any] | None], bool]:
    """The same answers with "Person 1", "Person 2" instead of people and "Device 1" instead of their devices, the same one
    with the same number in all of them; and whether there were any."""
    names = _Numbers()
    out: list[dict[str, Any] | None] = []
    for result in results:
        about = _about_people(result) if result is not None else {}
        if result is None or not about:
            out.append(result)
            continue
        result = copy.deepcopy(result)
        for row in (*result["rows"], *(result.get("other") or ())):
            for name in about.keys() & row["keys"].keys():
                key = row["keys"][name]
                if key["id"] is not None:
                    key.update(id=None, label=names.of(about[name], key["id"]), image=None, detail=None)
                    row["drill"] = None
        _unname(result["query"].get("filters"), about, names, result.get("labels") or {})
        out.append(result)
    return out, bool(names.given)


class _Numbers:
    def __init__(self) -> None:
        self.given: dict[tuple[str, str], str] = {}
        self.counts: dict[str, int] = {}

    def of(self, kind: str, what: str) -> str:
        if (kind, what) not in self.given:
            self.counts[kind] = self.counts.get(kind, 0) + 1
            self.given[kind, what] = f"{kind} {self.counts[kind]}"
        return self.given[kind, what]


def about_people(dataset: datasets.Dataset, dimensions: Iterable[str], tree: dict[str, Any] | None) -> bool:
    """Whether a question is about who, or whose: by person or device, or only some of them."""
    return not _people_fields(dataset).keys().isdisjoint({*dimensions, *filters.used_fields(tree)})


def _people_fields(dataset: datasets.Dataset) -> dict[str, str]:
    return {key: field.label for key, field in dataset.filter_fields().items() if field.subject == "person"} | {
        d.key: d.label for d in dataset.dimensions if d.subject == "person"
    }  # fmt: skip


def _about_people(result: Mapping[str, Any]) -> dict[str, str]:
    """The fields of an answer that say who, or whose: ``{field: "Person"}``."""
    dataset = datasets.get(result["query"]["dataset"])
    if dataset is not None:
        return _people_fields(dataset)
    # kept from a dataset that isn't there any more
    return {c["key"]: c["label"] for c in result["columns"] if c.get("entity") in _PEOPLE}


def _unname(tree: Any, about: Mapping[str, str], names: _Numbers, labels: dict[str, str]) -> None:
    """People whom the question itself names, in its filters."""
    if not isinstance(tree, dict):
        return
    for group in ("all", "any"):
        for one in tree.get(group) or ():
            _unname(one, about, names, labels)
    _unname(tree.get("not"), about, names, labels)
    if tree.get("field") not in about or "value" not in tree:
        return
    kind, value = about[tree["field"]], tree["value"]
    for one in value if isinstance(value, list) else [value]:
        labels.pop(str(one), None)
    tree["value"] = (
        [names.of(kind, str(v)) for v in value] if isinstance(value, list) else names.of(kind, str(value))
    )


# --- rows -----------------------------------------------------------------------------------------------------------------


def _columns(result: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    columns = result["columns"]
    return [c for c in columns if c["kind"] == "dimension"], [c for c in columns if c["kind"] != "dimension"]


def _rows(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Its rows, what was left over last; an answer without groupings has one row, the whole."""
    if not _columns(result)[0]:
        return [{"keys": {}, "values": result["totals"], "rank": None}]
    return [*result["rows"], *(result.get("other") or ())]


_BESIDE = (("before", "previous"), ("change", "change"), ("percent", "percent"))


def answer_rows(result: Mapping[str, Any]) -> tuple[list[str], Iterator[dict[str, Any]]]:
    """The columns and the rows of one answer, flat: what a CSV and a JSON Lines file hold."""
    dimensions, metrics = _columns(result)
    compared = result.get("comparison") is not None
    ranked = any(row.get("rank") is not None for row in result["rows"])
    columns = ["rank"] if ranked else []
    for dimension in dimensions:
        columns += [dimension["key"], f"{dimension['key']}_id"]
    for metric in metrics:
        columns.append(metric["key"])
        if compared:
            columns += [f"{metric['key']}_{name}" for name, _ in _BESIDE]

    def rows() -> Iterator[dict[str, Any]]:
        for row in _rows(result):
            found: dict[str, Any] = {"rank": row.get("rank")} if ranked else {}
            for dimension in dimensions:
                key = row["keys"].get(dimension["key"]) or {}
                found[dimension["key"]], found[f"{dimension['key']}_id"] = key.get("label"), key.get("id")
            for metric in metrics:
                value = row["values"].get(metric["key"]) or {}
                found[metric["key"]] = value.get("value")
                if compared:
                    found.update({f"{metric['key']}_{name}": value.get(key) for name, key in _BESIDE})
            yield found

    return columns, rows()


def page_rows(page: Page) -> Iterator[dict[str, Any]]:
    """Every number of a page, one a line (:data:`PAGE_COLUMNS`). Texts and what modules said have none."""
    for number, (section, part) in enumerate(page.parts, 1):
        result = part.result
        if result is None:
            continue
        dimensions, metrics = _columns(result)
        for row in _rows(result):
            base: dict[str, Any] = dict.fromkeys(PAGE_COLUMNS)
            base.update(section=section or None, part=number, title=part.title, rank=row.get("rank"))
            for place, dimension in enumerate(dimensions[:3], 1):
                key = row["keys"].get(dimension["key"]) or {}
                base.update({f"group_{place}": dimension["key"], f"value_{place}": key.get("label"),
                             f"id_{place}": key.get("id")})  # fmt: skip
            for metric in metrics:
                value = row["values"].get(metric["key"]) or {}
                yield {**base, "measure": metric["key"], "unit": _unit(metric, result), "value": value.get("value"),
                       **{name: value.get(key) for name, key in _BESIDE}}  # fmt: skip


def _unit(metric: Mapping[str, Any], result: Mapping[str, Any]) -> str | None:
    unit = metric.get("unit")
    return str(result.get("currency") or unit) if unit == "money" else unit


def _plain(result: Mapping[str, Any]) -> dict[str, Any]:
    """An answer for a JSON file: without what only means something in the app."""
    out = {k: v for k, v in result.items() if k != "cached"}
    for name in ("rows", "other"):
        out[name] = [{"keys": {k: {"id": v["id"], "label": v["label"], "detail": v["detail"]} for k, v in row["keys"].items()},
                      "values": row["values"], "rank": row["rank"], "rank_change": row["rank_change"]}
                     for row in result.get(name) or ()]  # fmt: skip
    return out


# --- files ----------------------------------------------------------------------------------------------------------------


def answer_file(
    result: dict[str, Any], fmt: str, *, title: str, created: datetime, look: str | None = None,
    metric: str | None = None, dark: bool = False,
) -> Made:  # fmt: skip
    """One answer as a file. ``look``: the type of widget it has on a page. ValueError with a sentence when it can't be drawn."""
    if fmt == "csv":
        columns, rows = answer_rows(result)
        return Made(encoded(csv_lines(columns, rows)))
    if fmt == "jsonl":
        return Made(encoded(json_lines(answer_rows(result)[1])))
    if fmt == "json":
        head = {
            "format": "sonara-insights-answer",
            "version": VERSION,
            "title": title,
            "exported_at": utc_iso(created),
        }
        plain = _plain(result)
        return Made(
            encoded(
                json_document(
                    {**head, **{k: v for k, v in plain.items() if k != "rows"}}, "rows", plain["rows"]
                )
            )
        )
    if fmt == "pdf":
        part = Part(title="", type=look or _look(result), result=result, metric=metric)
        return page_file(
            Page(title, "answer", [("", [part])], period=result["period"]), "pdf", created=created
        )
    return picture(result, fmt, title=title, look=look, metric=metric, dark=dark)


def _look(result: Mapping[str, Any]) -> str:
    from sonara.services.insights.render import results

    return results.suggest(result)


def _instead(look: str | None) -> str | None:
    """What to say when something is drawn as something else."""
    other = _INSTEAD.get(look or "")
    called = {"sankey": "flow diagram", "scatter": "scatter plot", "radar": "radar chart"}.get(
        look or "", look
    )
    return f"The {called} is shown as {other} in this file." if other else None


def picture(
    result: Mapping[str, Any], fmt: str, *, title: str = "", look: str | None = None, metric: str | None = None,
    dark: bool = False,
) -> Made:  # fmt: skip
    """An answer as a chart. ValueError with the reason when this kind can't show it."""
    from sonara.services.insights.render import charts, results, theme

    period = result.get("period") or {}
    spec = results.from_result(
        result, kind=look, title=title, subtitle=str(period.get("label") or ""), metric=metric
    )
    scene = charts.chart(spec, theme=theme.DARK if dark else theme.LIGHT)
    made = scene.png(2) if fmt == "png" else scene.svg()
    notes = [*made.notes, *filter(None, [_instead(look)])]
    return Made([made.data], notes)


def page_file(page: Page, fmt: str, *, created: datetime) -> Made:
    """A page as a file (no pictures: they show one part)."""
    if fmt == "csv":
        return Made(encoded(csv_lines(PAGE_COLUMNS, page_rows(page))), _left_out(page))
    if fmt == "jsonl":
        return Made(encoded(json_lines(page_rows(page))), _left_out(page))
    if fmt == "json":
        return Made(encoded(json_document({
            "format": f"sonara-insights-{page.name}", "version": VERSION, "title": page.title,
            "exported_at": utc_iso(created), "as_of": page.as_of, "period": page.period, **page.data,
        }, "parts", (_json_part(section, part) for section, part in page.parts))))  # fmt: skip
    if fmt != "pdf":
        raise ValueError("A picture shows one part of it. Choose which one, or make a PDF.")
    return _pdf(page, created)


def _json_part(section: str, part: Part) -> dict[str, Any]:
    out: dict[str, Any] = {
        "section": section or None,
        "id": part.id or None,
        "type": part.type,
        "title": part.title,
    }
    if part.text is not None:
        out["text"] = part.text
    if part.note:
        out["note"] = part.note
    if part.error:
        out["error"] = part.error
    if part.result is not None:
        out["result"] = _plain(part.result)
    if part.blocks:
        out["blocks"] = list(part.blocks)
    if part.data is not None:
        out["data"] = part.data
    return out


def _left_out(page: Page) -> list[str]:
    parts = [p for _, p in page.parts]
    notes = []
    if any(p.error for p in parts):
        notes.append("Parts that couldn't be counted aren't in this file.")
    if any(p.blocks for p in parts):
        notes.append("What modules added isn't in this file. JSON and PDF files have it.")
    if any(p.data is not None for p in parts):
        notes.append("What isn't a list of numbers is only in JSON files.")
    return notes


# --- PDF ------------------------------------------------------------------------------------------------------------------


def _pdf(page: Page, created: datetime) -> Made:
    from sonara.services.insights.render import pdf

    notes: list[str] = []
    blocks: list[pdf.Block] = []
    single = sum(1 for _ in page.parts) == 1
    for title, parts in page.sections:
        if title:
            blocks.append(pdf.Heading(title, 1))
        for part in parts:
            if part.title and not single:
                blocks.append(pdf.Heading(part.title, 2))
            blocks += _blocks(part, notes)
    wide = any(p.result is not None and len(p.result["columns"]) > 6 for _, p in page.parts)
    made = pdf.pdf(
        pdf.Document(
            page.title, created, blocks, period=days_of(page.period), lines=tuple(page.lines), landscape=wide
        )
    )
    if any(p.data is not None for _, p in page.parts):
        notes.append("What isn't a list of numbers is only in JSON files.")
    return Made([made.data], list(dict.fromkeys([*notes, *made.notes])))


def days_of(period: Mapping[str, Any] | None) -> str:
    """The days a page is about: ``February 2026 (1 Feb 2026 to 28 Feb 2026)``, with a dash."""
    if not period:
        return ""
    first, last = (date.fromisoformat(str(period[k])) for k in ("from", "to"))
    days = f"{first:%d %b %Y}".lstrip("0")
    if last != first:
        days += " \u2013 " + f"{last:%d %b %Y}".lstrip("0")
    label = str(period.get("label") or "")
    return f"{label} ({days})" if label and label not in days else days


def _blocks(part: Part, notes: list[str]) -> list[Any]:
    from sonara.services.insights.render import pdf, results

    out: list[Any] = []
    if part.error:
        out.append(pdf.Note(part.error))
    elif part.text:
        out += _text(part.text)
    elif part.blocks:
        for block in part.blocks:
            out += _module_block(block, notes)
    elif part.result is not None:
        result = part.result
        said = results.coverage_notes(result)
        if part.type == "stat":
            out.append(_numbers(result, part.metric))
        elif not result["rows"] and _columns(result)[0]:
            out.append(pdf.Note("There was nothing in this period."))
        elif part.type in ("table", "list") or _INSTEAD.get(part.type) == "a table":
            out.append(pdf.table_from_result(result))
        else:
            try:
                out.append(
                    pdf.Chart(results.from_result(result, kind=part.type, metric=part.metric, notes=False))
                )
            except ValueError as reason:  # its data changed since it was chosen
                out += [pdf.Note(str(reason)), pdf.table_from_result(result)]
        out += [pdf.Note(text) for text in said]
        if (instead := _instead(part.type)) is not None:
            notes.append(instead)
            out.append(pdf.Note(instead))
    if part.note:
        out.append(pdf.Note(part.note))
    return out


_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MARKS = re.compile(r"(\*\*|__|`|~~)")


def _text(markdown: str) -> list[Any]:
    """A text widget's simple Markdown as headings and plain paragraphs."""
    from sonara.services.insights.render import pdf

    out: list[Any] = []
    for paragraph in re.split(r"\n\s*\n", markdown):
        lines = []
        for line in paragraph.splitlines():
            plain = _MARKS.sub("", _LINK.sub(r"\1", line)).strip()
            if plain.startswith("#"):
                out.append(pdf.Heading(plain.lstrip("# "), 2))
            elif plain:
                lines.append(re.sub(r"^[-*+]\s+", "\u2022 ", plain))
        if lines:
            listed = any(line.startswith("\u2022") for line in lines)
            out += [pdf.Paragraph(line) for line in lines] if listed else [pdf.Paragraph(" ".join(lines))]
    return out


def _numbers(result: Mapping[str, Any], metric: str | None) -> Any:
    """The totals as large numbers, with what changed."""
    from sonara.services.insights.render import pdf
    from sonara.services.insights.render.results import Shape
    from sonara.services.insights.render.values import change_text, format_value

    shape = Shape(result)
    comparison = result.get("comparison") or {}
    then = str((comparison.get("period") or {}).get("label") or "")
    shown = [shape.metric(metric)] if metric else shape.metrics[:4]
    items = []
    for column in shown:
        value, before = shape.total(column), shape.total(column, "previous")
        changed = change_text(
            value, before, column.unit, then, percent=comparison.get("enough_data") is not False
        )
        items.append(pdf.Number(format_value(value, column.unit), shape.heading(column), changed))
    return pdf.Numbers(items)


def _module_block(block: Mapping[str, Any], notes: list[str]) -> list[Any]:
    """What a module said (the blocks of module pages, and charts). What needs the app to mean something is left out."""
    from sonara.services.insights.render import pdf

    match block.get("type"):
        case "heading":
            return [pdf.Heading(str(block["text"]), 2)]
        case "text" | "badge":
            return [pdf.Paragraph(str(block["text"]))]
        case "stats":
            return [pdf.Numbers([pdf.Number(str(i["value"]), str(i["label"]), str(i.get("hint") or "")) for i in block["items"]])]  # fmt: skip
        case "list":
            rows = [(str(i["title"]), str(i.get("subtitle") or "")) for i in block["items"]]
            return [pdf.Table([pdf.Column("Name"), pdf.Column("")], rows)]
        case "table":
            width = len(block["columns"])
            cells = [tuple([*row, *[""] * width][:width]) for row in block["rows"]]
            return [pdf.Table([pdf.Column(str(c)) for c in block["columns"]], cells)] if width else []
        case "properties":
            return [
                pdf.Table(
                    [pdf.Column(""), pdf.Column("")], [(i["label"], i["value"]) for i in block["items"]]
                )
            ]
        case "progress":
            hint = f" ({block['hint']})" if block.get("hint") else ""
            return [pdf.Paragraph(f"{block['label']}: {block['value']:g} of {block['max']:g}{hint}")]
        case "callout":
            title = f"{block['title']}. " if block.get("title") else ""
            return [pdf.Note(f"{title}{block['text']}")]
        case "chips":
            return [pdf.Paragraph(", ".join(str(i["text"]) for i in block["items"]))]
        case "chart":
            part = Part(type=str(block.get("chart") or "table"), result=dict(block["result"]))
            heading = [pdf.Heading(str(block["title"]), 2)] if block.get("title") else []
            return [*heading, *_blocks(part, notes)]
        case "divider":
            return []
        case _:
            left = "Tracks, albums, links and buttons of modules are only in the app."
            if left not in notes:
                notes.append(left)
            return []


# --- pages from what is kept ----------------------------------------------------------------------------------------------


def page_of(
    title: str, answers: Sequence[Mapping[str, Any]], *, name: str, sections: Sequence[Mapping[str, Any]] = (),
    period: Mapping[str, Any] | None = None, lines: Sequence[str] = (), as_of: str | None = None,
) -> Page:  # fmt: skip
    """A page from the answers of its widgets (``report_runs.out``'s ``widgets``, or a dashboard's with their text and note)."""
    parts = {str(a["id"]): _part(a) for a in answers}
    placed: list[tuple[str, list[Part]]] = [
        (str(s.get("title") or ""), [parts.pop(i) for i in s.get("widgets") or () if i in parts])
        for s in sections
    ]
    if parts:
        placed.append(("", list(parts.values())))
    return Page(title, name, [(t, p) for t, p in placed if p], period=period, lines=lines, as_of=as_of)


def _part(answer: Mapping[str, Any]) -> Part:
    module = answer.get("module") or {}
    error = (answer.get("error") or {}).get("message")
    if answer["state"] == "waiting":
        error = "This part wasn't there yet."
    return Part(title=str(answer.get("title") or ""), type=str(answer["type"]), id=str(answer["id"]),
                result=answer.get("result"), text=answer.get("text"), note=answer.get("note"), metric=answer.get("metric"),
                blocks=module.get("blocks") or (), error=error)  # fmt: skip
