"""The questions of Blend challenges (§57.19; builder BX): making them, and writing them for one person.

A stored question holds ids and what was true, never names or titles::

    {"kind": "who_added", "members": ["<member id>", …], "answer": 2, "track": "<track id>",
     "choices": [{"member": "<member id>"}, …]}

``members``: everyone it says something about or offers as a choice. They must allow ``attribution``, ``statistics`` and
what the kind rests on (:data:`ABOUT`), and not be anonymous, both when it's made and whenever it's asked. :func:`write`
turns questions into Rewind's shape (``rewind.quiz``) for one viewer; a question is **gone** when somebody in it has
withdrawn or it isn't true anymore, and is **skipped** for a viewer who may not see its music or who is the answer.

Music in questions is only what every participant may see in the library, so a choice never gives away something that is
hidden from the person playing (audit BP20).

Questions of the kind ``module`` were written by a module (:func:`from_modules`): their words are the module's, plain text,
and their choices are texts, people or tracks. ``members`` are the people among the choices, or everyone the module was told
about when there are none, since the question may rest on any of them; ``about`` is what it was told about them (``told``)::

    {"kind": "module", "module": "<module id>", "extension": "<key>", "prompt": "…", "explanation": None,
     "members": ["<member id>", …], "about": {"<member id>": {…}}, "answer": 0,
     "choices": [{"member": "<member id>"}, {"track": "<track id>"}, {"text": "…"}]}
"""

from __future__ import annotations

import random
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.text import plain_text
from sonara.models import (
    Artist,
    Blend,
    BlendCurated,
    BlendFeedback,
    BlendMember,
    Composition,
    Module,
    RecordingRelationship,
    Track,
    TrackArtist,
    User,
)
from sonara.services import restrictions
from sonara.services.blend import access, feedback, naming, numbers, taste, told
from sonara.services.blend.appearances import shown
from sonara.services.blend.extensions import Answer, Candidate
from sonara.services.blend.naming import People, join_names
from sonara.services.library.text import fold
from sonara.services.matching import core_title
from sonara.services.rewind import quiz
from sonara.services.timemachine import keys

__all__ = ["ABOUT", "Asked", "candidates", "from_modules", "make", "mentioned", "write"]

# What the people in a question must allow besides ``attribution`` and ``statistics``
ABOUT: dict[str, tuple[str, ...]] = {
    "who_added": (),
    "who_plays_most": ("history", "artists"),
    "shared_favorite": ("tracks",),
    "original_recording": (),
    "guess_song": (),
    "predict_like": (),
    "explore_genre": ("genres",),
    "module": ("modules",),
}
CHOICES = 4
CLEAR_LEAD = 1.25  # "plays it most" needs this much more than the next one
LEAST_PLAYS = 10
LIKED = 0.5  # an affinity from here on counts as liking a track
LOOKED_AT = 400  # recordings and songs looked at when a quiz is made


@dataclass(frozen=True)
class Asked:
    """A stored question for one viewer. ``question``: in Rewind's shape (None: not for them). ``gone``: for nobody
    anymore."""

    question: dict[str, Any] | None
    gone: bool


@dataclass(frozen=True)
class Song:
    """A library track as a label."""

    title: str
    artists: str

    @property
    def label(self) -> str:
        return f"{self.title} — {self.artists}" if self.artists else self.title

    @property
    def quoted(self) -> str:
        return f"“{self.title}” by {self.artists}" if self.artists else f"“{self.title}”"

    @property
    def song(self) -> str:
        """The same for every version of a song by the same artists."""
        return f"{core_title(self.title) or fold(self.title)}|{fold(self.artists)}"


def mentioned(people: People, kind: str) -> set[uuid.UUID]:
    """Who may be in a question (or goal) of this kind now."""
    needs = {"attribution", "statistics", *ABOUT.get(kind, ())}
    return {
        i
        for i, p in people.present.items()
        if p.role != "viewer" and p.listed is not None and p.sharing.issuperset(needs)
    }


# --- music everyone may see --------------------------------------------------------------------------------------------


