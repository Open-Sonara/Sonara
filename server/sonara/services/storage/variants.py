"""Stored streaming variants (Phase 34, spec §50.21.2): reusable transcodes instead of transcoding on every request.

A variant is one audio file encoded with one profile (``storage_streaming.variant_profiles``: key, label, codec,
bitrate, sample rate, channels, the quality it serves and where it's stored). Rows are ``audio_variants``; the
bytes are a file under ``<data dir>/variants`` (``local_path``) when the profile has no location, else an object on
that general-purpose location recorded as a ``media_asset_locations`` row with ``asset_type = 'variant'``
(``asset_id`` = the variant's id), which replication can copy further.

* **Same recording.** A variant belongs to its audio file (and so to its track); it's never another file or track.
* **Current or outdated.** A variant is current while its encoding key (codec, bitrate, sample rate, channels, and a
  hash of the FFmpeg version and arguments) matches its profile's and its source checksum matches the file's
  (``audio_files.content_hash``, computed during generation when missing; size, modification time and ETag when no
  checksum is known). :func:`sweep` marks the others outdated and queues them again.
* **Never an upgrade.** Profiles are lossy codecs only, and a lossy file at or below a profile's bitrate gets no
  variant of it (its original is already that small).
* **Originals untouched.** Generation reads the original (a staged copy for remote files, within the background
  download budget) and writes only new variant objects; cleanup only ever deletes variant objects.

Generation is background work: :func:`request` marks rows ``pending`` (the durable queue) and wakes the
``storage.variants`` task, which also runs on a schedule while variants are on, at most ``variant_daily_limit``
a day. ``storage.variant_generated`` is emitted for every variant made.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, PathNotAllowed, ValidationFailed
from sonara.core.paths import safe_join
from sonara.models import AudioFile, AudioVariant, MediaAssetLocation, StorageLocation, Track
from sonara.models.storage import VARIANT_ORIGINS
from sonara.services import metrics
from sonara.services.settings import StreamingSettings, VariantProfile, get_group

logger = logging.getLogger("sonara.storage.variants")

ASSET_TYPE = "variant"
KEY_PREFIX = "sonara-variants"
BATCH = 20
TIMEOUT_S = 900
MAX_ATTEMPTS = 3
_TTL_S = 15.0
_lock = threading.Lock()
_cached: tuple[float, StreamingSettings] | None = None
_DAILY_KEY = "storage:variants:made:{day}"


# --- settings and profiles ------------------------------------------------------------------------------------------


def settings(db: Session) -> StreamingSettings:
    """The ``storage_streaming`` group, cached per process for a few seconds (the stream path reads it)."""
    global _cached
    with _lock:
        if _cached is not None and time.monotonic() - _cached[0] < _TTL_S:
            return _cached[1]
    value = get_group(db, "storage_streaming", StreamingSettings)
    with _lock:
        _cached = (time.monotonic(), value)
    return value


def invalidate() -> None:
    global _cached
    with _lock:
        _cached = None


def enabled(db: Session) -> bool:
    return settings(db).variants_enabled


def profiles(db: Session) -> list[VariantProfile]:
    """The configured, enabled profiles (whether or not variants are switched on)."""
    return [p for p in settings(db).variant_profiles if p.enabled]


def profile(db: Session, key: str) -> VariantProfile | None:
    return next((p for p in profiles(db) if p.key == key), None)


def profile_for_quality(db: Session, quality: str) -> VariantProfile | None:
    """The enabled profile serving a streaming quality while variants are on (None otherwise)."""
    current = settings(db)
    if not current.variants_enabled:
        return None
    return next((p for p in current.variant_profiles if p.enabled and p.quality == quality), None)


def plan_for(p: VariantProfile) -> Any:
    """The transcode plan of a profile (the same encoding an on-demand transcode for its quality uses)."""
    from sonara.services.library import transcode

    extension, media_type = transcode._CONTAINER[p.codec]
    return transcode.Plan(True, p.quality or "custom", p.codec, p.bitrate_kbps, False, f"variant {p.key}",
                          media_type, extension, sample_rate_hz=p.sample_rate_hz, channels=p.channels,
                          profile_key=p.key)  # fmt: skip


def encoding_key(p: VariantProfile) -> str:
    from sonara.services.library import transcode

    return transcode.encoding_key(plan_for(p))


def variants_dir() -> Path:
    """Where variants without a storage location live (``<data dir>/variants``); only variant files are ever here."""
    return get_settings().data_dir / "variants"


# --- current or outdated ---------------------------------------------------------------------------------------------


def _same_source(variant: AudioVariant, audio: AudioFile) -> bool:
    if audio.content_hash and variant.source_sha256:
        return audio.content_hash == variant.source_sha256
    if variant.source_size != audio.size_bytes or (variant.source_etag or None) != (
        audio.object_etag or None
    ):
        return False
    if audio.object_etag:
        return True
    return variant.source_mtime is not None and int(variant.source_mtime.timestamp()) == int(
        audio.mtime.timestamp()
    )


def is_current(variant: AudioVariant, audio: AudioFile, p: VariantProfile | None) -> bool:
    return (
        variant.state == "present"
        and p is not None
        and variant.encoding_key == encoding_key(p)
        and _same_source(variant, audio)
    )


def best_for(db: Session, audio_file_id: uuid.UUID, profile_key: str) -> AudioVariant | None:
    """The file's variant of a profile when it's present and current (contract), else None."""
    variant = db.scalar(select(AudioVariant).where(AudioVariant.audio_file_id == audio_file_id,
                                                   AudioVariant.profile_key == profile_key))  # fmt: skip
    if variant is None:
        return None
    audio = db.get(AudioFile, audio_file_id)
    return variant if audio is not None and is_current(variant, audio, profile(db, profile_key)) else None


def has_current(db: Session, track_id: uuid.UUID) -> bool:
    """Whether the track's file has a current variant of any enabled profile (Flow's condition)."""
    track = db.get(Track, track_id)
    if track is None or track.primary_audio_file_id is None:
        return False
    audio = db.get(AudioFile, track.primary_audio_file_id)
    if audio is None:
        return False
    by_key = {p.key: p for p in profiles(db)}
    rows = db.scalars(select(AudioVariant).where(AudioVariant.audio_file_id == audio.id,
                                                 AudioVariant.state == "present"))  # fmt: skip
    return any(is_current(v, audio, by_key.get(v.profile_key)) for v in rows)


def worth_making(audio: AudioFile, p: VariantProfile) -> bool:
    """A variant only where it saves something: never for a lossy file already at or below the profile's bitrate."""
    if audio.lossless or not audio.bitrate_kbps:
        return True
    return audio.bitrate_kbps > p.bitrate_kbps * 1.1


