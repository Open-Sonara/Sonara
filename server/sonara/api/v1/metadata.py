"""Genres, eras and the metadata editor (locks, history, undo, merges, artwork)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Path, Query, Response, UploadFile, status
from pydantic import Field
from sqlalchemy import select

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import BadRequest, ValidationFailed
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor
from sonara.models import (
    Album,
    Artist,
    Genre,
    MetadataChangeSet,
    MetadataHistory,
    Mood,
    Track,
    TrackGenre,
    TrackMood,
    User,
)
from sonara.schemas.accounts import UserRef
from sonara.schemas.common import Items, Page, Schema, UTCDateTime
from sonara.schemas.library import TrackOut, artwork_url
from sonara.services import audit
from sonara.services.discovery import smart
from sonara.services.library import artwork as artwork_service
from sonara.services.metadata import editor, eras, history
from sonara.services.metadata import genres as genre_service
from sonara.services.metadata.sources import category, load_sources
from sonara.services.vault import revisions_metadata

router = APIRouter(tags=["metadata"])
Viewer = Annotated[User, Depends(require("library.view"))]
Editor = Annotated[User, Depends(require("metadata.edit"))]


# --- genres -------------------------------------------------------------------------------------------------


class GenreOut(Schema):
    id: uuid.UUID
    name: str
    slug: str
    parent_id: uuid.UUID | None
    is_system: bool
    auto_created: bool
    needs_review: bool
    description: str | None
    track_count: int
    aliases: list[str]

    @classmethod
    def from_summary(cls, s: genre_service.GenreSummary) -> GenreOut:
        g = s.genre
        return cls(
            id=g.id, name=g.name, slug=g.slug, parent_id=g.parent_id, is_system=g.is_system,
            auto_created=g.auto_created, needs_review=g.needs_review, description=g.description,
            track_count=s.track_count, aliases=s.aliases,
        )  # fmt: skip


class GenresOut(Schema):
    items: list[GenreOut]
    uncategorized_count: int
    ignored: list[str]


class GenreIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    parent_id: uuid.UUID | None = None
    description: str | None = Field(default=None, max_length=2000)


class GenreUpdateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    parent_id: uuid.UUID | None = None
    description: str | None = Field(default=None, max_length=2000)
    needs_review: bool | None = None


class MergeIn(Schema):
    source_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


class AliasIn(Schema):
    alias: str = Field(min_length=1, max_length=120)


class DeleteGenreOut(Schema):
    ignored: list[str]


@router.get("/genres", response_model=GenresOut)
def list_genres(db: DB, _: Viewer) -> GenresOut:
    items, uncategorized = genre_service.list_genres(db)
    return GenresOut(
        items=[GenreOut.from_summary(s) for s in items],
        uncategorized_count=uncategorized,
        ignored=genre_service.ignored_spellings(db),
    )


@router.post("/genres", response_model=GenreOut, status_code=status.HTTP_201_CREATED)
def create_genre(body: GenreIn, db: DB, user: Editor, ip: ClientIP) -> GenreOut:
    genre = genre_service.create_genre(
        db, name=body.name, parent_id=body.parent_id, description=body.description
    )
    audit.record(db, "genre.create", actor=user, target_type="genre", target_id=genre.id, ip_address=ip,
                 details={"name": genre.name})  # fmt: skip
    smart.mark_dirty(db)
    return GenreOut.from_summary(genre_service.summary(db, genre))


@router.get("/genres/{genre_id}", response_model=GenreOut)
def get_genre(genre_id: uuid.UUID, db: DB, _: Viewer) -> GenreOut:
    return GenreOut.from_summary(genre_service.summary(db, genre_service.get_genre(db, genre_id)))


@router.patch("/genres/{genre_id}", response_model=GenreOut)
def update_genre(genre_id: uuid.UUID, body: GenreUpdateIn, db: DB, user: Editor, ip: ClientIP) -> GenreOut:
    genre = genre_service.get_genre(db, genre_id)
    fields = {k: getattr(body, k) for k in body.model_fields_set}
    if "name" in fields and fields["name"] is None:
        raise ValidationFailed({"name": ["cannot be empty"]})
    old_name = genre.name
    genre_service.update_genre(db, genre, fields)
    audit.record(db, "genre.update", actor=user, target_type="genre", target_id=genre.id, ip_address=ip,
                 details={"name": genre.name, "previous_name": old_name})  # fmt: skip
    smart.mark_dirty(db)
    return GenreOut.from_summary(genre_service.summary(db, genre))


@router.delete("/genres/{genre_id}", response_model=DeleteGenreOut)
def delete_genre(genre_id: uuid.UUID, db: DB, user: Editor, ip: ClientIP) -> DeleteGenreOut:
    genre = genre_service.get_genre(db, genre_id)
    name = genre.name
    ignored = genre_service.delete_genre(db, genre, actor=user)
    audit.record(db, "genre.delete", actor=user, target_type="genre", target_id=genre_id, ip_address=ip,
                 details={"name": name, "ignored": ignored})  # fmt: skip
    smart.mark_dirty(db)
    return DeleteGenreOut(ignored=ignored)


@router.post("/genres/{genre_id}/merge", response_model=GenreOut)
def merge_genres(genre_id: uuid.UUID, body: MergeIn, db: DB, user: Editor, ip: ClientIP) -> GenreOut:
    target = genre_service.get_genre(db, genre_id)
    genre_service.merge_genres(db, target, body.source_ids)
    audit.record(db, "genre.merge", actor=user, target_type="genre", target_id=target.id, ip_address=ip,
                 details={"source_ids": [str(s) for s in body.source_ids]})  # fmt: skip
    smart.mark_dirty(db)
    return GenreOut.from_summary(genre_service.summary(db, target))


@router.post("/genres/{genre_id}/aliases", response_model=GenreOut)
def add_alias(genre_id: uuid.UUID, body: AliasIn, db: DB, _: Editor) -> GenreOut:
    genre = genre_service.get_genre(db, genre_id)
    genre_service.add_alias(db, genre, body.alias)
    smart.mark_dirty(db)
    return GenreOut.from_summary(genre_service.summary(db, genre))


@router.post("/genres/ignored", status_code=status.HTTP_204_NO_CONTENT)
def ignore_spelling(body: AliasIn, db: DB, _: Editor) -> Response:
    genre_service.ignore_spelling(db, body.alias)
    smart.mark_dirty(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/genres/aliases/{alias}", status_code=status.HTTP_204_NO_CONTENT)
def remove_alias(alias: Annotated[str, Path(max_length=120)], db: DB, _: Editor) -> Response:
    genre_service.remove_alias(db, alias)
    smart.mark_dirty(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- eras ---------------------------------------------------------------------------------------------------


class EraOut(Schema):
    id: str
    label: str
    start_year: int | None
    end_year: int | None
    track_count: int
    album_count: int


@router.get("/eras", response_model=Items[EraOut])
def list_eras(db: DB, _: Viewer) -> Items[EraOut]:
    return Items(
        items=[
            EraOut(
                id=e.id,
                label=e.label,
                start_year=e.start_year,
                end_year=e.end_year,
                track_count=e.track_count,
                album_count=e.album_count,
            )
            for e in eras.list_eras(db)
        ]
    )


# --- editor payloads ----------------------------------------------------------------------------------------


class FieldOut(Schema):
    value: Any
    source: str | None = None
    locked: bool


class SourceOut(Schema):
    source: str
    category: str
    verified: bool
    values: dict[str, Any]


class GenreAssignmentOut(Schema):
    id: uuid.UUID
    name: str
    source: str
    confidence: float


class MoodAssignmentOut(Schema):
    id: uuid.UUID
    name: str
    kind: str
    source: str
    confidence: float


class TrackMetadataOut(Schema):
    track: TrackOut
    fields: dict[str, FieldOut]
    sources: list[SourceOut]
    genres: list[GenreAssignmentOut]
    moods: list[MoodAssignmentOut]
    suggestions: list[MoodAssignmentOut]
    change_set_id: uuid.UUID | None = None


class EntityMetadataOut(Schema):
    id: uuid.UUID
    fields: dict[str, FieldOut]
    change_set_id: uuid.UUID | None = None


def _track_metadata(
    db: DB, user: User, track: Track, change_set: MetadataChangeSet | None = None
) -> TrackMetadataOut:
    db.flush()
    db.refresh(track)
    snapshot = editor.track_snapshot(db, track)
    locks = history.locked_fields(db, "track", track.id)
    provenance = track.field_sources or {}
    album = snapshot["album"]
    display: dict[str, Any] = {
        "title": snapshot["title"],
        "artists": snapshot["artists"]["names"],
        "featured_artists": snapshot["featured_artists"]["names"],
        "album": album["title"] if album else None,
        "album_artist": album["album_artist"] if album else None,
        "track_number": snapshot["track_number"],
        "disc_number": snapshot["disc_number"],
        "year": snapshot["year"],
        "explicit": snapshot["explicit"],
        "isrc": snapshot["isrc"],
        "composer": snapshot["composer"],
    }
    lock_key = {"album_artist": "album"}
    fields = {
        name: FieldOut(
            value=value,
            source=provenance.get(lock_key.get(name, name)),
            locked=lock_key.get(name, name) in locks,
        )
        for name, value in display.items()
    }
    assigned = genre_service.track_genres(db, [track.id]).get(track.id, [])
    fields["genres"] = FieldOut(
        value=[{"id": str(g.id), "name": g.name} for g, _, _ in assigned],
        source="user" if "genres" in locks else (assigned[0][1] if assigned else None),
        locked="genres" in locks,
    )
    from sonara.services.metadata import categories

    mood_names = {m.id: m for m in db.scalars(select(Mood))}
    effective_moods = categories.effective_moods(db, [track.id]).get(track.id, [])
    for name, kind in (("moods", "mood"), ("activities", "activity")):
        fields[name] = FieldOut(
            value=[
                {"id": str(m), "name": mood_names[m].name}
                for m in effective_moods
                if mood_names[m].kind == kind
            ],
            source="user" if name in locks else None,
            locked=name in locks,
        )
    from sonara.services.discovery import tags as tag_service

    fields["tags"] = FieldOut(
        value=[
            {"id": str(g.id), "name": g.name} for g in tag_service.tags_for(db, [track.id]).get(track.id, [])
        ],
        source="user",
        locked=False,
    )
    languages = categories.effective_languages(db, [track.id]).get(track.id, [])
    fields["languages"] = FieldOut(
        value=[{"code": code, "status": status, "source": source} for code, status, source in languages],
        source="user" if "languages" in locks else (languages[0][2] if languages else None),
        locked="languages" in locks,
    )
    mood_rows = db.execute(
        select(TrackMood.mood_id, TrackMood.source, TrackMood.confidence)
        .where(TrackMood.track_id == track.id)
        .order_by(TrackMood.confidence.desc())
    ).all()
    pending = categories.suggestions(db, [track.id]).get(track.id, [])
    all_genres = db.execute(
        select(TrackGenre.genre_id, Genre.name, TrackGenre.source, TrackGenre.confidence)
        .join(Genre, Genre.id == TrackGenre.genre_id)
        .where(TrackGenre.track_id == track.id)
        .order_by(TrackGenre.confidence.desc(), Genre.name)
    ).all()
    return TrackMetadataOut(
        track=track_outs(db, user, [track])[0],
        fields=fields,
        sources=[
            SourceOut(
                source=s.source, category=category(s.source, s.verified), verified=s.verified, values=s.values
            )
            for s in sorted(load_sources(db, track.id), key=lambda s: s.source)
        ],
        genres=[GenreAssignmentOut(id=g, name=n, source=s, confidence=float(c)) for g, n, s, c in all_genres],
        moods=[
            MoodAssignmentOut(
                id=m, name=mood_names[m].name, kind=mood_names[m].kind, source=s, confidence=float(c)
            )
            for m, s, c in mood_rows
        ],
        suggestions=[
            MoodAssignmentOut(id=m, name=mood_names[m].name, kind=mood_names[m].kind, source=s, confidence=c)
            for m, s, c in pending
        ],
        change_set_id=change_set.id if change_set else None,
    )


def _entity_metadata(
    db: DB, entity: Album | Artist, change_set: MetadataChangeSet | None = None
) -> EntityMetadataOut:
    db.flush()
    db.refresh(entity)
    if isinstance(entity, Album):
        snapshot, kind = editor.album_snapshot(entity), "album"
        snapshot["album_artist"] = snapshot["album_artist"]["name"]
    else:
        snapshot, kind = editor.artist_snapshot(entity), "artist"
    snapshot["artwork"] = artwork_url(entity.artwork_id)
    locks = history.locked_fields(db, kind, entity.id)
    return EntityMetadataOut(
        id=entity.id,
        fields={name: FieldOut(value=value, locked=name in locks) for name, value in snapshot.items()},
        change_set_id=change_set.id if change_set else None,
    )


# --- tracks -------------------------------------------------------------------------------------------------


class TrackEditIn(Schema):
    title: str | None = Field(default=None, max_length=500)
    artists: list[str] | None = Field(default=None, max_length=20)
    featured_artists: list[str] | None = Field(default=None, max_length=20)
    album: str | None = Field(default=None, max_length=500)
    album_artist: str | None = Field(default=None, max_length=500)
    track_number: int | None = None
    disc_number: int | None = None
    year: int | None = None
    explicit: bool | None = None
    isrc: str | None = Field(default=None, max_length=20)
    composer: str | None = Field(default=None, max_length=500)
    genre_ids: list[uuid.UUID] | None = Field(default=None, max_length=10)
    mood_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)
    activity_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)
    languages: list[str] | None = Field(default=None, max_length=10)
    lock: list[str] = Field(default_factory=list, max_length=20)
    unlock: list[str] = Field(default_factory=list, max_length=20)

    def changes(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in self.model_fields_set - {"lock", "unlock"}:
            value = getattr(self, name)
            if name == "genre_ids":
                out["genres"] = value or []
            elif name == "mood_ids":
                out["moods"] = value or []
            elif name == "activity_ids":
                out["activities"] = value or []
            elif name == "languages":
                out["languages"] = value or []
            elif name in ("title", "artists") and value is None:
                raise ValidationFailed({name: ["cannot be empty"]})
            elif name == "featured_artists":
                out[name] = value or []
            else:
                out[name] = value
        return out


class BulkEditIn(TrackEditIn):
    track_ids: list[uuid.UUID] = Field(min_length=1, max_length=editor.MAX_BULK)
    add_genre_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10)
    remove_genre_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)

    def changes(self) -> dict[str, Any]:
        base = TrackEditIn.model_validate(
            {k: getattr(self, k) for k in self.model_fields_set if k in TrackEditIn.model_fields}
        )
        return base.changes()


@router.get("/tracks/{track_id}/metadata", response_model=TrackMetadataOut)
def track_metadata(track_id: uuid.UUID, db: DB, user: Editor) -> TrackMetadataOut:
    return _track_metadata(db, user, editor.get_track(db, track_id))


@router.patch("/tracks/{track_id}", response_model=TrackMetadataOut)
def edit_track(track_id: uuid.UUID, body: TrackEditIn, db: DB, user: Editor) -> TrackMetadataOut:
    track = editor.get_track(db, track_id)
    change_set = editor.edit_one(db, user, track, body.changes(), body.lock, body.unlock)
    return _track_metadata(db, user, track, change_set)


# --- change sets (declared before /albums/{id} etc. so paths stay unambiguous) ------------------------------


class ChangeSetOut(Schema):
    id: uuid.UUID
    actor: UserRef | None
    source: str
    action: str
    entity_type: str
    entity_count: int
    summary: str
    undoable: bool
    undone_at: UTCDateTime | None
    reverts_id: uuid.UUID | None
    created_at: UTCDateTime
    operation_id: uuid.UUID | None = None  # Phase 40: the protected operation, Flow run or migration job
    restored_from_id: uuid.UUID | None = None  # Phase 40: the change set a restore brought back

    @classmethod
    def from_change_set(cls, db: DB, cs: MetadataChangeSet) -> ChangeSetOut:
        actor = db.get(User, cs.actor_id) if cs.actor_id else None
        return cls(
            id=cs.id, actor=UserRef(id=actor.id, username=actor.username) if actor else None, source=cs.source,
            action=cs.action, entity_type=cs.entity_type, entity_count=cs.entity_count, summary=cs.summary,
            undoable=cs.undoable and cs.undone_at is None, undone_at=cs.undone_at, reverts_id=cs.reverts_id,
            created_at=cs.created_at, operation_id=cs.operation_id, restored_from_id=cs.restored_from_id,
        )  # fmt: skip


class ChangeEntryOut(Schema):
    id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    field: str
    old_value: Any
    new_value: Any
    old_locked: bool | None
    new_locked: bool | None
    created_at: datetime
    restorable: bool = False  # Phase 40: a field-level restore can put its value back

    @classmethod
    def from_entry(cls, e: MetadataHistory) -> ChangeEntryOut:
        return cls(
            id=e.id, entity_type=e.entity_type, entity_id=e.entity_id, field=e.field, old_value=e.old_value,
            new_value=e.new_value, old_locked=e.old_locked, new_locked=e.new_locked, created_at=e.created_at,
            restorable=revisions_metadata.restorable(e),
        )  # fmt: skip


class ChangeSetDetail(ChangeSetOut):
    entries: list[ChangeEntryOut]


class ConflictOut(Schema):
    entity_type: str
    entity_id: uuid.UUID
    field: str
    reason: str


class UndoOut(Schema):
    change_set: ChangeSetOut
    conflicts: list[ConflictOut]


@router.post("/tracks/bulk-edit", response_model=ChangeSetOut)
def bulk_edit(body: BulkEditIn, db: DB, user: Editor) -> ChangeSetOut:
    change_set = editor.bulk_edit(
        db, user, body.track_ids, body.changes(), add_genres=body.add_genre_ids,
        remove_genres=body.remove_genre_ids, lock=body.lock, unlock=body.unlock,
    )  # fmt: skip
    return ChangeSetOut.from_change_set(db, change_set)


@router.get("/metadata/changes", response_model=Page[ChangeSetOut])
def list_changes(
    db: DB,
    _: Editor,
    entity_type: Annotated[str | None, Query(pattern="^(track|album|artist)$")] = None,
    entity_id: uuid.UUID | None = None,
    operation_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> Page[ChangeSetOut]:
    rows, next_cursor = history.list_change_sets(
        db,
        limit=limit,
        cursor=cursor,
        entity_type=entity_type,
        entity_id=entity_id,
        operation_id=operation_id,
    )
    return Page(items=[ChangeSetOut.from_change_set(db, r) for r in rows], next_cursor=next_cursor)


# --- field history and restores (Phase 40, Sonara Vault) -------------------------------------------------------

Restorer = Annotated[User, Depends(require("metadata.edit", "vault.restore"))]


class FieldHistoryOut(ChangeEntryOut):
    change_set: ChangeSetOut


class RestoreFieldIn(Schema):
    value: Literal["old", "new"] = "old"  # the value before the change, or the one it made
    on_conflict: Literal["refuse", "overwrite"] = "refuse"


class RestoreChangeIn(Schema):
    value: Literal["old", "new"] = "old"
    on_conflict: Literal["refuse", "skip", "overwrite"] = "refuse"
    entry_ids: list[uuid.UUID] = Field(default_factory=list, max_length=revisions_metadata.MAX_ENTRIES)


class RestoredFieldOut(Schema):
    entry_id: uuid.UUID
    field: str


class RestoreConflictOut(Schema):
    entry_id: uuid.UUID
    entity_type: str
    entity_id: uuid.UUID
    field: str
    change_set_id: uuid.UUID
    history_id: uuid.UUID
    actor_id: uuid.UUID | None
    action: str
    summary: str
    created_at: datetime


class MetadataRestoreOut(Schema):
    change_set: ChangeSetOut | None  # null when every field already held the value
    restored: list[RestoredFieldOut]
    unchanged: list[RestoredFieldOut]
    skipped: list[RestoreConflictOut]
    notes: list[str]


def _restore_out(db: DB, result: dict[str, Any]) -> MetadataRestoreOut:
    change_set = result["change_set"]
    return MetadataRestoreOut(
        change_set=ChangeSetOut.from_change_set(db, change_set) if change_set is not None else None,
        restored=[RestoredFieldOut.model_validate(r) for r in result["restored"]],
        unchanged=[RestoredFieldOut.model_validate(r) for r in result["unchanged"]],
        skipped=[RestoreConflictOut.model_validate(c) for c in result["skipped"]], notes=result["notes"],
    )  # fmt: skip


@router.get("/metadata/history", response_model=Page[FieldHistoryOut])
def field_history(
    db: DB,
    _: Editor,
    entity_type: Annotated[str, Query(pattern="^(track|album|artist)$")],
    entity_id: uuid.UUID,
    field: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> Page[FieldHistoryOut]:
    """One track's, album's or artist's recorded changes (one field's, or every field's), newest first."""
    before = None
    if cursor:
        stamp, last_id = decode_cursor(cursor, 2)
        try:
            before = (datetime.fromisoformat(str(stamp)), uuid.UUID(str(last_id)))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = revisions_metadata.field_history(db, entity_type=entity_type, entity_id=entity_id, field=field,
                                            limit=limit + 1, before=before)  # fmt: skip
    more = len(rows) > limit
    rows = rows[:limit]
    sets: dict[uuid.UUID, ChangeSetOut] = {}
    items = []
    for entry, change_set in rows:
        if change_set.id not in sets:
            sets[change_set.id] = ChangeSetOut.from_change_set(db, change_set)
        items.append(
            FieldHistoryOut(**ChangeEntryOut.from_entry(entry).model_dump(), change_set=sets[change_set.id])
        )
    last = rows[-1][0] if more and rows else None
    return Page(
        items=items, next_cursor=encode_cursor([last.created_at.isoformat(), str(last.id)]) if last else None
    )


