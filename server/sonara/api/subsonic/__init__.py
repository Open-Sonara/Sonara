"""The OpenSubsonic API at ``/rest`` (Phase 39, Subsonic apps): one route (``router``) and a method registry.

Importing this package registers every method module. Each builder owns its modules: system (foundation), browse,
lists, search and users (B1), media and lyrics (B2), annotate, playlists, queue and unsupported (B3).
"""

from sonara.api.subsonic import (  # noqa: F401 - importing a module registers its methods
    annotate,
    browse,
    lists,
    lyrics,
    media,
    playlists,
    queue,
    search,
    system,
    unsupported,
    users,
)
from sonara.api.subsonic.router import router

__all__ = ["router"]
