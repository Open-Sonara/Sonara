"""Resolve a track to a playable file. Range handling is done by Starlette's FileResponse."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, PathNotAllowed
from sonara.core.paths import safe_join
from sonara.models import AudioFile, Track

_CONTENT_TYPES = {
    ("mp3", "mp3"): "audio/mpeg",
    ("flac", "flac"): "audio/flac",
    ("flac", "ogg"): "audio/ogg",
    ("aac", "mp4"): "audio/mp4",
    ("alac", "mp4"): "audio/mp4",
    ("aac", "adts"): "audio/aac",
    ("opus", "ogg"): "audio/ogg",
    ("vorbis", "ogg"): "audio/ogg",
    ("pcm", "wav"): "audio/wav",
    ("pcm", "aiff"): "audio/aiff",
    ("wma", "asf"): "audio/x-ms-wma",
    ("wma_lossless", "asf"): "audio/x-ms-wma",
}

# Codecs every mainstream browser decodes natively. ALAC plays in Safari only; others need
# transcoding, which arrives in Phase 8.
BROWSER_PLAYABLE = frozenset({"mp3", "aac", "flac", "opus", "vorbis", "pcm"})
PARTIALLY_PLAYABLE = frozenset({"alac"})


def playability(codec: str) -> str:
    if codec in BROWSER_PLAYABLE:
        return "native"
    if codec in PARTIALLY_PLAYABLE:
        return "some_browsers"
    return "requires_transcoding"


@dataclass(frozen=True, slots=True)
class StreamTarget:
    path: Path
    media_type: str
    audio_file: AudioFile


def resolve(db: Session, track: Track) -> StreamTarget:
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None or audio.status != "present":
        raise NotFound("The audio file for this track is not available.")
    try:
        path = safe_join(Path(audio.library_root.path), audio.relative_path)
    except PathNotAllowed as exc:
        raise NotFound("The audio file for this track is not available.") from exc
    if not path.is_file():
        raise NotFound("The audio file for this track is missing on disk. A rescan will update the library.")
    media_type = _CONTENT_TYPES.get((audio.codec, audio.container), "application/octet-stream")
    return StreamTarget(path, media_type, audio)
