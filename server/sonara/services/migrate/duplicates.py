"""Duplicate prevention (builder MI; decisions §7, spec §54.15): one reusable check every category writer calls before
it creates something, and the "duplicate imports prevented" counter.

Contract: :func:`check` answers whether an item already exists through mappings (imported before), checksums,
identifiers, verified fingerprints, existing storage references, equivalent release tracks, existing favorites,
existing events (``listening_event_sources``) and, only when the plan asks, playlist entries. Intentional duplicate
playlist entries are kept; covers, remixes and masterings are never merged; cloud replicas aren't duplicates.

Writers count ``duplicates_prevented`` (``BatchResult``) for every check that says ``duplicate``. A mapping that once
created something keeps answering ``duplicate`` even after a person deleted that row in Sonara: a later run or sync
never brings back what someone removed (the mapping remembers it). For batches, :func:`check_many` answers the
mapping and event checks with one query per 1,000 items.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    AudioFile,
    Favorite,
    FollowedArtist,
    ListeningEventSource,
    MigrationSourceMapping,
    PlaylistEntry,
    RecordingFingerprint,
    UserRating,
)
from sonara.services.migrate import mappings

KINDS = ("track", "file", "favorite", "rating", "follow", "listen", "playlist", "playlist_entry")
VERIFIED_FINGERPRINT = 0.9


@dataclass(slots=True)
class DuplicateCheck:
    duplicate: bool
    # mapping, checksum, identifier, fingerprint, storage, favorite, rating, follow, event, playlist_entry
    reason: str | None = None
    existing_id: uuid.UUID | None = None


NOT_DUPLICATE = DuplicateCheck(False)


def _digest(checksum: str | None) -> bytes | None:
    if not checksum:
        return None
    algorithm, _, value = checksum.partition(":")
    if algorithm.strip().lower() != "sha256" or len(value.strip()) != 64:
        return None
    try:
        return bytes.fromhex(value.strip())
    except ValueError:
        return None


def _by_mapping(m: MigrationSourceMapping | None) -> DuplicateCheck | None:
    """Imported before: the mapping points at what that run created or linked."""
    if m is None or (m.dest_id is None and m.external_recording_id is None):
        return None
    return DuplicateCheck(True, "mapping", m.dest_id or m.external_recording_id)


def check(db: Session, *, kind: str, source_id: uuid.UUID, source_entity_id: str, user_id: uuid.UUID | None = None,
          track_id: uuid.UUID | None = None, checksum: str | None = None, source_user_id: str = "",
          entity_id: uuid.UUID | None = None, entity_type: str = "track", playlist_id: uuid.UUID | None = None,
          dedupe: bool = False, library_root_id: uuid.UUID | None = None,
          relative_path: str | None = None) -> DuplicateCheck:  # fmt: skip
    """Whether creating this ``kind`` (``track``, ``file``, ``favorite``, ``rating``, ``follow``, ``listen``,
    ``playlist``, ``playlist_entry``) would duplicate something Sonara has.

    ``source_user_id`` scopes the mapping lookup (personal data; ``''`` for library entities). ``track_id`` is the
    resolved recording (``identity.resolve``) for tracks, favorites, ratings and playlist entries; ``entity_id`` the
    artist of a follow (or the favorite's album, artist or playlist with ``entity_type``). ``dedupe`` (playlist
    entries only, when the plan asks) treats the same recording already in ``playlist_id`` as a duplicate; otherwise
    intentional duplicates in a playlist are kept. ``library_root_id``/``relative_path`` (a mapped path) find a file
    already registered at that place (a replica in another location is not a duplicate)."""
    if kind not in KINDS:
        raise ValueError(f"unknown duplicate check kind {kind!r}")
    if source_entity_id:
        found = _by_mapping(
            mappings.get(db, source_id, kind, source_entity_id, source_user_id=source_user_id)
        )
        if found is not None:
            return found
    if kind == "listen" and source_entity_id:
        event_id = db.scalar(select(ListeningEventSource.event_id).where(
            ListeningEventSource.source_id == source_id, ListeningEventSource.source_event_id == source_entity_id[:255]))  # fmt: skip
        return DuplicateCheck(True, "event", event_id) if event_id is not None else NOT_DUPLICATE
    if kind in ("track", "file"):
        return _file_like(db, kind, track_id=track_id, checksum=checksum, library_root_id=library_root_id,
                          relative_path=relative_path)  # fmt: skip
    if kind == "favorite":
        target = track_id if entity_type == "track" else entity_id
        if user_id is None or target is None:
            return NOT_DUPLICATE
        found_fav = db.get(Favorite, (user_id, entity_type, target))
        return DuplicateCheck(True, "favorite", target) if found_fav is not None else NOT_DUPLICATE
    if kind == "rating":
        if user_id is None or track_id is None:
            return NOT_DUPLICATE
        return (
            DuplicateCheck(True, "rating", track_id)
            if db.get(UserRating, (user_id, track_id))
            else NOT_DUPLICATE
        )
    if kind == "follow":
        if user_id is None or entity_id is None:
            return NOT_DUPLICATE
        follow_id = db.scalar(select(FollowedArtist.id).where(FollowedArtist.user_id == user_id,
                                                              FollowedArtist.artist_id == entity_id).limit(1))  # fmt: skip
        return DuplicateCheck(True, "follow", follow_id) if follow_id is not None else NOT_DUPLICATE
    if kind == "playlist_entry" and dedupe and playlist_id is not None and track_id is not None:
        entry_id = db.scalar(select(PlaylistEntry.id).where(PlaylistEntry.playlist_id == playlist_id,
                                                            PlaylistEntry.track_id == track_id).limit(1))  # fmt: skip
        return DuplicateCheck(True, "playlist_entry", entry_id) if entry_id is not None else NOT_DUPLICATE
    return NOT_DUPLICATE


def _file_like(db: Session, kind: str, *, track_id: uuid.UUID | None, checksum: str | None,
               library_root_id: uuid.UUID | None, relative_path: str | None) -> DuplicateCheck:  # fmt: skip
    """A recording or file Sonara has: the same bytes (checksum), the file's verified fingerprint, the storage
    reference, or (tracks) the recording identity resolved for it. Never by title: a cover or a remaster is
    another recording."""
    digest = _digest(checksum)
    if digest is not None:
        row = db.execute(select(AudioFile.id, AudioFile.track_id).where(AudioFile.content_hash == digest)
                         .order_by(AudioFile.id).limit(1)).first()  # fmt: skip
        if row is not None:
            return DuplicateCheck(True, "checksum", row.track_id if kind == "track" else row.id)
        fingerprint = db.execute(select(RecordingFingerprint.track_id, RecordingFingerprint.confidence).where(
            RecordingFingerprint.file_sha256 == digest, RecordingFingerprint.track_id.is_not(None)).limit(1)).first()  # fmt: skip
        if (
            fingerprint is not None
            and float(fingerprint.confidence) >= VERIFIED_FINGERPRINT
            and kind == "track"
        ):
            return DuplicateCheck(True, "fingerprint", fingerprint.track_id)
    if library_root_id is not None and relative_path:
        file_id = db.scalar(select(AudioFile.id).where(AudioFile.library_root_id == library_root_id,
                                                       AudioFile.relative_path == relative_path).limit(1))  # fmt: skip
        if file_id is not None:
            return DuplicateCheck(True, "storage", file_id)
    if kind == "track" and track_id is not None:
        return DuplicateCheck(True, "identifier", track_id)
    return NOT_DUPLICATE


def check_many(db: Session, *, kind: str, source_id: uuid.UUID, source_entity_ids: Iterable[str],
               source_user_id: str = "") -> dict[str, DuplicateCheck]:  # fmt: skip
    """The mapping check (and for ``listen``, the event check) for a batch: duplicates only, by source entity id."""
    if kind not in KINDS:
        raise ValueError(f"unknown duplicate check kind {kind!r}")
    ids = [i for i in dict.fromkeys(source_entity_ids) if i]
    out: dict[str, DuplicateCheck] = {}
    for key, m in mappings.get_many(db, source_id, kind, ids, source_user_id=source_user_id).items():
        found = _by_mapping(m)
        if found is not None:
            out[key] = found
    if kind == "listen":
        rest = [i[:255] for i in ids if i not in out]
        for start in range(0, len(rest), 1000):
            for source_event_id, event_id in db.execute(select(ListeningEventSource.source_event_id,
                                                               ListeningEventSource.event_id).where(
                    ListeningEventSource.source_id == source_id,
                    in_values(ListeningEventSource.source_event_id, rest[start : start + 1000]))):  # fmt: skip
                out[source_event_id] = DuplicateCheck(True, "event", event_id)
    return out


__all__ = ["KINDS", "DuplicateCheck", "check", "check_many"]
