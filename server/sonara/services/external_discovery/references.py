"""External-reference playlist entries and music videos of recordings found outside the library.

A playlist slot can name an **external recording** (something Discover found on a service) instead of a library
track. It is shown as not in the library, with links to the services, and fills in on its own when a matching track
is imported (the same snapshot mechanism imported playlists use: a slot with a title and artist snapshot and no
track, linked once the music arrives).

Music videos of external recordings come from MusicBrainz: the YouTube videos its editors link to the recording
(by its MusicBrainz id when a source named one, else by ISRC). Nothing is guessed from a search.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import ExternalRecording, ExternalRecordingIdentifier, Playlist, PlaylistEntry, User
from sonara.services import service_keys

logger = logging.getLogger(__name__)
MB_ID_PROVIDERS = ("musicbrainz", "listenbrainz")  # both name recordings by their MusicBrainz id


def add(db: Session, playlist: Playlist, user: User, recording_id: uuid.UUID, *,
        before_entry_id: uuid.UUID | None = None, after_entry_id: uuid.UUID | None = None) -> PlaylistEntry:  # fmt: skip
    """Add an external recording to a playlist (the library track instead when the library has it)."""
    from sonara.core.ordering import keys_after
    from sonara.services import playlists as svc
    from sonara.services.external_discovery import engine

    svc.ensure_manual(playlist)
    rec = db.get(ExternalRecording, recording_id)
    if rec is None:
        raise NotFound("Recording not found.")
    if playlist.entry_count + 1 > svc.MAX_ENTRIES:
        raise ValidationFailed({"recording_id": [f"a playlist can hold at most {svc.MAX_ENTRIES} tracks"]})
    if db.scalar(select(PlaylistEntry.id).where(PlaylistEntry.playlist_id == playlist.id,
                                                PlaylistEntry.external_recording_id == rec.id).limit(1)):  # fmt: skip
        raise Conflict("It is already in this playlist.")
    local = rec.local_track_id or engine.match_local(db, rec)
    low, high = svc._neighbors(db, playlist, before=before_entry_id, after=after_entry_id)
    artists = ", ".join(rec.artists)[:500] or None
    entry = PlaylistEntry(playlist_id=playlist.id, track_id=local, position=keys_after(low, 1, before=high)[0],
                          added_by_id=user.id, title_snapshot=rec.title[:500], artist_snapshot=artists,
                          external_recording_id=rec.id)  # fmt: skip
    db.add(entry)
    db.flush()
    svc._touch(db, playlist)
    svc.log_changes(db, user, playlist.id, added=[local])
    svc.record_activity(db, playlist, user, "tracks_added", {"count": 1, "tracks": [{"title": rec.title, "artist": artists}]},
                        merge=True)  # fmt: skip
    svc._tell_owner(db, playlist, user, "added", 1)
    return entry


def outs(db: Session, entries: list[PlaylistEntry]) -> dict[uuid.UUID, dict[str, Any]]:
    """What a playlist shows for slots that name an external recording not in the library yet."""
    from sonara.services.external_discovery import engine

    ids = [e.external_recording_id for e in entries if e.external_recording_id and e.track_id is None]
    if not ids:
        return {}
    rows = {r.id: r for r in db.scalars(select(ExternalRecording).where(ExternalRecording.id.in_(ids)))}
    found = engine.links(db, list(rows))
    return {r.id: {"recording_id": r.id, "title": r.title, "artists": list(r.artists), "album": r.album,
                   "artwork_url": r.artwork_url, "preview_url": r.preview_url,
                   "links": [link for link in found.get(r.id, []) if link["url"]]} for r in rows.values()}  # fmt: skip


# --- music videos ----------------------------------------------------------------------------------------------


def _mb_ids(db: Session, rec: ExternalRecording) -> list[str]:
    return [
        i.external_id
        for i in db.scalars(select(ExternalRecordingIdentifier).where(
            ExternalRecordingIdentifier.recording_id == rec.id, ExternalRecordingIdentifier.provider.in_(MB_ID_PROVIDERS)))
        if len(i.external_id) == 36
    ]  # fmt: skip


def can_find_video(db: Session, rec: ExternalRecording, mb_off: bool) -> bool:
    """Whether MusicBrainz can be asked for this recording's music video (it has an ISRC or a MusicBrainz id)."""
    return not mb_off and (bool(rec.isrc) or bool(_mb_ids(db, rec)))


def videos(db: Session, rec: ExternalRecording) -> tuple[list[dict[str, str]], str | None]:
    """The YouTube videos MusicBrainz links to this recording, and why there are none when there are none."""
    from sonara.providers.metadata import musicbrainz as mb
    from sonara.services.providers import disabled

    if "musicbrainz" in disabled(db):
        return [], "MusicBrainz is turned off, so Sonara can't look up music videos."
    contact = service_keys.get("musicbrainz_contact")
    ids = _mb_ids(db, rec)
    try:
        if not ids and rec.isrc:
            ids = [r.id for r in mb.lookup_isrc(rec.isrc, contact=contact)][:3]
        if not ids:
            return [], "MusicBrainz doesn't know this recording."
        found: list[str] = []
        for recording_id in ids[:3]:
            for video_id in mb.youtube_videos(recording_id, contact=contact, limit=3):
                if video_id not in found:
                    found.append(video_id)
    except mb.MusicBrainzError as exc:
        return [], f"MusicBrainz couldn't be reached ({exc})."
    if not found:
        return [], "MusicBrainz links no music video to this recording."
    return [{"source": "youtube", "video_id": v, "url": f"https://www.youtube.com/watch?v={v}",
             "embed_url": f"https://www.youtube-nocookie.com/embed/{v}"} for v in found[:3]], None  # fmt: skip
