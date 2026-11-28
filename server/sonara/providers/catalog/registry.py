"""Which music-service providers this build has, and which ones it doesn't (with the reason)."""

from __future__ import annotations

from sonara.providers.catalog.apple import AppleMusic
from sonara.providers.catalog.base import Provider, Ref
from sonara.providers.catalog.deezer import Deezer
from sonara.providers.catalog.others import ListenBrainz, Local, MusicBrainz, Spotify, YouTube

PROVIDERS: tuple[Provider, ...] = (
    Local(),
    Spotify(),
    YouTube(),
    Deezer(),
    AppleMusic(),
    MusicBrainz(),
    ListenBrainz(),
)

# Services people ask about that this build can't integrate, and why. Shown as unavailable, never as a fake option.
NOT_AVAILABLE: tuple[tuple[str, str, str], ...] = (
    (
        "tidal",
        "TIDAL",
        "TIDAL's catalog API needs developer credentials issued per application; not part of this build.",
    ),
    ("qobuz", "Qobuz", "Qobuz has no public API for third-party applications."),
    ("soundcloud", "SoundCloud", "SoundCloud isn't accepting new API applications."),
    (
        "bandcamp",
        "Bandcamp",
        "Bandcamp has no public API. Buy music there and add the files to your library or inbox.",
    ),
    ("jamendo", "Jamendo", "Not part of this build yet (needs its own client ID)."),
    ("internet_archive", "Internet Archive", "Not part of this build yet."),
    ("podcasts", "RSS and podcast feeds", "Not part of this build yet."),
    ("modules", "Third-party Sonara modules", "A module interface is not part of this build yet."),
)


def get(provider_id: str) -> Provider | None:
    return next((p for p in PROVIDERS if p.id == provider_id), None)


def detect(url: str) -> Ref | None:
    """The provider and resource behind a music URL, if any provider recognizes it."""
    for provider in PROVIDERS:
        ref = provider.parse_url(url)
        if ref is not None:
            return ref
    return None
