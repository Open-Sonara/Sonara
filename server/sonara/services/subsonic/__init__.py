"""Subsonic apps (Phase 39): Sonara answers the OpenSubsonic API at ``/rest`` so existing Subsonic apps play the library.

This package translates parameters and shapes responses; permissions, restrictions, streaming, plays, favorites,
playlists and the queue are Sonara's own services, reused as they are.

- ``config``: the ``subsonic`` settings group, cached per process.
- ``credentials``: app passwords and Subsonic API keys (create, list, revoke, verify).
- ``auth``: the per-request sign-in (``authenticate``) that produces the request's user and credential.
- ``context``: ``Ctx`` (what every handler receives) and ``PublicCtx``.
- ``params``: ``Params`` (query string merged with a form body).
- ``errors``: ``SubsonicError`` and the mapping of Sonara's errors to Subsonic codes.
- ``envelope``: the response document in XML, JSON and JSONP.
- ``ids``: song, album, artist, playlist and cover art ids; music folder numbers.
- ``visibility``: what the signed-in person may see (restrictions, availability, music folders).
- ``mappers``: the Child, AlbumID3, ArtistID3 and Playlist shapes, loaded in one query per kind.
- ``extensions``: the OpenSubsonic extensions Sonara advertises.
"""
