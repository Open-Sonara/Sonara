"""Which music-service providers this build has, and which ones it doesn't (with the reason)."""

from __future__ import annotations

import threading
import time

from sonara.providers.catalog.apple import AppleMusic
from sonara.providers.catalog.archive import InternetArchive
from sonara.providers.catalog.base import Provider, Ref
from sonara.providers.catalog.deezer import Deezer
from sonara.providers.catalog.feeds import Feeds
from sonara.providers.catalog.jamendo import Jamendo
from sonara.providers.catalog.others import ListenBrainz, Local, MusicBrainz, Spotify, YouTube

PROVIDERS: tuple[Provider, ...] = (
    Local(),
    Spotify(),
    YouTube(),
    Deezer(),
    AppleMusic(),
    MusicBrainz(),
    ListenBrainz(),
    Jamendo(),
    InternetArchive(),
    Feeds(),  # last: it recognizes feed-looking addresses from any host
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
)
_MODULE_CACHE_S = 30.0
_modules: tuple[float, tuple[Provider, ...]] | None = None
_lock = threading.Lock()


def forget_modules() -> None:
    """Forget the cached module providers (after a module is enabled, disabled, updated or removed)."""
    global _modules
    with _lock:
        _modules = None


def module_providers() -> tuple[Provider, ...]:
    """Music services added by enabled modules (cached for half a minute)."""
    global _modules
    with _lock:
        if _modules is not None and time.monotonic() - _modules[0] < _MODULE_CACHE_S:
            return _modules[1]
    found: list[Provider] = []
    try:
        from sqlalchemy import select

        from sonara.db.session import session_scope
        from sonara.models import Module
        from sonara.providers.catalog.module import ModuleProvider

        with session_scope() as db:
            for module in db.scalars(select(Module).where(Module.status == "enabled")):
                spec = (module.manifest or {}).get("provider")
                if spec:
                    found.append(ModuleProvider(module.id, module.name, spec, module.description))
    except Exception:
        return ()
    with _lock:
        _modules = (time.monotonic(), tuple(found))
    return tuple(found)


def all_providers() -> tuple[Provider, ...]:
    return PROVIDERS + module_providers()


def get(provider_id: str) -> Provider | None:
    found = next((p for p in PROVIDERS if p.id == provider_id), None)
    if found is None and provider_id.startswith("mod_"):
        found = next((p for p in module_providers() if p.id == provider_id), None)
    return found


def detect(url: str) -> Ref | None:
    """The provider and resource behind a music URL, if any provider recognizes it."""
    for provider in all_providers():
        ref = provider.parse_url(url)
        if ref is not None:
            return ref
    return None
