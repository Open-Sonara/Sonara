"""What listening can be grouped and filtered by (decisions §10), and how each of them is read.

Four kinds, after where the answer is:

* ``time``: when it was played. ``said``: what the play says about itself (its device, what it was started from, the quality).
* ``music``: what the library says about the recording today (``analytics.columns``), so a corrected genre corrects the past
  too. A recording can have several artists, genres or moods: its plays count for each.
* ``recording``: the recording itself, also one that isn't in the library (an imported play that matched nothing), under its
  recording key.
* ``list``: the playlist or collection it was started from, while the recording is in it.

``unknown`` says what a play without a value means: "not known" (a row of its own, and coverage), or simply that there is
nothing to say (most plays weren't started from a playlist). Those plays are left out, so the rows of such a dimension are no
parts of a whole: it is marked as overlapping, and has no "Other".
"""

from __future__ import annotations

import calendar
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Mood, Tag, User
from sonara.services.analytics import buckets
from sonara.services.insights.query import refs
from sonara.services.insights.query.datasets import Dimension, Field, Label
from sonara.services.insights.query.history_days import ORIGINS, WEEKDAYS
from sonara.services.timemachine import keys

__all__ = ["DIMENSIONS", "FACETS", "FIELDS", "HOURS", "MONTHS", "RULES", "Facet", "Rule", "recording"]

Kind = Literal["time", "said", "music", "recording", "list"]

HOURS = tuple((str(n), f"{n:02d}:00") for n in range(24))
MONTHS = tuple((str(n), calendar.month_name[n]) for n in range(1, 13))
DAYS_OF_MONTH = tuple((str(n), str(n)) for n in range(1, 32))

CONTEXTS = (("album", "Album"), ("artist", "Artist"), ("playlist", "Playlist"), ("liked", "Liked tracks"),
            ("search", "Search"), ("queue", "Queue"), ("collection", "Collection"), ("blend", "Blend"))  # fmt: skip
SOURCES = (("mix", "Mix"), ("radio", "Radio"), ("autoplay", "Autoplay"), ("discover", "Discover"), ("related", "Related tracks"),
           ("artist_page", "Artist page"), ("search", "Search"), ("blend", "Blend"), ("watch", "Watch"),
           ("time_machine", "Time Machine"), ("flow", "Flow"), ("module", "Module"), ("shared_playlist", "Shared playlist"),
           ("playlist", "Playlist"), ("import", "Import"), ("library", "Library"), ("history", "History"),
           ("insights", "Insights"), ("other", "Something else"))  # fmt: skip
QUALITIES = (("lossless", "Lossless"), ("lossy", "Lossy"), ("transcoded", "Converted"))
OUTCOMES = (("completed", "Heard to the end"), ("partial", "Partly heard"), ("skipped", "Skipped"),
            ("continued", "Went on elsewhere"))  # fmt: skip
NETWORKS = (("local", "Local network"), ("remote", "Remote"))
_PITCHES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def _keys() -> tuple[tuple[str, str], ...]:
    """Every musical key by its Camelot code, in the order of the wheel, written as the track page writes it."""
    minor = {f"{(5 + 7 * n - 1) % 12 + 1}A": f"{tone} minor" for n, tone in enumerate(_PITCHES)}
    major = {f"{(8 + 7 * n - 1) % 12 + 1}B": f"{tone} major" for n, tone in enumerate(_PITCHES)}
    names = minor | major
    return tuple(
        (f"{n}{side}", f"{names[f'{n}{side}']} · {n}{side}") for n in range(1, 13) for side in ("A", "B")
    )


KEYS = _keys()


@dataclass(frozen=True)
class Facet:
    """One dimension and how it is read (see the module). ``column``: the time, the column of the play, or the dimension of the
    catalog it comes from."""

    dimension: Dimension
    kind: Kind
    column: str = ""
    unknown: bool = True

    @property
    def key(self) -> str:
        return self.dimension.key

    @property
    def gaps(self) -> bool:
        """Whether a play may not say (then it's worth telling how many do)."""
        return (
            self.kind == "music"
            or self.key == "hour"
            or (self.kind == "said" and self.unknown and self.key != "origin")
        )


