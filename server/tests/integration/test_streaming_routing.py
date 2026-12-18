"""Phase 34 (spec §50.21.2 to 50.21.4): network-aware playback routing, quality preferences, media keys and stored streaming
variants."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sonara.core import network
from sonara.models import (
    AudioFile,
    AudioVariant,
    Device,
    LibraryScan,
    MediaAssetLocation,
    StorageLocation,
    Track,
    TransferUsageRecord,
    User,
)
from sonara.services.library import media_key, scanner, transcode
from sonara.services.storage import media, metering, variants
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.test_storage_streaming import audio_of, replica, set_location
from tests.storage_helpers import s3_client, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1"
VARIANT_BYTES = b"OggS" + b"V" * 2048


@pytest.fixture(autouse=True)
def _no_leftovers() -> Iterator[None]:
    """The transcode cache and the variant folder are shared by the whole session: leave nothing behind."""
    yield
    transcode.clear()
    shutil.rmtree(variants.variants_dir(), ignore_errors=True)


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def library(admin: ApiClient, music_dir: Path, db: Session) -> dict[str, str]:
    """An MP3 and a FLAC in a local library, scanned: ``{title: track id}``."""
    make_mp3(music_dir / "a.mp3", title="Alpha", artist="One", album="First", seconds=3)
    make_flac(music_dir / "c.flac", tags={"title": "Charlie", "artist": "Three"})
    r = admin.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return {t.title: str(t.id) for t in db.scalars(select(Track))}


def as_client(monkeypatch: pytest.MonkeyPatch, ip: str) -> None:
    """Requests now come from ``ip`` (what core.net.client_ip would resolve)."""
    monkeypatch.setattr(network, "client_ip", lambda conn: ip)


def owner(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def library_location(db: Session, audio: AudioFile) -> StorageLocation:
    return media.root_location(db, audio.library_root)


@pytest.fixture
def fake_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """FFmpeg "runs": the output file gets VARIANT_BYTES."""
    calls: list[list[str]] = []

    def run(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        Path(args[-1]).write_bytes(VARIANT_BYTES)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(transcode, "ffmpeg_version", lambda: "ffmpeg version test")
    monkeypatch.setattr(transcode.subprocess, "run", run)
    return calls


# --- network-aware routing ------------------------------------------------------------------------------------------


def test_routing_follows_each_locations_preference_for_local_and_remote_clients(
    admin: ApiClient, library: dict[str, str], moto_s3: str, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    audio = audio_of(db, library["Alpha"])
    data = (Path(audio.library_root.path) / audio.relative_path).read_bytes()
    cloud = replica(admin, moto_s3, db, audio, data)
    cloud_id = cloud["location"]["id"]
    home = library_location(db, audio)

    # Default: every location "allow", so the order is exactly as before, for any client
    plain = media.copies(db, audio, purpose="stream")
    assert [c.role for c in plain] == ["primary", "replica"]
    for net in ("local", "remote"):
        assert media.copies(db, audio, purpose="stream", network=net) == plain  # type: ignore[arg-type]
    url = f"{API}/tracks/{library['Alpha']}/stream"
    info_url = f"{API}/tracks/{library['Alpha']}/stream-info"
    as_client(monkeypatch, "203.0.113.5")
    info = admin.get(info_url).json()
    assert (info["delivery"], info["network"], info["location"]["id"]) == ("local", "remote", str(home.id))

    # The cloud copy is preferred for remote clients and avoided for local ones
    set_location(admin, cloud_id, route_remote="prefer", route_local="avoid")
    db.expire_all()
    audio = audio_of(db, library["Alpha"])
    assert [c.role for c in media.copies(db, audio, purpose="stream", network="remote")] == [
        "replica",
        "primary",
    ]
    assert [c.role for c in media.copies(db, audio, purpose="stream", network="local")] == [
        "primary",
        "replica",
    ]
    remote = admin.get(url)
    assert remote.status_code == 200 and remote.content == data
    info = admin.get(info_url).json()
    assert (info["delivery"], info["location"]["id"]) == ("proxied", cloud_id)
    as_client(monkeypatch, "192.168.1.20")
    info = admin.get(info_url).json()
    assert (info["delivery"], info["network"], info["location"]["id"]) == ("local", "local", str(home.id))

    # Served direct when the location streams direct (remote clients only; local ones keep the local file)
    set_location(admin, cloud_id, streaming_mode="direct")
    assert admin.client.get(url, follow_redirects=False).status_code == 200
    as_client(monkeypatch, "203.0.113.5")
    redirect = admin.client.get(url, follow_redirects=False)
    assert redirect.status_code == 307 and cloud["bucket"] in redirect.headers["location"]
    assert "etag" not in redirect.headers  # a redirect isn't the media

    # Today a copy marked preferred beats the local file for everyone; a local "prefer" puts the file first again for
    # local clients
    db.execute(text("UPDATE media_asset_locations SET preferred_for_streaming = true WHERE id = :id"),
               {"id": cloud["copy_id"]})  # fmt: skip
    set_location(admin, cloud_id, route_local="allow")
    db.commit()
    db.expire_all()
    audio = audio_of(db, library["Alpha"])
    assert [c.role for c in media.copies(db, audio, purpose="stream")] == ["replica", "primary"]
    assert [c.role for c in media.copies(db, audio, purpose="stream", network="local")] == [
        "replica",
        "primary",
    ]
    set_location(admin, str(home.id), route_local="prefer")
    db.expire_all()
    audio = audio_of(db, library["Alpha"])
    assert [c.role for c in media.copies(db, audio, purpose="stream", network="local")] == [
        "primary",
        "replica",
    ]
    out = admin.get(f"{API}/storage/locations/{home.id}").json()
    assert (out["route_local"], out["route_remote"]) == ("prefer", "allow")
    assert (
        admin.patch(f"{API}/storage/locations/{home.id}", json={"route_local": "always"}).status_code == 422
    )


def test_an_avoided_copy_still_plays_when_nothing_else_can(
    admin: ApiClient, library: dict[str, str], moto_s3: str, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    audio = audio_of(db, library["Alpha"])
    path = Path(audio.library_root.path) / audio.relative_path
    data = path.read_bytes()
    cloud = replica(admin, moto_s3, db, audio, data)
    set_location(admin, cloud["location"]["id"], route_remote="avoid", route_local="avoid")
    path.unlink()  # the local file is gone: the avoided copy is all there is
    as_client(monkeypatch, "203.0.113.5")
    r = admin.get(f"{API}/tracks/{library['Alpha']}/stream")
    assert r.status_code == 200 and r.content == data


def test_network_endpoint_and_local_networks_setting(
    admin: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    as_client(monkeypatch, "100.64.3.4")
    assert admin.get(f"{API}/storage/network").json()["network"] == "remote"
    settings = admin.get(f"{API}/settings/storage_streaming").json()
    assert settings["variants_enabled"] is False and "192.168.0.0/16" in settings["local_networks"]
    settings["local_networks"] = [*settings["local_networks"], "100.64.0.0/10"]
    assert admin.put(f"{API}/settings/storage_streaming", json=settings).status_code == 200
    network.invalidate()
    assert admin.get(f"{API}/storage/network").json()["network"] == "local"
    bad = admin.put(f"{API}/settings/storage_streaming", json={**settings, "local_networks": ["nonsense"]})
    assert bad.status_code == 422


# --- quality preferences --------------------------------------------------------------------------------------------


def test_lossless_only_custom_codec_and_no_bitrate_inflation(
    admin: ApiClient, library: dict[str, str], db: Session
) -> None:
    user = owner(db)
    flac = audio_of(db, library["Charlie"])
    mp3 = audio_of(db, library["Alpha"])
    assert mp3.bitrate_kbps and not mp3.lossless
    # Lossless only: a lossless file the client plays is sent as it is; one it can't is sent as FLAC
    assert transcode.plan(db, user, flac, quality="lossless").transcode is False
    flac.codec = "alac"
    as_flac = transcode.plan(db, user, flac, quality="lossless", accept={"flac", "opus", "mp3"})
    assert (as_flac.transcode, as_flac.codec, as_flac.lossless, as_flac.media_type) == (
        True,
        "flac",
        True,
        "audio/flac",
    )
    assert as_flac.encoding.startswith("flac-") and "lossless" in as_flac.reason
    # ... and a lossy file is never re-encoded to FLAC: it plays as it is, or (unplayable) lossy at its own bitrate
    assert transcode.plan(db, user, mp3, quality="lossless").transcode is False
    mp3.codec = "wma"
    lossy = transcode.plan(db, user, mp3, quality="lossless", accept={"flac", "opus"})
    assert lossy.codec == "opus" and lossy.lossless is False and lossy.bitrate_kbps == mp3.bitrate_kbps
    # Original quality of an unplayable lossy file: capped at its bitrate (it used to get the high bitrate, 256)
    capped = transcode.plan(db, user, mp3, quality="original", accept={"opus"})
    assert capped.transcode and capped.bitrate_kbps == mp3.bitrate_kbps < 256
    high = transcode.plan(db, user, mp3, quality="high", accept={"opus"})
    assert high.bitrate_kbps == mp3.bitrate_kbps
    db.rollback()
    # Custom quality with its own codec
    custom = transcode.plan(db, user, flac, quality="custom", bitrate=96, codec="aac")
    assert (custom.codec, custom.bitrate_kbps) == ("aac", 96)
    assert (
        transcode.plan(db, user, flac, quality="custom", bitrate=96, codec="aac", accept={"opus"}).codec
        == "opus"
    )


def test_local_and_remote_quality_preferences(
    admin: ApiClient, library: dict[str, str], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = owner(db)
    flac = audio_of(db, library["Charlie"])
    prefs = admin.get(f"{API}/me/preferences").json()
    assert prefs["remote_streaming_quality"] is None
    prefs.update(streaming_quality="lossless", remote_streaming_quality="custom", remote_custom_bitrate_kbps=96,
                 remote_custom_codec="mp3")  # fmt: skip
    r = admin.put(f"{API}/me/preferences", json=prefs)
    assert r.status_code == 200, r.text
    assert r.json()["streaming_quality"] == "lossless" and r.json()["remote_custom_codec"] == "mp3"
    db.expire_all()
    assert transcode.plan(db, user, flac, network="local").quality == "lossless"
    remote = transcode.plan(db, user, flac, network="remote")
    assert (remote.quality, remote.codec, remote.bitrate_kbps) == ("custom", "mp3", 96)
    # An older client sends the whole object without the new fields: what's stored stays
    old_client = {k: v for k, v in prefs.items() if not k.startswith("remote_") and k != "custom_codec"}
    assert admin.put(f"{API}/me/preferences", json=old_client).status_code == 200
    assert admin.get(f"{API}/me/preferences").json()["remote_streaming_quality"] == "custom"
    # A device's remote quality comes first on remote connections; its quality otherwise
    device = Device(user_id=user.id, name="Phone", quality_override="high")
    db.add(device)
    db.commit()
    r = admin.patch(f"{API}/devices/{device.id}", json={"remote_quality_override": "data_saver"})
    assert r.status_code == 200 and r.json()["remote_quality_override"] == "data_saver"
    db.expire_all()
    assert transcode.plan(db, user, flac, device_id=device.id, network="remote").bitrate_kbps == 64
    assert transcode.plan(db, user, flac, device_id=device.id, network="local").quality == "high"
    # The server's remote default applies when nobody chose a remote quality
    prefs = admin.get(f"{API}/me/preferences").json()
    prefs["remote_streaming_quality"] = None
    assert admin.put(f"{API}/me/preferences", json=prefs).status_code == 200
    audio_settings = admin.get(f"{API}/settings/audio").json()
    audio_settings["default_remote_streaming_quality"] = "standard"
    assert admin.put(f"{API}/settings/audio", json=audio_settings).status_code == 200
    db.expire_all()
    assert transcode.plan(db, user, flac, network="remote").quality == "standard"
    assert transcode.plan(db, user, flac, network="local").quality == "lossless"
    # Over HTTP: the request's network picks the preference
    as_client(monkeypatch, "203.0.113.7")
    info = admin.get(f"{API}/tracks/{library['Charlie']}/stream-info").json()
    assert (info["quality"], info["transcoded"]) == ("standard", True)
    as_client(monkeypatch, "10.0.0.7")
    assert admin.get(f"{API}/tracks/{library['Charlie']}/stream-info").json()["quality"] == "lossless"


def test_the_quality_constraint_takes_lossless(db: Session, admin: ApiClient) -> None:
    user = owner(db)
    db.execute(text("INSERT INTO user_preferences (user_id, streaming_quality, remote_streaming_quality) VALUES "
                    "(:u, 'lossless', 'lossless') ON CONFLICT (user_id) DO UPDATE SET streaming_quality = 'lossless'"),
               {"u": user.id})  # fmt: skip
    db.commit()
    with pytest.raises(IntegrityError, match="remote_streaming_quality"):
        db.execute(text("UPDATE user_preferences SET remote_streaming_quality = 'ultra' WHERE user_id = :u"),
                   {"u": user.id})  # fmt: skip
    db.rollback()


# --- media keys -------------------------------------------------------------------------------------------------


def test_media_key_etag_and_not_modified(admin: ApiClient, library: dict[str, str], db: Session) -> None:
    track_id = library["Charlie"]
    audio = audio_of(db, track_id)
    url = f"{API}/tracks/{track_id}/stream"
    full = admin.get(url)
    key = media_key.media_key(audio)
    assert (
        full.status_code == 200
        and full.headers["etag"] == f'"{key}"'
        and full.headers["x-sonara-media-key"] == key
    )
    assert admin.get(f"{API}/tracks/{track_id}").json()["media_key"] == key
    assert admin.get(f"{API}/tracks/{track_id}/stream-info").json()["media_key"] == key
    same = admin.client.get(url, headers={"If-None-Match": f'"other", "{key}"', "Range": "bytes=0-9"})
    assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == f'"{key}"'
    assert admin.client.head(url, headers={"If-None-Match": f'"{key}"'}).status_code == 304
    changed = admin.client.get(url, headers={"If-None-Match": '"something-else"', "Range": "bytes=0-9"})
    assert changed.status_code == 206 and len(changed.content) == 10
    ranged = admin.client.get(url, headers={"Range": "bytes=0-9", "If-Range": f'"{key}"'})
    assert ranged.status_code == 206
    # Another encoding is another key
    standard = admin.get(f"{API}/tracks/{track_id}/stream-info", params={"quality": "standard"}).json()
    assert standard["media_key"] != key and media_key.source_of(standard["media_key"]) == media_key.source_of(
        key
    )
    # A checksum computed later doesn't change the key (Phase 36: the content version is frozen), so integrity and
    # backup passes never make offline copies download again
    db.execute(
        text("UPDATE audio_files SET content_hash = :h WHERE id = :id"), {"h": bytes(32), "id": audio.id}
    )
    db.commit()
    assert admin.client.get(url, headers={"If-None-Match": f'"{key}"'}).status_code == 304
    # New content (the scanner or a rewrite sets a new content version when the bytes change), new key
    db.execute(
        text("UPDATE audio_files SET media_version = :v WHERE id = :id"), {"v": "0" * 16, "id": audio.id}
    )
    db.commit()
    assert admin.client.get(url, headers={"If-None-Match": f'"{key}"'}).status_code == 200


# --- stored variants --------------------------------------------------------------------------------------------


def enable_variants(admin: ApiClient, **changes: Any) -> dict[str, Any]:
    settings = admin.get(f"{API}/settings/storage_streaming").json()
    settings.update(variants_enabled=True, **changes)
    r = admin.put(f"{API}/settings/storage_streaming", json=settings)
    assert r.status_code == 200, r.text
    variants.invalidate()
    return dict(r.json())


def test_variants_are_generated_served_and_detected_when_outdated(
    admin: ApiClient, library: dict[str, str], db: Session, fake_ffmpeg: list[list[str]], dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    emitted: list[tuple[str, dict[str, Any]]] = []
    from sonara.services import hooks

    real_emit = hooks.emit

    def emit(db: Session, event_type: str, payload: dict[str, Any], **kw: Any) -> int:
        emitted.append((event_type, payload))
        return real_emit(db, event_type, payload, **kw)

    monkeypatch.setattr(hooks, "emit", emit)
    body = {"profile": "remote_opus_128", "track_ids": [library["Charlie"], library["Alpha"]]}
    off = admin.post(f"{API}/storage/variants/generate", json=body)
    assert off.status_code == 409  # off by default
    enable_variants(admin)
    queued = admin.post(f"{API}/storage/variants/generate", json=body)
    assert queued.status_code == 200
    mp3 = audio_of(db, library["Alpha"])
    lossy_skipped = mp3.bitrate_kbps is not None and mp3.bitrate_kbps <= 128 * 1.1
    assert queued.json()["queued"] == (1 if lossy_skipped else 2)  # never a variant that isn't smaller
    assert ("storage.variants", {}) in dispatched
    assert variants.run() == {"made": queued.json()["queued"], "failed": 0, "skipped": 0}
    db.expire_all()
    flac = audio_of(db, library["Charlie"])
    variant = db.scalar(select(AudioVariant).where(AudioVariant.audio_file_id == flac.id))
    assert (
        variant is not None
        and variant.state == "present"
        and variant.encoding_key.startswith("opus-128-48000-2-")
    )
    assert flac.content_hash is not None and variant.source_sha256 == flac.content_hash  # computed on the way
    stored = variants.variants_dir() / str(variant.local_path)
    assert stored.read_bytes() == VARIANT_BYTES and variant.size_bytes == len(VARIANT_BYTES)
    original = Path(flac.library_root.path) / flac.relative_path
    assert original.is_file() and original.read_bytes()[:4] == b"fLaC"  # untouched
    assert ("storage.variant_generated", {"track_id": library["Charlie"], "audio_file_id": str(flac.id),
                                          "profile": "remote_opus_128", "location_id": None}) in emitted  # fmt: skip
    assert variants.has_current(db, uuid.UUID(library["Charlie"]))

    # The "standard" quality is now served from the stored variant: no transcode runs
    calls = len(fake_ffmpeg)
    url = f"{API}/tracks/{library['Charlie']}/stream"
    r = admin.get(url, params={"quality": "standard"})
    assert r.status_code == 200 and r.content == VARIANT_BYTES and len(fake_ffmpeg) == calls
    assert (
        r.headers["x-sonara-variant"] == "remote_opus_128"
        and r.headers["x-sonara-transcoded"] == "opus; 128 kbps"
    )
    # Phase 43 (II4): it isn't the original, so its traffic counts as transcoded, not as a local file
    metering.flush(db)
    db.commit()
    (row,) = db.scalars(
        select(TransferUsageRecord).where(TransferUsageRecord.exact_bytes == len(VARIANT_BYTES))
    )
    assert (row.delivery, row.location_id, row.requests) == ("transcoded", None, 1)
    info = admin.get(f"{API}/tracks/{library['Charlie']}/stream-info", params={"quality": "standard"}).json()
    assert (info["variant"], info["bitrate_kbps"]) == ("remote_opus_128", 128)
    assert info["media_key"] == r.headers["x-sonara-media-key"] and info["media_key"].endswith(
        variant.encoding_key
    )
    overview = admin.get(f"{API}/storage/variants").json()
    profile = next(p for p in overview["profiles"] if p["key"] == "remote_opus_128")
    assert profile["counts"] == {"present": 1 + (0 if lossy_skipped else 1)}

    # The source changes: the variant is outdated (not served), the sweep marks it and queues it again
    db.execute(
        text("UPDATE audio_files SET content_hash = :h WHERE id = :id"), {"h": bytes(32), "id": flac.id}
    )
    db.commit()
    db.expire_all()
    assert variants.best_for(db, flac.id, "remote_opus_128") is None
    fallback = admin.get(url, params={"quality": "standard"})
    assert "x-sonara-variant" not in fallback.headers and len(fake_ffmpeg) == calls + 1  # on-demand transcode
    swept = admin.post(f"{API}/storage/variants/sweep").json()
    assert swept["outdated"] == 1 and swept["requeued"] == 1
    db.expire_all()
    assert db.get(AudioVariant, variant.id).state == "pending"  # type: ignore[union-attr]

    # Changing the profile's bitrate makes every variant of it outdated too
    variants.run()
    db.expire_all()
    assert db.get(AudioVariant, variant.id).state == "present"  # type: ignore[union-attr]
    settings = admin.get(f"{API}/settings/storage_streaming").json()
    settings["variant_profiles"][0]["bitrate_kbps"] = 96
    assert admin.put(f"{API}/settings/storage_streaming", json=settings).status_code == 200
    variants.invalidate()
    assert variants.best_for(db, flac.id, "remote_opus_128") is None
    assert transcode.plan(db, owner(db), flac, quality="standard").bitrate_kbps == 96


def test_variant_cleanup_only_deletes_variant_objects(
    admin: ApiClient, library: dict[str, str], moto_s3: str, db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    enable_variants(admin)
    flac = audio_of(db, library["Charlie"])
    variants.request(db, [flac.id], "remote_opus_128", origin="request")
    db.commit()
    variants.run()
    db.expire_all()
    variant = db.scalar(select(AudioVariant).where(AudioVariant.audio_file_id == flac.id))
    assert variant is not None and variant.local_path
    kept = variants.variants_dir() / variant.local_path
    stray = variants.variants_dir() / "old" / "stray.opus"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_bytes(b"x")
    old = time.time() - 7200
    os.utime(stray, (old, old))
    # A copy row whose variant is gone, and a replica of the original on the same bucket
    made = s3_location(admin, moto_s3)
    bucket, location_id = made["bucket"], uuid.UUID(made["location"]["id"])
    client = s3_client(moto_s3)
    client.put_object(Bucket=bucket, Key="sonara-variants/x/orphan.opus", Body=b"orphan")
    client.put_object(Bucket=bucket, Key="copies/original.flac", Body=b"original")
    db.add(MediaAssetLocation(asset_type="variant", asset_id=uuid.uuid4(), location_id=location_id,
                              object_key="sonara-variants/x/orphan.opus", role="secondary", state="present"))  # fmt: skip
    db.add(MediaAssetLocation(asset_type="audio", asset_id=flac.id, location_id=location_id,
                              object_key="copies/original.flac", role="replica", state="present"))  # fmt: skip
    db.commit()
    out = variants.sweep(db)
    db.commit()
    assert out["orphans"] == 2  # the orphan copy and the stray file
    keys = {o["Key"] for o in client.list_objects_v2(Bucket=bucket).get("Contents", [])}
    assert "copies/original.flac" in keys and "sonara-variants/x/orphan.opus" not in keys
    assert kept.is_file() and not stray.exists()
    original = Path(flac.library_root.path) / flac.relative_path
    assert original.is_file()
    # A profile removed from the settings: its variants go (their files only)
    settings = admin.get(f"{API}/settings/storage_streaming").json()
    settings["variant_profiles"] = [p for p in settings["variant_profiles"] if p["key"] != "remote_opus_128"]
    assert admin.put(f"{API}/settings/storage_streaming", json=settings).status_code == 200
    variants.invalidate()
    assert variants.sweep(db)["deleted"] == 1
    db.commit()
    assert not kept.exists() and original.is_file()
    assert db.scalar(select(AudioVariant).where(AudioVariant.audio_file_id == flac.id)) is None


def test_a_remote_variant_streams_from_its_location(
    admin: ApiClient, library: dict[str, str], moto_s3: str, db: Session, fake_ffmpeg: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    made = s3_location(admin, moto_s3, streaming_mode="proxied")
    location_id = made["location"]["id"]
    settings = admin.get(f"{API}/settings/storage_streaming").json()
    settings["variant_profiles"][0]["location_id"] = location_id
    enable_variants(admin, variant_profiles=settings["variant_profiles"])
    flac = audio_of(db, library["Charlie"])
    assert variants.request(db, [flac.id], "remote_opus_128", origin="flow") == 1
    db.commit()
    made_now = variants.run()
    db.expire_all()
    assert made_now["made"] == 1, db.scalar(select(AudioVariant.error))
    db.expire_all()
    variant = db.scalar(select(AudioVariant).where(AudioVariant.audio_file_id == flac.id))
    assert variant is not None and variant.local_path is None
    copy = db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.asset_type == "variant",
                                                      MediaAssetLocation.asset_id == variant.id))  # fmt: skip
    assert (
        copy is not None
        and str(copy.location_id) == location_id
        and copy.object_key.startswith("sonara-variants/")
    )
    url = f"{API}/tracks/{library['Charlie']}/stream"
    proxied = admin.get(url, params={"quality": "standard"})
    assert proxied.status_code == 200 and proxied.content == VARIANT_BYTES
    assert proxied.headers["etag"] == f'"{proxied.headers["x-sonara-media-key"]}"'
    set_location(admin, location_id, streaming_mode="direct", route_remote="prefer")
    as_client(monkeypatch, "203.0.113.9")
    direct = admin.client.get(url, params={"quality": "standard"}, follow_redirects=False)
    assert direct.status_code == 307 and made["bucket"] in direct.headers["location"]
    info = admin.get(f"{API}/tracks/{library['Charlie']}/stream-info", params={"quality": "standard"}).json()
    assert (info["variant"], info["delivery"]) == ("remote_opus_128", "direct")
    # The original is untouched, wherever the variant went
    assert (Path(flac.library_root.path) / flac.relative_path).read_bytes()[:4] == b"fLaC"


def test_variants_on_import_and_on_request(
    admin: ApiClient, library: dict[str, str], db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    flac = audio_of(db, library["Charlie"])
    variants.after_import(db, flac)  # off: nothing
    assert db.scalar(select(AudioVariant)) is None
    enable_variants(admin, variants_on_import=True, variants_on_request=True)
    variants.after_import(db, flac)
    db.commit()
    assert {v.profile_key for v in db.scalars(select(AudioVariant))} == {
        "remote_opus_128",
        "data_saver_opus_64",
    }
    db.execute(text("DELETE FROM audio_variants"))
    db.commit()
    # An on-demand transcode for a profile's quality queues that variant
    r = admin.get(f"{API}/tracks/{library['Charlie']}/stream", params={"quality": "data_saver"})
    assert r.status_code == 200 and r.headers["x-sonara-transcoded"] == "opus; 64 kbps"
    db.expire_all()
    rows = list(db.scalars(select(AudioVariant)))
    assert [(v.profile_key, v.state, v.origin) for v in rows] == [
        ("data_saver_opus_64", "pending", "playback")
    ]
    assert db.scalar(select(Track.id).where(Track.id == uuid.UUID(library["Charlie"]))) is not None
