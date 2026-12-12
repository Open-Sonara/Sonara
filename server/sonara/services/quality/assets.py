"""QL: a recording's media assets (§52.19, §52.23). ``tracks`` is the recording; its ``audio_files`` are assets. The
preferred asset is ``tracks.preferred_audio_file_id`` (the pin, honoured first by ``catalog.refresh_availability``);
``tracks.primary_audio_file_id`` stays what playback and metadata use and is recomputed by ``refresh_availability``.

* :func:`attach_file`: a new ``audio_files`` row on an existing track (no new track, no ``track.imported``, QM3/QD11),
  placed so a scan or watcher can't catalogue it first (QM4), ``metadata_authority`` false (``apply_metadata`` then
  never re-identifies the track from its tags, QM2), ``media_version`` frozen at insert.
* :func:`promote`: pin the asset and refresh availability; likes, playlists, history, lyrics and collection links
  reference the track and stay.
* :func:`retire`: status ``retired`` + ``superseded_by_id``; the bytes leave the library only into a verified backup
  copy (``audio_backups``), then ``relative_path`` becomes ``catalog.retired_relative_path(id)`` so the original path
  is free and a file appearing there is catalogued as new (the original path is kept in
  ``audio_backups.original_relative_path``). Retired files are never primary, never scanned as present or missing,
  never streamed.
* :func:`restore`: the reverse (copy back, status flip, pin restored).

Mutations of one track serialize on ``base.track_key(track_id)`` (a ``quality_jobs.job_key``) and on the track row
(``SELECT … FOR UPDATE`` around every pin change). Never write to read-only roots (keep both only there, QM27); never
delete audio by default.

Placement order (QM4): a hidden temporary file (``.name.<uuid>.partial``: hidden and not an audio extension, so walkers
skip it) is written next to the final name first; then the ``audio_files`` row is committed with the final path
(status ``missing`` until the file is there); then the temporary file is linked to the final name without replacing
anything; then the row becomes ``present``. A crash at any point leaves either nothing at the final path (the row is
``missing``; the upgrade resumes or undoes from its ``intent``) or the file and its row: never a file without a row,
which a scan would catalogue as a new recording. Remote libraries get the row first, then a no-overwrite upload.

Staged files (upgrade downloads, Inbox candidates) wait in ``<data dir>/quality/staging/<job id>``, never inside a
library root, so no scan or watcher sees them.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import shutil
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import NotFound, SonaraError, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.timeutil import utcnow
from sonara.models import AudioBackup, AudioFile, LibraryRoot, MediaAssetLocation, StorageLocation, Track
from sonara.models.quality import JOB_ACTIVE
from sonara.services.quality import events, history
from sonara.services.quality.base import QualityConflict, settings, track_key

if TYPE_CHECKING:
    from sonara.models import QualityJob, User
    from sonara.services.quality.types import FileFacts

logger = logging.getLogger("sonara.quality.assets")

# Steps of an upgrade or rollback during which a pin change from elsewhere would race the switch.
SWITCH_STEPS = ("backing_up", "registering", "switching", "confirming", "refreshing", "restoring", "finishing",
                "undoing")  # fmt: skip
ATTACHING_DETAIL = "Being added by Sonara Quality."
_HASH_CHUNK = 1024 * 1024


# --- staging and small helpers ------------------------------------------------------------------------------------


def staging_root() -> Path:
    """Where upgrade downloads and Inbox candidates wait: ``<data dir>/quality/staging`` (never a library root)."""
    return get_settings().data_dir / "quality" / "staging"


def staging_dir(job_id: uuid.UUID) -> Path:
    return staging_root() / job_id.hex


def staged_file(job_id: uuid.UUID) -> Path | None:
    """The staged candidate of an upgrade job (``candidate.<ext>`` in its staging folder), if it's there."""
    folder = staging_dir(job_id)
    with contextlib.suppress(OSError):
        for entry in sorted(folder.iterdir()):
            if (
                entry.is_file()
                and entry.name.startswith("candidate.")
                and not entry.name.endswith(".partial")
            ):
                return entry
    return None


def remove_staging(job_id: uuid.UUID) -> None:
    shutil.rmtree(staging_dir(job_id), ignore_errors=True)


def sha256_path(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_HASH_CHUNK), b""):
            digest.update(chunk)
    return digest.digest()


def lock_track(db: Session, track_id: uuid.UUID) -> Track:
    """The track row, locked for the rest of the transaction (every pin change takes this lock)."""
    track = db.scalar(select(Track).where(Track.id == track_id).with_for_update(of=Track)
                      .execution_options(populate_existing=True))  # fmt: skip
    if track is None:
        raise NotFound("Track not found.")
    return track


def _refresh(db: Session, track: Track) -> None:
    """``refresh_availability`` for one track and reload what it changed (it updates with SQL)."""
    from sonara.services.library import catalog

    catalog.refresh_availability(db, [track.id])
    db.refresh(track, ["primary_audio_file_id", "available", "preferred_audio_file_id"])


