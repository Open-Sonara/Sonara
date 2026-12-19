"""Smart playlist rules: validation and compilation to SQL.

A rule tree is ``{"match": "all" | "any", "rules": [condition | group, ...]}``; a condition is
``{"field": ..., "op": ..., "value": ..., "value2": ...}``. Groups nest up to four levels deep and a tree holds at
most 50 conditions. Listening fields (plays, skips, last played, liked, rating) are evaluated for one user, the
playlist's owner.

"Does not equal" and "does not contain" also match tracks where the value is unknown.

Phase 37 (Sonara Watch): ``release_date`` compares the album's release date where it's known to the day, and only
the year otherwise (a year counts for a window or a date only when the whole year lies on that side: a 2026 album
isn't "released in the last 7 days" because its day is unknown); a reissue (its original year is earlier than its
date) counts by its original year. Unknown dates match neither ``in_last`` nor ``not_in_last`` (use ``empty``). "Today"
is the playlist owner's, in their time zone. ``artist_followed``, ``artist_monitored`` and ``composition_monitored``
read the owner's own follows, monitored artists and monitored compositions (Watch).

Phase 43 (Sonara Insights): ``plays_in_period`` and ``listened_in_period`` carry a ``period`` (``{"preset": "year"}`` or
``{"from": …, "to": …}``), ``skip_rate`` and ``completion_rate`` may; without one they go by everything the owner played.
These and ``first_played`` are counted as Statistics counts (``listening_rules.py``). ``label`` is the album's.
``artist_explored``: how many of an artist's tracks in the library the owner has played. ``blend_discovery``: a Blend the
owner is in showed it as new. ``original_of_favorite_cover``: the original of a song of which the owner liked a cover.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    String,
    and_,
    case,
    cast,
    extract,
    false,
    func,
    not_,
    null,
    or_,
    select,
    true,
)
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.core.text import storable
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFeatures,
    AudioFile,
    Favorite,
    Genre,
    Mood,
    Tag,
    Track,
    TrackArtist,
    TrackLanguage,
    TrackMood,
    TrackTag,
    UserRating,
    UserTrackStatistics,
)
from sonara.services.discovery import listening_rules
from sonara.services.discovery.listening_rules import Reads
from sonara.services.library.text import fold
from sonara.services.metadata import categories, genres

MAX_DEPTH = 4
MAX_CONDITIONS = 50
TEXT_OPS = ("eq", "ne", "contains", "not_contains")
NUMBER_OPS = ("eq", "ne", "gt", "lt", "between", "empty", "not_empty")
DATE_OPS = ("in_last", "not_in_last", "before", "after", "empty", "not_empty")
REF_OPS = ("eq", "ne")
SET_OPS = ("eq", "ne", "empty", "not_empty")


@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: str
    label: str
    kind: str  # text | number | date | bool | genre | mood | language | tag | artist | album | format | key
    ops: tuple[str, ...]
    personal: bool = False
    unit: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    period: Literal["needed", "possible"] | None = None  # Phase 43: the condition carries a period


FIELDS: dict[str, FieldSpec] = {f.name: f for f in (
    FieldSpec("title", "Title", "text", TEXT_OPS),
    FieldSpec("artist", "Artist", "text", TEXT_OPS),
    FieldSpec("artist_id", "Artist (exact)", "artist", REF_OPS),
    FieldSpec("album", "Album", "text", (*TEXT_OPS, "empty", "not_empty")),
    FieldSpec("album_id", "Album (exact)", "album", REF_OPS),
    FieldSpec("composer", "Composer", "text", (*TEXT_OPS, "empty", "not_empty")),
    FieldSpec("genre", "Genre (includes sub-genres)", "genre", SET_OPS),
    FieldSpec("mood", "Mood or activity", "mood", SET_OPS),
    FieldSpec("language", "Language", "language", SET_OPS),
    FieldSpec("tag", "Custom tag", "tag", SET_OPS),
    FieldSpec("year", "Release year", "number", NUMBER_OPS, minimum=1000, maximum=2100),
    FieldSpec("duration", "Duration", "number", NUMBER_OPS, unit="seconds", minimum=0, maximum=36000),
    FieldSpec("bpm", "BPM", "number", NUMBER_OPS, minimum=0, maximum=400),
    FieldSpec("key", "Musical key (Camelot)", "key", SET_OPS),
    FieldSpec("energy", "Energy (estimate)", "number", NUMBER_OPS, unit="0-1", minimum=0, maximum=1),
    FieldSpec("danceability", "Danceability (estimate)", "number", NUMBER_OPS, unit="0-1", minimum=0, maximum=1),
    FieldSpec("loudness", "Loudness", "number", NUMBER_OPS, unit="LUFS", minimum=-100, maximum=10),
    FieldSpec("added", "Date added", "date", DATE_OPS[:4]),
    FieldSpec("last_played", "Last played", "date", DATE_OPS, personal=True),
    FieldSpec("play_count", "Play count", "number", NUMBER_OPS[:5], personal=True, minimum=0, maximum=1_000_000),
    FieldSpec("skip_count", "Skip count", "number", NUMBER_OPS[:5], personal=True, minimum=0, maximum=1_000_000),
    FieldSpec("favorite", "Liked", "bool", ("eq",), personal=True),
    FieldSpec("rating", "Rating", "number", NUMBER_OPS, personal=True, unit="1-5", minimum=1, maximum=5),
    FieldSpec("format", "Audio format", "format", REF_OPS),
    FieldSpec("lossless", "Lossless", "bool", ("eq",)),
    FieldSpec("bitrate", "Bitrate", "number", NUMBER_OPS, unit="kbps", minimum=0, maximum=100000),
    FieldSpec("sample_rate", "Sample rate", "number", NUMBER_OPS, unit="Hz", minimum=0, maximum=1_000_000),
    FieldSpec("bit_depth", "Bit depth", "number", NUMBER_OPS, minimum=0, maximum=64),
    FieldSpec("explicit", "Explicit", "bool", ("eq", "empty", "not_empty")),
    FieldSpec("version_type", "Version type (cover, nightcore, live…)", "version", SET_OPS),
    FieldSpec("original_missing", "Original recording not in the library", "bool", ("eq",)),
    FieldSpec("composition_genre", "Song genre (the composition's, includes sub-genres)", "genre", SET_OPS),
    # Phase 35 (B1, Sonara Collections): fields over collections and the stored album completeness
    FieldSpec("collection", "In collection (owned recordings it needs)", "collection", SET_OPS),
    FieldSpec("album_completion", "Album completeness", "number", NUMBER_OPS, unit="%", minimum=0, maximum=100),
    FieldSpec("album_complete", "Album complete", "bool", ("eq",)),
    FieldSpec("album_type", "Album type", "album_type", REF_OPS),
    FieldSpec("cloud_replica", "Has a verified cloud copy", "bool", ("eq",)),
    # Phase 35 (B5): a performer of the track is an artist the playlist's owner liked
    FieldSpec("artist_liked", "Artist you liked", "bool", ("eq",), personal=True),
    # Phase 36 (Sonara Quality): the recording's status under its shared quality profile
    FieldSpec("quality_tier", "Quality tier (kind)", "quality_tier", SET_OPS),
    FieldSpec("quality_compliance", "Quality profile compliance", "quality_compliance", REF_OPS),
    FieldSpec("temporary_fallback", "Temporary quality fallback", "bool", ("eq",)),
    # Phase 37 (Sonara Watch): when the release came out (precision-aware), and what the owner follows or monitors
    FieldSpec("release_date", "Release date (the day, or the whole year when only the year is known)", "date", DATE_OPS),
    FieldSpec("artist_followed", "Artist you follow", "bool", ("eq",)),
    FieldSpec("artist_monitored", "Artist you monitor", "bool", ("eq",)),
    FieldSpec("composition_monitored", "Song you monitor (new versions)", "bool", ("eq",)),
    # Phase 43 (Sonara Insights): what the owner played in a period, and what it led to
    FieldSpec("plays_in_period", "Plays in a period", "number", NUMBER_OPS[:5], personal=True, minimum=0,
              maximum=1_000_000, period="needed"),
    FieldSpec("listened_in_period", "Listening time in a period", "number", ("gt", "lt", "between"), personal=True,
              unit="minutes", minimum=0, maximum=10_000_000, period="needed"),
    FieldSpec("skip_rate", "Skip rate", "number", NUMBER_OPS[2:], personal=True, unit="%", minimum=0, maximum=100,
              period="possible"),
    FieldSpec("completion_rate", "Completion rate", "number", NUMBER_OPS[2:], personal=True, unit="%", minimum=0,
              maximum=100, period="possible"),
    FieldSpec("first_played", "First played", "date", DATE_OPS, personal=True),
    FieldSpec("artist_explored", "Share of the artist's tracks you have played", "number", NUMBER_OPS[:5], personal=True,
              unit="%", minimum=0, maximum=100),
    FieldSpec("blend_discovery", "Discovered through a Blend", "bool", ("eq",)),
    FieldSpec("original_of_favorite_cover", "Original of a cover you liked", "bool", ("eq",), personal=True),
    FieldSpec("label", "Record label", "text", (*TEXT_OPS, "empty", "not_empty")),
)}  # fmt: skip
ALBUM_TYPES = ("album", "single", "ep", "compilation", "live", "soundtrack", "remix", "other")
CODECS = ("flac", "alac", "wav", "aiff", "mp3", "aac", "opus", "vorbis", "wma", "ape", "wavpack")
CAMELOT = tuple(f"{n}{m}" for n in range(1, 13) for m in ("A", "B"))
SORTS = ("added", "title", "artist", "album", "year", "last_played", "play_count", "rating", "bpm", "energy",
         "duration", "random", "release_date", "plays_in_period")  # fmt: skip


def _fail(path: str, message: str) -> ValidationFailed:
    return ValidationFailed({f"rules{path}": [message]})


def _number(value: Any, spec: FieldSpec, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _fail(path, f"{spec.label}: enter a number")
    if (spec.minimum is not None and value < spec.minimum) or (
        spec.maximum is not None and value > spec.maximum
    ):
        raise _fail(path, f"{spec.label}: between {spec.minimum:g} and {spec.maximum:g}")
    return float(value)


def _condition(raw: dict[str, Any], path: str, db: Session) -> dict[str, Any]:
    name, op = raw.get("field"), raw.get("op")
    spec = FIELDS.get(str(name))
    if spec is None:
        raise _fail(path, f"unknown field {name!r}")
    if op not in spec.ops:
        raise _fail(path, f"{spec.label}: '{op}' is not available; use one of {', '.join(spec.ops)}")
    out: dict[str, Any] = {"field": spec.name, "op": op}
    if spec.period is not None and (spec.period == "needed" or raw.get("period") is not None):
        if raw.get("period") is None:
            raise _fail(path, f"{spec.label}: choose a period")
        try:
            out["period"] = listening_rules.check_period(raw["period"])
        except ValueError as exc:
            raise _fail(path, f"{spec.label}: {exc}") from None
    if op in ("empty", "not_empty"):
        return out
    value = raw.get("value")
    if spec.kind == "text":
        if not isinstance(value, str) or not value.strip() or len(value) > 300:
            raise _fail(path, f"{spec.label}: enter some text")
        out["value"] = value.strip()
    elif spec.kind == "number":
        out["value"] = _number(value, spec, path)
        if op == "between":
            out["value2"] = _number(raw.get("value2"), spec, path)
            if out["value2"] < out["value"]:
                out["value"], out["value2"] = out["value2"], out["value"]
    elif spec.kind == "date":
        if op in ("in_last", "not_in_last"):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 36500:
                raise _fail(path, f"{spec.label}: a number of days (1-36500)")
            out["value"] = value
        else:
            try:
                day = date.fromisoformat(str(value))
                if day.year == 9999:  # "after" asks for the day behind it
                    raise ValueError
                out["value"] = day.isoformat()
            except ValueError as exc:
                raise _fail(path, f"{spec.label}: a date like 2024-05-31") from exc
    elif spec.kind == "bool":
        if not isinstance(value, bool):
            raise _fail(path, f"{spec.label}: true or false")
        out["value"] = value
    elif spec.kind in ("genre", "mood", "tag", "artist", "album"):
        model: Any = {"genre": Genre, "mood": Mood, "tag": Tag, "artist": Artist, "album": Album}[spec.kind]
        try:
            ident = uuid.UUID(str(value))
        except ValueError as exc:
            raise _fail(path, f"{spec.label}: choose one") from exc
        if db.get(model, ident) is None:
            raise _fail(path, f"{spec.label}: no longer exists")
        out["value"] = str(ident)
    elif spec.kind == "language":
        code = categories.normalize_language(str(value or ""))
        if code is None:
            raise _fail(path, f"{spec.label}: a language code such as en, ja or zxx")
        out["value"] = code
    elif spec.kind == "format":
        if str(value).lower() not in CODECS:
            raise _fail(path, f"{spec.label}: one of {', '.join(CODECS)}")
        out["value"] = str(value).lower()
    elif spec.kind == "version":
        from sonara.models import RecordingVersionType

        if db.get(RecordingVersionType, str(value)) is None:
            raise _fail(path, f"{spec.label}: unknown version type")
        out["value"] = str(value)
    elif spec.kind == "collection":
        from sonara.models import Collection

        try:
            ident = uuid.UUID(str(value))
        except ValueError as exc:
            raise _fail(path, f"{spec.label}: choose one") from exc
        if db.get(Collection, ident) is None:
            raise _fail(path, f"{spec.label}: no longer exists")
        out["value"] = str(ident)
    elif spec.kind == "album_type":
        if str(value) not in ALBUM_TYPES:
            raise _fail(path, f"{spec.label}: one of {', '.join(ALBUM_TYPES)}")
        out["value"] = str(value)
    elif spec.kind in ("quality_tier", "quality_compliance"):
        from sonara.models.quality import COMPLIANCE, TIER_KINDS

        allowed = TIER_KINDS if spec.kind == "quality_tier" else COMPLIANCE
        if str(value) not in allowed:
            raise _fail(path, f"{spec.label}: one of {', '.join(allowed)}")
        out["value"] = str(value)
    elif spec.kind == "key":
        if str(value).upper() not in CAMELOT:
            raise _fail(path, f"{spec.label}: a Camelot code such as 8A or 11B")
        out["value"] = str(value).upper()
    return out


def validate(rules: Any, db: Session) -> dict[str, Any]:
    """Check a rule tree and return its normalized form."""
    count = 0

    def group(raw: Any, path: str, depth: int) -> dict[str, Any]:
        nonlocal count
        if not isinstance(raw, dict):
            raise _fail(path, "a group needs 'match' and 'rules'")
        match = raw.get("match", "all")
        if match not in ("all", "any"):
            raise _fail(path, "'match' is all or any")
        items = raw.get("rules")
        if not isinstance(items, list):
            raise _fail(path, "'rules' must be a list")
        if depth > MAX_DEPTH:
            raise _fail(path, f"groups can be nested at most {MAX_DEPTH} levels deep")
        out = []
        for index, item in enumerate(items):
            child_path = f"{path}.rules[{index}]"
            if isinstance(item, dict) and "rules" in item:
                out.append(group(item, child_path, depth + 1))
            elif isinstance(item, dict):
                count += 1
                if count > MAX_CONDITIONS:
                    raise _fail(path, f"at most {MAX_CONDITIONS} conditions")
                out.append(_condition(item, child_path, db))
            else:
                raise _fail(child_path, "each rule is a condition or a group")
        return {"match": match, "rules": out}

    try:
        storable(rules)
    except ValueError as exc:
        raise _fail("", f"something in it {exc}") from None
    return group(rules, "", 1)


def personal(rules: dict[str, Any]) -> bool:
    """Whether a rule tree uses listening data (so it changes when the owner listens or likes)."""
    for item in rules.get("rules", []):
        if "rules" in item:
            if personal(item):
                return True
        elif FIELDS[item["field"]].personal:
            return True
    return False


# --- compilation --------------------------------------------------------------------------------------------------


def _audio(column: Any) -> Any:
    return select(column).where(AudioFile.id == Track.primary_audio_file_id).scalar_subquery()


def _feature(column: Any) -> Any:
    return (
        select(column)
        .where(AudioFeatures.audio_file_id == Track.primary_audio_file_id, AudioFeatures.status == "ok")
        .scalar_subquery()
    )


def _stat(column: Any, user_id: uuid.UUID) -> Any:
    return (
        select(column)
        .where(UserTrackStatistics.user_id == user_id, UserTrackStatistics.track_id == Track.id)
        .scalar_subquery()
    )


def _album_value(column: Any) -> Any:
    return select(column).where(Album.id == Track.album_id).scalar_subquery()


def year_expr() -> Any:
    """Original release year of the album, else the track's year, else the album's release year."""
    return func.coalesce(
        _album_value(Album.original_year), Track.release_year, _album_value(Album.release_year)
    )


def _number_expr(name: str, user_id: uuid.UUID) -> Any:
    exprs: dict[str, Callable[[], Any]] = {
        "year": year_expr,
        "duration": lambda: Track.duration_ms / 1000.0,
        "bpm": lambda: _feature(AudioFeatures.bpm),
        "energy": lambda: _feature(AudioFeatures.energy),
        "danceability": lambda: _feature(AudioFeatures.danceability),
        "loudness": lambda: _feature(AudioFeatures.loudness_lufs),
        "play_count": lambda: func.coalesce(_stat(UserTrackStatistics.play_count, user_id), 0),
        "skip_count": lambda: func.coalesce(_stat(UserTrackStatistics.skip_count, user_id), 0),
        "rating": lambda: (
            select(UserRating.rating)
            .where(UserRating.user_id == user_id, UserRating.track_id == Track.id)
            .scalar_subquery()
        ),
        "bitrate": lambda: _audio(AudioFile.bitrate_kbps),
        "sample_rate": lambda: _audio(AudioFile.sample_rate_hz),
        "bit_depth": lambda: _audio(AudioFile.bit_depth),
    }
    return exprs[name]()


def _number_sql(expr: Any, op: str, value: Any, value2: Any) -> ColumnElement[bool]:
    """Comparison operators shared by numbers and exact values (codecs, Camelot keys)."""
    if op == "eq":
        return expr == value  # type: ignore[no-any-return]
    if op == "ne":
        return or_(expr != value, expr.is_(None))
    if op == "gt":
        return expr > value  # type: ignore[no-any-return]
    if op == "lt":
        return expr < value  # type: ignore[no-any-return]
    if op == "between":
        return expr.between(value, value2)  # type: ignore[no-any-return]
    if op == "empty":
        return expr.is_(None)  # type: ignore[no-any-return]
    return expr.isnot(None)  # type: ignore[no-any-return]


def _text(expr: Any, op: str, value: Any) -> ColumnElement[bool]:
    key = fold(value or "")
    if op == "eq":
        return expr == key  # type: ignore[no-any-return]
    if op == "ne":
        return or_(expr != key, expr.is_(None))
    if op == "contains":
        return expr.contains(key, autoescape=True)  # type: ignore[no-any-return]
    if op == "not_contains":
        return or_(not_(expr.contains(key, autoescape=True)), expr.is_(None))
    if op == "empty":
        return or_(expr.is_(None), expr == "")
    return and_(expr.isnot(None), expr != "")


def _artist(op: str, value: Any) -> ColumnElement[bool]:
    key = fold(str(value))
    linked = (
        select(TrackArtist.track_id)
        .join(Artist, Artist.id == TrackArtist.artist_id)
        .where(TrackArtist.track_id == Track.id)
    )
    if op == "eq":
        return linked.where(Artist.name_normalized == key).exists()
    if op == "ne":
        return ~linked.where(Artist.name_normalized == key).exists()
    if op == "contains":
        return linked.where(Artist.name_normalized.contains(key, autoescape=True)).exists()
    return ~linked.where(Artist.name_normalized.contains(key, autoescape=True)).exists()


def _date(expr: Any, op: str, value: Any) -> ColumnElement[bool]:
    now = utcnow()
    if op == "in_last":
        return expr >= now - timedelta(days=int(value))  # type: ignore[no-any-return]
    if op == "not_in_last":
        return or_(expr < now - timedelta(days=int(value)), expr.is_(None))
    if op == "empty":
        return expr.is_(None)  # type: ignore[no-any-return]
    if op == "not_empty":
        return expr.isnot(None)  # type: ignore[no-any-return]
    day = datetime.fromisoformat(f"{value}T00:00:00+00:00")
    if op == "before":
        return expr < day  # type: ignore[no-any-return]
    return expr >= day + timedelta(days=1)  # type: ignore[no-any-return]


def _negate(op: str, positive: ColumnElement[bool]) -> ColumnElement[bool]:
    return not_(positive) if op in ("ne", "empty") else positive


def _composition_genre(db: Session, op: str, value: Any) -> ColumnElement[bool]:
    """Recordings whose composition (a link that isn't rejected) has the genre or one of its sub-genres. The genres of
    the song itself, kept apart from each recording's own genres (spec §48.5)."""
    from sonara.models import CompositionGenre, RecordingRelationship

    performs = select(RecordingRelationship.track_id).join(
        CompositionGenre, CompositionGenre.composition_id == RecordingRelationship.composition_id).where(
        RecordingRelationship.track_id == Track.id, RecordingRelationship.kind == "recording_of",
        RecordingRelationship.status != "rejected")  # fmt: skip
    if op in ("empty", "not_empty"):
        return ~performs.exists() if op == "empty" else performs.exists()
    ids = genres.GenreIndex.load(db).descendants(uuid.UUID(value))
    return _negate(op, performs.where(CompositionGenre.genre_id.in_(ids)).exists())


def _label(db: Session, op: str, value: Any) -> ColumnElement[bool]:
    """Phase 43: the album's record label. A library has few of them, so they are compared here, spelled as ``_text`` does."""
    mine = _album_value(Album.label)
    if op in ("empty", "not_empty"):
        return _text(mine, op, None)
    key, part = fold(str(value)), op in ("contains", "not_contains")
    names = [n for n in db.scalars(select(Album.label).where(Album.label.is_not(None)).distinct()) if n
             and (key in fold(n) if part else fold(n) == key)]  # fmt: skip
    has = Track.album_id.in_(select(Album.id).where(in_values(Album.label, names))) if names else false()
    return has if op in ("eq", "contains") else or_(not_(has), Track.album_id.is_(None))


def _blend_discovery(value: bool, user_id: uuid.UUID) -> ColumnElement[bool]:
    """Phase 43: a Blend the owner is in showed the track as music new to everybody in it."""
    from sonara.models import BlendDiscovery, BlendMember

    blends = select(BlendMember.blend_id).where(
        BlendMember.user_id == user_id, BlendMember.status == "active"
    )
    shown = select(func.coalesce(BlendDiscovery.resolved_track_id, BlendDiscovery.track_id)).where(
        BlendDiscovery.blend_id.in_(blends),
        func.coalesce(BlendDiscovery.resolved_track_id, BlendDiscovery.track_id).is_not(None))  # fmt: skip
    return Track.id.in_(shown) if value else Track.id.not_in(shown)


def _original_of_favorite_cover(value: bool, user_id: uuid.UUID) -> ColumnElement[bool]:
    """Phase 43: the original recording of a composition of which the owner liked a cover (links and version types that
    aren't rejected, as "version type" reads them)."""
    from sonara.models import Composition, RecordingRelationship, RecordingVersionAssignment

    covers = (
        select(RecordingRelationship.composition_id)
        .join(Favorite, and_(Favorite.entity_type == "track", Favorite.entity_id == RecordingRelationship.track_id))
        .join(RecordingVersionAssignment, RecordingVersionAssignment.track_id == RecordingRelationship.track_id)
        .where(Favorite.user_id == user_id, RecordingRelationship.kind == "recording_of",
               RecordingRelationship.status != "rejected", RecordingRelationship.composition_id.is_not(None),
               RecordingVersionAssignment.status != "rejected", RecordingVersionAssignment.version_slug == "cover")
    )  # fmt: skip
    originals = select(Composition.original_track_id).where(Composition.id.in_(covers), Composition.original_track_id.is_not(None))  # fmt: skip
    return Track.id.in_(originals) if value else Track.id.not_in(originals)


def _condition_sql(db: Session, c: dict[str, Any], user_id: uuid.UUID, reads: Reads) -> ColumnElement[bool]:
    name, op, value = c["field"], c["op"], c.get("value")
    spec = FIELDS[name]
    if name in ("plays_in_period", "listened_in_period", "skip_rate", "completion_rate"):
        return reads.number(name, op, value, c.get("value2"), c.get("period"))
    if name == "first_played":
        return reads.first_played(op, value)
    if name == "artist_explored":
        return listening_rules.artist_explored(op, value, c.get("value2"), user_id)
    if name == "blend_discovery":
        return _blend_discovery(bool(value), user_id)
    if name == "original_of_favorite_cover":
        return _original_of_favorite_cover(bool(value), user_id)
    if name == "label":
        return _label(db, op, value)
    if name == "title":
        return _text(Track.title_normalized, op, value)
    if name == "artist":
        return _artist(op, value)
    if name == "album":
        return _text(
            select(Album.title_normalized).where(Album.id == Track.album_id).scalar_subquery(), op, value
        )
    if name == "composer":
        return _text(func.lower(Track.composer), op, value)
    if name == "artist_id":
        linked = select(TrackArtist.track_id).where(TrackArtist.track_id == Track.id,
                                                    TrackArtist.artist_id == uuid.UUID(value)).exists()  # fmt: skip
        return linked if op == "eq" else ~linked
    if name == "album_id":
        return Track.album_id == uuid.UUID(value) if op == "eq" else or_(Track.album_id != uuid.UUID(value),
                                                                          Track.album_id.is_(None))  # fmt: skip
    if name == "genre":
        if op in ("empty", "not_empty"):
            uncategorized = genres.uncategorized_filter()
            return uncategorized if op == "empty" else ~uncategorized
        return _negate(op, genres.effective_genre_filter(db, uuid.UUID(value)))
    if name == "mood":
        if op in ("empty", "not_empty"):
            any_mood = select(TrackMood.track_id).where(TrackMood.track_id == Track.id,
                                                        TrackMood.source.notin_(("dismissed",)),
                                                        TrackMood.confidence >= categories.EFFECTIVE_MIN).exists()  # fmt: skip
            return ~any_mood if op == "empty" else any_mood
        return _negate(op, categories.mood_filter(db, uuid.UUID(value)))
    if name == "language":
        if op in ("empty", "not_empty"):
            known = (
                select(TrackLanguage.track_id)
                .where(
                    TrackLanguage.track_id == Track.id,
                    or_(TrackLanguage.status == "known", TrackLanguage.confidence >= 0.6),
                )
                .exists()
            )
            return ~known if op == "empty" else known
        return _negate(op, categories.language_filter(str(value)))
    if name == "tag":
        tagged = select(TrackTag.track_id).where(TrackTag.track_id == Track.id)
        if op in ("empty", "not_empty"):
            return ~tagged.exists() if op == "empty" else tagged.exists()
        has = tagged.where(TrackTag.tag_id == uuid.UUID(value)).exists()
        return has if op == "eq" else ~has
    if name == "original_missing":
        from sonara.models import (
            Composition,
            RecordingRelationship,
            RecordingVersionAssignment,
            RecordingVersionType,
        )

        derivative = select(RecordingVersionType.slug).where(
            RecordingVersionType.category.notin_(("original", "release"))
        )
        is_version = select(RecordingVersionAssignment.track_id).where(
            RecordingVersionAssignment.track_id == Track.id, RecordingVersionAssignment.status != "rejected",
            RecordingVersionAssignment.version_slug.in_(derivative)).exists()  # fmt: skip
        has_original = select(RecordingRelationship.track_id).join(
            Composition, Composition.id == RecordingRelationship.composition_id).where(
            RecordingRelationship.track_id == Track.id, RecordingRelationship.kind == "recording_of",
            RecordingRelationship.status != "rejected", Composition.original_track_id.is_not(None)).exists()  # fmt: skip
        missing = and_(is_version, ~has_original)
        return missing if value else not_(missing)
    if name == "composition_genre":
        return _composition_genre(db, op, value)
    if name in ("collection", "album_completion", "album_complete", "album_type", "cloud_replica"):
        return _collections_condition(name, op, value, c.get("value2"), user_id)
    if name in ("quality_tier", "quality_compliance", "temporary_fallback"):
        return _quality_condition(name, op, value)
    if name == "version_type":
        from sonara.models import RecordingVersionAssignment

        typed = select(RecordingVersionAssignment.track_id).where(
            RecordingVersionAssignment.track_id == Track.id, RecordingVersionAssignment.status != "rejected",
            RecordingVersionAssignment.version_slug != "original")  # fmt: skip
        if op in ("empty", "not_empty"):
            return ~typed.exists() if op == "empty" else typed.exists()
        has = select(RecordingVersionAssignment.track_id).where(
            RecordingVersionAssignment.track_id == Track.id, RecordingVersionAssignment.status != "rejected",
            RecordingVersionAssignment.version_slug == str(value)).exists()  # fmt: skip
        return has if op == "eq" else ~has
    if name == "key":
        camelot = _feature(AudioFeatures.camelot)
        if op in ("empty", "not_empty"):
            return _number_sql(camelot, op, None, None)
        return _number_sql(camelot, op, value, None)
    if name == "format":
        return _number_sql(_audio(AudioFile.codec), op, value, None)
    if name == "lossless":
        lossless: ColumnElement[bool] = _audio(AudioFile.lossless).is_(true())
        return lossless if value else not_(lossless)
    if name == "explicit":
        if op == "empty":
            return Track.explicit.is_(None)
        if op == "not_empty":
            return Track.explicit.isnot(None)
        return Track.explicit.is_(true()) if value else Track.explicit.is_(false())
    if name == "favorite":
        liked = select(Favorite.entity_id).where(Favorite.user_id == user_id, Favorite.entity_type == "track",
                                                 Favorite.entity_id == Track.id).exists()  # fmt: skip
        return liked if value else ~liked
    if name == "artist_liked":
        by_liked = (select(TrackArtist.track_id)
                    .join(Favorite, and_(Favorite.entity_type == "artist", Favorite.entity_id == TrackArtist.artist_id))
                    .where(TrackArtist.track_id == Track.id, Favorite.user_id == user_id).exists())  # fmt: skip
        return by_liked if value else ~by_liked
    if name in ("artist_followed", "artist_monitored", "composition_monitored"):
        return _watch_condition(name, bool(value), user_id)
    if name == "release_date":
        return _release_date(db, op, value, user_id)
    if name == "added":
        return _date(Track.added_at, op, value)
    if name == "last_played":
        return _date(_stat(UserTrackStatistics.last_played_at, user_id), op, value)
    if spec.kind == "number":
        return _number_sql(_number_expr(name, user_id), op, value, c.get("value2"))
    raise ValidationFailed({"rules": [f"unsupported field {name}"]})  # pragma: no cover


def _collections_condition(
    name: str, op: str, value: Any, value2: Any, user_id: uuid.UUID
) -> ColumnElement[bool]:
    """Phase 35 fields. ``collection``: an owned recording that satisfies an eligible requirement of a collection the
    playlist's owner can see (a private collection of someone else never matches); ``empty`` / ``not_empty``: of none
    / any of the collections they can see. Album fields read the stored
    album completeness (``release_edition_stats``, one indexed row per album)."""
    from sonara.models import (
        Collection,
        CollectionRequirement,
        CollectionShare,
        LibraryRoot,
        MediaAssetLocation,
        ReleaseEditionStats,
        Role,
        StorageLocation,
        StorageProvider,
        UserRole,
    )

    if name == "collection":
        roles = (
            select(Role.code).join(UserRole, UserRole.role_id == Role.id).where(UserRole.user_id == user_id)
        )
        shared = select(CollectionShare.collection_id).where(
            or_(CollectionShare.user_id == user_id, CollectionShare.role_code.in_(roles))
        )
        visible = or_(
            Collection.owner_id == user_id,
            Collection.scope == "system",
            and_(Collection.scope == "shared", Collection.id.in_(shared)),
        )
        which = (
            [] if op in ("empty", "not_empty") else [CollectionRequirement.collection_id == uuid.UUID(value)]
        )
        member = select(CollectionRequirement.id).join(Collection, Collection.id == CollectionRequirement.collection_id).where(
            *which, CollectionRequirement.satisfied_track_id == Track.id,
            CollectionRequirement.state == "eligible", visible).exists()  # fmt: skip
        return member if op in ("eq", "not_empty") else ~member
    if name == "album_type":
        kind = select(Album.album_type).where(Album.id == Track.album_id).scalar_subquery()
        return kind == str(value) if op == "eq" else or_(kind != str(value), kind.is_(None))
    if name in ("album_completion", "album_complete"):
        if name == "album_complete":
            complete = (select(ReleaseEditionStats.id)
                        .where(ReleaseEditionStats.album_id == Track.album_id, ReleaseEditionStats.computed_at.isnot(None),
                               ReleaseEditionStats.expected > 0, ReleaseEditionStats.owned >= ReleaseEditionStats.expected)
                        .correlate(Track).exists())  # fmt: skip
            return complete if value else not_(complete)
        percent = (select(ReleaseEditionStats.owned * 100.0 / ReleaseEditionStats.expected)
                   .where(ReleaseEditionStats.album_id == Track.album_id, ReleaseEditionStats.computed_at.isnot(None),
                          ReleaseEditionStats.expected > 0).correlate(Track).scalar_subquery())  # fmt: skip
        return _number_sql(percent, op, value, value2)
    copy = (select(AudioFile.id).join(MediaAssetLocation, and_(MediaAssetLocation.asset_type == "audio",
                                                               MediaAssetLocation.asset_id == AudioFile.id))
            .join(StorageLocation, StorageLocation.id == MediaAssetLocation.location_id)
            .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
            .where(AudioFile.track_id == Track.id, MediaAssetLocation.state == "present",
                   MediaAssetLocation.verify_ok.is_(True), StorageProvider.kind != "local").exists())  # fmt: skip
    remote = (select(AudioFile.id).join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
              .join(StorageLocation, StorageLocation.id == LibraryRoot.storage_location_id)
              .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
              .where(AudioFile.track_id == Track.id, AudioFile.status == "present",
                     StorageProvider.kind != "local").exists())  # fmt: skip
    replica = or_(copy, remote)
    return replica if value else not_(replica)


def _quality_condition(name: str, op: str, value: Any) -> ColumnElement[bool]:
    """Phase 36 fields over ``recording_quality_status`` (one row per assessed recording, kept by Sonara Quality).
    A recording without a row has no quality profile: its compliance counts as ``no_profile`` and it has no tier."""
    from sonara.models import RecordingQualityStatus

    def column(attr: Any) -> ColumnElement[Any]:
        return (
            select(attr).where(RecordingQualityStatus.track_id == Track.id).correlate(Track).scalar_subquery()
        )

    if name == "temporary_fallback":
        temporary = (
            select(RecordingQualityStatus.track_id)
            .where(RecordingQualityStatus.track_id == Track.id, RecordingQualityStatus.temporary.is_(True))
            .correlate(Track)
            .exists()
        )
        return temporary if value else not_(temporary)
    if name == "quality_compliance":
        compliance = func.coalesce(column(RecordingQualityStatus.compliance), "no_profile")
        return compliance == str(value) if op == "eq" else compliance != str(value)
    kind = column(RecordingQualityStatus.tier_kind)
    if op in ("empty", "not_empty"):
        return kind.is_(None) if op == "empty" else kind.isnot(None)
    return kind == str(value) if op == "eq" else or_(kind != str(value), kind.is_(None))


def release_day_expr() -> Any:
    """The album's release day when it's known to the day and isn't a reissue (an original year earlier than the
    date's year: the release then counts by its original year); None otherwise."""
    reissue = and_(Album.original_year.isnot(None), Album.original_year < extract("year", Album.release_date))
    day = case((reissue, null()), else_=Album.release_date)
    return select(day).where(Album.id == Track.album_id).scalar_subquery()


def _first_whole_year(day: date) -> int:
    """The first year that lies entirely on or after ``day``."""
    return day.year if (day.month, day.day) == (1, 1) else day.year + 1


def _last_whole_year(day: date) -> int:
    """The last year that lies entirely on or before ``day``."""
    return day.year if (day.month, day.day) == (12, 31) else day.year - 1


def _release_date(db: Session, op: str, value: Any, user_id: uuid.UUID) -> ColumnElement[bool]:
    """Phase 37: ``release_date`` with its precision. A known day is compared as a day; with only a year, the whole
    year must lie inside the window (or before/after the date); unknown matches only ``empty``."""
    from sonara.services.watch import clock

    day, year = release_day_expr(), year_expr()
    if op == "empty":
        return and_(day.is_(None), year.is_(None))
    if op == "not_empty":
        return or_(day.isnot(None), year.isnot(None))
    only_year = and_(day.is_(None), year.isnot(None))
    if op in ("in_last", "not_in_last"):
        today = clock.today_for(db, user_id)
        since = today - timedelta(days=int(value))
        if op == "in_last":
            return or_(
                and_(day.isnot(None), day >= since, day <= today),
                and_(only_year, year >= _first_whole_year(since), year <= _last_whole_year(today)),
            )
        return or_(and_(day.isnot(None), day < since), and_(only_year, year < since.year))
    when = date.fromisoformat(str(value))
    if op == "before":
        return or_(and_(day.isnot(None), day < when), and_(only_year, year < when.year))
    return or_(and_(day.isnot(None), day > when), and_(only_year, year > when.year))  # after


def _watch_condition(name: str, value: bool, user_id: uuid.UUID) -> ColumnElement[bool]:
    """Phase 37: a performer of the track is an artist the owner follows (``followed``) or monitors (monitoring not
    ``disabled``), matched by library artist or MusicBrainz artist; or the track is a recording of a composition the
    owner monitors (an active composition target). Only the owner's own rows count."""
    from sonara.models import FollowedArtist, MonitoringTarget, RecordingRelationship

    if name == "composition_monitored":
        found = (select(RecordingRelationship.track_id)
                 .join(MonitoringTarget, MonitoringTarget.composition_id == RecordingRelationship.composition_id)
                 .where(RecordingRelationship.track_id == Track.id, RecordingRelationship.kind == "recording_of",
                        RecordingRelationship.status != "rejected", MonitoringTarget.user_id == user_id,
                        MonitoringTarget.kind == "composition", MonitoringTarget.state == "active")
                 .exists())  # fmt: skip
        return found if value else ~found
    mine = (
        FollowedArtist.followed.is_(True)
        if name == "artist_followed"
        else FollowedArtist.monitoring != "disabled"
    )
    by_id = (select(TrackArtist.track_id)
             .join(FollowedArtist, FollowedArtist.artist_id == TrackArtist.artist_id)
             .where(TrackArtist.track_id == Track.id, FollowedArtist.user_id == user_id, mine).exists())  # fmt: skip
    by_mbid = (select(TrackArtist.track_id)
               .join(Artist, Artist.id == TrackArtist.artist_id)
               .join(FollowedArtist, FollowedArtist.musicbrainz_artist_id == Artist.musicbrainz_id)
               .where(TrackArtist.track_id == Track.id, FollowedArtist.user_id == user_id, mine).exists())  # fmt: skip
    either = or_(by_id, by_mbid)
    return either if value else not_(either)


def mentions(rules: dict[str, Any], field: str) -> bool:
    """Does any condition of the tree use ``field``?"""
    return any(
        mentions(item, field) if "rules" in item else item.get("field") == field
        for item in rules.get("rules", [])
    )


def compile_rules(
    db: Session, rules: dict[str, Any], user_id: uuid.UUID, reads: Reads | None = None
) -> ColumnElement[bool]:
    """The tree as a condition on ``Track``. ``reads``: what was read of the owner's listening, to use it again for sorting."""
    reads = reads or Reads(db, user_id)
    parts: list[ColumnElement[bool]] = []
    for item in rules.get("rules", []):
        parts.append(
            compile_rules(db, item, user_id, reads)
            if "rules" in item
            else _condition_sql(db, item, user_id, reads)
        )
    if not parts:
        return true()
    return and_(*parts) if rules.get("match", "all") == "all" else or_(*parts)


def sort_columns(sort: str, direction: str, user_id: uuid.UUID, seed: int) -> list[Any]:
    def ordered(expr: Any) -> Any:
        return expr.asc().nulls_last() if direction == "asc" else expr.desc().nulls_last()

    first_artist = (
        select(Artist.sort_name)
        .join(TrackArtist, TrackArtist.artist_id == Artist.id)
        .where(TrackArtist.track_id == Track.id, TrackArtist.role == "primary")
        .order_by(TrackArtist.position)
        .limit(1)
        .scalar_subquery()
    )
    exprs: dict[str, Callable[[], Any]] = {
        "added": lambda: Track.added_at,
        "title": lambda: Track.title_normalized,
        "artist": lambda: first_artist,
        "album": lambda: select(Album.title_normalized).where(Album.id == Track.album_id).scalar_subquery(),
        "year": year_expr,
        "last_played": lambda: _stat(UserTrackStatistics.last_played_at, user_id),
        "play_count": lambda: func.coalesce(_stat(UserTrackStatistics.play_count, user_id), 0),
        "rating": lambda: _number_expr("rating", user_id),
        "bpm": lambda: _feature(AudioFeatures.bpm),
        "energy": lambda: _feature(AudioFeatures.energy),
        "duration": lambda: Track.duration_ms,
    }
    if sort == "random":
        return [func.md5(cast(Track.id, String) + str(seed)), Track.id]
    if sort == "release_date":
        # Phase 37: by year, then the day where it's known (never an invented day), an album's tracks in order
        return [ordered(year_expr()), ordered(release_day_expr()), Track.album_id,
                Track.disc_number.asc().nulls_last(), Track.track_number.asc().nulls_last(), Track.id]  # fmt: skip
    return [ordered(exprs[sort]()), Track.title_normalized, Track.id]


# --- translation helpers (Phase 38, Sonara Migration: smart playlists made in other apps) ---------------------------

# Sonara's codecs for the file extensions and codec names other apps use in their rules. An extension that holds more
# than one codec ("m4a": AAC or ALAC) maps to all of them; one Sonara can't tell apart (DSD files) maps to none.
FORMAT_ALIASES: dict[str, tuple[str, ...]] = {
    "flac": ("flac",), "fla": ("flac",), "alac": ("alac",), "aac": ("aac",), "m4a": ("aac", "alac"),
    "mp4": ("aac", "alac"), "m4b": ("aac",), "mp3": ("mp3",), "mpeg": ("mp3",), "wav": ("wav",), "wave": ("wav",),
    "pcm": ("wav", "aiff"), "aif": ("aiff",), "aiff": ("aiff",), "aifc": ("aiff",), "opus": ("opus",), "ogg": ("vorbis", "opus"),
    "oga": ("vorbis", "opus"), "vorbis": ("vorbis",), "wma": ("wma",), "asf": ("wma",), "ape": ("ape",),
    "monkey's audio": ("ape",), "wv": ("wavpack",), "wavpack": ("wavpack",),
}  # fmt: skip


def codecs_for(name: str) -> tuple[str, ...]:
    """Sonara's ``format`` values for another app's file type or codec name (empty when Sonara has none)."""
    key = " ".join(str(name).strip().lower().lstrip(".").split())
    return FORMAT_ALIASES.get(key, (key,) if key in CODECS else ())


def genre_finder(db: Session) -> Callable[[str], uuid.UUID | None]:
    """Find genres by name the way file tags are classified: spelling-insensitive, aliases included. None for an
    unknown name or a spelling the library ignores. Loads the taxonomy once."""
    index = genres.GenreIndex.load(db)

    def find(name: str) -> uuid.UUID | None:
        key = genres.genre_key(str(name))
        return index.keys.get(key) if key else None

    return find


def tag_by_name(db: Session, name: str) -> uuid.UUID | None:
    """The custom tag with this name (by its slug), if the library has one."""
    from sonara.services.discovery.tags import slugify

    slug = slugify(str(name))
    return db.scalar(select(Tag.id).where(Tag.slug == slug)) if slug else None


def shift_day(value: str, days: int) -> str | None:
    """A ``YYYY-MM-DD`` date moved by ``days`` (None when it isn't such a date or leaves the calendar)."""
    try:
        return (date.fromisoformat(str(value)[:10]) + timedelta(days=days)).isoformat()
    except (ValueError, OverflowError):
        return None


def check_conditions(
    db: Session, rules: dict[str, Any]
) -> tuple[dict[str, Any], list[tuple[dict[str, Any], str]]]:
    """Run every condition of a translated tree through the validator one by one: the tree without the conditions
    it refuses (groups left empty dropped), and those conditions with the validator's reason. A translation never
    keeps a condition the editor wouldn't accept."""
    refused: list[tuple[dict[str, Any], str]] = []

    def walk(group: dict[str, Any]) -> dict[str, Any] | None:
        kept: list[dict[str, Any]] = []
        for item in group.get("rules", []):
            if isinstance(item, dict) and "rules" in item:
                child = walk(item)
                if child is not None:
                    kept.append(child)
                continue
            try:
                kept.append(_condition(item if isinstance(item, dict) else {}, "", db))
            except ValidationFailed as exc:
                fields = (exc.details or {}).get("fields") or {}
                reasons = [m for msgs in fields.values() for m in msgs] if isinstance(fields, dict) else []
                refused.append(
                    (item if isinstance(item, dict) else {}, str(reasons[0] if reasons else exc.message))
                )
        if not kept and group.get("rules"):
            return None
        return {"match": group.get("match", "all"), "rules": kept}

    tree = walk(rules) or {"match": rules.get("match", "all"), "rules": []}
    return tree, refused
