"""B5 (experience): import and export of collection definitions (§51.31) and template kind ``collection``. Exports
keep provider identifiers and public catalog ids, never signed URLs, storage keys, file paths or credentials. Imports
(JSON, CSV, playlist files and links through the existing parsers and ``providers.preview``, Sonara templates) match
first, then add requirements for the rest; imported automation and acquisition settings arrive switched off with
``needs_review`` (like Flow's ``portable.import_file``). Owns job kinds ``import`` and ``export``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, User
from sonara.services.collections.base import not_built


def export(db: Session, user: User, collection: Collection, *, public: bool = True) -> dict[str, Any]:
    """``GET /collections/{id}/export``: a portable collection file."""
    not_built("Exporting collections")


def parse_file(content: Any) -> dict[str, Any]:
    """Check a portable collection file (also template kind ``collection``); 422 when this server can't read it."""
    not_built("Collection templates")


def import_file(db: Session, user: User, content: Any, *, origin: str = "import",
                name: str | None = None) -> tuple[Collection, dict[str, Any]]:  # fmt: skip
    """``POST /collections/import`` and templates: a new paused collection with monitoring and acquisition off and
    ``needs_review``; returns it and the review."""
    not_built("Importing collections")
