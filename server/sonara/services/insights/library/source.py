"""Tracks and files as the query engine's questions need them: what they can be grouped and filtered by, as SQL.

:class:`Tracks` knows every fact of a track by name. Facts with one value per track (its album, its decade, its file's
codec) become a column; the table they are in is joined once, when something asks for them. Facts with several (artists,
genres) come as a list of pairs ``(track_id, id)``: grouping joins it, filtering looks the track up in it, so a filter
never multiplies rows.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy import ColumnElement, String, and_, case, cast, false, func, not_, or_, select, text
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    AudioAnalysisResult,
    AudioFile,
    RecordingQualityStatus,
    RecordingVersionAssignment,
    Track,
    TrackArtist,
    TrackGenre,
)
from sonara.services.insights.library import checks
from sonara.services.insights.library.checks import Reader
from sonara.services.insights.library.formats import FORMATS
from sonara.services.insights.query import filters

__all__ = ["AGES", "DECADES", "LENGTHS", "PLAYS", "Tracks", "library_size"]

Pairs = tuple[tuple[str, str], ...]

_MIN = 60_000
_LENGTHS = ((0, "under_2", "Under 2 minutes"), (2 * _MIN, "2_3", "2 to 3 minutes"), (3 * _MIN, "3_4", "3 to 4 minutes"),
            (4 * _MIN, "4_5", "4 to 5 minutes"), (5 * _MIN, "5_7", "5 to 7 minutes"), (7 * _MIN, "7_10", "7 to 10 minutes"),
            (10 * _MIN, "10_up", "10 minutes and more"))  # fmt: skip
_AGES = ((0, "30", "The last 30 days"), (30, "90", "1 to 3 months ago"), (90, "365", "3 to 12 months ago"),
         (365, "730", "1 to 2 years ago"), (730, "1825", "2 to 5 years ago"), (1825, "older", "More than 5 years ago"))  # fmt: skip
_PLAYS = ((0, "0", "Never"), (1, "1_2", "Once or twice"), (3, "3_9", "3 to 9 times"), (10, "10_24", "10 to 24 times"),
          (25, "25_99", "25 to 99 times"), (100, "100_up", "100 times and more"))  # fmt: skip
LENGTHS, AGES, PLAYS = (tuple((key, label) for _, key, label in steps) for steps in (_LENGTHS, _AGES, _PLAYS))
BEFORE_1950 = "before-1950"  # the ids of services/metadata/eras.py


def _decades() -> Pairs:
    from sonara.core.timeutil import utcnow

    return ((BEFORE_1950, "Before 1950"), *((f"{y}s", f"{y}s") for y in range(1950, utcnow().year + 1, 10)))


DECADES = _decades()


def library_size(db: Session) -> int:
    """About how many tracks there are, without counting them: the planner's number, good enough to judge a question."""
    return max(
        0, int(db.scalar(text("SELECT reltuples FROM pg_class WHERE oid = to_regclass('tracks')")) or 0)
    )


def _steps(column: Any, steps: tuple[tuple[int, str, str], ...]) -> Any:
    return case(*((column >= edge, key) for edge, key, _ in reversed(steps)))


class Tracks:
    """One question about tracks. Ask for columns and conditions first, then build the statement with :meth:`select`:
    it joins what they needed."""

    def __init__(self, reader: Reader) -> None:
        self.reader = reader
        self._joined: dict[str, tuple[Any, ColumnElement[bool]]] = {}

    # --- tables with one row per track ---

    def _one(self, name: str, table: Any, on: Callable[[Any], ColumnElement[bool]]) -> Any:
        if name not in self._joined:
            target = table.alias(name)
            self._joined[name] = (target, on(target))
        return self._joined[name][0].c

    @property
    def album(self) -> Any:
        return self._one("track_album", Album.__table__, lambda t: t.c.id == Track.album_id)

    @property
    def file(self) -> Any:
        return self._one("playing_file", AudioFile.__table__, lambda t: t.c.id == Track.primary_audio_file_id)

    @property
    def quality(self) -> Any:
        return self._one(
            "quality_status", RecordingQualityStatus.__table__, lambda t: t.c.track_id == Track.id
        )

    @property
    def analysis(self) -> Any:
        from sonara.services.quality.analysis import ALGORITHM_VERSION

        file = self.file
        return self._one("file_analysis", AudioAnalysisResult.__table__, lambda t: and_(
            t.c.audio_file_id == file.id, t.c.status == "ok", t.c.algorithm_version == ALGORITHM_VERSION,
            t.c.content_version.is_not_distinct_from(file.media_version)))  # fmt: skip

    @property
    def plays(self) -> Any:
        if "own_plays" not in self._joined:
            found = self.reader.own_plays
            self._joined["own_plays"] = (found, found.c.track_id == Track.id)
        return self._joined["own_plays"][0].c

    @property
    def main_artist(self) -> Any:
        """One of a track's primary artists (the same each time), as ``id``."""
        if "main_artist" not in self._joined:
            link = TrackArtist.__table__
            first = select(link.c.track_id, func.min(cast(link.c.artist_id, String)).label("id")).where(
                link.c.role == "primary").group_by(link.c.track_id).subquery("main_artist")  # fmt: skip
            self._joined["main_artist"] = (first, first.c.track_id == Track.id)
        return self._joined["main_artist"][0].c

    # --- facts with one value ---

    def column(self, name: str) -> Any:
        if name in FORMATS or name == "file_size":
            return FORMATS["size" if name == "file_size" else name].sql(self.file)
        return _COLUMNS[name](self)

    # --- facts with several ---

    def pairs(self, name: str) -> Any:
        return _PAIRS[name](self.reader)

    @staticmethod
    def overlaps(name: str) -> bool:
        return name in _PAIRS

    # --- conditions ---

    def where(self, node: Mapping[str, Any] | None) -> ColumnElement[bool]:
        return filters.compile_sql(dict(node) if node else None, self._leaf)

    def _leaf(self, leaf: dict[str, Any]) -> ColumnElement[bool]:
        name, op, value = str(leaf["field"]), str(leaf["op"]), leaf.get("value")
        if name in ("check", "quality_check"):
            keys = value if isinstance(value, list) else [value]
            found = or_(false(), *(checks.condition(self.reader, checks.get(str(key))) for key in keys))
            return not_(found) if op in ("ne", "not_in") else found
        if name in _IDS and value is not None:
            value = [uuid.UUID(v) for v in value] if isinstance(value, list) else uuid.UUID(str(value))
        if name not in _PAIRS:
            return filters.column_sql(self.column(name), op, value)
        pairs = self.pairs(name)
        having = select(pairs.c.track_id)
        if op in ("empty", "not_empty"):
            some = Track.id.in_(having)
            return not_(some) if op == "empty" else some
        positive = {"ne": "eq", "not_in": "in"}.get(op, op)
        some = Track.id.in_(having.where(filters.column_sql(pairs.c.id, positive, value)))
        return not_(some) if positive != op else some

    # --- the statement ---

    def select(self, *columns: Any, by: Iterable[Any] = (), playable: bool = True) -> Any:
        """``select columns`` from the tracks that can be played, with every table that was needed. ``by``: the pairs to
        group by; a track without any is there once, with a null id. ``playable`` false: every track that isn't in the
        recycle bin."""
        source: Any = select(*columns).select_from(Track)
        for target, on in self._joined.values():
            source = source.outerjoin(target, on)
        for pairs in by:
            source = source.outerjoin(pairs, pairs.c.track_id == Track.id)
        return source.where(Track.available.is_(True) if playable else Track.deleted_at.is_(None))


