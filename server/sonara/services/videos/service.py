"""Music videos: adding, matching, linking, local files, uploads, playback information and acquisition.

A track can have several videos (official, lyric, live, acoustic, visualizer, user, alternate). YouTube, Vimeo and
Dailymotion videos play in the service's own embedded player (YouTube's privacy-enhanced domain, Vimeo with
``dnt``); local and uploaded files stream from Sonara, converted with FFmpeg when a browser can't play them as they
are, with captions (see :mod:`sonara.services.videos.captions`). Suggested matches carry a confidence and wait
for a person unless they are clearly the official video. Audio-only playback never depends on any of this.
"""

from __future__ import annotations

import contextlib
import logging
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.paths import safe_join, sanitize_component
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Favorite,
    MusicVideo,
    PlaylistEntry,
    Track,
    TrackArtist,
    TrackVideoLink,
    User,
    VideoFile,
    VideoPreferences,
)
from sonara.services import matching, service_keys
from sonara.services.library.catalog import role_ids
from sonara.services.library.text import fold
from sonara.services.videos import captions, media, plays

if TYPE_CHECKING:
    from sonara.services.settings import VideoSettings

logger = logging.getLogger(__name__)
AUTO_CONFIRM = 0.85
SUGGEST = 0.5
_KIND_WORDS = (("lyric", "lyric"), ("visuali", "visualizer"), ("acoustic", "acoustic"), ("live", "live"))
_VIMEO = re.compile(
    r"^https?://(?:www\.|player\.)?vimeo\.com/(?:video/|channels/[\w-]+/)?(\d{3,12})(?:[/?#]|$)", re.I
)
_DAILYMOTION = re.compile(
    r"^https?://(?:(?:www\.)?dailymotion\.com/(?:embed/)?video/|dai\.ly/)([a-zA-Z0-9]{5,12})(?:[/?#_]|$)",
    re.I,
)
_HW_PROBLEM = "videos:hardware:problem"
# Videos that play from a service's own player, and videos that are files Sonara has (the videos folder, uploads).
EMBEDDED_SOURCES = ("youtube", "vimeo", "dailymotion")
FILE_SOURCES = ("local", "upload")
_NOISE = re.compile(
    r"[\[(](official|music|video|audio|lyrics?|hd|4k|hq|visuali[sz]er|live|acoustic)[^\])]*[\])]", re.I
)


def settings(db: Session) -> VideoSettings:
    from sonara.services.settings import VideoSettings, get_group

    return get_group(db, "videos", VideoSettings)


def videos_dir() -> Path:
    return get_settings().resolved_videos_dir


def _require_enabled(db: Session) -> VideoSettings:
    cfg = settings(db)
    if not cfg.enabled:
        raise Forbidden("Music videos are turned off in the server settings.")
    return cfg


def kind_from_title(title: str, *, official: bool) -> str:
    lowered = title.lower()
    for word, kind in _KIND_WORDS:
        if word in lowered:
            return kind
    return "official" if official else "user"


def _artists(db: Session, track: Track) -> list[str]:
    ids = role_ids(track, "primary")
    names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all()) if ids else {}
    return [names[i] for i in ids if i in names]


# --- playback information -------------------------------------------------------------------------------------------


def playback(video: MusicVideo, file: VideoFile | None = None) -> dict[str, Any]:
    if video.source_kind == "youtube":
        return {"type": "youtube", "embed_url": f"https://www.youtube-nocookie.com/embed/{video.source_ref}",
                "watch_url": f"https://www.youtube.com/watch?v={video.source_ref}"}  # fmt: skip
    if video.source_kind == "vimeo":
        return {"type": "vimeo", "embed_url": f"https://player.vimeo.com/video/{video.source_ref}?dnt=1",
                "watch_url": f"https://vimeo.com/{video.source_ref}"}  # fmt: skip
    if video.source_kind == "dailymotion":
        return {"type": "dailymotion", "embed_url": f"https://www.dailymotion.com/embed/video/{video.source_ref}",
                "watch_url": f"https://www.dailymotion.com/video/{video.source_ref}"}  # fmt: skip
    direct = file is not None and media.playable(file.container, file.video_codec, file.audio_codec)
    qualities = ["original"] + [
        q for q, h in media.QUALITIES.items() if file is not None and (file.height or 0) >= h
    ]
    return {"type": "file", "stream_url": f"/api/v1/videos/{video.id}/stream", "direct": direct, "qualities": qualities,
            "width": file.width if file else None, "height": file.height if file else None}  # fmt: skip


def _downloaded_copy(db: Session, video: MusicVideo) -> bool:
    """Whether a YouTube video was downloaded: its copy is a video of its own (``store_acquired``), found by the
    file's source key."""
    return video.source_kind == "youtube" and db.scalar(select(VideoFile.id).where(
        VideoFile.source_key == f"youtube:video:{video.source_ref}", VideoFile.status == "present").limit(1)) is not None  # fmt: skip


def video_json(db: Session, video: MusicVideo) -> dict[str, Any]:
    file = db.scalar(
        select(VideoFile).where(VideoFile.video_id == video.id, VideoFile.status == "present").limit(1)
    )
    duration_ms = video.duration_ms or (file.duration_ms if file else None)
    return {"id": str(video.id), "title": video.title, "artist": video.artist, "kind": video.kind,
            "source": video.source_kind, "official": video.official, "channel": video.channel,
            "duration_ms": duration_ms, "counts_after_ms": plays.counts_after_ms(db, duration_ms),
            "thumbnail_artwork_id": str(video.thumbnail_artwork_id) if video.thumbnail_artwork_id else None,
            "thumbnail_url": (f"https://i.ytimg.com/vi/{video.source_ref}/hqdefault.jpg" if video.source_kind == "youtube"
                              else (f"/api/v1/artwork/{video.thumbnail_artwork_id}" if video.thumbnail_artwork_id else None)),
            "local_copy": file is not None or _downloaded_copy(db, video), "playback": playback(video, file),
            "captions": [captions.caption_json(c) for c in captions.for_video(db, video.id)]
            if video.source_kind in ("local", "upload") else []}  # fmt: skip


