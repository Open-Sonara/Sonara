"""What may be in a playlist at all (decisions §7.1, §7.2, §7.5): the Blend's content rules, votes and exclusions, who
can play a track, what left a short while ago. Each check names itself, so a generation can say what took away its
tracks.

Content rules, exclusions and vetoes hold for tracks people added too (:meth:`Filters.content`); the rest is only for what
is generated. Limits on how tracks sound apply to analyzed ones: an unanalyzed track isn't thrown out for something
nobody knows, it only counts a little less (:data:`UNKNOWN_SOUND`).
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sonara.services.blend.config import Nostalgia, Rules
from sonara.services.blend.generate_facts import Facts
from sonara.services.blend.generate_scoring import Voice
from sonara.services.blend.voting import Blocked

__all__ = ["UNKNOWN_SOUND", "Filters", "played_then"]

UNKNOWN_SOUND = 0.75
OLD_RELEASE_YEARS = 5  # "music from earlier years" without years of its own: released at least this long ago


def _strings(ids: Collection[uuid.UUID]) -> frozenset[str]:
    return frozenset(str(i) for i in ids)


@dataclass
class Filters:
    """``away``: recordings that left the playlist within ``no_repeat_days`` (or were taken out of it). ``seen``: for
    each participant, the recordings they may have (``Catalog.seen_by``). ``then``: in the mode ``nostalgia``, what
    people played in the years it's about (None: another mode). ``dropped``: how many each check turned away."""

    rules: Rules
    blocked: Blocked
    now: datetime
    away: frozenset[str] = frozenset()
    seen: dict[uuid.UUID, set[str]] = field(default_factory=dict)
    then: frozenset[str] | None = None
    dropped: Counter[str] = field(default_factory=Counter)

    def __post_init__(self) -> None:
        content = self.rules.content
        self._artists = _strings(self.blocked.artists) | _strings(content.artists_exclude)
        self._genres = _strings(self.blocked.genres) | _strings(content.genres.exclude)
        self._wanted_genres = _strings(content.genres.include)
        self._languages = frozenset(self.blocked.languages) | frozenset(content.languages.exclude)
        self._wanted_languages = frozenset(content.languages.include)
        self._versions = frozenset(self.blocked.version_types) | frozenset(self.rules.versions.exclude)
        self._works = _strings(self.blocked.works)
        self._clean = self.blocked.explicit or content.explicit == "clean_only"

    def content(self, facts: Facts) -> str | None:
        """Why this recording may not be in the Blend at all (None: it may)."""
        content = self.rules.content
        if facts.key in self.blocked.recordings or self._works.intersection(facts.works):
            return "blocked"
        if self._artists.intersection(facts.artists):
            return "artist"
        if self._genres.intersection(facts.genres):
            return "genre"
        if self._wanted_genres and not self._wanted_genres.intersection(facts.genres):
            return "genre"
        if self._languages.intersection(facts.languages):
            return "language"
        if self._wanted_languages and not self._wanted_languages.intersection(facts.languages):
            return "language"
        if self._versions.intersection(facts.versions):
            return "version"
        if self._clean and (facts.explicit or "explicit" in facts.versions):
            return "explicit"
        if content.decades and facts.decade not in content.decades:
            return "decade"
        return None

    def _age(self, facts: Facts) -> bool:
        days = self.rules.max_track_age_days
        return days is None or (
            facts.added_at is not None and facts.added_at >= self.now - timedelta(days=days)
        )

    def _sound(self, facts: Facts) -> bool:
        sound = self.rules.sound
        for least, value in ((sound.energy_min, facts.energy), (sound.danceability_min, facts.danceability)):
            if least is not None and value is not None and value * 100 < least:
                return False
        if facts.bpm is None:
            return True
        return not (
            (sound.bpm_min is not None and facts.bpm < sound.bpm_min)
            or (sound.bpm_max is not None and facts.bpm > sound.bpm_max)
        )

    @property
    def needs_sound(self) -> bool:
        return any(v is not None for v in self.rules.sound.model_dump().values())

    def available(self, facts: Facts) -> bool:
        """Whether the Blend's availability rule lets it in (``listener`` is settled again when someone reads it)."""
        mode = self.rules.availability
        if mode == "any":
            return True
        if facts.track_id is None:
            return mode == "external"
        if not facts.here:
            return False
        if mode == "everyone":
            return all(facts.key in seen for seen in self.seen.values())
        return not self.seen or any(facts.key in seen for seen in self.seen.values())

    def _from_then(self, facts: Facts) -> bool:
        if self.then is None or facts.key in self.then:
            return True
        years = self.rules.nostalgia or Nostalgia()
        if facts.year is None:
            return False
        last = years.to_year
        if last is None:  # "from 2005 on", or simply earlier years
            last = self.now.year - (OLD_RELEASE_YEARS if years.from_year is None else 0)
        return (years.from_year or 0) <= facts.year <= last

    def check(self, facts: Facts, *, current: bool = False) -> str | None:
        """Why this recording can't be picked (None: it can). ``current``: it's in the playlist now, so it didn't leave."""
        reason = self.content(facts)
        if reason is None and not self._age(facts):
            reason = "age"
        if reason is None and not self._sound(facts):
            reason = "sound"
        if reason is None and not self.available(facts):
            reason = "availability"
        if reason is None and not current and facts.key in self.away:
            reason = "repeat"
        if reason is None and not self._from_then(facts):
            reason = "years"
        if reason is not None:
            self.dropped[reason] += 1
        return reason


def played_then(voices: Collection[Voice], years: Nostalgia | None, canonical: Mapping[str, str] | None = None
                ) -> frozenset[str]:  # fmt: skip
    """What participants played in earlier years (in ``years``, as far as the taste documents tell): only from people who
    share those years."""
    first = years.from_year if years is not None else None
    last = years.to_year if years is not None else None

    def within(start: int | None, end: int | None) -> bool:
        if first is None and last is None:
            return True
        return start is not None and end is not None and start <= (last or end) and end >= (first or start)

    out: set[str] = set()
    for voice in voices:
        profile = voice.taste.profile
        for a in profile.affinities:
            if a.earlier > 0 and within(
                a.first_on.year if a.first_on else None, a.last_on.year if a.last_on else None
            ):
                out.add(a.key)
        out.update(f.key for f in profile.forgotten if within(f.year, f.year))
    return frozenset((canonical or {}).get(k, k) for k in out)
