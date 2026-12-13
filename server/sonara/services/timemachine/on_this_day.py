"""On This Day (decisions §6.1). **Built by BM (mixes).**

For a local date D (the person's time zone) and every earlier year since their first known listen: what they played
on that date (grouped by recording, with counts), then what they played within ``window`` days of it (labeled
``nearby``, never mixed with the exact ones), the albums whose first known listen was that day (from the recording
rollups: ``history.played_before``), the artists first known that day (stored ``first_artist`` milestones, none until
Milestones is available), the reconstructed sessions that started that day, their own playlists created or changed
that day (a Vault revision they made marks a change, TI1) and the favorites they added that day (only favorites whose
date is known). Exclusions and library restrictions apply; years without any of these are left out (never "nothing
happened").

**Leap days.** On 29 February, years without one use 28 February (``mapped_from_leap_day``). On 28 February of a
year without a 29 February, earlier leap years' 29 February is shown as nearby even with a window of 0, so those plays
are never out of reach for three years.

Reads are bounded: per year the date (and its window) from the day reads, and one session read; the rest are indexed
lookups. The overview block reads only the plays.
"""

from __future__ import annotations

import calendar
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import Album, Artist, Favorite, Playlist, Track, User, VaultRevision
from sonara.services import restrictions
from sonara.services.timemachine import (
    coverage,
    history,
    identity,
    items,
    overview,
    preferences,
    registry,
    sessions,
    shares,
)
from sonara.services.timemachine.history import HistoryScope, RecordingRow

__all__ = ["EXACT_ITEMS", "FEATURED", "NEARBY_ITEMS", "candidates", "collect", "target_day"]

EXACT_ITEMS = 50  # recordings listed per year (the counts cover all of them)
NEARBY_ITEMS = 20
FEATURED = 5


def target_day(day: date, year: int) -> tuple[date, bool]:
    """``day`` in ``year``: 29 February becomes 28 February in a year without one (``True``: mapped)."""
    try:
        return day.replace(year=year), False
    except ValueError:
        return date(year, 2, 28), True


def _local_bounds(first: date, last: date, tz: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(tz)
    return (datetime.combine(first, time.min, tzinfo=zone).astimezone(UTC),
            datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC))  # fmt: skip


@dataclass
class _Year:
    year: int
    on: date
    mapped: bool
    exact: dict[str, RecordingRow]
    nearby: dict[str, RecordingRow]
    nearby_days: list[tuple[date, date]]
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def has_plays(self) -> bool:
        return any(r.plays for r in self.exact.values()) or any(r.plays for r in self.nearby.values())


def _nearby_spans(day: date, year: int, target: date, window: int) -> list[tuple[date, date]]:
    spans = []
    if window:
        spans = [(target - timedelta(days=window), target - timedelta(days=1)),
                 (target + timedelta(days=1), target + timedelta(days=window))]  # fmt: skip
    if (window == 0 and day.month == 2 and day.day == 28 and not calendar.isleap(day.year)
            and calendar.isleap(year)):  # fmt: skip
        spans.append((date(year, 2, 29), date(year, 2, 29)))
    return spans


def _merged(rows: Sequence[RecordingRow]) -> dict[str, RecordingRow]:
    out: dict[str, RecordingRow] = {}
    for row in rows:
        if row.key in out:
            out[row.key].merge(row)
        else:
            out[row.key] = replace(row)
    return out


def _years(db: Session, sc: HistoryScope, day: date, window: int) -> tuple[list[_Year], date | None]:
    """Every earlier year since the first known listen, newest first, with its plays (years without any included)."""
    bounds = history.first_last(db, sc)
    if bounds is None:
        return [], None
    first_known = bounds[0]
    out = []
    for year in range(day.year - 1, first_known.year - 1, -1):
        target, mapped = target_day(day, year)
        spans = _nearby_spans(day, year, target, window)
        if max([target, *(b for _, b in spans)]) < first_known:
            break
        exact = {r.key: r for r in history.recordings(db, sc, target, target)}
        nearby = _merged([r for a, b in spans for r in history.recordings(db, sc, a, b)])
        out.append(_Year(year, target, mapped, exact, nearby, spans))
    return out, first_known


