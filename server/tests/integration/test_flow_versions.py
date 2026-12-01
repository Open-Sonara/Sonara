"""Phase 33d: Sonara Flow and recording relationships: the new triggers (alternative recording imported, original
discovered, relationship established, relationship needs review, alternative version discovered), the condition
fields (versions of a song, relationship confidence, related recording available) and the actions (link
recordings, assign a version type, create a relationship review, search music services for versions)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import RecordingRelationship, RecordingVersionAssignment, Track, User
from sonara.services import hooks
from sonara.services.flow.entities import Entities
from sonara.services.flow.nodes import get as node_type
from sonara.services.modules.manifest import HOOK_EVENTS
from sonara.services.versions import service as versions
from tests.helpers import ApiClient
from tests.integration.flow_action_helpers import make_user, one_action
from tests.integration.test_versions import lib, rel  # noqa: F401  (the shared library of versions)

pytestmark = pytest.mark.integration
Emitted = list[tuple[str, dict[str, Any]]]
NEW_EVENTS = ("track.alternative_imported", "track.original_discovered", "track.alternative_version_discovered",
              "track.relationship_established", "track.relationship_review_requested")  # fmt: skip


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> Emitted:
    """Every ``hooks.emit`` call (they still go through), with something listening to every event."""
    calls: Emitted = []
    original = hooks.emit

    def capture(
        db: Session, event_type: str, payload: dict[str, Any], *, user_id: uuid.UUID | None = None
    ) -> int:
        calls.append((event_type, dict(payload)))
        return original(db, event_type, payload, user_id=user_id)

    monkeypatch.setattr(hooks, "emit", capture)
    monkeypatch.setattr(hooks, "wanted", lambda db, event_type: True)
    return calls


def of(calls: Emitted, event_type: str) -> list[dict[str, Any]]:
    return [payload for kind, payload in calls if kind == event_type]


def _admin(db: Session) -> User:
    db.expire_all()
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def test_events_and_triggers(emitted: Emitted, lib: dict[str, Any], db: Session) -> None:  # noqa: F811
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    # Each new event has a trigger node, and modules can subscribe to it.
    catalogue = {n["type"]: n for n in admin.get("/api/v1/flow/nodes").json()["nodes"]}
    for event_type in NEW_EVENTS:
        assert event_type in HOOK_EVENTS and f"trigger.{event_type}" in catalogue
    produced = {p["path"] for p in catalogue["trigger.track.original_discovered"]["produces"]}
    assert {"candidate.title", "candidate.provider", "confidence", "resolved", "track.title"} <= produced

    # Scanning the library and detecting versions: each recording that just arrived and turned out to be a
    # version is announced once (the scan is its source); originals aren't.
    imported = {p["track_id"]: p for p in of(emitted, "track.alternative_imported")}
    versions_in_library = {ids[k] for k in ("nightcore", "acoustic", "named_cover", "live", "remaster")}
    assert set(imported) == {str(i) for i in versions_in_library}
    nightcore = imported[str(ids["nightcore"])]
    assert nightcore["version_types"] == ["nightcore"] and nightcore["main_type"] == "nightcore"
    assert nightcore["source"] == "scan"
    assert len(of(emitted, "track.alternative_imported")) == len(imported)  # once each
    # Confident links were established automatically; uncertain ones wait for review. A cover that only names its
    # original artist is text alone, which never confirms a link, so it waits for review too.
    automatic = {p["track_id"]: p for p in of(emitted, "track.relationship_established")}
    assert automatic and all(p["how"] == "automatic" for p in automatic.values())
    assert str(ids["named_cover"]) not in automatic
    assert str(ids["original"]) not in automatic  # the link to the song it defines isn't a relationship event
    review = {(p["track_id"], p["kind"]) for p in of(emitted, "track.relationship_review_requested")}
    assert (str(ids["acoustic"]), "recording_of") in review and (
        str(ids["nightcore"]),
        "derived_from",
    ) in review
    assert (str(ids["named_cover"]), "recording_of") in review

    # Detecting again repeats nothing.
    emitted.clear()
    track = db.get(Track, ids["nightcore"])
    assert track is not None
    versions.detect_track(db, track)
    db.commit()
    assert (
        of(emitted, "track.alternative_imported") == []
        and of(emitted, "track.relationship_established") == []
    )

    # Confirming a suggestion establishes it (how: confirmed); linking by hand too (how: linked).
    (derived,) = rel(db, ids["nightcore"], "derived_from")
    assert admin.patch(f"/api/v1/relationships/{derived.id}", json={"status": "confirmed"}).status_code == 200
    confirmed = of(emitted, "track.relationship_established")
    assert [(p["track_id"], p["how"], p["original_track_id"]) for p in confirmed] == [
        (str(ids["nightcore"]), "confirmed", str(ids["original"]))]  # fmt: skip
    emitted.clear()
    linked = admin.post(f"/api/v1/tracks/{ids['drive']}/relationships",
                        json={"kind": "derived_from", "related_track_id": str(ids["original"])})  # fmt: skip
    assert linked.status_code == 201
    assert [p["how"] for p in of(emitted, "track.relationship_established")] == ["linked"]


def test_condition_fields(lib: dict[str, Any], db: Session) -> None:  # noqa: F811
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    (cover,) = rel(db, ids["named_cover"])
    comp = cover.composition_id
    confirmed = set(db.scalars(select(RecordingRelationship.track_id).where(
        RecordingRelationship.composition_id == comp, RecordingRelationship.status == "confirmed")))  # fmt: skip

    def track(key: str) -> dict[str, Any]:
        db.expire_all()
        found = Entities(db, None).get("track", ids[key])
        assert found is not None
        return found

    original = track("original")
    assert original["composition_id"] == str(comp) and original["composition_versions"] == len(confirmed)
    assert original["related_available"] is True  # its versions can be played
    acoustic = track("acoustic")
    assert acoustic["composition_id"] is None  # only a suggestion so far
    assert 0 < acoustic["relationship_confidence"] <= 50 and acoustic["related_available"] is True
    drive = track("drive")
    assert (drive["composition_versions"], drive["relationship_confidence"], drive["related_available"]) == (
        None, None, False)  # fmt: skip
    # The condition catalogue offers them.
    fields = {f["id"] for f in admin.get("/api/v1/flow/nodes").json()["fields"]}
    assert {
        "track.composition_versions",
        "track.relationship_confidence",
        "track.related_available",
    } <= fields


def test_link_assign_and_review_actions(lib: dict[str, Any], db: Session, client: TestClient,  # noqa: F811
                                        dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    ids = lib["ids"]

    # Suggest: a link a person reviews in the versions review queue, with the workflow as its evidence.
    step = one_action(admin, dispatched, "action.versions.link", track_id=str(ids["drive"]), kind="derived_from",
                      related_track_id=str(ids["other_band"]), status="suggested", confidence=40)  # fmt: skip
    assert step["state"] == "completed", step
    assert step["output"]["status"] == "suggested" and step["output"]["created"] is True
    row = db.get(RecordingRelationship, uuid.UUID(step["output"]["relationship_id"]))
    assert row is not None and (row.origin, row.confidence) == ("flow", 0.4)
    assert row.evidence["workflow_id"] == step["workflow"]["id"]
    queue = {r["id"] for r in admin.get("/api/v1/versions/review").json()["relationships"]}
    assert str(row.id) in queue
    again = one_action(admin, dispatched, "action.versions.link", track_id=str(ids["drive"]), kind="derived_from",
                       related_track_id=str(ids["other_band"]))  # fmt: skip
    assert again["output"]["unchanged"] is True and again["output"]["created"] is False

    # Confirm: the owner's decision (metadata.edit), recorded as theirs; loops are refused.
    done = one_action(admin, dispatched, "action.versions.link", track_id=str(ids["nightcore"]), kind="derived_from",
                      related_track_id=str(ids["original"]), status="confirmed")  # fmt: skip
    assert done["output"]["status"] == "confirmed", done
    db.expire_all()
    (made,) = rel(db, ids["nightcore"], "derived_from")
    assert made.origin == "user" and made.reviewed_by_id is not None
    loop = one_action(admin, dispatched, "action.versions.link", track_id=str(ids["original"]), kind="derived_from",
                      related_track_id=str(ids["nightcore"]), status="suggested")  # fmt: skip
    assert loop["state"] == "failed" and loop["error"]["code"] == "config_invalid"
    # Same song: the other recording's song is used.
    song = one_action(admin, dispatched, "action.versions.link", track_id=str(ids["drive"]), kind="recording_of",
                      related_track_id=str(ids["original"]), status="suggested")  # fmt: skip
    assert song["output"]["created"] is True
    db.expire_all()
    assert {r.composition_id for r in rel(db, ids["drive"])} == {rel(db, ids["original"])[0].composition_id}

    # Someone without metadata.edit may suggest, not confirm; system workflows choose who decides.
    listener, _ = make_user(admin, client, "listener")
    refused = one_action(listener, dispatched, "action.versions.link", track_id=str(ids["live"]),
                         kind="derived_from", related_track_id=str(ids["original"]), status="confirmed")  # fmt: skip
    assert refused["state"] == "failed" and refused["error"]["code"] == "permission_missing", refused
    link = node_type("action.versions.link")
    assert link is not None and link.check({"status": "confirmed"}, "system")
    assert link.check({"status": "suggested"}, "system") == []

    # Assign a version type: added to what it has, or made its only type.
    added = one_action(admin, dispatched, "action.versions.assign_type", track_id=str(ids["drive"]),
                       version_type="remix")  # fmt: skip
    assert added["output"] == {"version_types": ["remix"], "changed": True}
    replaced = one_action(admin, dispatched, "action.versions.assign_type", track_id=str(ids["live"]),
                          version_type="acoustic", mode="replace")  # fmt: skip
    assert replaced["output"]["version_types"] == ["acoustic"]
    db.expire_all()
    assignments = {a.version_slug: a.status for a in db.scalars(select(RecordingVersionAssignment).where(
        RecordingVersionAssignment.track_id == ids["live"]))}  # fmt: skip
    assert assignments == {"acoustic": "confirmed", "live": "rejected"}

    # Create a relationship review: automatic results go back to the queue; people's decisions stay.
    (remaster,) = rel(db, ids["remaster"], "derived_from")
    assert remaster.status == "confirmed" and remaster.origin == "auto"
    review = one_action(admin, dispatched, "action.versions.create_review", track_id=str(ids["remaster"]),
                        what="relationships")  # fmt: skip
    assert review["state"] == "completed", review
    assert str(remaster.id) in review["output"]["relationship_ids"] and review["output"]["queued"] >= 1
    db.expire_all()
    assert db.get(RecordingRelationship, remaster.id).status == "suggested"  # type: ignore[union-attr]
    kept = one_action(admin, dispatched, "action.versions.create_review", track_id=str(ids["nightcore"]))
    assert str(made.id) not in kept["output"]["relationship_ids"]  # the owner confirmed that one


def test_find_versions_on_music_services(lib: dict[str, Any], db: Session, dispatched: list[Any],  # noqa: F811
                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.external_discovery import originals

    admin: ApiClient = lib["admin"]
    ids = lib["ids"]
    if not hasattr(originals, "find_versions"):
        # Without reverse discovery's per-track search, asking for it fails clearly (listing still works).
        missing = one_action(admin, dispatched, "action.discover.find_versions", track_id=str(ids["original"]),
                             search=True)  # fmt: skip
        assert missing["state"] == "failed" and missing["error"]["code"] == "unavailable"
    calls: list[dict[str, Any]] = []

    def find_versions(db: Session, track: Track, *, user: User | None, limit: int) -> list[Any]:
        calls.append({"track": track.id, "user": user.id if user else None, "limit": limit})
        return [object(), object()]

    monkeypatch.setattr(originals, "find_versions", find_versions, raising=False)
    step = one_action(admin, dispatched, "action.discover.find_versions", track_id=str(ids["original"]),
                      version_types=[], search=True, limit=5)  # fmt: skip
    assert step["state"] == "completed", step
    assert step["output"]["searched"] == 2 and calls == [
        {"track": ids["original"], "user": _admin(db).id, "limit": 5}
    ]
    assert step["output"]["library_count"] >= 1  # the library's versions are listed too
    # Off by default, and a dry run never searches.
    calls.clear()
    plain = one_action(admin, dispatched, "action.discover.find_versions", track_id=str(ids["original"]))
    assert plain["output"]["searched"] == 0 and calls == []
