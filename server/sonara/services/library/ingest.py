"""Cataloging a file that Sonara itself just placed in a library (acquisitions, the inbox).

The scanner would find such files later too; cataloging them right away makes them playable immediately.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from sonara.models import AudioFile, LibraryRoot
from sonara.services.library import artwork as artwork_service
from sonara.services.library.catalog import CatalogCache, apply_metadata
from sonara.services.library.tags import AudioMetadata, read_metadata


def ingest_file(
    db: Session,
    root: LibraryRoot,
    relative: str,
    path: Path,
    *,
    fallback: tuple[str, str, str | None] | None = None,
) -> AudioFile:
    """Create the audio file and its track from the file's tags (``fallback`` fills a missing title/artist/album)."""
    meta: AudioMetadata = read_metadata(path)
    if fallback is not None:
        title, artist, album = fallback
        meta.title = meta.title or title
        meta.artists = meta.artists or [artist]
        meta.album = meta.album or album
    art_id = None
    if meta.picture is not None:
        with contextlib.suppress(artwork_service.InvalidImage):
            art_id = artwork_service.store_image(db, meta.picture.data, source="embedded").id
    st = path.stat()
    audio = AudioFile(
        library_root_id=root.id,
        relative_path=relative,
        size_bytes=st.st_size,
        mtime=datetime.fromtimestamp(st.st_mtime, UTC).replace(microsecond=0),
        codec=meta.codec[:24],
        container=meta.container[:24],
        bitrate_kbps=meta.bitrate_kbps,
        sample_rate_hz=meta.sample_rate_hz,
        bit_depth=meta.bit_depth,
        channels=meta.channels,
        duration_ms=meta.duration_ms,
        lossless=meta.lossless,
        artwork_id=art_id,
        tags_raw=meta.raw,
    )
    db.add(audio)
    db.flush()
    apply_metadata(db, audio, meta, filename=path.name, artwork_id=art_id, cache=CatalogCache())
    return audio
