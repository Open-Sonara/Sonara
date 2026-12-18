"""History dedupe across sources (builder MH; decisions §10, spec §54.23): a new event is a probable duplicate only
from a different source (or native vs imported), same user and recording identity, start within the tolerance, and
one-to-one; ambiguous → separate or review; genuine repeats of one source are never merged.

The rules, exactly:

* **Different source.** Only events that didn't come from this source are candidates: native events (``origin``
  null) and events imported from another source. Two plays of one source are two plays, however close.
* **Same recording.** Both matched → the same track. Otherwise the same normalized title (``search_key``: folded,
  punctuation removed, decorations such as "(Live)" or "(Nightcore)" kept, so versions stay apart) and a shared
  normalized artist.
* **Close in time.** Starts within ``tolerance_s`` (``migration.history_dedupe_seconds``, 60 by default, a plan can
  override it), widened by what either side's time precision can't tell: a minute for minute precision, a day for
  day precision.
* **Similar length when both are known.** When both say how long they played and the shorter is under half of the
  longer (and more than 30 seconds apart), they're different plays.
* **What Sonara sent itself.** A play Sonara scrobbled to this source's account is that play, whatever names the
  service gives it now (``services/scrobble/returning.py``: same second, from the queue of sent plays).
* **An exact start settles it.** When one candidate started in the very second the new play names, and no other new
  play did, that's the one, however close other plays of the same song are (a short track on repeat). The event is
  then nobody else's candidate.
* **One-to-one.** An existing event already merged with an event of this source isn't a candidate again; a merge
  happens only when the new play has exactly one candidate and that event is the candidate of no other new play in
  the batch. Anything else is *ambiguous*: the caller keeps it separate (default) or asks for review.

Lookups go by time window over ``ix_listening_events_user_started`` (``user_id, started_at``): a batch is split
into windows of close plays, one query each, and nothing is queried when the person has no other events in the
batch's time span.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, literal, or_, select
from sqlalchemy.orm import Session

from sonara.models import Artist, ListeningEvent, ListeningEventSource, Track, TrackArtist
from sonara.services.library.text import search_key
from sonara.services.scrobble import returning

PRECISION_SLACK_S = {"second": 0, "minute": 60, "day": 86_400}
# windows of close plays queried together: a new window after a gap this long, or once a window spans this much
WINDOW_GAP = timedelta(hours=12)
WINDOW_SPAN = timedelta(days=3)
LENGTH_RATIO = 0.5
LENGTH_SLACK_MS = 30_000


@dataclass(slots=True)
class DedupeMatch:
    index: int  # the incoming record's position in the batch
    event_id: uuid.UUID | None  # the existing event it merges into (None: ambiguous)
    ambiguous: bool = False
    candidates: list[uuid.UUID] = field(default_factory=list)  # every candidate (for review items)


@dataclass(slots=True)
class Listen:
    """What dedupe needs to know about an incoming play (``history.write_listens`` builds these from resolved
    ``ListenRecord`` s; any object with these attributes works)."""

    started_at: datetime
    track_id: uuid.UUID | None
    title: str | None
    artists: Sequence[str]
    played_ms: int | None = None
    time_precision: str = "second"


def title_key(title: str | None) -> str:
    return search_key(title or "")


def artist_keys(artists: Iterable[str | None]) -> set[str]:
    """Normalized artist names (each name, and each part of a "A, B" display name)."""
    keys: set[str] = set()
    for name in artists:
        if not name:
            continue
        keys.add(search_key(name))
        for part in str(name).split(", "):
            keys.add(search_key(part))
    keys.discard("")
    return keys


@dataclass(slots=True)
class _Existing:
    id: uuid.UUID
    started_at: datetime
    track_id: uuid.UUID | None
    title: str
    artists: set[str]
    played_ms: int | None
    slack_s: int


def _same_recording(listen: Any, title: str, artists: set[str], other: _Existing) -> bool:
    if listen.track_id is not None and other.track_id is not None:
        return bool(listen.track_id == other.track_id)
    return bool(title) and title == other.title and bool(artists & other.artists)


def _similar_length(played_ms: int | None, other: _Existing) -> bool:
    if not played_ms or not other.played_ms:
        return True
    short, long_ = sorted((played_ms, other.played_ms))
    return short >= long_ * LENGTH_RATIO or long_ - short <= LENGTH_SLACK_MS


def _exact(listen: Any, started_at: datetime, other: _Existing) -> bool:
    """Both starts are known to the second (or better), and it's the same second."""
    if other.slack_s or PRECISION_SLACK_S.get(getattr(listen, "time_precision", None) or "second", 0):
        return False
    return started_at.replace(microsecond=0) == other.started_at.replace(microsecond=0)


