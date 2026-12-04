"""Sonara Collections and Sonara Storage (Phase 35, B4): replicating a collection reuses storage replication jobs
(estimate first, one object per recording however many collections hold it), replication completeness kept apart
from ownership, deferral under storage limits, the ``collections`` selection kind and the Collections routing rule
fields, playback preferences, a migration that keeps collections intact, and the Flow storage nodes taking a
collection."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    AudioFile,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    FollowedArtist,
    LibraryRoot,
    MediaAssetLocation,
    ReleaseEditionStats,
    StorageReplicationJob,
    Track,
    User,
)
from sonara.services import hooks
from sonara.services.collections import completeness, keys
from sonara.services.collections import storage as collection_storage
from sonara.services.storage import background, routing
from sonara.services.storage.jobs import common, replication, selection
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import make_user, one_action
from tests.integration.storage_jobs_helpers import API, files, library, migrate
from tests.storage_helpers import s3_client, s3_location

pytestmark = pytest.mark.integration
BASE = "/api/v1/collections"
SONGS = [{"file": "a.mp3", "title": "Alpha", "artist": "Band A", "album": "First"},
         {"file": "b.mp3", "title": "Bravo", "artist": "Band A", "album": "First"},
         {"file": "c.mp3", "title": "Charlie", "artist": "Band B", "album": "Second"}]  # fmt: skip


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Hook events as they're emitted (still delivered as usual)."""
    seen: list[tuple[str, dict[str, Any]]] = []
    real = hooks.emit

    def record(db: Session, event_type: str, payload: dict[str, Any], **kwargs: Any) -> int:
        seen.append((event_type, dict(payload)))
        return real(db, event_type, payload, **kwargs)

    monkeypatch.setattr(hooks, "emit", record)
    return seen


