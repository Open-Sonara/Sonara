"""Forgotten Favorites (decisions §7.1, spec 56.9). **Owned by BR (rediscovery).**

Recordings the person played a lot once and hasn't played for a long time, computed from the history reads (month by
month: rollups for aggregated months, raw events for the rest) by :func:`compute` — run as the ``forgotten`` job
after every rollup rebuild, weekly (``rediscovery.queue_due``) and on request — and stored in
``timemachine_forgotten``. Thresholds are the person's ``preferences.timemachine.forgotten``: ``min_plays``
historical plays (inside the preferred ``periods`` when given), a last known play at least ``min_days_since`` days
ago, at most ``max_recent_plays`` plays in the last ``recent_days`` days, an artist affinity of at least
``min_affinity``. Imported totals without dates are never used (they have no time to peak in).

**Score** = plays in the best 12-month window (the peak) times the listened weight (how much of the recording was heard,
neutral when durations are unknown) times the artist affinity (the recording's most played artist against the person's most
played one; neutral for recordings not in the library) times the recency decay (a peak ten years old counts half), with
boosts for a favorite whose date is known (x1.25), the current rating (4: x1.1, 5: x1.2, labelled "your rating
today") and membership of the person's own playlists (x1.05). Every candidate keeps its evidence.

**Uncertain** when recent listening may be missing: history collection is off, a recorded pause overlaps the last
``recent_days`` days, or no included source recorded anything in that time ("Your recent listening may not all be
in Sonara"). Uncertain candidates are shown as such and never announced by events.

**States**: ``candidate`` → ``surfaced`` (shown: the list route, the overview's featured candidate, or an event)
→ ``rediscovered`` (played again after it was surfaced: :func:`detect_rediscovered`, which sends
``timemachine.memory_rediscovered`` once, for plays in Sonara, at most three per run). ``dismissed`` survives every
recomputation and never comes back unless restored; excluding creates an exclusion (``reason`` ``excluded``), which
keeps the recording out of every Time Machine answer. Recomputation keeps states, replaces scores and evidence, and
drops active candidates that no longer qualify. Events: at most three ``timemachine.forgotten_favorite_discovered``
per run for new, certain candidates, none on the first computation or after an import (§11.2).
"""

from __future__ import annotations

import logging
import uuid
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Favorite,
    Playlist,
    PlaylistEntry,
    TimeMachineExclusion,
    TimeMachineForgotten,
    Track,
    User,
    UserRating,
)
from sonara.services.timemachine import (
    config,
    coverage,
    events,
    history,
    items,
    jobs,
    keys,
    periods,
    preferences,
    rediscovery,
    registry,
)
from sonara.services.timemachine.history import HistoryScope, RecordingRow, month_end

logger = logging.getLogger("sonara.timemachine.forgotten")

ALGORITHM_VERSION = registry.ALGORITHM_VERSIONS["forgotten"]
PEAK_MONTHS = 12
MAX_STORED = 1000  # candidates kept per person (by score); dismissed and rediscovered rows are always kept
MAX_EVENTS = 3
DECAY_YEARS = 10.0
FAVORITE_BOOST = 1.25
RATING_BOOST = {4: 1.1, 5: 1.2}
PLAYLIST_BOOST = 1.05
NEUTRAL_AFFINITY = 0.5
MIN_WEIGHT = 0.25
ACTIVE = ("candidate", "surfaced")
RECENTLY_REDISCOVERED_DAYS = 90
FEATURED_POOL = 20
STATES = ("active", *registry.FORGOTTEN_STATES)
UNCERTAIN: dict[str, str] = {
    "history_off": "Listening history is turned off, so recent plays aren't recorded.",
    "history_paused": "Listening history was paused during the recent period, so some recent plays may be missing.",
    "recent_history_incomplete": "Your recent listening may not all be in Sonara.",
}

__all__ = [
    "ACTIVE",
    "STATES",
    "UNCERTAIN",
    "candidates",
    "compute",
    "detect_rediscovered",
    "dismiss",
    "ensure",
    "exclude",
    "list_page",
    "out",
    "recompute",
    "resolved",
    "restore",
    "surface",
    "thresholds",
    "uncertainty",
]


