"""One thing the catalog says about many recordings at a time (Phase 43).

``catalog.FullCatalog`` reads everything about a recording together: right for a page about one recording or a session. A
ranking by label needs the labels of ten thousand recordings and nothing else: :class:`Columns` reads just those. Both give the
same values, by the same rules (``tests/integration/test_analytics_columns.py`` holds the two together).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    Album,
    AudioFeatures,
    RecordingVersionAssignment,
    Track,
)
from sonara.services import statistics
from sonara.services.analytics import buckets
from sonara.services.analytics.catalog import (
    CREDIT_DIMENSIONS,
    FULL_DIMENSIONS,
    FULL_FEATURES,
    NO_VERSION,
    Catalog,
    FullCatalog,
    moods,
)
from sonara.services.library.text import search_key

__all__ = ["COLUMNS", "Columns", "Values"]

Values = Mapping[uuid.UUID, tuple[str, ...]]

# What can be read: every dimension of the catalog, and the steps its measured numbers fall into
COLUMNS = (*FULL_DIMENSIONS, *FULL_FEATURES)

# Read together, because they come from the same rows
_TOGETHER: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(("genres", "subgenres"), ("genres", "subgenres")),
    **dict.fromkeys(("years", "decades"), ("years", "decades")),
    **dict.fromkeys(("moods", "activities"), ("moods", "activities")),
    **dict.fromkeys(("albums", "labels", "release_types"), ("albums", "labels", "release_types")),
    **dict.fromkeys(("producers", "remixers"), ("producers", "remixers")),
    **dict.fromkeys(("composers", "songwriters"), ("composers", "songwriters")),
}


class Columns:
    """Values by recording, one dimension at a time, each read once per instance: share one within a request."""

    def __init__(self, db: Session, catalog: FullCatalog | None = None) -> None:
        self.db = db
        self.catalog = catalog or FullCatalog(db)
        self._read: dict[str, dict[uuid.UUID, tuple[str, ...]]] = defaultdict(dict)
        self._suggested: dict[str, set[uuid.UUID]] = defaultdict(set)
        self._suggested_types: dict[uuid.UUID, frozenset[str]] = {}
        self._numbers: dict[uuid.UUID, tuple[float | None, ...]] = {}

    def of(self, dimension: str, track_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, tuple[str, ...]]:
        """The values of each track in ``dimension`` (:data:`COLUMNS`); empty: not known. The steps of ``bpm``, ``energy``…
        are named as in ``analytics.buckets``."""
        wanted = list(dict.fromkeys(track_ids))
        have = self.read(dimension, wanted)
        return {t: have[t] for t in wanted}

    def read(self, dimension: str, track_ids: Iterable[uuid.UUID]) -> Values:
        """:meth:`of` for these tracks, with whatever else was read already: nothing is copied."""
        if dimension not in COLUMNS:
            raise ValueError(f"unknown dimension {dimension!r}")
        have = self._read[dimension]
        if isinstance(track_ids, set | frozenset | dict):  # (the hashes of the ids are there already)
            missing = list(set(track_ids).difference(have))
        else:
            missing = list(dict.fromkeys(t for t in track_ids if t not in have))
        for start in range(0, len(missing), Catalog.CHUNK):
            part = missing[start : start + Catalog.CHUNK]
            together = _TOGETHER.get(dimension, (dimension,))
            found = _LOADERS[dimension](self, part)
            for name in together:
                values = found.get(name, {})
                self._read[name].update((t, tuple(values.get(t, ()))) for t in part)
        return have

    def sound(self, track_ids: Iterable[uuid.UUID]) -> Mapping[uuid.UUID, tuple[float | None, ...]]:
        """What was measured of each analyzed recording, in the order of ``FULL_FEATURES`` (others may be in it, too)."""
        self.read("keys", track_ids)
        return self._numbers

    def suggested(self, dimension: str, track_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
        """Those whose values in ``dimension`` rest on a suggestion or a confident guess alone (version types nobody
        confirmed, languages told from the text)."""
        wanted = set(track_ids)
        if dimension not in ("version_types", "languages"):
            return set()
        self.read(dimension, wanted)
        return wanted & self._suggested[dimension]

    def suggested_types(self, track_ids: Iterable[uuid.UUID]) -> Mapping[uuid.UUID, frozenset[str]]:
        """The version types nobody confirmed, of the recordings that have some (others may be in it, too)."""
        self.read("version_types", track_ids)
        return self._suggested_types

    def labels(self, dimension: str, keys: Iterable[str]) -> dict[str, str | None]:
        return self.catalog.labels(dimension, keys)


Found = dict[str, Mapping[uuid.UUID, Sequence[str]]]


def _artists(c: Columns, ids: list[uuid.UUID]) -> Found:
    out: dict[uuid.UUID, set[str]] = defaultdict(set)
    table = Track.__table__
    credited = statistics.credited_artists(select(table.c.id).where(in_values(table.c.id, ids)))
    for track_id, artist_id in c.db.execute(select(credited.c.track_id, credited.c.artist_id).distinct()):
        out[track_id].add(str(artist_id))
    return {"artists": {t: sorted(found) for t, found in out.items()}}


def _featured(c: Columns, ids: list[uuid.UUID]) -> Found:
    _, featured = c.catalog._credits(ids)
    return {"featured_artists": {t: sorted(found) for t, found in featured.items()}}


def _releases(c: Columns, ids: list[uuid.UUID]) -> Found:
    t, a = Track.__table__, Album.__table__
    albums, labels, types = {}, {}, {}
    folded: dict[str, str] = {}
    for track_id, album_id, label, kind, mb_group, group in c.db.execute(
        select(t.c.id, t.c.album_id, a.c.label, a.c.album_type, a.c.musicbrainz_release_group_id, a.c.release_group_id)
        .join(a, a.c.id == t.c.album_id)
        .where(in_values(t.c.id, ids))
    ):  # fmt: skip
        albums[track_id] = (str(album_id),)
        if label:
            key = folded.setdefault(label, search_key(label))
            if key:
                labels[track_id] = (key,)
        if kind and (kind != "album" or mb_group or group):  # "album" is also what nobody said anything about
            types[track_id] = (kind,)
    return {"albums": albums, "labels": labels, "release_types": types}


def _genres(c: Columns, ids: list[uuid.UUID]) -> Found:
    table = Track.__table__
    of: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    effective = statistics.effective_genres(select(table.c.id).where(in_values(table.c.id, ids)))
    for track_id, genre_id in c.db.execute(select(effective.c.track_id, effective.c.genre_id)):
        of[track_id].add(genre_id)
    split = {t: c.catalog.tree.split(found) for t, found in of.items()}
    return {"genres": {t: tops for t, (tops, _) in split.items()},
            "subgenres": {t: subs for t, (_, subs) in split.items()}}  # fmt: skip


def _years(c: Columns, ids: list[uuid.UUID]) -> Found:
    from sonara.services.metadata.eras import era_year

    years = {}
    for track_id, year in c.db.execute(
        select(Track.id, era_year(Album))
        .select_from(Track)
        .outerjoin(Album, Album.id == Track.album_id)
        .where(in_values(Track.id, ids))
    ):
        if year:
            years[track_id] = int(year)
    return {"years": {t: (str(y),) for t, y in years.items()},
            "decades": {t: (f"{y // 10 * 10}s",) for t, y in years.items()}}  # fmt: skip


def _languages(c: Columns, ids: list[uuid.UUID]) -> Found:
    from sonara.services.metadata import categories

    said = categories.effective_languages(c.db, ids)
    c._suggested["languages"].update(
        t for t, found in said.items() if any(status == "inferred" for _, status, _ in found)
    )
    return {
        "languages": {
            t: tuple(dict.fromkeys(code.lower() for code, _, _ in found)) for t, found in said.items()
        }
    }


def _moods(c: Columns, ids: list[uuid.UUID]) -> Found:
    from sonara.services.metadata import categories

    if c.catalog._moods is None:
        c.catalog._moods = moods(c.db)
    kinds = {i: m.kind for i, m in c.catalog._moods.items()}
    felt = {t: sorted(found, key=str) for t, found in categories.effective_moods(c.db, ids).items()}
    return {name: {t: tuple(str(m) for m in found if kinds.get(m) == kind) for t, found in felt.items()}
            for name, kind in (("moods", "mood"), ("activities", "activity"))}  # fmt: skip


def _sound(c: Columns, ids: list[uuid.UUID]) -> Found:
    """The keys, and what was measured (``Columns.sound``): from the same rows."""
    t, f = Track.__table__, AudioFeatures.__table__
    found: dict[uuid.UUID, tuple[str, ...]] = {}
    for track_id, camelot, *numbers in c.db.execute(
        select(t.c.id, f.c.camelot, f.c.bpm, f.c.energy, f.c.danceability, f.c.loudness_lufs, f.c.loudness_range_lu)
        .join(f, (f.c.audio_file_id == t.c.primary_audio_file_id) & (f.c.status == "ok"))
        .where(in_values(t.c.id, ids))
    ).all():  # fmt: skip
        c._numbers[track_id] = tuple(None if n is None else float(n) for n in numbers)
        if camelot:
            found[track_id] = (camelot,)
    return {"keys": found}


def _steps(feature: str) -> Callable[[Columns, list[uuid.UUID]], Found]:
    n = FULL_FEATURES.index(feature)

    def load(c: Columns, ids: list[uuid.UUID]) -> Found:
        numbers = c.sound(ids)
        steps = {t: buckets.bucket_of(feature, numbers[t][n]) for t in ids if t in numbers}
        return {feature: {t: (step.key,) for t, step in steps.items() if step is not None}}

    return load


def _versions(c: Columns, ids: list[uuid.UUID]) -> Found:
    v, t = RecordingVersionAssignment, Track.__table__
    checked = set(
        c.db.scalars(
            select(t.c.id).where(in_values(t.c.id, ids), t.c.versions_checked_at.is_not(None))
        )
    )  # fmt: skip
    types: dict[uuid.UUID, list[str]] = defaultdict(list)
    suggested: dict[uuid.UUID, set[str]] = defaultdict(set)
    for track_id, slug, status in c.db.execute(
        select(v.track_id, v.version_slug, v.status)
        .where(in_values(v.track_id, ids), v.status != "rejected")
        .order_by(v.status, v.version_slug)
    ):
        types[track_id].append(slug)
        if status == "suggested":
            suggested[track_id].add(slug)
    c._suggested["version_types"].update(t for t, found in suggested.items() if len(found) == len(types[t]))
    c._suggested_types.update((t, frozenset(found)) for t, found in suggested.items())
    return {"version_types": {t: tuple(types.get(t) or ((NO_VERSION,) if t in checked else ())) for t in ids}}


def _works(c: Columns, ids: list[uuid.UUID]) -> Found:
    found = statistics.confirmed_compositions(c.db, ids)
    return {"works": {t: tuple(str(w) for w in works) for t, works in found.items()}}


def _credits(c: Columns, ids: list[uuid.UUID]) -> Found:
    """Producers and remixers: from the recordings' credits alone."""
    credits_, _ = c.catalog._credits(ids)
    return {
        d: {t: tuple(dict.fromkeys(credits_.get((t, CREDIT_DIMENSIONS[d]), ()))) for t in ids}
        for d in ("producers", "remixers")
    }