def summary(db: Session, audio_file_id: uuid.UUID | None) -> dict[str, Any] | None:
    """The quality characteristics history keeps for an asset (``FileFacts.summary()``), or None."""
    if audio_file_id is None:
        return None
    from sonara.services.quality import facts

    found = facts.for_files(db, [audio_file_id]).get(audio_file_id)
    return found.summary() if found is not None else None


def root_writable(root: LibraryRoot | None) -> bool:
    """Whether Sonara may write to (and delete from) a library root: enabled and not read-only."""
    return root is not None and root.enabled and not root.read_only


def busy_job(db: Session, track_id: uuid.UUID) -> QualityJob | None:
    """The active upgrade or rollback holding the track's key, if any."""
    from sonara.services.quality import jobs

    return jobs.active(db, track_key(track_id))


def _mark_dirty(db: Session, track_id: uuid.UUID) -> None:
    from sonara.services.quality import status

    status.mark_dirty(db, [track_id])


def _preferred_changed(db: Session, track_id: uuid.UUID, new: uuid.UUID | None, old: uuid.UUID | None,
                       reason: str) -> None:  # fmt: skip
    if new == old:  # a pin on the file that already plays changes nothing that plays
        return
    events.emit(db, "quality.preferred_changed", {"track_id": track_id, "audio_file_id": new,
                                                  "previous_audio_file_id": old, "reason": reason})  # fmt: skip


# --- listing ------------------------------------------------------------------------------------------------------


def list_assets(
    db: Session, user: User, track_id: uuid.UUID, *, include_retired: bool = True
) -> list[dict[str, Any]]:
    """The track's assets for ``GET /tracks/{id}/audio-files``: id, status, preferred/primary flags,
    ``FileFacts.summary()``, integrity, authenticity, copies and backups (never paths; which location holds them only
    for people who manage Quality or Storage). 404 for a recording the person can't see (content restrictions)."""
    from sonara.services.library import browse
    from sonara.services.quality import backups as backup_service
    from sonara.services.quality import facts

    track = browse.get_track(db, track_id)
    names = backup_service.sees_locations(user)
    query = select(AudioFile).where(AudioFile.track_id == track_id)
    if not include_retired:
        query = query.where(AudioFile.status != "retired")
    rows = list(db.scalars(query.order_by(AudioFile.created_at, AudioFile.id)))
    rows.sort(key=lambda a: (a.id != track.primary_audio_file_id, a.status == "retired", a.created_at))
    ids = [a.id for a in rows]
    known: dict[uuid.UUID, FileFacts] = facts.for_files(db, ids)
    copies: dict[uuid.UUID, list[MediaAssetLocation]] = defaultdict(list)
    backups: dict[uuid.UUID, list[AudioBackup]] = defaultdict(list)
    if ids:
        for row in db.scalars(select(MediaAssetLocation).where(
                MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_(ids),
                MediaAssetLocation.state != "deleted").order_by(MediaAssetLocation.created_at)):  # fmt: skip
            copies[row.asset_id].append(row)
        for backup in db.scalars(select(AudioBackup).where(
                AudioBackup.audio_file_id.in_(ids), AudioBackup.state != "deleted")
                .order_by(AudioBackup.created_at.desc())):  # fmt: skip
            if backup.audio_file_id is not None:
                backups[backup.audio_file_id].append(backup)
    root_ids = {a.library_root_id for a in rows}
    roots = (
        {r.id: r for r in db.scalars(select(LibraryRoot).where(LibraryRoot.id.in_(root_ids)))}
        if root_ids
        else {}
    )
    location_ids = {c.location_id for found in copies.values() for c in found}
    locations = ({loc.id: loc for loc in db.scalars(select(StorageLocation).where(StorageLocation.id.in_(location_ids)))}
                 if location_ids else {})  # fmt: skip
    out: list[dict[str, Any]] = []
    for audio in rows:
        fact = known.get(audio.id)
        root = roots.get(audio.library_root_id)
        out.append({
            "id": audio.id, "track_id": audio.track_id, "status": audio.status, "status_detail": audio.status_detail,
            "preferred": track.preferred_audio_file_id == audio.id, "primary": track.primary_audio_file_id == audio.id,
            "superseded_by_id": audio.superseded_by_id, "codec": audio.codec, "container": audio.container,
            "bitrate_kbps": audio.bitrate_kbps, "sample_rate_hz": audio.sample_rate_hz, "bit_depth": audio.bit_depth,
            "channels": audio.channels, "duration_ms": audio.duration_ms, "size_bytes": audio.size_bytes,
            "lossless": audio.lossless, "integrity_status": audio.integrity_status,
            "integrity_level": audio.integrity_level, "integrity_checked_at": audio.integrity_checked_at,
            "authenticity": fact.authenticity.value if fact is not None else None,
            "source": fact.provenance_source if fact is not None else None,
            "summary": fact.summary() if fact is not None else {},
            "library_root": {"id": root.id, "name": root.name, "read_only": bool(root.read_only)} if root else None,
            "acquired_at": audio.acquired_at, "created_at": audio.created_at,
            "copies": [{"id": c.id, "location_id": c.location_id if names else None,
                        "location_name": locations[c.location_id].name
                        if names and c.location_id in locations else None,
                        "role": c.role, "state": c.state, "verify_ok": c.verify_ok, "verified_at": c.verified_at,
                        "protected": c.protected, "retain_until": c.retain_until} for c in copies.get(audio.id, [])],
            "backups": [backup_service.backup_out(db, b, locations=names) for b in backups.get(audio.id, [])],
        })  # fmt: skip
    return out


