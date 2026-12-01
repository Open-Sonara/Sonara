"""Sonara Storage: the local cache of remote media (contract §8): downloads, lookups and their counts, freshness,
eviction (LRU, LFU, pins, free space, expiry), restart reconcile, concurrency, prefetch policies, outages, the
threshold event, cache-on-play, and the cache API."""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import (
    Album,
    Artist,
    Artwork,
    AudioFile,
    CacheEntry,
    CachePolicy,
    Favorite,
    LibraryRoot,
    Notification,
    Playlist,
    PlaylistEntry,
    StorageLocation,
    Track,
    TrackArtist,
    User,
    UserTrackStatistics,
)
from sonara.services.settings import put_group
from sonara.services.storage import cache, config, media, usage
from tests.helpers import complete_setup, login
from tests.storage_helpers import create_local_location, create_s3_provider, s3_client, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1/storage/cache"
GB = 1024**3


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _plenty_of_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests decide how much disk is free (the real disk could be nearly full)."""
    monkeypatch.setattr(cache, "disk_free", lambda: 500 * GB)


def remote_root(db: Session, location_id: str, *, name: str = "Cloud") -> LibraryRoot:
    location = db.get(StorageLocation, uuid.UUID(location_id))
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(name=name, path=media.remote_root_path(location.id), read_only=False, managed=False,
                       storage_location_id=location.id)  # fmt: skip
    db.add(root)
    db.commit()
    return root


def make_cloud(admin: Any, endpoint: str, db: Session, **fields: Any) -> dict[str, Any]:
    provider = create_s3_provider(admin, endpoint, max_attempts=1, connect_timeout_s=1, read_timeout_s=2)
    made = s3_location(admin, endpoint, prefix="library", provider=provider, **fields)
    made["root"] = remote_root(db, made["location"]["id"], name=f"Cloud {uuid.uuid4().hex[:6]}")
    made["client"] = s3_client(endpoint)
    made["location_id"] = uuid.UUID(made["location"]["id"])
    return made


@pytest.fixture
def cloud(admin: Any, moto_s3: str, db: Session) -> dict[str, Any]:
    return make_cloud(admin, moto_s3, db)


def put_object(cloud: dict[str, Any], key: str, data: bytes) -> str:
    cloud["client"].put_object(Bucket=cloud["bucket"], Key=f"library/{key}", Body=data)
    head = cloud["client"].head_object(Bucket=cloud["bucket"], Key=f"library/{key}")
    return str(head["ETag"]).strip('"')


def remote_audio(db: Session, cloud: dict[str, Any], key: str, data: bytes | None = None, *,
                 track: Track | None = None) -> AudioFile:  # fmt: skip
    data = data if data is not None else os.urandom(4096)
    etag = put_object(cloud, key, data)
    audio = AudioFile(library_root_id=cloud["root"].id, relative_path=key, size_bytes=len(data), mtime=utcnow(),
                      codec="mp3", container="mp3", object_etag=etag, content_hash=hashlib.sha256(data).digest(),
                      track_id=track.id if track else None)  # fmt: skip
    db.add(audio)
    db.flush()
    if track is not None:
        track.primary_audio_file_id = audio.id
    db.commit()
    db.refresh(audio)
    return audio


def make_album(db: Session, title: str, artist: Artist | None = None) -> Album:
    if artist is None:
        artist = Artist(name=f"Artist of {title}", sort_name=title, name_normalized=title.lower())
        db.add(artist)
        db.flush()
    album = Album(title=title, title_normalized=title.lower(), album_artist_id=artist.id)
    db.add(album)
    db.commit()
    return album


def make_track(db: Session, title: str, *, album: Album | None = None, artist: Artist | None = None) -> Track:
    track = Track(title=title, title_normalized=title.lower(), album_id=album.id if album else None,
                  search_text=title.lower())  # fmt: skip
    db.add(track)
    db.flush()
    if artist is not None:
        db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    db.commit()
    return track


def remote_track(db: Session, cloud: dict[str, Any], title: str, **kw: Any) -> tuple[Track, AudioFile]:
    track = make_track(db, title, album=kw.pop("album", None), artist=kw.pop("artist", None))
    audio = remote_audio(db, cloud, f"{title}.mp3", kw.pop("data", None), track=track)
    return track, audio


def cache_settings(db: Session, **values: Any) -> None:
    current = cache.settings(db).model_dump()
    put_group(db, "storage_cache", {**current, **values})
    db.commit()
    cache.invalidate_settings()


def run_queued(dispatched: list[tuple[str, dict[str, Any]]]) -> list[str]:
    outcomes = []
    for name, kwargs in list(dispatched):
        if name == "storage.cache_fetch":
            outcomes.append(
                cache.run_fetch(kwargs["asset_type"], uuid.UUID(kwargs["asset_id"]), kwargs["reason"])
            )
    dispatched.clear()
    return outcomes


def fetches(dispatched: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [kw["asset_id"] for name, kw in dispatched if name == "storage.cache_fetch"]


# --- remote assets: ensure, lookup and counts ---------------------------------------------------------------------


def test_ensure_downloads_and_lookup_counts_hits_and_misses(cloud: dict[str, Any], db: Session) -> None:
    data = os.urandom(10_000)
    audio = remote_audio(db, cloud, "Artist/Song.mp3", data)
    location_id = cloud["location_id"]
    assert cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) is None  # a miss
    entry = cache.ensure(db, audio, reason="transcode", wait=True)
    assert entry is not None and entry.state == "ready" and entry.size_bytes == len(data)
    assert entry.source_etag == audio.object_etag and entry.source_location_id == location_id
    assert entry.relative_path == f"audio/{audio.id.hex[-2:]}/{audio.id}.mp3"
    path = cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag)
    assert path is not None and path.read_bytes() == data
    assert path.is_relative_to(config.cache_dir())
    assert (
        cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) == path
    )  # same window: counted once
    counts = usage.pending(location_id)
    assert counts.get("cache_hits") == 1 and counts.get("cache_misses") == 1
    # media reads it from the cache, before the primary
    found = media.copies(db, audio)
    assert [c.role for c in found] == ["cache", "primary"] and found[0].local_path == path
    with media.local_file(db, audio, purpose="stream") as local:
        assert local == path
    # accesses are buffered, then written to the entry
    assert cache.flush_access(db) == 1
    db.commit()
    db.refresh(entry)
    assert entry.hits == 1 and entry.last_access_at is not None
    assert entry.expires_at is not None and entry.expires_at > utcnow() + timedelta(days=29)
    # ensure again: the ready entry, no second download
    downloaded = usage.pending(location_id).get("downloaded_bytes")
    again = cache.ensure(db, audio, reason="transcode", wait=True)
    assert again is not None and again.id == entry.id
    assert usage.pending(location_id).get("downloaded_bytes") == downloaded


def test_queued_ensure_and_the_fetch_task(cloud: dict[str, Any], db: Session,
                                          dispatched: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    audio = remote_audio(db, cloud, "queued.mp3")
    entry = cache.ensure(db, audio, reason="played", wait=False)
    assert entry is not None and entry.state == "downloading"
    db.commit()
    assert fetches(dispatched) == [str(audio.id)]
    assert cache.ensure(db, audio, reason="played", wait=False) is not None  # already queued: not sent again
    db.commit()
    assert len(fetches(dispatched)) == 1
    assert run_queued(dispatched) == ["done"]
    db.expire_all()
    assert cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) is not None
    # "played" counts against the background budget; transcoding wouldn't
    assert usage.fetched_today(cloud["location_id"]) == audio.size_bytes


def test_fetch_waits_for_a_free_download_slot(cloud: dict[str, Any], db: Session) -> None:
    cache_settings(db, max_concurrent_downloads=1)
    audio = remote_audio(db, cloud, "slot.mp3")
    cache.ensure(db, audio, reason="played", wait=False)
    db.commit()
    busy = cache._acquire_slot(1)
    assert busy is not None
    assert cache.run_fetch("audio", audio.id, "played") == "busy"
    cache._release_slot(busy)
    assert cache.run_fetch("audio", audio.id, "played") == "done"
    assert 15 <= cache.retry_delay(0) <= 30 and cache.retry_delay(10) <= 315


def test_refusals(cloud: dict[str, Any], db: Session, music_dir: Path, admin: Any) -> None:
    big = remote_audio(db, cloud, "big.mp3", os.urandom(2 * 1024 * 1024 + 10))
    cache_settings(db, max_item_mb=1)
    assert cache.ensure(db, big, reason="transcode", wait=True) is None  # larger than max_item_mb
    assert cache.ensure(db, big, reason="played", wait=False) is None
    cache_settings(db, max_item_mb=2048, enabled=False)
    small = remote_audio(db, cloud, "small.mp3")
    assert cache.ensure(db, small, reason="transcode", wait=True) is None  # the cache is off
    cache_settings(db, enabled=True)
    # analysis reads are kept only for locations whose policy is "always"
    assert cache.ensure(db, small, reason="analysis", wait=True) is None
    # a local file is never cached
    (music_dir / "local.mp3").write_bytes(b"x" * 100)
    r = admin.post("/api/v1/library/roots", json={"name": "Local", "path": str(music_dir), "enabled": False})
    assert r.status_code == 201, r.text
    local = AudioFile(library_root_id=uuid.UUID(r.json()["id"]), relative_path="local.mp3", size_bytes=100,
                      mtime=utcnow(), codec="mp3", container="mp3")  # fmt: skip
    db.add(local)
    db.commit()
    assert cache.ensure(db, local, reason="transcode", wait=True) is None
    assert db.scalar(select(CacheEntry).where(CacheEntry.asset_id == local.id)) is None


def test_wants_cache(cloud: dict[str, Any], db: Session, admin: Any, music_dir: Path) -> None:
    location = db.get(StorageLocation, cloud["location_id"])
    assert location is not None
    assert cache.wants_cache(db, location)  # default + cache_on_play
    cache_settings(db, cache_on_play=False)
    assert not cache.wants_cache(db, location)
    location.cache_policy = "always"
    assert cache.wants_cache(db, location)
    location.cache_policy = "never"
    cache_settings(db, cache_on_play=True)
    assert not cache.wants_cache(db, location)
    local = create_local_location(admin, str(music_dir))
    local_row = db.get(StorageLocation, uuid.UUID(local["id"]))
    assert local_row is not None and not cache.wants_cache(db, local_row)


# --- source changes -----------------------------------------------------------------------------------------------


def test_a_changed_etag_misses_and_invalidate_removes_the_file(
    cloud: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    audio = remote_audio(db, cloud, "changing.mp3")
    entry = cache.ensure(db, audio, reason="transcode", wait=True)
    assert entry is not None
    path = cache.path_of(entry)
    assert path is not None and path.is_file()
    # the object is replaced at the provider; a rescan records its new ETag
    new_data = os.urandom(5000)
    audio.object_etag = put_object(cloud, "changing.mp3", new_data)
    audio.size_bytes = len(new_data)
    audio.content_hash = None
    db.commit()
    assert cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) is None  # stale: never served
    assert [c.role for c in media.copies(db, audio)] == ["primary"]
    cache.invalidate(db, "audio", audio.id)
    db.commit()
    assert not path.exists()
    assert db.scalar(select(CacheEntry).where(CacheEntry.asset_id == audio.id)) is None
    # downloaded again: the new bytes
    entry = cache.ensure(db, audio, reason="transcode", wait=True)
    assert entry is not None
    fresh = cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag)
    assert fresh is not None and fresh.read_bytes() == new_data
    # a pinned file stays pinned and is fetched again
    entry.pinned = True
    db.commit()
    cache.invalidate(db, "audio", audio.id)
    db.commit()
    row = db.scalar(select(CacheEntry).where(CacheEntry.asset_id == audio.id))
    assert row is not None and row.pinned and row.state == "downloading"
    assert fetches(dispatched) == [str(audio.id)]
    assert run_queued(dispatched) == ["done"]


def test_an_object_changed_since_the_scan_isnt_cached(cloud: dict[str, Any], db: Session) -> None:
    audio = remote_audio(db, cloud, "drift.mp3", b"a" * 3000)
    put_object(cloud, "drift.mp3", b"b" * 3000)  # changed at the provider; the library doesn't know yet
    assert cache.ensure(db, audio, reason="transcode", wait=True) is None
    row = db.scalar(select(CacheEntry).where(CacheEntry.asset_id == audio.id))
    assert row is not None and row.state == "failed"


def test_reconcile_drops_entries_whose_source_changed(cloud: dict[str, Any], db: Session) -> None:
    audio = remote_audio(db, cloud, "stale.mp3")
    entry = cache.ensure(db, audio, reason="transcode", wait=True)
    assert entry is not None
    path = cache.path_of(entry)
    audio.object_etag = "something-else"
    db.commit()
    counts = cache.reconcile(db)
    db.commit()
    assert counts["stale"] == 1
    assert path is not None and not path.exists()
    assert db.scalar(select(CacheEntry).where(CacheEntry.asset_id == audio.id)) is None


# --- eviction -----------------------------------------------------------------------------------------------------


def fake_entry(db: Session, location_id: uuid.UUID, size: int, *, minutes_ago: int = 0, hits: int = 0,
               pinned: bool = False, policy_id: uuid.UUID | None = None, expires_in: timedelta | None = None,
               asset_type: str = "audio") -> CacheEntry:  # fmt: skip
    asset_id = uuid.uuid4()
    rel = cache.relative_path(asset_type, asset_id, "x.mp3")
    path = config.cache_dir() / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)
    now = utcnow()
    entry = CacheEntry(asset_type=asset_type, asset_id=asset_id, source_location_id=location_id, source_key="x.mp3",
                       relative_path=rel, size_bytes=size, state="ready", pinned=pinned, hits=hits,
                       last_access_at=now - timedelta(minutes=minutes_ago), policy_id=policy_id, reason="played",
                       expires_at=now + expires_in if expires_in is not None else None)  # fmt: skip
    db.add(entry)
    db.commit()
    return entry


def remaining(db: Session) -> set[uuid.UUID]:
    db.expire_all()
    return set(db.scalars(select(CacheEntry.id)))


@pytest.fixture
def place(admin: Any, music_dir: Path, db: Session) -> uuid.UUID:
    """A location for fake entries (eviction doesn't read sources)."""
    return uuid.UUID(create_local_location(admin, str(music_dir))["id"])


def test_lru_evicts_the_least_recently_used(place: uuid.UUID, db: Session) -> None:
    cache_settings(db, max_size_gb=250 / GB, min_free_gb=0, eviction="lru")
    old = fake_entry(db, place, 100, minutes_ago=30, hits=9)
    mid = fake_entry(db, place, 100, minutes_ago=20, hits=1)
    new = fake_entry(db, place, 100, minutes_ago=10, hits=5)
    result = cache.evict(db)
    db.commit()
    assert result == cache.EvictionResult(evicted=1, freed_bytes=100)
    assert remaining(db) == {mid.id, new.id}
    assert not (config.cache_dir() / old.relative_path).exists()
    # room for 100 more bytes
    assert cache.evict(db, needed_bytes=100).evicted == 1
    db.commit()
    assert remaining(db) == {new.id}


def test_lfu_evicts_the_least_often_used_ties_by_recency(place: uuid.UUID, db: Session) -> None:
    cache_settings(db, max_size_gb=250 / GB, min_free_gb=0, eviction="lfu")
    a = fake_entry(db, place, 100, minutes_ago=30, hits=9)
    b = fake_entry(db, place, 100, minutes_ago=5, hits=1)
    c = fake_entry(db, place, 100, minutes_ago=50, hits=1)
    assert cache.evict(db).evicted == 1
    db.commit()
    assert remaining(db) == {a.id, b.id}  # c: as rarely used as b, and longer ago
    del c


def test_pinned_entries_survive_eviction(place: uuid.UUID, db: Session) -> None:
    cache_settings(db, max_size_gb=50 / GB, min_free_gb=0)
    pinned = fake_entry(db, place, 100, minutes_ago=60, pinned=True)
    plain = fake_entry(db, place, 100, minutes_ago=1)
    result = cache.evict(db)
    db.commit()
    assert result.evicted == 1 and remaining(db) == {pinned.id}
    assert (config.cache_dir() / pinned.relative_path).is_file()
    assert cache.evict(db, include_pinned=True).evicted == 1
    db.commit()
    assert remaining(db) == set()
    del plain


def test_min_free_gb_is_honoured(place: uuid.UUID, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_settings(db, max_size_gb=100, min_free_gb=1, eviction="lru")
    a = fake_entry(db, place, 100, minutes_ago=30)
    b = fake_entry(db, place, 100, minutes_ago=20)
    c = fake_entry(db, place, 100, minutes_ago=10)
    monkeypatch.setattr(cache, "disk_free", lambda: GB - 150)  # 150 bytes short of the minimum
    assert cache.evict(db).freed_bytes == 200
    db.commit()
    assert remaining(db) == {c.id}
    del a, b


def test_expired_entries_go_first_and_policy_files_last(place: uuid.UUID, db: Session) -> None:
    cache_settings(db, max_size_gb=1, min_free_gb=0)
    expired = fake_entry(db, place, 100, expires_in=timedelta(minutes=-1))
    pinned_expired = fake_entry(db, place, 100, expires_in=timedelta(minutes=-1), pinned=True)
    fine = fake_entry(db, place, 100, expires_in=timedelta(days=3))
    assert cache.evict(db).evicted == 1  # nothing else needs room
    db.commit()
    assert remaining(db) == {pinned_expired.id, fine.id}
    del expired
    # an older file a policy keeps outlasts a newer one nobody asked for
    policy = CachePolicy(kind="favorites", params={})
    db.add(policy)
    db.commit()
    kept = fake_entry(db, place, 100, minutes_ago=600, policy_id=policy.id)
    cache_settings(db, max_size_gb=250 / GB)
    assert cache.evict(db).evicted == 1
    db.commit()
    assert remaining(db) == {pinned_expired.id, kept.id}


def test_an_expired_copy_is_still_served_while_its_source_is_down(cloud: dict[str, Any], db: Session) -> None:
    audio = remote_audio(db, cloud, "old.mp3")
    entry = cache.ensure(db, audio, reason="transcode", wait=True)
    assert entry is not None
    entry.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) is None
    location = db.get(StorageLocation, cloud["location_id"])
    assert location is not None
    location.health_status = "unavailable"
    db.commit()
    assert cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) is not None