@router.post("/metadata/history/{entry_id}/restore", response_model=MetadataRestoreOut,
             dependencies=[Depends(no_demo("vault"))])  # fmt: skip
def restore_field(entry_id: uuid.UUID, body: RestoreFieldIn, db: DB, user: Restorer) -> MetadataRestoreOut:
    """Put one field back to the value it had before a change (or the one the change made), locked. A later change
    someone made to the field answers 409 ``restore_conflict`` unless ``on_conflict`` is ``overwrite``."""
    return _restore_out(db, revisions_metadata.restore_entry(db, user, entry_id, value=body.value,
                                                             on_conflict=body.on_conflict))  # fmt: skip


@router.post("/metadata/changes/{change_set_id}/restore", response_model=MetadataRestoreOut,
             dependencies=[Depends(no_demo("vault"))])  # fmt: skip
def restore_change(
    change_set_id: uuid.UUID, body: RestoreChangeIn, db: DB, user: Restorer
) -> MetadataRestoreOut:
    """Restore the fields of a change set (all, or ``entry_ids``): unlike undo, only the selected fields change and
    the restore is a change set of its own."""
    result = revisions_metadata.restore_change_set(db, user, change_set_id, value=body.value,
                                                   on_conflict=body.on_conflict, entry_ids=body.entry_ids)  # fmt: skip
    return _restore_out(db, result)


