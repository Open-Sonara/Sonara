"""Render the library organization template into a safe relative path."""

from __future__ import annotations

import re
from pathlib import Path

from sonara.core.paths import sanitize_component

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_EDGE_SEPARATORS = re.compile(r"^[\s\-_.,]+|[\s\-_,]+$")
_DUPLICATE_SEPARATORS = re.compile(r"(\s[-_]\s)(\s*[-_]\s)+")


def template_values(
    *,
    artist: str | None,
    album_artist: str | None,
    album: str | None,
    title: str,
    year: int | None = None,
    disc: int | None = None,
    total_discs: int | None = None,
    track: int | None = None,
    genre: str | None = None,
    recording_id: str | None = None,
    language: str | None = None,
    codec: str | None = None,
    bitrate: int | None = None,
    source: str | None = None,
    date_added: str | None = None,
    versions: dict[str, str] | None = None,
) -> dict[str, str]:
    """Placeholder values. ``versions`` adds the version placeholders (``{version_type}``, ``{original_artist}``,
    ``{original_title}``, ``{performing_artist}``, ``{remix_artist}``, ``{editor}``, ``{composition_id}``); when it
    is not given they are worked out from the title (empty for originals, so "{version_type}/" folders vanish)."""
    from sonara.services.versions.detect import template_fields

    version = versions if versions is not None else template_fields(title, [artist] if artist else [])
    disc_track = ""
    if track:
        disc_track = f"{disc}-{track:02d}" if disc and (total_discs or 1) > 1 else f"{track:02d}"
    return {
        "track_number": f"{track:02d}" if track else "",
        "disc_number": str(disc) if disc else "",
        "decade": f"{year // 10 * 10}s" if year else "",
        "primary_genre": genre or "",
        "language": language or "",
        "codec": codec or "",
        "bitrate": f"{bitrate} kbps" if bitrate else "",
        "source": source or "",
        "date_added": date_added or "",
        "artist": artist or "Unknown Artist",
        "album_artist": album_artist or artist or "Unknown Artist",
        "album": album or "Singles",
        "title": title,
        "year": str(year) if year else "",
        "disc": str(disc) if disc else "",
        "track": f"{track:02d}" if track else "",
        "disc_track": disc_track,
        "genre": genre or "",
        "recording_id": recording_id or "",
        **{
            key: version.get(key, "")
            for key in (
                "version_type",
                "original_artist",
                "original_title",
                "performing_artist",
                "remix_artist",
                "editor",
                "composition_id",
            )
        },
    }


def render(template: str, values: dict[str, str], extension: str) -> str:
    """Render ``template`` (validated by LibrarySettings) to a relative POSIX path with ``extension``.

    Empty placeholders are removed together with dangling separators ("{disc_track} - {title}" with no
    track number becomes just the title); each segment is sanitized for every major filesystem.
    """
    template = template.removesuffix(".{ext}")  # the real extension is always appended
    segments = [s for s in template.replace("\\", "/").split("/") if s.strip()]
    rendered: list[str] = []
    for index, segment in enumerate(segments):
        text = _PLACEHOLDER.sub(lambda m: values.get(m.group(1), ""), segment)
        text = _DUPLICATE_SEPARATORS.sub(r"\1", text)
        text = _EDGE_SEPARATORS.sub("", text).strip()
        is_last = index == len(segments) - 1
        if not text and not is_last:
            continue
        rendered.append(sanitize_component(text or values.get("title", "") or "Untitled", max_bytes=200))
    ext = extension.lstrip(".").lower()
    rendered[-1] = f"{rendered[-1]}.{ext}"
    return "/".join(rendered)


def unique_path(root: Path, relative: str) -> str:
    """Append " (2)", " (3)", … to the file name until it does not collide with an existing file."""
    candidate = relative
    stem, dot, ext = relative.rpartition(".")
    counter = 2
    while (root / candidate).exists():
        candidate = f"{stem} ({counter}){dot}{ext}"
        counter += 1
    return candidate
