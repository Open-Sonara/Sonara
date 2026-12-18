"""Statistics of a period and the timeline (decisions §5.5), built only on the history reads (``history.py``): never
``statistics.overview`` or Rewind's ``build`` per period, never a raw scan of a person's whole history.

:func:`period_statistics`: totals (plays, listening time from known durations, unknown durations, active days,
distinct recordings, artists and albums), the top recordings (resolved through ``items.resolve``), artists, albums and
genres, the count of first known listens, the busiest day (by listening time) and the period's coverage.

:func:`timeline`: buckets for a zoom level (``year``: months plus a heatmap of days; ``month``: days; ``day``: hours
from raw events), each with plays, listening time and a bucket state (``registry.BUCKET_STATES``: ``activity``,
``silent`` with the sources that recorded nothing, ``no_data`` outside every source's span, ``paused``,
``excluded``, ``aggregate_only``), plus markers from :func:`register_marker` (the foundation adds the person's own
playlist revisions and, with ``vault.use``, recovery point dates; BE adds listening eras, BP life chapters, BR
milestones).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Album, Artist, Genre, Playlist, User, VaultRecoveryPoint, VaultRevision
from sonara.services.timemachine import coverage, history, items, registry
from sonara.services.timemachine.history import HistoryScope, month_end, months_between
from sonara.services.timemachine.periods import Period

logger = logging.getLogger("sonara.timemachine.stats")

Zoom = Literal["year", "month", "day"]
MAX_MONTH_BUCKETS = 480  # 40 years of months
MAX_DAY_BUCKETS = 731
MAX_HOUR_DAYS = 7

__all__ = [
    "MAX_DAY_BUCKETS",
    "MAX_HOUR_DAYS",
    "MAX_MONTH_BUCKETS",
    "Marker",
    "period_statistics",
    "register_marker",
    "timeline",
]


# --- period statistics ----------------------------------------------------------------------------------------------


def _names(db: Session, model: Any, column: Any, ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return {row[0]: row[1] for row in db.execute(select(model.id, column).where(in_values(model.id, ids)))}


def _entities(db: Session, ranked: history.Ranked, model: Any, column: Any) -> list[dict[str, Any]]:
    names = _names(db, model, column, [e.id for e in ranked.items])
    return [{"id": str(e.id), "name": names.get(e.id), "plays": e.plays, "listened_ms": e.listened_ms,
             "recordings": e.recordings, "share": e.share} for e in ranked.items]  # fmt: skip


def period_statistics(db: Session, user: User, sc: HistoryScope, period: Period, *, top: int = 10
                      ) -> dict[str, Any]:  # fmt: skip
    """Statistics of ``period`` for the person of ``sc`` (``user`` is the same person: restrictions and track
    details). Days after today aren't read."""
    top = max(1, min(top, 100))
    first, last = period.start_day, min(period.end_day, sc.today)
    cov = coverage.for_period(db, sc, period)
    out: dict[str, Any] = {"period": period.out(), "coverage": cov}
    if last < first:
        out.update(totals=_empty_totals(), top={"recordings": [], "artists": [], "albums": [], "genres": []},
                   discoveries=0, busiest_day=None, hidden=0, warnings=cov["warnings"])  # fmt: skip
        return out
    days = history.days(db, sc, first, last)
    per_day: dict[date, history.Counts] = {}
    totals = _empty_totals()
    for d in days:
        for name in ("events", "plays", "listened_ms", "unknown_duration", "day_precision", "unmatched"):
            totals[name] += getattr(d, name)
        per_day.setdefault(d.day, history.Counts()).add(d.counts())
    totals["active_days"] = sum(1 for c in per_day.values() if c.plays)
    started = history.recordings(
        db, sc, first, last, played_only=False
    )  # skipped ones have listening time too
    rows = [r for r in started if r.plays > 0]
    totals["recordings"] = len(rows)
    totals["unmatched_plays"] = sum(r.plays for r in rows if r.track_id is None)
    split = history.visible_rows(db, sc, started)
    artists = history.artists(db, sc, first, last, limit=top, rows=split)
    albums = history.albums(db, sc, first, last, limit=top, rows=split)
    genres = history.genres(db, sc, first, last, limit=top, rows=split)
    totals["artists"], totals["albums"] = artists.total, albums.total
    resolved = items.resolve(db, user, [
        items.Row(r.key, evidence={"kinds": ["played"], "plays": r.plays, "listened_ms": r.listened_ms},
                  title=r.title, artist=r.artist, album=r.album)
        for r in rows[: top + 20]  # a few spare for hidden ones
    ])  # fmt: skip
    out["discoveries"] = _discoveries(db, sc, rows, first)
    busiest = history.busiest(per_day)
    out["busiest_day"] = (
        {
            "day": busiest.isoformat(),
            "plays": per_day[busiest].plays,
            "listened_ms": per_day[busiest].listened_ms,
        }
        if busiest is not None
        else None
    )
    out["totals"] = totals
    out["top"] = {"recordings": [i.out() for i in resolved.items[:top]], "artists": _entities(db, artists, Artist,
                  Artist.name), "albums": _entities(db, albums, Album, Album.title),
                  "genres": _entities(db, genres, Genre, Genre.name), "genre_diversity": genres.diversity}  # fmt: skip
    out["hidden"] = artists.hidden
    out["warnings"] = cov["warnings"] + ([registry.warning("restricted_hidden")] if artists.hidden else [])
    return out


