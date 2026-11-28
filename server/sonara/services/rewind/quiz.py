"""Rewind quizzes and challenges.

Questions come from the user's own listening (personal quizzes) or from the library alone (shared challenges).
Every question has exactly one right answer, checked when it is generated: distractors never share the
answer's title, artist, album, year, genre or play count. Answers stay on the server and are revealed one at a
time after the user answers. Audio questions play a short clip of a local track through the normal stream.
"""

from __future__ import annotations

import math
import random
import secrets
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Genre,
    ListeningEvent,
    RewindAchievement,
    RewindChallenge,
    RewindQuiz,
    Track,
    TrackArtist,
    TrackGenre,
    User,
)
from sonara.services import statistics as stats
from sonara.services.library.catalog import role_ids
from sonara.services.library.text import fold
from sonara.services.matching import core_title
from sonara.services.rewind.report import _counted

CLIP_S = {"easy": 15, "normal": 10, "hard": 5, "expert": 3}
MULTIPLIER = {"easy": 1.0, "normal": 1.5, "hard": 2.0, "expert": 3.0}
PERSONAL_TYPES = ("guess_song", "guess_artist", "album_cover", "most_played", "listening_time", "timeline",
                  "release_year", "genre_challenge", "reverse_rewind")  # fmt: skip
LIBRARY_TYPES = ("guess_song", "guess_artist", "album_cover", "release_year", "genre_challenge")
ACHIEVEMENTS = {
    "first_quiz": "First quiz finished",
    "perfect_round": "A perfect round (5+ questions)",
    "streak_5": "Five right answers in a row",
    "expert_clear": "80% or better on Expert",
    "regular": "Ten quizzes finished",
    "challenger": "Took part in a challenge",
}


# --- material -----------------------------------------------------------------------------------------------------


class _Pool:
    """Tracks a quiz can use, with what makes their answers unambiguous."""

    def __init__(
        self, db: Session, user: User, p: stats.Period | None, difficulty: str, rng: random.Random
    ) -> None:
        self.db, self.user, self.p, self.difficulty, self.rng = db, user, p, difficulty, rng
        self.plays: dict[uuid.UUID, int] = {}
        if p is not None:
            rows = db.execute(select(ListeningEvent.track_id, func.count()).where(*_counted(user, p),
                              ListeningEvent.track_id.is_not(None)).group_by(ListeningEvent.track_id)).all()  # fmt: skip
            self.plays = {r[0]: int(r[1]) for r in rows if r[0] is not None}
        library = list(
            db.scalars(select(Track.id).where(Track.available.is_(True)).order_by(func.random()).limit(400))
        )
        self.library = library
        ranked = sorted(self.plays, key=lambda t: -self.plays[t])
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

    def track(self, track_id: uuid.UUID) -> Track | None:
        if track_id not in self._tracks:
            self._tracks[track_id] = self.db.get(Track, track_id)
        return self._tracks[track_id]

    def artist_names(self, track: Track) -> list[str]:
        ids = role_ids(track, "primary")
        names = (
            dict(self.db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all())
            if ids
            else {}
        )
        return [names[i] for i in ids if i in names]

    def label(self, track: Track) -> str:
        names = self.artist_names(track)
        return f"{track.title} — {', '.join(names)}" if names else track.title

    def pick(self, candidates: list[uuid.UUID]) -> uuid.UUID | None:
        return self.rng.choice(candidates) if candidates else None

    def distractor_ids(self, exclude: set[uuid.UUID]) -> list[uuid.UUID]:
        pool = [t for t in (list(self.plays) + self.library) if t not in exclude]
        if self.difficulty in ("hard", "expert") and self.p is not None:
            pool = sorted(pool, key=lambda t: self.plays.get(t, 0))  # obscure tracks look alike
        else:
            self.rng.shuffle(pool)
        return list(dict.fromkeys(pool))


def _song_key(track: Track) -> str:
    return fold(core_title(track.title) or track.title)


