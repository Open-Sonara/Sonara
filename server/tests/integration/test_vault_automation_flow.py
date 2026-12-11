"""Sonara Vault in Sonara Flow (Phase 40, §55.34): the ten conditions and twelve actions in the catalogue, what each
checks or does through the Vault services (other builders' parts faked), permissions checked against the workflow's
owner when a step runs, the two-step restoration that needs an approval by someone who may restore, and the
restoration's confirmation turned off when a workflow is imported."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    AuditLog,
    Notification,
    VaultJob,
    VaultObject,
    VaultOperation,
    VaultPolicy,
    VaultProtectedAsset,
    VaultRecoveryPoint,
    VaultReport,
    VaultRestore,
)
from sonara.services.vault import (
    budgets,
    destinations,
    engine,
    jobs,
    objectives,
    restore_tests,
    restores,
    retention,
    verification,
)
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import build_library, make_user, one_action
from tests.integration.flow_helpers import create, drain, execution, graph, node, run, steps
from tests.vault_helpers import FileSpec, builtin_destination, make_point

pytestmark = pytest.mark.integration
API = "/api/v1"
FLOW = f"{API}/flow"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _act(api: ApiClient, dispatched: list[Any], type_name: str, **config: Any) -> dict[str, Any]:
    return one_action(api, dispatched, type_name, **config)


def _result(api: ApiClient, dispatched: list[Any], type_name: str, **config: Any) -> Any:
    step = _act(api, dispatched, type_name, **config)
    assert step["state"] == "completed", step
    return step["output"]["result"]


def _policy(db: Session, name: str = "Nightly") -> VaultPolicy:
    policy = VaultPolicy(name=name, categories=["database", "configuration"])
    db.add(policy)
    db.commit()
    return policy


def _fake_jobs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """engine.create_point, verification.start and restore_tests.start queue jobs nothing runs."""
    calls: list[tuple[str, dict[str, Any]]] = []

    def maker(name: str, kind: str) -> Any:
        def start(db: Session, **kwargs: Any) -> VaultJob:
            calls.append((name, kwargs))
            return jobs.create(db, kind, origin=kwargs["origin"], operation_id=kwargs.get("operation_id"),
                               enqueue=False)  # fmt: skip

        return start

    monkeypatch.setattr(engine, "create_point", maker("create_point", "backup"))
    monkeypatch.setattr(verification, "start", maker("verify", "verify"))
    monkeypatch.setattr(restore_tests, "start", maker("restore_test", "restore_test"))
    return calls


# --- the catalogue ------------------------------------------------------------------------------------------------


def test_the_catalogue_has_the_vault_conditions_and_actions(admin: ApiClient, client: TestClient) -> None:
    nodes = {n["type"]: n for n in admin.get(f"{FLOW}/nodes").json()["nodes"] if n["group"] == "Vault"}
    conditions = sorted(t for t, n in nodes.items() if n["category"] == "condition")
    actions = sorted(t for t, n in nodes.items() if n["category"] == "action")
    assert len(conditions) == 10 and len(actions) == 12
    assert all(nodes[t]["outputs"] == [{"id": "true", "label": "True"}, {"id": "false", "label": "False"}]
               and nodes[t]["dry_run"] == "safe" for t in conditions)  # fmt: skip
    assert {t for t in actions if nodes[t]["permission"] == "vault.restore"} == {
        "action.vault.restore", "action.vault.restore_preview"}  # fmt: skip
    assert all(nodes[t]["permission"] == "vault.manage" for t in [*conditions, *actions]
               if t not in ("action.vault.restore", "action.vault.restore_preview"))  # fmt: skip
    assert [t for t in actions if nodes[t]["destructive"]] == ["action.vault.restore"]
    types = {f["type"] for n in nodes.values() for f in n["fields"]}
    assert {"vault_policy", "vault_destination", "vault_recovery_point"} <= types
    sam, _ = make_user(admin, client, "sam")
    theirs = {n["type"]: n for n in sam.get(f"{FLOW}/nodes").json()["nodes"]}
    assert theirs["action.vault.pin"]["unavailable_reason"] == "Needs the permission vault.manage."


# --- conditions ---------------------------------------------------------------------------------------------------


def test_the_conditions(admin: ApiClient, db: Session, vault_dir: Path, music_dir: Path,
                        monkeypatch: pytest.MonkeyPatch, dispatched: list[Any]) -> None:  # fmt: skip
    destination = builtin_destination(db)
    policy = _policy(db)
    point = make_point(db, destination, database=False, kind="full", policy_id=policy.id)
    pid, pol, dest = str(point.id), str(policy.id), str(destination.id)

    step = _act(admin, dispatched, "condition.vault.verified_backup", policy_id=pol)
    assert step["output"] == {"result": False, "point_id": None, "verified_at": None}
    point.verified_at = utcnow()
    db.commit()
    step = _act(admin, dispatched, "condition.vault.verified_backup", policy_id=pol, max_age=3600)
    assert step["output"]["result"] is True and step["output"]["point_id"] == pid
    assert _result(admin, dispatched, "condition.vault.verified_backup", category="audio") is False

    assert _result(admin, dispatched, "condition.vault.backup_age", policy_id=pol, threshold=3600) is False
    point.created_at = utcnow() - timedelta(days=2)
    db.commit()
    step = _act(admin, dispatched, "condition.vault.backup_age", policy_id=pol, threshold=3600)
    assert step["output"]["result"] is True and step["output"]["age_minutes"] >= 2 * 24 * 60 - 1

    assert _result(admin, dispatched, "condition.vault.point_protected", point_id=pid) is False
    point.protected_until = utcnow() + timedelta(days=3)
    db.commit()
    assert _result(admin, dispatched, "condition.vault.point_protected", point_id=pid) is True

    assert _result(admin, dispatched, "condition.vault.destination_available", destination_id=dest) is True
    destination.enabled = False
    db.commit()
    step = _act(admin, dispatched, "condition.vault.destination_available", destination_id=dest)
    assert step["output"] == {"result": False, "health": "off", "last_check_at": None}
    destination.enabled = True
    db.commit()

    monkeypatch.setattr(budgets, "check_object",
                        lambda db, **kw: "quota_reached" if kw["size"] > 100 else None)  # fmt: skip
    assert _result(admin, dispatched, "condition.vault.quota_permits", destination_id=dest, size=50) is True
    step = _act(admin, dispatched, "condition.vault.quota_permits", destination_id=dest, size=500)
    assert step["output"] == {"result": False, "reason": "quota_reached"}

    monkeypatch.setattr(verification, "chain_valid", lambda db, point_id: point_id == point.id)
    assert _result(admin, dispatched, "condition.vault.chain_valid", point_id=pid) is True
    monkeypatch.setattr(restore_tests, "overdue", lambda db, policy_id: True)
    assert _result(admin, dispatched, "condition.vault.restore_test_overdue", policy_id=pol) is True
    monkeypatch.setattr(objectives, "evaluate", lambda db, policy_id: {"status": "missed",
                                                                       "reasons": ["No point within 24 hours"]})  # fmt: skip
    step = _act(admin, dispatched, "condition.vault.objective_met", policy_id=pol)
    assert step["output"] == {"result": False, "status": "missed", "reasons": ["No point within 24 hours"]}

    assert _result(admin, dispatched, "condition.vault.operation_requires_point",
                   operation="library_root.remove") is True  # fmt: skip
    step = _act(admin, dispatched, "condition.vault.operation_requires_point", operation="duplicates.merge")
    assert step["output"] == {"result": False, "requirement": "best_effort", "source": "default"}
    assert _result(admin, dispatched, "condition.vault.operation_requires_point", operation="duplicates.merge",
                   best_effort=True) is True  # fmt: skip

    lib = build_library(admin, db, music_dir)
    track_id = lib["tracks"]["Alpha"]["id"]
    assert _result(admin, dispatched, "condition.vault.independent_backup", track_id=track_id) is False
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == uuid.UUID(track_id)))
    assert audio is not None
    stored = make_point(db, destination, database=False, kind="media",
                        files=[FileSpec(audio.relative_path, b"alpha bytes", asset_id=str(audio.id))])  # fmt: skip
    obj = db.scalar(select(VaultObject).where(VaultObject.kind == "audio"))
    assert obj is not None
    db.add(VaultProtectedAsset(asset_type="audio", asset_id=audio.id, destination_id=destination.id,
                               object_id=obj.id, plaintext_sha256=obj.plaintext_sha256, size=11, point_id=stored.id))  # fmt: skip
    db.commit()
    monkeypatch.setattr(destinations, "effective_role", lambda db, d: "local_rollback")
    step = _act(admin, dispatched, "condition.vault.independent_backup", track_id=track_id)
    assert step["output"] == {"result": False, "destinations": 1, "independent": 0}
    monkeypatch.setattr(destinations, "effective_role", lambda db, d: "independent")
    assert _result(admin, dispatched, "condition.vault.independent_backup", track_id=track_id) is True


# --- actions ------------------------------------------------------------------------------------------------------


def test_the_actions(admin: ApiClient, db: Session, vault_dir: Path, monkeypatch: pytest.MonkeyPatch,
                     dispatched: list[Any]) -> None:  # fmt: skip
    calls = _fake_jobs(monkeypatch)
    destination = builtin_destination(db)
    policy = _policy(db)
    point = make_point(db, destination, database=False, kind="full", policy_id=policy.id)

    step = _act(
        admin, dispatched, "action.vault.create_backup", policy_id=str(policy.id), note="Before the move"
    )
    assert step["state"] == "completed", step
    name, kw = calls[-1]
    assert name == "create_point" and kw["policy_id"] == policy.id and kw["kind"] == policy.backup_type
    assert (
        kw["origin"] == "flow"
        and kw["categories"] == ["database", "configuration"]
        and kw["note"] == "Before the move"
    )
    assert step["output"]["status"] == "queued"
    policy.needs_review = True
    db.commit()
    step = _act(admin, dispatched, "action.vault.create_backup", policy_id=str(policy.id))
    assert step["state"] == "failed" and step["error"]["code"] == "needs_review"
    policy.needs_review = False
    db.commit()

    def finished_backup(db: Session, **kwargs: Any) -> VaultJob:
        """A job that's already done, so the wait ends at once."""
        job = jobs.create(db, "backup", origin=kwargs["origin"], enqueue=False)
        job.status, job.point_id, job.result = "completed", point.id, {"assets": 3}
        db.flush()
        return job

    monkeypatch.setattr(engine, "create_point", finished_backup)
    step = _act(admin, dispatched, "action.vault.create_backup", policy_id=str(policy.id), wait=True)
    assert step["state"] == "completed", step
    assert step["output"]["point_id"] == str(point.id) and step["output"]["result"] == {"assets": 3}
    monkeypatch.setattr(engine, "create_point", lambda db, **kw: calls.append(("create_point", kw)) or jobs.create(
        db, "backup", origin=kw["origin"], operation_id=kw.get("operation_id"), enqueue=False))  # fmt: skip

    step = _act(admin, dispatched, "action.vault.checkpoint", note="Nightly clean-up")
    assert step["state"] == "completed", step
    name, kw = calls[-1]
    assert kw["kind"] == "operation" and kw["destination_ids"] == [destination.id] and kw["policy_id"] is None
    op = db.get(VaultOperation, uuid.UUID(step["output"]["operation_id"]))
    assert (
        op is not None and op.kind == "flow.checkpoint" and op.status == "completed" and op.origin == "flow"
    )
    assert kw["operation_id"] == op.id and op.requirement == "off"

    step = _act(admin, dispatched, "action.vault.verify", point_id=str(point.id), level="decrypt")
    assert step["state"] == "completed" and calls[-1][1]["level"] == "decrypt", step
    step = _act(
        admin, dispatched, "action.vault.restore_test", point_id=str(point.id), test_scope="sample_media"
    )
    assert step["state"] == "completed" and calls[-1][1]["scope"] == "sample_media", step

    step = _act(admin, dispatched, "action.vault.pin", point_id=str(point.id), keep_for=30 * 86400)
    assert (
        step["state"] == "completed"
        and step["output"]["pinned"] is False
        and step["output"]["protected_until"]
    )
    step = _act(admin, dispatched, "action.vault.pin", point_id=str(point.id))
    assert step["output"]["pinned"] is True
    db.expire_all()
    assert db.scalar(select(AuditLog).where(AuditLog.action == "vault.point.pin")) is not None

    step = _act(admin, dispatched, "action.vault.report", kind="protection", notify=True)
    assert step["state"] == "completed", step
    report = db.get(VaultReport, uuid.UUID(step["output"]["report_id"]))
    assert report is not None and report.origin == "flow" and report.kind == "protection"
    assert db.scalar(select(Notification).where(Notification.title == "Protection report")) is not None

    job = jobs.create(db, "backup", origin="schedule", enqueue=False)
    db.commit()
    step = _act(admin, dispatched, "action.vault.pause_job", job_id=str(job.id))
    assert step["output"]["status"] == "paused"
    step = _act(admin, dispatched, "action.vault.resume_job", job_id=str(job.id))
    assert step["output"]["status"] == "queued"
    restore_job = jobs.create(db, "restore", origin="manual", enqueue=False)
    db.commit()
    step = _act(admin, dispatched, "action.vault.pause_job", job_id=str(restore_job.id))
    assert step["state"] == "failed" and step["error"]["code"] == "not_allowed"

    other = make_point(db, destination, database=False, kind="incremental", policy_id=policy.id)
    monkeypatch.setattr(retention, "preview", lambda db, policy_id=None: [
        {"point_id": point.id, "keep": True, "reasons": ["pinned"]},
        {"point_id": other.id, "keep": False, "reasons": []}])  # fmt: skip
    step = _act(admin, dispatched, "action.vault.review_expired", policy_id=str(policy.id))
    assert step["output"] == {"would_expire": 1, "kept": 1, "point_ids": [str(other.id)]}
    db.expire_all()
    assert db.get(VaultRecoveryPoint, other.id).status == "complete"  # type: ignore[union-attr]  # never deletes
    assert db.scalar(
        select(Notification).where(Notification.title == "Recovery points retention will remove")
    )

    step = _act(admin, dispatched, "action.vault.notify", title="Backups need a look", message="Two failed",
                severity="critical")  # fmt: skip
    assert step["state"] == "completed" and step["output"]["sent"] >= 1
    note = db.scalar(select(Notification).where(Notification.title == "Backups need a look"))
    assert note is not None and note.category == "vault" and note.data["severity"] == "critical"


