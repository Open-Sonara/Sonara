"""Stable media keys (Phase 34): what clients key cached audio by, never a URL.

``<audio file id, 32 hex>.<content version, 16 hex>.<encoding>``. The content version is frozen in
``audio_files.media_version`` (Phase 36): computed when the row is created and again only when the file's bytes
change (size, modification time or ETag; a tag rewrite), never because a checksum appeared later, so integrity and
backup passes don't change every key and re-download every offline copy. :func:`computed_version` is the formula: the
file's SHA-256 when Sonara knows it, else a hash of its ETag and size (remote objects) or its size and modification
time (migration 0067 backfilled existing rows with the same formula in SQL). The encoding
is ``orig`` for the original file or a transcode's encoding key (codec, bitrate, sample rate, channels and a hash
of the encoder version and arguments, :func:`sonara.services.library.transcode.encoding_key`). Every copy of a file
(local, cached, replicated) has the same key; a new file version or another encoding gets another key. The key is a
stream response's strong ``ETag``; ``If-None-Match`` with it answers ``304``. Pure functions, no database.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sonara.models import AudioFile

SOURCE_PARTS = 2


def content_version(audio: AudioFile) -> str:
    """The content version in the file's media keys: the frozen ``media_version``, or the formula for a row that
    has none yet (not inserted)."""
    return audio.media_version or computed_version(audio)


def computed_version(audio: AudioFile) -> str:
    """The content version from what is known of the file now (set into ``media_version`` when the row is created
    and when its bytes change; see the module docstring)."""
    if audio.content_hash:
        return audio.content_hash.hex()[:16]
    basis = (
        f"etag:{audio.object_etag}:{audio.size_bytes}"
        if audio.object_etag
        else f"file:{audio.size_bytes}:{int(audio.mtime.timestamp())}"
    )
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def media_key(audio: AudioFile, encoding: str = "orig") -> str:
    return f"{audio.id.hex}.{content_version(audio)}.{encoding}"


def source_of(key: str) -> str:
    """The file-and-version part of a key (what changes when the file's content changes)."""
    return ".".join(key.split(".")[:SOURCE_PARTS])


def etag(key: str) -> str:
    return f'"{key}"'


def not_modified(if_none_match: str | None, key: str) -> bool:
    """Whether an ``If-None-Match`` header lists ``key`` (or ``*``); weak tags match too (RFC 9110 weak comparison)."""
    if not if_none_match:
        return False
    for raw in if_none_match.split(","):
        tag = raw.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:]
        if len(tag) >= 2 and tag.startswith('"') and tag.endswith('"') and tag[1:-1] == key:
            return True
    return False


__all__ = ["computed_version", "content_version", "etag", "media_key", "not_modified", "source_of"]
