"""From recording keys to what a person sees (decisions §5.2): the one mapper every Time Machine list goes through.

:func:`resolve` turns ordered :class:`Row` s (recording keys; duplicates allowed, order kept) into :class:`Item` s:
a library track (``TrackOut``, with the person's likes, ratings, genres and availability) when there is one the person
may see, or a **reference** (shown, not playable) with its reason: ``deleted`` (gone, or in the recycle bin),
``file_missing`` (``Track.available`` false), ``storage_unavailable`` (its file is on storage that can't be read now)
or ``not_imported`` (an ``x:``/``s:`` key: never matched to the library). Library tracks the person's restrictions
hide are dropped and counted (``hidden``), never named. Versions are never collapsed (TI11): a row shows exactly the
recording its key names, or the substitution the caller resolved (``identity.resolve``), with its reason.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import Track, User
from sonara.services import restrictions
from sonara.services.timemachine import keys, registry

__all__ = ["Item", "Resolved", "Row", "Substitution", "resolve"]

_UNPLAYABLE_STORAGE = ("unavailable", "archived")


@dataclass(frozen=True)
class Substitution:
    """What plays instead of the recording a key names (``mode`` ``exact``/``equivalent``/``related_approved``),
    shown with its ``reason``."""

    mode: str
    track_id: uuid.UUID
    reason: str

    def out(self) -> dict[str, Any]:
        return {"mode": self.mode, "track_id": str(self.track_id), "reason": self.reason}


@dataclass(frozen=True)
class Row:
    """One position of a list: a recording key, its entry kind (``memory``, ``owned_then``, ``recommendation``,
    ``reference``), its evidence (``{"kinds": [...], "plays": n, …}``: §3 evidence kinds and counts), the labels to
    show if it becomes a reference (snapshots), an optional substitution and when it was played (chronological
    replays)."""

    key: str
    kind: str = "memory"
    evidence: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    substitution: Substitution | None = None
    played_at: datetime | None = None


@dataclass
class Item:
    """``track`` is a ``TrackOut`` (None for references to recordings not in the library); ``reference`` is
    ``{title, artist, album, external_recording_id, reason, reason_label}`` when the item can't be played; ``playable``
    is true only for an available library track."""

    position: int
    key: str
    kind: str
    track: Any | None
    reference: dict[str, Any] | None
    evidence: dict[str, Any]
    substitution: dict[str, Any] | None
    played_at: datetime | None
    playable: bool

    def out(self) -> dict[str, Any]:
        return {"position": self.position, "key": self.key, "kind": self.kind,
                "track": self.track.model_dump(mode="json") if self.track is not None else None,
                "reference": self.reference, "evidence": self.evidence, "substitution": self.substitution,
                "played_at": self.played_at.astimezone(UTC).isoformat() if self.played_at else None,
                "playable": self.playable}  # fmt: skip


@dataclass
class Resolved:
    """``items`` in order; ``hidden``: rows dropped because the person's restrictions hide their track; ``skipped``:
    references dropped because the caller asked to skip unavailable recordings; ``references``: references kept."""

    items: list[Item]
    hidden: int = 0
    skipped: int = 0
    references: int = 0

    @property
    def warnings(self) -> list[dict[str, str]]:
        return [registry.warning("restricted_hidden")] if self.hidden else []


def _reference(row: Row, reason: str, *, title: str | None = None, artist: str | None = None,
               album: str | None = None, external_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    return {"title": title or row.title, "artist": artist or row.artist, "album": album or row.album,
            "external_recording_id": str(external_id) if external_id else None, "reason": reason,
            "reason_label": registry.REFERENCE_REASONS[reason]}  # fmt: skip


def resolve(
    db: Session,
    user: User,
    rows: Sequence[Row],
    *,
    unavailable: Literal["reference", "skip"] = "reference",
) -> Resolved:
    """Map ``rows`` to items (see the module docstring). Restrictions are the person's own (``restrictions.of``),
    whatever the session has; ``unavailable="skip"`` drops references instead of showing them."""
    from sonara.api.v1._tracks import track_outs
    from sonara.models import ExternalRecording

    wanted: dict[int, uuid.UUID | None] = {}
    for i, row in enumerate(rows):
        wanted[i] = row.substitution.track_id if row.substitution is not None else keys.track_id(row.key)
    track_ids = list({t for t in wanted.values() if t is not None})
    table = Track.__table__
    existing: dict[uuid.UUID, tuple[Any, bool]] = {}
    if track_ids:
        for track_id, deleted_at, available in db.execute(
            select(table.c.id, table.c.deleted_at, table.c.available).where(in_values(table.c.id, track_ids))
        ):
            existing[track_id] = (deleted_at, bool(available))
    rules = restrictions.of(user)
    visible: dict[uuid.UUID, Track] = {}
    if existing:
        stmt = select(Track).where(in_values(Track.id, list(existing)))
        if rules.active:
            stmt = stmt.where(restrictions.track_clause(rules, Track))
        visible = {t.id: t for t in db.scalars(stmt)}
    outs = {o.id: o for o in track_outs(db, user, list(visible.values()))} if visible else {}
    external_ids = list({x for x in (keys.external_id(r.key) for r in rows) if x is not None})
    external = {e.id: e for e in db.scalars(select(ExternalRecording).where(in_values(ExternalRecording.id,
                                                                                         external_ids)))
                } if external_ids else {}  # fmt: skip

    result = Resolved(items=[])
    for i, row in enumerate(rows):
        track_id = wanted[i]
        out: Any = None
        reference: dict[str, Any] | None = None
        if track_id is not None:
            if track_id in existing and track_id not in visible:
                result.hidden += 1
                continue
            if track_id not in existing:
                reference = _reference(row, "deleted")
            else:
                track = visible[track_id]
                out = outs.get(track_id)
                title = track.title
                artist = ", ".join(a.name for a in track.display_artists)
                album = track.album.title if track.album is not None else None
                deleted_at, available = existing[track_id]
                reason = None
                if deleted_at is not None:
                    reason = "deleted"
                elif not available:
                    reason = "file_missing"
                elif out is not None and out.availability in _UNPLAYABLE_STORAGE:
                    reason = "storage_unavailable"
                if reason is not None:
                    reference = _reference(row, reason, title=title, artist=artist, album=album)
        else:
            ext_id = keys.external_id(row.key)
            ext = external.get(ext_id) if ext_id is not None else None
            if ext is not None:
                reference = _reference(row, "not_imported", title=ext.title, artist=", ".join(ext.artists or []),
                                       album=ext.album, external_id=ext.id)  # fmt: skip
            else:
                reference = _reference(row, "not_imported", external_id=ext_id)
        if reference is not None and unavailable == "skip":
            result.skipped += 1
            continue
        if reference is not None:
            result.references += 1
        result.items.append(Item(
            position=len(result.items), key=row.key,
            kind="reference" if reference is not None and row.kind == "memory" else row.kind,
            track=out, reference=reference, evidence=dict(row.evidence),
            substitution=row.substitution.out() if row.substitution is not None else None, played_at=row.played_at,
            playable=out is not None and reference is None,
        ))  # fmt: skip
    return result
