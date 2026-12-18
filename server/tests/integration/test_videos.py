"""Phase 16: music videos — local files, YouTube embeds, matching, review, streaming, uploads, acquisition."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import (
    DownloadJob,
    LibraryScan,
    MusicVideo,
    TrackVideoLink,
    TransferUsageRecord,
    User,
    VideoFile,
)
from sonara.providers.acquisition import youtube
from sonara.services import connect
from sonara.services.library import scanner
from sonara.services.storage import metering
from sonara.services.videos import media
from sonara.services.videos import service as videos
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.fakes import FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration
VEVO, LYRIC, LIVE, COVER = "vevoVideo01", "lyricVid001", "liveVideo01", "coverVid001"


@pytest.fixture
def lib(
    client: TestClient, music_dir: Path, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    monkeypatch.setattr(get_settings(), "videos_dir", tmp_path / "videos")
    monkeypatch.setattr(media, "ffprobe", lambda: None)
    monkeypatch.setattr(media, "ffmpeg", lambda: None)
    make_mp3(music_dir / "road.mp3", title="Open Road", artist="Highway Band", album="Somewhere", seconds=200)
    make_mp3(
        music_dir / "night.mp3", title="Night Drive", artist="Neon Coast", album="Afterglow", seconds=210
    )
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t["id"] for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return {"admin": admin, "tracks": tracks, "user_id": user.id, "videos": tmp_path / "videos"}


def test_local_videos_are_catalogued_linked_and_streamed(lib: dict[str, Any], db: Session,
                                                          monkeypatch: pytest.MonkeyPatch, dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    folder: Path = lib["videos"]
    folder.mkdir()
    (folder / "Highway Band - Open Road (Official Video).mp4").write_bytes(
        b"\x00\x00\x00\x18ftypmp42" + bytes(2000)
    )
    (folder / "Neon Coast - Night Drive (Live).mkv").write_bytes(bytes(3000))
    counts = videos.scan(db)
    db.commit()
    assert counts == {"added": 2, "updated": 0, "missing": 0}
    road = admin.get(f"/api/v1/tracks/{lib['tracks']['Open Road']}/videos").json()["items"]
    assert len(road) == 1 and road[0]["status"] == "confirmed" and road[0]["is_default"]
    video = road[0]["video"]
    assert (video["kind"], video["source"], video["official"]) == ("official", "local", True)
    assert video["playback"] == {"type": "file", "stream_url": f"/api/v1/videos/{video['id']}/stream", "direct": True,
                                 "qualities": ["original"], "width": None, "height": None}  # fmt: skip
    ranged = admin.get(video["playback"]["stream_url"], headers={"Range": "bytes=0-9"})
    assert ranged.status_code == 206 and ranged.content == b"\x00\x00\x00\x18ftypmp"
    # Phase 43: videos are metered too, with the device that asked
    device = uuid.uuid4()
    assert admin.get(video["playback"]["stream_url"], params={"device_id": str(device)}).status_code == 200
    metering.flush(db)
    db.commit()
    transfers = select(TransferUsageRecord).order_by(TransferUsageRecord.exact_bytes)
    assert [(t.media_type, t.delivery, t.exact_bytes, t.device_id) for t in db.scalars(transfers)] == [
        ("video", "local", 10, None), ("video", "local", 2012, device)]  # fmt: skip

    # A Matroska file needs converting: without FFmpeg that is refused, with it a copy is prepared in the background.
    night = admin.get(f"/api/v1/tracks/{lib['tracks']['Night Drive']}/videos").json()["items"]
    assert night[0]["video"]["kind"] == "live" and night[0]["video"]["playback"]["direct"] is False
    stream_url = night[0]["video"]["playback"]["stream_url"]
    assert admin.get(stream_url).status_code == 409
    monkeypatch.setattr(media, "ffmpeg", lambda: "ffmpeg")
    preparing = admin.get(stream_url)
    assert preparing.status_code == 202 and preparing.headers["retry-after"] == "10"
    video_id = night[0]["video"]["id"]
    assert ("videos.transcode", {"video_id": video_id, "quality": "original"}) in dispatched
    file = db.scalar(select(VideoFile).where(VideoFile.video_id == uuid.UUID(video_id)))
    assert file is not None
    cached = media.cache_path(file.id, "original", file.size_bytes, file.mtime.timestamp())
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(b"converted")
    assert admin.get(stream_url).content == b"converted"

    # Files that vanish are marked missing, never deleted from the database.
    (folder / "Neon Coast - Night Drive (Live).mkv").unlink()
    assert videos.scan(db)["missing"] == 1


def test_youtube_videos_matching_and_review(lib: dict[str, Any], db: Session, fake: FakeProvider) -> None:
    admin: ApiClient = lib["admin"]
    road_id = lib["tracks"]["Open Road"]
    fake.add(VEVO, "Highway Band - Open Road (Official Video)", uploader="HighwayBandVEVO", duration_s=205)
    fake.add(LYRIC, "Highway Band - Open Road (Lyric Video)", uploader="Lyrics Hub", duration_s=200)
    fake.add(LIVE, "Highway Band - Open Road (Live at the Arena)", uploader="HighwayBandVEVO", duration_s=320)
    fake.add(COVER, "Open Road - acoustic cover by someone", uploader="Some One", duration_s=190)
    fake.search_results["highway band open road official video"] = [VEVO, LYRIC, LIVE, COVER]
    track = db.get(videos.Track, uuid.UUID(road_id))
    assert track is not None
    links = videos.match_track(db, track)
    db.commit()
    by_ref = {db.get(MusicVideo, row.video_id).source_ref: row for row in links}  # type: ignore[union-attr]
    assert set(by_ref) == {VEVO, LYRIC}  # the live recording and the cover are never suggested
    assert by_ref[VEVO].status == "confirmed" and by_ref[VEVO].confidence >= 0.85
    assert by_ref[LYRIC].status == "suggested"
    items = admin.get(f"/api/v1/tracks/{road_id}/videos").json()["items"]
    official = items[0]["video"]
    assert official["playback"]["embed_url"] == f"https://www.youtube-nocookie.com/embed/{VEVO}"
    assert official["thumbnail_url"] == f"https://i.ytimg.com/vi/{VEVO}/hqdefault.jpg"

    review = admin.get("/api/v1/videos/review").json()["items"]
    assert review[0]["track_id"] == road_id and review[0]["videos"][0]["video"]["kind"] == "lyric"
    lyric_id = review[0]["videos"][0]["video"]["id"]
    r = admin.patch(f"/api/v1/tracks/{road_id}/videos/{lyric_id}", json={"status": "rejected"})
    assert r.status_code == 200
    db.expire_all()
    videos.match_track(db, track)  # rejected suggestions aren't brought back
    db.commit()
    assert db.get(TrackVideoLink, (uuid.UUID(road_id), uuid.UUID(lyric_id))).status == "rejected"  # type: ignore[union-attr]
    r = admin.patch(
        f"/api/v1/tracks/{road_id}/videos/{official['id']}",
        json={"sync_offset_ms": 4500, "same_recording": True},
    )
    assert next(i for i in r.json()["items"] if i["video"]["id"] == official["id"])["sync_offset_ms"] == 4500

    assert admin.get(f"/api/v1/tracks/{road_id}").json()["has_video"] is True
    # Now Playing says when a video is available.
    connect.save_state(lib["user_id"], uuid.uuid4(), {"track_id": road_id, "position_ms": 0, "playing": True})
    assert admin.get("/api/v1/me/now-playing").json()["music_video"] == {"available": True}

    # Adding a video by hand; only one YouTube video per link.
    night_id = lib["tracks"]["Night Drive"]
    bad = admin.post(
        f"/api/v1/tracks/{night_id}/videos",
        json={"url": "https://www.youtube.com/playlist?list=PLtestplaylist123"},
    )
    assert bad.status_code == 422
    fake.add("nightVid001", "Night Drive (Visualizer)", uploader="Neon Coast", duration_s=210)
    r = admin.post(f"/api/v1/tracks/{night_id}/videos", json={"url": "https://youtu.be/nightVid001"})
    assert r.status_code == 201, r.text
    added = r.json()["items"][0]
    assert (
        added["status"] == "confirmed"
        and added["video"]["kind"] == "visualizer"
        and added["video"]["official"]
    )


def test_uploads_preferences_and_acquisition(lib: dict[str, Any], db: Session, fake: FakeProvider) -> None:
    admin: ApiClient = lib["admin"]
    road_id = lib["tracks"]["Open Road"]
    files = {"file": ("my clip.webm", b"\x1aE\xdf\xa3" + bytes(500), "video/webm")}
    r = admin.post("/api/v1/videos/upload", files=files, data={"track_id": road_id})
    assert r.status_code == 201, r.text
    assert r.json()["source"] == "upload" and r.json()["playback"]["direct"] is True
    assert admin.get(f"/api/v1/tracks/{road_id}/videos").json()["items"][0]["status"] == "confirmed"
    assert (
        admin.post("/api/v1/videos/upload", files={"file": ("notes.txt", b"hi", "text/plain")}).status_code
        == 422
    )
    current = admin.get("/api/v1/settings/videos").json()
    admin.put("/api/v1/settings/videos", json={**current, "max_upload_mb": 10})
    big = admin.post(
        "/api/v1/videos/upload", files={"file": ("big.mp4", bytes(11 * 1024 * 1024), "video/mp4")}
    )
    assert big.status_code == 422
    overview = admin.get("/api/v1/videos").json()
    assert overview["files"] == 1 and overview["used_bytes"] == 504

    prefs = admin.get("/api/v1/me/video-preferences").json()
    assert prefs == {
        "prefer_video": False,
        "auto_acquire": "requested",
        "playlist_ids": [],
        "artist_ids": [],
        "quality": "auto",
    }
    assert (
        admin.put(
            "/api/v1/me/video-preferences", json={"auto_acquire": "liked", "prefer_video": True}
        ).json()["auto_acquire"]
        == "liked"
    )

    # Keeping a local copy of a YouTube video follows the acquisition permissions.
    fake.add(VEVO, "Highway Band - Open Road (Official Video)", uploader="HighwayBandVEVO", duration_s=205)
    admin.post(f"/api/v1/tracks/{road_id}/videos", json={"url": f"https://www.youtube.com/watch?v={VEVO}"})
    video = db.scalar(select(MusicVideo).where(MusicVideo.source_ref == VEVO))
    assert video is not None
    denied = admin.post(f"/api/v1/videos/{video.id}/download")
    assert denied.status_code == 403 and denied.json()["error"]["details"]["reason"] == "not_authorized"
    grant(admin, "video", f"https://www.youtube.com/watch?v={VEVO}")

    def acquire_video(ref: Any, workdir: Path, progress: Any, *, max_bytes: int) -> Path:
        workdir.mkdir(parents=True, exist_ok=True)
        path = workdir / f"{ref.id}.mp4"
        path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(100))
        return path

    fake.acquire_video = acquire_video  # type: ignore[attr-defined]
    r = admin.post(f"/api/v1/videos/{video.id}/download")
    assert r.status_code == 202, r.text
    assert run_jobs(db) == ["completed"]
    db.expire_all()
    job = db.scalar(select(DownloadJob).where(DownloadJob.media == "video"))
    assert job is not None and job.result_video_id is not None
    local = db.get(MusicVideo, job.result_video_id)
    assert local is not None and local.source_kind == "local" and local.kind == "official"
    stored = db.scalar(select(VideoFile).where(VideoFile.source_key == f"youtube:video:{VEVO}"))
    assert stored is not None and stored.relative_path.startswith("acquired/")
    # The local copy is linked to the same track; asking again is skipped.
    links = {
        row.video_id
        for row in db.scalars(select(TrackVideoLink).where(TrackVideoLink.track_id == uuid.UUID(road_id)))
    }
    assert local.id in links
    again = admin.post(f"/api/v1/videos/{video.id}/download").json()
    assert again["state"] == "skipped"
    assert youtube.video(VEVO).id == VEVO


def test_your_own_video_files_play_before_service_videos(
    lib: dict[str, Any], db: Session, fake: FakeProvider
) -> None:
    admin: ApiClient = lib["admin"]
    night_id, road_id = lib["tracks"]["Night Drive"], lib["tracks"]["Open Road"]

    def default_of(track_id: str) -> dict[str, Any]:
        items = admin.get(f"/api/v1/tracks/{track_id}/videos").json()["items"]
        assert sum(1 for i in items if i["is_default"]) == 1
        return next(i["video"] for i in items if i["is_default"])

    # A file uploaded for a track takes the default over the YouTube video that had it.
    fake.add(
        "nightVid001", "Neon Coast - Night Drive (Official Video)", uploader="Neon Coast", duration_s=210
    )
    assert (
        admin.post(
            f"/api/v1/tracks/{night_id}/videos", json={"url": "https://youtu.be/nightVid001"}
        ).status_code
        == 201
    )
    assert default_of(night_id)["source"] == "youtube"
    upload = admin.post("/api/v1/videos/upload", data={"track_id": night_id},
                        files={"file": ("night.webm", b"\x1aE\xdf\xa3" + bytes(500), "video/webm")})  # fmt: skip
    assert upload.status_code == 201, upload.text
    assert default_of(night_id)["id"] == upload.json()["id"]

    # A person making the YouTube video the default again is kept when the file is linked again (a scan).
    youtube_id = db.scalar(select(MusicVideo.id).where(MusicVideo.source_ref == "nightVid001"))
    assert (
        admin.patch(f"/api/v1/tracks/{night_id}/videos/{youtube_id}", json={"is_default": True}).status_code
        == 200
    )
    db.expire_all()
    uploaded = db.get(MusicVideo, uuid.UUID(upload.json()["id"]))
    assert uploaded is not None
    videos.link(db, uuid.UUID(night_id), uploaded, status="confirmed", confidence=1.0)
    db.commit()
    assert default_of(night_id)["source"] == "youtube"

    # A file suggested by matching takes the default when a person confirms it in review.
    clip = MusicVideo(
        source_kind="local", source_ref=str(uuid.uuid4()), title="Night Drive (Live)", kind="live"
    )
    db.add(clip)
    db.flush()
    videos.link(db, uuid.UUID(night_id), clip, status="suggested", confidence=0.6)
    db.commit()
    assert default_of(night_id)["source"] == "youtube"
    assert (
        admin.patch(f"/api/v1/tracks/{night_id}/videos/{clip.id}", json={"status": "confirmed"}).status_code
        == 200
    )
    assert default_of(night_id)["id"] == str(clip.id)

    # A downloaded copy of the default YouTube video becomes the default; the YouTube video says it has a copy.
    fake.add(VEVO, "Highway Band - Open Road (Official Video)", uploader="HighwayBandVEVO", duration_s=205)
    admin.post(f"/api/v1/tracks/{road_id}/videos", json={"url": f"https://www.youtube.com/watch?v={VEVO}"})
    assert default_of(road_id)["source"] == "youtube"
    grant(admin, "video", f"https://www.youtube.com/watch?v={VEVO}")

    def acquire_video(ref: Any, workdir: Path, progress: Any, *, max_bytes: int) -> Path:
        workdir.mkdir(parents=True, exist_ok=True)
        path = workdir / f"{ref.id}.mp4"
        path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(100))
        return path

    fake.acquire_video = acquire_video  # type: ignore[attr-defined]
    vevo = db.scalar(select(MusicVideo.id).where(MusicVideo.source_ref == VEVO))
    assert admin.post(f"/api/v1/videos/{vevo}/download").status_code == 202
    assert run_jobs(db) == ["completed"]
    db.expire_all()
    copy = default_of(road_id)
    assert copy["source"] == "local" and copy["playback"]["type"] == "file"
    items = admin.get(f"/api/v1/tracks/{road_id}/videos").json()["items"]
    assert next(i for i in items if i["video"]["source"] == "youtube")["video"]["local_copy"] is True


def test_score_rules() -> None:
    track = videos.Track(
        title="Open Road", title_normalized="open road", duration_ms=200_000, version_tags=[]
    )
    assert (
        videos.score(
            track, ["Highway Band"], "Highway Band - Open Road (Official Video)", "HighwayBandVEVO", 203
        )[0]
        >= 0.85
    )
    assert videos.score(track, ["Highway Band"], "Something Else", "HighwayBandVEVO", 200)[0] == 0.0
    assert (
        videos.score(track, ["Highway Band"], "Open Road", "Highway Band - Topic", 200)[0] == 0.0
    )  # audio art track
    assert videos.score(track, ["Highway Band"], "Open Road (Remix)", "DJ", 200)[0] == 0.0


def test_new_tracks_are_matched_automatically_when_enabled(
    lib: dict[str, Any], db: Session, fake: FakeProvider
) -> None:
    admin: ApiClient = lib["admin"]
    fake.add(
        "nightOff001",
        "Neon Coast - Night Drive (Official Music Video)",
        uploader="Neon Coast",
        duration_s=211,
    )
    fake.search_results["neon coast night drive official video"] = ["nightOff001"]
    assert videos.auto_match_recent(db) == 0  # off by default
    current = admin.get("/api/v1/settings/videos").json()
    assert admin.put("/api/v1/settings/videos", json={**current, "auto_match": True}).status_code == 200
    db.expire_all()
    assert videos.auto_match_recent(db) == 1
    db.commit()
    assert videos.auto_match_recent(db) == 0  # each track is looked up once a month
    night = admin.get(f"/api/v1/tracks/{lib['tracks']['Night Drive']}/videos").json()["items"]
    assert night[0]["status"] == "confirmed" and night[0]["same_recording"] is True
