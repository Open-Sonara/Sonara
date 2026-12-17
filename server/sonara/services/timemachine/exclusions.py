"""What a person keeps out of Time Machine (``timemachine_exclusions``, decisions §4, §10): tracks, artists, albums,
recordings (by recording key) and date ranges, applied at read time by every experience (``history.scope`` carries
them, so nothing is rebuilt when they change).

Owner: **BP** (personal). The foundation implements the read side (:func:`list_for`), which ``history.scope`` needs;
BP the writing side (:func:`create`, :func:`delete`, :func:`items`) behind ``/timemachine/exclusions``. Missing
recordings' "ignore" is :func:`create` with ``{"kind": "recording", "key": …, "reason": "missing_ignored"}``.
Each exclusion keeps a ``label`` (what it was called when excluded), so the list reads after its target is gone.
Changing exclusions drops the person's cached comparisons (``timemachine_comparisons``: their cache key doesn't
include exclusions) and sends ``timemachine.coverage.updated`` so open pages refetch.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    ExternalRecording,
    TimeMachineComparison,
    TimeMachineExclusion,
    TimeMachineMonth,
    TimeMachineState,
    Track,
    User,
)
from sonara.services import restrictions
from sonara.services.timemachine import keys, registry

MAX_EXCLUSIONS = 1000

__all__ = ["MAX_EXCLUSIONS", "ExclusionSet", "create", "delete", "items", "list_for"]


@dataclass(frozen=True)
class ExclusionSet:
    """A person's exclusions, ready for readers. ``track_ids`` holds every excluded library track: excluded tracks,
    the tracks of excluded albums and the tracks credited to excluded artists (``statistics.credited_artists``), plus
    the tracks of excluded ``t:`` recording keys. ``recording_keys`` holds the excluded ``x:`` and ``s:`` keys (and the
    ``t:`` keys of ``track_ids``). ``ranges`` are inclusive local-day ranges."""

    track_ids: frozenset[uuid.UUID] = frozenset()
    external_ids: frozenset[uuid.UUID] = frozenset()
    snapshot_keys: frozenset[str] = frozenset()
    ranges: tuple[tuple[date, date], ...] = ()
    artist_ids: frozenset[uuid.UUID] = frozenset()
    album_ids: frozenset[uuid.UUID] = frozenset()
    count: int = 0
    _keys: frozenset[str] = field(default=frozenset(), repr=False)

    @property
    def empty(self) -> bool:
        return self.count == 0

    @property
    def recordings(self) -> bool:
        """Whether any recording-level exclusion (track, artist, album, recording) exists."""
        return bool(self.track_ids or self.external_ids or self.snapshot_keys)

    @property
    def recording_keys(self) -> frozenset[str]:
        return self._keys

    def excludes_key(self, key: str) -> bool:
        return key in self._keys

    def excludes_day(self, day: date) -> bool:
        return any(a <= day <= b for a, b in self.ranges)

    def covers(self, first: date, last: date) -> bool:
        """Whether the ranges exclude every day of ``first``…``last``."""
        cursor = first
        for a, b in sorted(self.ranges):
            if a > cursor:
                break
            if b >= cursor:
                cursor = date.fromordinal(b.toordinal() + 1)
            if cursor > last:
                return True
        return cursor > last

    def overlaps(self, first: date, last: date) -> bool:
        return any(a <= last and b >= first for a, b in self.ranges)


def list_for(db: Session, user: User | uuid.UUID) -> ExclusionSet:
    """The person's exclusions with artists and albums expanded to their tracks (read-only). ``missing_ignored``
    rows only keep a recording out of Missing recordings (BR), so they aren't here: its plays still count."""
    user_id = user.id if isinstance(user, User) else user
    rows = list(
        db.scalars(
            select(TimeMachineExclusion).where(
                TimeMachineExclusion.user_id == user_id, TimeMachineExclusion.reason != "missing_ignored"
            )
        )
    )
    if not rows:
        return ExclusionSet()
    tracks: set[uuid.UUID] = set()
    external: set[uuid.UUID] = set()
    snapshots: set[str] = set()
    artists: set[uuid.UUID] = set()
    albums: set[uuid.UUID] = set()
    ranges: list[tuple[date, date]] = []
    for row in rows:
        if row.kind == "range" and row.range_start is not None and row.range_end is not None:
            ranges.append((row.range_start, row.range_end))
        elif row.kind == "track" and row.ref_id is not None:
            tracks.add(row.ref_id)
        elif row.kind == "artist" and row.ref_id is not None:
            artists.add(row.ref_id)
        elif row.kind == "album" and row.ref_id is not None:
            albums.add(row.ref_id)
        elif row.kind == "recording" and row.ref_key:
            try:
                kind, _ = keys.parse(row.ref_key)
            except ValueError:
                continue
            if kind == "t":
                tracks.add(uuid.UUID(row.ref_key[2:]))
            elif kind == "x":
                external.add(uuid.UUID(row.ref_key[2:]))
            else:
                snapshots.add(row.ref_key)
    table = Track.__table__  # Core: restrictions never narrow what a person excludes
    if albums:
        tracks.update(db.scalars(select(table.c.id).where(table.c.album_id.in_(albums))))
    if artists:
        from sonara.services import statistics

        credited = statistics.credited_artists()
        tracks.update(
            db.scalars(select(credited.c.track_id).where(credited.c.artist_id.in_(artists)).distinct())
        )
    all_keys = {f"t:{t}" for t in tracks} | {f"x:{x}" for x in external} | snapshots
    return ExclusionSet(track_ids=frozenset(tracks), external_ids=frozenset(external),
                        snapshot_keys=frozenset(snapshots), ranges=tuple(sorted(ranges)),
                        artist_ids=frozenset(artists), album_ids=frozenset(albums), count=len(rows),
                        _keys=frozenset(all_keys))  # fmt: skip