def test_permissions_are_checked_against_the_owner(admin: ApiClient, client: TestClient, db: Session,
                                                   vault_dir: Path, monkeypatch: pytest.MonkeyPatch,
                                                   dispatched: list[Any]) -> None:  # fmt: skip
    point = make_point(db, builtin_destination(db), database=False, kind="full")
    sam, _ = make_user(admin, client, "sam")  # vault.use only
    lee, _ = make_user(admin, client, "lee", ["library_manager"])  # vault.restore, not vault.manage
    step = _act(sam, dispatched, "action.vault.pin", point_id=str(point.id))
    assert step["state"] == "failed" and step["error"]["code"] == "permission_missing"
    selection = json.dumps({"tracks": []})
    step = _act(sam, dispatched, "action.vault.restore_preview", point_id=str(point.id), selection=selection)
    assert step["state"] == "failed" and step["error"]["code"] == "permission_missing"
    step = _act(lee, dispatched, "condition.vault.point_protected", point_id=str(point.id))
    assert step["state"] == "failed" and step["error"]["code"] == "permission_missing"

    made: list[dict[str, Any]] = []

    def preview(db: Session, **kw: Any) -> VaultRestore:
        made.append(kw)
        row = VaultRestore(point_id=kw["point_id"], selection=kw["selection"], conflict_policy=kw["conflict_policy"],
                           requested_by_id=kw["actor"].id, expires_at=utcnow() + timedelta(hours=1))  # fmt: skip
        db.add(row)
        db.flush()
        return row

    monkeypatch.setattr(restores, "preview", preview)
    step = _act(lee, dispatched, "action.vault.restore_preview", point_id=str(point.id), selection=selection)
    assert step["state"] == "completed", step
    assert made[0]["source"] == "point" and made[0]["selection"] == {"tracks": []}
    step = _act(lee, dispatched, "action.vault.restore_preview", point_id=str(point.id), selection="[1, 2]")
    assert step["state"] == "failed" and step["error"]["code"] == "config_invalid"