# --- what else happened that day ------------------------------------------------------------------------------------


def _favorites(db: Session, user: User, sc: HistoryScope, years: list[_Year]) -> None:
    """Favorites added on each year's date (only those whose date is known)."""
    days = [y for y in years if not sc.exclusions.excludes_day(y.on)]
    if not days:
        return
    ranges = [and_(Favorite.created_at >= a, Favorite.created_at < b)
              for a, b in (_local_bounds(y.on, y.on, sc.tz) for y in days)]  # fmt: skip
    rows = list(db.execute(select(Favorite.entity_type, Favorite.entity_id, Favorite.created_at).where(
        Favorite.user_id == user.id, Favorite.date_known.is_(True), Favorite.entity_type.in_(("track", "album", "artist")),
        or_(*ranges)).order_by(Favorite.created_at, Favorite.entity_id)))  # fmt: skip
    if not rows:
        return
    zone = ZoneInfo(sc.tz)
    by_day = {y.on: y for y in days}
    albums = [r.entity_id for r in rows if r.entity_type == "album"]
    artists = [r.entity_id for r in rows if r.entity_type == "artist"]
    with restrictions.scoped(db, user):
        album_names = {a.id: (a.title, a.album_artist.name) for a in db.scalars(
            select(Album).where(in_values(Album.id, albums)))} if albums else {}  # fmt: skip
        artist_names = {a.id: a.name for a in db.scalars(select(Artist).where(in_values(Artist.id, artists)))
                        } if artists else {}  # fmt: skip
    for r in rows:
        y = by_day.get(r.created_at.astimezone(zone).date())
        if y is None:
            continue
        fav = y.extras.setdefault("favorites", {"tracks": [], "albums": [], "artists": []})
        if r.entity_type == "track":
            key = f"t:{r.entity_id}"
            if not sc.exclusions.excludes_key(key):
                fav["tracks"].append(key)
        elif r.entity_type == "album" and r.entity_id in album_names:
            title, artist = album_names[r.entity_id]
            fav["albums"].append({"id": str(r.entity_id), "title": title, "artist": artist})
        elif r.entity_type == "artist" and r.entity_id in artist_names:
            fav["artists"].append({"id": str(r.entity_id), "name": artist_names[r.entity_id]})


def _playlists(db: Session, user: User, sc: HistoryScope, years: list[_Year]) -> None:
    """The person's own playlists created on each year's date, or changed by them that day (a revision they made:
    it keeps the state the change replaced, TI1)."""
    days = [y for y in years if not sc.exclusions.excludes_day(y.on)]
    if not days:
        return
    zone = ZoneInfo(sc.tz)
    by_day = {y.on: y for y in days}
    bounds = [_local_bounds(y.on, y.on, sc.tz) for y in days]
    found: dict[date, dict[uuid.UUID, dict[str, Any]]] = defaultdict(dict)
    created = db.execute(select(Playlist.id, Playlist.name, Playlist.created_at).where(
        Playlist.owner_id == user.id, or_(*[and_(Playlist.created_at >= a, Playlist.created_at < b)
                                            for a, b in bounds]))).all()  # fmt: skip
    for pid, name, at in created:
        found[at.astimezone(zone).date()][pid] = {"id": str(pid), "name": name, "created": True, "changes": 0}
    changed = db.execute(select(VaultRevision.entity_id, VaultRevision.created_at).where(
        VaultRevision.owner_id == user.id, VaultRevision.entity_type == "playlist", VaultRevision.source == "user",
        VaultRevision.actor_id == user.id,
        or_(*[and_(VaultRevision.created_at >= a, VaultRevision.created_at < b) for a, b in bounds]))).all()  # fmt: skip
    parsed: list[tuple[uuid.UUID, datetime]] = []
    for entity_id, at in changed:
        try:
            parsed.append((uuid.UUID(entity_id), at))
        except ValueError:
            continue
    ids = list({pid for pid, _ in parsed})
    names = dict(db.execute(select(Playlist.id, Playlist.name).where(
        Playlist.owner_id == user.id, in_values(Playlist.id, ids))).all()) if ids else {}  # fmt: skip
    for pid, at in parsed:
        if pid not in names:
            continue
        entry = found[at.astimezone(zone).date()].setdefault(
            pid, {"id": str(pid), "name": names[pid], "created": False, "changes": 0}
        )
        entry["changes"] += 1
    for day_, entries in found.items():
        if day_ in by_day:
            by_day[day_].extras["playlists"] = sorted(
                entries.values(), key=lambda e: (e["name"].lower(), e["id"])
            )