# --- requests -----------------------------------------------------------------------------------------------------


def _wake(db: Session) -> None:
    from sonara.worker import dispatch

    dispatch.enqueue_after_commit(db, "storage.variants", queue="default")


def request(db: Session, audio_file_ids: list[uuid.UUID], profile_key: str, *, origin: str) -> int:
    """Queue generation of ``profile_key`` variants for these files; returns how many were queued (contract). Files
    whose variant is current, that are missing, or for which the variant wouldn't be smaller are skipped. Refused
    (409) while variants are off; 404 for an unknown or disabled profile."""
    if not enabled(db):
        raise Conflict("Stored streaming variants are switched off (Settings → Storage → Streaming).")
    p = profile(db, profile_key)
    if p is None:
        raise NotFound(f"There's no enabled variant profile “{profile_key}”.")
    origin = origin if origin in VARIANT_ORIGINS else "request"
    now = datetime.now(UTC)
    queued = 0
    ids = list(dict.fromkeys(audio_file_ids))
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        files = {a.id: a for a in db.scalars(select(AudioFile).where(AudioFile.id.in_(chunk)))}
        existing = {v.audio_file_id: v for v in db.scalars(select(AudioVariant).where(
            AudioVariant.audio_file_id.in_(chunk), AudioVariant.profile_key == p.key))}  # fmt: skip
        for file_id in chunk:
            audio = files.get(file_id)
            if audio is None or audio.status != "present" or not worth_making(audio, p):
                continue
            row = existing.get(file_id)
            if row is not None and (row.state in ("pending", "generating") or is_current(row, audio, p)):
                continue
            if row is None:
                row = AudioVariant(audio_file_id=file_id, profile_key=p.key, codec=p.codec,
                                   bitrate_kbps=p.bitrate_kbps, sample_rate_hz=p.sample_rate_hz, channels=p.channels,
                                   encoding_key=encoding_key(p))  # fmt: skip
                db.add(row)
            row.state, row.origin, row.requested_at, row.attempts, row.error = "pending", origin, now, 0, None
            queued += 1
    if queued:
        db.flush()
        _wake(db)
    return queued


