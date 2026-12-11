"""Owner: B3 (annotation, playback state, playlists, queue, bookmarks, unsupported). Methods (decisions.md §8 B3):
getPlaylists, getPlaylist, createPlaylist, updatePlaylist, deletePlaylist.

Register handlers with ``@method("name")`` from ``sonara.api.subsonic.registry`` (see contracts.md).
"""

from __future__ import annotations