def _first_artists(db: Session, user: User, years: list[_Year]) -> None:
    """Artists first known on each year's date (stored ``first_artist`` milestones: none until the milestones were
    computed)."""
    from sonara.services.timemachine import milestones

    found: dict[date, list[Any]] = {}
    for y in years:
        rows = milestones.list_milestones(db, user, first=y.on, last=y.on, kinds=["first_artist"])
        if rows:
            found[y.on] = rows
    ids = [m.subject_id for rows in found.values() for m in rows if m.subject_id is not None]
    with restrictions.scoped(db, user):
        visible = (
            {a.id: a.name for a in db.scalars(select(Artist).where(in_values(Artist.id, ids)))} if ids else {}
        )
    for y in years:
        out = [{"milestone_id": str(m.id), "artist_id": str(m.subject_id), "name": visible[m.subject_id],
                "precision": m.precision} for m in found.get(y.on, []) if m.subject_id in visible]  # fmt: skip
        if out:
            y.extras["artists"] = out


def _first_albums(db: Session, user: User, sc: HistoryScope, years: list[_Year]) -> None:
    """Albums whose first known listen was on the year's date: an album of a recording played that day none of whose
    recordings was played before (the recording rollups answer ``played_before``)."""
    track_ids = list(
        {r.track_id for y in years for r in y.exact.values() if r.track_id is not None and r.plays}
    )
    if not track_ids:
        return
    table = Track.__table__
    album_of = dict(db.execute(select(table.c.id, table.c.album_id).where(
        in_values(table.c.id, track_ids), table.c.album_id.isnot(None))).all())  # fmt: skip
    per_year: dict[int, set[uuid.UUID]] = {}
    for y in years:
        keys_ = [k for k, r in y.exact.items() if r.track_id in album_of and r.plays]
        if not keys_:
            continue
        before = history.played_before(db, sc, keys_, y.on)
        albums: dict[uuid.UUID, bool] = {}
        for k in keys_:
            row = y.exact[k]
            assert row.track_id is not None
            album = album_of[row.track_id]
            albums[album] = albums.get(album, True) and k not in before
        fresh = {a for a, ok in albums.items() if ok}
        if not fresh:
            continue
        others = [(tid, aid) for tid, aid in db.execute(select(table.c.id, table.c.album_id).where(
            in_values(table.c.album_id, list(fresh))))]  # fmt: skip
        other_keys = [f"t:{tid}" for tid, _ in others if f"t:{tid}" not in y.exact]
        known = history.played_before(db, sc, other_keys, y.on) if other_keys else set()
        for tid, aid in others:
            if f"t:{tid}" in known:
                fresh.discard(aid)
        if fresh:
            per_year[y.year] = fresh
    wanted = list({a for s in per_year.values() for a in s})
    if not wanted:
        return
    with restrictions.scoped(db, user):
        visible = {a.id: a for a in db.scalars(select(Album).where(in_values(Album.id, wanted)))}
    for y in years:
        out = [{"id": str(a.id), "title": a.title, "artist": a.album_artist.name}
               for a in sorted((visible[i] for i in per_year.get(y.year, ()) if i in visible),
                               key=lambda a: (a.title.lower(), str(a.id)))]  # fmt: skip
        if out:
            y.extras["albums"] = out


