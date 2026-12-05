"""Sonara Quality (Phase 36), QA with a database: the analysis, integrity, spectrogram and authenticity routes and
jobs, Audio Health and the Quality center lists, the scheduled runner (one decode serving analysis and verification),
outages that defer instead of failing (local OSErrors and object storage errors), scans that never mark a file
unreadable for an outage and report formats they skip, the acquisition integrity gate and the import probe."""

from __future__ import annotations

import errno
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import mutagen
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioAnalysisResult,
    AudioFile,
    AudioIntegrityCheck,
    DownloadJob,
    LibraryRoot,
    LibraryScan,
    Notification,
    QualityHistory,
    QualityJob,
    StorageLocation,
    Track,
    User,
)
from sonara.services.library import scanner, tags
from sonara.services.quality import analysis, decoding, integrity, jobs, probe
from sonara.services.settings import put_group
from sonara.services.storage import media
from tests.audio import make_mp3, music_like, truncate_file, write_pcm
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.fakes import V1, FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration
API = "/api/v1"
needs_ffmpeg = pytest.mark.skipif(not decoding.available(), reason="FFmpeg/FFprobe are not installed")


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args], check=True,  # noqa: S603, S607
                   timeout=120)  # fmt: skip


def _signal(seconds: float = 20) -> Any:
    import numpy as np

    return np.stack([music_like(1, seconds), music_like(2, seconds)], axis=1) * 0.7


