"""What an overlay's page loads beside the socket, with its token: what to draw, and the cover, the pictures and the lyrics that
go with it. The same rules as for the socket (``access.look``): while something may not be shown, there is nothing here either,
and nobody is told which track it was."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.paths import safe_join
from sonara.models import Album, Artwork, Track, TrackLyrics, VisualizerImage
from sonara.services.library import artwork
from sonara.services.visualizer import accounts, overlays
from sonara.services.visualizer.live import access
from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live.hub import Hub, Playing

__all__ = ["Opened", "cover", "lyrics", "opened", "page", "picture"]

LYRICS_PERMISSION = "library.view"


@dataclass(slots=True)
class Opened:
    overlay: overlays.Overlay
    playing: Playing
    state: dict[str, Any] | None = None  # None: nothing plays, or it may not be shown
    track: dict[str, Any] | None = None
    track_id: uuid.UUID | None = field(default=None, repr=False)

    @property
    def preset(self) -> dict[str, Any] | None:
        """What the player draws, for an overlay that follows it."""
        return self.playing.preset if self.state is not None else None


def opened(db: Session, hub: Hub, token: str | None) -> Opened:
    """The overlay with this token and what it may show now. NotFound for everything that doesn't work."""
    overlay = overlays.resolve(db, token)
    playing = hub.playing(overlay.owner.id, overlay.options.player)
    found = Opened(overlay, playing)
    if playing.state is None:
        return found
    track_id = m.ident(playing.state.get("track_id"))
    view = access.look(db, overlay.owner, m.OVERLAY, track_id, overlay=overlay)
    if view.allowed:
        found.state = view.fields(playing.state) if view.fields is not None else playing.state
        found.track, found.track_id = view.track, track_id
    return found


def page(db: Session, found: Opened) -> dict[str, Any]:
    return {**overlays.page(db, found.overlay, found.preset), "state": found.state, "track": found.track,
            "palette": found.playing.palette if found.state is not None else None, "server_time": m.now_ms()}  # fmt: skip


def _track(db: Session, found: Opened, key: str | None, ticked: bool) -> Track:
    """What plays, when this part of it is ticked and it's the track the page asks for."""
    track = access.track_of(db, found.track_id) if ticked and found.track_id is not None else None
    if track is None or (key is not None and key != overlays.track_key(found.overlay.row.id, track.id)):
        raise NotFound("There is nothing to show for that track.")
    return track


def cover(db: Session, found: Opened, key: str | None, size: int) -> tuple[Path, str]:
    """The file of the cover of what plays, and its type."""
    track = _track(db, found, key, found.overlay.options.show.artwork)
    album = db.get(Album, track.album_id) if track.album_id is not None else None
    art = db.get(Artwork, album.artwork_id) if album is not None and album.artwork_id is not None else None
    if art is not None:
        path, media_type = artwork.resolve_file(art, size, db=db)
        if path.is_file():
            return path, media_type
    raise NotFound("There is nothing to show for that track.")


def picture(db: Session, found: Opened, image_id: uuid.UUID) -> Path:
    """A picture the preset uses that it draws now; no other picture of its owner."""
    row = db.get(VisualizerImage, image_id)
    if row is not None and image_id in overlays.images(db, found.overlay, found.preset):
        path = safe_join(accounts.images_dir(), f"{row.user_id}/{row.id}.webp")
        if path.is_file():
            return path
    raise NotFound("Picture not found.")


def lyrics(db: Session, found: Opened, key: str | None) -> tuple[str, TrackLyrics]:
    """The stored lyrics of what plays (nothing is looked up for a page like this), with the key of the track."""
    owner = found.overlay.owner
    track = _track(
        db, found, key, found.overlay.options.show.lyrics and owner.has_permission(LYRICS_PERMISSION)
    )
    row = db.get(TrackLyrics, track.id)
    if row is None or not (row.synced_lrc or row.plain_text):
        raise NotFound("There are no lyrics for that track.")
    return overlays.track_key(found.overlay.row.id, track.id), row
