"""Recording versions, relationships, compositions and version preferences (Phase 18)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select

from sonara.api.deps import DB, CurrentUser, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import NotFound
from sonara.models import Artist, Composition, RecordingRelationship, RecordingVersionAssignment, Track, User
from sonara.schemas.common import Items, Page
from sonara.schemas.library import TrackOut
from sonara.schemas.versions import (
    ArtistVersionsOut,
    AssignmentOut,
    BulkReviewIn,
    CompareOut,
    CompositionArtistOut,
    CompositionGenreOut,
    CompositionIn,
    CompositionOut,
    CompositionRef,
    CompositionUpdate,
    CreditOut,
    CreditsIn,
    GenreDecisionIn,
    GenreSuggestionOut,
    LinkOut,
    ModuleTypesIn,
    OriginalOut,
    RelationshipIn,
    RelationshipOut,
    ReviewOut,
    SimilarityOut,
    SourceIn,
    StatusIn,
    SuggestedTypeOut,
    TrackVersionsOut,
    TypeReviewIn,
    TypesIn,
    VersionEntryOut,
    VersionPreferences,
    VersionTypeIn,
    VersionTypeOut,
    VersionTypeUpdate,
)
from sonara.services.vault import revisions_metadata
from sonara.services.versions import module_types, views
from sonara.services.versions import prefs as prefs_svc
from sonara.services.versions import service as svc

router = APIRouter(tags=["versions"])
Viewer = Annotated[User, Depends(require("library.view"))]
Editor = Annotated[User, Depends(require("metadata.edit"))]
Manager = Annotated[User, Depends(require("library.manage"))]


def _track(db: DB, track_id: uuid.UUID) -> Track:
    track = db.get(Track, track_id)
    if track is None or track.deleted_at is not None:  # Phase 40: a recording in the recycle bin is gone
        raise NotFound("Track not found.")
    return track


def _outs(db: DB, user: User, ids: list[uuid.UUID]) -> dict[uuid.UUID, TrackOut]:
    tracks = list(db.scalars(select(Track).where(Track.id.in_(ids)))) if ids else []
    return {o.id: o for o in track_outs(db, user, tracks)}


def _similarity(rows: list[Any]) -> list[SimilarityOut]:
    return [SimilarityOut(method=r.method, score=r.score, details=r.details or {}, computed_at=r.computed_at)
            for r in rows]  # fmt: skip


def _relationships(
    db: DB, user: User, rows: list[RecordingRelationship], *, with_track: bool = False
) -> list[RelationshipOut]:
    ids = [r.related_track_id for r in rows if r.related_track_id] + (
        [r.track_id for r in rows] if with_track else []
    )
    tracks = _outs(db, user, list(dict.fromkeys(ids)))
    comps = {c.id: c for c in db.scalars(select(Composition).where(
        Composition.id.in_([r.composition_id for r in rows if r.composition_id])))}  # fmt: skip

    def other(r: RecordingRelationship) -> uuid.UUID | None:
        """The recording a link compares this one with: the one it's made from, or its composition's original."""
        if r.related_track_id is not None:
            return r.related_track_id
        comp = comps.get(r.composition_id) if r.composition_id else None
        return comp.original_track_id if comp is not None else None

    measured = svc.similarities(db, [(r.track_id, o) for r in rows if (o := other(r)) is not None])
    return [RelationshipOut.from_row(
        r, composition=CompositionRef.from_row(comps[r.composition_id]) if r.composition_id in comps else None,
        related_track=tracks.get(r.related_track_id) if r.related_track_id else None,
        track=tracks.get(r.track_id) if with_track else None,
        similarity=_similarity(measured.get(frozenset((r.track_id, o)), [])) if (o := other(r)) else [])
        for r in rows]  # fmt: skip


def _track_versions(db: DB, user: User, track: Track) -> TrackVersionsOut:
    v = views.track_versions(db, track)
    ids = (
        [e.track.id for e in v.others] + [t.id for _, t in v.derived_from] + [t.id for _, t in v.derivatives]
    )
    if v.original is not None:
        ids.append(v.original.id)
    outs = _outs(db, user, list(dict.fromkeys(ids)))
    links = _relationships(db, user, [r for _, r in v.compositions])
    measured = svc.similarities(db, [(track.id, i) for i in ids])

    def alike(other_id: uuid.UUID) -> list[SimilarityOut]:
        return _similarity(measured.get(frozenset((track.id, other_id)), []))

    return TrackVersionsOut(
        track_id=track.id,
        types=[AssignmentOut.from_row(a) for a in v.types],
        credits=[CreditOut.from_row(c) for c in v.credits],
        credits_locked=v.credits_locked,
        compositions=links,
        derived_from=[LinkOut(relationship=RelationshipOut.from_row(r, similarity=alike(t.id)), track=outs[t.id],
                              similarity=alike(t.id)) for r, t in v.derived_from if t.id in outs],
        derivatives=[LinkOut(relationship=RelationshipOut.from_row(r, similarity=alike(t.id)), track=outs[t.id],
                             similarity=alike(t.id)) for r, t in v.derivatives if t.id in outs],
        other_versions=[VersionEntryOut(track=outs[e.track.id], types=e.types, relation=e.relation, status=e.status,
                                        relationship_id=e.relationship_id, confidence=e.confidence,
                                        similarity=alike(e.track.id))
                        for e in v.others if e.track.id in outs],
        original=OriginalOut(track=outs.get(v.original.id) if v.original else None, missing=v.original_missing,
                             title=v.original_title, artist=v.original_artist),
        source_title=track.source_title, source_description=track.source_description,
        genre_suggestions=[GenreSuggestionOut(id=g.id, name=g.name, slug=g.slug, reason=row.reason,
                                              confidence=row.confidence, evidence=row.evidence)
                           for g, row in svc.genre_suggestions(db, track.id)],
    )  # fmt: skip


# --- version types --------------------------------------------------------------------------------------------


@router.get("/version-types", response_model=Items[VersionTypeOut])
def list_types(db: DB, _: Viewer) -> Items[VersionTypeOut]:
    return Items(items=[VersionTypeOut.from_row(t, n) for t, n in svc.list_types(db)])


@router.post("/version-types", response_model=VersionTypeOut, status_code=status.HTTP_201_CREATED)
def create_type(body: VersionTypeIn, db: DB, user: Manager) -> VersionTypeOut:
    """Add a version type. ``keywords`` (plain words or phrases) let detection find it in titles' decorations."""
    return VersionTypeOut.from_row(svc.create_type(db, user, slug=body.slug, name=body.name, description=body.description,
                                                   category=body.category, same_performance=body.same_performance,
                                                   keywords=body.keywords))  # fmt: skip


