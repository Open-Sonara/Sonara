"""Sonara Migration (Phase 38) fix round E: only what can be approved is offered (replacing playlists and letting
every automation react need ``migration.manage``), a workflow's sync of its owner's own plan is a standing approval
like a scheduled one and says when a migration of the source is already in progress, and the ``migration.*`` events
carry what their Flow triggers declare."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import FlowWorkflow, MigrationJob, MigrationPlan, User
from sonara.services.flow.nodes import triggers
from sonara.services.migrate import engine, events, plans, reviews, sources, templates
from sonara.services.migrate.adapters.base import CategoryEstimate
from tests.helpers import complete_setup
from tests.integration.flow_action_helpers import one_action
from tests.integration.test_migrate_fixes_a import _files_source
from tests.integration.test_migrate_portable import (  # noqa: F401  (fixtures used by name)
    _as,
    _estimate,
    _person,
    _preview,
    _SyncServer,
    _user,
    journaled_playlists,
    sync_server,
)

pytestmark = pytest.mark.integration
API = "/api/v1"
PRESET = {"format": "sonara-migration-plan", "format_version": 1, "name": "Replace everything",
          "plan": {"adapters": ["files"], "mode": "advanced",
                   "categories": {"playlists": {"enabled": True, "conflict": "replace", "options": {}}},
                   "playlist_conflict": "replace", "automation_policy": {"mode": "suppress"}}}  # fmt: skip


def _fields(exc: ValidationFailed) -> dict[str, list[str]]:
    return dict((exc.details or {}).get("fields") or {})


def _destructive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every playlists preview proposes replacing a playlist (as a plan saying ``replace`` with a conflict would)."""

    def estimate(pctx: engine.PreviewContext) -> CategoryEstimate:
        found = _estimate(pctx)
        found.destructive.append({"kind": "replace_playlists", "count": 1, "text": "Replaces a playlist."})
        return found

    handler = engine.handlers()["playlists"]
    monkeypatch.setitem(engine._HANDLERS, "playlists", engine.CategoryHandler(
        **{**{f: getattr(handler, f) for f in handler.__dataclass_fields__}, "estimate": estimate}))  # fmt: skip


def _sync_source(db: Session, owner: User) -> tuple[Any, MigrationPlan]:
    source = sources.create(db, owner, adapter=_SyncServer.id,
                            credential=sources.CredentialInput(kind="api_key", secret="sync-server-key-0123"))  # fmt: skip
    plan = plans.create(db, owner, source_id=source.id, categories={"playlists": {"enabled": True}})
    db.commit()
    return source, plan


def _syncs(db: Session, plan: MigrationPlan) -> list[MigrationJob]:
    db.expire_all()
    return list(db.scalars(select(MigrationJob).where(MigrationJob.plan_id == plan.id, MigrationJob.kind == "sync")
                           .order_by(MigrationJob.created_at)))  # fmt: skip


# --- only what can be approved is offered ---------------------------------------------------------------------


