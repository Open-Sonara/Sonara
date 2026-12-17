"""What people put into the playlist by hand (decisions §9.4; builder BV): added tracks with their order, pins, notes,
suggestions.

Added tracks stand first, in a section of their own and in the order people gave them; pinned ones keep their place among
the generated ones. Both are in every generation until somebody takes them out (:func:`rows`), and every change acts on
the current playlist at once (:func:`apply`), without a generation. A track that leaves the current playlist keeps its
entry with ``removed_at``, so plays before that still count; it is hidden from the list.

Functions that change something expect the Blend's row to be locked and the caller's right to ``curate`` to be checked.
``suggestions.py`` has the suggestions.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendCurated, BlendEntry, BlendMember, BlendNote, BlendSnapshot, User
from sonara.services.blend import config, generate, recordings, signals, voting
from sonara.services.blend.recordings import EMPTY, Recording, Sieve

__all__ = [
    "LEFT_OUT",
    "CuratedRow",
    "Skipped",
    "add",
    "apply",
    "check",
    "note",
    "pin",
    "refuse",
    "remove",
    "reorder",
    "rows",
    "stored",
    "unpin",
    "update",
]

LEFT_OUT = "This track is left out of this Blend at the moment."
# In ``blend_entries.sources`` of a generated track that a veto or exclusion took out: its place among the generated ones
# (counting those like it), where it goes again when the veto is taken back.
_LEFT = "left"


@dataclass(frozen=True)
class CuratedRow:
    """One track the playlist must hold: ``kind`` ``added`` (in the curated section, by ``position``) or ``pinned`` (kept
    in the generated one). ``sources`` as in ``reasons`` (the member and ``hide_name``); ``reason`` ``curated``, ``pinned``
    or ``suggested``."""

    key: str
    kind: str
    reason: str
    position: int | None = None
    sources: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class Skipped:
    """A track that wasn't added, and why, in words."""

    key: str
    reason: str


# --- reading ------------------------------------------------------------------------------------------------------------


def stored(db: Session, blend: Blend) -> list[BlendCurated]:
    """Every row in order, also what a veto or a rule keeps out at the moment: added tracks first, then pins."""
    return list(
        db.scalars(
            select(BlendCurated)
            .where(BlendCurated.blend_id == blend.id)
            .order_by(BlendCurated.kind, BlendCurated.position, BlendCurated.created_at, BlendCurated.id)
        )
    )


def _reason(row: BlendCurated) -> tuple[str, dict[str, Any]]:
    reason = "pinned" if row.kind == "pinned" else "suggested" if row.suggested else "curated"
    sources: dict[str, Any] = {"members": [str(row.member_id)] if row.member_id else []}
    if row.hide_name:
        sources["hide_name"] = True
    return reason, sources


def rows(db: Session, blend: Blend) -> list[CuratedRow]:
    """What a generation has to keep, in order, without what is vetoed or excluded: added tracks first, then pins."""
    found = stored(db, blend)
    if not found:
        return []
    keys = [row.recording_key for row in found]
    sieve = Sieve.of(db, voting.blocked(db, blend, keys=keys), config.load(blend))
    traits = recordings.traits(db, keys)
    out = []
    for row in found:
        if not sieve.keeps(row.recording_key, traits[row.recording_key]):
            continue
        reason, sources = _reason(row)
        out.append(CuratedRow(row.recording_key, row.kind, reason, row.position, sources, row.title, row.artist,
                              row.album, row.duration_ms))  # fmt: skip
    return out


# --- the current playlist ---------------------------------------------------------------------------------------------


def apply(db: Session, blend: Blend) -> None:
    """Bring the current snapshot in line with the curated rows at once, without a generation (the Blend's row is
    locked); a Blend without a snapshot gets one. Sends ``playlist_changed``."""
    if _line_up(db, blend, utcnow()):
        signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)


