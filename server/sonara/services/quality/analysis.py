"""QA: the native-rate technical analysis pass (§52.4) into ``audio_analysis_results``, and the ``quality.run`` runner
(§52.39, analysis and verification passes within the window and budget).

One FFmpeg pass per file at its native rate (not the 44.1 kHz feature decode of ``services/analysis``, QM9), through
``media.pass_for(db, audio, ("quality", …))`` so a remote file is staged once per pass under a background purpose.
Its results carry their own :data:`ALGORITHM_VERSION` (never bump ``ANALYZER_VERSION`` for this, QM10). The keys of
``measured``/``spectral`` that :mod:`.facts` reads are ``facts.MEASURED_KEYS``/``facts.SPECTRAL_KEYS``; frame errors
in FFmpeg's stderr count even when it exits 0. Primaries first, then other present files; retired files keep their
last result. Nothing here ever modifies audio.

Job kinds registered here (``jobs.handler``): ``analyze`` (one file: ``job.audio_file_id``) and ``analyze_scan`` (a
budgeted batch from :func:`due`).

An outage is never a failure: a storage that doesn't answer, a budget that says wait or a local ``OSError`` gives
status ``deferred`` (the runner tries again later, a requested job waits for storage) and never touches a current
result. FFmpeg not being installed is the server's problem, not the file's: nothing is recorded and the request says
so (``ffmpeg_missing``).
"""

from __future__ import annotations

import contextlib
import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.pagination import encode_cursor
from sonara.core.timeutil import utcnow
from sonara.services.quality import decoding, jobs
from sonara.services.quality.base import QualityConflict
from sonara.services.quality.decoding import DecodeResult, FFmpegMissing
from sonara.services.quality.types import AnalysisOutcome, ProbeResult

if TYPE_CHECKING:
    from sonara.models import AudioAnalysisResult, AudioFile, QualityJob, Track, User
    from sonara.services.quality.probe import Headers

logger = logging.getLogger("sonara.quality.analysis")

# The analysis algorithm's version: results with another version are stale (re-analysed by the runner, shown with
# ``analysis_current`` false meanwhile). QA bumps it when the measures change.
ALGORITHM_VERSION = 1
PASS_PURPOSES = ("quality", "integrity", "spectrogram")  # one staged copy serves them all (QM8)
DEFER_RETRY = timedelta(hours=6)  # a deferred file is due again after this
MAX_DEFERRED_ATTEMPTS = 5  # a requested analysis waits for storage at most this many times
FILE_TIMEOUT_S = 1800
SCAN_KEY = "quality:analyze_scan"
ANALYSIS_JOB_KINDS = ("analyze", "analyze_scan", "verify", "verify_scan", "spectrogram")
_SCAN_BATCH = "quality_scan_batch"  # Session.info key of the scan whose files are being recorded


@dataclass(slots=True)
class ScanBatch:
    """What a scan's run found, file by file: inside :func:`scan_batch`, :func:`record` and ``integrity.record``
    write no per-file history, hook events or notifications and collect here instead; :func:`finish_scan` then says
    it once (bulk work sends one event per kind with ``count`` and at most 100 ids)."""

    analysed: list[tuple[uuid.UUID | None, str]] = field(default_factory=list)  # (track, "ok" | "failed")
    # (track, file): new likely_lossy_origin verdicts
    suspected: list[tuple[uuid.UUID | None, uuid.UUID]] = field(default_factory=list)
    # tracks whose file passed verification (ok or warnings)
    verified: list[uuid.UUID | None] = field(default_factory=list)
    # (track, file, failure): files verification found damaged
    damaged: list[tuple[uuid.UUID | None, uuid.UUID, str | None]] = field(default_factory=list)


@contextlib.contextmanager
def scan_batch(db: Session) -> Iterator[ScanBatch]:
    """Record a scan's files as a batch (see :class:`ScanBatch`); the scan calls :func:`finish_scan` afterwards."""
    batch = ScanBatch()
    db.info[_SCAN_BATCH] = batch
    try:
        yield batch
    finally:
        db.info.pop(_SCAN_BATCH, None)


def current_batch(db: Session) -> ScanBatch | None:
    """The scan batch files are being recorded into (None outside a scan)."""
    value = db.info.get(_SCAN_BATCH)
    return value if isinstance(value, ScanBatch) else None


# --- one pass ---------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class PassResult:
    """One native-rate decode of a local file: its headers, what the decode did, the measurements (when analysed)
    and the decoded audio's MD5 at the header's bit depth (FLAC files with a STREAMINFO MD5)."""

    headers: Headers
    decode: DecodeResult | None = None
    outcome: AnalysisOutcome | None = None
    md5: str | None = None
    elapsed_ms: int = 0
    unsupported: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _md5_bits(h: Headers) -> int | None:
    if h.probe.flac_md5 and h.bit_depth in (8, 16, 24):
        return h.bit_depth
    return None


def run_pass(path: Path, *, headers: Headers | None = None, analyze: bool = True, budget_s: float | None = None,
             provenance: str | None = None, low_priority: bool = True) -> PassResult:  # fmt: skip
    """Decode a local file once at its native rate and measure it (``analyze`` false: only decode, count samples and
    errors and hash, as a full-decode verification does). Pure apart from FFmpeg; a local ``OSError`` propagates."""
    from sonara.services.quality import authenticity, diagnostics, probe
    from sonara.services.quality.measure import Measure

    started = time.monotonic()
    h = headers or probe.headers(path)
    result = PassResult(headers=h)
    claims = h.claims()
    if not decoding.available():
        raise FFmpegMissing()
    if h.probe.unsupported or not h.audio_streams or not h.sample_rate_hz or not h.channels:
        reason = "unsupported" if h.probe.unsupported else "undecodable"
        result.unsupported = (h.probe.unsupported or h.ffprobe_error or h.mutagen_error
                              or "No audio stream FFmpeg can decode was found.")  # fmt: skip
        if analyze:
            result.outcome = AnalysisOutcome(status="failed", algorithm_version=ALGORITHM_VERSION, claims=claims,
                                             error=f"{reason}: {result.unsupported}"[:500])  # fmt: skip
        result.elapsed_ms = int((time.monotonic() - started) * 1000)
        return result
    measure = Measure(h.sample_rate_hz, h.channels, integer_bits=h.bit_depth if h.integer_source else None,
                      md5_bits=_md5_bits(h), spectrum=analyze, loudness=analyze)  # fmt: skip
    dec = decoding.decode(path, channels=h.channels, consumer=measure.feed,
                          timeout_s=budget_s if budget_s is not None else FILE_TIMEOUT_S,
                          low_priority=low_priority)  # fmt: skip
    if dec.returncode not in (0, None) and dec.errors == 0 and not (dec.timed_out or dec.stopped):
        dec.errors = 1  # FFmpeg gave up without saying why: that's still a decode error
    result.decode = dec
    result.md5 = measure.md5 if dec.frames and not dec.timed_out else None
    result.elapsed_ms = int((time.monotonic() - started) * 1000)
    if not analyze:
        result.extra = {"effective_bit_depth": measure.effective_bit_depth}
        return result
    if dec.timed_out:
        result.outcome = AnalysisOutcome(status="deferred", algorithm_version=ALGORITHM_VERSION, claims=claims,
                                         error="The analysis took longer than its time limit; it will be tried "
                                               "again later.", elapsed_ms=result.elapsed_ms)  # fmt: skip
        return result
    if dec.frames == 0:
        reason = dec.messages[0] if dec.messages else "FFmpeg couldn't decode any audio from the file."
        result.outcome = AnalysisOutcome(status="failed", algorithm_version=ALGORITHM_VERSION, claims=claims,
                                         measured={"decode_errors": dec.errors, "samples": 0},
                                         error=f"undecodable: {reason}"[:500], elapsed_ms=result.elapsed_ms)  # fmt: skip
        return result
    measured, spectral = measure.finish()
    measured["decode_errors"] = dec.errors
    if dec.messages:
        measured["decoder_messages"] = dec.messages
    if h.integer_source and h.bit_depth:
        measured["bit_depth"] = h.bit_depth
    if h.probe.flac_md5 and result.md5 is not None:
        measured["audio_md5_ok"] = result.md5 == h.probe.flac_md5
    outcome = AnalysisOutcome(status="ok", algorithm_version=ALGORITHM_VERSION, measured=measured,
                              spectral=spectral, claims=claims, elapsed_ms=result.elapsed_ms)  # fmt: skip
    outcome.diagnostics = diagnostics.diagnose(outcome)
    verdict, confidence, signals = authenticity.assess(measured, spectral, claims, provenance=provenance)
    outcome.authenticity, outcome.authenticity_confidence, outcome.authenticity_signals = (
        verdict,
        confidence,
        signals,
    )
    result.outcome = outcome
    return result


