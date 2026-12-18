"""Playlist actions: create, add and remove tracks, refresh a smart playlist, duplicate, export, folders and covers.

Every action calls the playlist service exactly as the API routes do (``api/v1/playlists.py``, ``api/v1/smart.py``),
as the person the workflow acts for (:func:`_common.person`): personal and shared workflows only touch their
owner's playlists, or playlists the owner may edit as a collaborator; system workflows name the person.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from sonara.core.config import get_settings
from sonara.core.paths import safe_join, sanitize_component
from sonara.models import Artwork, AudioFile, Playlist, PlaylistEntry, PlaylistFolder, Track, User
from sonara.services.flow import expr
from sonara.services.flow.entities import Entities, as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes import _common as common

if TYPE_CHECKING:
    from sonara.services.flow.runtime import RunContext

GROUP = "Playlists"
EMITS = ("playlist.created", "playlist.updated")
VISIBILITY = (Option("private", "Only me"), Option("shared", "People I share it with"),
              Option("authenticated", "Everyone on this server"))  # fmt: skip
PLAYLIST = Field("playlist_id", "Playlist", "playlist", required=True)
TRACKS = Field("track_id", "Track(s)", "track", required=True, default="{{trigger.track.id}}",
               help="One track, or a list of tracks from an earlier step ({{nodes.<id>.items}}).")  # fmt: skip
EXPORT_FORMATS = (Option("m3u8", "M3U8 playlist"), Option("json", "JSON"), Option("csv", "CSV"))
EXPORT_PATHS = (Option("url", "Stream links"), Option("relative", "Paths inside the library"),
                Option("absolute", "Full file paths on the server"))  # fmt: skip
# exports larger than this are only written to the file, not copied into the step output
INLINE_EXPORT_BYTES = 64 * 1024


def export_dir() -> Path:
    """Where workflow exports are written: ``<data dir>/exports/playlists/<user id>/``."""
    return get_settings().data_dir / "exports" / "playlists"


# --- helpers --------------------------------------------------------------------------------------------------


def visible_track(ctx: RunContext, user: User, value: Any) -> Track:
    """A track as ``user`` sees it (the owner in personal workflows, the chosen person in system ones)."""
    if not ctx.is_system:
        return common.track(ctx, value)
    track_id = as_uuid(value)
    if track_id is None:
        raise StepError("config_invalid", "Choose a track.", retry=False)
    if Entities(ctx.db, user).get("track", track_id) is None:
        raise StepError("not_found", "The track doesn't exist, or that person can't see it.", retry=False)
    found = ctx.db.get(Track, track_id)
    assert found is not None
    return found


def visible_track_ids(ctx: RunContext, user: User, value: Any) -> list[uuid.UUID]:
    found = [visible_track(ctx, user, t).id for t in common.ids(value, what="tracks")]
    if not found:
        raise StepError("config_invalid", "Choose at least one track.", retry=False)
    return found


def _playlist_id(config: dict[str, Any], key: str = "playlist_id") -> uuid.UUID:
    playlist_id = as_uuid(config.get(key))
    if playlist_id is None:
        raise StepError("config_invalid", "Choose a playlist.", retry=False)
    return playlist_id


def _playlist_name(ctx: RunContext, user: User, value: Any) -> str:
    """The playlist's name for dry-run sentences, only when ``user`` may open it."""
    from sonara.services import playlists

    playlist_id = as_uuid(value)
    playlist = ctx.db.get(Playlist, playlist_id) if playlist_id else None
    if playlist is None or not playlists.can_view(ctx.db, playlist, user):
        return "the playlist"
    return common.quote(playlist.name)


def _tracks_phrase(ctx: RunContext, user: User, value: Any) -> str:
    try:
        found = common.ids(value, what="tracks")
    except StepError:
        return "the tracks"
    if len(found) == 1:
        entity = Entities(ctx.db, user) if ctx.is_system else ctx.eval_ctx.entities
        track = entity.get("track", found[0]) if entity is not None else None
        return common.quote(track.get("title")) if track else "the track"
    return f"{len(found)} tracks"