def links_for(db: Session, track_id: uuid.UUID, *, include_rejected: bool = False) -> list[dict[str, Any]]:
    query = select(TrackVideoLink, MusicVideo).join(MusicVideo, MusicVideo.id == TrackVideoLink.video_id).where(
        TrackVideoLink.track_id == track_id)  # fmt: skip
    if not include_rejected:
        query = query.where(TrackVideoLink.status != "rejected")
    rows = db.execute(
        query.order_by(
            TrackVideoLink.is_default.desc(), TrackVideoLink.status, TrackVideoLink.confidence.desc()
        )
    ).all()
    return [{"video": video_json(db, v), "status": link.status, "confidence": link.confidence,
             "same_recording": link.same_recording, "sync_offset_ms": link.sync_offset_ms, "is_default": link.is_default,
             "decided_at": link.decided_at} for link, v in rows]  # fmt: skip


def has_video(db: Session, track_id: uuid.UUID) -> bool:
    return db.scalar(select(TrackVideoLink.video_id).where(TrackVideoLink.track_id == track_id,
                                                           TrackVideoLink.status == "confirmed").limit(1)) is not None  # fmt: skip


# --- adding and linking ------------------------------------------------------------------------------------------------


def _video_for(db: Session, *, source_kind: str, source_ref: str, title: str, artist: str | None, kind: str,
               official: bool, channel: str | None = None, channel_id: str | None = None, duration_ms: int | None = None,
               user: User | None = None) -> MusicVideo:  # fmt: skip
    video = db.scalar(
        select(MusicVideo).where(MusicVideo.source_kind == source_kind, MusicVideo.source_ref == source_ref)
    )
    if video is None:
        video = MusicVideo(source_kind=source_kind, source_ref=source_ref, title=title[:500], artist=(artist or "")[:500] or None,
                           kind=kind, official=official, channel=channel, channel_id=channel_id, duration_ms=duration_ms,
                           created_by_id=user.id if user else None)  # fmt: skip
        db.add(video)
        db.flush()
    return video


def video_for(db: Session, *, source_kind: str, source_ref: str, title: str, artist: str | None, kind: str,
              official: bool, channel: str | None = None, channel_id: str | None = None,
              duration_ms: int | None = None) -> MusicVideo:  # fmt: skip
    """The catalog row of a video (created once per source and reference), e.g. one Sonara Watch found on a channel."""
    return _video_for(db, source_kind=source_kind, source_ref=source_ref, title=title, artist=artist, kind=kind,
                      official=official, channel=channel, channel_id=channel_id, duration_ms=duration_ms)  # fmt: skip


def link(db: Session, track_id: uuid.UUID, video: MusicVideo, *, status: str, confidence: float,
         same_recording: bool = False, actor: User | None = None) -> TrackVideoLink:  # fmt: skip
    row = db.get(TrackVideoLink, (track_id, video.id))
    was_confirmed = row is not None and row.status == "confirmed"
    if row is None:
        row = TrackVideoLink(track_id=track_id, video_id=video.id, status=status, confidence=round(confidence, 3),
                             same_recording=same_recording, is_default=False)  # fmt: skip
        db.add(row)
    elif row.status != "rejected" or actor is not None:  # a rejected suggestion isn't suggested again
        if actor is not None or status == "confirmed":
            row.status = status
        row.confidence = max(row.confidence, round(confidence, 3))
    if actor is not None:
        row.decided_by_id, row.decided_at = actor.id, utcnow()
    _settle_default(db, row, video, newly_confirmed=row.status == "confirmed" and not was_confirmed)
    db.flush()
    return row


def _settle_default(
    db: Session, row: TrackVideoLink, video: MusicVideo | None, *, newly_confirmed: bool
) -> None:
    """The default video of a confirmed link's track: the first confirmed video becomes it, and a video file just
    confirmed takes it over from a video that plays from a service (YouTube, Vimeo, Dailymotion), so the music video
    button plays your own copy. Only when the link is confirmed, so a service video a person makes the default again
    stays the default."""
    if row.status != "confirmed" or row.is_default:
        return
    db.flush()
    defaults = list(db.scalars(select(TrackVideoLink).where(TrackVideoLink.track_id == row.track_id,
                                                            TrackVideoLink.is_default.is_(True))))  # fmt: skip
    if defaults and not (newly_confirmed and video is not None and video.source_kind in FILE_SOURCES):
        return
    if defaults:
        sources = set(
            db.scalars(
                select(MusicVideo.source_kind).where(MusicVideo.id.in_([d.video_id for d in defaults]))
            )
        )
        if not sources <= set(EMBEDDED_SOURCES):
            return
    for other in defaults:
        other.is_default = False
    row.is_default = True


def add_youtube(
    db: Session, user: User, track: Track, url: str, *, kind: str | None, title: str | None
) -> TrackVideoLink:
    """A person links a YouTube video to a track (it plays in YouTube's embedded player)."""
    from sonara.providers.catalog.registry import get

    _require_enabled(db)
    provider = get("youtube")
    ref = provider.parse_url(url) if provider else None
    if ref is None or ref.kind != "track":
        raise ValidationFailed({"url": ["paste a link to one YouTube video"]})
    info = None
    with contextlib.suppress(Exception):
        from sonara.providers.acquisition import registry, youtube

        info = registry.get("youtube").describe(youtube.video(ref.id))
    artists = _artists(db, track)
    video_title = title or (info.title if info else None) or track.title
    official = bool(info and _is_official(info.uploader, artists))
    video = _video_for(db, source_kind="youtube", source_ref=ref.id, title=video_title, artist=", ".join(artists) or None,
                       kind=kind or kind_from_title(video_title, official=official), official=official,
                       channel=info.uploader if info else None, channel_id=info.channel_id if info else None,
                       duration_ms=int(info.duration_s * 1000) if info and info.duration_s else None, user=user)  # fmt: skip
    return link(db, track.id, video, status="confirmed", confidence=1.0, actor=user)


