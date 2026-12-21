"""Moods, activities, languages, audio analysis and the classification review dashboard."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select

from sonara.api.deps import DB, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import NotFound, ServiceUnavailable
from sonara.models import AudioFeatures, Mood, Track, User
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.schemas.library import TrackOut
from sonara.services.analysis import decode, fingerprint
from sonara.services.analysis import service as analysis
from sonara.services.analysis.features import ANALYZER_VERSION
from sonara.services.metadata import categories, editor
from sonara.worker import dispatch

router = APIRouter(tags=["metadata"])
Viewer = Annotated[User, Depends(require("library.view"))]
Editor = Annotated[User, Depends(require("metadata.edit"))]
NOT_INCLUDED = ["instrumentalness", "vocal_presence", "acousticness", "embeddings", "gpu_acceleration"]


class MoodOut(Schema):
    id: uuid.UUID
    name: str
    slug: str
    kind: str
    description: str | None
    track_count: int

    @classmethod
    def from_mood(cls, mood: Mood, count: int) -> MoodOut:
        return cls(id=mood.id, name=mood.name, slug=mood.slug, kind=mood.kind, description=mood.description,
                   track_count=count)  # fmt: skip


class MoodsOut(Schema):
    moods: list[MoodOut]
    activities: list[MoodOut]


class LanguageOut(Schema):
    code: str
    track_count: int


class FeaturesOut(Schema):
    status: str
    error: str | None
    analyzer_version: int
    duration_ms: int | None
    covers_ms: int | None  # the analysis heard this much of it (long songs: the beginning)
    loudness_lufs: float | None
    loudness_range_lu: float | None
    peak_dbfs: float | None
    bpm: float | None
    bpm_confidence: float | None
    key: str | None
    mode: str | None
    camelot: str | None
    key_confidence: float | None
    energy_estimate: float | None
    danceability_estimate: float | None
    leading_silence_ms: int | None
    trailing_silence_ms: int | None
    analyzed_at: UTCDateTime
    stale: bool
    not_included: list[str]

    @classmethod
    def from_row(cls, f: AudioFeatures, track: Track, *, stale: bool) -> FeaturesOut:
        duration_ms, covers_ms = analysis.lengths(track, f)
        return cls(
            status=f.status, error=f.error, analyzer_version=f.analyzer_version, duration_ms=duration_ms, covers_ms=covers_ms,
            loudness_lufs=f.loudness_lufs, loudness_range_lu=f.loudness_range_lu, peak_dbfs=f.peak_dbfs, bpm=f.bpm,
            bpm_confidence=f.bpm_confidence, key=f.musical_key, mode=f.mode, camelot=f.camelot,
            key_confidence=f.key_confidence, energy_estimate=f.energy, danceability_estimate=f.danceability,
            leading_silence_ms=f.leading_silence_ms, trailing_silence_ms=f.trailing_silence_ms,
            analyzed_at=f.analyzed_at, stale=stale, not_included=NOT_INCLUDED,
        )  # fmt: skip


class TrackAnalysisOut(Schema):
    features: FeaturesOut | None


class AnalysisStatusOut(Schema):
    enabled: bool
    ffmpeg_available: bool
    fpcalc_available: bool
    fingerprints: dict[str, int]
    problem: str | None
    analyzer_version: int
    max_minutes: int
    counts: dict[str, int]
    not_included: list[str]


class SuggestionOut(Schema):
    id: uuid.UUID
    name: str
    kind: str
    source: str
    confidence: float


class MoodReviewItem(Schema):
    track: TrackOut
    suggestions: list[SuggestionOut]


class MoodReviewOut(Schema):
    items: list[MoodReviewItem]
    total: int


@router.get("/moods", response_model=MoodsOut)
def list_moods(db: DB, _: Viewer) -> MoodsOut:
    items = categories.list_moods(db)
    return MoodsOut(
        moods=[MoodOut.from_mood(m, n) for m, n in items if m.kind == "mood"],
        activities=[MoodOut.from_mood(m, n) for m, n in items if m.kind == "activity"],
    )


@router.get("/moods/{mood_id}", response_model=MoodOut)
def get_mood(mood_id: uuid.UUID, db: DB, _: Viewer) -> MoodOut:
    mood = categories.get_mood(db, mood_id)
    return MoodOut.from_mood(mood, next((n for m, n in categories.list_moods(db) if m.id == mood.id), 0))


@router.get("/languages", response_model=Items[LanguageOut])
def list_languages(db: DB, _: Viewer) -> Items[LanguageOut]:
    return Items(items=[LanguageOut(code=c, track_count=n) for c, n in categories.language_counts(db)])


@router.post("/tracks/{track_id}/moods/{mood_id}/accept", status_code=status.HTTP_204_NO_CONTENT)
def accept_mood(track_id: uuid.UUID, mood_id: uuid.UUID, db: DB, _: Editor) -> Response:
    editor.get_track(db, track_id)
    categories.decide(db, track_id, mood_id, "accepted")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/tracks/{track_id}/moods/{mood_id}/dismiss", status_code=status.HTTP_204_NO_CONTENT)
def dismiss_mood(track_id: uuid.UUID, mood_id: uuid.UUID, db: DB, _: Editor) -> Response:
    editor.get_track(db, track_id)
    categories.decide(db, track_id, mood_id, "dismissed")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/tracks/{track_id}/moods/{mood_id}/decision", status_code=status.HTTP_204_NO_CONTENT)
def clear_decision(track_id: uuid.UUID, mood_id: uuid.UUID, db: DB, _: Editor) -> Response:
    editor.get_track(db, track_id)
    categories.decide(db, track_id, mood_id, None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _stale(db: DB, track: Track, features: AudioFeatures) -> bool:
    from sonara.models import AudioFile

    audio = db.get(AudioFile, features.audio_file_id)
    return bool(
        features.analyzer_version < ANALYZER_VERSION
        or audio is None
        or audio.size_bytes != features.file_size
        or audio.mtime != features.file_mtime
    )


@router.get("/tracks/{track_id}/analysis", response_model=TrackAnalysisOut)
def track_analysis(track_id: uuid.UUID, db: DB, _: Viewer) -> TrackAnalysisOut:
    track = editor.get_track(db, track_id)
    features = analysis.features_for_track(db, track)
    return TrackAnalysisOut(
        features=FeaturesOut.from_row(features, track, stale=_stale(db, track, features))
        if features
        else None
    )


@router.get("/tracks/{track_id}/waveform")
def track_waveform(track_id: uuid.UUID, db: DB, _: Viewer, response: Response) -> dict[str, object]:
    """Loudness bars (0-255) for a waveform progress bar, from the track's audio analysis. They show the first
    ``covers_ms`` of the song: less than ``duration_ms`` when it's longer than what the server analyzes."""
    track = editor.get_track(db, track_id)
    features = analysis.features_for_track(db, track)
    if features is None or not features.waveform:
        raise NotFound(
            "This track has no waveform yet: it hasn't been analyzed (again) since waveforms were added."
        )
    response.headers["Cache-Control"] = "private, max-age=86400"
    duration_ms, covers_ms = analysis.lengths(track, features)
    return {
        "bars": list(features.waveform),
        "count": len(features.waveform),
        "duration_ms": duration_ms,
        "covers_ms": covers_ms,
    }


