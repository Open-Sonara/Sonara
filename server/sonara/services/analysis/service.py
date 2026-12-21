"""Background audio analysis: which files are due, running the analyzer, storing results.

Each track's primary audio file is analyzed once; results are kept until the file changes (size or
modification time) or the analyzer version changes. Failed files are not retried until then. One runner
works at a time, files are processed one by one with FFmpeg at low CPU priority.

Phase 31: a file in a remote library is downloaded to staging for the moment (``media.local_file``), honouring the
location's ``fetch_for_analysis`` and the daily ``storage.background_fetch_daily_gb`` budget. When it can't be
fetched now (over budget, unavailable) nothing is stored: the file stays due and is tried on a later run, and
locations that can't be fetched from today are left out of the due lists so they don't crowd out other files.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, Select, func, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, PathNotAllowed
from sonara.core.paths import safe_join
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import AudioFeatures, AudioFile, AudioFingerprint, LibraryRoot, StorageLocation, Track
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


def analyzed() -> ColumnElement[bool]:
    """The track's playing file has a current analysis that worked: what :func:`counts` calls analyzed."""
    return (
        select(AudioFile.id)
        .join(AudioFeatures, AudioFeatures.audio_file_id == AudioFile.id)
        .where(AudioFile.id == Track.primary_audio_file_id, AudioFeatures.status == "ok", ~_due_condition())
        .exists()
    )


def _due_query() -> Select[uuid.UUID]:
    return (
        select(AudioFile.id)
        .join(Track, Track.primary_audio_file_id == AudioFile.id)
        .outerjoin(AudioFeatures, AudioFeatures.audio_file_id == AudioFile.id)
        .where(Track.available.is_(True), AudioFile.status == "present", _due_condition())
    )


def deferred_roots(db: Session, purpose: str = "analysis") -> list[uuid.UUID]:
    """Remote libraries whose files can't be fetched for ``purpose`` right now: the location is disabled,
    unavailable, doesn't allow downloads for analysis, or used today's background download budget. Their files are
    left out of this run's work (they stay due). Empty on servers without remote locations (one cached check)."""
    from sonara.services.storage import config as storage_config
    from sonara.services.storage import health, media, usage

    if not media.remote_enabled(db):
        return []
    budget = storage_config.settings(db).background_fetch_daily_gb * 1024**3
    out: list[uuid.UUID] = []
    rows = db.execute(
        select(LibraryRoot.id, StorageLocation)
        .join(StorageLocation, StorageLocation.id == LibraryRoot.storage_location_id)
        .where(LibraryRoot.path.startswith(media.REMOTE_ROOT_PREFIX))
    ).all()
    for root_id, location in rows:
        blocked = (
            not location.enabled
            or location.health_status == "unavailable"
            or health.is_open(location.id)
            or (purpose in media.ANALYSIS_PURPOSES and not location.fetch_for_analysis)
            or (budget and usage.fetched_today(location.id) >= budget)
        )
        if blocked:
            out.append(root_id)
    return out


def _available_now(db: Session, purpose: str) -> ColumnElement[bool]:
    blocked = deferred_roots(db, purpose)
    return AudioFile.library_root_id.not_in(blocked) if blocked else true()


def due_files(db: Session, limit: int) -> list[uuid.UUID]:
    query = _due_query().where(_available_now(db, "analysis"))
    return list(db.scalars(query.order_by(AudioFile.scanned_at.desc()).limit(limit)))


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
    """The file of a folder library. Files in remote libraries go through :func:`local_audio`."""
    try:
        return safe_join(Path(audio.library_root.path), audio.relative_path)
    except PathNotAllowed as exc:
        raise decode.DecodeError("the file is outside the library") from exc