def _embed_details(kind: str, ref: str) -> dict[str, Any]:
    """Title, channel, duration and thumbnail of a Vimeo (oEmbed) or Dailymotion (public API) video."""
    from sonara.providers.catalog import http

    if kind == "vimeo":
        data = http.get_json(
            "vimeo", "https://vimeo.com/api/oembed.json", {"url": f"https://vimeo.com/{ref}"}
        )
        return {"title": data.get("title"), "channel": data.get("author_name"), "duration_s": data.get("duration"),
                "thumbnail": data.get("thumbnail_url")}  # fmt: skip
    data = http.get_json("dailymotion", f"https://api.dailymotion.com/video/{ref}",
                         {"fields": "title,owner.screenname,duration,thumbnail_720_url,private"})  # fmt: skip
    if data.get("private"):
        raise ValidationFailed({"url": ["that Dailymotion video is private"]})
    return {"title": data.get("title"), "channel": data.get("owner.screenname"), "duration_s": data.get("duration"),
            "thumbnail": data.get("thumbnail_720_url")}  # fmt: skip


def _store_thumbnail(db: Session, video: MusicVideo, url: Any) -> None:
    from sonara.core import outbound
    from sonara.services.library import artwork as artwork_service

    if video.thumbnail_artwork_id is not None or not isinstance(url, str) or not url.startswith("https://"):
        return
    try:
        _, response = outbound.fetch(url, max_bytes=4 * 1024 * 1024, allow_http=False)
    except (outbound.UnsafeDestination, httpx.HTTPError):
        return
    if response.status_code == 200:
        with contextlib.suppress(artwork_service.InvalidImage):
            video.thumbnail_artwork_id = artwork_service.store_image(db, response.content, source="video").id


def embed_source(url: str) -> tuple[str, str] | None:
    """``("vimeo" | "dailymotion", id)`` for a Vimeo or Dailymotion video address (YouTube: its provider parses it)."""
    text = url.strip()
    for name, pattern in (("vimeo", _VIMEO), ("dailymotion", _DAILYMOTION)):
        if m := pattern.match(text):
            return name, m[1]
    return None


def add_link(
    db: Session, user: User, track: Track, url: str, *, kind: str | None, title: str | None
) -> TrackVideoLink:
    """A person links a YouTube, Vimeo or Dailymotion video to a track (it plays in that service's player)."""
    from sonara.providers.catalog.base import ProviderError

    text = url.strip()
    found = [(name, m[1]) for name, pattern in (("vimeo", _VIMEO), ("dailymotion", _DAILYMOTION))
             if (m := pattern.match(text))]  # fmt: skip
    if not found:
        return add_youtube(db, user, track, text, kind=kind, title=title)
    _require_enabled(db)
    from sonara.services import providers

    source_kind, ref = found[0]
    if source_kind in providers.disabled(db):
        raise Forbidden("An administrator turned this integration off.")
    try:
        info = _embed_details(source_kind, ref)
    except ProviderError as exc:
        raise ValidationFailed({"url": [f"the video couldn't be found ({exc})"]}) from exc
    artists = _artists(db, track)
    video_title = title or str(info.get("title") or "") or track.title
    channel = str(info.get("channel") or "")[:200] or None
    official = _is_official(channel, artists)
    duration = info.get("duration_s")
    video = _video_for(db, source_kind=source_kind, source_ref=ref, title=video_title, artist=", ".join(artists) or None,
                       kind=kind or kind_from_title(video_title, official=official), official=official, channel=channel,
                       duration_ms=int(duration * 1000) if isinstance(duration, int | float) and duration > 0 else None,
                       user=user)  # fmt: skip
    _store_thumbnail(db, video, info.get("thumbnail"))
    return link(db, track.id, video, status="confirmed", confidence=1.0, actor=user)


def update_link(
    db: Session, user: User, track_id: uuid.UUID, video_id: uuid.UUID, values: dict[str, Any]
) -> TrackVideoLink:
    row = db.get(TrackVideoLink, (track_id, video_id))
    if row is None:
        raise NotFound("This video isn't linked to the track.")
    was_confirmed = row.status == "confirmed"
    if "status" in values and values["status"] is not None:
        row.status = values["status"]
        row.decided_by_id, row.decided_at = user.id, utcnow()
    for name in ("sync_offset_ms", "same_recording"):
        if name in values and values[name] is not None:
            setattr(row, name, values[name])
    if values.get("is_default"):
        for other in db.scalars(select(TrackVideoLink).where(TrackVideoLink.track_id == track_id)):
            other.is_default = other.video_id == video_id
    elif not was_confirmed and row.status == "confirmed":
        _settle_default(db, row, db.get(MusicVideo, video_id), newly_confirmed=True)
    if values.get("kind"):
        video = db.get(MusicVideo, video_id)
        if video is not None:
            video.kind = values["kind"]
    if row.status == "rejected":
        row.is_default = False
    db.flush()
    return row


def unlink(db: Session, track_id: uuid.UUID, video_id: uuid.UUID) -> None:
    row = db.get(TrackVideoLink, (track_id, video_id))
    if row is None:
        raise NotFound("This video isn't linked to the track.")
    db.delete(row)
    db.flush()


# --- automatic matching ----------------------------------------------------------------------------------------------


def _is_official(uploader: str | None, artists: list[str]) -> bool:
    if not uploader:
        return False
    up = fold(uploader).replace(" ", "")
    return up.endswith("vevo") or any(fold(a).replace(" ", "") in up for a in artists if a)


