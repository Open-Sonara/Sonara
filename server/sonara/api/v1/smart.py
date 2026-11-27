"""Smart playlists (rule builder catalog, preview, CRUD, refresh) and custom tags."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import Field

from sonara.api.deps import DB, CurrentUser, require
from sonara.api.v1._tracks import track_outs
from sonara.models import Playlist, SmartPlaylist, Track, User
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.schemas.library import TrackOut
from sonara.schemas.playlists import PlaylistOut
from sonara.services import playlists as playlist_service
from sonara.services.discovery import rules as rule_engine
from sonara.services.discovery import smart
from sonara.services.discovery import tags as tag_service

router = APIRouter(tags=["discovery"])
Creator = Annotated[User, Depends(require("playlists.create"))]
Viewer = Annotated[User, Depends(require("library.view"))]
Editor = Annotated[User, Depends(require("metadata.edit"))]
Sort = Literal["added", "title", "artist", "album", "year", "last_played", "play_count", "rating", "bpm", "energy",
               "duration", "random"]  # fmt: skip


class SmartConfigIn(Schema):
    rules: dict[str, Any]
    sort: Sort = "added"
    sort_direction: Literal["asc", "desc"] = "desc"
    limit_tracks: int | None = Field(default=None, ge=1, le=smart.MAX_TRACKS)
    limit_minutes: int | None = Field(default=None, ge=1, le=6000)

    def config(self, db: DB) -> smart.Config:
        return smart.validate_config(db, rules=self.rules, sort=self.sort, sort_direction=self.sort_direction,
                                     limit_tracks=self.limit_tracks, limit_minutes=self.limit_minutes)  # fmt: skip


class SmartCreateIn(SmartConfigIn):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    folder_id: uuid.UUID | None = None
    visibility: Literal["private", "shared", "authenticated"] = "private"


class SmartPlaylistOut(Schema):
    playlist: PlaylistOut
    rules: dict[str, Any]
    sort: str
    sort_direction: str
    limit_tracks: int | None
    limit_minutes: int | None
    matched: int
    refreshed_at: UTCDateTime | None
    error: str | None
    uses_listening_data: bool


class PreviewOut(Schema):
    matched: int
    track_count: int
    duration_ms: int
    tracks: list[TrackOut]


class FieldOut(Schema):
    name: str
    label: str
    kind: str
    ops: list[str]
    personal: bool
    unit: str | None
    minimum: float | None
    maximum: float | None


class CatalogOut(Schema):
    fields: list[FieldOut]
    sorts: list[str]
    formats: list[str]
    keys: list[str]
    max_tracks: int
    max_conditions: int
    max_depth: int


def _out(db: DB, user: User, playlist: Playlist, sp: SmartPlaylist) -> SmartPlaylistOut:
    covers = playlist_service.cover_artwork_ids(db, [playlist.id]).get(playlist.id, [])
    return SmartPlaylistOut(
        playlist=PlaylistOut.from_playlist(playlist, user.id, covers), rules=sp.rules, sort=sp.sort,
        sort_direction=sp.sort_direction, limit_tracks=sp.limit_tracks, limit_minutes=sp.limit_minutes,
        matched=sp.matched, refreshed_at=sp.refreshed_at, error=sp.error,
        uses_listening_data=rule_engine.personal(sp.rules),
    )  # fmt: skip


@router.get("/smart-playlists/fields", response_model=CatalogOut)
def catalog(_: CurrentUser) -> CatalogOut:
    return CatalogOut(
        fields=[
            FieldOut(
                name=f.name,
                label=f.label,
                kind=f.kind,
                ops=list(f.ops),
                personal=f.personal,
                unit=f.unit,
                minimum=f.minimum,
                maximum=f.maximum,
            )
            for f in rule_engine.FIELDS.values()
        ],
        sorts=list(rule_engine.SORTS),
        formats=list(rule_engine.CODECS),
        keys=list(rule_engine.CAMELOT),
        max_tracks=smart.MAX_TRACKS,
        max_conditions=rule_engine.MAX_CONDITIONS,
        max_depth=rule_engine.MAX_DEPTH,
    )


@router.get("/smart-playlists/templates")
def templates(db: DB, _: CurrentUser) -> dict[str, list[dict[str, Any]]]:
    return {"items": smart.templates(db)}


@router.post("/smart-playlists/preview", response_model=PreviewOut)
def preview(body: SmartConfigIn, db: DB, user: Creator) -> PreviewOut:
    result = smart.evaluate(db, user.id, body.config(db), seed=1)
    tracks = {t.id: t for t in db.query(Track).filter(Track.id.in_(result.track_ids[:50]))}
    return PreviewOut(
        matched=result.matched, track_count=len(result.track_ids), duration_ms=result.duration_ms,
        tracks=track_outs(db, user, [tracks[t] for t in result.track_ids[:50] if t in tracks]),
    )  # fmt: skip


@router.post("/smart-playlists", response_model=SmartPlaylistOut, status_code=status.HTTP_201_CREATED)
def create(body: SmartCreateIn, db: DB, user: Creator) -> SmartPlaylistOut:
    playlist, sp = smart.create(db, user, name=body.name, description=body.description, folder_id=body.folder_id,
                                visibility=body.visibility, config=body.config(db))  # fmt: skip
    return _out(db, user, playlist, sp)


@router.get("/smart-playlists/{playlist_id}", response_model=SmartPlaylistOut)
def get(playlist_id: uuid.UUID, db: DB, user: CurrentUser) -> SmartPlaylistOut:
    playlist, sp = smart.get(db, user, playlist_id)
    smart.ensure_fresh(db, playlist)
    return _out(db, user, playlist, sp)


@router.put("/smart-playlists/{playlist_id}", response_model=SmartPlaylistOut)
def update(playlist_id: uuid.UUID, body: SmartConfigIn, db: DB, user: Creator) -> SmartPlaylistOut:
    playlist, sp = smart.get_own(db, user, playlist_id)
    smart.update_config(db, playlist, sp, body.config(db))
    return _out(db, user, playlist, sp)


@router.post("/smart-playlists/{playlist_id}/refresh", response_model=SmartPlaylistOut)
def refresh(playlist_id: uuid.UUID, db: DB, user: Creator) -> SmartPlaylistOut:
    playlist, sp = smart.get_own(db, user, playlist_id)
    smart.refresh(db, playlist, sp)
    return _out(db, user, playlist, sp)


@router.post("/smart-playlists/{playlist_id}/reshuffle", response_model=SmartPlaylistOut)
def reshuffle(playlist_id: uuid.UUID, db: DB, user: Creator) -> SmartPlaylistOut:
    playlist, sp = smart.get_own(db, user, playlist_id)
    smart.reshuffle(db, playlist, sp)
    return _out(db, user, playlist, sp)


# --- tags ----------------------------------------------------------------------------------------------------------


class TagOut(Schema):
    id: uuid.UUID
    name: str
    slug: str
    track_count: int


class TagIn(Schema):
    name: str = Field(min_length=1, max_length=60)


class TrackTagsIn(Schema):
    tag_ids: list[uuid.UUID] = Field(max_length=tag_service.MAX_TAGS_PER_TRACK)


class BulkTagsIn(Schema):
    track_ids: list[uuid.UUID] = Field(min_length=1, max_length=1000)
    add_tag_ids: list[uuid.UUID] = Field(default_factory=list, max_length=30)
    remove_tag_ids: list[uuid.UUID] = Field(default_factory=list, max_length=30)


@router.get("/tags", response_model=Items[TagOut])
def list_tags(db: DB, _: Viewer) -> Items[TagOut]:
    return Items(
        items=[TagOut(id=t.id, name=t.name, slug=t.slug, track_count=n) for t, n in tag_service.list_tags(db)]
    )


@router.post("/tags", response_model=TagOut, status_code=status.HTTP_201_CREATED)
def create_tag(body: TagIn, db: DB, user: Editor) -> TagOut:
    tag = tag_service.create_tag(db, user, body.name)
    return TagOut(id=tag.id, name=tag.name, slug=tag.slug, track_count=0)


@router.patch("/tags/{tag_id}", response_model=TagOut)
def rename_tag(tag_id: uuid.UUID, body: TagIn, db: DB, _: Editor) -> TagOut:
    tag = tag_service.rename_tag(db, tag_service.get_tag(db, tag_id), body.name)
    count = next((n for t, n in tag_service.list_tags(db) if t.id == tag.id), 0)
    return TagOut(id=tag.id, name=tag.name, slug=tag.slug, track_count=count)


@router.delete("/tags/{tag_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tag(tag_id: uuid.UUID, db: DB, _: Editor) -> Response:
    tag_service.delete_tag(db, tag_service.get_tag(db, tag_id))
    smart.mark_dirty(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/tracks/{track_id}/tags", response_model=Items[TagOut])
def set_track_tags(track_id: uuid.UUID, body: TrackTagsIn, db: DB, user: Editor) -> Items[TagOut]:
    from sonara.services.metadata import editor

    editor.get_track(db, track_id)
    result = tag_service.set_track_tags(db, user, track_id, body.tag_ids)
    smart.mark_dirty(db)
    counts = {t.id: n for t, n in tag_service.list_tags(db)}
    return Items(
        items=[TagOut(id=t.id, name=t.name, slug=t.slug, track_count=counts.get(t.id, 0)) for t in result]
    )


@router.post("/tracks/bulk-tags")
def bulk_tags(body: BulkTagsIn, db: DB, user: Editor) -> dict[str, int]:
    updated = tag_service.bulk(db, user, body.track_ids, add=body.add_tag_ids, remove=body.remove_tag_ids)
    smart.mark_dirty(db)
    return {"updated": updated}
