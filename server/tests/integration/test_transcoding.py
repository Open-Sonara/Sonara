"""Phase 8a: direct streaming vs on-demand transcoding, the transcode cache, and loudness data."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFeatures, AudioFile, Device, LibraryScan, Track, User
from sonara.services.analysis.features import ANALYZER_VERSION
from sonara.services.library import scanner, transcode
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, dispatched: list[Any]) -> ApiClient:
    make_flac(music_dir / "hi.flac", tags={"title": "Lossless", "artist": "A", "replaygain_track_gain": "-6.50 dB",
                                           "replaygain_album_gain": "-7.25 dB", "replaygain_track_peak": "0.98"})  # fmt: skip
    make_mp3(music_dir / "lo.mp3", title="Lossy", artist="B")
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


@pytest.fixture
def fake_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Pretend FFmpeg ran: write a small file where the command says the output goes."""
    calls: list[list[str]] = []

    def run(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        Path(args[-1]).write_bytes(b"OggS" + b"\x00" * 4096)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(transcode.subprocess, "run", run)
    return calls


def tracks(db: Session) -> dict[str, Track]:
    return {t.title: t for t in db.scalars(select(Track))}


def admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def test_plans(lib: ApiClient, db: Session) -> None:
    by = tracks(db)
    flac = db.get(AudioFile, by["Lossless"].primary_audio_file_id)
    mp3 = db.get(AudioFile, by["Lossy"].primary_audio_file_id)
    assert flac is not None and mp3 is not None
    user = admin(db)
    original = transcode.plan(db, user, flac)
    assert (original.transcode, original.lossless, original.codec) == (False, True, "flac")
    standard = transcode.plan(db, user, flac, quality="standard")
    assert (standard.transcode, standard.codec, standard.bitrate_kbps, standard.lossless) == (
        True,
        "opus",
        160,
        False,
    )
    no_opus = transcode.plan(db, user, flac, quality="data_saver", accept={"mp3", "aac"})
    assert (no_opus.codec, no_opus.bitrate_kbps, no_opus.media_type) == ("aac", 64, "audio/mp4")
    unplayable = transcode.plan(db, user, flac, accept={"mp3"})  # e.g. a browser without FLAC
    assert (unplayable.transcode, unplayable.bitrate_kbps) == (True, 256)
    assert "can't be played" in unplayable.reason
    lower = transcode.plan(db, user, mp3, quality="high")  # never upgrade a lossy file
    assert lower.transcode is False and "already" in lower.reason
    custom = transcode.plan(db, user, flac, quality="custom", bitrate=96)
    assert custom.bitrate_kbps == 96
    # Defaults: the device's override, then the user's preference.
    prefs = lib.get("/api/v1/me/preferences").json()
    prefs["streaming_quality"] = "standard"
    assert lib.put("/api/v1/me/preferences", json=prefs).status_code == 200
    db.expire_all()
    assert transcode.plan(db, user, flac).bitrate_kbps == 160
    device = Device(user_id=user.id, name="Phone", quality_override="data_saver")
    db.add(device)
    db.commit()
    assert transcode.plan(db, user, flac, device_id=device.id).bitrate_kbps == 64
    settings = lib.get("/api/v1/settings/audio").json()
    settings["transcoding"]["enabled"] = False
    assert lib.put("/api/v1/settings/audio", json=settings).status_code == 200
    off = transcode.plan(db, user, flac, quality="data_saver")
    assert off.transcode is False and "turned off" in off.reason


def test_stream_transcodes_once_and_supports_ranges(
    lib: ApiClient, db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    track_id = tracks(db)["Lossless"].id
    r = lib.get(f"/api/v1/tracks/{track_id}/stream", params={"quality": "standard"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/ogg"
    assert r.headers["x-sonara-transcoded"] == "opus; 160 kbps"
    assert len(fake_ffmpeg) == 1
    cmd = fake_ffmpeg[0]
    assert cmd[:3] == ["ffmpeg", "-nostdin", "-hide_banner"] and "libopus" in cmd and "160k" in cmd
    partial = lib.client.get(f"/api/v1/tracks/{track_id}/stream", params={"quality": "standard"},
                             headers={"Range": "bytes=0-9"})  # fmt: skip
    assert partial.status_code == 206 and partial.content == b"OggS" + b"\x00" * 6
    assert len(fake_ffmpeg) == 1  # served from the cache
    direct = lib.get(f"/api/v1/tracks/{track_id}/stream")
    assert "x-sonara-transcoded" not in direct.headers and direct.headers["content-type"] == "audio/flac"
    info = lib.get(f"/api/v1/tracks/{track_id}/stream-info", params={"quality": "standard"}).json()
    assert info == {"url": f"/api/v1/tracks/{track_id}/stream?quality=standard", "transcoded": True,
                    "quality": "standard", "codec": "opus", "bitrate_kbps": 160, "lossless": False,
                    "sample_rate_hz": 48000, "reason": "standard quality",
                    "media_key": r.headers["x-sonara-media-key"],
                    # Phase 36: the asset sent, no bit depth for a lossy delivery, not a fallback, the default mode
                    "audio_file_id": str(tracks(db)["Lossless"].primary_audio_file_id), "bit_depth": None,
                    "verified_lossless": False, "fallback": False, "mode": "custom"}  # fmt: skip
    assert r.headers["etag"] == f'"{info["media_key"]}"' and info["media_key"].split(".")[2].startswith(
        "opus-160-"
    )
    files, size = transcode.cache_usage()
    assert files == 1 and size > 0
    assert transcode.trim(0) == 1 and transcode.cache_usage() == (0, 0)


def test_what_is_counted(
    lib: ApiClient, db: Session, fake_ffmpeg: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 43: transcodes by outcome. One play asks for its file many times and is one transcode."""
    from sonara.core.redis import get_redis
    from sonara.services import metrics

    today = utcnow().date()

    def outcomes() -> dict[str, int]:
        rows = metrics.days(db, "transcode", today, today, group_by=("codec", "outcome", "kind"))
        assert {(r["codec"], r["kind"]) for r in rows} <= {("opus", "cache")}
        return {r["outcome"]: r["count"] for r in rows}

    url = f"/api/v1/tracks/{tracks(db)['Lossless'].id}/stream"
    for start in (0, 100, 200, 300):
        r = lib.client.get(url, params={"quality": "standard"},
                           headers={"Range": f"bytes={start}-{start + 99}"})  # fmt: skip
        assert r.status_code == 206
    assert outcomes() == {"made": 1}
    for key in get_redis().keys("metrics:seen:*"):  # ten minutes later, another play
        get_redis().delete(key)
    for _ in range(3):
        assert lib.get(url, params={"quality": "standard"}).status_code == 200
    assert outcomes() == {"made": 1, "hit": 1}

    def broken(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(args, 1, b"", b"no such codec")

    def slow(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(args, 1)

    for run in (broken, slow):
        monkeypatch.setattr(transcode.subprocess, "run", run)
        original = lib.get(url, params={"quality": "high"})  # the browser plays FLAC: the original instead
        assert original.status_code == 200 and "x-sonara-transcoded" not in original.headers
    assert outcomes() == {"made": 1, "hit": 1, "failed": 1, "timeout": 1}
    requests = metrics.days(db, "range_request", today, today, group_by=("delivery", "kind"))
    assert [(r["delivery"], r["kind"], r["count"]) for r in requests] == [
        ("local", "full", 2), ("transcoded", "full", 3), ("transcoded", "range", 4)]  # fmt: skip


def test_without_ffmpeg(lib: ApiClient, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: None)
    track_id = tracks(db)["Lossless"].id
    fallback = lib.get(f"/api/v1/tracks/{track_id}/stream", params={"quality": "standard"})
    assert fallback.status_code == 200 and fallback.headers["x-sonara-transcode-unavailable"] == "true"
    refused = lib.get(f"/api/v1/tracks/{track_id}/stream", params={"formats": "mp3"})
    assert refused.status_code == 503


def test_loudness_data(lib: ApiClient, db: Session) -> None:
    by = tracks(db)
    db.add(AudioFeatures(audio_file_id=by["Lossy"].primary_audio_file_id, analyzer_version=ANALYZER_VERSION,
                         status="ok", file_size=1, file_mtime=utcnow(), loudness_lufs=-9.5))  # fmt: skip
    db.commit()
    items = {t["title"]: t for t in lib.get("/api/v1/tracks").json()["items"]}
    assert items["Lossless"]["loudness"] == {"track_gain_db": -6.5, "album_gain_db": -7.25, "peak": 0.98,
                                             "lufs": None, "source": "replaygain"}  # fmt: skip
    assert items["Lossy"]["loudness"] == {"track_gain_db": -8.5, "album_gain_db": None, "peak": None,
                                          "lufs": -9.5, "source": "analysis"}  # fmt: skip


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed")
def test_real_transcode(lib: ApiClient, db: Session) -> None:
    track_id = tracks(db)["Lossless"].id
    r = lib.get(f"/api/v1/tracks/{track_id}/stream", params={"quality": "data_saver"})
    assert r.status_code == 200 and r.content[:4] == b"OggS"