def _decade(t: Tracks) -> Any:
    year = _year(t)
    return case(
        (year < 1950, BEFORE_1950), (year.is_not(None), func.concat(cast(year - year % 10, String), "s"))
    )


def _year(t: Tracks) -> Any:
    # services/metadata/eras.era_year, whose column types are the same on a joined table
    return func.coalesce(t.album.original_year, Track.release_year, t.album.release_year)


_COLUMNS: dict[str, Callable[[Tracks], Any]] = {
    "album": lambda t: Track.album_id,
    "year": _year,
    "decade": _decade,
    "length": lambda t: _steps(Track.duration_ms, _LENGTHS),
    "duration": lambda t: Track.duration_ms,
    "added_ago": lambda t: case(*(
        (Track.added_at < t.reader.now - timedelta(days=edge), key) for edge, key, _ in reversed(_AGES[1:])
    ), else_=_AGES[0][1]),
    "title": lambda t: Track.title,
    "lyrics": lambda t: func.nullif(Track.lyrics_status, "unknown"),
    "explicit": lambda t: case((Track.explicit.is_(True), "yes"), (Track.explicit.is_(False), "no")),
    "compliance": lambda t: func.coalesce(t.quality.compliance, "unassessed"),
    "tier": lambda t: t.quality.tier_kind,
    "authenticity": lambda t: case(
        (t.analysis.audio_file_id.is_not(None),
         func.coalesce(t.analysis.authenticity_override, t.analysis.authenticity, "not_assessable")),
        else_="not_analyzed"),
    "play_count": lambda t: func.coalesce(t.plays.plays, 0),
    "played_times": lambda t: _steps(func.coalesce(t.plays.plays, 0), _PLAYS),
}  # fmt: skip


def _artist_pairs(_: Reader) -> Any:
    link = TrackArtist.__table__
    return select(link.c.track_id, link.c.artist_id.label("id")).distinct().subquery("by_artist")


def _genre_pairs(_: Reader) -> Any:
    link = TrackGenre.__table__
    return select(link.c.track_id, link.c.genre_id.label("id")).distinct().subquery("by_genre")


def _version_pairs(_: Reader) -> Any:
    kept = RecordingVersionAssignment.__table__
    rows = select(kept.c.track_id, kept.c.version_slug.label("id")).where(kept.c.status != "rejected")
    return rows.distinct().subquery("by_version")


def _language_pairs(_: Reader) -> Any:
    from sonara.services.metadata import categories

    chosen = categories.languages_in_effect()
    return select(chosen.c.track_id, chosen.c.language.label("id")).subquery("by_language")


def _folder_pairs(_: Reader) -> Any:
    file = AudioFile.__table__
    rows = select(file.c.track_id, file.c.library_root_id.label("id")).where(
        file.c.status == "present", file.c.track_id.is_not(None))  # fmt: skip
    return rows.distinct().subquery("by_folder")


_PAIRS: dict[str, Callable[[Reader], Any]] = {
    "artist": _artist_pairs, "genre": _genre_pairs, "version": _version_pairs, "language": _language_pairs,
    "folder": _folder_pairs,
}  # fmt: skip
_IDS = {"album", "artist", "genre", "folder"}