def request_all(db: Session, profile_key: str, *, origin: str = "bulk") -> int:
    """Queue a profile's variants for every present file of the library (an administrator's bulk run)."""
    ids = list(db.scalars(select(AudioFile.id).where(AudioFile.status == "present")))
    return request(db, ids, profile_key, origin=origin)


def after_import(db: Session, audio: AudioFile) -> None:
    """A file entered the library: queue its variants when ``variants_on_import`` is on. Never raises."""
    current = settings(db)
    if not current.variants_enabled or not current.variants_on_import:
        return
    try:
        for p in profiles(db):
            request(db, [audio.id], p.key, origin="import")
    except Exception:
        logger.warning("variants not queued for an imported file", extra={"audio_file_id": str(audio.id)},
                       exc_info=True)  # fmt: skip


def after_transcode(db: Session, audio: AudioFile, profile_key: str) -> None:
    """A stream was transcoded on demand for a profile's quality: queue that variant when ``variants_on_request``
    is on (one cheap lookup otherwise). Never raises."""
    current = settings(db)
    if not current.variants_enabled or not current.variants_on_request:
        return
    try:
        with db.begin_nested():
            request(db, [audio.id], profile_key, origin="playback")
    except Exception:
        logger.info("variant not queued", extra={"audio_file_id": str(audio.id)}, exc_info=True)


# --- serving ------------------------------------------------------------------------------------------------------


def local_file(variant: AudioVariant) -> Path | None:
    if not variant.local_path:
        return None
    try:
        path = safe_join(variants_dir(), variant.local_path)
    except PathNotAllowed:
        return None
    return path if path.is_file() else None


def remote_copies(db: Session, variant: AudioVariant) -> list[tuple[MediaAssetLocation, StorageLocation]]:
    """The variant's present copies on enabled locations (healthy ones first is the caller's business)."""
    out = []
    for row in db.scalars(select(MediaAssetLocation).where(
            MediaAssetLocation.asset_type == ASSET_TYPE, MediaAssetLocation.asset_id == variant.id,
            MediaAssetLocation.state == "present", MediaAssetLocation.verify_ok.is_not(False))):  # fmt: skip
        location = db.get(StorageLocation, row.location_id)
        if location is not None and location.enabled:
            out.append((row, location))
    return out


# --- generation ---------------------------------------------------------------------------------------------------


def _made_today() -> int:
    from sonara.core.redis import get_redis

    with contextlib.suppress(Exception):
        return int(get_redis().get(_DAILY_KEY.format(day=date.today().isoformat())) or 0)
    return 0


def _count_made() -> None:
    from sonara.core.redis import get_redis

    with contextlib.suppress(Exception):
        key = _DAILY_KEY.format(day=date.today().isoformat())
        pipe = get_redis().pipeline()
        pipe.incr(key)
        pipe.expire(key, 3 * 86400)
        pipe.execute()


def _claim(db: Session, limit: int) -> list[uuid.UUID]:
    ids = list(db.scalars(select(AudioVariant.id).where(AudioVariant.state == "pending")
                          .order_by(AudioVariant.requested_at.asc().nulls_last()).limit(limit)
                          .with_for_update(skip_locked=True)))  # fmt: skip
    if ids:
        db.execute(update(AudioVariant).where(AudioVariant.id.in_(ids)).values(state="generating"))
    return ids


