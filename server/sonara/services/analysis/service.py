"""Background audio analysis: which files are due, running the analyzer, storing results.

Each track's primary audio file is analyzed once; results are kept until the file changes (size or
modification time) or the analyzer version changes. Failed files are not retried until then. One runner
works at a time, files are processed one by one with FFmpeg at low CPU priority.
"""

from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, PathNotAllowed
from sonara.core.paths import safe_join
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import AudioFeatures, AudioFile, AudioFingerprint, Track
from sonara.services.analysis import decode
from sonara.services.analysis import fingerprint as fp
from sonara.services.analysis.features import ANALYZER_VERSION
from sonara.services.library import duplicates
from sonara.services.metadata import categories

if TYPE_CHECKING:
    from sonara.services.settings import AnalysisSettings

logger = logging.getLogger(__name__)
_LOCK = "analysis:runner"
_STATUS_KEY = "analysis:last_problem"


def settings(db: Session) -> AnalysisSettings:
    from sonara.services.settings import AnalysisSettings, get_group

    return get_group(db, "analysis", AnalysisSettings)


def _due_condition() -> ColumnElement[bool]:
    return or_(
        AudioFeatures.audio_file_id.is_(None),
        AudioFeatures.analyzer_version < ANALYZER_VERSION,
        AudioFeatures.file_size != AudioFile.size_bytes,
        AudioFeatures.file_mtime != AudioFile.mtime,
    )


def _due_query() -> Select[uuid.UUID]:
    return (
        select(AudioFile.id)
        .join(Track, Track.primary_audio_file_id == AudioFile.id)
        .outerjoin(AudioFeatures, AudioFeatures.audio_file_id == AudioFile.id)
        .where(Track.available.is_(True), AudioFile.status == "present", _due_condition())
    )


def due_files(db: Session, limit: int) -> list[uuid.UUID]:
    return list(db.scalars(_due_query().order_by(AudioFile.scanned_at.desc()).limit(limit)))


def counts(db: Session) -> dict[str, int]:
    analyzed = dict(
        db.execute(
            select(AudioFeatures.status, func.count())
            .join(AudioFile, AudioFile.id == AudioFeatures.audio_file_id)
            .join(Track, Track.primary_audio_file_id == AudioFile.id)
            .where(Track.available.is_(True), ~_due_condition())
            .group_by(AudioFeatures.status)
        ).all()
    )
    pending = db.scalar(select(func.count()).select_from(_due_query().subquery())) or 0
    return {
        "analyzed": int(analyzed.get("ok", 0)),
        "failed": int(analyzed.get("failed", 0)),
        "pending": int(pending),
    }


def last_problem() -> str | None:
    try:
        value = get_redis().get(_STATUS_KEY)
    except Exception:
        return None
    return value.decode() if isinstance(value, bytes) else (str(value) if value else None)


def audio_path(audio: AudioFile) -> Path:
    try:
        return safe_join(Path(audio.library_root.path), audio.relative_path)
    except PathNotAllowed as exc:
        raise decode.DecodeError("the file is outside the library") from exc