@router.get("/metadata/changes/{change_set_id}", response_model=ChangeSetDetail)
def get_change(change_set_id: uuid.UUID, db: DB, _: Editor) -> ChangeSetDetail:
    cs = history.get_change_set(db, change_set_id)
    base = ChangeSetOut.from_change_set(db, cs)
    return ChangeSetDetail(
        **base.model_dump(), entries=[ChangeEntryOut.from_entry(e) for e in history.entries(db, cs.id)]
    )


@router.post("/metadata/changes/{change_set_id}/undo", response_model=UndoOut)
def undo_change(change_set_id: uuid.UUID, db: DB, user: Editor) -> UndoOut:
    revert, conflicts = editor.undo(db, user, history.get_change_set(db, change_set_id))
    return UndoOut(
        change_set=ChangeSetOut.from_change_set(db, revert),
        conflicts=[ConflictOut.model_validate(c) for c in conflicts],
    )


# --- albums and artists -------------------------------------------------------------------------------------


class AlbumEditIn(Schema):
    title: str | None = Field(default=None, max_length=500)
    album_artist: str | None = Field(default=None, max_length=500)
    release_year: int | None = None
    release_date: str | None = Field(default=None, max_length=10)
    original_year: int | None = None
    label: str | None = Field(default=None, max_length=300)
    album_type: str | None = Field(default=None, max_length=16)
    compilation: bool | None = None
    lock: list[str] = Field(default_factory=list, max_length=20)
    unlock: list[str] = Field(default_factory=list, max_length=20)

    def changes(self) -> dict[str, Any]:
        out = {k: getattr(self, k) for k in self.model_fields_set - {"lock", "unlock"}}
        for required in ("title", "album_artist", "album_type", "compilation"):
            if required in out and out[required] is None:
                raise ValidationFailed({required: ["cannot be empty"]})
        return out