def thresholds(db: Session, user: User | uuid.UUID) -> dict[str, Any]:
    """The person's forgotten-favorite thresholds (part of the stored result's signature)."""
    return preferences.get(db, user).forgotten.model_dump()


# --- computing ------------------------------------------------------------------------------------------------------


def _ordinal(month: date) -> int:
    return month.year * 12 + month.month - 1


def _month_of(ordinal: int) -> date:
    return date(ordinal // 12, ordinal % 12 + 1, 1)


@dataclass
class _Acc:
    """One recording's history, month by month."""

    key: str
    track_id: uuid.UUID | None
    external_recording_id: uuid.UUID | None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    plays: int = 0
    listened_ms: int = 0
    unknown_duration: int = 0
    first_at: datetime | None = None
    last_at: datetime | None = None
    sources: set[str] = field(default_factory=set)
    months: dict[int, int] = field(default_factory=dict)

    def add(self, row: RecordingRow, ordinal: int) -> None:
        self.plays += row.plays
        self.listened_ms += row.listened_ms
        self.unknown_duration += row.unknown_duration
        if row.first_at is not None and (self.first_at is None or row.first_at < self.first_at):
            self.first_at = row.first_at
        if row.last_at is not None and (self.last_at is None or row.last_at >= self.last_at):
            self.last_at = row.last_at
            self.title, self.artist, self.album = (row.title or self.title, row.artist or self.artist,
                                                   row.album or self.album)  # fmt: skip
        else:
            self.title, self.artist, self.album = (self.title or row.title, self.artist or row.artist,
                                                   self.album or row.album)  # fmt: skip
        self.sources |= row.sources
        if row.plays:
            self.months[ordinal] = self.months.get(ordinal, 0) + row.plays

    def historical(self, allowed: set[int] | None) -> dict[int, int]:
        return self.months if allowed is None else {o: p for o, p in self.months.items() if o in allowed}

    def row(self) -> RecordingRow:
        return RecordingRow(self.key, self.track_id, self.external_recording_id, self.title, self.artist,
                            self.album, self.plays, self.plays, self.listened_ms, self.unknown_duration, 0,
                            self.first_at, self.last_at, frozenset(self.sources))  # fmt: skip


def _peak(months: dict[int, int]) -> tuple[int, int, int]:
    """The best window of :data:`PEAK_MONTHS` consecutive months: (first active month, last active month, plays)."""
    ordered = sorted(months.items())
    best = (ordered[0][0], ordered[0][0], 0)
    start, total = 0, 0
    for ordinal, plays in ordered:
        total += plays
        while ordered[start][0] < ordinal - (PEAK_MONTHS - 1):
            total -= ordered[start][1]
            start += 1
        if total > best[2]:
            best = (ordered[start][0], ordinal, total)
    return best


def _allowed_months(
    db: Session, sc: HistoryScope, specs: Sequence[str]
) -> tuple[set[int] | None, list[dict[str, Any]]]:
    """The months of the preferred periods (None: all history) and the periods as resolved."""
    if not specs:
        return None, []
    allowed: set[int] = set()
    resolved = []
    for spec in specs:
        try:
            p = periods.resolve(db, sc, spec)
        except (NotFound, ValidationFailed):  # a deleted era or chapter, a spec no longer valid: leave it out
            logger.info("forgotten favorites: period %s left out", spec)
            continue
        resolved.append(p.out())
        allowed.update(_ordinal(m) for m in history.months_between(p.start_day, p.end_day))
    return allowed, resolved


def uncertainty(db: Session, user: User, sc: HistoryScope, recent_days: int) -> str | None:
    """Why recent listening may be incomplete (a :data:`UNCERTAIN` code), or None: collection off, a pause that
    reaches into the last ``recent_days`` days, or no included source with anything in them."""
    if not user.history_enabled:
        return "history_off"
    window = sc.today - timedelta(days=recent_days)
    for p in coverage.pauses(db, sc):
        ended = datetime.fromisoformat(p["to"]) if p.get("to") else None
        if ended is None or history.local_day(ended, None, sc.tz) >= window:
            return "history_paused"
    bounds = history.first_last(db, sc)  # the newest event of the included sources
    if bounds is None or bounds[1] < window:
        return "recent_history_incomplete"
    return None


@dataclass
class _Candidate:
    acc: _Acc
    historical: int
    peak: tuple[int, int, int]
    last_day: date
    recent: int
    score: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)


