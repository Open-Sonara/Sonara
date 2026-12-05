"""Sonara Quality (Phase 36), QS with a database: the playback fallback to another asset (and when it isn't allowed),
storage outages on the playback side, never a retired asset or a backup-only copy, truthful stream info, playback
modes per network, the delivered quality of listening events, variants regenerated on promotion with a grace period
(and superseded by a rollback), replication never copying outdated variants, the ``audio_backups`` routing type and
the ``playback_allowed`` flag, quality traffic under Phase 34's budgets, Storage Optimization and a recording's
storage view."""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core import network
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioAnalysisResult,
    AudioFile,
    AudioIntegrityCheck,
    AudioVariant,
    LibraryRoot,
    LibraryScan,
    ListeningEvent,
    MediaAssetLocation,
    QualityHistory,
    QualityJob,
    StorageIntegrityCheck,
    Track,
)
from sonara.services.library import media_key, scanner, transcode
from sonara.services.quality import jobs, optimize
from sonara.services.quality import variants as quality_variants
from sonara.services.storage import media, variants
from sonara.services.storage.jobs import replication, selection
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.test_storage_streaming import (
    audio_of,
    make_user,
    open_circuit,
    remote_root,
    replica,
    s3_provider,
    set_location,
    to_cloud,
)
from tests.storage_helpers import s3_client, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1"
VARIANT_BYTES = b"OggS" + b"Q" * 4096
EVERYTHING = "flac,opus,aac,mp3"


# --- fixtures and helpers -------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_leftovers() -> Iterator[None]:
    yield
    transcode.clear()
    shutil.rmtree(variants.variants_dir(), ignore_errors=True)


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def library(admin: ApiClient, music_dir: Path, db: Session) -> dict[str, str]:
    """An MP3 and a 24-bit/96 kHz FLAC in a local library, scanned: ``{title: track id}``."""
    make_mp3(music_dir / "a.mp3", title="Alpha", artist="One", album="First", seconds=3)
    make_flac(music_dir / "c.flac", tags={"title": "Charlie", "artist": "Three"})
    r = admin.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return {t.title: str(t.id) for t in db.scalars(select(Track))}


@pytest.fixture
def fake_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """FFmpeg "runs": the output file gets VARIANT_BYTES."""
    import subprocess

    calls: list[list[str]] = []

    def run(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        Path(args[-1]).write_bytes(VARIANT_BYTES)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(transcode, "ffmpeg_version", lambda: "ffmpeg version test")
    monkeypatch.setattr(transcode.subprocess, "run", run)
    return calls


def alternate(db: Session, music_dir: Path, track_id: str, name: str = "charlie-alt.mp3", *,
              lossless: bool = False) -> AudioFile:  # fmt: skip
    """Another asset of the track (the way QL attaches one: same track, its own file), not preferred."""
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None
    root = db.scalar(select(LibraryRoot).where(LibraryRoot.path == str(music_dir)))  # the local library
    assert root is not None
    path = music_dir / name
    if lossless:
        make_flac(path, tags={"title": "Charlie", "artist": "Three"}, sample_rate=44100, bits=16)
    else:
        make_mp3(path, title="Charlie", artist="Three", seconds=3)
    stat = path.stat()
    audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path=name,
                      size_bytes=stat.st_size, mtime=datetime.fromtimestamp(int(stat.st_mtime), UTC),
                      codec="flac" if lossless else "mp3", container="flac" if lossless else "mp3",
                      bitrate_kbps=None if lossless else 320, sample_rate_hz=44100, bit_depth=16 if lossless else None,
                      duration_ms=3000, lossless=lossless, status="present")  # fmt: skip
    db.add(audio)
    db.commit()
    return audio


def file_of(audio: AudioFile) -> Path:
    return Path(audio.library_root.path) / audio.relative_path


def set_mode(admin: ApiClient, mode: str, **playback: Any) -> None:
    r = admin.put(
        f"{API}/me/preferences", json={"preferences": {"playback": {"quality_mode": mode, **playback}}}
    )
    assert r.status_code == 200, r.text


def quality_settings(admin: ApiClient, **changes: Any) -> None:
    current = admin.get(f"{API}/settings/quality").json()
    r = admin.put(f"{API}/settings/quality", json={**current, **changes})
    assert r.status_code == 200, r.text


