"""Sonara Storage, streaming (contract §11): remote files proxied with ranges or sent direct with a temporary link,
failover between copies and the cache, transcoding remote files, ``/stream-info``, the track storage endpoint,
availability in track lists (and its cost on local-only servers), media origins, the direct playback check, and
remote videos. Against moto's S3 server; nothing contacts the internet."""

from __future__ import annotations

import subprocess
import time
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    CacheEntry,
    LibraryRoot,
    LibraryScan,
    MediaAssetLocation,
    MusicVideo,
    Role,
    StorageLocation,
    Track,
    User,
    VideoFile,
)
from sonara.services.library import scanner, transcode
from sonara.services.library.media_key import media_key
from sonara.services.storage import cache, config, health, media, proxy
from sonara.services.storage.base import ProviderUnavailable
from sonara.services.storage.s3 import S3Adapter
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.storage_helpers import closed_endpoint, create_s3_provider, s3_client, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1"


# --- fixtures and helpers -------------------------------------------------------------------------------------------


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def library(admin: ApiClient, music_dir: Path, db: Session) -> dict[str, str]:
    """Three local tracks (two MP3s, one explicit, and a FLAC), scanned: ``{title: track id}``."""
    make_mp3(music_dir / "a.mp3", title="Alpha", artist="One", album="First", seconds=3)
    make_mp3(
        music_dir / "b.mp3",
        title="Bravo",
        artist="Two",
        album="First",
        track="2/10",
        explicit=True,
        seconds=3,
    )
    make_flac(music_dir / "c.flac", tags={"title": "Charlie", "artist": "Three"})
    r = admin.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return {t.title: str(t.id) for t in db.scalars(select(Track))}


def remote_root(db: Session, location_id: str, *, name: str = "Cloud") -> LibraryRoot:
    """A library root on a remote location, the way the scan builder's remote root creation makes them."""
    location = db.get(StorageLocation, uuid.UUID(location_id))
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(name=name, path=media.remote_root_path(location.id), storage_location_id=location.id)
    db.add(root)
    db.commit()
    return root


def s3_provider(admin: ApiClient, endpoint: str) -> dict[str, Any]:
    """Fast failures: one attempt, short timeouts (a dead endpoint is noticed at once)."""
    return create_s3_provider(admin, endpoint, max_attempts=1, connect_timeout_s=1, read_timeout_s=2)


@pytest.fixture
def cloud(admin: ApiClient, moto_s3: str, db: Session) -> dict[str, Any]:
    made = s3_location(admin, moto_s3, prefix="lib", provider=s3_provider(admin, moto_s3))
    made["root"] = remote_root(db, made["location"]["id"])
    made["client"] = s3_client(moto_s3)
    return made


def to_cloud(db: Session, cloud: dict[str, Any], track_id: str, *, data: bytes | None = None,
             key: str | None = None, **put: Any) -> bytes:  # fmt: skip
    """Move a track's file to the cloud root: upload its bytes (or ``data``) and point the AudioFile at the key."""
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None and track.primary_audio_file_id is not None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    body = data if data is not None else (Path(audio.library_root.path) / audio.relative_path).read_bytes()
    key = key or f"music/{Path(audio.relative_path).name}"
    prefix = cloud["location"]["prefix"]
    cloud["client"].put_object(Bucket=cloud["bucket"], Key=f"{prefix}{key}", Body=body, **put)
    head = cloud["client"].head_object(Bucket=cloud["bucket"], Key=f"{prefix}{key}")
    audio.library_root_id, audio.relative_path, audio.size_bytes = cloud["root"].id, key, len(body)
    audio.object_etag, audio.mtime = head["ETag"].strip('"'), head["LastModified"].replace(microsecond=0)
    db.commit()
    return body


def audio_of(db: Session, track_id: str) -> AudioFile:
    db.expire_all()
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None and track.primary_audio_file_id is not None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    return audio


def set_location(admin: ApiClient, location_id: str, **changes: Any) -> None:
    r = admin.patch(f"{API}/storage/locations/{location_id}", json=changes)
    assert r.status_code == 200, r.text


def take_down(admin: ApiClient, provider_id: str) -> None:
    """Point a provider at an address where nothing listens: its locations fail (but the circuit is still closed)."""
    r = admin.patch(f"{API}/storage/providers/{provider_id}", json={"endpoint_url": closed_endpoint()})
    assert r.status_code == 200, r.text


def open_circuit(location_id: str) -> None:
    for _ in range(10):
        health.record_failure(location_id, ProviderUnavailable("down"), policy=health.Policy(threshold=1))
    assert health.is_open(location_id)