# --- writing (BP): GET/POST/DELETE /timemachine/exclusions ----------------------------------------------------------


def _label(title: str | None, artist: str | None) -> str | None:
    if not title:
        return None
    return (f"{title} — {artist}" if artist else title)[:500]


def _visible(db: Session, user: User, model: Any, target: uuid.UUID) -> Any:
    if model is Track:
        rules = restrictions.of(user)
        stmt = select(Track).where(Track.id == target, Track.deleted_at.is_(None))
        if rules.active:
            stmt = stmt.where(restrictions.track_clause(rules, Track))
        return db.scalar(stmt)
    with restrictions.scoped(db, user):
        return db.scalar(select(model).where(model.id == target))


def _rollup_label(db: Session, user: User, key: str) -> str | None:
    row = db.execute(select(TimeMachineMonth.title, TimeMachineMonth.artist)
                     .where(TimeMachineMonth.user_id == user.id, TimeMachineMonth.recording_key == key)
                     .limit(1)).first()  # fmt: skip
    return _label(row[0], row[1]) if row is not None else None


def _target(db: Session, user: User, values: dict[str, Any], known: str | None = None) -> dict[str, Any]:
    from sonara.services.timemachine import approx

    kind = values.get("kind")
    if kind not in registry.EXCLUSION_KINDS:
        raise ValidationFailed({"kind": [f"one of {', '.join(registry.EXCLUSION_KINDS)}"]})
    if kind == "range":
        try:
            first = approx.parse(str(values.get("start") or ""))
            last = approx.parse(str(values.get("end") or values.get("start") or ""))
        except ValueError as exc:
            raise ValidationFailed({"start": [str(exc)]}) from None
        if last.last < first.first:
            raise ValidationFailed({"end": ["the end is before the start"]})
        return {"kind": kind, "range_start": first.first, "range_end": last.last,
                "label": approx.label(first.first, last.last, first.precision, end_precision=last.precision)}  # fmt: skip
    if kind == "recording":
        key = str(values.get("key") or "")
        try:
            key_kind, _ = keys.parse(key)
        except ValueError:
            raise ValidationFailed({"key": ["a recording key (t:, x: or s:)"]}) from None
        label = _rollup_label(db, user, key) or known
        if key_kind == "t":
            track_id = keys.track_id(key)
            track = _visible(db, user, Track, track_id) if track_id is not None else None
            if track is not None:
                label = _label(track.title, ", ".join(a.name for a in track.display_artists))
            elif label is None:
                raise ValidationFailed({"key": ["recording not found"]})
        elif key_kind == "x":
            ext = db.get(ExternalRecording, keys.external_id(key))
            if ext is None and label is None:
                raise ValidationFailed({"key": ["recording not found"]})
            if ext is not None:
                label = _label(ext.title, ", ".join(ext.artists or []))
        elif label is None:
            title, artist = values.get("title"), values.get("artist")
            if not title or keys.snapshot_key(str(title), str(artist or "")) != key:
                raise ValidationFailed({"key": ["give the recording's title and artist as they were played"]})
            label = _label(str(title), str(artist) if artist else None)
        return {"kind": kind, "ref_key": key, "label": label}
    try:
        target = uuid.UUID(str(values.get("id")))
    except ValueError:
        raise ValidationFailed({"id": ["the id of a track, artist or album"]}) from None
    model = {"track": Track, "artist": Artist, "album": Album}[kind]
    row = _visible(db, user, model, target)
    if row is None:
        raise ValidationFailed({"id": [f"{kind} not found"]})
    if kind == "track":
        label = _label(row.title, ", ".join(a.name for a in row.display_artists))
    elif kind == "album":
        label = _label(row.title, row.album_artist.name)
    else:
        label = _label(row.name, None)
    return {"kind": kind, "ref_id": target, "label": label}