def _found(db: Session, user: User, sc: HistoryScope, *, checkpoint: Callable[..., None] | None = None
           ) -> tuple[list[_Candidate], dict[str, Any]]:  # fmt: skip
    """The person's qualifying recordings with scores and evidence, best first, and facts about the run."""
    prefs = preferences.get(db, user).forgotten
    bounds = history.first_last(db, sc)
    facts: dict[str, Any] = {"recordings": 0, "qualifying": 0}
    if bounds is None:
        return [], facts
    allowed, resolved = _allowed_months(db, sc, prefs.periods)
    facts["periods"] = resolved
    accs: dict[str, _Acc] = {}
    months = history.months_between(bounds[0], sc.today)
    for n, month in enumerate(months):
        ordinal = _ordinal(month)
        for r in history.recordings(db, sc, month, month_end(month)):
            acc = accs.get(r.key)
            if acc is None:
                acc = accs[r.key] = _Acc(r.key, r.track_id, r.external_recording_id)
            acc.add(r, ordinal)
        if checkpoint is not None and n % 24 == 23:
            checkpoint(step="reading", months=n + 1, months_total=len(months))
    facts["recordings"] = len(accs)
    today = sc.today
    cache: dict[date, list[history.EventRow]] = {}
    pool: list[_Candidate] = []
    for acc in accs.values():
        hist_months = acc.historical(allowed)
        hist = sum(hist_months.values())
        if hist < prefs.min_plays or acc.last_at is None or not hist_months:
            continue
        if (today - history.local_day(acc.last_at, None, sc.tz)).days < prefs.min_days_since - 1:
            continue  # a day of slack for plays known only to the day; checked exactly below
        last_day, _ = rediscovery.known_day(db, sc, acc.last_at, key=acc.key, cache=cache)
        if (today - last_day).days < prefs.min_days_since:
            continue
        pool.append(_Candidate(acc, hist, _peak(hist_months), last_day, 0))
    recent_start = today - timedelta(days=prefs.recent_days - 1)
    recent_keys = [c.acc.key for c in pool if c.last_day >= recent_start]
    if recent_keys:
        recent = {r.key: r.plays for r in history.recordings(db, sc, recent_start, today, keys=recent_keys)}
        for c in pool:
            c.recent = recent.get(c.acc.key, 0)
    pool = [c for c in pool if c.recent <= prefs.max_recent_plays]
    # visibility: tracks the person's restrictions hide are left out (never named)
    hidden_ids = rediscovery.hidden_tracks(db, sc, [c.acc.track_id for c in pool])
    hidden = {c.acc.key for c in pool if c.acc.track_id in hidden_ids}
    pool = [c for c in pool if c.acc.key not in hidden]
    facts["hidden"] = len(hidden)
    affinity = _affinity(db, sc, bounds, accs, [c.acc.track_id for c in pool if c.acc.track_id is not None])
    boosts = _boosts(db, user, [c.acc.track_id for c in pool if c.acc.track_id is not None])
    out = []
    for c in pool:
        a = affinity.get(c.acc.track_id) if c.acc.track_id is not None else None
        if prefs.min_affinity > 0 and (a is None or a[0] < prefs.min_affinity):
            continue
        _score(c, a, boosts.get(c.acc.track_id) if c.acc.track_id is not None else None, today)
        out.append(c)
    out.sort(key=lambda c: (-c.score, c.acc.key))
    facts["qualifying"] = len(out)
    return out, facts