class ArtistEditIn(Schema):
    name: str | None = Field(default=None, max_length=500)
    sort_name: str | None = Field(default=None, max_length=500)
    lock: list[str] = Field(default_factory=list, max_length=10)
    unlock: list[str] = Field(default_factory=list, max_length=10)

    def changes(self) -> dict[str, Any]:
        out = {k: getattr(self, k) for k in self.model_fields_set - {"lock", "unlock"}}
        for required in ("name", "sort_name"):
            if required in out and out[required] is None:
                raise ValidationFailed({required: ["cannot be empty"]})
        return out


MAX_UPLOAD = artwork_service.MAX_IMAGE_BYTES


def _read_image(file: UploadFile) -> bytes:
    # Plain (sync) handlers run in the thread pool, so decoding a large image doesn't block the event loop.
    data = file.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise ValidationFailed({"file": [f"images up to {MAX_UPLOAD // (1024 * 1024)} MB"]})
    return data


@router.get("/albums/{album_id}/metadata", response_model=EntityMetadataOut)
def album_metadata(album_id: uuid.UUID, db: DB, _: Editor) -> EntityMetadataOut:
    return _entity_metadata(db, editor.get_album(db, album_id))


@router.patch("/albums/{album_id}", response_model=EntityMetadataOut)
def edit_album(album_id: uuid.UUID, body: AlbumEditIn, db: DB, user: Editor) -> EntityMetadataOut:
    album = editor.get_album(db, album_id)
    change_set = editor.edit_album(db, user, album, body.changes(), lock=body.lock, unlock=body.unlock)
    return _entity_metadata(db, album, change_set)