def _empty_totals() -> dict[str, int]:
    return {"events": 0, "plays": 0, "listened_ms": 0, "unknown_duration": 0, "day_precision": 0, "unmatched": 0,
            "active_days": 0, "recordings": 0, "artists": 0, "albums": 0, "unmatched_plays": 0}  # fmt: skip


def _discoveries(db: Session, sc: HistoryScope, rows: list[history.RecordingRow], first: date) -> int:
    """Recordings of the period with no counted play on an earlier local day (all history, the person's sources):
    their first known listen is in the period."""
    played = [r.key for r in rows if r.plays > 0]
    if not played:
        return 0
    return len(played) - len(history.played_before(db, sc, played, first))


# --- timeline -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Marker:
    """A point or span on the timeline: ``kind`` (``playlist_revision``, ``recovery_point``, ``era``, ``chapter``,
    ``milestone``…), ``day`` (and ``end_day`` for spans), a plain ``label``, an optional ``id`` and ``count``."""

    kind: str
    day: date
    label: str
    end_day: date | None = None
    id: str | None = None
    count: int | None = None

    def out(self) -> dict[str, Any]:
        return {"kind": self.kind, "day": self.day.isoformat(), "end_day": self.end_day.isoformat()
                if self.end_day else None, "label": self.label, "id": self.id, "count": self.count}  # fmt: skip


MarkerSource = Callable[[Session, User, HistoryScope, date, date], list[Marker]]
_markers: dict[str, tuple[int, MarkerSource]] = {}


def register_marker(name: str, fn: MarkerSource, *, order: int = 100) -> None:
    """Add timeline markers: ``fn(db, user, scope, first_day, last_day)`` returns the person's own :class:`Marker` s
    in that range (BE eras, BP chapters, BR milestones). One that fails is left out (logged)."""
    _markers[name] = (order, fn)


def _marker_list(db: Session, user: User, sc: HistoryScope, first: date, last: date,
                 only: set[str] | None) -> list[dict[str, Any]]:  # fmt: skip
    from sonara.services.timemachine import jobs

    jobs.load_modules()
    found: list[Marker] = []
    for name, (_, fn) in sorted(_markers.items(), key=lambda item: (item[1][0], item[0])):
        if only is not None and name not in only:
            continue
        try:
            with db.begin_nested():
                found.extend(fn(db, user, sc, first, last))
        except Exception:
            logger.exception("time machine timeline markers %s failed", name)
    found.sort(key=lambda m: (m.day, m.kind, m.label))
    return [m.out() for m in found]


def _local_bounds(sc: HistoryScope, first: date, last: date) -> tuple[datetime, datetime]:
    zone = ZoneInfo(sc.tz)
    start = datetime.combine(first, time.min, tzinfo=zone).astimezone(UTC)
    return start, datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)


def _playlist_revisions(db: Session, user: User, sc: HistoryScope, first: date, last: date) -> list[Marker]:
    """Days the person's own playlists changed (a Vault revision keeps the state that was replaced then)."""
    lo, hi = _local_bounds(sc, first, last)
    day = func.date(func.timezone(sc.tz, VaultRevision.created_at))
    stmt = (select(day, Playlist.id, Playlist.name, func.count())
            .join(Playlist, Playlist.id == cast(VaultRevision.entity_id, PGUUID(as_uuid=True)))
            .where(VaultRevision.entity_type == "playlist", Playlist.owner_id == user.id,
                   VaultRevision.created_at >= lo, VaultRevision.created_at < hi)
            .group_by(day, Playlist.id, Playlist.name))  # fmt: skip
    return [Marker("playlist_revision", d, f"{name} changed", id=str(pid), count=int(n))
            for d, pid, name, n in db.execute(stmt)]  # fmt: skip