@pytest.fixture
def recounted(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """Collections whose statistics were recounted (the identity builder's ``completeness.recompute``)."""
    seen: list[uuid.UUID] = []
    monkeypatch.setattr(completeness, "recompute", lambda db, collection: seen.append(collection.id) or {})
    return seen


def _setup(admin: ApiClient, db: Session, music_dir: Path) -> dict[str, Any]:
    """Three tracks; a personal collection with Alpha and Bravo owned (and one recording missing, Charlie
    excluded) and a system collection with Bravo and Charlie owned."""
    root = library(admin, db, music_dir / "lib", SONGS)
    audio = {db.get(Track, a.track_id).title: a for a in files(db, root)}  # type: ignore[union-attr]
    mine = admin.post(BASE, json={"kind": "custom", "name": "Mine"}).json()["id"]
    shared = admin.post(BASE, json={"kind": "custom", "name": "Everyone's", "scope": "system"}).json()["id"]
    for cid, titles in ((mine, ("Alpha", "Bravo")), (shared, ("Bravo", "Charlie"))):
        for title in titles:
            _require(db, cid, audio[title].track_id)
    _require(db, mine, audio["Charlie"].track_id, state="excluded")
    _require(db, mine, None, satisfaction="missing")
    return {"root": root, "audio": audio, "mine": mine, "shared": shared}


def _require(db: Session, collection_id: str, track_id: uuid.UUID | None, *, satisfaction: str = "owned",
             state: str = "eligible") -> CollectionRequirement:  # fmt: skip
    identity = keys.identity_key(track_id=track_id) if track_id else \
        keys.identity_key(isrc=f"USAAA26{uuid.uuid4().int % 100000:05d}")  # fmt: skip
    row = CollectionRequirement(collection_id=uuid.UUID(collection_id), identity_key=identity, kind="recording",
                                requirement_key=keys.requirement_key("recording", identity=identity), state=state,
                                satisfaction=satisfaction, satisfied_track_id=track_id if satisfaction != "missing"
                                else None, source="user")  # fmt: skip
    db.add(row)
    db.commit()
    return row


def _flags(db: Session, collection_id: str) -> dict[str | None, bool | None]:
    db.expire_all()
    rows = db.execute(select(Track.title, CollectionRequirement.replicated, CollectionRequirement.state)
                      .outerjoin(Track, Track.id == CollectionRequirement.satisfied_track_id)
                      .where(CollectionRequirement.collection_id == uuid.UUID(collection_id)))  # fmt: skip
    return {title: flag for title, flag, state in rows if state == "eligible"}


def _replicate(admin: ApiClient, collection_id: str, location_id: str, **options: Any) -> dict[str, Any]:
    r = admin.post(f"{BASE}/{collection_id}/replicate", json={"location_id": location_id, "options": options})
    assert r.status_code == 202, r.text
    return dict(r.json())


def _run(admin: ApiClient, db: Session, job_id: str) -> dict[str, Any]:
    replication.estimate(uuid.UUID(job_id))
    r = admin.post(f"{API}/replications/{job_id}/start")
    assert r.status_code == 200, r.text
    replication.run(uuid.UUID(job_id))
    db.expire_all()
    return dict(admin.get(f"{API}/replications/{job_id}").json())


def test_collection_selection_resolves_owned_recordings_once(
    admin: ApiClient, db: Session, music_dir: Path
) -> None:
    made = _setup(admin, db, music_dir)
    audio = made["audio"]
    mine = selection.resolve(db, selection.normalize({"kind": "collections", "ids": [made["mine"]]}))
    assert set(mine) == {
        audio["Alpha"].id,
        audio["Bravo"].id,
    }  # excluded and missing requirements aren't members
    both = selection.resolve(
        db, selection.normalize({"kind": "collections", "ids": [made["mine"], made["shared"]]})
    )
    assert sorted(both) == sorted({audio["Alpha"].id, audio["Bravo"].id, audio["Charlie"].id})  # Bravo once


def test_replicating_a_collection_reuses_storage_jobs_and_keeps_ownership_apart(
    admin: ApiClient,
    moto_s3: str,
    db: Session,
    music_dir: Path,
    emitted: list[Any],
    recounted: list[uuid.UUID],
) -> None:
    made = _setup(admin, db, music_dir)
    cloud = s3_location(admin, moto_s3)
    location_id = cloud["location"]["id"]
    owned_before = {
        (r.collection_id, r.satisfied_track_id, r.satisfaction)
        for r in db.scalars(select(CollectionRequirement))
    }
    counts = (
        db.scalar(select(func.count()).select_from(Track)),
        db.scalar(select(func.count()).select_from(AudioFile)),
    )

    job = _replicate(admin, made["mine"], location_id, role="replica")
    assert (
        job["kind"] == "storage_replication"
        and job["state"] == "estimating"
        and job["starts"] == "after_review"
    )
    assert job["url"] == f"/settings/storage/replications/{job['job_id']}"
    row = db.get(StorageReplicationJob, uuid.UUID(job["job_id"]))
    assert row is not None and row.trigger == "manual" and row.selection["kind"] == "collections"
    assert row.origin == {"kind": "collection", "collection_id": made["mine"]}
    # estimated first: it waits for the person, with Sonara Storage's estimate (items, size, estimated cost, room)
    replication.estimate(row.id)
    db.expire_all()
    before = admin.get(f"{BASE}/{made['mine']}/replication").json()
    assert before["owned"] == 2 and before["replicated"] == 0 and before["percent"] == 0.0
    assert before["jobs"][0]["state"] == "ready" and before["jobs"][0]["estimate"]["items"] == 2
    assert (
        "cost" in before["jobs"][0]["estimate"] and before["jobs"][0]["estimate"]["destination"]["ok"] is True
    )
    done = _run(admin, db, job["job_id"])
    assert done["state"] == "completed" and done["items_done"] == 2

    status = admin.get(f"{BASE}/{made['mine']}/replication").json()
    assert (status["owned"], status["replicated"], status["cloud"], status["percent"]) == (2, 2, 2, 100.0)
    assert [b["location"]["id"] for b in status["by_location"]] == [location_id]
    assert status["by_location"][0]["location"]["remote"] is True
    assert _flags(db, made["mine"]) == {"Alpha": True, "Bravo": True, None: None}
    assert _flags(db, made["shared"]) == {"Bravo": True, "Charlie": False}  # the shared file counts for both
    # replicas never change what's owned, and no track or file appears
    assert {
        (r.collection_id, r.satisfied_track_id, r.satisfaction)
        for r in db.scalars(select(CollectionRequirement))
    } == owned_before
    assert (db.scalar(select(func.count()).select_from(Track)),
            db.scalar(select(func.count()).select_from(AudioFile))) == counts  # fmt: skip
    history = db.scalar(select(CollectionHistory).where(CollectionHistory.action == "replication_completed"))
    assert history is not None and str(history.collection_id) == made["mine"] and history.verified is True
    assert history.details["replicated"] == 2 and history.details["copied"] == 2
    completed = [p for e, p in emitted if e == "storage.replication_completed"]
    assert completed and completed[-1]["collection_id"] == made["mine"]
    reached = [p for e, p in emitted if e == "collection.threshold_reached"]
    assert [(p["collection_id"], p["measure"], p["value"]) for p in reached] == [
        (made["mine"], "replication", 100.0)
    ]
    assert {uuid.UUID(made["mine"]), uuid.UUID(made["shared"])} <= set(recounted)

    # the other collection: only what isn't there yet is copied (one object per recording)
    second = _replicate(admin, made["shared"], location_id)
    replication.estimate(uuid.UUID(second["job_id"]))
    estimate = admin.get(f"{API}/replications/{second['job_id']}").json()["estimate"]
    assert estimate["items"] == 1 and estimate["already_there"] == 1
    assert _run(admin, db, second["job_id"])["items_done"] == 1
    keys_there = [
        o["Key"] for o in s3_client(moto_s3).list_objects_v2(Bucket=cloud["bucket"]).get("Contents", [])
    ]
    assert len(keys_there) == 3
    reached = [p["collection_id"] for e, p in emitted if e == "collection.threshold_reached"]
    assert reached == [made["mine"], made["shared"]]  # once per collection, on the transition


def test_replicate_permissions_options_and_deferral(admin: ApiClient, client: TestClient, moto_s3: str, db: Session,
                                                    music_dir: Path) -> None:  # fmt: skip
    made = _setup(admin, db, music_dir)
    location_id = s3_location(admin, moto_s3)["location"]["id"]
    sam, _ = make_user(admin, client, "sam")
    theirs = sam.post(BASE, json={"kind": "custom", "name": "Sam's"}).json()["id"]
    r = sam.post(f"{BASE}/{theirs}/replicate", json={"location_id": location_id})
    assert r.status_code == 403 and r.json()["error"]["details"]["missing"] == ["storage.manage"]
    assert sam.post(f"{BASE}/{made['mine']}/replicate", json={"location_id": location_id}).status_code == 404
    assert (
        admin.post(f"{BASE}/{made['mine']}/replicate", json={"location_id": str(uuid.uuid4())}).status_code
        == 404
    )
    bad = admin.post(
        f"{BASE}/{made['mine']}/replicate", json={"location_id": location_id, "options": {"role": "x"}}
    )
    assert bad.status_code == 422
    # deferred to the next billing period: estimated, then scheduled for then
    deferred = _replicate(admin, made["mine"], location_id, defer="billing_period")
    replication.estimate(uuid.UUID(deferred["job_id"]))
    db.expire_all()
    row = db.get(StorageReplicationJob, uuid.UUID(deferred["job_id"]))
    assert (
        row is not None and row.state == "scheduled" and row.schedule_at == background.next_period_start(db)
    )
    # archived collections aren't replicated
    assert admin.post(f"{BASE}/{made['shared']}/archive").status_code == 200
    assert (
        admin.post(f"{BASE}/{made['shared']}/replicate", json={"location_id": location_id}).status_code == 409
    )


def test_workflow_replication_waits_while_background_transfers_are_paused(
    admin: ApiClient, moto_s3: str, db: Session, music_dir: Path, dispatched: list[Any]
) -> None:
    made = _setup(admin, db, music_dir)
    location_id = s3_location(admin, moto_s3)["location"]["id"]
    background.pause(db, ["replication"], until=None, reason="Saving bandwidth")
    db.commit()
    step = one_action(admin, dispatched, "action.collection.replicate", scope="system", collection_id=made["mine"],
                      location_id=location_id)  # fmt: skip
    assert step["state"] == "completed" and step["output"]["kind"] == "storage_replication", step
    job_id = uuid.UUID(step["output"]["job_id"])
    row = db.get(StorageReplicationJob, job_id)
    assert row is not None and row.trigger == "flow" and row.origin["collection_id"] == made["mine"]  # type: ignore[index]
    assert row.origin["workflow_id"] == step["workflow"]["id"]  # type: ignore[index]  # the step's origin is kept
    replication.estimate(job_id)  # a workflow's job starts by itself once estimated…
    replication.run(job_id)  # …but waits while replication is paused
    db.expire_all()
    row = db.get(StorageReplicationJob, job_id)
    assert row is not None and row.state == "paused" and (row.error or "").startswith(background.WAIT_PREFIX)
    background.resume(db, ["replication"])
    background.resume_waiting(db)
    db.commit()
    replication.run(job_id)
    db.expire_all()
    row = db.get(StorageReplicationJob, job_id)
    assert row is not None and row.state == "completed" and row.items_done == 2


def test_routing_rule_fields_for_collections(
    admin: ApiClient, moto_s3: str, db: Session, music_dir: Path
) -> None:
    made = _setup(admin, db, music_dir)
    audio = made["audio"]
    fields = {f["id"]: f for f in admin.get(f"{API}/rules/fields").json()["items"]}
    options = {o["value"]: o["label"] for o in fields["collection"]["options"]}
    assert options == {made["shared"]: "Everyone's"}  # personal collections are private
    assert fields["album_complete"]["type"] == "boolean" and fields["monitored_artist"]["type"] == "boolean"
    files_ = list(audio.values())
    contexts = routing.contexts_for(db, files_, fields={"collection", "album_complete", "monitored_artist"})
    assert sorted(contexts[audio["Bravo"].id].collections) == sorted([made["mine"], made["shared"]])
    assert contexts[audio["Charlie"].id].collections == [made["shared"]]  # excluded from "Mine"
    assert (
        contexts[audio["Alpha"].id].album_complete is False
        and contexts[audio["Alpha"].id].monitored_artist is False
    )
    alpha = db.get(Track, audio["Alpha"].track_id)
    admin_user = db.scalar(select(User).where(User.username == "admin"))
    assert alpha is not None and admin_user is not None
    db.add(
        ReleaseEditionStats(
            album_id=alpha.album_id, expected=2, owned=2, missing=0, provisional=False, dirty=False
        )
    )
    db.add(FollowedArtist(user_id=admin_user.id, name="Band A", name_key="band a",
                          artist_id=alpha.primary_artists[0].id, monitoring="existing"))  # fmt: skip
    db.commit()
    contexts = routing.contexts_for(db, files_, fields={"album_complete", "monitored_artist"})
    assert (
        contexts[audio["Bravo"].id].album_complete is True
        and contexts[audio["Bravo"].id].monitored_artist is True
    )
    assert contexts[audio["Charlie"].id].album_complete is False
    # "copy this collection's new recordings to the cloud as they arrive": an ordinary on-import rule
    cloud = s3_location(admin, moto_s3)["location"]["id"]
    r = admin.post(f"{API}/rules", json={"name": "Everyone's to the cloud", "action": "replicate", "content_type": "audio",
                                         "location_id": cloud, "schedule": "on_import", "role": "replica",
                                         "conditions": {"field": "collection", "op": "eq", "value": made["shared"]}})  # fmt: skip
    assert r.status_code == 201, r.text
    routing.invalidate()
    assert routing.after_import_many(db, [a.id for a in files_]) == 2  # Bravo and Charlie, not Alpha
    db.commit()
    queued = db.scalar(select(StorageReplicationJob).where(StorageReplicationJob.trigger == "on_import"))
    assert queued is not None and queued.items_total == 2


def test_prefer_location_and_a_migration_keep_collections_intact(admin: ApiClient, moto_s3: str, db: Session,
                                                                 music_dir: Path, dispatched: list[Any]) -> None:  # fmt: skip
    made = _setup(admin, db, music_dir)
    audio = made["audio"]
    cloud = s3_location(admin, moto_s3)["location"]["id"]
    for title in ("Alpha", "Bravo", "Charlie"):
        db.add(MediaAssetLocation(asset_type="audio", asset_id=audio[title].id, location_id=uuid.UUID(cloud),
                                  object_key=f"{title}.mp3", role="replica", state="present", verify_ok=True))  # fmt: skip
    db.commit()
    step = one_action(admin, dispatched, "action.collection.prefer_location", scope="system",
                      collection_id=made["mine"], location_id=cloud)  # fmt: skip
    assert step["output"] == {"changed": 2, "without_copy": 0}, step
    db.expire_all()
    titles = {a.id: title for title, a in audio.items()}
    preferred = {
        titles[r.asset_id]: r.preferred_for_streaming for r in db.scalars(select(MediaAssetLocation))
    }
    assert preferred == {"Alpha": True, "Bravo": True, "Charlie": False}  # Charlie isn't in "Mine"
    stop = one_action(admin, dispatched, "action.collection.prefer_location", scope="system",
                      collection_id=made["mine"], location_id=cloud, stop=True)  # fmt: skip
    assert stop["output"]["changed"] == 2
    db.execute(MediaAssetLocation.__table__.delete())
    db.commit()

    # moving a member to another storage provider keeps its identity: the collection still owns it
    before = admin.get(f"{BASE}/{made['mine']}/replication").json()["owned"]
    job = migrate(admin, db, {"selection": {"kind": "tracks", "ids": [str(audio["Alpha"].track_id)]},
                              "destination_location_id": cloud})  # fmt: skip
    assert job["state"] == "completed", job
    db.expire_all()
    moved = db.get(AudioFile, audio["Alpha"].id)
    assert moved is not None and moved.track_id == audio["Alpha"].track_id
    root = db.get(LibraryRoot, moved.library_root_id)
    assert root is not None and str(root.storage_location_id) == cloud
    requirement = db.scalar(select(CollectionRequirement).where(
        CollectionRequirement.collection_id == uuid.UUID(made["mine"]),
        CollectionRequirement.satisfied_track_id == audio["Alpha"].track_id))  # fmt: skip
    assert requirement is not None and requirement.satisfaction == "owned"
    assert admin.get(f"{BASE}/{made['mine']}/replication").json()["owned"] == before == 2
    assert audio["Alpha"].id in selection.resolve(db, {"kind": "collections", "ids": [made["mine"]]})
    assert collection_storage.primary_locations(db, [audio["Alpha"].track_id]) == {
        audio["Alpha"].track_id: uuid.UUID(cloud)}  # fmt: skip


def test_storage_nodes_take_a_collection(admin: ApiClient, moto_s3: str, db: Session, music_dir: Path,
                                         dispatched: list[Any]) -> None:  # fmt: skip
    made = _setup(admin, db, music_dir)
    cloud = s3_location(admin, moto_s3)["location"]["id"]
    step = one_action(admin, dispatched, "action.storage.replicate", scope="system", what="collection",
                      collection_id=made["shared"], location_id=cloud)  # fmt: skip
    assert step["state"] == "completed", step
    row = db.get(StorageReplicationJob, uuid.UUID(step["output"]["job_id"]))
    assert row is not None and row.selection == {"kind": "collections", "ids": [made["shared"]], "filters": None,
                                                 "all_files": False}  # fmt: skip
    gone = one_action(admin, dispatched, "action.storage.replicate", scope="system", what="collection",
                      collection_id=str(uuid.uuid4()), location_id=cloud)  # fmt: skip
    assert gone["error"]["code"] == "not_found"
    assert db.scalar(select(func.count()).select_from(Collection)) == 2
