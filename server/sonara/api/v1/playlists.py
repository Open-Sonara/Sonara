"""Playlists, folders, Liked Songs, the playback queue and listening history."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import Field

from sonara.api.deps import DB, CurrentUser, Limiter, no_demo, require
from sonara.api.v1._playlists import playlist_out, playlist_outs
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.core.ratelimit import Limit as Rate
from sonara.core.timeutil import utcnow
from sonara.models import Playlist, User
from sonara.schemas.common import Items, Page, Schema
from sonara.schemas.insights_data import (
    GoneCount,
    HistoryDeleteIn,
    HistoryDeletionOut,
    HistorySelectionIn,
    StaysNote,
)
from sonara.schemas.playlists import (
    ActivityOut,
    AddTracksIn,
    AddTracksOut,
    DuplicateIn,
    FolderCreateIn,
    FolderOut,
    FolderUpdateIn,
    HistoryItem,
    LibrarySidebar,
    LikedTrackOut,
    MemberIn,
    MemberOut,
    MembersOut,
    MoveEntriesIn,
    PlaylistCreateIn,
    PlaylistEntryOut,
    PlaylistOut,
    PlaylistOwner,
    PlaylistUpdateIn,
    QueueContext,
    QueueOut,
    QueueReplaceIn,
    QueueUpdateIn,
    RemoveEntriesIn,
)
from sonara.services import playback, restrictions
from sonara.services import playlists as svc

if TYPE_CHECKING:
    from sonara.services.insights.privacy import Outcome
    from sonara.services.insights.selection import Selection

router = APIRouter(tags=["playlists"])
Creator = Annotated[User, Depends(require("playlists.create"))]
Listener = Annotated[User, Depends(require("library.stream"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Cursor = Annotated[str | None, Query(max_length=512)]


def _out(db: DB, playlist: Playlist, user: User) -> PlaylistOut:
    return playlist_out(db, user, playlist)


# --- playlists ------------------------------------------------------------------------------------------------


@router.get("/playlists", response_model=LibrarySidebar)
def list_playlists(db: DB, user: CurrentUser) -> LibrarySidebar:
    return LibrarySidebar(
        folders=[FolderOut.from_folder(f) for f in svc.list_folders(db, user)],
        playlists=playlist_outs(db, user, svc.list_playlists(db, user)),
        liked_count=playback.liked_count(db, user),
    )


@router.get("/tracks/{track_id}/playlists", response_model=Items[PlaylistOut])
def track_playlists(
    track_id: uuid.UUID, db: DB, user: CurrentUser, editable: bool = False
) -> Items[PlaylistOut]:
    """Your playlists (and ones shared with you) that hold this track; ``editable`` keeps those you can add to."""
    return Items(items=playlist_outs(db, user, svc.containing(db, user, track_id, editable=editable)))


@router.post("/playlists", response_model=PlaylistOut, status_code=status.HTTP_201_CREATED)
def create_playlist(body: PlaylistCreateIn, db: DB, user: Creator) -> PlaylistOut:
    playlist = svc.create_playlist(
        db,
        user,
        name=body.name,
        description=body.description,
        folder_id=body.folder_id,
        visibility=body.visibility,
    )
    if body.track_ids:
        svc.add_tracks(db, playlist, user, track_ids=body.track_ids)
    return _out(db, playlist, user)


@router.get("/playlists/{playlist_id}", response_model=PlaylistOut)
def get_playlist(playlist_id: uuid.UUID, db: DB, user: CurrentUser) -> PlaylistOut:
    from sonara.services.discovery.smart import ensure_fresh

    playlist = svc.get_visible(db, playlist_id, user)
    ensure_fresh(db, playlist, user)
    return _out(db, playlist, user)


@router.patch("/playlists/{playlist_id}", response_model=PlaylistOut)
def update_playlist(playlist_id: uuid.UUID, body: PlaylistUpdateIn, db: DB, user: CurrentUser) -> PlaylistOut:
    fields = {k: getattr(body, k) for k in body.model_fields_set if k != "expected_version"}
    if set(fields) <= {"visibility"}:
        # Sharing settings can change on any playlist the user owns, including source-managed ones.
        playlist = svc.get_shareable(db, playlist_id, user)
        svc._check_version(playlist, body.expected_version)
    else:
        playlist = svc.get_editable(db, playlist_id, user, body.expected_version)
    return _out(db, svc.update_playlist(db, playlist, user, fields=fields), user)


@router.delete("/playlists/{playlist_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_playlist(playlist_id: uuid.UUID, db: DB, user: CurrentUser) -> Response:
    svc.delete_playlist(db, svc.get_editable(db, playlist_id, user), actor=user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/playlists/{playlist_id}/entries", response_model=Page[PlaylistEntryOut])
def list_entries(
    playlist_id: uuid.UUID,
    db: DB,
    user: CurrentUser,
    sort: Literal["position", "title", "artist", "album", "duration", "added"] = "position",
    direction: Literal["asc", "desc"] = "asc",
    q: Annotated[str | None, Query(max_length=200)] = None,
    genre_id: uuid.UUID | None = None,
    available: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    cursor: Cursor = None,
) -> Page[PlaylistEntryOut]:
    playlist = svc.get_visible(db, playlist_id, user)
    from sonara.services.discovery.smart import ensure_fresh

    ensure_fresh(db, playlist, user)
    entries, next_cursor = svc.list_entries(
        db,
        playlist,
        limit=limit,
        cursor=cursor,
        sort=sort,
        descending=direction == "desc",
        q=q,
        genre_id=genre_id,
        available_only=available,
    )
    if restrictions.current(db) is not None:
        # A track the user isn't allowed to see doesn't load at all; leave its slot out instead of showing it.
        entries = [e for e in entries if e.track_id is None or e.track is not None]
    tracks = [e.track for e in entries if e.track is not None and e.track.available]
    outs = {t.id: t for t in track_outs(db, user, tracks)}
    people = svc.users_by_id(db, [e.added_by_id for e in entries])
    from sonara.services.external_discovery import references

    external = references.outs(db, entries)
    return Page(
        items=[
            PlaylistEntryOut.from_entry(
                e,
                outs.get(e.track_id) if e.track_id else None,
                people.get(e.added_by_id) if e.added_by_id else None,
                external.get(e.external_recording_id) if e.external_recording_id else None,
            )
            for e in entries
        ],
        next_cursor=next_cursor,
    )


@router.post("/playlists/{playlist_id}/tracks", response_model=AddTracksOut)
def add_tracks(playlist_id: uuid.UUID, body: AddTracksIn, db: DB, user: CurrentUser) -> AddTracksOut:
    playlist, _ = svc.get_for_entries(db, playlist_id, user, "add", body.expected_version)
    result = svc.add_tracks(
        db,
        playlist,
        user,
        track_ids=body.track_ids,
        album_id=body.album_id,
        artist_id=body.artist_id,
        from_playlist_id=body.playlist_id,
        before_entry_id=body.before_entry_id,
        after_entry_id=body.after_entry_id,
        skip_duplicates=body.skip_duplicates,
    )
    return AddTracksOut(
        added=result.added,
        skipped_duplicates=result.skipped_duplicates,
        entry_ids=result.entry_ids,
        playlist=_out(db, playlist, user),
    )


@router.delete("/playlists/{playlist_id}/entries/{entry_id}", response_model=PlaylistOut)
def remove_entry(playlist_id: uuid.UUID, entry_id: uuid.UUID, db: DB, user: CurrentUser) -> PlaylistOut:
    playlist, rights = svc.get_for_entries(db, playlist_id, user, "remove")
    if svc.remove_entries(db, playlist, [entry_id], actor=user, rights=rights) == 0:
        raise NotFound("Entry not found.")
    return _out(db, playlist, user)


@router.post("/playlists/{playlist_id}/entries/remove", response_model=PlaylistOut)
def remove_entries(playlist_id: uuid.UUID, body: RemoveEntriesIn, db: DB, user: CurrentUser) -> PlaylistOut:
    playlist, rights = svc.get_for_entries(db, playlist_id, user, "remove", body.expected_version)
    svc.remove_entries(db, playlist, body.entry_ids, actor=user, rights=rights)
    return _out(db, playlist, user)


@router.patch("/playlists/{playlist_id}/order", response_model=PlaylistOut)
def move_entries(playlist_id: uuid.UUID, body: MoveEntriesIn, db: DB, user: CurrentUser) -> PlaylistOut:
    playlist, _ = svc.get_for_entries(db, playlist_id, user, "reorder", body.expected_version)
    svc.move_entries(db, playlist, body.entry_ids, before_entry_id=body.before_entry_id,
                     after_entry_id=body.after_entry_id, actor=user)  # fmt: skip
    return _out(db, playlist, user)


@router.post(
    "/playlists/{playlist_id}/duplicate", response_model=PlaylistOut, status_code=status.HTTP_201_CREATED
)
def duplicate(playlist_id: uuid.UUID, body: DuplicateIn, db: DB, user: Creator) -> PlaylistOut:
    source = svc.get_visible(db, playlist_id, user)
    return _out(db, svc.duplicate_playlist(db, source, user, name=body.name), user)


@router.get("/playlists/{playlist_id}/export")
def export(
    playlist_id: uuid.UUID,
    db: DB,
    user: CurrentUser,
    format: Literal["m3u8", "json", "csv"] = "m3u8",
    paths: Literal["absolute", "relative", "url"] = "absolute",
) -> Response:
    if paths == "absolute" and user.kind == "demo":
        paths = "url"  # demo guests don't see where the server keeps files
    exported = svc.export_playlist(db, svc.get_visible(db, playlist_id, user), format, paths=paths)
    return Response(
        exported.content,
        media_type=f"{exported.media_type}; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{exported.filename}"'},
    )


@router.put(
    "/playlists/{playlist_id}/artwork", response_model=PlaylistOut, dependencies=[Depends(no_demo("uploads"))]
)
def set_cover(
    playlist_id: uuid.UUID, db: DB, user: CurrentUser, file: Annotated[UploadFile, File()]
) -> PlaylistOut:
    """Upload a cover image (JPEG, PNG, WebP or GIF, up to the artwork size limit)."""
    from sonara.services.library import artwork as artwork_service

    playlist = svc.get_editable(db, playlist_id, user)
    data = file.file.read(artwork_service.MAX_IMAGE_BYTES + 1)
    if len(data) > artwork_service.MAX_IMAGE_BYTES:
        raise ValidationFailed(
            {"file": [f"images up to {artwork_service.MAX_IMAGE_BYTES // (1024 * 1024)} MB"]}
        )
    return _out(db, svc.set_cover(db, playlist, user, data), user)


@router.delete("/playlists/{playlist_id}/artwork", response_model=PlaylistOut)
def reset_cover(playlist_id: uuid.UUID, db: DB, user: CurrentUser) -> PlaylistOut:
    """Go back to the cover generated from the playlist's albums."""
    return _out(db, svc.reset_cover(db, svc.get_editable(db, playlist_id, user), user), user)


