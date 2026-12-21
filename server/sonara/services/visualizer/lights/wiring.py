"""What the lights take from other parts of the Visualizer, and nowhere else: the live hub (builder S3, ``live``) and the stored
analysis (builder S2, ``envelope``). ``feed.py`` says what is expected of both.

Imported where they're used: neither is needed before somebody's lights are on."""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from typing import cast

from sonara.core.errors import SonaraError
from sonara.db.session import session_scope
from sonara.models import Album, Artwork, Track, User
from sonara.services.library import browse
from sonara.services.visualizer import registry
from sonara.services.visualizer.lights.feed import Stored, Tap, Wait

__all__ = ["SongAnalyses", "tap"]

STREAMS = ("levels", "bands", "beats")
HZ = 15.0
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def tap(user_id: uuid.UUID, device_id: uuid.UUID | None) -> Tap:
    """Somebody's player, or whatever of theirs plays."""
    from sonara.services.visualizer import live  # type: ignore[attr-defined,unused-ignore]

    return cast(Tap, live.hub.tap(user_id, device_id, streams=STREAMS, hz=HZ, label="lights"))


class SongAnalyses:
    """What the server knows about a song (``feed.Analyses``), for somebody who may play it."""

    @staticmethod
    def sound(user_id: uuid.UUID, track_id: uuid.UUID) -> Stored | Wait:
        from sonara.services.visualizer import envelope  # type: ignore[attr-defined,unused-ignore]

        with session_scope() as db:
            user = db.get(User, user_id)
            if user is None or not user.is_active or not user.has_permission(registry.READ):
                return Wait(None)
            try:
                answer = envelope.request(db, user, browse.get_track(db, track_id))
            except SonaraError as exc:
                # 503: not now (recovery mode, no Redis); everything else: there will be none for this song
                return Wait(60.0 if exc.status_code == 503 else None)
        if answer.stored is None:
            return Wait(max(1.0, answer.retry_after_ms / 1000))
        return cast(Stored, answer.stored.reader())

    @staticmethod
    def colors(user_id: uuid.UUID, track_id: uuid.UUID) -> Sequence[str]:
        """The colors of its cover, the one that stands out first."""
        del user_id  # covers are for everybody here
        with session_scope() as db:
            track = db.get(Track, track_id)
            if track is None or track.deleted_at is not None:
                return ()
            album = db.get(Album, track.album_id) if track.album_id else None
            cover = db.get(Artwork, album.artwork_id) if album is not None and album.artwork_id else None
            found = (cover.dominant_colors or {}) if cover is not None else {}
        named = [found.get("vivid"), found.get("primary"), *(found.get("palette") or [])]
        return [c for c in dict.fromkeys(named) if isinstance(c, str) and _HEX.fullmatch(c)]