def _affinity(db: Session, sc: HistoryScope, bounds: tuple[date, date], accs: dict[str, _Acc],
              track_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[float, uuid.UUID]]:  # fmt: skip
    """Per candidate track: its most played credited artist's plays against the person's most played artist (0 to 1),
    with that artist. Artists are credited like Statistics (``history.artists``)."""
    from sonara.services import statistics

    if not track_ids:
        return {}
    ranked = history.artists(db, sc, bounds[0], sc.today, limit=None,
                             rows=[a.row() for a in accs.values()])  # fmt: skip
    plays = {e.id: e.plays for e in ranked.items}
    top = max(plays.values(), default=0)
    if not top:
        return {}
    table = Track.__table__
    credited = statistics.credited_artists(select(table.c.id).where(in_values(table.c.id, track_ids)))
    out: dict[uuid.UUID, tuple[float, uuid.UUID]] = {}
    for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()):
        value = plays.get(artist_id, 0) / top
        if track_id not in out or value > out[track_id][0]:
            out[track_id] = (round(value, 4), artist_id)
    return out


@dataclass
class _Boost:
    favorite_since: date | None = None
    rating: int | None = None
    playlists: int = 0
    duration_ms: int | None = None


def _boosts(db: Session, user: User, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, _Boost]:
    """Favorites with a known date, current ratings, own-playlist membership and durations of these tracks."""
    out: dict[uuid.UUID, _Boost] = {t: _Boost() for t in track_ids}
    if not track_ids:
        return out
    table = Track.__table__
    for track_id, duration in db.execute(select(table.c.id, table.c.duration_ms)
                                         .where(in_values(table.c.id, track_ids))):  # fmt: skip
        out[track_id].duration_ms = duration
    for entity_id, created in db.execute(select(Favorite.entity_id, Favorite.created_at).where(
            Favorite.user_id == user.id, Favorite.entity_type == "track", Favorite.date_known.is_(True),
            in_values(Favorite.entity_id, track_ids))):  # fmt: skip
        if entity_id in out:
            out[entity_id].favorite_since = created.date()
    for track_id, rating in db.execute(select(UserRating.track_id, UserRating.rating).where(
            UserRating.user_id == user.id, in_values(UserRating.track_id, track_ids))):  # fmt: skip
        out[track_id].rating = int(rating)
    stmt = (select(PlaylistEntry.track_id, func.count(func.distinct(PlaylistEntry.playlist_id)))
            .join(Playlist, Playlist.id == PlaylistEntry.playlist_id)
            .where(Playlist.owner_id == user.id, in_values(PlaylistEntry.track_id, track_ids))
            .group_by(PlaylistEntry.track_id))  # fmt: skip
    for track_id, count in db.execute(stmt):
        if track_id in out:
            out[track_id].playlists = int(count)
    return out


def _score(
    c: _Candidate, affinity: tuple[float, uuid.UUID] | None, boost: _Boost | None, today: date
) -> None:
    acc = c.acc
    first, last, peak_plays = c.peak
    known_plays = max(0, acc.plays - acc.unknown_duration)
    weight = 1.0
    if boost is not None and boost.duration_ms and known_plays and acc.listened_ms:
        weight = min(1.0, max(MIN_WEIGHT, acc.listened_ms / known_plays / boost.duration_ms))
    affinity_factor = 0.5 + 0.5 * (affinity[0] if affinity is not None else NEUTRAL_AFFINITY)
    peak_end = month_end(_month_of(last))
    years = max(0.0, (today - peak_end).days / 365.25)
    decay = 0.5 ** (years / DECAY_YEARS)
    factor = 1.0
    kinds = ["played"]
    evidence: dict[str, Any] = {}
    if boost is not None and boost.favorite_since is not None:
        factor *= FAVORITE_BOOST
        kinds.append("favorite")
        evidence["favorite_since"] = boost.favorite_since.isoformat()
    if boost is not None and boost.rating in RATING_BOOST:
        factor *= RATING_BOOST[boost.rating]
        kinds.append("rating")
    if boost is not None and boost.playlists:
        factor *= PLAYLIST_BOOST
        kinds.append("playlist")
    c.score = round(peak_plays * weight * affinity_factor * decay * factor, 4)
    c.evidence = {
        "kinds": kinds, "plays": c.historical, "all_plays": acc.plays, "listened_ms": acc.listened_ms,
        "unknown_duration": acc.unknown_duration,
        "first_played_month": _month_of(min(acc.months)).strftime("%Y-%m"),
        "last_played_on": c.last_day.isoformat(), "days_since": (today - c.last_day).days,
        "peak": {"start": _month_of(first).strftime("%Y-%m"), "end": _month_of(last).strftime("%Y-%m"),
                 "plays": peak_plays},
        "recent_plays": c.recent, "affinity": affinity[0] if affinity is not None else None,
        "artist_id": str(affinity[1]) if affinity is not None else None,
        "rating": boost.rating if boost is not None else None,
        "rating_label": registry.EVIDENCE_KINDS["rating"] if boost is not None and boost.rating else None,
        "playlists": boost.playlists if boost is not None else 0,
        "listened_weight": round(weight, 3), "sources": sorted(acc.sources), **evidence,
    }  # fmt: skip


