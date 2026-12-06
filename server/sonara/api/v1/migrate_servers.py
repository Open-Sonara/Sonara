"""Sonara Migration (Phase 38), server and streaming sources (builder MS): the streaming connections a migration reads
with and their incremental consent, and Plex's sign-in. Every route needs ``migration.use``, refuses demo guests and
is out of reach of API keys (``api/migrate_common``).

* ``GET /migration/connections``: your Spotify and TIDAL connections, and whether they may read your library yet.
* ``POST /migration/connections/spotify/authorize`` / ``.../tidal/authorize``: the sign-in address that also asks to
  read your library (Spotify: saved tracks and albums, followed artists, recent plays; TIDAL: favorites). Nothing is
  asked until you start a migration; the sign-in returns to the Migration center page given as ``return_to`` (the
  wizard's draft), else to the Integrations page.
* ``POST /migration/sources/{id}/plex/pin`` and ``.../plex/pin/{pin_id}`` (administrators): Plex's sign-in for a Plex
  source. The token is stored as the source's encrypted credential and never returned.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Path
from sqlalchemy.orm import Session

from sonara.api.deps import DB
from sonara.api.migrate_common import MigrationAdmin, Migrator, migration_router, obj
from sonara.models import ProviderAccount, User
from sonara.schemas.migrate import MigrationAuthorizeIn
from sonara.services import spotify, tidal_account
from sonara.services.migrate import sources
from sonara.services.migrate.adapters import plex

router = migration_router()
PinId = Annotated[str, Path(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")]


def _connection(row: ProviderAccount | None, configured: bool, missing: list[str]) -> dict[str, Any]:
    return {
        "configured": configured,
        "connected": row is not None and row.status == "connected",
        "status": row.status if row is not None else None,
        "provider_account_id": row.id if row is not None else None,
        "display_name": row.display_name if row is not None else None,
        "library_access": row is not None and row.status == "connected" and not missing,
        "missing_scopes": missing,
    }


def connections(db: Session, user: User) -> dict[str, Any]:
    """Your streaming connections and what a migration may read with them (no tokens)."""
    spotify_row = spotify.account(db, user)
    tidal_row = tidal_account.account(db, user)
    tidal_missing = [] if tidal_account.has_collection_scope(tidal_row) else [tidal_account.COLLECTION_SCOPE]
    return {
        "spotify": _connection(spotify_row, spotify.config(db) is not None,
                               spotify.missing_library_scopes(spotify_row)),
        "tidal": _connection(tidal_row, tidal_account.configured(), tidal_missing),
    }  # fmt: skip


@router.get("/connections")
def migration_connections(db: DB, user: Migrator) -> dict[str, Any]:
    return obj(connections(db, user))


@router.post("/connections/spotify/authorize")
def migration_spotify_authorize(
    db: DB, user: Migrator, body: MigrationAuthorizeIn | None = None
) -> dict[str, Any]:
    """Spotify's sign-in address asking to read your library too (saved tracks and albums, followed artists, recent
    plays) besides your playlists. ``return_to``: the Migration center page the sign-in comes back to."""
    return_to = body.return_to if body is not None else None
    return {"authorize_url": spotify.start_authorization(db, user, library=True, return_to=return_to)}


@router.post("/connections/tidal/authorize")
def migration_tidal_authorize(
    db: DB, user: Migrator, body: MigrationAuthorizeIn | None = None
) -> dict[str, Any]:
    """TIDAL's sign-in address asking to read your favorites too (``collection.read``) besides your playlists.
    ``return_to``: the Migration center page the sign-in comes back to."""
    return_to = body.return_to if body is not None else None
    return {
        "authorize_url": tidal_account.start_authorization(db, user, collection=True, return_to=return_to)
    }


@router.post("/sources/{source_id}/plex/pin")
def migration_plex_pin(source_id: uuid.UUID, db: DB, user: MigrationAdmin) -> dict[str, Any]:
    """Start Plex's sign-in: ``{pin_id, code, auth_url, expires_at}``. Open ``auth_url``, approve, then poll."""
    return obj(plex.start_pin(db, user, sources.get_for(db, user, source_id)))


@router.post("/sources/{source_id}/plex/pin/{pin_id}")
def migration_plex_pin_check(
    source_id: uuid.UUID, pin_id: PinId, db: DB, user: MigrationAdmin
) -> dict[str, Any]:
    """Whether the sign-in was approved: ``{state: waiting | connected | expired}``."""
    return obj(plex.check_pin(db, user, sources.get_for(db, user, source_id), pin_id))


__all__ = ["connections", "router"]
