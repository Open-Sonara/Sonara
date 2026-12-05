from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import ScheduledTask, SourceSyncRun
from sonara.providers.acquisition import youtube
from sonara.providers.acquisition.base import AcquisitionError, CollectionInfo
from sonara.services import subscriptions
from tests.helpers import ApiClient, login
from tests.integration.fakes import CHANNEL, PLAYLIST, V1, V2, V3, FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration

V4 = "ddddddddddd"
URL = f"https://www.youtube.com/playlist?list={PLAYLIST}"


def set_source(fake: FakeProvider, *ids: str) -> None:
    fake.collection = CollectionInfo(
        ref=youtube.playlist(PLAYLIST),
        title="Fresh Finds",
        uploader="Me",
        entries=[fake.media[i] for i in ids],
    )


def run_syncs(db: Session) -> list[str]:
    db.expire_all()
    ids = list(db.scalars(select(SourceSyncRun.id).where(SourceSyncRun.state == "queued")))
    return [subscriptions.run_sync(i) for i in ids]


def slots(api: ApiClient, playlist_id: str) -> list[str]:
    items = api.get(f"/api/v1/playlists/{playlist_id}/entries").json()["items"]
    return [e["track"]["title"] if e["track"] else f"<{e['unavailable_title']}>" for e in items]


@pytest.fixture
def catalog(fake: FakeProvider) -> FakeProvider:
    fake.add(V1, "Midnight City", uploader="M83 - Topic", artist="M83", track="Midnight City", duration_s=200)
    fake.add(V2, "Nova Lines - Afterglow", uploader="Nova Lines")
    fake.add(V3, "Kestrel - Low Tide (Official Audio)", uploader="Kestrel")
    fake.add(V4, "Aurora Fields - Paper Boats", uploader="Aurora Fields")
    return fake


def subscribe(api: ApiClient, **body: Any) -> dict[str, Any]:
    r = api.post("/api/v1/subscriptions", json={"url": URL, "name": "Fresh Finds", **body})
    assert r.status_code == 201, r.text
    return r.json()


