"""Challenges of a Blend (decisions §10.4, §57.19; builder BX): quizzes about the people and music in it, and two goals.

Optional in every way: nobody is in one until they start it, and nothing here touches playback. Quizzes use Rewind's
machinery (``rewind.quiz`` for the order, the answers and the points, ``rewind.clips`` for the sound) on tables of their
own, so nothing of them counts for Rewind's high scores. One attempt per person.

Questions are stored as ids and written when they're asked (``challenge_questions``). A question about somebody who has
left or withdrawn is gone for everyone: it's skipped, and counts for nobody. A quiz without questions left, and a goal
about somebody who has withdrawn, are gone as a whole.

Modules can write questions too (``extensions``, kind ``challenge``). They may take seconds to answer, so a challenge with
questions of theirs is made by a job (:func:`ask_modules`, kind ``challenge``): either a quiz of the kind ``module``, with
nothing else, or another quiz where they give up to half of the questions. When a module doesn't answer, the second sort is
made from Sonara's own questions and the job's result says so; the first sort fails, in words.

Goals: ``like_together`` counts the recordings everyone likes since it began (the ledger's shared favorites);
``explore_genre`` counts, for each person who joined it, the different tracks of somebody's favorite genre they have
played since they joined.
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import BlendArchived, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    Blend,
    BlendChallenge,
    BlendChallengePlay,
    BlendJob,
    BlendLedgerEntry,
    BlendMember,
    Genre,
    ListeningEvent,
    RewindQuiz,
    TrackGenre,
    User,
)
from sonara.services import private_sessions
from sonara.services.blend import (
    access,
    challenge_questions,
    config,
    extensions,
    items,
    jobs,
    naming,
    numbers,
    plays,
    registry,
    signals,
    taste,
    tick,
    told,
)
from sonara.services.blend.challenge_questions import Asked
from sonara.services.blend.naming import People
from sonara.services.rewind import clips, quiz

__all__ = [
    "GOALS",
    "KINDS",
    "QUIZZES",
    "answer",
    "ask",
    "ask_modules",
    "clip",
    "close",
    "create",
    "delete",
    "get",
    "history_deleted",
    "listing",
    "settle",
    "start",
    "uses_modules",
]

Label = registry.Label
KINDS: dict[str, Label] = {
    "who_added": Label("Who added it?", "Guess who put a track into the playlist."),
    "who_plays_most": Label("Who plays it most?", "Guess who listens to an artist the most."),
    "shared_favorite": Label("Which one do you share?", "Find the track at least two of you like."),
    "original_recording": Label("Find the original", "Tell the original recording from its other versions."),
    "guess_song": Label("Guess the song", "Name a track of this Blend from a few seconds of it."),
    "predict_like": Label("Will they like it?", "Predict what someone said about a track."),
    "module": Label("Questions from extensions", "Questions written by the extensions this Blend uses."),
    "like_together": Label("Find tracks everyone likes", "A goal for all of you: tracks everybody likes."),
    "explore_genre": Label("Explore a favorite genre", "Listen to someone else's favorite genre."),
}
QUIZZES = (*challenge_questions.MAKERS, "module")
GOALS = ("like_together", "explore_genre")
assert (*QUIZZES, *GOALS) == registry.CHALLENGE_KINDS

NOT_ENOUGH: dict[str, str] = {  # why a quiz can't be made
    "who_added": "It takes at least three tracks added by hand, by people who show their name and numbers.",
    "who_plays_most": "It takes at least two people who share their listening, their artists, their numbers and their "
    "name, and artists one of them clearly plays the most.",
    "shared_favorite": "There aren't enough tracks yet that two people who show their name like, or too few others.",
    "original_recording": "The library knows too few songs with their original recording and another version.",
    "guess_song": "It takes tracks in the playlist everyone here may hear, and FFmpeg on the server.",
    "predict_like": "It takes at least three votes by people who show their name and numbers.",
    "module": "The extensions this Blend uses gave fewer than three questions everyone here can be asked.",
}
FROM_HISTORY = ("who_plays_most", "module")  # questions that may rest on somebody's listening
NOBODY_TO_ASK_ABOUT = "Nobody here lets extensions use their taste and shows their name and numbers, so there's nothing to ask about."  # fmt: skip
LEAST_QUESTIONS = 3
MOST_OPEN = 20
TRACKS_SHOWN = 50


# --- making, closing and deleting ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Wanted:
    """What somebody asks for. ``count``, ``difficulty``: quizzes (the difficulty sets how long a clip is); ``target``: goals;
    ``member_id``, ``genre_id``: whose genre, and which, for ``explore_genre`` (None: one is picked); ``days``: how long
    it's open (None: until somebody closes it); ``modules``: questions of the Blend's modules between Sonara's own."""

    kind: str
    count: int = 5
    difficulty: str = "normal"
    target: int | None = None
    member_id: uuid.UUID | None = None
    genre_id: uuid.UUID | None = None
    days: int | None = None
    modules: bool = False

    @property
    def asks_modules(self) -> bool:
        """Whether modules have to be asked first (:func:`ask_modules` instead of :func:`create`)."""
        return self.modules or self.kind == "module"