def _line_up(db: Session, blend: Blend, now: datetime) -> bool:
    """Take out what may not be there now, put in and order what people added, mark the pins. Whether anything changed."""
    db.flush()
    chosen = stored(db, blend)
    if blend.current_snapshot_id is None and not any(row.kind == "added" for row in chosen):
        return False
    found: list[BlendEntry] = []
    if blend.current_snapshot_id is not None:
        found = list(
            db.scalars(
                select(BlendEntry)
                .where(BlendEntry.snapshot_id == blend.current_snapshot_id)
                .order_by(BlendEntry.removed_at.is_not(None), BlendEntry.position, BlendEntry.id)
                .with_for_update()
            )
        )
    by_key: dict[str, BlendEntry] = {}
    entry: BlendEntry | None
    for entry in found:
        by_key.setdefault(entry.recording_key, entry)  # the one that is in the playlist wins
    settings = config.load(blend)
    picked = {row.recording_key for row in chosen}
    now_out = Sieve.of(db, voting.blocked_now(db, blend, keys={*by_key, *picked}))
    for_added = Sieve.of(db, voting.blocked(db, blend, keys=picked), settings)
    traits = recordings.traits(db, {*by_key, *picked})

    def leaves(key: str) -> bool:
        return now_out.left_out(key, traits.get(key, EMPTY))

    changed = False
    for row in [r for r in chosen if r.kind == "pinned" and leaves(r.recording_key)]:
        db.delete(row)  # a pin doesn't survive a veto
        chosen.remove(row)
        changed = True
    added = [row for row in chosen if row.kind == "added"]
    pinned = {row.recording_key for row in chosen if row.kind == "pinned"}

    first: list[BlendEntry] = []
    for row in added:
        key = row.recording_key
        entry = by_key.get(key)
        there = entry is not None and entry.removed_at is None
        out = leaves(key) or for_added.against_settings(traits[key]) is not None
        if entry is not None and there and out:
            changed |= _take_out(entry, now)
        if out or (not there and for_added.left_out(key, traits[key])):
            continue  # somebody's own exclusion acts with the next playlist, so it doesn't come in now either
        if entry is None:
            entry = by_key[key] = _enter(db, _snapshot(db, blend, settings, now), row, now)
            changed = True
        changed |= _set(entry, section="curated", pinned=False, removed_at=None, **_why(row))
        first.append(entry)
    by_hand = {row.recording_key for row in added}
    generated = [e for key, e in by_key.items() if key not in by_hand]
    order = sorted((e for e in generated if e.removed_at is None), key=lambda e: e.position)
    for entry in sorted((e for e in generated if e.removed_at is not None and _LEFT in (e.sources or {})),
                        key=lambda e: e.sources[_LEFT]):  # fmt: skip
        order.insert(entry.sources[_LEFT], entry)
    rest: list[BlendEntry] = []
    places: list[BlendEntry] = []  # with the ones that are out at the moment
    for entry in order:
        key = entry.recording_key
        if entry.section == "curated":
            changed |= _take_out(entry, now)  # nobody's anymore
            continue
        places.append(entry)
        if leaves(key):
            changed |= entry.removed_at is None and _take_out(entry, now)
            continue
        if entry.removed_at is not None:  # the veto or the exclusion was taken back
            changed |= _set(entry, removed_at=None, sources=_without_place(entry))
        changed |= _set(entry, pinned=key in pinned)
        rest.append(entry)
    for place, entry in enumerate(places):
        if entry.removed_at is not None:
            _set(entry, sources={**_without_place(entry), _LEFT: place})
    for row in chosen:  # pinned while the last playlist was being made
        key = row.recording_key
        entry = by_key.get(key)
        if row.kind != "pinned" or entry in rest or not for_added.keeps(key, traits[key]):
            continue
        if entry is None:
            entry = by_key[key] = _enter(db, _snapshot(db, blend, settings, now), row, now)
        _set(entry, section="generated", pinned=True, removed_at=None, **_why(row))
        rest.append(entry)
        changed = True
    for position, entry in enumerate([*first, *rest]):
        changed |= _set(entry, position=position)
    db.flush()
    return changed


def _enter(db: Session, snapshot_id: uuid.UUID, row: BlendCurated, now: datetime) -> BlendEntry:
    entry = BlendEntry(snapshot_id=snapshot_id, position=0, first_added_at=now, **Recording.of(row).columns(),
                       **_why(row))  # fmt: skip
    db.add(entry)
    return entry


def _why(row: BlendCurated) -> dict[str, Any]:
    reason, sources = _reason(row)
    return {"reason": reason, "sources": sources}


def _set(entry: BlendEntry, **values: Any) -> bool:
    changed = False
    for name, value in values.items():
        if getattr(entry, name) != value:
            setattr(entry, name, value)
            changed = True
    return changed


def _without_place(entry: BlendEntry) -> dict[str, Any]:
    return {k: v for k, v in (entry.sources or {}).items() if k != _LEFT}


def _take_out(entry: BlendEntry, now: datetime) -> bool:
    entry.removed_at, entry.pinned, entry.sources = now, False, _without_place(entry)
    return True


