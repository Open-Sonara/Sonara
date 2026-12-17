"""The taste document: what Blend knows about one person's music (decisions §6.1), as typed dataclasses.

``taste/profile.py`` builds a :class:`TasteProfile` in a job and stores it (``blend_taste_profiles.data``, through
:meth:`TasteProfile.to_json`); ``taste.for_blend`` reads it back, removes what the person's switches for that Blend don't
allow and hands out :class:`MemberTaste`. Nothing else reads the table.

**Every part says which switch it belongs to**, so a switch can be applied to a stored document (``taste/gate.py``):

* plays are kept in three windows apart (``now``, ``year``, ``earlier``), and what was only said (likes, ratings,
  interests, a guest's answers) in ``chosen``: without ``history`` the windows go, without ``historical`` ``earlier`` goes;
* a track's affinity stores its parts per window and computes ``score`` from what is left;
* shares are kept per dimension (:data:`DIMENSIONS`), each under one switch.

Ids are strings: artist, album and genre ids as UUID text, decades as ``"1990"``, languages as codes, moods and version
types as slugs, keys as Camelot codes; tracks are recording keys (``t:<track>``, ``x:<external recording>``). The document
holds no names and no free text.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

VERSION = 1  # the shape of the document: an older one counts as missing and is built again
WINDOWS = ("now", "year", "earlier")
NOW_DAYS = 45  # ``now``: the last 45 days
YEAR_DAYS = 365  # ``year``: the 12 months up to today without ``now``; ``earlier``: everything before
CONFIDENCE_HALF = 50  # confidence = n / (n + 50)
LIKE_WORTH = 5  # a like says as much as five plays

# dimension → the switch it belongs to
DIMENSIONS: dict[str, str] = {
    "artists": "artists",
    "albums": "tracks",
    "genres": "genres",  # top-level genres
    "subgenres": "genres",
    "decades": "genres",
    "languages": "genres",
    "moods": "genres",
    "keys": "genres",
    "version_types": "tracks",  # original, remix, live: which recordings someone plays
}

# Size limits of one document (``TasteProfile.capped``): the largest shares, strongest tracks and latest days stay.
MAX_AFFINITIES = 1500
MAX_SHARES = {"artists": 500, "albums": 300, "genres": 60, "subgenres": 200, "decades": 20, "languages": 40,
              "moods": 60, "keys": 24, "version_types": 40}  # fmt: skip
MAX_SAID = 5000  # likes and dislikes, per kind
MAX_NOTABLE = 200  # recently discovered, forgotten favorites

Source = Literal["time_machine", "recent_plays", "chosen"]

__all__ = [
    "CONFIDENCE_HALF",
    "DIMENSIONS",
    "LIKE_WORTH",
    "MAX_AFFINITIES",
    "MAX_NOTABLE",
    "MAX_SAID",
    "MAX_SHARES",
    "NOW_DAYS",
    "VERSION",
    "WINDOWS",
    "YEAR_DAYS",
    "Basis",
    "Discovered",
    "Forgotten",
    "GuestAnswers",
    "GuestArtist",
    "GuestInput",
    "GuestRating",
    "GuestTrack",
    "Habits",
    "MemberTaste",
    "Said",
    "TasteProfile",
    "TrackAffinity",
    "VersionTaste",
    "Window",
    "confidence",
    "shares",
    "split_key",
]


def confidence(plays: int | None, likes: int | None) -> float:
    """How much a profile says, 0 to 1: grows with counted plays, or with likes (and good ratings) where they say
    more."""
    n = max(plays or 0, (likes or 0) * LIKE_WORTH)
    return round(n / (n + CONFIDENCE_HALF), 4) if n > 0 else 0.0


def shares(weights: Mapping[str, float], *, top: int | None = None) -> dict[str, float]:
    """Weights as parts of their sum (0 and less dropped), the largest first; with ``top`` only that many (what is cut
    off stays missing from the sum: a share is always of everything)."""
    kept = {k: float(v) for k, v in weights.items() if v > 0}
    total = sum(kept.values())
    if total <= 0:
        return {}
    ordered = sorted(kept.items(), key=lambda row: (-row[1], row[0]))[:top]
    return {k: round(v / total, 6) for k, v in ordered}


def split_key(key: str) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """``(track id, external recording id)`` of a recording key (both None for unmatched ``s:`` ones)."""
    kind, _, value = key.partition(":")
    try:
        found = uuid.UUID(value)
    except ValueError:
        return None, None
    return (found, None) if kind == "t" else (None, found) if kind == "x" else (None, None)


def _uuid(value: Any) -> uuid.UUID | None:
    return uuid.UUID(str(value)) if value else None


def _day(value: Any) -> date | None:
    return date.fromisoformat(str(value)) if value else None


def _pack(**values: Any) -> dict[str, Any]:
    """A JSON object without what is empty (None, 0, False, {} and []), so 1,500 tracks stay small."""
    out: dict[str, Any] = {}
    for key, value in values.items():
        if not value:
            continue
        if isinstance(value, float):
            value = round(value, 5)
        elif isinstance(value, uuid.UUID | date):
            value = str(value)
        out[key] = value
    return out


@dataclass(slots=True)
class Window:
    """What someone's music looks like in one window. ``shares``: per dimension, the part of their plays (in
    ``chosen``: of what they said) each value has. ``known``: per dimension, the part for which a value is known at all
    (no analysis, no tags: 0, which means "unknown", never "different"). ``sound``: play-weighted means of the analyzed
    features (``bpm``, ``energy``, ``danceability``, ``loudness``); ``sound_known``: the part of the plays that was
    analyzed. Counts are None when the person doesn't share statistics."""

    plays: int | None = 0  # counted plays
    listened_ms: int | None = 0
    recordings: int | None = 0  # different ones
    shares: dict[str, dict[str, float]] = field(default_factory=dict)
    known: dict[str, float] = field(default_factory=dict)
    sound: dict[str, float] = field(default_factory=dict)
    sound_known: float = 0.0

    @property
    def empty(self) -> bool:
        return not any(self.shares.values()) and not self.sound

    def of(self, dimension: str) -> dict[str, float]:
        return self.shares.get(dimension) or {}

    def put(self, dimension: str, weights: Mapping[str, float], known: float = 1.0) -> None:
        """Set a dimension from raw weights (normalized and capped here)."""
        if dimension not in DIMENSIONS:
            raise ValueError(f"unknown taste dimension {dimension!r}")
        self.shares[dimension] = shares(weights, top=MAX_SHARES[dimension])
        self.known[dimension] = round(min(1.0, max(0.0, known)), 4)

    def to_json(self) -> dict[str, Any]:
        out = _pack(
            shares={k: v for k, v in self.shares.items() if v}, known=self.known, sound=self.sound,
            sound_known=self.sound_known,
        )  # fmt: skip
        for name in ("plays", "listened_ms", "recordings"):
            out[name] = getattr(self, name)  # 0 and "not shared" (null) are different things
        return out

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Window:
        return cls(
            plays=data.get("plays", 0), listened_ms=data.get("listened_ms", 0), recordings=data.get("recordings", 0),
            shares={k: {str(i): float(s) for i, s in (v or {}).items()}
                    for k, v in (data.get("shares") or {}).items() if k in DIMENSIONS},
            known={k: float(v) for k, v in (data.get("known") or {}).items() if k in DIMENSIONS},
            sound={k: float(v) for k, v in (data.get("sound") or {}).items()},
            sound_known=float(data.get("sound_known") or 0.0),
        )  # fmt: skip


