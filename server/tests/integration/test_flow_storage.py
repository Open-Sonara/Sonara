"""Sonara Flow and Sonara Storage: the storage triggers, conditions, check and actions (catalogue, test runs, real
runs against the cache stub and the jobs seam, reports, exports), and a trigger fired by a health transition."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import FlowExecution, LibraryRoot, StorageLocation, StorageMigrationJob
from sonara.services.modules import client as module_client
from sonara.services.storage import automation, costs, health
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import FLOW, build_library, dry_run, make_user, one_action
from tests.integration.flow_helpers import create, drain, graph, node
from tests.module_storage import (
    MODULE_ID,
    FakeStorageModule,
    module_location,
)

pytestmark = pytest.mark.integration
ACTIONS = ("action.storage.move", "action.storage.copy", "action.storage.replicate", "action.storage.cache",
           "action.storage.pin", "action.storage.evict", "action.storage.verify", "action.storage.restore",
           "action.storage.report")  # fmt: skip
EVENTS = ("storage.quota_exceeded", "storage.provider_unavailable", "storage.provider_recovered",
          "storage.cache_threshold_reached", "storage.replication_completed", "storage.migration_completed",
          "storage.integrity_failed")  # fmt: skip


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def lib(admin: ApiClient, db: Session, music_dir: Path) -> dict[str, Any]:
    made = build_library(admin, db, music_dir)
    root = db.get(LibraryRoot, uuid.UUID(made["root"]["id"]))
    assert root is not None
    made["location_id"] = str(root.storage_location_id)
    return made


def _catalogue(admin: ApiClient) -> dict[str, Any]:
    r = admin.get(f"{FLOW}/nodes")
    assert r.status_code == 200, r.text
    return dict(r.json())


def test_catalogue_has_the_storage_nodes_and_fields(admin: ApiClient, client: TestClient) -> None:
    catalogue = _catalogue(admin)
    nodes = {n["type"]: n for n in catalogue["nodes"]}
    for type_name in ACTIONS:
        spec = nodes[type_name]
        assert (
            spec["permission"] == "storage.manage"
            and spec["scopes"] == ["system"]
            and spec["group"] == "Storage"
        )
        assert spec["dry_run"] == "simulated" and spec["available"], spec
    assert (
        nodes["action.storage.move"]["destructive"]
        and "storage.migration_completed" in nodes["action.storage.move"]["emits"]
    )
    location_fields = [f for f in nodes["action.storage.copy"]["fields"] if f["type"] == "storage_location"]
    assert [f["key"] for f in location_fields] == [
        "source_location_id",
        "location_id",
    ]  # Phase 34: everything on a location
    assert nodes["action.storage.pause_acquisitions"]["group"] == "Storage"
    check = nodes["logic.storage.free_space"]
    assert [p["id"] for p in check["outputs"]] == ["yes", "no", "unknown"] and check["dry_run"] == "safe"
    for event in EVENTS:
        trigger = nodes[f"trigger.{event}"]
        assert trigger["group"] == "System" and trigger["description"]
    produced = {p["path"]: p for p in nodes["trigger.storage.provider_unavailable"]["produces"]}
    assert produced["location.name"]["label"] == "Location name" and produced["since"]["type"] == "date"
    integrity = {p["path"] for p in nodes["trigger.storage.integrity_failed"]["produces"]}
    assert {"track_id", "track.title", "location.id"} <= integrity
    fields = {f["id"]: f for f in catalogue["fields"]}
    assert fields["track.storage_locations"]["entity"] == "storage_location"
    assert (
        fields["track.storage_locations"]["type"] == "list"
        and "contains" in fields["track.storage_locations"]["operators"]
    )
    assert (
        fields["track.cached"]["type"] == "boolean"
        and fields["track.has_verified_replica"]["type"] == "boolean"
    )
    assert fields["system.storage_free_bytes"]["type"] == "bytes"
    assert "not_in_last" in fields["listening.last_played"]["operators"]  # "not played within a period"
    # people without storage.manage can't use them
    user, _ = make_user(admin, client, "listener", ["admin"])
    assert all(n["available"] for n in _catalogue(user)["nodes"] if n["type"] in ACTIONS)
    plain, _ = make_user(admin, client, "plain")
    unavailable = {n["type"] for n in _catalogue(plain)["nodes"] if not n["available"]}
    assert set(ACTIONS) <= unavailable


def test_storage_actions_need_system_workflows(admin: ApiClient) -> None:
    g = graph([node("start", "trigger.manual"), node("act", "action.storage.report")], [("start", "act")])
    wf = admin.post(f"{FLOW}/workflows", json={"name": "W", "scope": "personal", "graph": g}).json()
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422


def test_test_runs_simulate_every_action(admin: ApiClient, db: Session, dispatched: list[Any],
                                         lib: dict[str, Any]) -> None:  # fmt: skip
    alpha = lib["tracks"]["Alpha"]["id"]
    location = lib["location_id"]
    configs: dict[str, dict[str, Any]] = {
        "action.storage.move": {
            "what": "track",
            "track_id": alpha,
            "location_id": location,
            "delete_source": True,
        },
        "action.storage.copy": {
            "what": "album",
            "album_id": lib["albums"]["First"]["id"],
            "location_id": location,
        },
        "action.storage.replicate": {
            "what": "track",
            "track_id": alpha,
            "location_id": location,
            "role": "backup",
        },
        "action.storage.cache": {"track_id": alpha, "pin": True},
        "action.storage.pin": {"track_id": alpha},
        "action.storage.evict": {"free_gb": 2},
        "action.storage.verify": {"what": "location", "location_id": location, "sample_size": 10},
        "action.storage.restore": {"track_id": alpha, "days": 3},
        "action.storage.report": {"days": 7},
    }
    reports_before = len(list(costs.reports_dir().glob("*.json"))) if costs.reports_dir().is_dir() else 0
    sentences = {}
    for type_name, config in configs.items():
        step = dry_run(admin, dispatched, type_name, scope="system", **config)
        assert step["state"] == "completed" and step["output"]["simulated"] is True, (type_name, step)
        sentences[type_name] = step["output"]["would"]
    assert sentences["action.storage.move"] == "Move “Alpha” to “Music”, then delete the old copies"
    assert sentences["action.storage.copy"] == "Copy the album “First” to “Music” (role secondary)"
    assert sentences["action.storage.replicate"] == "Replicate “Alpha” to “Music” (role backup)"
    assert sentences["action.storage.cache"] == "Cache “Alpha” locally and pin them"
    assert sentences["action.storage.evict"] == "Evict eligible cached files until 2 GB are free"
    assert sentences["action.storage.verify"] == "Verify the files on “Music”"
    assert sentences["action.storage.restore"] == "Restore “Alpha” for 3 days"
    assert "storage report of the last 7 days" in sentences["action.storage.report"]
    # nothing happened
    assert db.scalar(select(func.count()).select_from(StorageMigrationJob)) == 0
    after = len(list(costs.reports_dir().glob("*.json"))) if costs.reports_dir().is_dir() else 0
    assert after == reports_before


def test_cache_actions_follow_the_cache_setting(
    admin: ApiClient, dispatched: list[Any], lib: dict[str, Any]
) -> None:
    alpha = lib["tracks"]["Alpha"]["id"]
    actions = (("action.storage.cache", {"track_id": alpha}), ("action.storage.pin", {"track_id": alpha}),
               ("action.storage.evict", {}))  # fmt: skip
    for type_name, config in actions:  # the cache is on by default; a local track has nothing to cache
        step = one_action(admin, dispatched, type_name, scope="system", **config)
        assert step["state"] == "completed", (type_name, step)
    current = admin.get("/api/v1/settings/storage_cache").json()
    assert admin.put("/api/v1/settings/storage_cache", json={**current, "enabled": False}).status_code == 200
    for type_name, config in actions:
        step = one_action(admin, dispatched, type_name, scope="system", **config)
        assert step["state"] == "failed" and step["error"]["code"] == "cache_disabled", (type_name, step)


def test_jobs_actions_create_real_jobs_that_keep_their_origin(
    admin: ApiClient, db: Session, dispatched: list[Any], lib: dict[str, Any], music_base: Path
) -> None:
    from sonara.models import FlowEvent
    from sonara.services.storage.jobs import migration
    from tests.storage_helpers import create_local_location, test_and_enable

    target = Path(tempfile.mkdtemp(dir=music_base))
    try:
        location = create_local_location(admin, str(target), name="Second disk")
        test_and_enable(admin, location["id"])
        alpha = lib["tracks"]["Alpha"]["id"]
        step = one_action(admin, dispatched, "action.storage.move", scope="system", track_id=alpha,
                          location_id=location["id"])  # fmt: skip
        assert step["state"] == "completed", step
        db.expire_all()
        job = db.get(StorageMigrationJob, uuid.UUID(step["output"]["job_id"]))
        assert job is not None and job.trigger == "flow"
        assert job.origin is not None and job.origin["execution_id"] == step["execution"]["id"]
        # a workflow that reacts to finished migrations: the event it gets carries the moving workflow's chain
        create(admin, graph([node("t", "trigger.storage.migration_completed"), node("s", "logic.stop")], [("t", "s")]),
               scope="system", name="After moves")  # fmt: skip
        assert migration.estimate(job.id) == "running"  # jobs made by a workflow start once estimated
        migration.run(job.id)
        db.expire_all()
        assert db.get(StorageMigrationJob, job.id).state == "completed"  # type: ignore[union-attr]
        event = db.scalar(select(FlowEvent).where(FlowEvent.event_type == "storage.migration_completed"))
        assert event is not None and str(event.origin_execution_id) == step["execution"]["id"]
        assert (
            str(event.correlation_id) == job.origin["correlation_id"]
        )  # in the chain of the moving workflow
        for type_name in ("action.storage.verify", "action.storage.restore"):
            step = one_action(admin, dispatched, type_name, scope="system", track_id=alpha)
            assert step["state"] == "completed", (type_name, step)
        assert step["output"]["requested"] == 0  # nothing of it is in archive storage
    finally:
        shutil.rmtree(target, ignore_errors=True)
    # bad input fails before anything else
    step = one_action(admin, dispatched, "action.storage.move", scope="system", track_id=alpha,
                      location_id=str(uuid.uuid4()))  # fmt: skip
    assert step["error"]["code"] == "not_found"


def test_move_and_replicate_call_the_jobs_service(admin: ApiClient, db: Session, dispatched: list[Any],
                                                  lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_jobs(name: str) -> Any:
        def create(db: Session, **kwargs: Any) -> Any:
            kwargs["destination"] = str(kwargs["destination"].id)  # the row lives in the step's session
            calls.append((name, kwargs))
            return SimpleNamespace(id=uuid.uuid4(), name=kwargs["name"], state="estimating")

        return SimpleNamespace(create=create)

    monkeypatch.setattr(automation, "jobs_module", fake_jobs)
    alpha = lib["tracks"]["Alpha"]["id"]
    step = one_action(admin, dispatched, "action.storage.move", scope="system", track_id=alpha,
                      location_id=lib["location_id"], delete_source=True)  # fmt: skip
    assert step["state"] == "completed" and step["output"]["state"] == "estimating", step
    name, kwargs = calls[-1]
    assert name == "migration" and kwargs["selection"] == {"kind": "tracks", "ids": [alpha]}
    assert kwargs["destination"] == lib["location_id"] and kwargs["delete_source"] is True
    assert kwargs["trigger"] == "flow" and kwargs["origin"]["execution_id"] == step["execution"]["id"]
    step = one_action(admin, dispatched, "action.storage.replicate", scope="system", what="artist",
                      artist_id=_artist(admin, "Band B"), location_id=lib["location_id"], role="backup")  # fmt: skip
    assert step["state"] == "completed", step
    name, kwargs = calls[-1]
    assert name == "replication" and kwargs["role"] == "backup" and kwargs["selection"]["kind"] == "artists"


def _artist(admin: ApiClient, name: str) -> str:
    items = admin.get("/api/v1/artists", params={"limit": 50}).json()["items"]
    return str(next(a["id"] for a in items if a["name"] == name))


def test_report_action_writes_files(admin: ApiClient, dispatched: list[Any], lib: dict[str, Any]) -> None:
    step = one_action(admin, dispatched, "action.storage.report", scope="system", notify="admins")
    assert step["state"] == "completed", step
    out = step["output"]
    assert out["url"].endswith(out["report_id"]) and out["sent"] >= 1
    assert (costs.reports_dir() / f"{out['report_id']}.json").is_file()
    assert (costs.reports_dir() / f"{out['report_id']}.csv").is_file()
    assert admin.get(out["url"]).json()["estimated"] is True
    # what later steps can decide by; nothing is known without prices, and that is no 0
    assert {k: out[k] for k in ("cost", "projected", "currency", "over_budget")} == dict.fromkeys(
        ("cost", "projected", "currency", "over_budget"))  # fmt: skip


def test_a_workflow_decides_by_the_projected_cost(
    admin: ApiClient, db: Session, dispatched: list[Any], lib: dict[str, Any]
) -> None:
    """Ten gigabytes at 3 EUR a gigabyte and month, against an allowance of 20 and then of 60."""
    from sonara.core.timeutil import utcnow
    from sonara.models import StorageUsageRecord

    location = db.get(StorageLocation, uuid.UUID(lib["location_id"]))
    assert location is not None
    location.pricing = {"currency": "EUR", "per_gb_month": 3}
    db.add(
        StorageUsageRecord(
            location_id=location.id, day=utcnow().date().replace(day=1), stored_bytes=10 * costs.GB
        )
    )
    db.commit()
    over = {"field": "expr:nodes.report.over_budget", "op": "eq", "value": True}
    g = graph([node("start", "trigger.manual"), node("report", "action.storage.report"), node("if", "logic.if", condition=over),
               node("say", "transform.template", template="{{nodes.report.projected}} {{nodes.report.currency}}")],
              [("start", "report"), ("report", "if"), ("if", "say", "true")])  # fmt: skip
    wf = create(admin, g, scope="system")
    for allowance, expected in ((20, True), (60, False)):
        r = admin.put(
            "/api/v1/settings/storage_budget", json={"currency": "EUR", "monthly_allowance": allowance}
        )
        assert r.status_code == 200, r.text
        r = admin.post(f"{FLOW}/workflows/{wf['id']}/run", json={})
        assert r.status_code == 200, r.text
        drain(dispatched)
        done = {s["node_id"]: s for s in admin.get(f"{FLOW}/executions/{r.json()['id']}").json()["steps"]}
        out = done["report"]["output"]
        assert out["projected"] == pytest.approx(30, rel=0.01) and out["budget"] == allowance, out
        assert out["over_budget"] is expected and done["if"]["output"]["result"] is expected
        assert done["say"]["state"] == ("completed" if expected else "skipped")


def test_suggestions_say_what_could_go_and_change_nothing(
    admin: ApiClient, db: Session, dispatched: list[Any], lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two outdated variants of 3 MB each on the server's disk; nothing else is found, until a disk is nearly full."""
    from sonara.models import AudioFile, AudioVariant
    from sonara.services.quality import optimize

    full: dict[str, Any] = {"count": 0, "bytes": 0, "savings_bytes": None}
    monkeypatch.setattr(optimize, "_nearly_full", lambda _db: dict(full))  # not this computer's disk
    step = one_action(admin, dispatched, "action.storage.suggestions", scope="system")
    assert step["state"] == "completed", step
    assert step["output"] == {
        "count": 0,
        "savings_bytes": 0,
        "items": [],
        "summary": "",
        "url": "/quality/storage",
    }
    for number, audio_id in enumerate(db.scalars(select(AudioFile.id).order_by(AudioFile.id).limit(2))):
        db.add(AudioVariant(audio_file_id=audio_id, profile_key="gone", codec="opus", bitrate_kbps=96, channels=2,
                            encoding_key=f"old-{number}", state="outdated", local_path=f"{number}.opus",
                            size_bytes=3 * 1024**2))  # fmt: skip
    db.commit()
    for output in (one_action(admin, dispatched, "action.storage.suggestions", scope="system")["output"],
                   dry_run(admin, dispatched, "action.storage.suggestions", scope="system")["output"]):  # fmt: skip
        assert (output["count"], output["savings_bytes"]) == (1, 6 * 1024**2)
        assert output["summary"] == "Obsolete streaming variants: 2 (would free about 6.0 MB)"
        assert output["items"][0]["kind"] == "obsolete_variants"
    full |= {"count": 1, "bytes": 5 * 1024**3}
    output = one_action(admin, dispatched, "action.storage.suggestions", scope="system")["output"]
    assert (output["count"], output["savings_bytes"]) == (2, 6 * 1024**2)
    assert output["summary"].endswith("\nStorage that is nearly full: 1 (5.0 GB free)")
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(AudioVariant)) == 2