def _room_for_one(db: Session, blend: Blend) -> None:
    active = db.scalar(
        select(func.count()).where(BlendChallenge.blend_id == blend.id, BlendChallenge.status == "open")
    )
    if (active or 0) >= MOST_OPEN:
        raise Conflict(f"There are already {MOST_OPEN} open challenges. Close one first.")
    if len([m for m in access.members(db, blend.id) if m.role != "viewer"]) < 2:
        raise ValidationFailed({"kind": ["it takes at least two people"]})


def create(
    db: Session, blend: Blend, user: User, member_id: uuid.UUID, wanted: Wanted, *,
    answers: Sequence[extensions.Answer] = (), rng: random.Random | None = None,
) -> BlendChallenge:  # fmt: skip
    """Make a challenge (the Blend's row is locked and open). ValidationFailed when there isn't enough for it. ``answers``:
    what modules said when they were asked for questions."""
    _room_for_one(db, blend)
    questions: list[dict[str, Any]] = []
    settings: dict[str, Any] = {}
    subjects: set[uuid.UUID] = set()
    if wanted.kind in QUIZZES:
        questions = _questions(db, blend, wanted, answers, rng or random.Random())  # noqa: S311 - a quiz
        settings["difficulty"] = wanted.difficulty
        subjects = _subjects(questions)
    elif wanted.kind == "like_together":
        if not config.load(blend).voting.enabled:
            raise ValidationFailed({"kind": ["voting is turned off in this Blend"]})
        settings["target"] = wanted.target or 1
    else:
        subject, genre = _genre_of(db, blend, member_id, wanted, rng or random.Random())  # noqa: S311 - a game
        settings.update(target=wanted.target or 10, genre_id=str(genre), member_id=str(subject))
        subjects = {subject}
    challenge = BlendChallenge(
        blend_id=blend.id, kind=wanted.kind, title=KINDS[wanted.kind].label, created_by_member_id=member_id,
        subject_ids=sorted(subjects, key=str), questions=questions, config=settings,
        closes_at=utcnow() + timedelta(days=wanted.days) if wanted.days else None,
    )  # fmt: skip
    db.add(challenge)
    db.flush()
    signals.send(
        db, blend, "challenge_created", actor_id=user.id, challenge_id=challenge.id, kind=wanted.kind
    )
    return challenge