def analyze(db: Session, audio: AudioFile, *, max_minutes: int) -> AudioFeatures:
    """Analyze one file now and store the result (``failed`` with the reason when it can't be decoded)."""
    values: dict[str, object] = {"analyzer_version": ANALYZER_VERSION, "file_size": audio.size_bytes,
                                 "file_mtime": audio.mtime, "analyzed_at": utcnow()}  # fmt: skip
    try:
        path = audio_path(audio)
        if not path.is_file():
            raise decode.DecodeError("the file is missing on disk")
        result = decode.analyze_file(path, channels=audio.channels or 2, max_seconds=max_minutes * 60)
    except decode.FFmpegMissing:
        raise
    except decode.DecodeError as exc:
        values.update(status="failed", error=str(exc)[:500])
    else:
        data = result.as_dict()
        values.update(
            status="ok", error=None, duration_ms=data["duration_ms"], loudness_lufs=data["loudness_lufs"],
            loudness_range_lu=data["loudness_range_lu"], peak_dbfs=data["peak_dbfs"], bpm=data["bpm"],
            bpm_confidence=data["bpm_confidence"], musical_key=data["key"], mode=data["mode"],
            camelot=data["camelot"], key_confidence=data["key_confidence"], energy=data["energy"],
            danceability=data["danceability"], onset_rate=data["onset_rate"], brightness_hz=data["brightness_hz"],
            leading_silence_ms=data["leading_silence_ms"], trailing_silence_ms=data["trailing_silence_ms"],
            waveform=data["waveform"],
        )  # fmt: skip
    db.execute(
        insert(AudioFeatures)
        .values(audio_file_id=audio.id, **values)
        .on_conflict_do_update(index_elements=[AudioFeatures.audio_file_id], set_=values)
    )
    db.flush()
    if values.get("status") == "ok" and audio.track_id is not None:
        from sonara.services import hooks

        hooks.emit(db, "track.analysis_completed", {"track_id": str(audio.track_id), "bpm": values.get("bpm"),
                                                    "key": values.get("musical_key")})  # fmt: skip
    features = db.get(AudioFeatures, audio.id, populate_existing=True)
    assert features is not None
    track_ids = list(db.scalars(select(Track.id).where(Track.primary_audio_file_id == audio.id)))
    categories.classify_tracks(db, track_ids)
    return features


def features_for_track(db: Session, track: Track) -> AudioFeatures | None:
    if track.primary_audio_file_id is None:
        return None
    return db.get(AudioFeatures, track.primary_audio_file_id)


def analyze_track_now(db: Session, track: Track) -> AudioFeatures:
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None or audio.status != "present":
        raise NotFound("The audio file for this track is not available.")
    return analyze(db, audio, max_minutes=settings(db).max_minutes)


def _fp_due_condition() -> ColumnElement[bool]:
    return or_(
        AudioFingerprint.audio_file_id.is_(None),
        AudioFingerprint.file_size != AudioFile.size_bytes,
        AudioFingerprint.file_mtime != AudioFile.mtime,
    )


def due_fingerprints(db: Session, limit: int) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(AudioFile.id)
            .join(Track, Track.primary_audio_file_id == AudioFile.id)
            .outerjoin(AudioFingerprint, AudioFingerprint.audio_file_id == AudioFile.id)
            .where(Track.available.is_(True), AudioFile.status == "present", _fp_due_condition())
            .order_by(AudioFile.scanned_at.desc())
            .limit(limit)
        )
    )


def fingerprint(db: Session, audio: AudioFile) -> AudioFingerprint:
    values: dict[str, object] = {"algorithm": "chromaprint", "file_size": audio.size_bytes,
                                 "file_mtime": audio.mtime, "created_at": utcnow()}  # fmt: skip
    try:
        duration, raw = fp.fingerprint_file(audio_path(audio))
    except (fp.FingerprintError, decode.DecodeError) as exc:
        values.update(status="failed", error=str(exc)[:500], duration_s=None, fingerprint=None)
    else:
        values.update(status="ok", error=None, duration_s=duration, fingerprint=fp.pack(raw))
    db.execute(
        insert(AudioFingerprint)
        .values(audio_file_id=audio.id, **values)
        .on_conflict_do_update(index_elements=[AudioFingerprint.audio_file_id], set_=values)
    )
    db.flush()
    if values["status"] == "ok":
        from sonara.services.recognition import store

        store.remember(db, audio, audio_path(audio), duration, raw)
    row = db.get(AudioFingerprint, audio.id, populate_existing=True)
    assert row is not None
    return row


def fingerprint_counts(db: Session) -> dict[str, int]:
    done = dict(
        db.execute(
            select(AudioFingerprint.status, func.count())
            .join(AudioFile, AudioFile.id == AudioFingerprint.audio_file_id)
            .join(Track, Track.primary_audio_file_id == AudioFile.id)
            .where(Track.available.is_(True), ~_fp_due_condition())
            .group_by(AudioFingerprint.status)
        ).all()
    )
    pending = db.scalar(
        select(func.count())
        .select_from(AudioFile)
        .join(Track, Track.primary_audio_file_id == AudioFile.id)
        .outerjoin(AudioFingerprint, AudioFingerprint.audio_file_id == AudioFile.id)
        .where(Track.available.is_(True), AudioFile.status == "present", _fp_due_condition())
    )
    return {
        "fingerprinted": int(done.get("ok", 0)),
        "failed": int(done.get("failed", 0)),
        "pending": int(pending or 0),
    }