@router.patch("/version-types/{slug}", response_model=VersionTypeOut)
def update_type(slug: str, body: VersionTypeUpdate, db: DB, _: Manager) -> VersionTypeOut:
    return VersionTypeOut.from_row(svc.update_type(db, slug, body.model_dump(exclude_unset=True)))


@router.delete("/version-types/{slug}", status_code=status.HTTP_204_NO_CONTENT)
def delete_type(slug: str, db: DB, _: Manager) -> Response:
    svc.delete_type(db, slug)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/version-types/{slug}/tracks", response_model=Page[TrackOut])
def tracks_of_type(slug: str, db: DB, user: Viewer, limit: Annotated[int, Query(ge=1, le=200)] = 50,
                   cursor: Annotated[str | None, Query(max_length=20)] = None) -> Page[TrackOut]:  # fmt: skip
    """Browse recordings of one version type (confirmed and suggested), newest first."""
    kind = svc.get_type(db, slug)
    if not kind.active:
        return Page(
            items=[], next_cursor=None
        )  # a type of a module that's switched off or removed isn't browsed
    offset = int(cursor) if cursor and cursor.isdigit() else 0
    rows = list(db.scalars(
        select(Track).join(RecordingVersionAssignment, RecordingVersionAssignment.track_id == Track.id)
        .where(RecordingVersionAssignment.version_slug == slug, RecordingVersionAssignment.status != "rejected",
               Track.available.is_(True))
        .order_by(Track.added_at.desc(), Track.id).limit(limit + 1).offset(offset)
    ))  # fmt: skip
    return Page(
        items=track_outs(db, user, rows[:limit]),
        next_cursor=str(offset + limit) if len(rows) > limit else None,
    )


# --- one recording --------------------------------------------------------------------------------------------


@router.get("/tracks/{track_id}/versions", response_model=TrackVersionsOut)
def track_versions(track_id: uuid.UUID, db: DB, user: Viewer) -> TrackVersionsOut:
    """Version types, credits, compositions, what it derives from, and the other versions (Other Versions)."""
    return _track_versions(db, user, _track(db, track_id))


