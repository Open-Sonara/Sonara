"""Listening-era detection (decisions §9.1): windows over a person's history, their measured features, change
scores between them and the segmentation into proposed listening eras. **Owned by BE (eras).** ``eras.py`` runs it
as the ``eras`` job and stores the result.

**Windows.** Calendar quarters (the ``era_window`` preference: ``quarter``, ``half`` or ``year``) from the one
holding the first known listen to the one holding the last, each read from the rollups (``analytics.profile``):
shares of artists, effective genres, release decades, version types, release types (only where set), known
languages and moods (estimates), audio features (estimates), repeat share, discovery rate, intensity and artist
diversity. A window **qualifies** when Sonara covers all of it (``coverage.for_period`` state ``sufficient``; the
first and last windows are read from the first to the last known listen) and it has at least ``min_plays`` (30)
counted plays. A window that doesn't qualify ends the current era: no era spans a gap in the history.

**Segmentation.** Walking qualifying windows in order, each is compared with the era being built (its merged
profile): a weighted change score (``analytics.distance``: Jensen-Shannon for distributions, differences for
rates) of ``threshold`` (0.35) or more starts a new era, unless the window after it is close to the era again (a
one-window departure stays in the era). Eras need at least ``min_windows`` (2) windows.

**Titles** come only from measured features: the dominant genre ("Synthwave era"), else the dominant artist ("Daft
Punk era"), version type ("Nightcore era") or release decade ("1980s music era"), else "Varied listening" with its
years. Never moods (estimates), never anything about the person's life, feelings or personality.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.timemachine import analytics, coverage, history, registry
from sonara.services.timemachine.analytics import Catalog, Change, PeriodProfile
from sonara.services.timemachine.history import HistoryScope, month_end

logger = logging.getLogger("sonara.timemachine.eras")

VERSION = registry.ALGORITHM_VERSIONS["eras"]
WINDOW_MONTHS = {"quarter": 3, "half": 6, "year": 12}
MIN_WINDOWS = 2
MIN_PLAYS = 30
THRESHOLD = 0.35
MAX_WINDOWS = 480  # 40 years of quarters at most (longer histories use the most recent ones)
TITLE_MAX = 120
# The share a value needs to name an era (of the plays whose recording has that fact).
TITLE_SHARES = {"genres": 0.35, "artists": 0.2, "version_types": 0.3, "decades": 0.5}
MIN_TITLE_COVERAGE = 0.3
# What windows and eras are profiled on: every distribution but delivered quality (not an era signal; a raw read),
# plus audio features.
DIMENSIONS = (*(d for d in analytics.DISTRIBUTIONS if d != "quality"), "audio_features")

__all__ = [
    "MIN_PLAYS",
    "MIN_WINDOWS",
    "THRESHOLD",
    "VERSION",
    "WINDOW_MONTHS",
    "Analysis",
    "Params",
    "Segment",
    "Window",
    "analyze",
    "segment",
    "signals",
    "title_for",
    "windows_between",
]


@dataclass(frozen=True)
class Params:
    """How an analysis runs (stored with it, so results are reproducible)."""

    window: str = "quarter"
    min_windows: int = MIN_WINDOWS
    min_plays: int = MIN_PLAYS
    threshold: float = THRESHOLD

    @property
    def months(self) -> int:
        return WINDOW_MONTHS[self.window]

    def out(self) -> dict[str, Any]:
        return {"window": self.window, "min_windows": self.min_windows, "min_plays": self.min_plays,
                "threshold": self.threshold, "weights": dict(analytics.WEIGHTS), "algorithm_version": VERSION}  # fmt: skip


def windows_between(first: date, last: date, months: int) -> list[tuple[date, date]]:
    """Calendar windows of ``months`` months (aligned to the year: quarters start in January, April, July and
    October) from the one holding ``first`` to the one holding ``last``."""
    out: list[tuple[date, date]] = []
    start = date(first.year, (first.month - 1) // months * months + 1, 1)
    while start <= last:
        end_month = start.month + months - 1
        end = month_end(date(start.year + (end_month - 1) // 12, (end_month - 1) % 12 + 1, 1))
        out.append((start, end))
        start = end + timedelta(days=1)
    return out


@dataclass
class Window:
    """One calendar window (``start``…``end``) as read (``first``…``last``: clipped to the known history), whether
    it qualifies and why not (``reason``: ``few_plays`` or its coverage state), its profile and, once segmented, the
    change score against the era it was compared with."""

    start: date
    end: date
    first: date
    last: date
    plays: int = 0
    state: str = "none"
    qualifies: bool = False
    reason: str | None = None
    profile: PeriodProfile | None = None
    change: Change | None = None
    departure: bool = (
        False  # kept in its era although it differed (the next window was close to the era again)
    )

    def out(self, catalog: Catalog | None = None) -> dict[str, Any]:
        top: dict[str, Any] = {}
        if self.profile is not None:
            for dimension in ("genres", "artists"):
                dist = self.profile.distributions.get(dimension)
                if dist is not None and dist.total:
                    key, plays, share = dist.top(1)[0]
                    if catalog is not None and key not in dist.labels:
                        dist.labels.update(catalog.labels(dimension, [key]))
                    top[dimension] = {"key": key, "label": dist.labels.get(key), "plays": plays,
                                      "share": round(share, 4)}  # fmt: skip
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "first": self.first.isoformat(),
                "last": self.last.isoformat(), "plays": self.plays, "state": self.state, "qualifies": self.qualifies,
                "reason": self.reason, "departure": self.departure,
                "change": self.change.out(top=3) if self.change is not None else None, "top": top,
                "scalars": self.profile.scalars() if self.profile is not None else None}  # fmt: skip


@dataclass
class Segment:
    """Consecutive qualifying windows that make one era (when there are at least ``min_windows``), their merged
    profile and the change that started it (None after a gap or at the start of the history)."""

    windows: list[Window]
    profile: PeriodProfile
    change: Change | None = None

    @property
    def start(self) -> date:
        return self.windows[0].first

    @property
    def end(self) -> date:
        return self.windows[-1].last


@dataclass
class Analysis:
    """What one analysis found: every window, the segments (eras are those with enough windows), the first and last
    known listen and the data version it read."""

    params: Params
    windows: list[Window] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    first_day: date | None = None
    last_day: date | None = None
    data_version: int = 0

    def eras(self) -> list[Segment]:
        return [s for s in self.segments if len(s.windows) >= self.params.min_windows]


Checkpoint = Callable[..., None]


def _read_windows(db: Session, user: User, sc: HistoryScope, params: Params, catalog: Catalog,
                  first_day: date, last_day: date, checkpoint: Checkpoint | None) -> list[Window]:  # fmt: skip
    spans = windows_between(first_day, last_day, params.months)[-MAX_WINDOWS:]
    seen: set[str] = set()
    out: list[Window] = []
    for i, (start, end) in enumerate(spans):
        first, last = max(start, first_day), min(end, last_day)
        w = Window(start, end, first, last)
        cov = coverage.for_period(db, sc, analytics.range_period(first, last))
        w.state = str(cov["state"])
        w.plays = int((cov.get("counts") or {}).get("plays") or 0)
        enough = w.plays >= params.min_plays
        w.qualifies = w.state == "sufficient" and enough
        if not w.qualifies:
            few = w.state == "sufficient" or (w.state == "partial" and w.plays < registry.MIN_PLAYS)
            w.reason = "few_plays" if few else w.state
        if w.plays:
            # Every window with plays is read, so first known listens stay exact for the windows after it.
            w.profile = analytics.profile(
                db, user, sc, first, last, dimensions=DIMENSIONS, catalog=catalog, seen=seen, cov=cov, top=3
            )
            seen.update(w.profile.rows)
        out.append(w)
        if checkpoint is not None:
            checkpoint(windows=i + 1, total=len(spans))
    return out


def segment(windows: Sequence[Window], params: Params) -> list[Segment]:
    """Split qualifying windows into segments (see the module docstring). Sets each window's ``change`` (against
    the era it was compared with) and ``departure``."""
    segments: list[Segment] = []
    current: list[Window] = []
    running: PeriodProfile | None = None
    opened_by: Change | None = None

    def close() -> None:
        if current and running is not None:
            segments.append(Segment(list(current), running, opened_by))

    for i, w in enumerate(windows):
        if not w.qualifies or w.profile is None:
            close()
            current, running, opened_by = [], None, None
            continue
        if running is None:
            current, running = [w], w.profile
            continue
        change = analytics.distance(running, w.profile)
        w.change = change
        if change.score < params.threshold:
            current.append(w)
            running = analytics.merge([running, w.profile])
            continue
        following = windows[i + 1] if i + 1 < len(windows) else None
        if (following is not None and following.qualifies and following.profile is not None
                and analytics.distance(running, following.profile).score < params.threshold):  # fmt: skip
            w.departure = True
            current.append(w)
            running = analytics.merge([running, w.profile])
            continue
        close()
        current, running, opened_by = [w], w.profile, change
    close()
    return segments


def analyze(db: Session, user: User, sc: HistoryScope, params: Params, *,
            checkpoint: Checkpoint | None = None) -> Analysis:  # fmt: skip
    """Read the person's windows and segment them (nothing is stored here). ``checkpoint(windows=, total=)`` runs
    after each window (a job's ``ctx.checkpoint``: it commits and may stop the job)."""
    result = Analysis(params=params, data_version=sc.data_version)
    bounds = history.first_last(db, sc)
    if bounds is None:
        return result
    first_day, last_day = bounds[0], min(bounds[1], sc.today)
    result.first_day, result.last_day = first_day, last_day
    catalog = Catalog(db)
    result.windows = _read_windows(db, user, sc, params, catalog, first_day, last_day, checkpoint)
    result.segments = segment(result.windows, params)
    for seg in result.segments:
        analytics.label(seg.profile, catalog, top=5)
    return result


# --- titles and signals ---------------------------------------------------------------------------------------------


def _dominant(prof: PeriodProfile, dimension: str) -> tuple[str, str, float] | None:
    """``(key, label, share)`` of the dimension's top value when it's named and known for enough of the plays."""
    dist = prof.distributions.get(dimension)
    if dist is None or not dist.total or (dist.coverage or 0) < MIN_TITLE_COVERAGE:
        return None
    candidates = [
        (k, s) for k, _, s in dist.top(3) if not (dimension == "version_types" and k == analytics.NO_VERSION)
    ]
    if not candidates:
        return None
    key, share = candidates[0]
    name = dist.labels.get(key)
    if not name or share < TITLE_SHARES[dimension]:
        return None
    return key, name, share


def years(first: date, last: date) -> str:
    """The years an era spans, for titles: 2016, or 2016 and 2019 joined by an en dash."""
    return str(first.year) if first.year == last.year else f"{first.year}–{last.year}"  # noqa: RUF001 - dashes are intentional


def title_for(prof: PeriodProfile, first: date, last: date) -> tuple[str, dict[str, Any] | None]:
    """A plain title from the dominant measured feature and what it rests on (``{signal, key, label, share}``), or
    "Varied listening" with the years when nothing dominates."""
    for dimension, signal, form in (("genres", "genres", "{} era"), ("artists", "top_artists", "{} era"),
                                    ("version_types", "version_types", "{} era"),
                                    ("decades", "release_decades", "{} music era")):  # fmt: skip
        found = _dominant(prof, dimension)
        if found is not None:
            key, name, share = found
            title = form.format(name.strip()[: TITLE_MAX - 20])
            return title, {"signal": signal, "key": key, "label": name, "share": round(share, 4)}
    return f"Varied listening, {years(first, last)}", None


def _items(prof: PeriodProfile, dimension: str, n: int = 5) -> dict[str, Any]:
    dist = prof.distributions.get(dimension)
    if dist is None:
        return {"basis": analytics.BASIS.get(dimension, "measured"), "coverage": None, "items": []}
    return {"basis": dist.basis, "coverage": dist.coverage,
            "items": [{"key": k, "label": dist.labels.get(k), "plays": v, "share": round(s, 4)}
                      for k, v, s in dist.top(n)]}  # fmt: skip


def _pct(share: float) -> str:
    return f"{round(share * 100)}%"


def summary(prof: PeriodProfile, basis: dict[str, Any] | None) -> list[dict[str, str]]:
    """Plain measured statements about an era (shown as a generated summary, never as the person's note)."""
    out = [{"signal": "plays", "basis": "measured",
            "text": f"{prof.plays:,} plays on {prof.active_days:,} days"}]  # fmt: skip
    for dimension, signal, form in (("genres", "genres", "Top genre: {} ({})"),
                                    ("artists", "top_artists", "Top artist: {} ({})"),
                                    ("decades", "release_decades", "Most played releases: the {} ({})"),
                                    ("version_types", "version_types", "Top version type: {} ({})")):  # fmt: skip
        dist = prof.distributions.get(dimension)
        if dist is None or not dist.total:
            continue
        key, _, share = next(((k, v, s) for k, v, s in dist.top(3)
                              if not (dimension == "version_types" and k == analytics.NO_VERSION)),
                             (None, 0, 0.0))  # fmt: skip
        if key is None or not dist.labels.get(key):
            continue
        out.append(
            {"signal": signal, "basis": "measured", "text": form.format(dist.labels[key], _pct(share))}
        )
    if prof.discovery_rate is not None:
        out.append({"signal": "discovery_rate", "basis": "measured",
                    "text": f"{_pct(prof.discovery_rate)} of plays were first known listens"})  # fmt: skip
    return out


def signals(seg: Segment, params: Params, title_basis: dict[str, Any] | None) -> dict[str, Any]:
    """What an era rests on (stored with it): its measured features, the estimates labeled, the change that started
    it and the basis of its title."""
    prof = seg.profile
    scalars = prof.scalars()
    return {
        "window": params.window, "windows": len(seg.windows),
        "departures": sum(1 for w in seg.windows if w.departure),
        "plays": prof.plays, "active_days": prof.active_days, "covered_days": prof.covered_days,
        "listened_ms": prof.listened_ms, "unknown_duration": prof.unknown_duration, "hidden": prof.hidden,
        "unmatched_plays": prof.unmatched_plays, "library_plays": prof.library_plays,
        "top_artists": _items(prof, "artists"), "genres": _items(prof, "genres"),
        "release_decades": _items(prof, "decades"), "version_types": _items(prof, "version_types"),
        "release_types": _items(prof, "release_types"), "languages": _items(prof, "languages"),
        "moods": _items(prof, "moods"),
        "audio_features": prof.features.out() if prof.features is not None else None,
        "repeat_share": scalars["repeat_share"], "discovery_rate": scalars["discovery_rate"],
        "intensity": scalars["intensity"], "artist_diversity": scalars["artist_diversity"],
        "change": seg.change.out(top=4) if seg.change is not None else None,
        "title_basis": title_basis, "summary": summary(prof, title_basis),
        "estimated": sorted(analytics.ESTIMATED),
    }  # fmt: skip


def span_signals(db: Session, user: User, sc: HistoryScope, first: date, last: date, params: Params
                 ) -> tuple[dict[str, Any], tuple[str, dict[str, Any] | None]]:  # fmt: skip
    """Signals and a generated title for any span (an era the person created, merged, split or re-dated): one
    profile over the span, no change score."""
    catalog = Catalog(db)
    prof = analytics.profile(db, user, sc, first, last, dimensions=DIMENSIONS, catalog=catalog, top=5)
    windows = (
        windows_between(first, min(last, sc.today), params.months) if first <= min(last, sc.today) else []
    )
    seg = Segment([Window(a, b, max(a, first), min(b, last)) for a, b in windows] or [Window(first, last, first, last)],
                  prof)  # fmt: skip
    title = title_for(prof, first, last)
    out = signals(seg, params, title[1])
    out["windows"] = len(windows)
    return out, title