def _recovery_points(db: Session, user: User, sc: HistoryScope, first: date, last: date) -> list[Marker]:
    """Days with complete recovery points (people with ``vault.use``): dates and counts only."""
    if not user.has_permission("vault.use"):
        return []
    lo, hi = _local_bounds(sc, first, last)
    day = func.date(func.timezone(sc.tz, VaultRecoveryPoint.created_at))
    stmt = (select(day, func.count()).where(VaultRecoveryPoint.status == "complete",
                                            VaultRecoveryPoint.created_at >= lo, VaultRecoveryPoint.created_at < hi)
            .group_by(day))  # fmt: skip
    return [Marker("recovery_point", d, "Recovery point" if n == 1 else f"{n} recovery points", count=int(n))
            for d, n in db.execute(stmt)]  # fmt: skip


register_marker("playlist_revisions", _playlist_revisions, order=50)
register_marker("recovery_points", _recovery_points, order=60)


def _validate(zoom: str, first: date, last: date) -> None:
    if zoom not in ("year", "month", "day"):
        raise ValidationFailed({"zoom": ["must be year, month or day"]})
    if last < first:
        raise ValidationFailed({"end": ["must be on or after the start"]})
    if zoom == "year" and len(months_between(first, last)) > MAX_MONTH_BUCKETS:
        raise ValidationFailed({"end": [f"a year view shows at most {MAX_MONTH_BUCKETS // 12} years"]})
    if zoom == "month" and (last - first).days + 1 > MAX_DAY_BUCKETS:
        raise ValidationFailed({"end": [f"a month view shows at most {MAX_DAY_BUCKETS} days"]})
    if zoom == "day" and (last - first).days + 1 > MAX_HOUR_DAYS:
        raise ValidationFailed({"end": [f"a day view shows at most {MAX_HOUR_DAYS} days"]})


@dataclass
class _Context:
    spans: list[tuple[date, date, str]]  # allowed sources: first, last, name
    left_out: list[tuple[date, date]]  # sources the person left out
    pauses: list[tuple[date, date]]
    aggregates: list[tuple[date, date]]


def _context(db: Session, sc: HistoryScope) -> _Context:
    srcs = coverage.spans(db, sc)
    spans = [(date.fromisoformat(s["first_day"]), date.fromisoformat(s["last_day"]), str(s["name"]))
             for s in srcs if s["included"]]  # fmt: skip
    if not srcs:
        bounds = history.first_last(db, sc)
        spans = [(bounds[0], bounds[1], "Sonara")] if bounds is not None else []
    left_out = [(date.fromisoformat(s["first_day"]), date.fromisoformat(s["last_day"]))
                for s in srcs if not s["included"]]  # fmt: skip
    zone = ZoneInfo(sc.tz)
    pauses = []
    for p in coverage.pauses(db, sc):
        a = datetime.fromisoformat(p["from"]).astimezone(zone).date()
        b = datetime.fromisoformat(p["to"]).astimezone(zone).date() if p.get("to") else sc.today
        pauses.append((a, b))
    aggregates = [(s["first_played"].astimezone(UTC).date(), s["last_played"].astimezone(UTC).date())
                  for s in history.aggregates_only(db, sc).sources
                  if s.get("first_played") is not None and s.get("last_played") is not None]  # fmt: skip
    return _Context(spans, left_out, pauses, aggregates)


def _overlaps(items_: list[tuple[date, date]], first: date, last: date) -> bool:
    return any(a <= last and b >= first for a, b in items_)


def _state(sc: HistoryScope, ctx: _Context, first: date, last: date, events: int) -> tuple[str, list[str]]:
    """A bucket's state and, for ``silent``, the sources that recorded nothing then."""
    if events:
        return "activity", []
    if sc.exclusions.covers(first, last):
        return "excluded", []
    if _overlaps(ctx.pauses, first, last):
        return "paused", []
    covering = sorted({name for a, b, name in ctx.spans if a <= last and b >= first})
    if covering:
        return "silent", covering
    if _overlaps(ctx.left_out, first, last):
        return "excluded", []
    if _overlaps(ctx.aggregates, first, last):
        return "aggregate_only", []
    return "no_data", []