# How much plays in each window count toward a track's affinity, and what was said about it.
PLAY_WEIGHTS = {"now": 0.5, "year": 0.35, "earlier": 0.15}
SAID_LIKED = 0.6
SAID_RATED = {3: 0.2, 4: 0.5, 5: 0.75}


@dataclass(slots=True)
class TrackAffinity:
    """How much someone likes one recording, in parts. ``now``, ``year``, ``earlier``: how strongly it was played in the
    window, 0 to 1 against what is usual for that person (``year`` leaves ``now`` out, so a window can be removed without
    touching the others). ``plays`` counts everything, ``plays_year`` the last 12 months (``now`` included); dates are
    days in the person's time zone. Dislikes (hidden, rated 1 or 2) aren't here but in ``TasteProfile.dislikes``."""

    key: str
    work_id: uuid.UUID | None = None  # the composition, to see other versions of the same song
    now: float = 0.0
    year: float = 0.0
    earlier: float = 0.0
    plays: int | None = 0
    plays_year: int | None = 0
    completion: float | None = None  # the part of the plays that went to the end
    repeats: float | None = None  # the part of the plays that came right after another one of it
    liked: bool = False
    rating: int | None = None
    first_on: date | None = None
    last_on: date | None = None

    @property
    def track_id(self) -> uuid.UUID | None:
        return split_key(self.key)[0]

    @property
    def external_recording_id(self) -> uuid.UUID | None:
        return split_key(self.key)[1]

    @property
    def played(self) -> float:
        """The affinity from plays alone, 0 to 1."""
        value = sum(weight * float(getattr(self, window)) for window, weight in PLAY_WEIGHTS.items())
        if self.completion is not None:
            value *= 0.6 + 0.4 * self.completion
        return min(1.0, max(0.0, value))

    @property
    def said(self) -> float:
        """The affinity from a like or rating alone, 0 to 1."""
        return max(SAID_LIKED if self.liked else 0.0, SAID_RATED.get(self.rating or 0, 0.0))

    @property
    def score(self) -> float:
        """0 to 1: plays and words together, either one is enough."""
        return 1.0 - (1.0 - self.played) * (1.0 - self.said)

    def to_json(self) -> dict[str, Any]:
        out = _pack(
            key=self.key, work_id=self.work_id, now=self.now, year=self.year, earlier=self.earlier, plays=self.plays,
            plays_year=self.plays_year, liked=self.liked, rating=self.rating, first_on=self.first_on,
            last_on=self.last_on,
        )  # fmt: skip
        for name in ("completion", "repeats"):
            value = getattr(self, name)
            if value is not None:
                out[name] = round(value, 3)
        return out

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TrackAffinity:
        return cls(
            key=str(data["key"]), work_id=_uuid(data.get("work_id")), now=float(data.get("now") or 0),
            year=float(data.get("year") or 0), earlier=float(data.get("earlier") or 0),
            plays=int(data.get("plays") or 0), plays_year=int(data.get("plays_year") or 0),
            completion=data.get("completion"), repeats=data.get("repeats"), liked=bool(data.get("liked")),
            rating=data.get("rating"), first_on=_day(data.get("first_on")), last_on=_day(data.get("last_on")),
        )  # fmt: skip


