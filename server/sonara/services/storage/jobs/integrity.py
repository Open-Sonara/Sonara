"""Integrity checks of stored copies (contract §9): ``storage_integrity_checks``.

The method follows what the location can do and what's known about the copy:

* ``provider_checksum``: the provider reports a full-object SHA-256 and a SHA-256 was recorded for the copy;
* ``sha256``: the copy is read back and hashed (local copies, and remote ones without a provider checksum);
* ``size``: only the size can be compared (nothing recorded yet), or the copy can't be read now.

Results: ``ok``, ``mismatch``, ``missing`` (the object isn't there), ``error`` (it couldn't be checked now, e.g. the
provider is unavailable) or ``skipped`` (archived, or the file changed since Sonara read it). A failed copy gets
``verify_ok=false`` (readers then try it last), the event ``storage.integrity_failed`` and a notification for
administrators; a missing copy row becomes ``missing``. Nothing is ever deleted, and a primary file is never marked
missing here (scans do that).
"""

from __future__ import annotations

import logging
import random
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    StorageIntegrityCheck,
    StorageLocation,
    User,
)
from sonara.services import audit
from sonara.services.storage import config, media, objects, registry
from sonara.services.storage.base import ObjectNotFound, StorageError
from sonara.services.storage.jobs import common
from sonara.services.storage.jobs import selection as selections

logger = logging.getLogger("sonara.storage.integrity")

MAX_TARGETS = 100_000
FAILED = ("mismatch", "missing")


def _hex(value: bytes | None) -> str | None:
    return value.hex() if value else None


def verify_copy(db: Session, audio: AudioFile, copy: media.Copy, *, job_item_id: uuid.UUID | None = None
                ) -> StorageIntegrityCheck:  # fmt: skip
    """Check one copy of an audio file and record the result (see the module docstring)."""
    location = copy.location
    row = db.get(MediaAssetLocation, copy.copy_id) if copy.copy_id else None
    primary = row is None
    expected_size = row.size_bytes if row is not None and row.size_bytes is not None else audio.size_bytes
    expected = row.checksum_sha256 if row is not None else audio.content_hash
    check = StorageIntegrityCheck(asset_type="audio", asset_id=audio.id, location_id=location.id,
                                  object_key=copy.key, job_item_id=job_item_id, method="size", result="ok")  # fmt: skip
    found = False
    try:
        adapter = registry.adapter_for(db, location)
        info = adapter.head(copy.key)
        found = True
        if info.archived:
            check.result, check.detail = (
                "skipped",
                "It's in archive storage: restore it to check its contents.",
            )
        elif expected_size is not None and info.size != expected_size:
            check.result, check.expected, check.actual = (
                "mismatch",
                f"{expected_size} bytes",
                f"{info.size} bytes",
            )
            check.detail = "The size is different."
        elif expected is not None and info.checksum_sha256 is not None:
            check.method, check.expected, check.actual = (
                "provider_checksum",
                _hex(expected),
                _hex(info.checksum_sha256),
            )
            if info.checksum_sha256 != expected:
                check.result, check.detail = "mismatch", "The provider's SHA-256 is different."
        elif expected is not None or (row is not None and config.settings(db).verify_by_readback):
            digest, size = objects.readback_sha256(adapter, copy.key)
            check.method, check.expected, check.actual = "sha256", _hex(expected), _hex(digest)
            if expected is None and row is not None:
                row.checksum_sha256 = digest  # the first full read: kept for the next checks
                check.detail = "No checksum was recorded before; this one is kept for the next checks."
            elif digest != expected or size != expected_size:
                check.result, check.detail = "mismatch", "Reading it back gave a different SHA-256."
        else:
            check.detail = "No checksum is known for this file yet; its size matches."
        if check.result == "mismatch" and primary and _changed_since_indexed(audio, copy, info.etag):
            check.result = "skipped"
            check.detail = (
                "The file changed since Sonara last read it: scan its library, then check it again."
            )
    except ObjectNotFound:
        check.result, check.detail = "missing", "The object isn't there."
    except StorageError as exc:
        check.result, check.detail = "error", exc.message
    check.detail = (check.detail or "")[:2000] or None
    db.add(check)
    now = utcnow()
    if row is not None:
        if found:
            row.last_seen_at = now
        if check.result in ("ok", "mismatch", "missing"):
            row.verified_at, row.verify_ok = now, check.result == "ok"
        if check.result == "missing":
            row.state = "missing"
    db.flush()
    if check.result in FAILED:
        _report(db, audio, location, check)
    return check


