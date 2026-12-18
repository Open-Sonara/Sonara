"""What was in one listening session (Phase 43, spec 58.8): its artists and genres, what was repeated most, how its plays
ended and how the energy of the music went. Built on the sessions of ``sessions.py``::

    detail = session_detail.read(db, sc, session_id)      # NotFound as in sessions.get
    catalog = FullCatalog(db)
    detail.breakdowns(catalog, ("artists", "genres"))      # {dimension: Breakdown}, shares and coverage
    detail.repeated()                                       # recordings played more than once, most first
    detail.outcomes()                                       # how every play ended, in order, and how many of each
    detail.energy(catalog)                                  # points through the session, their mean and direction

Recordings the person may not see are left out of all of it and counted (``hidden``). Recordings that aren't in the library
have no artists, genres or energy here: their plays are ``unmatched_plays``, and lower the coverage.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from statistics import fmean
from typing import Literal

from sqlalchemy.orm import Session

from sonara.services.analytics.breakdown import Breakdown, breakdowns
from sonara.services.analytics.catalog import FullCatalog
from sonara.services.timemachine import history, sessions
from sonara.services.timemachine.history import EventRow, HistoryScope, RecordingRow
from sonara.services.timemachine.sessions import SessionRow

__all__ = ["OUTCOMES", "Energy", "EnergyPoint", "Outcome", "Outcomes", "SessionDetail", "outcome", "read"]

Outcome = Literal["completed", "partial", "skipped", "continued", "unknown"]
OUTCOMES: tuple[Outcome, ...] = ("completed", "partial", "skipped", "continued", "unknown")
Trend = Literal["rising", "falling", "steady"]

MIN_ENERGY_PLAYS = 4  # fewer analyzed plays say nothing about a direction
MIN_ENERGY_SHARE = 0.5  # and neither do plays that are mostly not analyzed
ENERGY_STEP = 0.1  # a change from start to end of at least this is one


def outcome(e: EventRow) -> Outcome:
    """How a play ended: heard to the end, in part, skipped, gone on elsewhere (its end is another play's), or not known."""
    if e.completed:
        return "completed"
    if e.skipped:
        return "skipped"
    if e.continued_by is not None:
        return "continued"
    return "partial" if e.counted and e.known_outcome else "unknown"


@dataclass(frozen=True)
class EnergyPoint:
    """One play: when it started, its recording and the energy of it (0 to 1, estimated; None: not analyzed)."""

    started_at: datetime
    track_id: uuid.UUID | None
    energy: float | None


@dataclass(frozen=True)
class Energy:
    """The energy through a session. ``mean`` weighs by plays; ``change``: the last third of the analyzed plays against the
    first; ``trend`` says it in a word. Both are None when too few plays are analyzed (``coverage``: the part that is)."""

    points: list[EnergyPoint]
    mean: float | None
    coverage: float | None
    change: float | None = None
    trend: Trend | None = None


@dataclass(frozen=True)
class Outcomes:
    """How a session's plays ended: ``pattern`` one per event, in order; ``counts`` how many of each."""

    pattern: list[Outcome]
    counts: dict[Outcome, int]


@dataclass
class SessionDetail:
    """A session's plays the person may see, oldest first. ``truncated``: it went on longer than a session shows. ``whole``:
    the session as lists show it, the plays they may not see among its numbers."""

    id: uuid.UUID
    gap_min: int
    truncated: bool
    whole: SessionRow
    events: list[EventRow]
    hidden: int = 0
    _rows: dict[str, RecordingRow] = field(default_factory=dict)

    def rows(self) -> list[RecordingRow]:
        """The recordings of the session, as the history reads give them for a range (titles are what the plays said:
        use ``items.resolve`` to show them)."""
        if not self._rows:
            self._rows = {r.key: r for r in _rows(self.events)}
        return list(self._rows.values())

    @property
    def unmatched_plays(self) -> int:
        return sum(1 for e in self.events if e.track_id is None and e.counted)

    def breakdowns(self, catalog: FullCatalog, dimensions: Iterable[str]) -> dict[str, Breakdown]:
        """The session spread over ``artists``, ``genres`` or any other of ``catalog.FULL_DIMENSIONS``."""
        tracks = {r.track_id: r for r in self.rows() if r.track_id is not None}
        return breakdowns(tracks, catalog.facts(tracks), dimensions)

    def repeated(self, limit: int = 5) -> list[RecordingRow]:
        """Recordings played more than once, most plays first (ties: longer heard, then the one played first)."""
        found = [r for r in self.rows() if r.plays > 1]
        return sorted(found, key=lambda r: (-r.plays, -r.listened_ms, str(r.first_at), r.key))[:limit]

    def outcomes(self) -> Outcomes:
        pattern = [outcome(e) for e in self.events]
        return Outcomes(pattern, {o: pattern.count(o) for o in OUTCOMES})

    def energy(self, catalog: FullCatalog) -> Energy:
        plays = [e for e in self.events if e.counted]
        facts = catalog.facts([e.track_id for e in plays if e.track_id is not None])
        points = []
        for e in plays:
            known = facts.get(e.track_id) if e.track_id is not None else None
            points.append(EnergyPoint(e.started_at, e.track_id, known.sound.get("energy") if known else None))
        values = [p.energy for p in points if p.energy is not None]
        if not values:
            return Energy(points, None, 0.0 if points else None)
        coverage = len(values) / len(points)
        mean = round(fmean(values), 4)
        if len(values) < MIN_ENERGY_PLAYS or coverage < MIN_ENERGY_SHARE:
            return Energy(points, mean, round(coverage, 4))
        third = max(len(values) // 3, 1)
        change = round(fmean(values[-third:]) - fmean(values[:third]), 4)
        trend: Trend = "steady" if abs(change) < ENERGY_STEP else "rising" if change > 0 else "falling"
        return Energy(points, mean, round(coverage, 4), change, trend)


def read(
    db: Session, sc: HistoryScope, session_id: uuid.UUID, *, gap_min: int | None = None
) -> SessionDetail:
    """The session that began with the play ``session_id`` (NotFound when none of the person's does with this gap)."""
    gap, events, truncated = sessions.events_of(db, sc, session_id, gap_min=gap_min)
    tracks = list({e.track_id for e in events if e.track_id is not None})
    seen = history.visible_tracks(db, sc, tracks)
    shown = [e for e in events if e.track_id is None or e.track_id in seen]
    whole = sessions.row_of(events, gap, truncated)
    return SessionDetail(session_id, gap, truncated, whole, shown, hidden=len(events) - len(shown))


def _rows(events: Sequence[EventRow]) -> Iterable[RecordingRow]:
    found: dict[str, RecordingRow] = {}
    for e in events:
        row = found.setdefault(e.key, RecordingRow(e.key, e.track_id, e.external_recording_id))
        at = e.started_at if e.counted else None
        row.merge(RecordingRow(
            e.key, e.track_id, e.external_recording_id, e.title_snapshot, e.artist_snapshot, e.album_snapshot,
            plays=int(e.counted), events=1, listened_ms=e.played_ms, unknown_duration=int(not e.duration_known),
            skipped=int(e.skipped), first_at=at, last_at=at, sources=frozenset((e.source_key,)),
            completed=int(e.completed), known_outcome=int(e.known_outcome),
            known_plays=int(e.known_outcome and e.counted)))  # fmt: skip
    return found.values()