def replica(admin: ApiClient, endpoint: str, db: Session, audio: AudioFile, data: bytes, *,
            role: str = "replica", **row: Any) -> dict[str, Any]:  # fmt: skip
    """A second provider and location holding a copy of ``audio`` (a ``media_asset_locations`` row)."""
    made = s3_location(admin, endpoint, provider=s3_provider(admin, endpoint))
    key = f"copies/{audio.id.hex}.bin"
    s3_client(endpoint).put_object(Bucket=made["bucket"], Key=key, Body=data)
    copy = MediaAssetLocation(asset_type="audio", asset_id=audio.id, location_id=uuid.UUID(made["location"]["id"]),
                              object_key=key, size_bytes=len(data), role=role, state=row.pop("state", "present"), **row)  # fmt: skip
    db.add(copy)
    db.commit()
    made["copy_id"] = copy.id
    return made


_CACHE_FILES: list[Path] = []


@pytest.fixture(autouse=True)
def _remove_cache_files() -> Iterator[None]:
    """The cache folder is shared by the whole session: leave nothing behind for other tests."""
    yield
    while _CACHE_FILES:
        _CACHE_FILES.pop().unlink(missing_ok=True)


def cache_copy(db: Session, audio: AudioFile, data: bytes) -> Path:
    """A ready cache entry and its file, laid out the way the cache builder stores them."""
    relative = f"audio/{audio.id.hex[:2]}/{audio.id.hex}{Path(audio.relative_path).suffix}"
    path = config.cache_dir() / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    _CACHE_FILES.append(path)
    location = db.get(LibraryRoot, audio.library_root_id)
    assert location is not None
    db.add(CacheEntry(asset_type="audio", asset_id=audio.id, source_location_id=location.storage_location_id,
                      source_key=audio.relative_path, source_etag=audio.object_etag, relative_path=relative,
                      size_bytes=len(data), state="ready", reason="played", last_access_at=utcnow()))  # fmt: skip
    db.commit()
    return path


def read_cache_table(monkeypatch: pytest.MonkeyPatch, db: Session, audio: AudioFile) -> None:
    """Until the cache builder's ``cache.lookup`` is merged, the stub finds nothing: stand in with what the real one
    does (a ready, current entry whose file exists). With the real cache in place this changes nothing."""
    if cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) is not None:
        return

    def lookup(
        db: Session, asset_type: str, asset_id: uuid.UUID, *, source_etag: str | None = None
    ) -> Path | None:
        entry = db.scalar(select(CacheEntry).where(CacheEntry.asset_type == asset_type, CacheEntry.asset_id == asset_id,
                                                   CacheEntry.state == "ready"))  # fmt: skip
        if entry is None or (source_etag and entry.source_etag and entry.source_etag != source_etag):
            return None
        path = config.cache_dir() / entry.relative_path
        return path if path.is_file() else None

    monkeypatch.setattr(cache, "lookup", lookup)


def make_user(app: Any, admin: ApiClient, db: Session, username: str, *, roles: tuple[str, ...] = ("restricted",),
              permissions: tuple[str, ...] | None = None, **restrictions: Any) -> ApiClient:  # fmt: skip
    """A signed-in client for a new user; ``permissions`` gives them a role of exactly those permissions."""
    r = admin.post(f"{API}/users", json={"username": username, "password": f"{username}-password-1",
                                         "roles": list(roles)})  # fmt: skip
    assert r.status_code == 201, r.text
    if restrictions:
        assert (
            admin.patch(f"{API}/users/{r.json()['id']}", json={"restrictions": restrictions}).status_code
            == 200
        )
    if permissions is not None:
        from sonara.models import Permission

        role = Role(code=f"only-{username}", name=f"Only {username}",
                    permissions=[p for p in (db.get(Permission, code) for code in permissions) if p is not None])  # fmt: skip
        user = db.get(User, uuid.UUID(r.json()["id"]))
        assert user is not None
        user.roles = [role]
        db.commit()
    return login(TestClient(app, base_url="http://testserver"), username, f"{username}-password-1")


