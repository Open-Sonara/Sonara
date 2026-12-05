"""Re-keying Collections' (and Sonara Watch's) references when tracks, albums, artists or compositions are merged
(trap T6, WC23).

Duplicate merges (``library.duplicates.merge_track_into``) and the metadata editor's album and artist merges move
references by an explicit list of statements and then delete the source row. These functions are called from those
lists, before the source is deleted, so user-confirmed recording matches, requirements and missing-recording links
survive instead of cascading away. Raw SQL on purpose: merges run in bulk and the ORM isn't loaded here.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

_TRACK = (
    # Recording matches: a reviewed source match wins over an unreviewed one of the target for the same recording;
    # otherwise the target's stays and the source's goes with the source track (cascade).
    "DELETE FROM recording_matches d USING recording_matches s WHERE s.track_id = :s AND d.track_id = :t"
    " AND d.identity_key = s.identity_key AND s.reviewed_at IS NOT NULL AND d.reviewed_at IS NULL",
    "UPDATE recording_matches m SET track_id = :t, updated_at = now() WHERE m.track_id = :s AND NOT EXISTS ("
    " SELECT 1 FROM recording_matches d WHERE d.track_id = :t AND d.identity_key = m.identity_key)",
    # Requirements chosen by hand (identity track:<id>) follow the track unless the collection already has the
    # target; then the source's requirement is the duplicate and goes.
    "DELETE FROM collection_requirements r USING collection_requirements d WHERE r.track_id = :s"
    " AND r.requirement_key = 'track:' || CAST(:s AS text) AND d.collection_id = r.collection_id"
    " AND d.requirement_key = 'track:' || CAST(:t AS text)",
    "UPDATE collection_requirements SET track_id = :t, requirement_key = 'track:' || CAST(:t AS text),"
    " identity_key = 'track:' || CAST(:t AS text) WHERE track_id = :s AND requirement_key = 'track:' || CAST(:s AS text)",
    "UPDATE collection_requirements SET track_id = :t WHERE track_id = :s",
    "UPDATE collection_requirements SET satisfied_track_id = :t WHERE satisfied_track_id = :s",
    "UPDATE missing_recordings SET resolved_track_id = :t WHERE resolved_track_id = :s",
    # Identity keys made from the source track (a missing recording or match keyed track:<source>)
    "UPDATE recording_matches m SET identity_key = 'track:' || CAST(:t AS text) WHERE m.identity_key = 'track:' ||"
    " CAST(:s AS text) AND NOT EXISTS (SELECT 1 FROM recording_matches d WHERE d.identity_key = 'track:' ||"
    " CAST(:t AS text) AND d.track_id = m.track_id)",
    # The target's identity may have changed: the batched reconcile checks it again.
    "UPDATE tracks SET collections_checked_at = NULL WHERE id = :t",
    # Phase 37 (Sonara Watch): change events about the source track
    "UPDATE catalog_change_events SET track_id = :t WHERE track_id = :s",
    "UPDATE watch_video_discoveries SET track_id = :t WHERE track_id = :s",
)
_ALBUM = (
    # An owned album is at most one edition: the target keeps its own; otherwise the source's edition moves.
    "UPDATE release_editions SET album_id = NULL WHERE album_id = :s"
    " AND EXISTS (SELECT 1 FROM release_editions e WHERE e.album_id = :t)",
    "UPDATE release_editions SET album_id = :t WHERE album_id = :s",
    "DELETE FROM release_edition_stats WHERE album_id = :s",
    "UPDATE release_edition_stats SET dirty = true WHERE album_id = :t",
    "UPDATE collections SET album_id = :t WHERE album_id = :s",
    "UPDATE albums SET release_group_id = (SELECT release_group_id FROM albums WHERE id = :s)"
    " WHERE id = :t AND release_group_id IS NULL",
)
_ARTIST = (
    "UPDATE collections SET artist_id = :t WHERE artist_id = :s",
    "UPDATE release_groups SET artist_id = :t WHERE artist_id = :s",
    "UPDATE external_catalog_references SET artist_id = :t WHERE artist_id = :s",
    "UPDATE collection_requirements SET artist_id = :t WHERE artist_id = :s",
    "UPDATE missing_recordings SET artist_id = :t WHERE artist_id = :s",
    # follows of the source keep pointing at the artist (monitoring needs its identity)
    "UPDATE followed_artists SET artist_id = :t WHERE artist_id = :s",
    # Phase 37 (Sonara Watch): change events and monitoring targets (credit roles) about the source artist
    "UPDATE catalog_change_events SET artist_id = :t WHERE artist_id = :s",
    "UPDATE monitoring_targets SET artist_id = :t WHERE artist_id = :s",
    "UPDATE watch_video_discoveries SET artist_id = :t WHERE artist_id = :s",
)
_COMPOSITION = (
    # Phase 37 (Sonara Watch): a person watching both compositions keeps the target's target; a target keyed by the
    # local composition id ("local", "work", <id>) follows it
    "DELETE FROM monitoring_targets s USING monitoring_targets d WHERE s.composition_id = :s AND d.composition_id = :t"
    " AND d.user_id = s.user_id AND d.kind = s.kind",
    "UPDATE monitoring_targets SET composition_id = :t, ref_external_id = CASE WHEN ref_provider = 'local'"
    " THEN CAST(:t AS text) ELSE ref_external_id END WHERE composition_id = :s",
)


def _run(db: Session, statements: tuple[str, ...], source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    params = {"s": source_id, "t": target_id}
    for statement in statements:
        db.execute(text(statement), params)


def on_track_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _TRACK, source_id, target_id)


def on_album_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Album ``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _ALBUM, source_id, target_id)


def on_artist_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Artist ``source`` is about to be merged into ``target`` and deleted."""
    _run(db, _ARTIST, source_id, target_id)


def on_composition_merge(db: Session, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Composition ``source`` is about to be merged into ``target`` and deleted (Sonara Watch's composition
    targets)."""
    _run(db, _COMPOSITION, source_id, target_id)