# --- attaching ----------------------------------------------------------------------------------------------------


def _current(db: Session, track: Track) -> AudioFile | None:
    """The asset a new one goes next to: the primary, else any non-retired asset of the track."""
    if track.primary_audio_file_id is not None:
        audio = db.get(AudioFile, track.primary_audio_file_id)
        if audio is not None:
            return audio
    return db.scalar(select(AudioFile).where(AudioFile.track_id == track.id, AudioFile.status != "retired")
                     .order_by(AudioFile.created_at).limit(1))  # fmt: skip


def _target(db: Session, track: Track, suffix: str) -> tuple[LibraryRoot, str]:
    """Where a new asset of ``track`` goes: next to its current asset (same folder and name, the new extension) when
    that library is writable, else the acquisition destination with the same folder layout (or the library's naming
    template when the track has no asset yet). The path may still be taken: :func:`_free_relative` numbers it."""
    from sonara.services import acquisition
    from sonara.services.library import organize
    from sonara.services.settings import LibrarySettings, get_group

    current = _current(db, track)
    ext = suffix.lstrip(".").lower() or "audio"
    if current is not None and not current.relative_path.startswith(".sonara-retired/"):
        relative = str(PurePosixPath(current.relative_path).with_suffix(f".{ext}"))
        root = db.get(LibraryRoot, current.library_root_id)
        if root is not None and root_writable(root):
            return root, relative
    else:
        relative = ""
    try:
        root = acquisition.destination_root(db, acquisition.settings(db))
    except ValidationFailed as exc:
        raise QualityConflict("No writable library can receive the new file: add an enabled, writable managed "
                              "library.", details={"reason": "no_library"}) from exc  # fmt: skip
    if not relative:
        artists = ", ".join(a.name for a in track.primary_artists) or None
        album = track.album.title if track.album is not None else None
        template = (root.organization_template
                    or get_group(db, "library", LibrarySettings).organization_template)  # fmt: skip
        values = organize.template_values(artist=artists, album_artist=artists, album=album, title=track.title,
                                          track=track.track_number, disc=track.disc_number)  # fmt: skip
        relative = organize.render(template, values, ext)
    return root, relative


def _numbered(relative: str, counter: int) -> str:
    stem, dot, ext = relative.rpartition(".")
    if not dot or "/" in ext:
        return f"{relative} ({counter})"
    return f"{stem} ({counter}){dot}{ext}"


def _free_relative(db: Session, root: LibraryRoot, relative: str) -> str:
    """``relative`` or a numbered variant that neither a file on disk nor a catalog row of the root uses."""
    from sonara.services.storage import media

    if media.is_remote_root(root):
        return media.unique_key(db, root, relative)
    base = Path(root.path)
    candidate = relative
    for counter in range(2, 1002):
        taken = db.scalar(select(AudioFile.id).where(AudioFile.library_root_id == root.id,
                                                     AudioFile.relative_path == candidate).limit(1))  # fmt: skip
        if taken is None and not safe_join(base, candidate).exists():
            return candidate
        candidate = _numbered(relative, counter)
    raise QualityConflict("No free file name was found for the new file.", details={"reason": "no_free_name"})


def _set_technical(audio: AudioFile, path: Path) -> None:
    """Technical columns from the file's tags and headers (the scanner's reading)."""
    from sonara.services.library.tags import UnreadableAudio, read_metadata

    try:
        meta = read_metadata(path)
    except UnreadableAudio as exc:
        raise QualityConflict(f"The new file can't be read: {exc}", details={"reason": "unreadable"}) from exc
    audio.codec = (meta.codec or "unknown")[:24]
    audio.container = (meta.container or "unknown")[:24]
    audio.bitrate_kbps = meta.bitrate_kbps
    audio.sample_rate_hz = meta.sample_rate_hz
    audio.bit_depth = meta.bit_depth
    audio.channels = meta.channels
    audio.duration_ms = meta.duration_ms
    audio.lossless = meta.lossless
    audio.lossless_basis = meta.lossless_basis
    for name in ("codec_profile", "bitrate_mode", "encoder", "channel_layout"):
        value = getattr(meta, name, None)
        if value is not None:
            setattr(audio, name, value)
    audio.replaygain_track_db = meta.replaygain_track_db
    audio.replaygain_album_db = meta.replaygain_album_db
    audio.replaygain_track_peak = meta.replaygain_track_peak
    audio.has_embedded_lyrics = meta.has_lyrics
    audio.tags_raw = meta.raw


