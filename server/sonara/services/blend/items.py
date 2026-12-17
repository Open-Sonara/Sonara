"""Stored recordings as one person may see them (decisions §5.2). Every list of tracks of a Blend goes through
:func:`resolve`: playlists and snapshots, discoveries, suggestions, curated tracks, feedback, influence, recaps.

Titles and artists saved with a Blend aren't covered by library restrictions, so they are never sent as they are. For each
row, in the viewer's own restrictions (over Time Machine's ``items.resolve``):

* a library track they may see comes with the usual track data; one they may not is left out and counted (``hidden``);
* an ``x:`` recording that is in the library by now shows as that track;
* everything else is a **reference** (shown, not playable) with its reason. For someone whose library is restricted, a
  track that is gone, or an outside recording marked explicit, counts as hidden: nobody can tell anymore whether they were
  allowed to see it.

Each item says how it can be played (:data:`registry.AVAILABILITY_LABELS`) and why it's there (``reasons``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso
from sonara.models import AudioFile, Blend, ExternalRecording, LibraryRoot, Track, User
from sonara.services import restrictions
from sonara.services.blend import reasons, registry
from sonara.services.blend.naming import People
from sonara.services.blend.naming import people as load_people
from sonara.services.timemachine import items as tm_items
from sonara.services.timemachine import keys

__all__ = ["BATCH", "BlendItem", "EntryRow", "Resolved", "resolve", "resolve_one"]

BATCH = 200  # tracks resolved at once


@dataclass(frozen=True)
class EntryRow:
    """One recording of a list. :meth:`of` makes it from any Blend row with recording columns. ``sources`` as in
    ``reasons``; ``data`` comes back on the item unchanged (a position, votes, whatever the caller needs beside it)."""

    key: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None
    reason: str | None = None  # None: the item gets no reason
    sources: Mapping[str, Any] = field(default_factory=dict)
    id: uuid.UUID | None = None
    section: str | None = None
    pinned: bool = False
    added_at: datetime | None = None
    data: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, row: Any, **data: Any) -> EntryRow:
        """From a ``BlendEntry``, ``BlendCurated``, ``BlendSuggestion``, ``BlendDiscovery``, ``BlendFeedback`` or
        ``BlendInfluence`` (anything with the recording columns). Curated and suggested tracks get the reason that names
        who added them."""
        code = getattr(row, "reason", None)
        sources = getattr(row, "sources", None)
        if code is None and hasattr(row, "hide_name"):
            kind = getattr(row, "kind", "")
            code = {"pinned": "pinned", "added": "curated"}.get(kind, "suggested")
            sources = {"members": [str(row.member_id)] if row.member_id else [], "hide_name": row.hide_name}
        return cls(
            key=row.recording_key, title=row.title, artist=row.artist, album=row.album, duration_ms=row.duration_ms,
            reason=code, sources=sources or {}, id=getattr(row, "id", None), section=getattr(row, "section", None),
            pinned=bool(getattr(row, "pinned", False)),
            added_at=getattr(row, "first_added_at", None) or getattr(row, "created_at", None), data=data,
        )  # fmt: skip


@dataclass
class BlendItem:
    """``track``: a ``TrackOut`` (None when it's only a reference to something not in the library). ``reference``:
    ``{title, artist, album, external_recording_id, reason, reason_label}`` when it can't be played. ``availability``:
    ``local``, ``remote``, ``external`` or ``unavailable``. ``index``: where it was in the rows given."""

    index: int
    key: str
    track: Any | None
    reference: dict[str, Any] | None
    availability: str
    playable: bool
    reason: reasons.Reason | None
    row: EntryRow

    @property
    def data(self) -> Mapping[str, Any]:
        return self.row.data

    def out(self) -> dict[str, Any]:
        row = self.row
        return {
            "id": str(row.id) if row.id else None,
            "key": self.key,
            "track": self.track.model_dump(mode="json") if self.track is not None else None,
            "reference": self.reference,
            "availability": {"code": self.availability, "label": registry.AVAILABILITY_LABELS[self.availability]},
            "playable": self.playable,
            "reason": self.reason.out() if self.reason is not None else None,
            "section": row.section,
            "pinned": row.pinned,
            "added_at": utc_iso(row.added_at),
        }  # fmt: skip


@dataclass
class Resolved:
    """``items`` in order; ``hidden``: rows the viewer may not see; ``skipped``: rows that can't be played, when asked to
    leave them out."""

    items: list[BlendItem] = field(default_factory=list)
    hidden: int = 0
    skipped: int = 0

    @property
    def warnings(self) -> list[dict[str, str]]:
        return [registry.warning("restricted_hidden")] if self.hidden else []


def resolve(
    db: Session,
    viewer: User,
    blend: Blend,
    rows: Sequence[EntryRow],
    *,
    unavailable: Literal["reference", "skip"] = "reference",
    people: People | None = None,
) -> Resolved:
    """What ``viewer`` sees of ``rows`` (see the module). ``people``: from ``naming.people``, to load it once for several
    lists, for a guest (``viewer`` is then the owner, whose restrictions apply) or without names (API keys)."""
    out = Resolved()
    if not rows:
        return out
    people = people if people is not None else load_people(db, blend, viewer)
    for start in range(0, len(rows), BATCH):
        _batch(db, viewer, list(enumerate(rows))[start : start + BATCH], unavailable, out)
    told = [item for item in out.items if item.row.reason is not None]
    for item, reason in zip(
        told,
        reasons.explain(db, viewer, people, [(str(i.row.reason), i.row.sources) for i in told]),
        strict=True,
    ):
        item.reason = reason
    return out


def resolve_one(
    db: Session, viewer: User, blend: Blend, row: EntryRow, *, people: People | None = None
) -> BlendItem | None:
    """:func:`resolve` for one recording (None: the viewer may not see it)."""
    found = resolve(db, viewer, blend, [row], people=people).items
    return found[0] if found else None


def _batch(
    db: Session,
    viewer: User,
    rows: list[tuple[int, EntryRow]],
    unavailable: Literal["reference", "skip"],
    out: Resolved,
) -> None:
    rules = restrictions.of(viewer)
    external = _external(db, (row.key for _, row in rows))
    asked: list[tm_items.Row] = []
    for index, row in rows:
        ext = external.get(row.key)
        if ext is not None and rules.hide_explicit and ext.explicit:
            out.hidden += 1
            continue
        now_here = None
        if ext is not None and ext.local_track_id is not None:
            now_here = tm_items.Substitution("exact", ext.local_track_id, "In your library now")
        asked.append(
            tm_items.Row(key=row.key, evidence={"index": index}, title=row.title, artist=row.artist, album=row.album,
                         substitution=now_here)
        )  # fmt: skip
    found = tm_items.resolve(db, viewer, asked)
    out.hidden += found.hidden
    remote = _remote(db, [i.track.id for i in found.items if i.track is not None and i.playable])
    given = dict(rows)
    for item in found.items:
        index = int(item.evidence["index"])
        if item.track is None and rules.active and not item.key.startswith("x:"):
            out.hidden += 1  # gone for good: nobody can tell anymore whether they were allowed to see it
            continue
        if not item.playable and unavailable == "skip":
            out.skipped += 1
            continue
        if item.playable:
            availability = "remote" if item.track is not None and item.track.id in remote else "local"
        else:
            availability = "external" if item.track is None and _outside(item) else "unavailable"
        out.items.append(
            BlendItem(index, item.key, item.track, item.reference, availability, item.playable, None, given[index])
        )  # fmt: skip


def _outside(item: tm_items.Item) -> bool:
    return item.reference is not None and item.reference["reason"] == "not_imported"


def _external(db: Session, wanted: Iterable[str]) -> dict[str, ExternalRecording]:
    ids = {x: key for key in wanted if (x := keys.external_id(key)) is not None}
    if not ids:
        return {}
    return {
        ids[e.id]: e
        for e in db.scalars(select(ExternalRecording).where(in_values(ExternalRecording.id, list(ids))))
    }


def _remote(db: Session, track_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Those of these tracks whose file is on remote storage."""
    from sonara.services.storage import media

    if not track_ids or not media.remote_enabled(db):
        return set()
    table = Track.__table__
    return set(
        db.scalars(
            select(table.c.id)
            .join(AudioFile, AudioFile.id == table.c.primary_audio_file_id)
            .join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
            .where(in_values(table.c.id, track_ids), LibraryRoot.path.startswith(media.REMOTE_ROOT_PREFIX))
        )
    )