@router.post("/tracks/{track_id}/versions/detect", response_model=TrackVersionsOut)
def detect_versions(track_id: uuid.UUID, db: DB, user: Editor) -> TrackVersionsOut:
    """Run detection now (local evidence; MusicBrainz relationships run in the background pass)."""
    track = _track(db, track_id)
    svc.detect_track(db, track)
    return _track_versions(db, user, track)


@router.put("/tracks/{track_id}/version-types", response_model=TrackVersionsOut)
def set_types(track_id: uuid.UUID, body: TypesIn, db: DB, user: Editor) -> TrackVersionsOut:
    """Set the version types exactly (they are confirmed; others are rejected and not suggested again)."""
    track = _track(db, track_id)
    svc.set_types(db, user, track, body.types)
    return _track_versions(db, user, track)


@router.put("/tracks/{track_id}/version-types/module", response_model=list[AssignmentOut])
def module_types_for_track(
    track_id: uuid.UUID, body: ModuleTypesIn, db: DB, user: Viewer
) -> list[AssignmentOut]:
    """The calling module's version types for a track (modules granted ``versions:write`` only), replacing what it
    said before. Each is kept as the module's source on the assignment (origin ``module``): confirmed from the
    ``type_auto_confirm`` setting, a suggestion below it. People's decisions are never changed."""
    rows = module_types.assign(db, user, track_id, [t.model_dump() for t in body.types])
    return [AssignmentOut.from_row(r) for r in rows]