def _temp_name(relative: str) -> str:
    path = PurePosixPath(relative)
    return str(path.with_name(f".{path.name[:100]}.{uuid.uuid4().hex}.partial"))


def _link_no_clobber(temp: Path, final: Path) -> bool:
    """Give ``temp`` the name ``final`` without replacing a file there. False when ``final`` exists."""
    try:
        os.link(temp, final)
    except FileExistsError:
        return False
    except OSError:  # no hard links here (some network shares): check, then rename
        if final.exists():
            return False
        os.replace(temp, final)
        return True
    temp.unlink(missing_ok=True)
    return True


def attach_file(db: Session, track: Track, staged: Path, *, job: QualityJob | None = None,
                user: User | None = None, source_key: str | None = None, verified: bool = False,
                record_history: bool = True) -> AudioFile:  # fmt: skip
    """Move a verified staged file into the library next to the track's current asset and catalogue it as a new asset
    of ``track``; history ``asset_attached``.

    Commits (the row must exist before the file appears, see the module docstring); ``staged`` stays where it is (the
    caller removes its staging folder when the upgrade ends). With ``job``, the row's id and the temporary file are
    recorded in its ``intent`` (``new_audio_file_id``, ``attach_temp``) so :func:`resume_attach` and the undo can
    finish or remove them after a crash. Never writes to a read-only library. Raises ``QualityConflict``."""
    from sonara.services.quality import jobs
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import PreconditionFailed

    root, wanted = _target(db, track, staged.suffix)
    if not root_writable(root):
        raise QualityConflict("The library that would receive the new file is read-only.",
                              details={"reason": "read_only_root"})  # fmt: skip
    current = _current(db, track)
    audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path="", size_bytes=staged.stat().st_size,
                      mtime=utcnow(), codec="unknown", container="unknown", status="missing",
                      status_detail=ATTACHING_DETAIL, metadata_authority=False, source_key=source_key,
                      acquired_at=utcnow(), artwork_id=current.artwork_id if current is not None else None)  # fmt: skip
    _set_technical(audio, staged)
    digest = sha256_path(staged)
    audio.content_hash = digest
    if media.is_remote_root(root):
        audio.relative_path = _free_relative(db, root, wanted)
        db.add(audio)
        db.flush()
        if job is not None:
            jobs.set_step(db, job, "registering", new_audio_file_id=audio.id)
        db.commit()
        location = media.root_location(db, root)
        key = audio.relative_path
        for attempt in range(1, 6):
            try:
                info = objects.put_file(db, location, key, staged, sha256=digest, if_none_match=True).info
                break
            except PreconditionFailed:  # someone wrote that key meanwhile: never overwrite it
                if attempt == 5:
                    raise
                key = _free_relative(db, root, _numbered(wanted, attempt + 1))
                audio.relative_path = key
                db.commit()
        audio.size_bytes, audio.mtime = int(info.size), info.last_modified or utcnow()
        audio.object_etag, audio.object_version = info.etag, info.version
    else:
        base = Path(root.path)
        temp_rel = _temp_name(wanted)
        temp = safe_join(base, temp_rel)
        temp.parent.mkdir(parents=True, exist_ok=True)
        if job is not None:
            jobs.set_step(db, job, "registering", attach_root_id=root.id, attach_temp=temp_rel)
        try:
            shutil.copyfile(staged, temp)
            with open(temp, "r+b") as fh:  # Windows can only fsync handles opened for writing
                os.fsync(fh.fileno())
            audio.relative_path = _free_relative(db, root, wanted)
            db.add(audio)
            db.flush()
            if job is not None:
                jobs.set_step(db, job, "registering", new_audio_file_id=audio.id)
            db.commit()
            final = safe_join(base, audio.relative_path)
            for _ in range(5):
                if _link_no_clobber(temp, final):
                    break
                audio.relative_path = _free_relative(db, root, wanted)
                db.commit()
                final = safe_join(base, audio.relative_path)
            else:
                raise QualityConflict("No free file name was found for the new file.",
                                      details={"reason": "no_free_name"})  # fmt: skip
        finally:
            temp.unlink(missing_ok=True)
        st = final.stat()
        audio.size_bytes, audio.mtime = st.st_size, datetime.fromtimestamp(st.st_mtime, UTC)
    audio.status, audio.status_detail, audio.scanned_at = "present", None, utcnow()
    db.flush()
    if record_history:
        history.record(db, "asset_attached", track=track, audio_file_id=audio.id, actor=user,
                       after=summary(db, audio.id), verified=verified,
                       details={"quality_job_id": job.id if job else None, "library_root_id": root.id})  # fmt: skip
    if job is not None:
        jobs.set_step(db, job, "registering", new_audio_file_id=audio.id, attach_temp=None)
    db.commit()
    return audio