def _text(config: dict[str, Any], key: str) -> str:
    return expr.to_text(config.get(key)).strip()


class _PlaylistAction(NodeType):
    category = "action"
    group = GROUP
    permission = "playlists.create"
    emits: tuple[str, ...] = EMITS
    idempotent = True  # every change is written in the step's own transaction

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return common.check_person(config, scope)


# --- actions --------------------------------------------------------------------------------------------------


@node
class CreatePlaylist(_PlaylistAction):
    type = "action.playlist.create"
    label = "Create playlist"
    description = "Creates a playlist (in a folder, optionally with tracks). Can reuse a playlist of yours with the " \
                  "same name instead of making another."  # fmt: skip
    icon = "list-plus"
    emits = (*EMITS, "playlist.track_added")
    fields = (
        Field("name", "Name", "template", required=True, placeholder="Discoveries for {{user.name}}"),
        Field("description", "Description", "textarea"),
        Field("folder_id", "Folder", "playlist_folder"),
        Field("folder_name", "Or a folder by name", "template",
              help="Found (regardless of case) among your top-level folders, or created."),
        Field("visibility", "Who can see it", "select", default="private", options=VISIBILITY, expressions=False),
        Field("track_ids", "Tracks to add", "template", help="Optional: a track or a list of tracks."),
        Field("reuse", "Reuse a playlist with this name", "boolean", default=False, expressions=False,
              help="When one of your playlists in that folder already has this name, use it instead."),
        common.AS_USER,
    )  # fmt: skip
    produces = (Produced("playlist_id", "text", "Playlist"), Produced("name", "text", "Name"),
                Produced("created", "boolean", "Created"), Produced("added", "number", "Tracks added"))  # fmt: skip

    def _folder(self, ctx: RunContext, user: User, config: dict[str, Any]) -> uuid.UUID | None:
        from sonara.services import playlists

        folder_id = as_uuid(config.get("folder_id")) if config.get("folder_id") else None
        name = _text(config, "folder_name")
        with common.service_errors():
            return playlists.folder_for(ctx.db, user, folder_id=folder_id, folder_name=name or None)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = common.person(ctx, config, permission=self.permission)
        where = ""
        if _text(config, "folder_name"):
            where = f" in the folder {common.quote(_text(config, 'folder_name'))}"
        elif config.get("folder_id"):
            folder = ctx.db.get(PlaylistFolder, as_uuid(config.get("folder_id")))
            if folder is not None and folder.owner_id == user.id:
                where = f" in the folder {common.quote(folder.name)}"
        extra = ""
        if config.get("track_ids"):
            extra = f" with {_tracks_phrase(ctx, user, config.get('track_ids'))}"
        reuse = " (or reuse the one with that name)" if config.get("reuse") else ""
        return f"Create the playlist {common.quote(_text(config, 'name'))}{where}{extra}{reuse}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import playlists

        user = common.person(ctx, config, permission=self.permission)
        name = _text(config, "name")
        folder_id = self._folder(ctx, user, config)
        track_ids = visible_track_ids(ctx, user, config.get("track_ids")) if config.get("track_ids") else []
        playlist = None
        if config.get("reuse"):
            in_folder = Playlist.folder_id.is_(None) if folder_id is None else Playlist.folder_id == folder_id
            playlist = ctx.db.scalar(
                select(Playlist)
                .where(Playlist.owner_id == user.id, in_folder, func.lower(Playlist.name) == name.lower(),
                       Playlist.kind.in_(playlists.MANUAL_KINDS))
                .order_by(Playlist.created_at)
                .limit(1)
            )  # fmt: skip
        created = playlist is None
        with common.service_errors():
            if playlist is None:
                playlist = playlists.create_playlist(ctx.db, user, name=name, description=_text(config, "description"),
                                                     folder_id=folder_id,
                                                     visibility=str(config.get("visibility") or "private"))  # fmt: skip
            added = 0
            if track_ids:
                result = playlists.add_tracks(
                    ctx.db,
                    playlist,
                    user,
                    track_ids=track_ids,
                    skip_duplicates=not created,
                    change_source="job",
                )
                added = result.added
        return NodeResult(output={"playlist_id": str(playlist.id), "name": playlist.name, "created": created,
                                  "added": added})  # fmt: skip


