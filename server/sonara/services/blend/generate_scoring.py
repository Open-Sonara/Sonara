"""How much each participant would like a recording, 0 to 1 (decisions §7.1, §7.3).

A :class:`Voice` is one participant's taste made comparable: shares are measured against the person's own strongest
artist, genre and track, so 200 plays of a favorite say as much as 4 plays of someone else's (spec 57.8). A recording
they know scores by how much they like it; one they don't by what is like it: its artists, genres, sound, decade,
language and mood, as far as both sides say something. What one side doesn't know is left out of the sum, so missing
data never reads as dislike.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from sonara.services.blend.generate_facts import Catalog, Facts
from sonara.services.blend.taste.document import MemberTaste
from sonara.services.versions.prefs import Prefs

__all__ = ["Fit", "Voice", "fits", "voices"]

PARTS = {"artist": 0.45, "genre": 0.3, "sound": 0.1, "decade": 0.07, "language": 0.04, "mood": 0.04}
ENOUGH = 0.5  # the weight of parts that must be known for a guess to count in full
GUESS = 0.7  # a recording nobody has played yet never counts as much as a favorite
OTHER_VERSION = 0.7  # they like another version of the same song
SIMILAR = 0.75  # an artist like one they like
GENRE_DISLIKED = 0.4
TOP = 5  # a person's scale: the mean of their five strongest tracks
AVOIDED = 99  # ``versions.prefs.Prefs.rank``: a type of version the person left out


@dataclass(frozen=True, slots=True)
class Fit:
    """One participant and one recording. ``known``: they have played, liked or rated it; ``disliked``: they said they
    don't like it, its album or its artist."""

    score: float = 0.0
    known: bool = False
    disliked: bool = False


def _scaled(weights: Mapping[str, float]) -> dict[str, float]:
    """Shares against the largest one; the root keeps smaller favorites visible."""
    top = max(weights.values(), default=0.0)
    return {k: math.sqrt(v / top) for k, v in weights.items() if v > 0} if top > 0 else {}