def _steps(feature: str) -> tuple[tuple[str, str], ...]:
    h = buckets.HISTOGRAMS[feature]
    count = round((h.high - h.low) / h.step)
    return tuple(
        (b.key, b.label)
        for n in range(count)
        if (b := buckets.bucket_of(feature, h.low + (n + 0.5) * h.step))
    )


def _music(key: str, label: str, column: str, *, kind: str = "choice", overlaps: bool = False, unknown: bool = True,
           **more: Any) -> Facet:  # fmt: skip
    made = Dimension(key, label, kind, overlaps=overlaps, subject="music", **more)  # type: ignore[arg-type]
    return Facet(made, "music", column, unknown)


_CREDIT = "From credits, confirmed songs and, for composers, the files' tags."
_SOUND = "Estimated from the sound."

_LISTED: tuple[Facet, ...] = (
    # when
    Facet(Dimension("day", "Day", "time", grain="day"), "time", "day"),
    Facet(Dimension("week", "Week", "time", grain="week"), "time", "week"),
    Facet(Dimension("month", "Month", "time", grain="month"), "time", "month"),
    Facet(Dimension("quarter", "Quarter", "time", grain="quarter"), "time", "quarter"),
    Facet(Dimension("year", "Year", "time", grain="year"), "time", "year"),
    Facet(Dimension("hour", "Hour of the day", "cyclic", values=HOURS,
                    description="Plays known only to the day have no hour."), "time", "hour"),
    Facet(Dimension("weekday", "Weekday", "cyclic", values=WEEKDAYS), "time", "weekday"),
    Facet(Dimension("day_of_month", "Day of the month", "cyclic", values=DAYS_OF_MONTH), "time", "day_of_month"),
    Facet(Dimension("month_of_year", "Month of the year", "cyclic", values=MONTHS,
                    description="All Januaries together, all Februaries…"), "time", "month_of_year"),
    # the recording, and what it is
    Facet(Dimension("track", "Track", "entity", entity="track", subject="music",
                    description="Recordings that aren't in the library have rows too."), "recording"),
    _music("artist", "Artist", "artists", kind="entity", entity="artist", overlaps=True,
           description="Whoever performed it: a duet counts for both, an edit for the original's artists."),
    _music("featured_artist", "Featured artist", "featured_artists", kind="entity", entity="artist", overlaps=True,
           unknown=False),
    _music("album", "Album", "albums", kind="entity", entity="album", description="Each edition on its own."),
    _music("genre", "Genre", "genres", kind="entity", entity="genre", overlaps=True,
           description="Top-level genres; as a filter, a subgenre works too."),
    _music("subgenre", "Subgenre", "subgenres", kind="entity", entity="genre", overlaps=True, unknown=False),
    _music("label", "Record label", "labels"),
    _music("producer", "Producer", "producers", overlaps=True, description=_CREDIT),
    _music("remixer", "Remixer", "remixers", overlaps=True, unknown=False, description=_CREDIT),
    _music("composer", "Composer", "composers", overlaps=True, description=_CREDIT),
    _music("songwriter", "Songwriter", "songwriters", overlaps=True, description=_CREDIT),
    _music("work", "Song", "works", kind="entity", entity="work", overlaps=True,
           description="All recordings of one song together (confirmed links only)."),
    _music("version_type", "Version type", "version_types", overlaps=True,
           description="Cover, live, nightcore and so on; suggested types count until somebody rejects them."),
    _music("release_type", "Kind of release", "release_types"),
    _music("release_year", "Release year", "years", description="The original year of a reissue, where it's known."),
    _music("decade", "Decade", "decades"),
    _music("language", "Language", "languages", overlaps=True,
           description="Known, or told from the text with enough confidence."),
    _music("mood", "Mood", "moods", kind="entity", entity="mood", overlaps=True, basis="estimated",
           description=f"What the music sounds like, not how you felt. {_SOUND}"),
    _music("activity", "Activity", "activities", kind="entity", entity="mood", overlaps=True, basis="estimated",
           description=_SOUND),
    _music("key", "Musical key", "keys", values=KEYS, basis="estimated", description=_SOUND),
    _music("bpm", "Tempo", "bpm", kind="bucket", values=_steps("bpm"), basis="estimated", description=_SOUND),
    _music("energy", "Energy", "energy", kind="bucket", values=_steps("energy"), basis="estimated", description=_SOUND),
    _music("danceability", "Danceability", "danceability", kind="bucket", values=_steps("danceability"), basis="estimated",
           description=_SOUND),
    _music("loudness", "Loudness", "loudness", kind="bucket", values=_steps("loudness"), basis="estimated",
           description="Measured when the file was analyzed."),
    # where it was started from and played
    Facet(Dimension("playlist", "Playlist", "entity", entity="playlist", overlaps=True,
                    description="Plays started from it, of tracks that are in it today."), "list", "playlist", False),
    Facet(Dimension("collection", "Collection", "entity", entity="collection", overlaps=True,
                    description="Plays started from it, of recordings that are in it today."), "list", "collection", False),
    Facet(Dimension("context_type", "Played from", "choice", values=CONTEXTS,
                    description="The kind of list it was queued from."), "said", "context_type"),
    Facet(Dimension("source_kind", "Started by", "choice", values=SOURCES,
                    description="What put it on: a mix, radio, search… Recorded since Sonara 1.15."), "said", "source_kind"),
    Facet(Dimension("client", "Device or app", "choice",
                    description="The device; where none was registered, the app."), "said", "client_key"),
    Facet(Dimension("device", "Device", "entity", entity="device"), "said", "device"),
    Facet(Dimension("device_group", "Group of devices", "choice", overlaps=True, description="As you grouped your devices."), "said",
          "device_group", False),
    Facet(Dimension("network", "Network", "choice", values=NETWORKS), "said", "network"),
    Facet(Dimension("quality", "Delivered quality", "choice", values=QUALITIES,
                    description="How it was sent, not how the file is stored."), "said", "quality"),
    Facet(Dimension("outcome", "How it ended", "choice", values=OUTCOMES,
                    description="Skips are starts, not plays. Not known where its end or its length wasn't recorded."), "said", "outcome"),
    Facet(Dimension("import_source", "Imported from", "entity", entity="import_source", overlaps=True), "said", "import_source", False),
    Facet(Dimension("origin", "Where it was played", "choice", values=ORIGINS), "said", "origin"),
)  # fmt: skip

