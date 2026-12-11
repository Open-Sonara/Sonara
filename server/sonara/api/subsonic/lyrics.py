"""Lyrics methods (Phase 39, B2): ``getLyrics`` and ``getLyricsBySongId`` (stored lyrics only; see
:mod:`sonara.services.subsonic.lyrics`)."""

from __future__ import annotations

from sonara.api.subsonic.registry import Payload, method
from sonara.services.subsonic import lyrics
from sonara.services.subsonic.context import Ctx


@method("getLyrics")
def get_lyrics(ctx: Ctx) -> Payload:
    return lyrics.by_name(ctx)


@method("getLyricsBySongId")
def get_lyrics_by_song_id(ctx: Ctx) -> Payload:
    return lyrics.by_song(ctx)
