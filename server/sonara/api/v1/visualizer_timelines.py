"""Sonara Visualizer (Phase 44), timelines: choreographies for one recording (``/visualizer/timelines``). Builder S2.
Who may call, limits and sizes: ``api/visualizer_common.py``. API keys don't reach them.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Annotated, Any, Literal

from fastapi import Query, Response

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizReader,
    body_limit,
    limit_imports,
    limit_writes,
    refuse_demo,
    visualizer_router,
)
from sonara.models import Track, User
from sonara.schemas.common import Storable
from sonara.schemas.library import artwork_url
from sonara.schemas.visualizer import VisualizerNoteOut, VisualizerPackageOut
from sonara.schemas.visualizer_analysis import VisualizerAnalysisPending
from sonara.schemas.visualizer_timelines import (
    VisualizerMarker,
    VisualizerProposal,
    VisualizerProposalsIn,
    VisualizerProposalsOut,
    VisualizerRecording,
    VisualizerTimelineCandidate,
    VisualizerTimelineCopyIn,
    VisualizerTimelineCreate,
    VisualizerTimelineDetail,
    VisualizerTimelineImport,
    VisualizerTimelineImported,
    VisualizerTimelineMatch,
    VisualizerTimelineOut,
    VisualizerTimelinePage,
    VisualizerTimelinePreset,
    VisualizerTimelineRef,
    VisualizerTimelineSaved,
    VisualizerTimelineTrack,
    VisualizerTimelineUpdate,
    VisualizerTrackTimelines,
    VisualizerTrackTimelinesList,
)
from sonara.services.visualizer import documents, recordings, registry, timeline_documents, timelines

router = visualizer_router()

Name = Annotated[Storable, Query(max_length=100, description="In names, and in the song's title and artist")]


# --- answers --------------------------------------------------------------------------------------------------------------


def _track_out(track: Track) -> VisualizerTimelineTrack:
    audio, album = track.primary_audio_file, track.album
    art = (audio.artwork_id if audio else None) or (album.artwork_id if album else None)
    return VisualizerTimelineTrack(
        id=track.id, title=track.title, artist=", ".join(a.name for a in track.display_artists),
        duration_ms=track.duration_ms, artwork_url=artwork_url(art), available=track.available,
    )  # fmt: skip


def _fields(found: timelines.Found, user: User) -> dict[str, Any]:
    row = found.row
    meta, known = row.document["meta"], row.recording or {}
    return {
        "id": row.id, "name": row.name, **{k: meta[k] for k in ("description", "author", "license")},
        "mine": row.user_id == user.id, "shared_by": found.owner, "visibility": row.visibility, "enabled": row.enabled,
        "origin": row.origin,
        "package": VisualizerPackageOut(id=row.ref, version=row.ref_version) if row.ref else None,
        "track": _track_out(found.track) if found.track is not None else None, "track_state": found.track_state,
        "recording": VisualizerRecording(title=known.get("title", ""), artist=known.get("artist", ""),
                                         duration_ms=known.get("duration_ms"), isrc=known.get("isrc"), mbid=known.get("mbid")),
        "needs_check": found.needs_check, "off_ms": found.off_ms,
        "markers": len(row.document["markers"]), "tracks": len(row.document["tracks"]),
        "flashing": timeline_documents.flashing(row.document),
        "version": row.version, "created_at": row.created_at, "updated_at": row.updated_at,
    }  # fmt: skip


def _detail(db: DB, found: timelines.Found, user: User) -> VisualizerTimelineDetail:
    names = timelines.preset_names(db, user, found.row.document)
    named = [VisualizerTimelinePreset(ref=ref, name=name) for ref, name in names.items()]
    return VisualizerTimelineDetail(**_fields(found, user), document=found.document, presets=named)


def _notes(found: Iterable[documents.Note]) -> list[VisualizerNoteOut]:
    return [VisualizerNoteOut(path=n.path, code=n.code, message=n.message) for n in found]


def _saved(
    db: DB, found: timelines.Found, user: User, notes: Iterable[documents.Note] = ()
) -> VisualizerTimelineSaved:
    return VisualizerTimelineSaved(timeline=_detail(db, found, user), notes=_notes(notes))


def _match(found: recordings.Match) -> VisualizerTimelineMatch:
    return VisualizerTimelineMatch(state=found.state, basis=found.basis, candidates=[
        VisualizerTimelineCandidate.model_validate(
            {"track": _track_out(c.track), "basis": c.basis, "score": c.score, "problem": c.problem})
        for c in found.candidates
    ])  # fmt: skip


# --- reading --------------------------------------------------------------------------------------------------------------


@router.get("/timelines")
def visualizer_timelines_list(
    db: DB,
    user: VizReader,
    q: Name = "",
    origin: Annotated[
        Literal["mine", "shared"] | None, Query(description="``shared``: by others here")
    ] = None,
    track_id: Annotated[uuid.UUID | None, Query(description="Only those of this song")] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 30,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
) -> VisualizerTimelinePage:
    """Your timelines, and those others share for songs you can play. The one changed last comes first."""
    found, following = timelines.listing(
        db, user, q=q, origin=origin, track_id=track_id, limit=limit, cursor=cursor
    )
    items = [VisualizerTimelineOut(**_fields(f, user)) for f in found]
    return VisualizerTimelinePage(items=items, next_cursor=following)


@router.get("/timelines/for-track")
def visualizer_timelines_for_tracks(
    ids: Annotated[list[uuid.UUID], Query(min_length=1, max_length=timelines.MAX_TRACKS)],
    db: DB,
    user: VizReader,
) -> VisualizerTrackTimelinesList:
    """The timelines of the songs in a queue, in its order, with the one of yours that plays by itself. Songs you can't see
    are left out. What is in a timeline: ``GET /visualizer/timelines/{id}``."""
    items = []
    for song in timelines.for_tracks(db, user, ids):
        listed = [
            VisualizerTimelineRef(
                id=f.row.id, name=f.row.name, mine=f.row.user_id == user.id, shared_by=f.owner, enabled=f.row.enabled,
                needs_check=f.needs_check, version=f.row.version, updated_at=f.row.updated_at)
            for f in song.timelines
        ]  # fmt: skip
        items.append(VisualizerTrackTimelines(track_id=song.track_id, plays=song.plays, timelines=listed))
    return VisualizerTrackTimelinesList(items=items)


@router.get("/timelines/{timeline_id}")
def visualizer_timeline(timeline_id: uuid.UUID, db: DB, user: VizReader) -> VisualizerTimelineDetail:
    """One timeline with its document."""
    return _detail(db, timelines.get(db, user, timeline_id), user)


@router.get("/timelines/{timeline_id}/export", response_class=Response)
def visualizer_timeline_export(timeline_id: uuid.UUID, db: DB, user: VizReader) -> Response:
    """A timeline as a file. It says which recording it's for (title, artist, length, ISRC, MusicBrainz id, the SHA-256 of the
    audio file), and holds no lyrics, no sound and nothing about you."""
    file = timelines.export(db, user, timeline_id)
    return Response(file.data, media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="{file.name}"', "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff"})  # fmt: skip


# --- making and changing ----------------------------------------------------------------------------------------------------


@router.post("/timelines", status_code=201)
@body_limit(registry.BODY_DOCUMENT)
def visualizer_timeline_create(
    body: VisualizerTimelineCreate, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerTimelineSaved:
    """A new timeline for a song. The server fills in which recording it is."""
    limit_writes(limiter, user)
    if body.visibility == "server":
        refuse_demo(user, "public_sharing")
    found, notes = timelines.create(db, user, body.track_id, document=body.document, name=body.name, enabled=body.enabled,
                                    visibility=body.visibility)  # fmt: skip
    return _saved(db, found, user, notes)


@router.post(
    "/timelines/proposals",
    response_model=VisualizerProposalsOut,
    responses={202: {"model": VisualizerAnalysisPending}},
)
def visualizer_timeline_proposals(
    body: VisualizerProposalsIn, db: DB, user: VizReader, response: Response
) -> Any:
    """Markers for the parts of a song as the server hears them. Nothing is saved. 202 and the refusals are those of
    ``GET /visualizer/analysis``."""
    answer, found = timelines.proposals(db, user, body.track_id)
    if answer.stored is None:
        waiting = VisualizerAnalysisPending.model_validate(
            {"state": answer.state, "reason": answer.reason, "retry_after_ms": answer.retry_after_ms}
        )
        return Response(waiting.model_dump_json(), status_code=202, media_type="application/json",
                        headers={"Cache-Control": "no-store"})  # fmt: skip
    items = [VisualizerProposal(marker=VisualizerMarker.model_validate(p.marker), confidence=p.confidence, energy=p.energy)
             for p in found]  # fmt: skip
    head = answer.stored.head
    return VisualizerProposalsOut(basis="estimated", covers_ms=head["covers_ms"], duration_ms=head["duration_ms"], items=items)  # fmt: skip


@router.post("/timelines/import", status_code=201)
@body_limit(registry.BODY_DOCUMENT)
def visualizer_timeline_import(
    body: VisualizerTimelineImport, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerTimelineImported:
    """Keep a file as a timeline of yours, linked to the song it was made for: the same file, the same ISRC or MusicBrainz id,
    or the same title, artist and length. Never to another version of the song."""
    limit_imports(limiter, user)
    done = timelines.import_file(db, user, body.document, track_id=body.track_id, name=body.name)
    detail = _detail(db, done.found, user)
    return VisualizerTimelineImported(timeline=detail, notes=_notes(done.notes), match=_match(done.match))


@router.patch("/timelines/{timeline_id}")
@body_limit(registry.BODY_DOCUMENT)
def visualizer_timeline_update(
    timeline_id: uuid.UUID, body: VisualizerTimelineUpdate, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerTimelineSaved:
    """Change one of yours: what is in it, its name, the song it's for, whether it plays and who sees it."""
    limit_writes(limiter, user)
    if body.visibility == "server":
        refuse_demo(user, "public_sharing")
    found, notes = timelines.update(
        db, user, timeline_id, version=body.version, document=body.document, name=body.name, enabled=body.enabled,
        visibility=body.visibility, track_id=body.track_id, timing_checked=body.timing_checked)  # fmt: skip
    return _saved(db, found, user, notes)


@router.post("/timelines/{timeline_id}/copy", status_code=201)
def visualizer_timeline_copy(
    timeline_id: uuid.UUID,
    db: DB,
    user: VizEditor,
    limiter: Limiter,
    body: VisualizerTimelineCopyIn | None = None,
) -> VisualizerTimelineSaved:
    """Your own copy of a timeline you can see. A copy of one of yours starts switched off."""
    limit_writes(limiter, user)
    found = timelines.copy(db, user, timeline_id, name=body.name if body is not None else None)
    return _saved(db, found, user)


@router.delete("/timelines/{timeline_id}", status_code=204)
def visualizer_timeline_delete(timeline_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter) -> Response:
    """Delete one of yours."""
    limit_writes(limiter, user)
    timelines.delete(db, user, timeline_id)
    return Response(status_code=204)