def _changed(db: Session, user: User) -> None:
    from sonara.services.timemachine import events

    db.execute(sql_delete(TimeMachineComparison).where(TimeMachineComparison.user_id == user.id))
    from sonara.services.blend import taste

    taste.mark_stale(db, user.id)  # Phase 42: Blends leave out what Time Machine leaves out
    state = db.get(TimeMachineState, user.id)
    if state is not None:
        events.coverage_updated(db, user.id, data_version=state.data_version, status=state.status)


def create(
    db: Session,
    user: User,
    values: dict[str, Any],
    *,
    known: tuple[str | None, str | None] | None = None,
) -> tuple[TimeMachineExclusion, bool]:
    """Exclude a track, artist, album, recording (by key) or date range from Time Machine: ``(row, created)``. The
    same exclusion again returns the existing row (its ``reason`` updated). ValidationFailed for targets the person
    can't see, unknown recordings or more than :data:`MAX_EXCLUSIONS`. ``known`` is the title and artist a row Time
    Machine computed (a forgotten favorite, a missing recording) knows a recording by: its label when the rollups no
    longer name the recording. A new exclusion, or a changed reason, clears the stored comparisons and sends
    ``timemachine.coverage.updated``."""
    reason = values.get("reason") or "excluded"
    if reason not in registry.EXCLUSION_REASONS:
        raise ValidationFailed({"reason": [f"one of {', '.join(registry.EXCLUSION_REASONS)}"]})
    found = _target(db, user, values, _label(*known) if known else None)
    stmt = select(TimeMachineExclusion).where(TimeMachineExclusion.user_id == user.id,
                                              TimeMachineExclusion.kind == found["kind"])  # fmt: skip
    for column in ("ref_id", "ref_key", "range_start", "range_end"):
        value = found.get(column)
        attr = getattr(TimeMachineExclusion, column)
        stmt = stmt.where(attr.is_(None) if value is None else attr == value)
    existing = db.scalar(stmt.limit(1))
    if existing is not None:
        if (
            existing.reason != reason
        ):  # what Time Machine leaves out changes ("missing_ignored" plays still count)
            existing.reason = reason
            db.flush()
            _changed(db, user)
        return existing, False
    count = db.scalar(select(func.count()).select_from(TimeMachineExclusion)
                      .where(TimeMachineExclusion.user_id == user.id)) or 0  # fmt: skip
    if count >= MAX_EXCLUSIONS:
        raise ValidationFailed({"kind": [f"at most {MAX_EXCLUSIONS} exclusions"]})
    row = TimeMachineExclusion(id=uuid.uuid4(), user_id=user.id, reason=reason, **found)
    db.add(row)
    db.flush()
    _changed(db, user)
    return row, True