class MergeIn(Schema):
    playlist_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    skip_duplicates: bool = False
    delete_sources: bool = False
    expected_version: int | None = None


class MergeOut(Schema):
    added: int
    skipped_duplicates: int
    deleted: list[uuid.UUID]
    playlist: PlaylistOut


@router.post("/playlists/{playlist_id}/merge", response_model=MergeOut)
def merge(playlist_id: uuid.UUID, body: MergeIn, db: DB, user: CurrentUser) -> MergeOut:
    """Append other playlists to this one, optionally deleting them afterwards (only your own)."""
    playlist, _ = svc.get_for_entries(db, playlist_id, user, "add", body.expected_version)
    result = svc.merge(db, playlist, user, body.playlist_ids, skip_duplicates=body.skip_duplicates,
                       delete_sources=body.delete_sources)  # fmt: skip
    return MergeOut(added=result.added, skipped_duplicates=result.skipped_duplicates, deleted=result.deleted,
                    playlist=_out(db, playlist, user))  # fmt: skip


# --- sharing and activity -------------------------------------------------------------------------------------


def _members_out(db: DB, playlist: Playlist) -> MembersOut:
    return MembersOut(
        owner=PlaylistOwner.from_user(playlist.owner),
        visibility=playlist.visibility,
        members=[MemberOut.from_member(m) for m in svc.members(db, playlist)],
    )