def run(limit: int = BATCH) -> dict[str, int]:
    """The ``storage.variants`` task: generate pending variants (at most ``limit`` now, within the daily limit), and
    reset generations a crashed worker left behind."""
    from sonara.db.session import session_scope

    out = {"made": 0, "failed": 0, "skipped": 0}
    with session_scope() as db:
        current = settings(db)
        if not current.variants_enabled:
            return out
        stale = datetime.now(UTC).timestamp() - TIMEOUT_S * 2
        db.execute(update(AudioVariant).where(AudioVariant.state == "generating",
                                              AudioVariant.updated_at < datetime.fromtimestamp(stale, UTC))
                   .values(state="pending"))  # fmt: skip
        room = max(0, current.variant_daily_limit - _made_today())
        ids = _claim(db, min(limit, room))
    for variant_id in ids:
        outcome = generate(variant_id)
        out[outcome if outcome in out else "skipped"] += 1
    return out


@contextmanager
def _source(db: Session, audio: AudioFile) -> Iterator[Path]:
    """The original's bytes as a local path: the file itself, or a cached or staged copy of a remote one (a background
    download: the daily budget and cost restrictions apply)."""
    from sonara.services.storage import media

    root = audio.library_root
    if not media.is_remote_root(root):
        with contextlib.suppress(PathNotAllowed):
            path = safe_join(Path(root.path), audio.relative_path)
            if path.is_file():
                yield path
                return
    with media.local_file(db, audio, purpose="variant") as path:
        yield path


def _encode(source: Path, target: Path, plan: Any) -> None:
    from sonara.core.errors import ServiceUnavailable
    from sonara.services.library import transcode

    binary = transcode.ffmpeg_binary()
    if binary is None:
        raise ServiceUnavailable("Stored variants need FFmpeg, which isn't installed on the server.")
    flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
    started = time.perf_counter()
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            transcode.command(binary, source, target, plan), capture_output=True, timeout=TIMEOUT_S, check=False,
            creationflags=flags,
        )  # fmt: skip
    except subprocess.TimeoutExpired as exc:
        metrics.count("transcode", plan.codec, "timeout", "variant")
        raise ServiceUnavailable("Encoding the variant took too long.") from exc
    if done.returncode != 0 or not target.exists() or target.stat().st_size == 0:
        metrics.count("transcode", plan.codec, "failed", "variant")
        message = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ServiceUnavailable(
            f"FFmpeg couldn't encode the variant ({message[-1] if message else done.returncode})."
        )
    metrics.count("transcode", plan.codec, "made", "variant", ms=(time.perf_counter() - started) * 1000)


def _target_location(db: Session, p: VariantProfile) -> StorageLocation | None:
    if p.location_id is None:
        return None
    location = db.get(StorageLocation, p.location_id)
    if location is None:
        raise ValidationFailed({"location_id": ["The profile's storage location doesn't exist any more."]})
    if location.purpose != "general":
        raise ValidationFailed(
            {"location_id": ["Variants go to a general-purpose location, not a library's."]}
        )
    from sonara.services.storage import routing

    why = routing.unusable_reason(db, location, "audio")
    if why == "it doesn't take this kind of content":
        why = None  # a location limited to other media types still takes variants the profile sends it
    if why is not None:
        raise ValidationFailed({"location_id": [f"Variants can't be stored on “{location.name}”: {why}."]})
    return location


def _object_key(audio: AudioFile, p: VariantProfile, encoding: str, extension: str) -> str:
    return f"{KEY_PREFIX}/{p.key}/{audio.id.hex[:2]}/{audio.id.hex}-{encoding.rsplit('-', 1)[-1]}.{extension}"


