"""Files, playlists and collections made from Insights (Phase 43, builder IE). What can be asked for:
``services/insights/exports.py:Ask``, ``services/insights/playlists.py:Ask``."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.services.insights import playlists
from sonara.services.insights.exports import Ask


class ExportIn(Ask):
    """``notify``: tell me when it is ready, if it takes longer."""

    notify: bool = True

    def ask(self) -> Ask:
        return Ask.model_validate(self.model_dump(by_alias=True, exclude={"notify"}, exclude_none=True))


class ExportError(Schema):
    code: str
    message: str


class ExportOut(Schema):
    """A file. ``kind``: whose numbers they are (a question about the library is ``library``, one that needs a permission
    ``administrative``). ``status`` ``expired``: it was deleted after its time. ``notes``: what to know about it, such as
    people without names or a chart that became a table."""

    id: uuid.UUID
    kind: Literal["history", "query", "report", "comparison", "taste", "library", "administrative"]
    format: str
    title: str
    status: Literal["queued", "running", "ready", "failed", "cancelled", "expired"]
    filename: str | None
    size_bytes: int | None
    sha256: str | None
    error: ExportError | None
    notes: list[str]
    run_id: uuid.UUID | None
    dashboard_id: uuid.UUID | None
    job_id: uuid.UUID | None = Field(description="While it is being made: GET /insights/jobs/{id}")
    percent: float | None
    created_at: UTCDateTime
    finished_at: UTCDateTime | None
    expires_at: UTCDateTime | None


class ExportList(Schema):
    """``kept_days``: how long a file is kept (null: until it's deleted). ``limit``: how many may be in the making at once."""

    items: list[ExportOut]
    next_cursor: str | None
    kept_days: int | None
    limit: int


class ExportFormat(Schema):
    """A file format that a module adds. ``allowed``: you turned this part of the module on."""

    module_id: str
    module_name: str
    key: str
    label: str
    description: str | None = None
    file: str | None = None
    media_type: str | None = None
    allowed: bool


class ExportFormatList(Schema):
    items: list[ExportFormat]


class PlaylistIn(playlists.Ask):
    """Exactly one of ``items``, ``query`` and ``run_id`` (with ``widget``; without it the first one that lists tracks)."""

    def ask(self) -> playlists.Ask:
        return playlists.Ask.model_validate(self.model_dump(by_alias=True, exclude_none=True))


class PlaylistMade(Schema):
    """``status`` ``queued``: it is being made, ``GET /insights/jobs/{job_id}`` has the rest in its ``result``.
    ``created``: false when the playlist named by ``into`` was filled again, ``changed``: false when it held the same already.
    ``added``: how many are in it, ``without_file``: of them, those this server has no file of. Left out were ``hidden``, which
    your account may not see, and ``skipped``, of which too little is known. ``rules``: a smart playlist with rules you can
    edit; false: Insights fills it once a day (null: it isn't a smart playlist)."""

    status: Literal["ready", "queued"]
    job_id: uuid.UUID | None
    kind: Literal["static", "collection", "smart"]
    name: str | None = None
    playlist_id: uuid.UUID | None = None
    collection_id: uuid.UUID | None = None
    created: bool | None = None
    changed: bool | None = None
    added: int | None = None
    without_file: int | None = None
    hidden: int | None = None
    skipped: int | None = None
    rules: bool | None = None


__all__ = [
    "ExportError",
    "ExportFormat",
    "ExportFormatList",
    "ExportIn",
    "ExportList",
    "ExportOut",
    "PlaylistIn",
    "PlaylistMade",
]