def _writers(c: Columns, ids: list[uuid.UUID]) -> Found:
    """Composers and songwriters: from credits, the confirmed works and the files' tags."""
    credits_, _ = c.catalog._credits(ids)
    c.catalog._credit_works(statistics.confirmed_compositions(c.db, ids), credits_)
    t = Track.__table__
    tagged = {i: text for i, text in c.db.execute(
        select(t.c.id, t.c.composer).where(in_values(t.c.id, ids), t.c.composer.is_not(None))) if text}  # fmt: skip
    c.catalog._credit_tags(tagged, credits_)
    return {
        d: {t: tuple(dict.fromkeys(credits_.get((t, CREDIT_DIMENSIONS[d]), ()))) for t in ids}
        for d in ("composers", "songwriters")
    }


_LOADERS: dict[str, Callable[[Columns, list[uuid.UUID]], Found]] = {
    "artists": _artists,
    "featured_artists": _featured,
    **dict.fromkeys(("albums", "labels", "release_types"), _releases),
    **dict.fromkeys(("genres", "subgenres"), _genres),
    **dict.fromkeys(("years", "decades"), _years),
    "languages": _languages,
    **dict.fromkeys(("moods", "activities"), _moods),
    "keys": _sound,
    **{feature: _steps(feature) for feature in FULL_FEATURES},
    "version_types": _versions,
    "works": _works,
    **dict.fromkeys(("producers", "remixers"), _credits),
    **dict.fromkeys(("composers", "songwriters"), _writers),
}
