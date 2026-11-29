"""Variable and data transformation nodes: ``variable.set`` and ``transform.*`` (template, pick, list, math,
date). They only compute values, so they really run in test runs."""

from __future__ import annotations

from datetime import UTC, timedelta
from typing import TYPE_CHECKING, Any

from sonara.services.flow import conditions, expr
from sonara.services.flow.context import zone
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node

if TYPE_CHECKING:
    from sonara.services.flow.runtime import RunContext


class _Pure(NodeType):
    idempotent = True
    dry_run = "safe"


@node
class SetVariable(_Pure):
    type = "variable.set"
    category = "variable"
    group = "Variables"
    label = "Set variable"
    description = "Sets an execution variable that later nodes read as {{vars.name}}."
    icon = "variable"
    fields = (
        Field("name", "Variable", "variable_name", required=True, expressions=False),
        Field("value", "Value", "template", help="A single {{ }} keeps its type (a list stays a list)."),
    )
    produces = (Produced("name", "text", "Name"), Produced("value", "text", "Value"))

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        name = str(config.get("name") or "")
        value = config.get("value")
        ctx.set_var(name, value)
        return NodeResult(output={"name": name, "value": value})


class _Transform(_Pure):
    category = "transform"
    group = "Data"


@node
class Template(_Transform):
    type = "transform.template"
    label = "Text"
    description = "Renders text from a template into “text”."
    icon = "type"
    fields = (Field("template", "Template", "textarea", required=True),)
    produces = (Produced("text", "text", "Text"),)

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={"text": expr.to_text(config.get("template"))})


@node
class Pick(_Transform):
    type = "transform.pick"
    label = "Pick a value"
    description = "Takes the value at a path inside another value, e.g. tracks[0].title."
    icon = "pointer"
    fields = (
        Field("value", "From", "template", required=True, help="A single {{ }}, e.g. {{nodes.find}}."),
        Field("path", "Path", "text", required=True, expressions=False, placeholder="tracks[0].title"),
    )
    produces = (Produced("value", "text", "Value"),)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        path = config.get("path")
        if isinstance(path, str) and path.strip():
            try:
                expr.parse_path("value." + path.strip().lstrip(".") if not path.strip().startswith("[") else
                                "value" + path.strip())  # fmt: skip
            except expr.ExprSyntaxError as exc:
                return [("path", exc.message)]
        return []

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        path = str(config.get("path") or "").strip()
        try:
            keys = expr.parse_path("value" + path if path.startswith("[") else "value." + path.lstrip("."))[
                1:
            ]
        except expr.ExprSyntaxError as exc:
            raise StepError("config_invalid", exc.message, retry=False) from exc
        value = config.get("value")
        for key in keys:
            value = expr.get_path(value, key)
            if value is None:
                break
        return NodeResult(output={"value": value})


LIST_OPERATIONS = tuple(Option(v, label) for v, label in (
    ("first", "First item"), ("last", "Last item"), ("count", "Count"), ("join", "Join into text"),
    ("sort", "Sort"), ("unique", "Remove duplicates"), ("slice", "Part of the list")))  # fmt: skip


@node
class ListOps(_Transform):
    type = "transform.list"
    label = "List"
    description = "First, last, count, join, sort, remove duplicates or take part of a list."
    icon = "list"
    fields = (
        Field("items", "List", "template", required=True),
        Field("operation", "Operation", "select", required=True, default="count", options=LIST_OPERATIONS,
              expressions=False),
        Field("separator", "Separator", "text", default=", ", show_if={"field": "operation", "equals": "join"}),
        Field("key", "Sort by", "text", show_if={"field": "operation", "equals": "sort"},
              help="For lists of objects: the key to sort by."),
        Field("descending", "Descending", "boolean", default=False, expressions=False,
              show_if={"field": "operation", "equals": "sort"}),
        Field("start", "From position", "number", default=0, show_if={"field": "operation", "equals": "slice"}),
        Field("end", "To position", "number", show_if={"field": "operation", "equals": "slice"}),
    )  # fmt: skip
    produces = (Produced("value", "list", "Result"),)

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        items = config.get("items")
        if items is None:
            items = []
        if not isinstance(items, list):
            raise StepError("config_invalid", "“List” must be a list.", retry=False)
        op = config.get("operation") or "count"
        budget = expr.Budget()
        value: Any
        if op == "first":
            value = items[0] if items else None
        elif op == "last":
            value = items[-1] if items else None
        elif op == "count":
            value = len(items)
        elif op == "join":
            separator = config.get("separator")
            value = expr.apply_filter("join", items, [", " if separator is None else separator], budget)
        elif op == "sort":
            key = config.get("key")
            value = expr.apply_filter("sort", items, [key] if key else [], budget)
            if config.get("descending"):
                value = list(reversed(value))
        elif op == "unique":
            value = expr.apply_filter("unique", items, [], budget)
        elif op == "slice":
            start = expr.to_number(config.get("start")) or 0
            end = expr.to_number(config.get("end"))
            value = items[int(start) : int(end) if end is not None else None]
        else:
            raise StepError("config_invalid", f"Unknown list operation {op}.", retry=False)
        return NodeResult(output={"value": value})


