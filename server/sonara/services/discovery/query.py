"""Understanding search phrases such as "electronic from the 2010s", "chill songs under four minutes",
"unplayed rock tracks", "recently added flac" or "favorite songs by Daft Punk".

Recognized words become smart-playlist conditions; every interpretation is reported back (so the interface
can show it and the person can drop it) and leftover words still search titles, artists and albums.
Nothing is guessed beyond the vocabulary below plus the library's own genre, mood and language names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Genre, Mood
from sonara.services.metadata import categories
from sonara.services.metadata.genres import GenreIndex, genre_key

_WORD = re.compile(r"[\w'&+-]+", re.UNICODE)
FILLER = {"songs", "song", "music", "tracks", "track", "the", "a", "an", "of", "with", "and", "some", "my", "me",
          "all", "any", "from", "in", "for", "to", "that", "are", "is", "stuff", "tunes", "please", "show",
          "play"}  # fmt: skip
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}  # fmt: skip
DECADE_WORDS = {"fifties": 1950, "sixties": 1960, "seventies": 1970, "eighties": 1980, "nineties": 1990}
CODECS = {"flac", "mp3", "opus", "aac", "alac", "wav", "ogg", "vorbis", "m4a"}


@dataclass(slots=True)
class Interpretation:
    label: str
    condition: dict[str, Any]
    words: str
    start: int = 0


@dataclass(slots=True)
class Parsed:
    conditions: list[Interpretation] = field(default_factory=list)
    text: str = ""

    @property
    def rules(self) -> dict[str, Any]:
        rules: list[dict[str, Any]] = [c.condition for c in self.conditions]
        if self.text:
            rules.append({"match": "any", "rules": [
                {"field": "title", "op": "contains", "value": self.text},
                {"field": "artist", "op": "contains", "value": self.text},
                {"field": "album", "op": "contains", "value": self.text},
            ]})  # fmt: skip
        return {"match": "all", "rules": rules}


def _number(word: str) -> int | None:
    if word.isdigit():
        return int(word)
    return NUMBERS.get(word)


def parse(db: Session, query: str) -> Parsed:
    words = [w for w in _WORD.findall(query.lower()) if w]
    used = [False] * len(words)
    out = Parsed()

    def take(i: int, j: int, label: str, condition: dict[str, Any]) -> None:
        for k in range(i, j):
            used[k] = True
        out.conditions.append(Interpretation(label, condition, " ".join(words[i:j]), i))

    # "by <artist…>" consumes the rest of the phrase.
    for i, word in enumerate(words):
        if word == "by" and i + 1 < len(words):
            name = " ".join(words[i + 1 :])
            take(i, len(words), f"by {name}", {"field": "artist", "op": "contains", "value": name})
            break

    i = 0
    while i < len(words):
        if used[i]:
            i += 1
            continue
        w = words[i]
        nxt = words[i + 1] if i + 1 < len(words) else ""
        decade = re.fullmatch(r"'?(\d{2}|\d{4})s", w)
        if decade or w in DECADE_WORDS:
            if w in DECADE_WORDS:
                start = DECADE_WORDS[w]
            else:
                assert decade is not None
                start = int(decade.group(1))
                start = start if start >= 1000 else (1900 + start if start >= 30 else 2000 + start)
            take(
                i,
                i + 1,
                f"the {start}s",
                {"field": "year", "op": "between", "value": start, "value2": start + 9},
            )
        elif re.fullmatch(r"(19|20)\d\d", w) and i > 0 and words[i - 1] in ("from", "in"):
            take(i, i + 1, f"from {w}", {"field": "year", "op": "eq", "value": int(w)})
        elif w in ("under", "below", "shorter", "over", "above", "longer") and i + 1 < len(words):
            j = i + 1
            if words[j] == "than" and j + 1 < len(words):
                j += 1
            minutes = _number(words[j])
            if (
                minutes is not None
                and j + 1 < len(words)
                and words[j + 1] in ("minutes", "minute", "mins", "min")
            ):
                op = "lt" if w in ("under", "below", "shorter") else "gt"
                take(i, j + 2, f"{'under' if op == 'lt' else 'over'} {minutes} min",
                     {"field": "duration", "op": op, "value": minutes * 60})  # fmt: skip
        elif w in ("unplayed",) or (w in ("never", "not") and nxt == "played"):
            take(
                i, i + (1 if w == "unplayed" else 2), "never played", {"field": "last_played", "op": "empty"}
            )
        elif w in ("favorite", "favourite", "favorites", "favourites", "liked", "loved"):
            take(i, i + 1, "liked", {"field": "favorite", "op": "eq", "value": True})
        elif w in ("recently", "recent", "newly") and nxt in ("added", "imported"):
            take(i, i + 2, "added in the last 30 days", {"field": "added", "op": "in_last", "value": 30})
        elif w in ("recently", "recent") and nxt == "played":
            take(
                i, i + 2, "played in the last 14 days", {"field": "last_played", "op": "in_last", "value": 14}
            )
        elif w in CODECS:
            codec = {"ogg": "vorbis", "m4a": "aac"}.get(w, w)
            take(i, i + 1, w.upper(), {"field": "format", "op": "eq", "value": codec})
        elif w == "lossless":
            take(i, i + 1, "lossless", {"field": "lossless", "op": "eq", "value": True})
        elif w in ("hi-res", "hires", "high-res"):
            take(i, i + 1, "hi-res", {"field": "bit_depth", "op": "gt", "value": 16})
        elif w == "fast":
            take(i, i + 1, "fast", {"field": "bpm", "op": "gt", "value": 120})
        elif w == "slow":
            take(i, i + 1, "slow", {"field": "bpm", "op": "lt", "value": 90})
        i += 1

    # Genres, moods/activities and languages: longest phrase first (up to three words).
    genre_index = GenreIndex.load(db)
    genre_names = dict(db.execute(select(Genre.id, Genre.name)).all())
    moods = categories.MoodIndex.load(db)
    mood_names = dict(db.execute(select(Mood.id, Mood.name)).all())
    for size in (3, 2, 1):
        for start in range(len(words) - size + 1):
            if any(used[start : start + size]):
                continue
            phrase = " ".join(words[start : start + size])
            if size == 1 and phrase in FILLER:
                continue
            gid = genre_index.keys.get(genre_key(phrase))
            if gid is not None:
                take(
                    start,
                    start + size,
                    genre_names.get(gid, phrase),
                    {"field": "genre", "op": "eq", "value": str(gid)},
                )
                continue
            mid = moods.keys.get(categories.mood_key(phrase))
            if mid is not None:
                take(
                    start,
                    start + size,
                    mood_names.get(mid, phrase),
                    {"field": "mood", "op": "eq", "value": str(mid)},
                )
                continue
            if size == 1 and phrase in categories._NAMES:  # "japanese", "instrumental"
                code = categories._NAMES[phrase]
                take(
                    start, start + size, phrase.capitalize(), {"field": "language", "op": "eq", "value": code}
                )

    out.text = " ".join(w for w, u in zip(words, used, strict=True) if not u and w not in FILLER)
    out.conditions.sort(key=lambda c: c.start)  # in the order the words were typed
    return out
