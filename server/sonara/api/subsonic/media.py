"""Media methods (Phase 39, B2): ``stream``, ``download``, ``getCoverArt``, ``getAvatar``.

The work is in :mod:`sonara.services.subsonic.media`; failures answer error documents in the asked format.
"""

from __future__ import annotations

from starlette.responses import Response

from sonara.api.subsonic.registry import method
from sonara.services.subsonic import media
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import NOT_FOUND, SubsonicError


@method("stream")
def stream(ctx: Ctx) -> Response:
    return media.stream(ctx)


@method("download")
def download(ctx: Ctx) -> Response:
    return media.download(ctx)


@method("getCoverArt")
def get_cover_art(ctx: Ctx) -> Response:
    return media.cover_art(ctx)


@method("getAvatar")
def get_avatar(ctx: Ctx) -> Response:
    raise SubsonicError(NOT_FOUND, "Sonara doesn't have profile pictures.")
