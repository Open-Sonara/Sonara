"""Selections: what a migration, replication or integrity check works on (contract §9).

``{"kind": "tracks|albums|artists|playlists|library_roots|locations|all", "ids": [uuid], "filters": {conditions},
"all_files": false}``

* ``tracks``, ``albums``, ``artists`` (primary and featured artists, and album artists) and ``playlists`` resolve to
  each track's primary audio file; with ``all_files`` every present file of those tracks;
* ``library_roots``, ``locations`` (the library on each location) and ``all`` resolve to every present file there.

``filters`` is a condition tree over the storage field catalogue (``routing.FIELDS``), evaluated per file. Missing
files are never selected (there's nothing to copy).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import Album, AudioFile, LibraryRoot, PlaylistEntry, StorageLocation, Track, TrackArtist
from sonara.services.storage import routing

KINDS = ("tracks", "albums", "artists", "playlists", "library_roots", "locations", "all")
MAX_IDS = 10_000
BATCH = 1000


def normalize(raw: Any) -> dict[str, Any]:
    """A validated selection (raises ``ValidationFailed`` with the field that's wrong)."""
    if not isinstance(raw, dict):
        raise ValidationFailed({"selection": ["must be an object"]})
    unknown = set(raw) - {"kind", "ids", "filters", "all_files"}
    if unknown:
        raise ValidationFailed({"selection": [f"unknown keys: {', '.join(sorted(map(str, unknown)))}"]})
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ValidationFailed({"selection.kind": [f"must be one of {', '.join(KINDS)}"]})
    ids_raw = raw.get("ids") or []
    if not isinstance(ids_raw, list) or len(ids_raw) > MAX_IDS:
        raise ValidationFailed({"selection.ids": [f"must be a list of at most {MAX_IDS} ids"]})
    ids = routing.ids_in(ids_raw)
    if len(ids) != len(ids_raw):
        raise ValidationFailed({"selection.ids": ["must be ids"]})
    if kind != "all" and not ids:
        raise ValidationFailed({"selection.ids": ["choose at least one"]})
    filters = raw.get("filters")
    if filters == {}:
        filters = None
    problems = routing.validate_conditions(filters)
    if problems:
        raise ValidationFailed({"selection.filters": problems[:10]})
    return {"kind": kind, "ids": [str(i) for i in dict.fromkeys(ids)], "filters": filters,
            "all_files": bool(raw.get("all_files"))}  # fmt: skip


def _track_ids(kind: str, ids: list[uuid.UUID]) -> Select[Any]:
    if kind == "tracks":
        return select(Track.id).where(Track.id.in_(ids))
    if kind == "albums":
        return select(Track.id).where(Track.album_id.in_(ids))
    if kind == "artists":
        linked = select(TrackArtist.track_id).where(TrackArtist.artist_id.in_(ids),
                                                    TrackArtist.role.in_(("primary", "featured")))  # fmt: skip
        album_artist = (
            select(Track.id).join(Album, Album.id == Track.album_id).where(Album.album_artist_id.in_(ids))
        )
        return select(Track.id).where(or_(Track.id.in_(linked), Track.id.in_(album_artist)))
    return select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id.in_(ids),
                                                PlaylistEntry.track_id.is_not(None))  # fmt: skip


def audio_query(selection: dict[str, Any]) -> Select[Any]:
    """The audio files of a selection before filters (ids, present files only)."""
    kind = selection["kind"]
    ids = routing.ids_in(selection.get("ids") or [])
    if kind in ("tracks", "albums", "artists", "playlists"):
        tracks = _track_ids(kind, ids)
        if selection.get("all_files"):
            stmt = select(AudioFile.id).where(AudioFile.track_id.in_(tracks))
        else:
            primaries = select(Track.primary_audio_file_id).where(Track.id.in_(tracks),
                                                                  Track.primary_audio_file_id.is_not(None))  # fmt: skip
            stmt = select(AudioFile.id).where(AudioFile.id.in_(primaries))
    elif kind == "library_roots":
        stmt = select(AudioFile.id).where(AudioFile.library_root_id.in_(ids))
    elif kind == "locations":
        roots = select(LibraryRoot.id).where(LibraryRoot.storage_location_id.in_(ids))
        stmt = select(AudioFile.id).where(AudioFile.library_root_id.in_(roots))
    else:
        stmt = select(AudioFile.id)
    return stmt.where(AudioFile.status == "present").order_by(AudioFile.id)


def resolve(
    db: Session,
    selection: dict[str, Any],
    *,
    destination: StorageLocation | None = None,
    limit: int | None = None,
) -> list[uuid.UUID]:
    """Audio file ids of a selection, filters applied, in a stable order (at most ``limit``)."""
    ids = list(db.scalars(audio_query(selection)))
    filters = selection.get("filters")
    if not filters:
        return ids[:limit] if limit is not None else ids
    return filter_ids(db, ids, filters, destination=destination, limit=limit)


def filter_ids(
    db: Session, ids: list[uuid.UUID], tree: Any, *, destination: StorageLocation | None = None,
    limit: int | None = None,
) -> list[uuid.UUID]:  # fmt: skip
    """The ids whose files match a condition tree (contexts built in batches, only the fields the tree uses)."""
    evaluator = routing.Evaluator(db)
    wanted = routing.fields_in(tree)
    out: list[uuid.UUID] = []
    for start in range(0, len(ids), BATCH):
        audios = list(db.scalars(select(AudioFile).where(AudioFile.id.in_(ids[start : start + BATCH]))
                                 .order_by(AudioFile.id)))  # fmt: skip
        contexts = routing.contexts_for(db, audios, fields=wanted)
        for audio in audios:
            if evaluator.matches(tree, contexts[audio.id], destination=destination):
                out.append(audio.id)
                if limit is not None and len(out) >= limit:
                    return out
    return out


__all__ = ["KINDS", "audio_query", "filter_ids", "normalize", "resolve"]
