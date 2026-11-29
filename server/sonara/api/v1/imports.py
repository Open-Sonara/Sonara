"""Playlist imports: upload/paste → background matching → review → apply."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from pydantic import Field

from sonara.api.deps import DB, no_demo, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import ValidationFailed
from sonara.models import ImportBatch, ImportEntry, User
from sonara.schemas.common import Items, Page, Schema, UTCDateTime
from sonara.schemas.library import TrackOut
from sonara.schemas.playlists import PlaylistOut
from sonara.services.imports import after_match as next_step
from sonara.services.imports import parsers
from sonara.services.imports import service as svc

router = APIRouter(prefix="/imports", tags=["imports"])
Importer = Annotated[User, Depends(require("imports.create"))]


class ImportOut(Schema):
    id: uuid.UUID
    name: str
    description: str
    source_type: str
    source_ref: str | None
    state: Literal["queued", "matching", "ready", "applied", "failed", "cancelled"]
    playlist_id: uuid.UUID | None
    total: int
    matched: int
    review: int
    unmatched: int
    skipped: int
    error: str | None
    created_at: UTCDateTime
    finished_at: UTCDateTime | None
    find: dict[str, Any] | None = None
    # What was chosen to happen after matching: match only, look for sources, or download (see after_match.py).
    after_match: Literal["match", "find", "download"] = "match"
    after_match_result: dict[str, int] | None = None
    # The folder the playlist goes into when it's created: one of the user's folders, or a name to find or make.
    folder_id: uuid.UUID | None = None
    folder_name: str | None = None

    @classmethod
    def from_batch(cls, b: ImportBatch) -> ImportOut:
        return cls(
            id=b.id,
            name=b.name,
            description=b.description,
            source_type=b.source_type,
            source_ref=b.source_ref,
            state=b.state,
            playlist_id=b.playlist_id,
            total=b.total,
            matched=b.matched,
            review=b.review,
            unmatched=b.unmatched,
            skipped=b.skipped,
            error=b.error,
            created_at=b.created_at,
            finished_at=b.finished_at,
            find={k: v for k, v in (b.options or {}).get("find", {}).items() if k != "entry_ids"} or None,
            after_match=(b.options or {}).get("after_match", "match"),
            after_match_result=(b.options or {}).get("after_match_result"),
            folder_id=(b.options or {}).get("folder_id"),
            folder_name=(b.options or {}).get("folder_name"),
        )


class CandidateOut(Schema):
    score: int
    factors: dict[str, Any]
    track: TrackOut


class ImportEntryOut(Schema):
    id: uuid.UUID
    position: int
    title: str
    artists: list[str]
    album: str | None
    duration_ms: int | None
    isrc: str | None
    source_url: str | None
    status: Literal["pending", "matched", "review", "unmatched", "rejected", "skipped"]
    decision: str | None
    score: int | None
    factors: dict[str, Any]
    track: TrackOut | None
    candidates: list[CandidateOut]
    found_url: str | None = None
    found_score: int | None = None
    found_candidates: list[FoundCandidateOut] = Field(default_factory=list)


class FoundCandidateOut(Schema):
    url: str
    title: str
    artist: str | None
    channel: str | None
    duration_s: int | None
    score: int
    factors: dict[str, Any]


class FindIn(Schema):
    entry_ids: list[uuid.UUID] = Field(default_factory=list, max_length=5000)
    all_unmatched: bool = False
    download: bool = False


class FindOut(Schema):
    searching: int
    import_: ImportOut = Field(alias="import")

    model_config = {"populate_by_name": True}


AfterMatchIn = Literal["match", "find", "download"]


class TextImportIn(Schema):
    name: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=parsers.MAX_BYTES)
    after_match: AfterMatchIn = "match"


class DecisionIn(Schema):
    action: Literal["accept", "select", "reject", "skip"]
    track_id: uuid.UUID | None = None


class ApproveIn(Schema):
    min_score: int | None = Field(default=None, ge=0, le=100)


class FolderChoiceIn(Schema):
    # One of the user's playlist folders, or the name of a top-level folder to use (made if there's none yet).
    folder_id: uuid.UUID | None = None
    folder_name: str | None = Field(default=None, max_length=100)


class ApplyIn(FolderChoiceIn):
    name: str | None = Field(default=None, min_length=1, max_length=200)


class ApplyOut(Schema):
    import_: ImportOut = Field(alias="import")
    playlist: PlaylistOut

    model_config = {"populate_by_name": True}


@router.post("/file", response_model=Items[ImportOut], status_code=status.HTTP_201_CREATED)
def import_file(
    db: DB,
    user: Importer,
    file: Annotated[UploadFile, File(description="Spotify export JSON, CSV, JSON, M3U/M3U8 or text")],
    name: Annotated[str | None, Form(max_length=200)] = None,
    after_match: Annotated[AfterMatchIn, Form()] = "match",
) -> Items[ImportOut]:
    content = file.file.read(parsers.MAX_BYTES + 1)
    playlists = parsers.detect_and_parse(content, file.filename or "playlist.txt", name=name)
    batches = [svc.create_batch(db, user, pl, source_ref=file.filename) for pl in playlists]
    for batch in batches:
        next_step.plan(db, batch, user, after_match)
    return Items(items=[ImportOut.from_batch(b) for b in batches])


@router.post("/text", response_model=ImportOut, status_code=status.HTTP_201_CREATED)
def import_text(body: TextImportIn, db: DB, user: Importer) -> ImportOut:
    playlist = parsers.parse_text(body.text, name=body.name)
    batch = svc.create_batch(db, user, playlist, source_ref=None)
    next_step.plan(db, batch, user, body.after_match)
    return ImportOut.from_batch(batch)


class SpotifyImportIn(FolderChoiceIn):
    url: str = Field(min_length=1, max_length=2048)
    name: str | None = Field(default=None, max_length=200)
    after_match: AfterMatchIn = "match"


@router.post("/spotify", response_model=ImportOut, status_code=status.HTTP_201_CREATED)
def import_spotify_url(body: SpotifyImportIn, db: DB, user: Importer) -> ImportOut:
    """Import a Spotify playlist by link through the user's Spotify connection (metadata only)."""
    from sonara.providers import spotify
    from sonara.services import spotify as spotify_service

    try:
        playlist_id = spotify.parse_playlist_id(body.url)
    except ValueError as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    if spotify_service.account(db, user) is None:
        raise ValidationFailed(
            {"url": ["connect your Spotify account under Settings → Integrations, or upload a Spotify data export "
                     "(Playlist1.json) instead"]}
        )  # fmt: skip
    client = spotify_service.client_for(db, user.id)
    try:
        remote = client.playlist(playlist_id, max_tracks=parsers.MAX_ENTRIES)
    except spotify.SpotifyAuthError as exc:
        spotify_service.mark_broken(user.id, str(exc))
        raise ValidationFailed({"url": [str(exc)]}) from exc
    except spotify.SpotifyError as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    if not remote.tracks:
        raise ValidationFailed({"url": ["this playlist has no tracks Sonara can import"]})
    imported = parsers.ImportedPlaylist(
        name=(body.name or remote.name)[:200],
        description="",
        source_type="spotify_api",
        entries=[
            parsers.ImportedEntry(
                title=t.title,
                artists=t.artists,
                album=t.album,
                duration_ms=t.duration_ms,
                isrc=t.isrc,
                explicit=t.explicit,
                source_id=f"spotify:track:{t.id}",
                source_url=t.url,
            )
            for t in remote.tracks
        ],
    )
    batch = svc.create_batch(db, user, imported, source_ref=remote.url)
    svc.set_folder(db, batch, user, folder_id=body.folder_id, folder_name=body.folder_name)
    next_step.plan(db, batch, user, body.after_match)
    return ImportOut.from_batch(batch)


