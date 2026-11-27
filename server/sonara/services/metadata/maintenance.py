"""Library-wide metadata maintenance run by the worker."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select

from sonara.db.session import get_sessionmaker
from sonara.models import Track
from sonara.services.library.catalog import CatalogCache, resolve_and_apply

logger = logging.getLogger(__name__)
BATCH = 500


def reresolve_all() -> int:
    """Re-resolve every track's effective metadata (after the precedence order changed).

    Works in committed batches, so an interrupted run leaves a consistent library; saving the
    precedence again simply runs it again.
    """
    session_factory = get_sessionmaker()
    last_id: uuid.UUID | None = None
    done = 0
    while True:
        with session_factory() as db:
            stmt = select(Track).order_by(Track.id).limit(BATCH)
            if last_id is not None:
                stmt = stmt.where(Track.id > last_id)
            tracks = list(db.scalars(stmt))
            if not tracks:
                break
            cache = CatalogCache()
            for track in tracks:
                resolve_and_apply(db, track, cache=cache)
            db.commit()
            last_id = tracks[-1].id
            done += len(tracks)
    logger.info("metadata re-resolved", extra={"tracks": done})
    return done