def test_storage_conditions_and_the_space_check(
    admin: ApiClient, dispatched: list[Any], lib: dict[str, Any]
) -> None:
    alpha = lib["tracks"]["Alpha"]["id"]
    condition = {"all": [{"field": "track.storage_locations", "op": "contains", "value": lib["location_id"]},
                         {"field": "track.cached", "op": "eq", "value": False},
                         {"field": "track.has_verified_replica", "op": "eq", "value": False},
                         {"field": "system.storage_free_bytes", "op": "gt", "value": 0}]}  # fmt: skip
    g = graph([node("start", "trigger.manual", entity="track"), node("if", "logic.if", condition=condition),
               node("space", "logic.storage.free_space", location_id=lib["location_id"], min_free_gb=0),
               node("huge", "logic.storage.free_space", location_id=lib["location_id"], min_free_gb=10**6)],
              [("start", "if"), ("if", "space", "true"), ("space", "huge", "yes")])  # fmt: skip
    wf = create(admin, g, scope="system")
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/run", json={"entity_type": "track", "entity_id": alpha})
    assert r.status_code == 200, r.text
    drain(dispatched)
    ex = admin.get(f"{FLOW}/executions/{r.json()['id']}").json()
    steps = {s["node_id"]: s for s in ex["steps"]}
    assert steps["if"]["output"]["result"] is True, steps["if"]
    assert steps["space"]["port"] == "yes" and steps["space"]["output"]["free_bytes"] > 0
    assert steps["huge"]["port"] == "no" and steps["huge"]["output"]["has_space"] is False


