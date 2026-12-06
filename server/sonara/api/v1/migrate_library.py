"""Sonara Migration (Phase 38): library data and file formats (builder ML; §54.19-54.21). The CSV/TSV column mapping
preview of a playlist-file source: the headers of each uploaded table, the preset recognized (Exportify, TuneMyMusic,
Soundiiz, FreeYourMusic, a MediaMonkey report or Sonara's own export), the mapping after the source's corrections
(``settings.csv_columns``, saved with ``PATCH /migration/sources/{id}``) and the first rows as the mapping reads them.
"""

from __future__ import annotations

import uuid
from typing import Any

from sonara.api.deps import DB
from sonara.api.migrate_common import Migrator, migration_router, obj
from sonara.services.migrate import sources
from sonara.services.migrate.adapters import files

router = migration_router()


@router.get("/sources/{source_id}/columns")
def migration_source_columns(source_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """``{files: [{upload_id, name, delimiter, headers, preset, columns, unused, known_columns, missing_title, sample}
    | {upload_id, name, error}]}`` for the source's CSV/TSV uploads (other adapters: an empty list)."""
    source = sources.require_use(user, sources.get_for(db, user, source_id))  # sample rows: the owner's data
    if source.adapter != "files":
        return {"files": []}
    ctx = sources.context(db, source, user_id=user.id)
    return obj({"files": files.columns(ctx)})