def _songs(db: Session, viewer: User, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, Song]:
    """The tracks ``viewer`` may see, as labels."""
    if not ids:
        return {}
    with restrictions.scoped(db, viewer):
        titles = {
            row[0]: row[1]
            for row in db.execute(select(Track.id, Track.title).where(in_values(Track.id, list(ids))))
        }
    names: dict[uuid.UUID, list[str]] = defaultdict(list)
    for track_id, name in db.execute(
        select(TrackArtist.track_id, Artist.name)
        .join(Artist, Artist.id == TrackArtist.artist_id)
        .where(in_values(TrackArtist.track_id, list(titles)), TrackArtist.role == "primary")
        .order_by(TrackArtist.track_id, TrackArtist.position)
    ):
        names[track_id].append(name)
    return {i: Song(title, ", ".join(names[i])) for i, title in titles.items()}


def _listeners(db: Session, blend: Blend) -> list[User]:
    """Everyone with an account who could play: each one with a restricted library, and one of the others."""
    users = db.scalars(
        select(User)
        .join(BlendMember, BlendMember.user_id == User.id)
        .where(BlendMember.blend_id == blend.id, BlendMember.status == "active")
    ).all()
    restricted = [u for u in users if restrictions.of(u).active]
    free = [u for u in users if not restrictions.of(u).active]
    return restricted + free[:1]


# --- making them -------------------------------------------------------------------------------------------------------