@pytest.fixture
def presigns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every temporary link the S3 adapter signs."""
    calls: list[str] = []
    real = S3Adapter.presign

    def counting(self: S3Adapter, key: str, **kw: Any) -> str:
        calls.append(key)
        return real(self, key, **kw)

    monkeypatch.setattr(S3Adapter, "presign", counting)
    return calls


# --- proxied streaming --------------------------------------------------------------------------------------------


def test_proxied_streaming_supports_ranges_head_and_if_range(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    size = len(data)
    url = f"{API}/tracks/{library['Alpha']}/stream"
    full = admin.get(url)
    assert full.status_code == 200 and full.content == data
    assert full.headers["content-type"] == "audio/mpeg" and full.headers["accept-ranges"] == "bytes"
    assert (
        int(full.headers["content-length"]) == size
        and full.headers["cache-control"] == "private, max-age=3600"
    )
    etag = full.headers["etag"]  # Phase 34: the media key, not the provider's ETag
    assert (
        etag == f'"{media_key(audio_of(db, library["Alpha"]))}"' == f'"{full.headers["x-sonara-media-key"]}"'
    )

    first = admin.get(url, headers={"Range": "bytes=0-99"})
    assert first.status_code == 206 and first.content == data[:100]
    assert first.headers["content-range"] == f"bytes 0-99/{size}" and first.headers["content-length"] == "100"
    middle = admin.get(url, headers={"Range": f"bytes=1000-{size // 2}"})
    assert middle.status_code == 206 and middle.content == data[1000 : size // 2 + 1]
    suffix = admin.get(url, headers={"Range": "bytes=-500"})
    assert suffix.status_code == 206 and suffix.content == data[-500:]
    assert suffix.headers["content-range"] == f"bytes {size - 500}-{size - 1}/{size}"
    tail = admin.get(url, headers={"Range": f"bytes={size - 10}-"})
    assert tail.status_code == 206 and tail.content == data[-10:]
    beyond = admin.get(url, headers={"Range": f"bytes={size + 10}-"})
    assert beyond.status_code == 416 and beyond.headers["content-range"] == f"bytes */{size}"

    head = admin.client.head(url)
    assert head.status_code == 200 and head.content == b"" and int(head.headers["content-length"]) == size
    assert head.headers["etag"] == etag

    same = admin.get(url, headers={"Range": "bytes=0-9", "If-Range": etag})
    assert same.status_code == 206 and same.content == data[:10]
    changed = admin.get(url, headers={"Range": "bytes=0-9", "If-Range": '"something-else"'})
    assert changed.status_code == 200 and changed.content == data
    dated = admin.get(url, headers={"Range": "bytes=0-9", "If-Range": full.headers["last-modified"]})
    assert dated.status_code == 206


def test_a_large_file_streams_with_bounded_memory(
    admin: ApiClient,
    library: dict[str, str],
    cloud: dict[str, Any],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = bytes(range(256)) * (12 * 1024)  # 3 MiB
    to_cloud(db, cloud, library["Alpha"], data=data)
    pumps: list[proxy.Pump] = []
    chunk_sizes: list[int] = []

    class Recording(proxy.Pump):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            pumps.append(self)

        def _hand_over(self, item: Any) -> bool:
            if isinstance(item, bytes):
                chunk_sizes.append(len(item))
            return super()._hand_over(item)

    monkeypatch.setattr(proxy, "Pump", Recording)
    r = admin.get(f"{API}/tracks/{library['Alpha']}/stream")
    assert r.status_code == 200 and r.content == data
    assert len(pumps) == 1 and len(chunk_sizes) >= 12  # several chunks, never the whole file at once
    assert max(chunk_sizes) <= 256 * 1024 and pumps[0].max_pending <= proxy.QUEUE_CHUNKS
    pumps[0].join(timeout=5)


def test_a_provider_error_mid_stream_ends_the_response_and_a_range_resumes(
    admin: ApiClient,
    library: dict[str, str],
    cloud: dict[str, Any],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sonara.services.storage.base import ReadStream

    data = bytes(range(256)) * 4096  # 1 MiB
    to_cloud(db, cloud, library["Alpha"], data=data)
    real_open = S3Adapter.open

    def flaky(self: S3Adapter, key: str, *, start: int = 0, end: int | None = None) -> ReadStream:
        stream = real_open(self, key, start=start, end=end)
        if start > 0:
            return stream
        source = iter(stream)

        def broken() -> Any:
            yield next(source)
            raise ProviderUnavailable("The connection dropped.")

        return ReadStream(broken(), content_length=stream.content_length, content_range=stream.content_range,
                          total_size=stream.total_size, etag=stream.etag, close=stream.close)  # fmt: skip

    monkeypatch.setattr(S3Adapter, "open", flaky)
    cut = admin.get(f"{API}/tracks/{library['Alpha']}/stream")
    assert cut.status_code == 200 and 0 < len(cut.content) < len(data) and data.startswith(cut.content)
    rest = admin.get(
        f"{API}/tracks/{library['Alpha']}/stream", headers={"Range": f"bytes={len(cut.content)}-"}
    )
    assert rest.status_code == 206 and cut.content + rest.content == data


# --- direct streaming ---------------------------------------------------------------------------------------------


def test_direct_streaming_redirects_to_a_working_temporary_link(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, presigns: list[str]
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    set_location(admin, cloud["location"]["id"], streaming_mode="direct", url_expiry_s=120)
    url = f"{API}/tracks/{library['Alpha']}/stream"
    r = admin.get(url, follow_redirects=False)
    assert r.status_code == 307 and r.headers["cache-control"] == "no-store"
    link = r.headers["location"]
    assert "X-Amz-Expires=120" in link and presigns == ["music/a.mp3"]
    ranged = httpx.get(link, headers={"Range": "bytes=10-19"})
    assert ranged.status_code == 206 and ranged.content == data[10:20]
    assert httpx.get(link).content == data

    # proxy=1 never redirects (the player's fallback when a link is blocked by CSP or CORS)
    proxied = admin.get(url, params={"proxy": 1}, follow_redirects=False)
    assert proxied.status_code == 200 and proxied.content == data and len(presigns) == 1
    # HEAD is answered by Sonara itself (a temporary link is for GET only)
    assert admin.client.head(url, follow_redirects=False).status_code == 200

    # auto: direct only when the client can play the original
    set_location(admin, cloud["location"]["id"], streaming_mode="auto")
    assert admin.get(url, follow_redirects=False).status_code == 307
    settings = admin.get(f"{API}/settings/audio").json()
    settings["transcoding"]["enabled"] = False
    assert admin.put(f"{API}/settings/audio", json=settings).status_code == 200
    unplayable = admin.get(url, params={"formats": "opus"}, follow_redirects=False)
    assert unplayable.status_code == 200 and unplayable.content == data


def test_permissions_are_checked_before_any_link_is_signed(
    app: Any,
    admin: ApiClient,
    library: dict[str, str],
    cloud: dict[str, Any],
    db: Session,
    presigns: list[str],
) -> None:
    for title in ("Alpha", "Bravo"):
        to_cloud(db, cloud, library[title])
    set_location(admin, cloud["location"]["id"], streaming_mode="direct")
    viewer = make_user(app, admin, db, "viewer", permissions=("library.view",))
    r = viewer.get(f"{API}/tracks/{library['Alpha']}/stream", follow_redirects=False)
    assert r.status_code == 403 and r.json()["error"]["details"]["missing"] == ["library.stream"]
    kid = make_user(app, admin, db, "kid", hide_explicit=True)
    assert kid.get(f"{API}/tracks/{library['Bravo']}/stream", follow_redirects=False).status_code == 404
    assert kid.get(f"{API}/tracks/{library['Bravo']}/stream-info").status_code == 404
    assert presigns == []
    assert kid.get(f"{API}/tracks/{library['Alpha']}/stream", follow_redirects=False).status_code == 307
    assert presigns == ["music/a.mp3"]

    # the service checks again, whoever calls it
    user = db.scalar(select(User).where(User.username == "viewer"))
    with pytest.raises(Exception, match="permission"):
        media.presigned_url(db, audio_of(db, library["Alpha"]), user=user)
    owner = db.scalar(select(User).where(User.username == "admin"))
    link = media.presigned_url(db, audio_of(db, library["Alpha"]), user=owner)
    assert link is not None and link.expires_at > utcnow() + timedelta(seconds=250)


@pytest.fixture
def fake_ffmpeg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    """Pretend FFmpeg ran: write a small Ogg file where the command says the output goes. The transcode cache is
    this test's own (other tests count what's in the shared one)."""
    calls: list[list[str]] = []
    monkeypatch.setattr(transcode, "cache_dir", lambda: tmp_path / "transcode")

    def run(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        Path(args[-1]).write_bytes(b"OggS" + b"\x00" * 4096)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(transcode.subprocess, "run", run)
    return calls


def test_transcoding_a_remote_file_stages_it_and_never_redirects(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, fake_ffmpeg: list[list[str]],
    presigns: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    data = to_cloud(db, cloud, library["Charlie"])
    # cache "never": the file is staged for FFmpeg (the cache case is test_local_target_stages_remote_files_for_ffmpeg)
    set_location(admin, cloud["location"]["id"], streaming_mode="direct", cache_policy="never")
    staged: list[bytes] = []
    real_command = transcode.command

    def command(binary: str, source: Path, target: Path, p: transcode.Plan) -> list[str]:
        staged.append(source.read_bytes())
        assert config.staging_dir() in source.parents  # a staged copy, never a temporary link
        return real_command(binary, source, target, p)

    monkeypatch.setattr(transcode, "command", command)
    url = f"{API}/tracks/{library['Charlie']}/stream"
    r = admin.get(url, params={"quality": "standard"}, follow_redirects=False)
    assert r.status_code == 200 and r.headers["x-sonara-transcoded"] == "opus; 160 kbps"
    assert staged == [data] and presigns == [] and len(fake_ffmpeg) == 1
    assert not any(config.staging_dir().iterdir())  # the staged copy is gone
    again = admin.get(url, params={"quality": "standard"}, headers={"Range": "bytes=0-3"})
    assert again.status_code == 206 and again.content == b"OggS" and len(fake_ffmpeg) == 1  # from the cache

    # a new version of the object (new ETag) never reuses the old transcode
    audio = audio_of(db, library["Charlie"])
    first = transcode._cache_file(audio, transcode.plan(db, audio_owner(db), audio, quality="standard"))
    audio.object_etag = "changed"
    db.commit()
    second = transcode._cache_file(audio, transcode.plan(db, audio_owner(db), audio, quality="standard"))
    assert first != second


def audio_owner(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def test_local_target_stages_remote_files_for_ffmpeg(
    library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    from sonara.services.library import streaming

    data = to_cloud(db, cloud, library["Alpha"])
    track = db.get(Track, uuid.UUID(library["Alpha"]))
    assert track is not None
    location = db.get(StorageLocation, uuid.UUID(cloud["location"]["id"]))
    assert location is not None
    location.cache_policy = "never"  # staged for the moment, then removed
    db.commit()
    with streaming.local_target(db, track, purpose="segment") as target:
        assert target.path.read_bytes() == data and target.media_type == "audio/mpeg"
        staged = target.path
    assert config.staging_dir() in staged.parents and not staged.exists()
    location.cache_policy = "always"  # kept in the cache, and read from there next time
    db.commit()
    with streaming.local_target(db, track, purpose="segment") as target:
        assert target.path.read_bytes() == data
        cached = target.path
    assert config.cache_dir() in cached.parents and cached.exists()
    local = db.get(Track, uuid.UUID(library["Bravo"]))
    assert local is not None
    with streaming.local_target(db, local) as target:
        assert target.path == Path(target.audio_file.library_root.path) / "b.mp3"
    with pytest.raises(media.MediaUnavailable):
        streaming.resolve(db, track)  # a remote file has no path


# --- failover -----------------------------------------------------------------------------------------------------


def test_failover_to_a_replica_when_the_primary_is_down(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, moto_s3: str
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    copy = replica(admin, moto_s3, db, audio_of(db, library["Alpha"]), data)
    take_down(admin, cloud["provider"]["id"])
    url = f"{API}/tracks/{library['Alpha']}/stream"
    r = admin.get(url, headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and r.content == data[:100]
    info = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert info["delivery"] == "proxied" and info["availability"] == "available"

    # once the primary's circuit is open, it isn't even tried, and the replica is what stream-info names
    open_circuit(cloud["location"]["id"])
    info = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert info["location"]["id"] == copy["location"]["id"]
    assert admin.get(url).content == data

    # a preferred copy that's unhealthy is skipped
    db.get(MediaAssetLocation, copy["copy_id"]).preferred_for_streaming = True  # type: ignore[union-attr]
    db.commit()
    assert admin.get(url).content == data


def test_failover_to_the_cache_when_every_provider_is_down(
    admin: ApiClient,
    library: dict[str, str],
    cloud: dict[str, Any],
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    audio = audio_of(db, library["Alpha"])
    cache_copy(db, audio, data)
    read_cache_table(monkeypatch, db, audio)
    take_down(admin, cloud["provider"]["id"])
    open_circuit(cloud["location"]["id"])
    url = f"{API}/tracks/{library['Alpha']}/stream"
    r = admin.get(url, headers={"Range": "bytes=5-14"})
    assert r.status_code == 206 and r.content == data[5:15]
    info = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert (info["delivery"], info["availability"]) == ("cached", "cached")
    listed = admin.get(f"{API}/tracks", params={"ids": [library["Alpha"]]}).json()["items"][0]
    assert listed["availability"] == "cached"


def test_nothing_readable_answers_503_or_409(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, moto_s3: str
) -> None:
    to_cloud(db, cloud, library["Alpha"])
    take_down(admin, cloud["provider"]["id"])
    url = f"{API}/tracks/{library['Alpha']}/stream"
    r = admin.get(url)
    assert r.status_code == 503 and r.json()["error"]["code"] == "media_unavailable"
    assert r.json()["error"]["details"]["reason"] == "unavailable"
    open_circuit(cloud["location"]["id"])
    info = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info")
    assert info.status_code == 503 and info.json()["error"]["details"] == {"reason": "unavailable"}
    listed = admin.get(f"{API}/tracks", params={"ids": [library["Alpha"]]}).json()["items"][0]
    assert listed["availability"] == "unavailable"

    # archived: an object in an archive class, and a copy being restored
    data = to_cloud(db, s3_cloud := cloud_on(admin, moto_s3, db), library["Bravo"], StorageClass="GLACIER")
    r = admin.get(f"{API}/tracks/{library['Bravo']}/stream")
    assert r.status_code == 409 and r.json()["error"]["code"] == "media_archived"
    assert r.json()["error"]["details"]["reason"] == "archived"
    replica(admin, moto_s3, db, audio_of(db, library["Bravo"]), data, role="archive", state="restoring",
            restore_requested_at=utcnow())  # fmt: skip
    r = admin.get(f"{API}/tracks/{library['Bravo']}/stream")
    assert r.status_code == 409 and r.json()["error"]["details"]["restore"] == {
        "in_progress": True,
        "expires_at": None,
    }
    assert s3_cloud["root"].id != cloud["root"].id


def cloud_on(admin: ApiClient, endpoint: str, db: Session) -> dict[str, Any]:
    made = s3_location(admin, endpoint, prefix="lib", provider=s3_provider(admin, endpoint))
    made["root"] = remote_root(db, made["location"]["id"], name=f"Cloud {uuid.uuid4().hex[:6]}")
    made["client"] = s3_client(endpoint)
    return made


def test_a_dead_provider_never_slows_local_streaming(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, music_dir: Path
) -> None:
    data = to_cloud(db, cloud, library["Alpha"])
    take_down(admin, cloud["provider"]["id"])
    open_circuit(cloud["location"]["id"])
    local = f"{API}/tracks/{library['Bravo']}/stream"
    admin.get(local)  # warm up
    started = time.monotonic()
    for _ in range(5):
        assert admin.get(local, headers={"Range": "bytes=0-9"}).status_code == 206
    assert time.monotonic() - started < 2.5
    # a remote track with a local copy fails over at once: the open circuit means no connection is even tried
    folder = music_dir.parent / f"copies-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    (folder / "a.mp3").write_bytes(data)
    from tests.storage_helpers import create_local_location, test_and_enable

    loc = create_local_location(admin, str(folder))
    test_and_enable(admin, loc["id"])
    db.add(MediaAssetLocation(asset_type="audio", asset_id=audio_of(db, library["Alpha"]).id,
                              location_id=uuid.UUID(loc["id"]), object_key="a.mp3", size_bytes=len(data),
                              role="replica"))  # fmt: skip
    db.commit()
    started = time.monotonic()
    r = admin.get(f"{API}/tracks/{library['Alpha']}/stream")
    assert r.status_code == 200 and r.content == data and time.monotonic() - started < 1.0


# --- /stream-info, track storage, availability --------------------------------------------------------------------


def test_stream_info_reports_delivery_availability_and_location(
    app: Any, admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session
) -> None:
    to_cloud(db, cloud, library["Alpha"])
    local = admin.get(f"{API}/tracks/{library['Bravo']}/stream-info").json()
    assert (local["delivery"], local["availability"]) == ("local", "available")
    assert local["location"]["name"] == "Main" and set(local["location"]) == {"id", "name", "tier"}
    remote = admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert (remote["delivery"], remote["availability"]) == ("proxied", "available")
    assert remote["location"] == {
        "id": cloud["location"]["id"],
        "name": cloud["location"]["name"],
        "tier": "hot",
    }
    set_location(admin, cloud["location"]["id"], streaming_mode="direct")
    assert admin.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()["delivery"] == "direct"
    transcoded = admin.get(
        f"{API}/tracks/{library['Alpha']}/stream-info", params={"quality": "data_saver"}
    ).json()
    assert transcoded["transcoded"] is True and transcoded["delivery"] == "proxied"
    listener = make_user(app, admin, db, "listener")
    seen = listener.get(f"{API}/tracks/{library['Alpha']}/stream-info").json()
    assert seen["delivery"] == "direct" and "location" not in seen  # storage.manage only


def test_track_storage_endpoint(
    app: Any, admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, moto_s3: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    data = to_cloud(db, cloud, library["Alpha"])
    audio = audio_of(db, library["Alpha"])
    copy = replica(
        admin, moto_s3, db, audio, data, verified_at=utcnow(), verify_ok=True, preferred_for_streaming=True
    )
    cache_copy(db, audio, data)
    url = f"{API}/tracks/{library['Alpha']}/storage"
    body = admin.get(url).json()
    assert body["availability"] == "available"
    assert body["primary"] == {
        "id": None, "location": {"id": cloud["location"]["id"], "name": cloud["location"]["name"], "tier": "hot",
                                 "kind": "s3"},
        "key": "music/a.mp3", "role": "primary", "state": "present", "size_bytes": len(data), "verified_at": None,
        "verify_ok": None, "preferred": False, "archived": False, "restore": None,
    }  # fmt: skip
    [only] = body["copies"]
    assert only["id"] == str(copy["copy_id"]) and only["role"] == "replica" and only["preferred"] is True
    assert only["verify_ok"] is True and only["verified_at"] and only["location"]["kind"] == "s3"
    assert body["cache"]["state"] == "ready" and body["cache"]["pinned"] is False
    assert body["cache"]["size_bytes"] == len(data)
    local = admin.get(f"{API}/tracks/{library['Bravo']}/storage").json()
    assert (
        local["primary"]["location"]["kind"] == "local" and local["copies"] == [] and local["cache"] is None
    )
    listener = make_user(app, admin, db, "listener")
    assert listener.get(url).status_code == 403
    assert admin.get(f"{API}/tracks/{uuid.uuid4()}/storage").status_code == 404


def test_availability_map_and_track_lists(
    admin: ApiClient, library: dict[str, str], cloud: dict[str, Any], db: Session, moto_s3: str
) -> None:
    # a remote location is enabled: every track summary says where its file can be read from
    for title in ("Alpha", "Bravo"):
        to_cloud(db, cloud, library[title])
    files = {t: audio_of(db, library[t]).id for t in ("Alpha", "Bravo", "Charlie")}
    assert set(media.availability_map(db, files.values()).values()) == {"available"}
    listed = {t["title"]: t for t in admin.get(f"{API}/tracks").json()["items"]}
    assert listed["Charlie"]["availability"] == "available" and listed["Alpha"]["availability"] == "available"

    open_circuit(cloud["location"]["id"])
    alpha = audio_of(db, library["Alpha"])
    replica(admin, moto_s3, db, alpha, b"x")
    bravo = audio_of(db, library["Bravo"])
    found = media.availability_map(db, files.values())
    assert found == {
        files["Alpha"]: "available",
        files["Bravo"]: "unavailable",
        files["Charlie"]: "available",
    }
    replica(admin, moto_s3, db, bravo, b"x", role="archive", state="archived")
    assert media.availability_map(db, [files["Bravo"]]) == {files["Bravo"]: "archived"}
    cache_copy(db, bravo, b"x")
    assert media.availability_map(db, [files["Bravo"]]) == {files["Bravo"]: "cached"}
    listed = admin.get(f"{API}/tracks", params={"ids": [library["Alpha"], library["Bravo"]]}).json()["items"]
    assert {t["title"]: t["availability"] for t in listed} == {"Alpha": "available", "Bravo": "cached"}
    album = admin.get(f"{API}/albums/{listed[0]['album']['id']}").json()
    assert [t["availability"] for t in album["tracks"]] == ["available"]


def test_local_only_track_lists_cost_no_extra_queries(
    admin: ApiClient, library: dict[str, str], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.api.v1 import _tracks
    from sonara.db.session import get_engine

    playlist = admin.post(
        f"{API}/playlists", json={"name": "Mix", "track_ids": list(library.values())}
    ).json()
    url = f"{API}/playlists/{playlist['id']}/entries"
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    def queries() -> tuple[int, dict[str, Any]]:
        statements.clear()
        event.listen(get_engine(), "before_cursor_execute", count)
        try:
            r = admin.get(url)
        finally:
            event.remove(get_engine(), "before_cursor_execute", count)
        assert r.status_code == 200
        return len(statements), r.json()

    queries()  # warm up (settings, the remote-location flag)
    with_check, body = queries()
    assert all("availability" not in e["track"] for e in body["items"])  # left out on local-only servers
    monkeypatch.setattr(_tracks, "_availability", lambda db, tracks: {})
    before = queries()[0]
    assert with_check == before  # the cached flag answers without a query
    media.invalidate_remote_flag()
    monkeypatch.undo()
    assert queries()[0] <= before + 1  # at most the one cheap check, every 30 seconds


# --- media origins and the direct playback check ------------------------------------------------------------------


def test_media_origins_and_direct_check(
    app: Any, admin: ApiClient, cloud: dict[str, Any], db: Session, moto_s3: str, music_dir: Path
) -> None:
    assert admin.get(f"{API}/storage/media-origins").json() == {"origins": []}  # proxied locations need none
    set_location(admin, cloud["location"]["id"], streaming_mode="auto")
    assert admin.get(f"{API}/storage/media-origins").json() == {"origins": [moto_s3]}

    url = f"{API}/storage/locations/{cloud['location']['id']}/direct-check"
    first = admin.post(url)
    assert first.status_code == 200, first.text
    link = first.json()["url"]
    assert first.json()["expires_at"].endswith("Z") and link.startswith(moto_s3)
    wav = httpx.get(link)
    assert wav.status_code == 200 and wav.content[:4] == b"RIFF" and wav.content[8:12] == b"WAVE"
    stored = cloud["client"].get_object(Bucket=cloud["bucket"], Key="lib/.sonara-test/direct-check.wav")
    assert stored["ContentType"] == "audio/wav"
    assert admin.post(url).status_code == 200  # reuses the object

    # read-only without the test object, and a location without temporary links, say why
    read_only = s3_location(admin, moto_s3, mode="read_only")
    r = admin.post(f"{API}/storage/locations/{read_only['location']['id']}/direct-check")
    assert r.status_code == 409 and "read-only" in r.json()["error"]["message"]
    from tests.storage_helpers import create_local_location

    folder = music_dir / "general"
    folder.mkdir()
    local = create_local_location(admin, str(folder))
    r = admin.post(f"{API}/storage/locations/{local['id']}/direct-check")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_supported"
    listener = make_user(app, admin, db, "listener")
    assert listener.post(url).status_code == 403
    assert listener.get(f"{API}/storage/media-origins").json() == {"origins": [moto_s3]}


# --- videos ---------------------------------------------------------------------------------------------------------


def test_a_remote_video_streams_proxied_or_direct(
    admin: ApiClient, cloud: dict[str, Any], db: Session, presigns: list[str]
) -> None:
    data = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 64
    cloud["client"].put_object(Bucket=cloud["bucket"], Key="lib/videos/clip.mp4", Body=data)
    video = MusicVideo(title="Clip", source_kind="local", source_ref=f"file:{uuid.uuid4().hex}")
    db.add(video)
    db.flush()
    db.add(VideoFile(video_id=video.id, relative_path="videos/clip.mp4", size_bytes=len(data), mtime=utcnow(),
                     container="mp4", video_codec="h264", audio_codec="aac", status="present",
                     storage_location_id=uuid.UUID(cloud["location"]["id"])))  # fmt: skip
    db.commit()
    url = f"{API}/videos/{video.id}/stream"
    full = admin.get(url)
    assert full.status_code == 200 and full.content == data and full.headers["content-type"] == "video/mp4"
    part = admin.get(url, headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and part.content == data[:10]
    set_location(admin, cloud["location"]["id"], streaming_mode="direct")
    r = admin.get(url, follow_redirects=False)
    assert r.status_code == 307 and presigns == ["videos/clip.mp4"]
    assert httpx.get(r.headers["location"]).content == data
    assert admin.get(url, params={"proxy": 1}).content == data
    cloud["client"].delete_object(Bucket=cloud["bucket"], Key="lib/videos/clip.mp4")
    gone = admin.get(url, params={"proxy": 1})
    assert gone.status_code == 503 and gone.json()["error"]["details"]["reason"] == "missing"


def test_a_remote_video_is_converted_from_a_staged_copy(
    admin: ApiClient, cloud: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch,
    dispatched: list[tuple[str, dict[str, Any]]],
) -> None:  # fmt: skip
    from sonara.services.videos import media as video_media
    from sonara.services.videos import service as videos

    data = bytes(range(256)) * 16
    cloud["client"].put_object(Bucket=cloud["bucket"], Key="lib/videos/live.mkv", Body=data)
    video = MusicVideo(title="Live", source_kind="local", source_ref=f"file:{uuid.uuid4().hex}")
    db.add(video)
    db.flush()
    db.add(VideoFile(video_id=video.id, relative_path="videos/live.mkv", size_bytes=len(data), mtime=utcnow(),
                     container="matroska", video_codec="hevc", audio_codec="opus", status="present",
                     storage_location_id=uuid.UUID(cloud["location"]["id"])))  # fmt: skip
    db.commit()
    seen: list[bytes] = []

    def convert(source: Path, target: Path, **_: Any) -> None:
        seen.append(source.read_bytes())
        assert config.staging_dir() in source.parents
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"converted")

    monkeypatch.setattr(video_media, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(video_media, "transcode", convert)
    url = f"{API}/videos/{video.id}/stream"
    assert admin.get(url).status_code == 202
    assert ("videos.transcode", {"video_id": str(video.id), "quality": "original"}) in dispatched
    assert videos.run_transcode(video.id, "original") == "ready"
    assert seen == [data] and not any(config.staging_dir().iterdir())
    r = admin.get(url, headers={"Range": "bytes=0-2"})
    assert r.status_code == 206 and r.content == b"con"
