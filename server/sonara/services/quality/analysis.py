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
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built
from sonara.services.quality.types import AnalysisOutcome, ProbeResult

if TYPE_CHECKING:
    from sonara.models import AudioAnalysisResult, AudioFile, QualityJob, User

# The analysis algorithm's version: results with another version are stale (re-analysed by the runner, shown with
# ``analysis_current`` false meanwhile). QA bumps it when the measures change.
ALGORITHM_VERSION = 1


def analyze_path(
    path: Path, *, probe: ProbeResult | None = None, budget_s: float | None = None
) -> AnalysisOutcome:
    """Analyse a local file (pure apart from FFmpeg): the §52.4 measures, the spectral summary, the claims of its
    headers, diagnostics (:func:`.diagnostics.diagnose`) and the authenticity verdict (:func:`.authenticity.assess`).
    ``status`` "failed" with ``error`` for an undecodable file; a local ``OSError`` propagates (the caller defers)."""
    not_built("Quality analysis")


def analyze(db: Session, audio: AudioFile, *, job: QualityJob | None = None) -> AudioAnalysisResult:
    """Analyse one catalogued file and :func:`record` it. A storage outage or local ``OSError`` gives status
    ``deferred`` (never failed, never corrupt). Retired files are refused (``QualityConflict``)."""
    not_built("Quality analysis")


def record(db: Session, audio: AudioFile, outcome: AnalysisOutcome, *,
           location_id: uuid.UUID | None = None) -> AudioAnalysisResult:  # fmt: skip
    """Upsert the file's ``audio_analysis_results`` row (``content_version`` = ``audio.media_version``), upgrade
    ``audio_files.lossless_basis`` to "decoded" when the pass decided losslessness, mark the track's status dirty
    (``status.mark_dirty``), write history ``analysis_completed``/``analysis_failed`` and emit
    ``quality.analysis_completed``/``quality.analysis_failed`` (and ``quality.suspected_transcode`` when the verdict
    is likely lossy origin)."""
    not_built("Quality analysis")


def result(db: Session, audio_file_id: uuid.UUID) -> AudioAnalysisResult | None:
    """The stored analysis of a file, current or not (implemented)."""
    from sonara.models import AudioAnalysisResult

    return db.get(AudioAnalysisResult, audio_file_id)


def due(db: Session, *, limit: int, include_non_primary: bool = True) -> list[uuid.UUID]:
    """Present files whose analysis is missing or stale (another algorithm version, or a ``content_version`` other
    than the file's ``media_version``), primaries first, retired never."""
    not_built("Quality analysis")


def request(db: Session, user: User | None, audio_file_ids: list[uuid.UUID], *, track_id: uuid.UUID | None = None,
            origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue an analysis of some files (empty with ``track_id``: every present file of the track; one ``analyze`` job
    per file, or one ``analyze_scan`` for many); returns the job the route reports (202)."""
    not_built("Quality analysis")


def view(db: Session, user: User, audio: AudioFile) -> dict[str, Any]:
    """``GET /audio-files/{id}/analysis``: the stored analysis (measured, spectral summary, claims, diagnostics,
    authenticity with confidence, signals and any override), ``algorithm_version``, ``current`` (algorithm and
    ``content_version`` match), ``analyzed_at``; ``{"status": "missing"}`` when never analysed."""
    not_built("Quality analysis")


def health(db: Session, user: User) -> dict[str, Any]:
    """``GET /quality/health`` (Audio Health): counts of files by integrity status and analysis state, recent
    failures, unavailable files kept apart from damaged ones."""
    not_built("Quality analysis")


def queue(db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None,
          limit: int = 50) -> dict[str, Any]:  # fmt: skip
    """``GET /quality/analysis/queue``: files awaiting analysis or verification and the active analysis jobs,
    ``{items, next_cursor, active_jobs}``."""
    not_built("Quality analysis")


def suspected(db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None,
              limit: int = 50) -> dict[str, Any]:  # fmt: skip
    """``GET /quality/suspected-transcodes``: files with a possible or likely lossy origin, ``{items,
    next_cursor}``."""
    not_built("Quality analysis")


def run_scheduled(db: Session) -> dict[str, Any]:
    """The ``quality.run`` schedule (off by default; enabled when ``analysis_scan_enabled`` or
    ``verification_scan_enabled``): inside the window, start budgeted ``analyze_scan``/``verify_scan`` jobs
    (``max_files_per_run``, ``max_minutes_per_run``, ``max_concurrency``, ``max_temp_gb``) ranking below playback.
    Returns a summary for the schedule run."""
    not_built("the Quality analysis runner")


__all__ = [
    "ALGORITHM_VERSION",
    "analyze",
    "analyze_path",
    "due",
    "health",
    "queue",
    "record",
    "request",
    "result",
    "run_scheduled",
    "suspected",
    "view",
]
