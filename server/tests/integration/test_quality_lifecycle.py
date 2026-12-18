"""Sonara Quality (Phase 36), QL: the safe upgrade pipeline, replacement strategies, protected backups, retention and
cleanup, rollback, the per-track lock, crash recovery and outages, and the routes' permissions (§52.19 to §52.23, §52.42,
§52.43; §52.45's tests).

The other builders' parts are stand-ins here (QA's verification and analysis, QU's identity check, QP's profile and
improvement rule, QS's variant refresh): what QL does with their answers is what's tested. Downloads go through the
real acquisition engine with the fake provider, so the staging branch and its "never track.imported" are covered."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AcquisitionLog,
    AudioBackup,
    AudioFile,
    Collection,
    CollectionRequirement,
    DownloadJob,
    Favorite,
    LibraryRoot,
    LibraryScan,
    ListeningEvent,
    MediaAssetLocation,
    PlaylistEntry,
    QualityHistory,
    QualityJob,
    QualityUpgradeCandidate,
    StorageIntegrityCheck,
    StorageLocation,
    StorageRoutingRule,
    Track,
    TrackLyrics,
    User,
)
from sonara.services.acquisition import admin_any_source as real_admin_any_source
from sonara.services.library import catalog, scanner
from sonara.services.quality import assets, backups, jobs, upgrade
from sonara.services.quality.base import QualityConflict
from sonara.services.quality.base import settings as quality_settings
from sonara.services.quality.types import (
    AnalysisOutcome,
    EffectiveProfile,
    Improvement,
    IntegrityOutcome,
    MatchResult,
)
from sonara.services.settings import QualitySettings, put_group
from sonara.services.storage import routing
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.fakes import V1, V2, FakeProvider, grant, run_jobs
from tests.storage_helpers import create_local_location, test_and_enable

pytestmark = pytest.mark.integration
API = "/api/v1"


@dataclass
class Lab:
    admin: ApiClient
    root: LibraryRoot
    managed: Path
    track_id: uuid.UUID
    audio_id: uuid.UUID
    backup_dir: Path
    location_id: uuid.UUID | None
    fake: FakeProvider
    hooks: list[tuple[str, dict[str, Any]]]
    promotions: list[tuple[Any, Any]]
    music_dir: Path


class Seams:
    """What the stand-ins answer (changed by tests)."""

    def __init__(self) -> None:
        self.integrity = "ok"
        self.verdict = "same"
        self.mastering = "same"
        self.eligible = True
        self.requires_approval = False
        self.shared = True
        self.replacement: str | None = None
        self.retention: dict[str, Any] | None = None


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch) -> Seams:
    from sonara.services.quality import analysis, improve, integrity, profiles, verify

    answers = Seams()
    monkeypatch.setattr(integrity, "verify_staged", lambda path, *, level="full_decode", claimed=None:
                        IntegrityOutcome(level=level, result=answers.integrity,  # type: ignore[arg-type]
                                         detail=f"read {path}" if answers.integrity == "failed" else None))  # fmt: skip
    monkeypatch.setattr(
        integrity, "record", lambda db, audio, outcome, *, trigger, job=None, storage_check_id=None: None
    )
    monkeypatch.setattr(analysis, "analyze_path", lambda path, *, probe=None, budget_s=None: AnalysisOutcome(
        status="ok", algorithm_version=1, measured={"codec": "flac", "sample_rate_hz": 44100}))  # fmt: skip
    monkeypatch.setattr(analysis, "record", lambda db, audio, outcome, *, location_id=None: None)
    monkeypatch.setattr(
        verify,
        "staged",
        lambda db, track_id, path, outcome, *, candidate=None: MatchResult(
            verdict=answers.verdict, confidence=0.97, mastering=answers.mastering, method="fingerprint"
        ),
    )  # type: ignore[arg-type]
    monkeypatch.setattr(profiles, "effective", lambda db, ids, *, user=None, collection_id=None: {
        i: EffectiveProfile(profile_id=uuid.uuid4(), name="Test", version=1,
                            settings={**({"replacement": answers.replacement} if answers.replacement else {}),
                                      **({"retention": answers.retention} if answers.retention else {})},
                            source="server", shared=answers.shared) for i in ids})  # fmt: skip
    monkeypatch.setattr(improve, "compare", lambda current, candidate, profile, *, match=None: Improvement(
        eligible=answers.eligible, tier_steps=1, requires_approval=answers.requires_approval,
        reasons=() if answers.eligible else ("same tier",)))  # fmt: skip
    return answers


@pytest.fixture
def lab(client: TestClient, db: Session, music_dir: Path, fake: FakeProvider, seams: Seams,
        monkeypatch: pytest.MonkeyPatch) -> Iterator[Lab]:  # fmt: skip
    from sonara.services import hooks
    from sonara.services.quality import variants

    captured: list[tuple[str, dict[str, Any]]] = []
    real_emit = hooks.emit

    def emit(session: Session, event_type: str, payload: dict[str, Any], *, user_id: Any = None) -> int:
        captured.append((event_type, payload))
        return real_emit(session, event_type, payload, user_id=user_id)

    monkeypatch.setattr(hooks, "emit", emit)
    promotions: list[tuple[Any, Any]] = []
    monkeypatch.setattr(
        variants, "on_promotion", lambda db, old, new, *, origin=None: promotions.append((old, new))
    )
    admin = complete_setup(client)
    managed = music_dir / "Managed"
    make_mp3(managed / "Artist" / "Song.mp3", title="Song", artist="Artist", album="Album", seconds=200)
    r = admin.post(f"{API}/library/roots", json={"name": "Managed", "path": str(managed), "managed": True,
                                                 "create": True})  # fmt: skip
    assert r.status_code == 201, r.text
    _scan(db)
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    track = db.scalar(select(Track).where(Track.title == "Song"))
    assert root is not None and track is not None and track.primary_audio_file_id is not None
    backup_dir = music_dir / "Backups"
    backup_dir.mkdir()
    location = create_local_location(admin, str(backup_dir), name="Backup disk")
    test_and_enable(admin, location["id"])
    location_id = uuid.UUID(location["id"])
    db.add(StorageRoutingRule(name="Backups", action="place", content_type="audio_backups", location_id=location_id,
                              priority=0, enabled=True))  # fmt: skip
    db.commit()
    routing.invalidate()
    grant(admin, "provider")
    fake.add(V1, "Song (lossless)", duration_s=200)
    fake.add(V2, "Song (another)", duration_s=200)
    yield Lab(admin=admin, root=root, managed=managed, track_id=track.id, audio_id=track.primary_audio_file_id,
              backup_dir=backup_dir, location_id=location_id, fake=fake, hooks=captured, promotions=promotions,
              music_dir=music_dir)  # fmt: skip
    routing.invalidate()


def _scan(db: Session) -> None:
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    db.expire_all()


def _rescan(db: Session, root: LibraryRoot) -> None:
    db.add(LibraryScan(library_root_id=root.id, kind="full", state="queued"))
    db.commit()
    _scan(db)


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _candidate(db: Session, track_id: uuid.UUID, video: str = V1, *, source: str = "provider",
               audio_file_id: uuid.UUID | None = None) -> QualityUpgradeCandidate:  # fmt: skip
    candidate = QualityUpgradeCandidate(
        track_id=track_id, source=source, provider="youtube" if source == "provider" else None,
        source_key=f"youtube:video:{video}" if source == "provider" else f"library:{audio_file_id}",
        url=f"https://www.youtube.com/watch?v={video}" if source == "provider" else None, title="Song (lossless)",
        claimed={"codec": "flac", "lossless": True}, state="approved", audio_file_id=audio_file_id)  # fmt: skip
    db.add(candidate)
    db.commit()
    return candidate


def _start(db: Session, candidate: QualityUpgradeCandidate, *, strategy: str | None = None) -> QualityJob:
    job = upgrade.start(db, candidate, user=_admin(db), strategy=strategy)
    db.commit()
    return job


def _drive(db: Session, job_id: uuid.UUID, *, rounds: int = 6) -> QualityJob:
    """Run the job (and the downloads it waits for) until it finishes or waits for something else."""
    for _ in range(rounds):
        jobs.run(job_id)
        db.expire_all()
        job = db.get(QualityJob, job_id)
        assert job is not None
        if job.state == "waiting" and job.waiting_for == "acquisition":
            run_jobs(db)
            db.expire_all()
            job = db.get(QualityJob, job_id)
            assert job is not None
        if job.state != "queued":
            return job
    raise AssertionError("the job didn't settle")


def _settings(db: Session, **values: Any) -> None:
    current = quality_settings(db).model_dump()
    current.update(values)
    put_group(db, "quality", QualitySettings.model_validate(current))
    db.commit()


def _files(db: Session, track_id: uuid.UUID) -> list[AudioFile]:
    db.expire_all()
    return list(
        db.scalars(select(AudioFile).where(AudioFile.track_id == track_id).order_by(AudioFile.created_at))
    )


def _events(lab: Lab, name: str) -> list[dict[str, Any]]:
    return [payload for event, payload in lab.hooks if event == name]


def _history(db: Session, track_id: uuid.UUID) -> list[str]:
    return list(db.scalars(select(QualityHistory.action).where(QualityHistory.track_id == track_id)
                           .order_by(QualityHistory.created_at, QualityHistory.id)))  # fmt: skip


# --- the safe replacement -----------------------------------------------------------------------------------------


def test_replace_with_backup_keeps_the_recording_and_every_link(lab: Lab, db: Session) -> None:
    """§52.19/§52.20/§52.21: the default strategy backs up and verifies the current file, registers the new one on the
    same track (no track.imported), switches the preferred file and retires the old one; playlists, likes, history,
    lyrics and collection links reference the track and stay."""
    admin_user = _admin(db)
    playlist = lab.admin.post(f"{API}/playlists", json={"name": "Mix", "track_ids": [str(lab.track_id)]})
    assert playlist.status_code == 201, playlist.text
    assert lab.admin.put(f"{API}/me/favorites/track/{lab.track_id}").status_code == 204
    db.add(ListeningEvent(user_id=admin_user.id, track_id=lab.track_id, client_event_id="e1", started_at=utcnow(),
                          played_ms=200_000, counted=True))  # fmt: skip
    db.add(TrackLyrics(track_id=lab.track_id, status="found", source="user", plain_text="la la"))
    collection = Collection(owner_id=admin_user.id, kind="recording_set", name="Mine")
    db.add(collection)
    db.flush()
    db.add(CollectionRequirement(collection_id=collection.id, requirement_key="r1", identity_key="i1", kind="recording",
                                 track_id=lab.track_id))  # fmt: skip
    db.commit()
    old_path = lab.managed / "Artist" / "Song.mp3"
    original = old_path.read_bytes()
    tracks_before = db.scalar(select(func.count()).select_from(Track))

    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)

    assert job.state == "completed", (job.error, job.result)
    assert (
        job.result["strategy"] == "replace_with_backup" and job.result["promoted"] and job.result["retired"]
    )
    track = db.get(Track, lab.track_id)
    assert track is not None
    files = _files(db, lab.track_id)
    old = next(f for f in files if f.id == lab.audio_id)
    new = next(f for f in files if f.id != lab.audio_id)
    assert track.primary_audio_file_id == new.id == track.preferred_audio_file_id
    assert (
        new.metadata_authority is False
        and new.source_key == f"youtube:video:{V1}"
        and new.status == "present"
    )
    assert (lab.managed / new.relative_path).exists() and new.relative_path.startswith("Artist/Song")
    assert old.status == "retired" and old.superseded_by_id == new.id
    assert old.relative_path == catalog.retired_relative_path(old.id) and not old_path.exists()
    # the backup holds the original bytes, verified with checksums
    backup = db.scalar(select(AudioBackup).where(AudioBackup.audio_file_id == old.id))
    assert backup is not None and backup.state == "verified" and backup.verify_ok
    assert backup.replacement_audio_file_id == new.id and backup.original_relative_path == "Artist/Song.mp3"
    assert backup.source_sha256 == backup.backup_sha256 and backup.protection == "protected"
    assert backup.retain_until is not None and backup.retain_until > utcnow() + timedelta(days=89)
    assert (lab.backup_dir / str(backup.object_key)).read_bytes() == original
    copy = db.get(MediaAssetLocation, backup.copy_id)
    assert copy is not None and copy.role == "backup" and copy.protected and copy.verify_ok
    assert (
        db.scalar(
            select(StorageIntegrityCheck.result).where(StorageIntegrityCheck.object_key == backup.object_key)
        )
        == "ok"
    )
    # every link references the same recording
    assert db.scalar(select(func.count()).select_from(Track)) == tracks_before
    assert db.scalar(select(PlaylistEntry.track_id)) == lab.track_id
    assert db.scalar(select(Favorite.entity_id).where(Favorite.entity_type == "track")) == lab.track_id
    assert db.scalar(select(ListeningEvent.track_id)) == lab.track_id
    assert db.get(TrackLyrics, lab.track_id) is not None
    assert db.scalar(select(CollectionRequirement.track_id)) == lab.track_id
    # events and history
    names = [event for event, _ in lab.hooks]
    assert "track.imported" not in names and "download.completed" not in names
    completed = _events(lab, "quality.upgrade_completed")
    assert len(completed) == 1 and completed[0]["audio_file_id"] == str(new.id)
    assert completed[0]["previous_audio_file_id"] == str(old.id) and completed[0]["verified"] is True
    assert _events(lab, "quality.preferred_changed")[-1]["reason"] == "upgrade"
    assert _events(lab, "quality.backup_created")[0]["backup_id"] == str(backup.id)
    actions = _history(db, lab.track_id)
    for action in ("upgrade_started", "backup_created", "asset_replaced", "asset_retired"):
        assert action in actions, actions
    replaced = db.scalar(select(QualityHistory).where(QualityHistory.action == "asset_replaced"))
    assert replaced is not None and replaced.verified
    assert lab.promotions == [(old.id, new.id)]
    candidate = db.scalar(select(QualityUpgradeCandidate))
    assert candidate is not None and candidate.state == "promoted" and candidate.audio_file_id == new.id
    download = db.scalar(select(DownloadJob))
    assert (
        download is not None
        and download.state == "completed"
        and download.message == "Staged for a quality upgrade."
    )
    assert not assets.staging_dir(job.id).exists()
    # the assets view shows both, never a path
    body = lab.admin.get(f"{API}/tracks/{lab.track_id}/audio-files").json()
    assert [i["id"] for i in body["items"]] == [str(new.id), str(old.id)]
    assert body["items"][1]["backups"][0]["state"] == "verified" and "Artist" not in str(body)
    # a rescan finds nothing new: the retired row isn't catalogued, the new file is known
    _rescan(db, lab.root)
    assert len(_files(db, lab.track_id)) == 2
    assert db.scalar(select(func.count()).select_from(Track)) == tracks_before


def test_keep_both_and_never_replace(lab: Lab, db: Session, seams: Seams) -> None:
    """§52.20: keep both adds the new file and prefers it only for the same recording and mastering; never replace
    adds it and keeps the preferred file (pinned, so the ranking doesn't switch on its own). Nothing is retired."""
    job = _drive(db, _start(db, _candidate(db, lab.track_id), strategy="keep_both").id)
    assert job.state == "completed", job.error
    files = _files(db, lab.track_id)
    assert len(files) == 2 and all(f.status == "present" for f in files)
    track = db.get(Track, lab.track_id)
    assert track is not None and track.primary_audio_file_id != lab.audio_id  # same mastering: preferred
    assert db.scalar(select(func.count()).select_from(AudioBackup)) == 0
    assert "asset_replaced" in _history(db, lab.track_id)

    # another mastering under keep both: added, never preferred automatically
    seams.mastering = "different"
    current = track.primary_audio_file_id
    job = _drive(db, _start(db, _candidate(db, lab.track_id, V2), strategy="keep_both").id)
    assert job.state == "completed", job.error
    db.expire_all()
    track = db.get(Track, lab.track_id)
    assert (
        track is not None
        and track.primary_audio_file_id == current
        and track.preferred_audio_file_id == current
    )
    assert len(_files(db, lab.track_id)) == 3
    assert "asset_attached" in _history(db, lab.track_id)


def test_never_replace_pins_the_current_file(lab: Lab, db: Session) -> None:
    job = _drive(db, _start(db, _candidate(db, lab.track_id), strategy="never_replace").id)
    assert job.state == "completed", job.error
    track = db.get(Track, lab.track_id)
    assert track is not None and track.primary_audio_file_id == lab.audio_id == track.preferred_audio_file_id
    assert [f.status for f in _files(db, lab.track_id)] == ["present", "present"]
    assert not job.result["promoted"]


def test_strategies_with_their_own_retention_and_without_backup(lab: Lab, db: Session, seams: Seams) -> None:
    """Replace after retention and manual cleanup set the backup's retention; replace without backup is refused until
    an administrator allows it, then deletes the previous file."""
    job = _drive(db, _start(db, _candidate(db, lab.track_id), strategy="replace_after_retention").id)
    assert job.state == "completed", job.error
    backup = db.scalar(select(AudioBackup))
    assert backup is not None and backup.protection == "standard" and backup.retain_until is not None
    assert backup.policy["strategy"] == "replace_after_retention"
    second = _candidate(db, lab.track_id, V2)
    with pytest.raises(QualityConflict):
        upgrade.start(db, second, user=_admin(db), strategy="replace_without_backup")
    db.rollback()
    _settings(db, replace_without_backup_allowed=True)
    seams.replacement = "replace_without_backup"  # the profile asks for it
    current = db.get(Track, lab.track_id)
    assert current is not None
    current_file = db.get(AudioFile, current.primary_audio_file_id)
    assert current_file is not None
    path = lab.managed / current_file.relative_path
    job = _drive(db, _start(db, second).id)
    assert job.state == "completed", job.error
    assert job.result["strategy"] == "replace_without_backup"
    db.expire_all()
    gone = db.get(AudioFile, current_file.id)
    assert gone is not None and gone.status == "retired" and not path.exists()
    assert db.scalar(select(func.count()).select_from(AudioBackup)) == 1  # none made for this one


def test_personal_profiles_and_read_only_libraries_keep_both(lab: Lab, db: Session, seams: Seams,
                                                              music_dir: Path) -> None:  # fmt: skip
    """Decisions 3 and QM27: a personal profile can't replace shared files, and Sonara never removes a file from a
    read-only library: both keep both."""
    seams.shared = False
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    assert job.result["strategy"] == "keep_both" and "personal_profile" in job.result["strategy_notes"]
    assert all(f.status == "present" for f in _files(db, lab.track_id))

    seams.shared = True
    folder = music_dir / "Shelf"
    make_mp3(folder / "Other.mp3", title="Other", artist="Artist", album="Album", seconds=200)
    r = lab.admin.post(f"{API}/library/roots", json={"name": "Shelf", "path": str(folder), "read_only": True})
    assert r.status_code == 201, r.text
    _scan(db)
    other = db.scalar(select(Track).where(Track.title == "Other"))
    assert other is not None
    original = other.primary_audio_file_id
    job = _drive(db, _start(db, _candidate(db, other.id, V2)).id)
    assert job.state == "completed", job.error
    assert job.result["strategy"] == "keep_both" and "read_only_root" in job.result["strategy_notes"]
    files = _files(db, other.id)
    assert (folder / "Other.mp3").exists() and all(f.status == "present" for f in files)
    new = next(f for f in files if f.id != original)
    assert new.library_root_id == lab.root.id  # the new file went to the writable library


# --- approval, refusals, verification failures --------------------------------------------------------------------


def test_another_mastering_waits_for_approval_and_failures_change_nothing(lab: Lab, db: Session,
                                                                          seams: Seams) -> None:  # fmt: skip
    seams.mastering = "unknown"
    candidate = _candidate(db, lab.track_id)
    job = _drive(db, _start(db, candidate).id)
    assert job.state == "waiting" and job.waiting_for == "approval" and job.step == "awaiting_approval"
    db.refresh(candidate)
    assert candidate.state == "review"
    assert _events(lab, "quality.approval_required")[0]["reason"] == "mastering_unknown"
    assert [f.id for f in _files(db, lab.track_id)] == [lab.audio_id]
    # approving (QU's review calls start again) wakes it
    again = upgrade.start(db, candidate, user=_admin(db))
    db.commit()
    assert again.id == job.id
    job = _drive(db, job.id)
    assert job.state == "completed", job.error

    # not an improvement on the measured file: failed, nothing changed
    seams.mastering, seams.eligible = "same", False
    before = {f.id: (f.status, f.relative_path) for f in _files(db, lab.track_id)}
    job = _drive(db, _start(db, _candidate(db, lab.track_id, V2)).id)
    assert job.state == "failed" and "isn't a real improvement" in (job.error or "")
    assert {f.id: (f.status, f.relative_path) for f in _files(db, lab.track_id)} == before
    assert _events(lab, "quality.upgrade_failed")[-1]["reason"] == "not_an_improvement"
    assert not assets.staging_dir(job.id).exists()


def test_a_corrupt_download_fails_without_touching_the_library(lab: Lab, db: Session, seams: Seams) -> None:
    seams.integrity = "failed"
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "failed" and "integrity" in (job.error or "")
    assert str(assets.staging_root()) not in (job.error or "") and "staging" not in str(
        job.result.get("integrity")
    )
    assert [f.id for f in _files(db, lab.track_id)] == [lab.audio_id]
    assert (lab.managed / "Artist" / "Song.mp3").exists()
    candidate = db.scalar(select(QualityUpgradeCandidate))
    assert candidate is not None and candidate.state == "failed"


def test_qa_not_built_fails_with_not_supported(
    lab: Lab, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contracts §11: no fallback skips verification."""
    from sonara.services.quality import base, integrity

    def stub(*args: Any, **kwargs: Any) -> Any:
        base.not_built("Quality integrity verification")

    monkeypatch.setattr(integrity, "verify_staged", stub)
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "failed" and "isn't built yet" in (job.error or "")
    assert _events(lab, "quality.upgrade_failed")[-1]["reason"] == "not_supported"


# --- backups: location, capacity, integrity -----------------------------------------------------------------------


def test_no_backup_location_defers_and_keep_both_is_offered(lab: Lab, db: Session) -> None:
    db.execute(text("DELETE FROM storage_routing_rules"))
    db.commit()
    routing.invalidate()
    candidate = _candidate(db, lab.track_id)
    job = _drive(db, _start(db, candidate).id)
    assert job.state == "waiting" and job.waiting_for == "backup_location"
    assert "No backup location" in job.result["waiting_detail"]
    assert [f.id for f in _files(db, lab.track_id)] == [lab.audio_id]
    # keep both instead (the review's "keep both", or the approve route with that strategy)
    upgrade.start(db, candidate, user=_admin(db), strategy="keep_both")
    db.commit()
    job = _drive(db, job.id)
    assert job.state == "completed" and job.result["strategy"] == "keep_both", job.error
    assert all(f.status == "present" for f in _files(db, lab.track_id))


def test_insufficient_backup_capacity_defers(lab: Lab, db: Session) -> None:
    location = db.get(StorageLocation, lab.location_id)
    assert location is not None
    location.quota_bytes, location.used_bytes = 1000, 990
    db.commit()
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "waiting" and job.waiting_for == "backup_capacity"
    assert _events(lab, "quality.backup_quota_reached")
    assert [f.status for f in _files(db, lab.track_id)] == ["present"]
    # the server's own backup quota counts too
    location.quota_bytes, location.used_bytes = None, 0
    db.commit()
    assert backups.capacity_ok(db, location, 1000)
    _settings(db, backup_quota_gb=1)
    assert not backups.capacity_ok(db, location, 2 * 1024**3)


def test_backup_verification_detects_a_damaged_backup(lab: Lab, db: Session) -> None:
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    backup = db.scalar(select(AudioBackup))
    assert backup is not None
    verify = lab.admin.post(f"{API}/quality/backups/{backup.id}/verify")
    assert verify.status_code == 202, verify.text
    assert _drive(db, uuid.UUID(verify.json()["job"]["id"])).result["ok"] == 1
    target = lab.backup_dir / str(backup.object_key)
    data = bytearray(target.read_bytes())
    data[-10] ^= 0xFF
    target.write_bytes(bytes(data))
    again = lab.admin.post(f"{API}/quality/backups/{backup.id}/verify")
    assert again.status_code == 202, again.text
    assert _drive(db, uuid.UUID(again.json()["job"]["id"])).result["failed"] == 1
    db.refresh(backup)
    assert backup.state == "failed" and backup.verify_ok is False
    assert _events(lab, "quality.backup_failed")[-1]["backup_id"] == str(backup.id)
    assert db.scalar(select(func.count()).select_from(StorageIntegrityCheck)
                     .where(StorageIntegrityCheck.result == "mismatch")) == 1  # fmt: skip
    # a damaged backup can't restore anything
    preview = lab.admin.get(
        f"{API}/tracks/{lab.track_id}/quality/rollback-preview", params={"backup_id": str(backup.id)}
    )
    assert preview.status_code == 409


# --- rollback -----------------------------------------------------------------------------------------------------


def test_rollback_restores_the_previous_file(lab: Lab, db: Session) -> None:
    """§52.23: the retired file comes back from its verified backup (same bytes, same row), becomes preferred again;
    the replacement stays an asset; history and events."""
    original = (lab.managed / "Artist" / "Song.mp3").read_bytes()
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    new_id = uuid.UUID(job.result["audio_file_id"])
    preview = lab.admin.get(f"{API}/tracks/{lab.track_id}/quality/rollback-preview").json()
    assert preview["restore_audio_file_id"] == str(lab.audio_id) and preview["current_audio_file_id"] == str(
        new_id
    )
    assert preview["reachable"] and preview["needs_restore"] and preview["after"]["codec"] == "mp3"
    r = lab.admin.post(f"{API}/tracks/{lab.track_id}/quality/rollback", json={})
    assert r.status_code == 202, r.text
    done = _drive(db, uuid.UUID(r.json()["job"]["id"]))
    assert done.state == "completed", done.error
    restored = db.get(AudioFile, lab.audio_id)
    assert (
        restored is not None and restored.status == "present" and restored.relative_path == "Artist/Song.mp3"
    )
    assert (lab.managed / "Artist" / "Song.mp3").read_bytes() == original
    track = db.get(Track, lab.track_id)
    assert track is not None and track.primary_audio_file_id == lab.audio_id == track.preferred_audio_file_id
    replacement = db.get(AudioFile, new_id)
    assert replacement is not None and replacement.status == "present"
    backup = db.scalar(select(AudioBackup))
    assert backup is not None and backup.state == "restored" and backup.restored_at is not None
    assert "rollback_completed" in _history(db, lab.track_id) and "asset_restored" in _history(
        db, lab.track_id
    )
    rolled = _events(lab, "quality.rollback_completed")
    assert (
        rolled
        and rolled[0]["audio_file_id"] == str(lab.audio_id)
        and rolled[0]["backup_id"] == str(backup.id)
    )
    assert _events(lab, "quality.preferred_changed")[-1]["reason"] == "rollback"
    assert lab.promotions[-1] == (new_id, lab.audio_id)
    _rescan(db, lab.root)
    assert {f.status for f in _files(db, lab.track_id)} == {"present"} and len(_files(db, lab.track_id)) == 2


def test_a_rollback_interrupted_after_the_file_came_back_resumes(lab: Lab, db: Session,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """The worker dies right after the restored file was placed: the resumed rollback uses that file (the bytes match
    the original) instead of copying it a second time."""
    from sonara.services.quality import assets as asset_service

    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    real_link = asset_service._link_no_clobber
    fired: list[bool] = []

    def link(temp: Path, final: Path) -> bool:
        placed = real_link(temp, final)
        if not fired:
            fired.append(True)
            raise Crash("restore")
        return placed

    monkeypatch.setattr(asset_service, "_link_no_clobber", link)
    r = lab.admin.post(f"{API}/tracks/{lab.track_id}/quality/rollback", json={})
    assert r.status_code == 202, r.text
    rollback_id = uuid.UUID(r.json()["job"]["id"])
    with pytest.raises(Crash):
        _drive(db, rollback_id)
    db.expire_all()
    old = db.get(AudioFile, lab.audio_id)
    assert old is not None and old.status == "retired" and (lab.managed / "Artist" / "Song.mp3").exists()
    db.execute(text("UPDATE quality_jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
               {"id": rollback_id})  # fmt: skip
    db.commit()
    db.expire_all()
    assert jobs.reconcile(db) >= 1
    db.commit()
    done = _drive(db, rollback_id)
    assert done.state == "completed" and done.result["restored"], (done.error, done.result)
    restored = db.get(AudioFile, lab.audio_id)
    assert (
        restored is not None and restored.status == "present" and restored.relative_path == "Artist/Song.mp3"
    )
    assert sorted(p.name for p in (lab.managed / "Artist").iterdir()) == sorted(
        [Path(f.relative_path).name for f in _files(db, lab.track_id)]
    )  # no second copy, no temporary file
    track = db.get(Track, lab.track_id)
    assert track is not None and track.primary_audio_file_id == lab.audio_id


def test_rollback_reports_an_unreachable_backup(lab: Lab, db: Session) -> None:
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    location = db.get(StorageLocation, lab.location_id)
    assert location is not None
    location.enabled = False
    db.commit()
    preview = lab.admin.get(f"{API}/tracks/{lab.track_id}/quality/rollback-preview").json()
    assert preview["reachable"] is False
    backup = db.scalar(select(AudioBackup))
    assert backup is not None
    r = lab.admin.post(f"{API}/quality/backups/{backup.id}/restore")
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "backup_unreachable"


def test_choosing_the_preferred_file(lab: Lab, db: Session) -> None:
    job = _drive(db, _start(db, _candidate(db, lab.track_id), strategy="keep_both").id)
    assert job.state == "completed", job.error
    r = lab.admin.put(
        f"{API}/tracks/{lab.track_id}/preferred-audio-file", json={"audio_file_id": str(lab.audio_id)}
    )
    assert r.status_code == 200 and r.json()["primary_audio_file_id"] == str(lab.audio_id), r.text
    assert _events(lab, "quality.preferred_changed")[-1]["reason"] == "manual"
    assert "preference_changed" in _history(db, lab.track_id)
    cleared = lab.admin.put(f"{API}/tracks/{lab.track_id}/preferred-audio-file", json={"audio_file_id": None})
    assert cleared.status_code == 200 and cleared.json()["preferred_audio_file_id"] is None
    playing, changes = cleared.json()["primary_audio_file_id"], len(_events(lab, "quality.preferred_changed"))
    pinned = lab.admin.put(
        f"{API}/tracks/{lab.track_id}/preferred-audio-file", json={"audio_file_id": playing}
    )
    assert pinned.status_code == 200 and pinned.json()["preferred_audio_file_id"] == playing
    # pinning the file that already plays changes nothing that plays: no quality.preferred_changed
    assert len(_events(lab, "quality.preferred_changed")) == changes
    other = lab.admin.put(
        f"{API}/tracks/{lab.track_id}/preferred-audio-file", json={"audio_file_id": str(uuid.uuid4())}
    )
    assert other.status_code == 422


# --- the per-track lock, cancel, crashes, outages -----------------------------------------------------------------


def test_one_upgrade_per_recording(lab: Lab, db: Session, seams: Seams) -> None:
    seams.mastering = "different"
    first = _candidate(db, lab.track_id)
    job = _drive(db, _start(db, first).id)
    assert job.state == "waiting" and job.waiting_for == "approval"
    second = _candidate(db, lab.track_id, V2)
    with pytest.raises(QualityConflict) as refused:
        upgrade.start(db, second, user=_admin(db))
    assert refused.value.details["reason"] == "track_busy"
    db.rollback()
    r = lab.admin.post(
        f"{API}/tracks/{lab.track_id}/quality/rollback", json={"audio_file_id": str(lab.audio_id)}
    )
    assert r.status_code == 409
    # cancelling undoes what it started (the staged download) and frees the recording
    cancelled = lab.admin.post(f"{API}/quality/upgrades/{first.id}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled", cancelled.text
    assert not assets.staging_dir(job.id).exists()
    assert lab.admin.post(f"{API}/quality/upgrades/{first.id}/cancel").status_code == 409
    assert "upgrade_cancelled" in _history(db, lab.track_id)
    seams.mastering = "same"
    assert _drive(db, _start(db, second).id).state == "completed"


def test_an_upgrade_a_workflow_approved_downloads_as_automatic(lab: Lab, db: Session,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """Flow's rule: every download a workflow asks for is automatic. An upgrade a workflow's step approved (its job
    carries the step's origin) never skips the authorized sources, even for an administrator who may, and waits for
    room in the shared automatic acquisition limits; approval still follows the person it acts for."""
    from sonara.models import AcquisitionSource
    from sonara.services import acquisition
    from sonara.services.settings import CollectionSettings

    # administrators may skip the list (the real check, not the suite's stand-in)
    monkeypatch.setattr(acquisition, "admin_any_source", real_admin_any_source)
    flow = {"execution_id": str(uuid.uuid4()), "workflow_id": str(uuid.uuid4()),
            "correlation_id": str(uuid.uuid4()), "depth": 0, "ancestry": [], "test": False}  # fmt: skip
    admin = _admin(db)
    # no authorized source: the administrator may skip the list (admins_any_source), a workflow never does
    db.execute(text("UPDATE acquisition_sources SET revoked_at = now()"))
    db.commit()
    first = _candidate(db, lab.track_id)
    job = upgrade.start(db, first, user=admin, origin=flow)
    db.commit()
    job = _drive(db, job.id)
    assert job.state == "failed" and "not authorized" in (job.error or ""), job.error
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 0
    db.execute(text("UPDATE acquisition_sources SET revoked_at = NULL"))
    # the shared automatic limits are used up: it waits, it doesn't go past them
    put_group(db, "collections", CollectionSettings(max_auto_acquisitions_per_day=0,
                                                   max_auto_acquisitions_per_user_day=0))  # fmt: skip
    db.commit()
    second = _candidate(db, lab.track_id, V2)
    job = upgrade.start(db, second, user=admin, origin=flow)
    db.commit()
    job = _drive(db, job.id)
    assert (job.state, job.waiting_for) == ("waiting", "budget")
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 0
    # room again: it downloads as an automatic acquisition, requested for the person
    put_group(db, "collections", CollectionSettings())
    jobs.wake(db, job)
    db.commit()
    assert _drive(db, job.id).state == "completed"
    download = db.scalar(select(DownloadJob))
    assert download is not None and download.automatic is True and download.requested_by_id == admin.id
    assert download.origin["kind"] == "quality_upgrade" and download.origin["automatic"] is True
    # Phase 43: in the download log like any other, with what the upgrade got
    log = list(db.scalars(select(AcquisitionLog).where(AcquisitionLog.job_id == download.id)
                          .order_by(AcquisitionLog.at, AcquisitionLog.id)))  # fmt: skip
    assert [s.event for s in log] == ["requested", "started", "completed"]
    assert {(s.origin_kind, s.automatic, s.requester_id) for s in log} == {
        ("quality_upgrade", True, admin.id)
    }
    assert log[-1].bytes and log[-1].quality and log[-1].quality["codec"]
    assert db.scalar(select(func.count()).select_from(AcquisitionSource).where(
        AcquisitionSource.revoked_at.is_(None))) == 1  # fmt: skip


class Crash(BaseException):
    """The worker process dies here (nothing catches it, nothing is undone)."""


@pytest.mark.parametrize("where", ["backup", "attach", "promote", "retire_bytes"])
def test_a_crash_at_any_step_is_resumed_after_reconcile(lab: Lab, db: Session, monkeypatch: pytest.MonkeyPatch,
                                                         where: str) -> None:  # fmt: skip
    """§52.43: the worker dies mid-upgrade; reconcile queues the job again and it resumes from its intent. The track
    stays playable all along."""
    from sonara.services.quality import assets as asset_service

    real = {"attach": asset_service.attach_file, "promote": asset_service.promote, "retire": asset_service.retire,
            "backup": backups.create}  # fmt: skip
    fired: list[str] = []

    def once(name: str, fn: Any) -> Any:
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            result = fn(*args, **kwargs)
            if not fired:
                fired.append(name)
                raise Crash(name)
            return result

        return wrapper

    if where == "backup":
        monkeypatch.setattr(backups, "create", once("backup", real["backup"]))
    elif where == "attach":
        monkeypatch.setattr(asset_service, "attach_file", once("attach", real["attach"]))
    elif where == "promote":
        monkeypatch.setattr(asset_service, "promote", once("promote", real["promote"]))
    else:
        real_unlink = Path.unlink

        def unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == "Song.mp3" and not fired:
                fired.append("retire")
                raise Crash("retire")
            real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", unlink)
    job = _start(db, _candidate(db, lab.track_id))
    with pytest.raises(Crash):
        _drive(db, job.id)
    db.expire_all()
    crashed = db.get(QualityJob, job.id)
    assert crashed is not None and crashed.state == "running" and fired
    track = db.get(Track, lab.track_id)
    assert track is not None and track.available and track.primary_audio_file_id is not None
    # a scan meanwhile catalogues nothing twice: the retired file (still on disk) and the hidden temporary files are
    # skipped, the attached file is known
    rows = {f.id: (f.status, f.relative_path) for f in _files(db, lab.track_id)}
    _rescan(db, lab.root)
    assert {f.id: (f.status, f.relative_path) for f in _files(db, lab.track_id)} == rows
    assert db.scalar(select(func.count()).select_from(Track)) == 1
    db.execute(
        text("UPDATE quality_jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
        {"id": job.id},
    )
    db.commit()
    db.expire_all()
    assert jobs.reconcile(db) >= 1
    db.commit()
    done = _drive(db, job.id)
    assert done.state == "completed", (where, done.error)
    files = _files(db, lab.track_id)
    assert len(files) == 2, [(f.status, f.relative_path) for f in files]
    old = next(f for f in files if f.id == lab.audio_id)
    assert old.status == "retired" and old.relative_path == catalog.retired_relative_path(old.id)
    assert not (lab.managed / "Artist" / "Song.mp3").exists()
    assert (
        db.scalar(select(func.count()).select_from(AudioBackup).where(AudioBackup.state == "verified")) == 1
    )
    # no stray temporary files in the library
    assert not list(lab.managed.rglob("*.partial"))


def test_a_job_reconcile_gave_up_on_is_undone_by_the_sweep(lab: Lab, db: Session,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import assets as asset_service

    real_promote = asset_service.promote

    def crash(*args: Any, **kwargs: Any) -> Any:
        raise Crash("promote")

    monkeypatch.setattr(asset_service, "promote", crash)
    job = _start(db, _candidate(db, lab.track_id))
    with pytest.raises(Crash):
        _drive(db, job.id)
    # the worker died three times: reconcile fails it without undoing anything
    db.execute(text("UPDATE quality_jobs SET heartbeat_at = now() - interval '1 hour', attempts = 3 WHERE id = :id"),
               {"id": job.id})  # fmt: skip
    db.commit()
    db.expire_all()  # this session's copy of the job is stale (the worker's session changed it)
    jobs.reconcile(db)
    db.commit()
    db.expire_all()
    assert db.get(QualityJob, job.id).state == "failed"  # type: ignore[union-attr]
    monkeypatch.setattr(asset_service, "promote", real_promote)
    track = db.get(Track, lab.track_id)
    assert (
        track is not None and track.primary_audio_file_id == lab.audio_id
    )  # still the old file (it was pinned)
    assert upgrade.sweep(db) == 1
    files = _files(db, lab.track_id)
    assert [f.id for f in files] == [lab.audio_id] and files[0].status == "present"
    db.refresh(track)
    assert track.preferred_audio_file_id is None and track.primary_audio_file_id == lab.audio_id
    assert (lab.managed / "Artist" / "Song.mp3").exists()
    assert db.scalar(select(AudioBackup.state)) == "deleted"  # the redundant backup it made went
    assert not [p for p in lab.managed.rglob("*") if p.is_file() and p.name != "Song.mp3"]


def test_the_housekeeping_pass_sweeps_an_abandoned_upgrade(lab: Lab, db: Session,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """What an upgrade a dead worker abandoned left behind is undone by ``quality.reconcile`` (every 10 minutes),
    without waiting for another upgrade or the backup pass (off by default)."""
    from sonara.services.quality import assets as asset_service
    from sonara.worker import tasks_quality as tasks

    def crash(*args: Any, **kwargs: Any) -> Any:
        raise Crash("promote")

    real_promote = asset_service.promote
    monkeypatch.setattr(asset_service, "promote", crash)
    job = _start(db, _candidate(db, lab.track_id))
    with pytest.raises(Crash):
        _drive(db, job.id)
    db.execute(text("UPDATE quality_jobs SET heartbeat_at = now() - interval '1 hour', attempts = 3 WHERE id = :id"),
               {"id": job.id})  # fmt: skip
    db.commit()
    db.expire_all()
    jobs.reconcile(db)
    db.commit()
    monkeypatch.setattr(asset_service, "promote", real_promote)
    assert quality_settings(db).backup_maintenance_enabled is False
    assert upgrade.leftovers(db) is True
    assert tasks.reconcile.run()["upgrades_swept"] == 1
    db.expire_all()
    assert upgrade.leftovers(db) is False
    assert tasks.reconcile.run()["upgrades_swept"] == 0
    files = _files(db, lab.track_id)
    assert [f.id for f in files] == [lab.audio_id] and files[0].status == "present"
    assert db.scalar(select(AudioBackup.state)) == "deleted"  # the redundant backup it made went
    assert not assets.staging_dir(job.id).exists()
    assert not [p for p in lab.managed.rglob("*") if p.is_file() and p.name != "Song.mp3"]


def test_storage_outages_pause_instead_of_failing(lab: Lab, db: Session, seams: Seams) -> None:
    """QM6: a file that can't be read now, or a backup location that can't be reached, waits ("storage"); never
    "corrupt", never a change."""
    seams.integrity = "unavailable"
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "waiting" and job.waiting_for == "storage" and job.next_attempt_at is not None
    seams.integrity = "ok"
    location = db.get(StorageLocation, lab.location_id)
    assert location is not None
    location.health_status = "unavailable"
    db.commit()
    jobs.wake(db, db.get(QualityJob, job.id))  # type: ignore[arg-type]
    db.commit()
    job = _drive(db, job.id)
    assert job.state == "waiting" and job.waiting_for == "storage", (job.state, job.waiting_for, job.error)
    assert [f.status for f in _files(db, lab.track_id)] == ["present"]
    location.health_status = "healthy"
    db.commit()
    jobs.wake(db, db.get(QualityJob, job.id))  # type: ignore[arg-type]
    db.commit()
    assert _drive(db, job.id).state == "completed"


def test_backups_wait_while_background_backups_are_paused(lab: Lab, db: Session) -> None:
    """Phase 34: a backup copy is background work. While background backups are paused (by a person or a workflow,
    such as Quality Budget Protection), the upgrade waits ("storage"), copies nothing and changes nothing; it goes on
    once they may run again."""
    from sonara.services.storage import background

    background.pause(db, ["backups"], until=None, reason="quality budget protection")
    db.commit()
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "waiting" and job.waiting_for == "storage", (job.state, job.waiting_for, job.error)
    assert db.scalar(select(func.count()).select_from(AudioBackup)) == 0
    assert [f.status for f in _files(db, lab.track_id)] == ["present"]
    background.resume(db, ["backups"])
    db.commit()
    jobs.wake(db, db.get(QualityJob, job.id))  # type: ignore[arg-type]
    db.commit()
    assert _drive(db, job.id).state == "completed"
    assert db.scalar(select(AudioBackup.state)) == "verified"


# --- retention and cleanup ----------------------------------------------------------------------------------------


def test_expiry_and_cleanup_preview_then_confirm(lab: Lab, db: Session, app: Any) -> None:
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    backup = db.scalar(select(AudioBackup))
    assert backup is not None
    _settings(db, backup_maintenance_enabled=True)
    backup.retain_until = utcnow() + timedelta(days=2)
    db.commit()
    summary = backups.run(db)
    assert summary["expiring"] == 1 and summary["expired"] == 0
    assert _events(lab, "quality.backup_expiring")[0]["count"] == 1
    backup.retain_until = utcnow() - timedelta(minutes=1)
    db.commit()
    from sonara.worker import tasks_quality

    assert tasks_quality.backups()["expired"] == 1  # the scheduled task (it runs passes inside a savepoint)
    db.expire_all()
    db.refresh(backup)
    assert backup.state == "expired" and _events(lab, "quality.backup_expired")[0]["deleted"] is False
    assert (lab.backup_dir / str(backup.object_key)).exists()  # never deleted unless automatic cleanup is on
    # preview → confirm (quality.manage), checking each backup again
    r = lab.admin.post(f"{API}/quality/backups/cleanup-preview", json={"filters": {}})
    assert r.status_code == 202, r.text
    preview = _drive(db, uuid.UUID(r.json()["job"]["id"]))
    assert (
        preview.state == "ready"
        and preview.result["backup_ids"] == [str(backup.id)]
        and preview.result["bytes"] > 0
    )
    confirm = lab.admin.post(f"{API}/quality/jobs/{preview.id}/confirm")
    assert confirm.status_code == 202, confirm.text
    work = _drive(db, uuid.UUID(confirm.json()["job"]["id"]))
    assert work.state == "completed" and work.result["deleted"] == 1, work.result
    db.refresh(backup)
    assert backup.state == "deleted" and not (lab.backup_dir / str(backup.object_key)).exists()
    assert _events(lab, "quality.backup_expired")[-1]["deleted"] is True
    assert db.scalar(
        select(func.count()).select_from(QualityHistory).where(QualityHistory.action == "backup_deleted")
    )


def test_cleanup_keeps_what_the_checks_protect_and_large_ones_need_an_administrator(
    lab: Lab, db: Session
) -> None:
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    backup = db.scalar(select(AudioBackup))
    assert backup is not None
    # protected within retention, and the replacement failed its integrity check: kept, with reasons
    replacement = db.get(AudioFile, backup.replacement_audio_file_id)
    assert replacement is not None
    replacement.integrity_status = "failed"
    db.commit()
    r = lab.admin.post(f"{API}/quality/backups/cleanup-preview", json={"filters": {"expired_only": False}})
    preview = _drive(db, uuid.UUID(r.json()["job"]["id"]))
    assert preview.result["count"] == 0
    assert set(preview.result["kept"][0]["reasons"]) == {"protected", "replacement_failed_integrity"}
    assert (
        lab.admin.post(f"{API}/quality/backups/cleanup-preview", json={"filters": {"made_up": 1}}).status_code
        == 422
    )
    # a large cleanup (two backups, more than cleanup_confirm_over): an administrator and an explicit confirmation
    make_mp3(lab.managed / "Artist" / "Tune.mp3", title="Tune", artist="Artist", album="Album", seconds=200)
    _rescan(db, lab.root)
    tune = db.scalar(select(Track).where(Track.title == "Tune"))
    assert tune is not None
    assert _drive(db, _start(db, _candidate(db, tune.id, V2)).id).state == "completed"
    db.execute(text("UPDATE audio_files SET integrity_status = 'unknown'"))
    db.execute(text("UPDATE audio_backups SET protection = 'standard'"))
    db.commit()
    _settings(db, cleanup_confirm_over=1)
    r = lab.admin.post(f"{API}/quality/backups/cleanup-preview", json={"filters": {"expired_only": False}})
    preview = _drive(db, uuid.UUID(r.json()["job"]["id"]))
    assert preview.result["count"] == 2 and preview.result["large"], preview.result
    generic = lab.admin.post(f"{API}/quality/jobs/{preview.id}/confirm")
    assert generic.status_code == 400, generic.text  # the generic confirmation can't confirm a large one
    refused = lab.admin.post(f"{API}/quality/backups/cleanup-confirm", json={"job_id": str(preview.id)})
    assert refused.status_code == 400 and refused.json()["error"]["details"]["confirm_large"] == "required"
    ok = lab.admin.post(f"{API}/quality/backups/cleanup-confirm", json={"job_id": str(preview.id),
                                                                     "confirm_large": True})  # fmt: skip
    assert ok.status_code == 202, ok.text
    assert _drive(db, uuid.UUID(ok.json()["job"]["id"])).result["deleted"] == 2
    db.expire_all()
    assert {b.state for b in db.scalars(select(AudioBackup))} == {"deleted"}
    # the retired files can't come back any more, and the recordings play their replacements
    assert all(t.available for t in db.scalars(select(Track)))


def test_keep_versions_expires_older_backups(lab: Lab, db: Session) -> None:
    _settings(db, backup_retention="keep_latest", backup_maintenance_enabled=True)
    assert _drive(db, _start(db, _candidate(db, lab.track_id)).id).state == "completed"
    assert _drive(db, _start(db, _candidate(db, lab.track_id, V2)).id).state == "completed"
    rows = list(db.scalars(select(AudioBackup).order_by(AudioBackup.created_at)))
    assert len(rows) == 2 and all(r.retain_until is None and r.policy["keep_versions"] == 1 for r in rows)
    backups.run(db)
    db.expire_all()
    assert [r.state for r in db.scalars(select(AudioBackup).order_by(AudioBackup.created_at))] == [
        "expired",
        "verified",
    ]


def test_a_profiles_own_retention_wins_over_the_server_defaults(lab: Lab, db: Session, seams: Seams) -> None:
    _settings(db, backup_retention="90d", backup_protection="protected")
    seams.retention = {"policy": "keep_versions", "keep_versions": 2, "protection": "standard", "days": None}
    assert _drive(db, _start(db, _candidate(db, lab.track_id)).id).state == "completed"
    backup = db.scalar(select(AudioBackup))
    assert backup is not None and backup.retain_until is None
    assert backup.policy == {**backup.policy, "retention": "keep_versions", "keep_versions": 2, "profile": True}  # fmt: skip
    copy = db.get(MediaAssetLocation, backup.copy_id)
    assert copy is not None and copy.protected is False  # the profile's "standard" protection
    # a profile that leaves retention to the server: the server's defaults
    assert backups.retention_for(db, "replace_with_backup", None)["policy"] == {
        "strategy": "replace_with_backup", "retention": "90d", "days": 90}  # fmt: skip


# --- storage enforcement, permissions -----------------------------------------------------------------------------


def test_storage_never_deletes_or_reuses_a_protected_backup_copy(lab: Lab, db: Session) -> None:
    from sonara.services.storage.jobs import common, replication

    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    backup = db.scalar(select(AudioBackup))
    assert backup is not None
    copy = db.get(MediaAssetLocation, backup.copy_id)
    assert copy is not None and common.protection_holds(copy)
    r = lab.admin.delete(f"{API}/storage/copies/{copy.id}", params={"confirm": "true"})
    assert r.status_code == 409, r.text
    location = db.get(StorageLocation, lab.location_id)
    assert location is not None
    with pytest.raises(replication.ItemSkipped):
        replication._existing(db, "audio", copy.asset_id, location)
    assert (lab.backup_dir / str(backup.object_key)).exists()
    # past its retention it's an ordinary copy again for Storage (and the backup follows)
    copy.retain_until = utcnow() - timedelta(days=1)
    db.commit()
    assert not common.protection_holds(copy)


def test_permissions(lab: Lab, db: Session, app: Any) -> None:
    job = _drive(db, _start(db, _candidate(db, lab.track_id)).id)
    assert job.state == "completed", job.error
    backup = db.scalar(select(AudioBackup))
    assert backup is not None
    for name, role in (("sam", "user"), ("lib", "library_manager"), ("kid", "user")):
        r = lab.admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                                 "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    try:
        sam = login(raw, "sam", "sam-password-1")
        listed = sam.get(f"{API}/quality/backups").json()
        assert [b["id"] for b in listed["items"]] == [str(backup.id)]
        assert "original_relative_path" not in listed["items"][0] and "object_key" not in listed["items"][0]
        assert sam.get(f"{API}/quality/backups/summary").json()["configured"] is True
        # which storage location holds a copy is for people who manage Quality or Storage
        assert listed["items"][0]["location_id"] is None and listed["items"][0]["location_name"] is None
        one = sam.get(f"{API}/quality/backups/{backup.id}").json()
        assert one["location_id"] is None and one["location_name"] is None
        files = sam.get(f"{API}/tracks/{lab.track_id}/audio-files")
        assert files.status_code == 200
        shown = [entry for item in files.json()["items"] for entry in (*item["copies"], *item["backups"])]
        assert shown and all(e["location_id"] is None and e["location_name"] is None for e in shown)
        for method, path in (("post", f"/quality/backups/{backup.id}/verify"),
                             ("post", f"/quality/backups/{backup.id}/restore"),
                             ("delete", f"/quality/backups/{backup.id}?confirm=true"),
                             ("post", f"/tracks/{lab.track_id}/quality/rollback"),
                             ("post", "/quality/backups/cleanup-preview")):  # fmt: skip
            r = getattr(sam, method)(f"{API}{path}", **({"json": {}} if method == "post" else {}))
            assert r.status_code == 403, (path, r.status_code)
    finally:
        raw.__exit__(None, None, None)
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    try:
        lib = login(raw, "lib", "lib-password-1")
        assert lib.get(f"{API}/quality/backups").json()["items"][0]["location_name"] == "Backup disk"
        files = lib.get(f"{API}/tracks/{lab.track_id}/audio-files").json()["items"]
        assert "Backup disk" in {
            e["location_name"] for item in files for e in (*item["copies"], *item["backups"])
        }
        assert lib.delete(f"{API}/quality/backups/{backup.id}").status_code == 400  # confirm=true required
        protected = lib.delete(f"{API}/quality/backups/{backup.id}", params={"confirm": "true"})
        assert protected.status_code == 403 and protected.json()["error"]["details"]["missing"] == [
            "system.manage"
        ]
    finally:
        raw.__exit__(None, None, None)
    # content restrictions: nothing about a recording kid can't see
    kid_user = db.scalar(select(User).where(User.username == "kid"))
    track = db.get(Track, lab.track_id)
    assert kid_user is not None and track is not None
    kid_user.restrictions, track.explicit = {"hide_explicit": True, "library_root_ids": []}, True
    db.commit()
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    try:
        kid = login(raw, "kid", "kid-password-1")
        assert kid.get(f"{API}/quality/backups").json()["items"] == []
        assert kid.get(f"{API}/quality/backups/summary").json()["states"] == {}
        for path in (f"/quality/backups/{backup.id}", f"/tracks/{lab.track_id}/audio-files",
                     f"/tracks/{lab.track_id}/quality/rollback-preview"):  # fmt: skip
            assert kid.get(f"{API}{path}").status_code == 404, path
    finally:
        raw.__exit__(None, None, None)
    # an administrator may delete it (the retired file can't be restored afterwards)
    assert (
        lab.admin.delete(f"{API}/quality/backups/{backup.id}", params={"confirm": "true"}).status_code == 204
    )
    db.refresh(backup)
    assert backup.state == "deleted" and not (lab.backup_dir / str(backup.object_key)).exists()
    assert lab.admin.get(f"{API}/quality/backups").json()["items"] == []
    assert lab.admin.get(f"{API}/quality/backups", params={"state": "deleted"}).json()["items"][0][
        "id"
    ] == str(backup.id)
    assert lab.admin.get(f"{API}/quality/backups", params={"state": "nope"}).status_code == 422
    assert lab.admin.get(f"{API}/quality/backups/{uuid.uuid4()}").status_code == 404


def test_library_candidates_and_staging_never_reach_the_scanner(lab: Lab, db: Session) -> None:
    """A better file already in the library is promoted in place (no copy); staged files live outside every library;
    a file put at a retired file's old path is catalogued as a new file."""
    make_mp3(
        lab.managed / "Artist" / "Song (FLAC).mp3", title="Song", artist="Artist", album="Album", seconds=200
    )
    _rescan(db, lab.root)
    better = db.scalar(select(AudioFile).where(AudioFile.relative_path == "Artist/Song (FLAC).mp3"))
    assert better is not None and better.track_id is not None
    scanned_as = better.track_id
    if scanned_as != lab.track_id:  # duplicate review merged it into the recording (keep both)
        better.track_id = lab.track_id
        db.flush()
        catalog.refresh_availability(db, [lab.track_id, scanned_as])
    assets.lock_track(db, lab.track_id).preferred_audio_file_id = lab.audio_id
    catalog.refresh_availability(db, [lab.track_id])
    db.commit()
    assert len(_files(db, lab.track_id)) == 2
    job = _drive(db, _start(db, _candidate(db, lab.track_id, source="library", audio_file_id=better.id)).id)
    assert job.state == "completed", job.error
    db.expire_all()
    track = db.get(Track, lab.track_id)
    assert track is not None and track.primary_audio_file_id == better.id
    assert len(_files(db, lab.track_id)) == 2
    assert not assets.staging_root().is_relative_to(lab.managed)
    # a new file at the retired file's old path is a new file of the library
    make_mp3(lab.managed / "Artist" / "Song.mp3", title="Song", artist="Artist", album="Album", seconds=200)
    _rescan(db, lab.root)
    paths = {f.relative_path: f.status for f in db.scalars(select(AudioFile))}
    assert (
        paths["Artist/Song.mp3"] == "present"
        and paths[catalog.retired_relative_path(lab.audio_id)] == "retired"
    )