@dataclass
class Voice:
    """One contributing participant (see the module)."""

    taste: MemberTaste
    tracks: dict[str, float] = field(default_factory=dict)  # how much they like each recording they know
    works: dict[str, tuple[float, str]] = field(default_factory=dict)  # their best version of each song
    artists: dict[str, float] = field(default_factory=dict)
    genres: dict[str, float] = field(default_factory=dict)
    decades: dict[str, float] = field(default_factory=dict)
    languages: dict[str, float] = field(default_factory=dict)
    moods: dict[str, float] = field(default_factory=dict)
    sound: dict[str, float] = field(default_factory=dict)
    similar: dict[str, tuple[float, str]] = field(
        default_factory=dict
    )  # artist → (likeness, the one they like)
    no_tracks: frozenset[str] = frozenset()
    no_albums: frozenset[str] = frozenset()
    no_artists: frozenset[str] = frozenset()
    no_genres: frozenset[str] = frozenset()
    prefs: Prefs = field(default_factory=Prefs)

    @property
    def id(self) -> uuid.UUID:
        return self.taste.member_id

    @classmethod
    def of(cls, taste: MemberTaste, catalog: Catalog) -> Voice:
        """``catalog`` has the facts of the person's tracks loaded (:func:`voices` does that)."""
        profile = taste.profile
        strongest = sorted((a.score for a in profile.affinities), reverse=True)[:TOP]
        top = sum(strongest) / len(strongest) if strongest else 0.0
        out = cls(taste=taste)
        for a in profile.affinities:
            key = catalog.canonical(a.key)
            value = min(1.0, a.score / top) if top > 0 else 0.0
            out.tracks[key] = max(value, out.tracks.get(key, 0.0))
            facts = catalog.get(key)
            songs = (
                facts.works if facts is not None and facts.works else (str(a.work_id),) if a.work_id else ()
            )
            for work in songs:
                if value > out.works.get(work, (0.0, ""))[0]:
                    out.works[work] = (value, key)
        for key in profile.likes.tracks:
            out.tracks.setdefault(catalog.canonical(key), 0.6)
        out.artists = _scaled(profile.blended("artists"))
        for artist_id in profile.likes.artists:
            out.artists[artist_id] = max(0.8, out.artists.get(artist_id, 0.0))
        out.genres = {**_scaled(profile.blended("subgenres")), **_scaled(profile.blended("genres"))}
        for genre_id in profile.likes.genres:
            out.genres[genre_id] = max(0.8, out.genres.get(genre_id, 0.0))
        out.decades = _scaled(profile.blended("decades"))
        out.languages = _scaled(profile.blended("languages"))
        out.moods = _scaled(profile.blended("moods"))
        out.sound = _sound(taste)
        out.no_tracks = frozenset(catalog.canonical(k) for k in profile.dislikes.tracks)
        out.no_albums = frozenset(profile.dislikes.albums)
        out.no_artists = frozenset(profile.dislikes.artists)
        out.no_genres = frozenset(profile.dislikes.genres)
        versions = profile.versions
        out.prefs = Prefs(mode=versions.mode, preferred_types=list(versions.preferred_types),
                          excluded_types=list(versions.excluded_types), explicit=versions.explicit or "any")  # fmt: skip
        return out

    # --- scoring ------------------------------------------------------------------------------------------------------

    def fit(self, facts: Facts) -> Fit:
        liked = self.tracks.get(facts.key)
        if facts.key in self.no_tracks or (facts.album_id in self.no_albums and liked is None):
            return Fit(0.0, liked is not None, True)
        if liked is None and self.no_artists and self.no_artists.intersection(facts.by):
            return Fit(0.0, False, True)
        guess = self._guess(facts) * self._version(facts, known=False)
        if liked is not None:
            return Fit(max(liked * self._version(facts, known=True), guess), True, False)
        for work in facts.works:
            if work in self.works:
                guess = max(guess, OTHER_VERSION * self.works[work][0] * self._version(facts, known=False))
        return Fit(guess, False, False)

    def _guess(self, facts: Facts) -> float:
        parts: list[tuple[float, float]] = []
        if self.artists and facts.artists:
            best = max((self.artists.get(a, 0.0) for a in facts.artists), default=0.0)
            near = max((self.similar[a][0] for a in facts.artists if a in self.similar), default=0.0)
            parts.append((PARTS["artist"], max(best, SIMILAR * near)))
        if self.genres and facts.genres:
            values = [self.genres.get(g, 0.0) for g in facts.genres]
            parts.append((PARTS["genre"], 0.6 * max(values) + 0.4 * sum(values) / len(values)))
        sound = self._sounds_like(facts)
        if sound is not None:
            parts.append((PARTS["sound"], sound))
        if self.decades and facts.decade is not None:
            parts.append((PARTS["decade"], self.decades.get(str(facts.decade), 0.0)))
        if self.languages and facts.languages:
            parts.append((PARTS["language"], max(self.languages.get(v, 0.0) for v in facts.languages)))
        if self.moods and facts.moods:
            parts.append((PARTS["mood"], max(self.moods.get(v, 0.0) for v in facts.moods)))
        weight = sum(w for w, _ in parts)
        if weight <= 0:
            return 0.0
        value = sum(w * v for w, v in parts) / weight * min(1.0, weight / ENOUGH)
        if self.no_genres and self.no_genres.intersection(facts.genres):
            value *= GENRE_DISLIKED
        return GUESS * value

    def _sounds_like(self, facts: Facts) -> float | None:
        parts: list[float] = []
        usual_bpm = self.sound.get("bpm") or 0.0
        if facts.bpm and facts.bpm > 0 and usual_bpm > 0:  # (a tempo of 0 or less isn't known)
            octaves = abs(math.log2(facts.bpm / usual_bpm))
            parts.append(max(0.0, 1.0 - min(octaves, abs(octaves - 1)) / 0.4))
        for name in ("energy", "danceability"):
            value, usual = getattr(facts, name), self.sound.get(name)
            if value is not None and usual is not None:
                parts.append(max(0.0, 1.0 - 1.5 * abs(value - usual)))
        return sum(parts) / len(parts) if parts else None

    def _version(self, facts: Facts, *, known: bool) -> float:
        """What the person's version preferences cost a recording: a preference is never a veto (decisions §7.5)."""
        version, _ = self.prefs.rank(facts.versions, facts.explicit)
        cost = 1.0
        if version >= AVOIDED:
            cost = 0.6 if known else 0.25
        elif version > 0 and not known:
            cost = 0.85
        if self.prefs.explicit == "clean" and (facts.explicit or "explicit" in facts.versions):
            cost *= 0.9 if known else 0.6
        elif self.prefs.explicit == "explicit" and "clean" in facts.versions:
            cost *= 0.85
        return cost


def _sound(taste: MemberTaste) -> dict[str, float]:
    """How the person's music sounds on average, lately counting more."""
    totals: dict[str, float] = {}
    weights: dict[str, float] = {}
    for name, weight in (("now", 0.5), ("year", 0.35), ("earlier", 0.15)):
        window = taste.profile.window(name)
        for feature, value in window.sound.items():
            part = weight * window.sound_known
            if part > 0:
                totals[feature] = totals.get(feature, 0.0) + part * value
                weights[feature] = weights.get(feature, 0.0) + part
    return {name: totals[name] / weights[name] for name in totals}


def voices(tastes: Iterable[MemberTaste], catalog: Catalog) -> list[Voice]:
    """The participants whose profile says something, in the order given."""
    said = [t for t in tastes if not t.profile.empty]
    catalog.load(
        key
        for t in said
        for key in (
            *(a.key for a in t.profile.affinities),
            *t.profile.likes.tracks,
            *t.profile.dislikes.tracks,
        )
    )
    return [Voice.of(t, catalog) for t in said]


def fits(facts: Iterable[Facts], everyone: Iterable[Voice]) -> dict[str, dict[uuid.UUID, Fit]]:
    """``{recording key: {member id: Fit}}``."""
    people = list(everyone)
    return {f.key: {v.id: v.fit(f) for v in people} for f in facts}
