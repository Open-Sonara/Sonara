"""What kind of file an inbox file is: audio, a music video, a sidecar left alone, or unsupported.

Music videos are told apart from audio by their streams: ffprobe when it is installed (the existing video probing),
otherwise the track handlers inside MP4/QuickTime files. An ``.mp4`` or ``.m4a`` with only sound stays audio.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

from sonara.services.library.tags import SUPPORTED_EXTENSIONS
from sonara.services.videos import media

VIDEO_EXTENSIONS = frozenset(media.VIDEO_EXTENSIONS)
# Containers that may hold a video stream although their extension is also an audio one.
_MAYBE_VIDEO = frozenset({".mp4", ".m4a"})
_MP4_FAMILY = frozenset({".mp4", ".m4a", ".m4v", ".mov"})
# Files that come with music and are never Sonara's business: left where they are, whatever the settings say.
SIDECAR_SUFFIXES = frozenset({
    ".txt", ".nfo", ".cue", ".log", ".m3u", ".m3u8", ".pls", ".sfv", ".md5", ".sha1", ".sha256", ".ffp",
    ".accurip", ".toc", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".pdf", ".lrc", ".srt",
    ".vtt", ".ass", ".ssa", ".url", ".ini", ".json", ".xml", ".nzb", ".torrent", ".par2", ".htm", ".html", ".rtf",
    ".md",
})  # fmt: skip
SIDECAR_NAMES = frozenset({"thumbs.db", "desktop.ini"})


def by_name(name: str) -> str:
    """``media`` (audio or video, decided by :func:`media_kind`), ``sidecar`` or ``unsupported``."""
    suffix = Path(name).suffix.lower()
    if suffix in SUPPORTED_EXTENSIONS or suffix in VIDEO_EXTENSIONS:
        return "media"
    if suffix in SIDECAR_SUFFIXES or name.lower() in SIDECAR_NAMES:
        return "sidecar"
    return "unsupported"


def _mp4_handlers(path: Path) -> set[bytes] | None:
    """The track handler types of an MP4/QuickTime file (b"soun", b"vide"…), None when it can't be parsed."""
    from mutagen.mp4 import Atoms  # type: ignore[attr-defined]

    try:
        with path.open("rb") as handle:
            atoms = Atoms(handle)
            handlers: set[bytes] = set()
            for moov in [a for a in atoms.atoms if a.name == b"moov"]:
                for trak in moov.findall(b"trak"):
                    for mdia in trak.findall(b"mdia"):
                        for hdlr in mdia.findall(b"hdlr"):
                            ok, data = hdlr.read(handle)
                            if ok and len(data) >= 12:
                                handlers.add(bytes(data[8:12]))
            return handlers or None
    except Exception:  # truncated or not an MP4 at all
        return None


def has_video(path: Path) -> bool | None:
    """True when the file has a real video stream (cover pictures don't count), False when it has none, None when
    that can't be told (no ffprobe and not an MP4)."""
    if media.ffprobe() is not None:
        info = media.probe(path)
        if info.video_codec:
            return True
        if info.audio_codec or info.duration_ms:
            return False
    if path.suffix.lower() in _MP4_FAMILY:
        with contextlib.suppress(OSError):
            handlers = _mp4_handlers(path)
            if handlers is not None:
                return b"vide" in handlers
    return None


def media_kind(path: Path) -> str:
    """``audio``, ``video`` or ``unsupported`` for a file :func:`by_name` called ``media``."""
    suffix = path.suffix.lower()
    if suffix in SUPPORTED_EXTENSIONS:
        return "video" if suffix in _MAYBE_VIDEO and has_video(path) else "audio"
    if suffix in VIDEO_EXTENSIONS:
        # Without ffprobe a Matroska/WebM file is taken for a video by its name, like the videos scanner does.
        return "unsupported" if has_video(path) is False else "video"
    return "unsupported"
