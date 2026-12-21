"""Two tracks, albums, artists, genres or songs become one: what the Visualizer keeps about the one that goes follows.

The library's merge functions call :func:`merged` beside the other features' hooks, before the source is deleted. Rules
name things by id inside JSON; timelines have a foreign key. Whoever adds a table or a column with such an id registers a
handler::

    @merges.on_merge
    def _mine(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None: ...

It runs in the merge's transaction. Keep it quick: merges run in bulk.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Literal

from sqlalchemy import Text, cast, or_, select
from sqlalchemy.orm import Session

from sonara.models import Track, VisualizerRule, VisualizerTimeline
from sonara.services.insights.merges import renamed
from sonara.services.visualizer import registry

__all__ = ["TIMING_MS", "Kind", "merged", "on_merge", "renamed"]

Kind = Literal["track", "album", "artist", "genre", "work"]
Handler = Callable[[Session, str, uuid.UUID, uuid.UUID], None]
_handlers: dict[str, Handler] = {}
TIMING_MS = 1000  # a difference in length that can be heard as wrong timing


def on_merge(fn: Handler) -> Handler:
    """Decorator: run ``fn(db, kind, source_id, target_id)`` at every merge, in its transaction."""
    _handlers[f"{fn.__module__}.{fn.__qualname__}"] = fn
    return fn


def merged(db: Session, kind: Kind, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """``source`` is now ``target``."""
    if source_id == target_id:
        return
    registry.load()
    db.flush()
    for handler in list(_handlers.values()):
        handler(db, kind, source_id, target_id)
    db.flush()


@on_merge
def _rules(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Ids are unique across all kinds of things, so one found anywhere in a rule is that thing."""
    del kind
    old, new = str(source_id), str(target_id)
    found = or_(
        cast(VisualizerRule.conditions, Text).contains(old), cast(VisualizerRule.action, Text).contains(old)
    )
    for rule in db.scalars(select(VisualizerRule).where(found).with_for_update()):
        rule.conditions = renamed(rule.conditions, old, new)
        rule.action = renamed(rule.action, old, new)


@on_merge
def _timelines(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """The timeline goes with the song. Two copies of a song can begin at another moment: when the one that stays is longer
    or shorter than the one the timeline was made for (``recording.duration_ms``), somebody has to look at the timing."""
    if kind != "track":
        return
    length = db.scalar(select(Track.duration_ms).where(Track.id == target_id))
    for timeline in db.scalars(select(VisualizerTimeline).where(VisualizerTimeline.track_id == source_id)):
        timeline.track_id = target_id
        made_for = (timeline.recording or {}).get("duration_ms")
        if isinstance(made_for, int | float) and length is not None and abs(made_for - length) > TIMING_MS:
            timeline.needs_check = True
