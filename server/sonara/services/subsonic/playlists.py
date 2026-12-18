"""Playlists for Subsonic apps (Phase 39): the entry list apps see, and changes to it through Sonara's playlist
service (its access rules, row lock and version, activity and events).

The entries of a playlist an app sees are its **available songs the person may see, in playlist order** (duplicates
kept). ``getPlaylist`` returns exactly that list, ``updatePlaylist``'s ``songIndexToRemove`` indexes into it, and
``createPlaylist`` with ``playlistId`` replaces it. Slots the app can't see (songs that aren't available, or are hidden
from this person) are never touched by an app.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select

from sonara.models import Playlist, PlaylistEntry, Track
from sonara.services import playlists as playlist_service
from sonara.services.subsonic import mappers
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import invalid, not_authorized

MAX_NAME = 200


def visible_entries(ctx: Ctx, playlist: Playlist) -> list[tuple[uuid.UUID, Track]]:
    """``(entry id, track)`` for the playlist's available songs the person may see, in playlist order."""
    rows = ctx.db.execute(
        select(PlaylistEntry.id, Track)
        .join(Track, Track.id == PlaylistEntry.track_id)  # an ORM entity: the person's restrictions apply
        .where(PlaylistEntry.playlist_id == playlist.id, Track.available.is_(True))
        .order_by(PlaylistEntry.position, PlaylistEntry.id)
    ).all()
    return [(entry_id, track) for entry_id, track in rows]


def with_entries(ctx: Ctx, playlist: Playlist) -> dict[str, Any]:
    """``playlistWithSongs``: the ``Playlist`` shape and its ``entry`` list."""
    out = mappers.playlist(ctx, playlist)
    out["entry"] = mappers.songs(ctx, [track for _, track in visible_entries(ctx, playlist)])
    return out


def check_name(name: str) -> str:
    value = name.strip()
    if len(value) > MAX_NAME:
        raise invalid("name", f"must be at most {MAX_NAME} characters")
    return value


def ensure_entries_changeable(playlist: Playlist) -> None:
    """Snapshots keep the songs they were made with (the service's own refusal doesn't say why)."""
    if playlist.kind == "snapshot":
        raise not_authorized("This playlist is a snapshot: its songs can't be changed.")


def _rename(ctx: Ctx, playlist: Playlist, name: str) -> None:
    if name and name != playlist.name:
        editable = playlist_service.get_editable(ctx.db, playlist.id, ctx.user)
        playlist_service.update_playlist(ctx.db, editable, ctx.user, fields={"name": name})


def replace_entries(ctx: Ctx, playlist: Playlist, tracks: Sequence[Track], *, name: str | None) -> Playlist:
    """``createPlaylist`` with ``playlistId``: the songs the app sees become ``tracks`` (in order). Needs the right
    to add songs and to remove any (the owner of a manual playlist, or a collaborator allowed to remove any song);
    a new name needs the owner."""
    ensure_entries_changeable(playlist)
    locked, rights = playlist_service.get_for_entries(ctx.db, playlist.id, ctx.user, "add")
    if not rights.remove_any:
        raise not_authorized("Replacing this playlist's songs needs the right to remove any song from it.")
    from sonara.services.vault import protection, revisions_playlists

    current = [entry_id for entry_id, _ in visible_entries(ctx, locked)]
    operation = None
    if current:  # Sonara Vault keeps a revision of the songs first (playlist.replace)
        operation = protection.guard(ctx.db, "playlist.replace", actor_id=ctx.user.id, origin=protection.current_origin(),
                                     entities=[("playlist", str(locked.id))],
                                     summary="Replacing a playlist's songs from a Subsonic app")  # fmt: skip
    # one revision before the replacement (Phase 40), not one per step; the guard's revision makes it a no-op
    with revisions_playlists.replacing(ctx.db, locked, ctx.user, "Before an app replaced its songs"):
        if name:
            _rename(ctx, locked, name)
        before = Counter(track.id for _, track in visible_entries(ctx, locked))
        if current:
            playlist_service.remove_entries(ctx.db, locked, current, actor=ctx.user, rights=rights,
                                            change_source=None)  # fmt: skip
        if tracks:
            playlist_service.add_tracks(ctx.db, locked, ctx.user, track_ids=[t.id for t in tracks],
                                        change_source=None)  # fmt: skip
        # apps send the whole list to change one song: the person changed only what differs
        after = Counter(t.id for t in tracks)
        playlist_service.log_changes(ctx.db, ctx.user, locked.id, added=list((after - before).elements()),
                                     removed=list((before - after).elements()))  # fmt: skip
    if operation is not None:
        protection.finish(ctx.db, operation.id, status="completed")
    return locked


def change_entries(
    ctx: Ctx, playlist: Playlist, *, remove_indexes: Sequence[int], add: Sequence[Track]
) -> None:
    """``updatePlaylist``'s ``songIndexToRemove`` (indexes into the list ``getPlaylist`` returns, read before any
    change; out of range → 10) and ``songIdToAdd`` (appended), under the playlist's row lock."""
    ensure_entries_changeable(playlist)
    rights = None
    if remove_indexes:
        playlist, rights = playlist_service.get_for_entries(ctx.db, playlist.id, ctx.user, "remove")
    if add:
        playlist, add_rights = playlist_service.get_for_entries(ctx.db, playlist.id, ctx.user, "add")
        rights = rights or add_rights
    if remove_indexes:
        current = visible_entries(ctx, playlist)
        if any(not 0 <= i < len(current) for i in remove_indexes):
            raise invalid("songIndexToRemove", "is out of range")
        entry_ids = list(dict.fromkeys(current[i][0] for i in remove_indexes))
        playlist_service.remove_entries(ctx.db, playlist, entry_ids, actor=ctx.user, rights=rights)
    if add:
        playlist_service.add_tracks(ctx.db, playlist, ctx.user, track_ids=[t.id for t in add])


def update_details(ctx: Ctx, playlist: Playlist, fields: dict[str, object]) -> None:
    """Name, description and visibility (the owner; visibility alone also on a source-managed playlist, as on the
    website)."""
    if not fields:
        return
    if set(fields) <= {"visibility"}:
        editable = playlist_service.get_shareable(ctx.db, playlist.id, ctx.user)
    else:
        editable = playlist_service.get_editable(ctx.db, playlist.id, ctx.user)
    playlist_service.update_playlist(ctx.db, editable, ctx.user, fields=fields)
