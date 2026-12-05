"""QA: audio integrity verification (§52.5) at the levels of ``INTEGRITY_LEVELS``: ``metadata``, ``container``,
``partial_decode``, ``full_decode``, ``checksum`` (reuses Storage's ``verify_copy`` and ``storage_integrity_checks``;
``storage_check_id`` links the row) and ``comprehensive`` (shares the analysis pass). Results go to
``audio_integrity_checks`` (one row per check, ``INTEGRITY_FAILURES`` classes) and the file's
``integrity_status``/``integrity_level``/``integrity_checked_at``.

A local ``OSError`` (a NAS hiccup) or a storage/provider outage is ``unavailable``: never ``failed``, never corrupt,
never a reason to replace anything (QM6). ``quality.integrity_failed`` stays distinct from ``storage.integrity_failed``
(byte checksums of copies).

Job kinds registered here: ``verify`` (one file, ``params.level``) and ``verify_scan`` (the scheduled library scan,
opt-in, ``partial_decode`` by default; ``params``: ``{"level", "track_ids"?}``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built
from sonara.services.quality.types import IntegrityLevel, IntegrityOutcome

if TYPE_CHECKING:
    from sonara.models import AudioFile, AudioIntegrityCheck, QualityJob, User


def verify_path(path: Path, *, level: IntegrityLevel, header_duration_ms: int | None = None,
                flac_md5: str | None = None) -> IntegrityOutcome:  # fmt: skip
    """Verify a local file at ``level`` (pure apart from FFmpeg/FFprobe). Frame errors in stderr count even when
    FFmpeg exits 0; truncation compares header samples with decoded ones; FLAC files with an MD5 are checked against
    it at ``full_decode``. A local ``OSError`` gives ``unavailable``."""
    not_built("Quality integrity verification")


def verify(db: Session, audio: AudioFile, *, level: IntegrityLevel, trigger: str = "manual",
           job: QualityJob | None = None) -> IntegrityOutcome:  # fmt: skip
    """Verify a catalogued file (through ``media.pass_for(db, audio, ("integrity",))``) and :func:`record` it."""
    not_built("Quality integrity verification")


def verify_staged(path: Path, *, level: IntegrityLevel = "full_decode",
                  claimed: dict[str, Any] | None = None) -> IntegrityOutcome:  # fmt: skip
    """QL's pipeline: verify a staged upgrade file before promotion (``full_decode`` by default,
    ``quality.verification.upgrade_candidate``). ``claimed`` are the candidate's claims (duration…) to compare. No
    row is written (the file isn't catalogued yet); QL records the outcome on the job and, after promotion, through
    :func:`record` with trigger "upgrade"."""
    not_built("Quality integrity verification")


def record(db: Session, audio: AudioFile, outcome: IntegrityOutcome, *, trigger: str,
           job: QualityJob | None = None, storage_check_id: uuid.UUID | None = None) -> AudioIntegrityCheck:  # fmt: skip
    """Store a check (``audio_integrity_checks``), update the file's ``integrity_*`` columns (``unavailable`` keeps
    the last status), mark the track's status dirty, write history ``integrity_verified``/``integrity_failed`` and
    emit ``quality.integrity_failed`` for a failure."""
    not_built("Quality integrity verification")


def gate_acquisition(path: Path, *, level: IntegrityLevel | None = None) -> IntegrityOutcome:
    """The acquisition integrity gate, called once at the acquisition site before ingest. ``level`` None: the
    ``quality.verification.acquisition`` setting (``container`` by default, so existing fixtures and speed are kept).
    The caller rejects the download only for ``failed``; ``unavailable`` retries like any other local error."""
    not_built("the acquisition integrity gate")


def request(db: Session, user: User | None, audio_file_ids: list[uuid.UUID], *, level: IntegrityLevel,
            track_id: uuid.UUID | None = None, track_ids: list[uuid.UUID] | None = None,
            origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue verification: files, every present file of ``track_id``, or (bulk, ``quality.manage``) ``track_ids`` /
    the whole library when all are empty (one ``verify_scan``); returns the job the route reports (202)."""
    not_built("Quality integrity verification")


def view(db: Session, user: User, audio: AudioFile, *, limit: int = 20) -> dict[str, Any]:
    """``GET /audio-files/{id}/integrity``: ``{"status", "level", "checked_at", "checks": [...]}`` (latest first)."""
    not_built("Quality integrity verification")


def failures(db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None,
             limit: int = 50) -> dict[str, Any]:  # fmt: skip
    """``GET /quality/integrity-failures`` (Corrupted Recordings): files whose last verification failed (never
    ``unavailable`` ones), ``{items, next_cursor}``."""
    not_built("Quality integrity verification")


__all__ = [
    "failures",
    "gate_acquisition",
    "record",
    "request",
    "verify",
    "verify_path",
    "verify_staged",
    "view",
]
