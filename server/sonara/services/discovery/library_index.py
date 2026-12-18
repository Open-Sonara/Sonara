"""A compact in-memory view of the playable library used by recommendations and radio.

Each available track is reduced to its artists, album, genres (with their parent genres), effective moods,
era year and audio features. The index is cached per process for a few minutes and rebuilt when the library
changes size or tracks are updated. It holds only what the session may see, so there is one for each set of
restrictions: a person's recommendations never come from music an administrator hid from them.

Similarity between two tracks combines genres, moods, shared artists, the sound (tempo, energy,
danceability, key) and era. It is a hand-built "sound profile", not a machine-learned embedding.
"""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import AudioFeatures, Track, TrackArtist
from sonara.services import restrictions
from sonara.services.discovery.rules import year_expr
from sonara.services.metadata import categories, genres

CACHE_SECONDS = 300
CACHE_SLOTS = 4  # sets of restrictions in use at once; each index holds a large part of the library in memory
_lock = threading.Lock()
_Restriction = tuple[bool, tuple[str, ...]]
_cache: OrderedDict[_Restriction, tuple[tuple[int, datetime | None], float, LibraryIndex]] = OrderedDict()


@dataclass(slots=True)
class TrackInfo:
    id: uuid.UUID
    artists: tuple[uuid.UUID, ...]
    album_id: uuid.UUID | None
    genres: frozenset[uuid.UUID]
    moods: frozenset[uuid.UUID]
    year: int | None
    duration_ms: int | None
    added_at: datetime
    bpm: float | None = None
    energy: float | None = None
    danceability: float | None = None
    camelot: str | None = None
    composition: uuid.UUID | None = None  # Phase 18: the composition it performs
    versions: tuple[str, ...] = ()  # its version types


@dataclass(slots=True)
class LibraryIndex:
    tracks: dict[uuid.UUID, TrackInfo] = field(default_factory=dict)
    by_artist: dict[uuid.UUID, list[uuid.UUID]] = field(default_factory=lambda: defaultdict(list))
    by_genre: dict[uuid.UUID, list[uuid.UUID]] = field(default_factory=lambda: defaultdict(list))
    by_mood: dict[uuid.UUID, list[uuid.UUID]] = field(default_factory=lambda: defaultdict(list))
    genre_parents: dict[uuid.UUID, uuid.UUID | None] = field(default_factory=dict)


def _signature(db: Session) -> tuple[int, datetime | None]:
    count, newest = db.execute(
        select(func.count(Track.id), func.max(Track.updated_at)).where(Track.available.is_(True))
    ).one()
    return int(count), newest


def build(db: Session) -> LibraryIndex:
    index = LibraryIndex()
    rows = db.execute(
        select(Track.id, Track.album_id, year_expr(), Track.duration_ms, Track.added_at).where(
            Track.available.is_(True)
        )
    ).all()
    ids = [r[0] for r in rows]
    artists: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for track_id, artist_id in db.execute(
        select(TrackArtist.track_id, TrackArtist.artist_id).order_by(
            TrackArtist.role.desc(), TrackArtist.position
        )
    ).all():
        artists[track_id].append(artist_id)
    genre_index = genres.GenreIndex.load(db)
    index.genre_parents = dict(genre_index.parents)
    track_genres: dict[uuid.UUID, set[uuid.UUID]] = {}
    for start in range(0, len(ids), 5000):
        chunk = ids[start : start + 5000]
        for track_id, items in genres.track_genres(db, chunk).items():
            expanded: set[uuid.UUID] = set()
            for genre, _, _ in items:
                cursor: uuid.UUID | None = genre.id
                while cursor is not None and cursor not in expanded:
                    expanded.add(cursor)
                    cursor = genre_index.parents.get(cursor)
            track_genres[track_id] = expanded
    moods = categories.effective_moods(db, ids)
    features = {
        track_id: (bpm, energy, dance, camelot)
        for track_id, bpm, energy, dance, camelot in db.execute(
            select(
                Track.id,
                AudioFeatures.bpm,
                AudioFeatures.energy,
                AudioFeatures.danceability,
                AudioFeatures.camelot,
            )
            .join(AudioFeatures, AudioFeatures.audio_file_id == Track.primary_audio_file_id)
            .where(Track.available.is_(True), AudioFeatures.status == "ok")
        ).all()
    }
    from sonara.services.versions.service import active_types, primary_compositions

    compositions = primary_compositions(db, ids)
    version_types = active_types(db, ids)
    for track_id, album_id, year, duration, added in rows:
        bpm, energy, dance, camelot = features.get(track_id, (None, None, None, None))
        info = TrackInfo(
            id=track_id, artists=tuple(dict.fromkeys(artists.get(track_id, []))), album_id=album_id,
            genres=frozenset(track_genres.get(track_id, set())), moods=frozenset(moods.get(track_id, [])),
            year=int(year) if year else None, duration_ms=duration, added_at=added, bpm=bpm, energy=energy,
            danceability=dance, camelot=camelot, composition=compositions.get(track_id),
            versions=tuple(version_types.get(track_id, ())),
        )  # fmt: skip
        index.tracks[track_id] = info
        for artist_id in info.artists:
            index.by_artist[artist_id].append(track_id)
        for genre_id in info.genres:
            index.by_genre[genre_id].append(track_id)
        for mood_id in info.moods:
            index.by_mood[mood_id].append(track_id)
    return index