MATH_OPERATIONS = tuple(Option(v, label) for v, label in (
    ("add", "Add"), ("subtract", "Subtract"), ("multiply", "Multiply"), ("divide", "Divide"), ("round", "Round"),
    ("min", "Smallest"), ("max", "Largest")))  # fmt: skip


def _number(value: Any, label: str) -> float | int:
    number = expr.to_number(value)
    if number is None:
        raise StepError("config_invalid", f"“{label}” must be a number.", retry=False)
    return number


@node
class Math(_Transform):
    type = "transform.math"
    label = "Math"
    description = "Adds, subtracts, multiplies, divides, rounds, or finds the smallest or largest number."
    icon = "calculator"
    fields = (
        Field("operation", "Operation", "select", required=True, default="add", options=MATH_OPERATIONS,
              expressions=False),
        Field("a", "Number", "template", required=True, help="For smallest and largest: a number or a list."),
        Field("b", "Second number", "template"),
        Field("decimals", "Decimals", "number", default=0, min=0, max=10, show_if={"field": "operation",
              "equals": "round"}),
    )  # fmt: skip
    produces = (Produced("value", "number", "Result"),)

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        op = config.get("operation") or "add"
        a, b = config.get("a"), config.get("b")
        value: Any
        if op in ("min", "max"):
            values = [*(a if isinstance(a, list) else [a]), *(b if isinstance(b, list) else [b] if b is not None
                                                             else [])]  # fmt: skip
            numbers = [n for n in (expr.to_number(v) for v in values[:10000]) if n is not None]
            value = (min(numbers) if op == "min" else max(numbers)) if numbers else None
        elif op == "round":
            value = expr.apply_filter(
                "round", _number(a, "Number"), [config.get("decimals") or 0], expr.Budget()
            )
        else:
            x, y = _number(a, "Number"), _number(b, "Second number")
            symbol = {"add": "+", "subtract": "-", "multiply": "*", "divide": "/"}[op]
            if symbol == "/" and y == 0:
                raise StepError("config_invalid", "Can't divide by zero.", retry=False)
            try:
                value = expr.arith(symbol, x, y, expr.Budget())
            except expr.ExprError as exc:
                raise StepError("expression_error", exc.message, retry=False) from exc
        return NodeResult(output={"value": value})


DATE_OPERATIONS = (Option("now", "Now"), Option("add", "Add time"), Option("subtract", "Subtract time"),
                   Option("format", "Format"))  # fmt: skip


@node
class DateOps(_Transform):
    type = "transform.date"
    label = "Date and time"
    description = "The current time, a date moved forward or back, or a date formatted as text."
    icon = "calendar"
    fields = (
        Field(
            "operation",
            "Operation",
            "select",
            required=True,
            default="now",
            options=DATE_OPERATIONS,
            expressions=False,
        ),
        Field("date", "Date", "template", help="Empty: now."),
        Field("amount", "Amount", "duration", default=86400),
        Field("format", "Format", "text", help="Like %Y-%m-%d %H:%M; empty for ISO 8601."),
        Field("timezone", "Time zone", "text", default="UTC", expressions=False),
    )
    produces = (Produced("value", "date", "Result"),)

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        op = config.get("operation") or "now"
        tz = zone(config.get("timezone"))
        raw = config.get("date")
        moment = ctx.now if op == "now" or raw in (None, "") else expr.parse_date(raw)
        if moment is None:
            raise StepError("config_invalid", "“Date” isn't a date.", retry=False)
        if op in ("add", "subtract"):
            seconds = conditions.parse_duration(config.get("amount"))
            if seconds is None:
                raise StepError("config_invalid", "“Amount” must be a duration.", retry=False)
            moment = moment + timedelta(seconds=seconds if op == "add" else -seconds)
        moment = moment.astimezone(tz) if moment.tzinfo else moment.replace(tzinfo=UTC).astimezone(tz)
        fmt = config.get("format")
        try:
            value = expr.format_date(moment, str(fmt)) if fmt else moment.isoformat()
        except expr.ExprError as exc:
            raise StepError("config_invalid", exc.message, retry=False) from exc
        return NodeResult(output={"value": value})