def enable_variants(admin: ApiClient, **changes: Any) -> None:
    current = admin.get(f"{API}/settings/storage_streaming").json()
    r = admin.put(f"{API}/settings/storage_streaming", json={**current, "variants_enabled": True, **changes})
    assert r.status_code == 200, r.text
    variants.invalidate()


def as_client(monkeypatch: pytest.MonkeyPatch, ip: str) -> None:
    monkeypatch.setattr(network, "client_ip", lambda conn: ip)


def make_variant(db: Session, audio: AudioFile, profile: str = "remote_opus_128") -> AudioVariant:
    assert variants.request(db, [audio.id], profile, origin="request") == 1
    db.commit()
    variants.run()
    db.expire_all()
    variant = db.scalar(select(AudioVariant).where(AudioVariant.audio_file_id == audio.id,
                                                   AudioVariant.profile_key == profile))  # fmt: skip
    assert variant is not None and variant.state == "present"
    return variant


# --- playback fallback ----------------------------------------------------------------------------------------------


def test_an_unreachable_preferred_asset_falls_back_to_another_one(
    admin: ApiClient, library: dict[str, str], music_dir: Path, db: Session
) -> None:
    track_id = library["Charlie"]
    preferred = audio_of(db, track_id)
    alt = alternate(db, music_dir, track_id)
    url, info_url = f"{API}/tracks/{track_id}/stream", f"{API}/tracks/{track_id}/stream-info"
    info = admin.get(info_url, params={"formats": EVERYTHING}).json()
    assert (info["audio_file_id"], info["fallback"], info["codec"]) == (str(preferred.id), False, "flac")
    assert "fallback_reason" not in info

    original = file_of(preferred)
    away = original.rename(original.with_name("away.flac"))  # an unmounted drive looks exactly like this
    try:
        r = admin.get(url, params={"formats": EVERYTHING})
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "audio/mpeg" and r.content == file_of(alt).read_bytes()
        info = admin.get(info_url, params={"formats": EVERYTHING}).json()
        assert (info["audio_file_id"], info["fallback"], info["fallback_reason"]) == (
            str(alt.id), True, "preferred_unreachable")  # fmt: skip
        assert (info["codec"], info["lossless"], info["bit_depth"]) == ("mp3", False, None)
        assert info["media_key"] == r.headers["x-sonara-media-key"] == media_key.media_key(alt)
        db.expire_all()
        assert db.get(AudioFile, preferred.id).status == "present"  # type: ignore[union-attr]  # never missing
        assert db.scalar(select(func.count()).select_from(AudioIntegrityCheck)) == 0  # never corrupt

        # "Original only" never plays another asset: the usual error for a file that's gone
        set_mode(admin, "original")
        assert admin.get(url).status_code == 404
        assert admin.get(info_url).status_code == 404
        # the listener's own switch, then the server's setting
        set_mode(admin, "custom", alternate_assets=False)
        assert admin.get(url).status_code == 404
        set_mode(admin, "custom", alternate_assets=True)
        assert admin.get(url).status_code == 200
        quality_settings(admin, alternate_asset_fallback=False)
        assert admin.get(url).status_code == 404
        quality_settings(admin, alternate_asset_fallback=True)
        # a retired asset is never a fallback
        alt_row = db.get(AudioFile, alt.id)
        assert alt_row is not None
        alt_row.status = "retired"
        db.commit()
        assert admin.get(url).status_code == 404
    finally:
        away.rename(original)
    assert admin.get(url, params={"formats": EVERYTHING}).headers["content-type"] == "audio/flac"


