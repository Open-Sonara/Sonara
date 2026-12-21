"""An overlay's own page (``/public/visualizer/overlay``; Phase 44, builder S3), without an account: its token comes in the header
``X-Visualizer-Overlay`` and is never part of an address. What moves with the music comes over ``/ws/visualizer``.

Every request is counted against its address before anything is looked up. A token that doesn't exist, was taken back or whose
overlay is switched off is the same 404, and browsers and proxies keep nothing.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import FileResponse

from sonara.api.deps import DB, ClientIP, Limiter
from sonara.api.v1.lyrics import LyricLine, lines_of
from sonara.core.ratelimit import Limit
from sonara.providers.metadata import lrcred
from sonara.schemas.common import Schema
from sonara.schemas.visualizer_live import OverlayPageOut
from sonara.services.library import lyrics as lyrics_service
from sonara.services.visualizer import live, overlays
from sonara.services.visualizer.live import shown

router = APIRouter(prefix="/public/visualizer", tags=["visualizer"])

PER_IP = 240  # requests a minute from one address
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow",
           "X-Content-Type-Options": "nosniff"}  # fmt: skip


def _opened(
    db: DB, limiter: Limiter, ip: ClientIP, token: Annotated[str | None, Header(alias=overlays.HEADER)] = None
) -> shown.Opened:
    limiter.consume(Limit(f"visualizer-overlay:{ip or 'unknown'}", PER_IP, 60))
    return shown.opened(db, live.hub, token)


Opened = Annotated[shown.Opened, Depends(_opened)]
#: ``track.key`` of the state the page has: another track's picture is never sent for it
Key = Annotated[str | None, Query(max_length=40)]


class OverlayLyricsOut(Schema):
    """Lyrics of what plays. ``source_url``: lrc.red asks to be named and linked wherever its lyrics are shown."""

    key: str
    synced: bool
    word_synced: bool
    lines: list[LyricLine]
    plain: str | None
    offset_ms: int
    source: str | None
    source_url: str | None


@router.get("/overlay")
def visualizer_overlay_open(db: DB, found: Opened, response: Response) -> OverlayPageOut:
    """What the page draws: the options, the preset with its document, its owner's safety settings, and what plays now."""
    response.headers.update(HEADERS)
    return OverlayPageOut.model_validate(shown.page(db, found))


@router.get("/overlay/artwork", response_class=FileResponse)
def visualizer_overlay_artwork(db: DB, found: Opened, key: Key = None,
                               size: Annotated[int, Query(ge=64, le=1024)] = 512) -> Any:  # fmt: skip
    """The cover of what plays, when it's ticked."""
    path, media_type = shown.cover(db, found, key, size)
    return FileResponse(path, media_type=media_type, headers=HEADERS)


@router.get("/overlay/images/{image_id}", response_class=FileResponse)
def visualizer_overlay_image(image_id: uuid.UUID, db: DB, found: Opened) -> Any:
    """A picture the overlay's preset uses."""
    return FileResponse(shown.picture(db, found, image_id), media_type="image/webp", headers=HEADERS)


@router.get("/overlay/lyrics")
def visualizer_overlay_lyrics(db: DB, found: Opened, response: Response, key: Key = None) -> OverlayLyricsOut:
    """The lyrics of what plays, when they're ticked and there are any."""
    name, row = shown.lyrics(db, found, key)
    response.headers.update(HEADERS)
    lines = lines_of(row.synced_lrc)
    song = row.provider_id if row.source == lyrics_service.LRCRED else None
    return OverlayLyricsOut(
        key=name, synced=bool(lines), word_synced=any(line.words for line in lines), lines=lines, plain=row.plain_text,
        offset_ms=row.offset_ms, source=row.source, source_url=lrcred.page_url(song) if song else None,
    )  # fmt: skip