@router.post("/albums/{album_id}/merge", response_model=ChangeSetOut)
def merge_albums(album_id: uuid.UUID, body: MergeIn, db: DB, user: Editor, ip: ClientIP) -> ChangeSetOut:
    target = editor.get_album(db, album_id)
    change_set = editor.merge_albums(db, user, target, body.source_ids)
    audit.record(db, "album.merge", actor=user, target_type="album", target_id=target.id, ip_address=ip,
                 details={"source_ids": [str(s) for s in body.source_ids]})  # fmt: skip
    return ChangeSetOut.from_change_set(db, change_set)


@router.put("/albums/{album_id}/artwork", response_model=EntityMetadataOut)
def set_album_artwork(
    album_id: uuid.UUID, db: DB, user: Editor, file: Annotated[UploadFile, File()]
) -> EntityMetadataOut:
    data = _read_image(file)
    album = editor.get_album(db, album_id)
    return _entity_metadata(db, album, editor.set_artwork(db, user, album, data))


@router.delete("/albums/{album_id}/artwork", response_model=EntityMetadataOut)
def reset_album_artwork(album_id: uuid.UUID, db: DB, user: Editor) -> EntityMetadataOut:
    album = editor.get_album(db, album_id)
    return _entity_metadata(db, album, editor.reset_artwork(db, user, album))


