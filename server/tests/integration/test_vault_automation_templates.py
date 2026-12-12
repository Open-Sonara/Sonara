"""The sixteen official Sonara Vault automation templates (Phase 40, §55.35) in sonara-templates, next to this
repository or in ``SONARA_TEMPLATES_DIR``: they check against this server's node catalogue, hold no destinations,
policies, webhooks, keys or other ids of someone's server (those are left empty and listed in ``needs_setup``), and
import through Flow's portable importer as disabled, unpublished workflows whose review asks for what they need.
Skipped until the templates are in that folder."""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Notification, VaultJob, VaultPolicy
from sonara.services.flow import nodes
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_helpers import drain
from tests.vault_helpers import builtin_destination, make_point

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"
MIN_SONARA = "1.12.0"
VAULT_TEMPLATES = ("daily-database-protection", "weekly-full-library-backup", "incremental-nas-backup",
                   "encrypted-offsite-backup", "three-two-one-protection", "pre-update-recovery-point",
                   "pre-migration-protection", "safe-quality-upgrade", "bulk-deletion-protection",
                   "monthly-disaster-recovery-drill", "backup-integrity-monitoring", "backup-failure-notifications",
                   "recycle-bin-retention", "cloud-backup-budget-protection", "recovery-objective-monitoring",
                   "restore-test-reporting")  # fmt: skip
# fields that would hold something of one server: empty in a template, or an expression of the run
STORED = {"vault_policy", "vault_destination", "vault_recovery_point", "notification_webhook", "user", "users",
          "storage_location"}  # fmt: skip
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def _templates() -> Path | None:
    given = os.environ.get("SONARA_TEMPLATES_DIR")
    found = Path(given) if given else Path(__file__).resolve().parents[4] / "sonara-templates"
    if all((found / "workflows" / f"{name}.sonara-flow.json").is_file() for name in VAULT_TEMPLATES):
        return found
    return None


@pytest.fixture
def folder() -> Path:
    found = _templates()
    if found is None:
        pytest.skip(
            "the Vault templates aren't in sonara-templates (next to this repository or SONARA_TEMPLATES_DIR)"
        )
    return found