@router.delete("/tracks/{track_id}/version-types/module", status_code=status.HTTP_204_NO_CONTENT)
def withdraw_module_types(track_id: uuid.UUID, db: DB, user: Viewer) -> Response:
    module_types.withdraw(db, user, track_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/tracks/{track_id}/source", response_model=TrackVersionsOut)
def set_source(track_id: uuid.UUID, body: SourceIn, db: DB, user: Editor) -> TrackVersionsOut:
    """Edit the source title (where the file came from, such as a video title) and the start of the source's
    description. Detection reads them again; the display title doesn't change."""
    track = _track(db, track_id)
    svc.set_source(db, user, track, body.model_dump(exclude_unset=True))
    return _track_versions(db, user, track)


@router.post("/tracks/{track_id}/genre-suggestions/{genre_id}", response_model=TrackVersionsOut)
def decide_genre(
    track_id: uuid.UUID, genre_id: uuid.UUID, body: GenreDecisionIn, db: DB, user: Editor
) -> TrackVersionsOut:
    """Accept a genre suggestion (it's added to the track's genres, as an edit you can undo) or dismiss it."""
    track = _track(db, track_id)
    svc.decide_genre(db, user, track, genre_id, body.status)
    return _track_versions(db, user, track)


@router.get("/tracks/{track_id}/versions/compare", response_model=CompareOut)
def compare(track_id: uuid.UUID, db: DB, user: Viewer, other: Annotated[uuid.UUID, Query()]) -> CompareOut:
    """What Sonara measured between two recordings (fingerprints, tempo and key, the audio compared after undoing a
    speed or pitch change) and the links between them."""
    track, them = _track(db, track_id), _track(db, other)
    measured = svc.similarities(db, [(track.id, them.id)]).get(frozenset((track.id, them.id)), [])
    rows = list(db.scalars(select(RecordingRelationship).where(
        RecordingRelationship.kind == "derived_from", RecordingRelationship.status != "rejected",
        ((RecordingRelationship.track_id == track.id) & (RecordingRelationship.related_track_id == them.id))
        | ((RecordingRelationship.track_id == them.id) & (RecordingRelationship.related_track_id == track.id)))))  # fmt: skip
    return CompareOut(track_id=track.id, other_id=them.id, similarity=_similarity(measured),
                      relationships=_relationships(db, user, rows))  # fmt: skip


@router.put("/tracks/{track_id}/credits", response_model=TrackVersionsOut)
def set_credits(track_id: uuid.UUID, body: CreditsIn, db: DB, user: Editor) -> TrackVersionsOut:
    """Replace the credits (original artist, cover artist, remixer, editor, producer, …). Locks them."""
    track = _track(db, track_id)
    svc.set_credits(db, user, track, [c.model_dump() for c in body.credits])
    return _track_versions(db, user, track)


@router.delete("/tracks/{track_id}/credits/lock", response_model=TrackVersionsOut)
def unlock_credits(track_id: uuid.UUID, db: DB, user: Editor) -> TrackVersionsOut:
    track = _track(db, track_id)
    with revisions_metadata.recording(db, user, [track.id], ("credits",), action="credits",
                                      summary="Credits unlocked"):  # fmt: skip
        svc.unlock_credits(db, track)
    return _track_versions(db, user, track)


@router.post(
    "/tracks/{track_id}/relationships", response_model=RelationshipOut, status_code=status.HTTP_201_CREATED
)
def add_relationship(track_id: uuid.UUID, body: RelationshipIn, db: DB, user: Editor) -> RelationshipOut:
    track = _track(db, track_id)
    row = svc.add_relationship(db, user, track, kind=body.kind, composition_id=body.composition_id,
                               related_track_id=body.related_track_id,
                               new_composition=body.new_composition.model_dump() if body.new_composition else None)  # fmt: skip
    return _relationships(db, user, [row])[0]


@router.patch("/relationships/{relationship_id}", response_model=RelationshipOut)
def review_relationship(relationship_id: uuid.UUID, body: StatusIn, db: DB, user: Editor) -> RelationshipOut:
    row = svc.review_relationship(db, user, svc.get_relationship(db, relationship_id), body.status)
    return _relationships(db, user, [row])[0]


@router.delete("/relationships/{relationship_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_relationship(relationship_id: uuid.UUID, db: DB, user: Editor, forget: bool = False) -> Response:
    svc.delete_relationship(db, user, svc.get_relationship(db, relationship_id), forget=forget)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- review ---------------------------------------------------------------------------------------------------


@router.get("/versions/review", response_model=ReviewOut)
def review_queue(db: DB, user: Editor, limit: Annotated[int, Query(ge=1, le=200)] = 50,
                 offset: Annotated[int, Query(ge=0)] = 0) -> ReviewOut:  # fmt: skip
    """Suggested relationships (best first) and suggested version types."""
    rows, total = svc.review_queue(db, limit=limit, offset=offset)
    suggested = svc.suggested_types(db, limit=limit)
    outs = _outs(db, user, [a.track_id for a in suggested])
    return ReviewOut(relationships=_relationships(db, user, rows, with_track=True), total=total,
                     types=[SuggestedTypeOut(track=outs[a.track_id], type=AssignmentOut.from_row(a))
                            for a in suggested if a.track_id in outs])  # fmt: skip


@router.post("/versions/review", response_model=Items[RelationshipOut])
def bulk_review(body: BulkReviewIn, db: DB, user: Editor) -> Items[RelationshipOut]:
    rows = [svc.review_relationship(db, user, svc.get_relationship(db, rid), body.status)
            for rid in dict.fromkeys(body.relationship_ids)]  # fmt: skip
    return Items(items=_relationships(db, user, rows))


@router.post("/versions/review/types", status_code=status.HTTP_204_NO_CONTENT)
def review_type(body: TypeReviewIn, db: DB, user: Editor) -> Response:
    svc.review_type(db, user, body.track_id, body.slug, body.status)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- compositions ---------------------------------------------------------------------------------------------


def _composition(db: DB, user: User, row: Composition) -> CompositionOut:
    members = svc.composition_members(db, [row.id]).get(row.id, [])
    ids = [m.track_id for m in members] + ([row.original_track_id] if row.original_track_id else [])
    outs = _outs(db, user, list(dict.fromkeys(ids)))
    kinds = svc.active_types(db, [m.track_id for m in members])
    plays = views.composition_plays(db, user, row.id)
    recordings = [VersionEntryOut(track=outs[m.track_id], types=kinds.get(m.track_id, []),
                                  relation="original" if m.track_id == row.original_track_id else "version",
                                  status=m.status, relationship_id=m.id, confidence=m.confidence,
                                  plays=plays.get(m.track_id, 0))
                  for m in members if m.track_id in outs]  # fmt: skip
    recordings.sort(key=lambda e: (e.relation != "original", e.status != "confirmed", -(e.plays or 0)))
    return CompositionOut(
        id=row.id, title=row.title, musicbrainz_work_id=row.musicbrainz_work_id, iswc=row.iswc, language=row.language,
        notes=row.notes, origin=row.origin, verified=row.verified, original_artist=row.original_artist_name,
        original_track=outs.get(row.original_track_id) if row.original_track_id else None,
        artists=[CompositionArtistOut(name=a.name, role=a.role, artist_id=a.artist_id)
                 for a in svc.composition_artists(db, row.id)],
        genres=[CompositionGenreOut(id=g.id, name=g.name, slug=g.slug, source=cg.source)
                for g, cg in svc.composition_genres(db, row.id)],
        recordings=recordings, plays=sum(plays.values()), updated_at=row.updated_at,
    )  # fmt: skip


@router.get("/compositions", response_model=Page[CompositionRef])
def list_compositions(db: DB, _: Viewer, q: Annotated[str | None, Query(max_length=200)] = None,
                      genre_id: uuid.UUID | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50,
                      cursor: Annotated[str | None, Query(max_length=20)] = None) -> Page[CompositionRef]:  # fmt: skip
    """Compositions by title or original artist; ``genre_id`` browses the compositions of a genre (and its
    sub-genres), which is separate from the genres of each recording."""
    offset = int(cursor) if cursor and cursor.isdigit() else 0
    rows, total = svc.search_compositions(db, q, limit=limit, offset=offset, genre_id=genre_id)
    return Page(items=[CompositionRef.from_row(c) for c in rows],
                next_cursor=str(offset + limit) if offset + limit < total else None)  # fmt: skip


@router.post("/compositions", response_model=CompositionOut, status_code=status.HTTP_201_CREATED)
def create_composition(body: CompositionIn, db: DB, user: Editor) -> CompositionOut:
    row = svc.create_composition(db, user, **body.model_dump())
    return _composition(db, user, row)


@router.get("/compositions/{composition_id}", response_model=CompositionOut)
def get_composition(composition_id: uuid.UUID, db: DB, user: Viewer) -> CompositionOut:
    return _composition(db, user, svc.get_composition(db, composition_id))


@router.patch("/compositions/{composition_id}", response_model=CompositionOut)
def update_composition(
    composition_id: uuid.UUID, body: CompositionUpdate, db: DB, user: Editor
) -> CompositionOut:
    fields = body.model_dump(exclude_unset=True)
    if body.artists is not None:
        fields["artists"] = [a.model_dump() for a in body.artists]
    row = svc.update_composition(db, user, svc.get_composition(db, composition_id), fields)
    return _composition(db, user, row)


@router.put("/compositions/{composition_id}/genres", response_model=CompositionOut)
def set_composition_genres(
    composition_id: uuid.UUID, genre_ids: list[uuid.UUID], db: DB, user: Editor
) -> CompositionOut:
    row = svc.get_composition(db, composition_id)
    svc.set_composition_genres(db, row, genre_ids)
    return _composition(db, user, row)


@router.post("/compositions/{composition_id}/merge", response_model=CompositionOut)
def merge_composition(
    composition_id: uuid.UUID, into: Annotated[uuid.UUID, Query()], db: DB, user: Editor
) -> CompositionOut:
    """Move this composition's recordings, genres and artists into ``into`` and delete it."""
    target = svc.merge_compositions(
        db, user, svc.get_composition(db, composition_id), svc.get_composition(db, into)
    )
    return _composition(db, user, target)


@router.delete("/compositions/{composition_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_composition(composition_id: uuid.UUID, db: DB, user: Editor) -> Response:
    """Delete the composition; its recordings stay."""
    svc.delete_composition(db, user, svc.get_composition(db, composition_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- artists and preferences ----------------------------------------------------------------------------------


@router.get("/artists/{artist_id}/versions", response_model=ArtistVersionsOut)
def artist_versions(artist_id: uuid.UUID, db: DB, user: Viewer) -> ArtistVersionsOut:
    if db.get(Artist, artist_id) is None:
        raise NotFound("Artist not found.")
    sections = views.artist_versions(db, artist_id)
    outs = _outs(db, user, list({i for ids in sections.values() for i in ids}))
    return ArtistVersionsOut(**{name: [outs[i] for i in ids if i in outs] for name, ids in sections.items()})


@router.get("/me/version-preferences", response_model=VersionPreferences)
def get_preferences(db: DB, user: CurrentUser) -> VersionPreferences:
    p = prefs_svc.load(db, user)
    return VersionPreferences(mode=p.mode, preferred_types=p.preferred_types, excluded_types=p.excluded_types,
                              explicit=p.explicit, separate_versions=p.separate_versions,
                              substitute_in_imports=p.substitute_in_imports)  # fmt: skip


@router.put("/me/version-preferences", response_model=VersionPreferences)
def set_preferences(body: VersionPreferences, db: DB, user: CurrentUser) -> VersionPreferences:
    prefs_svc.save(db, user, body.model_dump())
    return get_preferences(db, user)
