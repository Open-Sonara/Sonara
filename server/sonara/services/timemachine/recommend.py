"""Nostalgia recommendations (decisions §9.3). **Owned by BE (eras).**

Five modes for one period of the person's listening (:data:`MODES`):

* ``authentic``: only what they played then (``memory`` rows, ``played`` evidence), by plays;
* ``historical_library``: what was in their library then. Without a recovery point the library of a date is
  approximated from ``Track.added_at``/``deleted_at`` (decisions §8.2; tracks removed before 1.12 aren't known):
  first the recordings they played then that were already in the library (``owned`` + ``played``), then the ones
  they owned but didn't play, closest to that listening (``owned`` + ``recommended``). Exploring a recovery point is
  the Historical library page's (BV), never started from here;
* ``era_discovery``: library tracks released on or before the period's end (a year alone counts as its last day, so
  a 2016 track isn't offered for a period ending in June 2016; undated tracks are left out), matching the period's
  genres, artists and decades, never played before the period ended; and Discover's outside candidates with a dated
  release on or before the period's end (undated ones, like Last.fm decade-tag tracks, are left out: TI24);
* ``then_and_now``: what the period's top artists released after it: library tracks (released after the period's
  end) and Watch releases dated after it (references: not in the library);
* ``extended``: other versions of the period's most played recordings and covers of its top artists' songs
  (``versions.views``), and recordings of related artists (``discovery.recommend.related_artists``). Every version
  is its own row: versions are never collapsed (TI11).

Every row outside ``authentic`` carries ``recommended`` evidence (shown as "Suggestion") and a ``reason`` ("Released
in 2016, like your 2016 favorites"); new releases are never presented as listened. Suggestions skip what the person
asked not to be recommended (``RecommendationHide``), their Time Machine exclusions and, through ``items.resolve``,
what their library restrictions hide. Similarity uses the library index (``discovery.library_index``).
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.models import Album, DiscoveryCandidate, ExternalRecording, RecommendationHide, Track, User
from sonara.services import restrictions
from sonara.services.discovery import library_index
from sonara.services.discovery.library_index import LibraryIndex, TrackInfo
from sonara.services.timemachine import analytics, history, items, keys, registry
from sonara.services.timemachine.history import HistoryScope, RecordingRow
from sonara.services.timemachine.items import Row
from sonara.services.timemachine.periods import Period

__all__ = ["MODES", "MODE_LABELS", "Built", "build", "for_period", "recommendations"]

MODES = ("authentic", "historical_library", "era_discovery", "then_and_now", "extended")
MODE_LABELS = {"authentic": "Authentic memories", "historical_library": "Historical library",
               "era_discovery": "Era discovery", "then_and_now": "Then and now",
               "extended": "Extended memories"}  # fmt: skip
MAX_LIMIT = 200
SEEDS = 20  # the period's most played library recordings that similarity is measured against
TOP_ARTISTS = 5
TOP_GENRES = 8
POOL = 1500  # candidates scored for similarity (the best by profile fit)
PER_ARTIST = 3
PER_ALBUM = 3
RELATED = 6  # related artists per top artist (extended)
VERSION_SEEDS = 5  # most played recordings whose versions are offered (extended)


@dataclass
class Built:
    """Rows in order, notes about the mode (``{code, message}``) and the restricted recordings of the period that
    were left out (counted, never named)."""

    rows: list[Row] = field(default_factory=list)
    notes: list[dict[str, str]] = field(default_factory=list)
    hidden: int = 0


@dataclass
class _Context:
    db: Session
    user: User
    sc: HistoryScope
    period: Period
    profile: analytics.PeriodProfile
    played: dict[uuid.UUID, RecordingRow]  # visible library recordings played in the period
    limit: int
    _index: LibraryIndex | None = None
    _blocked: tuple[set[uuid.UUID], set[uuid.UUID]] | None = None

    @property
    def index(self) -> LibraryIndex:
        if self._index is None:
            self._index = library_index.load(self.db)
        return self._index

    @property
    def end(self) -> date:
        return self.period.end_day

    @property
    def label(self) -> str:
        return self.period.label

    def seeds(self) -> list[TrackInfo]:
        ranked = sorted(self.played.values(), key=lambda r: (-r.plays, r.key))
        found = [self.index.tracks.get(r.track_id) for r in ranked if r.track_id is not None]
        return [t for t in found if t is not None][:SEEDS]

    def top(self, dimension: str, n: int) -> list[tuple[str, float]]:
        dist = self.profile.distributions.get(dimension)
        return [(k, share) for k, _, share in dist.top(n)] if dist is not None else []

    def name(self, dimension: str, key: str) -> str | None:
        dist = self.profile.distributions.get(dimension)
        return dist.labels.get(key) if dist is not None else None

    def blocked(self) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
        """Tracks and artists the person asked not to be recommended."""
        if self._blocked is None:
            tracks: set[uuid.UUID] = set()
            artists: set[uuid.UUID] = set()
            for kind, entity in self.db.execute(select(RecommendationHide.entity_type, RecommendationHide.entity_id)
                                                .where(RecommendationHide.user_id == self.user.id)):  # fmt: skip
                (tracks if kind == "track" else artists).add(entity)
            self._blocked = (tracks, artists)
        return self._blocked

    def allowed(self, info: TrackInfo) -> bool:
        tracks, artists = self.blocked()
        if info.id in tracks or info.id in self.sc.exclusions.track_ids or info.id in self.played:
            return False
        return not any(a in artists for a in info.artists)


def _key(track_id: uuid.UUID) -> str:
    return keys.recording_key(track_id, None, None, None)


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _live(db: Session, user: User, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """The tracks of ``ids`` that exist outside the recycle bin, are available and the person's restrictions allow."""
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return set()
    table = Track.__table__
    stmt = select(table.c.id).where(in_values(table.c.id, wanted), table.c.deleted_at.is_(None),
                                    table.c.available.is_(True))  # fmt: skip
    rules = restrictions.of(user)
    if rules.active:
        stmt = stmt.where(restrictions.track_clause(rules, table))
    return set(db.scalars(stmt))