@dataclass(slots=True)
class Said:
    """What someone said outright, per kind: recording keys, album, artist and genre ids. Once for likes, once for
    dislikes (hides, ratings of 1 and 2, "not for me" in Discover)."""

    tracks: list[str] = field(default_factory=list)
    albums: list[str] = field(default_factory=list)
    artists: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)

    KINDS: ClassVar[tuple[str, ...]] = ("tracks", "albums", "artists", "genres")

    @property
    def count(self) -> int:
        return sum(len(getattr(self, kind)) for kind in self.KINDS)

    def to_json(self) -> dict[str, Any]:
        return _pack(**{kind: getattr(self, kind) for kind in self.KINDS})

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Said:
        return cls(**{kind: [str(v) for v in data.get(kind) or []] for kind in cls.KINDS})


@dataclass(slots=True)
class VersionTaste:
    """The person's version preferences (``versions/prefs.py``). ``explicit`` is None when they don't share it."""

    mode: str = "include_all"
    preferred_types: list[str] = field(default_factory=list)
    excluded_types: list[str] = field(default_factory=list)
    explicit: str | None = "any"

    def to_json(self) -> dict[str, Any]:
        return {"mode": self.mode, "preferred_types": self.preferred_types, "excluded_types": self.excluded_types,
                "explicit": self.explicit}  # fmt: skip

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> VersionTaste:
        return cls(mode=str(data.get("mode") or "include_all"), preferred_types=list(data.get("preferred_types") or []),
                   excluded_types=list(data.get("excluded_types") or []), explicit=data.get("explicit", "any"))  # fmt: skip