def _fail(variant_id: uuid.UUID, message: str) -> str:
    from sonara.db.session import session_scope

    with session_scope() as db:
        variant = db.get(AudioVariant, variant_id)
        if variant is not None:
            variant.attempts = int(variant.attempts or 0) + 1
            variant.error = message[:1000]
            variant.state = (
                "pending" if variant.attempts < MAX_ATTEMPTS and "FFmpeg" not in message else "failed"
            )
            if variant.state == "pending":
                variant.requested_at = datetime.now(UTC)
    logger.info("variant not generated", extra={"variant_id": str(variant_id), "reason": message})
    return "failed"


def generate(variant_id: uuid.UUID) -> str:
    """Encode one variant and store it (``made``, ``failed`` or ``skipped``). Retried up to three times."""
    from sonara.core.errors import SonaraError
    from sonara.db.session import session_scope
    from sonara.services.storage import objects
    from sonara.services.storage.base import StorageError

    workdir = get_settings().resolved_cache_dir / "staging" / f"variant-{uuid.uuid4().hex}"
    try:
        with session_scope() as db:
            variant = db.get(AudioVariant, variant_id)
            audio = db.get(AudioFile, variant.audio_file_id) if variant is not None else None
            p = profile(db, variant.profile_key) if variant is not None else None
            if variant is None or audio is None:
                return "skipped"
            if audio.status == "retired":  # Phase 36: never a variant of a file Sonara Quality replaced
                variant.state, variant.error = "failed", "The file was replaced by a better one."
                return "skipped"
            if p is None or not worth_making(audio, p):
                variant.state = "failed"
                variant.error = (
                    "The profile was removed or switched off." if p is None else "The file is smaller."
                )
                return "skipped"
            plan = plan_for(p)
            encoding = encoding_key(p)
            location = _target_location(db, p)
            workdir.mkdir(parents=True, exist_ok=True)
            output = workdir / f"variant.{plan.extension}"
            with _source(db, audio) as source:
                if audio.content_hash is None:  # the checksum outdated detection relies on
                    audio.content_hash = objects.sha256_file(source)
                db.commit()  # no transaction stays open while FFmpeg runs
                _encode(source, output, plan)
            digest = objects.sha256_file(output)
            size = output.stat().st_size
            old_local = variant.local_path
            if location is None:
                relative = f"{p.key}/{audio.id.hex[:2]}/{audio.id.hex}-{encoding.rsplit('-', 1)[-1]}.{plan.extension}"
                final = safe_join(variants_dir(), relative)
                final.parent.mkdir(parents=True, exist_ok=True)
                os.replace(output, final)
                variant.local_path = relative
            else:
                from sonara.services.storage.jobs.common import copy_row, upsert_copy

                key = _object_key(audio, p, encoding, str(plan.extension))
                before = copy_row(db, ASSET_TYPE, variant.id, location.id)
                old_key = before.object_key if before is not None and before.state != "deleted" else None
                result = objects.put_file(
                    db, location, key, output, content_type=plan.media_type, sha256=digest
                )
                if old_key and old_key != key:  # the previous encoding's object (only ever a variant object)
                    with contextlib.suppress(StorageError):
                        objects.delete(db, location, old_key, actor=None, reason="variant cleanup",
                                       size=before.size_bytes if before else None)  # fmt: skip
                upsert_copy(db, ASSET_TYPE, variant.id, location.id, object_key=key, etag=result.info.etag,
                            object_version=result.info.version, checksum_sha256=digest, size_bytes=size,
                            role="secondary", state="present", verified_at=datetime.now(UTC), verify_ok=True,
                            last_seen_at=datetime.now(UTC))  # fmt: skip
                variant.local_path = None
            if old_local and old_local != variant.local_path:
                _remove_local(old_local)
            _retire_other_copies(db, variant, keep_location=location.id if location else None)
            variant.codec, variant.bitrate_kbps = p.codec, p.bitrate_kbps
            variant.sample_rate_hz, variant.channels = p.sample_rate_hz, p.channels
            variant.encoding_key = encoding
            variant.source_sha256, variant.source_size = audio.content_hash, audio.size_bytes
            variant.source_mtime, variant.source_etag = audio.mtime, audio.object_etag
            variant.size_bytes, variant.sha256 = size, digest
            variant.state, variant.error, variant.generated_at = "present", None, datetime.now(UTC)
            _emit(db, variant, audio, location)
        _count_made()
        return "made"
    except (SonaraError, StorageError, OSError) as exc:
        return _fail(variant_id, getattr(exc, "message", None) or str(exc) or type(exc).__name__)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _emit(db: Session, variant: AudioVariant, audio: AudioFile, location: StorageLocation | None) -> None:
    from sonara.services import hooks

    hooks.emit(db, "storage.variant_generated", {
        "track_id": str(audio.track_id) if audio.track_id else None, "audio_file_id": str(audio.id),
        "profile": variant.profile_key, "location_id": str(location.id) if location else None,
    })  # fmt: skip


