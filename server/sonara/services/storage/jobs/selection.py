"""Selections: what a migration, replication or integrity check works on (contract §9).

``{"kind": "tracks|albums|artists|playlists|collections|library_roots|locations|all", "ids": [uuid],
"filters": {conditions}, "all_files": false, "media": ["audio"], "variants": false}``

* ``tracks``, ``albums``, ``artists`` (primary and featured artists, and album artists) and ``playlists`` resolve to
  each track's primary audio file; with ``all_files`` every present file of those tracks;
* ``collections`` (Phase 35, Sonara Collections) resolve to their owned recordings: the tracks that satisfy their
  eligible requirements (``services/collections/storage.member_tracks``), like ``tracks``; a recording in several
  collections is selected once;
* ``library_roots``, ``locations`` (the library on each location) and ``all`` resolve to every present file there.

``filters`` is a condition tree over the storage field catalogue (``routing.FIELDS``), evaluated per file. Missing
files are never selected (there's nothing to copy).

Phase 34: ``media`` says what is selected: ``audio`` (the default), ``video`` (music videos with a file) or both.
Videos of ``tracks``, ``albums``, ``artists``, ``playlists`` and ``collections`` are the confirmed videos of those
tracks;
``locations`` are the video files kept on those locations; ``all`` is every video file; ``library_roots`` hold no
videos. With ``filters``, videos are those of the tracks whose audio matches. ``variants`` adds the stored
streaming variants of the selected audio files (when this server has them, ``services.storage.variants``). Both keys
are left out of a normalized selection while they have their default values.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import (
    Album,
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    PlaylistEntry,
    StorageLocation,
    Track,
    TrackArtist,
    TrackVideoLink,
    VideoFile,
)
from sonara.services.storage import routing

KINDS = ("tracks", "albums", "artists", "playlists", "collections", "library_roots", "locations", "all")
TRACK_KINDS = ("tracks", "albums", "artists", "playlists", "collections")
MEDIA = ("audio", "video")
MAX_IDS = 10_000
BATCH = 1000


def normalize(raw: Any) -> dict[str, Any]:
    """A validated selection (raises ``ValidationFailed`` with the field that's wrong)."""
    if not isinstance(raw, dict):
        raise ValidationFailed({"selection": ["must be an object"]})
    unknown = set(raw) - {"kind", "ids", "filters", "all_files", "media", "variants"}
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
    media = raw.get("media", ["audio"])
    if (not isinstance(media, list) or not media or len(media) > len(MEDIA)
            or any(m not in MEDIA for m in media)):  # fmt: skip
        raise ValidationFailed({"selection.media": ["must list audio, video or both"]})
    if not isinstance(raw.get("variants", False), bool):
        raise ValidationFailed({"selection.variants": ["must be true or false"]})
    out: dict[str, Any] = {"kind": kind, "ids": [str(i) for i in dict.fromkeys(ids)], "filters": filters,
                           "all_files": bool(raw.get("all_files"))}  # fmt: skip
    media = [m for m in MEDIA if m in media]
    if media != ["audio"]:
        out["media"] = media
    if raw.get("variants"):
        out["variants"] = True
    return out


def media_of(selection: dict[str, Any]) -> list[str]:
    """What a selection holds: ``audio``, ``video`` or both."""
    media = selection.get("media") or ["audio"]
    return [m for m in MEDIA if m in media]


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
    if kind == "collections":  # Phase 35: a collection's owned recordings
        from sonara.services.collections.storage import member_tracks

        return member_tracks(ids)
    return select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id.in_(ids),
                                                PlaylistEntry.track_id.is_not(None))  # fmt: skip


def audio_query(selection: dict[str, Any]) -> Select[Any]:
    """The audio files of a selection before filters (ids, present files only)."""
    kind = selection["kind"]
    ids = routing.ids_in(selection.get("ids") or [])
    if kind in TRACK_KINDS:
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
    """Audio file ids of a selection, filters applied, in a stable order (at most ``limit``). A selection of
    videos only has no audio files."""
    if "audio" not in media_of(selection) and not selection.get("variants"):
        return []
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


def video_ids(db: Session, selection: dict[str, Any], *, matched_audio: list[uuid.UUID] | None = None
              ) -> list[uuid.UUID]:  # fmt: skip
    """Video file ids (present files) of a selection that includes videos (see the module docstring).
    ``matched_audio``: the audio files its filters matched (videos then follow those tracks)."""
    if "video" not in media_of(selection):
        return []
    kind = selection["kind"]
    ids = routing.ids_in(selection.get("ids") or [])
    stmt = select(VideoFile.id).where(VideoFile.status == "present")
    if selection.get("filters"):
        tracks = select(AudioFile.track_id).where(
            AudioFile.id.in_(matched_audio or []), AudioFile.track_id.is_not(None)
        )
        videos = select(TrackVideoLink.video_id).where(TrackVideoLink.track_id.in_(tracks),
                                                       TrackVideoLink.status == "confirmed")  # fmt: skip
        stmt = stmt.where(VideoFile.video_id.in_(videos))
        if kind == "locations":
            stmt = stmt.where(VideoFile.storage_location_id.in_(ids))
    elif kind in TRACK_KINDS:
        videos = select(TrackVideoLink.video_id).where(TrackVideoLink.track_id.in_(_track_ids(kind, ids)),
                                                       TrackVideoLink.status == "confirmed")  # fmt: skip
        stmt = stmt.where(VideoFile.video_id.in_(videos))
    elif kind == "locations":
        stmt = stmt.where(VideoFile.storage_location_id.in_(ids))
    elif kind == "library_roots":
        return []
    return list(db.scalars(stmt.order_by(VideoFile.id)))


def variant_ids(db: Session, selection: dict[str, Any], audio_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """Ids of the stored streaming variants of ``audio_ids`` (``selection.variants``), those with a present copy to
    copy from. Only current variants of files that weren't retired (Phase 36: replication never copies an outdated
    variant). Empty when this server has no streaming variants."""
    if not selection.get("variants") or not audio_ids:
        return []
    from sonara.models import AudioFile, AudioVariant
    from sonara.services.storage import variants as stored

    out: list[uuid.UUID] = []
    profiles: dict[str, Any] = {}
    for start in range(0, len(audio_ids), BATCH):
        with_copy = select(MediaAssetLocation.asset_id).where(
            MediaAssetLocation.asset_type == "variant", MediaAssetLocation.state == "present"
        )
        rows = db.execute(select(AudioVariant, AudioFile).join(AudioFile, AudioFile.id == AudioVariant.audio_file_id)
                          .where(AudioVariant.audio_file_id.in_(audio_ids[start : start + BATCH]),
                                 AudioVariant.state == "present", AudioFile.status != "retired",
                                 AudioVariant.id.in_(with_copy))).all()  # fmt: skip
        for variant, audio in rows:
            if variant.profile_key not in profiles:
                profiles[variant.profile_key] = stored.profile(db, variant.profile_key)
            if stored.is_current(variant, audio, profiles[variant.profile_key]):
                out.append(variant.id)
    return list(dict.fromkeys(out))


__all__ = [
    "KINDS",
    "MEDIA",
    "audio_query",
    "filter_ids",
    "media_of",
    "normalize",
    "resolve",
    "variant_ids",
    "video_ids",
]