def _questions(
    db: Session, blend: Blend, wanted: Wanted, answers: Sequence[extensions.Answer], rng: random.Random
) -> list[dict[str, Any]]:  # fmt: skip
    """The questions of a quiz: Sonara's own, and up to half from modules (more when Sonara has too few)."""
    own: list[dict[str, Any]] = []
    if wanted.kind != "module":
        own = challenge_questions.make(
            db, blend, wanted.kind, wanted.count, difficulty=wanted.difficulty, rng=rng
        )
    theirs = challenge_questions.from_modules(db, blend, answers, wanted.count) if answers else []
    theirs = theirs[: max(wanted.count // 2, wanted.count - len(own))]
    out = [*own[: wanted.count - len(theirs)], *theirs]
    if len(out) < LEAST_QUESTIONS or (not own and wanted.kind != "module"):
        raise ValidationFailed({"kind": [NOT_ENOUGH[wanted.kind]]})
    if own and theirs:
        rng.shuffle(out)
    return out


# --- with questions from modules ----------------------------------------------------------------------------------------------


def uses_modules(db: Session, blend: Blend) -> bool:
    """Whether the Blend uses an extension that writes questions and can be asked now."""
    return any(
        e is not None and e.kind == "challenge" and problem is None
        for _, e, problem in extensions.chosen(db, blend)
    )


def ask_modules(db: Session, blend: Blend, user: User, member_id: uuid.UUID, wanted: Wanted) -> BlendJob:
    """Have a quiz made with questions from modules (the Blend's row is locked and open): the job, whose result has the
    ``challenge_id``. Asking again for the same kind while it's being made is the same job."""
    _room_for_one(db, blend)
    if not uses_modules(db, blend):
        field = "kind" if wanted.kind == "module" else "modules"
        raise ValidationFailed({field: ["this Blend uses no extension that writes questions"]})
    return jobs.create(
        db, "challenge", blend_id=blend.id, job_key=f"challenge:{blend.id}:{member_id}:{wanted.kind}", origin="user",
        actor_id=user.id,
        params={"member_id": str(member_id), "kind": wanted.kind, "count": wanted.count, "difficulty": wanted.difficulty,
                "days": wanted.days},
    )  # fmt: skip


@jobs.handler("challenge")
def run(ctx: jobs.JobContext) -> dict[str, Any]:
    """Ask the modules while nothing is open, then make the challenge with the Blend locked, with what people allow by
    then."""
    db, asked_for = ctx.db, ctx.params
    ctx.step("questions")
    wanted = Wanted(str(asked_for["kind"]), count=int(asked_for["count"]), difficulty=str(asked_for["difficulty"]),
                    days=asked_for["days"], modules=True)  # fmt: skip
    found = challenge_questions.candidates(db, ctx.blend)
    ctx.checkpoint()
    answers = extensions.run(db, ctx.blend, "challenge", {"candidates": found, "count": wanted.count})
    blend = ctx.lock_blend()
    taking_part = [m for m in access.members(db, blend.id) if m.role != "viewer"]
    member = next((m for m in taking_part if str(m.id) == asked_for["member_id"]), None)
    user = db.get(User, member.user_id) if member is not None and member.user_id is not None else None
    if member is None or user is None:
        ctx.fail(
            "Whoever asked for this challenge doesn't take part in the Blend anymore.",
            code="not_a_participant",
        )
    if len(taking_part) < 2:
        ctx.fail("It takes at least two people to make a challenge for.", code="no_questions")
    warnings = [a.warning for a in answers if a.warning]
    try:
        challenge = create(db, blend, user, member.id, wanted, answers=answers)
    except ValidationFailed:
        if wanted.kind == "module" and not answers:
            ctx.fail(NOBODY_TO_ASK_ABOUT, code="no_questions")
        if wanted.kind == "module" and len(warnings) == len(answers):
            ctx.fail("The extension didn't answer, so there are no questions.", code="no_questions")
        ctx.fail(NOT_ENOUGH[wanted.kind], code="no_questions")
    return {
        "challenge_id": str(challenge.id), "questions": len(challenge.questions),
        "from_modules": sum(q["kind"] == "module" for q in challenge.questions),
        "warnings": [registry.warning(code) for code in warnings],
    }  # fmt: skip


def _subjects(questions: Iterable[Mapping[str, Any]]) -> set[uuid.UUID]:
    return {uuid.UUID(m) for q in questions for m in q.get("members") or ()}


def _genre_of(
    db: Session, blend: Blend, member_id: uuid.UUID, wanted: Wanted, rng: random.Random
) -> tuple[uuid.UUID, uuid.UUID]:
    """Whose favorite genre it is about, and which: one of the three they play most."""
    may = challenge_questions.mentioned(naming.people(db, blend), "explore_genre")
    favorites: dict[uuid.UUID, list[uuid.UUID]] = {}
    for other, theirs in taste.for_blend(db, blend, purpose="statistics").items():
        if other not in may or theirs.missing:
            continue
        shares = sorted(theirs.profile.blended("genres").items(), key=lambda row: (-row[1], row[0]))
        ids = [uuid.UUID(raw) for raw, _ in shares[:3]]
        if ids:
            favorites[other] = ids
    if wanted.member_id is not None:
        if wanted.member_id not in favorites:
            raise ValidationFailed(
                {"member_id": ["this person doesn't share their genres, numbers and name"]}
            )
        subject = wanted.member_id
    else:
        others = sorted((i for i in favorites if i != member_id), key=str)
        if not others:
            raise ValidationFailed({"kind": ["nobody else here shares their genres, numbers and name yet"]})
        subject = rng.choice(others)
    if wanted.genre_id is None:
        return subject, rng.choice(favorites[subject])
    if wanted.genre_id not in favorites[subject]:
        raise ValidationFailed({"genre_id": ["pick one of this person's three favorite genres"]})
    return subject, wanted.genre_id


def _manages(challenge: BlendChallenge, granted: access.Access) -> bool:
    return granted.configure or (
        challenge.created_by_member_id == granted.member_id and granted.role != "viewer"
    )


def _managed(db: Session, blend: Blend, challenge_id: uuid.UUID, granted: access.Access) -> BlendChallenge:
    challenge = _load(db, blend, challenge_id)
    if not _manages(challenge, granted):
        raise Forbidden("Only the person who made this challenge, or whoever runs the Blend, can do that.")
    return challenge


def close(db: Session, blend: Blend, challenge_id: uuid.UUID, granted: access.Access) -> BlendChallenge:
    """End a challenge now: results stay, nobody can answer anymore."""
    challenge = _managed(db, blend, challenge_id, granted)
    challenge.status = "closed"
    db.flush()
    return challenge


def delete(db: Session, blend: Blend, challenge_id: uuid.UUID, granted: access.Access) -> None:
    db.delete(_managed(db, blend, challenge_id, granted))
    db.flush()


# --- one person's attempt ----------------------------------------------------------------------------------------------------


_GONE: dict[str, Any] = {"type": "", "prompt": "", "media": {}, "choices": [], "answer": -1}


class _Attempt:
    """An attempt in the shape Rewind's quiz functions work with (``RewindQuiz``). Questions that aren't asked count as
    answered for the order, and for nothing else."""

    def __init__(self, challenge: BlendChallenge, play: BlendChallengePlay, asked: Sequence[Asked]) -> None:
        state = play.state or {}
        self.id = challenge.id
        self.questions = [a.question or _GONE for a in asked]
        self.difficulty = str(challenge.config.get("difficulty") or "normal")
        self.time_bonus = False
        self.finished_at: datetime | None = play.finished_at
        self.served_at: dict[str, str] = dict(state.get("served_at") or {})
        self.streak = int(state.get("streak") or 0)
        self.best_streak = int(state.get("best_streak") or 0)
        self.correct = 0
        self.score = int(play.score or 0)
        given: list[dict[str, Any]] = list(state.get("answers") or [])
        answered = {a["question"] for a in given}
        self.answers: list[dict[str, Any]] = [
            *given,
            *(
                {"question": i, "skipped": True}
                for i, a in enumerate(asked)
                if a.question is None and i not in answered
            ),
        ]

    @property
    def quiz(self) -> RewindQuiz:
        return cast(RewindQuiz, self)

    def save(self, play: BlendChallengePlay) -> None:
        given = [a for a in self.answers if not a.get("skipped")]
        play.state = {
            "answers": given, "served_at": self.served_at, "streak": self.streak, "best_streak": self.best_streak,
        }  # fmt: skip
        play.score, play.total = self.score, len(given)


def _closed(challenge: BlendChallenge, now: datetime | None = None) -> bool:
    return challenge.status != "open" or (
        challenge.closes_at is not None and challenge.closes_at <= (now or utcnow())
    )


def _load(db: Session, blend: Blend, challenge_id: uuid.UUID) -> BlendChallenge:
    challenge = db.scalar(
        select(BlendChallenge).where(BlendChallenge.id == challenge_id, BlendChallenge.blend_id == blend.id)
    )
    if challenge is None:
        raise NotFound("This challenge doesn't exist.")
    return challenge


def _check_open(blend: Blend, challenge: BlendChallenge) -> None:
    """Nothing is asked or answered anymore once the challenge is closed or the Blend has ended."""
    if blend.status not in access.OPEN_STATUSES:
        raise BlendArchived("This Blend is archived. Its challenges can be read, but not played.")
    if _closed(challenge):
        raise Conflict("This challenge is closed.")


def _playable(db: Session, blend: Blend, challenge_id: uuid.UUID) -> BlendChallenge:
    """A challenge somebody wants to take part in."""
    challenge = _load(db, blend, challenge_id)
    _check_open(blend, challenge)
    return challenge


def _play(db: Session, challenge: BlendChallenge, member_id: uuid.UUID, *, lock: bool = False) -> BlendChallengePlay | None:  # fmt: skip
    query = select(BlendChallengePlay).where(
        BlendChallengePlay.challenge_id == challenge.id, BlendChallengePlay.member_id == member_id
    )
    return db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)


def start(db: Session, blend: Blend, user: User, member_id: uuid.UUID, challenge_id: uuid.UUID) -> dict[str, Any]:  # fmt: skip
    """Take part (again: nothing happens). Returns the challenge."""
    challenge = _playable(db, blend, challenge_id)
    people = naming.people(db, blend, user)
    if challenge.kind == "explore_genre":
        _goal_about(people, challenge)
        if not access.allowed(people.present[member_id].role, "take_part", config.load(blend).permissions):
            raise Forbidden("Viewers listen along: nothing about their listening is counted here.")
        if member_id == uuid.UUID(challenge.config["member_id"]):
            raise Conflict("This is about your own favorite genre. It's for the others.")
        allowed = people.present[member_id].sharing
        if not allowed.issuperset(("history", "statistics", "genres")):
            raise Conflict(
                "Your progress is counted from your listening. Share your listening history, statistics and genres with "
                "this Blend to take part (under My privacy)."
            )
    if challenge.kind != "like_together" and _play(db, challenge, member_id) is None:
        if challenge.kind in QUIZZES and not any(
            a.question for a in challenge_questions.write(db, blend, user, people, challenge.questions)
        ):
            raise Conflict(
                "None of these questions are for you: they're about music you don't have, or about you."
            )
        db.execute(  # (two clicks at once are one attempt)
            insert(BlendChallengePlay)
            .values(challenge_id=challenge.id, member_id=member_id)
            .on_conflict_do_nothing(index_elements=["challenge_id", "member_id"])
        )
    return get(db, blend, user, challenge_id, people=people)


def _attempt(
    db: Session, blend: Blend, user: User, member_id: uuid.UUID, challenge: BlendChallenge, *, lock: bool = False
) -> tuple[BlendChallengePlay, _Attempt]:  # fmt: skip
    if challenge.kind not in QUIZZES:
        raise NotFound("This challenge has no questions.")
    play = _play(db, challenge, member_id, lock=lock)
    if play is None:
        raise Conflict("Start the challenge first.")
    people = naming.people(db, blend, user)
    return play, _Attempt(
        challenge, play, challenge_questions.write(db, blend, user, people, challenge.questions)
    )


def _there(attempt: _Attempt, index: int) -> None:
    if not 0 <= index < len(attempt.questions) or attempt.questions[index] is _GONE:
        raise NotFound("This question isn't there anymore.")


def ask(
    db: Session, blend: Blend, user: User, member_id: uuid.UUID, challenge_id: uuid.UUID, index: int
) -> dict[str, Any]:  # fmt: skip
    """Question ``index`` without its answer: the next one, or one that was answered (with ``result`` then)."""
    challenge = _load(db, blend, challenge_id)
    play, attempt = _attempt(db, blend, user, member_id, challenge, lock=True)
    _there(attempt, index)
    given = next((a for a in attempt.answers if a["question"] == index), None)
    if given is None:
        _check_open(blend, challenge)
    out = quiz.serve(db, attempt.quiz, index)
    if given is None:
        attempt.save(play)
        db.flush()
    if "clip" in out["media"]:  # Rewind's address leads to a Rewind quiz
        out["media"]["clip"]["url"] = (
            f"/api/v1/blends/{blend.id}/challenges/{challenge.id}/questions/{index}/clip"
        )
    question = attempt.questions[index]
    out["source"] = question["source"]  # the module that wrote it (None: Sonara)
    result = None if given is None else {
        "choice": given["choice"], "correct": given["correct"], "correct_choice": question["answer"],
        "explanation": question["explanation"],
    }  # fmt: skip
    return {**out, "result": result}


def answer(
    db: Session, blend: Blend, user: User, member_id: uuid.UUID, challenge_id: uuid.UUID, index: int, choice: int
) -> dict[str, Any]:  # fmt: skip
    """Answer the next question: whether it was right, the right choice and why, and what comes next."""
    challenge = _playable(db, blend, challenge_id)
    play, attempt = _attempt(db, blend, user, member_id, challenge, lock=True)
    _there(attempt, index)
    result = quiz.answer(db, attempt.quiz, index, choice)
    result.pop("elapsed_ms", None)
    attempt.save(play)
    upcoming = quiz.next_index(attempt.quiz)
    more = upcoming < len(attempt.questions)
    if not more:
        play.finished_at = utcnow()
    db.flush()
    return {**result, "next_question": upcoming if more else None, "finished": not more}


def clip(
    db: Session, blend: Blend, user: User, member_id: uuid.UUID, challenge_id: uuid.UUID, index: int, **wanted: Any
) -> tuple[Path, str]:  # fmt: skip
    """The sound of a question that was asked (``rewind.clips.clip_file``)."""
    challenge = _load(db, blend, challenge_id)
    _, attempt = _attempt(db, blend, user, member_id, challenge)
    _there(attempt, index)
    return clips.clip_file(db, user, attempt.quiz, index, **wanted)


# --- goals ----------------------------------------------------------------------------------------------------------


def _goal_about(people: People, challenge: BlendChallenge) -> uuid.UUID:
    """Whose genre a goal is about (NotFound when they withdrew)."""
    subject = uuid.UUID(str(challenge.config["member_id"]))
    if subject not in challenge_questions.mentioned(people, "explore_genre"):
        raise NotFound("This challenge doesn't exist.")
    return subject


def _liked_together(db: Session, challenge: BlendChallenge) -> list[str]:
    """The recordings that became a shared favorite since the challenge was made, the latest first."""
    return list(
        db.scalars(
            select(BlendLedgerEntry.subject_key)
            .where(BlendLedgerEntry.blend_id == challenge.blend_id, BlendLedgerEntry.kind == "shared_favorite",
                   BlendLedgerEntry.created_at >= challenge.created_at)
            .order_by(BlendLedgerEntry.created_at.desc(), BlendLedgerEntry.id)
        )
    )  # fmt: skip


def _family(db: Session, genre_id: uuid.UUID) -> list[uuid.UUID]:
    """A genre and everything below it."""
    tree = select(Genre.id).where(Genre.id == genre_id).cte("family", recursive=True)
    below = select(Genre.id).join(tree, Genre.parent_id == tree.c.id)
    return list(db.scalars(select(tree.union(below).c.id)))


def _explored(db: Session, challenge: BlendChallenge, member: BlendMember, joined_at: datetime) -> int | None:
    """How many different tracks of the genre somebody has played since they joined the challenge (None: they don't share
    what that rests on). One person's own plays since then."""
    sharing = config.Sharing.read(member.sharing)
    if member.user_id is None or not sharing.on("history", "statistics", "genres"):
        return None
    e = ListeningEvent
    where = [
        e.user_id == member.user_id,
        e.counted.is_(True),
        e.started_at >= max(joined_at, plays.since(db, member)),
        TrackGenre.genre_id.in_(_family(db, uuid.UUID(str(challenge.config["genre_id"])))),
    ]
    if not sharing.on("private_sessions"):
        where.append(private_sessions.exclude())
    return int(
        db.scalar(
            select(func.count(func.distinct(e.track_id)))
            .select_from(e)
            .join(TrackGenre, TrackGenre.track_id == e.track_id)
            .where(*where)
        )
        or 0
    )


@tick.step("challenges", every=timedelta(hours=1), order=340)
def _tick(db: Session, now: datetime) -> int:
    """Close what has run out, and note how far everyone got with a genre (the others see that)."""
    over = db.scalars(
        select(BlendChallenge)
        .where(BlendChallenge.status == "open", BlendChallenge.closes_at <= now)
        .order_by(BlendChallenge.id)
        .limit(tick.PER_STEP)
        .with_for_update(skip_locked=True)
    ).all()
    for challenge in over:
        challenge.status = "closed"
    rows = db.execute(
        select(BlendChallengePlay, BlendChallenge, BlendMember)
        .join(BlendChallenge, BlendChallenge.id == BlendChallengePlay.challenge_id)
        .join(BlendMember, BlendMember.id == BlendChallengePlay.member_id)
        .where(BlendChallenge.kind == "explore_genre", BlendChallengePlay.finished_at.is_(None),
               BlendMember.status == "active", BlendMember.role != "viewer",
               or_(BlendChallenge.status == "open", BlendChallenge.id.in_([c.id for c in over])))
        .order_by(func.random())  # with more than one tick handles, everyone gets their turn
        .limit(tick.PER_STEP)
        .with_for_update(of=BlendChallengePlay, skip_locked=True)
    ).all()  # fmt: skip
    for play, challenge, member in rows:
        _note(play, challenge, _explored(db, challenge, member, play.started_at), now)
    db.flush()
    return len(over) + len(rows)


def _note(play: BlendChallengePlay, challenge: BlendChallenge, found: int | None, now: datetime) -> None:
    play.score, play.total = found or 0, int(challenge.config["target"])
    if play.score >= play.total:
        play.finished_at = now


# --- reading --------------------------------------------------------------------------------------------------------


def listing(
    db: Session, blend: Blend, viewer: User, granted: access.Access, *, status: str | None = None, limit: int = 50,
    after: tuple[datetime, uuid.UUID] | None = None,
) -> tuple[list[dict[str, Any]], tuple[datetime, uuid.UUID] | None]:  # fmt: skip
    """``(challenges, next)``, the latest first. What has lost all of its questions isn't in it."""
    query = select(BlendChallenge).where(BlendChallenge.blend_id == blend.id)
    if status is not None:
        run_out = BlendChallenge.closes_at.is_not(None) & (BlendChallenge.closes_at <= utcnow())
        over = or_(BlendChallenge.status == "closed", run_out)
        query = query.where(over if status == "closed" else ~over)
    if after is not None:
        query = query.where(tuple_(BlendChallenge.created_at, BlendChallenge.id) < after)
    rows = list(
        db.scalars(
            query.order_by(BlendChallenge.created_at.desc(), BlendChallenge.id.desc()).limit(limit + 1)
        )
    )
    more = len(rows) > limit
    rows = rows[:limit]
    people = naming.people(db, blend, viewer)
    return (
        _out(db, blend, viewer, granted, people, rows),
        (rows[-1].created_at, rows[-1].id) if more else None,
    )


def get(
    db: Session, blend: Blend, viewer: User, challenge_id: uuid.UUID, granted: access.Access | None = None, *,
    people: People | None = None,
) -> dict[str, Any]:  # fmt: skip
    """One challenge with everyone's results and, for a goal of all, the tracks that count."""
    challenge = _load(db, blend, challenge_id)
    if granted is None:
        member = access.member_of(db, blend.id, viewer)
        assert member is not None
        granted = access.access_of(blend, member, viewer.permission_codes)
    people = people or naming.people(db, blend, viewer)
    found = _out(db, blend, viewer, granted, people, [challenge])
    if not found:
        raise NotFound("This challenge doesn't exist.")
    out = found[0]
    tracks = None
    if challenge.kind == "like_together":
        rows = [items.EntryRow(key) for key in _liked_together(db, challenge)[:TRACKS_SHOWN]]
        resolved = items.resolve(db, viewer, blend, rows, people=people)
        tracks = {"items": [i.out() for i in resolved.items], "hidden": resolved.hidden}
    return {**out, "tracks": tracks}


def _out(
    db: Session, blend: Blend, viewer: User, granted: access.Access, people: People, rows: Sequence[BlendChallenge]
) -> list[dict[str, Any]]:  # fmt: skip
    asked = iter(
        challenge_questions.write(db, blend, viewer, people, [q for c in rows for q in c.questions or []])
    )
    written = {c.id: [next(asked) for _ in c.questions or []] for c in rows}
    attempts: dict[uuid.UUID, list[BlendChallengePlay]] = {c.id: [] for c in rows}
    for play in db.scalars(
        select(BlendChallengePlay).where(in_values(BlendChallengePlay.challenge_id, list(attempts)))
    ):
        attempts[play.challenge_id].append(play)
    about = challenge_questions.mentioned(people, "explore_genre")
    genres = numbers.genre_names(
        db, {uuid.UUID(str(c.config["genre_id"])) for c in rows if c.kind == "explore_genre"}
    )
    out = []
    for c in rows:
        questions = written[c.id]
        if c.kind in QUIZZES and all(q.gone for q in questions):
            continue
        goal = None
        if c.kind == "explore_genre":
            subject, genre = uuid.UUID(str(c.config["member_id"])), uuid.UUID(str(c.config["genre_id"]))
            if subject not in about or genre not in genres:
                continue
            goal = {"target": int(c.config["target"]), "progress": None, "reached": False,
                    "genre": {"id": str(genre), "name": genres[genre]},
                    "person": naming.attribution(people, subject)}  # fmt: skip
        elif c.kind == "like_together":
            done, target = len(_liked_together(db, c)), int(c.config["target"])
            goal = {
                "target": target,
                "progress": done,
                "reached": done >= target,
                "genre": None,
                "person": None,
            }
        out.append({
            "id": str(c.id), "kind": c.kind, "label": KINDS[c.kind].label, "description": KINDS[c.kind].description,
            "quiz": c.kind in QUIZZES, "status": "closed" if _closed(c) else "open",
            "created_at": utc_iso(c.created_at), "closes_at": utc_iso(c.closes_at),
            "created_by": naming.attribution(people, c.created_by_member_id),
            "can_manage": _manages(c, granted),
            "questions": sum(q.question is not None for q in questions) if c.kind in QUIZZES else None,
            "difficulty": c.config.get("difficulty"), "goal": goal,
            "mine": _mine(db, people, granted.member_id, c, questions, attempts[c.id]),
            "results": _results(people, c, questions, attempts[c.id]),
        })  # fmt: skip
    return out


def _counted(play: BlendChallengePlay, questions: Sequence[Asked]) -> tuple[int, int]:
    """``(right, answered)`` of an attempt, without questions that are gone."""
    given = [
        a
        for a in (play.state or {}).get("answers") or []
        if a["question"] < len(questions) and not questions[a["question"]].gone
    ]
    return sum(1 for a in given if a["correct"]), len(given)


def _mine(
    db: Session, people: People, member_id: uuid.UUID, challenge: BlendChallenge, questions: Sequence[Asked],
    attempts: Iterable[BlendChallengePlay],
) -> dict[str, Any] | None:  # fmt: skip
    """How far the viewer is (None: they aren't in it)."""
    play = next((p for p in attempts if p.member_id == member_id), None)
    if play is None:
        return None
    out: dict[str, Any] = {
        "started_at": utc_iso(play.started_at), "finished_at": utc_iso(play.finished_at), "correct": None,
        "answered": None, "score": None, "next_question": None, "progress": None,
    }  # fmt: skip
    if challenge.kind in QUIZZES:
        attempt = _Attempt(challenge, play, questions)
        upcoming = quiz.next_index(attempt.quiz)
        out["correct"], out["answered"] = _counted(play, questions)
        out["score"] = play.score
        out["next_question"] = upcoming if upcoming < len(questions) and not _closed(challenge) else None
    else:
        member = db.get(BlendMember, member_id)
        found = None
        if member is not None and play.finished_at is None and not _closed(challenge):
            found = _explored(db, challenge, member, play.started_at)  # their own plays, now
        elif {"history", "statistics", "genres"} <= people.present[member_id].sharing:
            found = play.score
        out["progress"] = found
    return out


def _results(
    people: People, challenge: BlendChallenge, questions: Sequence[Asked], attempts: Iterable[BlendChallengePlay]
) -> list[dict[str, Any]]:  # fmt: skip
    """The people who took part and can be named: only those who allow ``statistics`` (and what a goal is counted from),
    the best first. Somebody who isn't named isn't hinted at either, and viewers only see their own result."""
    needs = {"statistics", "history", "genres"} if challenge.kind == "explore_genre" else {"statistics"}
    by_member = {p.member_id: p for p in attempts}
    rows = []
    for person in people.named(by_member):
        if not person.you and (person.role == "viewer" or not person.sharing.issuperset(needs)):
            continue
        play = by_member[person.member_id]
        row: dict[str, Any] = {
            "person": naming.attribution(people, person.member_id), "finished": play.finished_at is not None,
            "correct": None, "answered": None, "progress": None,
        }  # fmt: skip
        if challenge.kind in QUIZZES:
            row["correct"], row["answered"] = _counted(play, questions)
            if not row["answered"]:
                continue
            rank = (-row["correct"] / row["answered"], -row["correct"])
        elif person.sharing.issuperset(needs):
            row["progress"] = play.score
            rank = (-float(play.score), 0)
        else:
            continue
        rows.append((rank, row["person"]["name"], row))
    rows.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in rows]


