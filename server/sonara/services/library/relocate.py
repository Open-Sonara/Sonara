"""Move a track's file to its organized place: inside its own library ("organize") or into another library.

Only between **managed, writable** libraries: Sonara never writes to read-only roots and only rearranges libraries
an administrator marked managed. The new place comes from the destination library's organization template (or the
server default), rendered by :mod:`sonara.services.library.organize` like the Inbox and acquisitions do, with
" (2)" appended when the name is taken. The file moves with the Inbox's transfer: a rename on the same filesystem,
otherwise a copy that is verified before the original is removed. A ``.lrc`` lyrics file next to it moves with it.
Nothing is ever deleted, and the catalog row keeps its id, so playlists, statistics and history stay attached.

Phase 31: inside a library on a remote storage location, organizing goes through ``media.move_within`` (a verified
server-side copy, the reference switch, then the old object goes; its ``.lrc`` sidecar moves too). Moving between a
remote library and another library is a storage migration (Settings > Storage), not a move here.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, PathNotAllowed
from sonara.core.paths import safe_join
from sonara.models import AudioFile, LibraryRoot, Track
from sonara.services.inbox import fileops
from sonara.services.library import organize


@dataclass(frozen=True, slots=True)
class Plan:
    audio: AudioFile
    source_root: LibraryRoot
    target_root: LibraryRoot
    source: Path | None  # None in a remote library (no file on this server)
    relative: str  # inside target_root
    unchanged: bool  # already in its place

    @property
    def target(self) -> Path:
        return safe_join(Path(self.target_root.path), self.relative)


def _writable(root: LibraryRoot, role: str) -> None:
    if root.read_only:
        raise Conflict(f"The library “{root.name}” is read-only: Sonara never changes files there.")
    if not root.managed:
        raise Conflict(f"The library “{root.name}” isn't managed: Sonara only arranges files in managed libraries "
                       f"(the {role}).")  # fmt: skip
    if not root.enabled:
        raise Conflict(f"The library “{root.name}” is turned off.")


def template_for(db: Session, root: LibraryRoot, values: dict[str, str] | None = None) -> str:
    """The library's template (or the server default), or the template of the track's main version type."""
    from sonara.services.settings import LibrarySettings, get_group

    cfg = get_group(db, "library", LibrarySettings)
    default = root.organization_template or cfg.organization_template
    return organize.template_for_version(cfg.version_templates, (values or {}).get("version_slug"), default)


def values_for(db: Session, track: Track, audio: AudioFile) -> dict[str, str]:
    from sonara.services.metadata import genres as genre_service

    artists = [a.name for a in track.primary_artists] or [a.name for a in track.display_artists]
    album = track.album
    genres = genre_service.track_genres(db, [track.id]).get(track.id, [])
    return organize.template_values(
        artist=", ".join(artists) or None, album_artist=album.album_artist.name if album else None,
        album=album.title if album else None, title=track.title, year=track.release_year, disc=track.disc_number,
        total_discs=album.total_discs if album else None, track=track.track_number,
        genre=genres[0][0].name if genres else None,
        recording_id=str(track.musicbrainz_recording_id) if track.musicbrainz_recording_id else None,
        codec=audio.codec, bitrate=audio.bitrate_kbps, source=None,
        date_added=track.added_at.date().isoformat() if track.added_at else None,
        versions=organize.version_values(db, track),
    )  # fmt: skip


def plan(db: Session, track: Track, target_root: LibraryRoot | None = None) -> Plan:
    """Where the track's file would go (``target_root`` None: its own library). Nothing changes yet."""
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None or audio.status != "present":
        raise NotFound("The track's audio file is not available.")
    source_root = audio.library_root
    target = target_root or source_root
    _writable(source_root, "file's library")
    _writable(target, "destination")
    from sonara.services.storage import media

    if media.is_remote_root(source_root) or media.is_remote_root(target):
        return _plan_remote(db, track, audio, source_root, target)
    source = safe_join(Path(source_root.path), audio.relative_path)
    if not source.is_file():
        raise Conflict("The file is no longer where the library says it is; scan the library first.")
    values = values_for(db, track, audio)
    relative = organize.render(template_for(db, target, values), values, source.suffix)
    if target.id == source_root.id and relative == audio.relative_path:
        return Plan(audio, source_root, target, source, relative, True)
    relative = organize.unique_path(Path(os.path.realpath(target.path)), relative)
    safe_join(Path(target.path), relative)  # stays inside the destination library
    taken = db.scalar(select(AudioFile.id).where(AudioFile.library_root_id == target.id,
                                                 AudioFile.relative_path == relative, AudioFile.id != audio.id))  # fmt: skip
    if taken is not None:
        raise Conflict(f"The library already lists a file at “{relative}” (a missing file?); scan it first.")
    return Plan(audio, source_root, target, source, relative, False)


def _plan_remote(db: Session, track: Track, audio: AudioFile, source_root: LibraryRoot,
                 target: LibraryRoot) -> Plan:  # fmt: skip
    if target.id != source_root.id:
        raise Conflict("Moving files between a remote library and another library is a storage migration: use "
                       "Settings > Storage > Migrations. Organizing inside one library works here.")  # fmt: skip
    suffix = PurePosixPath(audio.relative_path).suffix
    values = values_for(db, track, audio)
    relative = organize.render(template_for(db, target, values), values, suffix)
    if relative == audio.relative_path:
        return Plan(audio, source_root, target, None, relative, True)
    taken = db.scalar(select(AudioFile.id).where(AudioFile.library_root_id == target.id,
                                                 AudioFile.relative_path == relative, AudioFile.id != audio.id))  # fmt: skip
    if taken is not None:
        raise Conflict(f"The library already lists a file at “{relative}” (a missing file?); scan it first.")
    return Plan(audio, source_root, target, None, relative, False)


def apply(db: Session, plan: Plan) -> str:
    """Move the file as planned and update the catalog. Returns the new relative path.

    The catalog row is changed (and flushed) first, so a database problem stops before any file moves; the file
    then moves, and a failure to move it raises so the caller's transaction rolls the row back."""
    if plan.unchanged:
        return plan.relative
    audio = plan.audio
    from sonara.services.vault import protection

    # Sonara Vault: moves are journaled, so library.organize is only recorded unless an administrator requires more
    operation = protection.guard(db, "library.organize", actor_id=None, origin=protection.current_origin(),
                                 media=[protection.audio_media(db, audio, local=plan.source)],
                                 summary="Moving a file to where the organization template puts it")  # fmt: skip
    if plan.source is None:  # a remote library: copy, verify, switch, then the old object goes
        from sonara.services.storage import media
        from sonara.services.storage.base import StorageError

        try:
            moved = media.move_within(db, audio, plan.relative)
        except StorageError as exc:
            raise Conflict(f"Could not move the file: {exc.message}") from exc
        protection.finish(db, operation.id, status="completed")
        return moved
    target = plan.target
    audio.library_root_id, audio.relative_path = plan.target_root.id, plan.relative
    db.flush()
    try:
        fileops.transfer(plan.source, target, "move", expected=audio.content_hash)
    except (OSError, fileops.TransferError, PathNotAllowed) as exc:
        raise Conflict(f"Could not move the file: {exc}") from exc
    sidecar = plan.source.with_suffix(".lrc")
    if sidecar.is_file() and not target.with_suffix(".lrc").exists():
        # the lyrics are stored in the catalog too; the sidecar is a convenience copy
        with contextlib.suppress(OSError, fileops.TransferError):
            fileops.transfer(sidecar, target.with_suffix(".lrc"), "move")
    protection.finish(db, operation.id, status="completed")
    return plan.relative
