"""Phase 34 (spec §50.21.13): Sonara Flow for bandwidth and cost protection: the new triggers, conditions and
actions, against stand-ins for the routing, metering and enforcement services where they aren't on this server."""

from __future__ import annotations

import sys
import types
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.db.session import session_scope
from sonara.models import (
    Device,
    FlowExecution,
    LibraryRoot,
    MediaAssetLocation,
    StorageLocation,
    UserPreferences,
)
from sonara.services import hooks
from sonara.services.flow.entities import ENTITIES
from sonara.services.settings import StorageCacheSettings, get_group
from sonara.services.storage import automation, background
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import FLOW, build_library, dry_run, one_action
from tests.integration.flow_helpers import create, drain, graph, node, steps
from tests.storage_helpers import create_local_location, create_s3_location, create_s3_provider, make_bucket

pytestmark = pytest.mark.integration
EVENTS = ("storage.bandwidth_threshold_reached", "storage.request_threshold_reached",
          "storage.budget_threshold_reached", "storage.cache_hit_rate_low", "storage.billing_period_reset",
          "storage.abnormal_usage_detected", "storage.user_quota_exhausted", "storage.variant_generated")  # fmt: skip
ACTIONS = ("action.storage.generate_variant", "action.storage.set_streaming_quality", "action.storage.set_delivery",
           "action.storage.prefer_location", "action.storage.pause_background", "action.storage.resume_background",
           "action.storage.disable_prefetching", "action.storage.suspend_cloud_playback",
           "action.storage.resume_cloud_playback", "action.storage.user_bandwidth")  # fmt: skip
SEAMED = ("action.storage.generate_variant",)  # needs routing's variants


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fresh() -> None:
    background.invalidate()


