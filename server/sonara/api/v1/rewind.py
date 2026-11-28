"""Sonara Rewind: stories, archive, playlists, quizzes, challenges and achievements (replaces Wrapped)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.models import RewindQuiz, User
from sonara.schemas.common import Schema
from sonara.services.rewind import collections, quiz, report

router = APIRouter(prefix="/rewind", tags=["rewind"])
Listener = Annotated[User, Depends(require("library.stream"))]
Tz = Annotated[str | None, Query(max_length=64)]
Difficulty = Literal["easy", "normal", "hard", "expert"]


class QuizIn(Schema):
    period: str | None = Field(
        default=None, max_length=32, description="A Rewind period; all time when omitted."
    )
    difficulty: Difficulty = "normal"
    count: int = Field(default=10, ge=3, le=20)
    time_bonus: bool = True


class AnswerIn(Schema):
    question: int = Field(ge=0, le=50)
    choice: int = Field(ge=0, le=10)
    elapsed_ms: int | None = Field(default=None, ge=0, le=3_600_000)


class FinishIn(Schema):
    leaderboard: bool = Field(default=False, description="Show your score on the challenge's leaderboard.")


class ChallengeIn(Schema):
    name: str = Field(default="Music challenge", min_length=1, max_length=100)
    difficulty: Difficulty = "normal"
    count: int = Field(default=10, ge=3, le=20)
    days: int = Field(default=14, ge=1, le=90)


class SaveIn(Schema):
    name: str | None = Field(default=None, max_length=200)


def _quiz_out(q: RewindQuiz) -> dict[str, Any]:
    return {"id": q.id, "period": q.period_key, "difficulty": q.difficulty, "challenge_id": q.challenge_id,
            "time_bonus": q.time_bonus, "questions": [quiz.public(x) for x in q.questions], "answers": q.answers,
            "score": q.score, "correct": q.correct, "streak": q.streak, "finished_at": q.finished_at}  # fmt: skip


@router.get("/periods")
def periods(db: DB, user: Listener, tz: Tz = None) -> dict[str, Any]:
    return report.periods(db, user, tz)


@router.get("/archive")
def archive(db: DB, user: Listener) -> dict[str, Any]:
    return {"items": report.archive(db, user)}


@router.get("/achievements")
def achievements(db: DB, user: Listener) -> dict[str, Any]:
    return {"items": quiz.achievements(db, user), "high_scores": quiz.high_scores(db, user)}


@router.post("/quizzes", status_code=status.HTTP_201_CREATED)
def start_quiz(body: QuizIn, db: DB, user: Listener) -> dict[str, Any]:
    key = body.period or "all"
    _, p = report.parse(db, user, key, report.user_zone(user))
    q = quiz.start(db, user, p=p, period_key=key, difficulty=body.difficulty, count=body.count,
                   time_bonus=body.time_bonus)  # fmt: skip
    return _quiz_out(q)


@router.get("/quizzes/{quiz_id}")
def get_quiz(quiz_id: uuid.UUID, db: DB, user: Listener) -> dict[str, Any]:
    return _quiz_out(quiz.get_quiz(db, user, quiz_id))


@router.post("/quizzes/{quiz_id}/answers")
def answer(quiz_id: uuid.UUID, body: AnswerIn, db: DB, user: Listener) -> dict[str, Any]:
    return quiz.answer(db, quiz.get_quiz(db, user, quiz_id), body.question, body.choice, body.elapsed_ms)


@router.post("/quizzes/{quiz_id}/finish")
def finish(quiz_id: uuid.UUID, body: FinishIn, db: DB, user: Listener) -> dict[str, Any]:
    return quiz.finish(db, user, quiz.get_quiz(db, user, quiz_id), leaderboard=body.leaderboard)


@router.post("/challenges", status_code=status.HTTP_201_CREATED)
def create_challenge(body: ChallengeIn, db: DB, user: Listener) -> dict[str, Any]:
    c = quiz.create_challenge(
        db, user, name=body.name, difficulty=body.difficulty, count=body.count, days=body.days
    )
    return {"code": c.code, "name": c.name, "difficulty": c.difficulty, "questions": len(c.questions),
            "expires_at": c.expires_at}  # fmt: skip


@router.get("/challenges/{code}")
def get_challenge(code: str, db: DB, _: Listener) -> dict[str, Any]:
    c = quiz.get_challenge(db, code)
    return {"code": c.code, "name": c.name, "difficulty": c.difficulty, "questions": len(c.questions),
            "expires_at": c.expires_at}  # fmt: skip


@router.post("/challenges/{code}/quiz", status_code=status.HTTP_201_CREATED)
def take_challenge(code: str, db: DB, user: Listener) -> dict[str, Any]:
    from sonara.core.errors import Conflict
    from sonara.core.timeutil import utcnow

    c = quiz.get_challenge(db, code)
    if c.expires_at is not None and c.expires_at < utcnow():
        raise Conflict("This challenge has ended.")
    q = quiz.start(db, user, p=None, period_key=None, difficulty=c.difficulty, count=len(c.questions),
                   time_bonus=True, challenge=c)  # fmt: skip
    return _quiz_out(q)


@router.get("/challenges/{code}/leaderboard")
def challenge_leaderboard(code: str, db: DB, user: Listener) -> dict[str, Any]:
    return {"items": quiz.leaderboard(db, user, quiz.get_challenge(db, code))}


@router.get("/{period}")
def get_rewind(period: str, db: DB, user: Listener, tz: Tz = None) -> dict[str, Any]:
    """The Rewind for a period. Finished weeks, months, quarters and years are stored and stay the same."""
    return report.get(db, user, period, tz=tz)


@router.post("/{period}/regenerate")
def regenerate(period: str, db: DB, user: Listener, tz: Tz = None) -> dict[str, Any]:
    return report.get(db, user, period, tz=tz, regenerate=True)


@router.get("/{period}/playlists")
def playlists(period: str, db: DB, user: Listener, tz: Tz = None) -> dict[str, Any]:
    kind, p = report.parse(db, user, period, report.user_zone(user, tz))
    return {"items": collections.listing(db, user, kind, p)}


@router.post("/{period}/playlists/{key}", status_code=status.HTTP_201_CREATED)
def save_playlist(period: str, key: str, body: SaveIn, db: DB, user: Annotated[User, Depends(require("playlists.create"))],
                  tz: Tz = None) -> dict[str, Any]:  # fmt: skip
    kind, p = report.parse(db, user, period, report.user_zone(user, tz))
    playlist = collections.save(db, user, kind, p, key, body.name)
    return {"playlist_id": playlist.id, "name": playlist.name}
