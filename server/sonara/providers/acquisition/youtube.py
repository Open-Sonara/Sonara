"""Strict YouTube URL parsing.

Only well-formed references on an allow-list of hosts are accepted, and the URL handed to the
provider is rebuilt from the extracted identifier. This prevents server-side request forgery (no
arbitrary hosts, schemes, ports, credentials or redirects) and argument injection.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from sonara.providers.acquisition.base import InvalidSource, SourceRef

PROVIDER = "youtube"
_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PLAYLIST_ID = re.compile(r"^[A-Za-z0-9_-]{2,64}$")
_CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_HANDLE = re.compile(r"^@[A-Za-z0-9._-]{3,30}$")


def video(video_id: str) -> SourceRef:
    if not _VIDEO_ID.fullmatch(video_id):
        raise InvalidSource("invalid YouTube video id")
    return SourceRef(PROVIDER, "video", video_id, f"https://www.youtube.com/watch?v={video_id}")


def playlist(playlist_id: str) -> SourceRef:
    if not _PLAYLIST_ID.fullmatch(playlist_id):
        raise InvalidSource("invalid YouTube playlist id")
    return SourceRef(
        PROVIDER, "playlist", playlist_id, f"https://www.youtube.com/playlist?list={playlist_id}"
    )


def channel(channel_id: str) -> SourceRef:
    if _CHANNEL_ID.fullmatch(channel_id):
        return SourceRef(PROVIDER, "channel", channel_id, f"https://www.youtube.com/channel/{channel_id}")
    if _HANDLE.fullmatch(channel_id):
        return SourceRef(PROVIDER, "channel", channel_id, f"https://www.youtube.com/{channel_id}")
    raise InvalidSource("invalid YouTube channel id or handle")


def parse_source(url: str, *, prefer: str = "auto") -> SourceRef:
    """Parse a YouTube URL. ``prefer='playlist'`` picks the playlist of a watch URL with ``list=``."""
    text = (url or "").strip()
    if len(text) > 2048 or any(ch.isspace() for ch in text):
        raise InvalidSource("not a valid URL")
    if not text.lower().startswith(("https://", "http://")):
        text = "https://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:  # malformed authority, e.g. "javascript:alert(1)"
        raise InvalidSource("not a valid URL") from exc
    if parts.scheme not in ("https", "http"):
        raise InvalidSource("only http(s) URLs are supported")
    if parts.username or parts.password or port not in (None, 443, 80):
        raise InvalidSource("URLs with credentials or custom ports are not allowed")
    host = (parts.hostname or "").lower()
    if host not in _HOSTS:
        raise InvalidSource("only YouTube and YouTube Music links are supported")
    query = parse_qs(parts.query)
    path = parts.path.rstrip("/")
    segments = [s for s in path.split("/") if s]

    if host == "youtu.be":
        if len(segments) != 1:
            raise InvalidSource("unrecognized youtu.be link")
        return video(segments[0])
    list_id = next(iter(query.get("list", [])), None)
    video_id = next(iter(query.get("v", [])), None)
    if segments[:1] == ["playlist"] and list_id:
        return playlist(list_id)
    if segments[:1] == ["watch"]:
        if list_id and (prefer == "playlist" or not video_id):
            return playlist(list_id)
        if video_id:
            return video(video_id)
    if len(segments) == 2 and segments[0] in ("shorts", "live", "embed"):
        return video(segments[1])
    if len(segments) >= 2 and segments[0] == "channel":
        return channel(segments[1])
    if segments and segments[0].startswith("@"):
        return channel(segments[0])
    if segments[:1] == ["browse"] and len(segments) == 2 and segments[1].startswith("MPRE"):
        raise InvalidSource("YouTube Music album pages are not supported yet; use the album's playlist link")
    raise InvalidSource("unrecognized YouTube link")


_NOISE = re.compile(
    r"\s*[\(\[]\s*(official\s+(music\s+)?(video|audio|visuali[sz]er|lyric\s+video)|lyrics?|audio|hd|hq|4k|"
    r"video\s+oficial|clip\s+officiel|m/?v)\s*[\)\]]\s*|\s*\|\s*.*$",
    re.IGNORECASE,
)
_TOPIC = re.compile(r"\s+-\s+topic$", re.IGNORECASE)
_VEVO = re.compile(r"vevo$", re.IGNORECASE)


def artist_channel(uploader: str | None) -> str | None:
    """The artist an uploader stands for, when the channel is an artist's own: YouTube's auto-generated
    "Artist - Topic" channels and "ArtistVEVO". Any other channel is just who uploaded the video."""
    name = (uploader or "").strip()
    if _TOPIC.search(name):
        return _TOPIC.sub("", name).strip() or None
    if _VEVO.search(name):
        return _VEVO.sub("", name).strip() or None
    return None


def guess_artist_title(
    title: str, uploader: str | None, *, artist: str | None = None
) -> tuple[str | None, str]:
    """Best-effort (artist, title) for a video without full structured music metadata: "Artist - Title", the
    structured ``artist`` yt-dlp reports (its ``artist``/``creator`` fields), or an artist's own channel ("- Topic",
    VEVO). The uploader is never taken for the performer otherwise (§48.4): the artist is then None (unknown)."""
    clean = _NOISE.sub(" ", title).strip()
    known = (artist or "").split(",")[0].strip() or None
    for sep in (" - ", " – ", " — "):  # noqa: RUF001 - dashes are intentional
        if sep in clean:
            left, _, track = clean.partition(sep)
            if left.strip() and track.strip():
                if known and left.strip().casefold() != known.casefold():
                    return known, clean  # the structured artist wins; the title stays whole
                return left.strip(), track.strip()
    return known or artist_channel(uploader), clean or title
