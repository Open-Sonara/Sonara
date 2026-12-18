"""Rewind quizzes and challenges.

Questions come from the user's own listening (personal quizzes) or from the library alone (shared challenges).
Every question has exactly one right answer, checked when it is generated: choices are compared by their folded
labels (and songs also by their core title and artists), and nothing else shown can be a second right answer.

What a client sees of a question reveals nothing that identifies the answer: the prompt, choice labels and, for
audio and cover questions, quiz-scoped URLs (``/rewind/quizzes/{id}/questions/{n}/clip`` and ``…/cover``) that
check ownership and send a freshly cut clip (no tags) or the cover image, never a track, album or artwork id.

Questions are served one at a time and in order; the server records when each was first served, and the time
bonus is measured from that moment, not from anything the client reports.
"""

from __future__ import annotations

import math
import random
import secrets
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Genre,
    RewindAchievement,
    RewindChallenge,
    RewindQuiz,
    Track,
    TrackArtist,
    TrackGenre,
    User,
)
from sonara.services import imported_history
from sonara.services import statistics as stats
from sonara.services.library.catalog import role_ids
from sonara.services.library.text import fold
from sonara.services.matching import core_title
from sonara.services.timemachine import history as reader
from sonara.services.timemachine import keys

DIFFICULTIES_ORDER = ("easy", "normal", "hard", "expert")
CLIP_S = {"easy": 15, "normal": 10, "hard": 5, "expert": 3}
MULTIPLIER = {"easy": 1.0, "normal": 1.5, "hard": 2.0, "expert": 3.0}
TIME_WINDOW_MS = 10_000  # the time bonus shrinks to nothing over this long (after an audio question's clip)
PERSONAL_TYPES = ("guess_song", "guess_artist", "album_cover", "most_played", "listening_time", "timeline",
                  "release_year", "genre_challenge", "reverse_rewind")  # fmt: skip
LIBRARY_TYPES = ("guess_song", "guess_artist", "album_cover", "release_year", "genre_challenge")
HARD_POOL = 40  # hard picks distractors among this many of the closest tracks; expert takes the closest
ACHIEVEMENTS = {
    "first_quiz": "First quiz finished",
    "perfect_round": "A perfect round (5+ questions)",
    "streak_5": "Five right answers in a row",
    "expert_clear": "80% or better on Expert",
    "regular": "Ten quizzes finished",
    "challenger": "Took part in a challenge",
}
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")  # fmt: skip


# --- material -----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Item:
    """A song (all tracks with the same folded "title — artists" label) or an artist (by folded name)."""

    key: str
    label: str
    # songs: core title and artists, so "Song" and "Song (Live)" by the same artist aren't both shown
    core: str
    tracks: set[uuid.UUID] = field(default_factory=set)
    plays: int = 0
    listening_ms: int = 0
    days: set[date] = field(default_factory=set)
    months: dict[str, int] = field(default_factory=dict)

    @property
    def minutes(self) -> int:
        return round(self.listening_ms / 60_000)

    def peak_months(self) -> set[str]:
        top = max(self.months.values(), default=0)
        return {m for m, n in self.months.items() if n == top} if top else set()


