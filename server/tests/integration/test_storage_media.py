"""Sonara Storage: the audio access layer (copies, availability, local_file, open_reader, store_new, sidecars) on
local and remote roots, and reading tags of a remote file with ranged reads."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import mutagen
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, LibraryRoot, MediaAssetLocation, StorageLocation
from sonara.services.storage import config, media, usage
from sonara.services.storage.base import ReadOnlyLocation
from sonara.services.storage.media import MediaUnavailable
from tests.audio import make_mp3, png_bytes
from tests.helpers import complete_setup
from tests.storage_helpers import closed_endpoint, create_s3_provider, s3_client, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1/storage"


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


def remote_root(db: Session, location_id: str, *, name: str = "Cloud", managed: bool = False,
                read_only: bool = False) -> LibraryRoot:  # fmt: skip
    """A library root on a remote location, the way the scan builder's remote root creation makes them."""
    location = db.get(StorageLocation, uuid.UUID(location_id))
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(name=name, path=media.remote_root_path(location.id), read_only=read_only, managed=managed,
                       storage_location_id=location.id)  # fmt: skip
    db.add(root)
    db.commit()
    return root


def local_root(admin: Any, db: Session, path: Path, **body: Any) -> LibraryRoot:
    r = admin.post("/api/v1/library/roots", json={"name": f"Local {uuid.uuid4().hex[:6]}", "path": str(path),
                                                  "enabled": False, **body})  # fmt: skip
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    return root


def audio_row(db: Session, root: LibraryRoot, key: str, size: int, **kw: Any) -> AudioFile:
    audio = AudioFile(library_root_id=root.id, relative_path=key, size_bytes=size, mtime=utcnow(), codec="mp3",
                      container="mp3", **kw)  # fmt: skip
    db.add(audio)
    db.commit()
    db.refresh(audio)
    return audio


@pytest.fixture
def cloud(admin: Any, moto_s3: str, db: Session) -> dict[str, Any]:
    made = s3_location(admin, moto_s3, prefix="library", provider=create_s3_provider(
        admin, moto_s3, max_attempts=1, connect_timeout_s=1, read_timeout_s=2))  # fmt: skip
    made["root"] = remote_root(db, made["location"]["id"])
    made["client"] = s3_client(moto_s3)
    return made


def cache_off(db: Session) -> None:
    """For tests of stored copies and staging: the local cache (``test_storage_cache.py``) would otherwise keep the
    files these tests read."""
    from sonara.services.settings import put_group
    from sonara.services.storage import cache

    put_group(db, "storage_cache", {"enabled": False})
    db.commit()
    cache.invalidate_settings()


def put(cloud: dict[str, Any], key: str, data: bytes) -> None:
    cloud["client"].put_object(Bucket=cloud["bucket"], Key=f"library/{key}", Body=data)


def _check_remote_tags(cloud: dict[str, Any], db: Session, path: Path, title: str) -> None:
    put(cloud, f"Cloud Artist/{path.name}", path.read_bytes())
    size = path.stat().st_size
    audio = audio_row(db, cloud["root"], f"Cloud Artist/{path.name}", size)
    with media.open_reader(db, audio) as fh:
        tags = mutagen.File(fh, easy=True)
        assert tags is not None and tags["title"] == [title]
        assert tags.info.length > 1
        reader = fh.raw  # type: ignore[attr-defined]
        assert reader.bytes_downloaded < size / 10, (reader.bytes_downloaded, size)
        assert reader.requests <= 6


def test_tags_of_a_remote_mp3_come_from_a_few_ranged_reads(
    cloud: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    mp3 = make_mp3(tmp_path / "song.mp3", title="Remote Song", artist="Cloud Artist", album="Up There", seconds=240,
                   picture=png_bytes())  # fmt: skip
    _check_remote_tags(cloud, db, mp3, "Remote Song")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed")
def test_tags_of_a_remote_flac_come_from_a_few_ranged_reads(
    cloud: dict[str, Any], db: Session, tmp_path: Path
) -> None:
    flac = tmp_path / "song.flac"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=d=60:c=pink:a=0.3", "-ac", "2",  # noqa: S603, S607
                    "-metadata", "title=Lossless", "-metadata", "artist=Cloud Artist", str(flac)],
                   check=True, timeout=120)  # fmt: skip
    _check_remote_tags(cloud, db, flac, "Lossless")