def score(
    track: Track, artists: list[str], title: str, uploader: str | None, duration_s: int | None,
    album: str | None = None,
) -> tuple[float, str, bool]:  # fmt: skip
    """(confidence, kind, official) for a video found for ``track`` (title, artist, channel, version, duration and
    album)."""
    t = fold(title)
    core = fold(matching.core_title(track.title) or track.title)
    if not core or (core not in fold(_NOISE.sub(" ", title)) and core not in t):
        return 0.0, "user", False
    if uploader and uploader.endswith(" - Topic"):
        return 0.0, "user", False  # art-track uploads are audio, not videos
    official = _is_official(uploader, artists) or "official video" in t or "official music video" in t
    kind = kind_from_title(title, official=official)
    versions = set(track.version_tags or [])
    if kind == "live" and "live" not in versions:
        return 0.0, kind, official  # a live video of a studio track is another recording
    if any(word in t for word in ("cover", "karaoke", "reaction", "tutorial")) or (
        "remix" in t and "remix" not in versions
    ):
        return 0.0, kind, official
    artist_ok = any(fold(a) in t or (uploader and fold(a) in fold(uploader)) for a in artists if a)
    duration = 0.0
    if duration_s and track.duration_ms:
        diff = abs(duration_s * 1000 - track.duration_ms) / 1000
        duration = 1.0 if diff <= 5 else 0.5 if diff <= 45 else 0.0
    confidence = 0.4 + 0.25 * artist_ok + 0.2 * official + 0.15 * duration
    if album and len(fold(album)) > 3 and fold(album) != core and fold(album) in t:
        confidence += 0.05  # the release named in the title
    if kind in ("lyric", "visualizer"):
        confidence -= 0.1
    return round(min(1.0, confidence), 3), kind, official


def musicbrainz_videos(db: Session, track: Track) -> list[str]:
    """YouTube video ids MusicBrainz links to the track's recording (when MusicBrainz enrichment is on)."""
    from sonara.providers.metadata import musicbrainz as mb
    from sonara.services.metadata import enrichment

    if track.musicbrainz_recording_id is None or not enrichment.config(db).musicbrainz:
        return []
    try:
        return mb.youtube_videos(
            str(track.musicbrainz_recording_id), contact=service_keys.get("musicbrainz_contact")
        )
    except mb.MusicBrainzError as exc:
        logger.info(
            "MusicBrainz video links unavailable", extra={"track_id": str(track.id), "reason": str(exc)}
        )
        return []


def _listed(db: Session, track: Track, artists: list[str]) -> list[TrackVideoLink]:
    """Videos MusicBrainz lists for this recording: a curated identity, so the official one is confirmed."""
    from sonara.providers.acquisition import registry, youtube
    from sonara.providers.acquisition.base import AcquisitionError

    out: list[TrackVideoLink] = []
    for video_id in musicbrainz_videos(db, track)[:3]:
        try:
            info = registry.get("youtube").describe(youtube.video(video_id))
        except (AcquisitionError, OSError):
            continue
        if info.is_live or info.availability in ("private", "needs_auth", "subscriber_only", "premium_only"):
            continue
        official = _is_official(info.uploader, artists) or "official" in fold(info.title)
        kind = kind_from_title(info.title, official=True)
        video = _video_for(db, source_kind="youtube", source_ref=video_id, title=info.title, artist=", ".join(artists) or None,
                           kind=kind, official=official, channel=info.uploader, channel_id=info.channel_id,
                           duration_ms=int(info.duration_s * 1000) if info.duration_s else None)  # fmt: skip
        same = bool(
            info.duration_s and track.duration_ms and abs(info.duration_s * 1000 - track.duration_ms) <= 2000
        )
        sure = kind == "official" and not any(row.status == "confirmed" for row in out)
        out.append(link(db, track.id, video, status="confirmed" if sure else "suggested", confidence=0.95,
                        same_recording=same))  # fmt: skip
    return out


def match_track(db: Session, track: Track) -> list[TrackVideoLink]:
    """Suggest the track's videos: those MusicBrainz lists for the recording first, then a YouTube search, then
    what music video modules know (the official one confirmed when it is clear; everything else waits for review)."""
    from sonara.services import providers

    disabled = providers.disabled(db)
    artists = _artists(db, track)
    album = db.get(Album, track.album_id) if track.album_id else None
    out = _youtube_matches(db, track, artists, album) if "youtube" not in disabled else []
    return out + module_matches(db, track, artists, album, disabled, out)


def module_matches(db: Session, track: Track, artists: list[str], album: Album | None, disabled: set[str],
                   existing: list[TrackVideoLink]) -> list[TrackVideoLink]:  # fmt: skip
    """Videos from modules with the ``music_videos`` provider capability, scored like YouTube's results: Sonara's
    own score (title, artist, channel, version, duration, album), never above the module's confidence. A module
    that fails is skipped."""
    from sonara.providers.catalog.base import Capability, ExternalTrack, ProviderError
    from sonara.providers.catalog.registry import module_providers

    found = [p for p in module_providers() if p.id not in disabled and p.supports(Capability.MUSIC_VIDEOS)]
    if not found:
        return []
    wanted = ExternalTrack(provider="local", id=str(track.id), title=track.title, artists=artists,
                           album=album.title if album else None, duration_ms=track.duration_ms, isrc=track.isrc)  # fmt: skip
    recording = str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None
    confirmed = any(row.status == "confirmed" for row in existing)
    known = {row.video_id for row in existing}
    out: list[TrackVideoLink] = []
    for provider in found:
        try:
            videos = provider.get_music_videos(wanted, recording_id=recording, limit=5)
        except ProviderError as exc:
            logger.info("module video lookup failed", extra={"provider": provider.id, "reason": str(exc)})
            continue
        for item in videos:
            if item["source_kind"] in disabled:
                continue  # that video service is switched off here
            duration_s = int(item["duration_ms"] / 1000) if item["duration_ms"] else None
            confidence, kind, official = score(track, artists, item["title"], item["channel"], duration_s,
                                               album.title if album else None)  # fmt: skip
            if item["confidence"] is not None:
                confidence = round(min(confidence, item["confidence"]), 3)
            kind = item["kind"] or kind
            if confidence < SUGGEST:
                continue
            video = _video_for(db, source_kind=item["source_kind"], source_ref=item["source_ref"], title=item["title"],
                               artist=", ".join(artists) or None, kind=kind, official=official, channel=item["channel"],
                               duration_ms=item["duration_ms"])  # fmt: skip
            if video.id in known:
                continue
            sure = confidence >= AUTO_CONFIRM and official and kind == "official" and not confirmed
            same = bool(item["duration_ms"] and track.duration_ms
                        and abs(item["duration_ms"] - track.duration_ms) <= 2000)  # fmt: skip
            row = link(db, track.id, video, status="confirmed" if sure else "suggested", confidence=confidence,
                       same_recording=same)  # fmt: skip
            confirmed = confirmed or row.status == "confirmed"
            known.add(video.id)
            out.append(row)
    return out