@router.get("/artists/{artist_id}/metadata", response_model=EntityMetadataOut)
def artist_metadata(artist_id: uuid.UUID, db: DB, _: Editor) -> EntityMetadataOut:
    return _entity_metadata(db, editor.get_artist(db, artist_id))


@router.patch("/artists/{artist_id}", response_model=EntityMetadataOut)
def edit_artist(artist_id: uuid.UUID, body: ArtistEditIn, db: DB, user: Editor) -> EntityMetadataOut:
    artist = editor.get_artist(db, artist_id)
    change_set = editor.edit_artist(db, user, artist, body.changes(), lock=body.lock, unlock=body.unlock)
    return _entity_metadata(db, artist, change_set)


@router.post("/artists/{artist_id}/merge", response_model=ChangeSetOut)
def merge_artists(artist_id: uuid.UUID, body: MergeIn, db: DB, user: Editor, ip: ClientIP) -> ChangeSetOut:
    target = editor.get_artist(db, artist_id)
    change_set = editor.merge_artists(db, user, target, body.source_ids)
    audit.record(db, "artist.merge", actor=user, target_type="artist", target_id=target.id, ip_address=ip,
                 details={"source_ids": [str(s) for s in body.source_ids]})  # fmt: skip
    return ChangeSetOut.from_change_set(db, change_set)


@router.put("/artists/{artist_id}/artwork", response_model=EntityMetadataOut)
def set_artist_artwork(
    artist_id: uuid.UUID, db: DB, user: Editor, file: Annotated[UploadFile, File()]
) -> EntityMetadataOut:
    data = _read_image(file)
    artist = editor.get_artist(db, artist_id)
    return _entity_metadata(db, artist, editor.set_artwork(db, user, artist, data))


@router.delete("/artists/{artist_id}/artwork", response_model=EntityMetadataOut)
def reset_artist_artwork(artist_id: uuid.UUID, db: DB, user: Editor) -> EntityMetadataOut:
    artist = editor.get_artist(db, artist_id)
    return _entity_metadata(db, artist, editor.reset_artwork(db, user, artist))
