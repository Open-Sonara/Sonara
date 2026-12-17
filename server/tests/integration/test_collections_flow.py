"""Sonara Collections and Sonara Flow (Phase 35, B4): the collection entity, fields and triggers in real runs, the
collection actions (the core ones for real, the other builders' services through stubs), permissions and scopes,
dry runs, waiting for jobs, reports, album completeness read from Collections, and downloads requested by a
workflow keeping its origin so they can't start a loop."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    Collection,
    CollectionHistory,
    CollectionJob,
    CollectionRequirement,
    DownloadJob,
    FlowExecution,
    FlowStep,
    FollowedArtist,
    MissingOriginalRecord,
    MissingRecording,
    Notification,
    RecordingMatch,
    ReleaseEditionStats,
    Role,
    RolePermission,
    User,
)
from sonara.services.collections import base, keys
from sonara.services.flow import engine
from sonara.services.flow.entities import Entities
from tests.helpers import ApiClient, complete_setup
from tests.integration.fakes import V1, V2, FakeProvider, grant, run_jobs
from tests.integration.flow_action_helpers import FLOW, build_library, dry_run, make_user, one_action
from tests.integration.flow_helpers import create, drain, execution, graph, node, run, steps

pytestmark = pytest.mark.integration
BASE = "/api/v1/collections"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def lib(admin: ApiClient, db: Session, music_dir: Path) -> dict[str, Any]:
    return build_library(admin, db, music_dir)


def _collection(api: ApiClient, name: str = "Favorites", kind: str = "custom", **body: Any) -> dict[str, Any]:
    r = api.post(BASE, json={"kind": kind, "name": name, **body})
    assert r.status_code == 201, r.text
    return dict(r.json())


def _require(db: Session, collection_id: str | uuid.UUID, track_id: str | uuid.UUID | None = None, *,
             satisfaction: str = "owned", state: str = "eligible", title: str = "Song",
             missing_id: uuid.UUID | None = None, match_id: uuid.UUID | None = None,
             allowed: list[str] | None = None) -> CollectionRequirement:  # fmt: skip
    identity = keys.identity_key(track_id=uuid.UUID(str(track_id))) if track_id else \
        keys.identity_key(isrc=f"USAAA26{uuid.uuid4().int % 100000:05d}")  # fmt: skip
    row = CollectionRequirement(
        collection_id=uuid.UUID(str(collection_id)), requirement_key=keys.requirement_key("recording", identity=identity),
        identity_key=identity, kind="recording", title=title, state=state, satisfaction=satisfaction,
        satisfied_track_id=uuid.UUID(str(track_id)) if track_id and satisfaction != "missing" else None,
        missing_recording_id=missing_id, match_id=match_id, source="user",
        version_constraint={"allowed": allowed} if allowed else {},
    )  # fmt: skip
    db.add(row)
    db.commit()
    return row


def _counts(db: Session, collection_id: str, **values: int) -> None:
    db.execute(update(Collection).where(Collection.id == uuid.UUID(collection_id)).values(**values))
    db.commit()


def _not_built(feature: str) -> Any:
    def call(*args: Any, **kwargs: Any) -> Any:
        base.not_built(feature)

    return call


class Recorder:
    """A stand-in for another builder's service function: records its calls, returns ``result(...)``."""

    def __init__(self, result: Any = None) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.result = result

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        return self.result(*args, **kwargs) if callable(self.result) else self.result


# --- the entity, fields and triggers ---------------------------------------------------------------------------


def test_collection_events_resolve_the_collection_for_filters_and_templates(admin: ApiClient, db: Session,
                                                                            dispatched: list[Any]) -> None:  # fmt: skip
    cid = _collection(admin, "Albums I love")["id"]
    _counts(db, cid, eligible_count=4, satisfied_count=3, owned_count=3, missing_count=1, replicated_count=3)
    flt = {"all": [{"field": "collection.completion", "op": "gte", "value": 50},
                   {"field": "collection.monitored", "op": "eq", "value": False}]}  # fmt: skip
    g = graph([node("start", "trigger.collection.updated", filter=flt),
               node("note", "action.notify.in_app", title="{{trigger.collection.name}}",
                    body="{{trigger.collection.completion}} % · {{trigger.collection.missing}} missing · "
                         "{{trigger.collection.replication}} % replicated")],
              [("start", "note")])  # fmt: skip
    wf = create(admin, g)
    assert admin.patch(f"{BASE}/{cid}", json={"description": "The ones I keep"}).status_code == 200
    drain(dispatched)
    note = db.scalar(
        select(Notification).where(Notification.category == "flow").order_by(Notification.created_at.desc())
    )
    assert (
        note is not None
        and note.title == "Albums I love"
        and note.body == "75 % · 1 missing · 100 % replicated"
    )
    # below the threshold: the trigger's filter keeps it from running
    _counts(db, cid, satisfied_count=1)
    assert admin.patch(f"{BASE}/{cid}", json={"description": "Changed again"}).status_code == 200
    drain(dispatched)
    runs = db.scalar(select(func.count()).select_from(FlowExecution).where(
        FlowExecution.workflow_id == uuid.UUID(wf["id"]), FlowExecution.state == "completed"))  # fmt: skip
    assert runs == 1