@pytest.mark.usefixtures("journaled_playlists")
def test_replacing_playlists_is_offered_only_to_people_who_can_have_it_approved(
    client: TestClient, app: Any, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    admin, listener = _user(db), _user(db, "listener")
    _upload, source = _files_source(db, listener)
    db.commit()

    # the service refuses it on the field, saying why, for the plan and for a category
    with pytest.raises(ValidationFailed) as caught:
        plans.create(db, listener, source_id=source.id, categories={"playlists": {"enabled": True}},
                     playlist_conflict="replace")  # fmt: skip
    assert _fields(caught.value) == {"playlist_conflict": [plans.REPLACE_REASON]}
    db.rollback()
    plan = plans.create(db, listener, source_id=source.id, categories={"playlists": {"enabled": True}},
                        mode="advanced")  # fmt: skip
    plan_id = plan.id
    db.commit()
    with pytest.raises(ValidationFailed) as caught:
        plans.update(db, listener, plan, categories={"playlists": {"enabled": True, "conflict": "replace"}})
    assert _fields(caught.value) == {"categories.playlists.conflict": [plans.REPLACE_REASON]}
    db.rollback()
    assert "only you can approve migrations from your own accounts" in plans.REPLACE_REASON

    # the API and the wizard's matching step answer 422 on the field; merge, append and keep separate are fine
    listener_api = _as(app, "listener")
    r = listener_api.patch(f"{API}/migration/plans/{plan_id}", json={"playlist_conflict": "replace"})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["details"]["fields"] == {"playlist_conflict": [plans.REPLACE_REASON]}
    fresh = db.get(MigrationPlan, plan_id)
    assert fresh is not None
    fresh.wizard_step = "categories"  # users and libraries don't apply to this person: matching is next
    db.commit()
    r = listener_api.post(f"{API}/migration/plans/{plan_id}/wizard",
                          json={"step": "matching", "data": {"playlist_conflict": "replace"}})  # fmt: skip
    assert r.status_code == 422, r.text
    assert r.json()["error"]["details"]["fields"] == {"playlist_conflict": [plans.REPLACE_REASON]}
    for mode in ("merge", "append", "separate"):
        r = listener_api.post(f"{API}/migration/plans/{plan_id}/wizard",
                              json={"step": "matching", "data": {"playlist_conflict": mode}})  # fmt: skip
        assert r.status_code == 200 and r.json()["playlist_conflict"] == mode, r.text

    # a preset's replace becomes "keep separate" for them, so the draft stays one they can approve
    db.expire_all()
    listener = _user(db, "listener")
    draft = templates.create_draft(db, listener, PRESET, name="From a preset")
    assert draft.playlist_conflict == "separate" and "conflict" not in draft.categories["playlists"]
    fresh = db.get(MigrationPlan, plan_id)
    assert fresh is not None
    applied = templates.apply_template(db, listener, fresh, PRESET)
    assert applied.playlist_conflict == "separate" and "conflict" not in applied.categories["playlists"]
    db.rollback()

    # someone with migration.manage may choose it on their own personal source (they can approve it)
    admin = _user(db)
    _admin_upload, own = _files_source(db, admin)
    assert own.scope == "personal"
    mine = plans.create(db, admin, source_id=own.id, playlist_conflict="replace",
                        categories={"playlists": {"enabled": True, "conflict": "replace"}})  # fmt: skip
    assert mine.playlist_conflict == "replace" and mine.categories["playlists"]["conflict"] == "replace"
    assert templates.create_draft(db, admin, PRESET, name="Admin preset").playlist_conflict == "replace"
    db.commit()

    # a plan that says replace from before this rule: approval refuses it with what to do instead
    legacy = db.get(MigrationPlan, plan_id)
    assert legacy is not None
    legacy.playlist_conflict = "replace"
    db.commit()
    _destructive(monkeypatch)
    listener = _user(db, "listener")
    legacy = db.get(MigrationPlan, plan_id)
    assert legacy is not None
    job = _preview(db, engine.create_job(db, legacy, listener))
    assert job.preview["destructive"]
    with pytest.raises(Forbidden) as refused:
        engine.approve(
            db, job, listener, preview_fingerprint=job.preview_fingerprint, confirm_destructive=True
        )
    assert "only you can approve migrations from your own accounts" in refused.value.message
    assert "an administrator must approve it" not in refused.value.message
    db.rollback()


@pytest.mark.usefixtures("journaled_playlists")
def test_letting_every_automation_react_needs_migration_manage(client: TestClient, db: Session) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    admin, listener = _user(db), _user(db, "listener")
    _upload, source = _files_source(db, listener)
    plan = plans.create(db, listener, source_id=source.id, categories={"playlists": {"enabled": True}})
    mine = FlowWorkflow(name="Liked to playlist", scope="personal", owner_id=listener.id, draft={})
    theirs = FlowWorkflow(name="Admin's", scope="personal", owner_id=admin.id, draft={})
    db.add_all([mine, theirs])
    db.commit()

    with pytest.raises(ValidationFailed) as caught:
        plans.update(db, listener, plan, automation_policy={"mode": "allow_all"})
    assert _fields(caught.value) == {"automation_policy.mode": [plans.ALLOW_ALL_REASON]}
    db.rollback()
    with pytest.raises(ValidationFailed):  # only their own workflows
        plans.validate_automation(db, listener, {"mode": "allow_selected", "workflow_ids": [str(theirs.id)]})
    assert plans.validate_automation(db, listener, {"mode": "allow_selected", "workflow_ids": [str(mine.id)]}) == {
        "mode": "allow_selected", "workflow_ids": [str(mine.id)]}  # fmt: skip
    assert plans.validate_automation(db, admin, {"mode": "allow_all"})["mode"] == "allow_all"

    # at approval too: the owner approves with their own workflows, never with everything
    job = _preview(db, engine.create_job(db, plan, listener))
    with pytest.raises(ValidationFailed) as caught:
        engine.approve(db, job, listener, preview_fingerprint=job.preview_fingerprint,
                       automation_policy={"mode": "allow_all"})  # fmt: skip
    assert _fields(caught.value) == {"automation_policy.mode": [plans.ALLOW_ALL_REASON]}
    db.rollback()
    job = db.get(MigrationJob, job.id)
    assert job is not None and job.state == "ready"
    approved = engine.approve(db, job, listener, preview_fingerprint=job.preview_fingerprint,
                              automation_policy={"mode": "allow_selected", "workflow_ids": [str(mine.id)]})  # fmt: skip
    assert approved.automation_policy["mode"] == "allow_selected"
    assert approved.automation_policy["workflow_ids"] == [str(mine.id)]
    db.rollback()


# --- Flow's "Request a migration sync" ------------------------------------------------------------------------


@pytest.mark.usefixtures("journaled_playlists", "sync_server")
def test_a_workflow_sync_of_its_owners_plan_runs_like_a_scheduled_one(
    client: TestClient,
    db: Session,
    dispatched: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    source, plan = _sync_source(db, admin)

    # the owner's own workflow: a standing instruction, approved as the owner once the preview holds nothing
    # destructive
    step = one_action(admin_api, dispatched, "action.migration.sync", migration_source_id=str(source.id))
    assert step["state"] == "completed", step
    assert step["output"]["already_running"] is False and step["output"]["kind"] == "sync", step
    (job,) = _syncs(db, plan)
    assert str(job.id) == step["output"]["migration_job_id"]
    assert (
        job.params["sync"]["workflow_id"] == step["workflow"]["id"]
        and job.params["sync"]["scheduled"] is False
    )
    engine.run(job.id, worker_id="w1")
    (job,) = _syncs(db, plan)
    assert job.approved_by_id == admin.id and job.state in ("queued", "running", "completed"), job.state
    assert job.automation_policy["mode"] != "allow_all"

    # asked again while it's in progress: the step ends saying so, without an error or a second sync
    step = one_action(admin_api, dispatched, "action.migration.sync", migration_source_id=str(source.id))
    assert step["state"] == "completed", step
    assert step["output"]["already_running"] is True and step["output"]["migration_job_id"] == str(job.id)
    assert len(_syncs(db, plan)) == 1
    for _ in range(3):
        if job.state != "queued":
            break
        engine.run(job.id, worker_id="w2")
        (job,) = _syncs(db, plan)
    assert job.state == "completed", job.error

    # a system workflow acting for the owner isn't the owner's standing instruction: it waits for a person
    step = one_action(admin_api, dispatched, "action.migration.sync", scope="system", as_user=str(admin.id),
                      migration_source_id=str(source.id))  # fmt: skip
    assert step["state"] == "completed" and step["output"]["already_running"] is False, step
    system_job = _syncs(db, plan)[-1]
    assert "workflow_id" not in system_job.params["sync"]
    assert engine.run(system_job.id, worker_id="w3") == "ready"
    system_job = _syncs(db, plan)[-1]
    assert system_job.approved_at is None
    engine.cancel(db, system_job, admin)
    db.commit()

    # a preview that replaces or removes something waits for a person, as a scheduled one does
    _destructive(monkeypatch)
    step = one_action(admin_api, dispatched, "action.migration.sync", migration_source_id=str(source.id))
    waiting = _syncs(db, plan)[-1]
    assert waiting.params["sync"]["workflow_id"] == step["workflow"]["id"]
    assert engine.run(waiting.id, worker_id="w4") == "ready"
    waiting = _syncs(db, plan)[-1]
    assert waiting.approved_at is None and waiting.preview["destructive"]
    # and while it waits, the workflow doesn't pile up syncs behind it
    step = one_action(admin_api, dispatched, "action.migration.sync", migration_source_id=str(source.id))
    assert step["output"]["already_running"] is True and step["output"]["state"] == "ready", step
    assert (
        db.scalar(select(func.count()).select_from(MigrationJob).where(MigrationJob.plan_id == plan.id)) == 3
    )


# --- what the migration events carry --------------------------------------------------------------------------


def _record(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    original = events.emit

    def record(db_: Session, event_type: str, job_: MigrationJob, payload: Any = None, **kw: Any) -> None:
        seen.append((event_type, {**events.job_payload(job_), **dict(payload or {})}))
        original(db_, event_type, job_, payload, **kw)

    monkeypatch.setattr(events, "emit", record)
    return seen


def _declared(event_type: str) -> set[str]:
    return set(triggers.EVENTS[event_type].payload)


@pytest.mark.usefixtures("journaled_playlists", "sync_server")
def test_migration_events_carry_what_their_triggers_declare(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    complete_setup(client)
    admin = _user(db)
    _source, plan = _sync_source(db, admin)
    handler = engine.handlers()["playlists"]

    # a sync that leaves review items and updates what an earlier run brought
    def apply(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        result = engine.BatchResult()
        for record in records:
            reviews.add(sctx.db, job=sctx.job, source_id=sctx.source.id, owner_id=admin.id, kind="playlist_conflict",
                        category="playlists", source_key=record.source_id, payload={"name": record.name},
                        actions=["keep_separate", "skip"])  # fmt: skip
            result.merged += 1
            result.review += 1
        return result

    monkeypatch.setitem(engine._HANDLERS, "playlists", engine.CategoryHandler(
        **{**{f: getattr(handler, f) for f in handler.__dataclass_fields__}, "apply": apply}))  # fmt: skip
    seen = _record(monkeypatch)
    from sonara.services.migrate import sync

    job = sync.request(db, plan, admin)
    job = _preview(db, job)
    engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint)
    db.commit()
    engine.run(job.id, worker_id="w")
    by_type = dict(seen)

    created = by_type["migration.created"]
    assert created["kind"] == "sync" and set(created) <= _declared("migration.created")
    needs = by_type["migration.match_required"]
    assert needs["review_items"] == 1 and needs["categories"] == ["playlists"] and needs["kinds"] == [
        "playlist_conflict"]  # fmt: skip
    assert set(needs) - {"kind"} == _declared("migration.match_required")
    synced = by_type["migration.sync_completed"]
    assert synced["updated"] == 1 and synced["imported"] == 0
    assert set(synced) - {"kind"} == _declared("migration.sync_completed")
    assert "category" not in _declared("migration.match_required")
    assert {"limit", "used"}.isdisjoint(_declared("migration.quota_reached"))
    assert "export_bundle" not in triggers.EVENTS["migration.created"].description
    paused = triggers.EVENTS["migration.paused"].description
    assert "budget" not in paused and "quota_reached" in paused

    # a limit: quota_reached with its kind of limit only; a storage copy whose progress moves on stays quiet
    seen.clear()
    later = utcnow() + timedelta(minutes=5)
    fresh = db.get(MigrationJob, job.id)
    assert fresh is not None
    engine._park(db, fresh, "quota", later, "“Cloud” has 1 GB free; 2 GB are needed for the copies.")
    engine._park(db, fresh, "quota", later, "“Cloud” has 0.5 GB free; 2 GB are needed for the copies.")
    assert [event_type for event_type, _ in seen] == ["migration.quota_reached"]
    assert (
        set(seen[0][1]) - {"kind"} == _declared("migration.quota_reached") and seen[0][1]["quota"] == "quota"
    )
    engine._park(db, fresh, "storage", later, "Copying files with Sonara Storage (1 of 10 done).")
    engine._park(db, fresh, "storage", later, "Copying files with Sonara Storage (5 of 10 done).")
    assert [event_type for event_type, _ in seen] == ["migration.quota_reached", "migration.paused"]
    assert seen[1][1]["reason"] == "storage" and set(seen[1][1]) - {"kind"} == _declared("migration.paused")
    assert fresh.intent["waiting_detail"].endswith(
        "(5 of 10 done)."
    )  # the page still shows the latest detail
    db.rollback()
    assert uuid.UUID(str(created["migration_job_id"])) == job.id
