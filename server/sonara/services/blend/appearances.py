"""What a Blend showed and when (``blend_appearances`` and the snapshots that still exist).

A play counts for a Blend only while its recording was in the playlist: the playback context belongs to the whole queue, so
a track someone adds with "Play next" also says it came from the Blend (audit BT26). Old snapshots are pruned, so when a
playlist ends, its tracks are written down here (:func:`absorb`): one row per recording and stretch of time, stretches
that follow each other joined. :func:`shown` reads both.

A queue that was started before a refresh goes on with the tracks it loaded. That's why a recording still counts for
:data:`GRACE` after it left the playlist.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import Blend, BlendAppearance, BlendEntry, BlendSnapshot, ExternalRecording
from sonara.services.blend import signals, tick
from sonara.services.timemachine import keys

__all__ = ["GRACE", "Shown", "Span", "absorb", "merged", "shown"]

GRACE = timedelta(hours=12)

Span = tuple[datetime, datetime | None]  # from, to (None: still in the playlist)


@dataclass(frozen=True)
class Shown:
    """One recording the Blend had in its playlist. ``track_id``: the library track that plays it (for an outside
    recording: the one it became). ``member_ids``: everyone whose taste or hand it came from at some point."""

    key: str
    title: str | None
    artist: str | None
    album: str | None
    duration_ms: int | None
    track_id: uuid.UUID | None
    external_recording_id: uuid.UUID | None
    spans: tuple[Span, ...]
    member_ids: frozenset[uuid.UUID]

    @property
    def first_at(self) -> datetime:
        return self.spans[0][0]

    def counting(self) -> list[Span]:
        """The spans in which a play counts (:data:`GRACE` after each)."""
        return merged((a, b + GRACE if b is not None else None) for a, b in self.spans)

    def at(self, moment: datetime) -> bool:
        """Whether a play at ``moment`` counts."""
        return any(a <= moment and (b is None or moment < b) for a, b in self.counting())

    def before(self, moment: datetime) -> datetime | None:
        """Since when it had last been in the playlist at ``moment`` (None: it hadn't been yet)."""
        return max((a for a, _ in self.spans if a <= moment), default=None)


def merged(spans: Iterable[Span]) -> list[Span]:
    """Spans in order, those that touch or overlap joined."""
    out: list[Span] = []
    for start, end in sorted(spans, key=lambda s: s[0]):
        if out and (out[-1][1] is None or start <= out[-1][1]):
            last = out[-1]
            out[-1] = (last[0], None if last[1] is None or end is None else max(last[1], end))
        else:
            out.append((start, end))
    return out


def _members(sources: dict[str, Any] | None) -> set[uuid.UUID]:
    """Who a track came from (nobody when it was added without a name: that isn't told anywhere)."""
    found: set[uuid.UUID] = set()
    if (sources or {}).get("hide_name"):
        return found
    for raw in (sources or {}).get("members") or []:
        try:
            found.add(uuid.UUID(str(raw)))
        except ValueError:
            continue
    return found


def _span(snapshot: BlendSnapshot, entry: BlendEntry) -> Span | None:
    """When this entry was in the playlist (None: never)."""
    assert snapshot.current_from is not None
    start = max(snapshot.current_from, entry.first_added_at)
    ends = [e for e in (snapshot.current_to, entry.removed_at) if e is not None]
    end = min(ends) if ends else None
    return None if end is not None and end <= start else (start, end)


def _through(db: Session, blend: Blend) -> datetime | None:
    """Up to when what was shown is written down."""
    return db.scalar(select(func.max(BlendAppearance.shown_to)).where(BlendAppearance.blend_id == blend.id))


def _snapshots(db: Session, blend: Blend, since: datetime | None, *, ended: bool) -> list[BlendSnapshot]:
    """The playlists that were the Blend's and aren't written down yet, the earliest first."""
    query = select(BlendSnapshot).where(
        BlendSnapshot.blend_id == blend.id, BlendSnapshot.current_from.is_not(None)
    )
    if ended:
        query = query.where(BlendSnapshot.current_to.is_not(None))
    if since is not None:
        query = query.where(or_(BlendSnapshot.current_to.is_(None), BlendSnapshot.current_to > since))
    return list(db.scalars(query.order_by(BlendSnapshot.current_from, BlendSnapshot.number)))


def _entries(db: Session, snapshots: list[BlendSnapshot]) -> dict[uuid.UUID, list[BlendEntry]]:
    out: dict[uuid.UUID, list[BlendEntry]] = defaultdict(list)
    if snapshots:
        for entry in db.scalars(
            select(BlendEntry).where(BlendEntry.snapshot_id.in_([s.id for s in snapshots]))
        ):
            out[entry.snapshot_id].append(entry)
    return out


def absorb(db: Session, blend: Blend) -> int:
    """Write down the playlists that ended since the last time (the caller holds the Blend's row). Returns how many."""
    ended = _snapshots(db, blend, _through(db, blend), ended=True)
    entries = _entries(db, ended)
    for snapshot in ended:
        _absorb(db, blend, snapshot, entries[snapshot.id])
    return len(ended)


def _absorb(db: Session, blend: Blend, snapshot: BlendSnapshot, entries: list[BlendEntry]) -> None:
    known: dict[str, list[BlendAppearance]] = defaultdict(list)
    wanted = [e.recording_key for e in entries]
    for row in db.scalars(
        select(BlendAppearance).where(
            BlendAppearance.blend_id == blend.id,
            in_values(BlendAppearance.recording_key, wanted),
            BlendAppearance.shown_to >= snapshot.current_from,
        )
    ):
        known[row.recording_key].append(row)
    for entry in entries:
        span = _span(snapshot, entry)
        if span is None:
            continue
        start, end = span
        assert end is not None
        before = next((r for r in known[entry.recording_key] if r.shown_from <= start <= r.shown_to), None)
        members = _members(entry.sources)
        if before is not None:
            before.shown_to = max(before.shown_to, end)
            before.member_ids = sorted({*before.member_ids, *members}, key=str)
            continue
        row = BlendAppearance(
            blend_id=blend.id, recording_key=entry.recording_key, track_id=entry.track_id,
            external_recording_id=entry.external_recording_id, title=entry.title, artist=entry.artist,
            album=entry.album, duration_ms=entry.duration_ms, member_ids=sorted(members, key=str),
            shown_from=start, shown_to=end,
        )  # fmt: skip
        db.add(row)
        known[entry.recording_key].append(row)
    db.flush()


def shown(
    db: Session, blend: Blend, start: datetime | None = None, end: datetime | None = None
) -> dict[str, Shown]:
    """Every recording that was in the playlist between ``start`` (or within :data:`GRACE` before it) and ``end``, by
    recording key. The spans are whole, also where they begin earlier."""
    rows: dict[str, list[tuple[Any, Span, set[uuid.UUID]]]] = defaultdict(list)
    after = start - GRACE if start is not None else None
    query = select(BlendAppearance).where(BlendAppearance.blend_id == blend.id)
    if after is not None:
        query = query.where(BlendAppearance.shown_to > after)
    if end is not None:
        query = query.where(BlendAppearance.shown_from < end)
    for row in db.scalars(query):
        rows[row.recording_key].append((row, (row.shown_from, row.shown_to), set(row.member_ids)))
    open_ = [
        s
        for s in _snapshots(db, blend, _through(db, blend), ended=False)
        if (after is None or s.current_to is None or s.current_to > after)
        and (end is None or (s.current_from is not None and s.current_from < end))
    ]
    entries = _entries(db, open_)
    for snapshot in open_:
        for entry in entries[snapshot.id]:
            span = _span(snapshot, entry)
            if span is not None and (end is None or span[0] < end) and (
                after is None or span[1] is None or span[1] > after
            ):  # fmt: skip
                rows[entry.recording_key].append((entry, span, _members(entry.sources)))
    local = _local_tracks(db, rows)
    out: dict[str, Shown] = {}
    for key, found in rows.items():
        latest = max(found, key=lambda r: r[1][0])[0]
        out[key] = Shown(
            key=key, title=latest.title, artist=latest.artist, album=latest.album, duration_ms=latest.duration_ms,
            track_id=latest.track_id or local.get(key), external_recording_id=latest.external_recording_id,
            spans=tuple(merged(span for _, span, _ in found)),
            member_ids=frozenset(m for _, _, members in found for m in members),
        )  # fmt: skip
    return out


def _local_tracks(db: Session, wanted: Iterable[str]) -> dict[str, uuid.UUID]:
    """The library tracks of these outside recordings that are in the library by now."""
    ids = {x: key for key in wanted if (x := keys.external_id(key)) is not None}
    if not ids:
        return {}
    rows = db.execute(
        select(ExternalRecording.id, ExternalRecording.local_track_id).where(
            in_values(ExternalRecording.id, list(ids)), ExternalRecording.local_track_id.is_not(None)
        )
    )
    return {ids[external]: track for external, track in rows if track is not None}


@signals.on("generated", order=100)
def _generated(db: Session, blend: Blend, data: signals.Generated) -> None:
    """The playlist before this one has ended (before anything prunes it)."""
    absorb(db, blend)


@tick.step("appearances", every=timedelta(days=1), order=300)
def _catch_up(db: Session, now: datetime) -> int:
    """Write down playlists that ended without a new one right after (normally nothing is left to do)."""
    through = (
        select(func.max(BlendAppearance.shown_to))
        .where(BlendAppearance.blend_id == Blend.id)
        .correlate(Blend)
        .scalar_subquery()
    )
    waiting = (
        select(BlendSnapshot.id)
        .where(BlendSnapshot.blend_id == Blend.id, BlendSnapshot.current_from.is_not(None),
               BlendSnapshot.current_to > func.coalesce(through, BlendSnapshot.current_from))
        .exists()
    )  # fmt: skip
    blends = db.scalars(
        select(Blend).where(waiting).order_by(Blend.id).limit(tick.PER_STEP).with_for_update(skip_locked=True)
    ).all()
    return sum(absorb(db, blend) for blend in blends)