def _release_dates(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, date]:
    """Full release dates of these tracks where the catalog has one for the year it gives (not a reissue's)."""
    from sonara.services.metadata.eras import era_year

    if not ids:
        return {}
    out: dict[uuid.UUID, date] = {}
    for track_id, year, released in db.execute(
        select(Track.id, era_year(Album), Album.release_date).join(Album, Album.id == Track.album_id)
        .where(in_values(Track.id, list(ids)), Album.release_date.isnot(None))
    ):  # fmt: skip
        if year and released is not None and released.year == int(year):
            out[track_id] = released
    return out


def _released_by(info: TrackInfo, end: date, full: dict[uuid.UUID, date]) -> bool:
    """Whether the track was surely out by ``end`` (undated: no)."""
    if not info.year or info.year > end.year:
        return False
    if info.year < end.year:
        return True
    known = full.get(info.id)
    return known is not None and known <= end


def _released_after(info: TrackInfo, end: date, full: dict[uuid.UUID, date]) -> bool:
    """Whether the track surely came out after ``end``."""
    if not info.year or info.year < end.year:
        return False
    if info.year > end.year:
        return True
    known = full.get(info.id)
    return known is not None and known > end


def _fit(ctx: _Context, info: TrackInfo, genres: dict[str, float], artists: dict[str, float],
         decades: dict[str, float]) -> float:  # fmt: skip
    """How well a track matches the period's listening: shares of its genres, artists and decade there."""
    genre = min(1.0, sum(genres.get(str(g), 0.0) for g in info.genres))
    artist = min(1.0, sum(artists.get(str(a), 0.0) for a in info.artists))
    decade = decades.get(f"{info.year // 10 * 10}s", 0.0) if info.year else 0.0
    return 0.5 * genre + 0.3 * artist + 0.2 * decade


def _similar(info: TrackInfo, seeds: Sequence[TrackInfo]) -> float:
    """Mean of the three best similarities to the seeds."""
    if not seeds:
        return 0.0
    best = sorted((library_index.similarity(info, s) for s in seeds if s.id != info.id), reverse=True)[:3]
    return sum(best) / len(best) if best else 0.0