# --- restoration --------------------------------------------------------------------------------------------------


def _restoring(point_id: str, *, approval: dict[str, Any] | None, confirm: bool = True) -> dict[str, Any]:
    nodes = [node("start", "trigger.manual"),
             node("preview", "action.vault.restore_preview", point_id=point_id,
                  selection=json.dumps({"tracks": ["t1"]})),
             node("restore", "action.vault.restore", restore_id="{{nodes.preview.restore_id}}",
                  confirm_restore=confirm)]  # fmt: skip
    if approval is None:
        return graph(nodes, [("start", "preview"), ("preview", "restore")])
    nodes.append(node("ask", "logic.approval", message="Restore the tracks?", **approval))
    return graph(nodes, [("start", "preview"), ("preview", "ask"), ("ask", "restore", "approved")])


def test_restoring_needs_an_approval_by_someone_who_may_restore(
    admin: ApiClient, client: TestClient, db: Session, vault_dir: Path, monkeypatch: pytest.MonkeyPatch,
    dispatched: list[Any]
) -> None:  # fmt: skip
    point = make_point(db, builtin_destination(db), database=False, kind="full")
    started: list[uuid.UUID] = []

    def preview(db: Session, **kw: Any) -> VaultRestore:
        row = VaultRestore(point_id=kw["point_id"], selection=kw["selection"], conflict_policy=kw["conflict_policy"],
                           requested_by_id=kw["actor"].id, expires_at=utcnow() + timedelta(hours=1))  # fmt: skip
        db.add(row)
        db.flush()
        return row

    def start(db: Session, *, actor: Any, restore_id: uuid.UUID, decisions: Any = None) -> VaultJob:
        started.append(restore_id)
        return jobs.create(db, "restore", origin="flow", actor_id=actor.id, enqueue=False)

    monkeypatch.setattr(restores, "preview", preview)
    monkeypatch.setattr(restores, "start", start)

    wf = create(admin, _restoring(str(point.id), approval=None))
    ex = run(admin, wf["id"], dispatched)
    assert steps(ex)["restore"]["error"]["code"] == "approval_required" and not started
    wf = create(admin, _restoring(str(point.id), approval={"permission": "vault.restore"}, confirm=False))
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "awaiting_approval"
    pending = admin.get(f"{FLOW}/approvals").json()["items"]
    assert admin.post(f"{FLOW}/approvals/{pending[0]['id']}", json={"decision": "approve"}).status_code == 200
    drain(dispatched)
    assert steps(execution(admin, ex["id"]))["restore"]["error"]["code"] == "confirmation_required"

    # approved by someone who may restore: it starts
    wf = create(admin, _restoring(str(point.id), approval={"permission": "vault.restore"}))
    ex = run(admin, wf["id"], dispatched)
    pending = admin.get(f"{FLOW}/approvals").json()["items"]
    assert admin.post(f"{FLOW}/approvals/{pending[0]['id']}", json={"decision": "approve"}).status_code == 200
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "completed", ex
    restored = steps(ex)["restore"]["output"]
    assert started == [uuid.UUID(restored["restore_id"])] and restored["job_id"]

    # approved by someone who may not restore: refused
    sam, sam_id = make_user(admin, client, "sam")
    wf = create(admin, _restoring(str(point.id), approval={"approvers": "users", "users": [sam_id]}))
    ex = run(admin, wf["id"], dispatched)
    pending = sam.get(f"{FLOW}/approvals").json()["items"]
    assert sam.post(f"{FLOW}/approvals/{pending[0]['id']}", json={"decision": "approve"}).status_code == 200
    drain(dispatched)
    assert steps(execution(admin, ex["id"]))["restore"]["error"]["code"] == "approval_required"
    assert len(started) == 1


def test_importing_turns_the_restorations_confirmation_off(
    admin: ApiClient, db: Session, vault_dir: Path
) -> None:
    point_id = str(uuid.uuid4())
    file = {"format": "sonara-flow", "format_version": 1, "name": "Restore after approval",
            "graph": _restoring(point_id, approval={"permission": "vault.restore"})}  # fmt: skip
    r = admin.post(f"{FLOW}/import", json={"file": file})
    assert r.status_code == 201, r.text
    draft = {n["id"]: n["config"] for n in r.json()["workflow"]["draft"]["nodes"]}
    assert draft["restore"]["confirm_restore"] is False
    assert r.json()["workflow"]["enabled"] is False
    destructive = {d["node_id"]: d["message"] for d in r.json()["review"]["destructive"]}
    assert destructive["restore"].startswith("Turned off on import: confirm_restore")