# the headings a filter's fields stand under, in this order (the website lists them so)
WHEN, MUSIC, CREDITS, SOUND, HOW, YOURS, FILE = (
    "When", "The music", "Credits", "The sound", "How it was played", "In your library", "The file")  # fmt: skip
_HEADINGS = {
    WHEN: ("day", "week", "month", "quarter", "year", "hour", "weekday", "day_of_month", "month_of_year"),
    CREDITS: ("producer", "remixer", "composer", "songwriter"),
    SOUND: ("mood", "activity", "key", "bpm", "energy", "danceability", "loudness"),
    HOW: ("playlist", "collection", "context_type", "source_kind", "client", "device", "device_group", "network", "quality",
          "outcome", "import_source", "origin"),
}  # fmt: skip
_HEADING = {key: heading for heading, found in _HEADINGS.items() for key in found}

_ALL = tuple(replace(f, dimension=replace(f.dimension, group=_HEADING.get(f.key, MUSIC))) for f in _LISTED)
FACETS: dict[str, Facet] = {f.key: f for f in _ALL}
DIMENSIONS: tuple[Dimension, ...] = tuple(f.dimension for f in _ALL)


# --- fields with rules of their own ---------------------------------------------------------------------------------------


def recording(value: Any) -> str:
    """A library track's id, or the recording key of something else."""
    text = str(value) if isinstance(value, str) else ""
    try:
        if text[:2] in ("x:", "s:"):
            keys.parse(text)
            return text
        return str(uuid.UUID(text.removeprefix("t:")))
    except ValueError:
        raise ValueError("needs the id of a track, or the key of a recording as rows have it") from None


def _import(value: Any) -> str:
    """An import's id, or ``imported`` for the ones whose source was removed since."""
    if value == keys.IMPORTED:
        return keys.IMPORTED
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise ValueError("needs the id of an import") from None