@router.post("/tracks/{track_id}/analysis", response_model=TrackAnalysisOut)
def analyze_now(track_id: uuid.UUID, db: DB, _: Editor) -> TrackAnalysisOut:
    track = editor.get_track(db, track_id)
    try:
        features = analysis.analyze_track_now(db, track)
    except decode.FFmpegMissing as exc:
        raise ServiceUnavailable(str(exc)) from exc
    return TrackAnalysisOut(features=FeaturesOut.from_row(features, track, stale=False))


@router.get("/metadata/analysis", response_model=AnalysisStatusOut)
def analysis_status(db: DB, _: Editor) -> AnalysisStatusOut:
    cfg = analysis.settings(db)
    return AnalysisStatusOut(
        enabled=cfg.enabled,
        ffmpeg_available=decode.ffmpeg_binary() is not None,
        fpcalc_available=fingerprint.fpcalc_binary() is not None,
        fingerprints=analysis.fingerprint_counts(db),
        problem=analysis.last_problem(),
        analyzer_version=ANALYZER_VERSION,
        max_minutes=cfg.max_minutes,
        counts=analysis.counts(db),
        not_included=NOT_INCLUDED,
    )


@router.post("/metadata/analysis/run", status_code=status.HTTP_202_ACCEPTED)
def run_analysis(db: DB, _: Editor) -> dict[str, bool]:
    dispatch.enqueue_after_commit(db, "analysis.run", queue="analysis")
    return {"queued": True}


@router.get("/metadata/review")
def review_summary(db: DB, _: Editor) -> dict[str, int]:
    return categories.review_counts(db)


@router.get("/metadata/review/moods", response_model=MoodReviewOut)
def review_moods(
    db: DB,
    user: Editor,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> MoodReviewOut:
    available = list(
        db.scalars(select(Track.id).where(Track.available.is_(True)).order_by(Track.added_at.desc()))
    )
    pending = categories.suggestions(db, available)
    ordered = [t for t in available if t in pending]
    page = ordered[offset : offset + limit]
    tracks = {t.id: t for t in db.scalars(select(Track).where(Track.id.in_(page)))}
    outs = {o.id: o for o in track_outs(db, user, [tracks[t] for t in page if t in tracks])}
    names: dict[uuid.UUID, Any] = {m.id: m for m in db.scalars(select(Mood))}
    return MoodReviewOut(
        items=[
            MoodReviewItem(
                track=outs[t],
                suggestions=[
                    SuggestionOut(id=m, name=names[m].name, kind=names[m].kind, source=s, confidence=c)
                    for m, s, c in pending[t]
                ],
            )
            for t in page
            if t in outs
        ],
        total=len(ordered),
    )