def compute(db: Session, user: User, *, now: datetime | None = None,
            checkpoint: Callable[..., None] | None = None) -> dict[str, Any]:  # fmt: skip
    """Recompute the person's forgotten favorites (see the module docstring): rediscoveries first, then the
    candidates (states kept, dismissed rows never touched but their evidence), then at most three events for new
    certain candidates unless the run is quiet. Flushes; the caller commits. Returns counts."""
    sc = history.scope(db, user, now=now)
    prefs = preferences.get(db, user).forgotten
    run = rediscovery.begin(db, user, "forgotten", now=now)
    rediscovered = _detect(db, user, sc, emit=True)
    found, facts = _found(db, user, sc, checkpoint=checkpoint)
    reason = uncertainty(db, user, sc, prefs.recent_days) if found else None
    stored, new = _store(db, user, found, reason, run)
    sent = 0
    if not run.quiet:
        for row in sorted(new, key=lambda r: (-r.score, r.recording_key)):
            if sent >= MAX_EVENTS or row.uncertain:
                continue
            row.state, row.surfaced_at = "surfaced", run.started_at
            events.emit(db, user.id, "timemachine.forgotten_favorite_discovered", {
                "forgotten_id": row.id, "track_id": row.track_id, "recording_key": row.recording_key,
                "plays": int(row.evidence.get("plays") or 0),
                "last_played_on": row.evidence.get("last_played_on"),
            })  # fmt: skip
            sent += 1
    summary = {"candidates": stored, "new": len(new), "rediscovered": rediscovered, "events": sent,
               "uncertain_reason": reason, "quiet": run.quiet, **facts}  # fmt: skip
    rediscovery.finish(db, run, sc, extra=thresholds(db, user), summary=summary)
    db.flush()
    return summary


def _store(db: Session, user: User, found: list[_Candidate], reason: str | None, run: rediscovery.Run
           ) -> tuple[int, list[TimeMachineForgotten]]:  # fmt: skip
    existing = {r.recording_key: r for r in db.scalars(select(TimeMachineForgotten)
                                                       .where(TimeMachineForgotten.user_id == user.id))}  # fmt: skip
    new: list[TimeMachineForgotten] = []
    for c in found[:MAX_STORED]:
        row = existing.pop(c.acc.key, None)
        if row is None:
            row = TimeMachineForgotten(
                id=uuid.uuid4(), user_id=user.id, recording_key=c.acc.key, state="candidate"
            )
            db.add(row)
            new.append(row)
        elif row.state == "rediscovered":  # forgotten again since it was played again
            row.state, row.surfaced_at = "candidate", None
        row.track_id, row.external_recording_id = c.acc.track_id, c.acc.external_recording_id
        row.title = c.acc.title[:500] if c.acc.title else None
        row.artist = c.acc.artist[:500] if c.acc.artist else None
        row.score, row.evidence = c.score, c.evidence
        row.uncertain, row.uncertain_reason = reason is not None, reason
        row.computed_at, row.algorithm_version = run.started_at, ALGORITHM_VERSION
    for row in existing.values():
        if row.state in ACTIVE:
            db.delete(row)
    db.flush()
    return min(len(found), MAX_STORED), new


# --- rediscovery ----------------------------------------------------------------------------------------------------