def test_ensure_makes_room_but_never_removes_pins(cloud: dict[str, Any], db: Session) -> None:
    location_id = cloud["location_id"]
    cache_settings(db, max_size_gb=6000 / GB, min_free_gb=0)
    pinned = fake_entry(db, location_id, 3000, pinned=True)
    plain = fake_entry(db, location_id, 2000, minutes_ago=5)
    audio = remote_audio(db, cloud, "room.mp3", os.urandom(2500))
    assert cache.ensure(db, audio, reason="transcode", wait=True) is not None  # the plain entry made room
    assert remaining(db) == {
        pinned.id,
        db.scalar(select(CacheEntry.id).where(CacheEntry.asset_id == audio.id)),
    }
    other = remote_audio(db, cloud, "noroom.mp3", os.urandom(4000))
    assert cache.ensure(db, other, reason="transcode", wait=True) is None  # only pins left to remove
    del plain


# --- restart reconcile --------------------------------------------------------------------------------------------


def test_reconcile_after_a_restart(cloud: dict[str, Any], db: Session, tmp_path: Path,
                                   dispatched: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    root = config.cache_dir()
    place = cloud["location_id"]
    entries = []
    for name in ("kept", "lost", "lost-pinned"):
        audio = remote_audio(db, cloud, f"{name}.mp3")
        entry = cache.ensure(db, audio, reason="transcode", wait=True)
        assert entry is not None
        entries.append(entry)
    kept, lost, lost_pinned = entries
    lost_pinned.pinned = True
    db.commit()
    (root / lost.relative_path).unlink()
    (root / lost_pinned.relative_path).unlink()
    orphan = root / "audio" / "zz" / "orphan.mp3"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan")
    young = root / "audio" / "zz" / "young.mp3"
    young.write_bytes(b"just written")
    old = time.time() - 3600
    os.utime(orphan, (old, old))
    outside = config.staging_dir() / "keep-me.bin"  # next to the cache, not in it
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(b"not the cache's")
    os.utime(outside, (old, old))
    target = tmp_path / "elsewhere.bin"
    target.write_bytes(b"elsewhere")
    link: Path | None = root / "audio" / "zz" / "link.bin"
    try:
        assert link is not None
        link.symlink_to(target)
        os.utime(link, (old, old), follow_symlinks=False)
    except (OSError, NotImplementedError):
        link = None  # symbolic links need a privilege on Windows
    # a download whose worker died, and one still running (its lock is alive)
    dead_audio = remote_audio(db, cloud, "dead.mp3")
    running_audio = remote_audio(db, cloud, "running.mp3")
    long_ago = utcnow() - timedelta(hours=7)
    dead = CacheEntry(asset_type="audio", asset_id=dead_audio.id, source_location_id=place, source_key="dead.mp3",
                      relative_path=cache.relative_path("audio", dead_audio.id, "dead.mp3"), size_bytes=5,
                      state="downloading", created_at=long_ago)  # fmt: skip
    running = CacheEntry(asset_type="audio", asset_id=running_audio.id, source_location_id=place,
                         source_key="running.mp3", size_bytes=5, state="downloading", created_at=long_ago,
                         relative_path=cache.relative_path("audio", running_audio.id, "running.mp3"))  # fmt: skip
    db.add_all([dead, running])
    db.commit()
    part = root / (running.relative_path + ".part")
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"half")
    os.utime(part, (old, old))
    get_redis().set(f"storage:cache:lock:audio:{running.asset_id}", "token", ex=60)
    counts = cache.reconcile(db)
    db.commit()
    assert counts["missing"] == 2 and counts["reset"] == 1 and counts["orphans"] >= 1
    ids = remaining(db)
    assert kept.id in ids and lost.id not in ids and lost_pinned.id in ids
    db.refresh(lost_pinned)
    assert lost_pinned.state == "downloading" and str(lost_pinned.asset_id) in fetches(dispatched)
    db.refresh(dead)
    db.refresh(running)
    assert dead.state == "failed" and running.state == "downloading"
    assert not orphan.exists() and young.exists() and part.exists()
    assert outside.exists() and target.exists()
    if link is not None:
        assert not link.exists() and not link.is_symlink()
    assert (root / kept.relative_path).is_file()
    outside.unlink()
    # the entry of a file that no longer exists is dropped
    kept_audio = db.get(AudioFile, kept.asset_id)
    assert kept_audio is not None
    db.delete(kept_audio)
    db.commit()
    assert cache.reconcile(db)["stale"] == 1
    db.commit()
    assert kept.id not in remaining(db)
    assert not (root / kept.relative_path).exists()


