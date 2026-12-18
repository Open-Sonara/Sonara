"""Phase 43: the built-in templates of dashboards and reports. A question whose data is there has to be one it can answer and
draw; one whose data isn't there is left out with a reason until it is."""

from __future__ import annotations

from typing import Any

import pytest

from sonara.services.insights import dashboard_templates, registry, report_schedule, report_templates, widgets
from sonara.services.insights.dashboard_templates import Slot
from sonara.services.insights.query import InsightsQuery, datasets, filters

DASHBOARDS = [
    (t.key, slot) for t in dashboard_templates.TEMPLATES for _, slots in t.sections for slot in slots
]
REPORTS = [(t.key, slot) for t in report_templates.TEMPLATES for slot in t.slots]


def leaves(node: Any) -> list[dict[str, Any]]:
    if not isinstance(node, dict):
        return []
    if "field" in node:
        return [node]
    return [leaf for part in node.values() for child in _list(part) for leaf in leaves(child)]


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def fits(slot: Slot, raw: dict[str, Any]) -> list[str]:
    """What is wrong with a question (nothing about data that isn't there)."""
    asked = InsightsQuery.model_validate(raw)
    ds = datasets.get(asked.dataset)
    if ds is None:
        return []
    out = [f"no metric {m}" for m in asked.metrics if ds.metric(m) is None]
    out += [f"no dimension {d}" for d in asked.dimensions if ds.dimension(d) is None]
    out += [f"no filter {f}" for f in filters.used_fields(asked.filters) if f not in ds.filter_fields()]
    out += [f"{leaf['field']} is never {value}" for leaf in leaves(raw.get("filters")) for value in _list(leaf["value"])
            if (spec := ds.filter_fields().get(leaf["field"])) is not None and spec.values and value not in dict(spec.values)]  # fmt: skip
    return out or widgets.reasons(slot.type, asked, slot.options.get("metric"))


def test_the_seven_templates() -> None:
    assert [t.key for t in dashboard_templates.TEMPLATES] == [
        "personal_overview", "music_discovery", "artist_exploration", "audio", "library_health",
        "storage_and_bandwidth", "server_administration",
    ]  # fmt: skip
    assert len(DASHBOARDS) >= 45


def test_the_six_example_reports() -> None:
    assert [t.key for t in report_templates.TEMPLATES] == [
        "nightcore_remote", "weekend_genres", "lossless_unheard", "video_bandwidth", "blend_artists", "provider_completion",
    ]  # fmt: skip
    for template in report_templates.TEMPLATES:
        assert report_schedule.validate(dict(template.schedule)) == dict(template.schedule)


@pytest.mark.parametrize(
    ("template", "slot"), DASHBOARDS + REPORTS, ids=lambda v: v if isinstance(v, str) else v.title
)
def test_each_slot_has_something_that_fits(template: str, slot: Slot) -> None:
    """Once the data of a slot is registered, at least one of its questions is right. Wrong names show here, not as a widget
    that is silently missing."""
    assert slot.type in registry.WIDGET_TYPES and 1 <= slot.size[0] <= 4 and 1 <= slot.size[1] <= 3
    known = [a for a in slot.asks if isinstance(a, str) or datasets.get(a["dataset"]) is not None]
    for key in (a for a in known if isinstance(a, str)):
        assert widgets.get(key) is not None, key
    asked = [a for a in known if not isinstance(a, str)]
    if asked and len(known) == len(asked):
        problems = {str(a): fits(slot, dict(a)) for a in asked}
        assert not all(problems.values()), problems