@router.get("", response_model=Items[ImportOut])
def list_imports(db: DB, user: Importer) -> Items[ImportOut]:
    return Items(items=[ImportOut.from_batch(b) for b in svc.list_batches(db, user)])


@router.get("/{batch_id}", response_model=ImportOut)
def get_import(batch_id: uuid.UUID, db: DB, user: Importer) -> ImportOut:
    return ImportOut.from_batch(svc.get_batch(db, user, batch_id))


@router.get("/{batch_id}/entries", response_model=Page[ImportEntryOut])
def list_entries(
    batch_id: uuid.UUID,
    db: DB,
    user: Importer,
    status_filter: Annotated[
        Literal["pending", "matched", "review", "unmatched", "rejected", "skipped"] | None,
        Query(alias="status"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> Page[ImportEntryOut]:
    batch = svc.get_batch(db, user, batch_id)
    entries, next_cursor = svc.list_entries(db, batch, status=status_filter, limit=limit, cursor=cursor)
    tracks = svc.entry_tracks(db, entries)
    outs = {t.id: t for t in track_outs(db, user, list(tracks.values()))}
    return Page(items=[_entry_out(e, outs) for e in entries], next_cursor=next_cursor)


def _entry_out(entry: ImportEntry, outs: dict[uuid.UUID, TrackOut]) -> ImportEntryOut:
    candidates = []
    for c in entry.candidates or []:
        try:
            track = outs.get(uuid.UUID(str(c.get("track_id"))))
        except ValueError:
            track = None
        if track is not None:
            candidates.append(
                CandidateOut(score=int(c.get("score", 0)), factors=dict(c.get("factors") or {}), track=track)
            )
    return ImportEntryOut(
        id=entry.id,
        position=entry.position,
        title=entry.title,
        artists=list(entry.artists or []),
        album=entry.album,
        duration_ms=entry.duration_ms,
        isrc=entry.isrc,
        source_url=entry.source_url,
        status=entry.status,
        decision=entry.decision,
        score=entry.score,
        factors=dict(entry.factors or {}),
        track=outs.get(entry.track_id) if entry.track_id else None,
        candidates=candidates,
        found_url=entry.found_url,
        found_score=entry.found_score,
        found_candidates=[FoundCandidateOut.model_validate(c) for c in entry.found_candidates or []],
    )


@router.post("/{batch_id}/entries/{entry_id}/decision", response_model=ImportEntryOut)
def decide(
    batch_id: uuid.UUID, entry_id: uuid.UUID, body: DecisionIn, db: DB, user: Importer
) -> ImportEntryOut:
    batch = svc.get_batch(db, user, batch_id)
    entry = svc.decide_entry(db, batch, entry_id, user, action=body.action, track_id=body.track_id)
    tracks = svc.entry_tracks(db, [entry])
    outs = {t.id: t for t in track_outs(db, user, list(tracks.values()))}
    return _entry_out(entry, outs)


@router.post("/{batch_id}/approve", response_model=ImportOut)
def approve(batch_id: uuid.UUID, body: ApproveIn, db: DB, user: Importer) -> ImportOut:
    batch = svc.get_batch(db, user, batch_id)
    svc.approve_all(db, batch, user, min_score=body.min_score)
    return ImportOut.from_batch(batch)


@router.post("/{batch_id}/apply", response_model=ApplyOut)
def apply(batch_id: uuid.UUID, body: ApplyIn, db: DB, user: Importer) -> ApplyOut:
    from sonara.api.v1._playlists import playlist_out

    batch = svc.get_batch(db, user, batch_id)
    if body.model_fields_set & {"folder_id", "folder_name"}:  # sent: replaces the folder chosen at import
        svc.set_folder(db, batch, user, folder_id=body.folder_id, folder_name=body.folder_name)
    playlist = svc.apply(db, batch, user, name=body.name)
    return ApplyOut(import_=ImportOut.from_batch(batch), playlist=playlist_out(db, user, playlist))


@router.post(
    "/{batch_id}/find",
    response_model=FindOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(no_demo("acquisition"))],
)
def find_sources(batch_id: uuid.UUID, body: FindIn, db: DB, user: Importer) -> FindOut:
    """Search YouTube for entries not in the library; optionally download confident matches."""
    from sonara.services.imports import find

    batch = svc.get_batch(db, user, batch_id)
    count = find.request_find(db, batch, user, entry_ids=body.entry_ids, all_unmatched=body.all_unmatched,
                              download=body.download)  # fmt: skip
    return FindOut(searching=count, import_=ImportOut.from_batch(batch))


@router.post("/{batch_id}/retry", response_model=ImportOut)
def retry(batch_id: uuid.UUID, db: DB, user: Importer) -> ImportOut:
    return ImportOut.from_batch(svc.retry(db, svc.get_batch(db, user, batch_id)))


@router.delete("/{batch_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_import(batch_id: uuid.UUID, db: DB, user: Importer) -> Response:
    svc.delete_batch(db, svc.get_batch(db, user, batch_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{batch_id}/cancel", response_model=ImportOut)
def cancel(batch_id: uuid.UUID, db: DB, user: Importer) -> ImportOut:
    return ImportOut.from_batch(svc.cancel(db, svc.get_batch(db, user, batch_id)))
