"""Re-keying Sonara Quality's references when tracks, albums, artists or genres are merged (QM28).

Duplicate merges (``library.duplicates.merge_track_into``), the metadata editor's album and artist merges and genre
merges move references by explicit statements and then delete the source row. These functions are called from
those places, before the source is deleted, so quality status flags, the watchlist, candidates (permanent rejections
above all), history, jobs, integrity checks, backups and profile assignments follow the surviving row instead of
cascading away. Audio files themselves are moved by the merge (retired ones too), so file-level rows
(``audio_analysis_results``, ``audio_backups.audio_file_id`` …) need nothing. Raw SQL on purpose, like
``collections/merges.py``.

The source track's preferred file pin is not carried over: the merge decides which track survives and its own
ranking (or pin) decides its primary file.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

_TRACK = (
    # status: the source's row (its flags: accepted permanently, pinned mastering, monitoring) moves when the target
    # has none; either way the target is assessed again (its files changed)
    "UPDATE recording_quality_status SET track_id = :t, dirty = true WHERE track_id = :s"
    " AND NOT EXISTS (SELECT 1 FROM recording_quality_status WHERE track_id = :t)",
    "UPDATE recording_quality_status SET dirty = true WHERE track_id = :t",
    # watchlist: one active entry per track; the source's stops when the target already has one, the rest moves
    "UPDATE quality_watchlist SET status = 'stopped', stopped_reason = 'merged', updated_at = now()"
    " WHERE track_id = :s AND status IN ('active', 'paused') AND EXISTS ("
    " SELECT 1 FROM quality_watchlist WHERE track_id = :t AND status IN ('active', 'paused'))",
    "UPDATE quality_watchlist SET track_id = :t WHERE track_id = :s",
    # candidates: a permanent rejection of the source wins over the target's open candidate for the same source;
    # the rest moves unless the target has the same source already (then the source's goes with the source track)
    "DELETE FROM quality_upgrade_candidates d USING quality_upgrade_candidates s WHERE s.track_id = :s"
    " AND d.track_id = :t AND d.source_key = s.source_key AND s.rejected_permanently AND NOT d.rejected_permanently",
    "UPDATE quality_upgrade_candidates c SET track_id = :t, updated_at = now() WHERE c.track_id = :s AND NOT EXISTS ("
    " SELECT 1 FROM quality_upgrade_candidates d WHERE d.track_id = :t AND d.source_key = c.source_key)",
    # a candidate that was a file of the source is now a file of the track itself
    "UPDATE quality_upgrade_candidates SET related_track_id = NULL WHERE related_track_id = :s AND track_id = :t",
    "UPDATE quality_upgrade_candidates SET related_track_id = :t WHERE related_track_id = :s",
    # durable records follow the recording
    "UPDATE quality_history SET track_id = :t WHERE track_id = :s",
    "UPDATE quality_jobs SET track_id = :t WHERE track_id = :s",
    "UPDATE audio_integrity_checks SET track_id = :t WHERE track_id = :s",
    "UPDATE audio_backups SET track_id = :t WHERE track_id = :s",
    # a profile assigned to the track: the target's own wins
    "DELETE FROM quality_profile_assignments WHERE target_kind = 'track' AND target_id = :s AND EXISTS ("
    " SELECT 1 FROM quality_profile_assignments WHERE target_kind = 'track' AND target_id = :t)",
    "UPDATE quality_profile_assignments SET target_id = :t WHERE target_kind = 'track' AND target_id = :s",
)


# a profile assigned to the album, artist or genre (:k): the target's own wins
_ASSIGNMENTS = (
    "DELETE FROM quality_profile_assignments WHERE target_kind = :k AND target_id = :s AND EXISTS ("
    " SELECT 1 FROM quality_profile_assignments WHERE target_kind = :k AND target_id = :t)",
    "UPDATE quality_profile_assignments SET target_id = :t WHERE target_kind = :k AND target_id = :s",
)
# When either side had a profile assigned, the recordings of both (the callers may already have moved the links to
# the target) may now resolve to another profile: assessed again. Nothing to do when neither had one.
_ALBUM = (
    *_ASSIGNMENTS,
    "UPDATE recording_quality_status SET dirty = true WHERE track_id IN (SELECT id FROM tracks WHERE album_id IN"
    " (:s, :t)) AND EXISTS (SELECT 1 FROM quality_profile_assignments WHERE target_kind = :k AND target_id = :t)",
)
_ARTIST = (
    *_ASSIGNMENTS,
    "UPDATE recording_quality_status SET dirty = true WHERE track_id IN (SELECT track_id FROM track_artists WHERE"
    " artist_id IN (:s, :t)) AND EXISTS (SELECT 1 FROM quality_profile_assignments WHERE target_kind = :k"
    " AND target_id = :t)",
)
_GENRE = (
    *_ASSIGNMENTS,
    "UPDATE recording_quality_status SET dirty = true WHERE track_id IN (SELECT track_id FROM track_genres WHERE"
    " genre_id IN (:s, :t)) AND EXISTS (SELECT 1 FROM quality_profile_assignments WHERE target_kind = :k"
    " AND target_id = :t)",
)


def _run(db: Session, statements: tuple[str, ...], source_id: uuid.UUID, target_id: uuid.UUID,
         kind: str = "track") -> None:  # fmt: skip
    params = {"s": source_id, "t": target_id, "k": kind}
    for statement in statements:
        db.execute(text(statement), params)


def on_track_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Track ``source`` is about to be merged into ``target`` and deleted (its files already moved)."""
    _run(db, _TRACK, source_id, target_id)


def on_album_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Album ``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _ALBUM, source_id, target_id, "album")


def on_artist_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Artist ``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _ARTIST, source_id, target_id, "artist")


def on_genre_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Genre ``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _GENRE, source_id, target_id, "genre")


__all__ = ["on_album_merge", "on_artist_merge", "on_genre_merge", "on_track_merge"]