# --- cleanup (variant objects only) -----------------------------------------------------------------------------


def _remove_local(relative: str) -> None:
    with contextlib.suppress(PathNotAllowed, OSError):
        safe_join(variants_dir(), relative).unlink(missing_ok=True)


def _delete_copy(db: Session, row: MediaAssetLocation) -> bool:
    """Delete one variant copy's object (never anything but a ``variant`` row's object) and retire its row."""
    from sonara.services.storage import objects
    from sonara.services.storage.base import ObjectNotFound, StorageError

    if row.asset_type != ASSET_TYPE:
        return False
    location = db.get(StorageLocation, row.location_id)
    if location is None:
        row.state = "deleted"
        return True
    try:
        objects.delete(
            db, location, row.object_key, actor=None, reason="variant cleanup", size=row.size_bytes
        )
    except ObjectNotFound:
        pass
    except StorageError as exc:
        logger.info("variant object not deleted", extra={"location_id": str(location.id), "error": exc.code})
        return False
    row.state = "deleted"
    return True


def _retire_other_copies(db: Session, variant: AudioVariant, *, keep_location: uuid.UUID | None) -> None:
    """After a regeneration: copies of the old encoding elsewhere are deleted (replication copies it again)."""
    for row in db.scalars(select(MediaAssetLocation).where(
            MediaAssetLocation.asset_type == ASSET_TYPE, MediaAssetLocation.asset_id == variant.id,
            MediaAssetLocation.state != "deleted")):  # fmt: skip
        if row.location_id != keep_location:
            _delete_copy(db, row)


def delete_variant(db: Session, variant: AudioVariant) -> None:
    """Delete a variant: its local file, its copies' objects and its row."""
    if variant.local_path:
        _remove_local(variant.local_path)
    for row in db.scalars(select(MediaAssetLocation).where(
            MediaAssetLocation.asset_type == ASSET_TYPE, MediaAssetLocation.asset_id == variant.id,
            MediaAssetLocation.state != "deleted")):  # fmt: skip
        _delete_copy(db, row)
    db.delete(variant)


def sweep(db: Session, *, limit: int = 2000) -> dict[str, int]:
    """Outdated detection and cleanup: present variants that no longer match their file or profile become outdated
    and are queued again (while their profile is enabled, variants are on and the file wasn't retired, Phase 36);
    variants of profiles that were removed from the settings are deleted; copies whose variant is gone, and files in
    the variant folder no row uses, are deleted. Only variant objects are ever deleted."""
    out = {"outdated": 0, "requeued": 0, "deleted": 0, "orphans": 0}
    current = settings(db)
    configured = {p.key: p for p in current.variant_profiles}
    by_key = {p.key: p for p in current.variant_profiles if p.enabled}
    rows = list(db.scalars(select(AudioVariant).where(AudioVariant.state.in_(("present", "outdated", "failed")))
                           .order_by(AudioVariant.updated_at).limit(limit)))  # fmt: skip
    files = {
        a.id: a
        for a in db.scalars(select(AudioFile).where(AudioFile.id.in_({r.audio_file_id for r in rows})))
    }
    now = datetime.now(UTC)
    for variant in rows:
        audio = files.get(variant.audio_file_id)
        if audio is None:
            continue
        if variant.profile_key not in configured:
            delete_variant(db, variant)
            out["deleted"] += 1
            continue
        p = by_key.get(variant.profile_key)
        if variant.state == "present" and not is_current(variant, audio, p):
            variant.state = "outdated"
            out["outdated"] += 1
        if (
            variant.state == "outdated"
            and p is not None
            and current.variants_enabled
            and audio.status != "retired"  # Phase 36: a replaced file's variants are never made again
            and worth_making(audio, p)
        ):
            variant.state, variant.origin, variant.requested_at, variant.attempts = (
                "pending",
                "request",
                now,
                0,
            )
            out["requeued"] += 1
    known = select(AudioVariant.id)
    for row in db.scalars(select(MediaAssetLocation).where(
            MediaAssetLocation.asset_type == ASSET_TYPE, MediaAssetLocation.state != "deleted",
            MediaAssetLocation.asset_id.not_in(known)).limit(limit)):  # fmt: skip
        if _delete_copy(db, row):
            out["orphans"] += 1
    out["orphans"] += _sweep_folder(db)
    db.flush()
    if out["requeued"]:
        _wake(db)
    return out


