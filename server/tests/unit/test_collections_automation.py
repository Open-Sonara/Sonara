"""Sonara Collections automation and cloud (Phase 35, B4), without a database: the Flow catalogue of collection
actions, fields, entities and pickers; the Flow origin kept on download jobs; Sonara Storage's ``collections``
selection kind and the Collections routing rule fields."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.collections import flow as collections_flow
from sonara.services.flow import fields, portable
from sonara.services.flow.context import Origin, current_origin
from sonara.services.flow.entities import ENTITIES, KEYS
from sonara.services.flow.nodes import ENTITY_FIELDS, all_nodes, get
from sonara.services.flow.nodes.triggers import ENTITY_PRODUCES
from sonara.services.storage import automation, routing
from sonara.services.storage.jobs import selection

ACTIONS = {
    "action.collection.create", "action.collection.update", "action.collection.pause", "action.collection.resume",
    "action.collection.add_requirement", "action.collection.remove_requirement",
    "action.collection.ignore_requirement", "action.collection.restore_requirement", "action.collection.scan",
    "action.collection.refresh_artist", "action.collection.refresh_release", "action.collection.monitor_artist",
    "action.collection.unmonitor_artist", "action.collection.monitor_release", "action.collection.set_profile",
    "action.collection.find_missing", "action.collection.recordings", "action.collection.find_missing_originals",
    "action.collection.find_missing_videos", "action.collection.acquire", "action.collection.wishlist",
    "action.collection.preview", "action.collection.complete", "action.collection.replicate",
    "action.collection.prefer_location", "action.collection.generate_variants", "action.collection.report",
}  # fmt: skip


def test_every_spec_action_has_a_node_in_the_collections_group() -> None:
    nodes = {n.type: n for n in all_nodes() if n.type.startswith("action.collection.")}
    assert set(nodes) == ACTIONS
    for node in nodes.values():
        assert node.group == "Collections" and node.category == "action" and node.description, node.type
        assert node.permission in ("collections.use", "storage.manage", "library.stream"), node.type
        assert node.dry_run in ("simulated", "safe"), node.type
    # read-only lists really run in test runs; everything that changes something is simulated
    assert {t for t, n in nodes.items() if n.dry_run == "safe"} == {
        "action.collection.recordings", "action.collection.find_missing_originals",
        "action.collection.find_missing_videos", "action.collection.report"}  # fmt: skip
    # acquisition counts against the workflow's daily acquisitions and declares the download events (loop warnings)
    for type_name in ("action.collection.acquire", "action.collection.complete"):
        assert nodes[type_name].quota == "acquisition"
        assert {"download.completed", "track.imported", "collection.requirement_satisfied"} <= set(
            nodes[type_name].emits
        )
    assert nodes["action.collection.replicate"].permission == "storage.manage"
    assert "storage.replication_completed" in nodes["action.collection.replicate"].emits
    for type_name in ("action.collection.prefer_location", "action.collection.generate_variants"):
        assert nodes[type_name].scopes == ("system",) and nodes[type_name].permission == "storage.manage"
    # long work can wait for its job
    for type_name in ("action.collection.scan", "action.collection.preview", "action.collection.complete",
                      "action.collection.replicate", "action.collection.refresh_artist",
                      "action.collection.refresh_release"):  # fmt: skip
        keys = {f.key for f in nodes[type_name].fields}
        assert {"wait", "wait_timeout"} <= keys, type_name
    # collection and profile pickers (exports strip them: this server's ids)
    create = {f.key: f for f in nodes["action.collection.create"].fields}
    assert create["profile_id"].type == "collection_profile"
    assert create["monitoring"].default == "disabled" and create["acquisition_mode"].default == "disabled"
    assert {f.type for f in nodes["action.collection.scan"].fields} >= {"collection"}
    assert {"collection", "collection_profile"} <= ENTITY_FIELDS
    assert {"collection", "collection_profile"} <= portable.STORED_FIELDS


def test_person_actions_need_for_whom_in_system_workflows() -> None:
    create = get("action.collection.create")
    assert create is not None
    assert create.check({"name": "x"}, "system") == [
        ("as_user", "System workflows choose the person this acts for.")
    ]
    assert create.check({"name": "x", "as_user": str(uuid.uuid4())}, "system") == []
    assert create.check({"name": "x", "as_user": str(uuid.uuid4())}, "personal")
    assert create.check({"definition": "{not json"}, "personal") == [
        ("definition", "The definition isn't valid JSON.")
    ]
    # the system may replicate, list and report without a person
    for type_name in (
        "action.collection.replicate",
        "action.collection.find_missing",
        "action.collection.report",
    ):
        node = get(type_name)
        assert node is not None and node.check({}, "system") == [], type_name


def test_fields_cover_the_spec_conditions() -> None:
    by_id = {f["id"]: f for f in fields.catalogue()}
    spec = {
        "collection.completion", "collection.complete", "collection.monitored", "artist.monitored", "album.monitored",
        "requirement.missing", "track.original_exists", "track.version_types", "requirement.allowed_versions",
        "collection.preferred_edition_available", "collection.missing", "requirement.match_confidence",
        "collection.acquisition_allowed", "system.remaining_bandwidth_bytes", "system.remaining_budget",
        "system.replication_allowed", "track.has_verified_replica", "track.has_cloud_replica",
        "requirement.quality_ok", "collection.profile_id", "track.collection_ids", "album.complete",
    }  # fmt: skip
    assert spec <= set(by_id)
    assert (
        by_id["collection.completion"]["type"] == "number"
        and by_id["collection.completion"]["subject"] == "collection"
    )
    assert by_id["collection.profile_id"]["entity"] == "collection_profile"
    assert (
        by_id["track.collection_ids"]["entity"] == "collection"
        and by_id["track.collection_ids"]["type"] == "list"
    )
    assert by_id["requirement.allowed_versions"]["entity"] == "version_type"
    assert {o["value"] for o in by_id["collection.kind"]["options"]} == set(collections_flow.KIND_LABELS)
    assert by_id["collection.acquisition_mode"]["options"][0] == {"value": "disabled", "label": "Off"}
    assert by_id["collection.complete"]["group"] == "Collections"


def test_entities_and_trigger_autocomplete() -> None:
    assert {"collection", "requirement", "missing_recording"} <= set(ENTITIES)
    assert (KEYS["collection_id"], KEYS["requirement_id"], KEYS["missing_recording_id"]) == (
        "collection", "requirement", "missing_recording")  # fmt: skip
    completed = {p.path for p in get("trigger.collection.completed").produces}  # type: ignore[union-attr]
    assert {"collection_id", "collection.name", "collection.completion", "collection.missing"} <= completed
    satisfied = {p.path for p in get("trigger.collection.requirement_satisfied").produces}  # type: ignore[union-attr]
    assert {"requirement.title", "missing_recording.status", "track.title"} <= satisfied
    replicated = {p.path for p in get("trigger.storage.replication_completed").produces}  # type: ignore[union-attr]
    assert {"collection_id", "collection.replication"} <= replicated
    assert ("monitored", "boolean", "monitored") in ENTITY_PRODUCES["artist"]
    assert ("complete_source", "text", "how completeness was counted") in ENTITY_PRODUCES["album"]


def test_download_jobs_keep_the_running_steps_origin() -> None:
    job = SimpleNamespace(origin={"kind": "collection", "collection_id": "c1"})
    collections_flow.stamp_origin(job)  # type: ignore[arg-type]
    assert job.origin == {"kind": "collection", "collection_id": "c1"}  # no step: unchanged
    origin = Origin(execution_id=uuid.uuid4(), workflow_id=uuid.uuid4(), correlation_id=uuid.uuid4(), depth=2,
                    ancestry=(uuid.uuid4(),), test=False)  # fmt: skip
    token = current_origin.set(origin)
    try:
        collections_flow.stamp_origin(job)  # type: ignore[arg-type]
    finally:
        current_origin.reset(token)
    assert job.origin["collection_id"] == "c1" and job.origin["workflow_id"] == str(origin.workflow_id)
    assert job.origin["depth"] == 2 and job.origin["ancestry"] == [str(origin.ancestry[0])]
    # re-queued later by a person: the workflow's origin goes, the rest stays
    collections_flow.stamp_origin(job)  # type: ignore[arg-type]
    assert job.origin == {"kind": "collection", "collection_id": "c1"}
    bare = SimpleNamespace(origin=None)
    collections_flow.stamp_origin(bare)  # type: ignore[arg-type]
    assert bare.origin is None


def test_collections_selection_kind() -> None:
    cid = str(uuid.uuid4())
    assert "collections" in selection.KINDS and "collections" in automation.SELECTION_KINDS
    normalized = selection.normalize({"kind": "collections", "ids": [cid, cid], "media": ["audio", "video"]})
    assert normalized["kind"] == "collections" and normalized["ids"] == [cid]
    assert normalized["media"] == ["audio", "video"]
    with pytest.raises(ValidationFailed):
        selection.normalize({"kind": "collections", "ids": []})
    sql = str(selection.audio_query(normalized))
    assert "collection_requirements" in sql and "satisfied_track_id" in sql


def test_routing_rule_fields_for_collections() -> None:
    assert {"collection", "album_complete", "monitored_artist"} <= set(routing.FIELDS)
    assert routing.validate_conditions({"field": "collection", "op": "eq", "value": str(uuid.uuid4())}) == []
    assert routing.validate_conditions({"field": "collection", "op": "in", "value": ["a", "b"]}) == []
    assert routing.validate_conditions({"all": [{"field": "album_complete", "op": "eq", "value": True},
                                                {"field": "monitored_artist", "op": "ne", "value": False}]}) == []  # fmt: skip
    assert routing.validate_conditions({"field": "album_complete", "op": "eq", "value": "yes"})
    evaluator = routing.Evaluator(db=None)  # type: ignore[arg-type]
    member = routing.RouteContext(content_type="audio", collections=["c1", "c2"], album_complete=True,
                                  monitored_artist=False)  # fmt: skip
    outsider = routing.RouteContext(content_type="audio")
    assert evaluator.matches({"field": "collection", "op": "eq", "value": "c2"}, member)
    assert not evaluator.matches({"field": "collection", "op": "eq", "value": "c2"}, outsider)
    assert evaluator.matches({"field": "collection", "op": "not_in", "value": ["c3"]}, member)
    assert evaluator.matches({"field": "album_complete", "op": "eq", "value": True}, member)
    assert not evaluator.matches({"field": "monitored_artist", "op": "eq", "value": True}, member)


def test_replication_deferral_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    from sonara.services.collections import storage
    from sonara.services.storage import background

    when = datetime(2027, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(background, "next_period_start", lambda db, **_: when)
    assert storage.defer_until(None, None) is None  # type: ignore[arg-type]
    assert storage.defer_until(None, "now") is None  # type: ignore[arg-type]
    assert storage.defer_until(None, "billing_period") == when  # type: ignore[arg-type]
    assert storage.defer_until(None, "2999-01-01T10:00:00+00:00") == datetime(2999, 1, 1, 10, tzinfo=UTC)  # type: ignore[arg-type]
    assert storage.defer_until(None, "2000-01-01T10:00:00+00:00") is None  # type: ignore[arg-type]  # past: now
    with pytest.raises(ValidationFailed):
        storage.defer_until(None, "whenever")  # type: ignore[arg-type]