class _Pool:
    """Tracks a quiz can use, with what makes their answers unambiguous."""

    def __init__(self, db: Session, user: User, p: stats.Period | None, difficulty: str, rng: random.Random,
                 *, clips: bool) -> None:  # fmt: skip
        self.db, self.user, self.p = db, user, p
        self.difficulty, self.rng, self.clips = difficulty, rng, clips
        self.plays: dict[uuid.UUID, int] = {}
        self.reading: stats.Reading | None = None
        self._months: list[tuple[uuid.UUID, reader.MonthRow]] | None = None
        if p is not None:
            self.reading = stats.Reading(db, user, p)
            self.plays = {t: row.plays for t, row in self.reading.visible.tracks.items() if row.plays > 0}
        library = list(
            db.scalars(select(Track.id).where(Track.available.is_(True)).order_by(func.random()).limit(400))
        )
        self.library = library
        ranked = sorted(self.plays, key=lambda t: (-self.plays[t], str(t)))
        n = len(ranked)
        if p is None or n == 0:
            self.targets = library
        elif difficulty == "easy":
            self.targets = ranked[: max(4, math.ceil(n / 4))]
        elif difficulty == "normal":
            self.targets = ranked
        elif difficulty == "hard":
            self.targets = ranked[n // 2 :] or ranked
        else:
            self.targets = [t for t in ranked if self.plays[t] <= 2] or ranked[n // 2 :] or ranked
        self._tracks: dict[uuid.UUID, Track | None] = {}
        self._labels: dict[uuid.UUID, tuple[str, str, list[str]]] = {}  # label, core key, artist names
        self._index: Any = None
        self._songs: dict[str, _Item] | None = None
        self._artists: dict[str, _Item] | None = None

    def track(self, track_id: uuid.UUID) -> Track | None:
        if track_id not in self._tracks:
            self._tracks[track_id] = self.db.get(Track, track_id)
        return self._tracks[track_id]

    def _load_labels(self, ids: Iterable[uuid.UUID]) -> None:
        missing = [i for i in dict.fromkeys(ids) if i not in self._labels]
        for start in range(0, len(missing), 1000):
            chunk = missing[start : start + 1000]
            titles = dict(self.db.execute(select(Track.id, Track.title).where(Track.id.in_(chunk))).all())
            names: dict[uuid.UUID, list[str]] = defaultdict(list)
            for track_id, name in self.db.execute(
                select(TrackArtist.track_id, Artist.name).join(Artist, Artist.id == TrackArtist.artist_id)
                .where(TrackArtist.track_id.in_(chunk), TrackArtist.role == "primary")
                .order_by(TrackArtist.track_id, TrackArtist.position)
            ).all():  # fmt: skip
                names[track_id].append(name)
            for track_id, title in titles.items():
                artists = names.get(track_id, [])
                label = f"{title} — {', '.join(artists)}" if artists else title
                core = f"{core_title(title) or fold(title)}|{fold(', '.join(artists))}"
                self._labels[track_id] = (label, core, artists)

    def label(self, track: Track | uuid.UUID) -> str:
        track_id = track if isinstance(track, uuid.UUID) else track.id
        self._load_labels([track_id])
        found = self._labels.get(track_id)
        return found[0] if found else (track.title if isinstance(track, Track) else "")

    def core(self, track_id: uuid.UUID) -> str:
        self._load_labels([track_id])
        found = self._labels.get(track_id)
        return found[1] if found else ""

    def artist_names(self, track: Track) -> list[str]:
        self._load_labels([track.id])
        found = self._labels.get(track.id)
        return list(found[2]) if found else []

    def artist_names_of(self, credits: Iterable[tuple[uuid.UUID, uuid.UUID]]) -> dict[uuid.UUID, str]:
        """The names of the artists of (track, artist) pairs."""
        ids = list({artist for _, artist in credits})
        return dict(self.db.execute(select(Artist.id, Artist.name).where(in_values(Artist.id, ids))).all())

    # similarity (hard and expert)

    def index(self) -> Any:
        if self._index is None:
            from sonara.services.discovery import library_index

            self._index = library_index.load(self.db)
        return self._index

    def similar(self, target: uuid.UUID, pool: list[uuid.UUID], exclude: set[uuid.UUID]) -> list[uuid.UUID]:
        """``pool`` (plus, for expert, tracks of the target's genres and artists) ranked by likeness to ``target``:
        shared genres and moods, related artists, the sound (tempo, energy, key) and era."""
        from sonara.services.discovery.library_index import similarity

        index = self.index()
        info = index.tracks.get(target)
        if info is None:
            return []
        candidates = set(pool)
        if self.difficulty == "expert":
            for group in [*(index.by_genre.get(g, []) for g in info.genres),
                          *(index.by_artist.get(a, []) for a in info.artists)]:  # fmt: skip
                candidates.update(group if len(group) <= 300 else self.rng.sample(group, 300))
        candidates -= exclude | {target}
        scored = [(similarity(info, index.tracks[c]), str(c), c) for c in candidates if c in index.tracks]
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [c for _, _, c in scored]

    def distractor_ids(self, exclude: set[uuid.UUID], target: uuid.UUID | None = None) -> list[uuid.UUID]:
        """Candidate distractors: shuffled on easy and normal; on hard drawn from the closest tracks to ``target``
        (closer choices), and on expert the closest first (similar artists and sound)."""
        pool = list(dict.fromkeys(t for t in (list(self.plays) + self.library) if t not in exclude))
        if self.difficulty in ("hard", "expert") and target is not None:
            ranked = self.similar(target, pool, exclude)
            if ranked:
                if self.difficulty == "hard":
                    head, rest = ranked[:HARD_POOL], ranked[HARD_POOL:]
                    self.rng.shuffle(head)
                    ranked = head + rest
                seen = set(ranked)
                tail = [t for t in pool if t not in seen]
                self.rng.shuffle(tail)
                return ranked + tail
        self.rng.shuffle(pool)
        return pool

    # what the listener did in the period, per song and per artist

    def _monthly(self) -> list[tuple[uuid.UUID, reader.MonthRow]]:
        """Each track's plays, listening time and days with a play, per month of the period (the tracks the listener
        may see: those they only skipped have listening time too)."""
        if self._months is None:
            assert self.reading is not None
            r = self.reading
            rows = reader.recording_months(r.db, r.sc, r.first, r.last)
            self._months = [(t, m) for m in rows if (t := keys.track_id(m.key)) in r.visible.tracks and t]
        return self._months

    def songs(self) -> dict[str, _Item]:
        if self._songs is None:
            self._songs = {}
            if self.reading is not None:
                monthly = self._monthly()
                self._load_labels(t for t, _ in monthly)
                for track_id, row in monthly:
                    found = self._labels.get(track_id)
                    if found is None:
                        continue
                    key = fold(found[0])
                    item = self._songs.setdefault(key, _Item(key, found[0], found[1]))
                    _add(item, track_id, row)
        return self._songs

    def artists(self) -> dict[str, _Item]:
        if self._artists is None:
            self._artists = {}
            if self.reading is not None:
                # credited like artist statistics: a nightcore edit counts for its original performers
                names = self.artist_names_of(self.reading.credits)
                credits: dict[uuid.UUID, list[str]] = defaultdict(list)
                for track_id, artist_id in self.reading.credits:
                    if artist_id in names:
                        credits[track_id].append(names[artist_id])
                for track_id, row in self._monthly():
                    for key, name in {
                        fold(n): n for n in sorted(credits.get(track_id, []), reverse=True)
                    }.items():
                        if key:
                            _add(self._artists.setdefault(key, _Item(key, name, key)), track_id, row)
        return self._artists


def _add(item: _Item, track_id: uuid.UUID, row: reader.MonthRow) -> None:
    item.tracks.add(track_id)
    item.plays += row.plays
    item.listening_ms += row.listened_ms
    if row.plays:
        item.days.update(reader.days_in([{row.month: row.days}]))
        month = row.month.strftime("%Y-%m")
        item.months[month] = item.months.get(month, 0) + row.plays


def _song_key(track: Track) -> str:
    return fold(core_title(track.title) or track.title)


def _month_name(key: str) -> str:
    year, month = key.split("-")
    return f"{_MONTHS[int(month) - 1]} {year}"


def _choices(
    rng: random.Random, answer: dict[str, Any], others: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    choices = [answer, *others[:3]]
    rng.shuffle(choices)
    return choices, choices.index(answer)


def _clip(track: Track, difficulty: str, rng: random.Random) -> dict[str, Any] | None:
    """Where the clip starts in the track (kept on the server: clients only get a URL and the clip's length)."""
    duration = (track.duration_ms or 0) / 1000
    clip = CLIP_S[difficulty]
    if duration < clip + 5:
        return None
    start = rng.uniform(duration * 0.2, max(duration * 0.2, min(duration * 0.6, duration - clip)))
    return {"track_id": str(track.id), "start_s": round(start, 1), "duration_s": clip}


def _difficulty_slice(pool: _Pool, items: list[_Item]) -> list[_Item]:
    """Items to ask about, by difficulty: the most played on easy, the less played on hard and expert."""
    ranked = sorted(items, key=lambda i: (-i.plays, i.key))
    n = len(ranked)
    if pool.difficulty == "easy":
        return ranked[: max(4, math.ceil(n / 4))]
    if pool.difficulty in ("hard", "expert"):
        return ranked[n // 2 :] or ranked
    return ranked


# --- question types -----------------------------------------------------------------------------------------------


def q_guess_song(pool: _Pool) -> dict[str, Any] | None:
    if not pool.clips:
        return None  # clips are cut with FFmpeg; without it there is nothing to play
    for target_id in pool.rng.sample(pool.targets, min(len(pool.targets), 12)):
        target = pool.track(target_id)
        if (
            target is None
            or not target.available
            or (clip := _clip(target, pool.difficulty, pool.rng)) is None
        ):
            continue
        seen, labels, others = {_song_key(target)}, {fold(pool.label(target))}, []
        for other_id in pool.distractor_ids({target_id}, target=target_id):
            other = pool.track(other_id)
            if other is None or _song_key(other) in seen or fold(pool.label(other)) in labels:
                continue
            seen.add(_song_key(other))
            labels.add(fold(pool.label(other)))
            others.append({"label": pool.label(other)})
            if len(others) == 3:
                break
        if len(others) < 3:
            return None
        choices, answer = _choices(pool.rng, {"label": pool.label(target)}, others)
        return {"type": "guess_song", "prompt": "Which song is this?", "media": {"clip": clip}, "choices": choices,
                "answer": answer, "explanation": f"It was {pool.label(target)}."}  # fmt: skip
    return None


def q_guess_artist(pool: _Pool) -> dict[str, Any] | None:
    for target_id in pool.rng.sample(pool.targets, min(len(pool.targets), 12)):
        target = pool.track(target_id)
        if target is None or not (names := pool.artist_names(target)):
            continue
        answer_name = ", ".join(names)
        mine = set(role_ids(target, "primary"))
        # Artists who also have a song with this title would make a second right answer.
        same_title = set(pool.db.scalars(
            select(TrackArtist.artist_id).join(Track, Track.id == TrackArtist.track_id)
            .where(Track.title_normalized == target.title_normalized, TrackArtist.role == "primary")
        ))  # fmt: skip
        seen, others = {fold(answer_name)}, []
        # On expert the closest tracks come first, so their artists are the most similar ones.
        for other_id in pool.distractor_ids({target_id}, target=target_id):
            other = pool.track(other_id)
            if other is None:
                continue
            ids = set(role_ids(other, "primary"))
            label = ", ".join(pool.artist_names(other))
            if not label or fold(label) in seen or ids & same_title or ids & mine:
                continue
            seen.add(fold(label))
            others.append({"label": label})
            if len(others) == 3:
                break
        if len(others) < 3:
            return None
        clip = _clip(target, pool.difficulty, pool.rng) if target.available and pool.clips else None
        choices, answer = _choices(pool.rng, {"label": answer_name}, others)
        return {"type": "guess_artist", "prompt": f"Who performs “{target.title}”?",
                "media": {"clip": clip} if clip else {}, "choices": choices, "answer": answer,
                "explanation": f"“{target.title}” is by {answer_name}."}  # fmt: skip
    return None


def q_album_cover(pool: _Pool) -> dict[str, Any] | None:
    by_album: dict[uuid.UUID, uuid.UUID] = {}  # album -> a track of it the quiz may ask about
    for track_id in pool.targets[:200]:
        track = pool.track(track_id)
        if track is not None and track.album_id:
            by_album.setdefault(track.album_id, track_id)
    albums = list(
        pool.db.scalars(select(Album).where(Album.id.in_(set(by_album)), Album.artwork_id.is_not(None)))
    )
    if not albums:
        return None
    target = pool.rng.choice(albums)

    def key(album: Album) -> str:
        return fold(core_title(album.title) or album.title)

    # On hard and expert the albums of the closest tracks come first; otherwise (and to fill up) random ones.
    candidates: list[Album] = []
    if pool.difficulty in ("hard", "expert"):
        similar_albums: list[uuid.UUID] = []
        for track_id in pool.distractor_ids({by_album[target.id]}, target=by_album[target.id])[:300]:
            near = pool.track(track_id)
            if near is not None and near.album_id and near.album_id not in similar_albums:
                similar_albums.append(near.album_id)
        found = {a.id: a for a in pool.db.scalars(select(Album).where(Album.id.in_(similar_albums)))}
        candidates = [found[i] for i in similar_albums if i in found]
    candidates += list(
        pool.db.scalars(select(Album).where(Album.id != target.id).order_by(func.random()).limit(30))
    )
    seen, others = {key(target)}, []
    for other in candidates:
        # Artwork is content-addressed: an album with the same artwork id has the very same cover.
        if other.id == target.id or (other.artwork_id is not None and other.artwork_id == target.artwork_id):
            continue
        if key(other) in seen:
            continue
        seen.add(key(other))
        others.append({"label": other.title})
        if len(others) == 3:
            break
    if len(others) < 3:
        return None
    choices, answer = _choices(pool.rng, {"label": target.title}, others)
    return {"type": "album_cover", "prompt": "Which album has this cover?", "media": {"artwork_id": str(target.artwork_id)},
            "choices": choices, "answer": answer, "explanation": f"That's the cover of “{target.title}”."}  # fmt: skip


def q_most_played(pool: _Pool) -> dict[str, Any] | None:
    by_count: dict[int, _Item] = {}
    cores: set[str] = set()
    for item in sorted(pool.songs().values(), key=lambda i: (-i.plays, i.key)):
        # One song per distinct count (no ties) and no two versions of the same song.
        if item.plays > 0 and item.plays not in by_count and item.core not in cores:
            by_count[item.plays] = item
            cores.add(item.core)
    counts = sorted(by_count, reverse=True)
    if len(counts) < 4:
        return None
    if pool.difficulty == "easy":
        picked = counts[:1] + counts[-3:]  # the top song against rarely played ones
    elif pool.difficulty == "normal":
        picked = [counts[0], *pool.rng.sample(counts[1:], 3)]
    else:  # closer counts: four neighbours, from the lower half on expert
        low = len(counts) // 2 if pool.difficulty == "expert" and len(counts) >= 8 else 0
        start = pool.rng.randrange(low, len(counts) - 3)
        picked = counts[start : start + 4]
    items = [by_count[c] for c in picked]
    answer_item = {"label": items[0].label}
    choices, answer = _choices(pool.rng, answer_item, [{"label": i.label} for i in items[1:]])
    return {"type": "most_played", "prompt": "Which of these did you play most?", "media": {}, "choices": choices,
            "answer": answer, "explanation": f"You played {items[0].label} {picked[0]} times; "
                                            f"the most among the others was {max(picked[1:])}."}  # fmt: skip


def listening_ranges(rounded: int, difficulty: str, rng: random.Random) -> tuple[list[tuple[int, int]], int]:
    """Four adjacent, non-overlapping ranges of whole hours (no shared boundaries), one holding ``rounded``."""
    width = max(1, round(rounded * {"easy": 0.4, "normal": 0.3, "hard": 0.2, "expert": 0.12}[difficulty]))
    slot = min(rng.randrange(4), (rounded - 1) // width)  # no range below one hour
    offset = rng.randint(0, min(width - 1, rounded - 1 - slot * width))
    low = rounded - slot * width - offset
    return [(low + i * width, low + (i + 1) * width - 1) for i in range(4)], slot


def _hours_label(a: int, b: int) -> str:
    if a == b:
        return f"About {a} hour{'s' if a != 1 else ''}"
    return f"{a} to {b} hours"


def q_listening_time(pool: _Pool) -> dict[str, Any] | None:
    if pool.reading is None:
        return None
    hours = pool.reading.counts.listened_ms / 3_600_000
    if hours < 1:
        return None
    rounded = max(1, round(hours))
    ranges, answer = listening_ranges(rounded, pool.difficulty, pool.rng)
    choices = [{"label": _hours_label(a, b)} for a, b in ranges]
    return {"type": "listening_time", "prompt": "About how many hours did you listen in this period (to the nearest hour)?",
            "media": {}, "choices": choices, "answer": answer,
            "explanation": f"You listened for {hours:.1f} hours: about {rounded}."}  # fmt: skip


def _first_plays(pool: _Pool, variant: str) -> dict[str, tuple[str, date, str]]:
    """key -> (label, day of the first play ever, core) of the songs or artists played in the period."""
    assert pool.p is not None
    played = pool.songs() if variant == "song" else pool.artists()
    out: dict[str, tuple[str, date, str]] = {}
    track_ids = list({t for item in played.values() for t in item.tracks})
    if not track_ids:
        return out
    r = pool.reading
    assert r is not None
    if variant == "song":
        firsts = reader.first_days(
            pool.db, r.sc, [keys.recording_key(t, None, None, None) for t in track_ids]
        )
        for key, item in played.items():
            days = [
                firsts[k] for t in item.tracks if (k := keys.recording_key(t, None, None, None)) in firsts
            ]
            if days:
                out[key] = (item.label, min(days), item.core)
        return out
    # an artist's other recordings count too, those not played in the period included
    names = {a: fold(name) for a, name in pool.artist_names_of(r.credits).items()}
    credited = stats.tracks_of_artists(pool.db, [a for a, key in names.items() if key in played])
    shown = reader.visible_tracks(pool.db, r.sc, list({t for t, _ in credited}))
    firsts = reader.first_days(pool.db, r.sc, [keys.recording_key(t, None, None, None) for t in shown])
    for track_id, artist_id in credited:
        first = firsts.get(keys.recording_key(track_id, None, None, None))
        key = names[artist_id]
        if first is not None and (key not in out or first < out[key][1]):
            out[key] = (played[key].label, first, key)
    return out


def q_timeline(pool: _Pool) -> dict[str, Any] | None:
    """Which song or artist (of those played in the period) did you discover first, ever? The four are first
    played on different days, so exactly one is the earliest."""
    if pool.p is None:
        return None
    variants = ["artist", "song"]
    pool.rng.shuffle(variants)
    for variant in variants:
        firsts = _first_plays(pool, variant)
        by_day: dict[date, str] = {}
        cores: set[str] = set()
        for _, (label, day, core) in sorted(firsts.items(), key=lambda kv: (kv[1][1], kv[0])):
            if day in by_day or core in cores:
                continue  # one per day: no ties; one version of a song
            by_day[day] = label
            cores.add(core)
        days = sorted(by_day)
        if len(days) < 4:
            continue
        if pool.difficulty in ("hard", "expert"):  # discovered close together
            start = pool.rng.randrange(len(days) - 3)
            picked = days[start : start + 4]
        elif pool.difficulty == "easy":  # far apart
            step = (len(days) - 1) / 3
            picked = sorted({days[round(i * step)] for i in range(4)})
            if len(picked) < 4:
                continue
        else:
            picked = sorted(pool.rng.sample(days, 4))
        earliest = by_day[picked[0]]
        answer_item = {"label": earliest}
        others = [{"label": by_day[d]} for d in picked[1:]]
        choices, answer = _choices(pool.rng, answer_item, others)
        noun = "artists" if variant == "artist" else "songs"
        return {"type": "timeline", "prompt": f"Which of these {noun} did you discover first?", "media": {},
                "choices": choices, "answer": answer,
                "explanation": f"You first played {earliest} on {picked[0].isoformat()}; "
                               f"the next of them on {picked[1].isoformat()}."}  # fmt: skip
    return None


def q_release_year(pool: _Pool) -> dict[str, Any] | None:
    for target_id in pool.rng.sample(pool.targets, min(len(pool.targets), 20)):
        target = pool.track(target_id)
        if target is None or not target.release_year:
            continue
        artists = role_ids(target, "primary")
        if artists:
            # The same song released again (a remaster, a compilation) under another year: two right answers.
            years = set(pool.db.scalars(
                select(Track.release_year).join(TrackArtist, TrackArtist.track_id == Track.id)
                .where(Track.title_normalized == target.title_normalized, TrackArtist.artist_id.in_(artists),
                       TrackArtist.role == "primary", Track.release_year.is_not(None))
            ))  # fmt: skip
            if len(years) > 1:
                continue
        year = target.release_year
        spread = {"easy": 8, "normal": 5, "hard": 3, "expert": 1}[pool.difficulty]
        current = utcnow().year
        options = [
            y for y in range(year - spread * 4, min(current, year + spread * 4) + 1, spread) if y != year
        ]
        if len(options) < 3:
            continue
        others = [{"label": str(y)} for y in pool.rng.sample(options, 3)]
        choices, answer = _choices(pool.rng, {"label": str(year)}, others)
        return {"type": "release_year", "prompt": f"When was “{pool.label(target)}” released?", "media": {},
                "choices": choices, "answer": answer, "explanation": f"It came out in {year}."}  # fmt: skip
    return None


def q_genre_challenge(pool: _Pool) -> dict[str, Any] | None:
    if not pool.clips:
        return None
    genres = list(pool.db.scalars(select(Genre).where(Genre.parent_id.is_(None))))
    if len(genres) < 4:
        return None
    top_level = {g.id: g for g in genres}
    for target_id in pool.rng.sample(pool.targets, min(len(pool.targets), 20)):
        target = pool.track(target_id)
        if target is None or not target.available:
            continue
        mine = list(
            pool.db.scalars(select(TrackGenre.genre_id).where(TrackGenre.track_id == target.id).distinct())
        )
        roots = {_root(pool.db, g, top_level) for g in mine} - {None}
        if len(roots) != 1:
            continue  # only tracks that clearly belong to one family
        answer_genre = top_level[roots.pop()]  # type: ignore[index]
        others_pool = [
            g for g in genres if g.id != answer_genre.id and fold(g.name) != fold(answer_genre.name)
        ]
        if len(others_pool) < 3:
            return None
        others = [{"label": g.name} for g in pool.rng.sample(others_pool, 3)]
        clip = _clip(target, pool.difficulty, pool.rng)
        if clip is None:
            continue
        choices, answer = _choices(pool.rng, {"label": answer_genre.name}, others)
        return {"type": "genre_challenge", "prompt": "Which genre is this?", "media": {"clip": clip}, "choices": choices,
                "answer": answer, "explanation": f"{pool.label(target)} is {answer_genre.name}."}  # fmt: skip
    return None


def _root(db: Session, genre_id: uuid.UUID, top_level: dict[uuid.UUID, Genre]) -> uuid.UUID | None:
    current: uuid.UUID | None = genre_id
    for _ in range(10):
        if current is None or current in top_level:
            return current
        current = db.scalar(select(Genre.parent_id).where(Genre.id == current))
    return None


def _stat_text(stat: str, value: Any, noun: str) -> str:
    if stat == "plays":
        return f"You played this {noun} {value} times."
    if stat == "minutes":
        return f"You listened to this {noun} for {value} minutes."
    if stat == "days":
        return f"You played this {noun} on {value} different days."
    return f"Your peak month for this {noun} was {_month_name(value)}: you played it more then than in any other month."


def q_reverse_rewind(pool: _Pool) -> dict[str, Any] | None:
    """A real statistic of the period (plays, minutes, days listened or peak month) → which song or artist?
    No other choice shares the statistic's value, so exactly one choice fits."""
    p = pool.p
    if p is None:
        return None
    variants = [("song", s) for s in ("plays", "minutes", "days", "peak_month")]
    variants += [("artist", s) for s in ("plays", "minutes", "days", "peak_month")]
    pool.rng.shuffle(variants)
    months_in_period = (p.last_day.year, p.last_day.month) != (p.first_day.year, p.first_day.month)
    for variant, stat in variants:
        if stat == "peak_month" and not months_in_period:
            continue
        items = list((pool.songs() if variant == "song" else pool.artists()).values())
        if len(items) < 4:
            continue

        def value(item: _Item, stat: str = stat) -> Any:
            if stat == "plays":
                return item.plays
            if stat == "minutes":
                return item.minutes
            if stat == "days":
                return len(item.days)
            peaks = item.peak_months()
            return next(iter(peaks)) if len(peaks) == 1 else None

        def notable(item: _Item, stat: str = stat) -> bool:
            v = value(item)
            if stat == "peak_month":
                return v is not None and item.months.get(v, 0) >= 2
            return v is not None and v >= (1 if stat == "minutes" else 2)

        targets = [i for i in _difficulty_slice(pool, items) if notable(i)]
        pool.rng.shuffle(targets)
        for target in targets[:10]:
            v = value(target)

            def differs(item: _Item, v: Any = v, stat: str = stat) -> bool:
                if stat == "peak_month":
                    return v not in item.peak_months()  # a tie in that month would also be "most played then"
                return bool(value(item) != v)

            pool_items = [i for i in items if i.key != target.key and i.core != target.core and differs(i)]
            if pool.difficulty in ("hard", "expert") and stat != "peak_month":
                pool_items.sort(key=lambda i: (abs(value(i) - v), i.key))  # closer values
            else:
                pool.rng.shuffle(pool_items)
            others, cores = [], {target.core}
            for item in pool_items:
                if item.core in cores:
                    continue
                cores.add(item.core)
                others.append({"label": item.label})
                if len(others) == 3:
                    break
            if len(others) < 3:
                continue
            noun = "song" if variant == "song" else "artist"
            choices, answer = _choices(pool.rng, {"label": target.label}, others)
            facts = f"{target.plays} plays, {target.minutes} minutes, on {len(target.days)} days"
            return {"type": "reverse_rewind", "prompt": f"{_stat_text(stat, v, noun)} Which {noun} is it?",
                    "media": {}, "choices": choices, "answer": answer,
                    "explanation": f"{target.label}: {facts}."}  # fmt: skip
    return None


GENERATORS = {
    "guess_song": q_guess_song, "guess_artist": q_guess_artist, "album_cover": q_album_cover,
    "most_played": q_most_played, "listening_time": q_listening_time, "timeline": q_timeline,
    "release_year": q_release_year, "genre_challenge": q_genre_challenge, "reverse_rewind": q_reverse_rewind,
}  # fmt: skip


def clips_available() -> bool:
    from sonara.services.library import transcode

    return transcode.ffmpeg_binary() is not None


@imported_history.serving("rewind")
def generate(db: Session, user: User, p: stats.Period | None, difficulty: str, count: int,
             types: tuple[str, ...], *, seed: int | None = None, clips: bool | None = None) -> list[dict[str, Any]]:  # fmt: skip
    rng = random.Random(seed if seed is not None else secrets.randbits(64))  # noqa: S311 - quiz shuffling, not security
    pool = _Pool(db, user, p, difficulty, rng, clips=clips_available() if clips is None else clips)
    questions: list[dict[str, Any]] = []
    fingerprints: set[str] = set()
    attempts = 0
    order = list(types)
    while len(questions) < count and attempts < count * 6:
        kind = order[attempts % len(order)]
        attempts += 1
        if attempts % len(order) == 0:
            rng.shuffle(order)
        question = GENERATORS[kind](pool)
        if question is None:
            continue
        key = f"{kind}:{question['choices'][question['answer']]['label']}"
        if key in fingerprints:
            continue
        fingerprints.add(key)
        questions.append(question)
    return questions


# --- playing --------------------------------------------------------------------------------------------------------


def public(question: dict[str, Any], quiz_id: uuid.UUID, index: int) -> dict[str, Any]:
    """What a client sees of a question: built from known-safe fields only, so no track, album, artist or
    artwork id (nor the answer or explanation) ever leaves the server."""
    media = question.get("media") or {}
    out: dict[str, Any] = {}
    base = f"/api/v1/rewind/quizzes/{quiz_id}/questions/{index}"
    clip = media.get("clip")
    if isinstance(clip, dict):
        out["clip"] = {"url": f"{base}/clip", "duration_s": int(clip.get("duration_s") or 0)}
    if media.get("artwork_id"):
        out["cover"] = {"url": f"{base}/cover"}
    return {"index": index, "type": str(question["type"]), "prompt": str(question["prompt"]), "media": out,
            "choices": [{"label": str(c["label"])} for c in question["choices"]]}  # fmt: skip


def next_index(quiz: RewindQuiz) -> int:
    """The first question not answered yet (len(questions) when every one is)."""
    answered = {a["question"] for a in quiz.answers}
    return next((i for i in range(len(quiz.questions)) if i not in answered), len(quiz.questions))


GONE = "This question was about listening that was deleted."


def history_deleted(db: Session, user_id: uuid.UUID, *, since: datetime | None = None, before: datetime | None = None,
                    dry_run: bool = False) -> int:  # fmt: skip
    """The person deleted listening history (``since``: from then on). Questions of their own quizzes are made of it
    ("which of these did you play most?"): a quiz that isn't finished goes, a finished one keeps its result without what
    was asked. Challenges ask about the library, not about somebody's listening. ``before``: only quizzes made by then
    (an old deletion applied again). Returns how many quizzes there are (``dry_run``: would be)."""
    mine = [RewindQuiz.user_id == user_id, RewindQuiz.challenge_id.is_(None)]
    if since is not None:
        mine.append(RewindQuiz.created_at >= since)
    if before is not None:
        mine.append(RewindQuiz.created_at <= before)
    touched = 0
    for quiz in db.scalars(select(RewindQuiz).where(*mine).with_for_update()).all():
        if quiz.questions and all(q.get("gone") for q in quiz.questions):
            continue
        touched += 1
        if dry_run:
            continue
        if quiz.finished_at is None:
            db.delete(quiz)
        else:
            quiz.questions = [{"gone": True} for _ in quiz.questions]
    db.flush()
    return touched


def serve(db: Session, quiz: RewindQuiz, index: int) -> dict[str, Any]:
    """Question ``index``: answered ones any time, the next one (whose clock starts the first time it is served),
    never one further ahead."""
    if not 0 <= index < len(quiz.questions):
        raise NotFound("No such question.")
    upcoming = next_index(quiz)
    if index > upcoming:
        raise Conflict("Answer the questions before this one first.")
    if index == upcoming and quiz.finished_at is None and str(index) not in quiz.served_at:
        quiz.served_at = {**quiz.served_at, str(index): utcnow().isoformat()}
        db.flush()
    if quiz.questions[index].get("gone"):
        raise NotFound(GONE)
    return public(quiz.questions[index], quiz.id, index)


def media_question(quiz: RewindQuiz, index: int) -> dict[str, Any]:
    """A question whose clip or cover may be sent: one that was served or answered (not one further ahead)."""
    if not 0 <= index < len(quiz.questions):
        raise NotFound("No such question.")
    answered = {a["question"] for a in quiz.answers}
    if str(index) not in quiz.served_at and index not in answered:
        raise NotFound("No such question.")
    if quiz.questions[index].get("gone"):
        raise NotFound(GONE)
    return quiz.questions[index]


def start(db: Session, user: User, *, p: stats.Period | None, period_key: str | None, difficulty: str, count: int,
          time_bonus: bool, challenge: RewindChallenge | None = None, practice: bool = False) -> RewindQuiz:  # fmt: skip
    if challenge is not None:
        questions = challenge.questions
        difficulty = challenge.difficulty
    else:
        questions = generate(db, user, p, difficulty, count, PERSONAL_TYPES)
    if len(questions) < 3:
        raise ValidationFailed({"period": ["not enough listening or music for a quiz yet"]})
    quiz = RewindQuiz(user_id=user.id, period_key=period_key, difficulty=difficulty, questions=questions,
                      time_bonus=time_bonus, challenge_id=challenge.id if challenge else None, practice=practice,
                      served_at={})  # fmt: skip
    db.add(quiz)
    db.flush()
    return quiz


def get_quiz(db: Session, user: User, quiz_id: uuid.UUID) -> RewindQuiz:
    quiz = db.get(RewindQuiz, quiz_id)
    if quiz is None or quiz.user_id != user.id:
        raise NotFound("Quiz not found.")
    return quiz


def _elapsed_ms(quiz: RewindQuiz, index: int, now: datetime) -> int | None:
    served = quiz.served_at.get(str(index))
    if not served:
        return None
    try:
        at = datetime.fromisoformat(served)
    except ValueError:
        return None
    return max(0, int((now - at).total_seconds() * 1000))


def time_bonus(elapsed_ms: int, clip_s: int = 0) -> float:
    """Up to +0.5 for answering at once, shrinking to nothing over ten seconds; a clip's own length is free."""
    counted = max(0, elapsed_ms - clip_s * 1000)
    return max(0.0, 0.5 * (1 - counted / TIME_WINDOW_MS))


def answer(db: Session, quiz: RewindQuiz, index: int, choice: int) -> dict[str, Any]:
    if quiz.finished_at is not None:
        raise Conflict("This quiz is finished.")
    if not 0 <= index < len(quiz.questions):
        raise ValidationFailed({"question": ["no such question"]})
    if any(a["question"] == index for a in quiz.answers):
        raise Conflict("That question was already answered.")
    if index != next_index(quiz):
        raise Conflict("Answer the questions in order.")
    question = quiz.questions[index]
    if not 0 <= choice < len(question["choices"]):
        raise ValidationFailed({"choice": ["no such choice"]})
    elapsed_ms = _elapsed_ms(quiz, index, utcnow())  # measured here: the client's clock is never trusted
    correct = choice == question["answer"]
    points = 0
    if correct:
        quiz.streak += 1
        quiz.best_streak = max(quiz.best_streak, quiz.streak)
        quiz.correct += 1
        bonus = 1.0 + min(0.5, 0.1 * (quiz.streak - 1))
        if quiz.time_bonus and elapsed_ms is not None:
            clip = (question.get("media") or {}).get("clip")
            bonus += time_bonus(elapsed_ms, int(clip.get("duration_s") or 0) if isinstance(clip, dict) else 0)
        points = round(100 * MULTIPLIER[quiz.difficulty] * bonus)
        quiz.score += points
    else:
        quiz.streak = 0
    quiz.answers = [*quiz.answers, {"question": index, "choice": choice, "correct": correct, "points": points,
                                    "elapsed_ms": elapsed_ms}]  # fmt: skip
    db.flush()
    return {"correct": correct, "correct_choice": question["answer"], "explanation": question.get("explanation"),
            "points": points, "score": quiz.score, "streak": quiz.streak, "elapsed_ms": elapsed_ms}  # fmt: skip


def finish(db: Session, user: User, quiz: RewindQuiz, *, leaderboard: bool) -> dict[str, Any]:
    if quiz.finished_at is not None:
        raise Conflict("This quiz is already finished.")
    quiz.finished_at = utcnow()
    quiz.on_leaderboard = leaderboard and quiz.challenge_id is not None and not quiz.practice
    db.flush()
    total = len(quiz.questions)
    accuracy = round(quiz.correct / total, 4) if total else 0.0
    ranked = (
        RewindQuiz.user_id == user.id,
        RewindQuiz.finished_at.is_not(None),
        RewindQuiz.practice.is_(False),
    )
    best = db.scalar(select(func.max(RewindQuiz.score)).where(*ranked, RewindQuiz.difficulty == quiz.difficulty,
                     RewindQuiz.id != quiz.id)) or 0  # fmt: skip
    earned = []
    if not quiz.practice:  # a retake after seeing the answers earns nothing and sets no high score
        finished_count = db.scalar(select(func.count()).select_from(RewindQuiz).where(*ranked)) or 0
        checks = {
            "first_quiz": finished_count >= 1,
            "perfect_round": total >= 5 and quiz.correct == total,
            "streak_5": quiz.best_streak >= 5,
            "expert_clear": quiz.difficulty == "expert" and accuracy >= 0.8 and total >= 5,
            "regular": finished_count >= 10,
            "challenger": quiz.challenge_id is not None,
        }
        for code, ok in checks.items():
            if ok and db.get(RewindAchievement, (user.id, code)) is None:
                db.add(
                    RewindAchievement(
                        user_id=user.id, code=code, earned_at=utcnow(), details={"quiz_id": str(quiz.id)}
                    )
                )
                earned.append({"code": code, "name": ACHIEVEMENTS[code]})
        db.flush()
    new_high = not quiz.practice and quiz.score > best
    return {"score": quiz.score, "correct": quiz.correct, "questions": total, "accuracy": accuracy,
            "best_streak": quiz.best_streak, "high_score": max(best, quiz.score) if not quiz.practice else best,
            "new_high_score": new_high, "achievements": earned, "practice": quiz.practice,
            "on_leaderboard": quiz.on_leaderboard}  # fmt: skip


def achievements(db: Session, user: User) -> list[dict[str, Any]]:
    earned = {
        a.code: a for a in db.scalars(select(RewindAchievement).where(RewindAchievement.user_id == user.id))
    }
    return [{"code": code, "name": name, "earned_at": earned[code].earned_at if code in earned else None}
            for code, name in ACHIEVEMENTS.items()]  # fmt: skip


def high_scores(db: Session, user: User) -> dict[str, int]:
    rows = db.execute(select(RewindQuiz.difficulty, func.max(RewindQuiz.score))
                      .where(RewindQuiz.user_id == user.id, RewindQuiz.finished_at.is_not(None),
                             RewindQuiz.practice.is_(False))
                      .group_by(RewindQuiz.difficulty)).all()  # fmt: skip
    return {d: int(s or 0) for d, s in rows}


# --- challenges -----------------------------------------------------------------------------------------------------


def create_challenge(
    db: Session, user: User, *, name: str, difficulty: str, count: int, days: int
) -> RewindChallenge:
    questions = generate(db, user, None, difficulty, count, LIBRARY_TYPES)
    if len(questions) < 3:
        raise ValidationFailed({"difficulty": ["the library is too small for a challenge yet"]})
    challenge = RewindChallenge(code=secrets.token_urlsafe(6)[:8], name=name.strip()[:100] or "Music challenge",
                                difficulty=difficulty, questions=questions, created_by_id=user.id,
                                expires_at=utcnow() + timedelta(days=days))  # fmt: skip
    db.add(challenge)
    db.flush()
    return challenge


def get_challenge(db: Session, code: str) -> RewindChallenge:
    challenge = db.scalar(select(RewindChallenge).where(RewindChallenge.code == code))
    if challenge is None:
        raise NotFound("Challenge not found.")
    return challenge


def _attempts(db: Session, user: User, challenge: RewindChallenge) -> list[RewindQuiz]:
    return list(db.scalars(select(RewindQuiz).where(RewindQuiz.challenge_id == challenge.id,
                RewindQuiz.user_id == user.id).order_by(RewindQuiz.created_at, RewindQuiz.id)))  # fmt: skip


def take_challenge(db: Session, user: User, challenge: RewindChallenge) -> RewindQuiz:
    """Your attempt: an unfinished one is resumed (its clock keeps running); the first attempt is the one that can
    go on the leaderboard, and every later one is practice."""
    if challenge.expires_at is not None and challenge.expires_at < utcnow():
        raise Conflict("This challenge has ended.")
    attempts = _attempts(db, user, challenge)
    unfinished = next((q for q in attempts if q.finished_at is None), None)
    if unfinished is not None:
        return unfinished
    return start(db, user, p=None, period_key=None, difficulty=challenge.difficulty, count=len(challenge.questions),
                 time_bonus=True, challenge=challenge, practice=bool(attempts))  # fmt: skip


def my_attempt(db: Session, user: User, challenge: RewindChallenge) -> dict[str, Any] | None:
    """Your ranked (first) attempt at a challenge, and how many practice attempts followed."""
    attempts = _attempts(db, user, challenge)
    if not attempts:
        return None
    first = attempts[0]
    return {"quiz_id": first.id, "finished": first.finished_at is not None, "score": first.score,
            "correct": first.correct, "on_leaderboard": first.on_leaderboard,
            "practice_attempts": len(attempts) - 1}  # fmt: skip


def leaderboard(db: Session, user: User, challenge: RewindChallenge) -> list[dict[str, Any]]:
    """Participants who chose to be listed, each with their first (ranked) attempt: score and right answers come
    from that one attempt. Only people who took the challenge (and its creator) can see it."""
    took = db.scalar(select(RewindQuiz.id).where(RewindQuiz.challenge_id == challenge.id, RewindQuiz.user_id == user.id,
                                                 RewindQuiz.finished_at.is_not(None)).limit(1))  # fmt: skip
    if took is None and challenge.created_by_id != user.id:
        raise NotFound("Take the challenge to see its leaderboard.")
    numbered = (
        select(RewindQuiz.id, func.row_number().over(partition_by=RewindQuiz.user_id,
               order_by=(RewindQuiz.created_at, RewindQuiz.id)).label("n"))
        .where(RewindQuiz.challenge_id == challenge.id, RewindQuiz.practice.is_(False))
        .subquery()
    )  # fmt: skip
    first_attempts = select(numbered.c.id).where(numbered.c.n == 1)
    rows = db.execute(
        select(User.display_name, RewindQuiz.score, RewindQuiz.correct)
        .join(User, User.id == RewindQuiz.user_id)
        .where(RewindQuiz.id.in_(first_attempts), RewindQuiz.on_leaderboard.is_(True),
               RewindQuiz.finished_at.is_not(None))
        .order_by(RewindQuiz.score.desc(), RewindQuiz.correct.desc(), RewindQuiz.finished_at)
    ).all()  # fmt: skip
    total = len(challenge.questions)
    return [{"rank": i + 1, "name": display or "Listener", "score": int(score), "correct": int(correct),
             "questions": total} for i, (display, score, correct) in enumerate(rows)]  # fmt: skip