def _detect(db: Session, user: User, sc: HistoryScope, *, emit: bool) -> int:
    rows = list(db.scalars(select(TimeMachineForgotten).where(
        TimeMachineForgotten.user_id == user.id, TimeMachineForgotten.state == "surfaced",
        TimeMachineForgotten.surfaced_at.is_not(None))))  # fmt: skip
    if not rows:
        return 0
    first = min(history.local_day(r.surfaced_at, None, sc.tz) for r in rows if r.surfaced_at is not None)
    found = {r.key: r for r in history.recordings(db, sc, first, sc.today,
                                                  keys=[r.recording_key for r in rows])}  # fmt: skip
    changed: list[tuple[TimeMachineForgotten, RecordingRow]] = []
    for row in rows:
        hit = found.get(row.recording_key)
        if hit is None or hit.last_at is None or row.surfaced_at is None or hit.last_at <= row.surfaced_at:
            continue
        row.state, row.rediscovered_at = "rediscovered", hit.last_at
        changed.append((row, hit))
    if emit:
        sent = 0
        for row, hit in sorted(
            changed, key=lambda pair: pair[1].last_at or pair[0].surfaced_at or utcnow(), reverse=True
        ):
            if sent >= MAX_EVENTS:
                break
            if keys.NATIVE not in hit.sources:  # played again only in imported history: never treated as live
                continue
            assert hit.last_at is not None
            events.emit(db, user.id, "timemachine.memory_rediscovered", {
                "forgotten_id": row.id, "track_id": row.track_id, "recording_key": row.recording_key,
                "date": history.local_day(hit.last_at, None, sc.tz),
            })  # fmt: skip
            sent += 1
    db.flush()
    return len(changed)


def detect_rediscovered(db: Session, user: User) -> int:
    """Mark surfaced favorites the person played again since ``surfaced_at`` as ``rediscovered`` (emitting
    ``timemachine.memory_rediscovered`` once each, for plays in Sonara, at most 3 per run). Returns how many changed.
    The daily run calls this; it also queues the person's stale rediscovery computations (milestones and missing
    recordings daily, forgotten favorites weekly: ``rediscovery.queue_due``)."""
    if not config.enabled(db) or not preferences.enabled_for(db, user):
        return 0
    sc = history.scope(db, user, ensure=False)
    changed = _detect(db, user, sc, emit=True)
    rediscovery.queue_due(db, user)
    return changed


# --- reading --------------------------------------------------------------------------------------------------------


def _states(state: str | None) -> tuple[str, ...]:
    if state is None or state == "active":
        return ACTIVE
    if state not in registry.FORGOTTEN_STATES:
        raise ValueError(f"unknown forgotten favorite state {state!r}")
    return (state,)


def _visible(
    db: Session, sc: HistoryScope, rows: list[TimeMachineForgotten]
) -> tuple[list[TimeMachineForgotten], int]:
    """Rows not excluded and not hidden by restrictions (hidden ones counted)."""
    rows = [r for r in rows if not sc.exclusions.excludes_key(r.recording_key)]
    hidden = rediscovery.hidden_tracks(db, sc, [r.track_id for r in rows])
    return [r for r in rows if r.track_id not in hidden], sum(1 for r in rows if r.track_id in hidden)


def _ordered(db: Session, user: User, states: tuple[str, ...]) -> list[TimeMachineForgotten]:
    order: list[Any] = [TimeMachineForgotten.score.desc(), TimeMachineForgotten.recording_key]
    if states == ("rediscovered",):
        order = [TimeMachineForgotten.rediscovered_at.desc(), TimeMachineForgotten.recording_key]
    elif states == ("dismissed",):
        order = [TimeMachineForgotten.dismissed_at.desc(), TimeMachineForgotten.recording_key]
    return list(db.scalars(select(TimeMachineForgotten).where(
        TimeMachineForgotten.user_id == user.id, TimeMachineForgotten.state.in_(states)).order_by(*order)))  # fmt: skip


def candidates(
    db: Session, user: User, *, limit: int = 50, state: str | None = None
) -> list[TimeMachineForgotten]:
    """The person's forgotten favorites by score (``state`` filters ``candidate``/``surfaced``/``rediscovered``/
    ``dismissed``; default: candidates and surfaced ones), restrictions applied (hidden ones left out)."""
    sc = history.scope(db, user, ensure=False)
    rows, _ = _visible(db, sc, _ordered(db, user, _states(state)))
    return rows[: max(0, limit)]