def resume_attach(db: Session, audio: AudioFile, staged: Path | None) -> bool:
    """After a crash during :func:`attach_file`: make a ``missing`` row whose file never arrived present again (from
    the staged file), or say it can't. True when the asset is present now."""
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import StorageError

    if audio.status == "present":
        return True
    root = db.get(LibraryRoot, audio.library_root_id)
    if root is None or not root_writable(root):
        return False
    if media.is_remote_root(root):
        location = media.root_location(db, root)
        try:
            from sonara.services.storage import registry

            info = registry.adapter_for(db, location).head(audio.relative_path)
        except StorageError:
            if staged is None:
                return False
            info = objects.put_file(db, location, audio.relative_path, staged, if_none_match=True).info
        audio.object_etag, audio.object_version = info.etag, info.version
        audio.size_bytes = int(info.size)
    else:
        final = safe_join(Path(root.path), audio.relative_path)
        if not final.exists():
            if staged is None:
                return False
            temp = final.with_name(f".{final.name[:100]}.{uuid.uuid4().hex}.partial")
            try:
                shutil.copyfile(staged, temp)
                if not _link_no_clobber(temp, final):
                    return False
            finally:
                temp.unlink(missing_ok=True)
        elif audio.content_hash is not None and sha256_path(final) != audio.content_hash:
            return False  # someone else's file took the name: never adopt it
        st = final.stat()
        audio.size_bytes, audio.mtime = st.st_size, datetime.fromtimestamp(st.st_mtime, UTC)
    audio.status, audio.status_detail = "present", None
    db.flush()
    return True


def discard_attached(db: Session, audio: AudioFile, *, temp: str | None = None,
                     root_id: uuid.UUID | None = None) -> None:  # fmt: skip
    """Undo :func:`attach_file` for an asset that never became preferred: remove the file this upgrade placed (only
    when its bytes are the ones it placed) and its row. Used when an upgrade fails or is cancelled before the switch."""
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import ObjectNotFound, StorageError

    root = db.get(LibraryRoot, audio.library_root_id if audio is not None else root_id)
    if root is not None and temp and not media.is_remote_root(root):
        with contextlib.suppress(OSError, SonaraError):
            safe_join(Path(root.path), temp).unlink(missing_ok=True)
    if audio is None:
        return
    track_id = audio.track_id
    if root is not None and root_writable(root) and audio.relative_path:
        if media.is_remote_root(root):
            with contextlib.suppress(ObjectNotFound):
                try:
                    objects.delete(db, media.root_location(db, root), audio.relative_path, actor=None,
                                   reason="A quality upgrade was undone", allow_primary=True,
                                   size=audio.size_bytes)  # fmt: skip
                except StorageError:
                    logger.warning(
                        "undone upgrade: object not deleted", extra={"audio_file_id": str(audio.id)}
                    )
        else:
            with contextlib.suppress(OSError, SonaraError):
                final = safe_join(Path(root.path), audio.relative_path)
                if final.exists() and (
                    audio.content_hash is None or sha256_path(final) == audio.content_hash
                ):
                    final.unlink()
    db.execute(update(Track).where(Track.preferred_audio_file_id == audio.id)
               .values(preferred_audio_file_id=None).execution_options(synchronize_session=False))  # fmt: skip
    db.delete(audio)
    db.flush()
    if track_id is not None:
        from sonara.services.library import catalog

        catalog.refresh_availability(db, [track_id])


# --- promoting, choosing, retiring --------------------------------------------------------------------------------


def promote(db: Session, track: Track, audio: AudioFile, *, job: QualityJob | None = None,
            user: User | None = None, reason: str = "upgrade", verified: bool = False) -> None:  # fmt: skip
    """Make ``audio`` the preferred asset (pin + ``refresh_availability``), ``metadata_authority`` false; emits
    ``quality.preferred_changed``; history ``asset_replaced`` (``reason`` "upgrade"; a rollback writes its own).
    Takes the track row lock; doesn't commit."""
    track = lock_track(db, track.id)
    if audio.track_id != track.id or audio.status != "present":
        raise QualityConflict("Only a present file of this recording can become its preferred file.",
                              details={"reason": "not_present"})  # fmt: skip
    previous = track.primary_audio_file_id
    audio.metadata_authority = False
    track.preferred_audio_file_id = audio.id
    _refresh(db, track)
    if track.primary_audio_file_id != audio.id:
        raise QualityConflict(
            "The new file couldn't become the preferred file.", details={"reason": "not_primary"}
        )
    if reason == "upgrade":
        history.record(db, "asset_replaced", track=track, audio_file_id=audio.id, actor=user,
                       before=summary(db, previous), after=summary(db, audio.id), verified=verified,
                       details={"previous_audio_file_id": previous, "quality_job_id": job.id if job else None})  # fmt: skip
    if previous != audio.id:
        _preferred_changed(db, track.id, audio.id, previous, reason)
    _mark_dirty(db, track.id)