def _rank(ctx: _Context, pool: Iterable[TrackInfo]) -> list[tuple[float, TrackInfo]]:
    """Candidates by 0.6 times the similarity to the period's seeds plus 0.4 times the profile fit (the best :data:`POOL` by fit are
    compared), ties by id."""
    genres = dict(ctx.top("genres", 50))
    artists = dict(ctx.top("artists", 50))
    decades = dict(ctx.top("decades", 20))
    fitted = sorted(
        ((_fit(ctx, i, genres, artists, decades), i) for i in pool), key=lambda p: (-p[0], str(p[1].id))
    )
    seeds = ctx.seeds()
    scored = [(0.6 * _similar(i, seeds) + 0.4 * f, i) for f, i in fitted[:POOL]]
    scored.sort(key=lambda p: (-p[0], str(p[1].id)))
    return scored


def _capped(ranked: Iterable[tuple[float, TrackInfo]], limit: int, *, per_artist: int = PER_ARTIST,
            per_album: int = PER_ALBUM) -> list[tuple[float, TrackInfo]]:  # fmt: skip
    by_artist: Counter[uuid.UUID] = Counter()
    by_album: Counter[uuid.UUID] = Counter()
    out = []
    for score, info in ranked:
        lead = info.artists[0] if info.artists else None
        if lead is not None and by_artist[lead] >= per_artist:
            continue
        if info.album_id is not None and by_album[info.album_id] >= per_album:
            continue
        out.append((score, info))
        if lead is not None:
            by_artist[lead] += 1
        if info.album_id is not None:
            by_album[info.album_id] += 1
        if len(out) >= limit:
            break
    return out


def _suggestion(key: str, reason: str, *, kind: str = "recommendation", score: float | None = None,
                kinds: Sequence[str] = ("recommended",), title: str | None = None, artist: str | None = None,
                album: str | None = None, **extra: Any) -> Row:  # fmt: skip
    evidence: dict[str, Any] = {"kinds": list(kinds), "reason": reason, **extra}
    if score is not None:
        evidence["score"] = round(score, 4)
    return Row(key, kind=kind, evidence=evidence, title=title, artist=artist, album=album)


# --- modes ----------------------------------------------------------------------------------------------------------


def _authentic(ctx: _Context) -> Built:
    rows = [Row(r.key, kind="memory", evidence={"kinds": ["played"], "plays": r.plays}, title=r.title,
                artist=r.artist, album=r.album)
            for r in ctx.profile.top_rows(ctx.limit)]  # fmt: skip
    return Built(rows)