def test_copies_and_availability(
    cloud: dict[str, Any], admin: Any, moto_s3: str, db: Session, music_dir: Path
) -> None:
    cache_off(db)
    put(cloud, "a.mp3", b"abc")
    audio = audio_row(db, cloud["root"], "a.mp3", 3)
    found = media.copies(db, audio)
    assert [c.role for c in found] == ["primary"] and found[0].remote and found[0].readable
    assert media.availability(db, audio) == "available"
    assert media.availability_map(db, [audio.id]) == {audio.id: "available"}
    # the provider goes away: unavailable, never "missing"
    assert (
        admin.patch(
            f"{API}/providers/{cloud['provider']['id']}", json={"endpoint_url": closed_endpoint()}
        ).status_code
        == 200
    )
    location = db.get(StorageLocation, uuid.UUID(cloud["location"]["id"]))
    assert location is not None
    location.health_status = "unavailable"
    db.commit()
    assert media.availability(db, audio) == "unavailable"
    assert media.availability_map(db, [audio.id]) == {audio.id: "unavailable"}
    # a replica on another location takes over (failover); it never becomes a second file or track
    replica = s3_location(admin, moto_s3)
    s3_client(moto_s3).put_object(Bucket=replica["bucket"], Key="a.mp3", Body=b"abc")
    db.add(MediaAssetLocation(asset_type="audio", asset_id=audio.id, location_id=uuid.UUID(replica["location"]["id"]),
                              object_key="a.mp3", role="replica", state="present", size_bytes=3))  # fmt: skip
    db.commit()
    found = media.copies(db, audio)
    assert [c.role for c in found] == ["replica", "primary"] and found[0].readable and not found[1].readable
    assert media.availability(db, audio) == "available"
    with media.local_file(db, audio, purpose="transcode") as path:
        assert path.read_bytes() == b"abc"
    assert db.query(AudioFile).count() == 1
    # only an archived copy left
    db.query(MediaAssetLocation).update({"state": "archived"})
    db.commit()
    assert media.availability(db, audio) == "archived"
    with pytest.raises(MediaUnavailable) as caught:
        media.open_reader(db, audio)
    assert (
        caught.value.reason == "archived"
        and caught.value.status_code == 409
        and caught.value.code == "media_archived"
    )


def test_availability_map_is_empty_on_local_only_servers(admin: Any, db: Session, music_dir: Path) -> None:
    root = local_root(admin, db, music_dir)
    audio = audio_row(db, root, "x.mp3", 1)
    assert media.remote_enabled(db) is False
    assert media.availability_map(db, [audio.id]) == {}
    (music_dir / "x.mp3").write_bytes(b"x")
    assert media.availability(db, audio) == "available"