def _settle(
    candidates: dict[int, list[uuid.UUID]], exact: dict[int, list[uuid.UUID]]
) -> dict[int, uuid.UUID]:
    """One-to-one pairs with the same start; their events leave everyone else's candidates."""
    wanted = Counter(event_id for events in exact.values() for event_id in events)
    settled = {i: events[0] for i, events in exact.items() if len(events) == 1 and wanted[events[0]] == 1}
    _take(candidates, settled)
    return settled


def _take(candidates: dict[int, list[uuid.UUID]], settled: dict[int, uuid.UUID]) -> None:
    taken = set(settled.values())
    for index in list(candidates):
        left = [] if index in settled else [e for e in candidates[index] if e not in taken]
        if left:
            candidates[index] = left
        else:
            del candidates[index]


def _windows(order: list[int], starts: list[datetime]) -> list[list[int]]:
    windows: list[list[int]] = []
    for index in order:
        if windows:
            current = windows[-1]
            if (starts[index] - starts[current[-1]] <= WINDOW_GAP
                    and starts[index] - starts[current[0]] <= WINDOW_SPAN):  # fmt: skip
                current.append(index)
                continue
        windows.append([index])
    return windows


def _primary_artists() -> Any:
    return (
        select(func.array_agg(Artist.name))
        .select_from(TrackArtist)
        .join(Artist, Artist.id == TrackArtist.artist_id)
        .where(TrackArtist.track_id == ListeningEvent.track_id, TrackArtist.role == "primary")
        .correlate(ListeningEvent)
        .scalar_subquery()
    )


def _existing(
    db: Session, user_id: uuid.UUID, source_id: uuid.UUID, lo: datetime, hi: datetime
) -> list[_Existing]:
    other_source = or_(
        ListeningEvent.migration_source_id.is_(None), ListeningEvent.migration_source_id != source_id
    )
    merged_here = exists().where(ListeningEventSource.event_id == ListeningEvent.id,
                                 ListeningEventSource.source_id == source_id)  # fmt: skip
    rows = db.execute(
        select(ListeningEvent.id, ListeningEvent.started_at, ListeningEvent.track_id, ListeningEvent.title_snapshot,
               ListeningEvent.artist_snapshot, ListeningEvent.played_ms, ListeningEvent.duration_source,
               ListeningEvent.time_precision, Track.title, _primary_artists())
        .outerjoin(Track, Track.id == ListeningEvent.track_id)
        .where(ListeningEvent.user_id == user_id, ListeningEvent.started_at >= lo, ListeningEvent.started_at <= hi,
               other_source, ~merged_here)
    ).all()  # fmt: skip
    out: list[_Existing] = []
    for row in rows:
        names = list(row[9] or [])
        if row[4]:
            names.append(row[4])
        played = None if row[6] == "unknown" else (int(row[5]) or None)
        out.append(_Existing(id=row[0], started_at=row[1], track_id=row[2], title=title_key(row[8] or row[3]),
                             artists=artist_keys(names), played_ms=played,
                             slack_s=PRECISION_SLACK_S.get(row[7] or "second", 0)))  # fmt: skip
    return out


