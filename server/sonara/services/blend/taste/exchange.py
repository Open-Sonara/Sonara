"""The taste document people can take along (decisions §6.3, spec §57.24; builder BT): format ``sonara-taste-profile``,
version 1. No network exchange: a person downloads theirs, a guest uploads one.

It says what someone likes in words another server understands: names, MusicBrainz ids and ISRCs, each with a weight from
0.01 to 1 **against the strongest of its list** (so it tells an order, not how much someone listens). It never holds plays,
counts, dates of listening, dislikes, files, or ids of this server's music. ``consent`` names the switches it was made
with; what they didn't allow isn't in it. Every document has an end (``expires_at``), after which nobody reads it anymore,
also where it was uploaded before. ``docs/API.md`` ("Taste and compatibility") documents the format.

:func:`parse` is for documents from outside: nothing unknown, nothing too long, nothing out of range gets through, and what
comes back is only data (no names are looked up here; ``guest.py`` does that).
"""

from __future__ import annotations

import json
import unicodedata
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import Artist, ExternalRecording, Genre, Track, User
from sonara.services.blend import registry
from sonara.services.blend.config import Sharing

__all__ = [
    "DEFAULT_DAYS",
    "FORMAT",
    "MAX_BYTES",
    "MAX_DAYS",
    "VERSION",
    "Document",
    "expired",
    "export",
    "parse",
]

FORMAT = "sonara-taste-profile"
VERSION = 1
MAX_BYTES = 512 * 1024
DEFAULT_DAYS = 30
MAX_DAYS = 366
MAX_GENRES, MAX_ARTISTS, MAX_RECORDINGS = 100, 200, 200
MAX_LANGUAGES, MAX_DECADES, MAX_TYPES = 20, 20, 40
LEAST_AFFINITY = 0.25  # recordings someone likes at least this much
_CLOCK_SKEW = timedelta(days=1)


# --- the document ---------------------------------------------------------------------------------------------------


def _plain(value: str) -> str:
    """Text without control characters and other invisible ones (a name is shown to people later)."""
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp") for ch in value):
        raise ValueError("contains characters that aren't text")
    return value


Weight = Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)]
Part = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
GenreName = Annotated[str, Field(min_length=1, max_length=120), AfterValidator(_plain)]
Name = Annotated[str, Field(min_length=1, max_length=300), AfterValidator(_plain)]
Title = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(_plain)]
Slug = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,40}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class GenreWeight(_Strict):
    name: GenreName
    weight: Weight


class ArtistWeight(_Strict):
    name: Name
    mbid: uuid.UUID | None = None
    weight: Weight


class RecordingWeight(_Strict):
    title: Title
    artist: Title | None = None
    mbid: uuid.UUID | None = None
    isrc: str | None = Field(default=None, pattern=r"^[A-Z]{2}[A-Z0-9]{3}[0-9]{7}$")
    weight: Weight


