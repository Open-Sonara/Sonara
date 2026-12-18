"""Filters a person saved to use again (``insights_filters``): a name and a condition tree for one dataset.

The tree is checked when it's saved: every field must exist, the person must be allowed to use it, and every id must be
there. Read again later, what is gone since is only flagged (``missing``) and matches nothing (decisions §8).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import InsightsFilter, User
from sonara.services.insights.query import datasets, engine, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.scope import as_person

__all__ = ["MAX_SAVED", "create", "delete", "get", "listing", "out", "update"]

MAX_SAVED = 100
MAX_NAME = 120


def _name(value: str) -> str:
    name = " ".join(value.split())
    if not 1 <= len(name) <= MAX_NAME:
        raise ValidationFailed({"name": [f"needs 1 to {MAX_NAME} characters"]})
    return name


def _tree(ctx: Context, dataset: str, tree: dict[str, Any]) -> dict[str, Any]:
    with as_person(ctx.db, ctx.user):
        node = engine.checked_filters(ctx, dataset, tree)
        ds = datasets.get(dataset)
        assert ds is not None
        if node is None:
            raise ValidationFailed({"filters": ["add at least one condition"]})
        refs.require(ctx, node, ds.filter_fields())
    return node


def _free(db: Session, user: User, name: str, besides: uuid.UUID | None = None) -> None:
    stmt = select(InsightsFilter.id).where(InsightsFilter.user_id == user.id, InsightsFilter.name == name)
    if besides is not None:
        stmt = stmt.where(InsightsFilter.id != besides)
    if db.scalar(stmt) is not None:
        raise Conflict(f"You already have a filter called “{name}”.", details={"field": "name"})


def listing(db: Session, user: User, dataset: str | None = None) -> list[InsightsFilter]:
    stmt = select(InsightsFilter).where(InsightsFilter.user_id == user.id)
    if dataset is not None:
        stmt = stmt.where(InsightsFilter.dataset == dataset)
    return list(db.scalars(stmt.order_by(func.lower(InsightsFilter.name), InsightsFilter.id)))


def get(db: Session, user: User, filter_id: uuid.UUID) -> InsightsFilter:
    row = db.scalar(
        select(InsightsFilter).where(InsightsFilter.id == filter_id, InsightsFilter.user_id == user.id)
    )
    if row is None:
        raise NotFound("Filter not found.")
    return row


def create(ctx: Context, *, name: str, dataset: str, tree: dict[str, Any]) -> InsightsFilter:
    db, user = ctx.db, ctx.user
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())  # so nobody passes the limit twice
    count = db.scalar(
        select(func.count()).select_from(InsightsFilter).where(InsightsFilter.user_id == user.id)
    )
    if (count or 0) >= MAX_SAVED:
        raise Conflict(f"You can keep {MAX_SAVED} filters. Delete one you no longer need.")
    name = _name(name)
    _free(db, user, name)
    row = InsightsFilter(user_id=user.id, name=name, dataset=dataset, tree=_tree(ctx, dataset, tree))
    db.add(row)
    db.flush()
    return row


def update(
    ctx: Context, filter_id: uuid.UUID, *, name: str | None = None, tree: dict[str, Any] | None = None
) -> InsightsFilter:
    """Rename it or replace its conditions (its dataset stays: another one has other fields)."""
    row = get(ctx.db, ctx.user, filter_id)
    if name is not None:
        row.name = _name(name)
        _free(ctx.db, ctx.user, row.name, besides=row.id)
    if tree is not None:
        row.tree = _tree(ctx, row.dataset, tree)
    ctx.db.flush()
    return row


def delete(db: Session, user: User, filter_id: uuid.UUID) -> None:
    db.delete(get(db, user, filter_id))
    db.flush()


def out(ctx: Context, rows: list[InsightsFilter]) -> list[dict[str, Any]]:
    """As the person gets them. ``available`` false: its data isn't there any more, or not for them."""
    result = []
    with as_person(ctx.db, ctx.user):
        for row in rows:
            ds = datasets.get(row.dataset)
            usable = ds is not None and ctx.has(ds.permission)
            gone = refs.missing(ctx, row.tree, ds.filter_fields()) if ds is not None and usable else []
            labels = refs.labels(ctx, row.tree, ds.filter_fields()) if ds is not None and usable else {}
            result.append({"id": row.id, "name": row.name, "dataset": row.dataset, "filters": row.tree,
                           "available": usable, "missing": gone, "labels": labels, "created_at": row.created_at,
                           "updated_at": row.updated_at})  # fmt: skip
    return result
