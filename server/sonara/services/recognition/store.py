"""The permanent local fingerprint database (``recording_fingerprints``).

Every distinct file content Sonara fingerprints is remembered by its SHA-256 checksum together with its
Chromaprint fingerprint, sample characteristics and, once known, the recording it is. Rows stay when the file
or track goes away (the track link is cleared), so a recording that comes back under another name, format or
bitrate is recognized without asking anyone. Only an administrator deletes rows.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

import numpy as np
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, AudioFingerprint, RecordingFingerprint, Track
from sonara.services.analysis import fingerprint as fp

logger = logging.getLogger(__name__)
ALGORITHM = "chromaprint"
ALGORITHM_VERSION = 1


def remember(db: Session, audio: AudioFile, path: Path, duration: float | None, raw: np.ndarray) -> bool:
    """Record ``audio``'s checksum on the file and its fingerprint in the database. False if unreadable."""
    try:
        digest = fp.file_checksum(path)
    except OSError as exc:
        logger.warning("could not checksum file", extra={"audio_file_id": str(audio.id), "reason": str(exc)})
        return False
    audio.content_hash = digest
    track = db.get(Track, audio.track_id) if audio.track_id else None
    recording = track.musicbrainz_recording_id if track else None
    values = {
        "fingerprint": fp.pack(raw), "duration_s": duration, "sample_rate_hz": audio.sample_rate_hz,
        "channels": audio.channels, "codec": audio.codec, "file_size": audio.size_bytes, "track_id": audio.track_id,
        "musicbrainz_recording_id": recording, "isrc": track.isrc if track else None,
        "confidence": 1.0 if recording else 0.5, "updated_at": utcnow(),
    }  # fmt: skip
    statement = insert(RecordingFingerprint).values(
        file_sha256=digest, algorithm=ALGORITHM, algorithm_version=ALGORITHM_VERSION, source="local", **values
    )
    known = RecordingFingerprint.musicbrainz_recording_id
    db.execute(statement.on_conflict_do_update(
        index_elements=[RecordingFingerprint.file_sha256, RecordingFingerprint.algorithm,
                        RecordingFingerprint.algorithm_version],
        set_={**values,
              # An identity learned earlier (e.g. by recognition) survives a rescan of an untagged copy.
              "musicbrainz_recording_id": func.coalesce(statement.excluded.musicbrainz_recording_id, known),
              "isrc": func.coalesce(statement.excluded.isrc, RecordingFingerprint.isrc),
              "confidence": func.greatest(statement.excluded.confidence, RecordingFingerprint.confidence)},
    ))  # fmt: skip
    db.flush()
    return True


def link(db: Session, content_hash: bytes | None, recording_id: uuid.UUID, confidence: float) -> None:
    """Remember which recording a file content is (after recognition or a verified match)."""
    if content_hash is None:
        return
    db.execute(
        update(RecordingFingerprint)
        .where(RecordingFingerprint.file_sha256 == content_hash)
        .values(musicbrainz_recording_id=recording_id, confidence=round(confidence, 4), updated_at=utcnow())
    )


def backfill_due(db: Session, limit: int) -> list[uuid.UUID]:
    """Fingerprinted files without a checksum yet (fingerprinted before the database existed)."""
    return list(
        db.scalars(
            select(AudioFile.id)
            .join(AudioFingerprint, AudioFingerprint.audio_file_id == AudioFile.id)
            .join(Track, Track.primary_audio_file_id == AudioFile.id)
            .where(AudioFingerprint.status == "ok", AudioFingerprint.file_size == AudioFile.size_bytes,
                   AudioFingerprint.file_mtime == AudioFile.mtime, AudioFile.content_hash.is_(None),
                   AudioFile.status == "present", Track.available.is_(True))
            .limit(limit)
        )
    )  # fmt: skip


def backfill(db: Session, audio: AudioFile, path: Path) -> bool:
    row = db.get(AudioFingerprint, audio.id)
    if row is None or row.status != "ok" or row.fingerprint is None:
        return False
    return remember(db, audio, path, row.duration_s, fp.unpack(row.fingerprint))


def counts(db: Session) -> dict[str, int]:
    total, linked, orphaned = db.execute(
        select(
            func.count(),
            func.count().filter(RecordingFingerprint.musicbrainz_recording_id.is_not(None)),
            func.count().filter(RecordingFingerprint.track_id.is_(None)),
        ).select_from(RecordingFingerprint)
    ).one()
    return {"total": int(total), "identified": int(linked), "orphaned": int(orphaned)}


def purge(db: Session, *, scope: str) -> int:
    """Delete fingerprints: ``orphaned`` (no longer in the library) or ``all``."""
    statement = delete(RecordingFingerprint)
    if scope == "orphaned":
        statement = statement.where(RecordingFingerprint.track_id.is_(None))
    result = db.execute(statement)
    if scope == "all":
        # Files still in the library are added back by the analysis runner (from their stored fingerprints).
        db.execute(update(AudioFile).where(AudioFile.content_hash.is_not(None)).values(content_hash=None))
    return int(result.rowcount or 0)  # type: ignore[attr-defined]