def _snapshot(db: Session, blend: Blend, settings: config.BlendConfig, now: datetime) -> uuid.UUID:
    """The current snapshot's id; a Blend without a playlist gets an empty one for what people add."""
    if blend.current_snapshot_id is not None:
        return blend.current_snapshot_id
    last = db.scalar(select(func.max(BlendSnapshot.number)).where(BlendSnapshot.blend_id == blend.id))
    frozen = config.dump(settings)
    row = BlendSnapshot(blend_id=blend.id, number=int(last or 0) + 1, kind="generated", trigger="manual",
                        config={k: frozen[k] for k in ("mode", "weighting", "rules")}, current_from=now)  # fmt: skip
    db.add(row)
    db.flush()
    blend.current_snapshot_id = row.id
    db.flush()
    signals.send(db, blend, "snapshot_created", snapshot_id=row.id, kind=row.kind)
    return row.id


@signals.on("generated", order=50)
def _after_generation(db: Session, blend: Blend, data: signals.Generated) -> None:
    """A generation reads votes and added tracks when it starts. What changed while it ran holds for its playlist too,
    before anybody sees it (kept playlists are written after this). It's all dated with the playlist's own beginning: what
    was vetoed meanwhile was never in it (``appearances``)."""
    snapshot = db.get(BlendSnapshot, data.snapshot_id)
    began = snapshot.current_from if snapshot is not None else None
    _line_up(db, blend, began or utcnow())


# --- what may come in ---------------------------------------------------------------------------------------------------


def check(db: Session, blend: Blend, keys: Sequence[str]) -> dict[str, str]:
    """Why these recordings can't come in, in words, by key (missing: they can). What people or votes leave out gets one
    sentence for everything: nothing says whose or why."""
    sieve = Sieve.of(db, voting.blocked(db, blend, keys=keys), config.load(blend))
    traits = recordings.traits(db, keys)
    out = {}
    for key in keys:
        if sieve.left_out(key, traits[key]):
            out[key] = LEFT_OUT
        elif (why := sieve.against_settings(traits[key])) is not None:
            out[key] = why
    return out


def refuse(db: Session, blend: Blend, key: str) -> None:
    """Raise Conflict when this recording can't come in."""
    why = check(db, blend, [key]).get(key)
    if why is not None:
        raise Conflict(why, details={"reason": "left_out" if why == LEFT_OUT else "settings"})


def _one(db: Session, blend: Blend, key: str) -> BlendCurated | None:
    return db.scalar(
        select(BlendCurated).where(BlendCurated.blend_id == blend.id, BlendCurated.recording_key == key)
    )


def _renumber(added: Iterable[BlendCurated]) -> None:
    for position, row in enumerate(added):
        row.position = position


def _changed(db: Session, blend: Blend) -> None:
    blend.curation_version += 1
    db.flush()
    apply(db, blend)


def add(
    db: Session,
    blend: Blend,
    member: BlendMember | None,
    found: Sequence[Recording],
    *,
    position: int | None = None,
    note: str | None = None,
    hide_name: bool = False,
    suggested: bool = False,
    replaces: str | None = None,
) -> tuple[list[BlendCurated], list[Skipped]]:
    """Put recordings into the curated section (at ``position``, else at the end), in the name of ``member``. A pinned one
    becomes an added one. ``replaces``: the recording this one is another version of; it makes room. Returns the new rows
    and what was left out, with the reason."""
    current = [row for row in stored(db, blend) if row.kind == "added"]
    there = {row.recording_key for row in current}
    limit = config.settings(db).max_tracks
    refused = check(db, blend, [r.recording_key for r in found])
    new: list[BlendCurated] = []
    skipped: list[Skipped] = []
    for what in found:
        key = what.recording_key
        if key in there:
            skipped.append(Skipped(key, "It was added already."))
        elif key in refused:
            skipped.append(Skipped(key, refused[key]))
        elif len(current) + len(new) >= limit:
            skipped.append(Skipped(key, f"People can add at most {limit} tracks."))
        else:
            row = _one(db, blend, key) or BlendCurated(blend_id=blend.id, **what.columns())
            row.kind, row.member_id, row.note = "added", member.id if member is not None else None, note
            row.hide_name, row.suggested = hide_name, suggested
            db.add(row)
            new.append(row)
            there.add(key)
    if not new:
        return [], skipped
    at = len(current) if position is None else max(0, min(position, len(current)))
    if replaces is not None:
        old = next((row for row in current if row.recording_key == replaces), None)
        if old is not None:
            at = current.index(old)
            current.remove(old)
        _drop(db, blend, replaces)
    _renumber([*current[:at], *new, *current[at:]])
    _changed(db, blend)
    if member is not None and not suggested:
        from sonara.services.blend import suggestions

        suggestions.accepted_by_hand(db, blend, [row.recording_key for row in new], member)
    return new, skipped


