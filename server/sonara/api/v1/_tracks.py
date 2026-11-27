"""Helpers for serializing tracks with per-user state (liked)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.orm import Session

from sonara.models import Track, User
from sonara.schemas.library import TrackOut
from sonara.services.playback import liked_ids, ratings


def track_outs(db: Session, user: User, tracks: Sequence[Track]) -> list[TrackOut]:
    from sonara.schemas.library import GenreRef
    from sonara.services.metadata.genres import track_genres

    ids = [t.id for t in tracks]
    liked = liked_ids(db, user, "track", ids)
    rated = ratings(db, user, ids)
    genres = track_genres(db, ids)
    return [
        TrackOut.from_track(
            t,
            liked=t.id in liked,
            rating=rated.get(t.id),
            genres=[GenreRef(id=g.id, name=g.name, slug=g.slug) for g, _, _ in genres.get(t.id, [])],
        )
        for t in tracks
    ]
