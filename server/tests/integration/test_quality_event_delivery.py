"""Sonara Quality (Phase 36): what its events and notifications say and who receives them. Every notification names
its event and severity (so each person's threshold and digest apply), bulk scans say what they found once, a
candidate is announced as an upgrade or a fallback (never both), upgrades say whether the new file became the
preferred one, backup failures carry a code, quota notices are throttled, cleanups and deletions are announced, and
Quality's events reach webhooks and personal workflows only for people who may use Quality."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioBackup,
    AudioFile,
    FlowWorkflow,
    Notification,
    QualityHistory,
    Role,
    RolePermission,
    StorageLocation,
    User,
    WebhookSubscription,
)
from sonara.services import hooks
from sonara.services.flow import intake
from sonara.services.flow.nodes import get as node_type
from sonara.services.modules.manifest import HOOK_EVENTS
from sonara.services.quality import analysis, backups
from sonara.services.quality.base import QualityConflict
from sonara.services.storage import routing
from tests import quality_upgrade_stubs as stubs
from tests.audio import truncate_file
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.fakes import V2
from tests.integration.test_quality_analysis import _audio, _flac, _library, _run, needs_ffmpeg
from tests.integration.test_quality_analysis import events as events  # the fixtures these tests share
from tests.integration.test_quality_lifecycle import (
    Lab,
    _admin,
    _candidate,
    _drive,
    _events,
    _settings,
    _start,
)
from tests.integration.test_quality_lifecycle import lab as lab
from tests.integration.test_quality_lifecycle import seams as seams
from tests.integration.test_quality_upgrades import OPUS, TITLE, Search, _file, _rows, video
from tests.integration.test_quality_upgrades import _run as _search
from tests.integration.test_quality_upgrades import seen as seen
from tests.integration.test_quality_upgrades import world as world

pytestmark = pytest.mark.integration
API = "/api/v1"


def _notes(db: Session, user: User | None = None) -> list[Notification]:
    db.expire_all()
    query = select(Notification).where(Notification.category == "quality")
    if user is not None:
        query = query.where(Notification.user_id == user.id)
    return list(db.scalars(query.order_by(Notification.created_at, Notification.id)))


def _manager(client: TestClient, admin: ApiClient, name: str) -> tuple[ApiClient, uuid.UUID]:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                         "display_name": name.title(), "roles": ["library_manager"]})  # fmt: skip
    assert r.status_code == 201, r.text
    api = login(TestClient(client.app, base_url="http://testserver"), name, f"{name}-password-1")
    return api, uuid.UUID(r.json()["id"])


def _person(db: Session, user_id: uuid.UUID) -> User:
    db.expire_all()
    user = db.get(User, user_id)
    assert user is not None
    return user


def _without(db: Session, permission: str) -> Role:
    role = db.scalar(select(Role).where(Role.code == "user"))
    assert role is not None
    db.execute(delete(RolePermission).where(RolePermission.role_id == role.id,
                                            RolePermission.permission_code == permission))  # fmt: skip
    db.commit()
    db.expire_all()
    return role


def _restore(db: Session, role: Role, permission: str) -> None:
    db.rollback()  # roles are seed data the database cleanup keeps: put the grant back
    db.add(RolePermission(role_id=role.id, permission_code=permission))
    db.commit()
    db.expire_all()


def _verified_backup(lab: Lab, db: Session) -> AudioBackup:
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    backup = db.scalar(select(AudioBackup).where(AudioBackup.state == "verified"))
    assert backup is not None
    return backup


# --- notifications: event, severity, thresholds, digests (finding 2) ----------------------------------------------


def test_every_sender_names_its_event_and_each_persons_threshold_applies(
    lab: Lab, db: Session, client: TestClient
) -> None:
    admin = _admin(db)
    lee_api, lee_id = _manager(client, lab.admin, "lee")
    r = lee_api.put(f"{API}/quality/notifications", json={"min_severity": "error"})
    assert r.status_code == 200 and r.json()["min_severity"] == "error"

    # the starter hears about the upgrade they started (info)
    backup = _verified_backup(lab, db)
    finished = [n for n in _notes(db, admin) if n.title == "Upgrade finished"]
    assert len(finished) == 1
    assert finished[0].data["event"] == "quality.upgrade_completed" and finished[0].data["severity"] == "info"
    assert finished[0].data["track_id"] == str(lab.track_id) and finished[0].data["kind"] == "quality"

    # a backup that fails its check (error): every manager, whatever their threshold
    target = lab.backup_dir / str(backup.object_key)
    data = bytearray(target.read_bytes())
    data[-10] ^= 0xFF
    target.write_bytes(bytes(data))
    verify = lab.admin.post(f"{API}/quality/backups/{backup.id}/verify")
    assert verify.status_code == 202, verify.text
    assert _drive(db, uuid.UUID(verify.json()["job"]["id"])).result["failed"] == 1
    for person in (admin, _person(db, lee_id)):
        failed = [n for n in _notes(db, person) if n.data.get("event") == "quality.backup_failed"]
        assert len(failed) == 1 and failed[0].data["severity"] == "error", person.username
        assert failed[0].data["track_id"] == str(lab.track_id)

    # backups expiring soon (warning): below Lee's threshold, so only the admin gets it
    second = _drive(db, _start(db, _candidate(db, lab.track_id, V2)).id)
    assert second.state == "completed", second.error
    fresh = db.scalar(select(AudioBackup).where(AudioBackup.state == "verified"))
    assert fresh is not None
    fresh.retain_until = utcnow() + timedelta(days=2)
    db.commit()
    _settings(db, backup_maintenance_enabled=True)
    assert backups.run(db)["expiring"] >= 1
    db.commit()
    expiring = [n for n in _notes(db, admin) if n.data.get("event") == "quality.backup_expiring"]
    assert len(expiring) == 1 and expiring[0].data["severity"] == "warning"
    assert not [
        n for n in _notes(db, _person(db, lee_id)) if n.data.get("event") == "quality.backup_expiring"
    ]
    assert all("severity" in n.data for n in _notes(db))  # no quality notification without a severity


def test_a_digest_holds_only_what_it_summarizes(lab: Lab, db: Session) -> None:
    """While the admin gets Quality as a daily digest, the restore they started is held (the digest counts restores
    from the history) and a wait for a backup location, which no event names, still arrives at once."""
    admin = _admin(db)
    _verified_backup(lab, db)
    _settings(db, digest_frequency="daily")
    r = lab.admin.put(f"{API}/quality/notifications", json={"frequency": "daily"})
    assert r.status_code == 200 and r.json()["frequency"] == "daily"
    before = len(_notes(db, admin))

    rollback = lab.admin.post(f"{API}/tracks/{lab.track_id}/quality/rollback", json={})
    assert rollback.status_code == 202, rollback.text
    job = _drive(db, uuid.UUID(rollback.json()["job"]["id"]))
    assert job.state == "completed", job.error
    assert len(_notes(db, admin)) == before  # held for the digest
    assert db.scalar(select(func.count()).select_from(QualityHistory)
                     .where(QualityHistory.action == "rollback_completed")) == 1  # fmt: skip

    db.execute(text("DELETE FROM storage_routing_rules"))
    db.commit()
    routing.invalidate()
    waiting = _drive(db, _start(db, _candidate(db, lab.track_id, V2)).id)
    assert waiting.state == "waiting" and waiting.waiting_for == "backup_location"
    sent = [n for n in _notes(db, admin) if n.title == "An upgrade is waiting for a backup location"]
    assert len(sent) == 1
    assert "event" not in sent[0].data and sent[0].data["severity"] == "warning"


# --- backup failures, quota notices, cleanups and deletions (findings 9, 16, 17) ----------------------------------


def test_backup_failures_carry_a_code_and_backups_that_cant_be_made_are_said_once(
    lab: Lab, db: Session
) -> None:
    audio = db.get(AudioFile, lab.audio_id)
    assert audio is not None
    db.execute(text("DELETE FROM storage_routing_rules"))
    db.commit()
    routing.invalidate()
    for _ in range(2):
        with pytest.raises(QualityConflict) as caught:
            backups.create(db, audio)
        assert caught.value.details["reason"] == "no_backup_location"
        db.rollback()
    (failed,) = _events(lab, "quality.backup_failed")  # once a day per file: the upgrade tries again
    assert failed["reason"] == "no_backup_location" and failed["backup_id"] is None
    assert failed["audio_file_id"] == str(audio.id) and "backup location" in failed["message"]
    assert not [n for n in _notes(db) if n.data.get("event") == "quality.backup_failed"]  # nothing to count

    # a full location: no_capacity, and the quota notice once a day per location
    db.execute(text("DELETE FROM storage_routing_rules"))
    from sonara.models import StorageRoutingRule

    db.add(StorageRoutingRule(name="Backups", action="place", content_type="audio_backups",
                              location_id=lab.location_id, priority=0, enabled=True))  # fmt: skip
    location = db.get(StorageLocation, lab.location_id)
    assert location is not None
    location.quota_bytes, location.used_bytes = 1000, 990
    db.commit()
    routing.invalidate()
    for _ in range(2):
        with pytest.raises(QualityConflict) as caught:
            backups.create(db, audio)
        assert caught.value.details["reason"] == "no_capacity"
        db.rollback()
    assert [p["reason"] for p in _events(lab, "quality.backup_failed")] == [
        "no_backup_location",
        "no_capacity",
    ]
    assert len(_events(lab, "quality.backup_quota_reached")) == 1
    quota = [n for n in _notes(db) if n.data.get("event") == "quality.backup_quota_reached"]
    assert len(quota) == 1 and quota[0].count == 1 and quota[0].data["severity"] == "error"

    # a copy that was made and fails its check: a code, and the words in message
    location.quota_bytes, location.used_bytes = None, 0
    db.commit()
    backup = _verified_backup(lab, db)
    (lab.backup_dir / str(backup.object_key)).unlink()
    verify = lab.admin.post(f"{API}/quality/backups/{backup.id}/verify")
    assert verify.status_code == 202, verify.text
    _drive(db, uuid.UUID(verify.json()["job"]["id"]))
    last = _events(lab, "quality.backup_failed")[-1]
    assert last["backup_id"] == str(backup.id) and last["reason"] == "missing" and last["message"]
    entry = db.scalar(select(QualityHistory).where(QualityHistory.action == "backup_failed"))
    assert entry is not None and entry.details["code"] == "missing" and entry.details["reason"]
    assert all(p["reason"] in backups.FAILURE_REASONS for p in _events(lab, "quality.backup_failed"))


def test_expiry_cleanups_and_deletions_say_why(lab: Lab, db: Session) -> None:
    backup = _verified_backup(lab, db)
    _settings(db, backup_maintenance_enabled=True)
    backup.retain_until = utcnow() - timedelta(minutes=1)
    db.commit()
    assert backups.run(db)["expired"] == 1
    db.commit()
    assert _events(lab, "quality.backup_expired")[-1] | {"backup_ids": None} == {
        "count": 1,
        "backup_ids": None,
        "deleted": False,
        "reason": "expired",
    }
    r = lab.admin.post(f"{API}/quality/backups/cleanup-preview", json={"filters": {}})
    assert r.status_code == 202, r.text
    preview = _drive(db, uuid.UUID(r.json()["job"]["id"]))
    confirm = lab.admin.post(f"{API}/quality/jobs/{preview.id}/confirm")
    assert confirm.status_code == 202, confirm.text
    assert _drive(db, uuid.UUID(confirm.json()["job"]["id"])).result["deleted"] == 1
    cleaned = _events(lab, "quality.backup_expired")[-1]
    assert (cleaned["deleted"], cleaned["reason"], cleaned["backup_ids"]) == (
        True,
        "cleanup",
        [str(backup.id)],
    )

    # deleting one backup by hand is announced too
    second = _drive(db, _start(db, _candidate(db, lab.track_id, V2)).id)
    assert second.state == "completed", second.error
    other = db.scalar(select(AudioBackup).where(AudioBackup.state == "verified"))
    assert other is not None
    r = lab.admin.delete(f"{API}/quality/backups/{other.id}", params={"confirm": "true"})
    assert r.status_code == 204, r.text
    deleted = _events(lab, "quality.backup_expired")[-1]
    assert deleted == {"count": 1, "backup_ids": [str(other.id)], "deleted": True, "reason": "deleted"}


# --- upgrades: promoted (finding 13) ------------------------------------------------------------------------------


def test_upgrade_completed_says_whether_the_new_file_is_preferred(lab: Lab, db: Session) -> None:
    job = _drive(db, _start(db, _candidate(db, lab.track_id), strategy="never_replace").id)
    assert job.state == "completed" and not job.result["promoted"], job.error
    (kept,) = _events(lab, "quality.upgrade_completed")
    assert kept["promoted"] is False and kept["strategy"] == "never_replace"
    job = _drive(db, _start(db, _candidate(db, lab.track_id, V2)).id)
    assert job.state == "completed" and job.result["promoted"], job.error
    assert _events(lab, "quality.upgrade_completed")[-1]["promoted"] is True


# --- upgrade or fallback, never both (finding 12) -----------------------------------------------------------------


@pytest.mark.parametrize("mode", ["temporary", "ask"])
def test_a_fallback_candidate_is_announced_as_a_fallback_only(world: dict[str, Any], db: Session,
                                                               monkeypatch: pytest.MonkeyPatch,
                                                               seen: list[tuple[str, dict[str, Any]]],
                                                               mode: str) -> None:  # fmt: skip
    stubs.install(monkeypatch, mode)
    search = Search(monkeypatch)
    search.results["youtube"] = [video("officialvid", TITLE, score=100)]
    search.formats["https://www.youtube.com/watch?v=officialvid"] = OPUS
    _search(db, world["track"])
    (row,) = _rows(db, world["track"])
    names = [e for e, _ in seen]
    assert names.count("quality.fallback_available") == 1
    assert "quality.upgrade_available" not in names
    assert names.count("quality.approval_required") == (1 if mode == "ask" else 0)
    assert next(p for e, p in seen if e == "quality.fallback_available")["candidate_id"] == str(row.id)


def test_library_candidates_announce_fallbacks_and_upgrades_too(world: dict[str, Any], db: Session,
                                                                 monkeypatch: pytest.MonkeyPatch,
                                                                 seen: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    Search(monkeypatch)  # no provider finds anything
    track = world["track"]
    opus = _file(db, world["root"], track, "night-drive.opus", codec="opus", bitrate=160)
    db.commit()
    _search(db, track)
    fallback = [p for e, p in seen if e == "quality.fallback_available"]
    assert [p["tier_kind"] for p in fallback] == ["acceptable"]
    row = next(r for r in _rows(db, track) if r.audio_file_id == opus.id)
    assert row.source in ("library", "duplicate") and fallback[0]["candidate_id"] == str(row.id)
    assert not [e for e, _ in seen if e == "quality.upgrade_available"]

    # a lossless copy arrives: something preferred is offered, so each new candidate is an upgrade
    seen.clear()
    flac = _file(db, world["root"], track, "night-drive.flac", codec="flac", bitrate=900, lossless=True)
    db.commit()
    _search(db, track)
    announced = [p for e, p in seen if e == "quality.upgrade_available"]
    assert [p["tier_key"] for p in announced] == ["lossless"]
    assert announced[0]["candidate_id"] == str(
        next(r.id for r in _rows(db, track) if r.audio_file_id == flac.id)
    )
    assert not [e for e, _ in seen if e == "quality.fallback_available"]


# --- bulk scans: one event, one notification (finding 11) ---------------------------------------------------------


@needs_ffmpeg
def test_scans_say_what_they_found_once(client: TestClient, db: Session, music_dir: Path,
                                        events: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    admin = complete_setup(client)
    _flac(music_dir / "good.flac", title="Good", seconds=8)
    truncate_file(_flac(music_dir / "cut-a.flac", title="Cut A", seconds=16), 0.4)
    truncate_file(_flac(music_dir / "cut-b.flac", title="Cut B", seconds=16), 0.4)
    _flac(music_dir / "lossy-a.flac", title="Lossy A", lossy=True)
    _flac(music_dir / "lossy-b.flac", title="Lossy B", lossy=True)
    _library(admin, db, music_dir)
    cut = {_audio(db, "cut-a.flac").track_id, _audio(db, "cut-b.flac").track_id}
    lossy = [_audio(db, "lossy-a.flac"), _audio(db, "lossy-b.flac")]

    r = admin.post(f"{API}/quality/verify", json={"level": "full_decode"})
    assert r.status_code == 202 and r.json()["job"]["kind"] == "verify_scan"
    assert _run(r.json()["job"]["id"]) == "completed"
    (failed,) = [p for e, p in events if e == "quality.integrity_failed"]
    assert failed["count"] == 2 and {uuid.UUID(t) for t in failed["track_ids"]} == cut
    assert "track_id" not in failed and "audio_file_id" not in failed and failed["failure"] == "truncated"
    damaged = [n for n in _notes(db) if n.data.get("event") == "quality.integrity_failed"]
    assert [n.title for n in damaged] == ["2 damaged audio files found"]
    assert damaged[0].data["severity"] == "error" and damaged[0].data["count"] == 2
    entries = list(db.scalars(select(QualityHistory).where(QualityHistory.action == "integrity_failed")))
    assert [(e.count, e.track_id) for e in entries] == [(2, None)]  # the digest counts what it was told

    job = analysis.request(db, _admin(db), [a.id for a in lossy])
    db.commit()
    assert job.kind == "analyze_scan" and _run(job.id) == "completed"
    (suspected,) = [p for e, p in events if e == "quality.suspected_transcode"]
    assert suspected["count"] == 2 and "track_id" not in suspected
    assert {uuid.UUID(t) for t in suspected["track_ids"]} == {a.track_id for a in lossy}
    found = [n for n in _notes(db) if n.data.get("event") == "quality.suspected_transcode"]
    assert [n.title for n in found] == ["2 suspected transcodes found"] and found[0].data[
        "severity"
    ] == "warning"


# --- who receives Quality's events (finding 10) -------------------------------------------------------------------


def test_quality_events_need_quality_use_for_webhooks_and_personal_workflows(
    client: TestClient, db: Session
) -> None:
    admin = complete_setup(client)
    r = admin.post(f"{API}/users", json={"username": "sam", "password": "sam-password-1", "display_name": "Sam",
                                         "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    sam_id = uuid.UUID(r.json()["id"])
    sam_api = login(TestClient(client.app, base_url="http://testserver"), "sam", "sam-password-1")
    db.add(WebhookSubscription(user_id=sam_id, name="Mine", url_encrypted=b"x", url_hint="https://example.com",
                               secret_encrypted=b"x", event_types=["quality.integrity_failed", "track.imported"]))  # fmt: skip
    db.commit()
    # not stored: receives() only reads its scope
    workflow = FlowWorkflow(owner_id=sam_id, scope="personal", name="Quality watcher")
    event = "quality.integrity_failed"
    assert HOOK_EVENTS[event] == ("system", "library:read")  # modules: unchanged
    sub_id = db.scalar(select(WebhookSubscription.id).where(WebhookSubscription.user_id == sam_id))
    sam = _person(db, sam_id)
    assert hooks.person_may_receive(sam, event)
    assert sub_id in hooks._webhook_targets(db, event, None)
    assert intake.receives(workflow, sam, event, None)

    role = _without(db, "quality.use")
    try:
        sam = _person(db, sam_id)
        assert sam.has_permission("library.view") and not sam.has_permission("quality.use")
        listed = sam_api.get(f"{API}/me/event-webhooks/events").json()["items"]
        types = {i["type"] for i in listed}
        assert "track.imported" in types and not [t for t in types if t.startswith("quality.")]
        r = sam_api.post(f"{API}/me/event-webhooks", json={"name": "Q", "url": "https://example.com/hook",
                                                           "event_types": [event]})  # fmt: skip
        assert r.status_code == 422, r.text
        assert sub_id not in hooks._webhook_targets(db, event, None)
        assert sub_id in hooks._webhook_targets(db, "track.imported", None)
        assert not intake.receives(workflow, sam, event, None)
        assert intake.receives(workflow, sam, "track.imported", None)
        trigger = node_type(f"trigger.{event}")
        assert trigger is not None
        ok, why = trigger.availability(db, sam)
        assert not ok and why is not None and "quality.use" in why
        system = FlowWorkflow(owner_id=None, scope="system", name="Everyone's")
        assert intake.receives(system, None, event, None)  # system workflows still get every event
    finally:
        _restore(db, role, "quality.use")