def set_preferred(db: Session, user: User, track_id: uuid.UUID, audio_file_id: uuid.UUID | None) -> Track:
    """A person chooses the preferred asset (``PUT /tracks/{id}/preferred-audio-file``; None clears the pin and lets
    the ranking decide). The route requires ``quality.manage`` (tracks are shared). Only present, non-retired assets
    of the track; history ``preference_changed``; ``quality.preferred_changed``."""
    track = lock_track(db, track_id)
    job = busy_job(db, track_id)
    if job is not None and (job.state == "running" or job.step in SWITCH_STEPS):
        raise QualityConflict("An upgrade or rollback is changing this recording's files right now. Try again when "
                              "it has finished.", details={"reason": "track_busy", "job_id": str(job.id)})  # fmt: skip
    if audio_file_id is not None:
        audio = db.get(AudioFile, audio_file_id)
        if audio is None or audio.track_id != track.id:
            raise ValidationFailed({"audio_file_id": ["choose a file of this recording"]})
        if audio.status != "present":
            raise QualityConflict("Only a file that's present can be the preferred file.",
                                  details={"reason": "not_present", "status": audio.status})  # fmt: skip
    previous_primary, previous_pin = track.primary_audio_file_id, track.preferred_audio_file_id
    if previous_pin == audio_file_id:
        return track
    track.preferred_audio_file_id = audio_file_id
    _refresh(db, track)
    history.record(db, "preference_changed", track=track, audio_file_id=track.primary_audio_file_id, actor=user,
                   before=summary(db, previous_primary), after=summary(db, track.primary_audio_file_id),
                   details={"previous_audio_file_id": previous_primary, "pinned": audio_file_id is not None,
                            "previous_pinned_audio_file_id": previous_pin})  # fmt: skip
    _preferred_changed(db, track.id, track.primary_audio_file_id, previous_primary, "manual")
    _mark_dirty(db, track.id)
    return track


def _bytes_match(db: Session, audio: AudioFile, root: LibraryRoot, expected: bytes | None) -> bool | None:
    """Whether the library file of ``audio`` still holds ``expected`` (SHA-256; remote: the ETag Sonara recorded).
    None when the file is already gone."""
    from sonara.services.storage import media, registry
    from sonara.services.storage.base import ObjectNotFound

    if media.is_remote_root(root):
        try:
            info = registry.adapter_for(db, media.root_location(db, root)).head(audio.relative_path)
        except ObjectNotFound:
            return None
        if expected is not None and info.checksum_sha256 is not None:
            return bool(info.checksum_sha256 == expected)
        return audio.object_etag is None or info.etag == audio.object_etag
    path = safe_join(Path(root.path), audio.relative_path)
    if not path.exists():
        return None
    return expected is None or sha256_path(path) == expected


