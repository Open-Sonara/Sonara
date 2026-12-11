"""Search (B1): search2, search3, and search (the old v1 call, answered with code 0 "Use search3.").

``query`` with words → Sonara's own search; an empty query (or ``""``) → everything the person can see, paged per
kind (OpenSubsonic: apps sync whole libraries this way). Needs ``library.view``.
"""

from __future__ import annotations

from sonara.api.subsonic.registry import Payload, method
from sonara.services.subsonic import listing, mappers, visibility
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import generic

VIEW = "library.view"
# Pages of the empty query (an app syncing the whole library): apps ask for 1000 or more at a time and may take a
# shorter page for the end, so these pages go far beyond the 500 of a search with words.
SYNC_MAX_SIZE = 10_000


def _page(ctx: Ctx, kind: str, everything: bool) -> listing.Page:
    limit = SYNC_MAX_SIZE if everything else listing.MAX_SIZE
    return listing.Page(
        count=ctx.params.int(f"{kind}Count", 20, min=0, max=limit) or 0,
        offset=ctx.params.int(f"{kind}Offset", 0, min=0) or 0,
    )


@method("search2", "search3")
def search3(ctx: Ctx) -> Payload:
    """``query``; ``artistCount``/``albumCount``/``songCount`` 20 (at most 500 with words, :data:`SYNC_MAX_SIZE` for
    the empty query; 0 leaves that kind out), ``artistOffset``/``albumOffset``/``songOffset``, ``musicFolderId``."""
    ctx.require(VIEW)
    root = visibility.folder_param(ctx)
    query = ctx.params.str("query")
    everything = listing.is_everything(query)
    found = listing.search(ctx, query, artists=_page(ctx, "artist", everything),
                           albums=_page(ctx, "album", everything), songs=_page(ctx, "song", everything),
                           root_id=root.id if root is not None else None)  # fmt: skip
    artists = mappers.artists(ctx, found.artists)
    songs = mappers.songs(ctx, found.songs)
    if ctx.method == "search2":
        return {
            "searchResult2": {
                "artist": artists,
                "album": mappers.album_dirs(ctx, found.albums),
                "song": songs,
            }
        }
    return {"searchResult3": {"artist": artists, "album": mappers.albums(ctx, found.albums), "song": songs}}


@method("search")
def search_v1(ctx: Ctx) -> Payload:
    del ctx
    raise generic("Use search3.")