def surface(db: Session, rows: Sequence[TimeMachineForgotten], *, now: datetime | None = None) -> int:
    """Mark candidates as shown (``surfaced``): from then on, playing one again is a rediscovery."""
    at = now or utcnow()
    changed = 0
    for row in rows:
        if row.state == "candidate":
            row.state, row.surfaced_at = "surfaced", at
            changed += 1
    if changed:
        db.flush()
    return changed


def _out(row: TimeMachineForgotten) -> dict[str, Any]:
    return {"id": str(row.id), "state": row.state, "score": row.score, "uncertain": row.uncertain,
            "uncertain_reason": row.uncertain_reason,
            "uncertain_message": UNCERTAIN.get(row.uncertain_reason or "") if row.uncertain else None,
            "surfaced_at": row.surfaced_at, "rediscovered_at": row.rediscovered_at,
            "dismissed_at": row.dismissed_at, "computed_at": row.computed_at}  # fmt: skip


def resolved(db: Session, user: User, rows: Sequence[TimeMachineForgotten]) -> list[dict[str, Any]]:
    """Rows as list items: ``items.resolve`` (a library track or a reference with its reason) plus ``forgotten``
    (state, score, uncertainty, dates). Evidence is the row's."""
    found = items.resolve(db, user, [items.Row(r.recording_key, evidence=dict(r.evidence or {}), title=r.title,
                                               artist=r.artist) for r in rows])  # fmt: skip
    by_key = {i.key: i for i in found.items}
    out = []
    for row in rows:
        item = by_key.get(row.recording_key)
        if item is not None:
            out.append({**item.out(), "forgotten": _out(row)})
    for n, entry in enumerate(out):
        entry["position"] = n
    return out


def _overlaps(row: TimeMachineForgotten, first: date, last: date) -> bool:
    peak = (row.evidence or {}).get("peak") or {}
    try:
        start = date.fromisoformat(str(peak["start"]) + "-01")
        end = month_end(date.fromisoformat(str(peak["end"]) + "-01"))
    except (KeyError, ValueError):
        return False
    return start <= last and end >= first


def list_page(db: Session, user: User, sc: HistoryScope, *, period: periods.Period | None = None,
              state: str | None = None, uncertain: bool | None = None, limit: int = 50, offset: int = 0,
              mark_surfaced: bool = True) -> dict[str, Any]:  # fmt: skip
    """``GET /timemachine/forgotten-favorites``: the stored list (filtered by the peak overlapping ``period``,
    ``state``, ``uncertain``), paged, with how fresh it is. Computed during the request the first time for a small
    history; otherwise a ``forgotten`` job is queued when the stored list is stale (``pending``) and the stored list
    answers meanwhile. Shown candidates become ``surfaced`` (``mark_surfaced``)."""
    job = ensure(db, user, sc)
    rows, hidden = _visible(db, sc, _ordered(db, user, _states(state)))
    if uncertain is not None:
        rows = [r for r in rows if r.uncertain == uncertain]
    if period is not None:
        rows = [r for r in rows if _overlaps(r, period.start_day, period.end_day)]
    page = rows[offset : offset + limit]
    entries = resolved(db, user, page)
    if mark_surfaced:
        surface(db, page)
    run = rediscovery.last_run(db, user.id, "forgotten")
    reason = next((r.uncertain_reason for r in rows if r.uncertain), None)
    warnings = [registry.warning("restricted_hidden")] if hidden else []
    if reason is not None:
        warnings.append(registry.warning("recent_history_incomplete"))
    return {"items": entries, "total": len(rows), "hidden": hidden, "offset": offset, "limit": limit,
            "computed_at": run.computed_at if run is not None else None, "pending": job is not None,
            "job_id": str(job.id) if job is not None else None,
            "uncertain": {"reason": reason, "message": UNCERTAIN[reason]} if reason else None,
            "period": period.out() if period is not None else None, "warnings": warnings}  # fmt: skip


