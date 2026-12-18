"""The adapter registry (decisions §4, §13): built-in adapters, module adapters and the sources Sonara can't read,
each with its reason.

Built-in adapters live one module per source type and are imported on first use (``_BUILTIN``); each module exposes
``ADAPTERS``. An adapter with ``built = False`` is listed as unavailable ("Not available on this server."), never
offered as if it worked (every built-in adapter is available today; the switch keeps an unfinished one from ever being
offered). ``NOT_AVAILABLE`` lists platforms Sonara deliberately doesn't read
and why (no public API, a closed API, undocumented formats): the Migration center shows them so nobody wonders.
Module adapters (``module:<module id>:<key>``) come from enabled modules' manifests (``adapters/module.py``).
"""

from __future__ import annotations

import importlib
import threading
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.models import User
from sonara.services.migrate.adapters import module as module_adapters
from sonara.services.migrate.adapters.base import Adapter
from sonara.services.migrate.base import NotSupported

# adapter id -> the module that defines it (its ADAPTERS tuple)
_BUILTIN: dict[str, str] = {
    "files": "sonara.services.migrate.adapters.files",
    "itunes_xml": "sonara.services.migrate.adapters.itunes",
    "beets": "sonara.services.migrate.adapters.beets",
    "spotify_export": "sonara.services.migrate.adapters.spotify_export",
    "apple_export": "sonara.services.migrate.adapters.apple_export",
    "takeout_youtube": "sonara.services.migrate.adapters.takeout",
    "listenbrainz": "sonara.services.migrate.adapters.listenbrainz",
    "lastfm": "sonara.services.migrate.adapters.lastfm",
    "spotify_api": "sonara.services.migrate.adapters.spotify_api",
    "tidal_api": "sonara.services.migrate.adapters.tidal_api",
    "subsonic": "sonara.services.migrate.adapters.subsonic",
    "plex": "sonara.services.migrate.adapters.plex",
    "jellyfin": "sonara.services.migrate.adapters.jellyfin",
    "emby": "sonara.services.migrate.adapters.jellyfin",
    "lidarr": "sonara.services.migrate.adapters.lidarr",
    "filesystem": "sonara.services.migrate.adapters.filesystem",
    "s3": "sonara.services.migrate.adapters.filesystem",
    "sonara_bundle": "sonara.services.migrate.adapters.sonara_bundle",
    "sonara_history": "sonara.services.migrate.adapters.sonara_history",
}


@dataclass(frozen=True, slots=True)
class Unavailable:
    name: str
    reason: str
    alternative: str | None = None


NOT_AVAILABLE: dict[str, Unavailable] = {
    "qobuz": Unavailable("Qobuz", "Qobuz has no public API for reading your library."),
    "deezer_api": Unavailable(
        "Deezer",
        "Deezer's API has been closed to new applications since October 2025.",
        "A Deezer data export can't be read either yet (see Deezer export).",
    ),
    "deezer_export": Unavailable(
        "Deezer export", "Deezer's export format isn't documented, so Sonara can't read it reliably."
    ),
    "apple_music_api": Unavailable(
        "Apple Music (connected)",
        "Apple's Music API needs a paid Apple Developer membership for every server.",
        "Use your Apple data export (Apple export).",
    ),
    "youtube_music_api": Unavailable(
        "YouTube Music (connected)",
        "YouTube Music has no API for your library.",
        "Use a Google Takeout export (YouTube Music from Takeout).",
    ),
    "navidrome_native": Unavailable(
        "Navidrome (native API)",
        "Navidrome's own API isn't stable.",
        "Connect Navidrome as a Subsonic server.",
    ),
    "plexamp": Unavailable("Plexamp", "Plexamp uses your Plex server.", "Connect the Plex server."),
    "musicbee_db": Unavailable(
        "MusicBee database",
        "MusicBee's database format isn't documented.",
        "Export an iTunes-style XML library from MusicBee.",
    ),
    "mediamonkey_db": Unavailable(
        "MediaMonkey database",
        "MediaMonkey's database format isn't documented.",
        "Export playlists or a CSV report from MediaMonkey.",
    ),
    "foobar2000_db": Unavailable(
        "foobar2000 library",
        "foobar2000's library and .fpl playlists aren't documented.",
        "Save playlists as M3U8 in foobar2000.",
    ),
    "beets_db": Unavailable(
        "beets library.db",
        "Sonara doesn't read beets' database directly.",
        "Upload beet export -l -f jsonlines (beets).",
    ),
    "jellyfin_playback_reporting": Unavailable(
        "Jellyfin Playback Reporting",
        "The plugin's history has no documented API.",
        "Jellyfin play counts and last played come with the Jellyfin source.",
    ),
    "soundcloud": Unavailable(
        "SoundCloud", "Reading a person's SoundCloud likes needs a sign-in flow that isn't built yet."
    ),
}