def retire(db: Session, audio: AudioFile, *, superseded_by: AudioFile | None, backup: AudioBackup | None,
           job: QualityJob | None = None) -> None:  # fmt: skip
    """Retire an asset whose bytes are safe in ``backup`` (verified) — or, only under ``replace_without_backup`` when
    allowed, with ``backup`` None; history ``asset_retired``.

    Two phases, each committed: the status flip (``retired``, ``superseded_by_id``, availability refreshed; the row
    keeps its path, which scans skip), then the library file goes (only when its bytes are still the backed-up ones:
    a file someone put there since stays and is catalogued as new) and the path becomes the retired placeholder.
    Calling it again finishes an interrupted retirement. Refused for read-only libraries."""
    from sonara.services.library import catalog
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import ObjectNotFound, StorageError

    root = db.get(LibraryRoot, audio.library_root_id)
    if not root_writable(root):
        raise QualityConflict("Sonara never removes files from a read-only library: keep both there.",
                              details={"reason": "read_only_root"})  # fmt: skip
    assert root is not None
    if backup is None:
        if not settings(db).replace_without_backup_allowed:
            raise QualityConflict("Replacing a file without a backup isn't allowed on this server.",
                                  details={"reason": "backup_required"})  # fmt: skip
    elif backup.audio_file_id != audio.id or backup.state != "verified" or backup.verify_ok is not True:
        raise QualityConflict(
            "The file has no verified backup, so it stays.", details={"reason": "backup_unverified"}
        )
    if audio.status != "retired":
        track = lock_track(db, audio.track_id) if audio.track_id is not None else None
        audio.status, audio.status_detail = "retired", "Replaced by a better file."
        audio.superseded_by_id = superseded_by.id if superseded_by is not None else None
        if track is not None:
            if track.preferred_audio_file_id == audio.id:
                track.preferred_audio_file_id = (superseded_by.id if superseded_by is not None
                                                 and superseded_by.status == "present" else None)  # fmt: skip
            _refresh(db, track)
            history.record(db, "asset_retired", track=track, audio_file_id=audio.id, before=summary(db, audio.id),
                           details={"superseded_by_id": audio.superseded_by_id,
                                    "backup_id": backup.id if backup is not None else None,
                                    "quality_job_id": job.id if job else None})  # fmt: skip
            _mark_dirty(db, track.id)
        db.commit()
    if audio.relative_path.startswith(catalog.RETIRED_PATH_PREFIX):
        return
    expected = backup.source_sha256 if backup is not None else None
    try:
        match = _bytes_match(db, audio, root, expected)
    except (OSError, StorageError):
        logger.warning(
            "retired file kept: its library can't be read now", extra={"audio_file_id": str(audio.id)}
        )
        return
    if match:
        # Sonara Vault (quality.replace): Quality's verified backup is the protection; without one (allowed by
        # replace_without_backup) Vault keeps the bytes itself. Blocked: the file stays, and a later call finishes.
        from sonara.core.errors import ProtectionBlocked
        from sonara.services.vault import protection

        covered = None
        if backup is not None:
            covered = {"by": "quality_backup", "id": str(backup.id), "verified": True,
                       "object_id": str(backup.vault_object_id) if backup.vault_object_id else None}  # fmt: skip
        try:
            operation = protection.guard(db, "quality.replace", actor_id=job.created_by_id if job else None,
                                         origin=protection.current_origin(),
                                         media=[protection.audio_media(db, audio, covered=covered)],
                                         summary="Replacing a file with a better version")  # fmt: skip
        except ProtectionBlocked:
            logger.warning(
                "retired file kept: Sonara Vault couldn't protect it", extra={"audio_file_id": str(audio.id)}
            )
            return
        try:
            if media.is_remote_root(root):
                with contextlib.suppress(ObjectNotFound):
                    objects.delete(db, media.root_location(db, root), audio.relative_path, actor=None,
                                   reason="Replaced by a better file (Sonara Quality)", allow_primary=True,
                                   size=audio.size_bytes)  # fmt: skip
            else:
                safe_join(Path(root.path), audio.relative_path).unlink(missing_ok=True)
        except (OSError, StorageError) as exc:
            logger.warning(
                "retired file kept: it couldn't be deleted", extra={"audio_file_id": str(audio.id)}
            )
            protection.finish(db, operation.id, status="failed", error=str(exc))
            db.commit()
            return
        protection.finish(db, operation.id, status="completed")
    audio.relative_path = catalog.retired_relative_path(audio.id)
    db.commit()


def _restore_target(db: Session, audio: AudioFile, backup: AudioBackup) -> tuple[LibraryRoot, str]:
    """Where a retired asset comes back: its original library and path when that library is writable (numbered when
    the path is taken now), else next to the track's current asset or the acquisition destination."""
    root = db.get(LibraryRoot, backup.original_root_id) if backup.original_root_id else None
    relative = backup.original_relative_path
    if root is not None and root_writable(root) and relative:
        return root, _free_relative(db, root, relative)
    track = db.get(Track, audio.track_id) if audio.track_id else None
    suffix = PurePosixPath(relative or "").suffix or f".{audio.container or 'audio'}"
    if track is None:
        raise QualityConflict("The file no longer belongs to a recording.", details={"reason": "no_track"})
    target_root, wanted = _target(db, track, suffix)
    return target_root, _free_relative(db, target_root, wanted)


def restore(
    db: Session, audio: AudioFile, *, job: QualityJob | None = None, user: User | None = None
) -> AudioFile:
    """Bring a retired asset back from its backup (copy back, status ``present``, ``relative_path`` restored); history
    ``asset_restored``.

    The copy is checked against the backup's ``source_sha256`` (the original bytes) before it enters the library,
    then placed the same way :func:`attach_file` places files (row first, no overwrite). ``media_version`` stays: the
    bytes are the original ones. Commits. Raises ``QualityConflict`` (``no_backup``, ``backup_unreachable``,
    ``backup_damaged``).

    When the row's library path already holds the original bytes (a restore interrupted after the file was placed, or
    a retirement whose library file was never deleted), nothing is copied: the file is simply present again."""
    from sonara.services.library import catalog
    from sonara.services.quality import backups as backup_service
    from sonara.services.storage.base import StorageError

    if audio.status != "retired":
        return audio
    backup = backup_service.restorable(db, audio.id)
    if backup is None:
        raise QualityConflict("This file has no backup to restore it from.", details={"reason": "no_backup"})
    in_place = False
    if not audio.relative_path.startswith(catalog.RETIRED_PATH_PREFIX):
        here = db.get(LibraryRoot, audio.library_root_id)
        with contextlib.suppress(OSError, StorageError):
            in_place = here is not None and bool(_bytes_match(db, audio, here, backup.source_sha256))
    if not in_place:
        _restore_copy(db, audio, backup, job=job)
    audio.status, audio.status_detail, audio.superseded_by_id, audio.missing_since = (
        "present",
        None,
        None,
        None,
    )
    audio.content_hash = backup.source_sha256
    backup.state, backup.restored_at = "restored", utcnow()
    db.flush()
    history.record(db, "asset_restored", track=audio.track_id, audio_file_id=audio.id, actor=user,
                   after=summary(db, audio.id), verified=True,
                   details={"backup_id": backup.id, "quality_job_id": job.id if job else None,
                            "copied": not in_place})  # fmt: skip
    backup_service.publish_updated(db, backup)
    db.commit()
    return audio