def _bucket(sc: HistoryScope, ctx: _Context, first: date, last: date, label: str, totals: history.DayTotals | None
            ) -> dict[str, Any]:  # fmt: skip
    events = totals.events if totals is not None else 0
    state, silent = _state(sc, ctx, first, last, events)
    return {"start": first.isoformat(), "end": last.isoformat(), "label": label,
            "plays": totals.plays if totals else 0, "events": events,
            "listened_ms": totals.listened_ms if totals else 0,
            "unknown_duration": totals.unknown_duration if totals else 0, "state": state,
            "silent_sources": silent}  # fmt: skip


def timeline(
    db: Session,
    user: User,
    sc: HistoryScope,
    zoom: Zoom,
    first: date,
    last: date,
    *,
    markers: set[str] | None = None,
) -> dict[str, Any]:
    """Buckets from ``first`` to ``last`` (local days) at ``zoom`` with states and markers (``markers``: only these
    registered sources; default all). ``year`` adds ``heatmap`` (plays per day). Raises ValidationFailed for
    unknown zooms or ranges too long for the zoom."""
    _validate(zoom, first, last)
    ctx = _context(db, sc)
    out: dict[str, Any] = {"zoom": zoom, "start": first.isoformat(), "end": last.isoformat(), "tz": sc.tz,
                           "data_version": sc.data_version}  # fmt: skip
    read_last = min(last, sc.today)
    if zoom in ("year", "month"):
        days = history.days(db, sc, first, read_last) if first <= read_last else []
        per_day: dict[date, history.DayTotals] = {}
        for d in days:
            slot = per_day.setdefault(d.day, history.DayTotals(d.day, "all"))
            slot.add({n: getattr(d, n) for n in history.COUNT_NAMES})
        if zoom == "year":
            per_month: dict[date, history.DayTotals] = {}
            for d in per_day.values():
                month = d.day.replace(day=1)
                slot = per_month.setdefault(month, history.DayTotals(month, "all"))
                slot.add({n: getattr(d, n) for n in history.COUNT_NAMES})
            out["buckets"] = [_bucket(sc, ctx, max(m, first), min(month_end(m), last), m.strftime("%B %Y"),
                                      per_month.get(m)) for m in months_between(first, last)]  # fmt: skip
            out["heatmap"] = [
                {"day": d.isoformat(), "plays": t.plays} for d, t in sorted(per_day.items()) if t.plays
            ]
        else:
            out["buckets"] = [_bucket(sc, ctx, d, d, f"{d.day} {d.strftime('%B %Y')}", per_day.get(d))
                              for d in (first + timedelta(days=i) for i in range((last - first).days + 1))]  # fmt: skip
    else:
        hours: dict[tuple[date, int], history.DayTotals] = {}
        undated: dict[date, int] = {}
        for e in history.day_events(db, sc, first, read_last) if first <= read_last else iter(()):
            if e.time_precision == "day":
                undated[e.local_day] = undated.get(e.local_day, 0) + (1 if e.counted else 0)
                continue
            hour = e.started_at.astimezone(ZoneInfo(sc.tz)).hour
            slot = hours.setdefault((e.local_day, hour), history.DayTotals(e.local_day, "all"))
            slot.add({"events": 1, "plays": int(e.counted), "listened_ms": e.played_ms,
                      "unknown_duration": int(not e.duration_known)})  # fmt: skip
        buckets = []
        for i in range((last - first).days + 1):
            day = first + timedelta(days=i)
            for hour in range(24):
                b = _bucket(sc, ctx, day, day, f"{hour:02d}:00", hours.get((day, hour)))
                b["hour"] = hour
                buckets.append(b)
        out["buckets"] = buckets
        out["day_precision"] = [{"day": d.isoformat(), "plays": n} for d, n in sorted(undated.items())]
    out["markers"] = _marker_list(db, user, sc, first, last, markers)
    states = {b["state"] for b in out["buckets"]}
    cov_warnings = []
    if "paused" in states:
        cov_warnings.append(registry.warning("history_paused"))
    if "aggregate_only" in states:
        cov_warnings.append(registry.warning("aggregate_only_tracks"))
    if ctx.left_out:
        cov_warnings.append(registry.warning("imported_excluded"))
    out["warnings"] = cov_warnings
    return out