def _restriction(db: Session) -> _Restriction:
    r = restrictions.current(db)
    if r is None:
        return False, ()
    return r.hide_explicit, tuple(sorted(str(root) for root in r.library_root_ids))


def load(db: Session) -> LibraryIndex:
    """The cached index of what this session may see, rebuilt when it is older than a few minutes or the library
    changed."""
    who, signature = _restriction(db), _signature(db)
    with _lock:
        now = time.monotonic()
        for key in [k for k, (_, at, _) in _cache.items() if now - at >= CACHE_SECONDS]:
            del _cache[key]
        found = _cache.get(who)
        if found is not None and found[0] == signature:
            _cache.move_to_end(who)
            return found[2]
    index = build(db)
    with _lock:
        _cache[who] = (signature, time.monotonic(), index)
        _cache.move_to_end(who)
        while len(_cache) > CACHE_SLOTS:
            _cache.popitem(last=False)
    return index


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# --- similarity ------------------------------------------------------------------------------------------------


def _jaccard(a: frozenset[uuid.UUID], b: frozenset[uuid.UUID]) -> float:
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def _camelot(a: str, b: str) -> float:
    """1 for the same key, 0.8 for harmonic neighbours on the Camelot wheel, else 0.3."""
    if a == b:
        return 1.0
    na, la, nb, lb = int(a[:-1]), a[-1], int(b[:-1]), b[-1]
    if la == lb and min((na - nb) % 12, (nb - na) % 12) == 1:
        return 0.8
    if na == nb:
        return 0.8
    return 0.3


def sound_similarity(a: TrackInfo, b: TrackInfo) -> float | None:
    parts: list[float] = []
    if a.bpm and b.bpm:
        octaves = abs(math.log2(a.bpm / b.bpm))
        octaves = min(octaves, abs(octaves - 1))  # half/double time counts as close
        parts.append(max(0.0, 1.0 - octaves / 0.3))
    if a.energy is not None and b.energy is not None:
        parts.append(1.0 - abs(a.energy - b.energy))
    if a.danceability is not None and b.danceability is not None:
        parts.append(1.0 - abs(a.danceability - b.danceability))
    if a.camelot and b.camelot:
        parts.append(_camelot(a.camelot, b.camelot))
    return sum(parts) / len(parts) if parts else None


def similarity(a: TrackInfo, b: TrackInfo) -> float:
    """0-1 likeness of two tracks; components either track lacks are left out and the rest re-weighted."""
    total = weights = 0.0
    if a.genres and b.genres:
        total, weights = total + 0.35 * _jaccard(a.genres, b.genres), weights + 0.35
    if a.moods and b.moods:
        total, weights = total + 0.15 * _jaccard(a.moods, b.moods), weights + 0.15
    total += 0.15 * (1.0 if set(a.artists) & set(b.artists) else 0.0)
    weights += 0.15
    sound = sound_similarity(a, b)
    if sound is not None:
        total, weights = total + 0.25 * sound, weights + 0.25
    if a.year and b.year:
        total, weights = total + 0.10 * max(0.0, 1.0 - abs(a.year - b.year) / 20.0), weights + 0.10
    return total / weights if weights else 0.0
