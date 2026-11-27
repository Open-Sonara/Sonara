"""Helpers for serializing tracks with per-user state (liked)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.orm import Session

from sonara.models import Track, User
from sonara.schemas.library import TrackOut
from sonara.services.playback import liked_ids


def track_outs(db: Session, user: User, tracks: Sequence[Track]) -> list[TrackOut]:
    liked = liked_ids(db, user, "track", [t.id for t in tracks])
    return [TrackOut.from_track(t, liked=t.id in liked) for t in tracks]