def _anything_else(db: Session, user_id: uuid.UUID, source_id: uuid.UUID, lo: datetime, hi: datetime) -> bool:
    other_source = or_(
        ListeningEvent.migration_source_id.is_(None), ListeningEvent.migration_source_id != source_id
    )
    found = db.scalar(select(literal(1)).where(
        ListeningEvent.user_id == user_id, ListeningEvent.started_at >= lo, ListeningEvent.started_at <= hi,
        other_source,
    ).limit(1))  # fmt: skip
    return found is not None


def find(db: Session, *, user_id: uuid.UUID, source_id: uuid.UUID, records: list[Any],
         tolerance_s: int) -> list[DedupeMatch]:  # fmt: skip
    """Probable duplicates of a batch of resolved listens among existing events (batched by time window).

    ``records`` are :class:`Listen`-like objects. Returns one :class:`DedupeMatch` per record that has at least one
    candidate: ``event_id`` set when it merges one-to-one, ``ambiguous`` otherwise. Records not in the result are new
    plays."""
    if not records:
        return []
    tolerance = max(0, int(tolerance_s))
    slack = [
        tolerance + PRECISION_SLACK_S.get(getattr(r, "time_precision", None) or "second", 0) for r in records
    ]
    starts = [r.started_at for r in records]
    widest = max(slack) + PRECISION_SLACK_S["day"]  # an existing day-precision event can be this far away
    lo = min(starts) - timedelta(seconds=widest)
    hi = max(starts) + timedelta(seconds=widest)
    if not _anything_else(db, user_id, source_id, lo, hi):
        return []
    titles = [title_key(r.title) for r in records]
    artists = [artist_keys(r.artists or []) for r in records]
    order = sorted(range(len(records)), key=lambda i: starts[i])
    candidates: dict[int, list[uuid.UUID]] = {}
    exact: dict[int, list[uuid.UUID]] = {}
    for window in _windows(order, starts):
        reach = max(slack[i] for i in window) + PRECISION_SLACK_S["day"]
        found = _existing(db, user_id, source_id, starts[window[0]] - timedelta(seconds=reach),
                          starts[window[-1]] + timedelta(seconds=reach))  # fmt: skip
        if not found:
            continue
        for index in window:
            record = records[index]
            mine: list[uuid.UUID] = []
            for other in found:
                allowed = slack[index] + other.slack_s
                if abs((other.started_at - starts[index]).total_seconds()) > allowed:
                    continue
                if not _same_recording(record, titles[index], artists[index], other):
                    continue
                if not _similar_length(getattr(record, "played_ms", None), other):
                    continue
                mine.append(other.id)
                if _exact(record, starts[index], other):
                    exact.setdefault(index, []).append(other.id)
            if mine:
                candidates[index] = mine
    settled = returning.own_plays(db, user_id=user_id, source_id=source_id, starts=starts)
    _take(candidates, settled)
    still = {i: [e for e in events if e in candidates.get(i, ())] for i, events in exact.items()}
    settled |= _settle(candidates, {i: events for i, events in still.items() if events})
    seen_by = Counter(event_id for events in candidates.values() for event_id in events)
    out = [
        DedupeMatch(index=index, event_id=event_id, candidates=[event_id])
        for index, event_id in settled.items()
    ]
    for index in sorted(candidates):
        mine = candidates[index]
        if len(mine) == 1 and seen_by[mine[0]] == 1:
            out.append(DedupeMatch(index=index, event_id=mine[0], candidates=mine))
        else:
            out.append(DedupeMatch(index=index, event_id=None, ambiguous=True, candidates=mine))
    return sorted(out, key=lambda match: match.index)


def summarize(matches: Iterable[DedupeMatch]) -> dict[str, int]:
    """Reconciliation counts: ``probable_duplicates`` (one-to-one merges) and ``ambiguous``."""
    merged = ambiguous = 0
    for match in matches:
        if match.ambiguous:
            ambiguous += 1
        elif match.event_id is not None:
            merged += 1
    return {"probable_duplicates": merged, "ambiguous": ambiguous}


__all__ = ["DedupeMatch", "Listen", "artist_keys", "find", "summarize", "title_key"]