def test_entities_follow_visibility_and_restrictions(admin: ApiClient, client: TestClient, db: Session,
                                                     lib: dict[str, Any]) -> None:  # fmt: skip
    sam, sam_id = make_user(admin, client, "sam")
    private = _collection(sam, "Sam's")["id"]
    system = _collection(admin, "Everyone's", scope="system")["id"]
    _counts(db, system, eligible_count=2, satisfied_count=2, owned_count=2)
    alpha = lib["tracks"]["Alpha"]["id"]
    _require(db, system, alpha, title="Alpha")
    admin_user = db.scalar(select(User).where(User.username == "admin"))
    sam_user = db.get(User, uuid.UUID(sam_id))
    assert admin_user is not None and sam_user is not None
    # someone else's personal collection is hidden, even from an administrator's workflow; the system sees it
    assert Entities(db, admin_user).get("collection", private) is None
    seen = Entities(db, None).get("collection", private)
    assert (
        seen is not None
        and seen["name"] == "Sam's"
        and seen["completion"] is None
        and seen["complete"] is None
    )
    found = Entities(db, sam_user).get("collection", system)
    assert (
        found is not None
        and found["complete"] is True
        and found["completion"] == 100.0
        and found["kind"] == "custom"
    )
    assert found["kind_label"] == "Custom" and found["acquisition_room"] in (None, *range(0, 10_000))
    # a restricted person doesn't get stored counts (they ignore content restrictions)
    sam_user.restrictions = {"hide_explicit": True}
    db.commit()
    hidden = Entities(db, sam_user).get("collection", system)
    assert hidden is not None and hidden["eligible"] is None and hidden["completion"] is None
    # the track's collections, as the viewer may see them
    track = Entities(db, admin_user).get("track", alpha)
    assert track is not None and track["collection_ids"] == [system]
    assert Entities(db, admin_user).get("track", lib["tracks"]["Echo"]["id"])["collection_ids"] == []  # type: ignore[index]


def test_requirement_and_missing_recording_entities(admin: ApiClient, client: TestClient, db: Session,
                                                    lib: dict[str, Any]) -> None:  # fmt: skip
    cid = _collection(admin)["id"]
    alpha = lib["tracks"]["Alpha"]["id"]
    match = RecordingMatch(identity_key=keys.identity_key(track_id=uuid.UUID(alpha)), track_id=uuid.UUID(alpha),
                           state="verified", confidence=0.87, method="isrc")  # fmt: skip
    gone = MissingRecording(identity_key="isrc:USAAA2600001", title="Lost Song", artist_name="Band A",
                            status="wishlisted", priority_score=40, candidate_confidence=0.5)  # fmt: skip
    db.add_all([match, gone])
    db.commit()
    owned = _require(db, cid, alpha, title="Alpha", match_id=match.id, allowed=["original", "remaster"])
    wanted = _require(db, cid, None, satisfaction="missing", title="Lost Song", missing_id=gone.id)
    admin_user = db.scalar(select(User).where(User.username == "admin"))
    found = Entities(db, admin_user).get("requirement", owned.id)
    # Phase 36: quality_ok is "at the collection's preferred quality", unknown (None) until Quality judged it
    assert (
        found is not None
        and found["owned"] is True
        and found["missing"] is False
        and found["quality_ok"] is None
    )
    owned.quality_state = "preferred"
    db.commit()
    judged = Entities(db, admin_user).get("requirement", owned.id)
    assert judged is not None and judged["quality_ok"] is True and judged["quality_state"] == "preferred"
    owned.quality_state = "below_quality"
    db.commit()
    assert Entities(db, admin_user).get("requirement", owned.id)["quality_ok"] is False  # type: ignore[index]
    assert found["match_confidence"] == 87 and found["allowed_versions"] == ["original", "remaster"]
    missing = Entities(db, admin_user).get("requirement", wanted.id)
    assert (
        missing is not None and missing["missing"] is True and missing["missing_recording_id"] == str(gone.id)
    )
    record = Entities(db, admin_user).get("missing_recording", gone.id)
    assert record is not None and record["status"] == "wishlisted" and record["candidate_confidence"] == 50
    # people who can't see the collection see neither
    _, sam_id = make_user(admin, client, "sam")
    sam_user = db.get(User, uuid.UUID(sam_id))
    assert Entities(db, sam_user).get("requirement", owned.id) is None
    assert Entities(db, sam_user).get("missing_recording", gone.id) is None