def _sessions(db: Session, sc: HistoryScope, years: list[_Year]) -> None:
    for y in years:
        if sc.exclusions.excludes_day(y.on):
            continue
        found = sessions.list_sessions(db, sc, y.on, y.on)
        if found:
            y.extras["sessions"] = found


# --- items ----------------------------------------------------------------------------------------------------------


def _evidence(row: RecordingRow, *, nearby: bool) -> dict[str, Any]:
    return {"kinds": ["played"], "plays": row.plays, "listened_ms": row.listened_ms,
            "unknown_durations": row.unknown_duration, "first_at": _iso(row.first_at),
            "last_at": _iso(row.last_at), "nearby": nearby}  # fmt: skip


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _ranked(rows: dict[str, RecordingRow]) -> list[RecordingRow]:
    return sorted((r for r in rows.values() if r.plays), key=lambda r: (-r.plays, -r.listened_ms, r.key))


class _Resolver:
    """Resolves every key once (identity + items), then hands out items per list in that list's order. ``labels``:
    the names history knows for recordings (what a reference to a recording outside the library shows)."""

    def __init__(self, db: Session, user: User, wanted: Sequence[str],
                 labels: dict[str, RecordingRow] | None = None) -> None:  # fmt: skip
        prefs = preferences.get(db, user).substitution
        self.skip = prefs.unavailable == "skip"
        unique = list(dict.fromkeys(wanted))
        subs = identity.resolve(db, user, unique, mode=prefs.mode)
        named = labels or {}
        rows = []
        for k in unique:
            row = named.get(k)
            rows.append(items.Row(k, substitution=subs.get(k), title=row.title if row else None,
                                  artist=row.artist if row else None, album=row.album if row else None))  # fmt: skip
        resolved = items.resolve(db, user, rows)
        self.items = {i.key: i for i in resolved.items}
        self.hidden = 0
        self.skipped = 0

    def take(
        self, rows: Sequence[tuple[str, dict[str, Any], datetime | None]], *, limit: int
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for key, evidence, played_at in rows:
            item = self.items.get(key)
            if item is None:
                self.hidden += 1
                continue
            if item.reference is not None and self.skip:
                self.skipped += 1
                continue
            if len(out) < limit:
                out.append(
                    replace(
                        item,
                        position=len(out),
                        evidence=evidence,
                        played_at=played_at.astimezone(UTC) if played_at else None,
                    ).out()
                )
        return out


def _counts(rows: dict[str, RecordingRow]) -> dict[str, int]:
    return {"plays": sum(r.plays for r in rows.values()), "events": sum(r.events for r in rows.values()),
            "listened_ms": sum(r.listened_ms for r in rows.values()),
            "unknown_durations": sum(r.unknown_duration for r in rows.values()),
            "recordings": sum(1 for r in rows.values() if r.plays)}  # fmt: skip


def _warnings(db: Session, sc: HistoryScope, years: list[_Year], window: int) -> list[dict[str, str]]:
    codes: list[str] = []
    rows = [r for y in years for r in (*y.exact.values(), *y.nearby.values())]
    if any(r.unknown_duration for r in rows):
        codes.append("unknown_durations")
    if years:
        paused = coverage.pauses(db, sc)
        zone = ZoneInfo(sc.tz)
        for p in paused:
            a = datetime.fromisoformat(p["from"]).astimezone(zone).date()
            b = datetime.fromisoformat(p["to"]).astimezone(zone).date() if p.get("to") else sc.today
            if any(a <= y.on + timedelta(days=window) and b >= y.on - timedelta(days=window) for y in years):
                codes.append("history_paused")
                break
    if not sc.sources.everything:
        codes.append("imported_excluded")
    if history.aggregates_only(db, sc).plays:
        codes.append("aggregate_only_tracks")
    return [registry.warning(c) for c in codes]


def collect(
    db: Session,
    user: User,
    sc: HistoryScope,
    day: date | None = None,
    *,
    window: int | None = None,
) -> dict[str, Any]:
    """Memories for the local date ``day`` (default ``sc.today``) in every earlier year with data, newest year first:
    ``{day, window, tz, today, first_known, years: [{year, date, years_ago, mapped_from_leap_day, exact: {plays,
    events, listened_ms, unknown_durations, recordings, items}, nearby: {from, to, plays, …, items} | null, albums,
    artists, sessions, playlists, favorites: {items, albums, artists}}], hidden, skipped, warnings}``. ``exact.items``: the date's recordings by plays (at most 50; counts cover all), ``nearby.items``:
    within ``window`` days (default the ``on_this_day_window`` preference; at most 20)."""
    day = day or sc.today
    if window is None:
        window = preferences.get(db, user).on_this_day_window
    years, first_known = _years(db, sc, day, window)
    if years:
        _favorites(db, user, sc, years)
        _playlists(db, user, sc, years)
        _first_artists(db, user, years)
        _first_albums(db, user, sc, years)
        _sessions(db, sc, years)
    kept = [y for y in years if y.has_plays or y.extras]
    wanted = [r.key for y in kept for r in _ranked(y.exact)[:EXACT_ITEMS]]
    wanted += [r.key for y in kept for r in _ranked(y.nearby)[:NEARBY_ITEMS]]
    wanted += [k for y in kept for k in y.extras.get("favorites", {}).get("tracks", [])]
    labels = {r.key: r for y in kept for r in (*y.nearby.values(), *y.exact.values())}
    resolver = _Resolver(db, user, wanted, labels)
    out_years = []
    for y in kept:
        exact = _ranked(y.exact)
        nearby = _ranked(y.nearby)
        fav = y.extras.get("favorites", {"tracks": [], "albums": [], "artists": []})
        entry: dict[str, Any] = {
            "year": y.year, "date": y.on.isoformat(), "years_ago": day.year - y.year,
            "mapped_from_leap_day": y.mapped,
            "exact": {**_counts(y.exact), "items": resolver.take(
                [(r.key, _evidence(r, nearby=False), r.first_at) for r in exact], limit=EXACT_ITEMS)},
            "nearby": None,
            "albums": y.extras.get("albums", []), "artists": y.extras.get("artists", []),
            "sessions": y.extras.get("sessions", []), "playlists": y.extras.get("playlists", []),
            "favorites": {"items": resolver.take([(k, {"kinds": ["favorite"]}, None) for k in fav["tracks"]],
                                                 limit=EXACT_ITEMS),
                          "albums": fav["albums"], "artists": fav["artists"]},
        }  # fmt: skip
        if y.nearby_days:
            entry["nearby"] = {"from": min(a for a, _ in y.nearby_days).isoformat(),
                               "to": max(b for _, b in y.nearby_days).isoformat(), **_counts(y.nearby),
                               "items": resolver.take([(r.key, _evidence(r, nearby=True), r.first_at)
                                                       for r in nearby], limit=NEARBY_ITEMS)}  # fmt: skip
        out_years.append(entry)
    warnings = _warnings(db, sc, kept, window)
    if resolver.hidden:
        warnings.append(registry.warning("restricted_hidden"))
    return {"day": day.isoformat(), "window": window, "tz": sc.tz, "today": sc.today.isoformat(),
            "first_known": first_known.isoformat() if first_known else None, "years": out_years,
            "hidden": resolver.hidden, "skipped": resolver.skipped, "warnings": warnings}  # fmt: skip


# --- for soundtracks ------------------------------------------------------------------------------------------------


def candidates(
    db: Session, sc: HistoryScope, day: date, *, window: int, include_nearby: bool
) -> Iterator[Any]:
    """The ``on_this_day`` strategy's candidates: recordings played on ``day`` in earlier years, oldest year first and
    in the order they were first played that day, each once (evidence: plays on the date over the years and which
    years); with ``include_nearby``, then those played within ``window`` days."""
    from sonara.services.timemachine.strategies import Cand

    years, _ = _years(db, sc, day, window if include_nearby else 0)
    years.sort(key=lambda y: y.year)
    found: dict[str, Any] = {}
    groups: list[tuple[str, Callable[[_Year], dict[str, RecordingRow]]]] = [("exact", lambda y: y.exact)]
    if include_nearby:
        groups.append(("nearby", lambda y: y.nearby))
    for label, pick in groups:
        for y in years:
            for row in sorted((r for r in pick(y).values() if r.plays),
                              key=lambda r: (r.first_at or datetime.max.replace(tzinfo=UTC), r.key)):  # fmt: skip
                if row.key in found:
                    cand = found[row.key]
                    if label == "exact" and not cand.extra["nearby"]:
                        cand.plays += row.plays
                        cand.listened_ms += row.listened_ms
                        cand.unknown += row.unknown_duration
                        cand.last_at = row.last_at or cand.last_at
                        cand.extra["years"].append(y.year)
                    continue
                cand = Cand.of(row, "on_this_day" if label == "exact" else "on_this_day_nearby",
                               years=[y.year], date=y.on.isoformat(), nearby=label == "nearby")  # fmt: skip
                cand.played_at = row.first_at
                found[row.key] = cand
    yield from found.values()


# --- overview -------------------------------------------------------------------------------------------------------


def _overview(db: Session, user: User, sc: HistoryScope) -> dict[str, Any] | None:
    """On This Day in short: how many earlier years have plays on today's date, and a few of the most played
    recordings then (playable ones first)."""
    window = preferences.get(db, user).on_this_day_window
    years, _ = _years(db, sc, sc.today, window)
    years = [y for y in years if y.has_plays]
    exact_years = [y for y in years if any(r.plays for r in y.exact.values())]
    if not years:
        return None
    best: dict[str, RecordingRow] = {}
    for y in exact_years:
        for row in y.exact.values():
            if row.plays:
                if row.key in best:
                    best[row.key].merge(row)
                else:
                    best[row.key] = replace(row)
    ranked = _ranked(best)[: FEATURED * 4]
    resolver = _Resolver(db, user, [r.key for r in ranked], best)
    featured = resolver.take([(r.key, _evidence(r, nearby=False), None) for r in ranked], limit=FEATURED * 4)
    featured.sort(key=lambda i: (not i["playable"], i["position"]))
    featured = [dict(i, position=n) for n, i in enumerate(featured[:FEATURED])]
    return {"day": sc.today.isoformat(), "window": window, "years": [y.year for y in exact_years],
            "nearby_years": [y.year for y in years if y not in exact_years],
            "plays": sum(r.plays for y in exact_years for r in y.exact.values()),
            "nearby_plays": sum(r.plays for y in years for r in y.nearby.values()),
            "recordings": len(best), "featured": featured}  # fmt: skip


overview.register("on_this_day", _overview, order=20)


# --- sharing --------------------------------------------------------------------------------------------------------


def _share_item(item: dict[str, Any], redactions: dict[str, bool]) -> dict[str, Any]:
    from sonara.services.timemachine import keys as rkeys
    from sonara.services.timemachine.mixes import _redact_evidence

    own = rkeys.track_id(item["key"])
    track = item.get("track") if item.get("track") and str(item["track"]["id"]) == str(own) else None
    ref = item.get("reference") or {}
    return {"track_id": str(own) if own else None,
            "title": track["title"] if track else ref.get("title"),
            "artist": ", ".join(a["name"] for a in track["artists"]) if track else ref.get("artist"),
            "album": (track.get("album") or {}).get("title") if track else ref.get("album"),
            "evidence": _redact_evidence(item.get("evidence") or {}, redactions)}  # fmt: skip


def _share_album(album: dict[str, Any]) -> dict[str, Any]:
    """An album as a share names it: ``album_id`` (recipients see it through their own restrictions)."""
    return {"album_id": album["id"], "title": album["title"], "artist": album["artist"]}


def _share_counts(group: dict[str, Any], redactions: dict[str, bool]) -> dict[str, Any]:
    out: dict[str, Any] = {"plays": group["plays"], "recordings": group["recordings"]}
    if not redactions.get("durations"):
        out["listened_ms"] = group["listened_ms"]
    return out


def _share_session(s: dict[str, Any], redactions: dict[str, bool]) -> dict[str, Any]:
    cut = 7 if redactions.get("exact_timestamps") else None
    out = {"day": s["day"][:cut], "start": s["start"][:cut], "end": s["end"][:cut], "plays": s["plays"],
           "recordings": s["recordings"], "approximate": s["approximate"], "reconstructed": True}  # fmt: skip
    if not redactions.get("durations"):
        out["listened_ms"] = s["listened_ms"]
    if not redactions.get("source_names"):
        out["sources"] = [src["name"] for src in s["sources"]]
    if not redactions.get("device_labels"):
        out["device_label"] = s["device_label"]
    return out


def _share(
    db: Session, owner: User, subject_id: uuid.UUID | None, redactions: dict[str, bool]
) -> dict[str, Any]:
    """On This Day as it would be shared: today's (``subject_id`` None) or a saved On This Day snapshot. Library
    track ids and names only (no likes or ratings), redactions applied."""
    from sonara.core.errors import ValidationFailed
    from sonara.services.timemachine import mixes

    if subject_id is not None:
        snap = mixes.get_snapshot(db, owner, subject_id)
        if (snap.config or {}).get("strategy") != "on_this_day":
            raise ValidationFailed({"subject_id": ["not an On This Day snapshot"]})
        return mixes.share_snapshot(db, owner, snap, redactions, kind="on_this_day")
    found = collect(db, owner, history.scope(db, owner))
    years = []
    for y in found["years"]:
        nearby = y["nearby"]
        years.append({
            "year": y["year"], "date": y["date"], "years_ago": y["years_ago"],
            "mapped_from_leap_day": y["mapped_from_leap_day"],
            "exact": {**_share_counts(y["exact"], redactions),
                      "items": [_share_item(i, redactions) for i in y["exact"]["items"]]},
            "nearby": {"from": nearby["from"], "to": nearby["to"], **_share_counts(nearby, redactions),
                       "items": [_share_item(i, redactions) for i in nearby["items"]]} if nearby else None,
            "albums": [_share_album(a) for a in y["albums"]],
            "artists": [{"artist_id": a["artist_id"], "name": a["name"]} for a in y["artists"]],
            "sessions": [_share_session(s, redactions) for s in y["sessions"]],
            "playlists": [{"name": p["name"], "created": p["created"], "changes": p["changes"]} for p in y["playlists"]],
            "favorites": {"items": [_share_item(i, redactions) for i in y["favorites"]["items"]],
                          "albums": [_share_album(a) for a in y["favorites"]["albums"]],
                          "artists": [{"artist_id": a["id"], "name": a["name"]} for a in y["favorites"]["artists"]]},
        })  # fmt: skip
    return {"kind": "on_this_day", "day": found["day"], "years": years,
            "warnings": [w["code"] for w in found["warnings"]]}  # fmt: skip


shares.register_subject("on_this_day", _share)
