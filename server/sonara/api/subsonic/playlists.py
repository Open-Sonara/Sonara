"""Playlists (B3): ``getPlaylists``, ``getPlaylist``, ``createPlaylist``, ``updatePlaylist``, ``deletePlaylist``.

Sonara's playlist rules decide: the playlists a person can open (theirs, shared with them, visible to everyone),
who may change entries (the owner of a manual playlist and its collaborators; smart, source-managed and snapshot
playlists are read-only), and who may change details or delete (the owner). Creating needs ``playlists.create``.
An app's entry list is the playlist's available songs the person may see, in order (``services/subsonic/playlists``).
"""

from __future__ import annotations

from sqlalchemy import func, select

from sonara.api.subsonic.registry import Payload, method
from sonara.models import User
from sonara.services import playlists as playlist_service
from sonara.services.discovery.smart import ensure_fresh
from sonara.services.subsonic import ids, mappers, visibility
from sonara.services.subsonic import playlists as edits
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import missing, not_authorized, not_found


@method("getPlaylists")
def get_playlists(ctx: Ctx) -> Payload:
    """The caller's playlists, then ones shared with them, then ones visible to everyone. ``username`` (someone
    else) needs ``users.manage`` and lists that person's playlists the caller can open."""
    items = playlist_service.list_playlists(ctx.db, ctx.user)
    username = (ctx.params.str("username") or "").strip()
    if username and username.lower() != ctx.user.username.lower():
        if not ctx.can("users.manage"):
            raise not_authorized("Only administrators can list other people's playlists.")
        owner_id = ctx.db.scalar(select(User.id).where(func.lower(User.username) == username.lower()))
        if owner_id is None:
            raise not_found("User")
        items = [p for p in items if p.owner_id == owner_id]
    return {"playlists": {"playlist": mappers.playlists(ctx, items)}}


@method("getPlaylist")
def get_playlist(ctx: Ctx) -> Payload:
    """A playlist the caller can open, with its entries (a smart playlist is refreshed first when its owner opens
    it, as on the website)."""
    playlist = visibility.get_visible_playlist(ctx, ctx.params.required("id"))
    ensure_fresh(ctx.db, playlist, ctx.user)
    return {"playlist": edits.with_entries(ctx, playlist)}


@method("createPlaylist")
def create_playlist(ctx: Ctx) -> Payload:
    """``name`` creates a private playlist with the ``songId`` songs (``playlists.create``); ``playlistId`` replaces
    the songs of a playlist the caller may edit (and renames it when ``name`` comes too). Returns the playlist with
    its entries."""
    value = ctx.params.str("playlistId")
    name = edits.check_name(ctx.params.str("name") or "")
    songs = ctx.params.list("songId")
    if value:
        playlist = visibility.get_visible_playlist(ctx, value)
        tracks = visibility.get_visible_tracks(ctx, songs)
        playlist = edits.replace_entries(ctx, playlist, tracks, name=name or None)
    else:
        if not name:
            raise missing("name")
        ctx.require("playlists.create")
        tracks = visibility.get_visible_tracks(ctx, songs)
        playlist = playlist_service.create_playlist(ctx.db, ctx.user, name=name)
        if tracks:
            playlist_service.add_tracks(ctx.db, playlist, ctx.user, track_ids=[t.id for t in tracks])
    return {"playlist": edits.with_entries(ctx, playlist)}


@method("updatePlaylist")
def update_playlist(ctx: Ctx) -> Payload:
    """``playlistId``; ``name``, ``comment`` and ``public`` (the owner); ``songIndexToRemove`` (indexes into the list
    ``getPlaylist`` returns, before this change) and ``songIdToAdd`` (appended). ``public=true`` makes it visible to
    everyone signed in; ``public=false`` makes it private, unless it's shared with chosen people (then it stays)."""
    playlist = visibility.get_visible_playlist(ctx, ctx.params.required("playlistId"))
    fields: dict[str, object] = {}
    name = edits.check_name(ctx.params.str("name") or "")
    if name:
        fields["name"] = name
    comment = ctx.params.str("comment")
    if comment is not None:  # sent empty: the description is cleared
        fields["description"] = comment
    if ctx.params.has("public"):
        public = ctx.params.bool("public")
        visibility_now = playlist.visibility
        wanted = "authenticated" if public else ("shared" if visibility_now == "shared" else "private")
        if wanted != visibility_now:
            fields["visibility"] = wanted
    remove = ctx.params.int_list("songIndexToRemove")
    add = visibility.get_visible_tracks(ctx, ctx.params.list("songIdToAdd"))
    if remove or add:
        edits.change_entries(ctx, playlist, remove_indexes=remove, add=add)
    edits.update_details(ctx, playlist, fields)
    return {}


@method("deletePlaylist")
def delete_playlist(ctx: Ctx) -> Payload:
    """Delete a playlist (the owner; not a source-managed one)."""
    playlist_id = ids.parse(ctx.params.required("id"), "Playlist")
    playlist_service.delete_playlist(
        ctx.db, playlist_service.get_editable(ctx.db, playlist_id, ctx.user), actor=ctx.user
    )
    return {}