class LanguageWeight(_Strict):
    code: str = Field(pattern=r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$", max_length=35)
    weight: Weight


class DecadeWeight(_Strict):
    decade: int = Field(ge=1000, le=2100, multiple_of=10)
    weight: Weight


class Versions(_Strict):
    mode: Literal["include_all", "prefer_original", "prefer_types"] = "include_all"
    preferred: list[Slug] = Field(default_factory=list, max_length=MAX_TYPES)
    excluded: list[Slug] = Field(default_factory=list, max_length=MAX_TYPES)
    explicit: Literal["any", "explicit", "clean"] | None = None  # None: not shared


class Features(_Strict):
    """Averages of the analyzed sound of what they play."""

    bpm: float | None = Field(default=None, ge=20, le=400, allow_inf_nan=False)
    energy: Part | None = None
    danceability: Part | None = None
    loudness: float | None = Field(default=None, ge=-70, le=10, allow_inf_nan=False)


class Document(_Strict):
    format: Literal["sonara-taste-profile"]
    version: Literal[1]
    instance_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    profile_id: uuid.UUID
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    consent: dict[str, bool] = Field(max_length=40)
    confidence: Part = 0.0  # how much is known about the person: 0.5 is 50 plays or 10 likes
    genres: list[GenreWeight] = Field(default_factory=list, max_length=MAX_GENRES)
    artists: list[ArtistWeight] = Field(default_factory=list, max_length=MAX_ARTISTS)
    recordings: list[RecordingWeight] = Field(default_factory=list, max_length=MAX_RECORDINGS)
    versions: Versions | None = None
    languages: list[LanguageWeight] = Field(default_factory=list, max_length=MAX_LANGUAGES)
    decades: list[DecadeWeight] = Field(default_factory=list, max_length=MAX_DECADES)
    features: Features | None = None


# --- writing one ----------------------------------------------------------------------------------------------------


def _relative(weights: Mapping[str, float], top: int) -> dict[str, float]:
    """The strongest ones, against the strongest of all, to two decimals."""
    ordered = sorted(weights.items(), key=lambda row: (-row[1], row[0]))[:top]
    strongest = ordered[0][1] if ordered else 0.0
    return {k: w for k, v in ordered if strongest > 0 and (w := round(v / strongest, 2)) > 0}


def _clean(value: str | None, limit: int) -> str | None:
    """A stored name as the format allows it."""
    text = "".join(
        ch for ch in value or "" if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp")
    )
    return text.strip()[:limit].strip() or None


def _named(db: Session, model: Any, ids: list[str], *extra: Any) -> dict[str, Any]:
    found = [uuid.UUID(i) for i in ids]
    if not found:
        return {}
    column = Genre.name if model is Genre else Artist.name
    rows = db.execute(select(model.id, column, *extra).where(in_values(model.id, found))).all()
    return {str(r[0]): r for r in rows}


def _isrc(value: str | None) -> str | None:
    text = (value or "").replace("-", "").replace(" ", "").upper()
    return (
        text if len(text) == 12 and text[:2].isalpha() and text[:5].isalnum() and text[5:].isdigit() else None
    )


def export(db: Session, user: User, sharing: Sharing, *, days: int) -> dict[str, Any]:
    """The person's own document with what ``sharing`` allows, valid for ``days``: names, MBIDs and ISRCs, weights to two
    decimals; no plays, dates, files or ids of this server's music. Conflict while there is no profile to make it from."""
    from sonara.services import restrictions
    from sonara.services.blend.taste import profile as profiles
    from sonara.services.blend.taste.gate import filtered
    from sonara.services.migrate import instance

    if not 1 <= days <= MAX_DAYS:
        raise ValidationFailed({"days": [f"1 to {MAX_DAYS}"]})
    if not sharing.contributes:
        raise ValidationFailed(
            {"sharing": ["turn on artists, tracks or genres: without them there is nothing to take"]}
        )
    full = profiles.own(db, user)
    if full is None:
        raise Conflict("Your taste profile isn't built yet. Build it first, then download it.")
    now = utcnow().replace(microsecond=0)
    seen = filtered(full, sharing, today=now.date(), counts=True)
    genre_weights = {**seen.blended("genres")}
    for genre_id, weight in seen.blended("subgenres").items():
        genre_weights[genre_id] = max(genre_weights.get(genre_id, 0.0), weight)
    with restrictions.scoped(db, user):
        genres = _relative(genre_weights, MAX_GENRES)
        genre_names = _named(db, Genre, list(genres))
        artists = _relative(seen.blended("artists"), MAX_ARTISTS)
        artist_rows = _named(db, Artist, list(artists), Artist.musicbrainz_id)
        strongest = [a for a in seen.affinities if a.score >= LEAST_AFFINITY][:MAX_RECORDINGS]
        recordings = _recordings(db, _relative({a.key: a.score for a in strongest}, MAX_RECORDINGS))
    sound = max(
        (w for w in (seen.window("year"), seen.window("now"), seen.chosen) if w.sound),
        key=lambda w: w.sound_known, default=None,
    )  # fmt: skip
    versions = seen.versions
    body = Document(
        format=FORMAT, version=VERSION, instance_id=instance.instance_id(db), profile_id=uuid.uuid4(), issued_at=now,
        expires_at=now + timedelta(days=days),
        consent={name: sharing.on(name) for name in registry.SWITCHES},
        confidence=round(seen.confidence, 1),
        genres=[GenreWeight(name=name, weight=w) for i, w in genres.items()
                if (row := genre_names.get(i)) is not None and (name := _clean(row[1], 120))],
        artists=[ArtistWeight(name=name, mbid=row[2], weight=w) for i, w in artists.items()
                 if (row := artist_rows.get(i)) is not None and (name := _clean(row[1], 300))],
        recordings=recordings,
        versions=Versions(mode=versions.mode, preferred=versions.preferred_types[:MAX_TYPES],
                          excluded=versions.excluded_types[:MAX_TYPES], explicit=versions.explicit),
        languages=[LanguageWeight(code=c, weight=w)
                   for c, w in _relative(seen.blended("languages"), MAX_LANGUAGES).items()],
        decades=[DecadeWeight(decade=int(d), weight=w)
                 for d, w in _relative(seen.blended("decades"), MAX_DECADES).items()],
        features=_features(sound.sound) if sound is not None else None,
    )  # fmt: skip
    return body.model_dump(mode="json")


def _features(sound: Mapping[str, float]) -> Features:
    """Averages, rounded: BPM to whole ones, loudness to one decimal, the rest to two."""
    digits = {"bpm": 0, "loudness": 1}
    low_high = {"bpm": (20.0, 400.0), "loudness": (-70.0, 10.0)}
    out = {}
    for name, value in sound.items():
        low, high = low_high.get(name, (0.0, 1.0))
        out[name] = round(min(high, max(low, value)), digits.get(name, 2))
    return Features(**out)


def _recordings(db: Session, weights: Mapping[str, float]) -> list[RecordingWeight]:
    from sonara.services.timemachine import keys

    ids = [t for k in weights if (t := keys.track_id(k)) is not None]
    outside = [x for k in weights if (x := keys.external_id(k)) is not None]
    rows: dict[str, tuple[str | None, str | None, uuid.UUID | None, str | None]] = {}
    if ids:
        for track in db.scalars(select(Track).where(in_values(Track.id, ids))):
            names = ", ".join(a.name for a in track.display_artists)
            rows[f"t:{track.id}"] = (track.title, names, track.musicbrainz_recording_id, track.isrc)
    if outside:
        for row in db.scalars(select(ExternalRecording).where(in_values(ExternalRecording.id, outside))):
            rows[f"x:{row.id}"] = (
                row.title,
                ", ".join(row.artists or []),
                row.musicbrainz_recording_id,
                row.isrc,
            )
    out = []
    for key, weight in weights.items():
        found = rows.get(key)
        title = _clean(found[0], 500) if found is not None else None
        if found is not None and title is not None:
            out.append(RecordingWeight(title=title, artist=_clean(found[1], 500), mbid=found[2],
                                       isrc=_isrc(found[3]), weight=weight))  # fmt: skip
    return out


# --- reading one ----------------------------------------------------------------------------------------------------


def _refuse(message: str) -> ValidationFailed:
    return ValidationFailed({"document": [message]})


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} isn't a number")


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a field appears twice")
    return out