@dataclass(slots=True)
class AdapterInfo:
    """What the Migration center shows about a source type."""

    id: str
    name: str
    scopes: tuple[str, ...]
    available: bool
    reason: str | None = None
    alternative: str | None = None
    allowed: bool = True  # the person may connect it (personal: migration.use; server: migration.manage)
    auth_methods: tuple[str, ...] = ()
    supported_versions: str | None = None
    categories: dict[str, dict[str, Any]] = field(default_factory=dict)
    export_formats: tuple[str, ...] = ()
    media: str = "none"
    rate_limit: str | None = None
    limitations: tuple[str, ...] = ()
    requirements: tuple[str, ...] = ()
    module_id: str | None = None
    config_schema: dict[str, Any] | None = None


_loaded: dict[str, Adapter] = {}
_lock = threading.Lock()


def register(adapter: Adapter) -> None:
    """Register an adapter instance (tests and plug-in code; built-ins load themselves)."""
    with _lock:
        _loaded[adapter.id] = adapter


def unregister(adapter_id: str) -> None:
    with _lock:
        _loaded.pop(adapter_id, None)


def _builtin(adapter_id: str) -> Adapter | None:
    with _lock:
        if adapter_id in _loaded:
            return _loaded[adapter_id]
    path = _BUILTIN.get(adapter_id)
    if path is None:
        return None
    module = importlib.import_module(path)
    found: Adapter | None = None
    with _lock:
        for adapter in getattr(module, "ADAPTERS", ()):
            _loaded.setdefault(adapter.id, adapter)
            if adapter.id == adapter_id:
                found = adapter
    return found


def builtin_ids() -> tuple[str, ...]:
    return tuple(_BUILTIN)


def get(adapter_id: str, db: Session | None = None) -> Adapter:
    """The adapter for an id; raises :class:`NotSupported` for sources Sonara can't read (with the reason) and
    :class:`NotFound` for unknown ids. Module adapters need ``db``."""
    if adapter_id in NOT_AVAILABLE:
        item = NOT_AVAILABLE[adapter_id]
        raise NotSupported(f"{item.name}: {item.reason}", details={"feature": f"adapter:{adapter_id}",
                                                                   "alternative": item.alternative})  # fmt: skip
    adapter = _builtin(adapter_id)
    if adapter is None and adapter_id.startswith(module_adapters.PREFIX):
        adapter = module_adapters.find(db, adapter_id) if db is not None else None
        if adapter is None:
            raise NotSupported("That module source isn't available (the module is off or no longer offers it).",
                               details={"feature": f"adapter:{adapter_id}"})  # fmt: skip
    if adapter is None:
        raise NotFound("Unknown migration source type.")
    return adapter


def allowed(user: User, adapter: Adapter) -> bool:
    """Whether the person may connect this source type (personal sources: ``migration.use``; server sources:
    ``migration.manage``)."""
    if user.has_permission("migration.manage"):
        return True
    return "personal" in adapter.scopes and user.has_permission("migration.use")


def info(adapter: Adapter, user: User | None = None) -> AdapterInfo:
    reason = None if adapter.built else "Not available on this server."
    return AdapterInfo(id=adapter.id, name=adapter.name, scopes=tuple(adapter.scopes), available=adapter.built,
                       reason=reason, allowed=allowed(user, adapter) if user is not None else True,
                       auth_methods=tuple(adapter.auth_methods), supported_versions=adapter.supported_versions,
                       categories={k: {"level": v.level, "reason": v.reason, "incremental": v.incremental}
                                   for k, v in adapter.categories.items()},
                       export_formats=tuple(adapter.export_formats), media=adapter.media,
                       rate_limit=adapter.rate_limit, limitations=tuple(adapter.limitations),
                       requirements=tuple(adapter.requirements),
                       module_id=getattr(adapter, "module_id", None),
                       config_schema=getattr(adapter, "config_schema", None))  # fmt: skip


def listing(db: Session, user: User) -> list[AdapterInfo]:
    """Every source type: built-in (available or not), module adapters, then what Sonara can't read."""
    out: list[AdapterInfo] = []
    seen: set[str] = set()
    for adapter_id in _BUILTIN:
        adapter = _builtin(adapter_id)
        if adapter is not None and adapter.id not in seen:
            seen.add(adapter.id)
            out.append(info(adapter, user))
    with _lock:
        extra = [a for a in _loaded.values() if a.id not in seen]
    for adapter in extra:
        seen.add(adapter.id)
        out.append(info(adapter, user))
    for module_adapter in module_adapters.adapters(db):
        out.append(info(module_adapter, user))
    for adapter_id, item in NOT_AVAILABLE.items():
        out.append(AdapterInfo(id=adapter_id, name=item.name, scopes=(), available=False, reason=item.reason,
                               alternative=item.alternative, allowed=False))  # fmt: skip
    return out


__all__ = ["NOT_AVAILABLE", "AdapterInfo", "Unavailable", "allowed", "builtin_ids", "get", "info", "listing",
           "register", "unregister"]  # fmt: skip
