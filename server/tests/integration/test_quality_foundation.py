"""Sonara Quality (Phase 36) foundation with a database: permission grants, the settings group, the routes'
permissions and their ``not_supported`` answers until built, durable quality jobs, the preferred file pin, retired
assets, metadata authority, frozen media keys, re-keying on merges, the reconcile helpers, history, hook events, the
scheduled passes, and migration 0067 on existing data (upgrade and downgrade)."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine
from sonara.models import (
    Album,
    Artist,
    AudioFile,
    Genre,
    LibraryRoot,
    QualityHistory,
    QualityJob,
    QualityProfile,
    QualityProfileAssignment,
    QualityUpgradeCandidate,
    QualityWatch,
    RecordingQualityStatus,
    Track,
    TrackArtist,
    User,
)
from sonara.services.library import catalog, scanner
from sonara.services.library.media_key import computed_version, media_key
from sonara.services.library.tags import AudioMetadata
from sonara.services.quality import assign, jobs, status
from sonara.services.quality import history as quality_history
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return raw, login(raw, name, f"{name}-password-1")


def _root(db: Session, admin: ApiClient, path: Path) -> LibraryRoot:
    r = admin.post(f"{API}/library/roots", json={"name": f"Root {uuid.uuid4().hex[:6]}", "path": str(path),
                                                 "read_only": True})  # fmt: skip
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    return root


def _artist(db: Session, name: str) -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower())
    db.add(artist)
    db.flush()
    return artist


def _track(db: Session, title: str, *, artist: Artist | None = None, album: Album | None = None) -> Track:
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None,
                  search_text=title.lower())  # fmt: skip
    db.add(track)
    db.flush()
    if artist is not None:
        db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
        db.flush()
    return track


def _file(db: Session, root: LibraryRoot, track: Track | None, name: str, *, lossless: bool = False,
          bitrate: int = 320, status_: str = "present", **kw: Any) -> AudioFile:  # fmt: skip
    audio = AudioFile(track_id=track.id if track else None, library_root_id=root.id, relative_path=name,
                      size_bytes=kw.pop("size_bytes", 8_000_000), mtime=kw.pop("mtime", utcnow()),
                      codec="flac" if lossless else "mp3", container="flac" if lossless else "mp3",
                      bitrate_kbps=bitrate, sample_rate_hz=44100, duration_ms=200_000, lossless=lossless,
                      status=status_, **kw)  # fmt: skip
    db.add(audio)
    db.flush()
    return audio


# --- permissions, settings, routes --------------------------------------------------------------------------------


def test_permissions_granted_to_the_default_roles(db: Session) -> None:
    rows = db.execute(text("SELECT r.code, rp.permission_code FROM role_permissions rp JOIN roles r ON r.id = rp.role_id"
                           " WHERE rp.permission_code LIKE 'quality.%'")).all()  # fmt: skip
    assert {(code, perm) for code, perm in rows} == {
        ("admin", "quality.use"), ("admin", "quality.manage"), ("library_manager", "quality.use"),
        ("library_manager", "quality.manage"), ("user", "quality.use"),
    }  # fmt: skip


def test_settings_group_needs_system_manage_and_turns_schedules_on(app: Any, client: TestClient) -> None:
    admin = complete_setup(client)
    _person(admin, "lea", "library_manager")
    current = admin.get(f"{API}/settings/quality").json()
    assert current["monitoring_enabled"] is False and current["verification"]["acquisition"] == "container"
    bad = admin.put(
        f"{API}/settings/quality", json={**current, "replacement_default": "replace_without_backup"}
    )
    assert bad.status_code == 422
    zone = admin.put(f"{API}/settings/quality", json={**current, "timezone": "Mars/Olympus"})
    assert zone.status_code == 422 and "timezone" in zone.json()["error"]["details"]["fields"]
    berlin = admin.put(f"{API}/settings/quality", json={**current, "timezone": "Europe/Berlin"})
    assert berlin.status_code == 200
    raw, lea = _as(app, "lea")
    try:
        assert lea.get(f"{API}/settings/quality").status_code == 403  # library managers lack system.manage
    finally:
        raw.__exit__(None, None, None)
    assert admin.put(f"{API}/settings/quality", json={**current, "monitoring_enabled": True,
                                                      "analysis_scan_enabled": True}).status_code == 200  # fmt: skip
    with get_engine().connect() as conn:
        enabled = dict(conn.execute(text("SELECT task_name, enabled FROM scheduled_tasks WHERE task_name LIKE "
                                         "'quality.%' AND entity_id IS NULL")).all())  # fmt: skip
    assert enabled == {"quality.run": True, "quality.monitor": True, "quality.backups": False,
                       "quality.digest": False, "quality.reconcile": True}  # fmt: skip


def test_routes_enforce_permissions_and_answer_not_supported_until_built(app: Any, client: TestClient, db: Session,
                                                                          music_dir: Path) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "sam", "user")
    _person(admin, "kid", "restricted")
    track = _track(db, "Song")
    audio = _file(db, _root(db, admin, music_dir), track, "a.mp3")
    db.commit()
    raw, kid = _as(app, "kid")
    try:
        for path in ("/quality/jobs", "/quality/profiles", f"/tracks/{track.id}/quality",
                     f"/audio-files/{audio.id}/analysis", "/quality/overview"):  # fmt: skip
            assert kid.get(f"{API}{path}").status_code == 403, path
    finally:
        raw.__exit__(None, None, None)
    raw, sam = _as(app, "sam")
    try:
        assert sam.get(f"{API}/quality/jobs").json() == {"items": [], "next_cursor": None}
        assert sam.get(f"{API}/quality/upgrades").json() == {"items": [], "next_cursor": None}  # QU built it
        # every area is built: QP, QA, QU, QX and QL
        for path in ("/quality/profiles", f"/tracks/{track.id}/quality", f"/audio-files/{audio.id}/analysis",
                     "/quality/health", "/quality/upgrades", "/quality/overview", "/quality/backups"):  # fmt: skip
            assert sam.get(f"{API}{path}").status_code == 200, path
        # changes to shared assets need quality.manage, checked before anything runs
        assert (
            sam.put(
                f"{API}/quality/assignments", json={"target_kind": "server", "profile_id": None}
            ).status_code
            == 403
        )
        assert sam.put(f"{API}/tracks/{track.id}/preferred-audio-file",
                       json={"audio_file_id": str(audio.id)}).status_code == 403  # fmt: skip
        # QL is built: the Backup Manager answers (quality.use)
        assert sam.get(f"{API}/quality/backups").json() == {"items": [], "next_cursor": None}
    finally:
        raw.__exit__(None, None, None)


# --- durable jobs -------------------------------------------------------------------------------------------------


def _ready(db: Session, job: QualityJob) -> dict[str, Any]:
    job.state = "ready"
    return {"estimated_bytes": 10}


def _waits(db: Session, job: QualityJob) -> dict[str, Any]:
    jobs.wait(db, job, "backup_location", retry_at=utcnow() - timedelta(seconds=1), detail="no location")
    return {}


def test_jobs_dedupe_run_and_reconcile(db: Session, client: TestClient, dispatched: list[tuple[str, dict[str, Any]]],
                                       monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    complete_setup(client)
    owner = _admin(db)
    track = _track(db, "Song")
    first, created = jobs.create(
        db, "upgrade", user=owner, track_id=track.id, job_key=f"quality:track:{track.id}"
    )
    again, created_again = jobs.create(db, "rollback", user=owner, track_id=track.id,
                                       job_key=f"quality:track:{track.id}")  # fmt: skip
    db.commit()
    assert created and not created_again and again.id == first.id  # one mutation of a track at a time
    assert ("quality.job", {"job_id": str(first.id)}) in dispatched
    with pytest.raises(ValueError, match="unknown quality job kind"):
        jobs.create(db, "made_up", user=owner)

    # no handler registered for the kind: failed with not_supported, and the key is free again
    monkeypatch.setattr(jobs, "_load_handlers", lambda: None)
    monkeypatch.setattr(jobs, "_HANDLERS", {})
    assert jobs.run(first.id) == "failed"
    db.expire_all()
    failed = db.get(QualityJob, first.id)
    assert failed is not None and failed.state == "failed" and "isn't built yet" in (failed.error or "")
    fresh, created = jobs.create(
        db, "upgrade", user=owner, track_id=track.id, job_key=f"quality:track:{track.id}"
    )
    db.commit()
    assert created and fresh.id != first.id

    monkeypatch.setattr(jobs, "_HANDLERS", {"upgrade": lambda s, job: {"done": 1}, "backup_cleanup": _ready,
                                            "backup": _waits})  # fmt: skip
    assert jobs.run(fresh.id) == "completed"
    assert jobs.run(fresh.id) == "skipped"  # never twice
    preview, _ = jobs.create(db, "backup_cleanup", user=owner)
    parked, _ = jobs.create(db, "backup", user=owner)
    db.commit()
    assert jobs.run(preview.id) == "ready"
    assert jobs.run(parked.id) == "waiting"
    db.expire_all()
    done, ready, waiting = (db.get(QualityJob, j.id) for j in (fresh, preview, parked))
    assert done is not None and done.result == {"done": 1} and done.progress == 1.0 and done.finished_at
    assert ready is not None and ready.expires_at is not None and ready.finished_at is None
    assert waiting is not None and waiting.waiting_for == "backup_location"
    assert waiting.result["waiting_detail"] == "no location"

    stale, _ = jobs.create(db, "analyze", user=owner)
    stale.state, stale.heartbeat_at, stale.attempts = "running", utcnow() - timedelta(hours=1), 1
    dead, _ = jobs.create(db, "verify", user=owner)
    dead.state, dead.heartbeat_at, dead.attempts = "running", utcnow() - timedelta(hours=1), jobs.MAX_ATTEMPTS
    lost, _ = jobs.create(db, "spectrogram", user=owner)
    db.flush()
    db.execute(
        text("UPDATE quality_jobs SET created_at = now() - interval '1 hour' WHERE id = :id"), {"id": lost.id}
    )
    ready.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    dispatched.clear()
    assert jobs.reconcile(db) == 5  # stale, dead, lost, the due waiting job, the expired preview
    db.commit()
    db.expire_all()
    states = {j.id: db.get(QualityJob, j.id).state for j in (stale, dead, lost, preview, parked)}  # type: ignore[union-attr]
    assert states == {stale.id: "queued", dead.id: "failed", lost.id: "queued", preview.id: "cancelled",
                      parked.id: "queued"}  # fmt: skip
    sent = {kwargs["job_id"] for name, kwargs in dispatched if name == "quality.job"}
    assert sent == {str(stale.id), str(lost.id), str(parked.id)}
    assert ("quality.job", {"job_id": str(stale.id)}) in dispatched
    assert jobs.reconcile(db) == 0  # the lost job was just sent again: not again before STALE_AFTER


def test_job_controls_visibility_and_previews(app: Any, client: TestClient, db: Session,
                                              monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    _person(admin, "sam", "user")
    _person(admin, "eve", "user")
    sam_user = db.scalar(select(User).where(User.username == "sam"))
    assert sam_user is not None
    mine, _ = jobs.create(db, "analyze", user=sam_user)
    preview, _ = jobs.create(db, "backup_cleanup", user=_admin(db))
    preview.state = "ready"
    db.commit()
    raw, sam = _as(app, "sam")
    try:
        assert [j["id"] for j in sam.get(f"{API}/quality/jobs").json()["items"]] == [str(mine.id)]
        assert sam.get(f"{API}/quality/jobs/{preview.id}").status_code == 404  # someone else's job
        assert sam.post(f"{API}/quality/jobs/{mine.id}/pause").json()["state"] == "paused"
        assert sam.post(f"{API}/quality/jobs/{mine.id}/pause").json()["state"] == "paused"  # already paused
        assert sam.post(f"{API}/quality/jobs/{mine.id}/resume").json()["state"] == "queued"
        assert sam.post(f"{API}/quality/jobs/{mine.id}/resume").status_code == 409
        assert sam.post(f"{API}/quality/jobs/{mine.id}/confirm").status_code == 409  # not a ready preview
        assert sam.post(f"{API}/quality/jobs/{mine.id}/cancel").json()["state"] == "cancelled"
        assert sam.post(f"{API}/quality/jobs/{mine.id}/cancel").status_code == 409
    finally:
        raw.__exit__(None, None, None)
    raw, eve = _as(app, "eve")
    try:
        assert eve.get(f"{API}/quality/jobs/{mine.id}").status_code == 404
    finally:
        raw.__exit__(None, None, None)
    # managers see every job; a ready preview whose kind has no confirmer yet answers not_supported
    listed = admin.get(f"{API}/quality/jobs", params={"active": "true", "limit": 1})
    assert listed.status_code == 200 and len(listed.json()["items"]) == 1 and listed.json()["next_cursor"]
    following = admin.get(
        f"{API}/quality/jobs", params={"active": "true", "cursor": listed.json()["next_cursor"]}
    )
    assert following.status_code == 200
    assert admin.get(f"{API}/quality/jobs", params={"cursor": "nonsense"}).status_code == 400
    monkeypatch.setattr(jobs, "_load_handlers", lambda: None)
    monkeypatch.setattr(jobs, "_CONFIRMERS", {})
    r = admin.post(f"{API}/quality/jobs/{preview.id}/confirm")
    assert r.status_code == 501 and r.json()["error"]["code"] == "not_supported"
    started: list[uuid.UUID] = []

    def confirm(session: Session, user: User, job: QualityJob) -> QualityJob:
        started.append(job.id)
        work, _ = jobs.create(session, "backup_cleanup", user=user, params={"preview_id": str(job.id)})
        job.state = "completed"
        return work

    monkeypatch.setattr(jobs, "_CONFIRMERS", {"backup_cleanup": confirm})
    r = admin.post(f"{API}/quality/jobs/{preview.id}/confirm")
    assert r.status_code == 202 and r.json()["job"]["params"] == {"preview_id": str(preview.id)}
    assert started == [preview.id]


# --- core behaviour: the pin, retired assets, metadata authority, media keys --------------------------------------


def test_preferred_file_stays_primary_and_retired_never_is(
    db: Session, client: TestClient, music_dir: Path
) -> None:
    root = _root(db, complete_setup(client), music_dir)
    track = _track(db, "Song")
    mp3 = _file(db, root, track, "a.mp3")
    flac = _file(db, root, track, "a.flac", lossless=True, bitrate=900)
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.primary_audio_file_id == flac.id  # the automatic ranking
    track.preferred_audio_file_id = mp3.id
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.primary_audio_file_id == mp3.id  # the pin wins while present
    mp3.status = "missing"
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.primary_audio_file_id == flac.id and track.available
    mp3.status = "present"
    flac.status = "retired"
    track.preferred_audio_file_id = flac.id  # a pin on a retired asset never makes it primary
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.primary_audio_file_id == mp3.id
    mp3.status = "retired"
    catalog.refresh_availability(db, [track.id])
    db.refresh(track)
    assert track.available is False


def test_scans_leave_retired_assets_alone(client: TestClient, music_dir: Path, db: Session) -> None:
    make_mp3(music_dir / "A" / "one.mp3", title="One", artist="Band", album="LP", track="1/2")
    make_mp3(music_dir / "A" / "two.mp3", title="Two", artist="Band", album="LP", track="2/2")
    admin = complete_setup(client)
    r = admin.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": True})
    root_id = r.json()["id"]

    def scan(kind: str = "incremental") -> None:
        admin.post(f"{API}/library/scan", json={"root_id": root_id, "kind": kind})
        db.expire_all()
        for scan_id in db.scalars(text("SELECT id FROM library_scans WHERE state = 'queued'")):
            scanner.run_scan(scan_id, "test-worker")
        db.expire_all()

    scan()
    one = db.scalar(select(AudioFile).where(AudioFile.relative_path.like("%one.mp3")))
    assert one is not None and one.status == "present"
    one.status = "retired"
    db.commit()
    # a changed file at a retired row's path is never catalogued again, as present or as a new file
    make_mp3(
        music_dir / "A" / "one.mp3", title="One (new)", artist="Band", album="LP", track="1/2", seconds=3
    )
    future = time.time() + 5
    os.utime(music_dir / "A" / "one.mp3", (future, future))
    for kind in ("incremental", "full"):
        scan(kind)
        db.refresh(one)
        assert one.status == "retired", kind
        assert db.scalar(text("SELECT count(*) FROM audio_files")) == 2
    # gone from disk: still retired, never "missing"
    (music_dir / "A" / "one.mp3").unlink()
    scan("full")
    db.refresh(one)
    assert one.status == "retired" and one.missing_since is None


def test_promoted_files_never_reidentify_their_track(
    db: Session, client: TestClient, music_dir: Path
) -> None:
    root = _root(db, complete_setup(client), music_dir)
    track = _track(db, "Real Title")
    original = _file(db, root, track, "orig.mp3")
    track.primary_audio_file_id = original.id
    promoted = _file(db, root, track, "better.flac", lossless=True, metadata_authority=False)
    meta = AudioMetadata(
        title="Wrong Title From Upgrade", artists=["Someone Else"], codec="flac", container="flac"
    )
    result = catalog.apply_metadata(db, promoted, meta, filename="better.flac", artwork_id=None,
                                    cache=catalog.CatalogCache())  # fmt: skip
    assert result.id == track.id and result.title == "Real Title" and result.available
    # the pinned asset describes the track: another file's tags don't re-identify it either
    track.preferred_audio_file_id = promoted.id
    promoted.metadata_authority = True
    other = _file(db, root, track, "other.mp3")
    result = catalog.apply_metadata(db, other, meta, filename="other.mp3", artwork_id=None,
                                    cache=catalog.CatalogCache())  # fmt: skip
    assert result.title == "Real Title"


def test_media_keys_survive_a_checksum_backfill(db: Session, client: TestClient, music_dir: Path) -> None:
    root = _root(db, complete_setup(client), music_dir)
    audio = _file(db, root, None, "k.mp3", size_bytes=1234)
    assert audio.media_version == computed_version(audio)
    key = media_key(audio)
    audio.content_hash = bytes(range(32))  # an integrity or backup pass learns the checksum
    db.commit()
    db.refresh(audio)
    assert media_key(audio) == key
    assert computed_version(audio) != audio.media_version
    # new bytes (a rescan saw another size or mtime) get a new version
    audio.size_bytes, audio.mtime = 4321, utcnow() + timedelta(seconds=10)
    scanner._new_content(audio)
    assert media_key(audio) != key and audio.integrity_status == "unknown"


# --- merges and reconcile -----------------------------------------------------------------------------------------


def _profile(db: Session, name: str = "P") -> QualityProfile:
    profile = QualityProfile(name=name, scope="system", settings={})
    db.add(profile)
    db.flush()
    return profile


def test_track_merge_rekeys_quality_rows(db: Session, client: TestClient, music_dir: Path) -> None:
    from sonara.services.library.duplicates import merge_track_into

    root = _root(db, complete_setup(client), music_dir)
    source, target = _track(db, "Song"), _track(db, "Song")
    _file(db, root, source, "s.mp3")
    _file(db, root, target, "t.flac", lossless=True)
    status.ensure(db, source.id).accepted_permanently = True
    db.add_all([QualityWatch(track_id=source.id), QualityWatch(track_id=target.id)])
    db.add_all([
        QualityUpgradeCandidate(track_id=source.id, source="provider", source_key="qobuz:1", rejected_permanently=True,
                                state="rejected"),
        QualityUpgradeCandidate(track_id=target.id, source="provider", source_key="qobuz:1"),
        QualityUpgradeCandidate(track_id=source.id, source="provider", source_key="qobuz:2"),
    ])  # fmt: skip
    profile = _profile(db)
    db.add(QualityProfileAssignment(profile_id=profile.id, target_kind="track", target_id=source.id))
    job, _ = jobs.create(db, "analyze", user=None, track_id=source.id)
    entry = quality_history.record(db, "analysis_completed", track=source)
    db.commit()
    merge_track_into(db, source.id, target.id)
    db.commit()
    db.expire_all()
    row = db.get(RecordingQualityStatus, target.id)
    assert row is not None and row.accepted_permanently and row.dirty  # the source's flags moved
    watches = {w.status: w for w in db.scalars(select(QualityWatch))}
    assert set(watches) == {"active", "stopped"} and watches["stopped"].stopped_reason == "merged"
    assert all(w.track_id == target.id for w in watches.values())
    candidates = {c.source_key: c for c in db.scalars(select(QualityUpgradeCandidate))}
    assert candidates["qobuz:1"].rejected_permanently and candidates["qobuz:1"].track_id == target.id
    assert candidates["qobuz:2"].track_id == target.id and len(candidates) == 2
    assert db.scalar(select(QualityProfileAssignment.target_id)) == target.id
    assert db.get(QualityJob, job.id).track_id == target.id  # type: ignore[union-attr]
    assert db.get(QualityHistory, entry.id).track_id == target.id  # type: ignore[union-attr]


def test_album_artist_and_genre_merges_rekey_assignments(db: Session, client: TestClient) -> None:
    from sonara.services.metadata import editor, genres

    complete_setup(client)
    admin = _admin(db)
    band, other = _artist(db, "Band"), _artist(db, "Band (dupe)")
    lp = Album(title="LP", title_normalized="lp", album_artist_id=band.id)
    dupe = Album(title="LP!", title_normalized="lp!", album_artist_id=band.id)
    db.add_all([lp, dupe])
    db.flush()
    moved = _track(db, "Moved", artist=other, album=dupe)
    stays = _track(db, "Stays", artist=band, album=lp)
    for t in (moved, stays):
        status.ensure(db, t.id).dirty = False
    rock, rocks = Genre(name="Rock", slug="rock-q"), Genre(name="Rocks", slug="rocks-q")
    db.add_all([rock, rocks])
    db.flush()
    profile, theirs = _profile(db, "Mine"), _profile(db, "Theirs")
    db.add_all([
        QualityProfileAssignment(profile_id=profile.id, target_kind="album", target_id=dupe.id),
        QualityProfileAssignment(profile_id=profile.id, target_kind="artist", target_id=other.id),
        QualityProfileAssignment(profile_id=theirs.id, target_kind="artist", target_id=band.id),
        QualityProfileAssignment(profile_id=profile.id, target_kind="genre", target_id=rocks.id),
    ])  # fmt: skip
    db.commit()
    editor.merge_albums(db, admin, lp, [dupe.id])
    db.commit()
    by_kind = {
        (a.target_kind, a.profile_id): a.target_id for a in db.scalars(select(QualityProfileAssignment))
    }
    assert by_kind[("album", profile.id)] == lp.id
    db.expire_all()
    # both albums' recordings are assessed again (the editor moved the tracks before the quality re-keying)
    assert db.get(RecordingQualityStatus, moved.id).dirty and db.get(RecordingQualityStatus, stays.id).dirty  # type: ignore[union-attr]
    editor.merge_artists(db, admin, band, [other.id])
    db.commit()
    artists = list(
        db.scalars(select(QualityProfileAssignment).where(QualityProfileAssignment.target_kind == "artist"))
    )
    assert [(a.profile_id, a.target_id) for a in artists] == [(theirs.id, band.id)]  # the target's own wins
    genres.merge_genres(db, rock, [rocks.id])
    db.commit()
    assert db.scalar(select(QualityProfileAssignment.target_id).where(
        QualityProfileAssignment.target_kind == "genre")) == rock.id  # fmt: skip


def test_reconcile_prunes_dangling_assignments_and_status_helpers(db: Session, client: TestClient) -> None:
    complete_setup(client)
    profile = _profile(db)
    track = _track(db, "Kept")
    gone = _track(db, "Gone")
    db.add_all([
        QualityProfileAssignment(profile_id=profile.id, target_kind="track", target_id=track.id),
        QualityProfileAssignment(profile_id=profile.id, target_kind="track", target_id=gone.id),
        QualityProfileAssignment(profile_id=profile.id, target_kind="album", target_id=uuid.uuid4()),
        QualityProfileAssignment(profile_id=profile.id, target_kind="server", target_id=None),
    ])  # fmt: skip
    db.flush()
    db.delete(gone)
    db.commit()
    assert assign.prune_dangling(db) == 2
    kinds = sorted(a.target_kind for a in db.scalars(select(QualityProfileAssignment)))
    assert kinds == ["server", "track"]
    row = status.ensure(db, track.id)
    assert row.dirty and row.compliance == "not_assessable"
    assert status.ensure(db, track.id) is row  # idempotent
    row.dirty = False
    db.flush()
    assert status.mark_dirty(db, [track.id, uuid.uuid4()]) == 1
    assert status.mark_dirty(db, [track.id]) == 0  # already dirty
    db.refresh(row)
    row.dirty, row.profile_id = False, profile.id
    db.flush()
    assert status.mark_all_dirty(db, profile_id=uuid.uuid4()) == 0
    assert status.mark_all_dirty(db, profile_id=profile.id) == 1
    assert status.get(db, uuid.uuid4()) is None


def test_history_keeps_names_and_hook_events_reach_hooks(db: Session, client: TestClient,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services import hooks
    from sonara.services.quality import events

    complete_setup(client)
    band = _artist(db, "Band")
    track = _track(db, "Song", artist=band)
    db.refresh(track)
    entry = quality_history.record(db, "asset_replaced", track=track.id, actor=_admin(db), verified=True,
                                   before={"codec": "mp3"}, after={"codec": "flac"}, details={"backup_id": uuid.uuid4()})  # fmt: skip
    assert (entry.track_title, entry.artist_name, entry.verified, entry.count) == ("Song", "Band", True, 1)
    with pytest.raises(ValueError, match="never stores"):
        quality_history.record(db, "asset_replaced", details={"original_relative_path": "x"})
    with pytest.raises(ValueError, match="unknown quality history action"):
        quality_history.record(db, "made_up")
    bulk = quality_history.record(db, "integrity_verified", count=0, details={"track_ids": []})
    assert bulk.count == 1
    db.commit()
    db.delete(track)
    db.commit()
    db.refresh(entry)
    assert entry.track_id is None and entry.track_title == "Song"  # survives the track
    db.execute(
        text("UPDATE quality_history SET created_at = now() - interval '400 days' WHERE id = :id"),
        {"id": entry.id},
    )
    assert quality_history.cleanup(db, keep_days=0) == 0 and quality_history.cleanup(db, keep_days=365) == 1

    seen: list[tuple[str, dict[str, Any], Any]] = []
    monkeypatch.setattr(
        hooks,
        "emit",
        lambda session, event, payload, *, user_id=None: seen.append((event, payload, user_id)) or 0,
    )
    events.emit(
        db, "quality.upgrade_completed", {"track_id": uuid.UUID(int=1), "quality_job_id": uuid.UUID(int=2)}
    )
    assert seen == [("quality.upgrade_completed", {"track_id": str(uuid.UUID(int=1)),
                                                   "quality_job_id": str(uuid.UUID(int=2))}, None)]  # fmt: skip
    assert _admin(db).id in events.quality_users(db)


def test_scheduled_passes_cost_nothing_until_used(db: Session, client: TestClient,
                                                  dispatched: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    from sonara.worker import tasks_quality as tasks

    complete_setup(client)
    for task in (tasks.run, tasks.monitor, tasks.backups, tasks.digest, tasks.reconcile):
        assert task.run() == {"skipped": "nothing_to_do"}, task.name
    _profile(db)
    track = _track(db, "Watched")
    db.add(QualityWatch(track_id=track.id))
    db.commit()
    result = tasks.reconcile.run()
    assert result == {
        "upgrades_swept": 0,
        "assignments_pruned": 0,
        "history_removed": 0,
        "status_refreshed": 0,
    }  # nothing assigned, no upgrade left anything behind
    # something is watched, but monitoring is off on the server: no search
    assert tasks.monitor.run() == {"skipped": "nothing_to_do"}
    db.execute(text("INSERT INTO system_settings (key, value) VALUES ('quality', CAST(:v AS jsonb)) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"),
               {"v": '{"monitoring_enabled": true, "analysis_scan_enabled": true}'})  # fmt: skip
    db.commit()
    # QU's monitor: the watched recording is due, so one budgeted search is queued
    assert tasks.monitor.run() == {"expired": 0, "profile_stopped": 0, "fallbacks_watched": 0, "profile_watched": 0,
                                   "closed": 0, "upgrades_started": 0, "queued": 1, "due": 1, "searches_left": 200,
                                   "budget_exhausted": False}  # fmt: skip
    assert [name for name, _ in dispatched] == ["quality.job"]
    ran = tasks.run.run()  # QA's runner: nothing to analyse here (or outside its window, or no FFmpeg)
    assert ran == {"idle": True} or ran.get("skipped") in ("outside_window", "ffmpeg_missing"), ran
    with get_engine().connect() as conn:
        errors = conn.execute(
            text("SELECT count(*) FROM scheduled_tasks WHERE last_error IS NOT NULL")
        ).scalar()
    assert errors == 0


# --- migration 0067 on existing data ------------------------------------------------------------------------------


def _migrate(target: str) -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture
def at_0066(migrated_db: str, db_clean: None) -> Iterator[None]:
    _migrate("0066")
    try:
        yield
    finally:
        upgrade_to_head()


def test_migration_carries_existing_data(at_0066: None) -> None:
    engine = get_engine()
    root, plain, hashed, remote, unknown, track, location = (uuid.uuid4() for _ in range(7))
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO storage_locations (id, provider_id, name) SELECT :l, id, 'L' FROM storage_providers "
                          "WHERE builtin"), {"l": location})  # fmt: skip
        conn.execute(text("INSERT INTO library_roots (id, name, path, storage_location_id) VALUES (:id, 'R', '/srv/m', :l)"),
                     {"id": root, "l": location})  # fmt: skip
        conn.execute(
            text("INSERT INTO tracks (id, title, title_normalized) VALUES (:id, 'T', 't')"), {"id": track}
        )
        conn.execute(text(
            "INSERT INTO audio_files (id, track_id, library_root_id, relative_path, size_bytes, mtime, codec, container,"
            " lossless, content_hash, object_etag) VALUES"
            " (:a, :t, :r, 'a.flac', 1000, '2026-01-02 03:04:05.678+00', 'flac', 'flac', true, NULL, NULL),"
            " (:b, :t, :r, 'b.mp3', 2000, '2026-01-02 03:04:05+00', 'mp3', 'mp3', false, :h, NULL),"
            " (:c, :t, :r, 'c.mp3', 3000, '2026-01-02 03:04:05+00', 'mp3', 'mp3', false, NULL, 'etag-1'),"
            " (:d, :t, :r, 'd.xyz', 4000, '2026-01-02 03:04:05+00', 'unknown', 'unknown', false, NULL, NULL)"
        ), {"a": plain, "b": hashed, "c": remote, "d": unknown, "t": track, "r": root,
            "h": bytes(range(32))})  # fmt: skip
        conn.execute(
            text("UPDATE tracks SET primary_audio_file_id = :a WHERE id = :t"), {"a": plain, "t": track}
        )
    upgrade_to_head()
    with Session(engine) as db:
        rows = {a.id: a for a in db.scalars(select(AudioFile))}
        for audio in rows.values():  # the SQL backfill is the media key formula: no key changes
            assert audio.media_version == computed_version(audio), audio.relative_path
        assert rows[hashed].media_version == bytes(range(32)).hex()[:16]
        assert {a.relative_path: a.lossless_basis for a in rows.values()} == {
            "a.flac": "codec", "b.mp3": "codec", "c.mp3": "codec", "d.xyz": None}  # fmt: skip
        assert all(a.integrity_status == "unknown" and a.metadata_authority for a in rows.values())
        t = db.get(Track, track)
        assert t is not None and t.preferred_audio_file_id is None and t.primary_audio_file_id == plain
        alt = db.execute(text("SELECT builtin, same_performance FROM recording_version_types "
                              "WHERE slug = 'alternate_mix'")).one()  # fmt: skip
        assert tuple(alt) == (True, True)
        rows[unknown].status = "retired"
        t.preferred_audio_file_id = hashed
        db.commit()
    _migrate("0066")
    with engine.begin() as conn:
        statuses = dict(conn.execute(text("SELECT relative_path, status FROM audio_files")).all())
        assert statuses == {"a.flac": "present", "b.mp3": "present", "c.mp3": "present", "d.xyz": "missing"}
        assert conn.execute(text("SELECT count(*) FROM audio_files")).scalar() == 4  # nothing deleted
        assert conn.execute(text("SELECT to_regclass('quality_jobs')")).scalar() is None
        assert (
            conn.execute(text("SELECT count(*) FROM permissions WHERE code LIKE 'quality.%'")).scalar() == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM recording_version_types WHERE slug = 'alternate_mix'")
            ).scalar()
            == 0
        )