def test_the_cache_folder_is_never_a_library(admin: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services import library_roots

    settings = get_settings()
    cache_dir = config.cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(library_roots, "allowed_bases", lambda: [*settings.library_bases, settings.data_dir])
    for path in (cache_dir, settings.resolved_cache_dir, settings.data_dir):
        r = admin.post("/api/v1/library/roots", json={"name": f"Cache {uuid.uuid4().hex[:6]}", "path": str(path),
                                                       "enabled": False})  # fmt: skip
        assert r.status_code == 422, (path, r.text)
        assert "caches" in r.text


# --- concurrency --------------------------------------------------------------------------------------------------


def test_two_concurrent_ensures_download_once(cloud: dict[str, Any], db: Session,
                                              monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    audio = remote_audio(db, cloud, "together.mp3", os.urandom(50_000))
    calls: list[int] = []
    real = cache._download

    def slow(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        time.sleep(0.5)
        return real(*args, **kwargs)

    monkeypatch.setattr(cache, "_download", slow)
    results: list[CacheEntry | None] = []
    errors: list[BaseException] = []

    def worker() -> None:
        session = get_sessionmaker()()
        try:
            row = session.get(AudioFile, audio.id)
            assert row is not None
            results.append(cache.ensure(session, row, reason="transcode", wait=True))
            session.commit()
        except BaseException as exc:
            errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors
    assert len(calls) == 1
    assert len(results) == 2 and all(r is not None and r.state == "ready" for r in results)
    assert len({r.id for r in results if r is not None}) == 1


# --- outage -------------------------------------------------------------------------------------------------------


def test_a_cached_track_plays_while_the_provider_is_down(admin: Any, moto_server: Any, db: Session) -> None:
    own = make_cloud(admin, moto_server.endpoint, db)
    data = os.urandom(8000)
    audio = remote_audio(db, own, "Outage/Song.mp3", data)
    assert cache.ensure(db, audio, reason="transcode", wait=True) is not None
    moto_server.stop()  # the provider goes away
    with media.local_file(db, audio, purpose="stream") as path:
        assert path.read_bytes() == data
    location = db.get(StorageLocation, own["location_id"])
    assert location is not None
    location.health_status = "unavailable"
    db.commit()
    assert media.availability(db, audio) == "cached"
    assert cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) is not None
    uncached = AudioFile(library_root_id=own["root"].id, relative_path="Outage/Other.mp3", size_bytes=10,
                         mtime=utcnow(), codec="mp3", container="mp3")  # fmt: skip
    db.add(uncached)
    db.commit()
    with pytest.raises(media.MediaUnavailable), media.local_file(db, uncached, purpose="stream"):
        pass


# --- staging and adoption -----------------------------------------------------------------------------------------


def test_adopt_moves_a_staged_file_into_the_cache(cloud: dict[str, Any], db: Session) -> None:
    data = os.urandom(6000)
    audio = remote_audio(db, cloud, "adopt.mp3", data)
    workdir = config.staging_dir() / uuid.uuid4().hex
    staged = workdir / "adopt.mp3"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(data)
    entry = cache.adopt(db, audio, staged, reason="transcode")
    assert entry is not None and entry.state == "ready" and not staged.exists()
    path = cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag)
    assert path is not None and path.read_bytes() == data
    # a staged file with other bytes isn't adopted
    other = remote_audio(db, cloud, "adopt2.mp3", data)
    staged.write_bytes(os.urandom(6000))
    assert cache.adopt(db, other, staged, reason="transcode") is None and staged.exists()
    shutil.rmtree(workdir)  # the caller removes what wasn't adopted (staging is shared by every test)


def test_local_file_for_analysis_honours_the_cache_policy(cloud: dict[str, Any], db: Session) -> None:
    audio = remote_audio(db, cloud, "analysed.mp3")
    with media.local_file(db, audio, purpose="analysis") as path:
        assert path.is_relative_to(config.staging_dir())
        workdir = path.parent
    assert not workdir.exists()  # the staged file and its folder are gone
    assert db.scalar(select(CacheEntry).where(CacheEntry.asset_id == audio.id)) is None
    location = db.get(StorageLocation, cloud["location_id"])
    assert location is not None
    location.cache_policy = "always"
    db.commit()
    with media.local_file(db, audio, purpose="analysis") as path:
        assert path.is_relative_to(config.cache_dir())
    entry = db.scalar(select(CacheEntry).where(CacheEntry.asset_id == audio.id))
    assert entry is not None and entry.state == "ready" and entry.reason == "analysis"


def test_artwork_on_a_remote_location_is_cached_and_checked(cloud: dict[str, Any], db: Session) -> None:
    data = os.urandom(3000)
    put_object(cloud, "art/cover.jpg", data)
    art = Artwork(sha256=hashlib.sha256(data).digest(), mime_type="image/jpeg", width=10, height=10,
                  storage_path="art/cover.jpg", storage_location_id=cloud["location_id"], source="embedded")  # fmt: skip
    db.add(art)
    db.commit()
    entry = cache.ensure(db, art, reason="stream", wait=True)
    assert entry is not None and entry.asset_type == "artwork"
    path = cache.lookup(db, "artwork", art.id)
    assert path is not None and path.read_bytes() == data and path.suffix == ".jpg"
    bad = Artwork(sha256=hashlib.sha256(b"other").digest(), mime_type="image/jpeg", width=10, height=10,
                  storage_path="art/cover.jpg", storage_location_id=cloud["location_id"], source="embedded")  # fmt: skip
    db.add(bad)
    db.commit()
    assert cache.ensure(db, bad, reason="stream", wait=True) is None  # the SHA-256 doesn't match


# --- prefetch -----------------------------------------------------------------------------------------------------


def admin_user(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def test_prefetch_policies_for_a_playlist_favorites_and_recent(
    cloud: dict[str, Any], db: Session, admin: Any, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    me = admin_user(db)
    a_track, a = remote_track(db, cloud, "Alpha")
    b_track, b = remote_track(db, cloud, "Bravo")
    c_track, c = remote_track(db, cloud, "Charlie")
    d_track, d = remote_track(db, cloud, "Delta")
    playlist = Playlist(owner_id=me.id, name="Road trip", position="a0")
    db.add(playlist)
    db.flush()
    db.add_all([PlaylistEntry(playlist_id=playlist.id, track_id=a_track.id, position="a0"),
                PlaylistEntry(playlist_id=playlist.id, track_id=b_track.id, position="a1")])  # fmt: skip
    db.add(Favorite(user_id=me.id, entity_type="track", entity_id=c_track.id))
    db.add(UserTrackStatistics(user_id=me.id, track_id=d_track.id, play_count=3, last_played_at=utcnow()))
    db.add(UserTrackStatistics(user_id=me.id, track_id=b_track.id, play_count=1,
                               last_played_at=utcnow() - timedelta(days=60)))  # fmt: skip
    db.commit()
    for body in ({"kind": "playlist", "target_id": str(playlist.id), "priority": 10},
                 {"kind": "favorites", "params": {"user_id": str(me.id)}, "priority": 20},
                 {"kind": "recent", "params": {"days": 7, "limit": 5}, "priority": 30}):  # fmt: skip
        r = admin.post(f"{API}/policies", json=body)
        assert r.status_code == 201, r.text
    queued = cache.prefetch(db)
    db.commit()
    assert queued == 4
    assert set(fetches(dispatched)) == {str(a.id), str(b.id), str(c.id), str(d.id)}
    assert run_queued(dispatched) == ["done"] * 4
    rows = {r.asset_id: r for r in db.scalars(select(CacheEntry))}
    assert rows[a.id].reason == "prefetch:playlist" and rows[c.id].reason == "prefetch:favorites"
    assert rows[d.id].reason == "prefetch:recent" and all(r.state == "ready" for r in rows.values())
    # a second run queues nothing new and marks what it keeps
    assert cache.prefetch(db) == 0
    db.commit()
    db.expire_all()
    assert all(r.policy_id is not None for r in db.scalars(select(CacheEntry)))
    assert fetches(dispatched) == []


def test_prefetch_respects_limits_room_and_budget(
    cloud: dict[str, Any], db: Session, admin: Any, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    me = admin_user(db)
    album = make_album(db, "Big Album")
    tracks = [remote_track(db, cloud, f"Song {i}", album=album, data=os.urandom(1000)) for i in range(4)]
    for i, (track, _audio) in enumerate(tracks):
        track.track_number = i + 1
    db.commit()
    r = admin.post(
        f"{API}/policies", json={"kind": "album", "target_id": str(album.id), "params": {"limit": 3}}
    )
    assert r.status_code == 201, r.text
    policy_id = r.json()["id"]
    # the budget is spent: nothing is queued
    usage.add_fetched(cloud["location_id"], 50 * GB)
    assert cache.prefetch(db) == 0
    get_redis().flushall()
    # the limit: three of the four
    assert cache.prefetch(db) == 3
    db.commit()
    assert set(fetches(dispatched)) == {str(t[1].id) for t in tracks[:3]}
    dispatched.clear()
    db.execute(CacheEntry.__table__.delete())
    db.commit()
    # room for two (the cache stops when it's full of what higher priorities and pins want)
    cache_settings(db, max_size_gb=2500 / GB, min_free_gb=0)
    assert cache.prefetch(db) == 2
    db.commit()
    assert set(fetches(dispatched)) == {str(t[1].id) for t in tracks[:2]}
    # a disabled policy prefetches nothing
    assert admin.patch(f"{API}/policies/{policy_id}", json={"enabled": False}).status_code == 200
    db.execute(CacheEntry.__table__.delete())
    db.commit()
    dispatched.clear()
    assert cache.prefetch(db) == 0
    del me


def test_maintenance_task(
    cloud: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    from sonara.services import scheduling
    from sonara.worker import tasks

    scheduling.ensure_system_schedules(db)
    db.commit()
    audio = remote_audio(db, cloud, "pinned-later.mp3")
    db.add(CacheEntry(asset_type="audio", asset_id=audio.id, source_location_id=cloud["location_id"],
                      source_key=audio.relative_path, relative_path=cache.relative_path("audio", audio.id, "a.mp3"),
                      state="failed", pinned=True, reason="pinned"))  # fmt: skip
    db.commit()
    counts = tasks.storage_cache_maintain()
    assert counts["requeued"] == 1 and "prefetched" in counts
    assert fetches(dispatched) == [str(audio.id)]
    from sonara.models import ScheduledTask

    row = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == "storage.cache_maintain"))
    assert row is not None and row.interval_seconds == 3600
    db.refresh(row)
    assert row.last_status == "succeeded"


# --- threshold ----------------------------------------------------------------------------------------------------


def test_the_threshold_event_fires_once_per_crossing(place: uuid.UUID, db: Session, admin: Any,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services import hooks

    emitted: list[dict[str, Any]] = []
    real = hooks.emit

    def spy(db: Session, event_type: str, payload: dict[str, Any], **kw: Any) -> int:
        if event_type == "storage.cache_threshold_reached":
            emitted.append(payload)
        return real(db, event_type, payload, **kw)

    monkeypatch.setattr(hooks, "emit", spy)
    cache_settings(db, max_size_gb=1000 / GB, min_free_gb=0)
    first = fake_entry(db, place, 500)
    assert not cache.check_threshold(db)
    second = fake_entry(db, place, 450)  # 95%
    assert cache.check_threshold(db)
    assert not cache.check_threshold(db)  # still over: once per crossing
    db.commit()
    assert emitted == [{"used_bytes": 950, "max_bytes": 1000, "percent": 95.0, "free_bytes": 500 * GB}]
    assert db.scalar(select(Notification).where(Notification.title == "The storage cache is almost full"))
    db.delete(db.get(CacheEntry, second.id))
    db.commit()
    fake_entry(db, place, 350)  # 85%: under 90 but not under 80 → not re-armed
    assert not cache.check_threshold(db)
    fake_entry(db, place, 100)  # 95% again, still not re-armed
    assert not cache.check_threshold(db)
    for row in db.scalars(select(CacheEntry).where(CacheEntry.id != first.id)):
        db.delete(row)
    db.commit()
    assert not cache.check_threshold(db)  # 50%: re-armed
    fake_entry(db, place, 450)
    assert cache.check_threshold(db)
    assert len(emitted) == 2
    # free disk below min_free_gb counts as a crossing too
    get_redis().delete("storage:cache:threshold")
    db.execute(CacheEntry.__table__.delete())
    db.commit()
    cache_settings(db, max_size_gb=1, min_free_gb=1)
    monkeypatch.setattr(cache, "disk_free", lambda: GB // 2)
    assert cache.check_threshold(db)


# --- cache on play ------------------------------------------------------------------------------------------------


def test_playing_a_remote_track_queues_it_and_records_access(
    cloud: dict[str, Any], db: Session, admin: Any, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    track, audio = remote_track(db, cloud, "Played")

    def play(played_ms: int = 31_000) -> None:
        """A play's start, then its progress past the counting threshold (30 seconds)."""
        event_id, started = uuid.uuid4().hex, (utcnow() - timedelta(minutes=2)).isoformat()
        for ms in sorted({0, played_ms}):
            r = admin.post("/api/v1/playback/events", json={"client_event_id": event_id, "track_id": str(track.id),
                                                            "started_at": started, "played_ms": ms, "final": False})  # fmt: skip
            assert r.status_code == 200, r.text

    play(played_ms=0)  # Phase 34: starting playback doesn't download the file (a skip would waste it)
    assert fetches(dispatched) == []
    play()  # the play counts: now it's kept
    assert fetches(dispatched) == [str(audio.id)]
    play()  # within ten minutes: not queued again
    assert len(fetches(dispatched)) == 1
    assert run_queued(dispatched) == ["done"]
    cache.forget()
    get_redis().delete(f"storage:cache:seen:access:audio:{audio.id}")
    play()
    assert cache.flush_access(db) == 1
    db.commit()
    entry = db.scalar(select(CacheEntry).where(CacheEntry.asset_id == audio.id))
    assert (
        entry is not None and entry.hits == 2 and entry.reason == "played"
    )  # the play while queued, and this one
    # cache_on_play off: nothing is queued
    other_track, _other = remote_track(db, cloud, "Not kept")
    cache_settings(db, cache_on_play=False)
    r = admin.post("/api/v1/playback/events", json={"client_event_id": uuid.uuid4().hex,
                                                    "track_id": str(other_track.id),
                                                    "started_at": (utcnow() - timedelta(minutes=2)).isoformat(),
                                                    "played_ms": 31_000, "final": False})  # fmt: skip
    assert r.status_code == 200
    assert fetches(dispatched) == []


def test_direct_streaming_locations_arent_cached_on_play(
    admin: Any, moto_s3: str, db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    """Phase 34: clients of a location that streams direct fetch the bytes themselves, so caching every play would
    download it a second time; a cache policy of "always" still keeps them."""
    cloud = make_cloud(admin, moto_s3, db, streaming_mode="direct")
    track, audio = remote_track(db, cloud, "Direct")

    def counted_play(minutes_ago: int) -> None:  # plays that don't overlap, so each counts
        r = admin.post("/api/v1/playback/events", json={"client_event_id": uuid.uuid4().hex, "track_id": str(track.id),
                                                        "started_at": (utcnow() - timedelta(minutes=minutes_ago)).isoformat(),
                                                        "played_ms": 31_000, "final": False})  # fmt: skip
        assert r.status_code == 200, r.text

    counted_play(10)
    assert fetches(dispatched) == []
    location = db.get(StorageLocation, cloud["location_id"])
    assert location is not None
    location.cache_policy = "always"
    db.commit()
    get_redis().delete(f"storage:cache:onplay:{audio.id}")
    counted_play(2)
    assert fetches(dispatched) == [str(audio.id)]


def test_record_access_costs_nothing_on_a_local_only_server(db: Session, admin: Any) -> None:
    from sqlalchemy import event

    from sonara.db.session import get_engine

    statements: list[str] = []

    def count(*args: Any) -> None:
        statements.append(str(args[2]))

    cache.record_access(db, "audio", uuid.uuid4())  # warms the per-process flags
    event.listen(get_engine(), "before_cursor_execute", count)
    try:
        for _ in range(5):
            cache.record_access(db, "audio", uuid.uuid4())
            assert cache.lookup(db, "audio", uuid.uuid4()) is None
    finally:
        event.remove(get_engine(), "before_cursor_execute", count)
    assert statements == []
    assert not get_redis().keys("storage:usage:*")  # no misses counted for local files


# --- API ----------------------------------------------------------------------------------------------------------


def test_cache_routes_need_storage_manage(client: TestClient, admin: Any) -> None:
    r = admin.get("/api/v1/settings/storage_cache")
    assert r.status_code == 200 and r.json()["max_size_gb"] == 20 and r.json()["eviction"] == "lru"
    assert admin.put("/api/v1/settings/storage_cache", json={**r.json(), "max_size_gb": 0}).status_code == 422
    r = admin.put(
        "/api/v1/settings/storage_cache",
        json={**r.json(), "max_size_gb": 0.5, "prefetch_interval_minutes": 30},
    )
    assert r.status_code == 200 and r.json()["max_size_gb"] == 0.5
    summary = admin.get(API).json()
    assert summary["max_bytes"] == GB // 2 and summary["entries"] == 0 and summary["hit_ratio_7d"] is None
    assert admin.post("/api/v1/users", json={"username": "kim", "password": "correct-horse-battery",
                                              "display_name": "Kim", "roles": ["user"]}).status_code == 201  # fmt: skip
    kim = login(client, "kim", "correct-horse-battery")  # the same client: from here on requests are Kim's
    for method, url, body in (("get", "", None), ("get", "/entries", None), ("post", "/pin", {"track_ids": []}),
                              ("post", "/unpin", {"track_ids": []}), ("post", "/evict", {}),
                              ("post", "/prefetch", None), ("get", "/policies", None),
                              ("post", "/policies", {"kind": "favorites"})):  # fmt: skip
        kw = {"json": body} if body is not None else {}
        r = getattr(kim, method)(f"{API}{url}", **kw)
        assert r.status_code == 403, (url, r.text)
    assert kim.get("/api/v1/settings/storage_cache").status_code == 403


def test_pin_and_unpin_by_album_playlist_and_artist(
    cloud: dict[str, Any], db: Session, admin: Any, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    artist = Artist(name="Band", sort_name="Band", name_normalized="band")
    db.add(artist)
    db.commit()
    album = make_album(db, "Record")
    t1, a1 = remote_track(db, cloud, "One", album=album)
    t2, a2 = remote_track(db, cloud, "Two", album=album)
    t3, a3 = remote_track(db, cloud, "Three", artist=artist)
    playlist = Playlist(owner_id=admin_user(db).id, name="Mix", position="a0")
    db.add(playlist)
    db.flush()
    db.add(PlaylistEntry(playlist_id=playlist.id, track_id=t3.id, position="a0"))
    db.commit()
    r = admin.post(f"{API}/pin", json={"album_id": str(album.id)})
    assert r.status_code == 200, r.text
    assert r.json() == {"pinned": 0, "queued": 2}
    assert set(fetches(dispatched)) == {str(a1.id), str(a2.id)}
    run_queued(dispatched)
    r = admin.post(f"{API}/pin", json={"album_id": str(album.id), "artist_id": str(artist.id)})
    assert r.json() == {"pinned": 2, "queued": 1}  # two already cached, one queued
    r = admin.post(f"{API}/pin", json={"playlist_id": str(playlist.id)})
    assert r.json() == {"pinned": 1, "queued": 0}  # queued already
    db.expire_all()
    assert all(e.pinned for e in db.scalars(select(CacheEntry)))
    assert admin.post(f"{API}/unpin", json={"artist_id": str(artist.id)}).json() == {"unpinned": 1}
    assert admin.post(f"{API}/unpin", json={"track_ids": [str(t1.id), str(t2.id)]}).json() == {"unpinned": 2}
    assert admin.post(f"{API}/pin", json={"album_id": str(uuid.uuid4())}).status_code == 404
    assert admin.post(f"{API}/pin", json={}).status_code == 422
    cache_settings(db, enabled=False)
    r = admin.post(f"{API}/pin", json={"track_ids": [str(t1.id)]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "cache_disabled"
    del a3


def test_entries_listing_paging_and_eviction(cloud: dict[str, Any], db: Session, admin: Any) -> None:
    made = []
    for i in range(5):
        track, audio = remote_track(db, cloud, f"Listed {i}")
        entry = cache.ensure(db, audio, reason="transcode", wait=True)
        assert entry is not None
        entry.last_access_at = utcnow() - timedelta(minutes=10 - i)
        made.append((track, entry))
    made[0][1].pinned = True
    db.commit()
    seen: list[str] = []
    cursor = None
    while True:
        r = admin.get(f"{API}/entries", params={"limit": 2, **({"cursor": cursor} if cursor else {})})
        assert r.status_code == 200, r.text
        page = r.json()
        seen += [i["id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == [str(e.id) for _t, e in reversed(made)]  # most recently used first, every entry once
    item = admin.get(f"{API}/entries", params={"q": "listed 3"}).json()["items"]
    assert [i["track"]["title"] for i in item] == ["Listed 3"]
    assert item[0]["state"] == "ready" and item[0]["size_bytes"] == 4096 and item[0]["reason"] == "transcode"
    pinned = admin.get(f"{API}/entries", params={"pinned": "true"}).json()["items"]
    assert [i["id"] for i in pinned] == [str(made[0][1].id)]
    assert admin.get(f"{API}/entries", params={"cursor": "nope"}).status_code == 400
    summary = admin.get(API).json()
    assert summary["entries"] == 5 and summary["pinned"] == 1 and summary["used_bytes"] == 5 * 4096
    # evict one chosen entry (even a pinned one), then everything not pinned
    r = admin.post(f"{API}/evict", json={"entry_ids": [str(made[1][1].id)]})
    assert r.json() == {"evicted": 1, "freed_bytes": 4096}
    r = admin.post(f"{API}/evict", json={"unpinned": True})
    assert r.json() == {"evicted": 3, "freed_bytes": 3 * 4096}
    assert remaining(db) == {made[0][1].id}
    assert admin.post(f"{API}/evict", json={}).json() == {"evicted": 0, "freed_bytes": 0}


def test_policy_crud_and_validation(cloud: dict[str, Any], db: Session, admin: Any, music_dir: Path) -> None:
    album = make_album(db, "Kept Album")
    r = admin.post(f"{API}/policies", json={"kind": "album", "target_id": str(album.id),
                                            "location_id": str(cloud["location_id"]), "priority": 5})  # fmt: skip
    assert r.status_code == 201, r.text
    policy = r.json()
    assert policy["target"] == {"id": str(album.id), "name": "Kept Album", "type": "album"}
    assert policy["location"]["id"] == str(cloud["location_id"]) and policy["priority"] == 5
    for bad in ({"kind": "playlist"}, {"kind": "favorites", "target_id": str(album.id)},
                {"kind": "album", "target_id": str(uuid.uuid4())},
                {"kind": "favorites", "params": {"min_plays": 3}},
                {"kind": "frequent", "params": {"user_id": str(uuid.uuid4())}},
                {"kind": "frequent", "params": {"days": 0}},
                {"kind": "nope"}):  # fmt: skip
        assert admin.post(f"{API}/policies", json=bad).status_code == 422, bad
    local = create_local_location(admin, str(music_dir))
    assert (
        admin.post(f"{API}/policies", json={"kind": "favorites", "location_id": local["id"]}).status_code
        == 422
    )
    r = admin.patch(f"{API}/policies/{policy['id']}", json={"enabled": False})
    assert (
        r.status_code == 200 and r.json()["enabled"] is False and r.json()["target"]["name"] == "Kept Album"
    )
    r = admin.patch(
        f"{API}/policies/{policy['id']}", json={"kind": "frequent", "params": {"min_plays": 2, "days": 14}}
    )
    assert r.status_code == 200, r.text
    assert r.json()["target"] is None and r.json()["params"] == {"min_plays": 2, "days": 14}
    items = admin.get(f"{API}/policies").json()["items"]
    assert [p["id"] for p in items] == [policy["id"]]
    assert admin.delete(f"{API}/policies/{policy['id']}").status_code == 204
    assert admin.get(f"{API}/policies").json()["items"] == []
    assert admin.delete(f"{API}/policies/{policy['id']}").status_code == 404


def test_prefetch_endpoint(cloud: dict[str, Any], db: Session, admin: Any,
                           dispatched: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    me = admin_user(db)
    track, audio = remote_track(db, cloud, "Liked")
    db.add(Favorite(user_id=me.id, entity_type="track", entity_id=track.id))
    db.commit()
    assert admin.post(f"{API}/policies", json={"kind": "favorites"}).status_code == 201
    r = admin.post(f"{API}/prefetch")
    assert r.status_code == 200 and r.json() == {"queued": 1}
    assert fetches(dispatched) == [str(audio.id)]
    cache_settings(db, enabled=False)
    assert admin.post(f"{API}/prefetch").status_code == 409


def test_repoint_follows_a_migrated_file(cloud: dict[str, Any], db: Session, admin: Any, moto_s3: str,
                                         music_dir: Path) -> None:  # fmt: skip
    data = os.urandom(3000)
    audio = remote_audio(db, cloud, "moving.mp3", data)
    entry = cache.ensure(db, audio, reason="transcode", wait=True)
    assert entry is not None
    # a verified migration switches the primary to another bucket (same bytes, another ETag there)
    other = make_cloud(admin, moto_s3, db)
    audio.library_root_id = other["root"].id
    audio.object_etag = put_object(other, "moved.mp3", data)
    audio.relative_path = "moved.mp3"
    db.commit()
    cache.repoint(db, audio)
    db.commit()
    db.refresh(entry)
    assert entry.source_location_id == other["location_id"] and entry.source_key == "moved.mp3"
    assert cache.lookup(db, "audio", audio.id, source_etag=audio.object_etag) is not None
    # moved onto this server: the cache never holds local files
    r = admin.post("/api/v1/library/roots", json={"name": "Here", "path": str(music_dir), "enabled": False})
    assert r.status_code == 201, r.text
    path = cache.path_of(entry)
    audio.library_root_id = uuid.UUID(r.json()["id"])
    db.commit()
    cache.repoint(db, audio)
    db.commit()
    assert db.scalar(select(CacheEntry).where(CacheEntry.asset_id == audio.id)) is None
    assert path is not None and not path.exists()
