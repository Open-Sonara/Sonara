"""Sonara Storage routing: rules API and validation, the field catalogue, place rules (priority, lossless before
audio, unusable locations skipped), choose_root creating a managed root, on-import replication, previews and
"run now", and local-only content folders."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    MediaAssetLocation,
    StorageReplicationJob,
    Track,
    UserTrackStatistics,
)
from sonara.services.storage import health, media, routing
from sonara.services.storage.jobs import common, migration, replication
from sonara.services.storage.routing import RouteContext
from tests.helpers import complete_setup
from tests.integration.storage_jobs_helpers import API, files, library, location
from tests.storage_helpers import create_local_location, s3_location, test_and_enable

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)


def _rule(admin: Any, expect: int = 201, **body: Any) -> dict[str, Any]:
    payload = {"name": f"Rule {uuid.uuid4().hex[:6]}", "action": "place", "content_type": "audio", **body}
    r = admin.post(f"{API}/rules", json=payload)
    assert r.status_code == expect, r.text
    return dict(r.json())


def test_field_catalogue_and_rule_validation(admin: Any, moto_s3: str, db: Session, music_dir: Path) -> None:
    fields = {f["id"]: f for f in admin.get(f"{API}/rules/fields").json()["items"]}
    assert {"format", "bitrate_kbps", "size_bytes", "lossless", "genre", "artist", "album", "library", "version_type",
            "play_count", "last_played_at", "favorite", "tags", "age_days", "location_free_bytes"} <= set(fields)  # fmt: skip
    assert fields["last_played_at"]["type"] == "date" and fields["last_played_at"]["ops"][:2] == ["not_in_last",
                                                                                                    "in_last"]  # fmt: skip
    assert fields["size_bytes"]["type"] == "bytes" and "gt" in fields["size_bytes"]["ops"]
    assert {"value": "flac", "label": "FLAC"} in fields["format"]["options"]
    cloud = s3_location(admin, moto_s3)["location"]
    rule = _rule(admin, location_id=cloud["id"], conditions={"all": [{"field": "format", "op": "in",
                                                                       "value": ["flac", "alac"]}]})  # fmt: skip
    assert rule["location"]["id"] == cloud["id"] and rule["schedule"] is None and rule["options"] == {}
    listed = admin.get(f"{API}/rules").json()["items"]
    assert [r["id"] for r in listed] == [rule["id"]]
    for bad in ({"field": "nope", "op": "eq", "value": 1}, {"field": "size_bytes", "op": "contains", "value": 1},
                {"field": "last_played_at", "op": "in_last", "value": "soon"},
                {"field": "size_bytes", "op": "gt", "value": "big"}):  # fmt: skip
        r = admin.post(f"{API}/rules", json={"name": "Bad", "action": "place", "content_type": "audio",
                                             "location_id": cloud["id"], "conditions": bad})  # fmt: skip
        assert r.status_code == 422, bad
    # local-only content can't go to S3; migrate rules need a schedule; delete_source only for migrate rules
    _rule(admin, 422, content_type="transcode_cache", location_id=cloud["id"])
    _rule(admin, 422, action="migrate", location_id=cloud["id"])
    _rule(admin, 422, action="replicate", schedule="on_import", location_id=cloud["id"],
          options={"delete_source": True})  # fmt: skip
    replicate = _rule(admin, action="replicate", schedule="on_import", location_id=cloud["id"])
    assert replicate["role"] == "replica"
    r = admin.patch(f"{API}/rules/{rule['id']}", json={"enabled": False, "priority": 5})
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["priority"] == 5
    assert admin.delete(f"{API}/rules/{rule['id']}").status_code == 204
    assert admin.get(f"{API}/rules/{rule['id']}").status_code in (404, 405)


def test_place_rules_priority_lossless_and_unusable_locations(admin: Any, moto_s3: str, db: Session) -> None:
    made = [s3_location(admin, moto_s3) for _ in range(3)]
    first, second, lossless = (location(db, m["location"]["id"]) for m in made)
    _rule(admin, location_id=str(second.id), priority=20)
    _rule(admin, location_id=str(first.id), priority=10,
          conditions={"field": "genre", "op": "contains", "value": "Jazz"})  # fmt: skip
    _rule(admin, content_type="lossless", location_id=str(lossless.id), priority=500)
    routing.invalidate()
    jazz = RouteContext(content_type="audio", genres=["jazz"], size_bytes=10)
    rock = RouteContext(content_type="audio", genres=["Rock"], size_bytes=10)
    flac = RouteContext(content_type="lossless", lossless=True, genres=["Jazz"], size_bytes=10)
    assert routing.choose_location(db, jazz, default=None) == first  # priority 10 first, and it matches
    assert routing.choose_location(db, rock, default=None) == second
    assert routing.choose_location(db, flac, default=None) == lossless  # lossless rules before audio rules
    assert routing.choose_location(db, RouteContext(content_type="video"), default=None) is None

    health.record_failure(first.id, "down", policy=health.Policy(threshold=1))
    assert health.is_open(first.id)
    assert routing.choose_location(db, jazz, default=None) == second  # unhealthy: skipped
    health.reset(first.id)
    first.quota_bytes, first.used_bytes = 100, 95
    db.commit()
    assert routing.choose_location(db, jazz, default=None) == second  # full: skipped
    first.quota_bytes, first.media_types = None, ["video"]
    db.commit()
    assert routing.choose_location(db, jazz, default=None) == second  # doesn't take audio
    second.enabled = False
    db.commit()
    assert routing.choose_location(db, rock, default=None) is None


def test_choose_root_creates_a_managed_root(admin: Any, moto_s3: str, db: Session, music_dir: Path) -> None:
    default = library(admin, db, music_dir / "lib", [{"file": "a.mp3"}])
    cloud = location(db, s3_location(admin, moto_s3)["location"]["id"])
    _rule(admin, content_type="lossless", location_id=str(cloud.id))
    routing.invalidate()
    assert routing.choose_root(db, RouteContext(content_type="audio"), default=default) == default
    root = routing.choose_root(db, RouteContext(content_type="lossless", lossless=True), default=default)
    db.commit()
    assert root != default and root.managed and not root.read_only and media.is_remote_root(root)
    assert root.storage_location_id == cloud.id and location(db, cloud.id).purpose == "library"
    assert (
        routing.choose_root(db, RouteContext(content_type="lossless"), default=default).id == root.id
    )  # reused

    folder = music_dir / "fast"
    folder.mkdir()
    local = create_local_location(admin, str(folder))
    test_and_enable(admin, local["id"])
    _rule(admin, content_type="archived", location_id=local["id"])
    routing.invalidate()
    archived = routing.choose_root(db, RouteContext(content_type="archived"), default=default)
    db.commit()
    assert archived.path == str(folder.resolve()) and archived.managed


def test_after_import_batches_into_one_replication_job(admin: Any, moto_s3: str, db: Session,
                                                       music_dir: Path) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", [{"file": "a.mp3", "genre": "Jazz"}, {"file": "b.mp3"},
                                                  {"file": "c.mp3", "genre": "Jazz"}])  # fmt: skip
    cloud = s3_location(admin, moto_s3)
    _rule(admin, action="replicate", schedule="on_import", location_id=cloud["location"]["id"], role="backup",
          conditions={"field": "genre", "op": "contains", "value": "jazz"})  # fmt: skip
    routing.invalidate()
    tracks_before = db.scalar(select(func.count()).select_from(Track))
    for audio in files(db, root):
        routing.after_import(db, audio)
    db.commit()
    jobs = list(db.scalars(select(StorageReplicationJob)))
    assert len(jobs) == 1 and jobs[0].trigger == "on_import" and jobs[0].state == "scheduled"
    assert jobs[0].items_total == 2 and jobs[0].role == "backup"
    jobs[0].schedule_at = utcnow()
    db.commit()
    assert common.reconcile(db) == 1  # due: started
    db.commit()
    assert replication.run(jobs[0].id) == "completed"
    db.expire_all()
    copies = list(db.scalars(select(MediaAssetLocation)))
    assert len(copies) == 2 and {c.role for c in copies} == {"backup"} and all(c.verify_ok for c in copies)
    assert db.scalar(select(func.count()).select_from(Track)) == tracks_before
    assert db.scalar(select(func.count()).select_from(AudioFile)) == 3
    # the next import starts a new job (the last one finished)
    routing.after_import(db, files(db, root)[0])
    db.commit()
    assert (
        db.scalar(select(func.count()).select_from(StorageReplicationJob)) == 1
    )  # it has a copy there already
    routing.after_import(db, files(db, root)[1])
    db.commit()
    assert (
        db.scalar(select(func.count()).select_from(StorageReplicationJob)) == 1
    )  # not Jazz: no rule matches


def test_conditions_on_location_tier_free_space_and_listening(admin: Any, moto_s3: str, db: Session,
                                                              music_dir: Path) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", [{"file": "a.mp3", "artist": "Nova"}, {"file": "b.mp3"}])
    cloud = location(db, s3_location(admin, moto_s3, quota_bytes=10**9)["location"]["id"])
    a, b = files(db, root)
    me = admin.get("/api/v1/auth/me").json()
    db.add(UserTrackStatistics(user_id=uuid.UUID(me.get("user", me)["id"]), track_id=a.track_id, play_count=7,
                               last_played_at=utcnow()))  # fmt: skip
    db.commit()
    contexts = routing.contexts_for(db, [a, b])
    assert contexts[a.id].play_count == 7 and contexts[b.id].play_count == 0
    assert contexts[a.id].artists == ["Nova"] and contexts[a.id].last_played_at is not None
    evaluator = routing.Evaluator(db)
    here = str(root.storage_location_id)
    assert evaluator.matches({"field": "location", "op": "eq", "value": here}, contexts[a.id])
    assert evaluator.matches({"field": "tier", "op": "eq", "value": "hot"}, contexts[a.id])
    assert evaluator.matches({"field": "location_free_bytes", "op": "gt", "value": 10**8}, contexts[a.id],
                             destination=cloud)  # fmt: skip
    assert not evaluator.matches({"field": "location_free_bytes", "op": "gt", "value": 10**10}, contexts[a.id],
                                 destination=cloud)  # fmt: skip
    month = {"field": "last_played_at", "op": "not_in_last", "value": 30 * 86400}
    assert [x.id for x in (a, b) if evaluator.matches(month, contexts[x.id])] == [b.id]
    assert evaluator.matches({"field": "age_days", "op": "lt", "value": 1}, contexts[b.id])
    assert evaluator.matches({"field": "added_at", "op": "in_last", "value": "1d"}, contexts[b.id])


def test_preview_and_run_a_rule(admin: Any, moto_s3: str, db: Session, music_dir: Path) -> None:
    root = library(admin, db, music_dir / "lib", [{"file": "a.mp3", "title": "Old"}, {"file": "b.mp3"}])
    cold = s3_location(admin, moto_s3)["location"]
    rule = {"name": "Cold", "action": "migrate", "content_type": "audio", "location_id": cold["id"],
            "schedule": "daily", "conditions": {"field": "album", "op": "eq", "value": "album"}}  # fmt: skip
    preview = admin.post(f"{API}/rules/preview", json={"rule": rule})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["matches"] == 2 and body["bytes"] == sum(a.size_bytes for a in files(db, root))
    assert body["sample"][0]["from"]["id"] == str(root.storage_location_id)
    saved = _rule(admin, **rule)
    assert admin.post(f"{API}/rules/preview", json={"rule_id": saved["id"]}).json()["matches"] == 2
    assert admin.post(f"{API}/rules/preview", json={}).status_code == 422
    run = admin.post(f"{API}/rules/{saved['id']}/run")
    assert run.status_code == 200 and run.json()["kind"] == "migration"
    assert admin.post(f"{API}/rules/{saved['id']}/run").status_code == 409  # still running
    job_id = uuid.UUID(run.json()["job_id"])
    assert migration.estimate(job_id) == "running"  # a rule's job starts by itself
    assert migration.run(job_id) == "completed"
    db.expire_all()
    assert files(db, root) == []
    placement = _rule(admin, location_id=cold["id"])
    assert admin.post(f"{API}/rules/{placement['id']}/run").status_code == 409


def test_local_only_content_folders(admin: Any, db: Session, music_dir: Path, tmp_path: Path) -> None:
    default = tmp_path / "default"
    assert routing.local_dir(db, "acquisition_temp", default=default) == default
    folder = music_dir / "ssd"
    folder.mkdir()
    local = create_local_location(admin, str(folder))
    test_and_enable(admin, local["id"])
    _rule(admin, content_type="acquisition_temp", location_id=local["id"])
    _rule(admin, content_type="transcode_cache", location_id=local["id"])
    routing.invalidate()
    assert routing.local_dir(db, "acquisition_temp", default=default) == folder.resolve() / "acquisition-temp"
    from sonara.services.library import transcode

    assert transcode.cache_dir() == folder.resolve() / "transcode-cache"
    with pytest.raises(ValueError, match="local-only"):
        routing.local_dir(db, "audio", default=default)
