"""Playlists (builder ML; decisions §8, spec §54.19): the ``playlists`` category handler and its bulk writer.

Contract: :func:`write_playlists` takes normalized ``PlaylistRecord`` s (from any adapter: files, iTunes XML, Spotify,
Subsonic, Plex, Jellyfin, bundles…), resolves their tracks through ``identity.resolve`` and writes playlists through a
bulk path in ``services/playlists.py``: owner = the scope's Sonara user, order kept, intentional duplicates kept,
unmatched entries as slots with snapshot and ``external_recording_id``, folders up to depth 4, ``created_at`` from the
source, conflict modes (``separate`` default, ``merge``, ``append``, ``replace`` after approval, ``skip``, ``ask``),
over 10,000 entries split into parts; every created row journaled, source ids in mappings; one summary notification
per job. ML registers ``playlists`` with ``engine.register_category``.
"""

from __future__ import annotations

from typing import Any

from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import BatchResult, PreviewContext, StageContext


def write_playlists(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Write a batch of ``PlaylistRecord`` s for ``ctx.scope`` (see the module docstring)."""
    not_built("Migrating playlists")


def estimate(pctx: PreviewContext) -> CategoryEstimate:
    """Playlists, entries, unmatched entries (with their positions), conflicts and splits, without writing."""
    not_built("Migrating playlists")


__all__ = ["estimate", "write_playlists"]