def analyze_path(path: Path, *, probe: ProbeResult | None = None, budget_s: float | None = None,
                 provenance: str | None = None, low_priority: bool = True) -> AnalysisOutcome:  # fmt: skip
    """Analyse a local file (pure apart from FFmpeg): the §52.4 measures, the spectral summary, the claims of its
    headers, diagnostics (:func:`.diagnostics.diagnose`) and the authenticity verdict (:func:`.authenticity.assess`).
    ``status`` "failed" with ``error`` for an undecodable file; a local ``OSError`` propagates (the caller defers).
    ``probe``: a probe of the same file the caller already made (its extras win); ``provenance``: the file's
    ``provenance_source`` ("youtube" …) for the authenticity assessment."""
    from sonara.services.quality import probe as probing

    h = probing.headers(path)
    if probe is not None:
        for name in ("codec_profile", "bitrate_mode", "encoder", "channel_layout", "extension_mismatch"):
            value = getattr(probe, name)
            if value is not None:
                setattr(h.probe, name, value)
    result = run_pass(path, headers=h, budget_s=budget_s, provenance=provenance, low_priority=low_priority)
    assert result.outcome is not None
    return result.outcome


def _deferred(message: str) -> AnalysisOutcome:
    return AnalysisOutcome(status="deferred", algorithm_version=ALGORITHM_VERSION, error=message[:500])


def unavailable_message(exc: BaseException) -> str:
    """What to tell people when the bytes couldn't be read (never a sign of damage)."""
    from sonara.services.storage.media import MediaUnavailable

    if isinstance(exc, MediaUnavailable):
        return exc.message
    return "The file couldn't be read right now (its storage didn't answer); nothing is wrong with it as far as " \
           "Sonara knows, and it will be tried again."  # fmt: skip


# --- recording --------------------------------------------------------------------------------------------------


def _is_current(row: AudioAnalysisResult | None, audio: AudioFile) -> bool:
    return (row is not None and row.status == "ok" and row.algorithm_version == ALGORITHM_VERSION
            and row.content_version == audio.media_version)  # fmt: skip


def record(db: Session, audio: AudioFile, outcome: AnalysisOutcome, *, location_id: uuid.UUID | None = None,
           job: QualityJob | None = None, bulk: bool = False) -> AudioAnalysisResult:  # fmt: skip
    """Upsert the file's ``audio_analysis_results`` row (``content_version`` = ``audio.media_version``), upgrade
    ``audio_files.lossless_basis`` to "decoded" when the pass decided losslessness, mark the track's status dirty
    (``status.mark_dirty``), write history ``analysis_completed``/``analysis_failed`` and emit
    ``quality.analysis_completed``/``quality.analysis_failed`` (and ``quality.suspected_transcode`` when the verdict
    is likely lossy origin).

    A deferred outcome (an outage) never replaces a current result and never counts as a failure. ``bulk`` (a scan;
    implied inside :func:`scan_batch`) leaves the per-file history and events to one summary written by the scan;
    inside a batch a new "likely lossy origin" verdict is collected for the scan's one announcement too, otherwise it
    is announced per file."""
    from sonara.models import AudioAnalysisResult
    from sonara.services.quality import authenticity, events, probe, status

    batch = current_batch(db)
    bulk = bulk or batch is not None
    row = db.get(AudioAnalysisResult, audio.id)
    previous = authenticity.effective(row)
    now = utcnow()
    if outcome.status == "deferred":
        if row is None:
            row = AudioAnalysisResult(audio_file_id=audio.id, algorithm_version=outcome.algorithm_version,
                                      content_version=audio.media_version, status="deferred")  # fmt: skip
            db.add(row)
        elif _is_current(row, audio):
            return row  # the current result stays; this attempt simply didn't happen
        else:
            row.status = "deferred"
        row.error, row.analyzed_at = outcome.error, now
        db.flush()
        return row
    if row is None:
        row = AudioAnalysisResult(audio_file_id=audio.id)
        db.add(row)
    row.algorithm_version = outcome.algorithm_version
    row.content_version = audio.media_version
    row.status, row.error = outcome.status, outcome.error
    row.measured = dict(outcome.measured or {})
    row.spectral = dict(outcome.spectral or {})
    row.claims = dict(outcome.claims or {})
    row.diagnostics = list(outcome.diagnostics or [])
    row.authenticity = outcome.authenticity if outcome.status == "ok" else None
    row.authenticity_confidence = outcome.authenticity_confidence if outcome.status == "ok" else None
    row.authenticity_signals = list(outcome.authenticity_signals or []) if outcome.status == "ok" else []
    row.source_location_id = location_id
    row.elapsed_ms = outcome.elapsed_ms
    row.analyzed_at = now
    claims = outcome.claims or {}
    if outcome.status == "ok":
        probe.apply(audio, ProbeResult(codec_profile=claims.get("codec_profile"),
                                       bitrate_mode=claims.get("bitrate_mode"), encoder=claims.get("encoder"),
                                       channel_layout=claims.get("channel_layout")))  # fmt: skip
        if claims.get("lossless") is not None:
            audio.lossless, audio.lossless_basis = bool(claims["lossless"]), "decoded"
    db.flush()
    if audio.track_id is not None:
        status.mark_dirty(db, [audio.track_id])
    verdict = authenticity.effective(row)
    if not bulk:
        _record_history(db, audio, row, job=job)
        payload: dict[str, Any] = {"track_id": audio.track_id, "audio_file_id": audio.id,
                                   "quality_job_id": job.id if job is not None else None}  # fmt: skip
        if row.status == "ok":
            events.emit(db, "quality.analysis_completed", {**payload, "authenticity": verdict,
                                                           "lossless": bool(audio.lossless)})  # fmt: skip
        else:
            events.emit(db, "quality.analysis_failed", {**payload, "reason": _reason(row.error)})
    elif batch is not None and row.status in ("ok", "failed"):
        batch.analysed.append((audio.track_id, row.status))
    if (
        verdict == "likely_lossy_origin"
        and previous != "likely_lossy_origin"
        and row.authenticity_override is None
    ):
        if batch is not None:
            batch.suspected.append((audio.track_id, audio.id))
        else:
            _announce_suspected(db, audio, row)
    return row


