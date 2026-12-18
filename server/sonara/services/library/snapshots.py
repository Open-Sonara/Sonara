"""The library's totals, one row per day (Phase 43, Sonara Insights): ``library_snapshots``.

``data`` is made of sections, each written by whoever knows it (:func:`store` merges them):

* ``totals``: ``browse.library_stats`` (tracks, albums, artists, duration, size, missing and unreadable files).
* ``files``: the audio files that are present, as a total and per codec: ``{"count", "bytes", "duration_ms",
  "codecs": [{"codec", "count", "bytes", "duration_ms"}]}``. Files, not tracks: a track can have several.

A row with ``root_id`` null is the whole library, the others one library folder each.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.ids import uuid7
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, LibraryRoot, LibrarySnapshot
from sonara.services.library import browse


def store(
    db: Session, sections: dict[str, Any], *, root_id: uuid.UUID | None = None, day: date | None = None
) -> None:
    """Write sections into a day's snapshot (today's by default), leaving its other sections as they are."""
    stmt = insert(LibrarySnapshot).values(id=uuid7(), day=day or utcnow().date(), root_id=root_id, data=sections,
                                          computed_at=utcnow())  # fmt: skip
    db.execute(stmt.on_conflict_do_update(
        constraint="uq_library_snapshots_day_root",
        set_={"data": LibrarySnapshot.data.op("||")(stmt.excluded.data), "computed_at": stmt.excluded.computed_at},
    ))  # fmt: skip


def take(db: Session) -> int:
    """Today's ``totals`` and ``files`` of the whole library and of every library folder. Returns rows written."""
    files: dict[uuid.UUID | None, dict[str, dict[str, int]]] = {}
    rows = db.execute(
        select(AudioFile.library_root_id, AudioFile.codec, func.count(), func.sum(AudioFile.size_bytes),
               func.sum(AudioFile.duration_ms))
        .where(AudioFile.status == "present").group_by(AudioFile.library_root_id, AudioFile.codec)
    )  # fmt: skip
    for of_root, codec, count, size, duration in rows:
        for key in (None, of_root):
            entry = files.setdefault(key, {}).setdefault(codec, {"count": 0, "bytes": 0, "duration_ms": 0})
            entry["count"] += int(count)
            entry["bytes"] += int(size or 0)
            entry["duration_ms"] += int(duration or 0)
    roots: list[uuid.UUID | None] = [None, *db.scalars(select(LibraryRoot.id))]
    for root_id in roots:
        codecs = files.get(root_id, {})
        total = {name: sum(c[name] for c in codecs.values()) for name in ("count", "bytes", "duration_ms")}
        listed = [{"codec": codec, **c} for codec, c in sorted(codecs.items(), key=lambda i: -i[1]["count"])]
        store(db, {"totals": asdict(browse.library_stats(db, root_id)), "files": {**total, "codecs": listed}},
              root_id=root_id)  # fmt: skip
    return len(roots)


def latest(
    db: Session, *, root_id: uuid.UUID | None = None, section: str = "totals"
) -> LibrarySnapshot | None:
    """The last snapshot that has ``section`` (None before the first one)."""
    return db.scalars(select(LibrarySnapshot).where(_of(root_id), LibrarySnapshot.data.has_key(section))
                      .order_by(LibrarySnapshot.day.desc()).limit(1)).first()  # fmt: skip


def history(
    db: Session, since: date, until: date, *, root_id: uuid.UUID | None = None
) -> list[LibrarySnapshot]:
    """The snapshots from ``since`` to ``until`` (inclusive), oldest first. Days without one weren't recorded."""
    return list(db.scalars(select(LibrarySnapshot).where(_of(root_id), LibrarySnapshot.day >= since,
                                                         LibrarySnapshot.day <= until)
                           .order_by(LibrarySnapshot.day)))  # fmt: skip


def _of(root_id: uuid.UUID | None) -> Any:
    return LibrarySnapshot.root_id.is_(None) if root_id is None else LibrarySnapshot.root_id == root_id


__all__ = ["history", "latest", "store", "take"]