def run_pending(*, max_files: int = 500, budget_s: float = 540.0) -> dict[str, int]:
    redis = get_redis()
    if not redis.set(_LOCK, "1", nx=True, ex=int(budget_s) + 120):
        return {"skipped": 1}
    session_factory = get_sessionmaker()
    started = time.monotonic()
    result: dict[str, int] = {}
    try:
        with session_factory() as db:
            cfg = settings(db)
            if not cfg.enabled:
                return {"disabled": 1}
            have_ffmpeg, have_fpcalc = decode.ffmpeg_binary() is not None, fp.fpcalc_binary() is not None
            problems = []
            if not have_ffmpeg:
                problems.append("FFmpeg is not installed, so audio can't be analyzed.")
            if not have_fpcalc:
                problems.append(
                    "fpcalc (Chromaprint) is not installed, so duplicates can't be found by sound."
                )
            if problems:
                redis.set(_STATUS_KEY, " ".join(problems))
            else:
                redis.delete(_STATUS_KEY)
            if not have_ffmpeg and not have_fpcalc:
                return {"unavailable": 1}
            analysis_ids = due_files(db, max_files) if have_ffmpeg else []
            fingerprint_ids = due_fingerprints(db, max_files) if have_fpcalc else []
            from sonara.services.recognition import store

            checksum_ids = store.backfill_due(db, max_files)
        for audio_id in analysis_ids:
            if time.monotonic() - started > budget_s:
                break
            with session_factory() as db:
                audio = db.get(AudioFile, audio_id)
                if audio is None:
                    continue
                try:
                    features = analyze(db, audio, max_minutes=cfg.max_minutes)
                    db.commit()
                    result[features.status] = result.get(features.status, 0) + 1
                except Exception:
                    logger.exception("audio analysis failed", extra={"audio_file_id": str(audio_id)})
                    db.rollback()
                    result["error"] = result.get("error", 0) + 1
        for audio_id in fingerprint_ids:
            if time.monotonic() - started > budget_s:
                break
            with session_factory() as db:
                audio = db.get(AudioFile, audio_id)
                if audio is None:
                    continue
                try:
                    row = fingerprint(db, audio)
                    db.commit()
                    key = "fingerprinted" if row.status == "ok" else "fingerprint_failed"
                    result[key] = result.get(key, 0) + 1
                except Exception:
                    logger.exception("fingerprinting failed", extra={"audio_file_id": str(audio_id)})
                    db.rollback()
                    result["error"] = result.get("error", 0) + 1
        for audio_id in checksum_ids:  # files fingerprinted before the fingerprint database existed
            if time.monotonic() - started > budget_s:
                break
            with session_factory() as db:
                audio = db.get(AudioFile, audio_id)
                try:
                    if audio is not None and store.backfill(db, audio, audio_path(audio)):
                        db.commit()
                        result["checksummed"] = result.get("checksummed", 0) + 1
                except decode.DecodeError:
                    db.rollback()
        if result.get("fingerprinted") or result.get("checksummed"):
            from sonara.services.recognition.service import settings as recognition_settings
            from sonara.worker import dispatch

            with session_factory() as db:
                if recognition_settings(db).enabled:
                    dispatch.send_now("recognition.run", {}, "default")
        if result.get("fingerprinted") or result.get("ok") or result.get("checksummed"):
            from sonara.services.discovery.smart import mark_dirty

            with session_factory() as db:
                if result.get("fingerprinted") or result.get("checksummed"):
                    duplicates.detect(db)
                mark_dirty(db)  # BPM, key, energy and moods may have changed
                db.commit()
    finally:
        redis.delete(_LOCK)
    if result:
        logger.info("audio analysis run finished", extra=result)
    return result
