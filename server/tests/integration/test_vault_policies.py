"""Sonara Vault (Phase 40) policies with a database: CRUD through the API with every field validated, enabling
reschedules, deleting keeps the points (with their retention snapshot, listed "from a deleted policy"), official
profiles (editable, never overwritten, off-site refused clearly), the ``backup_policy`` template kind (export without
secrets, import disabled and needing review), assignments and the effective policy, the scheduler (time zones,
jitter, catch-up on and off, overlap skipped, overdue once) and permissions (403, API keys refused, demo guests)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    LibraryRoot,
    ScheduledTask,
    User,
    VaultAlert,
    VaultDestination,
    VaultPolicy,
    VaultPolicyAssignment,
    VaultRecoveryPoint,
)
from sonara.services import scheduling, templates
from sonara.services.vault import (
    config,
    jobs,
    keys,
    policies,
    policies_profiles,
    policies_schedule,
    policies_templates,
)
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_helpers import builtin_destination, make_key

pytestmark = pytest.mark.integration
API = "/api/v1"


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _policy_body(destination_id: Any, **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"name": "Nightly", "categories": ["database"], "backup_type": "metadata",
                            "destination_ids": [str(destination_id)], "retention": {"daily": 7, "weekly": 4},
                            "schedule": {"mode": "daily", "time": "03:00", "timezone": "UTC"}}  # fmt: skip
    body.update(changes)
    return body


def _row(db: Session, policy_id: Any) -> ScheduledTask | None:
    db.expire_all()
    return db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == policies_schedule.TASK,
                                                 ScheduledTask.entity_id == uuid.UUID(str(policy_id))))  # fmt: skip


def _root(admin: ApiClient, db: Session, music_dir: Path) -> LibraryRoot:
    folder = music_dir / f"Main {uuid.uuid4().hex[:6]}"
    r = admin.post(f"{API}/library/roots", json={"name": folder.name, "path": str(folder), "create": True})
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    return root


def _captured(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(hooks, "emit", lambda db, name, payload, **kw: sent.append((name, payload)) or 1)
    return sent


# --- CRUD ------------------------------------------------------------------------------------------------------------


def test_policy_crud_validation_schedule_and_delete(client: TestClient, db: Session, vault_dir: Any) -> None:
    admin = complete_setup(client)
    builtin = builtin_destination(db)
    r = admin.post(f"{API}/vault/policies", json=_policy_body(builtin.id))
    assert r.status_code == 201, r.text
    created = r.json()
    assert created["categories"] == ["database", "configuration"] and created["origin"] == "user"
    assert created["schedule_description"] == "Daily at 03:00" and created["next_run_at"]
    assert created["assessment"]["target"] == "none" and created["assessment"]["met"] is None
    policy_id = created["id"]
    row = _row(db, policy_id)
    assert row is not None and row.next_run_at is not None and row.next_run_at.astimezone(UTC).hour == 3

    # every JSON field is checked, with field paths
    bad = admin.post(f"{API}/vault/policies", json=_policy_body(builtin.id, name="Other", retention={"daily": 0},
                                                                limits={"currency": "dollars"}))  # fmt: skip
    assert bad.status_code == 422
    fields = bad.json()["error"]["details"]["fields"]
    assert {"retention", "limits.currency"} <= set(fields)
    assert admin.post(f"{API}/vault/policies", json=_policy_body(builtin.id)).status_code == 422  # name taken
    missing = admin.post(f"{API}/vault/policies", json=_policy_body(uuid.uuid4(), name="Ghost"))
    assert "destination_ids" in missing.json()["error"]["details"]["fields"]
    plain = admin.post(
        f"{API}/vault/policies", json=_policy_body(builtin.id, name="Sealed", encryption_required=True)
    )
    assert "aren't encrypted" in plain.json()["error"]["details"]["fields"]["destination_ids"][0]

    # disabling drops the schedule row, enabling brings it back
    r = admin.patch(f"{API}/vault/policies/{policy_id}", json={"enabled": False})
    assert r.status_code == 200 and r.json()["next_run_at"] is None
    assert _row(db, policy_id) is None
    r = admin.patch(
        f"{API}/vault/policies/{policy_id}", json={"enabled": True, "schedule": {"mode": "manual"}}
    )
    assert r.status_code == 200 and _row(db, policy_id) is None  # manual: never scheduled
    r = admin.patch(f"{API}/vault/policies/{policy_id}", json={"schedule": {"mode": "hourly", "minute": 15}})
    assert r.status_code == 200 and _row(db, policy_id) is not None
    assert admin.patch(f"{API}/vault/policies/{policy_id}", json={"owner": "me"}).status_code == 422

    # a disabled destination can't be used by an enabled policy
    destination = db.get(VaultDestination, builtin.id)
    assert destination is not None

    # deleting needs confirmation and keeps the points with the rules they were kept by
    point = VaultRecoveryPoint(kind="metadata", status="complete", policy_id=uuid.UUID(policy_id),
                               categories=["database"], verification="uploaded")  # fmt: skip
    db.add(point)
    db.commit()
    refused = admin.delete(f"{API}/vault/policies/{policy_id}")
    assert refused.status_code == 409
    assert refused.json()["error"]["details"] == {"reason": "confirmation_required", "points": 1}
    r = admin.delete(f"{API}/vault/policies/{policy_id}", params={"confirm": "true"})
    assert r.status_code == 200 and r.json() == {"points_kept": 1}
    db.expire_all()
    kept = db.get(VaultRecoveryPoint, point.id)
    assert kept is not None and kept.policy_id is None
    assert kept.retention_snapshot is not None
    assert kept.retention_snapshot["retention"] == {"daily": 7, "weekly": 4, "min_verified": 1}
    assert (
        kept.retention_snapshot["policy_name"] == "Nightly" and kept.retention_snapshot["timezone"] == "UTC"
    )
    assert _row(db, policy_id) is None
    preview = admin.post(f"{API}/vault/retention/preview", json={"policy_id": policy_id}).json()
    assert [p["point_id"] for p in preview["points"]] == [str(point.id)]
    assert preview["points"][0]["from_deleted_policy"] and preview["points"][0]["policy_name"] == "Nightly"
    actions = {a.action for a in db.scalars(select(AuditLog).where(AuditLog.target_type == "vault_policy"))}
    assert {"vault.policy.create", "vault.policy.update", "vault.policy.delete"} <= actions


def test_policy_destinations_must_be_enabled_and_encrypted(
    client: TestClient, db: Session, vault_dir: Any
) -> None:
    admin = complete_setup(client)
    builtin = builtin_destination(db)
    key, _ = make_key(db)
    db.commit()
    builtin.enabled = False
    db.commit()
    r = admin.post(f"{API}/vault/policies", json=_policy_body(builtin.id))
    assert r.status_code == 422 and "Disabled" in r.json()["error"]["details"]["fields"]["destination_ids"][0]
    r = admin.post(f"{API}/vault/policies", json=_policy_body(builtin.id, enabled=False))
    assert r.status_code == 201, r.text  # a disabled policy may keep a disabled destination
    builtin.enabled = True
    db.commit()
    # the secret key may go to the built-in destination unencrypted (it is this server)
    r = admin.post(f"{API}/vault/policies", json=_policy_body(builtin.id, name="With key", backup_type="full",
                                                              categories=["database", "secret_key"]))  # fmt: skip
    assert r.status_code == 201, r.text
    assert key.status == "active"


# --- profiles ---------------------------------------------------------------------------------------------------------


def test_profiles_create_editable_policies_never_overwritten(
    client: TestClient, db: Session, vault_dir: Any
) -> None:
    admin = complete_setup(client)
    builtin = builtin_destination(db, essential=False)
    listed = admin.get(f"{API}/vault/profiles")
    assert listed.status_code == 200
    items = {p["key"]: p for p in listed.json()["items"]}
    assert len(items) == 8 and items["pre_operation_safety"]["usable"] is False
    assert items["pre_operation_safety"]["settings_link"]["href"] == "/vault/settings#protection"
    assert items["disaster_recovery"]["dependencies"]

    r = admin.post(
        f"{API}/vault/profiles/essential_protection/use", json={"destination_ids": [str(builtin.id)]}
    )
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["origin"] == "official" and made["profile_key"] == "essential_protection"
    assert made["name"] == "Essential Protection" and made["backup_type"] == "metadata"
    second = admin.post(
        f"{API}/vault/profiles/essential_protection/use", json={"destination_ids": [str(builtin.id)]}
    )
    assert second.status_code == 201 and second.json()["name"] == "Essential Protection 2"

    # editable, and nothing ever writes the preset back
    r = admin.patch(f"{API}/vault/policies/{made['id']}", json={"retention": {"daily": 30}})
    assert r.status_code == 200, r.text
    from sonara.services.vault import maintenance

    jobs.load_modules()
    maintenance.run_all()
    db.expire_all()
    policy = db.get(VaultPolicy, uuid.UUID(made["id"]))
    assert policy is not None and policy.retention == {"daily": 30, "min_verified": 1}
    listed = {p["key"]: p for p in admin.get(f"{API}/vault/profiles").json()["items"]}
    customized = {p["name"]: p["customized"] for p in listed["essential_protection"]["policies"]}
    assert customized == {"Essential Protection": True, "Essential Protection 2": False}

    # off-site profiles refuse when nothing chosen is off-site
    refused = admin.post(f"{API}/vault/profiles/hybrid_cloud_protection/use",
                         json={"destination_ids": [str(builtin.id)]})  # fmt: skip
    assert refused.status_code == 422  # needs two destinations
    disaster = admin.post(
        f"{API}/vault/profiles/disaster_recovery/use", json={"destination_ids": [str(builtin.id)]}
    )
    assert (
        disaster.status_code == 409
        and disaster.json()["error"]["details"]["reason"] == "independent_required"
    )
    settings_only = admin.post(f"{API}/vault/profiles/pre_operation_safety/use",
                               json={"destination_ids": [str(builtin.id)]})  # fmt: skip
    assert settings_only.status_code == 409
    assert admin.post(f"{API}/vault/profiles/nope/use", json={"destination_ids": []}).status_code == 404


def test_offsite_profile_with_a_cloud_destination(client: TestClient, db: Session, vault_dir: Any) -> None:
    from sonara.models import StorageLocation, StorageProvider

    complete_setup(client)
    builtin = builtin_destination(db)
    key, _ = make_key(db)
    provider = StorageProvider(
        name="Cloud", kind="s3", flavor="aws", endpoint_url="https://s3.eu-west-1.amazonaws.com"
    )
    db.add(provider)
    db.flush()
    location = StorageLocation(name="Cloud bucket", provider_id=provider.id, purpose="general", mode="read_write",
                               bucket="sonara-backup", prefix="", enabled=True)  # fmt: skip
    db.add(location)
    db.flush()
    plain = VaultDestination(name="Off-site", kind="location", storage_location_id=location.id, prefix="vault",
                             encryption="none")  # fmt: skip
    db.add(plain)
    db.commit()
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    with pytest.raises(Conflict) as exc:
        policies_profiles.use(
            db, "hybrid_cloud_protection", actor=user, destination_ids=[builtin.id, plain.id]
        )
    assert exc.value.details["reason"] == "offsite_encryption_required"
    keys.ensure_naming_key(db, plain)
    plain.encryption, plain.key_id = "age", key.id
    db.flush()
    made = policies_profiles.use(
        db, "hybrid_cloud_protection", actor=user, destination_ids=[builtin.id, plain.id]
    )
    assert made.protection_target == "3-2-1" and made.origin == "official"
    assessment = policies.describe(db, made)["assessment"]
    checks = {c["key"]: c["status"] for c in assessment["checks"]}
    assert checks["copies"] == "met" and checks["failure_domains"] == "met" and checks["offsite"] == "met"
    assert assessment["met"] == "met"
    db.rollback()


# --- templates --------------------------------------------------------------------------------------------------------


def test_backup_policy_template_exports_no_secrets_and_imports_for_review(
    client: TestClient, db: Session, vault_dir: Any, music_dir: Path
) -> None:
    admin = complete_setup(client)
    builtin = builtin_destination(db)
    root = _root(admin, db, music_dir)
    body = _policy_body(builtin.id, library_root_ids=[str(root.id)], limits={"max_cost_month": 5, "currency": "EUR"},
                        schedule={"mode": "daily", "time": "02:00", "timezone": "Europe/Berlin", "jitter_s": 600})  # fmt: skip
    policy_id = admin.post(f"{API}/vault/policies", json=body).json()["id"]
    exported = admin.get(f"{API}/vault/policies/{policy_id}/export")
    assert exported.status_code == 200
    content = exported.json()["content"]
    text = str(content)
    assert str(builtin.id) not in text and str(root.id) not in text and "Europe/Berlin" not in text
    assert str(policy_id) not in text and "vk_" not in text
    assert set(content["policy"]) == set(policies_templates.PORTABLE_FIELDS)
    assert content["destinations"] == [{"offsite": False, "encrypted": False, "independent": False,
                                        "immutable": False, "label": "A local destination"}]  # fmt: skip

    manifest = templates.validate({"id": "io.github.someone.nightly", "kind": "backup_policy", "name": "Nightly",
                                   "version": "1.0.0", "content": content})  # fmt: skip
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None and templates.PERMISSIONS["backup_policy"] == "vault.manage"
    applied = templates.apply(db, user, manifest)
    db.commit()
    assert applied["kind"] == "backup_policy" and applied["name"] == "Nightly 2"
    assert (
        applied["review"]["needs_review"]
        and applied["review"]["destinations"][0]["label"] == "A local destination"
    )
    imported = db.get(VaultPolicy, uuid.UUID(applied["policy_id"]))
    assert imported is not None and imported.origin == "template" and imported.needs_review
    assert not imported.enabled and imported.destination_ids == [] and _row(db, imported.id) is None
    assert imported.limits == {"max_cost_month": 5, "currency": "EUR"}

    # enabling needs the review cleared in the same change, and destinations
    r = admin.patch(f"{API}/vault/policies/{imported.id}", json={"enabled": True})
    assert r.status_code == 422 and "enabled" in r.json()["error"]["details"]["fields"]
    r = admin.patch(f"{API}/vault/policies/{imported.id}", json={"enabled": True, "needs_review": False})
    assert r.status_code == 422 and "destination_ids" in r.json()["error"]["details"]["fields"]
    r = admin.patch(f"{API}/vault/policies/{imported.id}", json={"enabled": True, "needs_review": False,
                                                                 "destination_ids": [str(builtin.id)]})  # fmt: skip
    assert r.status_code == 200, r.text
    assert _row(db, imported.id) is not None

    # the import route does the same
    r = admin.post(f"{API}/vault/policies/import", json={"content": content, "name": "Imported"})
    assert r.status_code == 201 and r.json()["policy"]["needs_review"] and not r.json()["policy"]["enabled"]
    broken = admin.post(f"{API}/vault/policies/import", json={"content": {**content, "format": "x"}})
    assert broken.status_code == 422

    # the registry knows the kind too
    from sonara.services.modules import registry

    assert "backup_policy" in registry.TEMPLATE_KINDS


# --- assignments ------------------------------------------------------------------------------------------------------


def test_assignments_and_effective_policy(
    client: TestClient, db: Session, vault_dir: Any, music_dir: Path
) -> None:
    from sonara.models import Collection

    admin = complete_setup(client)
    builtin = builtin_destination(db, essential=False)
    media = admin.post(f"{API}/vault/policies", json=_policy_body(builtin.id, name="Media", backup_type="full",
                                                                  categories=["database", "audio"])).json()  # fmt: skip
    essential = admin.post(f"{API}/vault/policies", json=_policy_body(builtin.id, name="Essential")).json()
    root = _root(admin, db, music_dir)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    collection = Collection(owner_id=owner.id, name="Favourites", kind="dynamic")
    db.add(collection)
    db.commit()

    r = admin.post(f"{API}/vault/assignments", json={"policy_id": essential["id"], "target_kind": "global"})
    assert r.status_code == 201, r.text
    assert admin.post(f"{API}/vault/assignments", json={"policy_id": essential["id"],
                                                        "target_kind": "global"}).status_code == 409  # fmt: skip
    assert admin.post(f"{API}/vault/assignments", json={"policy_id": essential["id"], "target_kind": "global",
                                                        "target_id": "x"}).status_code == 422  # fmt: skip
    assert admin.post(f"{API}/vault/assignments", json={"policy_id": essential["id"], "target_kind": "library",
                                                        "target_id": str(uuid.uuid4())}).status_code == 422  # fmt: skip
    r = admin.post(f"{API}/vault/assignments", json={"policy_id": media["id"], "target_kind": "collection",
                                                     "target_id": str(collection.id)})  # fmt: skip
    assert r.status_code == 201, r.text
    op = admin.post(f"{API}/vault/assignments", json={"policy_id": essential["id"], "target_kind": "operation",
                                                      "target_id": "tracks.purge", "required": True})  # fmt: skip
    assert op.status_code == 201, op.text
    assert admin.post(f"{API}/vault/assignments", json={"policy_id": essential["id"], "target_kind": "operation",
                                                        "target_id": "tracks.explode"}).status_code == 422  # fmt: skip

    library = admin.get(
        f"{API}/vault/effective", params={"target_kind": "library", "target_id": str(root.id)}
    ).json()
    sources = [(p["policy"]["name"], p["source"]) for p in library["policies"]]
    assert sources == [("Essential", "global"), ("Media", "selection")]
    coll = admin.get(f"{API}/vault/effective", params={"target_kind": "collection",
                                                      "target_id": str(collection.id)}).json()  # fmt: skip
    assert [(p["policy"]["name"], p["source"]) for p in coll["policies"]] == [("Essential", "global"),
                                                                             ("Media", "collection")]  # fmt: skip
    operation = admin.get(f"{API}/vault/effective", params={"target_kind": "operation",
                                                           "target_id": "tracks.purge"}).json()  # fmt: skip
    assert operation["requirement"] == "required" and operation["requirement_source"] == "assignment"
    other = admin.get(f"{API}/vault/effective", params={"target_kind": "operation",
                                                       "target_id": "metadata.bulk_edit"}).json()  # fmt: skip
    assert other["requirement"] == "off" and other["requirement_source"] == "default"

    # the required assignment overrides the setting; switching it off falls back to the setting
    r = admin.patch(f"{API}/vault/assignments/{op.json()['id']}", json={"required": False})
    assert r.status_code == 200 and not r.json()["required"]
    fallback = admin.get(f"{API}/vault/effective", params={"target_kind": "operation",
                                                          "target_id": "tracks.purge"}).json()  # fmt: skip
    assert fallback["requirement_source"] in ("default", "setting")
    listed = admin.get(f"{API}/vault/assignments", params={"policy_id": essential["id"]}).json()["items"]
    assert {a["target_kind"] for a in listed} == {"global", "operation"}
    assert admin.delete(f"{API}/vault/assignments/{op.json()['id']}").status_code == 204
    db.expire_all()
    assert (
        db.scalar(select(VaultPolicyAssignment).where(VaultPolicyAssignment.target_kind == "operation"))
        is None
    )


# --- scheduling -------------------------------------------------------------------------------------------------------


def _scheduled(
    db: Session, schedule: dict[str, Any], *, name: str = "Scheduled", **values: Any
) -> VaultPolicy:
    builtin = builtin_destination(db)
    user = db.scalar(select(User).where(User.username == "admin"))
    data = {"name": name, "categories": ["database"], "backup_type": "metadata", "destination_ids": [builtin.id],
            "retention": {"daily": 7}, "schedule": schedule, **values}  # fmt: skip
    policy = policies.create_policy(db, data, actor=user)
    db.commit()
    return policy


def test_schedule_time_zones_and_jitter(client: TestClient, db: Session, vault_dir: Any) -> None:
    from sonara.services.settings import VaultSettings, get_group, put_group

    complete_setup(client)
    policy = _scheduled(db, {"mode": "daily", "time": "03:00", "timezone": "America/New_York"})
    summer = policies_schedule.next_fire(policies_schedule.effective_config(db, policy), policy,
                                         datetime(2026, 7, 1, tzinfo=UTC))  # fmt: skip
    winter = policies_schedule.next_fire(policies_schedule.effective_config(db, policy), policy,
                                         datetime(2026, 12, 1, tzinfo=UTC))  # fmt: skip
    assert summer == datetime(2026, 7, 1, 7, 0, tzinfo=UTC) and winter == datetime(
        2026, 12, 1, 8, 0, tzinfo=UTC
    )

    # without its own zone the policy follows the vault.timezone setting
    current = get_group(db, "vault", VaultSettings).model_dump(mode="json")
    put_group(db, "vault", {**current, "timezone": "Asia/Tokyo"})
    config.invalidate()
    db.commit()
    local = _scheduled(db, {"mode": "daily", "time": "03:00"}, name="Tokyo")
    assert policies_schedule.effective_config(db, local)["timezone"] == "Asia/Tokyo"
    first = policies_schedule.next_fire(policies_schedule.effective_config(db, local), local,
                                        datetime(2026, 7, 1, tzinfo=UTC))  # fmt: skip
    assert first == datetime(2026, 7, 1, 18, 0, tzinfo=UTC)

    # jitter: the same delay every time, within the spread
    spread = _scheduled(
        db, {"mode": "daily", "time": "03:00", "timezone": "UTC", "jitter_s": 1800}, name="Spread"
    )
    delay = policies_schedule.jitter(spread)
    assert 0 <= delay < 1800 and delay == policies_schedule.jitter(spread)
    fire = policies_schedule.next_fire(policies_schedule.effective_config(db, spread), spread,
                                       datetime(2026, 7, 1, tzinfo=UTC))  # fmt: skip
    assert fire == datetime(2026, 7, 1, 3, 0, tzinfo=UTC) + timedelta(seconds=delay)
    again = policies_schedule.next_fire(policies_schedule.effective_config(db, spread), spread, fire)
    assert again == fire + timedelta(days=1)
    put_group(db, "vault", current)
    config.invalidate()
    db.commit()


def test_catch_up_overlap_and_skips(client: TestClient, db: Session, vault_dir: Any) -> None:
    complete_setup(client)
    now = utcnow().replace(second=0, microsecond=0)
    on = _scheduled(db, {"mode": "hourly", "minute": 0, "timezone": "UTC", "catch_up": True}, name="Catch up")
    off = _scheduled(
        db, {"mode": "hourly", "minute": 0, "timezone": "UTC", "catch_up": False}, name="No catch up"
    )
    for policy in (on, off):
        row = _row(db, policy.id)
        assert row is not None
        # the server was down for hours: the runs at the next five full hours were missed whatever the minute now
        row.next_run_at = now.replace(minute=0) - timedelta(hours=5)
        db.commit()
    due = scheduling.claim_due(db, now=now)
    db.commit()
    assert [d.entity_id for d in due if d.task_name == policies_schedule.TASK] == [on.id]
    db.expire_all()
    caught, skipped = db.get(VaultPolicy, on.id), db.get(VaultPolicy, off.id)
    assert caught is not None and skipped is not None
    assert caught.state["missed"] == 5 and caught.state["last_catch_up_at"]
    assert skipped.state["skipped"] == 1 and skipped.state["last_skip_reason"] == "missed"
    row = _row(db, on.id)
    assert row is not None and row.next_run_at is not None and row.next_run_at > now

    # another backup of the policy is still active: the run is skipped as an overlap
    job, _ = jobs.create_or_get(db, "backup", job_key=f"backup:{on.id}", policy_id=on.id, enqueue=False)
    row.next_run_at = now - timedelta(minutes=1)
    db.commit()
    due = scheduling.claim_due(db, now=now)
    db.commit()
    assert not [d for d in due if d.entity_id == on.id]
    db.expire_all()
    caught = db.get(VaultPolicy, on.id)
    assert (
        caught is not None and caught.state["last_skip_reason"] == "overlap" and caught.state["skipped"] == 1
    )
    assert job.status == "queued"

    # a resync never pushes a due run away
    row = _row(db, on.id)
    assert row is not None
    row.next_run_at = now - timedelta(seconds=30)
    db.commit()
    policies_schedule.sync(db, caught)
    db.commit()
    assert _row(db, on.id).next_run_at == now - timedelta(seconds=30)  # type: ignore[union-attr]

    upcoming = policies_schedule.upcoming(db, runs=2)
    mine = next(i for i in upcoming if i["policy_id"] == on.id)
    assert len(mine["next_runs"]) == 2 and mine["missed"] == 5


def test_overdue_alert_and_event_once(client: TestClient, db: Session, vault_dir: Any,
                                      monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    sent = _captured(monkeypatch)
    policy = _scheduled(db, {"mode": "daily", "time": "03:00", "timezone": "UTC"}, name="Late")
    policy.created_at = utcnow() - timedelta(days=3)
    db.commit()
    policies_schedule.reset_overdue_throttle()
    assert policies_schedule.check_overdue(db, force=True) == 1
    db.commit()
    assert policies_schedule.check_overdue(db, force=True) == 1
    db.commit()
    overdue = [p for name, p in sent if name == "vault.backup_overdue"]
    assert (
        len(overdue) == 1
        and overdue[0]["policy_name"] == "Late"
        and overdue[0]["expected_every_minutes"] == 1440
    )
    alert = db.scalar(
        select(VaultAlert).where(VaultAlert.kind == "backup_overdue", VaultAlert.resolved_at.is_(None))
    )
    assert alert is not None and alert.subject_id == str(policy.id)
    schedule = admin.get(f"{API}/vault/schedule").json()["items"]
    assert next(i for i in schedule if i["policy_id"] == str(policy.id))["overdue"] is True

    db.add(VaultRecoveryPoint(kind="metadata", status="complete", policy_id=policy.id, categories=["database"],
                              completed_at=utcnow()))  # fmt: skip
    db.commit()
    assert policies_schedule.check_overdue(db, force=True) == 0
    db.commit()
    db.expire_all()
    assert db.get(VaultAlert, alert.id).resolved_at is not None  # type: ignore[union-attr]


# --- permissions ------------------------------------------------------------------------------------------------------


def test_permissions_api_keys_and_demo(client: TestClient, app: Any, db: Session, vault_dir: Any,
                                       monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "listener", "user")
    listener = _as(app, "listener")
    for method, path in (("get", "/vault/policies"), ("get", "/vault/destinations"), ("get", "/vault/profiles"),
                         ("get", "/vault/usage"), ("get", "/vault/schedule"), ("post", "/vault/retention/preview"),
                         ("get", "/vault/effective?target_kind=global"), ("get", "/vault/assignments")):  # fmt: skip
        r = getattr(listener, method)(f"{API}{path}", **({"json": {}} if method == "post" else {}))
        assert r.status_code == 403, (path, r.text)
    token = admin.post(f"{API}/me/api-keys", json={"name": "k", "scopes": ["library:read"]}).json()["token"]
    with TestClient(app, base_url="http://testserver") as raw:
        assert (
            raw.get(f"{API}/vault/policies", headers={"Authorization": f"Bearer {token}"}).status_code == 403
        )

    from sonara.core.config import get_settings

    monkeypatch.setattr(get_settings(), "demo_mode", True)
    with TestClient(app, base_url="https://testserver", client=("203.0.113.22", 4000)) as c:
        guest = ApiClient(c)
        assert guest.post(f"{API}/auth/demo").status_code == 201
        r = guest.get(f"{API}/vault/policies")
        assert r.status_code == 403 and r.json()["error"]["code"] == "demo_restricted"
