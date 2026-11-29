"""What a song downloaded from YouTube gets from the video it came from.

- **Its video.** The video is linked to the track, confirmed (someone chose that link) and marked as the same
  recording, so it plays in sync: the audio was taken from it. YouTube's auto-generated "Artist - Topic" uploads are
  left out: they show a still image of the cover, not a video.
- **A cover, when it has none.** The video's thumbnail, cropped to a square (letterbox bars trimmed), becomes the
  track's and album's artwork. It's stored as a fallback (artwork source ``video``): a cover in the file, one from
  the Cover Art Archive or one a person picks replaces it.

New downloads get both right away; songs downloaded before this existed catch up a few at a time with the video
scan.
"""

from __future__ import annotations

import contextlib
import io
import logging
import re
import uuid
import warnings

import httpx
from PIL import Image, UnidentifiedImageError
from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.models import Album, AudioFile, DownloadJob, MusicVideo, Track, TrackVideoLink

logger = logging.getLogger(__name__)

SOURCE_PREFIX = "youtube:video:"
THUMBNAILS = ("maxresdefault", "sddefault", "hqdefault")  # largest first; maxres is missing for older videos
MIN_COVER_PX = 120
DARK = 18  # a pixel this dark (0-255) counts as part of a letterbox bar
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_TOPIC = re.compile(r"\s+-\s+topic$", re.IGNORECASE)
_CURSOR = "videos:sources:cursor"
_DONE = "videos:sources:done:"


def is_art_track(uploader: str | None) -> bool:
    """YouTube's auto-generated "Artist - Topic" uploads: a still image of the cover over the audio."""
    return bool(uploader and _TOPIC.search(uploader.strip()))


# --- the video ------------------------------------------------------------------------------------------------


def link_source_video(db: Session, track: Track, video_id: str, *, title: str | None, uploader: str | None,
                      channel_id: str | None = None, duration_s: int | None = None) -> TrackVideoLink | None:  # fmt: skip
    """Link the YouTube video a track was downloaded from (None when videos are off or it's an art track)."""
    from sonara.services.videos import service

    if not _VIDEO_ID.match(video_id) or not service.settings(db).enabled or is_art_track(uploader):
        return None
    artists = service._artists(db, track)
    official = service._is_official(uploader, artists)
    video_title = (title or "").strip() or track.title
    video = service._video_for(db, source_kind="youtube", source_ref=video_id, title=video_title,
                               artist=", ".join(artists) or None, kind=service.kind_from_title(video_title, official=official),
                               official=official, channel=(uploader or "")[:200] or None, channel_id=channel_id,
                               duration_ms=duration_s * 1000 if duration_s else None)  # fmt: skip
    row = service.link(db, track.id, video, status="confirmed", confidence=1.0, same_recording=True)
    if row.status != "rejected":
        row.same_recording = True  # the audio came from this video: it plays in sync
    return row


# --- the cover ------------------------------------------------------------------------------------------------


def square_cover(data: bytes) -> bytes | None:
    """A square JPEG from a video thumbnail: letterbox and pillarbox bars trimmed, then the centre kept."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            opened = Image.open(io.BytesIO(data))
            opened.load()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):  # fmt: skip
        return None
    image: Image.Image = opened.convert("RGB")
    width, height = image.size
    box = image.convert("L").point(lambda v: 255 if v > DARK else 0).getbbox()
    # Only bars are trimmed: a mostly dark picture keeps its size.
    if box and box[2] - box[0] >= width * 0.4 and box[3] - box[1] >= height * 0.4:
        image = image.crop(box)
        width, height = image.size
    side = min(width, height)
    if side < MIN_COVER_PX:
        return None
    left, top = (width - side) // 2, (height - side) // 2
    out = io.BytesIO()
    image.crop((left, top, left + side, top + side)).save(out, "JPEG", quality=90)
    return out.getvalue()


def fetch_thumbnail(video_id: str) -> bytes | None:
    """The largest thumbnail YouTube has for a video (network)."""
    from sonara.core import outbound

    if not _VIDEO_ID.match(video_id):
        return None
    for name in THUMBNAILS:
        try:
            _, response = outbound.fetch(f"https://i.ytimg.com/vi/{video_id}/{name}.jpg", allow_http=False,
                                         max_bytes=4 * 1024 * 1024, timeout=15)  # fmt: skip
        except (outbound.UnsafeDestination, httpx.HTTPError):
            return None
        if response.status_code == 200 and response.content:
            return response.content
    return None


def needs_cover(db: Session, audio: AudioFile, track: Track) -> bool:
    album = db.get(Album, track.album_id) if track.album_id else None
    return audio.artwork_id is None and (album is None or album.artwork_id is None)


def apply_cover(db: Session, track: Track, audio: AudioFile, video_id: str) -> bool:
    """Give a track without artwork its video's thumbnail as a cover (and its album, when that has none)."""
    from sonara.services.library import artwork as artwork_service

    if not needs_cover(db, audio, track):
        return False
    data = fetch_thumbnail(video_id)
    cover = square_cover(data) if data else None
    if cover is None:
        return False
    try:
        art = artwork_service.store_image(db, cover, source="video")
    except artwork_service.InvalidImage:
        return False
    audio.artwork_id = art.id
    album = db.get(Album, track.album_id) if track.album_id else None
    if album is not None and album.artwork_id is None:
        album.artwork_id = art.id
    db.flush()
    return True