def _choices(
    rng: random.Random, answer: dict[str, Any], others: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    choices = [answer, *others[:3]]
    rng.shuffle(choices)
    return choices, choices.index(answer)


def _clip(track: Track, difficulty: str, rng: random.Random) -> dict[str, Any] | None:
    duration = (track.duration_ms or 0) / 1000
    clip = CLIP_S[difficulty]
    if duration < clip + 5:
        return None
    start = rng.uniform(duration * 0.2, max(duration * 0.2, min(duration * 0.6, duration - clip)))
    return {"track_id": str(track.id), "start_s": round(start, 1), "duration_s": clip}


# --- question types -----------------------------------------------------------------------------------------------


def q_guess_song(pool: _Pool) -> dict[str, Any] | None:
    for target_id in pool.rng.sample(pool.targets, min(len(pool.targets), 12)):
        target = pool.track(target_id)
        if (
            target is None
            or not target.available
            or (clip := _clip(target, pool.difficulty, pool.rng)) is None
        ):
            continue
        seen, others = {_song_key(target)}, []
        for other_id in pool.distractor_ids({target_id}):
            other = pool.track(other_id)
            if other is None or _song_key(other) in seen:
                continue
            seen.add(_song_key(other))
            others.append({"label": pool.label(other), "track_id": str(other.id)})
            if len(others) == 3:
                break
        if len(others) < 3:
            return None
        choices, answer = _choices(
            pool.rng, {"label": pool.label(target), "track_id": str(target.id)}, others
        )
        return {"type": "guess_song", "prompt": "Which song is this?", "media": {"clip": clip}, "choices": choices,
                "answer": answer, "explanation": f"It was {pool.label(target)}."}  # fmt: skip
    return None


def q_guess_artist(pool: _Pool) -> dict[str, Any] | None:
    for target_id in pool.rng.sample(pool.targets, min(len(pool.targets), 12)):
        target = pool.track(target_id)
        if target is None or not (names := pool.artist_names(target)):
            continue
        answer_name = ", ".join(names)
        # Artists who also have a song with this title would make a second right answer.
        same_title = set(pool.db.scalars(
            select(TrackArtist.artist_id).join(Track, Track.id == TrackArtist.track_id)
            .where(Track.title_normalized == target.title_normalized, TrackArtist.role == "primary")
        ))  # fmt: skip
        seen, others = {fold(answer_name)}, []
        for other_id in pool.distractor_ids({target_id}):
            other = pool.track(other_id)
            if other is None:
                continue
            ids = role_ids(other, "primary")
            label = ", ".join(pool.artist_names(other))
            if not label or fold(label) in seen or set(ids) & same_title:
                continue
            seen.add(fold(label))
            others.append({"label": label})
            if len(others) == 3:
                break
        if len(others) < 3:
            return None
        clip = _clip(target, pool.difficulty, pool.rng) if target.available else None
        choices, answer = _choices(pool.rng, {"label": answer_name}, others)
        return {"type": "guess_artist", "prompt": f"Who performs “{target.title}”?",
                "media": {"clip": clip} if clip else {}, "choices": choices, "answer": answer,
                "explanation": f"“{target.title}” is by {answer_name}."}  # fmt: skip
    return None


def q_album_cover(pool: _Pool) -> dict[str, Any] | None:
    album_ids = []
    for track_id in pool.targets[:200]:
        track = pool.track(track_id)
        if track is not None and track.album_id:
            album_ids.append(track.album_id)
    albums = list(
        pool.db.scalars(select(Album).where(Album.id.in_(set(album_ids)), Album.artwork_id.is_not(None)))
    )
    if not albums:
        return None
    target = pool.rng.choice(albums)
    others_q = pool.db.scalars(select(Album).where(Album.id != target.id).order_by(func.random()).limit(30))
    seen, others = {fold(target.title)}, []
    for other in others_q:
        if fold(other.title) in seen:
            continue
        seen.add(fold(other.title))
        others.append({"label": other.title, "album_id": str(other.id)})
        if len(others) == 3:
            break
    if len(others) < 3:
        return None
    choices, answer = _choices(pool.rng, {"label": target.title, "album_id": str(target.id)}, others)
    return {"type": "album_cover", "prompt": "Which album has this cover?", "media": {"artwork_id": str(target.artwork_id)},
            "choices": choices, "answer": answer, "explanation": f"That's the cover of “{target.title}”."}  # fmt: skip


def q_most_played(pool: _Pool) -> dict[str, Any] | None:
    by_count: dict[int, uuid.UUID] = {}
    for track_id, plays in sorted(pool.plays.items(), key=lambda kv: -kv[1]):
        by_count.setdefault(plays, track_id)  # one track per distinct count: no ties
    counts = sorted(by_count, reverse=True)
    if len(counts) < 4:
        return None
    picked = (
        [counts[0], *pool.rng.sample(counts[1:], 3)]
        if pool.difficulty != "easy"
        else counts[:1] + counts[-3:]
    )
    tracks = [t for t in (pool.track(by_count[c]) for c in picked) if t is not None]
    if len(tracks) != len(picked):
        return None
    answer_item = {"label": pool.label(tracks[0]), "track_id": str(tracks[0].id)}
    others = [{"label": pool.label(t), "track_id": str(t.id)} for t in tracks[1:]]
    choices, answer = _choices(pool.rng, answer_item, others)
    return {"type": "most_played", "prompt": "Which of these did you play most?", "media": {}, "choices": choices,
            "answer": answer, "explanation": f"You played it {picked[0]} times."}  # fmt: skip


def q_listening_time(pool: _Pool) -> dict[str, Any] | None:
    if pool.p is None:
        return None
    hours = stats.totals(pool.db, pool.user, pool.p)["listening_ms"] / 3_600_000
    if hours < 1:
        return None
    width = max(1, round(hours * 0.3))
    slot = pool.rng.randrange(4)
    low = max(0, int(hours) - slot * width - width // 2)
    ranges = [(low + i * width, low + (i + 1) * width) for i in range(4)]
    answer = next(i for i, (a, b) in enumerate(ranges) if a <= hours < b)
    choices = [{"label": f"{a} to {b} hours"} for a, b in ranges]
    return {"type": "listening_time", "prompt": "How long did you listen in this period?", "media": {},
            "choices": choices, "answer": answer, "explanation": f"You listened for {hours:.1f} hours."}  # fmt: skip


def q_timeline(pool: _Pool) -> dict[str, Any] | None:
    if pool.p is None:
        return None
    rows = pool.db.execute(
        select(Artist.id, Artist.name, func.min(ListeningEvent.started_at))
        .join(TrackArtist, TrackArtist.artist_id == Artist.id)
        .join(ListeningEvent, ListeningEvent.track_id == TrackArtist.track_id)
        .where(
            ListeningEvent.user_id == pool.user.id,
            ListeningEvent.counted.is_(True),
            TrackArtist.role == "primary",
        )
        .group_by(Artist.id, Artist.name)
    ).all()
    firsts: dict[tuple[uuid.UUID, str], Any] = {}
    for artist_id, name, first in rows:
        if first not in firsts.values():
            firsts[(artist_id, name)] = first
    if len(firsts) < 4:
        return None
    picked = pool.rng.sample(list(firsts), 4)
    earliest = min(picked, key=lambda k: firsts[k])
    choices = [{"label": name, "artist_id": str(artist_id)} for artist_id, name in picked]
    return {"type": "timeline", "prompt": "Which of these artists did you discover first?", "media": {},
            "choices": choices, "answer": picked.index(earliest),
            "explanation": f"You first played {earliest[1]} on {firsts[earliest].date().isoformat()}."}  # fmt: skip


def q_release_year(pool: _Pool) -> dict[str, Any] | None:
    for target_id in pool.rng.sample(pool.targets, min(len(pool.targets), 20)):
        target = pool.track(target_id)
        if target is None or not target.release_year:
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
        others = [
            {"label": g.name} for g in pool.rng.sample([g for g in genres if g.id != answer_genre.id], 3)
        ]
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


def q_reverse_rewind(pool: _Pool) -> dict[str, Any] | None:
    by_count: dict[int, list[uuid.UUID]] = {}
    for track_id, plays in pool.plays.items():
        by_count.setdefault(plays, []).append(track_id)
    unique = {c: ids[0] for c, ids in by_count.items() if len(ids) == 1 and c >= 2}
    if len(unique) < 1 or len(by_count) < 4:
        return None
    count = pool.rng.choice(list(unique))
    target = pool.track(unique[count])
    others_ids = [ids[0] for c, ids in by_count.items() if c != count]
    pool.rng.shuffle(others_ids)
    if target is None or len(others_ids) < 3:
        return None
    others = [
        {"label": pool.label(t), "track_id": str(t.id)} for t in (pool.track(i) for i in others_ids[:3]) if t
    ]
    if len(others) < 3:
        return None
    choices, answer = _choices(pool.rng, {"label": pool.label(target), "track_id": str(target.id)}, others)
    return {"type": "reverse_rewind", "prompt": f"You played this {count} times. Which song is it?", "media": {},
            "choices": choices, "answer": answer, "explanation": f"{pool.label(target)}: {count} plays."}  # fmt: skip


GENERATORS = {
    "guess_song": q_guess_song, "guess_artist": q_guess_artist, "album_cover": q_album_cover,
    "most_played": q_most_played, "listening_time": q_listening_time, "timeline": q_timeline,
    "release_year": q_release_year, "genre_challenge": q_genre_challenge, "reverse_rewind": q_reverse_rewind,
}  # fmt: skip


def generate(db: Session, user: User, p: stats.Period | None, difficulty: str, count: int,
             types: tuple[str, ...], *, seed: int | None = None) -> list[dict[str, Any]]:  # fmt: skip
    rng = random.Random(seed if seed is not None else secrets.randbits(64))  # noqa: S311 - quiz shuffling, not security
    pool = _Pool(db, user, p, difficulty, rng)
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


def public(question: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in question.items() if k not in ("answer", "explanation")}


def start(db: Session, user: User, *, p: stats.Period | None, period_key: str | None, difficulty: str, count: int,
          time_bonus: bool, challenge: RewindChallenge | None = None) -> RewindQuiz:  # fmt: skip
    if challenge is not None:
        questions = challenge.questions
        difficulty = challenge.difficulty
    else:
        questions = generate(db, user, p, difficulty, count, PERSONAL_TYPES)
    if len(questions) < 3:
        raise ValidationFailed({"period": ["not enough listening or music for a quiz yet"]})
    quiz = RewindQuiz(user_id=user.id, period_key=period_key, difficulty=difficulty, questions=questions,
                      time_bonus=time_bonus, challenge_id=challenge.id if challenge else None)  # fmt: skip
    db.add(quiz)
    db.flush()
    return quiz


def get_quiz(db: Session, user: User, quiz_id: uuid.UUID) -> RewindQuiz:
    quiz = db.get(RewindQuiz, quiz_id)
    if quiz is None or quiz.user_id != user.id:
        raise NotFound("Quiz not found.")
    return quiz


def answer(db: Session, quiz: RewindQuiz, index: int, choice: int, elapsed_ms: int | None) -> dict[str, Any]:
    if quiz.finished_at is not None:
        raise Conflict("This quiz is finished.")
    if not 0 <= index < len(quiz.questions):
        raise ValidationFailed({"question": ["no such question"]})
    if any(a["question"] == index for a in quiz.answers):
        raise Conflict("That question was already answered.")
    question = quiz.questions[index]
    if not 0 <= choice < len(question["choices"]):
        raise ValidationFailed({"choice": ["no such choice"]})
    correct = choice == question["answer"]
    points = 0
    if correct:
        quiz.streak += 1
        quiz.best_streak = max(quiz.best_streak, quiz.streak)
        quiz.correct += 1
        bonus = 1.0 + min(0.5, 0.1 * (quiz.streak - 1))
        if quiz.time_bonus and elapsed_ms is not None:
            bonus += max(0.0, 0.5 * (1 - elapsed_ms / 10_000))  # up to +50% for answering within 10 seconds
        points = round(100 * MULTIPLIER[quiz.difficulty] * bonus)
        quiz.score += points
    else:
        quiz.streak = 0
    quiz.answers = [*quiz.answers, {"question": index, "choice": choice, "correct": correct, "points": points,
                                    "elapsed_ms": elapsed_ms}]  # fmt: skip
    db.flush()
    return {"correct": correct, "correct_choice": question["answer"], "explanation": question.get("explanation"),
            "points": points, "score": quiz.score, "streak": quiz.streak}  # fmt: skip


def finish(db: Session, user: User, quiz: RewindQuiz, *, leaderboard: bool) -> dict[str, Any]:
    if quiz.finished_at is not None:
        raise Conflict("This quiz is already finished.")
    quiz.finished_at = utcnow()
    quiz.on_leaderboard = leaderboard and quiz.challenge_id is not None
    db.flush()
    total = len(quiz.questions)
    accuracy = round(quiz.correct / total, 4) if total else 0.0
    best = db.scalar(select(func.max(RewindQuiz.score)).where(RewindQuiz.user_id == user.id,
                     RewindQuiz.difficulty == quiz.difficulty, RewindQuiz.finished_at.is_not(None),
                     RewindQuiz.id != quiz.id)) or 0  # fmt: skip
    finished_count = db.scalar(select(func.count()).select_from(RewindQuiz).where(
        RewindQuiz.user_id == user.id, RewindQuiz.finished_at.is_not(None))) or 0  # fmt: skip
    earned = []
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
    return {"score": quiz.score, "correct": quiz.correct, "questions": total, "accuracy": accuracy,
            "best_streak": quiz.best_streak, "high_score": max(best, quiz.score), "new_high_score": quiz.score > best,
            "achievements": earned}  # fmt: skip


def achievements(db: Session, user: User) -> list[dict[str, Any]]:
    earned = {
        a.code: a for a in db.scalars(select(RewindAchievement).where(RewindAchievement.user_id == user.id))
    }
    return [{"code": code, "name": name, "earned_at": earned[code].earned_at if code in earned else None}
            for code, name in ACHIEVEMENTS.items()]  # fmt: skip


def high_scores(db: Session, user: User) -> dict[str, int]:
    rows = db.execute(select(RewindQuiz.difficulty, func.max(RewindQuiz.score))
                      .where(RewindQuiz.user_id == user.id, RewindQuiz.finished_at.is_not(None))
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


def leaderboard(db: Session, user: User, challenge: RewindChallenge) -> list[dict[str, Any]]:
    """Participants who chose to be listed. Only people who took the challenge can see it."""
    took = db.scalar(select(RewindQuiz.id).where(RewindQuiz.challenge_id == challenge.id, RewindQuiz.user_id == user.id,
                                                 RewindQuiz.finished_at.is_not(None)).limit(1))  # fmt: skip
    if took is None and challenge.created_by_id != user.id:
        raise NotFound("Take the challenge to see its leaderboard.")
    rows = db.execute(
        select(User.display_name, User.username, func.max(RewindQuiz.score), func.max(RewindQuiz.correct))
        .join(User, User.id == RewindQuiz.user_id)
        .where(RewindQuiz.challenge_id == challenge.id, RewindQuiz.on_leaderboard.is_(True),
               RewindQuiz.finished_at.is_not(None))
        .group_by(User.id, User.display_name, User.username)
        .order_by(func.max(RewindQuiz.score).desc())
    ).all()  # fmt: skip
    total = len(challenge.questions)
    return [{"rank": i + 1, "name": display or "Listener", "score": int(score), "correct": int(correct),
             "questions": total} for i, (display, _username, score, correct) in enumerate(rows)]  # fmt: skip