def test_monitored_artists_and_releases(admin: ApiClient, db: Session, lib: dict[str, Any]) -> None:
    admin_user = db.scalar(select(User).where(User.username == "admin"))
    assert admin_user is not None
    album = lib["albums"]["First"]
    artist_id = album["artist"]["id"] if isinstance(album.get("artist"), dict) else album["artist_id"]
    assert Entities(db, admin_user).get("artist", artist_id)["monitored"] is False  # type: ignore[index]
    db.add(FollowedArtist(user_id=admin_user.id, name="Band A", name_key="band a", artist_id=uuid.UUID(artist_id),
                          monitoring="full"))  # fmt: skip
    db.commit()
    assert Entities(db, admin_user).get("artist", artist_id)["monitored"] is True  # type: ignore[index]
    assert Entities(db, admin_user).get("album", album["id"])["monitored"] is False  # type: ignore[index]
    cid = _collection(admin, "First, monitored", kind="release", definition={"album_id": album["id"]})["id"]
    db.execute(update(Collection).where(Collection.id == uuid.UUID(cid)).values(monitoring="selected"))
    db.commit()
    assert Entities(db, admin_user).get("album", album["id"])["monitored"] is True  # type: ignore[index]


def test_album_completeness_reads_collections(admin: ApiClient, db: Session, dispatched: list[Any],
                                              lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    album_id = lib["albums"]["First"]["id"]
    # Collections doesn't know the album: the tagged track numbers decide, and say so
    album = Entities(db, None).get("album", album_id)
    assert album is not None and album["complete"] is True and album["complete_source"] == "tags"
    step = one_action(admin, dispatched, "action.discover.missing_album_tracks", album_id=album_id)
    assert step["output"]["source"] == "tags" and step["output"]["missing_numbers"] == []
    # Collections counted it against its edition's tracklist: a bonus track is missing
    db.add(ReleaseEditionStats(album_id=uuid.UUID(album_id), expected=4, owned=3, missing=1, provisional=False,
                               dirty=False))  # fmt: skip
    db.commit()
    album = Entities(db, None).get("album", album_id)
    assert album is not None and album["complete"] is False and album["complete_source"] == "collections"
    alpha = Entities(db, None).get("track", lib["tracks"]["Alpha"]["id"])
    assert alpha is not None and alpha["album_complete"] is False
    from sonara.services.collections import completeness

    positions = Recorder([{"disc_number": 1, "position": 4, "title": "Bonus"}])
    monkeypatch.setattr(completeness, "album_missing", positions)
    step = one_action(admin, dispatched, "action.discover.missing_album_tracks", album_id=album_id)
    assert step["state"] == "completed", step
    assert step["output"]["source"] == "collections" and step["output"]["missing_numbers"] == [4]
    assert step["output"]["missing_positions"] == [{"disc_number": 1, "position": 4, "title": "Bonus"}]
    assert positions.calls and positions.calls[0][0][2] == uuid.UUID(album_id)
    # the identity builder's part not on the server: back to the tags
    monkeypatch.setattr(completeness, "album_missing", _not_built("Missing album tracks"))
    step = one_action(admin, dispatched, "action.discover.missing_album_tracks", album_id=album_id)
    assert step["output"]["source"] == "tags"


# --- actions -------------------------------------------------------------------------------------------------------


def test_create_update_pause_and_resume_for_real(admin: ApiClient, db: Session, dispatched: list[Any],
                                                 lib: dict[str, Any]) -> None:  # fmt: skip
    step = one_action(admin, dispatched, "action.collection.create", kind="custom", name="Made by a workflow",
                      description="Kept by Flow")  # fmt: skip
    assert step["state"] == "completed" and step["output"]["created"] is True, step
    cid = step["output"]["collection_id"]
    made = db.get(Collection, uuid.UUID(cid))
    assert made is not None and made.origin == "flow" and made.monitoring == "disabled"
    assert made.acquisition_mode == "disabled" and made.description == "Kept by Flow"
    again = one_action(
        admin, dispatched, "action.collection.create", kind="custom", name="made by a WORKFLOW"
    )
    assert again["output"] == {
        "collection_id": cid,
        "name": "Made by a workflow",
        "created": False,
        "kind": "custom",
    }
    artist_id = lib["albums"]["First"].get("artist_id") or lib["albums"]["First"]["artist"]["id"]
    artist = one_action(admin, dispatched, "action.collection.create", kind="artist", name="Band A",
                        artist_id=artist_id)  # fmt: skip
    found = db.get(Collection, uuid.UUID(artist["output"]["collection_id"]))
    assert (
        found is not None and str(found.artist_id) == artist_id and found.definition["artist_id"] == artist_id
    )
    bad = one_action(admin, dispatched, "action.collection.create", kind="custom", name="Bad",
                     definition='{"notes": 3}', reuse=False)  # fmt: skip
    assert bad["state"] == "failed" and bad["error"]["code"] == "config_invalid"

    renamed = one_action(admin, dispatched, "action.collection.update", collection_id=cid, name="Renamed")
    assert renamed["output"]["changed"] == ["name"]
    paused = one_action(admin, dispatched, "action.collection.pause", collection_id=cid)
    assert paused["output"] == {"collection_id": cid, "state": "paused", "changed": True}
    resumed = one_action(admin, dispatched, "action.collection.resume", collection_id=cid)
    assert resumed["output"]["state"] == "active"
    db.expire_all()
    actions = list(db.scalars(select(CollectionHistory.action).where(CollectionHistory.collection_id == uuid.UUID(cid))
                              .order_by(CollectionHistory.created_at)))  # fmt: skip
    assert actions == ["created", "updated", "paused", "resumed"]
    # monitoring needs the monitoring builder's check: until it's there the step says so
    monitored = one_action(
        admin, dispatched, "action.collection.update", collection_id=cid, monitoring="full"
    )
    assert monitored["state"] == "failed" and monitored["error"]["code"] in ("not_supported", "conflict",
                                                                              "monitoring_disabled", "forbidden")  # fmt: skip


def test_actions_delegate_to_the_collections_services(admin: ApiClient, db: Session, dispatched: list[Any],
                                                      lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.collections import (
        acquire,
        exclusions,
        jobs,
        missing,
        monitoring,
        preview,
        refresh,
        requirements,
    )
    from sonara.services.collections import flow as collections_flow

    cid = _collection(admin)["id"]
    album_id = lib["albums"]["First"]["id"]
    artist_id = lib["albums"]["First"].get("artist_id") or lib["albums"]["First"]["artist"]["id"]
    alpha = lib["tracks"]["Alpha"]["id"]
    gone = MissingRecording(
        identity_key="isrc:USAAA2600002", title="Lost Song", status="missing", priority_score=5
    )
    db.add(gone)
    db.commit()
    _require(db, cid, None, satisfaction="missing", title="Lost Song", missing_id=gone.id)

    def job_of(kind: str) -> Any:
        def make(db_: Session, user: Any, collection: Any, *args: Any, **kwargs: Any) -> CollectionJob:
            return jobs.create(
                db_, kind, collection=collection, user=user, job_key=f"{kind}:{collection.id}"
            )[0]

        return make

    stubs = {
        (requirements, "add"): Recorder(lambda *a, **k: [SimpleNamespace(id=uuid.uuid4())]),
        (requirements, "remove"): Recorder(None),
        (requirements, "scan"): Recorder(job_of("scan")),
        (exclusions, "apply"): Recorder(
            lambda db_, u, c, ids, action, reason=None: {
                "items": [{"requirement_id": str(i), "ok": True, "state": action} for i in ids]
            }
        ),
        (refresh, "refresh_artist"): Recorder({"queued": True}),
        (monitoring, "monitor_artist"): Recorder({"mode": "future"}),
        (monitoring, "unmonitor_artist"): Recorder(None),
        (monitoring, "update_artist"): Recorder({}),
        (monitoring, "monitor_release"): Recorder(lambda db_, u, a, s: db_.get(Collection, uuid.UUID(cid))),
        (missing, "for_collection"): Recorder(1),
        (missing, "act"): Recorder({"status": "wishlisted", "message": "On your wishlist"}),
        (acquire, "request"): Recorder(
            lambda db_, user, row, automatic=False, collection=None: {
                "status": "queued",
                "job_id": None,
                "message": "Requested",
                "missing": str(row.id),
                "automatic": automatic,
                "collection": str(collection.id) if collection else None,
            }
        ),
        (acquire, "complete"): Recorder(job_of("complete")),
        (preview, "create"): Recorder(job_of("preview")),
    }
    for (module, name), stub in stubs.items():
        monkeypatch.setattr(module, name, stub)

    def call(module: Any, name: str) -> tuple[tuple[Any, ...], dict[str, Any]]:
        recorder = stubs[(module, name)]
        assert recorder.calls, f"{module.__name__}.{name} wasn't called"
        return recorder.calls[-1]

    step = one_action(
        admin, dispatched, "action.collection.add_requirement", collection_id=cid, track_id=alpha
    )
    assert step["output"]["added"] == 1, step
    args, kwargs = call(requirements, "add")
    assert args[3] == [{**args[3][0], "track_id": uuid.UUID(alpha)}] and kwargs == {"source": "flow"}
    one_action(
        admin,
        dispatched,
        "action.collection.add_requirement",
        collection_id=cid,
        what="isrc",
        isrc="USAAA2600009",
    )
    assert call(requirements, "add")[0][3][0]["isrc"] == "USAAA2600009"
    rid = str(uuid.uuid4())
    one_action(
        admin, dispatched, "action.collection.remove_requirement", collection_id=cid, requirement_id=rid
    )
    assert call(requirements, "remove")[0][3] == uuid.UUID(rid)
    ignored = one_action(admin, dispatched, "action.collection.ignore_requirement", collection_id=cid,
                         requirement_ids=rid, reason="not mine")  # fmt: skip
    assert ignored["output"]["changed"] == 1
    args, kwargs = call(exclusions, "apply")
    assert args[3:] == ([uuid.UUID(rid)], "ignore") and kwargs == {"reason": "not mine"}
    one_action(
        admin, dispatched, "action.collection.restore_requirement", collection_id=cid, requirement_ids=rid
    )
    assert call(exclusions, "apply")[0][4] == "restore"

    # the scan queued when the collection was created is done, so the step's scan is a new job
    for queued in db.scalars(select(CollectionJob).where(CollectionJob.collection_id == uuid.UUID(cid))):
        queued.state = "completed"
    db.commit()
    scan = one_action(admin, dispatched, "action.collection.scan", collection_id=cid)
    assert (
        scan["output"]["kind"] == "scan"
        and scan["output"]["state"] == "queued"
        and scan["output"]["result"] is None
    )
    job = db.get(CollectionJob, uuid.UUID(scan["output"]["job_id"]))
    assert (
        job is not None and job.origin is not None and job.origin["workflow_id"]
    )  # the step's origin is kept

    refreshed = one_action(admin, dispatched, "action.collection.refresh_artist", artist_id=artist_id)
    assert refreshed["output"]["result"] == {"queued": True} and call(refresh, "refresh_artist")[0][
        2
    ] == uuid.UUID(artist_id)
    monitored = one_action(admin, dispatched, "action.collection.monitor_artist", artist_id=artist_id, mode="future",
                           acquisition_mode="wishlist")  # fmt: skip
    assert monitored["output"]["mode"] == "future"
    settings = call(monitoring, "monitor_artist")[0][3]
    assert settings["mode"] == "future" and settings["acquisition_mode"] == "wishlist"
    profile = str(uuid.uuid4())
    one_action(admin, dispatched, "action.collection.monitor_artist", artist_id=artist_id, profile_id=profile)
    assert "mode" not in call(monitoring, "monitor_artist")[0][3]  # the profile decides
    assert call(monitoring, "monitor_artist")[0][3]["profile_id"] == uuid.UUID(profile)
    one_action(admin, dispatched, "action.collection.unmonitor_artist", artist_id=artist_id)
    assert call(monitoring, "unmonitor_artist")[0][2] == uuid.UUID(artist_id)
    release = one_action(admin, dispatched, "action.collection.monitor_release", album_id=album_id)
    assert release["output"]["collection_id"] == cid and call(monitoring, "monitor_release")[0][
        2
    ] == uuid.UUID(album_id)
    one_action(
        admin,
        dispatched,
        "action.collection.set_profile",
        what="artist",
        artist_id=artist_id,
        profile_id=profile,
    )
    assert call(monitoring, "update_artist")[0][3] == {"profile_id": uuid.UUID(profile)}

    found = one_action(admin, dispatched, "action.collection.find_missing", collection_id=cid)
    assert found["output"]["count"] == 1 and found["output"]["items"][0]["title"] == "Lost Song"
    assert found["output"]["items"][0]["missing_recording_id"] == str(gone.id)
    acquired = one_action(admin, dispatched, "action.collection.acquire", missing_recording_id=str(gone.id),
                          collection_id=cid)  # fmt: skip
    assert acquired["output"]["status"] == "queued"
    assert acquired["output"]["result"]["missing"] == str(gone.id)
    assert (
        acquired["output"]["result"]["automatic"] is True
        and acquired["output"]["result"]["collection"] == cid
    )
    wished = one_action(admin, dispatched, "action.collection.wishlist", missing_recording_id=str(gone.id))
    assert wished["output"]["status"] == "wishlisted" and call(missing, "act")[0][2:] == (gone.id, "wishlist")
    previewed = one_action(admin, dispatched, "action.collection.preview", collection_id=cid)
    assert previewed["output"]["kind"] == "preview"
    assert call(preview, "create")[0][3] == {"requirement_ids": None, "include_replication": True}
    completed = one_action(admin, dispatched, "action.collection.complete", collection_id=cid,
                           preview_job_id=previewed["output"]["job_id"], requirement_ids=[rid])  # fmt: skip
    assert completed["output"]["kind"] == "complete", completed
    kwargs = call(acquire, "complete")[1]
    assert kwargs == {
        "preview_job_id": uuid.UUID(previewed["output"]["job_id"]),
        "requirement_ids": [uuid.UUID(rid)],
    }

    # refreshing a release needs the monitoring builder's refresh jobs; a release collection is needed
    not_a_release = one_action(admin, dispatched, "action.collection.refresh_release", collection_id=cid)
    assert not_a_release["error"]["code"] == "config_invalid"
    release_cid = _collection(admin, "First", kind="release", definition={"album_id": album_id})["id"]
    monkeypatch.setattr(collections_flow, "handled", lambda kind: False)
    missing_part = one_action(
        admin, dispatched, "action.collection.refresh_release", collection_id=release_cid
    )
    assert missing_part["error"]["code"] == "not_supported"
    monkeypatch.setattr(collections_flow, "handled", lambda kind: kind == "refresh")
    refreshed = one_action(admin, dispatched, "action.collection.refresh_release", collection_id=release_cid)
    assert refreshed["output"]["kind"] == "refresh"
    row = db.get(CollectionJob, uuid.UUID(refreshed["output"]["job_id"]))
    assert row is not None and row.job_key == f"refresh:{release_cid}" and row.kind == "refresh"


def test_acquiring_without_a_collection_asks_for_the_person(admin: ApiClient, db: Session, dispatched: list[Any],
                                                            lib: dict[str, Any],
                                                            monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """The action's collection is optional: without one, the workflow asks as its person would, with their own
    permissions. A recording the person ignored stays ignored."""
    from sonara.services.external_discovery import wishlist

    source = {"url": "https://www.youtube.com/watch?v=flowacquire", "authorized": True, "score": 95, "fits": True,
              "title": "Lost Song"}  # fmt: skip
    cid = _collection(admin, "Albums")["id"]
    gone = MissingRecording(identity_key="isrc:USAAA2600012", title="Lost Song", artist_name="Band A",
                            source_candidates=[source], last_searched_at=utcnow())  # fmt: skip
    skipped = MissingRecording(identity_key="isrc:USAAA2600013", title="Never mind", artist_name="Band A",
                               status="ignored", source_candidates=[source], last_searched_at=utcnow())  # fmt: skip
    db.add_all([gone, skipped])
    db.commit()
    _require(db, cid, None, satisfaction="missing", title="Lost Song", missing_id=gone.id)
    _require(db, cid, None, satisfaction="missing", title="Never mind", missing_id=skipped.id)
    asked: list[dict[str, Any]] = []
    monkeypatch.setattr(
        wishlist,
        "acquire",
        lambda db_, user, item, url, **kw: asked.append({"user": user.username, "url": url, **kw}),
    )
    step = one_action(admin, dispatched, "action.collection.acquire", missing_recording_id=str(gone.id))
    assert step["state"] == "completed", step.get("error")
    assert [(a["user"], a["url"]) for a in asked] == [("admin", source["url"])]
    assert asked[0]["origin"]["collection_id"] is None
    step = one_action(admin, dispatched, "action.collection.acquire", missing_recording_id=str(skipped.id))
    assert step["state"] == "completed" and step["output"]["message"] == "Ignored."
    db.expire_all()
    assert db.get(MissingRecording, skipped.id).status == "ignored" and len(asked) == 1  # type: ignore[union-attr]


def test_parts_not_on_the_server_answer_not_supported(admin: ApiClient, db: Session, dispatched: list[Any],
                                                      lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.collections import monitoring, requirements

    cid = _collection(admin)["id"]
    monkeypatch.setattr(requirements, "scan", _not_built("Collection scans"))
    monkeypatch.setattr(monitoring, "monitor_artist", _not_built("Artist monitoring"))
    scan = one_action(admin, dispatched, "action.collection.scan", collection_id=cid)
    assert scan["state"] == "failed" and scan["error"]["code"] == "not_supported"
    assert "Collection scans" in scan["error"]["message"]
    artist_id = lib["albums"]["First"].get("artist_id") or lib["albums"]["First"]["artist"]["id"]
    monitor = one_action(admin, dispatched, "action.collection.monitor_artist", artist_id=artist_id)
    assert monitor["error"]["code"] == "not_supported"


def test_lists_run_for_real_and_respect_the_collection(admin: ApiClient, db: Session, dispatched: list[Any],
                                                       lib: dict[str, Any]) -> None:  # fmt: skip
    from sonara.models import MusicVideo, TrackVideoLink

    cid = _collection(admin)["id"]
    tracks = {t: lib["tracks"][t]["id"] for t in ("Alpha", "Bravo", "Charlie", "Delta")}
    for title, tid in tracks.items():
        _require(db, cid, tid, title=title, state="excluded" if title == "Delta" else "eligible")
    db.add(
        MissingOriginalRecord(
            track_id=uuid.UUID(tracks["Bravo"]), status="missing", original_title="Bravo (Original)"
        )
    )
    video = MusicVideo(
        title="Alpha (Official Video)", source_kind="youtube", source_ref=f"vid{uuid.uuid4().hex[:8]}"
    )
    db.add(video)
    db.flush()
    db.add(TrackVideoLink(track_id=uuid.UUID(tracks["Alpha"]), video_id=video.id, status="confirmed"))
    db.commit()
    owned = one_action(admin, dispatched, "action.collection.recordings", collection_id=cid)
    assert {i["title"] for i in owned["output"]["items"]} == {
        "Alpha",
        "Bravo",
        "Charlie",
    }  # excluded: not a member
    originals = one_action(admin, dispatched, "action.collection.find_missing_originals", collection_id=cid)
    assert [i["title"] for i in originals["output"]["items"]] == ["Bravo"]
    videos = one_action(
        admin, dispatched, "action.collection.find_missing_videos", collection_id=cid, limit=1
    )
    assert videos["output"]["count"] == 1 and videos["output"]["total"] == 2
    # read-only: test runs really list
    sim = dry_run(admin, dispatched, "action.collection.recordings", collection_id=cid)
    assert sim["state"] == "completed" and sim["output"]["total"] == 3


def test_permissions_access_and_scopes(admin: ApiClient, client: TestClient, db: Session, dispatched: list[Any],
                                       lib: dict[str, Any]) -> None:  # fmt: skip
    sam, _ = make_user(admin, client, "sam")
    mine = _collection(admin, "Admin's own")["id"]
    # a personal workflow can't reach someone else's personal collection
    step = one_action(sam, dispatched, "action.collection.pause", collection_id=mine)
    assert step["state"] == "failed" and step["error"]["code"] == "not_found"
    # view-only shares can't change it
    system = _collection(admin, "Everyone's", scope="system")["id"]
    step = one_action(sam, dispatched, "action.collection.update", collection_id=system, name="Mine now")
    assert step["error"]["code"] == "forbidden"
    # replication needs storage.manage, storage preferences system workflows
    step = one_action(sam, dispatched, "action.collection.replicate", collection_id=system,
                      location_id=str(uuid.uuid4()))  # fmt: skip
    assert step["error"]["code"] == "permission_missing"
    g = graph([node("start", "trigger.manual"),
               node("act", "action.collection.prefer_location", collection_id=system, location_id=str(uuid.uuid4()))],
              [("start", "act")])  # fmt: skip
    wf = admin.post(f"{FLOW}/workflows", json={"name": "W", "scope": "personal", "graph": g}).json()
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422
    # system workflows name the person collection actions act for
    g = graph([node("start", "trigger.manual"), node("act", "action.collection.pause", collection_id=system)],
              [("start", "act")])  # fmt: skip
    wf = admin.post(f"{FLOW}/workflows", json={"name": "S", "scope": "system", "graph": g}).json()
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422
    # without collections.use the step fails, and the catalogue says why
    user_role = db.scalar(select(Role).where(Role.code == "user"))
    assert user_role is not None
    db.execute(delete(RolePermission).where(RolePermission.role_id == user_role.id,
                                            RolePermission.permission_code == "collections.use"))  # fmt: skip
    db.commit()
    try:
        step = one_action(sam, dispatched, "action.collection.create", kind="custom", name="Nope")
        assert step["error"]["code"] == "permission_missing"
        nodes = {n["type"]: n for n in sam.get(f"{FLOW}/nodes").json()["nodes"]}
        assert nodes["action.collection.create"]["available"] is False
        assert db.scalar(select(func.count()).select_from(Collection).where(Collection.name == "Nope")) == 0
    finally:  # roles are seed data the database cleanup keeps: put the grant back
        db.rollback()
        db.add(RolePermission(role_id=user_role.id, permission_code="collections.use"))
        db.commit()


def test_dry_runs_change_nothing(
    admin: ApiClient, db: Session, dispatched: list[Any], lib: dict[str, Any]
) -> None:
    cid = _collection(admin)["id"]
    before = db.scalar(select(func.count()).select_from(Collection))
    jobs_before = db.scalar(select(func.count()).select_from(CollectionJob))  # its first scan
    for type_name, config in (("action.collection.create", {"kind": "custom", "name": "Simulated"}),
                              ("action.collection.pause", {"collection_id": cid}),
                              ("action.collection.scan", {"collection_id": cid}),
                              ("action.collection.complete", {"collection_id": cid}),
                              ("action.collection.add_requirement",
                               {"collection_id": cid, "track_id": lib["tracks"]["Alpha"]["id"]})):  # fmt: skip
        sim = dry_run(admin, dispatched, type_name, **config)
        assert sim["state"] == "completed" and sim["simulated"] is True, (type_name, sim)
        assert sim["output"]["would"], type_name
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Collection)) == before
    assert db.get(Collection, uuid.UUID(cid)).state == "active"  # type: ignore[union-attr]
    assert db.scalar(select(func.count()).select_from(CollectionJob)) == jobs_before
    assert db.scalar(select(func.count()).select_from(CollectionRequirement)) == 0


def _expire_waits(execution_id: str) -> None:
    with session_scope() as db:
        db.execute(update(FlowStep).where(FlowStep.execution_id == uuid.UUID(execution_id),
                                          FlowStep.state == "waiting", FlowStep.wake_at.isnot(None))
                   .values(wake_at=utcnow() - timedelta(seconds=1)))  # fmt: skip


def test_waiting_for_a_job(admin: ApiClient, db: Session, dispatched: list[Any], lib: dict[str, Any],
                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.collections import jobs, requirements

    cid = _collection(admin)["id"]
    monkeypatch.setattr(requirements, "scan", lambda db_, user, collection: jobs.create(
        db_, "scan", collection=collection, user=user, job_key=f"scan:{collection.id}")[0])  # fmt: skip
    g = graph([node("start", "trigger.manual"), node("scan", "action.collection.scan", collection_id=cid, wait=True),
               node("then", "transform.template", template="{{nodes.scan.result.added}}")],
              [("start", "scan"), ("scan", "then")])  # fmt: skip
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "waiting" and steps(ex)["scan"]["state"] == "waiting"
    job_id = db.scalar(select(CollectionJob.id).where(CollectionJob.collection_id == uuid.UUID(cid)))
    # still running at the next check: it waits again
    _expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    assert execution(admin, ex["id"])["state"] == "waiting"
    db.execute(update(CollectionJob).where(CollectionJob.id == job_id)
               .values(state="completed", result={"added": 7}, finished_at=utcnow()))  # fmt: skip
    db.commit()
    _expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "completed", ex
    assert steps(ex)["scan"]["output"]["result"] == {"added": 7} and steps(ex)["then"]["output"] == {
        "text": "7"
    }
    # a job that failed fails the step
    other = _collection(admin, "Other")["id"]
    g = graph([node("start", "trigger.manual"), node("scan", "action.collection.scan", collection_id=other, wait=True)],
              [("start", "scan")])  # fmt: skip
    ex = run(admin, create(admin, g)["id"], dispatched)
    db.execute(update(CollectionJob).where(CollectionJob.collection_id == uuid.UUID(other))
               .values(state="failed", error="No catalog yet"))  # fmt: skip
    db.commit()
    _expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "failed" and steps(ex)["scan"]["error"]["code"] == "job_failed"
    assert "No catalog yet" in steps(ex)["scan"]["error"]["message"]


def test_report_sums_up_history_and_missing(admin: ApiClient, db: Session, dispatched: list[Any]) -> None:
    cid = _collection(admin, "Discography")["id"]
    _counts(db, cid, eligible_count=10, satisfied_count=8, missing_count=2)
    admin_user = db.scalar(select(User).where(User.username == "admin"))
    assert admin_user is not None
    for action, count in (("release_discovered", 3), ("completed", 1), ("recording_acquired", 4),
                          ("acquisition_failed", 1)):  # fmt: skip
        db.add(CollectionHistory(collection_id=uuid.UUID(cid), user_id=admin_user.id, action=action, count=count,
                                 verified=True, details={"name": "Discography"}))  # fmt: skip
    db.add(CollectionHistory(collection_id=uuid.UUID(cid), user_id=admin_user.id, action="release_discovered",
                             count=5, created_at=utcnow() - timedelta(days=30)))  # too old  # fmt: skip
    db.commit()
    step = one_action(admin, dispatched, "action.collection.report", days=7, notify="me")
    out = step["output"]
    assert step["state"] == "completed", step
    assert (out["collections"], out["missing"], out["releases_discovered"], out["completed"], out["acquired"],
            out["failed"]) == (1, 2, 3, 1, 4, 1)  # fmt: skip
    assert out["completed_names"] == ["Discography"] and out["nearly_complete"][0]["missing"] == 2
    assert "Releases discovered: 3" in out["text"] and out["sent"] == 1
    note = db.scalar(select(Notification).where(Notification.category == "collections"))
    assert note is not None and note.title == "Collections: the last 7 days"
    # a test run reports without sending
    sim = dry_run(admin, dispatched, "action.collection.report", days=7, notify="me")
    assert sim["output"]["sent"] == 0 and sim["output"]["releases_discovered"] == 3


# --- recursion through downloads -----------------------------------------------------------------------------------


def test_workflow_downloads_keep_their_origin_and_cannot_loop(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                                              dispatched: list[Any]) -> None:  # fmt: skip
    from sonara.services import acquisition

    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "Nova Lines - Neon Rain", uploader="Nova Lines")
    fake.add(V2, "Kestrel - Low Tide", uploader="Kestrel")
    # every imported track makes this workflow request another download
    g = graph([node("start", "trigger.track.imported"),
               node("get", "action.acquisition.queue", url=f"https://youtu.be/{V2}")], [("start", "get")])  # fmt: skip
    wf = create(admin, g, options={"chain_events": True})
    person = db.scalar(select(User).where(User.username == "admin"))
    acquisition.request(db, person, f"https://youtu.be/{V1}")  # a person's download, no workflow
    db.commit()
    assert run_jobs(db) == ["completed"]
    drain(dispatched)
    db.expire_all()
    requested = db.scalar(select(DownloadJob).where(DownloadJob.source_id == V2))
    assert requested is not None and requested.origin is not None
    assert requested.origin["workflow_id"] == wf["id"] and requested.origin["depth"] == 0
    # the workflow's own download finishes inside its origin: the loop is stopped, not run again
    assert run_jobs(db) == ["completed"]
    drain(dispatched)
    db.expire_all()
    executions = list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(wf["id"]))
                                 .order_by(FlowExecution.created_at)))  # fmt: skip
    assert [e.state for e in executions] == ["completed", "skipped"]
    assert executions[1].reason == "loop_prevented"
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 2
    # a person asking for the same source again takes the workflow's origin off the job
    acquisition.request(db, person, f"https://youtu.be/{V2}")
    db.commit()
    db.refresh(requested)
    assert requested.origin is None