def test_export_removes_storage_locations(admin: ApiClient, lib: dict[str, Any]) -> None:
    g = graph([node("start", "trigger.manual"),
               node("move", "action.storage.copy", what="track", track_id="{{trigger.track.id}}",
                    location_id=lib["location_id"])], [("start", "move")])  # fmt: skip
    wf = create(admin, g, scope="system")
    exported = admin.get(f"{FLOW}/workflows/{wf['id']}/export").json()
    move = next(n for n in exported["graph"]["nodes"] if n["id"] == "move")
    assert (
        move["config"]["location_id"] is None
        and {"node_id": "move", "field": "location_id"} in exported["needs_setup"]
    )
    assert lib["location_id"] not in str(exported)


def test_trigger_fires_on_a_provider_becoming_unavailable(admin: ApiClient, db: Session, dispatched: list[Any],
                                                          storage_module: FakeStorageModule) -> None:  # fmt: skip
    made = module_location(admin, prefix="")
    g = graph([node("t", "trigger.storage.provider_unavailable"),
               node("say", "transform.template", template="{{trigger.location.name}}: {{trigger.error}}")],
              [("t", "say")])  # fmt: skip
    wf = create(admin, g, scope="system")
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    module_client._pause(MODULE_ID)
    assert health.probe_location(db, location) is False  # the core health transition emits the event
    db.commit()
    drain(dispatched)
    db.expire_all()
    runs = list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(wf["id"]))))
    assert len(runs) == 1 and runs[0].state == "completed", runs
    data = runs[0].trigger_data
    assert data["location"]["name"] == "Module location" and data["location"]["kind"] == "module"
    assert "paused" in data["error"]
