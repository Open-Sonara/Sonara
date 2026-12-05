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

Mutations of one track serialize on ``base.track_key(track_id)`` (a ``quality_jobs.job_key``). Never write to
read-only roots (keep both only there, QM27); never delete audio by default.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import AudioBackup, AudioFile, QualityJob, Track, User


def list_assets(
    db: Session, user: User, track_id: uuid.UUID, *, include_retired: bool = True
) -> list[dict[str, Any]]:
    """The track's assets for ``GET /tracks/{id}/audio-files``: id, status, preferred/primary flags,
    ``FileFacts.summary()``, integrity, authenticity, copies (location names, never paths) and backups."""
    not_built("Quality assets")


def attach_file(db: Session, track: Track, staged: Path, *, job: QualityJob | None = None,
                user: User | None = None) -> AudioFile:  # fmt: skip
    """Move a verified staged file into the library next to the track's current asset and catalogue it as a new asset
    of ``track``; history ``asset_attached``."""
    not_built("Quality assets")


def promote(db: Session, track: Track, audio: AudioFile, *, job: QualityJob | None = None,
            user: User | None = None) -> None:  # fmt: skip
    """Make ``audio`` the preferred asset (pin + ``refresh_availability``), ``metadata_authority`` false; emits
    ``quality.preferred_changed``; history ``asset_replaced``."""
    not_built("Quality assets")


def set_preferred(db: Session, user: User, track_id: uuid.UUID, audio_file_id: uuid.UUID | None) -> Track:
    """A person chooses the preferred asset (``PUT /tracks/{id}/preferred-audio-file``; None clears the pin and lets
    the ranking decide). The route requires ``quality.manage`` (tracks are shared). Only present, non-retired assets
    of the track; history ``preference_changed``; ``quality.preferred_changed``."""
    not_built("Quality assets")


def retire(db: Session, audio: AudioFile, *, superseded_by: AudioFile | None, backup: AudioBackup | None,
           job: QualityJob | None = None) -> None:  # fmt: skip
    """Retire an asset whose bytes are safe in ``backup`` (verified) — or, only under ``replace_without_backup`` when
    allowed, with ``backup`` None; history ``asset_retired``."""
    not_built("Quality assets")


def restore(
    db: Session, audio: AudioFile, *, job: QualityJob | None = None, user: User | None = None
) -> AudioFile:
    """Bring a retired asset back from its backup (copy back, status ``present``, ``relative_path`` restored); history
    ``asset_restored``."""
    not_built("Quality assets")


__all__ = ["attach_file", "list_assets", "promote", "restore", "retire", "set_preferred"]
