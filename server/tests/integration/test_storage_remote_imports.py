"""Sonara Storage (Phase 31): the audio call sites with files in remote libraries: analysis (staged, within the
daily budget), acquisitions and the Inbox (verified uploads, then cataloged from the local copy), organizing inside
a managed remote library (sidecars move along), duplicate backups and restores, and Flow's file check."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict
from sonara.models import (
    AudioFeatures,
    AudioFile,
    DuplicateBackup,
    InboxItem,
    LibraryRoot,
    StorageLocation,
    Track,
)
from sonara.providers.metadata import musicbrainz as mb
from sonara.services.analysis import decode
from sonara.services.analysis import fingerprint as fp
from sonara.services.analysis import service as analysis
from sonara.services.inbox import service as inbox
from sonara.services.library import duplicates, relocate, scanner
from sonara.services.storage import config, media, usage
from sonara.services.storage import routing as storage_routing
from sonara.services.storage.media import MediaUnavailable
from tests.audio import make_flac, make_mp3, png_bytes
from tests.helpers import complete_setup
from tests.integration.fakes import V1, FakeProvider, grant, run_jobs
from tests.storage_helpers import create_s3_provider, s3_client, s3_location

pytestmark = pytest.mark.integration
ROOTS = "/api/v1/library/roots"


def remote_library(
    admin: Any, endpoint: str, *, managed: bool = True, name: str = "Cloud", **fields: Any
) -> dict[str, Any]:
    provider = create_s3_provider(admin, endpoint, max_attempts=1, connect_timeout_s=1, read_timeout_s=3)
    made = s3_location(admin, endpoint, prefix="lib", provider=provider, requests_per_second=1000, **fields)
    r = admin.post(ROOTS, json={"name": name, "storage_location_id": made["location"]["id"], "managed": managed,
                                "enabled": True})  # fmt: skip
    assert r.status_code == 201, r.text
    made["root"] = r.json()
    made["client"] = s3_client(endpoint)
    return made


def put(made: dict[str, Any], key: str, data: bytes) -> None:
    made["client"].put_object(Bucket=made["bucket"], Key=f"lib/{key}", Body=data)


def keys(made: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for page in made["client"].get_paginator("list_objects_v2").paginate(Bucket=made["bucket"]):
        out |= {o["Key"] for o in page.get("Contents") or []}
    return out


def body(made: dict[str, Any], key: str) -> bytes:
    return bytes(made["client"].get_object(Bucket=made["bucket"], Key=key)["Body"].read())


def scan(db: Session, root_id: str) -> None:
    row, _ = scanner.request_scan(
        db, root_id=uuid.UUID(root_id), kind="full", trigger="manual", enqueue=False
    )
    db.commit()
    assert scanner.run_scan(row.id, "test-worker") == "completed"
    db.expire_all()


def files(db: Session, root_id: str) -> dict[str, AudioFile]:
    db.expire_all()
    return {
        a.relative_path: a
        for a in db.scalars(select(AudioFile).where(AudioFile.library_root_id == uuid.UUID(root_id)))
    }


def staging_files() -> list[Path]:
    root = config.staging_dir()
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


# --- analysis -----------------------------------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed")
def test_analysis_of_a_remote_file_stages_it_and_respects_the_budget(
    admin: Any, moto_s3: str, db: Session, tmp_path: Path
) -> None:
    made = remote_library(admin, moto_s3)
    flac = tmp_path / "tone.flac"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=8", "-ac", "2",  # noqa: S603, S607
                    "-metadata", "title=Tone", "-metadata", "artist=Generator", str(flac)], check=True, timeout=120)  # fmt: skip
    put(made, "Generator/tone.flac", flac.read_bytes())
    scan(db, made["root"]["id"])
    audio = files(db, made["root"]["id"])["Generator/tone.flac"]
    location_id = uuid.UUID(made["location"]["id"])
    assert analysis.due_files(db, 10) == [audio.id]
    features = analysis.analyze(db, audio, max_minutes=10)
    db.commit()
    assert features.status == "ok", features.error
    assert features.duration_ms and 7000 < features.duration_ms < 9000
    assert staging_files() == []  # the staged copy is gone
    assert usage.fetched_today(location_id) == audio.size_bytes  # counted against the daily budget
    # over today's budget: skipped (nothing stored), left out of the due list, and done once there's budget again
    db.delete(features)
    db.commit()
    settings = admin.get("/api/v1/settings/storage").json()
    assert (
        admin.put("/api/v1/settings/storage", json={**settings, "background_fetch_daily_gb": 1}).status_code
        == 200
    )
    config.invalidate()
    usage.add_fetched(location_id, 2 * 1024**3)
    db.expire_all()
    audio = files(db, made["root"]["id"])["Generator/tone.flac"]
    with pytest.raises(MediaUnavailable) as caught:
        analysis.analyze(db, audio, max_minutes=10)
    assert caught.value.reason == "budget"
    db.rollback()
    assert db.get(AudioFeatures, audio.id) is None
    assert analysis.due_files(db, 10) == []
    assert analysis.run_pending(max_files=10).get("ok") is None
    from sonara.core.redis import get_redis

    for key in get_redis().scan_iter("storage:fetch:*"):
        get_redis().delete(key)
    db.expire_all()
    assert analysis.due_files(db, 10) == [audio.id]  # retried later
    assert analysis.run_pending(max_files=10).get("ok") == 1
    assert staging_files() == []


def test_analysis_waits_when_downloads_for_analysis_are_off(
    admin: Any, moto_s3: str, db: Session, tmp_path: Path
) -> None:
    made = remote_library(admin, moto_s3, fetch_for_analysis=False)
    put(made, "a.mp3", make_mp3(tmp_path / "a.mp3", title="No fetch", artist="X").read_bytes())
    scan(db, made["root"]["id"])
    audio = files(db, made["root"]["id"])["a.mp3"]
    assert analysis.deferred_roots(db) == [uuid.UUID(made["root"]["id"])]
    assert analysis.due_files(db, 10) == []
    with pytest.raises(MediaUnavailable):
        analysis.analyze(db, audio, max_minutes=10)
    assert staging_files() == []


# --- acquisitions -------------------------------------------------------------------------------------------------


def test_acquisition_into_a_remote_library(
    setup: dict[str, Any], fake: FakeProvider, moto_s3: str, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = setup["admin"]
    made = remote_library(admin, moto_s3)
    remote_root = db.get(LibraryRoot, uuid.UUID(made["root"]["id"]))
    assert remote_root is not None
    monkeypatch.setattr(
        storage_routing, "choose_root", lambda db, ctx, *, default: db.get(LibraryRoot, remote_root.id)
    )
    fake.add(V1, "Nova Lines - Neon Rain (Official Video)", uploader="NovaLinesVEVO")
    grant(admin, "video", f"https://www.youtube.com/watch?v={V1}")
    r = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"})
    assert r.status_code == 201, r.text
    assert run_jobs(db) == ["completed"]
    done = admin.get(f"/api/v1/downloads/{r.json()['id']}").json()
    assert done["state"] == "completed", done
    assert "lib/Nova Lines/Singles/Neon Rain.mp3" in keys(made)
    assert not (setup["managed"] / "Nova Lines").exists()  # nothing landed in the folder library
    audio = files(db, made["root"]["id"])["Nova Lines/Singles/Neon Rain.mp3"]
    assert audio.object_etag and audio.content_hash and audio.source_key == f"youtube:video:{V1}"
    track = db.get(Track, audio.track_id)
    assert track is not None and track.title == "Neon Rain" and track.available
    # it plays from the remote copy
    with media.local_file(db, audio, purpose="stream") as path:
        assert path.read_bytes() == body(made, "lib/Nova Lines/Singles/Neon Rain.mp3")
    assert staging_files() == []


# --- the Inbox ----------------------------------------------------------------------------------------------------


@pytest.fixture
def inbox_env(admin: Any, moto_s3: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(get_settings(), "inbox_dir", tmp_path / "inbox")
    monkeypatch.setattr(get_settings(), "quarantine_dir", tmp_path / "quarantine")
    monkeypatch.setattr(get_settings(), "videos_dir", tmp_path / "videos")
    (tmp_path / "inbox").mkdir()
    offset = {"s": 0.0}
    monkeypatch.setattr(inbox, "_clock", lambda: time.time() + offset["s"])
    monkeypatch.setattr(mb, "transport", httpx.MockTransport(lambda request: httpx.Response(404, json={})))
    monkeypatch.setattr(mb, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(fp, "fpcalc_binary", lambda: None)
    monkeypatch.setattr(decode, "ffmpeg_binary", lambda: None)
    made = remote_library(admin, moto_s3)
    current = admin.get("/api/v1/settings/inbox").json()
    r = admin.put("/api/v1/settings/inbox", json={**current, "enabled": True, "stable_seconds": 60,
                                                   "default_root_id": made["root"]["id"]})  # fmt: skip
    assert r.status_code == 200, r.text

    def settle() -> None:
        assert admin.get("/api/v1/inbox/status").status_code == 200
        offset["s"] += 3600

    return {"made": made, "inbox": tmp_path / "inbox", "settle": settle}


def run_inbox(admin: Any, dispatched: list[Any], kind: str = "run") -> str:
    r = admin.post(f"/api/v1/inbox/{kind}")
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    inbox.run_pending(uuid.UUID(run_id))
    return str(run_id)


def test_inbox_places_files_in_a_remote_library_and_undoes_it(
    inbox_env: dict[str, Any], admin: Any, db: Session, dispatched: list[Any]
) -> None:
    made, root = inbox_env["made"], inbox_env["inbox"]
    album = root / "Band - Album"
    song = make_mp3(
        album / "01.mp3", title="Song One", artist="Band", album="Album", track="1/1", year="2020"
    )
    (album / "cover.jpg").write_bytes(png_bytes((10, 20, 30), size=64))
    data = song.read_bytes()
    for path in album.iterdir():
        stamp = time.time() - 3600
        os.utime(path, (stamp, stamp))
    inbox_env["settle"]()
    preview = run_inbox(admin, dispatched, "preview")
    (planned,) = admin.get("/api/v1/inbox/items", params={"run_id": preview}).json()["items"]
    assert planned["status"] == "planned" and planned["destination_path"] == "Band/Album/01 - Song One.mp3"
    assert planned["operation"] == "move"
    run = admin.get(f"/api/v1/inbox/runs/{preview}").json()
    (dest,) = run["usage"]["destinations"]
    assert dest["root_id"] == made["root"]["id"] and dest["same_device"] is False
    assert keys(made) == set()  # a preview uploads nothing

    run_id = run_inbox(admin, dispatched)
    (item,) = admin.get("/api/v1/inbox/items", params={"run_id": run_id}).json()["items"]
    assert item["status"] == "imported", item
    assert {"lib/Band/Album/01 - Song One.mp3", "lib/Band/Album/cover.jpg"} <= keys(made)
    assert body(made, "lib/Band/Album/01 - Song One.mp3") == data
    assert not song.exists()  # moved: the original went after the verified upload
    audio = files(db, made["root"]["id"])["Band/Album/01 - Song One.mp3"]
    assert audio.object_etag and audio.content_hash and audio.track_id == uuid.UUID(item["track_id"])

    # undo: the file comes back (verified) and the object goes
    r = admin.post(f"/api/v1/inbox/runs/{run_id}/rollback")
    assert r.status_code == 200, r.text
    assert song.read_bytes() == data
    assert "lib/Band/Album/01 - Song One.mp3" not in keys(made)
    assert files(db, made["root"]["id"]) == {}
    db.expire_all()
    row = db.get(InboxItem, uuid.UUID(item["id"]))
    assert row is not None and row.status == "rolled_back"


def test_inbox_conflict_at_a_remote_destination(
    inbox_env: dict[str, Any], admin: Any, db: Session, dispatched: list[Any]
) -> None:
    made, root = inbox_env["made"], inbox_env["inbox"]
    put(made, "Band/Album/01 - Song One.mp3", b"something else entirely")
    song = make_mp3(root / "01.mp3", title="Song One", artist="Band", album="Album", track="1/1")
    stamp = time.time() - 3600
    os.utime(song, (stamp, stamp))
    inbox_env["settle"]()
    run_id = run_inbox(admin, dispatched)
    (item,) = admin.get("/api/v1/inbox/items", params={"run_id": run_id}).json()["items"]
    assert (item["status"], item["reason"]) == ("quarantined", "conflict")
    assert body(made, "lib/Band/Album/01 - Song One.mp3") == b"something else entirely"  # never overwritten


# --- organizing inside a remote library --------------------------------------------------------------------------


def test_organize_inside_a_remote_managed_library(
    admin: Any, moto_s3: str, db: Session, tmp_path: Path
) -> None:
    made = remote_library(admin, moto_s3)
    mp3 = make_mp3(
        tmp_path / "s.mp3", title="Loose Song", artist="Tidy", album="Rooms", track="2/9", year="2021"
    )
    put(made, "incoming/whatever.mp3", mp3.read_bytes())
    put(made, "incoming/whatever.lrc", b"[00:01.00]la la\n")
    scan(db, made["root"]["id"])
    audio = files(db, made["root"]["id"])["incoming/whatever.mp3"]
    track = db.get(Track, audio.track_id)
    assert track is not None
    audio_id, old_etag = audio.id, audio.object_etag
    plan = relocate.plan(db, track)
    assert not plan.unchanged and plan.source is None
    new = relocate.apply(db, plan)
    db.commit()
    assert new == plan.relative and new.endswith(".mp3") and new.startswith("Tidy/")
    found = keys(made)
    assert f"lib/{new}" in found and "lib/incoming/whatever.mp3" not in found
    assert (
        f"lib/{new[:-4]}.lrc" in found and "lib/incoming/whatever.lrc" not in found
    )  # the sidecar moved along
    db.expire_all()
    moved = db.get(AudioFile, audio_id)
    assert moved is not None and moved.relative_path == new and moved.object_etag
    assert moved.content_hash is not None
    assert old_etag is not None
    # a rescan finds the moved file where the catalog says it is: nothing new, nothing missing
    row, _ = scanner.request_scan(db, root_id=uuid.UUID(made["root"]["id"]), kind="incremental", trigger="manual",
                                  enqueue=False)  # fmt: skip
    db.commit()
    assert scanner.run_scan(row.id, "test-worker") == "completed"
    db.expire_all()
    assert set(files(db, made["root"]["id"])) == {new}
    # moving to another library is a migration, not a move
    other = remote_library(admin, moto_s3, name="Other")
    with pytest.raises(Conflict, match="storage migration"):
        relocate.plan(db, track, db.get(LibraryRoot, uuid.UUID(other["root"]["id"])))


def test_move_within_keeps_a_leftover_as_a_known_copy(admin: Any, moto_s3: str, db: Session, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.storage import objects
    from sonara.services.storage.base import ProviderUnavailable

    made = remote_library(admin, moto_s3)
    put(made, "a.mp3", make_mp3(tmp_path / "a.mp3", title="A", artist="B").read_bytes())
    scan(db, made["root"]["id"])
    audio = files(db, made["root"]["id"])["a.mp3"]

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise ProviderUnavailable("down for a moment")

    monkeypatch.setattr(objects, "delete", refuse)
    assert media.move_within(db, audio, "Moved/a.mp3") == "Moved/a.mp3"
    db.commit()
    assert {"lib/a.mp3", "lib/Moved/a.mp3"} <= keys(made)
    monkeypatch.undo()
    scan(db, made["root"]["id"])  # the leftover is a known copy, never a second file
    assert set(files(db, made["root"]["id"])) == {"Moved/a.mp3"}


# --- duplicates ---------------------------------------------------------------------------------------------------


def duplicate_pair(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, tmp_path: Path
) -> tuple[dict[str, Any], dict[str, Any]]:
    make_flac(music_dir / "best" / "song.flac", tags={"title": "Northern Light", "artist": "Aurora Field",
                                                      "album": "Skies", "isrc": "GBAYE2100001"})  # fmt: skip
    local = admin.post(ROOTS, json={"name": "Local", "path": str(music_dir), "enabled": False}).json()
    made = remote_library(admin, moto_s3)
    mp3 = make_mp3(tmp_path / "song.mp3", title="Northern Light", artist="Aurora Field", album="Skies (Deluxe)",
                   isrc="GBAYE2100001", seconds=4.0)  # fmt: skip
    put(made, "mp3/song.mp3", mp3.read_bytes())
    scan(db, local["id"])
    scan(db, made["root"]["id"])
    duplicates.detect(db)
    db.commit()
    groups = admin.get("/api/v1/library/duplicates", params={"status": "open"}).json()["items"]
    group = next(g for g in groups if g["kind"] == "same_recording")
    return made, group


def test_duplicate_backup_and_restore_of_a_remote_file(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, tmp_path: Path, dispatched: list[Any]
) -> None:
    made, group = duplicate_pair(admin, moto_s3, db, music_dir, tmp_path)
    original = body(made, "lib/mp3/song.mp3")
    r = admin.post(
        f"/api/v1/library/duplicates/{group['id']}/resolve", json={"action": "merge", "remove_files": True}
    )
    assert r.status_code == 200, r.text
    assert (r.json()["files_moved_to_trash"], r.json()["files_left_in_place"]) == (1, 0)
    assert "lib/mp3/song.mp3" not in keys(made)  # left the library only after the verified copy
    (backup,) = admin.get("/api/v1/library/duplicates/backups").json()["items"]
    assert Path(backup["backup_path"]).read_bytes() == original  # the backup folder, as for folder libraries
    restored = admin.post(f"/api/v1/library/duplicates/backups/{backup['id']}/restore")
    assert restored.status_code == 200, restored.text
    assert restored.json()["restored_path"] == "mp3/song.mp3"
    assert body(made, "lib/mp3/song.mp3") == original and not Path(backup["backup_path"]).exists()
    assert any(name == "library.scan" for name, _ in dispatched)


def test_duplicate_backup_routed_to_a_storage_location(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made, group = duplicate_pair(admin, moto_s3, db, music_dir, tmp_path)
    archive = s3_location(admin, moto_s3)
    archive_id = uuid.UUID(archive["location"]["id"])
    chosen: list[str] = []

    def choose(db: Session, ctx: storage_routing.RouteContext, *, default: Any) -> Any:
        chosen.append(ctx.content_type)
        return db.get(StorageLocation, archive_id) if ctx.content_type == "archived" else default

    monkeypatch.setattr(storage_routing, "choose_location", choose)
    original = body(made, "lib/mp3/song.mp3")
    r = admin.post(
        f"/api/v1/library/duplicates/{group['id']}/resolve", json={"action": "merge", "remove_files": True}
    )
    assert r.status_code == 200 and r.json()["files_moved_to_trash"] == 1, r.text
    assert chosen == ["archived"]
    db.expire_all()
    backup = db.scalar(select(DuplicateBackup))
    assert backup is not None and backup.storage_location_id == archive_id and backup.object_key
    client = s3_client(moto_s3)
    assert client.get_object(Bucket=archive["bucket"], Key=backup.object_key)["Body"].read() == original
    assert "lib/mp3/song.mp3" not in keys(made)
    restored = admin.post(f"/api/v1/library/duplicates/backups/{backup.id}/restore")
    assert restored.status_code == 200, restored.text
    assert body(made, "lib/mp3/song.mp3") == original
    listed = client.list_objects_v2(Bucket=archive["bucket"]).get("Contents") or []
    assert [o["Key"] for o in listed] == []  # the backed-up copy went once it was back


# --- Flow's file check ------------------------------------------------------------------------------------------


def test_flow_file_check_asks_the_storage(
    admin: Any, moto_s3: str, db: Session, tmp_path: Path, dispatched: list[Any]
) -> None:
    from tests.integration.flow_action_helpers import one_action

    made = remote_library(admin, moto_s3)
    put(made, "a.mp3", make_mp3(tmp_path / "a.mp3", title="Checked", artist="Flow").read_bytes())
    scan(db, made["root"]["id"])
    audio = files(db, made["root"]["id"])["a.mp3"]
    track_id = str(audio.track_id)
    fine = one_action(admin, dispatched, "action.system.verify_integrity", mode="track", track_id=track_id)
    assert fine["state"] == "completed" and fine["output"]["ok"] is True, fine
    made["client"].delete_object(Bucket=made["bucket"], Key="lib/a.mp3")
    gone = one_action(admin, dispatched, "action.system.verify_integrity", mode="track", track_id=track_id)
    assert [p["problem"] for p in gone["output"]["problems"]] == ["missing_on_disk"]


# --- music videos -----------------------------------------------------------------------------------------------


def test_new_video_goes_where_routing_sends_videos(
    admin: Any, moto_s3: str, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.core.timeutil import utcnow
    from sonara.models import VideoFile
    from sonara.services.videos import service as videos

    monkeypatch.setattr(get_settings(), "videos_dir", tmp_path / "videos")
    target = tmp_path / "videos" / "uploads" / "someone" / "Clip.mp4"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"v" * 4000)
    row = VideoFile(relative_path="uploads/someone/Clip.mp4", size_bytes=target.stat().st_size, mtime=utcnow(),
                    container="mp4")  # fmt: skip
    db.add(row)
    db.flush()
    # no location for videos: it stays in the videos folder, as before
    assert videos.place_new(db, row, target).storage_location_id is None and target.is_file()
    made = s3_location(admin, moto_s3)
    location_id = uuid.UUID(made["location"]["id"])
    seen: list[str] = []

    def choose(db: Session, ctx: storage_routing.RouteContext, *, default: Any) -> Any:
        seen.append(ctx.content_type)
        return db.get(StorageLocation, location_id)

    monkeypatch.setattr(storage_routing, "choose_location", choose)
    placed = videos.place_new(db, row, target)
    db.commit()
    assert seen == ["video"] and placed.storage_location_id == location_id and placed.object_etag
    assert not target.exists()
    client = s3_client(moto_s3)
    assert client.head_object(Bucket=made["bucket"], Key="uploads/someone/Clip.mp4")["ContentLength"] == 4012
    # the videos folder scan leaves a video kept on a location alone
    assert videos.scan(db)["missing"] == 0
    db.refresh(placed)
    assert placed.status == "present"


# --- rewriting a remote file's tags --------------------------------------------------------------------------------


def test_rewrite_file_replaces_a_remote_object_safely(
    admin: Any, moto_s3: str, db: Session, tmp_path: Path
) -> None:
    from sonara.services.library.tags import read_metadata, write_tags

    made = remote_library(admin, moto_s3)
    put(made, "edit.mp3", make_mp3(tmp_path / "e.mp3", title="Before", artist="Someone").read_bytes())
    scan(db, made["root"]["id"])
    audio = files(db, made["root"]["id"])["edit.mp3"]
    old_etag, old_size = audio.object_etag, audio.size_bytes

    def edit(path: Path) -> str | None:
        write_tags(path, {"title": "After a much longer title than before", "artist": "Someone"})
        return read_metadata(path).title

    assert media.rewrite_file(db, audio, edit) == "After a much longer title than before"
    db.commit()
    assert keys(made) == {"lib/edit.mp3"}  # the temporary upload is gone
    db.refresh(audio)
    assert (
        audio.object_etag != old_etag and audio.size_bytes == old_size and audio.content_hash
    )  # ID3 padding
    staged = tmp_path / "check.mp3"
    staged.write_bytes(body(made, "lib/edit.mp3"))
    assert read_metadata(staged).title == "After a much longer title than before"
    assert staging_files() == []
    # an unmanaged remote library is never rewritten
    other = remote_library(admin, moto_s3, managed=False, name="Unmanaged")
    put(other, "x.mp3", make_mp3(tmp_path / "x.mp3", title="X", artist="Y").read_bytes())
    scan(db, other["root"]["id"])
    with pytest.raises(Exception, match="managed"):
        media.rewrite_file(db, files(db, other["root"]["id"])["x.mp3"], edit)