@dataclass(slots=True)
class Habits:
    """How someone listens, over the last 12 months (None: not enough to say). All but ``plays_per_day`` are parts from 0
    to 1: finished plays, skips, plays of something played before that day, plays of recordings new to them that year, and
    how widely plays spread over artists."""

    completion: float | None = None
    skips: float | None = None
    repeats: float | None = None
    discovery: float | None = None
    diversity: float | None = None
    plays_per_day: float | None = None  # on days with any listening

    NAMES: ClassVar[tuple[str, ...]] = (
        "completion", "skips", "repeats", "discovery", "diversity", "plays_per_day",
    )  # fmt: skip

    def to_json(self) -> dict[str, Any]:
        return {n: round(v, 4) for n in self.NAMES if (v := getattr(self, n)) is not None}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Habits:
        return cls(**{n: float(data[n]) for n in cls.NAMES if data.get(n) is not None})


@dataclass(slots=True)
class Discovered:
    """A recording someone played for the first time lately and kept playing."""

    key: str
    first_on: date
    strength: float = 0.0  # 0 to 1

    def to_json(self) -> dict[str, Any]:
        return {"key": self.key, "first_on": str(self.first_on), "strength": round(self.strength, 4)}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Discovered:
        return cls(key=str(data["key"]), first_on=date.fromisoformat(str(data["first_on"])),
                   strength=float(data.get("strength") or 0))  # fmt: skip


@dataclass(slots=True)
class Forgotten:
    """A recording someone used to play a lot and hasn't for a long time."""

    key: str
    last_on: date | None = None
    plays: int | None = 0
    strength: float = 0.0  # 0 to 1
    year: int | None = None  # the year they played it most

    def to_json(self) -> dict[str, Any]:
        return {"key": self.key, "last_on": str(self.last_on) if self.last_on else None, "plays": self.plays,
                "strength": round(self.strength, 4), "year": self.year}  # fmt: skip

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Forgotten:
        return cls(key=str(data["key"]), last_on=_day(data.get("last_on")), plays=int(data.get("plays") or 0),
                   strength=float(data.get("strength") or 0), year=data.get("year"))  # fmt: skip


@dataclass(slots=True)
class Basis:
    """What a profile rests on. ``source``: Time Machine's history, the plays of the last 12 months (Time Machine is off),
    or ``chosen`` (a guest: nothing was played). Counts are None when the person doesn't share statistics; ask
    ``MemberTaste.confidence`` whether there is enough to say something (0.5: 50 plays or 10 likes). ``warnings``: codes of
    ``registry.WARNINGS``."""

    source: Source = "recent_plays"
    plays: int | None = 0
    plays_year: int | None = 0
    likes: int | None = 0  # likes and ratings of 4 and 5, all kinds
    first_on: date | None = None
    last_on: date | None = None
    imported: bool = False  # imported history is in it
    warnings: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {"source": self.source, "plays": self.plays, "plays_year": self.plays_year, "likes": self.likes,
                "first_on": str(self.first_on) if self.first_on else None,
                "last_on": str(self.last_on) if self.last_on else None, "imported": self.imported,
                "warnings": self.warnings}  # fmt: skip

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Basis:
        return cls(source=data.get("source") or "recent_plays", plays=int(data.get("plays") or 0),
                   plays_year=int(data.get("plays_year") or 0), likes=int(data.get("likes") or 0),
                   first_on=_day(data.get("first_on")), last_on=_day(data.get("last_on")),
                   imported=bool(data.get("imported")), warnings=[str(w) for w in data.get("warnings") or []])  # fmt: skip


