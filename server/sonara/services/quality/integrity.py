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

What each level does (each includes the ones before it, except ``checksum``, which is about bytes):

* ``metadata``: Mutagen or FFprobe reads the headers; an empty file or headers nobody can read fail.
* ``container``: FFprobe finds an audio stream it can decode (without FFprobe installed, the check stays at
  ``metadata`` and says so); a header length that disagrees with the stream's is a warning.
* ``partial_decode``: the first and last :data:`SEGMENT_MS` of audio are decoded (the whole file when it's short).
  Audio missing at the end that the header promises fails as ``truncated``; one or two decoder errors are a warning,
  more fail as ``decode_errors``.
* ``full_decode``: every sample is decoded once at the native rate (frame errors count even when FFmpeg exits 0),
  the decoded length is compared with the header's sample count and a FLAC file's STREAMINFO MD5 with the decoded
  audio's.
* ``checksum``: the bytes against the recorded SHA-256 (Storage's ``verify_copy``; the first check records it).
* ``comprehensive``: the full decode, the analysis and the checksum, from one staged copy.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from sonara.core.pagination import encode_cursor
from sonara.core.timeutil import utcnow
from sonara.models.quality import INTEGRITY_LEVELS
from sonara.services.quality import decoding, jobs
from sonara.services.quality.base import QualityConflict
from sonara.services.quality.decoding import FFmpegMissing
from sonara.services.quality.types import IntegrityLevel, IntegrityOutcome

if TYPE_CHECKING:
    from sonara.models import AudioFile, AudioIntegrityCheck, QualityJob, User
    from sonara.services.quality.analysis import PassResult, ScanBatch
    from sonara.services.quality.probe import Headers

logger = logging.getLogger("sonara.quality.integrity")

SEGMENT_MS = 15_000  # partial_decode decodes this much at the start and at the end
MAX_WARNING_ERRORS = 2  # decoder errors up to this many are a warning (a glitch), more fail
REVERIFY_AFTER = timedelta(days=90)  # a scan verifies a file again after this
UNAVAILABLE_RETRY = timedelta(hours=6)  # and a file it couldn't read after this
SCAN_KEY = "quality:verify_scan"
DECODE_LEVELS = ("partial_decode", "full_decode", "comprehensive")
# how deep each level looks into the audio (checksum is about bytes: it doesn't satisfy a decode level)
LEVEL_RANK = {"metadata": 0, "container": 1, "checksum": 1, "partial_decode": 2, "full_decode": 3,
              "comprehensive": 4}  # fmt: skip
_RESULT_RANK = {"ok": 0, "skipped": 1, "warnings": 2, "unavailable": 3, "failed": 4}


def _out(level: str, result: str, failure: str | None = None, detail: str | None = None, *,
         messages: int | None = None, measured: int | None = None, header: int | None = None) -> IntegrityOutcome:  # fmt: skip
    return IntegrityOutcome(level=level, result=result, failure=failure,  # type: ignore[arg-type]
                            detail=(detail or None) and detail[:2000], decoder_messages=messages,
                            measured_duration_ms=measured, header_duration_ms=header)  # fmt: skip


def _seconds(ms: float | None) -> str:
    if ms is None:
        return "an unknown length"
    seconds = ms / 1000
    if seconds >= 60:
        return f"{int(seconds // 60)} min {int(seconds % 60)} s"
    return f"{seconds:.1f} s"


def at_least(level: str) -> tuple[str, ...]:
    """The levels that satisfy a check at ``level`` (deeper decode levels satisfy shallower ones)."""
    if level == "checksum":
        return ("checksum", "comprehensive")
    rank = LEVEL_RANK[level]
    return tuple(name for name in INTEGRITY_LEVELS if name != "checksum" and LEVEL_RANK[name] >= rank)


# --- the checks themselves (pure apart from FFmpeg/FFprobe) ------------------------------------------------------


def _metadata(h: Headers, extension: str | None) -> IntegrityOutcome:
    from sonara.services.quality.probe import UNSUPPORTED_AUDIO_EXTENSIONS

    header = h.duration_ms
    if not h.size_bytes:
        return _out("metadata", "failed", "empty", "The file is empty (0 bytes).")
    readable = h.mutagen_kind is not None or h.audio_streams > 0
    if not readable:
        if extension in UNSUPPORTED_AUDIO_EXTENSIONS:
            return _out("metadata", "skipped", "unsupported",
                        f"Sonara doesn't read {extension} files, so this one can't be verified.")  # fmt: skip
        reason = h.mutagen_error or h.ffprobe_error or "the format wasn't recognized"
        return _out("metadata", "failed", "unreadable_header",
                    f"Its headers can't be read ({reason}): the file is damaged or isn't the audio it claims to be.")  # fmt: skip
    if not header:
        return _out("metadata", "warnings", None, "The headers don't state how long the audio is.")
    return _out("metadata", "ok", None, f"The headers read correctly ({_seconds(header)}).", header=header)


def _container(h: Headers, extension: str | None) -> IntegrityOutcome:
    meta = _metadata(h, extension)
    if meta.result in ("failed", "skipped"):
        return meta
    if not h.ffprobe_ran:
        return replace(meta, detail=f"{meta.detail} FFprobe isn't installed on this server, so only the headers "
                                    "were checked, not the audio stream.")  # fmt: skip
    header = h.duration_ms
    if h.audio_streams == 0:
        if h.ffprobe_error:
            return _out("container", "failed", "unreadable_header",
                        f"FFprobe couldn't read the container ({h.ffprobe_error}).", header=header)  # fmt: skip
        return _out("container", "failed", "no_audio_stream", "The file has no audio stream.", header=header)
    if h.probe.unsupported:
        return _out("container", "skipped", "unsupported", h.probe.unsupported, header=header)
    a, b = h.mutagen_duration_ms, h.ffprobe_duration_ms
    if a and b and abs(a - b) > max(2000, 0.02 * max(a, b)):
        return _out("container", "warnings", "duration_mismatch",
                    f"The header says {_seconds(a)} but the stream holds about {_seconds(b)}: the file may be cut "
                    "short. A full decode tells for sure.", header=header)  # fmt: skip
    if h.probe.extension_mismatch:
        return _out("container", "warnings", None, _mismatch_note(h), header=header)
    return _out("container", "ok", None, f"An audio stream FFmpeg can decode ({h.probe.codec or 'audio'}, "
                                         f"{_seconds(header)}).", header=header)  # fmt: skip


def _mismatch_note(h: Headers) -> str:
    return (
        f"The file's extension doesn't match its contents (it's really {h.probe.extension_mismatch}); some "
        "players may refuse it. Sonara reports this and leaves the name as it is."
    )


def _with_headers(outcome: IntegrityOutcome, h: Headers) -> IntegrityOutcome:
    """A decode verdict that keeps what the headers found wrong beyond it (an extension that lies)."""
    if outcome.result == "ok" and h.probe.extension_mismatch:
        return replace(outcome, result="warnings", detail=f"{outcome.detail} {_mismatch_note(h)}")
    return outcome


def _errors(
    level: str, errors: int, messages: list[str], measured: int, header: int | None
) -> IntegrityOutcome:
    first = f" (first: {messages[0]})" if messages else ""
    if errors > MAX_WARNING_ERRORS:
        return _out(level, "failed", "decode_errors",
                    f"The decoder reported {errors} errors{first}: parts of the audio are damaged.",
                    messages=errors, measured=measured, header=header)  # fmt: skip
    return _out(level, "warnings", "decode_errors",
                f"The decoder reported {errors} error{'s' if errors != 1 else ''}{first}: probably a small glitch.",
                messages=errors, measured=measured, header=header)  # fmt: skip


def _evaluate_decode(level: str, h: Headers, *, frames: int, errors: int, messages: list[str], rate: int,
                     timed_out: bool, md5: str | None, expected_frames: int | None = None) -> IntegrityOutcome:  # fmt: skip
    """The verdict of a (full or whole-file) decode: missing audio against the header, decoder errors, the FLAC MD5."""
    header = h.duration_ms
    measured = int(frames * 1000 / rate) if rate else 0
    if timed_out:
        return _out(level, "skipped", None, "The decode took longer than its time limit; try again later.",
                    messages=errors, measured=measured, header=header)  # fmt: skip
    if frames == 0:
        if errors:
            return _out(level, "failed", "decode_errors",
                        f"No audio could be decoded ({messages[0] if messages else 'the decoder failed'}).",
                        messages=errors, measured=0, header=header)  # fmt: skip
        return _out(level, "failed", "empty", "The file holds no audio that can be decoded.", messages=0, measured=0,
                    header=header)  # fmt: skip
    expected = expected_frames or h.probe.header_samples
    if expected and rate:
        missing = expected - frames
        tolerance = max(2 * rate, 0.02 * expected)
        if missing > tolerance:
            if h.header_authoritative:
                return _out(level, "failed", "truncated",
                            f"Only {_seconds(measured)} of the {_seconds(expected * 1000 / rate)} the header promises "
                            "could be decoded: the file is cut short (an incomplete download or copy).",
                            messages=errors, measured=measured, header=header)  # fmt: skip
            return _out(level, "warnings", "duration_mismatch",
                        f"{_seconds(measured)} decoded, but the header estimates {_seconds(expected * 1000 / rate)}; "
                        "the estimate may simply be wrong.", messages=errors, measured=measured, header=header)  # fmt: skip
        if -missing > tolerance:
            return _out(level, "warnings", "duration_mismatch",
                        f"{_seconds(measured)} decoded, more than the {_seconds(expected * 1000 / rate)} the header "
                        "states.", messages=errors, measured=measured, header=header)  # fmt: skip
    if errors > MAX_WARNING_ERRORS:
        return _errors(level, errors, messages, measured, header)
    if h.probe.flac_md5 and md5 is not None and md5 != h.probe.flac_md5:
        return _out(level, "failed", "audio_md5_mismatch",
                    "The decoded audio doesn't match the MD5 the encoder stored in the file: its audio changed or is "
                    "damaged.", messages=errors, measured=measured, header=header)  # fmt: skip
    if errors:
        return _errors(level, errors, messages, measured, header)
    note = ""
    if h.probe.flac_md5:
        note = " Its audio matches the MD5 stored by the encoder." if md5 is not None else \
            " (Its stored MD5 can't be checked at this bit depth.)"  # fmt: skip
    return _out(level, "ok", None, f"{_seconds(measured)} decoded without errors.{note}", messages=0,
                measured=measured, header=header)  # fmt: skip


def _partial(path: Path, h: Headers, *, low_priority: bool) -> IntegrityOutcome:
    duration = h.duration_ms
    rate, channels = h.sample_rate_hz or 0, h.channels or 0
    if not duration or duration <= 2 * SEGMENT_MS + 5000:
        return _full(path, h, level="partial_decode", low_priority=low_priority)  # short: decode it all
    counted = {"head": 0, "tail": 0}

    def counter(part: str) -> Any:
        def feed(chunk: Any) -> bool:
            counted[part] += len(chunk)
            return True

        return feed

    head = decoding.decode(path, channels=channels, consumer=counter("head"), end_ms=SEGMENT_MS,
                           timeout_s=300, low_priority=low_priority)  # fmt: skip
    start = duration - SEGMENT_MS
    tail = decoding.decode(path, channels=channels, consumer=counter("tail"), start_ms=start, timeout_s=300,
                           low_priority=low_priority)  # fmt: skip
    errors = head.errors + tail.errors
    messages = head.messages + tail.messages
    if head.timed_out or tail.timed_out:
        return _out("partial_decode", "skipped", None, "The decode took longer than its time limit; try again later.",
                    header=duration)  # fmt: skip
    if counted["head"] == 0:
        return _evaluate_decode("partial_decode", h, frames=0, errors=errors, messages=messages, rate=rate,
                                timed_out=False, md5=None)  # fmt: skip
    missing_ms = SEGMENT_MS - (counted["tail"] * 1000 / rate if rate else 0)
    if missing_ms > 2000:
        end = start + (counted["tail"] * 1000 / rate if rate else 0)
        if h.header_authoritative:
            return _out("partial_decode", "failed", "truncated",
                        f"The audio stops at about {_seconds(end)} although the header promises {_seconds(duration)}: "
                        "the file is cut short (an incomplete download or copy).", messages=errors, measured=int(end),
                        header=duration)  # fmt: skip
        return _out("partial_decode", "warnings", "duration_mismatch",
                    f"The audio seems to stop at about {_seconds(end)}, before the {_seconds(duration)} the header "
                    "estimates.", messages=errors, measured=int(end), header=duration)  # fmt: skip
    if errors:
        return _errors("partial_decode", errors, messages, duration, duration)
    return _out("partial_decode", "ok", None,
                f"The first and last {SEGMENT_MS // 1000} s decoded without errors (the middle wasn't decoded: a full "
                "decode checks everything).", messages=0, header=duration)  # fmt: skip


def _full(
    path: Path, h: Headers, *, level: str = "full_decode", low_priority: bool = True
) -> IntegrityOutcome:
    from sonara.services.quality.analysis import run_pass

    result = run_pass(path, headers=h, analyze=False, low_priority=low_priority)
    return from_pass(result, level=level)


def from_pass(passed: PassResult, *, level: str = "full_decode") -> IntegrityOutcome:
    """The full-decode verdict of an analysis pass (a scan that analyses a file verifies it from the same decode)."""
    h = passed.headers
    container = _container(h, None)
    if container.result in ("failed", "skipped"):
        return replace(container, level=level)  # type: ignore[arg-type]
    if passed.decode is None:  # the headers said there's nothing FFmpeg can decode
        return _out(level, "failed", "unreadable_header", passed.unsupported, header=h.duration_ms)
    dec = passed.decode
    # the decode settles what the headers disagreed about (a container-level duration warning)
    outcome = _evaluate_decode(level, h, frames=dec.frames, errors=dec.errors, messages=dec.messages,
                               rate=dec.rate or h.sample_rate_hz or 0, timed_out=dec.timed_out, md5=passed.md5)  # fmt: skip
    return _with_headers(outcome, h)


def _sha256(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.digest()


def verify_path(path: Path, *, level: IntegrityLevel, header_duration_ms: int | None = None,
                flac_md5: str | None = None, extension: str | None = None, expected_sha256: bytes | None = None,
                headers: Headers | None = None, low_priority: bool = True) -> IntegrityOutcome:  # fmt: skip
    """Verify a local file at ``level`` (pure apart from FFmpeg/FFprobe). Frame errors in stderr count even when
    FFmpeg exits 0; truncation compares header samples with decoded ones; FLAC files with an MD5 are checked against
    it at ``full_decode``. A local ``OSError`` gives ``unavailable``.

    ``header_duration_ms``/``flac_md5``: what the catalogue knows, used when the file's own headers don't say;
    ``extension``: the name's extension (lower case, with the dot); ``expected_sha256``: the recorded checksum for
    ``checksum`` (without it that level is skipped); ``headers``: a probe of the same file already made. Without
    FFmpeg, decode levels stay at ``container`` and say so."""
    from sonara.services.quality import probe

    try:
        h = headers or probe.headers(path, extension=extension)
        if header_duration_ms and not h.duration_ms:
            h.duration_ms = header_duration_ms
        if flac_md5 and not h.probe.flac_md5:
            h.probe.flac_md5 = flac_md5
        if level == "metadata":
            return _metadata(h, extension)
        if level == "checksum":
            if expected_sha256 is None:
                return _out("checksum", "skipped", None, "No checksum is recorded for this file yet.")
            actual = _sha256(path)
            if actual != expected_sha256:
                return _out("checksum", "failed", "checksum_mismatch",
                            "The file's bytes don't match the checksum recorded for it.")  # fmt: skip
            return _out("checksum", "ok", None, "The file's bytes match the recorded checksum.")
        container = _container(h, extension)
        if level == "container" or container.result in ("failed", "skipped"):
            return container
        if not decoding.available():
            return replace(container, detail=f"{container.detail} FFmpeg isn't installed on this server, so the "
                                             "audio wasn't decoded.")  # fmt: skip
        if level == "partial_decode":
            return _with_headers(_partial(path, h, low_priority=low_priority), h)
        return _full(path, h, level=level, low_priority=low_priority)
    except OSError as exc:
        if not probe.is_unavailable(exc):
            raise
        return _out(level, "unavailable", None, "The file couldn't be read right now (its storage didn't answer): "
                                                "nothing is known to be wrong with it.")  # fmt: skip


def verify_staged(path: Path, *, level: IntegrityLevel = "full_decode",
                  claimed: dict[str, Any] | None = None) -> IntegrityOutcome:  # fmt: skip
    """QL's pipeline: verify a staged upgrade file before promotion (``full_decode`` by default,
    ``quality.verification.upgrade_candidate``). ``claimed`` are the candidate's claims (duration…) to compare. No
    row is written (the file isn't catalogued yet); QL records the outcome on the job and, after promotion, through
    :func:`record` with trigger "upgrade".

    A claimed duration that differs from the file's by more than max(3 s, 3%) adds a ``duration_mismatch`` warning
    (provider durations are estimates); the file's own header decides truncation."""
    claims = claimed or {}
    outcome = verify_path(path, level=level, extension=path.suffix.lower() or None)
    claimed_ms = claims.get("duration_ms")
    actual = outcome.measured_duration_ms or outcome.header_duration_ms
    if (outcome.result == "ok" and isinstance(claimed_ms, int | float) and claimed_ms > 0 and actual
            and abs(actual - claimed_ms) > max(3000, 0.03 * claimed_ms)):  # fmt: skip
        return replace(outcome, result="warnings", failure="duration_mismatch",
                       detail=f"The source said {_seconds(claimed_ms)}; the file holds {_seconds(actual)}.")  # fmt: skip
    return outcome


# --- catalogued files ---------------------------------------------------------------------------------------------


def _unavailable(level: str, exc: BaseException) -> IntegrityOutcome:
    from sonara.services.quality.analysis import unavailable_message

    return _out(level, "unavailable", None, unavailable_message(exc))


def _worst(a: IntegrityOutcome, b: IntegrityOutcome, level: str) -> IntegrityOutcome:
    worse = a if _RESULT_RANK[a.result] >= _RESULT_RANK[b.result] else b
    details = " ".join(d for d in (a.detail, b.detail) if d)
    return replace(worse, level=level, detail=details[:2000] or None,  # type: ignore[arg-type]
                   decoder_messages=a.decoder_messages if a.decoder_messages is not None else b.decoder_messages,
                   measured_duration_ms=a.measured_duration_ms or b.measured_duration_ms,
                   header_duration_ms=a.header_duration_ms or b.header_duration_ms)  # fmt: skip


def _checksum(db: Session, audio: AudioFile, *, local: Path | None,
              computed: bytes | None = None) -> tuple[IntegrityOutcome, uuid.UUID | None]:  # fmt: skip
    """The ``checksum`` level of a catalogued file: with no checksum recorded yet, the one of the bytes just read is
    kept (``content_hash``; the file's ``media_version`` is frozen, so this can't mix versions); otherwise Storage's
    ``verify_copy`` checks the primary copy and its ``storage_integrity_checks`` row is linked."""
    from sonara.services.storage import media
    from sonara.services.storage.jobs.integrity import verify_copy

    if audio.content_hash is None:
        if local is None and computed is None:
            return _out("checksum", "skipped", None, "No checksum is recorded for this file yet."), None
        audio.content_hash = computed if computed is not None else _sha256(local)  # type: ignore[arg-type]
        db.flush()
        return _out("checksum", "ok", None, "No checksum was recorded before; this one is kept for the next "
                                            "checks."), None  # fmt: skip
    found = [c for c in media.copies(db, audio, purpose="verify") if c.role == "primary"]
    if not found:
        return _out("checksum", "unavailable", None, "The file's storage location couldn't be found."), None
    check = verify_copy(db, audio, found[0])
    mapping = {"ok": ("ok", None), "mismatch": ("failed", "checksum_mismatch"), "missing": ("unavailable", None),
               "error": ("unavailable", None), "skipped": ("skipped", None)}  # fmt: skip
    result, failure = mapping.get(check.result, ("unavailable", None))
    detail = check.detail or {"ok": "The file's bytes match the recorded checksum.",
                              "mismatch": "The file's bytes don't match the checksum recorded for it."}.get(check.result)  # fmt: skip
    return _out("checksum", result, failure, detail), check.id


def _comprehensive(db: Session, audio: AudioFile, *, job: QualityJob | None
                   ) -> tuple[IntegrityOutcome, uuid.UUID | None]:  # fmt: skip
    from sonara.services.quality import analysis, base, probe
    from sonara.services.quality.facts import provider_of
    from sonara.services.storage import media

    settings = base.settings(db)
    extension = PurePosixPath(audio.relative_path).suffix.lower() or None
    computed: bytes | None = None
    with media.pass_for(db, audio, analysis.PASS_PURPOSES, allow_fetch=True) as path:
        h = probe.headers(path, extension=extension)
        passed = analysis.run_pass(path, headers=h, provenance=provider_of(audio.source_key),
                                   low_priority=settings.low_priority)  # fmt: skip
        if audio.content_hash is None:
            computed = _sha256(path)
    if passed.outcome is not None:
        analysis.record(db, audio, passed.outcome, job=job)
    decoded = from_pass(passed, level="comprehensive")
    checked, storage_check = _checksum(db, audio, local=None, computed=computed)
    return _worst(decoded, checked, "comprehensive"), storage_check


def verify(db: Session, audio: AudioFile, *, level: IntegrityLevel, trigger: str = "manual",
           job: QualityJob | None = None) -> IntegrityOutcome:  # fmt: skip
    """Verify a catalogued file (through ``media.pass_for(db, audio, ("integrity",))``) and :func:`record` it.

    A storage outage, a budget that says wait or a local ``OSError`` gives ``unavailable`` (the last status stays).
    Without FFmpeg, decode levels are recorded as ``skipped``. Retired files are refused (``QualityConflict``)."""
    from sonara.services.quality import base, probe
    from sonara.services.storage import media

    if audio.status == "retired":
        raise QualityConflict("A retired file keeps its last verification; it isn't verified again.",
                              details={"reason": "retired"})  # fmt: skip
    storage_check: uuid.UUID | None = None
    if level in DECODE_LEVELS and not decoding.available():
        outcome = _out(
            level, "skipped", None, "FFmpeg isn't installed on this server, so the audio can't be decoded."
        )
        return replace(outcome, check_id=record(db, audio, outcome, trigger=trigger, job=job).id)
    try:
        if level == "comprehensive":
            outcome, storage_check = _comprehensive(db, audio, job=job)
        elif level == "checksum":
            if audio.content_hash is None:
                with media.pass_for(db, audio, ("integrity",), allow_fetch=True) as path:
                    outcome, storage_check = _checksum(db, audio, local=path)
            else:
                outcome, storage_check = _checksum(db, audio, local=None)
        else:
            settings = base.settings(db)
            extension = PurePosixPath(audio.relative_path).suffix.lower() or None
            with media.pass_for(db, audio, ("integrity",), allow_fetch=True) as path:
                outcome = verify_path(path, level=level, extension=extension, header_duration_ms=None,
                                      low_priority=settings.low_priority)  # fmt: skip
    except FFmpegMissing:
        outcome = _out(
            level, "skipped", None, "FFmpeg isn't installed on this server, so the audio can't be decoded."
        )
    except Exception as exc:
        if not probe.is_unavailable(exc):
            raise
        outcome = _unavailable(level, exc)
    check = record(db, audio, outcome, trigger=trigger, job=job, storage_check_id=storage_check)
    return replace(outcome, check_id=check.id)


def record(db: Session, audio: AudioFile, outcome: IntegrityOutcome, *, trigger: str,
           job: QualityJob | None = None, storage_check_id: uuid.UUID | None = None,
           bulk: bool = False) -> AudioIntegrityCheck:  # fmt: skip
    """Store a check (``audio_integrity_checks``), update the file's ``integrity_*`` columns (``unavailable`` keeps
    the last status; a file never checked before shows "unavailable"), mark the track's status dirty, write history
    ``integrity_verified``/``integrity_failed`` and emit ``quality.integrity_failed`` for a failure. ``bulk`` (a
    scan) leaves history to the scan's summary; inside ``analysis.scan_batch`` (implied bulk) failures are collected
    for the scan's one event and notification too, otherwise they are announced per file. ``skipped`` changes
    nothing on the file."""
    from sonara.models import AudioIntegrityCheck
    from sonara.services.quality import analysis, events, history, status

    batch = analysis.current_batch(db)
    bulk = bulk or batch is not None
    now = utcnow()
    check = AudioIntegrityCheck(
        audio_file_id=audio.id, track_id=audio.track_id, level=outcome.level, result=outcome.result,
        failure=outcome.failure, trigger=trigger, detail=outcome.detail, decoder_messages=outcome.decoder_messages,
        measured_duration_ms=outcome.measured_duration_ms, header_duration_ms=outcome.header_duration_ms,
        content_version=audio.media_version, storage_check_id=storage_check_id,
        job_id=job.id if job is not None else None, checked_at=now,
    )  # fmt: skip
    db.add(check)
    if outcome.result in ("ok", "warnings", "failed"):
        audio.integrity_status, audio.integrity_level, audio.integrity_checked_at = (
            outcome.result,
            outcome.level,
            now,
        )
    elif outcome.result == "unavailable" and audio.integrity_status == "unknown":
        audio.integrity_status = "unavailable"
    db.flush()
    if outcome.result != "skipped" and audio.track_id is not None:
        status.mark_dirty(db, [audio.track_id])
    actor = job.created_by_id if job is not None else None
    if not bulk and outcome.result in ("ok", "warnings", "failed"):
        failed = outcome.result == "failed"
        history.record(db, "integrity_failed" if failed else "integrity_verified", track=audio.track_id,
                       audio_file_id=audio.id, actor=actor, outcome="failed" if failed else "ok",
                       verified=not failed,
                       details={"level": outcome.level, "result": outcome.result, "failure": outcome.failure,
                                "trigger": trigger, "detail": outcome.detail,
                                "quality_job_id": str(job.id) if job is not None else None})  # fmt: skip
    elif batch is not None and outcome.result in ("ok", "warnings", "failed"):
        if outcome.result == "failed":
            batch.damaged.append((audio.track_id, audio.id, outcome.failure))
        else:
            batch.verified.append(audio.track_id)
    if outcome.result == "failed" and batch is None:
        events.emit(db, "quality.integrity_failed", {
            "track_id": audio.track_id, "audio_file_id": audio.id, "level": outcome.level,
            "failure": outcome.failure, "trigger": trigger, "quality_job_id": job.id if job is not None else None,
        })  # fmt: skip
        _notify_failed(db, [(audio.track_id, audio.id, outcome.failure)])
    return check


def _notify_failed(db: Session, damaged: list[tuple[uuid.UUID | None, uuid.UUID, str | None]]) -> None:
    """The notification for the people who manage Quality (their severity threshold and digest apply): one file by
    its title, several (a scan) by their number."""
    from sonara.models import Track
    from sonara.services.quality import digest

    if len(damaged) == 1:
        track_id, audio_id, failure = damaged[0]
        track = db.get(Track, track_id) if track_id is not None else None
        title = track.title if track is not None else "A file"
        digest.notify_managers(
            db, "quality.integrity_failed", "Damaged audio file found",
            f"“{title}” failed its integrity check ({(failure or 'failed').replace('_', ' ')}). Nothing was changed "
            "or deleted; the track page has the details.",
            track_id=track_id, data={"audio_file_id": str(audio_id)}, group_key="quality:integrity_failed",
        )  # fmt: skip
        return
    digest.notify_managers(
        db, "quality.integrity_failed", f"{len(damaged)} damaged audio files found",
        f"A scan found {len(damaged)} files that failed their integrity check. Nothing was changed or deleted; Audio "
        "Health lists them.",
        data={"count": len(damaged)}, group_key="quality:integrity_failed",
    )  # fmt: skip


def scan_summary(db: Session, job: QualityJob, batch: ScanBatch, *, level: str | None,
                 trigger: str) -> None:  # fmt: skip
    """A scan's verification, said once: history ``integrity_verified``/``integrity_failed`` (one entry each, with
    ``count``), one ``quality.integrity_failed`` (``count``, ``track_ids``; ``failure`` only when every file failed
    the same way) and one notification."""
    from sonara.services.quality import events, history

    details = {"level": level, "trigger": trigger, "quality_job_id": str(job.id)}
    if batch.verified:
        history.record(db, "integrity_verified", actor=job.created_by_id, count=len(batch.verified), verified=True,
                       details={**details, "track_ids": [str(t) for t in batch.verified[:100] if t]})  # fmt: skip
    if not batch.damaged:
        return
    history.record(db, "integrity_failed", actor=job.created_by_id, count=len(batch.damaged), outcome="failed",
                   details={**details, "track_ids": [str(t) for t, _, _ in batch.damaged[:100] if t]})  # fmt: skip
    failures = {failure for _, _, failure in batch.damaged}
    events.emit(db, "quality.integrity_failed", {
        "level": level, "failure": failures.pop() if len(failures) == 1 else None, "trigger": trigger,
        "quality_job_id": job.id, "count": len(batch.damaged), "track_ids": [t for t, _, _ in batch.damaged if t],
    })  # fmt: skip
    _notify_failed(db, batch.damaged)


def gate_acquisition(
    path: Path, *, level: IntegrityLevel | None = None, db: Session | None = None
) -> IntegrityOutcome:
    """The acquisition integrity gate, called once at the acquisition site before ingest. ``level`` None: the
    ``quality.verification.acquisition`` setting (``container`` by default, so existing fixtures and speed are kept).
    The caller rejects the download only for ``failed``; ``unavailable`` retries like any other local error.

    ``db`` reads the setting (a short session of its own when not given). ``checksum`` and ``comprehensive`` make
    no sense for a file that isn't catalogued yet: they verify as ``full_decode``."""
    if level is None:
        level = _acquisition_level(db)
    if level in ("checksum", "comprehensive"):
        level = "full_decode"
    return verify_path(path, level=level, extension=path.suffix.lower() or None)


def _acquisition_level(db: Session | None) -> IntegrityLevel:
    from sonara.services.quality import base

    if db is not None:
        return base.settings(db).verification.acquisition
    from sonara.db.session import session_scope

    try:
        with session_scope() as own:
            return base.settings(own).verification.acquisition
    except Exception:  # settings unreadable: the default
        logger.warning("quality settings unreadable; the acquisition gate uses container", exc_info=True)
        return "container"


# --- requests and jobs ------------------------------------------------------------------------------------------


def request(db: Session, user: User | None, audio_file_ids: list[uuid.UUID], *, level: IntegrityLevel,
            track_id: uuid.UUID | None = None, track_ids: list[uuid.UUID] | None = None,
            origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue verification: files, every present file of ``track_id``, or (bulk, ``quality.manage``) ``track_ids`` /
    the whole library when all are empty (one ``verify_scan``); returns the job the route reports (202)."""
    from sonara.core.errors import Forbidden
    from sonara.services.quality.analysis import files_for

    if level in DECODE_LEVELS and not decoding.available():
        raise FFmpegMissing()
    if audio_file_ids or track_id is not None:
        files = files_for(db, audio_file_ids, track_id)
        if len(files) == 1:
            audio = files[0]
            job, _ = jobs.create(db, "verify", user=user, track_id=audio.track_id, audio_file_id=audio.id,
                                 params={"level": level}, job_key=f"quality:verify:{audio.id}:{level}",
                                 origin=origin)  # fmt: skip
            return job
        key = f"quality:verify:track:{track_id}:{level}" if track_id is not None else None
        job, _ = jobs.create(db, "verify_scan", user=user, track_id=track_id,
                             params={"level": level, "audio_file_ids": [str(a.id) for a in files], "manual": True},
                             job_key=key, origin=origin)  # fmt: skip
        return job
    if user is not None and not user.has_permission("quality.manage"):
        raise Forbidden("Only people who manage Sonara Quality can verify the whole library.")
    ids = _library_files(db, track_ids)
    if not ids:
        raise QualityConflict("There are no files to verify.", details={"reason": "no_present_files"})
    job, _ = jobs.create(db, "verify_scan", user=user,
                         params={"level": level, "audio_file_ids": [str(i) for i in ids], "manual": True,
                                 "track_ids": [str(t) for t in track_ids or []]},
                         job_key="quality:verify_scan:manual", origin=origin)  # fmt: skip
    return job


def _library_files(db: Session, track_ids: list[uuid.UUID] | None) -> list[uuid.UUID]:
    from sonara.models import AudioFile, Track

    primary = select(Track.id).where(Track.primary_audio_file_id == AudioFile.id).exists()
    query = select(AudioFile.id).where(AudioFile.status == "present", AudioFile.track_id.isnot(None))
    if track_ids:
        query = query.where(AudioFile.track_id.in_(track_ids))
    return list(db.scalars(query.order_by(primary.desc(), AudioFile.created_at, AudioFile.id)))


def due(db: Session, *, level: str, limit: int) -> list[uuid.UUID]:
    """Present files a scheduled scan should verify at ``level``: none of their checks at this level or deeper is
    recent (within :data:`REVERIFY_AFTER`) for their current ``media_version``, and none was unavailable in the
    last :data:`UNAVAILABLE_RETRY`. Primaries first."""
    from sonara.models import AudioFile, AudioIntegrityCheck, Track

    now = utcnow()
    done = exists().where(
        AudioIntegrityCheck.audio_file_id == AudioFile.id,
        AudioIntegrityCheck.level.in_(at_least(level)),
        AudioIntegrityCheck.content_version.is_not_distinct_from(AudioFile.media_version),
        AudioIntegrityCheck.checked_at > now - REVERIFY_AFTER,
        or_(AudioIntegrityCheck.result.in_(("ok", "warnings", "failed")),
            and_(AudioIntegrityCheck.result == "skipped", AudioIntegrityCheck.failure == "unsupported")),
    )  # fmt: skip
    waiting = exists().where(
        AudioIntegrityCheck.audio_file_id == AudioFile.id, AudioIntegrityCheck.result == "unavailable",
        AudioIntegrityCheck.checked_at > now - UNAVAILABLE_RETRY,
    )  # fmt: skip
    primary = select(Track.id).where(Track.primary_audio_file_id == AudioFile.id).exists()
    query = (
        select(AudioFile.id)
        .where(AudioFile.status == "present", AudioFile.track_id.isnot(None), ~done, ~waiting)
        .order_by(primary.desc(), AudioFile.created_at, AudioFile.id)
        .limit(max(0, limit))
    )
    return list(db.scalars(query))


@jobs.handler("verify")
def _verify_job(db: Session, job: QualityJob) -> dict[str, Any]:
    from sonara.models import AudioFile
    from sonara.services.quality.analysis import wait_or_give_up

    audio = db.get(AudioFile, job.audio_file_id) if job.audio_file_id else None
    if audio is None:
        return {"skipped": "gone"}
    level = str((job.params or {}).get("level") or "full_decode")
    trigger = str((job.params or {}).get("trigger") or "manual")
    outcome = verify(db, audio, level=level, trigger=trigger, job=job)  # type: ignore[arg-type]
    if outcome.result == "unavailable":
        wait_or_give_up(db, job, "storage", outcome.detail)
    return {"audio_file_id": str(audio.id), "level": outcome.level, "result": outcome.result,
            "failure": outcome.failure, "check_id": str(outcome.check_id) if outcome.check_id else None}  # fmt: skip


@jobs.handler("verify_scan")
def _verify_scan_job(db: Session, job: QualityJob) -> dict[str, Any]:
    from sonara.models import AudioFile
    from sonara.services.quality import analysis, base

    settings = base.settings(db)
    params = dict(job.params or {})
    level = str(params.get("level") or settings.verification.library_scan)
    trigger = "manual" if params.get("manual") else "scan"
    if level in DECODE_LEVELS and not decoding.available():
        raise FFmpegMissing()
    with analysis.scan_batch(db) as batch:
        if level in ("checksum", "comprehensive"):
            # these need the database while they run (Storage's checks, the analysis): one file at a time
            ids = analysis._ids(params)
            state = dict(job.result or {})
            index, counts = int(state.get("next", 0)), dict(state.get("counts") or {})
            deadline = analysis._deadline(params)
            stopped = None
            while index < len(ids):
                if deadline is not None and utcnow() >= deadline:
                    stopped = "time"
                    break
                audio = db.get(AudioFile, ids[index])
                index += 1
                if audio is None or audio.status != "present":
                    counts["skipped"] = counts.get("skipped", 0) + 1
                    continue
                outcome = verify(db, audio, level=level, trigger=trigger, job=job)  # type: ignore[arg-type]
                counts[outcome.result] = counts.get(outcome.result, 0) + 1
                jobs.set_progress(db, job, index / len(ids), next=index, total=len(ids), counts=counts)
                if not jobs.heartbeat(db, job):
                    stopped = "paused"
                    break
            summary: dict[str, Any] = {"next": index, "total": len(ids), "counts": counts, "stopped": stopped,
                                       "remaining": max(0, len(ids) - index)}  # fmt: skip
        else:

            def compute(path: Path, ctx: dict[str, Any]) -> IntegrityOutcome:
                return verify_path(path, level=level, extension=ctx["extension"],  # type: ignore[arg-type]
                                   low_priority=settings.low_priority)  # fmt: skip

            def finish(audio: AudioFile, value: Any) -> str:
                if isinstance(value, BaseException):
                    logger.warning(
                        "verification failed to run", extra={"audio_file_id": str(audio.id)}, exc_info=value
                    )
                    return "error"
                record(db, audio, value, trigger=trigger, job=job, bulk=True)
                return str(value.result)

            def unavailable(audio: AudioFile, exc: BaseException) -> str:
                record(db, audio, _unavailable(level, exc), trigger=trigger, job=job, bulk=True)
                return "unavailable"

            summary = analysis.run_batch(
                db, job, analysis._ids(params), compute=compute, finish=finish, unavailable=unavailable,
                purposes=("integrity",), deadline=analysis._deadline(params),
                concurrency=int(params.get("concurrency") or settings.max_concurrency),
                temp_bytes=int(params.get("max_temp_gb") or settings.max_temp_gb) * 1024**3,
            )  # fmt: skip
    # one history entry per outcome, one event and one notification for the damaged files (and, for comprehensive
    # scans, the analysis's summary and suspected transcodes)
    analysis.finish_scan(db, job, batch, level=level, trigger=trigger)
    return summary


# --- views --------------------------------------------------------------------------------------------------------


def check_out(check: AudioIntegrityCheck) -> dict[str, Any]:
    """One ``audio_integrity_checks`` row as the API shows it."""
    return {"id": check.id, "level": check.level, "result": check.result, "failure": check.failure,
            "trigger": check.trigger, "detail": check.detail, "decoder_messages": check.decoder_messages,
            "measured_duration_ms": check.measured_duration_ms, "header_duration_ms": check.header_duration_ms,
            "content_version": check.content_version, "storage_check_id": check.storage_check_id,
            "job_id": check.job_id, "checked_at": check.checked_at}  # fmt: skip


def summary(db: Session, audio: AudioFile) -> dict[str, Any]:
    """The file's integrity status and its latest check (the track page's technical part)."""
    from sonara.models import AudioIntegrityCheck

    latest = db.scalar(select(AudioIntegrityCheck).where(AudioIntegrityCheck.audio_file_id == audio.id)
                       .order_by(AudioIntegrityCheck.checked_at.desc()).limit(1))  # fmt: skip
    return {"status": audio.integrity_status, "level": audio.integrity_level, "checked_at": audio.integrity_checked_at,
            "latest": check_out(latest) if latest is not None else None}  # fmt: skip


def view(db: Session, user: User, audio: AudioFile, *, limit: int = 20) -> dict[str, Any]:
    """``GET /audio-files/{id}/integrity``: ``{"status", "level", "checked_at", "checks": [...]}`` (latest first)."""
    from sonara.models import AudioIntegrityCheck

    del user
    checks = db.scalars(select(AudioIntegrityCheck).where(AudioIntegrityCheck.audio_file_id == audio.id)
                        .order_by(AudioIntegrityCheck.checked_at.desc()).limit(max(1, min(limit, 100))))  # fmt: skip
    return {"audio_file_id": audio.id, "track_id": audio.track_id, "status": audio.integrity_status,
            "level": audio.integrity_level, "checked_at": audio.integrity_checked_at,
            "checks": [check_out(c) for c in checks]}  # fmt: skip


def failures(db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None,
             limit: int = 50) -> dict[str, Any]:  # fmt: skip
    """``GET /quality/integrity-failures`` (Corrupted Recordings): files whose last verification failed (never
    ``unavailable`` ones), ``{items, next_cursor}``; files of recordings the person can see (content restrictions
    apply)."""
    from sonara.models import AudioFile, AudioIntegrityCheck
    from sonara.services.quality.analysis import _file_out, seen_files

    del user
    query = seen_files(db, select(AudioFile)).where(AudioFile.integrity_status == "failed",
                                                    AudioFile.status != "retired",
                                                    AudioFile.integrity_checked_at.isnot(None))  # fmt: skip
    if before is not None:
        when, ident = before
        query = query.where(or_(AudioFile.integrity_checked_at < when,
                                and_(AudioFile.integrity_checked_at == when, AudioFile.id < ident)))  # fmt: skip
    rows = list(
        db.scalars(query.order_by(AudioFile.integrity_checked_at.desc(), AudioFile.id.desc()).limit(limit))
    )
    items = []
    for audio in rows:
        latest = db.scalar(select(AudioIntegrityCheck)
                           .where(AudioIntegrityCheck.audio_file_id == audio.id,
                                  AudioIntegrityCheck.result == "failed")
                           .order_by(AudioIntegrityCheck.checked_at.desc()).limit(1))  # fmt: skip
        items.append(_file_out(db, audio) | {"integrity_status": audio.integrity_status,
                                              "integrity_level": audio.integrity_level,
                                              "checked_at": audio.integrity_checked_at,
                                              "check": check_out(latest) if latest is not None else None})  # fmt: skip
    last = rows[-1] if len(rows) == limit else None
    cursor = None
    if last is not None and last.integrity_checked_at is not None:
        cursor = encode_cursor([last.integrity_checked_at.isoformat(), str(last.id)])
    return {"items": items, "next_cursor": cursor}


__all__ = [
    "DECODE_LEVELS",
    "LEVEL_RANK",
    "SCAN_KEY",
    "at_least",
    "check_out",
    "due",
    "failures",
    "from_pass",
    "gate_acquisition",
    "record",
    "request",
    "summary",
    "verify",
    "verify_path",
    "verify_staged",
    "view",
]