def _reason(error: str | None) -> str:
    """The short reason of a failed analysis ("undecodable", "unsupported" …) from its message."""
    if not error:
        return "undecodable"
    head = error.split(":", 1)[0].strip()
    return head if head in ("undecodable", "unsupported") else "undecodable"


def _record_history(
    db: Session, audio: AudioFile, row: AudioAnalysisResult, *, job: QualityJob | None
) -> None:
    from sonara.services.quality import facts, history

    summary = facts.from_row(audio, row, algorithm_version=ALGORITHM_VERSION).summary()
    severities = Counter(str(d.get("severity")) for d in row.diagnostics or [])
    details = {"status": row.status, "authenticity": row.authenticity, "confidence": row.authenticity_confidence,
               "diagnostics": dict(severities), "algorithm_version": row.algorithm_version,
               "quality_job_id": str(job.id) if job is not None else None}  # fmt: skip
    if row.status != "ok":
        details["reason"] = _reason(row.error)
    actor = job.created_by_id if job is not None else None
    history.record(db, "analysis_completed" if row.status == "ok" else "analysis_failed", track=audio.track_id,
                   audio_file_id=audio.id, actor=actor, after=summary,
                   outcome="ok" if row.status == "ok" else "failed", details=details)  # fmt: skip


def _announce_suspected(db: Session, audio: AudioFile, row: AudioAnalysisResult) -> None:
    """``quality.suspected_transcode`` and a notification for the people who manage Quality (once per change; each
    person's severity threshold and digest apply)."""
    from sonara.services.quality import events

    confidence = row.authenticity_confidence
    events.emit(db, "quality.suspected_transcode", {
        "track_id": audio.track_id, "audio_file_id": audio.id, "verdict": "likely_lossy_origin",
        "confidence": round(confidence * 100) if confidence is not None else None, "codec": audio.codec,
    })  # fmt: skip
    _notify_suspected(db, [(audio.track_id, audio.id)])


def _notify_suspected(db: Session, found: list[tuple[uuid.UUID | None, uuid.UUID]]) -> None:
    from sonara.models import AudioFile
    from sonara.services.quality import digest

    audio = db.get(AudioFile, found[0][1]) if len(found) == 1 else None
    if audio is not None:
        digest.notify_managers(
            db, "quality.suspected_transcode", "Suspected transcode found",
            f"“{_track_title(db, audio.track_id)}” is a {audio.codec.upper()} file that was probably converted from "
            "a lossy one (a heuristic, with its confidence on the track page). Nothing was changed.",
            track_id=audio.track_id, data={"audio_file_id": str(audio.id)}, group_key="quality:suspected_transcode",
        )  # fmt: skip
        return
    digest.notify_managers(
        db, "quality.suspected_transcode", f"{len(found)} suspected transcodes found",
        f"A scan found {len(found)} lossless files that were probably converted from lossy ones (a heuristic, with "
        "its confidence on each track page). Nothing was changed.",
        data={"count": len(found)}, group_key="quality:suspected_transcode",
    )  # fmt: skip


def finish_scan(db: Session, job: QualityJob, batch: ScanBatch, *, level: str | None = None,
                trigger: str = "scan") -> None:  # fmt: skip
    """What a scan's run found, said once: one history entry per outcome, one hook event per kind (``count`` and at
    most 100 ``track_ids``, no single ``track_id``) and one notification per kind for the people who manage
    Quality (``level``/``trigger``: the verification's, when the scan verified files)."""
    from sonara.services.quality import events, integrity

    _scan_summary(db, job, batch.analysed)
    integrity.scan_summary(db, job, batch, level=level, trigger=trigger)
    if batch.suspected:
        events.emit(db, "quality.suspected_transcode", {"verdict": "likely_lossy_origin",
                                                        "count": len(batch.suspected),
                                                        "track_ids": [t for t, _ in batch.suspected if t]})  # fmt: skip
        _notify_suspected(db, batch.suspected)


def _track_title(db: Session, track_id: uuid.UUID | None) -> str:
    from sonara.models import Track

    track = db.get(Track, track_id) if track_id is not None else None
    return track.title if track is not None else "A file"


# --- one catalogued file ----------------------------------------------------------------------------------------


def _context(audio: AudioFile) -> dict[str, Any]:
    """What a worker thread needs about a file (plain values: ORM objects stay in the main thread)."""
    from sonara.services.quality.facts import provider_of

    return {"provenance": provider_of(audio.source_key),
            "extension": PurePosixPath(audio.relative_path).suffix.lower() or None}  # fmt: skip


def wait_reason(exc: BaseException) -> str:
    """What a job waits for when the bytes couldn't be read: "budget" when a limit said wait, else "storage"."""
    from sonara.services.storage.media import MediaUnavailable

    return "budget" if isinstance(exc, MediaUnavailable) and exc.reason == "budget" else "storage"


def _analyze(db: Session, audio: AudioFile, *, job: QualityJob | None = None
             ) -> tuple[AudioAnalysisResult, AnalysisOutcome, str | None]:  # fmt: skip
    from sonara.services.quality import base, probe
    from sonara.services.storage import media

    if audio.status == "retired":
        raise QualityConflict("A retired file keeps its last analysis; it isn't analysed again.",
                              details={"reason": "retired"})  # fmt: skip
    if not decoding.available():
        raise FFmpegMissing()
    settings = base.settings(db)
    ctx = _context(audio)
    waiting: str | None = None
    try:
        with media.pass_for(db, audio, PASS_PURPOSES, allow_fetch=True) as path:
            h = probe.headers(path, extension=ctx["extension"])
            passed = run_pass(
                path, headers=h, provenance=ctx["provenance"], low_priority=settings.low_priority
            )
            outcome = passed.outcome or _deferred("The analysis didn't produce a result.")
    except FFmpegMissing:
        raise
    except Exception as exc:
        if not probe.is_unavailable(exc):
            raise
        outcome, waiting = _deferred(unavailable_message(exc)), wait_reason(exc)
    if outcome.status == "deferred" and waiting is None:
        waiting = "window"  # it ran out of time: try again later
    return record(db, audio, outcome, job=job), outcome, waiting


