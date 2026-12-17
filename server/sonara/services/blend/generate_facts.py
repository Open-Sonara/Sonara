"""What making a playlist needs to know about recordings (decisions §7.1, §7.5): :class:`Facts` per recording key, read
in batches, and lookups of library tracks by artist or at random. Facts about the music only: nothing here knows who
listens to what.

Everything is read in an unrestricted session (jobs only, BT1). What each participant may see comes from
:meth:`Catalog.seen_by`, with that person's own restrictions.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Text, cast, func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    AudioFeatures,
    ExternalRecording,
    Genre,
    RecordingRelationship,
    Track,
    TrackArtist,
)
from sonara.services import restrictions
from sonara.services import statistics as stats
from sonara.services.library.text import fold
from sonara.services.metadata import categories, genres
from sonara.services.timemachine import keys
from sonara.services.versions.service import active_types

__all__ = ["BATCH", "Catalog", "Facts"]

BATCH = 5000  # recordings read at once
MAIN_ROLES = ("primary",)


@dataclass(slots=True)
class Facts:
    """One recording. Ids are strings, as in taste documents. ``artists``: who it's by, the main ones first
    (``main``: how many of them are main artists); for a recording outside the library folded names
    (``~name``), so caps work there too. ``genres`` include the genres above them. ``works``: compositions it has a
    **confirmed** link to (BT11). ``same``: identifiers it shares with other releases of the very same recording.
    ``here``: it's in the library and its file is known; trouble with a storage doesn't change that (BT24)."""

    key: str
    track_id: uuid.UUID | None = None
    external_id: uuid.UUID | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None
    artists: tuple[str, ...] = ()
    main: int = 1
    album_id: str | None = None
    genres: frozenset[str] = frozenset()
    moods: frozenset[str] = frozenset()
    languages: frozenset[str] = frozenset()
    year: int | None = None
    added_at: datetime | None = None
    bpm: float | None = None
    energy: float | None = None
    danceability: float | None = None
    camelot: str | None = None
    works: tuple[str, ...] = ()
    versions: frozenset[str] = frozenset()
    same: frozenset[str] = frozenset()
    explicit: bool | None = None
    here: bool = False

    @property
    def by(self) -> tuple[str, ...]:
        """The main artists."""
        return self.artists[: self.main]

    @property
    def decade(self) -> int | None:
        return self.year - self.year % 10 if self.year else None

    @property
    def analyzed(self) -> bool:
        return self.bpm is not None or self.energy is not None or self.danceability is not None


class Catalog:
    """Facts read once and kept for one run. ``sound`` False (the server's ``advanced_analysis`` is off): tempo,
    energy, key and moods aren't read, so likeness rests on genres, artists and years."""

    def __init__(self, db: Session, *, sound: bool = True) -> None:
        self.db = db
        self.sound = sound
        self._facts: dict[str, Facts] = {}
        self._canonical: dict[str, str] = {}
        self._genres: genres.GenreIndex | None = None
        self._above: dict[uuid.UUID, frozenset[str]] = {}
        self._artist_ids: dict[str, str] = {}

    # --- reading ----------------------------------------------------------------------------------------------------

    def load(self, wanted: Iterable[str]) -> None:
        """Read the facts of these recording keys. An outside recording that is in the library by now counts as that
        track (:meth:`canonical`); ``s:`` keys (text of an unmatched play) and deleted tracks have none."""
        new = [k for k in dict.fromkeys(wanted) if k not in self._canonical]
        tracks: list[uuid.UUID] = []
        outside: list[uuid.UUID] = []
        for key in new:
            self._canonical[key] = key
            track_id, external_id = _ids(key)
            if track_id is not None:
                tracks.append(track_id)
            elif external_id is not None:
                outside.append(external_id)
        for start in range(0, len(outside), BATCH):
            tracks += self._load_outside(outside[start : start + BATCH])
        missing = [t for t in dict.fromkeys(tracks) if f"t:{t}" not in self._facts]
        for start in range(0, len(missing), BATCH):
            self._load_tracks(missing[start : start + BATCH])
        for key, to in list(
            self._canonical.items()
        ):  # an outside recording whose track is gone stays outside
            if to != key and not ((facts := self._facts.get(to)) is not None and facts.here):
                self._canonical[key] = key

    def canonical(self, key: str) -> str:
        """The key this recording goes by here (``x:`` → ``t:`` once it's in the library)."""
        return self._canonical.get(key, key)

    def get(self, key: str) -> Facts | None:
        return self._facts.get(self.canonical(key))

    def _load_outside(self, ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
        found: list[uuid.UUID] = []
        index = self._genre_index()
        for row in self.db.scalars(select(ExternalRecording).where(in_values(ExternalRecording.id, ids))):
            key = f"x:{row.id}"
            if row.local_track_id is not None:
                self._canonical[key] = f"t:{row.local_track_id}"
                self._canonical.setdefault(f"t:{row.local_track_id}", f"t:{row.local_track_id}")
                found.append(row.local_track_id)
            known = [g for name in row.genres or [] if (g := index.keys.get(genres.genre_key(name)))]
            same = {f"isrc:{row.isrc.upper()}"} if row.isrc else set()
            if row.musicbrainz_recording_id:
                same.add(f"mb:{row.musicbrainz_recording_id}")
            names = [a for a in row.artists or [] if a]
            self._facts[key] = Facts(
                key=key, external_id=row.id, title=row.title, artist=", ".join(names) or None, album=row.album,
                duration_ms=row.duration_ms, artists=self._known_artists(names),
                genres=frozenset().union(*(self._with_parents(g) for g in known)) if known else frozenset(),
                year=row.release_year, same=frozenset(same), explicit=row.explicit,
            )  # fmt: skip
        return found

    def _known_artists(self, names: Sequence[str]) -> tuple[str, ...]:
        """Artists by name: the library's id where exactly one has that name, else a folded name."""
        missing = list(dict.fromkeys(fold(n) for n in names if fold(n) not in self._artist_ids))
        if missing:
            by_name: dict[str, list[str]] = defaultdict(list)
            for artist_id, name in self.db.execute(
                select(Artist.id, Artist.name_normalized).where(in_values(Artist.name_normalized, missing))
            ):
                by_name[name].append(str(artist_id))
            for name in missing:
                ids = by_name.get(name) or []
                self._artist_ids[name] = ids[0] if len(ids) == 1 else f"~{name}"
        return tuple(dict.fromkeys(self._artist_ids[fold(n)] for n in names))

    def _genre_index(self) -> genres.GenreIndex:
        if self._genres is None:
            self._genres = genres.GenreIndex.load(self.db)
        return self._genres

    def _with_parents(self, genre_id: uuid.UUID) -> frozenset[str]:
        if genre_id not in self._above:
            found: list[str] = []
            cursor: uuid.UUID | None = genre_id
            while cursor is not None and str(cursor) not in found:
                found.append(str(cursor))
                cursor = self._genre_index().parents.get(cursor)
            self._above[genre_id] = frozenset(found)
        return self._above[genre_id]

    def genre_names(self, ids: Iterable[str]) -> dict[str, str]:
        wanted = [uuid.UUID(i) for i in ids]
        if not wanted:
            return {}
        return {
            str(i): n for i, n in self.db.execute(select(Genre.id, Genre.name).where(Genre.id.in_(wanted)))
        }

    def artist_names(self, ids: Iterable[str]) -> dict[str, str]:
        wanted = [i for value in dict.fromkeys(ids) if (i := _uuid(value)) is not None]
        if not wanted:
            return {}
        rows = self.db.execute(select(Artist.id, Artist.name).where(in_values(Artist.id, wanted)))
        return {str(i): n for i, n in rows}

    def _load_tracks(self, ids: Sequence[uuid.UUID]) -> None:
        db = self.db
        # (as ``discovery.rules.year_expr``, which reads the album in a subquery; here it's joined)
        year = func.coalesce(Album.original_year, Track.release_year, Album.release_year)
        rows = db.execute(
            select(Track.id, Track.title, Track.album_id, Album.title, year, Track.duration_ms, Track.added_at,
                   Track.explicit, Track.available, Track.deleted_at, Track.isrc, Track.musicbrainz_recording_id)
            .outerjoin(Album, Album.id == Track.album_id)
            .where(in_values(Track.id, ids))
        ).all()  # fmt: skip
        found = [r[0] for r in rows]
        if not found:
            return
        by: dict[uuid.UUID, list[tuple[str, str, bool]]] = defaultdict(list)
        for track_id, artist_id, name, role in db.execute(
            select(TrackArtist.track_id, TrackArtist.artist_id, Artist.name, TrackArtist.role)
            .join(Artist, Artist.id == TrackArtist.artist_id)
            .where(in_values(TrackArtist.track_id, found), TrackArtist.role.in_(("primary", "featured")))
            .order_by(TrackArtist.role.desc(), TrackArtist.position)
        ):
            if all(str(artist_id) != other for other, _, _ in by[track_id]):
                by[track_id].append((str(artist_id), name, role in MAIN_ROLES))
        tags = genres.track_genres(db, found)
        languages = categories.effective_languages(db, found)
        versions = active_types(db, found)
        works = stats.confirmed_compositions(db, found)
        moods: dict[uuid.UUID, list[uuid.UUID]] = {}
        features: dict[uuid.UUID, tuple[Any, ...]] = {}
        if self.sound:
            moods = categories.effective_moods(db, found)
            features = {
                r[0]: tuple(r[1:])
                for r in db.execute(
                    select(Track.id, AudioFeatures.bpm, AudioFeatures.energy, AudioFeatures.danceability,
                           AudioFeatures.camelot)
                    .join(AudioFeatures, AudioFeatures.audio_file_id == Track.primary_audio_file_id)
                    .where(in_values(Track.id, found), AudioFeatures.status == "ok")
                )
            }  # fmt: skip
        mood_slugs = self._mood_slugs() if moods else {}
        for (track_id, title, album_id, album, released, duration, added, explicit, available, deleted, isrc,
             mbid) in rows:  # fmt: skip
            people = by.get(track_id, [])
            bpm, energy, dance, camelot = features.get(track_id, (None, None, None, None))
            same = {f"isrc:{isrc.upper()}"} if isrc else set()
            if mbid:
                same.add(f"mb:{mbid}")
            key = f"t:{track_id}"
            self._canonical.setdefault(key, key)
            self._facts[key] = Facts(
                key=key, track_id=track_id, title=title, artist=", ".join(n for _, n, main in people if main) or None,
                album=album, duration_ms=duration, artists=tuple(a for a, _, _ in people),
                main=sum(1 for _, _, main in people if main) or 1, album_id=str(album_id) if album_id else None,
                genres=frozenset().union(*(self._with_parents(g.id) for g, _, _ in tags[track_id]))
                if tags.get(track_id) else frozenset(),
                moods=frozenset(mood_slugs[m] for m in moods.get(track_id, []) if m in mood_slugs),
                languages=frozenset(code for code, _, _ in languages.get(track_id, [])),
                year=int(released) if released else None, added_at=added, bpm=bpm if bpm and bpm > 0 else None,
                energy=energy, danceability=dance,
                camelot=camelot, works=tuple(str(w) for w in works.get(track_id, [])),
                versions=frozenset(versions.get(track_id, [])), same=frozenset(same), explicit=bool(explicit),
                here=bool(available) and deleted is None,
            )  # fmt: skip

    def _mood_slugs(self) -> dict[uuid.UUID, str]:
        from sonara.models import Mood

        return {row.id: row.slug for row in self.db.execute(select(Mood.id, Mood.slug))}

    # --- who may have it ----------------------------------------------------------------------------------------------

    def seen_by(self, rules: restrictions.Restrictions, wanted: Iterable[str]) -> set[str]:
        """Those of these keys a person with these restrictions may have: in the library under them, and outside recordings
        unless they're marked explicit and the person has explicit music hidden."""
        out: set[str] = set()
        tracks: dict[uuid.UUID, str] = {}
        for key in wanted:
            facts = self.get(key)
            if facts is None:
                continue
            if facts.track_id is None:
                if not (rules.active and rules.hide_explicit and facts.explicit):
                    out.add(key)
            elif not rules.active:
                out.add(key)
            else:
                tracks[facts.track_id] = key
        if tracks:
            table = Track.__table__
            ids = list(tracks)
            for start in range(0, len(ids), BATCH):
                found = self.db.scalars(
                    select(table.c.id).where(
                        in_values(table.c.id, ids[start : start + BATCH]),
                        restrictions.track_clause(rules, table),
                    )
                )
                out.update(tracks[i] for i in found)
        return out

    # --- finding tracks -----------------------------------------------------------------------------------------------

    def by_artists(self, artist_ids: Iterable[str], *, limit_each: int, seed: int) -> dict[str, list[str]]:
        """Up to ``limit_each`` tracks (keys) of each of these artists, in an order the seed decides."""
        ids = [i for value in dict.fromkeys(artist_ids) if (i := _uuid(value)) is not None]
        out: dict[str, list[str]] = defaultdict(list)
        if not ids:
            return out
        order = func.md5(cast(Track.id, Text) + str(seed))
        ranked = (
            select(
                TrackArtist.artist_id,
                Track.id,
                func.row_number().over(partition_by=TrackArtist.artist_id, order_by=order).label("n"),
            )
            .join(Track, Track.id == TrackArtist.track_id)
            .where(in_values(TrackArtist.artist_id, ids), TrackArtist.role == "primary",
                   Track.available.is_(True), Track.deleted_at.is_(None))
            .subquery()
        )  # fmt: skip
        rows = self.db.execute(
            select(ranked.c.artist_id, ranked.c.id)
            .where(ranked.c.n <= limit_each)
            .order_by(ranked.c.artist_id, ranked.c.n)
        )
        for artist_id, track_id in rows:
            out[str(artist_id)].append(f"t:{track_id}")
        return out

    def sample(self, limit: int, *, seed: int) -> list[str]:
        """Library tracks at random (the same ones for the same seed and library)."""
        rows = self.db.scalars(
            select(Track.id)
            .where(Track.available.is_(True), Track.deleted_at.is_(None))
            .order_by(func.md5(cast(Track.id, Text) + str(seed)))
            .limit(limit)
        )
        return [f"t:{i}" for i in rows]

    def versions_of(self, works: Iterable[str]) -> dict[str, list[str]]:
        """The library tracks (keys) with a confirmed link to each of these compositions."""
        ids = [i for value in dict.fromkeys(works) if (i := _uuid(value)) is not None]
        out: dict[str, list[str]] = defaultdict(list)
        for start in range(0, len(ids), BATCH):
            rows = self.db.execute(
                select(RecordingRelationship.composition_id, RecordingRelationship.track_id)
                .join(Track, Track.id == RecordingRelationship.track_id)
                .where(in_values(RecordingRelationship.composition_id, ids[start : start + BATCH]),
                       RecordingRelationship.kind == "recording_of", RecordingRelationship.status == "confirmed",
                       Track.available.is_(True), Track.deleted_at.is_(None))
                .order_by(RecordingRelationship.composition_id, RecordingRelationship.track_id)
            )  # fmt: skip
            for work_id, track_id in rows:
                out[str(work_id)].append(f"t:{track_id}")
        return out


def _ids(key: str) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    try:
        return keys.track_id(key), keys.external_id(key)
    except ValueError:
        return None, None


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None