@pytest.fixture
def lib(admin: ApiClient, db: Session, music_dir: Path) -> dict[str, Any]:
    made = build_library(admin, db, music_dir)
    root = db.get(LibraryRoot, uuid.UUID(made["root"]["id"]))
    assert root is not None
    made["location_id"] = str(root.storage_location_id)
    return made


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand-ins for routing's variants, enforcement's quota and metering (only in tests, as contracts.md says)."""
    calls: dict[str, Any] = {"request": [], "suspend": [], "resume": [], "allowance": []}
    variants = types.ModuleType("sonara.services.storage.variants")
    variants.profiles = lambda db: [SimpleNamespace(key="opus-128")]  # type: ignore[attr-defined]
    variants.request = lambda db, ids, key, *, origin: (
        calls["request"].append((list(ids), key, origin)) or len(ids)
    )  # type: ignore[attr-defined]
    variants.has_current = lambda db, track_id: True  # type: ignore[attr-defined]
    quota = types.ModuleType("sonara.services.storage.quota")
    quota.remaining = lambda db, *, user_id=None, location_id=None, period="month": {  # type: ignore[attr-defined]
        "remaining_bytes": 0 if user_id is not None else 5 * 1024**3
    }
    protection = types.ModuleType("sonara.services.storage.protection")
    protection.suspend_cloud_playback = lambda db, **kw: calls["suspend"].append(kw)  # type: ignore[attr-defined]
    protection.resume_cloud_playback = lambda db, **kw: calls["resume"].append(kw) or 1  # type: ignore[attr-defined]
    allowances = types.ModuleType("sonara.services.storage.allowances")
    allowances.set_user_allowance = lambda db, **kw: calls["allowance"].append(kw)  # type: ignore[attr-defined]
    metering = types.ModuleType("sonara.services.storage.metering")
    metering.remaining_budget = lambda db, **kw: 12.5  # type: ignore[attr-defined]
    metering.capabilities = lambda db, location: {
        "direct": {"enforcement": "estimated"},  # type: ignore[attr-defined]
        "proxied": {"enforcement": "strict"},
        "gateway": None,
    }
    for name, module in (("variants", variants), ("quota", quota), ("metering", metering),
                         ("protection", protection), ("allowances", allowances)):  # fmt: skip
        monkeypatch.setitem(sys.modules, f"sonara.services.storage.{name}", module)
    return calls


def _catalogue(admin: ApiClient) -> dict[str, Any]:
    r = admin.get(f"{FLOW}/nodes")
    assert r.status_code == 200, r.text
    return dict(r.json())


def test_catalogue_has_the_new_triggers_fields_and_actions(admin: ApiClient) -> None:
    catalogue = _catalogue(admin)
    nodes = {n["type"]: n for n in catalogue["nodes"]}
    for event in EVENTS:
        trigger = nodes[f"trigger.{event}"]
        assert trigger["group"] == "System" and trigger["description"], event
    produced = {p["path"] for p in nodes["trigger.storage.user_quota_exhausted"]["produces"]}
    assert {"user_id", "user.name", "limit_bytes", "actions"} <= produced
    for type_name in ACTIONS:
        spec = nodes[type_name]
        assert spec["permission"] == "storage.manage" and spec["scopes"] == ["system"], type_name
        assert spec["available"] is (type_name not in SEAMED), (type_name, spec["unavailable_reason"])
    assert "isn't available on this server" in nodes["action.storage.generate_variant"]["unavailable_reason"]
    assert [p["id"] for p in nodes["logic.storage.strict_enforcement"]["outputs"]] == ["strict", "estimated"]
    replicate = {f["key"]: f for f in nodes["action.storage.replicate"]["fields"]}
    assert {o["value"] for o in replicate["what"]["options"]} >= {"all", "source_location"}
    assert {"media", "variants", "lossless_only", "favorites_only", "conditions"} <= set(replicate)
    fields = {f["id"]: f for f in catalogue["fields"]}
    for field_id, kind in (("track.has_cloud_replica", "boolean"), ("track.has_optimized_variant", "boolean"),
                           ("system.remaining_bandwidth_bytes", "bytes"), ("system.remaining_budget", "number"),
                           ("system.remote_streams", "number"), ("user.within_allowance", "boolean"),
                           ("playback.connection", "enum"), ("playback.client_cached", "boolean")):  # fmt: skip
        assert fields[field_id]["type"] == kind, field_id
    with_services = {n["type"]: n for n in _catalogue(admin)["nodes"]}
    assert with_services["action.storage.replicate"]["available"]


def test_seamed_actions_and_fields_use_the_services(admin: ApiClient, db: Session, dispatched: list[Any],
                                                    lib: dict[str, Any], services: dict[str, Any]) -> None:  # fmt: skip
    nodes = {n["type"]: n for n in _catalogue(admin)["nodes"]}
    assert all(nodes[t]["available"] for t in SEAMED)
    alpha = lib["tracks"]["Alpha"]["id"]
    step = one_action(admin, dispatched, "action.storage.generate_variant", scope="system", track_id=alpha,
                      profile="opus-128")  # fmt: skip
    assert step["state"] == "completed" and step["output"] == {"queued": 1, "profile": "opus-128"}, step
    assert services["request"][0][1:] == ("opus-128", "flow")
    step = one_action(admin, dispatched, "action.storage.generate_variant", scope="system", track_id=alpha,
                      profile="flac-hd")  # fmt: skip
    assert step["error"]["code"] == "config_invalid"
    step = one_action(admin, dispatched, "action.storage.suspend_cloud_playback", scope="system", hours=2)
    assert step["state"] == "completed" and services["suspend"][0]["minutes"] == 120
    assert services["suspend"][0]["source"] == "flow" and step["output"]["until"]
    step = one_action(admin, dispatched, "action.storage.resume_cloud_playback", scope="system")
    assert step["state"] == "completed" and services["resume"]
    me = admin.get("/api/v1/auth/me").json()["user"]["id"]
    step = one_action(admin, dispatched, "action.storage.user_bandwidth", scope="system", user_id=me, period="week",
                      limit_gb=2)  # fmt: skip
    assert step["state"] == "completed" and services["allowance"][0]["limit_bytes"] == 2 * 1024**3
    assert services["allowance"][0]["period"] == "week"
    # fields
    track = ENTITIES["track"].loader(db, uuid.UUID(alpha), None)
    assert track is not None and track["has_optimized_variant"] is True
    assert automation.remaining_bytes(db) == 5 * 1024**3 and automation.remaining_budget(db) == 12.5
    assert automation.within_allowance(db, uuid.UUID(me)) is False
    # the check: metering's capabilities say direct links are estimated
    location = db.get(StorageLocation, uuid.UUID(lib["location_id"]))
    assert location is not None
    g = graph([node("start", "trigger.manual"), node("act", "logic.storage.strict_enforcement",
                                                     location_id=lib["location_id"])], [("start", "act")])  # fmt: skip
    from tests.integration.flow_helpers import run

    wf = create(admin, g, scope="system")
    by = steps(run(admin, wf["id"], dispatched))
    assert by["act"]["port"] == "strict" and by["act"]["output"]["delivery"] == "proxied"
    location.streaming_mode = "direct"
    db.commit()
    by = steps(run(admin, wf["id"], dispatched))
    assert by["act"]["port"] == "estimated"


def test_fields_without_allowances_or_a_budget(admin: ApiClient, db: Session, lib: dict[str, Any]) -> None:
    """With nothing set up: no allowance or budget to report, everyone within their (absent) allowance, and no
    stream from outside the home network."""
    alpha = lib["tracks"]["Alpha"]["id"]
    track = ENTITIES["track"].loader(db, uuid.UUID(alpha), None)
    assert track is not None and track["has_cloud_replica"] is False
    assert automation.remaining_bytes(db) is None and automation.remaining_budget(db) is None
    assert automation.within_allowance(db, uuid.uuid4()) is True
    assert background.remote_streams_active() == 0


def test_flow_cloud_actions_on_the_real_services(admin: ApiClient, db: Session, lib: dict[str, Any],
                                                 dispatched: list[Any]) -> None:  # fmt: skip
    """Suspend and resume cloud playback, and a person's allowance, through enforcement's own services."""
    from sonara.models import StorageProtectiveAction, TransferAllowance

    step = one_action(admin, dispatched, "action.storage.suspend_cloud_playback", scope="system", hours=1,
                      reason="test")  # fmt: skip
    assert step["state"] == "completed", step
    db.expire_all()
    rows = list(db.scalars(select(StorageProtectiveAction)))
    assert [(r.action, r.source, r.user_id) for r in rows] == [("suspend_cloud", "flow", None)]
    step = one_action(admin, dispatched, "action.storage.resume_cloud_playback", scope="system")
    assert step["state"] == "completed" and step["output"] == {"resumed": True}, step
    me = admin.get("/api/v1/auth/me").json()["user"]["id"]
    step = one_action(admin, dispatched, "action.storage.user_bandwidth", scope="system", user_id=me, period="day",
                      limit_gb=1)  # fmt: skip
    assert step["state"] == "completed", step
    db.expire_all()
    allowance = db.scalars(select(TransferAllowance)).one()
    assert (allowance.scope, str(allowance.scope_id), allowance.period) == ("user", me, "day")
    assert allowance.transfer_bytes == 1024**3
    step = one_action(admin, dispatched, "action.storage.user_bandwidth", scope="system", user_id=me, period="day",
                      limit_gb=0)  # fmt: skip
    assert step["state"] == "completed", step
    db.expire_all()
    assert db.scalars(select(TransferAllowance)).first() is None


def test_cloud_replica_field(admin: ApiClient, db: Session, lib: dict[str, Any], moto_s3: str) -> None:
    provider = create_s3_provider(admin, moto_s3)
    cloud = create_s3_location(admin, provider["id"], make_bucket(moto_s3))
    alpha = lib["tracks"]["Alpha"]
    track_row = ENTITIES["track"].loader(db, uuid.UUID(alpha["id"]), None)
    assert track_row is not None and track_row["has_cloud_replica"] is False
    from sonara.models import Track

    track = db.get(Track, uuid.UUID(alpha["id"]))
    assert track is not None
    db.add(MediaAssetLocation(asset_type="audio", asset_id=track.primary_audio_file_id,
                              location_id=uuid.UUID(cloud["id"]), object_key="Alpha.mp3", role="replica",
                              state="present", verify_ok=True))  # fmt: skip
    db.commit()
    track_row = ENTITIES["track"].loader(db, uuid.UUID(alpha["id"]), None)
    assert track_row is not None and track_row["has_cloud_replica"] is True


def test_remote_playback_switches_quality(admin: ApiClient, db: Session, dispatched: list[Any],
                                          lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """A "Remote Opus Streaming" workflow: playback from outside the home network sets the person's quality to
    standard (Opus), at home back to original. The connection comes from the playback event."""
    network = types.ModuleType("sonara.core.network")
    where = {"value": "remote"}
    network.client_network = lambda request: where["value"]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sonara.core.network", network)
    g = graph([
        node("t", "trigger.playback.started"),
        node("check", "logic.if", condition={"field": "playback.connection", "op": "eq", "value": "remote"}),
        node("remote", "action.storage.set_streaming_quality", user_id="{{trigger.user_id}}", quality="standard"),
        node("home", "action.storage.set_streaming_quality", user_id="{{trigger.user_id}}", quality="original"),
    ], [("t", "check"), ("check", "remote", "true"), ("check", "home", "false")])  # fmt: skip
    wf = create(admin, g, scope="system", name="Remote Opus Streaming")
    me = uuid.UUID(admin.get("/api/v1/auth/me").json()["user"]["id"])

    def play() -> None:
        from sonara.core.timeutil import utcnow

        r = admin.post("/api/v1/playback/events", json={"client_event_id": uuid.uuid4().hex,
                                                        "track_id": lib["tracks"]["Alpha"]["id"],
                                                        "started_at": utcnow().isoformat(), "played_ms": 0,
                                                        "cached": False})  # fmt: skip
        assert r.status_code == 200, r.text
        drain(dispatched)

    play()
    db.expire_all()
    prefs = db.get(UserPreferences, me)
    assert prefs is not None and prefs.streaming_quality == "standard"
    runs = list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(wf["id"]))))
    assert runs[0].trigger_data["network"] == "remote" and runs[0].trigger_data["client_cached"] is False
    where["value"] = "local"
    play()
    db.expire_all()
    prefs = db.get(UserPreferences, me)
    assert prefs is not None and prefs.streaming_quality == "original"
    # a device of theirs
    device = Device(user_id=me, name="Phone", device_type="mobile")
    db.add(device)
    db.commit()
    step = one_action(admin, dispatched, "action.storage.set_streaming_quality", scope="system", user_id=str(me),
                      device_id=str(device.id), quality="data_saver")  # fmt: skip
    assert step["state"] == "completed" and step["output"]["previous"] is None
    db.expire_all()
    assert db.get(Device, device.id).quality_override == "data_saver"  # type: ignore[union-attr]


def test_new_events_start_system_workflows(admin: ApiClient, db: Session, dispatched: list[Any]) -> None:
    g = graph([node("t", "trigger.storage.budget_threshold_reached",
                    filter={"field": "expr:trigger.percent", "op": "gte", "value": 90}),
               node("say", "transform.template", template="{{trigger.percent}} % of {{trigger.allowance}}")],
              [("t", "say")])  # fmt: skip
    wf = create(admin, g, scope="system")
    with session_scope() as s:
        hooks.emit(s, "storage.budget_threshold_reached", {"scope": "installation", "scope_id": None, "percent": 75,
                                                           "estimated_cost": 7.5, "allowance": 10, "currency": "EUR"})  # fmt: skip
        hooks.emit(s, "storage.budget_threshold_reached", {"scope": "installation", "scope_id": None, "percent": 90,
                                                           "estimated_cost": 9.0, "allowance": 10, "currency": "EUR"})  # fmt: skip
    drain(dispatched)
    runs = list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(wf["id"]))))
    assert len(runs) == 1 and runs[0].state == "completed"


def test_background_routing_and_prefetch_actions(admin: ApiClient, db: Session, dispatched: list[Any],
                                                 lib: dict[str, Any], music_base: Path) -> None:  # fmt: skip
    step = one_action(admin, dispatched, "action.storage.pause_background", scope="system", kinds=["replication"],
                      until="billing_period", reason="Budget")  # fmt: skip
    assert step["state"] == "completed" and step["output"]["kinds"] == ["replication"], step
    background.invalidate()
    reason = background.blocked_reason(db, "replication")
    assert reason is not None and "Budget" in reason and background.blocked_reason(db, "scanning") is None
    step = one_action(admin, dispatched, "action.storage.resume_background", scope="system")
    assert step["state"] == "completed" and step["output"] == {"resumed": 0}
    background.invalidate()
    assert background.blocked_reason(db, "replication") is None

    step = one_action(admin, dispatched, "action.storage.disable_prefetching", scope="system")
    assert step["state"] == "completed" and step["output"] == {"prefetch": False, "changed": True}
    assert get_group(db, "storage_cache", StorageCacheSettings).prefetch is False
    step = one_action(admin, dispatched, "action.storage.disable_prefetching", scope="system", enable=True)
    assert step["output"] == {"prefetch": True, "changed": True}

    step = one_action(admin, dispatched, "action.storage.set_delivery", scope="system",
                      location_id=lib["location_id"], mode="auto")  # fmt: skip
    assert step["state"] == "completed" and step["output"] == {"previous": "proxied", "mode": "auto"}, step
    db.expire_all()
    assert db.get(StorageLocation, uuid.UUID(lib["location_id"])).streaming_mode == "auto"  # type: ignore[union-attr]

    # switch storage provider: copies on a second location become the ones streamed first
    folder = music_base / f"second-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    second = create_local_location(admin, str(folder), name="Second")
    from tests.storage_helpers import test_and_enable

    test_and_enable(admin, second["id"])
    from sonara.models import Track

    tracks = [db.get(Track, uuid.UUID(lib["tracks"][t]["id"])) for t in ("Alpha", "Bravo")]
    for track in tracks:
        assert track is not None
        db.add(MediaAssetLocation(asset_type="audio", asset_id=track.primary_audio_file_id,
                                  location_id=uuid.UUID(second["id"]), object_key=f"{track.title}.mp3",
                                  role="replica", state="present"))  # fmt: skip
    db.commit()
    step = one_action(admin, dispatched, "action.storage.prefer_location", scope="system", what="track",
                      track_id=lib["tracks"]["Alpha"]["id"], location_id=second["id"])  # fmt: skip
    assert step["state"] == "completed" and step["output"] == {"changed": 1, "without_copy": 0}, step
    step = one_action(admin, dispatched, "action.storage.prefer_location", scope="system", what="track",
                      track_id=lib["tracks"]["Charlie"]["id"], location_id=second["id"])  # fmt: skip
    assert step["output"] == {"changed": 0, "without_copy": 1}, step
    step = one_action(admin, dispatched, "action.storage.prefer_location", scope="system", what="all",
                      location_id=second["id"])  # fmt: skip
    assert step["output"]["changed"] == 1  # Bravo; Alpha already preferred
    db.expire_all()
    assert all(r.preferred_for_streaming for r in db.scalars(select(MediaAssetLocation)))
    step = one_action(admin, dispatched, "action.storage.prefer_location", scope="system", what="all",
                      location_id=second["id"], stop=True)  # fmt: skip
    assert step["output"]["changed"] == 2


def test_replicate_entire_library_with_filters(admin: ApiClient, dispatched: list[Any], lib: dict[str, Any],
                                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    calls: list[dict[str, Any]] = []

    def fake_jobs(name: str) -> Any:
        def create_job(db: Session, **kwargs: Any) -> Any:
            calls.append(kwargs)
            return SimpleNamespace(id=uuid.uuid4(), name=kwargs["name"], state="estimating")

        return SimpleNamespace(create=create_job)

    monkeypatch.setattr(automation, "jobs_module", fake_jobs)
    step = one_action(admin, dispatched, "action.storage.replicate", scope="system", what="all",
                      location_id=lib["location_id"], media="both", variants=True, lossless_only=True,
                      conditions='{"field": "play_count", "op": "gt", "value": 3}')  # fmt: skip
    assert step["state"] == "completed", step
    assert calls[-1]["selection"] == {
        "kind": "all", "ids": [], "media": ["audio", "video"], "variants": True,
        "filters": {"all": [{"field": "lossless", "op": "eq", "value": True},
                            {"field": "play_count", "op": "gt", "value": 3}]}}  # fmt: skip
    step = one_action(admin, dispatched, "action.storage.copy", scope="system", what="source_location",
                      source_location_id=lib["location_id"], location_id=lib["location_id"], favorites_only=True)  # fmt: skip
    assert calls[-1]["selection"] == {"kind": "locations", "ids": [lib["location_id"]],
                                      "filters": {"field": "favorite", "op": "eq", "value": True}}  # fmt: skip
    bad = graph([node("start", "trigger.manual"), node("act", "action.storage.replicate", what="all",
                                                       location_id=lib["location_id"], conditions="{nope")],
                [("start", "act")])  # fmt: skip
    wf = admin.post(f"{FLOW}/workflows", json={"name": "Bad", "scope": "system", "graph": bad}).json()
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422


def test_test_runs_simulate_the_new_actions(admin: ApiClient, db: Session, dispatched: list[Any],
                                            lib: dict[str, Any]) -> None:  # fmt: skip
    me = admin.get("/api/v1/auth/me").json()["user"]["id"]
    configs = {
        "action.storage.set_streaming_quality": {"user_id": me, "quality": "standard"},
        "action.storage.set_delivery": {"location_id": lib["location_id"], "mode": "direct"},
        "action.storage.pause_background": {"until": "hours", "hours": 3},
        "action.storage.disable_prefetching": {},
        "action.storage.replicate": {"what": "all", "location_id": lib["location_id"]},
    }
    for type_name, config in configs.items():
        step = dry_run(admin, dispatched, type_name, scope="system", **config)
        assert step["state"] == "completed" and step["output"]["simulated"] is True, (type_name, step)
    db.expire_all()
    assert db.get(StorageLocation, uuid.UUID(lib["location_id"])).streaming_mode == "proxied"  # type: ignore[union-attr]
    assert background.state(db).paused == {}
