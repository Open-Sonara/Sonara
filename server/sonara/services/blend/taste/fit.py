"""How well a recording fits one person's taste, from its artists, genres, moods and sound (never from anyone's listening
to it): for what they don't know yet (``analysis``, ``bridging``). What they do know is in their affinities.

Nothing known about a recording, or about what someone likes, is never "doesn't fit": what is missing is left out, and
with nothing left there is no answer.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from statistics import fmean
from typing import Any

from sonara.services.blend.taste.build import Known
from sonara.services.blend.taste.document import WINDOWS, TasteProfile
from sonara.services.timemachine.analytics import MIN_KNOWN_SHARE

WINDOW_WEIGHTS = {
    "now": 0.4,
    "year": 0.3,
    "earlier": 0.15,
    "chosen": 0.15,
}  # as ``TasteProfile.blended``

# Differences between two people's averages that count as "nothing in common" (averages lie close together).
SOUND_RANGE = {"energy": 0.4, "danceability": 0.4, "loudness": 8.0, "bpm": 0.3}  # bpm: relative
ONE_RECORDING = 1.5  # a single recording lies further from an average than another average does

PARTS = {"genres": 0.5, "artists": 0.2, "moods": 0.15, "sound": 0.15}


def windows_of(profile: TasteProfile) -> dict[str, Any]:
    return {**{w: profile.window(w) for w in WINDOWS}, "chosen": profile.chosen}


def known_share(profile: TasteProfile, dimension: str) -> float:
    """For which part of someone's music a dimension is known."""
    asked = known = 0.0
    for name, window in windows_of(profile).items():
        if dimension in window.known:
            asked += WINDOW_WEIGHTS[name]
            known += WINDOW_WEIGHTS[name] * window.known[dimension]
    return known / asked if asked else 0.0


def average_sound(profile: TasteProfile) -> tuple[dict[str, float], float]:
    """Play-weighted means over the windows, and the part of the music that was analyzed."""
    values: dict[str, float] = defaultdict(float)
    weights: dict[str, float] = defaultdict(float)
    asked = known = 0.0
    for name, window in windows_of(profile).items():
        if window.empty and not window.known:
            continue
        asked += WINDOW_WEIGHTS[name]
        known += WINDOW_WEIGHTS[name] * window.sound_known
        for feature, value in window.sound.items():
            weight = WINDOW_WEIGHTS[name] * window.sound_known
            values[feature] += value * weight
            weights[feature] += weight
    return {f: values[f] / weights[f] for f in values if weights[f] > 0}, known / asked if asked else 0.0


def alike(x: Mapping[str, float], y: Mapping[str, float], *, wide: float = 1.0) -> float | None:
    """How alike two sounds are, 0 to 1 (None: they have no feature in common)."""
    far = []
    for feature, span in SOUND_RANGE.items():
        if feature in x and feature in y:
            apart = abs(x[feature] - y[feature])
            if feature == "bpm":
                apart /= max(x[feature], y[feature], 1.0)
            far.append(min(1.0, apart / (span * wide)))
    return 1 - fmean(far) if far else None


def _relative(values: Mapping[str, float]) -> dict[str, float]:
    """Shares against the largest one. The square root keeps what someone plays a fair amount of visible beside what
    they play most."""
    top = max(values.values(), default=0.0)
    return {k: (v / top) ** 0.5 for k, v in values.items() if v > 0} if top > 0 else {}


@dataclass(frozen=True)
class Found:
    """How well something fits, 0 to 1, and what of it speaks for it (strongest first; genres are the most specific)."""

    score: float
    artists: tuple[str, ...] = ()
    genres: tuple[str, ...] = ()
    moods: tuple[str, ...] = ()


class Fit:
    """One person's taste, ready for asking about many recordings."""

    GOOD = 0.4  # from here on a value counts as a reason

    def __init__(self, profile: TasteProfile) -> None:
        self.artists = _relative(profile.blended("artists"))
        self.artists.update(dict.fromkeys(profile.likes.artists, 1.0))
        self.genres = _relative(profile.blended("genres"))
        self.subgenres = _relative(profile.blended("subgenres"))
        self.subgenres.update(dict.fromkeys(profile.likes.genres, 1.0))
        self.moods = _relative(profile.blended("moods"))
        sound, known = average_sound(profile)
        self.sound = sound if known >= MIN_KNOWN_SHARE else {}
        self.not_tracks = set(profile.dislikes.tracks)
        self.not_artists = set(profile.dislikes.artists)
        self.not_albums = set(profile.dislikes.albums)
        self.not_genres = set(profile.dislikes.genres)

    def disliked(self, key: str, known: Known) -> bool:
        """Whether they said they don't want it, its artist, its album or its genre."""
        return (
            key in self.not_tracks
            or not self.not_artists.isdisjoint(known.artists)
            or not self.not_albums.isdisjoint(known.albums)
            or not self.not_genres.isdisjoint((*known.genres, *known.subgenres))
        )

    def genre(self, known: Known) -> float | None:
        """The genres alone: the top-level one, and the subgenre where both sides have one."""
        if not known.genres or not (self.genres or self.subgenres):
            return None
        top = max((self.genres.get(g, 0.0) for g in known.genres), default=0.0)
        below = [self.subgenres.get(g, 0.0) for g in known.subgenres]
        return (top + max(below)) / 2 if below and self.subgenres else top

    def of(self, known: Known) -> Found | None:
        """None: nothing is known that could be compared."""
        parts: list[tuple[float, float]] = []
        genre = self.genre(known)
        if genre is not None:
            parts.append((PARTS["genres"], genre))
        if known.moods and self.moods:
            parts.append((PARTS["moods"], max(self.moods.get(m, 0.0) for m in known.moods)))
        sound = alike(known.sound, self.sound, wide=ONE_RECORDING)
        if sound is not None:
            parts.append((PARTS["sound"], sound))
        mine = [a for a in known.artists if a in self.artists]
        if not parts and not mine:
            return None
        if known.artists and self.artists:
            parts.append((PARTS["artists"], max((self.artists[a] for a in mine), default=0.0)))
        score = sum(w * s for w, s in parts) / sum(w for w, _ in parts)
        return Found(
            round(score, 4),
            self._good(known.artists, self.artists),
            self._good(known.subgenres, self.subgenres) or self._good(known.genres, self.genres),
            self._good(known.moods, self.moods),
        )

    def _good(self, values: Iterable[str], mine: Mapping[str, float]) -> tuple[str, ...]:
        found = [v for v in values if mine.get(v, 0.0) >= self.GOOD]
        return tuple(sorted(found, key=lambda v: (-mine[v], v)))
