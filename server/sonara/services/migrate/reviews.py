"""The review center (builder MX; spec §54.40): items a person decides — unmatched or ambiguous recordings, conflicting
editions, metadata conflicts, unsupported rules, user mapping conflicts, unresolved paths, items over a cap… — fed by
every builder through :func:`add`.

:func:`add` is implemented by the foundation so every builder can feed the queue before the merge: one open item per
``(source_id, kind, source_key)`` (the partial unique index ``uq_migration_review_items_open``: adding the same
problem again on a later run updates the open item instead of duplicating it), payload plain JSON (no secrets, no
paths), the actions that apply (``views.REVIEW_ACTIONS``). Listing, resolution and bulk resolution are MX's: decisions
are written to the mapping (``mappings.decide``) so later runs keep them (MX54); ownership is enforced (a personal
item is only its owner's).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.models import MigrationJob, MigrationReviewItem, User
from sonara.models.migrate import REVIEW_KINDS, REVIEW_OPEN
from sonara.services.migrate.base import Page, not_built
from sonara.services.migrate.events import clean
from sonara.services.migrate.journal import jsonable
from sonara.services.migrate.views import REVIEW_ACTIONS, ReviewItemView

_OPEN = "state IN ('open', 'deferred')"
MAX_PAYLOAD = 16 * 1024


def add(db: Session, *, job: MigrationJob | None, source_id: uuid.UUID, owner_id: uuid.UUID, kind: str,
        source_key: str, category: str | None = None, payload: dict[str, Any] | None = None,
        actions: list[str] | None = None, mapping_id: uuid.UUID | None = None) -> uuid.UUID:  # fmt: skip
    """Put an item in the review queue (or refresh the open item for the same source, kind and key). Returns the item
    id. ``owner_id`` is who decides it: the Sonara account the data belongs to (personal items) or the job's owner."""
    if kind not in REVIEW_KINDS:
        raise ValueError(f"unknown review kind {kind!r}")
    unknown = [a for a in actions or [] if a not in REVIEW_ACTIONS]
    if unknown:
        raise ValueError(f"unknown review actions {unknown}")
    data = clean(jsonable(payload or {}))
    if len(json.dumps(data, default=str)) > MAX_PAYLOAD:
        raise ValueError("review payloads are small (at most 16 KB)")
    values = {"id": uuid.uuid4(), "job_id": job.id if job is not None else None, "source_id": source_id,
              "owner_id": owner_id, "mapping_id": mapping_id, "kind": kind, "category": category,
              "source_key": source_key[:512], "state": "open", "payload": data,
              "actions": list(actions or ["skip", "defer"])}  # fmt: skip
    stmt = insert(MigrationReviewItem).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=["source_id", "kind", "source_key"], index_where=text(_OPEN),
        set_={"job_id": stmt.excluded.job_id, "payload": stmt.excluded.payload, "actions": stmt.excluded.actions,
              "mapping_id": func.coalesce(stmt.excluded.mapping_id, MigrationReviewItem.mapping_id),
              "category": stmt.excluded.category, "updated_at": func.now()},
    )  # fmt: skip
    item_id = db.execute(stmt.returning(MigrationReviewItem.id)).scalar()
    assert item_id is not None
    return item_id


def count_open(db: Session, *, job_id: uuid.UUID | None = None, owner_id: uuid.UUID | None = None) -> int:
    query = (
        select(func.count())
        .select_from(MigrationReviewItem)
        .where(MigrationReviewItem.state.in_(REVIEW_OPEN))
    )
    if job_id is not None:
        query = query.where(MigrationReviewItem.job_id == job_id)
    if owner_id is not None:
        query = query.where(MigrationReviewItem.owner_id == owner_id)
    return int(db.scalar(query) or 0)


def list_items(db: Session, user: User, *, state: str | None = None, kind: str | None = None,
               job_id: uuid.UUID | None = None, source_id: uuid.UUID | None = None, everyone: bool = False,
               cursor: str | None = None, limit: int = 50) -> Page[ReviewItemView]:  # fmt: skip
    """The review queue the person may see, filtered, with a cursor."""
    not_built("The migration review queue")


def resolve(db: Session, user: User, item_id: uuid.UUID, action: str, data: dict[str, Any] | None = None
            ) -> ReviewItemView:  # fmt: skip
    """Apply one action to an item (writes the decision to its mapping: sticky across runs)."""
    not_built("Resolving migration review items")


def bulk_resolve(db: Session, user: User, item_ids: list[uuid.UUID], action: str,
                 data: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """Apply one action to compatible items: ``{resolved, skipped: [{id, reason}]}``."""
    not_built("Resolving migration review items")


__all__ = ["add", "bulk_resolve", "count_open", "list_items", "resolve"]