def _drop(db: Session, blend: Blend, key: str) -> bool:
    """Take a track out of the curated rows and the current playlist. Whether it was in either."""
    row = _one(db, blend, key)
    if row is not None:
        db.delete(row)
    there = [e for e in generate.current(db, blend) if e.recording_key == key]
    for entry in there:
        _take_out(entry, utcnow())
    db.flush()
    return row is not None or bool(there)


def remove(db: Session, blend: Blend, key: str) -> None:
    """Take a track out of the playlist: an added one for good; a generated or pinned one out of the current playlist (a
    later one may have it again: leaving it out for good is an exclusion)."""
    if not _drop(db, blend, key):
        raise NotFound("This track isn't in the playlist.")
    _renumber(row for row in stored(db, blend) if row.kind == "added")
    blend.curation_version += 1
    db.flush()
    _line_up(db, blend, utcnow())
    if blend.current_snapshot_id is not None:  # taking it out is the change, whatever else moved
        signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)


def reorder(db: Session, blend: Blend, user: User, order: Sequence[str], *, expected_version: int) -> None:
    """Put the added tracks into this order. ``order`` names every one the person can see; what they can't see keeps its
    place. Conflict when the section changed since they loaded it."""
    if expected_version != blend.curation_version:
        raise _stale(blend)
    added = [row for row in stored(db, blend) if row.kind == "added"]
    seen = recordings.visible_keys(db, user, blend, [Recording.of(row) for row in added])
    by_key = {row.recording_key: row for row in added if row.recording_key in seen}
    if len(set(order)) != len(order):
        raise ValidationFailed({"order": ["a track is in it twice"]})
    if set(order) != set(by_key):
        raise _stale(blend)
    moved = iter(order)
    _renumber([by_key[next(moved)] if row.recording_key in seen else row for row in added])
    _changed(db, blend)


def _stale(blend: Blend) -> Conflict:
    return Conflict(
        "Somebody changed these tracks in the meantime.",
        details={"current_version": blend.curation_version},
    )


def update(
    db: Session, blend: Blend, member: BlendMember, key: str, *, fields: dict[str, Any]
) -> BlendCurated:
    """Change the ``note`` of an added track, or whether the name of who added it is shown (``hide_name``: only
    themselves)."""
    row = _one(db, blend, key)
    if row is None:
        raise NotFound("Nobody added this track.")
    if "hide_name" in fields and fields["hide_name"] != row.hide_name:
        if row.member_id != member.id:
            raise ValidationFailed({"hide_name": ["only who added it can change this"]})
        row.hide_name = bool(fields["hide_name"])
    if "note" in fields:
        row.note = fields["note"]
    db.flush()
    apply(db, blend)
    return row


def pin(db: Session, blend: Blend, member: BlendMember, key: str, *, hide_name: bool = False) -> BlendCurated:
    """Keep a generated track in every following playlist. Pinning a pinned one again changes nothing."""
    entry = next((e for e in generate.current(db, blend) if e.recording_key == key), None)
    if entry is None:
        raise NotFound("This track isn't in the playlist.")
    row = _one(db, blend, key)
    if row is not None:
        if row.kind == "added":
            raise Conflict("Somebody added this track, so it stays anyway.")
        return row
    row = BlendCurated(blend_id=blend.id, kind="pinned", member_id=member.id, hide_name=hide_name,
                       **Recording.of(entry).columns())  # fmt: skip
    db.add(row)
    db.flush()
    apply(db, blend)
    return row


def unpin(db: Session, blend: Blend, key: str) -> None:
    """Let a pinned track go: it stays until the next playlist. Unpinning what isn't pinned is fine."""
    row = _one(db, blend, key)
    if row is None or row.kind != "pinned":
        return
    db.delete(row)
    db.flush()
    apply(db, blend)


# --- notes ----------------------------------------------------------------------------------------------------------------


def note(db: Session, blend: Blend, member: BlendMember, key: str, text: str | None) -> BlendNote | None:
    """Write (or with None delete) the person's note beside a track."""
    row = db.scalar(
        select(BlendNote).where(
            BlendNote.blend_id == blend.id, BlendNote.member_id == member.id, BlendNote.recording_key == key
        )
    )
    if text is None:
        if row is not None:
            db.delete(row)
            db.flush()
        return None
    if row is None:
        row = BlendNote(blend_id=blend.id, member_id=member.id, recording_key=key, text=text)
        db.add(row)
    row.text = text
    db.flush()
    return row