def _flac(path: Path, *, title: str, artist: str = "Band", seconds: float = 20, lossy: bool = False) -> Path:
    """A real FLAC (FFmpeg): genuine, or decoded from a 128 kbps MP3 (a transcode)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    wav = write_pcm(path.with_suffix(".src.wav"), _signal(seconds))
    source = wav
    if lossy:
        source = path.with_suffix(".src.mp3")
        _ffmpeg("-i", str(wav), "-b:a", "128k", str(source))
    _ffmpeg("-i", str(source), "-metadata", f"title={title}", "-metadata", f"artist={artist}", str(path))
    wav.unlink()
    if source != wav:
        source.unlink()
    return path


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return raw, login(raw, name, f"{name}-password-1")


def _library(admin: ApiClient, db: Session, folder: Path) -> LibraryRoot:
    r = admin.post(f"{API}/library/roots", json={"name": f"Lib {uuid.uuid4().hex[:6]}", "path": str(folder),
                                                 "read_only": True})  # fmt: skip
    assert r.status_code == 201, r.text
    _scan(db)
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    return root


def _scan(db: Session) -> None:
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    db.expire_all()


def _audio(db: Session, name: str) -> AudioFile:
    audio = db.scalar(select(AudioFile).where(AudioFile.relative_path == name))
    assert audio is not None, name
    return audio


def _run(job_id: str | uuid.UUID) -> str:
    return jobs.run(uuid.UUID(str(job_id)))


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    seen: list[tuple[str, dict[str, Any]]] = []
    real = hooks.emit

    def capture(session: Session, event: str, payload: dict[str, Any], *, user_id: Any = None) -> int:
        if event.startswith("quality."):
            seen.append((event, payload))
        return real(session, event, payload, user_id=user_id)

    monkeypatch.setattr(hooks, "emit", capture)
    return seen


# --- routes, permissions, empty views --------------------------------------------------------------------------------


def test_routes_check_permissions_and_show_nothing_analysed_yet(app: Any, client: TestClient, db: Session,
                                                                music_dir: Path) -> None:  # fmt: skip
    admin = complete_setup(client)
    make_mp3(music_dir / "a.mp3", title="Plain", seconds=5)
    _library(admin, db, music_dir)
    audio = _audio(db, "a.mp3")
    _person(admin, "sam", "user")
    _person(admin, "kid", "restricted")
    raw, kid = _as(app, "kid")
    try:
        for path in (f"/audio-files/{audio.id}/analysis", f"/audio-files/{audio.id}/integrity", "/quality/health",
                     f"/tracks/{audio.track_id}/quality/technical", "/quality/analysis/queue"):  # fmt: skip
            assert kid.get(f"{API}{path}").status_code == 403, path
    finally:
        raw.__exit__(None, None, None)
    raw, sam = _as(app, "sam")
    try:
        view = sam.get(f"{API}/audio-files/{audio.id}/analysis").json()
        assert view["status"] == "missing" and view["current"] is False
        assert view["current_algorithm_version"] == analysis.ALGORITHM_VERSION
        checks = sam.get(f"{API}/audio-files/{audio.id}/integrity").json()
        assert checks["status"] == "unknown" and checks["checks"] == []
        technical = sam.get(f"{API}/tracks/{audio.track_id}/quality/technical").json()
        assert [f["audio_file_id"] for f in technical["files"]] == [str(audio.id)]
        assert technical["files"][0]["primary"] and technical["can_manage"] is False
        assert technical["files"][0]["facts"]["codec"]["value"] == "mp3"
        health = sam.get(f"{API}/quality/health").json()
        assert (
            health["present"] == 1
            and health["analysis"]["never"] == 1
            and health["integrity"]["unknown"] == 1
        )
        assert health["scans"]["analysis_enabled"] is False  # off by default
        queue = sam.get(f"{API}/quality/analysis/queue").json()
        assert [(i["audio_file_id"], i["reason"]) for i in queue["items"]] == [(str(audio.id), "never")]
        assert queue["counts"] == {"awaiting_analysis": 1, "awaiting_verification": 1}
        assert sam.get(f"{API}/quality/suspected-transcodes").json() == {"items": [], "next_cursor": None}
        assert sam.get(f"{API}/quality/integrity-failures").json() == {"items": [], "next_cursor": None}
        # changes to shared assets need quality.manage
        assert (
            sam.put(f"{API}/audio-files/{audio.id}/authenticity", json={"verdict": None}).status_code == 403
        )
        assert sam.post(f"{API}/quality/verify", json={}).status_code == 403
        assert sam.get(f"{API}/audio-files/{uuid.uuid4()}/analysis").status_code == 404
    finally:
        raw.__exit__(None, None, None)
    r = admin.put(f"{API}/audio-files/{audio.id}/authenticity", json={"verdict": "confirmed_by_source"})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "not_analysed"


def test_lists_and_counts_leave_out_recordings_a_person_cant_see(app: Any, client: TestClient, db: Session,
                                                                   music_dir: Path) -> None:  # fmt: skip
    """Content restrictions: a person who can't see a recording gets nothing about its files (results are written
    here directly; no decoding)."""
    admin = complete_setup(client)
    make_mp3(music_dir / "open.mp3", title="Open", seconds=5)
    make_mp3(music_dir / "hidden.mp3", title="Hidden", seconds=5)
    _library(admin, db, music_dir)
    shown, hidden = _audio(db, "open.mp3"), _audio(db, "hidden.mp3")
    _person(admin, "kid", "user")
    kid_user, track = db.scalar(select(User).where(User.username == "kid")), db.get(Track, hidden.track_id)
    assert kid_user is not None and track is not None
    kid_user.restrictions, track.explicit = {"hide_explicit": True, "library_root_ids": []}, True
    db.commit()
    raw, kid = _as(app, "kid")
    try:
        queue = kid.get(f"{API}/quality/analysis/queue").json()
        assert [i["audio_file_id"] for i in queue["items"]] == [str(shown.id)]
        assert queue["counts"] == {"awaiting_analysis": 1, "awaiting_verification": 1}
    finally:
        raw.__exit__(None, None, None)
    now = utcnow()
    for audio in (shown, hidden):
        db.add(AudioAnalysisResult(audio_file_id=audio.id, algorithm_version=analysis.ALGORITHM_VERSION,
                                   status="ok", content_version=audio.media_version, measured={},
                                   spectral={"cutoff_hz": 16000}, authenticity="likely_lossy_origin"))  # fmt: skip
        db.add(AudioIntegrityCheck(audio_file_id=audio.id, track_id=audio.track_id, level="full_decode",
                                   result="failed", failure="truncated", checked_at=now))  # fmt: skip
        audio.integrity_status, audio.integrity_level, audio.integrity_checked_at = (
            "failed",
            "full_decode",
            now,
        )
    db.commit()
    assert len(admin.get(f"{API}/quality/suspected-transcodes").json()["items"]) == 2
    assert len(admin.get(f"{API}/quality/integrity-failures").json()["items"]) == 2
    raw, kid = _as(app, "kid")
    try:
        assert kid.get(f"{API}/audio-files/{hidden.id}/analysis").status_code == 404
        assert kid.get(f"{API}/audio-files/{hidden.id}/integrity").status_code == 404
        assert kid.get(f"{API}/audio-files/{shown.id}/analysis").json()["status"] == "ok"
        for path in ("/quality/suspected-transcodes", "/quality/integrity-failures"):
            assert [i["audio_file_id"] for i in kid.get(f"{API}{path}").json()["items"]] == [str(shown.id)], (
                path
            )
        health = kid.get(f"{API}/quality/health").json()
        assert health["present"] == 1 and health["integrity"]["failed"] == 1
        assert health["authenticity"]["likely_lossy_origin"] == 1
        assert {i["audio_file_id"] for i in health["recent_failures"]} == {str(shown.id)}
    finally:
        raw.__exit__(None, None, None)


def test_without_ffmpeg_requests_say_so(client: TestClient, db: Session, music_dir: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    make_mp3(music_dir / "a.mp3", seconds=5)
    _library(admin, db, music_dir)
    audio = _audio(db, "a.mp3")
    monkeypatch.setattr(decoding, "available", lambda: False)
    for r in (admin.post(f"{API}/tracks/{audio.track_id}/quality/analyze", json={}),
              admin.get(f"{API}/audio-files/{audio.id}/spectrogram"),
              admin.post(f"{API}/tracks/{audio.track_id}/quality/verify", json={"level": "full_decode"})):  # fmt: skip
        assert r.status_code == 503 and r.json()["error"]["code"] == "ffmpeg_missing", r.text
    # a header check needs no FFmpeg
    r = admin.post(f"{API}/tracks/{audio.track_id}/quality/verify", json={"level": "metadata"})
    assert r.status_code == 202 and r.json()["job"]["kind"] == "verify"
    assert _run(r.json()["job"]["id"]) == "completed"
    assert admin.get(f"{API}/audio-files/{audio.id}/integrity").json()["status"] == "ok"
    assert db.scalar(select(func.count()).select_from(AudioAnalysisResult)) == 0  # nothing recorded


# --- analysis, authenticity, history, events ------------------------------------------------------------------------


@needs_ffmpeg
def test_analysis_records_results_and_suspected_transcodes(client: TestClient, db: Session, music_dir: Path,
                                                           events: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    admin = complete_setup(client)
    _flac(music_dir / "genuine.flac", title="Genuine")
    _flac(music_dir / "transcode.flac", title="Transcode", lossy=True)
    _library(admin, db, music_dir)
    genuine, transcode = _audio(db, "genuine.flac"), _audio(db, "transcode.flac")
    r = admin.post(f"{API}/tracks/{transcode.track_id}/quality/analyze", json={})
    assert r.status_code == 202 and r.json()["job"]["kind"] == "analyze"
    again = admin.post(f"{API}/tracks/{transcode.track_id}/quality/analyze", json={})
    assert again.json()["job"]["id"] == r.json()["job"]["id"]  # asking twice never runs twice
    assert _run(r.json()["job"]["id"]) == "completed"
    view = admin.get(f"{API}/audio-files/{transcode.id}/analysis").json()
    assert view["status"] == "ok" and view["current"] is True
    assert (
        view["authenticity"]["verdict"] == "likely_lossy_origin"
        and 0 < view["authenticity"]["confidence"] < 1
    )
    assert view["measured"]["sample_rate_hz"] == 44100 and view["spectral"]["summary"]["text"]
    db.expire_all()
    assert _audio(db, "transcode.flac").lossless_basis == "decoded"
    suspected = admin.get(f"{API}/quality/suspected-transcodes").json()["items"]
    assert [i["audio_file_id"] for i in suspected] == [str(transcode.id)] and suspected[0][
        "title"
    ] == "Transcode"
    kinds = [e for e, _ in events]
    assert "quality.analysis_completed" in kinds and "quality.suspected_transcode" in kinds
    announced = next(p for e, p in events if e == "quality.suspected_transcode")
    assert announced["audio_file_id"] == str(transcode.id) and 0 < announced["confidence"] <= 100
    assert (
        db.scalar(select(func.count()).select_from(Notification).where(Notification.category == "quality"))
        >= 1
    )
    entry = db.scalar(select(QualityHistory).where(QualityHistory.action == "analysis_completed"))
    assert entry is not None and entry.audio_file_id == transcode.id and entry.track_title == "Transcode"
    # a manager's verdict counts as evidence; the analysis's own verdict stays visible
    r = admin.put(f"{API}/audio-files/{transcode.id}/authenticity",
                  json={"verdict": "no_indicators", "note": "Checked against the CD."})  # fmt: skip
    assert r.status_code == 200
    assert r.json()["authenticity"]["verdict"] == "no_indicators"
    assert r.json()["authenticity"]["analysis_verdict"] == "likely_lossy_origin"
    assert r.json()["authenticity"]["override"]["note"] == "Checked against the CD."
    assert admin.get(f"{API}/quality/suspected-transcodes").json()["items"] == []
    admin.put(f"{API}/audio-files/{transcode.id}/authenticity", json={"verdict": None})
    assert len(admin.get(f"{API}/quality/suspected-transcodes").json()["items"]) == 1
    # every present file of a track at once: one analyze_scan
    r = admin.post(
        f"{API}/tracks/{genuine.track_id}/quality/analyze", json={"audio_file_ids": [str(genuine.id)]}
    )
    assert _run(r.json()["job"]["id"]) == "completed"
    technical = admin.get(f"{API}/tracks/{genuine.track_id}/quality/technical").json()
    assert technical["files"][0]["analysis"]["authenticity"]["verdict"] == "no_indicators"
    assert technical["files"][0]["facts"]["lossless"]["provenance"] == "measured"
    health = admin.get(f"{API}/quality/health").json()
    assert health["analysis"]["current"] == 2 and health["authenticity"]["likely_lossy_origin"] == 1


@needs_ffmpeg
def test_retired_files_keep_their_last_result(client: TestClient, db: Session, music_dir: Path) -> None:
    admin = complete_setup(client)
    _flac(music_dir / "a.flac", title="A", seconds=8)
    _library(admin, db, music_dir)
    audio = _audio(db, "a.flac")
    assert (
        _run(admin.post(f"{API}/tracks/{audio.track_id}/quality/analyze", json={}).json()["job"]["id"])
        == "completed"
    )
    audio.status = "retired"
    db.commit()
    from sonara.services.quality.base import QualityConflict

    with pytest.raises(QualityConflict):
        analysis.analyze(db, audio)
    assert admin.post(f"{API}/tracks/{audio.track_id}/quality/analyze", json={}).status_code == 409
    assert admin.get(f"{API}/audio-files/{audio.id}/analysis").json()["status"] == "ok"
    assert audio.id not in analysis.due(db, limit=10)


# --- integrity --------------------------------------------------------------------------------------------------------


@needs_ffmpeg
def test_verification_finds_corrupted_recordings(client: TestClient, db: Session, music_dir: Path,
                                                 events: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    admin = complete_setup(client)
    _flac(music_dir / "good.flac", title="Good", seconds=10)
    truncate_file(_flac(music_dir / "cut.flac", title="Cut", seconds=40), 0.4)
    _library(admin, db, music_dir)
    cut, good = _audio(db, "cut.flac"), _audio(db, "good.flac")
    before = (music_dir / "cut.flac").read_bytes()
    r = admin.post(f"{API}/tracks/{cut.track_id}/quality/verify", json={"level": "full_decode"})
    assert r.status_code == 202 and r.json()["job"]["kind"] == "verify"
    assert _run(r.json()["job"]["id"]) == "completed"
    checks = admin.get(f"{API}/audio-files/{cut.id}/integrity").json()
    assert checks["status"] == "failed" and checks["level"] == "full_decode"
    assert (checks["checks"][0]["failure"], checks["checks"][0]["trigger"]) == ("truncated", "manual")
    assert (music_dir / "cut.flac").read_bytes() == before  # reported, never repaired or removed
    failures = admin.get(f"{API}/quality/integrity-failures").json()["items"]
    assert [i["audio_file_id"] for i in failures] == [str(cut.id)] and failures[0]["check"][
        "failure"
    ] == "truncated"
    failed = next(p for e, p in events if e == "quality.integrity_failed")
    assert (failed["audio_file_id"], failed["failure"], failed["level"]) == (
        str(cut.id),
        "truncated",
        "full_decode",
    )
    assert db.scalar(select(QualityHistory).where(QualityHistory.action == "integrity_failed")) is not None
    # the whole library, by a manager: one verify_scan
    r = admin.post(f"{API}/quality/verify", json={"level": "partial_decode"})
    assert r.status_code == 202 and r.json()["job"]["kind"] == "verify_scan"
    assert _run(r.json()["job"]["id"]) == "completed"
    db.expire_all()
    assert _audio(db, "good.flac").integrity_status == "ok"
    summary = db.scalar(select(QualityHistory).where(QualityHistory.action == "integrity_verified",
                                                     QualityHistory.count >= 1, QualityHistory.track_id.is_(None)))  # fmt: skip
    assert summary is not None  # one entry for the bulk run
    health = admin.get(f"{API}/quality/health").json()
    assert health["integrity"]["failed"] == 1 and health["integrity"]["ok"] == 1
    assert [i["audio_file_id"] for i in health["recent_failures"]] == [str(cut.id)] * len(
        health["recent_failures"]
    )
    assert good.id not in [uuid.UUID(i["audio_file_id"]) for i in health["recent_failures"]]


@needs_ffmpeg
def test_spectrograms_are_rendered_by_a_job_then_served(client: TestClient, db: Session, music_dir: Path,
                                                        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import spectrogram

    monkeypatch.setattr(spectrogram, "cache_dir", lambda: tmp_path / "spectrograms")
    admin = complete_setup(client)
    _flac(music_dir / "a.flac", title="A", seconds=10)
    _library(admin, db, music_dir)
    audio = _audio(db, "a.flac")
    first = admin.get(f"{API}/audio-files/{audio.id}/spectrogram", params={"width": 800, "height": 300})
    assert first.status_code == 202 and first.json()["job"]["kind"] == "spectrogram"
    assert _run(first.json()["job"]["id"]) == "completed"
    png = admin.get(f"{API}/audio-files/{audio.id}/spectrogram", params={"width": 800, "height": 300})
    assert (
        png.status_code == 200
        and png.headers["content-type"] == "image/png"
        and png.content[:4] == b"\x89PNG"
    )
    zoom = admin.get(f"{API}/audio-files/{audio.id}/spectrogram", params={"start_ms": 2000, "end_ms": 6000})
    assert zoom.status_code == 202
    assert admin.get(f"{API}/audio-files/{audio.id}/spectrogram", params={"width": 10}).status_code == 422


# --- outages: deferred, never failed or corrupt -------------------------------------------------------------------------


@needs_ffmpeg
def test_a_local_oserror_defers_and_keeps_the_last_result(client: TestClient, db: Session, music_dir: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    _flac(music_dir / "a.flac", title="A", seconds=8)
    _flac(music_dir / "b.flac", title="B", seconds=8)
    _library(admin, db, music_dir)
    a, b = _audio(db, "a.flac"), _audio(db, "b.flac")
    assert (
        _run(admin.post(f"{API}/tracks/{a.track_id}/quality/analyze", json={}).json()["job"]["id"])
        == "completed"
    )
    assert (
        _run(admin.post(f"{API}/tracks/{a.track_id}/quality/verify", json={}).json()["job"]["id"])
        == "completed"
    )

    def nas_down(*_a: Any, **_k: Any) -> Any:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(probe, "headers", nas_down)
    stale = db.get(AudioAnalysisResult, a.id)
    assert stale is not None
    stale.content_version = "0000000000000000"  # due again: it changed
    db.commit()
    job = admin.post(f"{API}/tracks/{a.track_id}/quality/analyze", json={}).json()["job"]
    assert _run(job["id"]) == "waiting"
    parked = db.get(QualityJob, uuid.UUID(job["id"]))
    assert parked is not None and parked.waiting_for == "storage"
    db.expire_all()
    row = db.get(AudioAnalysisResult, a.id)
    assert row is not None and row.status == "deferred" and row.measured  # the old measures are kept
    job = admin.post(f"{API}/tracks/{a.track_id}/quality/verify", json={"level": "full_decode"}).json()["job"]
    _run(job["id"])
    db.expire_all()
    assert _audio(db, "a.flac").integrity_status == "ok"  # unavailable keeps the last status
    job = admin.post(f"{API}/tracks/{b.track_id}/quality/verify", json={"level": "full_decode"}).json()["job"]
    _run(job["id"])
    db.expire_all()
    assert _audio(db, "b.flac").integrity_status == "unavailable"  # never checked: unavailable, not failed
    health = admin.get(f"{API}/quality/health").json()
    assert health["integrity"]["failed"] == 0 and health["recent_failures"] == []
    assert {i["audio_file_id"] for i in health["recent_unavailable"]} >= {str(b.id)}
    assert db.scalar(select(func.count()).select_from(AudioIntegrityCheck)
                     .where(AudioIntegrityCheck.result == "failed")) == 0  # fmt: skip


@pytest.fixture
def cloud(client: TestClient, moto_s3: str, db: Session) -> dict[str, Any]:
    from tests.storage_helpers import create_s3_provider, s3_client, s3_location

    admin = complete_setup(client)
    made = s3_location(admin, moto_s3, prefix="library", provider=create_s3_provider(
        admin, moto_s3, max_attempts=1, connect_timeout_s=1, read_timeout_s=2))  # fmt: skip
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(name="Cloud", path=media.remote_root_path(location.id), read_only=True,
                       storage_location_id=location.id)  # fmt: skip
    db.add(root)
    db.commit()
    from sonara.services.settings import put_group as put
    from sonara.services.storage import cache

    put(db, "storage_cache", {"enabled": False})  # every pass downloads (a cached copy would hide the count)
    db.commit()
    cache.invalidate_settings()
    made.update(root=root, client=s3_client(moto_s3), admin=admin)
    return made


def _remote_file(db: Session, cloud: dict[str, Any], local: Path, key: str) -> AudioFile:
    from sonara.models import Track

    cloud["client"].put_object(Bucket=cloud["bucket"], Key=f"library/{key}", Body=local.read_bytes())
    track = Track(title=local.stem, title_normalized=local.stem.lower(), search_text=local.stem.lower())
    db.add(track)
    db.flush()
    audio = AudioFile(library_root_id=cloud["root"].id, relative_path=key, size_bytes=local.stat().st_size,
                      mtime=utcnow(), codec=local.suffix[1:], container=local.suffix[1:], track_id=track.id,
                      lossless=local.suffix == ".flac", status="present")  # fmt: skip
    db.add(audio)
    db.flush()
    track.primary_audio_file_id = audio.id
    db.commit()
    return audio


@needs_ffmpeg
def test_a_remote_file_is_staged_once_per_pass(cloud: dict[str, Any], db: Session, tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.storage import objects

    audio = _remote_file(
        db, cloud, _flac(tmp_path / "remote.flac", title="Remote", seconds=8), "Band/remote.flac"
    )
    fetched: list[str] = []
    real = objects.get_to_file

    def counting(*args: Any, **kwargs: Any) -> Any:
        fetched.append(args[2])
        return real(*args, **kwargs)

    monkeypatch.setattr(objects, "get_to_file", counting)
    put_group(db, "quality", {"analysis_scan_enabled": True, "verification_scan_enabled": True,
                              "window_start": None, "window_end": None,
                              "verification": {"acquisition": "container", "upgrade_candidate": "full_decode",
                                               "library_scan": "full_decode", "restore": "full_decode"}})  # fmt: skip
    db.commit()
    started = analysis.run_scheduled(db)
    db.commit()
    assert started["started"] == "analyze_scan" and started["files"] == 1
    assert _run(started["job_id"]) == "completed"
    assert fetched == ["Band/remote.flac"]  # analysis and verification read one staged copy
    db.expire_all()
    assert db.get(AudioAnalysisResult, audio.id).status == "ok"  # type: ignore[union-attr]
    check = db.scalar(select(AudioIntegrityCheck).where(AudioIntegrityCheck.audio_file_id == audio.id))
    assert check is not None and (check.level, check.result, check.trigger) == ("full_decode", "ok", "scan")
    from sonara.services.storage import config

    assert not list(config.staging_dir().glob("*/remote.flac"))  # the staged copy is gone


def test_object_storage_errors_are_unavailable(cloud: dict[str, Any], db: Session, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.storage import objects
    from sonara.services.storage.base import ProviderUnavailable

    audio = _remote_file(db, cloud, make_mp3(tmp_path / "r.mp3", seconds=5), "Band/r.mp3")

    def down(*_a: Any, **_k: Any) -> Any:
        raise ProviderUnavailable("The provider didn't answer.")

    monkeypatch.setattr(objects, "get_to_file", down)
    outcome = integrity.verify(db, audio, level="container")
    db.commit()
    assert outcome.result == "unavailable" and outcome.failure is None
    db.expire_all()
    assert _audio(db, "Band/r.mp3").integrity_status == "unavailable"
    if decoding.available():
        row = analysis.analyze(db, _audio(db, "Band/r.mp3"))
        assert row.status == "deferred" and row.error


# --- the scheduled runner ---------------------------------------------------------------------------------------------


@needs_ffmpeg
def test_the_runner_is_off_by_default_and_works_inside_its_window(client: TestClient, db: Session,
                                                                  music_dir: Path) -> None:  # fmt: skip
    admin = complete_setup(client)
    _flac(music_dir / "a.flac", title="A", seconds=6)
    _flac(music_dir / "b.flac", title="B", seconds=6)
    _library(admin, db, music_dir)
    assert analysis.run_scheduled(db) == {"skipped": "disabled"}
    put_group(db, "quality", {"analysis_scan_enabled": True, "verification_scan_enabled": True,
                              "window_start": None, "window_end": None})  # fmt: skip
    db.commit()
    started = analysis.run_scheduled(db)
    db.commit()
    assert started["started"] == "analyze_scan" and started["files"] == 2
    assert analysis.run_scheduled(db)["running"] == started["job_id"]  # one scheduled scan at a time
    assert _run(started["job_id"]) == "completed"
    db.expire_all()
    assert (
        db.scalar(
            select(func.count()).select_from(AudioAnalysisResult).where(AudioAnalysisResult.status == "ok")
        )
        == 2
    )
    # the same decode verified them (partial_decode by default: a full decode satisfies it)
    assert db.scalar(select(func.count()).select_from(AudioIntegrityCheck)) == 2
    entries = list(db.scalars(select(QualityHistory).where(QualityHistory.action == "analysis_completed")))
    assert [e.count for e in entries] == [2]  # one summary for the scan, no per-file entries
    assert analysis.run_scheduled(db) == {"idle": True}
    put_group(db, "quality", {"analysis_scan_enabled": True, "window_start": "00:00", "window_end": "00:01"})
    db.commit()
    assert analysis.run_scheduled(db).get("skipped") in ("outside_window", None)


# --- scans: outages and skipped formats (QM6, §52.3) -------------------------------------------------------------------


def test_scans_never_mark_a_file_unreadable_for_an_outage(client: TestClient, db: Session, music_dir: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin = complete_setup(client)
    make_mp3(music_dir / "a.mp3", title="A", seconds=5)
    make_mp3(music_dir / "b.mp3", title="B", seconds=5)
    (music_dir / "album.tak").write_bytes(b"tBaK" + bytes(100))
    (music_dir / "notes.txt").write_text("not audio")
    root = _library(admin, db, music_dir)
    assert _audio(db, "a.mp3").status == "present"
    real = mutagen.File

    def flaky(target: Any, *args: Any, **kwargs: Any) -> Any:
        if str(target).endswith("a.mp3"):
            raise mutagen.MutagenError(OSError(errno.EIO, "Input/output error"))
        return real(target, *args, **kwargs)

    monkeypatch.setattr(tags.mutagen, "File", flaky)
    r = admin.post(f"{API}/library/scan", json={"root_id": str(root.id), "kind": "full"})
    assert r.status_code in (201, 202), r.text
    _scan(db)
    audio = _audio(db, "a.mp3")
    assert audio.status == "present" and audio.status_detail is None  # not "unreadable"
    scan = db.scalar(select(LibraryScan).order_by(LibraryScan.created_at.desc()).limit(1))
    assert scan is not None and scan.errors == 1
    assert scan.skipped_formats == {str(root.id): {".tak": 1}}
    health = admin.get(f"{API}/quality/health").json()
    assert health["skipped_formats"] == [{"library_root_id": str(root.id), "library_name": root.name,
                                          "extension": ".tak", "count": 1}]  # fmt: skip
    assert (music_dir / "album.tak").exists()  # reported only


# --- acquisition: the integrity gate and the import probe ------------------------------------------------------------


def test_the_acquisition_gate_rejects_damage_and_retries_outages(setup: dict[str, Any], fake: FakeProvider,
                                                                 db: Session, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality.types import IntegrityOutcome

    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "Band - Fine")
    job = admin.post(f"{API}/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    assert run_jobs(db) == ["completed"]
    done = db.get(DownloadJob, uuid.UUID(job["id"]))
    assert done is not None and done.result_track_id is not None
    imported = db.scalar(select(AudioFile).where(AudioFile.track_id == done.result_track_id))
    assert imported is not None and imported.bitrate_mode is not None  # the import probe ran
    calls: list[str] = []

    def gate(path: Path, *, level: Any = None, db: Any = None) -> IntegrityOutcome:
        calls.append(path.name)
        return IntegrityOutcome(level="container", result=outcomes.pop(0), failure="unreadable_header",
                                detail="The headers can't be read.")  # fmt: skip

    outcomes = ["failed", "unavailable"]
    monkeypatch.setattr(integrity, "gate_acquisition", gate)
    from tests.integration.fakes import V2, V3

    fake.add(V2, "Band - Broken")
    fake.add(V3, "Band - Flaky")
    j2 = admin.post(f"{API}/downloads", json={"url": f"https://youtu.be/{V2}"}).json()
    j3 = admin.post(f"{API}/downloads", json={"url": f"https://youtu.be/{V3}"}).json()
    assert sorted(run_jobs(db)) == ["failed", "retrying"]
    broken = admin.get(f"{API}/downloads/{j2['id']}").json()
    assert broken["failure_kind"] == "invalid" and "integrity" in broken["message"]
    assert admin.get(f"{API}/downloads/{j3['id']}").json()["state"] == "queued"
    assert len(calls) == 2  # one gate per download


@needs_ffmpeg
def test_the_gate_verifies_at_the_configured_depth(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                                   tmp_path: Path) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    cut = tmp_path / "cut.mp3"
    _ffmpeg("-i", str(write_pcm(tmp_path / "s.wav", _signal(30))), "-b:a", "192k", str(cut))
    truncate_file(cut, 0.5)

    def acquire_cut(ref: Any, workdir: Path, progress: Any, *, max_bytes: int) -> Path:
        workdir.mkdir(parents=True, exist_ok=True)
        return Path(shutil.copy(cut, workdir / f"{ref.id}.mp3"))

    fake.acquire = acquire_cut  # type: ignore[method-assign]
    fake.add(V1, "Band - Cut Short")
    admin.post(f"{API}/downloads", json={"url": f"https://youtu.be/{V1}"})
    assert run_jobs(db) == ["completed"]  # the default depth (container) reads headers only
    put_group(db, "quality", {"verification": {"acquisition": "full_decode", "upgrade_candidate": "full_decode",
                                               "library_scan": "partial_decode", "restore": "full_decode"}})  # fmt: skip
    db.commit()
    from tests.integration.fakes import V2

    fake.add(V2, "Band - Cut Again")
    admin.post(f"{API}/downloads", json={"url": f"https://youtu.be/{V2}"})
    assert run_jobs(db) == ["failed"]
    failed = db.scalar(select(DownloadJob).where(DownloadJob.state == "failed"))
    assert failed is not None and failed.failure_kind == "invalid" and "cut short" in (failed.message or "")