@node
class AddToPlaylist(_PlaylistAction):
    type = "action.playlist.add_track"
    label = "Add to playlist"
    description = "Adds the track (or a list of tracks) to a playlist, skipping tracks already in it unless you " \
                  "allow duplicates."  # fmt: skip
    icon = "list-plus"
    emits = (*EMITS, "playlist.track_added")
    fields = (
        PLAYLIST,
        TRACKS,
        Field(
            "skip_duplicates",
            "Skip tracks already in the playlist",
            "boolean",
            default=True,
            expressions=False,
        ),
        common.AS_USER,
    )
    produces = (Produced("added", "number", "Tracks added"), Produced("skipped", "number", "Already there"),
                Produced("entry_ids", "list", "New entries"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = common.person(ctx, config, permission=self.permission)
        return f"Add {_tracks_phrase(ctx, user, config.get('track_id'))} to " \
               f"{_playlist_name(ctx, user, config.get('playlist_id'))}"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import playlists

        user = common.person(ctx, config, permission=self.permission)
        track_ids = visible_track_ids(ctx, user, config.get("track_id"))
        with common.service_errors():
            playlist, _ = playlists.get_for_entries(ctx.db, _playlist_id(config), user, "add")
            result = playlists.add_tracks(ctx.db, playlist, user, track_ids=track_ids,
                                          skip_duplicates=config.get("skip_duplicates") is not False,
                                          change_source="job")  # fmt: skip
        return NodeResult(output={"added": result.added, "skipped": result.skipped_duplicates,
                                  "entry_ids": [str(e) for e in result.entry_ids]})  # fmt: skip


@node
class RemoveFromPlaylist(_PlaylistAction):
    type = "action.playlist.remove_track"
    label = "Remove from playlist"
    description = (
        "Removes every entry of the track (or tracks) from a playlist. The tracks stay in the library."
    )
    icon = "list-minus"
    fields = (PLAYLIST, TRACKS, common.AS_USER)
    produces = (Produced("removed", "number", "Entries removed"),)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = common.person(ctx, config, permission=self.permission)
        return f"Remove {_tracks_phrase(ctx, user, config.get('track_id'))} from " \
               f"{_playlist_name(ctx, user, config.get('playlist_id'))}"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import playlists

        user = common.person(ctx, config, permission=self.permission)
        track_ids = common.ids(config.get("track_id"), what="tracks")
        if not track_ids:
            raise StepError("config_invalid", "Choose at least one track.", retry=False)
        with common.service_errors():
            playlist, rights = playlists.get_for_entries(ctx.db, _playlist_id(config), user, "remove")
            entry_ids = list(ctx.db.scalars(select(PlaylistEntry.id).where(
                PlaylistEntry.playlist_id == playlist.id, PlaylistEntry.track_id.in_(track_ids))))  # fmt: skip
            removed = playlists.remove_entries(ctx.db, playlist, entry_ids, actor=user, rights=rights,
                                               change_source="job") if entry_ids else 0  # fmt: skip
        return NodeResult(output={"removed": removed})


@node
class RefreshSmartPlaylist(_PlaylistAction):
    type = "action.playlist.refresh_smart"
    label = "Refresh smart playlist"
    description = "Re-evaluates a smart playlist's rules now (only your own smart playlists)."
    icon = "refresh-cw"
    fields = (Field("playlist_id", "Smart playlist", "playlist", required=True), common.AS_USER)
    produces = (Produced("changed", "boolean", "Entries changed"), Produced("matched", "number", "Matching tracks"),
                Produced("error", "text", "Rule problem"))  # fmt: skip
    emits = ("playlist.updated",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = common.person(ctx, config, permission=self.permission)
        return f"Refresh the smart playlist {_playlist_name(ctx, user, config.get('playlist_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.discovery import smart

        user = common.person(ctx, config, permission=self.permission)
        with common.service_errors():
            playlist, sp = smart.get_own(ctx.db, user, _playlist_id(config))
            changed = smart.refresh(ctx.db, playlist, sp)
        return NodeResult(output={"changed": changed, "matched": sp.matched, "error": sp.error})


@node
class DuplicatePlaylist(_PlaylistAction):
    type = "action.playlist.duplicate"
    label = "Duplicate playlist"
    description = "Copies a playlist you can open into a new playlist of yours."
    icon = "copy"
    fields = (
        PLAYLIST,
        Field("name", "Name of the copy", "template", placeholder="Default: “<name> (copy)”"),
        common.AS_USER,
    )
    produces = (Produced("playlist_id", "text", "New playlist"), Produced("name", "text", "Name"),
                Produced("entries", "number", "Entries"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = common.person(ctx, config, permission=self.permission)
        name = _text(config, "name")
        return f"Duplicate {_playlist_name(ctx, user, config.get('playlist_id'))}" + \
            (f" as {common.quote(name)}" if name else "")  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import playlists

        user = common.person(ctx, config, permission=self.permission)
        with common.service_errors():
            source = playlists.get_visible(ctx.db, _playlist_id(config), user)
            copy = playlists.duplicate_playlist(ctx.db, source, user, name=_text(config, "name") or None)
        return NodeResult(
            output={"playlist_id": str(copy.id), "name": copy.name, "entries": copy.entry_count}
        )


@node
class ExportPlaylist(_PlaylistAction):
    type = "action.playlist.export"
    label = "Export playlist"
    description = "Exports a playlist as M3U8, JSON or CSV (the same export as the playlist page) to a file in " \
                  "Sonara's data folder (exports/playlists/<your id>/); small exports are also in the step's " \
                  "output."  # fmt: skip
    icon = "download"
    fields = (
        PLAYLIST,
        Field("format", "Format", "select", default="m3u8", options=EXPORT_FORMATS, expressions=False),
        Field("paths", "File locations", "select", default="url", options=EXPORT_PATHS, expressions=False),
        common.AS_USER,
    )
    produces = (Produced("file", "text", "File (in the data folder)"), Produced("filename", "text", "File name"),
                Produced("format", "text", "Format"), Produced("bytes", "number", "Size"),
                Produced("content", "text", "Content (up to 64 KB)"))  # fmt: skip
    permission = "library.view"
    emits = ()

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = common.person(ctx, config, permission=self.permission)
        return f"Export {_playlist_name(ctx, user, config.get('playlist_id'))} as {config.get('format') or 'm3u8'} " \
               f"to exports/playlists/{user.id}/ in the data folder"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import playlists
        from sonara.services.discovery.smart import ensure_fresh

        user = common.person(ctx, config, permission=self.permission)
        with common.service_errors():
            playlist = playlists.get_visible(ctx.db, _playlist_id(config), user)
            ensure_fresh(ctx.db, playlist, user)
            exported = playlists.export_playlist(ctx.db, playlist, str(config.get("format") or "m3u8"),
                                                 paths=str(config.get("paths") or "url"))  # fmt: skip
        data = exported.content.encode("utf-8")
        stem, _, ext = exported.filename.rpartition(".")
        filename = sanitize_component(f"{stem}-{playlist.id.hex[:8]}.{ext}", fallback=f"playlist.{ext}")
        relative = f"{user.id}/{filename}"
        try:
            target = safe_join(export_dir(), relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + ".tmp")
            temp.write_bytes(data)
            temp.replace(target)
        except OSError as exc:
            raise StepError("write_failed", f"Couldn't write the export: {exc.strerror or exc}") from exc
        return NodeResult(output={
            "file": f"exports/playlists/{relative}", "filename": filename, "format": config.get("format") or "m3u8",
            "bytes": len(data), "entries": playlist.entry_count,
            "content": exported.content if len(data) <= INLINE_EXPORT_BYTES else None,
        })  # fmt: skip


@node
class CreateFolder(_PlaylistAction):
    type = "action.playlist.create_folder"
    label = "Create playlist folder"
    description = (
        "Creates a playlist folder (inside another one, or at the top), or reuses yours with that name."
    )
    icon = "folder-plus"
    fields = (
        Field("name", "Name", "template", required=True),
        Field("parent_id", "Inside the folder", "playlist_folder"),
        Field("reuse", "Reuse a folder with this name", "boolean", default=True, expressions=False),
        common.AS_USER,
    )
    produces = (Produced("folder_id", "text", "Folder"), Produced("name", "text", "Name"),
                Produced("created", "boolean", "Created"))  # fmt: skip
    emits = ()

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        common.person(ctx, config, permission=self.permission)
        reuse = " (or reuse the one with that name)" if config.get("reuse") is not False else ""
        return f"Create the playlist folder {common.quote(_text(config, 'name'))}{reuse}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import playlists

        user = common.person(ctx, config, permission=self.permission)
        name = _text(config, "name")
        parent_id = as_uuid(config.get("parent_id")) if config.get("parent_id") else None
        existing = None
        if config.get("reuse") is not False and name:
            under = (
                PlaylistFolder.parent_id.is_(None)
                if parent_id is None
                else PlaylistFolder.parent_id == parent_id
            )
            existing = ctx.db.scalar(
                select(PlaylistFolder)
                .where(PlaylistFolder.owner_id == user.id, under, func.lower(PlaylistFolder.name) == name.lower())
                .order_by(PlaylistFolder.position, PlaylistFolder.id)
                .limit(1)
            )  # fmt: skip
        if existing is not None:
            return NodeResult(output={"folder_id": str(existing.id), "name": existing.name, "created": False})
        with common.service_errors():
            folder = playlists.create_folder(ctx.db, user, name=name, parent_id=parent_id)
        return NodeResult(output={"folder_id": str(folder.id), "name": folder.name, "created": True})


@node
class PlaylistArtwork(_PlaylistAction):
    type = "action.playlist.artwork"
    label = "Update playlist artwork"
    description = (
        "Uses a track's cover as the playlist's cover, or goes back to the cover made from its albums."
    )
    icon = "image"
    fields = (
        PLAYLIST,
        Field("mode", "Cover", "select", default="track", expressions=False,
              options=(Option("track", "A track's artwork"), Option("reset", "Back to the generated cover"))),
        Field("track_id", "Track", "track", default="{{trigger.track.id}}", show_if={"field": "mode", "equals": "track"}),
        common.AS_USER,
    )  # fmt: skip
    produces = (Produced("artwork_id", "text", "Artwork (empty: generated)"),)
    emits = ()

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = common.person(ctx, config, permission=self.permission)
        playlist = _playlist_name(ctx, user, config.get("playlist_id"))
        if config.get("mode") == "reset":
            return f"Give {playlist} its generated cover back"
        return f"Use the artwork of {_tracks_phrase(ctx, user, config.get('track_id'))} as the cover of {playlist}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import playlists
        from sonara.services.library import artwork as artwork_service

        user = common.person(ctx, config, permission=self.permission)
        with common.service_errors():
            playlist = playlists.get_editable(ctx.db, _playlist_id(config), user)
            if config.get("mode") == "reset":
                playlists.reset_cover(ctx.db, playlist, user)
                return NodeResult(output={"artwork_id": None})
        track = visible_track(ctx, user, config.get("track_id"))
        audio = ctx.db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
        artwork_id = (audio.artwork_id if audio else None) or (
            track.album.artwork_id if track.album else None
        )
        art = ctx.db.get(Artwork, artwork_id) if artwork_id else None
        if art is None:
            raise StepError("not_found", f"{common.quote(track.title)} has no artwork.", retry=False)
        path, _ = artwork_service.resolve_file(art, None)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise StepError("not_found", "The track's artwork file is missing.", retry=False) from exc
        with common.service_errors():
            playlists.set_cover(ctx.db, playlist, user, data)
        return NodeResult(output={"artwork_id": str(playlist.artwork_id) if playlist.artwork_id else None})