def _youtube_matches(
    db: Session, track: Track, artists: list[str], album: Album | None
) -> list[TrackVideoLink]:
    from sonara.providers.acquisition import registry
    from sonara.providers.acquisition.base import AcquisitionError

    listed = _listed(db, track, artists)
    query = f"{artists[0] if artists else ''} {track.title} official video".strip()
    try:
        found = registry.get("youtube").search(query, limit=10)
    except (AcquisitionError, OSError) as exc:
        logger.info("video search failed", extra={"track_id": str(track.id), "reason": str(exc)})
        return listed
    scored = []
    known = {row.video_id for row in listed}
    for item in found:
        confidence, kind, official = score(track, artists, item.title, item.uploader, item.duration_s,
                                           album.title if album else None)  # fmt: skip
        if confidence >= SUGGEST:
            scored.append((confidence, kind, official, item))
    scored.sort(key=lambda s: (-s[0], not s[2]))
    out: list[TrackVideoLink] = list(listed)
    for confidence, kind, official, item in scored[:3]:
        existing = db.scalar(
            select(MusicVideo).where(
                MusicVideo.source_kind == "youtube", MusicVideo.source_ref == item.ref.id
            )
        )
        if existing is not None and existing.id in known:
            continue
        video = _video_for(db, source_kind="youtube", source_ref=item.ref.id, title=item.title, artist=", ".join(artists) or None,
                           kind=kind, official=official, channel=item.uploader, channel_id=item.channel_id,
                           duration_ms=int(item.duration_s * 1000) if item.duration_s else None)  # fmt: skip
        sure = (
            confidence >= AUTO_CONFIRM
            and official
            and kind == "official"
            and len(out) == len(listed)
            and not any(r.status == "confirmed" for r in listed)
        )
        same = bool(
            item.duration_s and track.duration_ms and abs(item.duration_s * 1000 - track.duration_ms) <= 2000
        )
        out.append(link(db, track.id, video, status="confirmed" if sure else "suggested", confidence=confidence,
                        same_recording=same))  # fmt: skip
    return out


# --- local files -----------------------------------------------------------------------------------------------------


def _guess(path: Path) -> tuple[str | None, str]:
    """(artist, title) from "Artist - Title (Official Video).mp4"."""
    stem = _NOISE.sub("", path.stem).strip(" -_")
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        return artist.strip() or None, title.strip() or stem
    return None, stem or path.stem


def process_file(db: Session, path: Path, *, uploaded_by: User | None = None, source_key: str | None = None,
                 track_id: uuid.UUID | None = None, title: str | None = None,
                 artist: str | None = None) -> VideoFile:  # fmt: skip
    """Catalog a video file inside the videos folder (details, thumbnail, links to matching tracks). ``title`` and
    ``artist`` override what the file name says (the Sonara Inbox knows them from the tags)."""
    from sonara.services.imports.service import thresholds
    from sonara.services.library import artwork as artwork_service

    root = videos_dir()
    relative = path.relative_to(root).as_posix()
    st = path.stat()
    info = media.probe(path)
    row = db.scalar(select(VideoFile).where(VideoFile.relative_path == relative))
    if row is None:
        row = VideoFile(relative_path=relative, size_bytes=st.st_size, mtime=datetime.fromtimestamp(st.st_mtime, UTC),
                        uploaded_by_id=uploaded_by.id if uploaded_by else None, source_key=source_key)  # fmt: skip
        db.add(row)
    row.size_bytes, row.mtime, row.status = (
        st.st_size,
        datetime.fromtimestamp(st.st_mtime, UTC).replace(microsecond=0),
        "present",
    )
    row.container, row.video_codec, row.audio_codec = info.container, info.video_codec, info.audio_codec
    row.width, row.height, row.duration_ms, row.bitrate_kbps = (
        info.width,
        info.height,
        info.duration_ms,
        info.bitrate_kbps,
    )
    db.flush()
    if row.video_id is None:
        guessed_artist, guessed = _guess(path)
        artist = artist or guessed_artist
        name = title or guessed
        video = MusicVideo(source_kind="upload" if uploaded_by else "local", source_ref=str(row.id), title=name[:500],
                           artist=artist, kind=kind_from_title(path.stem, official="official" in path.stem.lower()),
                           official="official" in path.stem.lower(), duration_ms=info.duration_ms,
                           created_by_id=uploaded_by.id if uploaded_by else None)  # fmt: skip
        db.add(video)
        db.flush()
        row.video_id = video.id
        frame = media.thumbnail(path, (info.duration_ms or 20000) / 1000 * 0.3)
        if frame:
            with contextlib.suppress(artwork_service.InvalidImage):
                video.thumbnail_artwork_id = artwork_service.store_image(db, frame, source="video").id
        if track_id is not None:
            link(db, track_id, video, status="confirmed", confidence=1.0, actor=uploaded_by,
                 same_recording=False)  # fmt: skip
        else:
            result = matching.match(db, matching.TrackRef(title=name, artists=(artist,) if artist else (),
                                                          duration_ms=info.duration_ms), thresholds(db))  # fmt: skip
            if result.best is not None and result.decision in ("auto", "review"):
                track = db.get(Track, result.best[0])
                same = bool(track and track.duration_ms and info.duration_ms
                            and abs(track.duration_ms - info.duration_ms) <= 1500)  # fmt: skip
                link(db, result.best[0], video, status="confirmed" if result.decision == "auto" else "suggested",
                     confidence=result.best[1].score / 100, same_recording=same)  # fmt: skip
    if row.video_id is not None:
        captions.refresh_file_captions(db, row.video_id, path, root, info=info)
    db.flush()
    return row