def ensure(db: Session, user: User, sc: HistoryScope) -> Any:
    """Compute now (nothing stored yet, small history) or queue a recomputation when the stored list is stale;
    returns the active ``forgotten`` job or None."""
    if rediscovery.last_run(db, user.id, "forgotten") is None and rediscovery.small_history(db, user.id):
        compute(db, user)
        return None
    if rediscovery.stale(db, user, "forgotten", sc, extra=thresholds(db, user)):
        return rediscovery.queue(db, user.id, "forgotten")
    return rediscovery.active_job(db, "forgotten", user.id)


def recompute(db: Session, user: User) -> Any:
    """Queue a recomputation now (``POST /timemachine/forgotten-favorites/recompute``): the job, or None while Time
    Machine is off."""
    return rediscovery.queue(db, user.id, "forgotten", origin="user", actor_id=user.id)


def _row(db: Session, user: User, key: str) -> TimeMachineForgotten:
    try:
        keys.parse(key)
    except ValueError:
        raise NotFound("Forgotten favorite not found.") from None
    row = db.scalar(select(TimeMachineForgotten).where(TimeMachineForgotten.user_id == user.id,
                                                       TimeMachineForgotten.recording_key == key))  # fmt: skip
    if row is None:
        raise NotFound("Forgotten favorite not found.")
    return row


def dismiss(db: Session, user: User, key: str) -> TimeMachineForgotten:
    """Never suggest this recording again (kept through every recomputation) until restored."""
    row = _row(db, user, key)
    if row.state != "dismissed":
        row.state, row.dismissed_at = "dismissed", utcnow()
        db.flush()
    return row


def restore(db: Session, user: User, key: str) -> TimeMachineForgotten:
    """Undo a dismissal (the next recomputation drops it if it no longer qualifies)."""
    row = _row(db, user, key)
    if row.state == "dismissed":
        row.state, row.dismissed_at = ("surfaced" if row.surfaced_at else "candidate"), None
        db.flush()
    return row


def exclude(db: Session, user: User, key: str) -> TimeMachineExclusion:
    """Keep the recording out of Time Machine altogether (an exclusion, ``reason`` ``excluded``)."""
    row = _row(db, user, key)
    return rediscovery.add_exclusion(db, user, key, "excluded", title=row.title, artist=row.artist)


def out(row: TimeMachineForgotten) -> dict[str, Any]:
    """One row's state for the action routes."""
    return {"recording_key": row.recording_key, **_out(row)}


# --- the overview block, jobs and follow-ups ------------------------------------------------------------------------


def _overview(db: Session, user: User, sc: HistoryScope) -> dict[str, Any] | None:
    """``rediscovered``: recordings played again in the last 90 days after Time Machine showed them, and one featured
    forgotten favorite (certain ones only), chosen the same way all day."""
    since = utcnow() - timedelta(days=RECENTLY_REDISCOVERED_DAYS)
    recent, _ = _visible(db, sc, [r for r in _ordered(db, user, ("rediscovered",))
                                  if r.rediscovered_at is not None and r.rediscovered_at >= since])  # fmt: skip
    active, _ = _visible(db, sc, _ordered(db, user, ACTIVE))
    pool = [r for r in active if not r.uncertain][:FEATURED_POOL]
    featured = None
    if pool:
        pick = pool[zlib.crc32(f"{user.id}:{sc.today.isoformat()}".encode()) % len(pool)]
        surface(db, [pick])  # shown from now on
        entries = resolved(db, user, [pick])
        featured = entries[0] if entries else None
    recent_items = resolved(db, user, recent[:5])
    if not recent_items and featured is None:
        return None
    return {"recent": recent_items, "recent_total": len(recent), "featured": featured,
            "candidates": len(active)}  # fmt: skip


def _job(ctx: jobs.JobContext) -> dict[str, Any]:
    return compute(ctx.db, ctx.user, checkpoint=lambda **p: ctx.checkpoint(**p))


def _after_rebuild(db: Session, user: User) -> None:
    rediscovery.requeue(db, user, "forgotten")


def _register() -> None:
    from sonara.services.timemachine import aggregates, overview

    jobs.register("forgotten", _job)
    aggregates.after_rebuild.register("forgotten", _after_rebuild, order=50, timemachine=True)
    overview.register("rediscovered", _overview, order=60)


_register()