def _changed_since_indexed(audio: AudioFile, copy: media.Copy, etag: str | None) -> bool:
    """A primary whose bytes changed legitimately since the last scan (tags rewritten…) isn't corrupt."""
    if copy.local_path is not None:
        try:
            stat = Path(copy.local_path).stat()
        except OSError:
            return False
        return int(stat.st_mtime) != int(audio.mtime.timestamp()) or stat.st_size != audio.size_bytes
    return bool(etag and audio.object_etag and etag != audio.object_etag)


def _report(db: Session, audio: AudioFile, location: StorageLocation, check: StorageIntegrityCheck) -> None:
    from sonara.services import hooks

    hooks.emit(db, "storage.integrity_failed", {
        "asset_type": "audio", "asset_id": str(audio.id), "track_id": str(audio.track_id) if audio.track_id else None,
        "location": {"id": str(location.id), "name": location.name}, "result": check.result,
        "detail": check.detail})  # fmt: skip
    what = "is missing" if check.result == "missing" else "doesn't match what was stored"
    common.notify_admins(db, "A stored file failed its integrity check",
                         f"A copy on “{location.name}” {what} ({check.object_key}). Nothing was deleted.",
                         data={"location_id": str(location.id), "audio_file_id": str(audio.id),
                               "check_id": str(check.id)}, group_key=f"storage-integrity:{location.id}")  # fmt: skip


# --- what to check ------------------------------------------------------------------------------------------------


Target = tuple[uuid.UUID, uuid.UUID | None]  # (audio file, copy row or None for the primary)


def targets(db: Session, *, selection: dict[str, Any] | None = None, location_id: uuid.UUID | None = None,
            sample: int | None = None) -> list[Target]:  # fmt: skip
    """Copies a check covers: a selection's files (primary and stored copies) or everything on a location; a random
    ``sample`` of them when given."""
    found: list[Target] = []
    live = ("present", "archived", "restoring")
    if location_id is not None:
        roots = select(LibraryRoot.id).where(LibraryRoot.storage_location_id == location_id)
        found += [(a, None) for a in db.scalars(select(AudioFile.id).where(AudioFile.library_root_id.in_(roots),
                                                                           AudioFile.status == "present")
                                                .limit(MAX_TARGETS))]  # fmt: skip
        found += [(a, r) for a, r in db.execute(select(MediaAssetLocation.asset_id, MediaAssetLocation.id).where(
            MediaAssetLocation.location_id == location_id, MediaAssetLocation.asset_type == "audio",
            MediaAssetLocation.state.in_(live)).limit(MAX_TARGETS))]  # fmt: skip
    elif selection is not None:
        ids = selections.resolve(db, selection, limit=MAX_TARGETS)
        found += [(a, None) for a in ids]
        for start in range(0, len(ids), 1000):
            found += [(a, r) for a, r in db.execute(select(MediaAssetLocation.asset_id, MediaAssetLocation.id).where(
                MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_(ids[start : start + 1000]),
                MediaAssetLocation.state.in_(live)))]  # fmt: skip
    if sample is not None and len(found) > sample:
        found = random.sample(found, sample)
    return found[:MAX_TARGETS]


def queue_verify(db: Session, *, selection: dict[str, Any] | None = None, location: StorageLocation | None = None,
                 sample: int | None = None, actor: User | None = None, ip: str | None = None) -> int:  # fmt: skip
    """``POST /storage/integrity/verify``: check a selection's copies or a location's in the background. Returns how
    many copies will be checked."""
    from sonara.worker import dispatch

    if (selection is None) == (location is None):
        raise ValidationFailed({"selection": ["choose a selection or a location"]})
    if sample is not None and not 1 <= sample <= MAX_TARGETS:
        raise ValidationFailed({"sample": [f"must be between 1 and {MAX_TARGETS}"]})
    normalized = selections.normalize(selection) if selection is not None else None
    count = len(
        targets(db, selection=normalized, location_id=location.id if location else None, sample=sample)
    )
    dispatch.enqueue_after_commit(db, "storage.integrity_verify", queue="default", selection=normalized,
                                  location_id=str(location.id) if location else None, sample=sample)  # fmt: skip
    audit.record(db, "storage.integrity.verify", actor=actor, target_type="storage_location",
                 target_id=location.id if location else None, ip_address=ip,
                 details={"location": location.name if location else None, "selection": normalized,
                          "sample": sample, "copies": count})  # fmt: skip
    return count