def test_local_file(
    cloud: dict[str, Any], admin: Any, db: Session, music_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_off(db)
    # a local root: the file itself, untouched
    (music_dir / "local.mp3").write_bytes(b"local bytes")
    root = local_root(admin, db, music_dir)
    local_audio = audio_row(db, root, "local.mp3", 11)
    with media.local_file(db, local_audio, purpose="analysis") as path:
        assert path == (music_dir / "local.mp3").resolve()
    assert (music_dir / "local.mp3").exists()

    # a remote root: staged under data_dir/cache/staging, then removed
    data = os.urandom(50_000)
    put(cloud, "remote.mp3", data)
    audio = audio_row(db, cloud["root"], "remote.mp3", len(data))
    with media.local_file(db, audio, purpose="analysis") as path:
        assert path.read_bytes() == data
        assert config.staging_dir() in path.parents
        staged = path
    assert not staged.exists() and not staged.parent.exists()
    assert usage.fetched_today(cloud["location"]["id"]) == len(data)

    # limits: the staging folder, the daily background budget, and a location that doesn't allow analysis
    monkeypatch.setattr(media, "_staging_used", lambda directory: 10**12)
    with pytest.raises(MediaUnavailable) as caught, media.local_file(db, audio, purpose="transcode"):
        pass
    assert caught.value.reason == "budget"
    monkeypatch.undo()
    monkeypatch.setattr(usage, "fetched_today", lambda location_id: 10**15)
    with pytest.raises(MediaUnavailable) as caught, media.local_file(db, audio, purpose="analysis"):
        pass
    assert caught.value.reason == "budget"
    with media.local_file(db, audio, purpose="transcode") as path:  # playback work isn't budgeted
        assert path.exists()
    monkeypatch.undo()
    assert (
        admin.patch(
            f"{API}/locations/{cloud['location']['id']}", json={"fetch_for_analysis": False}
        ).status_code
        == 200
    )
    db.expire_all()
    with pytest.raises(MediaUnavailable) as caught, media.local_file(db, audio, purpose="fingerprint"):
        pass
    assert caught.value.reason == "budget" and "doesn't allow downloads for analysis" in caught.value.message

    # the provider is down
    assert (
        admin.patch(
            f"{API}/providers/{cloud['provider']['id']}", json={"endpoint_url": closed_endpoint()}
        ).status_code
        == 200
    )
    db.expire_all()
    with pytest.raises(MediaUnavailable) as caught, media.local_file(db, audio, purpose="transcode"):
        pass
    assert caught.value.reason == "unavailable" and caught.value.status_code == 503
    assert caught.value.code == "media_unavailable" and caught.value.details == {"reason": "unavailable"}
    assert not any(config.staging_dir().rglob("*.mp3"))


def test_store_new(cloud: dict[str, Any], admin: Any, db: Session, music_dir: Path, tmp_path: Path) -> None:
    # local roots behave as before: unique names, atomic move
    root = local_root(admin, db, music_dir)
    (music_dir / "Artist").mkdir()
    (music_dir / "Artist" / "song.mp3").write_bytes(b"old")
    source = tmp_path / "new.mp3"
    source.write_bytes(b"new bytes")
    stored = media.store_new(db, root, "Artist/song.mp3", source, move=True)
    assert stored.relative_path == "Artist/song (2).mp3" and stored.size == 9 and stored.etag is None
    assert (music_dir / "Artist" / "song (2).mp3").read_bytes() == b"new bytes" and not source.exists()
    copy_source = tmp_path / "copy.mp3"
    copy_source.write_bytes(b"copied")
    media.store_new(db, root, "Artist/other.mp3", copy_source, move=False)
    assert copy_source.exists() and (music_dir / "Artist" / "other.mp3").read_bytes() == b"copied"

    # remote roots upload, verify, and delete the source only after that
    put(cloud, "Artist/song.mp3", b"taken")
    source.write_bytes(b"remote new bytes")
    stored = media.store_new(db, cloud["root"], "Artist/song.mp3", source, move=True)
    assert (
        stored.relative_path == "Artist/song (2).mp3" and stored.size == 16 and stored.etag and stored.sha256
    )
    assert not source.exists()
    body = (
        cloud["client"].get_object(Bucket=cloud["bucket"], Key="library/Artist/song (2).mp3")["Body"].read()
    )
    assert body == b"remote new bytes"
    assert (
        cloud["client"].get_object(Bucket=cloud["bucket"], Key="library/Artist/song.mp3")["Body"].read()
        == b"taken"
    )

    # read-only roots are refused
    root.read_only = True
    db.commit()
    source.write_bytes(b"x")
    with pytest.raises(ReadOnlyLocation):
        media.store_new(db, root, "Artist/x.mp3", source, move=True)
    ro = remote_root(
        db, s3_location(admin, cloud["client"].meta.endpoint_url)["location"]["id"], name="RO", read_only=True
    )
    with pytest.raises(ReadOnlyLocation):
        media.store_new(db, ro, "x.mp3", source, move=True)
    assert source.exists()


def test_write_sidecar(cloud: dict[str, Any], admin: Any, db: Session, music_dir: Path) -> None:
    root = local_root(admin, db, music_dir, managed=True)
    (music_dir / "a.mp3").write_bytes(b"x")
    local_audio = audio_row(db, root, "a.mp3", 1)
    assert media.write_sidecar(db, local_audio, ".lrc", b"[00:01.00]hi")
    assert not media.write_sidecar(db, local_audio, ".lrc", b"[00:01.00]other")  # never overwrites
    assert (music_dir / "a.lrc").read_bytes() == b"[00:01.00]hi"
    cloud["root"].managed = True
    db.commit()
    audio = audio_row(db, cloud["root"], "Artist/b.mp3", 1)
    assert media.write_sidecar(db, audio, ".lrc", b"lyrics")
    assert not media.write_sidecar(db, audio, ".lrc", b"again")
    body = cloud["client"].get_object(Bucket=cloud["bucket"], Key="library/Artist/b.lrc")["Body"].read()
    assert body == b"lyrics"
    cloud["root"].managed = False
    db.commit()
    assert not media.write_sidecar(db, audio, ".txt", b"x")  # only managed roots get sidecars
