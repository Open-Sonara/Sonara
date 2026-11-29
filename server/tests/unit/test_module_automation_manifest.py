"""Phase 29: the manifest's ``automation`` section (workflow triggers and actions modules provide)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.flow.nodes import modules as module_nodes
from sonara.services.modules import manifest as mf

BASE: dict[str, Any] = {
    "id": "community.example.podcasts", "name": "Podcasts", "version": "1.0.0", "sonara_api_version": "1",
    "runtime": "container", "entrypoint": "http://podcasts:8080", "capabilities": ["automation_integration"],
    "permissions": ["automation:triggers", "automation:actions"],
    "automation": {
        "triggers": [{"id": "new_episode", "label": "New episode",
                      "produces": [{"path": "title", "type": "text", "label": "Title"}]}],
        "actions": [{"id": "tag", "label": "Tag the episode", "dry_run": True, "idempotent": True,
                     "fields": [{"key": "label", "label": "Label", "type": "text", "required": True},
                                {"key": "mode", "label": "Mode", "type": "select",
                                 "options": [{"value": "a", "label": "A"}]},
                                {"key": "extra", "label": "Extra", "type": "text",
                                 "show_if": {"field": "mode", "equals": "a"}},
                                {"key": "token", "label": "Token", "type": "text", "secret": True}],
                     "produces": [{"path": "tagged", "type": "boolean", "label": "Tagged"}]}],
    },
}  # fmt: skip


def _errors(data: dict[str, Any]) -> dict[str, list[str]]:
    with pytest.raises(ValidationFailed) as caught:
        mf.validate(data)
    return dict((caught.value.details or {}).get("fields") or {})


def test_a_valid_automation_section() -> None:
    manifest = mf.validate(BASE)
    assert manifest.automation is not None
    action = manifest.automation.actions[0]
    assert action.scopes == ["personal", "shared", "system"] and action.timeout_ms == 10_000
    assert action.dry_run is True and action.fields[3].secret is True
    assert mf.PERMISSIONS["automation:triggers"][2] == ("automation:events",)
    assert "automation:events" in mf.MODULE_ONLY_SCOPES


@pytest.mark.parametrize(
    ("change", "where"),
    [
        (lambda d: d["permissions"].remove("automation:actions"), "manifest"),
        (lambda d: d["permissions"].remove("automation:triggers"), "manifest"),
        (lambda d: d["automation"]["actions"][0].update(id="has.dot"), "manifest.automation.actions.0.id"),
        (lambda d: d["automation"]["triggers"][0].update(id="Upper"), "manifest.automation.triggers.0.id"),
        (lambda d: d["automation"]["actions"][0]["fields"][1].pop("options"), "manifest.automation.actions.0.fields.1"),
        (lambda d: d["automation"]["actions"][0]["fields"].append({"key": "retry", "label": "R", "type": "text"}),
         "manifest.automation.actions.0.fields.4.key"),
        (lambda d: d["automation"]["actions"][0]["fields"].append({"key": "label", "label": "Again", "type": "text"}),
         "manifest.automation.actions.0"),
        (lambda d: d["automation"]["actions"][0]["fields"].append({"key": "c", "label": "C", "type": "condition"}),
         "manifest.automation.actions.0.fields.4.type"),
        (lambda d: d["automation"]["actions"][0]["fields"][0].update(secret=True, type="number"),
         "manifest.automation.actions.0.fields.0"),
        (lambda d: d["automation"]["actions"][0]["fields"][2].update(show_if={"field": "nope", "equals": "a"}),
         "manifest.automation.actions.0"),
        (lambda d: d["automation"]["actions"][0].update(permission="flow.nonsense"),
         "manifest.automation.actions.0.permission"),
        (lambda d: d["automation"]["actions"][0].update(timeout_ms=120_000), "manifest.automation.actions.0.timeout_ms"),
        (lambda d: d["automation"]["actions"].append(dict(d["automation"]["actions"][0])), "manifest.automation"),
        (lambda d: d["automation"]["triggers"][0]["produces"].append({"path": "Bad Path", "label": "x"}),
         "manifest.automation.triggers.0.produces.1.path"),
        (lambda d: d["automation"].update(unknown=1), "manifest.automation.unknown"),
    ],
)  # fmt: skip
def test_problems_are_refused(change: Any, where: str) -> None:
    data = copy.deepcopy(BASE)
    change(data)
    assert where in _errors(data)


def test_static_modules_have_no_automation() -> None:
    data = copy.deepcopy(BASE)
    data.update(runtime="static", permissions=[])
    data.pop("entrypoint")
    data["automation"] = {"triggers": [], "actions": []}
    messages = " ".join(m for msgs in _errors(data).values() for m in msgs)
    assert "automation" in messages


def test_destructive_actions_are_a_warning() -> None:
    data = copy.deepcopy(BASE)
    data["automation"]["actions"][0]["destructive"] = True
    assert any("can't be undone: Tag the episode" in w for w in mf.warnings(mf.validate(data)))


def test_node_type_names() -> None:
    assert module_nodes.split("module.community.example.podcasts.tag") == (
        "action",
        "community.example.podcasts",
        "tag",
    )
    assert module_nodes.split("trigger.module.community.example.podcasts.new_episode") == (
        "trigger", "community.example.podcasts", "new_episode")  # fmt: skip
    assert module_nodes.split("module.nodots") is None
    assert module_nodes.split("trigger.track.imported") is None
    assert module_nodes.is_module_type("module.a.b.c") and not module_nodes.is_module_type("action.x")
