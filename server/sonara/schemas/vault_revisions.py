"""Sonara Vault revisions API shapes (Phase 40): restore requests and the revision list. Answers that carry a
revision's state or a comparison are plain JSON objects (their shape depends on the entity type: docs/API.md)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime


class RevisionOut(Schema):
    """A revision in a list: what changed and when, never its state."""

    id: uuid.UUID
    entity_type: str
    entity_id: str
    number: int
    name: str
    summary: str | None
    source: str
    actor_id: uuid.UUID | None
    owner_id: uuid.UUID | None
    operation_id: uuid.UUID | None
    significant: bool
    created_at: UTCDateTime
    details: dict[str, Any]


class RevisionPage(Schema):
    items: list[RevisionOut]
    next_cursor: str | None


class RevisionRestoreIn(Schema):
    """``mode``: ``replace`` (every entity type), ``entries`` (manual playlists: the default) or ``duplicate``
    (playlists). ``entry_ids``: the revision's entries to put back (``entries`` mode; empty = every one the playlist
    no longer holds)."""

    mode: Literal["replace", "entries", "duplicate"] | None = None
    entry_ids: list[uuid.UUID] = Field(default_factory=list, max_length=10_000)


class VersionRestoreIn(Schema):
    """``discard_draft``: restore even though the draft holds changes that aren't published (they're lost)."""

    discard_draft: bool = False