# --- when somebody withdraws ----------------------------------------------------------------------------------------------


def _may(members: Iterable[BlendMember], kind: str) -> set[uuid.UUID]:
    """Who still allows being in a question (or goal) of this kind. Unlike ``mentioned`` also people whose account is turned
    off: they're only left out while it is."""
    needs = ("attribution", "statistics", *challenge_questions.ABOUT[kind])
    return {m.id for m in members if not m.anonymous and config.Sharing.read(m.sharing).on(*needs)}


def settle(db: Session, blend: Blend) -> None:
    """Delete the questions and goals about people who don't allow them anymore, and quizzes without questions left."""
    challenges = db.scalars(select(BlendChallenge).where(BlendChallenge.blend_id == blend.id)).all()
    if not challenges:
        return
    members = db.scalars(
        select(BlendMember).where(
            BlendMember.blend_id == blend.id, BlendMember.status == "active", BlendMember.role != "viewer"
        )
    ).all()
    may = {kind: _may(members, kind) for kind in challenge_questions.ABOUT}

    def unwanted(q: Mapping[str, Any]) -> bool:
        if q["kind"] == "module" and not told.kept(q["about"], members).issuperset(q["about"]):
            return True
        return not may[q["kind"]].issuperset(_subjects([q]))

    for challenge in challenges:
        if challenge.kind == "explore_genre":
            if uuid.UUID(str(challenge.config["member_id"])) not in may["explore_genre"]:
                db.delete(challenge)
            continue
        _drop(db, challenge, unwanted)
    db.flush()


