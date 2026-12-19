"""When likes, ratings, playlist contents and "not for me" changed (Phase 43, ``preference_changes``): the tables they
live in keep only the present, so an unlike or an earlier rating would leave no trace. The history starts empty with
1.15.0; nothing is made up for the time before.

Written where the change is made, in the same transaction: :func:`log` for one, :func:`log_many` for a bulk path (one
statement per 1,000 rows, never one per track). It is listening history: nothing is written while a person's history
is off, and it goes with the history (:func:`history_deleted`), the account (foreign key) and into ``GET /me/export``.
What nobody decided for a person isn't their taste and isn't written: smart and generated playlists, synced copies
of outside playlists, restored versions of a playlist, copies of one.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, delete, false, func, insert, or_, select, text
from sqlalchemy.orm import Session

from sonara.core.ids import uuid7
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import PreferenceChange, User

BATCH = 1000


@dataclass(frozen=True, slots=True)
class Change:
    """One change. ``old``/``new``: ratings 1-5. ``occurred_at`` None: now. ``date_known`` False: an import that
    couldn't say when it happened (the date is the import's)."""

    kind: str
    entity_type: str
    entity_id: uuid.UUID
    playlist_id: uuid.UUID | None = None
    old: int | None = None
    new: int | None = None
    occurred_at: datetime | None = None
    date_known: bool = True


def log(db: Session, user: User, change: Change, *, source: str = "native") -> None:
    if user.history_enabled:
        _write(db, user.id, [change], source)


def log_many(db: Session, user_id: uuid.UUID | None, changes: Iterable[Change], *, source: str) -> None:
    """Many changes of one person at once (nobody's when ``user_id`` is None)."""
    rows = list(changes)
    if rows and user_id is not None and db.scalar(select(User.history_enabled).where(User.id == user_id)):
        _write(db, user_id, rows, source)


def _write(db: Session, user_id: uuid.UUID, changes: list[Change], source: str) -> None:
    now = utcnow()
    rows = [{"id": uuid7(), "user_id": user_id, "kind": c.kind, "entity_type": c.entity_type, "entity_id": c.entity_id,
             "track_id": c.entity_id if c.entity_type == "track" else None, "playlist_id": c.playlist_id, "old": c.old,
             "new": c.new, "source": source, "date_known": c.date_known, "occurred_at": c.occurred_at or now}
            for c in changes]  # fmt: skip
    for start in range(0, len(rows), BATCH):
        db.execute(insert(PreferenceChange).values(rows[start : start + BATCH]))


def tracks(kind: str, track_ids: Iterable[uuid.UUID | None], playlist_id: uuid.UUID) -> list[Change]:
    """Tracks put into a playlist or taken out (slots without a track say nothing)."""
    return [Change(kind, "track", t, playlist_id=playlist_id) for t in track_ids if t is not None]


def merged(db: Session, entity_type: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """A track, album or artist became part of another: its history is the other's."""
    params = {"k": entity_type, "s": source_id, "t": target_id}
    track = ", track_id = :t" if entity_type == "track" else ""
    db.execute(text(f"UPDATE preference_changes SET entity_id = :t{track}"  # noqa: S608 - a constant
                    " WHERE entity_type = :k AND entity_id = :s"), params)  # fmt: skip


def migration_undone(db: Session, kind: str, *, user_id: uuid.UUID | None = None, entity_type: str = "track",
                     entity_ids: Iterable[uuid.UUID] | None = None,
                     playlist_ids: Iterable[uuid.UUID] | None = None) -> None:  # fmt: skip
    """A migration was rolled back: what it wrote goes with it."""
    stmt = delete(PreferenceChange).where(PreferenceChange.source == "migration", PreferenceChange.kind == kind,
                                          PreferenceChange.entity_type == entity_type)  # fmt: skip
    if user_id is not None:
        stmt = stmt.where(PreferenceChange.user_id == user_id)
    if playlist_ids is not None:
        stmt = stmt.where(in_values(PreferenceChange.playlist_id, list(playlist_ids)))
    if entity_ids is not None:
        stmt = stmt.where(in_values(PreferenceChange.entity_id, list(entity_ids)))
    db.execute(stmt)


def history_deleted(db: Session, user_id: uuid.UUID, *, since: datetime | None, until: datetime | None = None,
                    before: datetime | None = None, about: dict[str, Collection[uuid.UUID]] | None = None,
                    dry_run: bool = False) -> int:  # fmt: skip
    """The person deleted their listening history (from ``since`` and up to ``until``, or all of it). ``about``: only
    what it says about some tracks, artists and albums (entity type to ids). ``before``: a deletion applied again after a
    restore spares what happened after it. ``dry_run`` only counts."""
    where = [PreferenceChange.user_id == user_id]
    if since is not None:
        where.append(PreferenceChange.occurred_at >= since)
    if until is not None:
        where.append(PreferenceChange.occurred_at < until)
    if before is not None:
        where.append(PreferenceChange.occurred_at <= before)
    if about is not None:
        named = [and_(PreferenceChange.entity_type == kind, in_values(PreferenceChange.entity_id, list(ids)))
                 for kind, ids in about.items() if ids]  # fmt: skip
        where.append(or_(false(), *named))
    if dry_run:
        return db.scalar(select(func.count()).select_from(PreferenceChange).where(*where)) or 0
    return int(getattr(db.execute(delete(PreferenceChange).where(*where)), "rowcount", 0) or 0)


def export(db: Session, user_id: uuid.UUID, *, batch: int = 2000) -> Iterator[list[dict[str, Any]]]:
    """For ``GET /me/export``, oldest first, in batches."""
    last: tuple[datetime, uuid.UUID] | None = None
    while True:
        stmt = select(PreferenceChange).where(PreferenceChange.user_id == user_id)
        if last is not None:
            stmt = stmt.where(
                (PreferenceChange.occurred_at > last[0])
                | ((PreferenceChange.occurred_at == last[0]) & (PreferenceChange.id > last[1]))
            )
        rows = list(db.scalars(stmt.order_by(PreferenceChange.occurred_at, PreferenceChange.id).limit(batch)))
        if not rows:
            return
        yield [{"kind": r.kind, "type": r.entity_type, "id": str(r.entity_id),
                "playlist_id": str(r.playlist_id) if r.playlist_id else None, "old": r.old, "new": r.new,
                "source": r.source, "date_known": r.date_known, "at": r.occurred_at.isoformat()}
               for r in rows]  # fmt: skip
        last = (rows[-1].occurred_at, rows[-1].id)
