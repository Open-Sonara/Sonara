"""The compilation importer: long recordings turned into tracks (Phase 20)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import ConfigDict, Field, model_validator

from sonara.api.deps import DB, no_demo, require
from sonara.models import CompilationChapter, CompilationImport, CompilationSource, User
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.services.compilations import service as svc

router = APIRouter(prefix="/compilations", tags=["compilations"])
Importer = Annotated[User, Depends(require("imports.create"))]


class ChapterIn(Schema):
    """A chapter to save. Read-only fields of a fetched chapter (id, position, status…) may be sent back."""

    model_config = ConfigDict(extra="ignore")

    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    title: str | None = Field(default=None, max_length=500)
    artist: str | None = Field(default=None, max_length=500)
    album: str | None = Field(default=None, max_length=500)
    excluded: bool = False
    uncertain: bool = False


class ChapterOut(ChapterIn):
    id: uuid.UUID
    position: int
    status: str
    track_id: uuid.UUID | None
    error: str | None

    @classmethod
    def from_row(cls, c: CompilationChapter) -> ChapterOut:
        return cls(id=c.id, position=c.position, start_ms=c.start_ms, end_ms=c.end_ms, title=c.title, artist=c.artist,
                   album=c.album, excluded=c.excluded, uncertain=c.uncertain, status=c.status, track_id=c.track_id,
                   error=c.error)  # fmt: skip


class SourceOut(Schema):
    kind: str
    track_id: uuid.UUID | None
    url: str | None
    provider: str | None
    download_job_id: uuid.UUID | None
    title: str
    duration_ms: int | None
    status: str
    error: str | None
    stream_url: str | None = Field(
        description="Play the original (use start/end of a chapter to preview it)."
    )
    has: dict[str, bool] = Field(
        description="Chapter information found with the source: chapters, cue, description."
    )
    description: str | None
    removable: bool = Field(
        description="The file was downloaded by this import itself, so it may be removed after a verified split."
    )


class ImportOut(Schema):
    id: uuid.UUID
    name: str
    album: str | None
    album_artist: str | None
    same_artist: bool = Field(description="Chapters without an artist are by the album artist.")
    chapter_origin: str | None
    mode: str | None
    status: str
    options: dict[str, Any]
    playlist_id: uuid.UUID | None
    report: dict[str, Any]
    error: str | None
    source: SourceOut
    chapters: list[ChapterOut]
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None


def _out(db: DB, imp: CompilationImport) -> ImportOut:
    source = db.get(CompilationSource, imp.source_id)
    assert source is not None
    return ImportOut(
        id=imp.id, name=imp.name, album=imp.album, album_artist=imp.album_artist, same_artist=imp.same_artist,
        chapter_origin=imp.chapter_origin,
        mode=imp.mode, status=imp.status, options=imp.options or {}, playlist_id=imp.playlist_id, report=imp.report or {},
        error=imp.error,
        source=SourceOut(kind=source.kind, track_id=source.track_id, url=source.url, provider=source.provider,
                         download_job_id=source.download_job_id, title=source.title, duration_ms=source.duration_ms,
                         status=source.status, error=source.error,
                         stream_url=f"/api/v1/tracks/{source.track_id}/stream" if source.track_id else None,
                         has={"chapters": bool(source.chapters), "cue": bool(source.cue_sheet),
                              "description": bool(source.description)},
                         description=(source.description or None) and source.description[:5000],
                         removable=svc.downloaded_file(db, source) is not None),
        chapters=[ChapterOut.from_row(c) for c in svc.chapters_of(db, imp)],
        created_at=imp.created_at, started_at=imp.started_at, finished_at=imp.finished_at,
    )  # fmt: skip


class CreateIn(Schema):
    track_id: uuid.UUID | None = None
    url: str | None = Field(default=None, max_length=2000)
    name: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _one(self) -> CreateIn:
        if (self.track_id is None) == (self.url is None):
            raise ValueError("send either track_id or url")
        return self


class ResultOut(Schema):
    compilation: ImportOut
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    times: Literal["starts", "lengths"] | None = Field(
        default=None, description="How a pasted tracklist's times were read."
    )


class TracklistProviderOut(Schema):
    id: str
    name: str


class OptionsOut(Schema):
    enabled: bool = Field(description="Settings → Compilations: new imports and processing are allowed.")
    default_mode: Literal["virtual", "split"]
    ffmpeg: bool = Field(
        description="FFmpeg is installed (splitting, silence and transition detection need it)."
    )
    min_segment_s: int
    tracklist_providers: list[TracklistProviderOut] = Field(
        description="Enabled modules that supply tracklists (POST …/from-provider)."
    )


@router.get("", response_model=Items[ImportOut])
def list_compilations(db: DB, user: Importer) -> Items[ImportOut]:
    return Items(items=[_out(db, i) for i in svc.list_imports(db, user)])


@router.get("/options", response_model=OptionsOut)
def options(db: DB, user: Importer) -> OptionsOut:
    """What the importer can do here: whether it is on, the suggested way to make tracks, FFmpeg, providers."""
    cfg = svc.config(db)
    providers = [TracklistProviderOut(id=p.id, name=p.name) for p in svc.tracklist_providers()]
    return OptionsOut(enabled=cfg.enabled, default_mode=cfg.default_mode, ffmpeg=svc.ffmpeg() is not None,
                      min_segment_s=cfg.min_segment_s, tracklist_providers=providers)  # fmt: skip


@router.post("", response_model=ImportOut, status_code=status.HTTP_201_CREATED)
def create(body: CreateIn, db: DB, user: Importer) -> ImportOut:
    """Start from a track in the library (its chapters or CUE sheet are read) or an authorized link (its video
    chapters or description timestamps are read; the audio is downloaded through the acquisition engine)."""
    imp = (svc.create_from_track(db, user, body.track_id, body.name) if body.track_id
           else svc.create_from_url(db, user, body.url or "", body.name))  # fmt: skip
    return _out(db, imp)


@router.get("/{import_id}", response_model=ImportOut)
def get(import_id: uuid.UUID, db: DB, user: Importer) -> ImportOut:
    return _out(db, svc.get_import(db, user, import_id))


class DetailsIn(Schema):
    name: str | None = Field(default=None, max_length=300)
    album: str | None = Field(default=None, max_length=500)
    album_artist: str | None = Field(default=None, max_length=500)
    same_artist: bool | None = Field(
        default=None, description="Every song without an artist is by the album artist."
    )


@router.patch("/{import_id}", response_model=ImportOut)
def update(import_id: uuid.UUID, body: DetailsIn, db: DB, user: Importer) -> ImportOut:
    imp = svc.update_details(db, svc.get_import(db, user, import_id), body.model_dump(exclude_unset=True))
    return _out(db, imp)


class ChaptersIn(Schema):
    chapters: list[ChapterIn] = Field(max_length=svc.MAX_CHAPTERS)


@router.put("/{import_id}/chapters", response_model=ResultOut)
def save_chapters(import_id: uuid.UUID, body: ChaptersIn, db: DB, user: Importer) -> ResultOut:
    """Save the edited chapters (all at once). Overlapping chapters and spans past the end are refused."""
    imp = svc.get_import(db, user, import_id)
    warnings = svc.set_chapters(db, imp, [c.model_dump() for c in body.chapters], origin="manual")
    return ResultOut(compilation=_out(db, imp), warnings=warnings)


class TextIn(Schema):
    text: str = Field(min_length=1, max_length=200_000)
    format: Literal["auto", "timestamps", "cue", "json"] = "auto"
    times: Literal["auto", "starts", "lengths"] = Field(
        default="auto",
        description="A tracklist's times: start times, track lengths ('1. Title 3:42'), or worked out (lengths when "
        "they don't increase or add up to the recording's length).",
    )


@router.post("/{import_id}/parse", response_model=ResultOut)
def parse_text(import_id: uuid.UUID, body: TextIn, db: DB, user: Importer) -> ResultOut:
    """Chapters from a pasted tracklist ("00:00 - Song", "0:00 Artist - Title", "Track 01 [00:00:00] - Title",
    album tracklists with lengths "1. Title 3:42"…), a CUE sheet or a JSON chapter file."""
    imp = svc.get_import(db, user, import_id)
    result = svc.from_text(db, imp, body.text, body.format, body.times)
    return ResultOut(compilation=_out(db, imp), **result)


class SourceIn(Schema):
    kind: Literal["chapters", "cue", "description"]


@router.post("/{import_id}/from-source", response_model=ResultOut)
def use_source(import_id: uuid.UUID, body: SourceIn, db: DB, user: Importer) -> ResultOut:
    imp = svc.get_import(db, user, import_id)
    result = svc.from_source(db, imp, body.kind)
    return ResultOut(compilation=_out(db, imp), **result)


class DetectIn(Schema):
    method: Literal["silence", "transitions", "album", "durations"]
    album_id: uuid.UUID | None = None
    durations_ms: list[int] | None = Field(default=None, max_length=svc.MAX_CHAPTERS)
    noise_db: float | None = Field(default=None, ge=-90, le=-10)
    min_silence_ms: int | None = Field(default=None, ge=200, le=30_000)
    min_length_s: int | None = Field(
        default=None, ge=10, le=1800, description="transitions: the shortest song to expect (default 60 s)."
    )


@router.post("/{import_id}/detect", response_model=ResultOut)
def detect(import_id: uuid.UUID, body: DetectIn, db: DB, user: Importer) -> ResultOut:
    """Boundaries without timestamps: silences, transitions and acoustic changes in the sound, an album's track
    lengths, or given lengths. All of them are marked uncertain."""
    imp = svc.get_import(db, user, import_id)
    if body.method == "silence":
        result = svc.detect_silence(db, imp, noise_db=body.noise_db, min_silence_ms=body.min_silence_ms)
        result.pop("found", None)
    elif body.method == "transitions":
        result = svc.detect_transitions(db, imp, min_length_s=body.min_length_s)
        result.pop("found", None)
    else:
        result = svc.from_album(db, imp, album_id=body.album_id if body.method == "album" else None,
                                durations_ms=body.durations_ms if body.method == "durations" else None)  # fmt: skip
    return ResultOut(compilation=_out(db, imp), **result)


class ProviderIn(Schema):
    provider: str = Field(
        min_length=1, max_length=64, description="A tracklist provider's id (GET …/options)."
    )


@router.post("/{import_id}/from-provider", response_model=ResultOut)
def use_provider(import_id: uuid.UUID, body: ProviderIn, db: DB, user: Importer) -> ResultOut:
    """Chapters from a module that supplies tracklists (an authorized tracklist provider)."""
    imp = svc.get_import(db, user, import_id)
    result = svc.from_provider(db, imp, body.provider)
    return ResultOut(compilation=_out(db, imp), **result)


class ProcessIn(Schema):
    mode: Literal["split", "virtual"]
    root_id: uuid.UUID | None = None
    original: Literal["keep", "archive", "remove"] = "keep"
    create_playlist: bool = True
    accurate: bool = False
    skip_duplicates: bool = True
    replace_in_playlists: list[uuid.UUID] = Field(
        default_factory=list,
        max_length=200,
        description="Playlists holding the recording where the tracks take its place, in order, once every chapter "
        "is made (GET …/playlists lists the ones you can change).",
    )


class SourcePlaylistOut(Schema):
    id: uuid.UUID
    name: str
    kind: str
    owned: bool
    entries: int = Field(description="How many times the recording is in it.")
    replaceable: bool
    reason: str | None = Field(description="Why its entries can't be replaced (smart, kept in sync, rights).")
    suggested: bool = Field(description="Chosen when the import was made (the download's playlist).")


@router.get("/{import_id}/playlists", response_model=Items[SourcePlaylistOut])
def source_playlists(import_id: uuid.UUID, db: DB, user: Importer) -> Items[SourcePlaylistOut]:
    """Your playlists (and ones you can add to) that hold the recording: where the tracks can take its place."""
    from sonara.services.compilations import placement

    imp = svc.get_import(db, user, import_id)
    source = db.get(CompilationSource, imp.source_id)
    if source is None or source.track_id is None:
        return Items(items=[])
    suggested = set((imp.options or {}).get("replace_in_playlists") or [])
    return Items(items=[SourcePlaylistOut(id=p.id, name=p.name, kind=p.kind, owned=p.owned, entries=p.entries,
                                          replaceable=p.replaceable, reason=p.reason, suggested=str(p.id) in suggested)
                        for p in placement.source_playlists(db, user, source.track_id)])  # fmt: skip


@router.post(
    "/{import_id}/process",
    response_model=ImportOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(no_demo("shared_changes"))],
)
def process(import_id: uuid.UUID, body: ProcessIn, db: DB, user: Importer) -> ImportOut:
    """Make the tracks: ``virtual`` (parts that play the original; no copies) or ``split`` (files, needs FFmpeg and
    ``library.manage``). With ``replace_in_playlists`` the tracks take the recording's place in those playlists."""
    imp = svc.start(db, user, svc.get_import(db, user, import_id), mode=body.mode, root_id=body.root_id,
                    original=body.original, create_playlist=body.create_playlist, accurate=body.accurate,
                    skip_duplicates=body.skip_duplicates, replace_in_playlists=body.replace_in_playlists)  # fmt: skip
    return _out(db, imp)


class MaterializeIn(Schema):
    root_id: uuid.UUID | None = None


@router.post(
    "/{import_id}/materialize",
    response_model=ImportOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(no_demo("shared_changes"))],
)
def materialize(import_id: uuid.UUID, body: MaterializeIn, db: DB, user: Importer) -> ImportOut:
    """Turn the virtual tracks of a finished import into files (a new split import of the parts still virtual).
    Each part made into a file replaces its virtual track: playlists, likes and history move to the file."""
    return _out(db, svc.materialize(db, user, svc.get_import(db, user, import_id), root_id=body.root_id))


@router.post("/{import_id}/cancel", response_model=ImportOut)
def cancel(import_id: uuid.UUID, db: DB, user: Importer) -> ImportOut:
    return _out(db, svc.cancel(db, svc.get_import(db, user, import_id)))


@router.delete("/{import_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete(import_id: uuid.UUID, db: DB, user: Importer, remove_virtual_tracks: bool = False) -> Response:
    """Delete the import record. Files and the playlist it made stay; with ``remove_virtual_tracks`` its virtual
    tracks (which own no file) go too."""
    svc.delete_import(
        db, svc.get_import(db, user, import_id), remove_virtual_tracks=remove_virtual_tracks, actor_id=user.id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
