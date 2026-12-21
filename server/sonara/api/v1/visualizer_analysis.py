"""Sonara Visualizer (Phase 44), stored analysis (``/visualizer/analysis``) and colors (``/visualizer/palette``).
Builder S2. Who may call, limits and sizes: ``api/visualizer_common.py``. API keys with ``visualizer:read`` read both.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Annotated, Any

from fastapi import Header, Query, Response

from sonara.api.deps import DB
from sonara.api.visualizer_common import VizReader, visualizer_router
from sonara.core.errors import ValidationFailed
from sonara.schemas.visualizer_analysis import (
    VisualizerAnalysisOut,
    VisualizerAnalysisPending,
    VisualizerPaletteOut,
)
from sonara.services.library import browse, media_key
from sonara.services.visualizer import envelope, palettes

router = visualizer_router()

IfNoneMatch = Annotated[str | None, Header(alias="If-None-Match")]
# always asked again (a replaced file or cover has other content), answered 304 when nothing changed
_CACHE = "private, no-cache"
_UNCHANGED: dict[int | str, dict[str, Any]] = {304: {"description": "Not changed (``If-None-Match``)"}}


def _json(body: bytes, key: str) -> Response:
    return Response(
        body, media_type="application/json", headers={"ETag": media_key.etag(key), "Cache-Control": _CACHE}
    )


def _unchanged(key: str) -> Response:
    return Response(status_code=304, headers={"ETag": media_key.etag(key), "Cache-Control": _CACHE})


@router.get(
    "/analysis",
    response_model=VisualizerAnalysisOut,
    responses={**_UNCHANGED, 202: {"model": VisualizerAnalysisPending}},
)
def visualizer_analysis(
    track_id: uuid.UUID, db: DB, user: VizReader, if_none_match: IfNoneMatch = None
) -> Response:
    """The stored analysis of a song, for pictures where the browser can't hear it. Made the first time somebody asks
    (202, then an event); never for the whole library."""
    track = browse.get_track(db, track_id)
    envelope.check(db)
    version = envelope.version_of(db, track)
    if version is not None and media_key.not_modified(if_none_match, version):
        return _unchanged(version)
    answer = envelope.request(db, user, track)
    if answer.stored is None:
        waiting = VisualizerAnalysisPending.model_validate(
            {"state": answer.state, "reason": answer.reason, "retry_after_ms": answer.retry_after_ms}
        )
        return Response(waiting.model_dump_json(), status_code=202, media_type="application/json",
                        headers={"Cache-Control": "no-store"})  # fmt: skip
    # a hundred kilobytes of what this server wrote itself: not read through a model again
    text = json.dumps(answer.stored.document(), separators=(",", ":"))
    return _json(text.encode(), answer.stored.key)


@router.get("/palette", response_model=VisualizerPaletteOut, responses=_UNCHANGED)
def visualizer_palette(
    db: DB,
    user: VizReader,
    track_id: Annotated[list[uuid.UUID] | None, Query(max_length=palettes.MAX_TRACKS)] = None,
    album_id: uuid.UUID | None = None,
    artist_id: uuid.UUID | None = None,
    playlist_id: uuid.UUID | None = None,
    collection_id: uuid.UUID | None = None,
    blend_id: uuid.UUID | None = None,
    if_none_match: IfNoneMatch = None,
) -> Response:
    """The colors of covers. Give one kind of id: ``track_id`` up to 50 times (a queue; songs that are gone are left out
    of the answer), the others once."""
    asked: dict[palettes.Kind, list[uuid.UUID]] = {
        "track": track_id or [],
        "album": [album_id] if album_id else [],
        "artist": [artist_id] if artist_id else [],
        "playlist": [playlist_id] if playlist_id else [],
        "collection": [collection_id] if collection_id else [],
        "blend": [blend_id] if blend_id else [],
    }
    given = [(kind, ids) for kind, ids in asked.items() if ids]
    if len(given) != 1:
        raise ValidationFailed({"track_id": ["give one kind of id: track, album, artist, playlist, collection or blend"]})  # fmt: skip
    found = palettes.colors(db, user, *given[0])
    body = VisualizerPaletteOut.model_validate({"items": found}, from_attributes=True).model_dump_json().encode()  # fmt: skip
    key = hashlib.sha256(body).hexdigest()[:32]
    return _unchanged(key) if media_key.not_modified(if_none_match, key) else _json(body, key)