def analyze(db: Session, audio: AudioFile, *, job: QualityJob | None = None) -> AudioAnalysisResult:
    """Analyse one catalogued file and :func:`record` it. A storage outage or local ``OSError`` gives status
    ``deferred`` (never failed, never corrupt). Retired files are refused (``QualityConflict``)."""
    row, _, _ = _analyze(db, audio, job=job)
    return row


def result(db: Session, audio_file_id: uuid.UUID) -> AudioAnalysisResult | None:
    """The stored analysis of a file, current or not (implemented)."""
    from sonara.models import AudioAnalysisResult

    return db.get(AudioAnalysisResult, audio_file_id)


def due(db: Session, *, limit: int, include_non_primary: bool = True) -> list[uuid.UUID]:
    """Present files whose analysis is missing or stale (another algorithm version, or a ``content_version`` other
    than the file's ``media_version``), primaries first, retired never."""
    from sonara.models import AudioAnalysisResult, AudioFile, Track

    retry_before = utcnow() - DEFER_RETRY
    primary = select(Track.id).where(Track.primary_audio_file_id == AudioFile.id).exists()
    stale = or_(
        AudioAnalysisResult.audio_file_id.is_(None),
        and_(AudioAnalysisResult.status != "deferred",
             or_(AudioAnalysisResult.algorithm_version != ALGORITHM_VERSION,
                 AudioAnalysisResult.content_version.is_distinct_from(AudioFile.media_version))),
        and_(AudioAnalysisResult.status == "deferred", AudioAnalysisResult.analyzed_at < retry_before),
    )  # fmt: skip
    query = (
        select(AudioFile.id)
        .outerjoin(AudioAnalysisResult, AudioAnalysisResult.audio_file_id == AudioFile.id)
        .where(AudioFile.status == "present", AudioFile.track_id.isnot(None), stale)
    )
    if not include_non_primary:
        query = query.where(primary)
    query = query.order_by(primary.desc(), AudioFile.created_at, AudioFile.id).limit(max(0, limit))
    return list(db.scalars(query))


# --- requests and jobs ------------------------------------------------------------------------------------------


def files_for(db: Session, audio_file_ids: list[uuid.UUID], track_id: uuid.UUID | None) -> list[AudioFile]:
    """The files a request names (they must exist and belong to ``track_id`` when given), or every present file of
    ``track_id`` when none are named. Retired and missing files are left out; none left: 409."""
    from sonara.models import AudioFile, Track

    if track_id is not None and db.get(Track, track_id) is None:
        raise NotFound("Track not found.")
    if audio_file_ids:
        found = {a.id: a for a in db.scalars(select(AudioFile).where(AudioFile.id.in_(audio_file_ids)))}
        missing = [i for i in audio_file_ids if i not in found or (track_id is not None
                                                                   and found[i].track_id != track_id)]  # fmt: skip
        if missing:
            raise NotFound("Audio file not found.", details={"audio_file_ids": [str(i) for i in missing]})
        files = [found[i] for i in dict.fromkeys(audio_file_ids)]
    else:
        assert track_id is not None
        files = list(db.scalars(select(AudioFile).where(AudioFile.track_id == track_id)
                                .order_by(AudioFile.created_at, AudioFile.id)))  # fmt: skip
    present = [a for a in files if a.status == "present"]
    if not present:
        raise QualityConflict("None of these files can be read now (they're missing, unreadable or retired).",
                              details={"reason": "no_present_files"})  # fmt: skip
    return present


