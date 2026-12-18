"""The taste profile as a file (§58.31): the page of :mod:`profile` with its numbers as answers the files can write. A trait
with too little behind it has no number in any format, and the sentence says what is missing."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from sonara.services.insights.export_files import Page, Part
from sonara.services.insights.exports import Ask, content
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.periods import bucket_label
from sonara.services.insights.query.schema import Period
from sonara.services.insights.taste.profile import DEFAULT_PERIOD, taste_page

__all__ = ["taste_file"]

TITLE = "Taste profile"
# what the shares of a trait are shares of, and what that is called
_SHARES = {
    "genre_diversity": ("genre", "Genre"), "artist_diversity": ("artist", "Artist"),
    "energy": ("energy", "Energy"), "versions": ("version_type", "Type of version"),
}  # fmt: skip


@content("taste")
def taste_file(ctx: Context, ask: Ask) -> Page:
    found = taste_page(ctx, ask.period or Period(preset=DEFAULT_PERIOD))
    lines = [found["note"]]
    if found["since"] is not None:
        lines.append(
            f"You started this profile over: it looks at nothing before {bucket_label('day', found['since'])}."
        )
    lines += [w["message"] for w in found["warnings"]]
    sections = [("", [part for trait in found["traits"] for part in _parts(trait, found)])]
    if found["not_measured"]:
        said = "\n\n".join(f"{n['label']}: {n['reason']}" for n in found["not_measured"])
        sections.append(("What isn't in it", [Part(title="Not measured", type="text", text=said)]))
    more = {
        k: found[k]
        for k in (
            "since",
            "from_day",
            "plays",
            "recordings",
            "listened_ms",
            "warnings",
            "calculation_version",
        )
    }
    return Page(ask.title or TITLE, "taste", sections, period=found["period"], lines=lines, as_of=found["computed_at"], data=more)  # fmt: skip


def _parts(trait: Mapping[str, Any], page: Mapping[str, Any]) -> list[Part]:
    """Its number with the others it rests on, and its shares as a list of their own."""
    numbers = [_metric(trait["key"], trait["label"], trait["unit"], trait["basis"], trait["definition"])]
    values: dict[str, Any] = {trait["key"]: trait["value"]}
    for one in trait["evidence"]:
        if one["key"] == "share":
            continue
        year = one["key"] == "middle_year"
        key = f"{trait['key']}_{one['key']}"
        numbers.append(_metric(key, one["label"], "year" if year else one["unit"], trait["basis"]))
        values[key] = int(one["value"]) if year else one["value"]
    parts = [Part(title=trait["label"], type="stat", id=trait["key"], note=trait["sentence"],
                  result=_answer(trait, page, numbers, values=values))]  # fmt: skip
    if shares := [one for one in trait["evidence"] if one["key"] == "share"]:
        key, label = _SHARES[trait["key"]]
        of = {"key": key, "label": label, "kind": "dimension", "unit": None, "type": "entity", "entity": None, "grain": None,
              "basis": trait["basis"], "definition": None, "additive": False, "external": False}  # fmt: skip
        share = _metric("plays_share", "Share of your plays", "percent", trait["basis"])
        rows = [({key: {"id": one["id"], "label": one["label"], "detail": None}}, {"plays_share": one["value"]})
                for one in shares]  # fmt: skip
        parts.append(Part(title=f"{trait['label']}: shares of your plays", type="table", id=f"{trait['key']}_shares",
                          result=_answer(trait, page, [of, share], rows=rows)))  # fmt: skip
    return parts


def _metric(key: str, label: str, unit: str, basis: str, definition: str | None = None) -> dict[str, Any]:
    return {"key": key, "label": label, "kind": "metric", "unit": unit, "type": None, "entity": None, "grain": None,
            "basis": basis, "definition": definition, "additive": False, "external": False}  # fmt: skip


def _answer(
    trait: Mapping[str, Any], page: Mapping[str, Any], columns: list[dict[str, Any]], *,
    values: Mapping[str, Any] | None = None, rows: Iterable[tuple[dict[str, Any], dict[str, Any]]] = (),
) -> dict[str, Any]:  # fmt: skip
    """Numbers of the profile in the shape of the query engine's answers."""
    listed = [
        {"keys": keys, "values": _cells(found), "rank": None, "rank_change": None} for keys, found in rows
    ]
    return {
        "query": {"dataset": "taste", "filters": None}, "labels": {}, "period": page["period"], "comparison": None,
        "columns": columns, "rows": listed, "other": [], "totals": _cells(values or {}), "total_rows": len(listed),
        "coverage": [] if listed else [trait["coverage"]], "currency": None, "basis": trait["basis"], "warnings": [],
        "computed_at": page["computed_at"], "calculation_version": page["calculation_version"],
    }  # fmt: skip


def _cells(values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: {"value": value, "previous": None, "change": None, "percent": None}
        for key, value in values.items()
    }
