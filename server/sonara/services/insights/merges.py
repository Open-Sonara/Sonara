"""Two tracks, albums, artists, genres or songs become one: the ids in what people saved follow (decisions §8; ID9).

Filters, dashboards and reports name things by id inside JSON, and so do jobs and files that aren't made yet. The merge
functions of the library call :func:`merged` beside the other features' hooks, before the source is deleted. Results that
were frozen (report runs) keep what they said.

What has a foreign key or its own hook isn't here: the plays, likes and where files came from move in the library's merge
functions (``library/duplicates.py``, ``metadata/editor.py``), Blends in ``blend/merges.py``. Devices and playlists are
never merged; what names a deleted one says so when it's read.

Ids are unique across all kinds of things, so an id found anywhere in a definition is that thing. A value like ``t:<id>``
(a recording key) follows too. Builders whose tables hold ids register a function::

    @merges.on_merge
    def _achievements(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None: ...
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy import Text, cast, select, text, update
from sqlalchemy.orm import Session

from sonara.models import (
    InsightsDashboard,
    InsightsExport,
    InsightsFilter,
    InsightsJob,
    InsightsLedgerEntry,
    InsightsReport,
    ScrobbleItem,
)

__all__ = ["Kind", "merged", "on_merge", "renamed"]

Kind = Literal["track", "album", "artist", "genre", "work"]
Handler = Callable[[Session, str, uuid.UUID, uuid.UUID], None]
_handlers: dict[str, Handler] = {}

# JSON columns with definitions in them, and which rows are still asked
_DEFINITIONS: tuple[tuple[Any, Any, Any], ...] = (
    (InsightsFilter, InsightsFilter.tree, None),
    (InsightsDashboard, InsightsDashboard.config, None),
    (InsightsReport, InsightsReport.config, None),
    (InsightsExport, InsightsExport.params, None),  # (a file that expired can be made again)
    (InsightsJob, InsightsJob.params, InsightsJob.status.in_(("queued", "running", "waiting"))),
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
    for model, column, asked in _DEFINITIONS:
        stmt = select(model).where(cast(column, Text).contains(old))
        for row in db.scalars((stmt if asked is None else stmt.where(asked)).with_for_update()):
            setattr(row, column.key, renamed(getattr(row, column.key), old, new))
    for handler in list(_handlers.values()):
        handler(db, kind, source_id, target_id)
    db.flush()


# --- tables without a module of their own -----------------------------------------------------------------------------------


@on_merge
def _track(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Plays that are only left as sums, what waits to be sent to a service, and what keeps deleted plays away."""
    if kind != "track":
        return
    from sonara.services.insights import selection
    from sonara.services.timemachine import sealing

    old, new = f"t:{source_id}", f"t:{target_id}"
    sealing.renamed(db, old, new)
    selection.renamed(db, old, new)
    db.execute(update(ScrobbleItem).where(ScrobbleItem.track_id == source_id).values(track_id=target_id)
               .execution_options(synchronize_session=False))  # fmt: skip


# The tracks of an album or artist, after they moved to the target: its plays are found by them (there is no index on what
# a play was started from)
_PLAYED_FROM = {
    "album": "SELECT id FROM tracks WHERE album_id = :t UNION SELECT track_id FROM track_releases WHERE album_id = :t",
    "artist": "SELECT track_id FROM track_artists WHERE artist_id = :t",
}


@on_merge
def _played_from(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Plays started from the album's or artist's page say the one that is there now."""
    if (tracks := _PLAYED_FROM.get(kind)) is not None:
        db.execute(text(f"UPDATE listening_events SET context_id = :t WHERE context_type = :kind AND context_id = :s "  # noqa: S608
                        f"AND track_id IN ({tracks})"), {"s": source_id, "t": target_id, "kind": kind})  # fmt: skip


@on_merge
def _once(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """What was announced for the one isn't announced again for the other."""
    del kind  # an id is in there whatever it is of
    model, old, new = InsightsLedgerEntry, str(source_id), str(target_id)
    for row in db.scalars(select(model).where(model.subject_key.contains(old))).all():
        subject = row.subject_key.replace(old, new)
        there = select(model.id).where(model.user_id.is_not_distinct_from(row.user_id), model.kind == row.kind,
                                       model.subject_key == subject, model.period_key == row.period_key)  # fmt: skip
        if db.scalar(there) is not None:
            db.delete(row)
        else:
            row.subject_key = subject
        db.flush()