@contextmanager
def local_audio(db: Session, audio: AudioFile, *, purpose: str) -> Iterator[Path]:
    """A local path to the file while the block runs: the file itself in a folder library (exactly as before), a copy
    staged for the moment for a remote library (``media.local_file``; raises ``media.MediaUnavailable`` when it
    can't be fetched now: over the daily budget, unavailable, or downloads for analysis not allowed)."""
    from sonara.services.storage import media

    if not media.is_remote_root(audio.library_root):
        yield audio_path(audio)
        return
    with media.local_file(db, audio, purpose=purpose) as path:
        yield path


def analyze(db: Session, audio: AudioFile, *, max_minutes: int) -> AudioFeatures:
    """Analyze one file now and store the result (``failed`` with the reason when it can't be decoded). A remote file
    that can't be fetched now raises ``media.MediaUnavailable`` and stores nothing (it's tried again later)."""
    values: dict[str, object] = {"analyzer_version": ANALYZER_VERSION, "file_size": audio.size_bytes,
                                 "file_mtime": audio.mtime, "analyzed_at": utcnow()}  # fmt: skip
    try:
        with local_audio(db, audio, purpose="analysis") as path:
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


def lengths(track: Track, features: AudioFeatures) -> tuple[int | None, int | None]:
    """(how long the song is, how much of it was analyzed), in ms. Only the first ``max_minutes`` of a file are (and of a
    broken one what can be decoded), so the values and the waveform of a long recording are those of its beginning. Under
    a second apart it's all of it: what a file says about its length is rarely exact."""
    covers, whole = features.duration_ms, track.duration_ms
    if covers is None or whole is None or whole - covers < 1000:
        return covers, covers
    return whole, covers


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


def fingerprinted() -> ColumnElement[bool]:
    """The track's playing file has a current fingerprint: what :func:`fingerprint_counts` calls fingerprinted."""
    return (
        select(AudioFile.id)
        .join(AudioFingerprint, AudioFingerprint.audio_file_id == AudioFile.id)
        .where(
            AudioFile.id == Track.primary_audio_file_id, AudioFingerprint.status == "ok", ~_fp_due_condition()
        )
        .exists()
    )


def due_fingerprints(db: Session, limit: int) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(AudioFile.id)
            .join(Track, Track.primary_audio_file_id == AudioFile.id)
            .outerjoin(AudioFingerprint, AudioFingerprint.audio_file_id == AudioFile.id)
            .where(Track.available.is_(True), AudioFile.status == "present", _fp_due_condition(),
                   _available_now(db, "fingerprint"))
            .order_by(AudioFile.scanned_at.desc())
            .limit(limit)
        )
    )  # fmt: skip


def fingerprint(db: Session, audio: AudioFile, *, path: Path | None = None) -> AudioFingerprint:
    """Fingerprint one file and store the result. ``path`` is a local copy the caller already has (a staged remote
    file); otherwise the file is reached through :func:`local_audio`."""
    if path is None:
        with local_audio(db, audio, purpose="fingerprint") as local:
            return fingerprint(db, audio, path=local)
    values: dict[str, object] = {"algorithm": "chromaprint", "file_size": audio.size_bytes,
                                 "file_mtime": audio.mtime, "created_at": utcnow()}  # fmt: skip
    try:
        duration, raw = fp.fingerprint_file(path)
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

        store.remember(db, audio, path, duration, raw)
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
    from sonara.services.storage.media import MediaUnavailable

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
                except (
                    MediaUnavailable
                ):  # a remote file that can't be fetched now: tried again on a later run
                    db.rollback()
                    result["deferred"] = result.get("deferred", 0) + 1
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
                except MediaUnavailable:
                    db.rollback()
                    result["deferred"] = result.get("deferred", 0) + 1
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
                    if audio is not None:
                        with local_audio(db, audio, purpose="fingerprint") as path:
                            done = store.backfill(db, audio, path)
                        if done:
                            db.commit()
                            result["checksummed"] = result.get("checksummed", 0) + 1
                except (decode.DecodeError, MediaUnavailable):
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