@pytest.fixture
def newer(monkeypatch: pytest.MonkeyPatch) -> None:
    """This server counts as 1.12.0 until the release bumps its version (the templates ask for it)."""
    from sonara.services.flow import portable
    from sonara.services.flow.nodes import modules as module_nodes

    if portable.mf.parse_version(portable.__version__) < portable.mf.parse_version(MIN_SONARA):
        monkeypatch.setattr(portable, "__version__", MIN_SONARA)
    monkeypatch.setattr(module_nodes, "OFFLINE", module_nodes.OFFLINE)  # check_files turns it on


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _load(folder: Path, name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((folder / "workflows" / f"{name}.sonara-flow.json").read_text("utf-8"))
    return data


def test_the_vault_templates_check_against_this_server(
    folder: Path, newer: None, capsys: pytest.CaptureFixture[str]
) -> None:
    from sonara.services.flow import portable

    paths = [str(folder / "workflows" / f"{name}.sonara-flow.json") for name in VAULT_TEMPLATES]
    assert portable.check_files(paths) == 0, capsys.readouterr().out
    listed = {
        e["id"]: e["file"] for e in json.loads((folder / "templates.json").read_text("utf-8"))["templates"]
    }
    for name in VAULT_TEMPLATES:
        assert listed.get(f"io.github.open-sonara.flow.{name}") == f"workflows/{name}.sonara-flow.json", name
        data = _load(folder, name)
        assert data["min_sonara"] == MIN_SONARA and data["author"] and data["version"], name
        assert data["scope"] == "system" and data["requires"]["modules"] == [], name
        text = json.dumps(data)
        assert not UUID.search(text) and "enc:v1:" not in text, name
        setup = {(s["node_id"], s["field"]) for s in data["needs_setup"]}
        types = {n["type"] for n in data["graph"]["nodes"]}
        assert "action.vault.restore" not in types and "action.vault.restore_preview" not in types, name
        for item in data["graph"]["nodes"]:
            node_type = nodes.get(item["type"])
            assert node_type is not None, (name, item["type"])
            for spec in node_type.fields:
                value = item["config"].get(spec.key)
                if spec.type in STORED and value is not None:
                    assert isinstance(value, str) and value.startswith("{{"), (name, item["id"], spec.key)
                if (item["id"], spec.key) in setup:
                    assert value is None, (name, item["id"], spec.key)  # left to choose
                elif spec.type in STORED and spec.required:
                    assert value is not None, (name, item["id"], spec.key)  # empty, so it must be listed


def test_each_vault_template_imports_disabled_and_needing_review(folder: Path, newer: None,
                                                                 admin: ApiClient) -> None:  # fmt: skip
    for name in VAULT_TEMPLATES:
        data = _load(folder, name)
        r = admin.post(f"{FLOW}/import", json={"file": data})
        assert r.status_code == 201, (name, r.text)
        workflow, review = r.json()["workflow"], r.json()["review"]
        assert workflow["enabled"] is False and workflow["version"] is None, name
        assert (
            workflow["origin"] == "import"
            and workflow["scope"] == "system"
            and workflow["name"] == data["name"]
        )
        asked = {(s["node_id"], s["field"]) for s in review["needs_setup"]}
        assert {(s["node_id"], s["field"]) for s in data["needs_setup"]} <= asked, name
        assert set(data["requires"]["permissions"]) <= set(review["permissions"]), name
        assert (
            review["destructive"] == [] and review["modules_missing"] == [] and not review["scope_changed"]
        ), name
        fatal = [e for e in review["validation"]["errors"] if (e["node_id"], e.get("field")) not in asked]
        assert fatal == [], (name, fatal)
        if name == "backup-failure-notifications":
            assert {e["message"] for e in review["external"]} == {"Sends messages to a webhook you choose."}
        # nothing runs before someone reviews, publishes and turns it on
        assert admin.post(f"{FLOW}/workflows/{workflow['id']}/run", json={}).status_code == 409, name


def test_backup_integrity_monitoring_works_once_published(folder: Path, newer: None, admin: ApiClient, db: Session,
                                                          vault_dir: Path, dispatched: list[Any],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """The one template that needs nothing chosen, imported, published and turned on: a completed backup is verified
    against its checksums; a failed verification that broke the chain starts a full backup of the policy."""
    from sonara.services.vault import engine, events, jobs, verification

    calls: list[tuple[str, dict[str, Any]]] = []

    def queue(name: str, kind: str) -> Any:
        def start(db: Session, **kwargs: Any) -> VaultJob:
            calls.append((name, kwargs))
            return jobs.create(db, kind, origin=kwargs["origin"], enqueue=False)

        return start

    monkeypatch.setattr(verification, "start", queue("verify", "verify"))
    monkeypatch.setattr(engine, "create_point", queue("create_point", "backup"))
    monkeypatch.setattr(verification, "chain_valid", lambda db, point_id: False)
    policy = VaultPolicy(name="Nightly", categories=["database", "configuration"])
    db.add(policy)
    db.commit()
    point = make_point(db, builtin_destination(db), database=False, kind="incremental", policy_id=policy.id)

    r = admin.post(f"{FLOW}/import", json={"file": _load(folder, "backup-integrity-monitoring")})
    assert r.status_code == 201, r.text
    workflow_id = r.json()["workflow"]["id"]
    assert admin.post(f"{FLOW}/workflows/{workflow_id}/publish").status_code == 200
    assert admin.patch(f"{FLOW}/workflows/{workflow_id}", json={"enabled": True}).status_code == 200

    events.emit(db, "vault.backup_completed", {"job_id": str(uuid.uuid4()), "policy_id": str(policy.id),
                                               "policy_name": policy.name, "point_id": str(point.id),
                                               "kind": "incremental", "status": "complete"})  # fmt: skip
    db.commit()
    drain(dispatched)
    assert [(name, kw["point_id"], kw["level"]) for name, kw in calls] == [("verify", point.id, "checksum")]

    events.emit(db, "vault.verification_failed", {"job_id": str(uuid.uuid4()), "point_id": str(point.id),
                                                  "policy_id": str(policy.id), "policy_name": policy.name,
                                                  "level": "chain", "checked": 4, "failed": 1,
                                                  "error": "An object is missing."})  # fmt: skip
    db.commit()
    drain(dispatched)
    name, kw = calls[-1]
    assert name == "create_point" and kw["policy_id"] == policy.id and kw["kind"] == "full", calls
    assert kw["origin"] == "flow" and kw["note"] == "A new full backup after a failed verification"
    db.expire_all()
    titles = set(db.scalars(select(Notification.title).where(Notification.category == "vault")))
    assert "A backup chain is broken" in titles