def _short(limit: int) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= limit
            or any(ord(c) < 32 or 0xD800 <= ord(c) < 0xE000 for c in value)
        ):
            raise ValueError("needs a value as rows have it")
        return value

    return check


def _with_check(key: str, check: Callable[[Any], str]) -> Field:
    made = FACETS[key].dimension.as_field()
    return replace(made, check=check)


@dataclass(frozen=True)
class Rule:
    """A filter about the track that is answered like a rule of a smart playlist (``discovery.rules``). ``scale``: what our number
    is divided by to get the rule's."""

    rule: str
    scale: float = 1


_CODECS = ("flac", "alac", "wav", "aiff", "mp3", "aac", "opus", "vorbis", "wma", "ape", "wavpack")
_QUALITY = "quality.use"


def _about(group: str, key: str, label: str, kind: str, rule: str, *, scale: float = 1, **more: Any) -> tuple[Field, Rule]:  # fmt: skip
    return Field(key, label, kind, subject="music", group=group, **more), Rule(rule, scale)  # type: ignore[arg-type]


_RULED: tuple[tuple[Field, Rule], ...] = (
    _about(MUSIC, "title", "Title", "text", "title", ops=("eq", "ne", "contains", "not_contains")),
    _about(MUSIC, "duration_ms", "Length", "number", "duration", scale=1000, unit="ms", minimum=0, maximum=36_000_000),
    _about(MUSIC, "released", "Release year (from, to)", "number", "year", minimum=1000, maximum=2100),
    _about(SOUND, "exact_bpm", "Tempo in BPM", "number", "bpm", unit="bpm", minimum=0, maximum=400),
    _about(SOUND, "exact_energy", "Energy from 0 to 1", "number", "energy", minimum=0, maximum=1),
    _about(SOUND, "exact_danceability", "Danceability from 0 to 1", "number", "danceability", minimum=0, maximum=1),
    _about(SOUND, "exact_loudness", "Loudness in LUFS", "number", "loudness", unit="lufs", minimum=-100, maximum=10),
    _about(YOURS, "liked", "Liked", "bool", "favorite"),
    _about(YOURS, "my_rating", "Your rating", "number", "rating", unit="rating", minimum=1, maximum=5),
    _about(YOURS, "artist_followed", "Artist you follow", "bool", "artist_followed"),
    _about(MUSIC, "explicit", "Explicit", "bool", "explicit", ops=("eq", "empty", "not_empty")),
    _about(YOURS, "tag", "Tag", "entity", "tag", entity="tag"),
    _about(YOURS, "in_collection", "In a collection", "entity", "collection", entity="collection"),
    _about(FILE, "format", "File format", "choice", "format", values=tuple((c, c.upper()) for c in _CODECS), ops=("eq", "ne", "in", "not_in")),
    _about(FILE, "lossless", "Lossless file", "bool", "lossless"),
    _about(FILE, "bitrate", "Bitrate", "number", "bitrate", unit="kbps", minimum=0, maximum=100_000),
    _about(YOURS, "original_missing", "Original isn't in the library", "bool", "original_missing"),
    _about(FILE, "temporary_fallback", "Waiting for a better file", "bool", "temporary_fallback", permission=_QUALITY),
)  # fmt: skip

RULES: dict[str, Rule] = {f.key: rule for f, rule in _RULED}
FIELDS: tuple[Field, ...] = (
    _with_check("track", recording),
    _with_check("client", _short(130)),
    _with_check("import_source", _import),
    _with_check("label", _short(300)),
    _with_check("producer", _short(300)),
    _with_check("remixer", _short(300)),
    _with_check("composer", _short(300)),
    _with_check("songwriter", _short(300)),
    *(f for f, _ in _RULED),
)


# --- names ------------------------------------------------------------------------------------------------------------------


@refs.register("mood", "Mood")
def _moods(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    return {str(i): Label(name) for i, name in db.execute(select(Mood.id, Mood.name).where(Mood.id.in_(ids)))}


@refs.register("tag", "Tag")
def _tags(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    return {str(i): Label(name) for i, name in db.execute(select(Tag.id, Tag.name).where(Tag.id.in_(ids)))}
