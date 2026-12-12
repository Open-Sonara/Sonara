"""Sonara Vault (Phase 40) revisions — owner: the revisions builder. Routes (``vault.use``; demo guests refused, API
keys denied):

* ``GET /vault/revisions``: revisions newest first, by entity type and id; one's own entities, configuration with the
  permission that edits it, everything with ``vault.manage`` (others' revisions answer 404 everywhere);
* ``GET /vault/revisions/compare?a=&b=``: what changed from revision ``a`` to ``b`` (``b`` omitted: to now);
* ``GET /vault/revisions/{id}``: one revision with its state;
* ``POST /vault/revisions/{id}/restore``: apply it through the owning service (the current state is kept as a revision
  first, so a restore can be undone the same way);
* ``GET /vault/revisions/flow/{workflow_id}/versions/compare?a=&b=`` and
  ``POST /vault/revisions/flow/{workflow_id}/versions/{number}/restore``: Flow graphs, which Flow keeps as versions.

Metadata keeps its field history under ``/metadata`` (``api/v1/metadata.py``).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Query

from sonara.api.deps import DB
from sonara.api.vault_common import (
    DEFAULT,
    Cursor,
    Limit,
    VaultUser,
    next_time_cursor,
    obj,
    time_cursor,
    vault_router,
)
from sonara.schemas.vault_revisions import RevisionOut, RevisionPage, RevisionRestoreIn, VersionRestoreIn
from sonara.services.vault import revisions, revisions_flow

router = vault_router()


@router.get("/revisions")
def list_revisions(db: DB, user: VaultUser, entity_type: str | None = Query(default=None, max_length=32),
                   entity_id: str | None = Query(default=None, max_length=200), mine: bool = False,
                   limit: Limit = DEFAULT, cursor: Cursor = None) -> RevisionPage:  # fmt: skip
    """Revisions newest first (states left out: ``GET /vault/revisions/{id}``)."""
    rows = revisions.list_revisions(db, user, entity_type=entity_type, entity_id=entity_id, mine=mine,
                                    after=time_cursor(cursor), limit=limit)  # fmt: skip
    return RevisionPage(items=[RevisionOut.model_validate(revisions.describe(r, state)) for r, state in rows],
                        next_cursor=next_time_cursor([r for r, _ in rows], limit))  # fmt: skip


@router.get("/revisions/compare")
def compare_revisions(db: DB, user: VaultUser, a: uuid.UUID, b: uuid.UUID | None = None) -> dict[str, Any]:
    """What changed from revision ``a`` to revision ``b`` of the same item, or to the item as it is now."""
    return obj(revisions.compare(db, user, a, b))


@router.get("/revisions/{revision_id}")
def get_revision(revision_id: uuid.UUID, db: DB, user: VaultUser) -> dict[str, Any]:
    revision = revisions.get_visible(db, user, revision_id)
    return obj({**revisions.describe(revision), "state": revision.state})


@router.post("/revisions/{revision_id}/restore")
def restore_revision(
    revision_id: uuid.UUID, body: RevisionRestoreIn, db: DB, user: VaultUser
) -> dict[str, Any]:
    """Restore a revision (``mode`` and ``entry_ids`` for playlists). ``undo_revision_id`` is the revision holding
    what was there before."""
    return obj(revisions.restore(db, user, revision_id, mode=body.mode, entry_ids=tuple(body.entry_ids)))


@router.get("/revisions/flow/{workflow_id}/versions/compare")
def compare_flow_versions(workflow_id: uuid.UUID, db: DB, user: VaultUser, a: int = Query(ge=1),
                          b: int | None = Query(default=None, ge=1)) -> dict[str, Any]:  # fmt: skip
    """Nodes, connections and variables that differ between two versions of a workflow (``b`` omitted: the draft)."""
    return obj(revisions_flow.compare_versions(db, user, workflow_id, a, b))


@router.post("/revisions/flow/{workflow_id}/versions/{number}/restore")
def restore_flow_version(workflow_id: uuid.UUID, number: int, body: VersionRestoreIn, db: DB,
                         user: VaultUser) -> dict[str, Any]:  # fmt: skip
    """Copy a version's graph into the draft (edit access), secrets included; publish it to use it."""
    return obj(
        revisions_flow.restore_version(db, user, workflow_id, number, discard_draft=body.discard_draft)
    )