def run_targets(found: list[Target]) -> dict[str, int]:
    """Check each target in its own transaction; returns counts by result."""
    counts: dict[str, int] = {}
    for audio_id, copy_id in found:
        try:
            with session_scope() as db:
                result = _check_target(db, audio_id, copy_id)
        except Exception:
            logger.exception("integrity check failed unexpectedly", extra={"audio_file_id": str(audio_id)})
            result = "error"
        if result:
            counts[result] = counts.get(result, 0) + 1
    return counts


def _check_target(db: Session, audio_id: uuid.UUID, copy_id: uuid.UUID | None) -> str | None:
    audio = db.get(AudioFile, audio_id)
    if audio is None:
        return None
    for copy in media.copies(db, audio, purpose="verify"):
        if copy.copy_id == copy_id and (copy_id is not None or copy.role == "primary"):
            return verify_copy(db, audio, copy).result
    return None


def run_verify(*, selection: dict[str, Any] | None = None, location_id: str | None = None,
               sample: int | None = None) -> dict[str, int]:  # fmt: skip
    """``storage.integrity_verify``."""
    with session_scope() as db:
        found = targets(db, selection=selection, location_id=uuid.UUID(location_id) if location_id else None,
                        sample=sample)  # fmt: skip
    return run_targets(found)


def daily_sample() -> dict[str, int]:
    """``storage.integrity_sample`` (daily): ``storage.integrity_daily_sample`` copies, least recently checked
    first: stored copies, and primary files on remote locations. Local-only servers have nothing to sample."""
    with session_scope() as db:
        wanted = int(config.settings(db).integrity_daily_sample)
        if wanted <= 0:
            return {}
        # locations whose background work a cost or traffic limit restricts are left out until it's lifted
        restricted = select(StorageLocation.id).where(StorageLocation.background_restricted.is_(True))
        rows: list[Target] = [(a, r) for a, r in db.execute(select(MediaAssetLocation.asset_id, MediaAssetLocation.id).where(
            MediaAssetLocation.asset_type == "audio", MediaAssetLocation.state == "present",
            MediaAssetLocation.location_id.not_in(restricted))
            .order_by(MediaAssetLocation.verified_at.asc().nulls_first(), func.random()).limit(wanted))]  # fmt: skip
        remote_roots = select(LibraryRoot.id).where(
            LibraryRoot.path.startswith(media.REMOTE_ROOT_PREFIX),
            LibraryRoot.storage_location_id.not_in(restricted),
        )
        primaries: list[Target] = [(a, None) for a in db.scalars(select(AudioFile.id).where(
            AudioFile.library_root_id.in_(remote_roots), AudioFile.status == "present")
            .order_by(func.random()).limit(wanted))]  # fmt: skip
    if not rows and not primaries:
        return {}
    half = wanted // 2 if rows and primaries else wanted
    chosen: list[Target] = rows[: max(half, wanted - len(primaries))] if rows else []
    chosen += primaries[: wanted - len(chosen)]
    return run_targets(chosen)


# --- reading ------------------------------------------------------------------------------------------------------


def summary(db: Session) -> dict[str, Any]:
    since = utcnow() - timedelta(days=7)
    checked, failed, last = db.execute(select(
        func.count(), func.count().filter(StorageIntegrityCheck.result.in_(FAILED)),
        func.max(StorageIntegrityCheck.checked_at)).where(StorageIntegrityCheck.checked_at >= since)).one()  # fmt: skip
    if last is None:
        last = db.scalar(select(func.max(StorageIntegrityCheck.checked_at)))
    return {"checked_7d": int(checked or 0), "failed_7d": int(failed or 0), "last_checked_at": last}


def failures_since(db: Session, since: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(StorageIntegrityCheck).where(
        StorageIntegrityCheck.result.in_(FAILED), StorageIntegrityCheck.checked_at > since)) or 0)  # fmt: skip


__all__ = ["daily_sample", "queue_verify", "run_targets", "run_verify", "summary", "targets", "verify_copy"]
