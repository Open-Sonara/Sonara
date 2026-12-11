"""The OpenSubsonic extensions Sonara advertises (``getOpenSubsonicExtensions``), with the methods each one needs.

Advertise an extension only when every method it lists is registered (a test checks it). ``template`` is a placeholder
in the OpenSubsonic docs and is never advertised.
"""

from __future__ import annotations

from typing import Final

# (name, versions, the methods the extension needs)
EXTENSIONS: Final[tuple[tuple[str, tuple[int, ...], tuple[str, ...]], ...]] = (
    ("apiKeyAuthentication", (1,), ("tokenInfo",)),
    ("formPost", (1,), ()),
    ("songLyrics", (1, 2), ("getLyricsBySongId",)),
    ("transcodeOffset", (1,), ("stream",)),
    ("indexBasedQueue", (1,), ("savePlayQueueByIndex", "getPlayQueueByIndex")),
    ("playbackReport", (1,), ("reportPlayback", "getNowPlaying")),
    ("topSongsByArtistId", (1,), ("getTopSongs",)),
)


def advertised() -> list[dict[str, object]]:
    """``openSubsonicExtensions``: ``[{name, versions}]``."""
    return [{"name": name, "versions": list(versions)} for name, versions, _ in EXTENSIONS]


def required_methods() -> dict[str, tuple[str, ...]]:
    return {name: methods for name, _, methods in EXTENSIONS}
