"""Helpers for serializing tracks with per-user state (liked)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Track, User
from sonara.schemas.library import TrackOut
from sonara.services.playback import liked_ids, ratings


def _lufs(db: Session, tracks: Sequence[Track]) -> dict[Any, float]:
    from sqlalchemy import select

    from sonara.core.sql import in_values
    from sonara.models import AudioFeatures

    files = [t.primary_audio_file_id for t in tracks if t.primary_audio_file_id]
    if not files:
        return {}
    return {
        f: float(v)
        for f, v in db.execute(
            select(AudioFeatures.audio_file_id, AudioFeatures.loudness_lufs).where(
                in_values(AudioFeatures.audio_file_id, files), AudioFeatures.status == "ok",
                AudioFeatures.loudness_lufs.isnot(None),
            )
        ).all()
        if v is not None
    }  # fmt: skip


def track_outs(db: Session, user: User, tracks: Sequence[Track]) -> list[TrackOut]:
    from sonara.schemas.library import GenreRef
    from sonara.services.metadata.genres import track_genres

    ids = [t.id for t in tracks]
    liked = liked_ids(db, user, "track", ids)
    rated = ratings(db, user, ids)
    genres = track_genres(db, ids)
    lufs = _lufs(db, tracks)
    with_video = _with_video(db, ids)
    from sonara.services.versions import service as versions

    kinds = versions.active_types(db, ids)
    works = versions.primary_compositions(db, ids)
    outs = [
        TrackOut.from_track(
            t,
            liked=t.id in liked,
            rating=rated.get(t.id),
            lufs=lufs.get(t.primary_audio_file_id) if t.primary_audio_file_id else None,
            genres=[GenreRef(id=g.id, name=g.name, slug=g.slug) for g, _, _ in genres.get(t.id, [])],
        )
        for t in tracks
    ]
    for out in outs:
        out.has_video = out.id in with_video
        out.version_types = kinds.get(out.id, [])
        out.composition_id = works.get(out.id)
    return outs


def _with_video(db: Session, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not ids:
        return set()
    from sqlalchemy import select

    from sonara.core.sql import in_values
    from sonara.models import TrackVideoLink

    return set(db.scalars(select(TrackVideoLink.track_id).where(in_values(TrackVideoLink.track_id, ids),
                                                                TrackVideoLink.status == "confirmed").distinct()))  # fmt: skip
