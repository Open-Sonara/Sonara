"""Music videos: a track's videos, review of suggestions, local and uploaded files, streaming, captions, hardware
transcoding status, preferences."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import JSONResponse, Response
from pydantic import Field

from sonara.api.deps import DB, ClientIP, require
from sonara.core.errors import NotFound
from sonara.models import MusicVideo, Track, User
from sonara.models.videos import VIDEO_KINDS
from sonara.schemas.common import Schema
from sonara.services import audit
from sonara.services.storage import enforce
from sonara.services.videos import captions, plays
from sonara.services.videos import service as videos
from sonara.worker import dispatch

router = APIRouter(tags=["videos"])
Viewer = Annotated[User, Depends(require("library.stream"))]
Editor = Annotated[User, Depends(require("metadata.edit"))]
Manager = Annotated[User, Depends(require("library.manage"))]
Requester = Annotated[User, Depends(require("acquisition.request"))]
Kind = Literal["official", "lyric", "live", "acoustic", "visualizer", "user", "alternate"]


class AddVideoIn(Schema):
    url: str = Field(min_length=10, max_length=500)
    kind: Kind | None = None
    title: str | None = Field(default=None, max_length=500)


class LinkPatch(Schema):
    status: Literal["suggested", "confirmed", "rejected"] | None = None
    sync_offset_ms: int | None = Field(default=None, ge=-600_000, le=600_000)
    same_recording: bool | None = None
    is_default: bool | None = None
    kind: Kind | None = None


class PreferencesIn(Schema):
    prefer_video: bool | None = None
    auto_acquire: Literal["never", "requested", "liked", "playlists", "artists"] | None = None
    playlist_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    artist_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    quality: Literal["auto", "original", "1080p", "720p", "480p"] | None = None


def _track(db: DB, track_id: uuid.UUID) -> Track:
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    return track


def _video(db: DB, video_id: uuid.UUID) -> MusicVideo:
    video = db.get(MusicVideo, video_id)
    if video is None:
        raise NotFound("Video not found.")
    return video


def _prefs(row: Any) -> dict[str, Any]:
    return {"prefer_video": row.prefer_video, "auto_acquire": row.auto_acquire, "playlist_ids": list(row.playlist_ids or []),
            "artist_ids": list(row.artist_ids or []), "quality": row.quality}  # fmt: skip


@router.get("/tracks/{track_id}/videos")
def track_videos(track_id: uuid.UUID, db: DB, _: Viewer, include_rejected: bool = False) -> dict[str, Any]:
    _track(db, track_id)
    return {
        "items": videos.links_for(db, track_id, include_rejected=include_rejected),
        "kinds": list(VIDEO_KINDS),
    }


@router.post("/tracks/{track_id}/videos", status_code=status.HTTP_201_CREATED)
def add_video(track_id: uuid.UUID, body: AddVideoIn, db: DB, user: Editor, ip: ClientIP) -> dict[str, Any]:
    """Link a YouTube, Vimeo or Dailymotion video to the track (it plays in that service's embedded player)."""
    link = videos.add_link(db, user, _track(db, track_id), body.url, kind=body.kind, title=body.title)
    audit.record(db, "video.link", actor=user, target_type="track", target_id=track_id, ip_address=ip,
                 details={"video_id": str(link.video_id)})  # fmt: skip
    return {"items": videos.links_for(db, track_id)}


@router.post("/tracks/{track_id}/videos/match", status_code=status.HTTP_202_ACCEPTED)
def match_videos(track_id: uuid.UUID, db: DB, _: Editor) -> dict[str, bool]:
    """Search for the track's videos in the background (suggestions appear for review)."""
    _track(db, track_id)
    dispatch.enqueue_after_commit(db, "videos.match", queue="default", track_ids=[str(track_id)])
    return {"queued": True}


@router.patch("/tracks/{track_id}/videos/{video_id}")
def update_link(
    track_id: uuid.UUID, video_id: uuid.UUID, body: LinkPatch, db: DB, user: Editor
) -> dict[str, Any]:
    videos.update_link(db, user, track_id, video_id, body.model_dump(exclude_unset=True))
    return {"items": videos.links_for(db, track_id, include_rejected=True)}


@router.delete("/tracks/{track_id}/videos/{video_id}", status_code=status.HTTP_204_NO_CONTENT)
def unlink(track_id: uuid.UUID, video_id: uuid.UUID, db: DB, _: Editor) -> None:
    videos.unlink(db, track_id, video_id)


@router.get("/videos/review")
def review(db: DB, _: Editor, limit: Annotated[int, Query(ge=1, le=100)] = 50) -> dict[str, Any]:
    """Suggested videos waiting for a decision, best first."""
    from sqlalchemy import select

    from sonara.models import TrackVideoLink

    rows = db.execute(select(TrackVideoLink.track_id).where(TrackVideoLink.status == "suggested")
                      .order_by(TrackVideoLink.confidence.desc()).limit(limit)).scalars()  # fmt: skip
    items = []
    for track_id in dict.fromkeys(rows):
        track = db.get(Track, track_id)
        if track is not None:
            items.append({"track_id": str(track_id), "title": track.title,
                          "videos": [v for v in videos.links_for(db, track_id) if v["status"] == "suggested"]})  # fmt: skip
    return {"items": items}


@router.get("/videos/hardware")
def hardware(db: DB, _: Manager) -> dict[str, Any]:
    """Hardware encoders FFmpeg offers, the one chosen in the video settings, and the last hardware failure."""
    return videos.hardware_status(db)


@router.get("/videos/{video_id}")
def get_video(video_id: uuid.UUID, db: DB, _: Viewer) -> dict[str, Any]:
    return videos.video_json(db, _video(db, video_id))


@router.head("/videos/{video_id}/stream", include_in_schema=False, response_model=None)
@router.get("/videos/{video_id}/stream", response_model=None)
def stream(video_id: uuid.UUID, request: Request, db: DB, user: Viewer,
           quality: Annotated[Literal["original", "1080p", "720p", "480p"], Query()] = "original",
           proxy: bool = False,
           purpose: Annotated[Literal["stream", "prefetch", "offline", "sync"], Query()] = "stream",
           device_id: uuid.UUID | None = None) -> Response:  # fmt: skip
    """A video with range support. ``202`` while a browser-friendly copy is being prepared. A video on a storage
    location streams through Sonara, or answers ``307`` to a short-lived link when the location streams direct
    (``proxy=1`` prevents that). ``purpose`` and ``device_id`` (the caller's device) are recorded with the transfer
    and change nothing else."""
    from sonara.services.storage import metering

    _video(db, video_id)
    found = videos.stream_target(db, video_id, quality)
    if found is None:
        return JSONResponse(
            {"preparing": True, "retry_after_s": 10}, status_code=202, headers={"Retry-After": "10"}
        )
    headers = {"Cache-Control": "private, max-age=3600"}
    meter = (
        metering.meter_for(request, user=user, purpose=purpose, device_id=device_id, media_type="video",
                           duration_s=(found.file.duration_ms or 0) / 1000 or None,
                           bitrate_kbps=found.file.bitrate_kbps)
        if metering.wanted(db)
        else None
    )  # fmt: skip
    # Phase 34: the stream authorization step (None without anything to enforce and without remote storage)
    guard = enforce.guard_for(db, request, user=user, device_id=None, asset=found.file, track_id=None,
                              media_type="video")  # fmt: skip
    if found.path is not None:
        response: Response = metering.file_response(
            found.path, meter=meter, location_id=found.file.storage_location_id,
            delivery="local" if quality == "original" else "transcoded", media_type=found.media_type,
            headers=headers)  # fmt: skip
        return guard.serve_file(response, None, "local", cloud=False) if guard is not None else response
    return _remote_original(db, found, request, user, allow_direct=not proxy, headers=headers, meter=meter,
                            guard=guard)  # fmt: skip


def _remote_original(db: DB, found: videos.VideoStream, request: Request, user: User, *, allow_direct: bool,
                     headers: dict[str, str], meter: Any = None,
                     guard: enforce.Guard | None = None) -> Response:  # fmt: skip
    from sonara.models import StorageLocation
    from sonara.services.storage import media as storage_media
    from sonara.services.storage.base import ObjectArchived, ObjectNotFound, StorageError

    file = found.file
    location = db.get(StorageLocation, file.storage_location_id)
    if location is None or not location.enabled:
        raise storage_media.MediaUnavailable("unavailable")
    try:
        response: Response = storage_media.stream_object(
            db, location, file.relative_path, request, user=user, media_type=found.media_type, size=file.size_bytes,
            etag=file.object_etag, last_modified=file.mtime, allow_direct=allow_direct, headers=headers,
            meter=meter, guard=guard)  # fmt: skip
    except ObjectArchived as exc:
        raise storage_media.MediaUnavailable("archived") from exc
    except ObjectNotFound as exc:
        raise storage_media.MediaUnavailable(
            "missing", "The video file is missing from its storage location."
        ) from exc
    except StorageError as exc:
        raise storage_media.MediaUnavailable("unavailable") from exc
    return response


@router.post("/videos/{video_id}/plays")
def count_play(video_id: uuid.UUID, db: DB, user: Viewer) -> dict[str, bool]:
    """The video was watched for at least its ``counts_after_ms``: count one play for this person. ``counted`` is false
    with the listening history off, in a private session, or when the same play was reported before."""
    return {"counted": plays.record(db, user, _video(db, video_id))}


@router.get("/videos/{video_id}/captions")
def list_captions(video_id: uuid.UUID, db: DB, _: Viewer) -> dict[str, Any]:
    _video(db, video_id)
    return {"items": [captions.caption_json(c) for c in captions.for_video(db, video_id)]}


@router.get("/videos/{video_id}/captions/{caption_id}.vtt", response_class=Response)
def caption_file(video_id: uuid.UUID, caption_id: uuid.UUID, db: DB, _: Viewer) -> Response:
    caption = captions.get(db, video_id, caption_id)
    return Response(caption.content, media_type="text/vtt; charset=utf-8",
                    headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})  # fmt: skip


