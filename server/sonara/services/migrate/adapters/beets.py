"""beets library export (``beets``; builder ML, decisions §13).

Contract: an uploaded ``beet export -l -f jsonlines -i '*'`` file read with ``parsing.iter_jsonl``. Tracks with MBIDs
and paths (``paths.map``), added dates; ``play_count``/``skip_count``/``last_played`` as ``AggregateRecord`` only when
the mpdstats plugin wrote them. mpdstats ``rating`` is computed, never imported as a rating. ``library.db`` is not read.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import (
    BaseAdapter,
    Media,
    Scope,
    Support,
    full,
    partial,
    unsupported,
)


class BeetsAdapter(BaseAdapter):
    id: ClassVar[str] = "beets"
    name: ClassVar[str] = "beets (JSON lines export)"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = (
        "beet export -l -f jsonlines (any beets version with the export plugin)"
    )
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "play_counts": partial("Only when beets' mpdstats plugin recorded plays."),
        "ratings": unsupported("beets' mpdstats rating is computed from plays, not a rating someone gave."),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("jsonl",)
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = ("beets' library.db isn't read: upload an export instead.",)
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (BeetsAdapter(),)