class _Maker:
    def __init__(self, db: Session, blend: Blend, kind: str, difficulty: str, rng: random.Random) -> None:
        self.db, self.blend, self.kind, self.difficulty, self.rng = db, blend, kind, difficulty, rng
        self.people = naming.people(db, blend)
        self.may = mentioned(self.people, kind)
        self.listeners = _listeners(db, blend)

    def songs(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Song]:
        """Those of these tracks everyone may see."""
        wanted = list(dict.fromkeys(ids))
        found: dict[uuid.UUID, Song] = {}
        for n, user in enumerate(self.listeners):
            seen = _songs(self.db, user, wanted)
            found = seen if n == 0 else {i: s for i, s in found.items() if i in seen}
        return found

    def artists(self, ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        """Those of these artists everyone may see."""
        found = set(ids)
        for user in self.listeners:
            found &= set(numbers.artist_cards(self.db, user, found))
        return found

    def choices(self, answer: dict[str, Any], others: list[dict[str, Any]]) -> dict[str, Any]:
        """``{"choices", "answer"}``, shuffled."""
        rows = [answer, *others[: CHOICES - 1]]
        self.rng.shuffle(rows)
        return {"choices": rows, "answer": rows.index(answer)}

    def mixed(self, values: Iterable[Any]) -> list[Any]:
        rows = list(values)
        self.rng.shuffle(rows)
        return rows

    def played_here(self) -> dict[uuid.UUID, str]:
        """The library tracks the Blend has had in its playlist, the latest ones first."""
        found = sorted(shown(self.db, self.blend).items(), key=lambda row: row[1].first_at, reverse=True)
        return {s.track_id: key for key, s in found[:LOOKED_AT] if s.track_id is not None}


def _who_added(m: _Maker) -> Iterator[dict[str, Any]]:
    rows = m.db.execute(
        select(BlendCurated.track_id, BlendCurated.member_id).where(
            BlendCurated.blend_id == m.blend.id, BlendCurated.kind == "added", BlendCurated.hide_name.is_(False),
            BlendCurated.track_id.is_not(None), BlendCurated.member_id.in_(m.may),
        )
    ).all()  # fmt: skip
    songs = m.songs(t for t, _ in rows if t is not None)
    for track_id, member_id in m.mixed((t, i) for t, i in rows if t in songs):
        others = [{"member": str(i)} for i in m.mixed(sorted(m.may - {member_id}, key=str))]
        if others:
            found = m.choices({"member": str(member_id)}, others)
            yield {"track": str(track_id), "members": [c["member"] for c in found["choices"]], **found}


def _who_plays_most(m: _Maker) -> Iterator[dict[str, Any]]:
    """From the stored taste profiles: plays of the last 12 months. People whose listening counts only from some day on
    can't be compared with the others."""
    plays: dict[uuid.UUID, dict[str, float]] = {}
    for member_id, theirs in taste.for_blend(m.db, m.blend, purpose="statistics").items():
        if member_id not in m.may or theirs.missing or theirs.profile.since is not None:
            continue
        total: dict[str, float] = defaultdict(float)
        for name in ("now", "year"):
            window = theirs.profile.window(name)
            for artist, share in window.of("artists").items():
                total[artist] += share * (window.plays or 0)
        if total:
            plays[member_id] = total
    ranked: dict[uuid.UUID, list[uuid.UUID]] = {}
    for raw in {a for total in plays.values() for a in total}:
        order = sorted(plays, key=lambda i: (-plays[i].get(raw, 0.0), str(i)))
        if len(order) < 2:
            continue
        most, next_ = (plays[i].get(raw, 0.0) for i in order[:2])
        artist_id = keys.track_id(f"t:{raw}")
        if artist_id is not None and most >= LEAST_PLAYS and most >= CLEAR_LEAD * next_:
            ranked[artist_id] = order
    visible = m.artists(ranked)
    for artist_id in m.mixed(sorted(visible, key=str)):
        winner, *rest = ranked[artist_id]
        found = m.choices({"member": str(winner)}, [{"member": str(i)} for i in m.mixed(rest)])
        yield {"artist": str(artist_id), "members": [c["member"] for c in found["choices"]], **found}


def _shared_favorite(m: _Maker) -> Iterator[dict[str, Any]]:
    """One track at least two people like (by name) among tracks nobody or one person likes, as far as the Blend knows."""
    tracks = m.played_here()
    songs = m.songs(tracks)
    fans: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for member_id, theirs in taste.for_blend(m.db, m.blend, purpose="analysis").items():
        for key, affinity in theirs.affinity().items():
            track_id = keys.track_id(key)
            if track_id in songs and affinity.score >= LIKED:
                fans[track_id].add(member_id)
        for key in theirs.profile.likes.tracks:
            if (track_id := keys.track_id(key)) in songs:
                fans[track_id].add(member_id)
    by_key = {key: track_id for track_id, key in tracks.items()}
    unsure: set[uuid.UUID] = set()
    for key, member_id, anonymous in m.db.execute(
        select(BlendFeedback.recording_key, BlendFeedback.member_id, BlendFeedback.anonymous).where(
            feedback.counting(m.blend.id, "reaction"), BlendFeedback.value.in_(("like", "love")),
        )
    ):  # fmt: skip
        if (track_id := by_key.get(key)) in songs:
            if anonymous:
                unsure.add(track_id)
            else:
                fans[track_id].add(member_id)
    shared = [t for t in songs if len(fans[t] & m.may) >= 2 and t not in unsure]
    others = [t for t in songs if len(fans[t]) <= 1 and t not in unsure]
    for track_id in m.mixed(shared):
        used, picked = {songs[track_id].song}, []
        for other in m.mixed(others):
            if songs[other].song not in used:
                used.add(songs[other].song)
                picked.append({"track": str(other)})
        if len(picked) >= CHOICES - 1:
            who = sorted(str(i) for i in fans[track_id] & m.may)
            yield {"members": who, **m.choices({"track": str(track_id)}, picked)}


def _original_recording(m: _Maker) -> Iterator[dict[str, Any]]:
    """Songs whose original recording is known, with other confirmed recordings of them: what this Blend has had in its
    playlist first, then the rest of the library."""
    r = RecordingRelationship
    confirmed = (r.kind == "recording_of", r.status == "confirmed")
    several = select(r.composition_id).where(*confirmed).group_by(r.composition_id).having(func.count() >= 2)
    here = select(r.composition_id).where(*confirmed, in_values(r.track_id, list(m.played_here())))
    known = select(Composition.id, Composition.original_track_id).where(
        Composition.original_track_id.is_not(None), Composition.id.in_(several)
    )
    rows = m.mixed(m.db.execute(known.where(Composition.id.in_(here)).limit(LOOKED_AT)).all())
    rows += m.db.execute(
        known.where(Composition.id.notin_(here.where(r.composition_id.is_not(None))))
        .order_by(func.random())
        .limit(LOOKED_AT - len(rows))
    ).all()
    recordings: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for composition_id, track_id in m.db.execute(
        select(r.composition_id, r.track_id).where(
            *confirmed, in_values(r.composition_id, [c for c, _ in rows])
        )
    ):
        if composition_id is not None:
            recordings[composition_id].append(track_id)
    songs = m.songs([t for found in recordings.values() for t in found])
    for composition_id, original in rows:
        if original not in songs or original not in recordings[composition_id]:
            continue
        labels, picked = {fold(songs[original].label)}, []
        for other in m.mixed(recordings[composition_id]):
            if other in songs and fold(songs[other].label) not in labels:
                labels.add(fold(songs[other].label))
                picked.append({"track": str(other)})
        if picked:
            yield {"members": [], "track": str(original), **m.choices({"track": str(original)}, picked)}


def _guess_song(m: _Maker) -> Iterator[dict[str, Any]]:
    """A clip of a track from this Blend, only with FFmpeg and only of music everyone may hear."""
    if not quiz.clips_available():
        return
    songs = m.songs(m.played_here())
    tracks = {t.id: t for t in m.db.scalars(select(Track).where(in_values(Track.id, list(songs))))}
    for track_id in m.mixed(songs):
        track = tracks.get(track_id)
        clip = quiz._clip(track, m.difficulty, m.rng) if track is not None and track.available else None
        if clip is None:
            continue
        used, picked = {songs[track_id].song}, []
        for other in m.mixed(songs):
            if songs[other].song not in used:
                used.add(songs[other].song)
                picked.append({"track": str(other)})
        if len(picked) >= CHOICES - 1:
            yield {"members": [], "track": str(track_id), "clip": clip,
                   **m.choices({"track": str(track_id)}, picked)}  # fmt: skip


def _predict_like(m: _Maker) -> Iterator[dict[str, Any]]:
    """What somebody said about a track in this Blend, with their name."""
    rows = m.db.execute(
        select(BlendFeedback.track_id, BlendFeedback.member_id, BlendFeedback.value).where(
            feedback.counting(m.blend.id, "reaction", named=True),
            BlendFeedback.value.in_(("like", "love", "dislike")),
            BlendFeedback.track_id.is_not(None), BlendFeedback.member_id.in_(m.may),
        )
    ).all()  # fmt: skip
    songs = m.songs(t for t, _, _ in rows if t is not None)
    for track_id, member_id, value in m.mixed(tuple(row) for row in rows if row[0] in songs):
        yield {
            "track": str(track_id), "members": [str(member_id)],
            "choices": [{"value": "like"}, {"value": "dislike"}], "answer": int(value == "dislike"),
        }  # fmt: skip


MAKERS: dict[str, Callable[[_Maker], Iterator[dict[str, Any]]]] = {
    "who_added": _who_added,
    "who_plays_most": _who_plays_most,
    "shared_favorite": _shared_favorite,
    "original_recording": _original_recording,
    "guess_song": _guess_song,
    "predict_like": _predict_like,
}


def make(
    db: Session, blend: Blend, kind: str, count: int, *, difficulty: str = "normal", rng: random.Random | None = None
) -> list[dict[str, Any]]:  # fmt: skip
    """Up to ``count`` questions of one kind from what the Blend knows now (fewer when there isn't enough)."""
    maker = _Maker(db, blend, kind, difficulty, rng or random.Random())  # noqa: S311 - a quiz, not security
    if not maker.listeners:
        return []
    out: list[dict[str, Any]] = []
    for question in MAKERS[kind](maker):
        out.append({"kind": kind, **question})
        if len(out) == count:
            break
    return out


# --- questions from modules -----------------------------------------------------------------------------------------------


def candidates(db: Session, blend: Blend) -> list[Candidate]:
    """What modules may write questions about: the library tracks the Blend has had in its playlist that everyone may see,
    with what is known about them and how much the people like them."""
    maker = _Maker(db, blend, "module", "normal", random.Random())  # noqa: S311 - a quiz, not security
    tracks = maker.played_here()
    songs = maker.songs(tracks)
    likes: dict[uuid.UUID, dict[uuid.UUID, float]] = defaultdict(dict)
    for member_id, theirs in taste.for_blend(db, blend, purpose="module").items():
        for key, affinity in theirs.affinity().items():
            if (track_id := keys.track_id(key)) in songs:
                likes[track_id][member_id] = affinity.score
    out = []
    for track_id, facts in numbers.facts(db, songs).items():
        bpm, energy, danceability, loudness = facts.features or (None, None, None, None)
        out.append(Candidate(
            key=tracks[track_id], weights=likes[track_id], artist_id=next(iter(facts.artists), None), genres=facts.genres,
            decade=facts.year, language=next(iter(facts.languages), None),
            version_type=next(iter(facts.version_types), None), bpm=bpm, energy=energy, danceability=danceability,
            loudness=loudness))  # fmt: skip
    return out


def from_modules(db: Session, blend: Blend, answers: Sequence[Answer], count: int) -> list[dict[str, Any]]:
    """Up to ``count`` stored questions from what modules answered (``extensions.run``), the extensions taking turns. Left
    out: what is about people who have withdrawn something since, or music not everyone may see, and questions where two
    choices would read the same."""
    maker = _Maker(db, blend, "module", "normal", random.Random())  # noqa: S311 - a quiz, not security
    asked = [(a, q) for a in answers for q in a.data or ()]
    songs = maker.songs(i for _, q in asked for o in q["options"] if (i := keys.track_id(o.get("key") or "")))
    members = access.members(db, blend.id)
    turns = []
    for answer in answers:
        allowing = told.kept(answer.about, members) & {str(i) for i in maker.may}
        found = (_from_module(answer, q, songs, allowing) for q in answer.data or ())
        turns.append([q for q in found if q is not None])
    mixed = [q for turn in zip_longest(*turns) for q in turn if q is not None]
    return mixed[:count]


def _from_module(
    answer: Answer, question: dict[str, Any], songs: dict[uuid.UUID, Song], allowing: Collection[str]
) -> dict[str, Any] | None:
    choices: list[dict[str, str]] = []
    reads: set[str] = set()
    for option in question["options"]:
        if "member_id" in option:
            choices.append({"member": str(option["member_id"])})
            reads.add(choices[-1]["member"])
        elif "key" in option:
            track_id = keys.track_id(option["key"])
            if track_id not in songs:
                return None
            choices.append({"track": str(track_id)})
            reads.add(fold(songs[track_id].label))
        else:
            choices.append({"text": option["text"]})
            reads.add(fold(option["text"]) or option["text"])
    members = [c["member"] for c in choices if "member" in c] or sorted(answer.about)
    if len(reads) < len(choices) or not members or not set(members).issubset(allowing):
        return None
    return {
        "kind": "module", "module": answer.module_id, "extension": answer.key, "prompt": question["prompt"],
        "explanation": question["explanation"], "members": members, "about": {i: answer.about[i] for i in members},
        "choices": choices, "answer": question["correct"],
    }  # fmt: skip


# --- writing them for somebody -------------------------------------------------------------------------------------------


def _ids(questions: Iterable[dict[str, Any]], name: str) -> set[uuid.UUID]:
    found = set()
    for q in questions:
        for holder in (q, *(q.get("choices") or ())):
            if holder.get(name):
                found.add(uuid.UUID(str(holder[name])))
    return found


class _Writer:
    """What several questions need, loaded once."""

    def __init__(self, db: Session, blend: Blend, viewer: User, people: People, asked: Sequence[dict[str, Any]]) -> None:  # fmt: skip
        self.people = people
        self.may = {kind: mentioned(people, kind) for kind in (*MAKERS, "module")}
        modules = {str(q["module"]) for q in asked if q.get("kind") == "module"}
        self.modules: dict[str, str] = (
            {row[0]: plain_text(row[1], 100) for row in db.execute(
                select(Module.id, Module.name).where(Module.id.in_(modules)))}
            if modules else {}
        )  # fmt: skip
        self.songs = _songs(db, viewer, _ids(asked, "track"))
        artists = numbers.artist_cards(db, viewer, _ids(asked, "artist"))
        self.artists = {i: str(card["name"]) for i, card in artists.items()}
        added = _ids((q for q in asked if q.get("kind") == "who_added"), "track")
        self.added = {
            (row[0], row[1])
            for row in (
                db.execute(
                    select(BlendCurated.track_id, BlendCurated.member_id).where(
                        BlendCurated.blend_id == blend.id, BlendCurated.kind == "added",
                        BlendCurated.hide_name.is_(False), in_values(BlendCurated.track_id, list(added)),
                    )
                )
                if added
                else ()
            )
        }  # fmt: skip
        voted = _ids((q for q in asked if q.get("kind") == "predict_like"), "track")
        self.votes = {
            (row[0], row[1]): row[2]
            for row in (
                db.execute(
                    select(BlendFeedback.track_id, BlendFeedback.member_id, BlendFeedback.value).where(
                        feedback.counting(blend.id, "reaction", named=True),
                        in_values(BlendFeedback.track_id, list(voted)),
                    )
                )
                if voted
                else ()
            )
        }  # fmt: skip

    def asked(self, q: dict[str, Any]) -> Asked:
        kind = q.get("kind")
        if q.get("void") or kind not in self.may:
            return Asked(None, True)
        members = [uuid.UUID(str(m)) for m in q.get("members") or []]
        if not self.may[str(kind)].issuperset(members) or not self._true(q, members):
            return Asked(None, True)
        return Asked(self._write(q), False)

    def _true(self, q: dict[str, Any], members: list[uuid.UUID]) -> bool:
        """Whether what somebody did is still so: they can take a track out again or change their vote. What a module wrote
        rests on what it was told about people, as long as they allow that."""
        if q["kind"] == "who_added":
            adder = uuid.UUID(q["choices"][q["answer"]]["member"])
            return (uuid.UUID(q["track"]), adder) in self.added
        if q["kind"] == "predict_like":
            vote = self.votes.get((uuid.UUID(q["track"]), members[0]))
            return vote in (("dislike",) if q["answer"] else ("like", "love"))
        if q["kind"] == "module":
            return told.now(q["about"], self.people).issuperset(q["about"])
        return True

    def _name(self, raw: str) -> str:
        person = self.people.present[uuid.UUID(raw)]
        return "You" if person.you else str(person.listed)

    def _you(self, raw: str) -> bool:
        return self.people.present[uuid.UUID(raw)].you

    def _label(self, choice: dict[str, Any]) -> str | None:
        if "text" in choice:
            return str(choice["text"])
        if "member" in choice:
            return self._name(choice["member"])
        song = self.songs.get(uuid.UUID(choice["track"]))
        return song.label if song is not None else None

    def _write(self, q: dict[str, Any]) -> dict[str, Any] | None:
        kind, right, source = q["kind"], q["choices"][q["answer"]], None
        song = self.songs.get(uuid.UUID(q["track"])) if q.get("track") else None
        if q.get("track") and song is None:
            return None
        if kind == "predict_like":
            member = q["members"][0]
            if song is None or self._you(member):
                return None  # nobody guesses what they said themselves
            name = self._name(member)
            labels: list[str | None] = [f"Yes, {name} likes it", f"No, {name} doesn't"]
            prompt = f"Does {name} like {song.quoted}?"
            explanation = f"{name} doesn't like it." if q["answer"] else f"{name} likes it."
        else:
            labels = [self._label(c) for c in q["choices"]]
            if None in labels:
                return None
            if kind == "who_added":
                if song is None or self._you(right["member"]):
                    return None
                prompt = f"Who added {song.quoted}?"
                explanation = f"{self._name(right['member'])} added it."
            elif kind == "who_plays_most":
                artist = self.artists.get(uuid.UUID(q["artist"]))
                if artist is None:
                    return None
                prompt = f"Which of these people plays {artist} the most?"
                who = self._name(right["member"])
                explanation = (
                    f"{who} {'play' if who == 'You' else 'plays'} {artist} the most, by the last 12 months."
                )
            elif kind == "shared_favorite":
                prompt = "Which of these do at least two of you like?"
                who = join_names(self._names(q["members"]))
                explanation = f"{who[0].upper()}{who[1:]} like {labels[q['answer']]}."
            elif kind == "original_recording":
                prompt = "Which of these is the original recording?"
                explanation = f"The original is {labels[q['answer']]}."
            elif kind == "module":
                prompt = q["prompt"]
                it = "you" if "member" in right and self._you(right["member"]) else labels[q["answer"]]
                explanation = q.get("explanation") or f"The answer is {it}."
                source = {"module_id": q["module"], "module_name": self.modules.get(q["module"])}
            else:
                prompt = "Which song is this?"
                explanation = f"It was {labels[q['answer']]}."
        return {
            "type": kind, "prompt": prompt, "media": {"clip": q["clip"]} if q.get("clip") else {},
            "choices": [{"label": label} for label in labels], "answer": q["answer"], "explanation": explanation,
            "source": source,
        }  # fmt: skip

    def _names(self, members: Iterable[str]) -> list[str]:
        """``["you", "Ana"]``, the viewer first."""
        found = sorted(members, key=lambda m: (not self._you(m), self._name(m)))
        return ["you" if self._you(m) else self._name(m) for m in found]


def write(
    db: Session, blend: Blend, viewer: User, people: People, questions: Sequence[dict[str, Any]]
) -> list[Asked]:
    """Stored questions for one viewer (``people``: as they see them), in order."""
    writer = _Writer(db, blend, viewer, people, [q for q in questions if not q.get("void")])
    return [writer.asked(q) for q in questions]