# --- after a download, and catching up ---------------------------------------------------------------------------


def after_download(track_id: uuid.UUID, audio_id: uuid.UUID, video_id: str, *, title: str | None,
                   uploader: str | None, channel_id: str | None, duration_s: int | None) -> None:  # fmt: skip
    """Link the video and fetch a cover for a song just downloaded from YouTube. Never fails the download."""
    from sonara.db.session import get_sessionmaker

    try:
        with get_sessionmaker()() as db:
            track, audio = db.get(Track, track_id), db.get(AudioFile, audio_id)
            if track is None or audio is None:
                return
            link_source_video(db, track, video_id, title=title, uploader=uploader, channel_id=channel_id,
                              duration_s=duration_s)  # fmt: skip
            db.commit()
            apply_cover(db, track, audio, video_id)
            db.commit()
    except Exception:
        logger.exception("could not use the source video of a download", extra={"track_id": str(track_id)})


def _needing(videos_on: bool) -> ColumnElement[bool]:
    """SQL condition: a YouTube download whose track still lacks its video link or any cover."""
    ref = func.substr(AudioFile.source_key, len(SOURCE_PREFIX) + 1)
    linked = exists().where(
        TrackVideoLink.track_id == AudioFile.track_id,
        TrackVideoLink.video_id == MusicVideo.id,
        MusicVideo.source_kind == "youtube",
        MusicVideo.source_ref == ref,
    )
    album_art = exists().where(
        Track.id == AudioFile.track_id, Album.id == Track.album_id, Album.artwork_id.is_not(None)
    )
    no_cover = and_(AudioFile.artwork_id.is_(None), ~album_art)
    return or_(~linked, no_cover) if videos_on else no_cover


def catch_up(db: Session, *, limit: int = 20) -> dict[str, int]:
    """Songs downloaded from YouTube before Sonara used their videos: link videos and add covers, a few per run.

    Walks the downloads in order (a cursor in Redis), so every one is reached; each is tried at most once a month.
    """
    from sonara.core.redis import get_redis
    from sonara.services.videos import service

    counts = {"videos": 0, "covers": 0}
    redis = get_redis()
    try:
        cursor = redis.get(_CURSOR)
    except Exception:
        cursor = None
    videos_on = service.settings(db).enabled
    query = (
        select(AudioFile)
        .where(AudioFile.source_key.like(SOURCE_PREFIX + "%"), AudioFile.status == "present",
               AudioFile.track_id.is_not(None), _needing(videos_on))
        .order_by(AudioFile.id)
        .limit(limit * 5)
    )  # fmt: skip
    if cursor:
        with contextlib.suppress(ValueError):
            query = query.where(AudioFile.id > uuid.UUID(str(cursor)))
    rows = list(db.scalars(query))
    done = 0
    last: uuid.UUID | None = None
    for audio in rows:
        last = audio.id
        try:
            if not redis.set(_DONE + str(audio.id), "1", nx=True, ex=30 * 86400):
                continue
        except Exception:
            logger.debug("could not remember a source video check", exc_info=True)
        track = db.get(Track, audio.track_id)
        video_id = (audio.source_key or "")[len(SOURCE_PREFIX) :]
        if track is None or not _VIDEO_ID.match(video_id):
            continue
        job = db.scalar(
            select(DownloadJob).where(DownloadJob.result_track_id == track.id, DownloadJob.provider == "youtube")
            .order_by(DownloadJob.created_at.desc()).limit(1)
        )  # fmt: skip
        known = _video_row_id(db, video_id) if videos_on else None
        before = db.get(TrackVideoLink, (track.id, known)) if known else None
        row = link_source_video(db, track, video_id, title=track.source_title or track.title,
                                uploader=job.uploader if job else None, duration_s=job.duration_s if job else None)  # fmt: skip
        if row is not None and before is None:
            counts["videos"] += 1
        if apply_cover(db, track, audio, video_id):
            counts["covers"] += 1
        db.commit()
        done += 1
        if done >= limit:
            break
    with contextlib.suppress(Exception):
        if last is not None and (done >= limit or len(rows) == limit * 5):
            redis.set(_CURSOR, str(last))  # more to look at after this one
        else:
            redis.delete(_CURSOR)  # reached the end: start over next time (checked ones wait a month)
    return counts


def _video_row_id(db: Session, video_id: str) -> uuid.UUID | None:
    return db.scalar(
        select(MusicVideo.id).where(MusicVideo.source_kind == "youtube", MusicVideo.source_ref == video_id)
    )
