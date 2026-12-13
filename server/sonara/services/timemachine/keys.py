"""Recording keys and source keys (decisions §3): how Time Machine names a recording and where a play came from.

* **Recording key** (at most 80 characters): ``t:<track uuid>`` for a play of a library track; ``x:<external
  recording uuid>`` for an unmatched imported play with a reference recording; else ``s:<32 hex>``, the first 32 hex
  digits of SHA-1 over ``search_key(title) + "\\x1f" + search_key(artist)`` of the event's snapshots. ``search_key``
  (``sonara.services.library.text``) is the normalizer Migration's cross-source dedupe uses (``dedupe.title_key``):
  folded, punctuation removed, decorations such as "(Live)" kept, so versions stay apart. It can't be reproduced in
  SQL, so ``s:`` keys are computed in Python.
* **Source key** (at most 40): ``native`` for native plays (``origin`` null), the ``migration_source_id`` as text for
  imported plays, ``imported`` for imported plays whose source was removed. Read-time filters (the imported-history
  scope ``timemachine`` and ``excluded_source_ids``) work on source keys.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Literal

from sonara.services.library.text import search_key

__all__ = [
    "IMPORTED",
    "NATIVE",
    "SOURCE_KEY_SQL",
    "KeyKind",
    "external_id",
    "parse",
    "recording_key",
    "snapshot_key",
    "source_key",
    "track_id",
]

NATIVE = "native"
IMPORTED = "imported"
KeyKind = Literal["t", "x", "s"]

# The source key of ``listening_events`` row ``le`` in SQL (the rollups and raw reads use the same expression).
SOURCE_KEY_SQL = (
    "CASE WHEN le.origin IS NULL THEN 'native' WHEN le.migration_source_id IS NULL THEN 'imported' "
    "ELSE le.migration_source_id::text END"
)


def snapshot_key(title: str | None, artist: str | None) -> str:
    """``s:`` + 32 hex: the key of an unmatched play known only by its snapshot title and artist."""
    raw = f"{search_key(title or '')}\x1f{search_key(artist or '')}"
    return "s:" + hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()[:32]


def recording_key(
    track_id: uuid.UUID | None,
    external_recording_id: uuid.UUID | None,
    title: str | None,
    artist: str | None,
) -> str:
    """The recording key of a play: its track, else its reference recording, else its snapshot text."""
    if track_id is not None:
        return f"t:{track_id}"
    if external_recording_id is not None:
        return f"x:{external_recording_id}"
    return snapshot_key(title, artist)


def source_key(origin: str | None, migration_source_id: uuid.UUID | None) -> str:
    """The source key of a play (see the module docstring)."""
    if origin is None:
        return NATIVE
    if migration_source_id is None:
        return IMPORTED
    return str(migration_source_id)


def parse(key: str) -> tuple[KeyKind, str]:
    """``(kind, value)`` of a recording key; ValueError for anything else."""
    kind, sep, value = key.partition(":")
    if not sep or kind not in ("t", "x", "s") or not value:
        raise ValueError(f"not a recording key: {key!r}")
    if kind in ("t", "x"):
        uuid.UUID(value)
    elif len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError(f"not a recording key: {key!r}")
    return kind, value  # type: ignore[return-value]


def track_id(key: str) -> uuid.UUID | None:
    """The track id of a ``t:`` key (None for other keys)."""
    return uuid.UUID(key[2:]) if key.startswith("t:") else None


def external_id(key: str) -> uuid.UUID | None:
    """The external recording id of an ``x:`` key (None for other keys)."""
    return uuid.UUID(key[2:]) if key.startswith("x:") else None