def test_create_and_first_sync_mirrors_the_source(setup: dict[str, Any], catalog: FakeProvider, db: Session,
                                                   dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    set_source(catalog, V1, V2, V3)
    sub = subscribe(admin)
    assert sub["source_kind"] == "playlist"
    assert sub["next_sync_at"] is not None
    assert any(name == "subscriptions.sync" for name, _ in dispatched)
    task = db.scalar(select(ScheduledTask).where(ScheduledTask.entity_id == uuid.UUID(sub["id"])))
    assert task is not None
    assert task.interval_seconds == 86400

    assert run_syncs(db) == ["completed"]
    info = admin.get(f"/api/v1/subscriptions/{sub['id']}").json()
    assert info["counts"] == {"matched": 1, "unmatched": 2}
    assert info["last_success_at"] is not None
    assert slots(admin, sub["playlist_id"]) == ["Midnight City", "<Afterglow>", "<Low Tide>"]
    history = admin.get(f"/api/v1/subscriptions/{sub['id']}/history").json()["items"]
    assert (history[0]["trigger"], history[0]["added"], history[0]["matched"]) == ("created", 3, 1)

    # The source-managed playlist cannot be edited by hand.
    edit = admin.post(f"/api/v1/playlists/{sub['playlist_id']}/tracks", json={"track_ids": []})
    assert edit.status_code == 403


def test_changes_are_detected(setup: dict[str, Any], catalog: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    set_source(catalog, V1, V2, V3)
    sub = subscribe(admin)
    run_syncs(db)
    set_source(catalog, V4, V3, V1)  # V2 removed, V4 added at the top, V3/V1 swapped
    admin.post(f"/api/v1/subscriptions/{sub['id']}/sync")
    assert run_syncs(db) == ["completed"]
    run = admin.get(f"/api/v1/subscriptions/{sub['id']}/history").json()["items"][0]
    assert (run["trigger"], run["added"], run["removed"]) == ("manual", 1, 1)
    assert run["reordered"] >= 1
    assert slots(admin, sub["playlist_id"]) == ["<Paper Boats>", "<Low Tide>", "Midnight City"]
    removed = admin.get(f"/api/v1/subscriptions/{sub['id']}/entries", params={"status": "removed"}).json()[
        "items"
    ]
    assert [e["item_id"] for e in removed] == [V2]

    # Keep policy: items that left the source keep their slot (at the end); audio is never deleted.
    admin.patch(f"/api/v1/subscriptions/{sub['id']}", json={"removal_policy": "keep"})
    admin.post(f"/api/v1/subscriptions/{sub['id']}/sync")
    run_syncs(db)
    assert slots(admin, sub["playlist_id"])[-1] == "<Afterglow>"


def test_automatic_acquisition_fills_the_playlist(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "playlist", URL)
    set_source(catalog, V1, V2, V3)
    sub = subscribe(admin, acquisition_mode="automatic")
    run_syncs(db)
    acquiring = admin.get(
        f"/api/v1/subscriptions/{sub['id']}/entries", params={"status": "acquiring"}
    ).json()["items"]
    assert len(acquiring) == 2
    assert run_jobs(db) == ["completed", "completed"]
    assert slots(admin, sub["playlist_id"]) == ["Midnight City", "Afterglow", "Low Tide"]
    info = admin.get(f"/api/v1/subscriptions/{sub['id']}").json()
    assert info["counts"] == {"matched": 3}
    # Re-syncing never downloads again.
    admin.post(f"/api/v1/subscriptions/{sub['id']}/sync")
    run_syncs(db)
    assert sorted(catalog.acquired) == sorted([V2, V3])


def test_manual_approval_and_authorization(setup: dict[str, Any], catalog: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    set_source(catalog, V2)
    sub = subscribe(admin, acquisition_mode="manual_approval")
    run_syncs(db)
    [entry] = admin.get(f"/api/v1/subscriptions/{sub['id']}/entries").json()["items"]
    assert entry["status"] == "unmatched"
    assert "not authorized" in entry["message"]
    grant(admin, "channel", f"https://www.youtube.com/channel/{CHANNEL}")
    admin.post(f"/api/v1/subscriptions/{sub['id']}/sync")
    run_syncs(db)
    [entry] = admin.get(f"/api/v1/subscriptions/{sub['id']}/entries").json()["items"]
    assert entry["status"] == "awaiting_approval"
    job = admin.get(f"/api/v1/downloads/{entry['download_job_id']}").json()
    assert job["state"] == "awaiting_approval"
    admin.post(f"/api/v1/downloads/{job['id']}/approve")
    assert run_jobs(db) == ["completed"]
    [entry] = admin.get(f"/api/v1/subscriptions/{sub['id']}/entries").json()["items"]
    assert entry["status"] == "matched"


def test_unavailable_filtered_and_probable_duplicates(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    catalog.add("eeeeeeeeeee", "[Private video]", uploader=None)
    catalog.add("fffffffffff", "Long - Mix", duration_s=5000)
    catalog.add("ggggggggggg", "M83 - Midnight City", uploader="M83", duration_s=210)
    set_source(catalog, "eeeeeeeeeee", "fffffffffff", "ggggggggggg")
    sub = subscribe(admin, acquisition_mode="automatic", max_duration_s=3600)
    run_syncs(db)
    rows = {e["item_id"]: e for e in admin.get(f"/api/v1/subscriptions/{sub['id']}/entries").json()["items"]}
    assert rows["eeeeeeeeeee"]["status"] == "unavailable"
    assert rows["fffffffffff"]["status"] == "filtered"
    probable = rows["ggggggggggg"]
    assert probable["status"] == "unmatched"
    assert "similar track" in (probable["message"] or "")
    assert catalog.acquired == [], "probable local copies are never downloaded automatically"
    assert len(slots(admin, sub["playlist_id"])) == 2  # filtered items are not part of the playlist


def test_validation_and_permissions(app: Any, setup: dict[str, Any], catalog: FakeProvider) -> None:
    admin: ApiClient = setup["admin"]
    set_source(catalog, V1)
    subscribe(admin)
    assert admin.post("/api/v1/subscriptions", json={"url": URL}).status_code == 409
    assert admin.post("/api/v1/subscriptions", json={"url": f"https://youtu.be/{V1}"}).status_code == 422
    bad_cron = admin.post("/api/v1/subscriptions", json={"url": "https://www.youtube.com/@Other", "schedule": "custom",
                                                          "cron": "every tuesday"})  # fmt: skip
    assert bad_cron.status_code == 422
    admin.post("/api/v1/users", json={"username": "listener", "password": "listener-pass", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        user = login(c, "listener", "listener-pass")
        assert (
            user.get("/api/v1/subscriptions").json()["items"] == []
        )  # other users' subscriptions are private
        r = user.post("/api/v1/subscriptions", json={"url": URL, "acquisition_mode": "automatic"})
        assert r.status_code == 403
        assert user.post("/api/v1/subscriptions", json={"url": URL}).status_code == 201


def test_schedule_changes_snapshot_and_deletion(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    set_source(catalog, V1)
    sub = subscribe(admin, schedule="custom", cron="0 */6 * * *")
    task = db.scalar(select(ScheduledTask).where(ScheduledTask.entity_id == uuid.UUID(sub["id"])))
    assert task is not None
    assert task.cron == "0 */6 * * *"
    assert (
        admin.patch(f"/api/v1/subscriptions/{sub['id']}", json={"schedule": "hourly"}).json()["schedule"]
        == "hourly"
    )
    db.expire_all()
    task = db.scalar(select(ScheduledTask).where(ScheduledTask.entity_id == uuid.UUID(sub["id"])))
    assert task is not None
    assert task.interval_seconds == 3600
    manual = admin.patch(f"/api/v1/subscriptions/{sub['id']}", json={"schedule": "manual"}).json()
    assert manual["next_sync_at"] is None

    # A scheduled trigger runs the sync inline.
    assert subscriptions.run_scheduled(uuid.UUID(sub["id"])) in ("completed", "skipped")

    snap = admin.post(
        "/api/v1/subscriptions", json={"url": "https://www.youtube.com/@SnapshotOnly", "mode": "snapshot"}
    ).json()
    catalog.collection = CollectionInfo(ref=youtube.channel("@SnapshotOnly"), title="Snap", uploader=None,
                                        entries=[catalog.media[V1]])  # fmt: skip
    run_syncs(db)
    assert admin.get(f"/api/v1/subscriptions/{snap['id']}").json()["schedule"] == "manual"

    assert admin.delete(f"/api/v1/subscriptions/{sub['id']}").status_code == 204
    kept = admin.get(f"/api/v1/playlists/{sub['playlist_id']}").json()
    assert kept["kind"] == "custom", "the mirrored playlist is kept as an ordinary playlist"
    assert (
        admin.delete(f"/api/v1/subscriptions/{snap['id']}", params={"keep_playlist": "false"}).status_code
        == 204
    )
    assert admin.get(f"/api/v1/playlists/{snap['playlist_id']}").status_code == 404


def test_failed_sync_is_recorded(setup: dict[str, Any], catalog: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    set_source(catalog, V1)
    sub = subscribe(admin)

    def broken(ref: Any, *, limit: int) -> CollectionInfo:
        raise AcquisitionError("Unavailable: This playlist is private", "unavailable")

    catalog.enumerate = broken  # type: ignore[method-assign]
    assert run_syncs(db) == ["failed"]
    info = admin.get(f"/api/v1/subscriptions/{sub['id']}").json()
    assert "private" in info["last_error"]
    assert admin.get(f"/api/v1/subscriptions/{sub['id']}/history").json()["items"][0]["state"] == "failed"


def test_subscribe_and_authorize_in_one_step(
    app: Any, setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    set_source(catalog, V2)
    sub = subscribe(admin, acquisition_mode="automatic", authorize_source=True)
    sources = admin.get("/api/v1/acquisition/sources").json()["items"]
    assert [(s["scope_type"], s["scope_value"]) for s in sources] == [("playlist", PLAYLIST)]
    run_syncs(db)
    assert run_jobs(db) == ["completed"]
    assert slots(admin, sub["playlist_id"]) == ["Afterglow"]
    admin.post(
        "/api/v1/users",
        json={"username": "curator2", "password": "curator2-pass", "roles": ["library_manager"]},
    )
    with TestClient(app, base_url="http://testserver") as c:
        curator = login(c, "curator2", "curator2-pass")
        r = curator.post(
            "/api/v1/subscriptions",
            json={"url": "https://www.youtube.com/@Another", "authorize_source": True},
        )
        assert r.status_code == 403  # library managers cannot grant download authorization


def test_clearing_the_download_list_requeues_missing_entries_once(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "playlist", URL)
    set_source(catalog, V1, V2, V3)
    sub = subscribe(admin, acquisition_mode="automatic")
    run_syncs(db)
    assert len(admin.get("/api/v1/downloads").json()["items"]) == 2
    assert admin.post("/api/v1/downloads/clear-all").status_code == 204
    assert admin.get("/api/v1/downloads").json()["items"] == []
    # The next sync asks again for what's still missing: one download per track, however often it syncs.
    for _ in range(2):
        admin.post(f"/api/v1/subscriptions/{sub['id']}/sync")
        run_syncs(db)
    assert len(admin.get("/api/v1/downloads").json()["items"]) == 2
    assert run_jobs(db) == ["completed", "completed"]
    assert slots(admin, sub["playlist_id"]) == ["Midnight City", "Afterglow", "Low Tide"]


def test_playlist_can_hide_tracks_not_in_the_library(
    setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "playlist", URL)
    set_source(catalog, V1, V2, V3)
    sub = subscribe(admin, acquisition_mode="automatic")
    run_syncs(db)

    def titles(**params: Any) -> list[str | None]:
        items = admin.get(f"/api/v1/playlists/{sub['playlist_id']}/entries", params=params).json()["items"]
        return [(e["track"] or {}).get("title") or e["unavailable_title"] for e in items]

    assert len(titles()) == 3  # two slots wait for their download
    for sort in ("position", "title"):
        assert titles(available=True, sort=sort) == ["Midnight City"]
    assert run_jobs(db) == ["completed", "completed"]
    assert titles(available=True) == ["Midnight City", "Afterglow", "Low Tide"]


def test_syncing_links_the_entries_videos(setup: dict[str, Any], catalog: FakeProvider, db: Session) -> None:
    from sonara.models import MusicVideo, Track, TrackVideoLink

    admin: ApiClient = setup["admin"]
    grant(admin, "playlist", URL)
    catalog.add(V1, "Midnight City", uploader="M83", artist="M83", track="Midnight City", duration_s=200)
    set_source(catalog, V1, V2)
    sub = subscribe(admin, acquisition_mode="automatic")
    run_syncs(db)
    assert run_jobs(db) == ["completed"]
    # Downloaded before Sonara linked videos, as older subscriptions were.
    db.execute(TrackVideoLink.__table__.delete())
    db.commit()
    assert admin.post(f"/api/v1/subscriptions/{sub['id']}/sync").status_code == 202
    assert run_syncs(db) == ["completed"]
    history = admin.get(f"/api/v1/subscriptions/{sub['id']}/history").json()["items"]
    assert history[0]["videos_linked"] == 2
    db.expire_all()
    rows = db.execute(
        select(Track.title, MusicVideo.source_ref, TrackVideoLink.status, TrackVideoLink.same_recording)
        .join(TrackVideoLink, TrackVideoLink.track_id == Track.id)
        .join(MusicVideo, MusicVideo.id == TrackVideoLink.video_id)
    ).all()
    # The download plays its video in sync; the song matched in the library gets its video as another recording.
    assert sorted(tuple(r) for r in rows) == [
        ("Afterglow", V2, "confirmed", True),
        ("Midnight City", V1, "confirmed", False),
    ]
    admin.post(f"/api/v1/subscriptions/{sub['id']}/sync")
    run_syncs(db)
    assert admin.get(f"/api/v1/subscriptions/{sub['id']}/history").json()["items"][0]["videos_linked"] == 0


def test_default_schedule_apply_to_all_and_sync_all(
    app: Any, setup: dict[str, Any], catalog: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    set_source(catalog, V1, V2)
    # (no monitoring profile with playlist behaviours chosen: nothing more for new subscriptions)
    assert admin.get("/api/v1/subscriptions/defaults").json() == {"schedule": "daily", "cron": None, "behaviours": [],
                                                                  "acquisition_mode": None}  # fmt: skip
    first = subscribe(admin)
    assert first["schedule"] == "daily"
    # A default for new subscriptions (Settings → Subscriptions); custom needs a cron expression.
    cfg = admin.get("/api/v1/settings/subscriptions").json()
    bad = admin.put("/api/v1/settings/subscriptions", json={**cfg, "default_schedule": "custom"})
    assert bad.status_code == 422
    assert (
        admin.put("/api/v1/settings/subscriptions", json={**cfg, "default_schedule": "hourly"}).status_code
        == 200
    )
    r = admin.post(
        "/api/v1/subscriptions", json={"url": f"https://www.youtube.com/channel/{CHANNEL}", "name": "Chan"}
    )
    assert r.status_code == 201, r.text
    second = r.json()
    assert second["schedule"] == "hourly"
    task = db.scalar(select(ScheduledTask).where(ScheduledTask.entity_id == uuid.UUID(second["id"])))
    assert task is not None and task.interval_seconds == 3600
    # Apply a schedule to every subscription.
    applied = admin.post(
        "/api/v1/subscriptions/apply-schedule", json={"schedule": "custom", "cron": "0 */6 * * *"}
    )
    assert applied.status_code == 200 and applied.json() == {"updated": 2}
    db.expire_all()
    for sub in admin.get("/api/v1/subscriptions").json()["items"]:
        assert (sub["schedule"], sub["cron"]) == ("custom", "0 */6 * * *")
    tasks = list(db.scalars(select(ScheduledTask).where(ScheduledTask.task_name == subscriptions.TASK_NAME)))
    assert len(tasks) == 2 and all(t.cron == "0 */6 * * *" for t in tasks)
    assert admin.post("/api/v1/subscriptions/apply-schedule", json={"schedule": "custom"}).status_code == 422
    # Check them all now: the first syncs from creation are still queued, so nothing new is queued twice.
    run_syncs(db)
    synced = admin.post("/api/v1/subscriptions/sync-all")
    assert synced.status_code == 202 and synced.json() == {"queued": 2, "running": 0}
    assert admin.post("/api/v1/subscriptions/sync-all").json() == {"queued": 0, "running": 2}
    # Only administrators apply a schedule to everyone's subscriptions.
    admin.post(
        "/api/v1/users", json={"username": "sub-user", "password": "sub-user-password", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        user = login(c, "sub-user", "sub-user-password")
        assert (
            user.post("/api/v1/subscriptions/apply-schedule", json={"schedule": "daily"}).status_code == 403
        )
        assert user.get("/api/v1/subscriptions/defaults").json()["schedule"] == "hourly"