def request(db: Session, user: User | None, audio_file_ids: list[uuid.UUID], *, track_id: uuid.UUID | None = None,
            origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue an analysis of some files (empty with ``track_id``: every present file of the track; one ``analyze`` job
    per file, or one ``analyze_scan`` for many); returns the job the route reports (202)."""
    if not decoding.available():
        raise FFmpegMissing()
    files = files_for(db, audio_file_ids, track_id)
    if len(files) == 1:
        audio = files[0]
        job, _ = jobs.create(db, "analyze", user=user, track_id=audio.track_id, audio_file_id=audio.id,
                             job_key=f"quality:analyze:{audio.id}", origin=origin)  # fmt: skip
        return job
    key = f"quality:analyze:track:{track_id}" if track_id is not None else None
    job, _ = jobs.create(db, "analyze_scan", user=user, track_id=track_id,
                         params={"audio_file_ids": [str(a.id) for a in files], "manual": True}, job_key=key,
                         origin=origin)  # fmt: skip
    return job


def wait_or_give_up(db: Session, job: QualityJob, waiting_for: str, message: str | None) -> bool:
    """Park a requested job whose file couldn't be read (storage, a budget, its time limit) to try again later,
    backing off; False (the job just completes, saying so) after :data:`MAX_DEFERRED_ATTEMPTS` tries."""
    if job.attempts >= MAX_DEFERRED_ATTEMPTS:
        return False
    jobs.wait(db, job, waiting_for, retry_at=utcnow() + timedelta(minutes=30 * max(1, job.attempts)),
              detail=message)  # fmt: skip
    return True


@jobs.handler("analyze")
def _analyze_job(db: Session, job: QualityJob) -> dict[str, Any]:
    from sonara.models import AudioFile

    audio = db.get(AudioFile, job.audio_file_id) if job.audio_file_id else None
    if audio is None:
        return {"skipped": "gone"}
    row, outcome, waiting = _analyze(db, audio, job=job)
    if outcome.status == "deferred" and waiting is not None:
        wait_or_give_up(db, job, waiting, outcome.error)
    return {"audio_file_id": str(audio.id), "status": outcome.status, "authenticity": row.authenticity,
            "error": outcome.error}  # fmt: skip


# --- batches (scans and multi-file requests) ---------------------------------------------------------------------


Compute = Callable[[Path, dict[str, Any]], Any]
Finish = Callable[["AudioFile", Any], str]


def run_batch(db: Session, job: QualityJob, ids: list[uuid.UUID], *, compute: Compute, finish: Finish,
              unavailable: Callable[[AudioFile, BaseException], str], purposes: tuple[str, ...],
              deadline: datetime | None, concurrency: int, temp_bytes: int) -> dict[str, Any]:  # fmt: skip
    """Work through ``ids`` from ``job.result["next"]`` on: for each present file, stage it once
    (``media.pass_for``, in this thread: the session isn't shared), run ``compute(path, context)`` in one of
    ``concurrency`` worker threads (FFmpeg and numpy, no database), then ``finish(audio, value)`` here (the value or
    the exception). A file that can't be read goes to ``unavailable``. Remote files staged at once stay within
    ``temp_bytes``. Stops at ``deadline`` or when the job is paused or cancelled (what's in flight finishes);
    progress and counts are committed as it goes, so a resumed job continues where it stopped."""
    from sonara.models import AudioFile
    from sonara.services.quality import probe
    from sonara.services.storage import media

    state = dict(job.result or {})
    index = int(state.get("next", 0))
    counts: Counter[str] = Counter(state.get("counts") or {})
    total = len(ids)
    pending: dict[Future[Any], tuple[uuid.UUID, ExitStack, int, int]] = {}
    staged_bytes = 0
    stop: str | None = None
    with ThreadPoolExecutor(max_workers=max(1, concurrency), thread_name_prefix="quality") as pool:
        while True:
            while stop is None and index < total and len(pending) < max(1, concurrency):
                if deadline is not None and utcnow() >= deadline:
                    stop = "time"
                    break
                audio = db.get(AudioFile, ids[index])
                if audio is None or audio.status != "present":
                    index += 1
                    counts["skipped"] += 1
                    continue
                size = int(audio.size_bytes or 0) if media.is_remote_root(audio.library_root) else 0
                if pending and staged_bytes + size > temp_bytes:
                    break  # wait for room in the temporary space
                index += 1
                stack = ExitStack()
                try:
                    path = stack.enter_context(media.pass_for(db, audio, purposes, allow_fetch=True))
                except Exception as exc:
                    stack.close()
                    if not probe.is_unavailable(exc):
                        raise
                    counts[unavailable(audio, exc)] += 1
                    continue
                future = pool.submit(compute, path, _context(audio))
                pending[future] = (audio.id, stack, size, index - 1)
                staged_bytes += size
            if not pending:
                break
            done, _ = wait(list(pending), return_when=FIRST_COMPLETED)
            for future in done:
                audio_id, stack, size, _ = pending.pop(future)
                staged_bytes -= size
                try:
                    value: Any = future.result()
                except Exception as exc:
                    value = exc
                finally:
                    stack.close()
                audio = db.get(AudioFile, audio_id)
                if audio is None:
                    counts["skipped"] += 1
                    continue
                if isinstance(value, BaseException) and probe.is_unavailable(value):
                    counts[unavailable(audio, value)] += 1
                elif isinstance(value, FFmpegMissing):
                    raise value
                else:
                    counts[finish(audio, value)] += 1
            # a job started again after a crash resumes at the first file still in flight (redoing a few at most)
            resume_at = min((entry[3] for entry in pending.values()), default=index)
            jobs.set_progress(db, job, (index - len(pending)) / total if total else 1.0, next=resume_at,
                              total=total, counts=dict(counts))  # fmt: skip
            if stop is None and not jobs.heartbeat(db, job):
                stop = "paused"
    return {"next": index, "total": total, "counts": dict(counts), "stopped": stop,
            "remaining": max(0, total - index)}  # fmt: skip


def _scan_summary(db: Session, job: QualityJob, done: list[tuple[uuid.UUID | None, str]]) -> None:
    """One history entry and one event per outcome for a scan (bulk runs never write per-file entries)."""
    from sonara.services.quality import events, history

    ok = [t for t, s in done if s == "ok"]
    failed = [t for t, s in done if s == "failed"]
    if ok:
        history.record(db, "analysis_completed", actor=job.created_by_id, count=len(ok),
                       details={"track_ids": [str(t) for t in ok[:100] if t], "quality_job_id": str(job.id)})  # fmt: skip
        events.emit(db, "quality.analysis_completed", {"quality_job_id": job.id, "count": len(ok),
                                                       "track_ids": [t for t in ok if t]})  # fmt: skip
    if failed:
        history.record(db, "analysis_failed", actor=job.created_by_id, count=len(failed), outcome="failed",
                       details={"track_ids": [str(t) for t in failed[:100] if t], "quality_job_id": str(job.id)})  # fmt: skip
        events.emit(db, "quality.analysis_failed", {"quality_job_id": job.id, "count": len(failed),
                                                    "track_ids": [t for t in failed if t], "reason": "undecodable"})  # fmt: skip


def _ids(params: dict[str, Any]) -> list[uuid.UUID]:
    out = []
    for value in params.get("audio_file_ids") or []:
        try:
            out.append(uuid.UUID(str(value)))
        except ValueError:
            continue
    return out


def _deadline(params: dict[str, Any]) -> datetime | None:
    value = params.get("deadline")
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


@jobs.handler("analyze_scan")
def _analyze_scan_job(db: Session, job: QualityJob) -> dict[str, Any]:
    from sonara.services.quality import base, integrity

    if not decoding.available():
        raise FFmpegMissing()
    settings = base.settings(db)
    params = dict(job.params or {})
    # a scheduled scan verifies the files due for it from the same decode (a full decode satisfies every decode
    # level up to full_decode; checksum and comprehensive need their own verification scan)
    level = params.get("level") if params.get("verify") else None
    if level not in ("metadata", "container", "partial_decode", "full_decode"):
        level = None
    verify_due = set(integrity.due(db, level=str(level), limit=100_000)) if level else set()

    def compute(path: Path, ctx: dict[str, Any]) -> PassResult:
        from sonara.services.quality import probe

        h = probe.headers(path, extension=ctx["extension"])
        return run_pass(path, headers=h, provenance=ctx["provenance"], low_priority=settings.low_priority)

    def finish(audio: AudioFile, value: Any) -> str:
        if isinstance(value, BaseException):
            logger.warning("analysis failed", extra={"audio_file_id": str(audio.id)}, exc_info=value)
            outcome = AnalysisOutcome(status="failed", algorithm_version=ALGORITHM_VERSION,
                                      error=f"undecodable: {type(value).__name__}")  # fmt: skip
            record(db, audio, outcome, job=job, bulk=True)
            return "failed"
        assert isinstance(value, PassResult)
        assert value.outcome is not None
        record(db, audio, value.outcome, job=job, bulk=True)
        if level and audio.id in verify_due and value.outcome.status != "deferred":
            integrity.record(db, audio, integrity.from_pass(value, level=str(level)), trigger="scan", job=job,
                             bulk=True)  # fmt: skip
        return value.outcome.status

    def unavailable(audio: AudioFile, exc: BaseException) -> str:
        record(db, audio, _deferred(unavailable_message(exc)), job=job, bulk=True)
        return "deferred"

    with scan_batch(db) as batch:
        summary = run_batch(db, job, _ids(params), compute=compute, finish=finish, unavailable=unavailable,
                            purposes=PASS_PURPOSES, deadline=_deadline(params),
                            concurrency=int(params.get("concurrency") or settings.max_concurrency),
                            temp_bytes=int(params.get("max_temp_gb") or settings.max_temp_gb) * 1024**3)  # fmt: skip
    finish_scan(db, job, batch, level=level, trigger="scan")
    return summary


# --- the scheduled runner -----------------------------------------------------------------------------------------


def _clock(value: str) -> tuple[int, int]:
    hours, minutes = value.split(":", 1)
    return int(hours), int(minutes)


def window_end(now: datetime, start: str | None, end: str | None, timezone: str) -> datetime | None:
    """The end (UTC) of the analysis window ``now`` falls in, or None when it's outside the window. No window (both
    None): always inside, ending in a day. Windows may cross midnight ("22:00" to "06:00")."""
    if start is None or end is None:
        return now + timedelta(days=1)
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        zone = ZoneInfo("UTC")
    local = now.astimezone(zone)
    (sh, sm), (eh, em) = _clock(start), _clock(end)
    start_at = local.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end_at = local.replace(hour=eh, minute=em, second=0, microsecond=0)
    if start_at < end_at:
        inside = start_at <= local < end_at
    else:  # crosses midnight
        inside = local >= start_at or local < end_at
        if local >= start_at:
            end_at += timedelta(days=1)
    return end_at.astimezone(now.tzinfo) if inside else None


def run_scheduled(db: Session) -> dict[str, Any]:
    """The ``quality.run`` schedule (off by default; enabled when ``analysis_scan_enabled`` or
    ``verification_scan_enabled``): inside the window, start budgeted ``analyze_scan``/``verify_scan`` jobs
    (``max_files_per_run``, ``max_minutes_per_run``, ``max_concurrency``, ``max_temp_gb``) ranking below playback.
    Returns a summary for the schedule run.

    One scheduled scan runs at a time (analysis first; verification of files that need no analysis when nothing is
    left to analyse). A file due for both is analysed and verified from the same decode."""
    from sonara.services.quality import base, integrity

    settings = base.settings(db)
    if not (settings.analysis_scan_enabled or settings.verification_scan_enabled):
        return {"skipped": "disabled"}
    if not decoding.available():
        return {"skipped": "ffmpeg_missing"}
    now = utcnow()
    end = window_end(now, settings.window_start, settings.window_end, settings.timezone)
    if end is None:
        return {"skipped": "outside_window"}
    for key in (SCAN_KEY, integrity.SCAN_KEY):
        running = jobs.active(db, key)
        if running is not None:
            return {"running": str(running.id), "kind": running.kind}
    deadline = min(end, now + timedelta(minutes=settings.max_minutes_per_run))
    common = {"scheduled": True, "deadline": deadline.isoformat(), "concurrency": settings.max_concurrency,
              "max_temp_gb": settings.max_temp_gb}  # fmt: skip
    level = settings.verification.library_scan
    if settings.analysis_scan_enabled:
        ids = due(db, limit=settings.max_files_per_run, include_non_primary=settings.analyze_non_primary)
        if ids:
            job, _ = jobs.create(db, "analyze_scan", user=None, job_key=SCAN_KEY,
                                 params={**common, "audio_file_ids": [str(i) for i in ids],
                                         "verify": settings.verification_scan_enabled, "level": level})  # fmt: skip
            return {"started": "analyze_scan", "job_id": str(job.id), "files": len(ids)}
    if settings.verification_scan_enabled:
        ids = integrity.due(db, level=level, limit=settings.max_files_per_run)
        if ids:
            job, _ = jobs.create(db, "verify_scan", user=None, job_key=integrity.SCAN_KEY,
                                 params={**common, "audio_file_ids": [str(i) for i in ids], "level": level})  # fmt: skip
            return {"started": "verify_scan", "job_id": str(job.id), "files": len(ids)}
    return {"idle": True}


# --- views --------------------------------------------------------------------------------------------------------


def _artist(track: Track | None) -> str | None:
    if track is None:
        return None
    try:
        return ", ".join(a.name for a in track.primary_artists)[:500] or None
    except Exception:
        return None


def _user_name(db: Session, user_id: uuid.UUID | None) -> str | None:
    from sonara.models import User

    person = db.get(User, user_id) if user_id is not None else None
    return person.display_name if person is not None else None


def authenticity_view(db: Session, row: AudioAnalysisResult | None) -> dict[str, Any] | None:
    """The authenticity part of an analysis as people see it (the verdict that counts, the analysis's own verdict,
    its confidence and signals, and a manager's override as evidence)."""
    if row is None:
        return None
    override = None
    if row.authenticity_override:
        override = {"verdict": row.authenticity_override, "by_id": row.authenticity_override_by_id,
                    "by_name": _user_name(db, row.authenticity_override_by_id), "at": row.authenticity_override_at,
                    "note": row.authenticity_override_note}  # fmt: skip
    return {"verdict": row.authenticity_override or row.authenticity, "analysis_verdict": row.authenticity,
            "confidence": row.authenticity_confidence, "signals": row.authenticity_signals or [],
            "override": override}  # fmt: skip


def view(db: Session, user: User, audio: AudioFile) -> dict[str, Any]:
    """``GET /audio-files/{id}/analysis``: the stored analysis (measured, spectral summary, claims, diagnostics,
    authenticity with confidence, signals and any override), ``algorithm_version``, ``current`` (algorithm and
    ``content_version`` match), ``analyzed_at``; ``{"status": "missing"}`` when never analysed."""
    from sonara.models import AudioAnalysisResult

    del user  # anyone with quality.use sees the analysis of any file in the library
    row = db.get(AudioAnalysisResult, audio.id)
    base = {
        "audio_file_id": audio.id,
        "track_id": audio.track_id,
        "current_algorithm_version": ALGORITHM_VERSION,
    }
    if row is None:
        return {**base, "status": "missing", "current": False}
    return {**base, "status": row.status, "error": row.error, "current": _is_current(row, audio),
            "algorithm_version": row.algorithm_version, "analyzed_at": row.analyzed_at, "elapsed_ms": row.elapsed_ms,
            "measured": row.measured or {}, "spectral": row.spectral or {}, "claims": row.claims or {},
            "diagnostics": row.diagnostics or [], "authenticity": authenticity_view(db, row)}  # fmt: skip


def track_view(db: Session, user: User, track_id: uuid.UUID) -> dict[str, Any]:
    """``GET /tracks/{id}/quality/technical`` (the track page's technical part): every file of the recording that
    isn't retired, the primary first, each with its facts (what's measured, claimed or estimated), its analysis and
    its integrity summary, plus whether FFmpeg is available here."""
    from sonara.models import AudioAnalysisResult, AudioFile, Track
    from sonara.services.quality import facts, integrity

    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    files = list(db.scalars(select(AudioFile).where(AudioFile.track_id == track_id, AudioFile.status != "retired")
                            .order_by(AudioFile.created_at, AudioFile.id)))  # fmt: skip
    files.sort(key=lambda a: a.id != track.primary_audio_file_id)
    rows = {r.audio_file_id: r for r in db.scalars(select(AudioAnalysisResult)
                                                   .where(AudioAnalysisResult.audio_file_id.in_([a.id for a in files])))}  # fmt: skip
    items = []
    for audio in files:
        row = rows.get(audio.id)
        items.append({
            "audio_file_id": audio.id, "primary": audio.id == track.primary_audio_file_id, "status": audio.status,
            "codec": audio.codec, "container": audio.container,
            "facts": facts.from_row(audio, row, algorithm_version=ALGORITHM_VERSION).to_json(),
            "analysis": view(db, user, audio), "integrity": integrity.summary(db, audio),
        })  # fmt: skip
    return {"track_id": track_id, "title": track.title, "ffmpeg": decoding.available(), "files": items,
            "can_manage": user.has_permission("quality.manage")}  # fmt: skip


def health(db: Session, user: User) -> dict[str, Any]:
    """``GET /quality/health`` (Audio Health): counts of files by integrity status and analysis state, recent
    failures, unavailable files kept apart from damaged ones (files of recordings the person can see: content
    restrictions apply)."""
    from sonara.models import AudioAnalysisResult, AudioFile, AudioIntegrityCheck, QualityJob
    from sonara.models.quality import JOB_ACTIVE
    from sonara.services.quality import base, integrity

    del user
    live = AudioFile.status != "retired"
    by_status = dict(db.execute(seen_files(db, select(AudioFile.status, func.count())).where(live)
                                .group_by(AudioFile.status)).all())  # fmt: skip
    by_integrity = dict(db.execute(seen_files(db, select(AudioFile.integrity_status, func.count()))
                                   .where(AudioFile.status == "present").group_by(AudioFile.integrity_status)).all())  # fmt: skip
    present = int(by_status.get("present", 0))
    content_matches = AudioAnalysisResult.content_version.is_not_distinct_from(AudioFile.media_version)
    rows = db.execute(
        seen_files(db, select(AudioAnalysisResult.status, AudioAnalysisResult.algorithm_version, content_matches,
                              func.count()).join(AudioFile, AudioFile.id == AudioAnalysisResult.audio_file_id))
        .where(AudioFile.status == "present")
        .group_by(AudioAnalysisResult.status, AudioAnalysisResult.algorithm_version, content_matches)
    ).all()  # fmt: skip
    analysis = {"current": 0, "stale": 0, "failed": 0, "deferred": 0}
    analysed = 0
    for state, version, same_content_version, count in rows:
        same_algorithm, same_content = version == ALGORITHM_VERSION, bool(same_content_version)
        analysed += int(count)
        if state == "ok":
            analysis["current" if same_algorithm and same_content else "stale"] += int(count)
        elif state == "failed":
            analysis["failed" if same_content else "stale"] += int(count)
        else:
            analysis["deferred"] += int(count)
    analysis["never"] = max(0, present - analysed)
    verdict = func.coalesce(AudioAnalysisResult.authenticity_override, AudioAnalysisResult.authenticity)
    verdicts = dict(db.execute(seen_files(db, select(verdict, func.count())
                                          .join(AudioFile, AudioFile.id == AudioAnalysisResult.audio_file_id))
                               .where(live, AudioAnalysisResult.status == "ok").group_by(verdict)).all())  # fmt: skip
    inflated = db.scalar(seen_files(db, select(func.count()).select_from(AudioAnalysisResult)
                                    .join(AudioFile, AudioFile.id == AudioAnalysisResult.audio_file_id))
                         .where(live, _resolution_filter()))  # fmt: skip
    with_errors = db.scalar(seen_files(db, select(func.count()).select_from(AudioAnalysisResult)
                                       .join(AudioFile, AudioFile.id == AudioAnalysisResult.audio_file_id))
                            .where(live, AudioAnalysisResult.diagnostics.contains([{"severity": "error"}])))  # fmt: skip
    recent = db.execute(
        seen_files(db, select(AudioIntegrityCheck, AudioFile)
                   .join(AudioFile, AudioFile.id == AudioIntegrityCheck.audio_file_id))
        .where(AudioIntegrityCheck.result.in_(("failed", "unavailable")), live)
        .order_by(AudioIntegrityCheck.checked_at.desc()).limit(20)
    ).all()  # fmt: skip
    failures: list[dict[str, Any]] = []
    unavailable: list[dict[str, Any]] = []
    for check, audio in recent:
        item = integrity.check_out(check) | _file_out(db, audio)
        (failures if check.result == "failed" else unavailable).append(item)
    settings = base.settings(db)
    active = db.scalar(select(func.count()).select_from(QualityJob)
                       .where(QualityJob.kind.in_(ANALYSIS_JOB_KINDS), QualityJob.state.in_(JOB_ACTIVE)))  # fmt: skip
    return {
        "files": sum(int(v) for v in by_status.values()),
        "present": present,
        "missing": int(by_status.get("missing", 0)),
        "unreadable": int(by_status.get("unreadable", 0)),
        "integrity": {
            k: int(by_integrity.get(k, 0)) for k in ("unknown", "ok", "warnings", "failed", "unavailable")
        },
        "analysis": analysis,
        "authenticity": {
            k: int(verdicts.get(k, 0))
            for k in (
                "no_indicators",
                "possible_lossy_origin",
                "likely_lossy_origin",
                "confirmed_by_source",
                "not_assessable",
            )
        }
        | {"inflated_resolution": int(inflated or 0)},
        "diagnostic_errors": int(with_errors or 0),
        "recent_failures": failures[:10],
        "recent_unavailable": unavailable[:5],
        "skipped_formats": skipped_formats(db),
        "scans": {
            "analysis_enabled": settings.analysis_scan_enabled,
            "verification_enabled": settings.verification_scan_enabled,
            "window_start": settings.window_start,
            "window_end": settings.window_end,
            "timezone": settings.timezone,
            "library_scan_level": settings.verification.library_scan,
            "acquisition_level": settings.verification.acquisition,
        },
        "ffmpeg": decoding.available(),
        "active_jobs": int(active or 0),
        "algorithm_version": ALGORITHM_VERSION,
    }


def skipped_formats(db: Session) -> list[dict[str, Any]]:
    """Files in the libraries that Sonara doesn't read (their format isn't supported), from the latest whole-library
    scan of each library: ``[{library_root_id, library_name, extension, count}]``. Reported only; never touched."""
    from sonara.models import LibraryRoot, LibraryScan

    scans = db.execute(
        select(LibraryScan.skipped_formats)
        .where(LibraryScan.state == "completed", LibraryScan.sub_path.is_(None))
        .order_by(LibraryScan.finished_at.desc().nulls_last()).limit(50)
    ).scalars()  # fmt: skip
    latest: dict[str, dict[str, int]] = {}
    for per_root in scans:
        for root_key, counts in (per_root or {}).items():
            latest.setdefault(str(root_key), dict(counts or {}))
    ids: list[uuid.UUID] = []
    for key in latest:
        try:
            ids.append(uuid.UUID(key))
        except ValueError:
            continue
    names: dict[uuid.UUID, str] = {}
    if ids:
        names = {row[0]: row[1] for row in db.execute(select(LibraryRoot.id, LibraryRoot.name)
                                                      .where(LibraryRoot.id.in_(ids)))}  # fmt: skip
    out = []
    for library_id in ids:
        if library_id not in names:
            continue  # the library was removed
        for extension, count in sorted(latest[str(library_id)].items()):
            if int(count) > 0:
                out.append({"library_root_id": library_id, "library_name": names[library_id],
                            "extension": extension, "count": int(count)})  # fmt: skip
    return out


def seen_files(db: Session, query: Any) -> Any:
    """``query`` (it reads ``audio_files``) narrowed to files of recordings a person with content restrictions can see:
    the join reads ``tracks``, which the restrictions narrow (files of no recording are left out then). Unchanged
    without restrictions."""
    from sonara.models import AudioFile, Track
    from sonara.services import restrictions

    current = restrictions.current(db)
    if current is None or not current.active:
        return query
    return query.join(Track, Track.id == AudioFile.track_id)


def _file_out(db: Session, audio: AudioFile) -> dict[str, Any]:
    from sonara.models import Track

    track = db.get(Track, audio.track_id) if audio.track_id is not None else None
    return {"audio_file_id": audio.id, "track_id": audio.track_id, "title": track.title if track else None,
            "artist": _artist(track), "codec": audio.codec, "container": audio.container,
            "sample_rate_hz": audio.sample_rate_hz, "bit_depth": audio.bit_depth, "bitrate_kbps": audio.bitrate_kbps,
            "primary": track is not None and track.primary_audio_file_id == audio.id,
            "file_status": audio.status}  # fmt: skip


def _cursor(when: datetime, ident: uuid.UUID) -> str:
    return encode_cursor([when.isoformat(), str(ident)])


def queue(db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None,
          limit: int = 50) -> dict[str, Any]:  # fmt: skip
    """``GET /quality/analysis/queue``: files awaiting analysis or verification and the active analysis jobs,
    ``{items, next_cursor, active_jobs}``. Items are present files with no current analysis, newest first (each with
    why it's waiting and its integrity status); ``counts`` has how many await analysis and verification. Files of
    recordings the person can see (content restrictions apply)."""
    from sonara.models import AudioAnalysisResult, AudioFile, QualityJob
    from sonara.models.quality import JOB_ACTIVE
    from sonara.schemas.quality import QualityJobOut

    stale = or_(AudioAnalysisResult.audio_file_id.is_(None), AudioAnalysisResult.status != "ok",
                AudioAnalysisResult.algorithm_version != ALGORITHM_VERSION,
                AudioAnalysisResult.content_version.is_distinct_from(AudioFile.media_version))  # fmt: skip
    base_query = (seen_files(db, select(AudioFile, AudioAnalysisResult)
                             .outerjoin(AudioAnalysisResult, AudioAnalysisResult.audio_file_id == AudioFile.id))
                  .where(AudioFile.status == "present", AudioFile.track_id.isnot(None), stale))  # fmt: skip
    query = base_query
    if before is not None:
        created, ident = before
        query = query.where(or_(AudioFile.created_at < created,
                                and_(AudioFile.created_at == created, AudioFile.id < ident)))  # fmt: skip
    rows = db.execute(query.order_by(AudioFile.created_at.desc(), AudioFile.id.desc()).limit(limit)).all()
    items = []
    for audio, row in rows:
        if row is None:
            reason = "never"
        elif row.status == "deferred":
            reason = "deferred"
        elif row.status == "failed" and row.content_version == audio.media_version \
                and row.algorithm_version == ALGORITHM_VERSION:  # fmt: skip
            reason = "failed"
        elif row.content_version != audio.media_version:
            reason = "changed"
        else:
            reason = "stale"
        items.append(_file_out(db, audio) | {"reason": reason, "integrity_status": audio.integrity_status,
                                              "error": row.error if row is not None else None,
                                              "created_at": audio.created_at})  # fmt: skip
    awaiting = db.scalar(select(func.count()).select_from(base_query.subquery()))
    unverified = db.scalar(seen_files(db, select(func.count()).select_from(AudioFile))
                           .where(AudioFile.status == "present", AudioFile.integrity_status == "unknown"))  # fmt: skip
    active = list(db.scalars(select(QualityJob).where(QualityJob.kind.in_(ANALYSIS_JOB_KINDS),
                                                      QualityJob.state.in_(JOB_ACTIVE))
                             .order_by(QualityJob.created_at.desc()).limit(20)))  # fmt: skip
    if not user.has_permission("quality.manage"):
        active = [j for j in active if j.created_by_id == user.id or j.created_by_id is None]
    last = rows[-1][0] if len(rows) == limit else None
    return {"items": items, "next_cursor": _cursor(last.created_at, last.id) if last is not None else None,
            "counts": {"awaiting_analysis": int(awaiting or 0), "awaiting_verification": int(unverified or 0)},
            "active_jobs": [QualityJobOut.model_validate(j) for j in active]}  # fmt: skip


def _resolution_filter() -> Any:
    from sonara.models import AudioAnalysisResult

    return or_(AudioAnalysisResult.authenticity_signals.contains([{"code": "upsampled"}]),
               AudioAnalysisResult.authenticity_signals.contains([{"code": "padded_bit_depth"}]))  # fmt: skip


def suspected(db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50,
              kind: str = "lossy_origin") -> dict[str, Any]:  # fmt: skip
    """``GET /quality/suspected-transcodes``: files with a possible or likely lossy origin, ``{items,
    next_cursor}``. ``kind`` "resolution" lists files with inflated resolution instead (upsampled, padded bit
    depth). A manager's override counts: a file overridden to "no suspicious indicators" isn't listed. Files of
    recordings the person can see (content restrictions apply)."""
    from sonara.models import AudioAnalysisResult, AudioFile

    del user
    verdict = func.coalesce(AudioAnalysisResult.authenticity_override, AudioAnalysisResult.authenticity)
    query = (seen_files(db, select(AudioAnalysisResult, AudioFile)
                        .join(AudioFile, AudioFile.id == AudioAnalysisResult.audio_file_id))
             .where(AudioFile.status != "retired"))  # fmt: skip
    if kind == "resolution":
        query = query.where(_resolution_filter())
    else:
        query = query.where(verdict.in_(("possible_lossy_origin", "likely_lossy_origin")))
    if before is not None:
        when, ident = before
        query = query.where(or_(AudioAnalysisResult.analyzed_at < when,
                                and_(AudioAnalysisResult.analyzed_at == when,
                                     AudioAnalysisResult.audio_file_id < ident)))  # fmt: skip
    rows = db.execute(query.order_by(AudioAnalysisResult.analyzed_at.desc(),
                                     AudioAnalysisResult.audio_file_id.desc()).limit(limit)).all()  # fmt: skip
    items = []
    for row, audio in rows:
        items.append(_file_out(db, audio) | {
            "authenticity": authenticity_view(db, row), "analyzed_at": row.analyzed_at,
            "effective_bit_depth": (row.measured or {}).get("effective_bit_depth"),
            "cutoff_hz": (row.spectral or {}).get("cutoff_hz"), "current": _is_current(row, audio),
        })  # fmt: skip
    last = rows[-1][0] if len(rows) == limit else None
    return {"items": items,
            "next_cursor": _cursor(last.analyzed_at, last.audio_file_id)
            if last is not None and last.analyzed_at is not None else None}  # fmt: skip


__all__ = [
    "ALGORITHM_VERSION",
    "PASS_PURPOSES",
    "PassResult",
    "analyze",
    "analyze_path",
    "authenticity_view",
    "due",
    "files_for",
    "health",
    "queue",
    "record",
    "request",
    "result",
    "run_batch",
    "run_pass",
    "run_scheduled",
    "skipped_formats",
    "suspected",
    "track_view",
    "view",
    "window_end",
]