def _historical_library(ctx: _Context) -> Built:
    db, sc = ctx.db, ctx.sc
    zone = ZoneInfo(sc.tz)

    def local(at: datetime) -> date:
        return at.astimezone(zone).date()

    start, end = ctx.period.start_day, ctx.end
    by = end.strftime("%B %Y")
    built = Built(notes=[{"code": "approximate", "message": "Approximate: based on when files were added; tracks "
                          "removed before 1.12 aren't known. Recovery points show the exact library of a date "
                          "on the Historical library page."}])  # fmt: skip
    played = sorted(ctx.played.values(), key=lambda r: (-r.plays, r.key))
    owned: dict[uuid.UUID, tuple[datetime, datetime | None]] = {}
    ids = [r.track_id for r in played if r.track_id is not None]
    if ids:
        owned = {t: (a, d) for t, a, d in db.execute(select(Track.id, Track.added_at, Track.deleted_at)
                                                     .where(in_values(Track.id, ids)))}  # fmt: skip
    first_part = max(1, ctx.limit * 3 // 5)
    for r in played:
        if r.track_id is None or r.track_id not in owned:
            continue
        added, deleted = owned[r.track_id]
        if local(added) > end or (deleted is not None and local(deleted) < start):
            continue
        built.rows.append(_suggestion(
            r.key, f"In your library by {by} (approximate), played {r.plays} "
                   f"{'time' if r.plays == 1 else 'times'} in {ctx.label}",
            kind="owned_then", kinds=("owned", "played"), title=r.title, artist=r.artist, album=r.album,
            plays=r.plays, approximate=True))  # fmt: skip
        if len(built.rows) >= first_part:
            break
    pool = [i for i in _pool(ctx) if local(i.added_at) <= end and ctx.allowed(i)]
    ranked = [(s, i) for s, i in _rank(ctx, pool) if s > 0]
    live = _live(db, ctx.user, [i.id for _, i in ranked[: ctx.limit * 4]])
    room = ctx.limit - len(built.rows)
    for score, info in _capped(((s, i) for s, i in ranked if i.id in live), room):
        built.rows.append(_suggestion(_key(info.id), f"In your library by {by} (approximate), like "
                                      f"your {ctx.label} favorites", kind="owned_then", score=score,
                                      kinds=("owned", "recommended"), approximate=True))  # fmt: skip
    return built


def _external_candidates(
    ctx: _Context, genre_names: set[str], artist_names: set[str]
) -> list[tuple[float, Row]]:
    """Discover's outside candidates with a dated release on or before the period's end that match its genres or
    artists (undated ones are left out)."""
    db, end = ctx.db, ctx.end
    rules = restrictions.of(ctx.user)
    stmt = (select(DiscoveryCandidate.score, ExternalRecording)
            .join(ExternalRecording, ExternalRecording.id == DiscoveryCandidate.recording_id)
            .where((DiscoveryCandidate.user_id == ctx.user.id) | DiscoveryCandidate.user_id.is_(None),
                   DiscoveryCandidate.status == "new", ExternalRecording.local_track_id.is_(None),
                   (ExternalRecording.release_year <= end.year) | ExternalRecording.release_date.isnot(None))
            .order_by(DiscoveryCandidate.score.desc(), ExternalRecording.id).limit(500))  # fmt: skip
    out: list[tuple[float, Row]] = []
    seen: set[uuid.UUID] = set()
    for score, ext in db.execute(stmt):
        if ext.id in seen or ext.id in ctx.sc.exclusions.external_ids:
            continue
        seen.add(ext.id)
        if rules.hide_explicit and ext.explicit:
            continue
        released = _external_released_by(ext)
        if released is None or released > end:
            continue
        genres = {g.casefold() for g in ext.genres or []}
        artists = {a.casefold() for a in ext.artists or []}
        match = len(genres & genre_names) + 2 * len(artists & artist_names)
        if not match:
            continue
        when = ext.release_date or str(ext.release_year)
        reason = f"Released in {when[:4]}, like your {ctx.label} favorites (not in your library)"
        out.append((min(1.0, 0.2 * match) * (0.5 + 0.5 * min(1.0, float(score or 0))),
                    _suggestion(keys.recording_key(None, ext.id, None, None), reason, title=ext.title,
                                artist=", ".join(ext.artists or []) or None, album=ext.album, release_date=when,
                                external=True)))  # fmt: skip
    out.sort(key=lambda p: (-p[0], p[1].key))
    return out


def _external_released_by(ext: ExternalRecording) -> date | None:
    """The latest day an outside recording can have been released (a year or month alone: its last day)."""
    value = (ext.release_date or "").strip()
    try:
        if len(value) >= 10:
            return date.fromisoformat(value[:10])
        if len(value) == 7:
            year, month = int(value[:4]), int(value[5:7])
            return (date(year + (month == 12), month % 12 + 1, 1)) - timedelta(days=1)
        if len(value) == 4:
            return date(int(value), 12, 31)
    except ValueError:
        return None
    return date(ext.release_year, 12, 31) if ext.release_year else None


def _pool(ctx: _Context) -> list[TrackInfo]:
    """Library tracks in the period's top genres or by its top artists (candidates of the similarity modes)."""
    index = ctx.index
    ids: set[uuid.UUID] = set()
    for key, _ in ctx.top("genres", TOP_GENRES):
        genre = _uuid(key)
        if genre is not None:
            ids.update(index.by_genre.get(genre, ()))
    for key, _ in ctx.top("artists", TOP_ARTISTS * 2):
        artist = _uuid(key)
        if artist is not None:
            ids.update(index.by_artist.get(artist, ()))
    return [index.tracks[t] for t in sorted(ids, key=str) if t in index.tracks]


def _era_discovery(ctx: _Context) -> Built:
    db, sc, end = ctx.db, ctx.sc, ctx.end
    built = Built(notes=[{"code": "release_dates", "message": f"Only recordings released by {end.isoformat()} are "
                          "suggested: a year alone counts as its last day, and recordings without a known release "
                          "date are left out."}])  # fmt: skip
    infos = _pool(ctx)
    full = _release_dates(db, [i.id for i in infos if i.year == end.year])
    pool = [i for i in infos if _released_by(i, end, full) and ctx.allowed(i)]
    ranked = [(s, i) for s, i in _rank(ctx, pool) if s > 0]
    before = history.played_before(db, sc, [_key(i.id) for _, i in ranked], end + timedelta(days=1)) \
        if ranked else set()  # fmt: skip
    fresh = [(s, i) for s, i in ranked if _key(i.id) not in before]
    live = _live(db, ctx.user, [i.id for _, i in fresh[: ctx.limit * 4]])
    local = []
    for score, info in _capped(((s, i) for s, i in fresh if i.id in live), ctx.limit):
        when = full.get(info.id)
        released = when.isoformat() if when else str(info.year)
        local.append((score, _suggestion(_key(info.id),
                                         f"Released in {info.year}, like your {ctx.label} favorites",
                                         score=score, release_date=released)))  # fmt: skip
    genre_names = {(ctx.name("genres", k) or "").casefold() for k, _ in ctx.top("genres", TOP_GENRES)} - {""}
    artist_names = {
        (ctx.name("artists", k) or "").casefold() for k, _ in ctx.top("artists", TOP_ARTISTS * 2)
    } - {""}
    outside = _external_candidates(ctx, genre_names, artist_names)
    if outside:  # imported plays may name outside recordings too: never suggest one played by then
        heard = history.played_before(db, sc, [r.key for _, r in outside], end + timedelta(days=1))
        outside = [(s, r) for s, r in outside if r.key not in heard]
    # Library first (playable), outside candidates after them, at most a quarter of the list.
    built.rows = [r for _, r in local][: ctx.limit]
    room = min(ctx.limit - len(built.rows), max(1, ctx.limit // 4))
    built.rows.extend(r for _, r in outside[: max(0, room)])
    return built


def _then_and_now(ctx: _Context) -> Built:
    db, end = ctx.db, ctx.end
    built = Built()
    index = ctx.index
    artists = [(ctx.name("artists", k), a) for k, _ in ctx.top("artists", TOP_ARTISTS) if (a := _uuid(k))]
    if not artists:
        return built
    per_artist = max(2, -(-ctx.limit // len(artists)))
    queues: list[list[Row]] = []
    for name, artist_id in artists:
        infos = [index.tracks[t] for t in index.by_artist.get(artist_id, ()) if t in index.tracks]
        full = _release_dates(db, [i.id for i in infos if i.year == end.year])
        later = [i for i in infos if _released_after(i, end, full) and ctx.allowed(i)]
        later.sort(key=lambda i: (-(i.year or 0), str(i.album_id), str(i.id)))
        live = _live(db, ctx.user, [i.id for i in later])
        chosen = _capped(((0.0, i) for i in later if i.id in live), per_artist, per_artist=per_artist,
                         per_album=PER_ALBUM)  # fmt: skip
        queue = [_suggestion(_key(i.id), f"Released in {i.year} by {name or 'this artist'}, after "
                             f"your {ctx.label} listening", release_date=(full[i.id].isoformat() if i.id in full
                                                                           else str(i.year)), artist_id=str(artist_id))
                 for _, i in chosen]  # fmt: skip
        queue.extend(_watch_releases(ctx, name, artist_id))
        queues.append(queue)
    built.rows = _interleave(queues, ctx.limit)
    return built


def _watch_releases(ctx: _Context, name: str | None, artist_id: uuid.UUID) -> list[Row]:
    """Watch releases by the artist dated after the period (by the start of their date's precision), already
    out and not in the library: references, never playable here."""
    from sonara.services.watch import releases

    filters = releases.ReleaseFilters(artist_id=artist_id, date_from=ctx.end + timedelta(days=1), upcoming=False,
                                      owned=False, date_to=ctx.sc.today, sort="-date")  # fmt: skip
    rows = []
    for r in releases.list_releases(ctx.db, ctx.user, filters, limit=PER_ARTIST).items:
        if r.lifecycle in ("cancelled", "withdrawn") or not r.date:
            continue
        artist = r.artist_name or name
        rows.append(_suggestion(
            keys.snapshot_key(r.title, artist), f"Released in {r.date[:4]} by {artist or 'this artist'}, after your "
            f"{ctx.label} listening (not in your library)", title=r.title, artist=artist,
            release_group_id=str(r.release_group_id), release_date=r.date, date_precision=r.date_precision,
            source="watch", artist_id=str(artist_id)))  # fmt: skip
    return rows


def _interleave(queues: Sequence[Sequence[Row]], limit: int) -> list[Row]:
    out: list[Row] = []
    seen: set[str] = set()
    depth = max((len(q) for q in queues), default=0)
    for i in range(depth):
        for q in queues:
            if i < len(q) and q[i].key not in seen:
                seen.add(q[i].key)
                out.append(q[i])
                if len(out) >= limit:
                    return out
    return out


def _extended(ctx: _Context) -> Built:
    from sonara.services.discovery import recommend as discovery
    from sonara.services.versions import service as versions
    from sonara.services.versions import views

    db = ctx.db
    built = Built()
    types = versions.types_map(db)
    index = ctx.index

    def kind_label(slugs: Sequence[str]) -> str:
        names = [types[s].name for s in slugs if s in types]
        return f" ({', '.join(names)})" if names else ""

    candidates: list[tuple[uuid.UUID, str]] = []  # (track id, reason), in order of closeness
    played_rows = sorted(
        (r for r in ctx.played.values() if r.track_id is not None), key=lambda r: (-r.plays, r.key)
    )
    for row in played_rows[:VERSION_SEEDS]:
        track = db.get(Track, row.track_id)
        if track is None:
            continue
        found = views.track_versions(db, track)
        title = row.title or track.title
        for entry in found.others:
            what = "The original" if entry.relation == "original" else "Another version"
            candidates.append((entry.track.id, f"{what} of {title}{kind_label(entry.types)}, which you played in "
                                               f"{ctx.label}"))  # fmt: skip
        for _, source in found.derived_from:
            candidates.append(
                (source.id, f"The recording {title} was made from, which you played in {ctx.label}")
            )
        for _, edit in found.derivatives:
            candidates.append((edit.id, f"An edit of {title}, which you played in {ctx.label}"))
    top_artists = [(k, _uuid(k)) for k, _ in ctx.top("artists", 3)]
    for key, artist_id in top_artists:
        if artist_id is None:
            continue
        name = ctx.name("artists", key) or "an artist you played"
        for track_id in views.artist_versions(db, artist_id, limit=20)["covers_of"]:
            candidates.append((track_id, f"A cover of a song by {name}, from your {ctx.label} listening"))
    tops = {a for k, _ in ctx.top("artists", 20) if (a := _uuid(k))}  # related artists are others than these
    seeds = ctx.seeds()
    related: list[tuple[float, uuid.UUID, str]] = []
    for key, artist_id in top_artists:
        if artist_id is None or artist_id not in index.by_artist:
            continue
        name = ctx.name("artists", key) or "an artist you played"
        for other_artist, score, _ in discovery.related_artists(db, artist_id, limit=RELATED):
            if other_artist in tops:
                continue
            infos = [index.tracks[t] for t in index.by_artist.get(other_artist, ()) if t in index.tracks]
            ranked = sorted(((_similar(i, seeds), i) for i in infos if ctx.allowed(i)),
                            key=lambda p: (-p[0], str(p[1].id)))[:2]  # fmt: skip
            for sim, info in ranked:
                related.append((score * (0.5 + sim), info.id, f"By an artist related to {name}, from your "
                                                               f"{ctx.label} listening"))  # fmt: skip
    related.sort(key=lambda p: (-p[0], str(p[1])))
    candidates.extend((t, reason) for _, t, reason in related)
    blocked_tracks, blocked_artists = ctx.blocked()
    live = _live(db, ctx.user, [t for t, _ in candidates])
    seen: set[uuid.UUID] = set()
    for track_id, reason in candidates:
        if track_id in seen or track_id not in live or track_id in ctx.played or track_id in blocked_tracks:
            continue
        if track_id in ctx.sc.exclusions.track_ids:
            continue
        known = index.tracks.get(track_id)
        if known is not None and any(a in blocked_artists for a in known.artists):
            continue
        seen.add(track_id)
        built.rows.append(_suggestion(_key(track_id), reason))
        if len(built.rows) >= ctx.limit:
            break
    return built


_BUILDERS = {"authentic": _authentic, "historical_library": _historical_library, "era_discovery": _era_discovery,
             "then_and_now": _then_and_now, "extended": _extended}  # fmt: skip


def build(db: Session, user: User, period: Period, mode: str = "authentic", *, limit: int = 50,
          sc: HistoryScope | None = None) -> Built:  # fmt: skip
    """The rows of ``mode`` for ``period`` with the mode's notes (see the module docstring)."""
    if mode not in MODES:
        raise ValidationFailed({"mode": [f"one of {', '.join(MODES)}"]})
    limit = max(1, min(int(limit), MAX_LIMIT))
    sc = sc or history.scope(db, user)
    prof = analytics.profile(db, user, sc, period.start_day, period.end_day,
                             dimensions=("artists", "genres", "decades"), discoveries=False, top=50)  # fmt: skip
    visible = history.visible_rows(db, sc, list(prof.rows.values()))
    played = {t: r for t, r in visible.tracks.items() if r.plays > 0}
    ctx = _Context(db, user, sc, period, prof, played, limit)
    built = _BUILDERS[mode](ctx)
    built.hidden = prof.hidden
    if not prof.plays:
        built.notes.append({"code": "no_plays", "message": "Nothing was played in this period, so there is nothing "
                            "to base suggestions on."})  # fmt: skip
    return built


def for_period(
    db: Session, user: User, period: Period, mode: str = "authentic", *, limit: int = 50
) -> list[Row]:
    """Rows for ``period`` in ``mode`` (:data:`MODES`): ``authentic`` rows are ``memory`` rows with ``played``
    evidence; every other mode's rows are ``recommendation`` (or ``owned_then``) rows with a ``reason`` in their
    evidence ("Released in 2016, like your 2016 favorites") and ``recommended`` evidence (``owned_then`` rows of
    recordings played then carry ``owned`` and ``played`` instead). Owned by BE (eras). Map them with
    ``items.resolve``."""
    return build(db, user, period, mode, limit=limit).rows


def recommendations(db: Session, user: User, period: Period, mode: str = "authentic", *, limit: int = 50
                    ) -> dict[str, Any]:  # fmt: skip
    """``GET /timemachine/recommendations``: ``{period, mode, mode_label, verified, coverage, items, hidden,
    references, notes, warnings}``; only ``authentic`` lists are ``verified`` memories, the others are suggestions."""
    from sonara.services.timemachine import coverage

    sc = history.scope(db, user)
    built = build(db, user, period, mode, limit=limit, sc=sc)
    resolved = items.resolve(db, user, built.rows)
    cov = coverage.for_period(db, sc, period)
    warnings = list(cov.get("warnings", []))
    hidden = built.hidden + resolved.hidden
    if hidden and not any(w["code"] == "restricted_hidden" for w in warnings):
        warnings.append(registry.warning("restricted_hidden"))
    return {"period": period.out(), "mode": mode, "mode_label": MODE_LABELS[mode], "verified": mode == "authentic",
            "coverage": {"state": cov["state"], "counts": cov["counts"], "covered_days": cov["covered_days"],
                         "days": cov["days"]},
            "items": [i.out() for i in resolved.items], "hidden": hidden, "references": resolved.references,
            "notes": built.notes, "warnings": warnings}  # fmt: skip