@router.get("/people", response_model=Items[PlaylistOwner])
def people(
    db: DB, user: Creator, q: Annotated[str, Query(max_length=64)] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> Items[PlaylistOwner]:  # fmt: skip
    """Other active users to share playlists with, matched by username or display name."""
    return Items(items=[PlaylistOwner.from_user(u) for u in svc.find_people(db, user, q, limit=limit)])


@router.get("/playlists/{playlist_id}/members", response_model=MembersOut)
def list_members(playlist_id: uuid.UUID, db: DB, user: CurrentUser) -> MembersOut:
    """Who the playlist is shared with. Visible to the owner and to the people on the list."""
    playlist = svc.get_visible(db, playlist_id, user)
    rights = svc.access(db, playlist, user)
    if rights is None or rights.role == "public":
        raise Forbidden("Only the owner and the people it's shared with can see who has access.")
    return _members_out(db, playlist)


@router.put(
    "/playlists/{playlist_id}/members/{member_id}",
    response_model=MembersOut,
    dependencies=[Depends(no_demo("public_sharing"))],
)
def set_member(
    playlist_id: uuid.UUID, member_id: uuid.UUID, body: MemberIn, db: DB, user: CurrentUser
) -> MembersOut:
    playlist = svc.get_shareable(db, playlist_id, user)
    svc.set_member(db, playlist, user, member_id, role=body.role, can_remove=body.can_remove,
                   can_reorder=body.can_reorder)  # fmt: skip
    return _members_out(db, playlist)


@router.delete("/playlists/{playlist_id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(playlist_id: uuid.UUID, member_id: uuid.UUID, db: DB, user: CurrentUser) -> Response:
    """The owner removes someone, or members remove themselves to leave a playlist."""
    playlist = (
        svc.get_visible(db, playlist_id, user)
        if member_id == user.id
        else svc.get_shareable(db, playlist_id, user)
    )
    svc.remove_member(db, playlist, user, member_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/playlists/{playlist_id}/activity", response_model=Page[ActivityOut])
def playlist_activity(
    playlist_id: uuid.UUID, db: DB, user: CurrentUser, limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Cursor = None,
) -> Page[ActivityOut]:  # fmt: skip
    playlist = svc.get_visible(db, playlist_id, user)
    rows, next_cursor = svc.activity(db, playlist, limit=limit, cursor=cursor)
    return Page(items=[ActivityOut.from_activity(a) for a in rows], next_cursor=next_cursor)


# --- folders --------------------------------------------------------------------------------------------------


@router.post("/playlist-folders", response_model=FolderOut, status_code=status.HTTP_201_CREATED)
def create_folder(body: FolderCreateIn, db: DB, user: Creator) -> FolderOut:
    return FolderOut.from_folder(svc.create_folder(db, user, name=body.name, parent_id=body.parent_id))


@router.patch("/playlist-folders/{folder_id}", response_model=FolderOut)
def rename_folder(folder_id: uuid.UUID, body: FolderUpdateIn, db: DB, user: CurrentUser) -> FolderOut:
    return FolderOut.from_folder(svc.rename_folder(db, user, folder_id, body.name))


@router.delete("/playlist-folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_folder(folder_id: uuid.UUID, db: DB, user: CurrentUser) -> Response:
    svc.delete_folder(db, user, folder_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- favorites ------------------------------------------------------------------------------------------------


@router.put("/me/favorites/{entity_type}/{entity_id}", status_code=status.HTTP_204_NO_CONTENT)
def like(entity_type: str, entity_id: uuid.UUID, db: DB, user: Listener) -> Response:
    playback.set_favorite(db, user, entity_type, entity_id, True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/me/favorites/{entity_type}/{entity_id}", status_code=status.HTTP_204_NO_CONTENT)
def unlike(entity_type: str, entity_id: uuid.UUID, db: DB, user: Listener) -> Response:
    playback.set_favorite(db, user, entity_type, entity_id, False)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class RatingIn(Schema):
    rating: int = Field(ge=1, le=5)


@router.put("/me/ratings/track/{track_id}", status_code=status.HTTP_204_NO_CONTENT)
def rate(track_id: uuid.UUID, body: RatingIn, db: DB, user: Listener) -> Response:
    playback.set_rating(db, user, track_id, body.rating)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/me/ratings/track/{track_id}", status_code=status.HTTP_204_NO_CONTENT)
def unrate(track_id: uuid.UUID, db: DB, user: Listener) -> Response:
    playback.set_rating(db, user, track_id, None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me/favorites/tracks", response_model=Page[LikedTrackOut])
def liked_tracks(
    db: DB, user: Listener, limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None
) -> Page[LikedTrackOut]:
    rows, next_cursor = playback.liked_tracks(db, user, limit=limit, cursor=cursor)
    outs = track_outs(db, user, [t for t, _ in rows])
    return Page(items=[LikedTrackOut(liked_at=when, track=o) for (_, when), o in zip(rows, outs, strict=True)],
                next_cursor=next_cursor)  # fmt: skip


@router.get("/me/favorites/{entity_type}/ids", response_model=Items[uuid.UUID])
def liked_lookup(
    entity_type: Literal["track", "album", "artist", "playlist"],
    db: DB,
    user: Listener,
    ids: Annotated[list[uuid.UUID], Query(max_length=500)],
) -> Items[uuid.UUID]:
    return Items(items=sorted(playback.liked_ids(db, user, entity_type, ids)))


# --- queue & history ------------------------------------------------------------------------------------------


def _queue_out(db: DB, user: User, state: playback.QueueState) -> QueueOut:
    q = state.queue
    return QueueOut(
        tracks=track_outs(db, user, state.tracks),
        current_index=q.current_index,
        position_ms=q.position_ms,
        shuffle=q.shuffle,
        repeat_mode=q.repeat_mode,
        context=QueueContext(type=q.context_type, id=q.context_id) if q.context_type else None,
        version=q.version,
        updated_at=q.updated_at,
        sources=state.sources,
    )


@router.get("/playback/queue", response_model=QueueOut)
def get_queue(db: DB, user: Listener) -> QueueOut:
    return _queue_out(db, user, playback.get_queue(db, user))


@router.put("/playback/queue", response_model=QueueOut)
def replace_queue(body: QueueReplaceIn, db: DB, user: Listener) -> QueueOut:
    state = playback.replace_queue(
        db,
        user,
        track_ids=body.track_ids,
        current_index=body.current_index,
        position_ms=body.position_ms,
        shuffle=body.shuffle,
        repeat_mode=body.repeat_mode,
        context_type=body.context.type if body.context else None,
        context_id=body.context.id if body.context else None,
        expected_version=body.expected_version,
        sources=body.sources,
    )
    return _queue_out(db, user, state)


@router.patch("/playback/queue", response_model=QueueOut)
def update_queue(body: QueueUpdateIn, db: DB, user: Listener) -> QueueOut:
    fields = {k: getattr(body, k) for k in body.model_fields_set if k != "expected_version"}
    state = playback.update_queue_state(db, user, fields=fields, expected_version=body.expected_version)
    return _queue_out(db, user, state)


@router.get("/me/history", response_model=Page[HistoryItem])
def listening_history(
    db: DB, user: Listener, limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None
) -> Page[HistoryItem]:
    rows, next_cursor = playback.history(db, user, limit=limit, cursor=cursor)
    outs = track_outs(db, user, [t for _, t in rows])
    sources = playback.history_source_names(db, [e for e, _ in rows])
    return Page(items=[HistoryItem.from_event(e, o, sources) for (e, _), o in zip(rows, outs, strict=True)],
                next_cursor=next_cursor)  # fmt: skip


def _selection(chosen: HistorySelectionIn) -> Selection:
    from sonara.services.insights.selection import Selection

    kinds = ("tracks", "artists", "albums", "recordings", "devices", "clients", "sources", "sessions")
    return Selection(since=chosen.since, until=chosen.until, first_day=chosen.first_day, last_day=chosen.last_day,
                     **{kind: tuple(getattr(chosen, kind)) for kind in kinds})  # fmt: skip


def _history_deletion(db: DB, found: Outcome, *, preview: bool) -> HistoryDeletionOut:
    from sonara.services.vault import deletions

    return HistoryDeletionOut(
        preview=preview, events=found.events, plays=found.plays, listened_ms=found.listened_ms,
        recordings=found.recordings, first_day=found.first_day, last_day=found.last_day, summarized=found.summarized,
        imported_totals=found.imported_totals, also=[GoneCount(**a) for a in found.also],
        stays=[StaysNote(**n) for n in found.notes], backups=deletions.backup_text(deletions.points_summary(db)),
        downloaded_files=deletions.DOWNLOADED,
    )  # fmt: skip


@router.get("/me/history/preview", response_model=HistoryDeletionOut)
def preview_history_deletion(
    db: DB, user: CurrentUser, limiter: Limiter, chosen: Annotated[HistorySelectionIn, Query()]
) -> HistoryDeletionOut:
    """What ``DELETE /me/history`` with the same parameters would take now, what would be made again and what would
    stay. Nothing is changed."""
    from sonara.services.insights import privacy

    limiter.consume(Rate(f"history-preview:{user.id}", 60, 60))
    return _history_deletion(db, privacy.preview(db, user, _selection(chosen)), preview=True)


@router.delete("/me/history", response_model=HistoryDeletionOut,
               responses={204: {"description": "Deleted; without `confirm` there is no body"}})  # fmt: skip
def clear_history(db: DB, user: CurrentUser, chosen: Annotated[HistoryDeleteIn, Query()]) -> HistoryDeletionOut | Response:  # fmt: skip
    """Delete listening history: all of it, what was played since ``since``, or the chosen plays (Phase 43). Statistics,
    rollups and everything made from these plays follow, and nothing brings them back. ``confirm`` is the ``events`` of the
    preview (409 when more would go by now); without it only the whole history or the history since a moment can be
    deleted."""
    from sonara.services.insights import privacy

    selection = _selection(chosen)
    if chosen.confirm is None and not selection.plain:
        raise ValidationFailed(
            {"confirm": ["look at the preview first and send the number of plays it shows"]}
        )
    found = privacy.delete(db, user, selection, confirm=chosen.confirm)
    if chosen.confirm is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return _history_deletion(db, found, preview=False)


@router.delete("/me/watch-data")
def clear_watch_data(
    db: DB, user: CurrentUser, scope: Annotated[Literal["history", "all"], Query()] = "history"
) -> dict[str, dict[str, int]]:
    """Sonara Watch (Phase 37, §53.46): delete your monitoring history (``history``), or all your Watch data
    (``all``: also what you follow and monitor, targets, reminders, calendar feeds and Watch preferences). Music,
    your own playlists, likes and listening history stay."""
    from sonara.services import privacy

    return {"deleted": privacy.delete_watch_data(db, user, scope=scope)}


@router.get("/me/export")
def export_my_data(user: CurrentUser, limiter: Limiter) -> StreamingResponse:
    """Download everything Sonara keeps about you as one JSON file."""
    from sonara.db.session import get_sessionmaker
    from sonara.services import privacy

    limiter.consume(Rate(f"my-data:{user.id}", 10, 3600))  # it reads everything, with a connection of its own
    user_id = user.id
    name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in user.username) or "user"

    def body() -> Iterator[bytes]:
        # Runs after the request's own session has closed, so it opens its own read-only session.
        with get_sessionmaker()() as db:
            from sonara.models import User as UserModel

            owner = db.get(UserModel, user_id)
            if owner is not None:
                restrictions.apply(db, owner)  # the export shows only what this user may see
            for chunk in privacy.export(db, user_id):
                yield chunk.encode("utf-8")

    stamp = utcnow().strftime("%Y%m%d")
    return StreamingResponse(body(), media_type="application/json; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="sonara-{name}-{stamp}.json"', "Cache-Control": "no-store"})  # fmt: skip