def parse(data: bytes | str) -> dict[str, Any]:
    """Check an uploaded document strictly (format, version, size limits, not expired; ValidationFailed otherwise) and
    return what ``GuestInput.document`` stores."""
    raw = data.encode() if isinstance(data, str) else bytes(data)
    if len(raw) > MAX_BYTES:
        raise _refuse(f"too large (at most {MAX_BYTES // 1024} KB)")
    try:
        value = json.loads(raw.decode("utf-8-sig"), parse_constant=_no_constant, object_pairs_hook=_once)
    except (ValueError, RecursionError):  # (UnicodeDecodeError and JSONDecodeError are ValueErrors)
        raise _refuse("isn't a taste profile: the file can't be read") from None
    if not isinstance(value, dict) or value.get("format") != FORMAT:
        raise _refuse("isn't a Sonara taste profile")
    if value.get("version") != VERSION or isinstance(value.get("version"), bool):
        raise _refuse("was made by a Sonara with another version of this format")
    try:
        document = Document.model_validate_json(json.dumps(value))
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False)[0]
        where = ".".join(str(p) for p in first["loc"][:3])
        raise _refuse(f"{where or 'document'}: {str(first['msg']).removeprefix('Value error, ')}") from None
    unknown = sorted(set(document.consent) - set(registry.SWITCHES))
    if unknown:
        raise _refuse("consent: names something this Sonara doesn't know")
    now = utcnow()
    if document.expires_at <= now:
        raise _refuse("has expired: ask for a new one")
    if document.issued_at > now + _CLOCK_SKEW or not (
        timedelta(0) < document.expires_at - document.issued_at <= timedelta(days=MAX_DAYS + 1)
    ):
        raise _refuse("its dates can't be right")
    return document.model_dump(mode="json")


def expired(document: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    """Whether a stored document is past its end (or has none): it isn't used anymore then."""
    try:
        end = datetime.fromisoformat(str(document["expires_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return True
    return (end if end.tzinfo else end.replace(tzinfo=UTC)) <= (now or utcnow())