def test_a_storage_outage_falls_back_without_marking_anything(
    admin: ApiClient, library: dict[str, str], music_dir: Path, db: Session, moto_s3: str
) -> None:
    cloud = s3_location(admin, moto_s3, prefix="lib", provider=s3_provider(admin, moto_s3))
    cloud["root"] = remote_root(db, cloud["location"]["id"])
    cloud["client"] = s3_client(moto_s3)
    track_id = library["Charlie"]
    data = to_cloud(db, cloud, track_id)
    preferred = audio_of(db, track_id)
    alt = alternate(db, music_dir, track_id)
    url, info_url = f"{API}/tracks/{track_id}/stream", f"{API}/tracks/{track_id}/stream-info"
    r = admin.get(url, params={"proxy": "true", "formats": EVERYTHING})
    assert r.status_code == 200 and r.content == data

    open_circuit(cloud["location"]["id"])  # the location is down: Storage's circuit is open
    r = admin.get(url, params={"formats": EVERYTHING})
    assert r.status_code == 200 and r.content == file_of(alt).read_bytes()
    info = admin.get(info_url, params={"formats": EVERYTHING}).json()
    assert (info["audio_file_id"], info["fallback_reason"]) == (str(alt.id), "preferred_unreachable")
    db.expire_all()
    assert db.get(AudioFile, preferred.id).status == "present"  # type: ignore[union-attr]
    assert db.scalar(select(func.count()).select_from(AudioIntegrityCheck)) == 0
    assert db.scalar(select(func.count()).select_from(StorageIntegrityCheck)) == 0
    # without the fallback the outage answers as before (503 media_unavailable)
    set_mode(admin, "original")
    down = admin.get(url)
    assert down.status_code == 503 and down.json()["error"]["code"] == "media_unavailable"


def test_retired_assets_and_backup_only_copies_never_play(
    app: Any, admin: ApiClient, library: dict[str, str], music_dir: Path, db: Session, moto_s3: str
) -> None:
    track_id = library["Charlie"]
    preferred = audio_of(db, track_id)
    data = file_of(preferred).read_bytes()
    retired = alternate(db, music_dir, track_id, "charlie-old.mp3")
    retired.status = "retired"
    db.commit()
    backup = replica(admin, moto_s3, db, preferred, data, role="backup")
    location_id = backup["location"]["id"]
    set_location(admin, location_id, playback_allowed=False)  # a backup-only location
    assert admin.get(f"{API}/storage/locations/{location_id}").json()["playback_allowed"] is False
    db.expire_all()
    preferred = audio_of(db, track_id)
    assert [c.role for c in media.copies(db, preferred, purpose="stream")] == ["primary"]
    assert "backup" in [
        c.role for c in media.copies(db, preferred, purpose="read")
    ]  # other readers still see it

    url = f"{API}/tracks/{track_id}/stream"
    original = file_of(preferred)
    away = original.rename(original.with_name("away.flac"))
    try:
        assert admin.get(url).status_code == 404  # neither the backup copy nor the retired asset plays
        # a Quality manager may stream them on purpose (QX's comparison)
        backup_stream = admin.get(f"{API}/audio-files/{preferred.id}/stream", params={"proxy": "true"})
        assert backup_stream.status_code == 200 and backup_stream.content == data
        assert admin.get(f"{API}/audio-files/{retired.id}/stream").status_code == 200
        assert admin.client.head(f"{API}/audio-files/{retired.id}/stream").status_code == 200
        # a listener can't
        listener = make_user(app, admin, db, "listener", roles=("user",))
        assert listener.get(f"{API}/audio-files/{retired.id}/stream").status_code == 404
        assert listener.get(f"{API}/audio-files/{preferred.id}/stream").status_code == 404
    finally:
        away.rename(original)
    # a protected copy on a playback location never plays by itself either
    set_location(admin, location_id, playback_allowed=True)
    row = db.get(MediaAssetLocation, backup["copy_id"])
    assert row is not None
    row.protected = True
    db.commit()
    db.expire_all()
    assert [c.role for c in media.copies(db, audio_of(db, track_id), purpose="stream")] == ["primary"]
    # an asset of another track is never streamed through this route
    other = audio_of(db, library["Alpha"])
    assert admin.get(f"{API}/audio-files/{other.id}/stream").status_code == 200
    assert admin.get(f"{API}/audio-files/{uuid.uuid4()}/stream").status_code == 404


# --- stream info and modes ------------------------------------------------------------------------------------------