def _drop(db: Session, challenge: BlendChallenge, unwanted: Any) -> None:
    questions = [{"void": True} if q.get("void") or unwanted(q) else q for q in challenge.questions or []]
    if not questions or questions == challenge.questions:
        return
    if all(q.get("void") for q in questions):
        db.delete(challenge)
        return
    challenge.questions = questions
    challenge.subject_ids = sorted(_subjects(questions), key=str)


def history_deleted(db: Session, blend: Blend, member: BlendMember) -> None:
    """Somebody deleted their listening history: questions about how much they play go, with those a module wrote from what
    it was told about them, and so does what was counted for a goal (it's counted again from what is left)."""
    for challenge in db.scalars(
        select(BlendChallenge).where(BlendChallenge.blend_id == blend.id, BlendChallenge.kind.in_(QUIZZES))
    ).all():
        _drop(db, challenge, lambda q: q["kind"] in FROM_HISTORY and member.id in _subjects([q]))
    for play in db.scalars(
        select(BlendChallengePlay)
        .join(BlendChallenge, BlendChallenge.id == BlendChallengePlay.challenge_id)
        .where(BlendChallengePlay.member_id == member.id, BlendChallenge.kind == "explore_genre")
    ):
        play.score, play.finished_at = 0, None
    db.flush()