def scan(db: Session) -> dict[str, int]:
    """Catalog new and changed files in the videos folder; mark vanished ones missing (never deletes)."""
    root = videos_dir()
    counts = {"added": 0, "updated": 0, "missing": 0}
    if not root.is_dir():
        return counts
    # files kept on a storage location (Phase 31) aren't in the folder: the folder scan leaves them alone
    known = {
        f.relative_path: f
        for f in db.scalars(select(VideoFile).where(VideoFile.storage_location_id.is_(None)))
    }
    seen = set()
    files = [p for p in sorted(root.rglob("*")) if p.is_file() and not p.name.startswith(".")]
    caption_files: dict[Path, list[Path]] = {}
    for path in files:
        if path.suffix.lower() in captions.SUFFIXES:
            caption_files.setdefault(path.parent, []).append(path)
    for path in files:
        if path.suffix.lower() not in media.VIDEO_EXTENSIONS:
            continue
        relative = path.relative_to(root).as_posix()
        seen.add(relative)
        row = known.get(relative)
        st = path.stat()
        if row is not None and row.size_bytes == st.st_size and row.status == "present":
            if row.video_id is not None:  # sidecar captions may have been added, changed or removed
                captions.refresh_file_captions(db, row.video_id, path, root,
                                               candidates=caption_files.get(path.parent, []))  # fmt: skip
            continue
        found = process_file(db, path)
        counts["updated" if row is not None else "added"] += 1
        if row is None:
            _after_import(db, found)
    for relative, row in known.items():
        if relative not in seen and row.status == "present":
            row.status = "missing"
            counts["missing"] += 1
    db.flush()
    return counts


def used_bytes(db: Session) -> int:
    return int(
        db.scalar(
            select(func.coalesce(func.sum(VideoFile.size_bytes), 0)).where(VideoFile.status == "present")
        )
        or 0
    )