def delete(db: Session, user: User, exclusion_id: uuid.UUID) -> None:
    """Bring something back into Time Machine (NotFound for another person's exclusion)."""
    row = db.get(TimeMachineExclusion, exclusion_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Exclusion not found.")
    db.delete(row)
    db.flush()
    _changed(db, user)


def items(
    db: Session, user: User, *, kind: str | None = None, reason: str | None = None
) -> list[dict[str, Any]]:
    """The person's exclusions, newest first, as they read now: ``status`` ``available``, ``gone`` (the target was
    deleted: ``label`` is what it was called) or ``hidden`` (their restrictions hide it now: no label)."""
    stmt = select(TimeMachineExclusion).where(TimeMachineExclusion.user_id == user.id)
    if kind is not None:
        stmt = stmt.where(TimeMachineExclusion.kind == kind)
    if reason is not None:
        stmt = stmt.where(TimeMachineExclusion.reason == reason)
    rows = list(db.scalars(stmt.order_by(TimeMachineExclusion.created_at.desc(), TimeMachineExclusion.id)))
    status: dict[uuid.UUID, str] = {}
    by_model: dict[str, list[uuid.UUID]] = {"track": [], "artist": [], "album": []}
    for row in rows:
        if row.kind in by_model and row.ref_id is not None:
            by_model[row.kind].append(row.ref_id)
        elif row.kind == "recording" and row.ref_key and row.ref_key.startswith("t:"):
            track_id = keys.track_id(row.ref_key)
            if track_id is not None:
                by_model["track"].append(track_id)
    for kind_name, model in (("track", Track), ("artist", Artist), ("album", Album)):
        ids = by_model[kind_name]
        if not ids:
            continue
        table = model.__table__
        existing = set(db.scalars(select(table.c.id).where(in_values(table.c.id, ids))))
        if kind_name == "track":
            rules = restrictions.of(user)
            stmt2 = select(Track.id).where(in_values(Track.id, list(existing)), Track.deleted_at.is_(None)) \
                if existing else None  # fmt: skip
            if stmt2 is not None and rules.active:
                stmt2 = stmt2.where(restrictions.track_clause(rules, Track))
            visible = set(db.scalars(stmt2)) if stmt2 is not None else set()
        else:
            with restrictions.scoped(db, user):
                visible = set(db.scalars(select(model.id).where(in_values(model.id, list(existing))))) \
                    if existing else set()  # fmt: skip
        for target in ids:
            status[target] = (
                "available" if target in visible else ("hidden" if target in existing else "gone")
            )
    answer = []
    for row in rows:
        shown: uuid.UUID | None = row.ref_id
        if shown is None and row.ref_key and row.ref_key.startswith("t:"):
            shown = keys.track_id(row.ref_key)
        state = status.get(shown, "available") if shown is not None else "available"
        answer.append({"id": str(row.id), "kind": row.kind, "reason": row.reason,
                       "target_id": str(row.ref_id) if row.ref_id and state != "hidden" else None,
                       "key": row.ref_key if state != "hidden" else None,
                       "start": row.range_start, "end": row.range_end,
                       "label": row.label if state != "hidden" else None, "status": state,
                       "created_at": row.created_at})  # fmt: skip
    return answer
