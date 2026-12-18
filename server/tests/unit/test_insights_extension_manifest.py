"""Sonara Insights (Phase 43), the manifest's ``insights_extensions`` (permission ``insights:extend``) and what the module
protocol says about them."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from pydantic import ValidationError

from sonara.services.insights import extension_contracts as contracts
from sonara.services.insights import extensions, registry
from sonara.services.modules import manifest as mf
from sonara.services.modules import protocol


def _manifest(**changes: Any) -> dict[str, Any]:
    return {"id": "community.example.insight", "name": "Insight", "version": "1.0.0", "sonara_api_version": "1",
            "minimum_sonara_version": "1.15.0", "runtime": "container", "entrypoint": "http://insight:8080",
            "permissions": ["insights:extend"],
            "insights_extensions": [{"key": "steps", "kind": "metric", "label": "Steps", "scope": "personal",
                                     "unit": "count"}], **changes}  # fmt: skip


def _one(kind: str, permissions: tuple[str, ...] = (), **changes: Any) -> dict[str, Any]:
    spec = {"key": "it", "kind": kind, "label": "It", **changes}
    return _manifest(insights_extensions=[spec], permissions=["insights:extend", *permissions])


METRIC = {"scope": "personal", "unit": "count"}


def test_a_module_declares_what_it_adds() -> None:
    (found,) = mf.Manifest.model_validate(_manifest()).insights_extensions
    assert (found.key, found.kind, found.scope, found.unit) == ("steps", "metric", "personal", "count")
    assert (found.refresh_hours, found.timeout_ms, found.inputs, found.needs()) == (24, 5000, [], set())


@pytest.mark.parametrize(
    "manifest",
    [
        _one("metric", ("statistics:read",), **METRIC, inputs=["top_artists", "listening_days"], combine="last"),
        _one("metric", ("library:read",), scope="server", unit="money", permission="storage.manage",
             inputs=["library_totals"]),
        _one("dimension", ("library:read",), multiple=True),
        _one("widget", scope="personal", fields={"city": {"type": "string", "title": "City"}}),
        _one("report", scope="server"),
        _one("billing", refresh_hours=12),
        _one("export", file="xlsx", fields={"sheet": {"type": "string", "title": "Sheet"}}),
    ],
)  # fmt: skip
def test_every_kind_fits(manifest: dict[str, Any]) -> None:
    assert len(mf.Manifest.model_validate(manifest).insights_extensions) == 1


@pytest.mark.parametrize(
    ("manifest", "why"),
    [
        (_manifest(permissions=[]), "need the insights:extend permission"),
        (_manifest(insights_extensions=[]), "needs insights_extensions"),
        (_manifest(runtime="static", entrypoint=None), "static"),
        (_manifest(insights_extensions=_manifest()["insights_extensions"] * 2), "used twice"),
        (_manifest(minimum_sonara_version="1.14.9"), "1.15.0 or later"),
        (_one("horoscope"), "kind"),
        (_one("metric", **METRIC, key="My Steps"), "key"),
        (_one("metric", unit="count"), "name their scope"),
        (_one("metric", scope="personal"), "unit must be one of"),
        (_one("metric", scope="personal", unit="bananas"), "unit must be one of"),
        (_one("metric", **METRIC, refresh_hours=0), "refresh_hours"),
        (_one("metric", **METRIC, timeout_ms=60_000), "timeout_ms"),
        (_one("metric", **METRIC, first_days=9999), "first_days"),
        (_one("metric", **METRIC, inputs=["plays"]), "unknown inputs: plays"),
        (_one("metric", **METRIC, inputs=["library_totals"]), "unknown inputs"),
        (_one("metric", **METRIC, inputs=["top_artists"]), "it needs the statistics:read permission"),
        (_one("metric", ("statistics:read",), **METRIC, inputs=["top_artists"] * 2), "twice"),
        (_one("metric", **METRIC, permission="storage.manage"), "permission means nothing for personal metric"),
        (_one("metric", scope="server", unit="count", permission="users.manage"), "permission must be one of"),
        (_one("metric", scope="server", unit="count", fields={"x": {"type": "string", "title": "x"}}), "fields means"),
        (_one("dimension"), "it needs the library:read permission"),
        (_one("dimension", ("library:read",), scope="server"), "scope means nothing for dimension"),
        (_one("billing", unit="money"), "unit means nothing for billing"),
        (_one("export"), "file must be one of"),
        (_one("export", file="exe"), "file must be one of"),
        (_one("export", file="html"), "file must be one of"),
        (_one("widget", scope="personal", fields={"token": {"type": "string", "title": "T", "secret": True}}), "never secret"),
        (_one("widget", scope="personal", fields={"Bad Key": {"type": "string", "title": "x"}}), "lower case"),
        (_one("widget", scope="personal", colour="red"), "colour"),
    ],
)  # fmt: skip
def test_a_declaration_is_checked(manifest: dict[str, Any], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        mf.Manifest.model_validate(manifest)


def test_the_kinds_agree_everywhere() -> None:
    spec = get_args(mf.InsightsExtensionSpec.model_fields["kind"].annotation)
    assert set(spec) == set(mf.INSIGHTS_KINDS) == set(extensions.KINDS) == set(registry.EXTENSION_KINDS)
    assert set(mf.INSIGHTS_UNITS) <= set(registry.UNITS)
    assert set(contracts.MAX_BLOCKS) == {"widget", "report"}
    # every chart a module may send is one Sonara draws
    charts = get_args(contracts.Chart.model_fields["chart"].annotation)
    assert set(charts) <= set(registry.WIDGET_TYPES)


def test_the_protocol_describes_them() -> None:
    data = protocol.describe()
    section = data["insights_extensions"]
    assert (section["needs"], section["path"]) == ("insights:extend", "/sonara/v1/insights/{key}/{operation}")
    assert section["minimum_sonara_version"] == "1.15.0"
    assert {k: v["operation"] for k, v in section["kinds"].items()} == mf.INSIGHTS_KINDS
    assert set(section["input_fields"]) == {name for group in section["inputs"].values() for name in group}
    assert data["permissions"]["insights:extend"]["scopes"] == []
    assert "link" not in section["kinds"]["widget"]["blocks"]