def upload(
    db: Session, user: User, filename: str, stream: IO[bytes], *, track_id: uuid.UUID | None
) -> VideoFile:
    cfg = _require_enabled(db)
    if not cfg.allow_uploads:
        raise Forbidden("Video uploads are turned off.")
    suffix = PurePosixPath(filename).suffix.lower()
    if suffix not in media.VIDEO_EXTENSIONS:
        raise ValidationFailed({"file": [f"upload {', '.join(sorted(media.VIDEO_EXTENSIONS))} files"]})
    if track_id is not None and db.get(Track, track_id) is None:
        raise NotFound("Track not found.")
    root = videos_dir() / "uploads" / user.id.hex
    root.mkdir(parents=True, exist_ok=True)
    name = sanitize_component(PurePosixPath(filename).stem, max_bytes=150) + suffix
    target = root / name
    counter = 2
    while target.exists():
        target = root / f"{PurePosixPath(name).stem} ({counter}){suffix}"
        counter += 1
    limit = cfg.max_upload_mb * 1024 * 1024
    room = cfg.quota_gb * 1024**3 - used_bytes(db)
    temp = target.with_name(f".{target.name}.partial")
    written = 0
    try:
        with temp.open("wb") as out:
            while chunk := stream.read(1 << 20):
                written += len(chunk)
                if written > limit:
                    raise ValidationFailed({"file": [f"videos can be at most {cfg.max_upload_mb} MB"]})
                if written > room:
                    raise Conflict("The video storage quota is full.")
                out.write(chunk)
        temp.replace(target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
    return place_new(db, process_file(db, target, uploaded_by=user, track_id=track_id), target)


def place_new(db: Session, row: VideoFile, path: Path) -> VideoFile:
    """Phase 31: a new video (an upload or a download) goes where storage routing sends videos
    (``choose_location(content_type="video")``). None keeps it in the videos folder, as before; a location gets a
    verified upload under the same relative path, ``storage_location_id`` is set and the local file goes. When the
    upload fails the video stays in the folder."""
    from sonara.services.storage import objects
    from sonara.services.storage import routing as storage_routing
    from sonara.services.storage.base import StorageError

    location = storage_routing.choose_location(
        db, storage_routing.RouteContext(content_type="video", size_bytes=row.size_bytes), default=None
    )
    if location is None:
        _after_import(db, row)
        return row
    content_type = f"video/{'webm' if row.container == 'webm' else 'mp4'}"
    try:
        result = objects.put_file(db, location, row.relative_path, path, content_type=content_type,
                                  if_none_match=True)  # fmt: skip
    except StorageError as exc:
        logger.warning("video kept in the videos folder",
                       extra={"video_file_id": str(row.id), "location_id": str(location.id), "error": exc.code})  # fmt: skip
        _after_import(db, row)
        return row
    row.storage_location_id, row.object_etag = location.id, result.info.etag
    db.flush()
    path.unlink(missing_ok=True)
    _after_import(db, row)
    return row


def _after_import(db: Session, row: VideoFile | None) -> None:
    """A new video file follows ``on_import`` replication rules for videos (Phase 34; one cached check while there's
    no such rule). Never fails the upload, download or scan."""
    if row is None or row.status != "present":
        return
    from sonara.services.storage import routing as storage_routing

    try:
        with db.begin_nested():
            storage_routing.after_import_video(db, row)
    except Exception:
        logger.warning(
            "on-import replication of a video failed", extra={"video_file_id": str(row.id)}, exc_info=True
        )


def present_file(db: Session, video_id: uuid.UUID) -> VideoFile:
    file = db.scalar(
        select(VideoFile).where(VideoFile.video_id == video_id, VideoFile.status == "present").limit(1)
    )
    if file is None:
        raise NotFound("This video has no local file.")
    return file


def file_for(db: Session, video_id: uuid.UUID) -> tuple[VideoFile, Path]:
    """The video's file in the videos folder. A file on a storage location (Phase 31) has no path here: use
    :func:`stream_target` or ``storage.media.staged_object``."""
    file = present_file(db, video_id)
    if file.storage_location_id is not None:
        raise NotFound("This video is stored on a storage location, not in the videos folder.")
    path = safe_join(videos_dir(), file.relative_path)
    if not path.is_file():
        raise NotFound("The video file is missing.")
    return file, path


@dataclass(frozen=True)
class VideoStream:
    """What to send for a video: a local file (``path``), or the original on its storage location (``path`` None)."""

    file: VideoFile
    media_type: str
    path: Path | None


def stream_target(db: Session, video_id: uuid.UUID, quality: str) -> VideoStream | None:
    """What to send for ``quality``: the original, a converted copy, or None while it is being prepared. A remote
    original is sent by the caller (proxied or direct); converted copies are always local files."""
    from sonara.worker import dispatch

    file = present_file(db, video_id)
    path = None if file.storage_location_id is not None else file_for(db, video_id)[1]
    original = f"video/{'webm' if file.container == 'webm' else 'mp4'}"
    direct = media.playable(file.container, file.video_codec, file.audio_codec)
    if quality == "original" and direct:
        return VideoStream(file, original, path)
    cfg = settings(db)
    if not cfg.transcode or media.ffmpeg() is None:
        if direct:
            return VideoStream(file, original, path)
        raise Conflict(
            "This video needs converting for browsers, and FFmpeg isn't available or conversion is off."
        )
    target = media.cache_path(file.id, quality, file.size_bytes, file.mtime.timestamp())
    if target.exists():
        return VideoStream(file, "video/mp4", target)
    dispatch.enqueue_after_commit(
        db, "videos.transcode", queue="analysis", video_id=str(video_id), quality=quality
    )
    return None


def run_transcode(video_id: uuid.UUID, quality: str) -> str:
    from sonara.core.redis import get_redis
    from sonara.db.session import get_sessionmaker

    lock = f"videos:transcode:{video_id}:{quality}"
    if not get_redis().set(lock, "1", nx=True, ex=media.TRANSCODE_TIMEOUT_S):
        return "busy"
    try:
        with contextlib.ExitStack() as staged:
            with get_sessionmaker()() as db:
                file = present_file(db, video_id)
                target = media.cache_path(file.id, quality, file.size_bytes, file.mtime.timestamp())
                if target.exists():
                    return "ready"
                path = _source_path(db, file, staged)
                remux = file.video_codec in media.BROWSER_VIDEO and file.audio_codec in media.BROWSER_AUDIO
                accel = settings(db).hardware_acceleration
            problem = media.transcode(path, target, quality=quality, remux=remux, accel=accel)
        if accel != "none":
            if problem:
                get_redis().set(_HW_PROBLEM, f"{utcnow().isoformat()}|{problem}", ex=30 * 86400)
            else:
                get_redis().delete(_HW_PROBLEM)
        return "ready"
    finally:
        get_redis().delete(lock)


def _source_path(db: Session, file: VideoFile, staged: contextlib.ExitStack) -> Path:
    """The original's local path for FFmpeg: the file in the videos folder, or a staged copy of a file on a storage
    location (removed when ``staged`` closes, after the conversion)."""
    if file.storage_location_id is None:
        path = safe_join(videos_dir(), file.relative_path)
        if not path.is_file():
            raise NotFound("The video file is missing.")
        return path
    from sonara.models import StorageLocation
    from sonara.services.storage import media as storage_media

    location = db.get(StorageLocation, file.storage_location_id)
    if location is None:
        raise NotFound("The video's storage location no longer exists.")
    return staged.enter_context(
        storage_media.staged_object(db, location, file.relative_path, size=file.size_bytes)
    )


def hardware_status(db: Session) -> dict[str, Any]:
    """FFmpeg's hardware encoders, the chosen one, and the last hardware failure (if any)."""
    from sonara.core.redis import get_redis

    cfg = settings(db)
    device = media.vaapi_device()
    raw = None
    with contextlib.suppress(Exception):
        raw = get_redis().get(_HW_PROBLEM)
    text = raw.decode() if isinstance(raw, bytes) else (str(raw) if raw else None)
    at, _, message = text.partition("|") if text else (None, "", None)
    return {"ffmpeg": media.ffmpeg() is not None, "encoders": media.hardware_encoders(),
            "selected": cfg.hardware_acceleration, "vaapi_device": device, "vaapi_device_present": Path(device).exists(),
            "last_problem": {"at": at, "message": message} if message else None}  # fmt: skip


# --- preferences and acquisition --------------------------------------------------------------------------------------


def preferences(db: Session, user: User) -> VideoPreferences:
    row = db.get(VideoPreferences, user.id)
    if row is None:
        row = VideoPreferences(user_id=user.id, playlist_ids=[], artist_ids=[])
        db.add(row)
        db.flush()
    return row


def update_preferences(db: Session, user: User, values: dict[str, Any]) -> VideoPreferences:
    row = preferences(db, user)
    names = ("prefer_video", "auto_acquire", "quality", "playlist_ids", "artist_ids")
    before = {name: getattr(row, name) for name in names}
    for name in ("prefer_video", "auto_acquire", "quality"):
        if values.get(name) is not None:
            setattr(row, name, values[name])
    for name in ("playlist_ids", "artist_ids"):
        if values.get(name) is not None:
            setattr(row, name, list(dict.fromkeys(values[name]))[:200])
    row.updated_at = utcnow()
    db.flush()
    from sonara.services import hooks

    hooks.preference_changed(db, user.id, "videos", before, {name: getattr(row, name) for name in names})
    return row


def request_download(db: Session, user: User, video: MusicVideo, *, automatic: bool = False,
                     origin: dict[str, object] | None = None) -> Any:  # fmt: skip
    """Acquire a local copy of a YouTube video (only from sources an administrator authorized). ``automatic`` and
    ``origin`` (Sonara Watch's video policies): an automation asks, see ``acquisition.request``."""
    from sonara.services import acquisition

    _require_enabled(db)
    if video.source_kind != "youtube":
        raise Conflict("Only YouTube videos can be downloaded.")
    return acquisition.request(db, user, f"https://www.youtube.com/watch?v={video.source_ref}", media="video",
                               title_hint=video.title, artist_hint=video.artist, automatic=automatic,
                               origin=origin)  # fmt: skip


def auto_acquire(db: Session, *, limit: int = 20) -> int:
    """Request authorized local copies of confirmed official videos for what users chose (liked songs, playlists,
    artists). Videos from unauthorized sources are skipped silently. Liked songs a migration brought in count once
    its follow-up automation was reviewed (Phase 38, decisions §9): an imported library of likes never starts
    hundreds of video downloads by itself."""
    from sonara.services.migrate import automation

    if not settings(db).enabled:
        return 0
    requested = 0
    for prefs in db.scalars(
        select(VideoPreferences).where(VideoPreferences.auto_acquire.in_(("liked", "playlists", "artists")))
    ):
        user = db.get(User, prefs.user_id)
        if user is None or not user.is_active or not user.has_permission("acquisition.request"):
            continue
        scope: Any
        if prefs.auto_acquire == "liked":
            scope = select(Favorite.entity_id).where(
                Favorite.user_id == user.id, Favorite.entity_type == "track"
            )
            imported = automation.imported_favorite(db, user.id, Favorite)
            if imported is not None:
                scope = scope.where(~imported)
        elif prefs.auto_acquire == "playlists":
            scope = select(PlaylistEntry.track_id).where(
                PlaylistEntry.playlist_id.in_(prefs.playlist_ids or [])
            )
        else:
            scope = select(TrackArtist.track_id).where(TrackArtist.artist_id.in_(prefs.artist_ids or []))
        rows = db.execute(
            select(MusicVideo)
            .join(TrackVideoLink, TrackVideoLink.video_id == MusicVideo.id)
            .where(TrackVideoLink.track_id.in_(scope), TrackVideoLink.status == "confirmed", MusicVideo.source_kind == "youtube",
                   ~select(VideoFile.id).where(VideoFile.source_key == func.concat("youtube:video:", MusicVideo.source_ref)).exists())
            .distinct()
            .limit(limit)
        ).scalars()  # fmt: skip
        for video in rows:
            try:
                with db.begin_nested():
                    request_download(db, user, video)
                requested += 1
            except (Forbidden, Conflict, ValidationFailed):
                continue
    return requested


def store_acquired(db: Session, downloaded: Path, video_id: str, *, title: str | None) -> VideoFile:
    """Move a downloaded video into the videos folder and catalog it as the local copy of its YouTube video: linked
    to the same tracks, and their default instead of a video that plays from a service (see ``link``)."""
    root = videos_dir() / "acquired"
    root.mkdir(parents=True, exist_ok=True)
    target = (
        root
        / f"{sanitize_component(title or video_id, max_bytes=120)} [{video_id}]{downloaded.suffix.lower()}"
    )
    shutil.move(str(downloaded), str(target))
    file = place_new(
        db, process_file(db, target, source_key=f"youtube:video:{video_id}", title=title), target
    )
    youtube_video = db.scalar(
        select(MusicVideo).where(MusicVideo.source_kind == "youtube", MusicVideo.source_ref == video_id)
    )
    if youtube_video is not None and file.video_id is not None:
        local = db.get(MusicVideo, file.video_id)
        if local is not None:
            local.kind, local.official, local.title = (
                youtube_video.kind,
                youtube_video.official,
                youtube_video.title,
            )
            for row in db.scalars(select(TrackVideoLink).where(TrackVideoLink.video_id == youtube_video.id)):
                link(
                    db,
                    row.track_id,
                    local,
                    status=row.status,
                    confidence=row.confidence,
                    same_recording=row.same_recording,
                )
                new = db.get(TrackVideoLink, (row.track_id, local.id))
                if new is not None:
                    new.sync_offset_ms = row.sync_offset_ms
    db.flush()
    return file


def auto_match_recent(db: Session, *, limit: int = 50) -> int:
    """With ``auto_match`` on: look for videos of recently added tracks that have none (each track once a month)."""
    from datetime import timedelta

    from sonara.core.redis import get_redis

    cfg = settings(db)
    if not cfg.enabled or not cfg.auto_match:
        return 0
    since = utcnow() - timedelta(days=14)
    candidates = db.scalars(
        select(Track).where(Track.available.is_(True), Track.added_at >= since,
                            ~select(TrackVideoLink.video_id).where(TrackVideoLink.track_id == Track.id).exists())
        .order_by(Track.added_at.desc()).limit(limit * 4)
    )  # fmt: skip
    found = checked = 0
    redis = get_redis()
    for track in candidates:
        if checked >= limit:
            break
        try:
            if not redis.set(f"videos:matched:{track.id}", "1", nx=True, ex=30 * 86400):
                continue
        except Exception:
            logger.debug("could not remember a video lookup", exc_info=True)  # without Redis, look anyway
        checked += 1
        found += len(match_track(db, track))
    return found
