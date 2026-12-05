"""Cataloging a file that Sonara itself just placed in a library (acquisitions, the inbox).

The scanner would find such files later too; cataloging them right away makes them playable immediately.

Phase 31: for a remote library the file was uploaded with ``media.store_new``; pass its result as ``stored`` and the
local copy it was uploaded from as ``path``. Tags are read from that local copy and the size, modification time and
ETag come from the stored object, so nothing is downloaded again.
"""

from __future__ import annotations

import contextlib
import logging
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from sonara.models import AudioFile, LibraryRoot
from sonara.services.library import artwork as artwork_service
from sonara.services.library.catalog import CatalogCache, apply_metadata
from sonara.services.library.tags import AudioMetadata, read_metadata

if TYPE_CHECKING:
    from sonara.services.storage.media import StoredObject

logger = logging.getLogger(__name__)


def ingest_file(
    db: Session,
    root: LibraryRoot,
    relative: str,
    path: Path,
    *,
    fallback: tuple[str, str, str | None] | None = None,
    stored: StoredObject | None = None,
) -> AudioFile:
    """Create the audio file and its track from the file's tags (``fallback`` fills a missing title/artist/album).

    ``path`` is a local copy to read tags from: the file itself in a folder library, or (with ``stored``, the result
    of ``media.store_new`` for a remote library) the local file that was just uploaded."""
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
    if stored is not None:
        meta.sidecar_lrc = ""  # just uploaded: nothing sits next to it yet (no requests to look)
        size, mtime = stored.size, stored.mtime.replace(microsecond=0)
        etag, version = stored.etag, stored.version
        content_hash = stored.sha256
    else:
        st = path.stat()
        size, mtime = st.st_size, datetime.fromtimestamp(st.st_mtime, UTC).replace(microsecond=0)
        etag = version = None
        content_hash = None
    audio = AudioFile(
        library_root_id=root.id,
        relative_path=relative,
        size_bytes=size,
        mtime=mtime,
        object_etag=etag,
        object_version=version,
        codec=meta.codec[:24],
        container=meta.container[:24],
        bitrate_kbps=meta.bitrate_kbps,
        sample_rate_hz=meta.sample_rate_hz,
        bit_depth=meta.bit_depth,
        channels=meta.channels,
        duration_ms=meta.duration_ms,
        lossless=meta.lossless,
        lossless_basis=meta.lossless_basis,
        codec_profile=meta.codec_profile,
        bitrate_mode=meta.bitrate_mode,
        encoder=meta.encoder,
        channel_layout=meta.channel_layout,
        artwork_id=art_id,
        tags_raw=meta.raw,
    )
    if content_hash is not None:
        audio.content_hash = content_hash
    _probe(db, audio, path, relative)
    db.add(audio)
    db.flush()
    filename = PurePosixPath(relative).name if stored is not None else path.name
    apply_metadata(db, audio, meta, filename=filename, artwork_id=art_id, cache=CatalogCache())
    return audio


def _probe(db: Session, audio: AudioFile, path: Path, relative: str) -> None:
    """Phase 36 (§52.3): Sonara Quality's header probe of a file Sonara just placed (codec profile, bitrate mode,
    encoder, channel layout, losslessness from the header) when ``quality.probe_on_import`` is on. Headers only, no
    decode; it never fails an import."""
    from sonara.services.quality import base, probe

    try:
        if not base.settings(db).probe_on_import:
            return
        result = probe.probe_file(path, extension=PurePosixPath(relative).suffix.lower() or None)
    except Exception:  # a probe is a bonus: the tags were read already
        logger.info("import probe skipped", extra={"file": PurePosixPath(relative).name}, exc_info=True)
        return
    probe.apply(audio, result)