def _sweep_folder(db: Session) -> int:
    root = variants_dir()
    if not root.is_dir():
        return 0
    used = {str(p).replace("\\", "/") for p in db.scalars(select(AudioVariant.local_path).where(
        AudioVariant.local_path.is_not(None)))}  # fmt: skip
    removed = 0
    cutoff = time.time() - 3600  # never a file a generation is finishing right now
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if relative not in used and path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def maintain() -> dict[str, int]:
    """The scheduled ``storage.variants`` run: the sweep, then a batch of generations."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        swept = sweep(db) if enabled(db) or db.scalar(select(func.count()).select_from(AudioVariant)) else {}
    return {**swept, **run()}


# --- overview (administration) ---------------------------------------------------------------------------------


def overview(db: Session) -> dict[str, Any]:
    """Per profile: how many variants are in each state and their stored size; plus the day's generation count."""
    counts: dict[str, dict[str, int]] = {}
    sizes: dict[str, int] = {}
    for key, state, n, size in db.execute(
        select(AudioVariant.profile_key, AudioVariant.state, func.count(), func.coalesce(func.sum(
            AudioVariant.size_bytes), 0)).group_by(AudioVariant.profile_key, AudioVariant.state)):  # fmt: skip
        counts.setdefault(key, {})[state] = int(n or 0)
        if state == "present":
            sizes[key] = int(size or 0)
    current = settings(db)
    out = []
    for p in current.variant_profiles:
        out.append({"key": p.key, "label": p.label, "enabled": p.enabled, "quality": p.quality,
                    "encoding_key": encoding_key(p), "counts": counts.pop(p.key, {}),
                    "stored_bytes": sizes.get(p.key, 0)})  # fmt: skip
    for (
        key,
        by_state,
    ) in counts.items():  # variants of profiles no longer configured (removed by the next sweep)
        out.append({"key": key, "label": key, "enabled": False, "quality": None, "encoding_key": None,
                    "counts": by_state, "stored_bytes": sizes.get(key, 0)})  # fmt: skip
    return {
        "enabled": current.variants_enabled,
        "made_today": _made_today(),
        "daily_limit": current.variant_daily_limit,
        "profiles": out,
    }


def audio_ids_for_tracks(db: Session, track_ids: Collection[uuid.UUID]) -> list[uuid.UUID]:
    return [
        i for i in db.scalars(select(Track.primary_audio_file_id).where(Track.id.in_(list(track_ids)))) if i
    ]


__all__ = [
    "after_import",
    "after_transcode",
    "best_for",
    "delete_variant",
    "enabled",
    "encoding_key",
    "has_current",
    "invalidate",
    "is_current",
    "maintain",
    "overview",
    "profile",
    "profile_for_quality",
    "profiles",
    "request",
    "request_all",
    "run",
    "settings",
    "sweep",
    "variants_dir",
    "worth_making",
]
