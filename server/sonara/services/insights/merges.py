"""Two tracks, albums, artists, genres or songs become one: the ids in what people saved follow (decisions §8; ID9).

Filters, dashboards and reports name things by id inside JSON. The merge functions of the library call :func:`merged`
beside the other features' hooks, before the source is deleted. Results that were frozen (report runs, shares, link
snapshots) keep the names they had.

Ids are unique across all kinds of things, so an id found anywhere in a definition is that thing. A value like ``t:<id>``
(a recording key) follows too. Builders whose tables hold ids register a function::

    @merges.on_merge
    def _achievements(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None: ...
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy import Text, cast, select
from sqlalchemy.orm import Session

from sonara.models import InsightsDashboard, InsightsFilter, InsightsReport

__all__ = ["Kind", "merged", "on_merge", "renamed"]

Kind = Literal["track", "album", "artist", "genre", "work"]
Handler = Callable[[Session, str, uuid.UUID, uuid.UUID], None]
_handlers: dict[str, Handler] = {}

# JSON columns with definitions in them
_DEFINITIONS: tuple[tuple[Any, Any], ...] = (
    (InsightsFilter, InsightsFilter.tree),
    (InsightsDashboard, InsightsDashboard.config),
    (InsightsReport, InsightsReport.config),
)


def on_merge(fn: Handler) -> Handler:
    """Decorator: run ``fn(db, kind, source_id, target_id)`` at every merge, in its transaction. Keep it quick: merges
    run in bulk."""
    _handlers[f"{fn.__module__}.{fn.__qualname__}"] = fn
    return fn


def renamed(value: Any, old: str, new: str) -> Any:
    """JSON with ``old`` replaced by ``new`` wherever it is a value or ends one (``t:<old>``). A list of texts names
    each once."""
    if isinstance(value, str):
        head, colon, found = value.rpartition(":")
        return f"{head}{colon}{new}" if found == old else value
    if isinstance(value, list):
        items = [renamed(item, old, new) for item in value]
        return list(dict.fromkeys(items)) if items and all(isinstance(i, str) for i in items) else items
    if isinstance(value, dict):
        return {key: renamed(item, old, new) for key, item in value.items()}
    return value


def merged(db: Session, kind: Kind, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """``source`` is now ``target``. Versions aren't raised: for the person it is the same definition."""
    if source_id == target_id:
        return
    from sonara.services.insights.jobs import load_modules

    load_modules()
    db.flush()
    old, new = str(source_id), str(target_id)
    for model, column in _DEFINITIONS:
        for row in db.scalars(select(model).where(cast(column, Text).contains(old)).with_for_update()):
            setattr(row, column.key, renamed(getattr(row, column.key), old, new))
    for handler in list(_handlers.values()):
        handler(db, kind, source_id, target_id)
    db.flush()