@dataclass(slots=True)
class TasteProfile:
    """One person's taste. ``windows``: what they played (:data:`WINDOWS`); ``chosen``: shares over what they said (the
    artists, albums and genres of likes, good ratings and interests), never from plays. ``since``: only listening from that
    day on is in it; ``with_private``: plays in private sessions are in it."""

    windows: dict[str, Window] = field(default_factory=lambda: {w: Window() for w in WINDOWS})
    chosen: Window = field(default_factory=Window)
    affinities: list[TrackAffinity] = field(default_factory=list)  # strongest first
    likes: Said = field(default_factory=Said)
    dislikes: Said = field(default_factory=Said)
    versions: VersionTaste = field(default_factory=VersionTaste)
    habits: Habits = field(default_factory=Habits)
    discovered: list[Discovered] = field(default_factory=list)  # latest first
    forgotten: list[Forgotten] = field(default_factory=list)  # strongest first
    basis: Basis = field(default_factory=Basis)
    since: date | None = None
    with_private: bool = False

    @property
    def confidence(self) -> float:
        return confidence(self.basis.plays, self.basis.likes)

    @property
    def empty(self) -> bool:
        """Whether it says nothing about what the person likes."""
        return (
            all(w.empty for w in self.windows.values())
            and self.chosen.empty
            and not self.affinities
            and not self.likes.count
        )

    def window(self, name: str) -> Window:
        return self.windows.get(name) or Window()

    def blended(self, dimension: str, weights: Mapping[str, float] | None = None) -> dict[str, float]:
        """One distribution over a dimension from every window that has it and from what was said, the latest counting
        most (by default 0.4 now, 0.3 year, 0.15 earlier, 0.15 chosen; the weights of empty ones go to the others)."""
        weights = weights or {"now": 0.4, "year": 0.3, "earlier": 0.15, "chosen": 0.15}
        parts = [(weights.get(w, 0.0), self.window(w).of(dimension)) for w in WINDOWS]
        parts.append((weights.get("chosen", 0.0), self.chosen.of(dimension)))
        out: dict[str, float] = {}
        for weight, dist in parts:
            for key, value in dist.items():
                out[key] = out.get(key, 0.0) + weight * value
        return shares(out)

    def capped(self) -> TasteProfile:
        """The same profile within the size limits, strongest and latest first (changed in place)."""
        self.affinities = sorted(self.affinities, key=lambda a: (-a.score, a.key))[:MAX_AFFINITIES]
        for window in (*self.windows.values(), self.chosen):
            for dimension, dist in window.shares.items():
                top = sorted(dist.items(), key=lambda row: (-row[1], row[0]))[: MAX_SHARES[dimension]]
                window.shares[dimension] = dict(top)
        for said in (self.likes, self.dislikes):
            for kind in Said.KINDS:
                setattr(said, kind, getattr(said, kind)[:MAX_SAID])
        self.discovered = sorted(self.discovered, key=lambda d: (d.first_on, d.key), reverse=True)[
            :MAX_NOTABLE
        ]
        self.forgotten = sorted(self.forgotten, key=lambda f: (-f.strength, f.key))[:MAX_NOTABLE]
        return self

    def to_json(self) -> dict[str, Any]:
        """What is stored (capped first)."""
        self.capped()
        return {
            "version": VERSION,
            "since": str(self.since) if self.since else None,
            "with_private": self.with_private,
            "windows": {name: window.to_json() for name, window in self.windows.items()},
            "chosen": self.chosen.to_json(),
            "affinities": [a.to_json() for a in self.affinities],
            "likes": self.likes.to_json(),
            "dislikes": self.dislikes.to_json(),
            "versions": self.versions.to_json(),
            "habits": self.habits.to_json(),
            "discovered": [d.to_json() for d in self.discovered],
            "forgotten": [f.to_json() for f in self.forgotten],
            "basis": self.basis.to_json(),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TasteProfile:
        """Read a stored document; ValueError when it has another shape (it's built again)."""
        if data.get("version") != VERSION:
            raise ValueError(f"not a taste document of version {VERSION}")
        windows = data.get("windows") or {}
        return cls(
            windows={w: Window.from_json(windows.get(w) or {}) for w in WINDOWS},
            chosen=Window.from_json(data.get("chosen") or {}),
            affinities=[TrackAffinity.from_json(a) for a in data.get("affinities") or []],
            likes=Said.from_json(data.get("likes") or {}),
            dislikes=Said.from_json(data.get("dislikes") or {}),
            versions=VersionTaste.from_json(data.get("versions") or {}),
            habits=Habits.from_json(data.get("habits") or {}),
            discovered=[Discovered.from_json(d) for d in data.get("discovered") or []],
            forgotten=[Forgotten.from_json(f) for f in data.get("forgotten") or []],
            basis=Basis.from_json(data.get("basis") or {}),
            since=_day(data.get("since")),
            with_private=bool(data.get("with_private")),
        )


@dataclass(slots=True)
class MemberTaste:
    """One participant as a Blend may use them now: what ``taste.for_blend`` returns. ``profile`` holds only what their
    switches allow; ``named`` says whether their name may be written beside something (``attribution`` on, not anonymous).
    ``missing``: there is no profile to read yet (it's being built); ``stale``: it's older than their latest listening.
    ``user_id`` is for entering the person's scope (``jobs.as_person``); it is None for guests and for modules, and never
    leaves the server."""

    member_id: uuid.UUID
    user_id: uuid.UUID | None
    kind: str  # user | guest
    role: str
    profile: TasteProfile
    sharing: frozenset[str] = frozenset()  # the switches that are on
    weight: float | None = None
    anonymous: bool = False
    named: bool = False
    stale: bool = False
    missing: bool = False
    confidence: float = 0.0
    warnings: tuple[str, ...] = ()  # codes of registry.WARNINGS

    def allows(self, *switches: str) -> bool:
        """Whether all of these switches are on."""
        return self.sharing.issuperset(switches)

    def affinity(self) -> dict[str, TrackAffinity]:
        """Their tracks by recording key."""
        return {a.key: a for a in self.profile.affinities}


# --- guests ---------------------------------------------------------------------------------------------------------


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class GuestArtist(_Input):
    """An artist a guest chose: one the Blend already shows (``id``) or a name they typed."""

    name: str = Field(min_length=1, max_length=200)
    id: uuid.UUID | None = None


class GuestRating(_Input):
    """A guest's rating of a track of the Blend (a recording key)."""

    key: str = Field(min_length=3, max_length=80, pattern=r"^[txs]:")
    rating: int = Field(ge=1, le=5)


class GuestTrack(_Input):
    """A row of a list a guest pasted or uploaded."""

    title: str = Field(min_length=1, max_length=500)
    artist: str | None = Field(default=None, max_length=500)


class GuestAnswers(_Input):
    discovery: Literal["familiar", "new"] | None = None
    energy: Literal["calm", "energetic"] | None = None
    versions: Literal["original", "any"] | None = None
    explicit: Literal["any", "clean"] | None = None
    decades: list[int] = Field(default_factory=list, max_length=15)
    languages: list[str] = Field(default_factory=list, max_length=20)


class GuestInput(_Input):
    """What a guest entered (``blend_guests.taste``): BQ validates and stores it, BT's ``taste.from_guest`` maps it to a
    :class:`TasteProfile` whose basis says ``chosen``. ``document``: a parsed ``sonara-taste-profile`` document
    (``taste.exchange.parse``) they brought."""

    artists: list[GuestArtist] = Field(default_factory=list, max_length=50)
    genres: list[uuid.UUID] = Field(default_factory=list, max_length=30)
    ratings: list[GuestRating] = Field(default_factory=list, max_length=500)
    tracks: list[GuestTrack] = Field(default_factory=list, max_length=500)
    answers: GuestAnswers = Field(default_factory=GuestAnswers)
    document: dict[str, Any] | None = None

    @property
    def empty(self) -> bool:
        chosen = self.artists or self.genres or self.ratings or self.tracks or self.document
        return not chosen and self.answers == GuestAnswers()