def _restore_copy(db: Session, audio: AudioFile, backup: AudioBackup, *, job: QualityJob | None) -> None:
    """Copy a backup back into a library for :func:`restore` (checked against the original SHA-256, row first, no
    overwrite); ``audio`` gets its new place, size and modification time (not committed as present)."""
    from sonara.services.quality import backups as backup_service
    from sonara.services.quality import jobs
    from sonara.services.storage import media, objects
    from sonara.services.storage.base import ChecksumMismatch, StorageError

    if backup.vault_object_id is not None:  # a Vault-backed backup is read through Sonara Vault
        from sonara.services.vault import restore_backed

        root, relative = _restore_target(db, audio, backup)
        restore_backed.restore_quality_copy(db, audio, backup, root, relative, job=job)
        return
    location = db.get(StorageLocation, backup.location_id) if backup.location_id else None
    if location is None or not backup_service.reachable(db, backup):
        raise QualityConflict("The backup's storage location can't be reached right now.",
                              details={"reason": "backup_unreachable", "backup_id": str(backup.id)})  # fmt: skip
    root, relative = _restore_target(db, audio, backup)
    backup.state = "restoring"
    if job is not None:
        jobs.set_step(db, job, "restoring", restore_audio_file_id=audio.id, backup_id=backup.id)
    db.commit()
    try:
        if media.is_remote_root(root):
            dest = media.root_location(db, root)
            result = objects.copy(db, location, str(backup.object_key), dest, relative, sha256=backup.source_sha256,
                                  if_none_match=True)  # fmt: skip
            if result.sha256 is not None and result.sha256 != backup.source_sha256:
                with contextlib.suppress(StorageError):
                    objects.delete(db, dest, relative, actor=None, reason="A damaged restore was removed",
                                   allow_primary=True)  # fmt: skip
                raise ChecksumMismatch(
                    "The restored copy doesn't match the original file.", location_id=location.id
                )
            audio.library_root_id, audio.relative_path = root.id, relative
            audio.object_etag, audio.object_version = result.info.etag, result.info.version
            audio.size_bytes = int(result.info.size)
            audio.mtime = result.info.last_modified or utcnow()
        else:
            base = Path(root.path)
            temp = safe_join(base, _temp_name(relative))
            try:
                _, digest = objects.get_to_file(db, location, str(backup.object_key), temp)
                if digest != backup.source_sha256:
                    raise ChecksumMismatch(
                        "The backup doesn't match the original file.", location_id=location.id
                    )
                audio.library_root_id, audio.relative_path = root.id, relative
                db.commit()
                final = safe_join(base, relative)
                for _ in range(5):
                    if _link_no_clobber(temp, final):
                        break
                    audio.relative_path = _free_relative(db, root, relative)
                    db.commit()
                    final = safe_join(base, audio.relative_path)
                else:
                    raise QualityConflict("No free file name was found for the restored file.",
                                          details={"reason": "no_free_name"})  # fmt: skip
            finally:
                temp.unlink(missing_ok=True)
            st = final.stat()
            audio.size_bytes, audio.mtime = st.st_size, datetime.fromtimestamp(st.st_mtime, UTC)
    except ChecksumMismatch as exc:
        backup_id = backup.id
        db.rollback()
        damaged = db.get(AudioBackup, backup_id)
        assert damaged is not None
        backup_service.mark_failed(db, damaged, "The backup doesn't match the original file's checksum.",
                                   reason="checksum_mismatch")  # fmt: skip
        db.commit()
        raise QualityConflict(
            "The backup is damaged: it doesn't match the original file.",
            details={"reason": "backup_damaged", "backup_id": str(backup_id)},
        ) from exc
    except (StorageError, OSError):
        backup_id = backup.id
        db.rollback()
        waiting = db.get(AudioBackup, backup_id)
        if waiting is not None and waiting.state == "restoring":
            waiting.state = "verified"
            db.commit()
        raise


def active_upgrade_jobs(db: Session, track_id: uuid.UUID) -> list[QualityJob]:
    """Active quality jobs of a track (for the assets view's progress)."""
    from sonara.models import QualityJob as QualityJobModel

    return list(db.scalars(select(QualityJobModel).where(
        QualityJobModel.track_id == track_id, QualityJobModel.kind.in_(("upgrade", "rollback")),
        QualityJobModel.state.in_(JOB_ACTIVE)).order_by(QualityJobModel.created_at.desc())))  # fmt: skip


__all__ = ["attach_file", "list_assets", "promote", "restore", "retire", "set_preferred"]
