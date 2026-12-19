"""What the library says about recordings, read once for everything that counts listening: Time Machine's eras and
comparisons, Blend's taste profiles and Insights (Phase 43; the rules: decisions §7).

* :class:`Catalog` gives :class:`TrackFacts`, what Time Machine and Blend read. It is kept exactly as they know it:
  languages that are known (never inferred), moods and activities together.
* :class:`FullCatalog` adds what Insights shows: :class:`FullFacts`.

Artists are who a play is credited to (``statistics.credited_artists``), genres the effective ones
(``statistics.effective_genres``), release years ``metadata.eras.era_year`` and nothing else. Facts aren't filtered:
callers decide what a person may see (``history.visible_rows``).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    AudioFeatures,
    Composition,
    CompositionArtist,
    Genre,
    Mood,
    RecordingArtistCredit,
    RecordingVersionAssignment,
    Track,
    TrackArtist,
    TrackLanguage,
)
from sonara.services import statistics
from sonara.services.analytics.genres import GenreTree
from sonara.services.library.text import fold, search_key, split_artists

NO_VERSION = "none"  # the version-type value of recordings without one
_RELEASE_TYPE_LABELS = {"ep": "EP", "lp": "LP"}


@dataclass(frozen=True)
class TrackFacts:
    """What the catalog says about one library track. ``year`` is the release year as ``metadata.eras.era_year``
    gives it (the original year of a reissue first); ``release_date`` is a full date only when the album has one
    in that year (not a reissue's); ``features`` = (bpm, energy, danceability, loudness_lufs) of
    its primary file, analyzed (estimates)."""

    track_id: uuid.UUID
    artists: tuple[uuid.UUID, ...] = ()
    album_id: uuid.UUID | None = None
    genres: tuple[uuid.UUID, ...] = ()
    year: int | None = None
    release_date: date | None = None
    version_types: tuple[str, ...] = ()
    release_type: str | None = None
    languages: tuple[str, ...] = ()
    moods: tuple[uuid.UUID, ...] = ()
    features: tuple[float | None, ...] | None = None

    @property
    def decade(self) -> str | None:
        return f"{self.year // 10 * 10}s" if self.year else None

    def released_by(self) -> date | None:
        """The latest day it can have been released (a year alone means the year's last day); None when undated."""
        if self.release_date is not None:
            return self.release_date
        return date(self.year, 12, 31) if self.year else None

    def released_from(self) -> date | None:
        """The earliest day it can have been released (a year alone means the year's first day)."""
        if self.release_date is not None:
            return self.release_date
        return date(self.year, 1, 1) if self.year else None

    def values(self, dimension: str) -> list[str]:
        """Its values for a distribution dimension (empty when unknown)."""
        if dimension == "artists":
            return [str(a) for a in self.artists]
        if dimension == "genres":
            return [str(g) for g in self.genres]
        if dimension == "albums":
            return [str(self.album_id)] if self.album_id else []
        if dimension == "decades":
            return [self.decade] if self.decade else []
        if dimension == "version_types":
            return list(self.version_types) or [NO_VERSION]
        if dimension == "release_types":
            return [self.release_type] if self.release_type else []
        if dimension == "languages":
            return list(self.languages)
        if dimension == "moods":
            return [str(m) for m in self.moods]
        return []


class Catalog:
    """Catalog facts and labels of library tracks, each loaded once: share one across the windows of an era analysis
    or the periods of a comparison. Facts aren't filtered (callers decide visibility with ``history.visible_rows``)."""

    CHUNK = 5000

    def __init__(self, db: Session) -> None:
        self.db = db
        self._facts: dict[uuid.UUID, TrackFacts] = {}
        self._labels: dict[tuple[str, str], str | None] = {}

    def facts(self, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, TrackFacts]:
        """Facts of these tracks (tracks that no longer exist are left out)."""
        wanted = list(dict.fromkeys(track_ids))
        missing = [t for t in wanted if t not in self._facts]
        for start in range(0, len(missing), self.CHUNK):
            self._load(missing[start : start + self.CHUNK])
        return {t: self._facts[t] for t in wanted if t in self._facts}

    def releases(self, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, TrackFacts]:
        """Nothing but when these tracks came out (``year`` and ``release_date``), for callers that need no more."""
        from sonara.services.metadata.eras import era_year

        wanted = list(dict.fromkeys(track_ids))
        found = {t: self._facts[t] for t in wanted if t in self._facts}
        missing = [t for t in wanted if t not in found]
        for start in range(0, len(missing), self.CHUNK):
            stmt = (select(Track.id, era_year(Album), Album.release_date).select_from(Track)
                    .outerjoin(Album, Album.id == Track.album_id)
                    .where(in_values(Track.id, missing[start : start + self.CHUNK])))  # fmt: skip
            for track_id, year, released in self.db.execute(stmt).all():
                found[track_id] = TrackFacts(track_id, year=int(year) if year else None,
                                             release_date=_full_date(released, year))  # fmt: skip
        return found

    def _load(self, ids: list[uuid.UUID]) -> None:
        from sonara.services.metadata import categories
        from sonara.services.metadata.eras import era_year
        from sonara.services.versions import service as versions

        db = self.db
        table = Track.__table__
        scope = select(table.c.id).where(in_values(table.c.id, ids))
        base = db.execute(
            select(Track.id, Track.album_id, era_year(Album), Album.release_date, Album.album_type,
                   Album.musicbrainz_release_group_id, Album.release_group_id,
                   Track.primary_audio_file_id)
            .select_from(Track).outerjoin(Album, Album.id == Track.album_id).where(in_values(Track.id, ids))
        ).all()  # fmt: skip
        if not base:
            return
        artists: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        credited = statistics.credited_artists(scope)
        for track_id, artist_id in db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()):
            artists[track_id].add(artist_id)
        genres: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        effective = statistics.effective_genres(scope)
        for track_id, genre_id in db.execute(select(effective.c.track_id, effective.c.genre_id)):
            genres[track_id].add(genre_id)
        languages: dict[uuid.UUID, set[str]] = defaultdict(set)
        for track_id, language in db.execute(select(TrackLanguage.track_id, TrackLanguage.language)
                                             .where(in_values(TrackLanguage.track_id, ids),
                                                    TrackLanguage.status == "known")):  # fmt: skip
            languages[track_id].add(language.lower())
        version_types = versions.active_types(db, ids)
        moods = categories.effective_moods(db, ids)
        files = [r[7] for r in base if r[7] is not None]
        features: dict[uuid.UUID, tuple[float | None, ...]] = {}
        if files:
            for audio_file_id, *values in db.execute(
                select(AudioFeatures.audio_file_id, AudioFeatures.bpm, AudioFeatures.energy,
                       AudioFeatures.danceability, AudioFeatures.loudness_lufs)
                .where(in_values(AudioFeatures.audio_file_id, files), AudioFeatures.status == "ok")
            ):  # fmt: skip
                if any(v is not None for v in values):
                    features[audio_file_id] = tuple(values)
        for track_id, album_id, year, release_date, album_type, mb_group, group_id, file_id in base:
            typed = album_type if album_type and (album_type != "album" or mb_group or group_id) else None
            self._facts[track_id] = TrackFacts(
                track_id=track_id, artists=tuple(sorted(artists.get(track_id, ()), key=str)), album_id=album_id,
                genres=tuple(sorted(genres.get(track_id, ()), key=str)), year=int(year) if year else None,
                release_date=_full_date(release_date, year), version_types=tuple(version_types.get(track_id, ())), release_type=typed,
                languages=tuple(sorted(languages.get(track_id, ()))),
                moods=tuple(sorted(moods.get(track_id, ()), key=str)),
                features=features.get(file_id) if file_id is not None else None,
            )  # fmt: skip

    def labels(self, dimension: str, keys: Iterable[str]) -> dict[str, str | None]:
        """Display names of distribution values (artist and genre names, album titles, …), loaded once."""
        wanted = [k for k in dict.fromkeys(keys) if (dimension, k) not in self._labels]
        if wanted:
            for key, label in _load_labels(self.db, dimension, wanted).items():
                self._labels[(dimension, key)] = label
        return {k: self._labels.get((dimension, k)) for k in keys}


def _full_date(release_date: date | None, year: Any) -> date | None:
    """The album's date, unless it is a reissue's."""
    return release_date if release_date is not None and year and int(year) == release_date.year else None


def _uuids(keys: Sequence[str]) -> list[uuid.UUID]:
    out = []
    for k in keys:
        try:
            out.append(uuid.UUID(k))
        except ValueError:
            continue
    return out


def _load_labels(db: Session, dimension: str, keys: list[str]) -> dict[str, str | None]:
    from sonara.services.videos.captions import label_for

    models: dict[str, tuple[Any, Any]] = {"artists": (Artist.id, Artist.name), "genres": (Genre.id, Genre.name),
                                          "albums": (Album.id, Album.title), "moods": (Mood.id, Mood.name)}  # fmt: skip
    if dimension in models:
        id_col, name_col = models[dimension]
        ids = _uuids(keys)
        found = (
            {str(i): n for i, n in db.execute(select(id_col, name_col).where(in_values(id_col, ids)))}
            if ids
            else {}
        )
        return {k: found.get(k) for k in keys}
    if dimension == "version_types":
        from sonara.services.versions import service as versions

        names = {slug: t.name for slug, t in versions.types_map(db).items()}
        return {k: "No version type" if k == NO_VERSION else names.get(k, k) for k in keys}
    if dimension == "languages":
        return {k: label_for(k) for k in keys}
    if dimension == "release_types":
        return {k: _RELEASE_TYPE_LABELS.get(k, k.replace("_", " ").capitalize()) for k in keys}
    if dimension == "quality":
        return {k: quality_label(k) for k in keys}
    return {k: k for k in keys}  # decades


def quality_label(key: str) -> str:
    if key == "original:lossless":
        return "Original file, lossless"
    if key == "original:lossy":
        return "Original file, lossy"
    if key.startswith("original"):
        return "Original file"
    return f"Converted ({key})"


def moods(db: Session) -> dict[uuid.UUID, Any]:
    """Every mood and listening activity: rows with ``kind`` (``mood`` or ``activity``), ``slug`` and ``name``."""
    return {m.id: m for m in db.execute(select(Mood.id, Mood.kind, Mood.slug, Mood.name))}


def camelot_keys(db: Session, track_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The musical key of each analyzed track, as its Camelot code (``8A``)."""
    table = Track.__table__
    out: dict[uuid.UUID, str] = {}
    for start in range(0, len(track_ids), Catalog.CHUNK):
        for track_id, key in db.execute(
            select(table.c.id, AudioFeatures.camelot)
            .join(AudioFeatures, AudioFeatures.audio_file_id == table.c.primary_audio_file_id)
            .where(in_values(table.c.id, list(track_ids[start : start + Catalog.CHUNK])), AudioFeatures.status == "ok",
                   AudioFeatures.camelot.is_not(None))
        ):  # fmt: skip
            out[track_id] = key
    return out


# --- the full catalog (Insights) ------------------------------------------------------------------------------------

# What listening can be spread over. Values are ids as text, except: languages, version and release types, decades,
# years and keys (codes), labels (folded names) and credits (an artist's id, or ``n:`` and the folded name of someone
# who isn't an artist of the library).
FULL_DIMENSIONS = ("artists", "featured_artists", "albums", "labels", "genres", "subgenres", "decades", "years",
                   "languages", "moods", "activities", "keys", "version_types", "release_types", "works", "producers",
                   "remixers", "composers", "songwriters")  # fmt: skip
CREDIT_DIMENSIONS = {"producers": "producer", "remixers": "remixer", "composers": "composer",
                     "songwriters": "songwriter"}  # fmt: skip
FULL_FEATURES = ("bpm", "energy", "danceability", "loudness", "loudness_range")


@dataclass(frozen=True, slots=True)
class FullFacts:
    """What the catalog says about one library track, for every dimension of :data:`FULL_DIMENSIONS`. Empty means it isn't
    known, never "none": a recording without a version type has the type ``none`` only once versions were looked for.

    ``genres`` are top-level ones, ``subgenres`` those below them. ``languages`` follow
    ``metadata.categories.effective_languages`` (a person's choice, else known, else inferred with confidence:
    ``language_inferred``). ``suggested_types``: the version types among ``version_types`` nobody confirmed.
    ``works``: confirmed compositions. ``sound``: from the analysis (estimates), by :data:`FULL_FEATURES`."""

    track_id: uuid.UUID
    artists: tuple[str, ...] = ()
    featured_artists: tuple[str, ...] = ()
    albums: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    genres: tuple[str, ...] = ()
    subgenres: tuple[str, ...] = ()
    year: int | None = None
    languages: tuple[str, ...] = ()
    language_inferred: bool = False
    moods: tuple[str, ...] = ()
    activities: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()
    version_types: tuple[str, ...] = ()
    suggested_types: tuple[str, ...] = ()
    release_types: tuple[str, ...] = ()
    works: tuple[str, ...] = ()
    producers: tuple[str, ...] = ()
    remixers: tuple[str, ...] = ()
    composers: tuple[str, ...] = ()
    songwriters: tuple[str, ...] = ()
    sound: Mapping[str, float] = field(default_factory=dict)

    @property
    def decades(self) -> tuple[str, ...]:
        return (f"{self.year // 10 * 10}s",) if self.year else ()

    @property
    def years(self) -> tuple[str, ...]:
        return (str(self.year),) if self.year else ()

    def values(self, dimension: str) -> tuple[str, ...]:
        """Its values in ``dimension`` (empty: unknown)."""
        if dimension not in FULL_DIMENSIONS:
            raise ValueError(f"unknown dimension {dimension!r}")
        found: tuple[str, ...] = getattr(self, dimension)
        return found

    def suggested(self, dimension: str) -> tuple[str, ...]:
        """Those of :meth:`values` that only rest on a suggestion or a confident guess."""
        if dimension == "version_types":
            return self.suggested_types
        return self.languages if dimension == "languages" and self.language_inferred else ()


class FullCatalog:
    """:class:`FullFacts` and display names, each loaded once per instance: share one within a request or a job."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.base = Catalog(db)
        self.tree = GenreTree(db)
        self._facts: dict[uuid.UUID, FullFacts] = {}
        self._names: dict[str, str] = {}  # ``n:`` keys as they were credited
        self._label_names: dict[str, str] | None = None
        self._moods: dict[uuid.UUID, Any] | None = None

    def facts(self, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, FullFacts]:
        """Facts of these tracks (tracks that no longer exist are left out)."""
        wanted = list(dict.fromkeys(track_ids))
        missing = [t for t in wanted if t not in self._facts]
        for start in range(0, len(missing), Catalog.CHUNK):
            self._load(missing[start : start + Catalog.CHUNK])
        return {t: self._facts[t] for t in wanted if t in self._facts}

    def _load(self, ids: list[uuid.UUID]) -> None:
        from sonara.services.metadata import categories

        db, base = self.db, self.base.facts(ids)
        if not base:
            return
        present = list(base)
        if self._moods is None:
            self._moods = moods(db)
        kinds = {str(i): m.kind for i, m in self._moods.items()}
        t, a = Track.__table__, Album.__table__
        more = {r.id: r for r in db.execute(
            select(t.c.id, a.c.label, t.c.composer, t.c.versions_checked_at, AudioFeatures.camelot,
                   AudioFeatures.loudness_range_lu)
            .select_from(t).outerjoin(a, a.c.id == t.c.album_id)
            .outerjoin(AudioFeatures, (AudioFeatures.audio_file_id == t.c.primary_audio_file_id)
                       & (AudioFeatures.status == "ok"))
            .where(in_values(t.c.id, present)))}  # fmt: skip
        languages = categories.effective_languages(db, present)
        credits_, featured = self._credits(present)
        works = statistics.confirmed_compositions(db, present)
        self._credit_works(works, credits_)
        self._credit_tags({i: r.composer for i, r in more.items() if r.composer}, credits_)
        suggested = self._suggested_types(present)
        for track_id, f in base.items():
            row = more[track_id]
            tops, subs = self.tree.split(f.genres)
            said = languages.get(track_id, [])
            felt = [str(m) for m in f.moods]
            types = f.version_types or ((NO_VERSION,) if row.versions_checked_at is not None else ())
            sound = {n: float(v) for n, v in zip(FULL_FEATURES, (*(f.features or (None,) * 4), row.loudness_range_lu),
                                                 strict=True) if v is not None and not (n == "bpm" and v <= 0)}  # fmt: skip
            label = search_key(row.label)
            credited = {d: tuple(dict.fromkeys(credits_.get((track_id, role), ())))
                        for d, role in CREDIT_DIMENSIONS.items()}  # fmt: skip
            self._facts[track_id] = FullFacts(
                track_id=track_id, artists=tuple(str(x) for x in f.artists),
                featured_artists=tuple(sorted(featured.get(track_id, ()))),
                albums=(str(f.album_id),) if f.album_id else (), labels=(label,) if label else (), genres=tuple(tops),
                subgenres=tuple(subs), year=f.year, languages=tuple(dict.fromkeys(code.lower() for code, _, _ in said)),
                language_inferred=any(status == "inferred" for _, status, _ in said),
                moods=tuple(m for m in felt if kinds.get(m) == "mood"),
                activities=tuple(m for m in felt if kinds.get(m) == "activity"),
                keys=(row.camelot,) if row.camelot else (), version_types=types,
                suggested_types=tuple(s for s in types if (track_id, s) in suggested),
                release_types=(f.release_type,) if f.release_type else (),
                works=tuple(str(w) for w in works.get(track_id, ())), sound=sound, **credited,
            )  # fmt: skip

    def _credit(self, artist_id: uuid.UUID | None, name: str) -> str | None:
        """The key of someone credited: the artist of the library, else the name."""
        if artist_id is not None:
            return str(artist_id)
        folded = fold(name)
        if not folded:
            return None
        self._names.setdefault(f"n:{folded}", name)
        return f"n:{folded}"

    def _credits(
        self, ids: list[uuid.UUID]
    ) -> tuple[dict[tuple[uuid.UUID, str], list[str]], dict[uuid.UUID, set[str]]]:
        """``({(track, role): keys}, {track: featured artists})`` from the recordings' credits."""
        c = RecordingArtistCredit
        out: dict[tuple[uuid.UUID, str], list[str]] = defaultdict(list)
        featured: dict[uuid.UUID, set[str]] = defaultdict(set)
        rows = self.db.execute(
            select(c.track_id, c.role, c.artist_id, c.name)
            .where(in_values(c.track_id, ids), c.role.in_((*CREDIT_DIMENSIONS.values(), "featured")))
            .order_by(c.track_id, c.role, c.position)
        ).all()
        by_name = self._artists_called(name for _, _, artist_id, name in rows if artist_id is None)
        for track_id, role, artist_id, name in rows:
            found = artist_id or by_name.get(fold(name))
            if role == "featured":
                if found is not None:
                    featured[track_id].add(str(found))
            elif (key := self._credit(found, name)) is not None:
                out[(track_id, role)].append(key)
        for track_id, artist_id in self.db.execute(
            select(TrackArtist.track_id, TrackArtist.artist_id).where(
                in_values(TrackArtist.track_id, ids), TrackArtist.role == "featured"
            )
        ):
            featured[track_id].add(str(artist_id))
        return out, featured

    def _credit_works(
        self, works: Mapping[uuid.UUID, list[uuid.UUID]], out: dict[tuple[uuid.UUID, str], list[str]]
    ) -> None:
        """Composers and songwriters of the confirmed works count for the recordings of them."""
        wanted = list({w for found in works.values() for w in found})
        if not wanted:
            return
        c = CompositionArtist
        of: dict[uuid.UUID, list[tuple[str, uuid.UUID | None, str]]] = defaultdict(list)
        for work_id, role, artist_id, name in self.db.execute(
            select(c.composition_id, c.role, c.artist_id, c.name)
            .where(in_values(c.composition_id, wanted), c.role.in_(("composer", "songwriter")))
            .order_by(c.composition_id, c.role, c.position)
        ):
            of[work_id].append((role, artist_id, name))
        by_name = self._artists_called(
            n for found in of.values() for _, artist_id, n in found if artist_id is None
        )
        for track_id, found in works.items():
            for work_id in found:
                for role, artist_id, name in of.get(work_id, ()):
                    if (key := self._credit(artist_id or by_name.get(fold(name)), name)) is not None:
                        out[(track_id, role)].append(key)

    def _credit_tags(self, composers: Mapping[uuid.UUID, str],
                     out: dict[tuple[uuid.UUID, str], list[str]]) -> None:  # fmt: skip
        """Composers the files' tags name (``tracks.composer``, text)."""
        split = {track_id: split_artists(text) for track_id, text in composers.items()}
        by_name = self._artists_called(n for names in split.values() for n in names)
        for track_id, names in split.items():
            for name in names:
                if (key := self._credit(by_name.get(fold(name)), name)) is not None:
                    out[(track_id, "composer")].append(key)

    def _artists_called(self, names: Iterable[str]) -> dict[str, uuid.UUID]:
        return artists_named(self.db, names)

    def _suggested_types(self, ids: list[uuid.UUID]) -> set[tuple[uuid.UUID, str]]:
        v = RecordingVersionAssignment
        stmt = select(v.track_id, v.version_slug).where(in_values(v.track_id, ids), v.status == "suggested")
        return {(track_id, slug) for track_id, slug in self.db.execute(stmt)}

    def labels(self, dimension: str, keys: Iterable[str]) -> dict[str, str | None]:
        """Display names of a dimension's values (None: it no longer exists)."""
        keys = list(dict.fromkeys(keys))
        if dimension == "labels":
            names = self._record_labels()
            return {k: names.get(k) for k in keys}
        if dimension == "subgenres":
            return self.base.labels("genres", keys)
        if dimension == "activities":
            return self.base.labels("moods", keys)
        if dimension == "works":
            return self._works(keys)
        if dimension in ("featured_artists", *CREDIT_DIMENSIONS):
            known = self.base.labels("artists", [k for k in keys if not k.startswith("n:")])
            return {k: self._names.get(k) if k.startswith("n:") else known.get(k) for k in keys}
        return self.base.labels(dimension, keys)

    def _works(self, keys: list[str]) -> dict[str, str | None]:
        ids = _uuids(keys)
        found = dict(self.db.execute(select(Composition.id, Composition.title)
                                     .where(in_values(Composition.id, ids))).all()) if ids else {}  # fmt: skip
        return {k: found.get(uuid.UUID(k)) for k in keys}

    def _record_labels(self) -> dict[str, str]:
        """Record labels by folded name, each spelled the way most albums of the library do."""
        if self._label_names is None:
            spellings: dict[str, tuple[int, str]] = {}
            stmt = select(Album.label, func.count()).where(Album.label.is_not(None)).group_by(Album.label)
            for name, count in self.db.execute(stmt):
                key = search_key(name)
                best = spellings.get(key)
                if name and key and (best is None or (-count, name) < (-best[0], best[1])):
                    spellings[key] = (count, name)
            self._label_names = {k: name.strip() for k, (_, name) in spellings.items()}
        return self._label_names


def artists_named(db: Session, names: Iterable[str]) -> dict[str, uuid.UUID]:
    """``{folded name: artist id}`` of the library's artists with exactly these names (none when two share it)."""
    table = Artist.__table__
    wanted = [n for n in dict.fromkeys(fold(name) for name in names) if n]
    found: dict[str, list[uuid.UUID]] = defaultdict(list)
    if wanted:
        for name, artist_id in db.execute(
            select(table.c.name_normalized, table.c.id).where(in_values(table.c.name_normalized, wanted))
        ):
            found[name].append(artist_id)
    return {name: ids[0] for name, ids in found.items() if len(ids) == 1}