def test_stream_info_is_truthful_for_lossless_lossy_and_transcoded_deliveries(
    admin: ApiClient, library: dict[str, str], db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    flac, mp3 = audio_of(db, library["Charlie"]), audio_of(db, library["Alpha"])
    lossless = admin.get(
        f"{API}/tracks/{library['Charlie']}/stream-info", params={"formats": EVERYTHING}
    ).json()
    assert (lossless["codec"], lossless["lossless"], lossless["transcoded"]) == ("flac", True, False)
    assert (lossless["bit_depth"], lossless["sample_rate_hz"]) == (
        flac.bit_depth,
        96000,
    ) and flac.bit_depth == 24
    assert lossless["verified_lossless"] is False and "authenticity" not in lossless  # not analysed yet
    lossy = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert (lossy["codec"], lossy["lossless"], lossy["bit_depth"]) == ("mp3", False, None)
    assert lossy["audio_file_id"] == str(mp3.id)
    transcoded = admin.get(
        f"{API}/tracks/{library['Charlie']}/stream-info", params={"quality": "standard"}
    ).json()
    assert (transcoded["codec"], transcoded["lossless"], transcoded["bit_depth"], transcoded["transcoded"]) == (
        "opus", False, None, True)  # fmt: skip
    assert transcoded["sample_rate_hz"] == 48000 and transcoded["audio_file_id"] == str(flac.id)
    # analysed: suspected of lossy origin (the player then never says "Hi-Res lossless")
    db.add(AudioAnalysisResult(audio_file_id=flac.id, algorithm_version=1, content_version=flac.media_version,
                               authenticity="likely_lossy_origin"))  # fmt: skip
    db.commit()
    suspect = admin.get(
        f"{API}/tracks/{library['Charlie']}/stream-info", params={"formats": EVERYTHING}
    ).json()
    assert (suspect["authenticity"], suspect["verified_lossless"], suspect["lossless"]) == (
        "likely_lossy_origin", False, True)  # fmt: skip


def test_playback_modes_apply_per_network_and_metered_hint(
    admin: ApiClient, library: dict[str, str], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{API}/tracks/{library['Charlie']}/stream-info"

    def quality(ip: str, **params: Any) -> tuple[str, str, bool]:
        as_client(monkeypatch, ip)
        info = admin.get(url, params={"formats": EVERYTHING, **params}).json()
        return info["mode"], info["quality"], info["transcoded"]

    local, remote = "192.168.1.20", "203.0.113.9"
    assert quality(local) == ("custom", "original", False)  # nothing chosen: exactly as before
    set_mode(admin, "balanced")
    assert quality(local) == ("balanced", "high", True) and quality(remote) == ("balanced", "standard", True)
    set_mode(admin, "automatic")
    assert quality(local) == ("automatic", "original", False) and quality(remote)[1] == "standard"
    assert quality(local, metered="true")[1] == "data_saver"
    as_client(monkeypatch, local)
    assert "metered=true" in admin.get(url, params={"metered": "true"}).json()["url"]
    set_mode(admin, "data_saver")
    assert quality(local)[1] == quality(remote)[1] == "data_saver"
    assert quality(local, quality="high")[1] == "high"  # a quality asked for still wins
    set_mode(admin, "highest_compatible")
    assert quality(remote) == ("highest_compatible", "original", False)
    set_mode(admin, "original")
    assert quality(remote) == ("original", "lossless", False)  # the original itself: it's lossless already
    bad = admin.put(f"{API}/me/preferences", json={"preferences": {"playback": {"quality_mode": "hls"}}})
    assert bad.status_code == 422
    # an older player saving its preferences keeps the mode
    kept = admin.put(f"{API}/me/preferences", json={"preferences": {"playback": {"crossfade_s": 2}}})
    assert kept.status_code == 200 and kept.json()["preferences"]["playback"]["quality_mode"] == "original"


def test_listening_events_record_what_was_delivered(
    admin: ApiClient, library: dict[str, str], db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    track_id = library["Charlie"]
    flac = audio_of(db, track_id)

    def report(event_id: str) -> dict[str, Any] | None:
        r = admin.post(f"{API}/playback/events", json={"client_event_id": event_id, "track_id": track_id,
                                                       "started_at": utcnow().isoformat(), "played_ms": 1000})  # fmt: skip
        assert r.status_code == 200, r.text
        db.expire_all()
        event = db.scalar(select(ListeningEvent).where(ListeningEvent.client_event_id == event_id))
        assert event is not None
        return event.delivered

    assert admin.get(f"{API}/tracks/{track_id}/stream", params={"quality": "standard"}).status_code == 200
    transcoded = report("e1")
    assert transcoded is not None and transcoded.pop("network") in ("local", "remote", None)
    assert transcoded == {"audio_file_id": str(flac.id), "codec": "opus", "lossless": False, "bit_depth": None,
                          "sample_rate_hz": 48000, "transcoded": True, "quality": "standard", "fallback": False}  # fmt: skip
    assert admin.get(f"{API}/tracks/{track_id}/stream", params={"formats": EVERYTHING}).status_code == 200
    original = report("e2")
    assert original is not None
    assert (original["codec"], original["lossless"], original["bit_depth"], original["sample_rate_hz"],
            original["quality"], original["transcoded"]) == ("flac", True, 24, 96000, "original", False)  # fmt: skip
    # a library sync and an asset streamed on purpose aren't listening: they change nothing
    assert (
        admin.get(
            f"{API}/tracks/{track_id}/stream", params={"purpose": "sync", "quality": "standard"}
        ).status_code
        == 200
    )
    assert admin.get(f"{API}/audio-files/{flac.id}/stream", params={"quality": "standard"}).status_code == 200
    assert report("e3") == {**original}


# --- variants around a promotion ------------------------------------------------------------------------------------


def test_variants_are_regenerated_on_promotion_with_a_grace_period(
    admin: ApiClient, library: dict[str, str], music_dir: Path, db: Session, fake_ffmpeg: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services import hooks

    emitted: list[tuple[str, dict[str, Any]]] = []
    real_emit = hooks.emit

    def emit(db: Session, event_type: str, payload: dict[str, Any], **kw: Any) -> int:
        emitted.append((event_type, payload))
        return real_emit(db, event_type, payload, **kw)

    monkeypatch.setattr(hooks, "emit", emit)
    enable_variants(admin)
    track_id = library["Charlie"]
    old = audio_of(db, track_id)
    old_variant = make_variant(db, old)
    old_variant_id = old_variant.id
    old_file = variants.variants_dir() / str(old_variant.local_path)
    new = alternate(db, music_dir, track_id, "charlie-new.flac", lossless=True)
    # QL promotes the new asset, retires the old one and calls the hook in its "refreshing" step
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None
    old_row = db.get(AudioFile, old.id)
    assert old_row is not None
    track.primary_audio_file_id, old_row.status = new.id, "retired"
    db.commit()
    quality_variants.on_promotion(db, old.id, new.id)
    db.commit()
    job = jobs.active(db, quality_variants.job_key(new.id))
    assert job is not None and job.kind == "variant_refresh"
    assert job.params == {
        "old_audio_file_id": str(old.id),
        "new_audio_file_id": str(new.id),
        "serve_previous": True,
    }
    assert jobs.run(job.id) == "waiting"
    db.expire_all()
    pending = db.scalar(select(AudioVariant).where(AudioVariant.audio_file_id == new.id))
    assert pending is not None and (pending.state, pending.origin) == ("pending", "upgrade")

    # Until it's made, the previous asset's variant is still sent instead of an on-demand transcode
    calls = len(fake_ffmpeg)
    url = f"{API}/tracks/{track_id}/stream"
    r = admin.get(url, params={"quality": "standard"})
    assert r.status_code == 200 and r.content == VARIANT_BYTES and len(fake_ffmpeg) == calls
    assert r.headers["x-sonara-variant"] == "remote_opus_128"
    assert r.headers["x-sonara-media-key"] == media_key.media_key(old, old_variant.encoding_key)
    info = admin.get(f"{API}/tracks/{track_id}/stream-info", params={"quality": "standard"}).json()
    assert (info["audio_file_id"], info["fallback_reason"], info["variant"]) == (
        str(old.id), "previous_variant", "remote_opus_128")  # fmt: skip

    # Storage's own task makes it (storage.variant_generated), then the refresh keeps the old one a while
    assert variants.run()["made"] == 1
    assert ("storage.variant_generated", {"track_id": track_id, "audio_file_id": str(new.id),
                                          "profile": "remote_opus_128", "location_id": None}) in emitted  # fmt: skip
    db.expire_all()
    job = db.get(QualityJob, job.id)
    assert job is not None and jobs.wake(db, job)
    db.commit()
    before = utcnow()
    assert jobs.run(job.id) == "waiting"
    db.expire_all()
    job = db.get(QualityJob, job.id)
    assert job is not None and job.result["phase"] == "grace" and job.result["made"] == ["remote_opus_128"]
    assert datetime.fromisoformat(job.result["grace_until"]) >= before + quality_variants.GRACE_MIN
    entry = db.scalar(select(QualityHistory).where(QualityHistory.action == "variant_regenerated"))
    assert (
        entry is not None
        and entry.audio_file_id == new.id
        and entry.details["profiles"] == ["remote_opus_128"]
    )
    assert db.get(AudioVariant, old_variant_id) is not None and old_file.is_file()  # streams in progress
    info = admin.get(f"{API}/tracks/{track_id}/stream-info", params={"quality": "standard"}).json()
    assert (info["audio_file_id"], info["fallback"]) == (str(new.id), False)

    # After the grace period the old variant goes, with its file; never an original
    job.result = {**job.result, "grace_until": (utcnow() - timedelta(minutes=1)).isoformat()}
    assert jobs.wake(db, job)
    db.commit()
    assert jobs.run(job.id) == "completed"
    db.expire_all()
    assert db.get(AudioVariant, old_variant_id) is None and not old_file.exists()
    assert db.scalar(select(AudioVariant).where(AudioVariant.audio_file_id == new.id)) is not None
    assert file_of(old).is_file() and file_of(new).is_file()


def test_a_rollback_supersedes_a_refresh_and_nothing_is_regenerated_twice(
    admin: ApiClient, library: dict[str, str], music_dir: Path, db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    enable_variants(admin)
    track_id = library["Charlie"]
    old = audio_of(db, track_id)
    old_variant = make_variant(db, old)
    new = alternate(db, music_dir, track_id, "charlie-new.flac", lossless=True)
    old_variant_id = old_variant.id
    quality_variants.on_promotion(db, old.id, new.id)
    db.commit()
    first = jobs.active(db, quality_variants.job_key(new.id))
    assert first is not None and jobs.run(first.id) == "waiting"  # the new asset's variant is queued
    # rolled back before the refresh finished: the old asset is preferred again
    quality_variants.on_promotion(db, new.id, old.id)
    db.commit()
    db.expire_all()
    assert db.get(QualityJob, first.id).state == "cancelled"  # type: ignore[union-attr]
    second = jobs.active(db, quality_variants.job_key(old.id))
    assert second is not None and second.params["old_audio_file_id"] == str(new.id)
    calls = len(fake_ffmpeg)
    assert jobs.run(second.id) == "waiting"
    db.expire_all()
    # the old asset's variant is current: not made again, straight to the grace period of the new one's
    second = db.get(QualityJob, second.id)
    assert (
        second is not None
        and second.result["phase"] == "grace"
        and second.result["made"] == ["remote_opus_128"]
    )
    assert db.get(AudioVariant, old_variant_id).state == "present" and len(fake_ffmpeg) == calls  # type: ignore[union-attr]
    # a promotion without any variant work (variants off, none to retire) starts no job
    third = alternate(db, music_dir, track_id, "charlie-third.mp3")
    quality_variants.on_promotion(db, None, third.id)
    db.commit()
    assert jobs.active(db, quality_variants.job_key(third.id)) is None


def test_replication_never_copies_outdated_variants(
    admin: ApiClient, library: dict[str, str], db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    enable_variants(admin)
    flac = audio_of(db, library["Charlie"])
    variant = make_variant(db, flac)
    location = media.root_location(db, flac.library_root)
    db.add(MediaAssetLocation(asset_type="variant", asset_id=variant.id, location_id=location.id,
                              object_key="sonara-variants/x.opus", size_bytes=len(VARIANT_BYTES), role="secondary",
                              state="present"))  # fmt: skip
    db.commit()
    chosen = {"variants": True}
    assert selection.variant_ids(db, chosen, [flac.id]) == [variant.id]
    assert replication._variant_current(db, variant.id)
    # the source changed: the variant is outdated and never selected or copied
    db.execute(
        text("UPDATE audio_files SET content_hash = :h WHERE id = :id"), {"h": bytes(32), "id": flac.id}
    )
    db.commit()
    db.expire_all()
    assert selection.variant_ids(db, chosen, [flac.id]) == []
    assert not replication._variant_current(db, variant.id)
    # nor a variant of a retired asset, which the sweep never queues again either
    db.execute(text("UPDATE audio_files SET status = 'retired' WHERE id = :id"), {"id": flac.id})
    db.commit()
    db.expire_all()
    assert selection.variant_ids(db, chosen, [flac.id]) == []
    swept = variants.sweep(db)
    db.commit()
    assert swept["outdated"] == 1 and swept["requeued"] == 0
    assert db.get(AudioVariant, variant.id).state == "outdated"  # type: ignore[union-attr]


# --- routing, the location flag and budgets ---------------------------------------------------------------------


def test_audio_backups_routing_and_the_playback_flag(
    admin: ApiClient, library: dict[str, str], db: Session, moto_s3: str
) -> None:
    made = s3_location(admin, moto_s3)
    location = made["location"]
    assert location["playback_allowed"] is True
    set_location(admin, location["id"], playback_allowed=False, media_types=["audio_backups"])
    shown = admin.get(f"{API}/storage/locations/{location['id']}").json()
    assert shown["playback_allowed"] is False and shown["media_types"] == ["audio_backups"]
    rule = admin.post(f"{API}/storage/rules", json={"name": "Backups of replaced audio", "action": "place",
                                                    "content_type": "audio_backups", "location_id": location["id"]})  # fmt: skip
    assert rule.status_code == 201, rule.text
    assert rule.json()["content_type"] == "audio_backups"
    # a library location is what plays: it can't be backup-only, and backups never go there
    home = media.root_location(db, audio_of(db, library["Alpha"]).library_root)
    refused = admin.patch(f"{API}/storage/locations/{home.id}", json={"playback_allowed": False})
    assert refused.status_code == 422
    into_library = admin.post(f"{API}/storage/rules", json={"name": "No", "action": "place",
                                                            "content_type": "audio_backups", "location_id": str(home.id)})  # fmt: skip
    assert into_library.status_code == 422
    # backups are placed, never replicated or migrated by rules
    replicate = admin.post(f"{API}/storage/rules", json={"name": "No", "action": "replicate", "schedule": "daily",
                                                         "content_type": "audio_backups", "location_id": location["id"]})  # fmt: skip
    assert replicate.status_code == 422


def test_quality_streams_and_variant_work_stay_within_budgets(
    admin: ApiClient, library: dict[str, str], music_dir: Path, db: Session, fake_ffmpeg: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.storage import enforce

    seen: list[tuple[uuid.UUID, uuid.UUID]] = []
    real = enforce.guard_for

    def spy(db: Session, request: Any, **kw: Any) -> Any:
        seen.append((kw["asset"].id, kw["track_id"]))
        return real(db, request, **kw)

    monkeypatch.setattr(enforce, "guard_for", spy)
    track_id = library["Charlie"]
    alt = alternate(db, music_dir, track_id)
    assert admin.get(f"{API}/audio-files/{alt.id}/stream").status_code == 200
    assert seen[-1] == (alt.id, uuid.UUID(track_id))  # the stream authorization step for the asset sent
    # variants for a promoted asset are made by Storage's own task, within its daily limit
    enable_variants(admin, variant_daily_limit=1)
    flac = audio_of(db, track_id)
    for profile in ("remote_opus_128", "data_saver_opus_64"):
        variants.request(db, [flac.id], profile, origin="upgrade")
    db.commit()
    assert variants.run()["made"] == 1


# --- optimization and the storage view --------------------------------------------------------------------------


def test_storage_optimization_report_preview_and_confirm(
    app: Any, admin: ApiClient, library: dict[str, str], db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    enable_variants(admin)
    flac = audio_of(db, library["Charlie"])
    kept_id = make_variant(db, flac).id
    other_id = make_variant(db, flac, "data_saver_opus_64").id
    report = admin.get(f"{API}/quality/optimization").json()
    assert report["estimated"] is True and report["notice"].startswith("Estimates")
    items = {i["kind"]: i for i in report["items"]}
    assert list(items) == list(optimize.KINDS)
    assert items["obsolete_variants"]["count"] == 0 and items["obsolete_variants"]["action"] is None
    assert items["redundant_copies"]["available"] is False and items["archival"]["available"] is False
    assert items["suspected_lossy_sources"]["savings_bytes"] is None
    assert items["temporary_files"]["savings_bytes"] is None and items["temporary_files"]["action"] is None
    assert items["duplicate_encodings"]["action"] == {
        "type": "link",
        "action": None,
        "href": "/library/duplicates",
    }

    # the second profile is switched off: its variant is obsolete
    settings = admin.get(f"{API}/settings/storage_streaming").json()
    for p in settings["variant_profiles"]:
        if p["key"] == "data_saver_opus_64":
            p["enabled"] = False
    assert admin.put(f"{API}/settings/storage_streaming", json=settings).status_code == 200
    variants.invalidate()
    obsolete = admin.get(f"{API}/quality/optimization", params={"kinds": "obsolete_variants"}).json()
    assert [i["kind"] for i in obsolete["items"]] == ["obsolete_variants"]
    item = obsolete["items"][0]
    assert (item["count"], item["bytes"], item["savings_bytes"]) == (
        1,
        len(VARIANT_BYTES),
        len(VARIANT_BYTES),
    )
    assert item["action"] == {"type": "preview", "action": "remove_obsolete_variants", "href": None}
    assert optimize.estimate(db) is not None

    # a listener sees the report, but can't act on it
    listener = make_user(app, admin, db, "listener", roles=("user",))
    assert listener.get(f"{API}/quality/optimization").status_code == 200
    assert listener.post(f"{API}/quality/optimization/preview",
                         json={"action": "remove_obsolete_variants"}).status_code == 403  # fmt: skip
    assert (
        admin.post(f"{API}/quality/optimization/preview", json={"action": "delete_originals"}).status_code
        == 422
    )

    # preview first: nothing changes until it's confirmed
    r = admin.post(f"{API}/quality/optimization/preview", json={"action": "remove_obsolete_variants"})
    assert r.status_code == 202, r.text
    preview_id = uuid.UUID(r.json()["job"]["id"])
    assert jobs.run(preview_id) == "ready"
    db.expire_all()
    preview = db.get(QualityJob, preview_id)
    assert (
        preview is not None
        and preview.result["variant_ids"] == [str(other_id)]
        and preview.result["estimated"]
    )
    assert db.get(AudioVariant, other_id) is not None
    confirmed = admin.post(f"{API}/quality/jobs/{preview_id}/confirm")
    assert confirmed.status_code == 202, confirmed.text
    run_id = uuid.UUID(confirmed.json()["job"]["id"])
    assert run_id != preview_id and jobs.run(run_id) == "completed"
    db.expire_all()
    run = db.get(QualityJob, run_id)
    assert run is not None and run.result["removed"] == 1 and run.result["freed_bytes"] == len(VARIANT_BYTES)
    assert db.get(AudioVariant, other_id) is None and db.get(AudioVariant, kept_id) is not None
    assert file_of(flac).read_bytes()[:4] == b"fLaC"  # the original is untouched


def test_a_recordings_storage_and_playback_view(
    app: Any, admin: ApiClient, library: dict[str, str], music_dir: Path, db: Session
) -> None:
    track_id = library["Charlie"]
    preferred = audio_of(db, track_id)
    alt = alternate(db, music_dir, track_id)
    retired = alternate(db, music_dir, track_id, "charlie-old.mp3")
    retired.status = "retired"
    db.commit()
    view = admin.get(f"{API}/tracks/{track_id}/quality/storage").json()
    by_id = {a["audio_file_id"]: a for a in view["assets"]}
    assert set(by_id) == {str(preferred.id), str(alt.id), str(retired.id)}
    first = by_id[str(preferred.id)]
    assert first["preferred"] is True and first["copies"][0]["role"] == "primary"
    assert (
        first["copies"][0]["kind"] == "library" and first["copies"][0]["location"]
    )  # storage.manage sees names
    assert by_id[str(retired.id)]["copies"] == []
    assert view["plays"] == {"local": str(preferred.id), "remote": str(preferred.id), "local_fallback": False,
                             "remote_fallback": False}  # fmt: skip
    assert (view["mode"], view["alternate_assets"], view["variants_enabled"]) == ("custom", True, False)
    listener = make_user(app, admin, db, "listener", roles=("user",))
    theirs = listener.get(f"{API}/tracks/{track_id}/quality/storage").json()
    assert {a["audio_file_id"] for a in theirs["assets"]} == {str(preferred.id), str(alt.id)}
    assert all(c["location"] is None for a in theirs["assets"] for c in a["copies"])
    # people who manage Quality (without storage.manage) see the locations too, as everywhere in Quality
    keeper = make_user(app, admin, db, "keeper", roles=("library_manager",))
    kept = keeper.get(f"{API}/tracks/{track_id}/quality/storage").json()
    assert any(c["location"] for a in kept["assets"] for c in a["copies"])