@router.post("/videos/{video_id}/captions", status_code=status.HTTP_201_CREATED)
def upload_captions(video_id: uuid.UUID, db: DB, user: Editor, ip: ClientIP, file: Annotated[UploadFile, File()],
                    language: Annotated[str | None, Form(max_length=16)] = None,
                    label: Annotated[str | None, Form(max_length=100)] = None) -> dict[str, Any]:  # fmt: skip
    """Add a WebVTT or SubRip caption file to a local or uploaded video."""
    data = file.file.read(captions.MAX_BYTES + 1)
    caption = captions.upload(db, user, _video(db, video_id), data, language=language or None, label=label)
    audit.record(db, "video.captions.upload", actor=user, target_type="video", target_id=video_id, ip_address=ip,
                 details={"caption_id": str(caption.id), "language": caption.language})  # fmt: skip
    return captions.caption_json(caption)


@router.delete("/videos/{video_id}/captions/{caption_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_captions(video_id: uuid.UUID, caption_id: uuid.UUID, db: DB, user: Editor, ip: ClientIP) -> None:
    captions.delete(db, captions.get(db, video_id, caption_id))
    audit.record(db, "video.captions.delete", actor=user, target_type="video", target_id=video_id, ip_address=ip,
                 details={"caption_id": str(caption_id)})  # fmt: skip


@router.post("/videos/{video_id}/download", status_code=status.HTTP_202_ACCEPTED)
def download(video_id: uuid.UUID, db: DB, user: Requester) -> dict[str, Any]:
    """Keep a local copy of a YouTube video — only from sources an administrator authorized."""
    result = videos.request_download(db, user, _video(db, video_id))
    return {"job_id": result.job.id, "state": result.job.state, "created": result.created}


@router.post("/videos/upload", status_code=status.HTTP_201_CREATED)
def upload(db: DB, user: Editor, file: Annotated[UploadFile, File()],
           track_id: Annotated[uuid.UUID | None, Form()] = None) -> dict[str, Any]:  # fmt: skip
    row = videos.upload(db, user, file.filename or "video.mp4", file.file, track_id=track_id)
    assert row.video_id is not None
    return videos.video_json(db, _video(db, row.video_id))


@router.post("/videos/scan", status_code=status.HTTP_202_ACCEPTED)
def scan(db: DB, _: Manager) -> dict[str, bool]:
    dispatch.enqueue_after_commit(db, "videos.scan", queue="default")
    return {"queued": True}


@router.get("/videos")
def status_overview(db: DB, _: Viewer) -> dict[str, Any]:
    from sqlalchemy import func, select

    from sonara.models import TrackVideoLink, VideoFile
    from sonara.services.videos import media

    cfg = videos.settings(db)
    return {
        "enabled": cfg.enabled, "videos_dir": str(videos.videos_dir()), "ffmpeg_available": media.ffmpeg() is not None,
        "used_bytes": videos.used_bytes(db), "quota_bytes": cfg.quota_gb * 1024**3,
        "files": db.scalar(select(func.count()).select_from(VideoFile).where(VideoFile.status == "present")) or 0,
        "linked_tracks": db.scalar(select(func.count(func.distinct(TrackVideoLink.track_id)))
                                   .where(TrackVideoLink.status == "confirmed")) or 0,
        "suggestions": db.scalar(select(func.count()).select_from(TrackVideoLink).where(TrackVideoLink.status == "suggested")) or 0,
    }  # fmt: skip


@router.get("/me/video-preferences")
def get_preferences(db: DB, user: Viewer) -> dict[str, Any]:
    return _prefs(videos.preferences(db, user))


@router.put("/me/video-preferences")
def put_preferences(body: PreferencesIn, db: DB, user: Viewer) -> dict[str, Any]:
    return _prefs(videos.update_preferences(db, user, body.model_dump(exclude_unset=True)))
