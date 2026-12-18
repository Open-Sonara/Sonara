"""Sonara Rewind: stories, archive, playlists, quizzes, challenges and achievements (replaces Wrapped)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status
from fastapi import Path as PathParam
from fastapi.responses import FileResponse
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.models import RewindChallenge, RewindQuiz, User
from sonara.schemas.common import Schema
from sonara.services.rewind import clips, collections, quiz, report, scopes

router = APIRouter(prefix="/rewind", tags=["rewind"])
Listener = Annotated[User, Depends(require("library.stream"))]
Tz = Annotated[str | None, Query(max_length=64)]
ScopeKey = Annotated[
    str | None, Query(max_length=64, description="`artist:<id>` or `genre:<id>`; everything when omitted.")
]
Difficulty = Literal["easy", "normal", "hard", "expert"]
Quality = Annotated[Literal["original", "high", "standard", "data_saver", "custom"] | None, Query()]
Formats = Annotated[str | None, Query(max_length=100, pattern=r"^[a-z0-9_,]+$")]
QuestionIndex = Annotated[int, PathParam(ge=0, le=50)]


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
    elapsed_ms: int | None = Field(
        default=None, ge=0, le=3_600_000, description="Ignored: the server times each question itself."
    )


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
    """A quiz without its questions: they are fetched one at a time (``GET …/questions/{n}``)."""
    return {"id": q.id, "period": q.period_key, "difficulty": q.difficulty, "challenge_id": q.challenge_id,
            "time_bonus": q.time_bonus, "practice": q.practice, "question_count": len(q.questions),
            "next_question": quiz.next_index(q), "answers": q.answers, "score": q.score, "correct": q.correct,
            "streak": q.streak, "finished_at": q.finished_at}  # fmt: skip


def _challenge_out(db: DB, user: User, c: RewindChallenge) -> dict[str, Any]:
    return {"code": c.code, "name": c.name, "difficulty": c.difficulty, "questions": len(c.questions),
            "expires_at": c.expires_at, "attempt": quiz.my_attempt(db, user, c)}  # fmt: skip


@router.get("/periods")
def periods(db: DB, user: Listener, tz: Tz = None) -> dict[str, Any]:
    return report.periods(db, user, tz)


@router.get("/archive")
def archive(db: DB, user: Listener, scoped: bool = False) -> dict[str, Any]:
    """Your stored Rewinds; with ``scoped`` those of one artist or genre instead."""
    return {"items": report.archive(db, user, scoped=scoped)}


@router.get("/achievements")
def achievements(db: DB, user: Listener) -> dict[str, Any]:
    return {"items": quiz.achievements(db, user), "high_scores": quiz.high_scores(db, user)}


@router.post("/quizzes", status_code=status.HTTP_201_CREATED)
def start_quiz(body: QuizIn, db: DB, user: Listener) -> dict[str, Any]:
    key = body.period or "all"
    _, p = report.parse(db, user, key, report.user_zone(db, user))
    q = quiz.start(db, user, p=p, period_key=key, difficulty=body.difficulty, count=body.count,
                   time_bonus=body.time_bonus)  # fmt: skip
    return _quiz_out(q)


@router.get("/quizzes/{quiz_id}")
def get_quiz(quiz_id: uuid.UUID, db: DB, user: Listener) -> dict[str, Any]:
    return _quiz_out(quiz.get_quiz(db, user, quiz_id))


@router.get("/quizzes/{quiz_id}/questions/{index}")
def get_question(quiz_id: uuid.UUID, index: QuestionIndex, db: DB, user: Listener) -> dict[str, Any]:
    """One question (the next one starts its clock the first time it is served); never a later one."""
    return quiz.serve(db, quiz.get_quiz(db, user, quiz_id), index)


@router.get(
    "/quizzes/{quiz_id}/questions/{index}/clip",
    response_class=FileResponse,
    responses={200: {"content": {"audio/*": {}}}, 206: {"description": "Partial content"}},
)
def question_clip(
    quiz_id: uuid.UUID,
    index: QuestionIndex,
    db: DB,
    user: Listener,
    quality: Quality = None,
    bitrate: Annotated[int | None, Query(ge=32, le=512)] = None,
    formats: Formats = None,
    device_id: uuid.UUID | None = None,
) -> FileResponse:
    """The question's clip: only its seconds, without tags, in a codec the client can play (``formats``)."""
    accept = {f.strip().lower() for f in formats.split(",") if f.strip()} if formats else None
    path, media_type = clips.clip_file(db, user, quiz.get_quiz(db, user, quiz_id), index, quality=quality,
                                       bitrate=bitrate, accept=accept, device_id=device_id)  # fmt: skip
    return FileResponse(path, media_type=media_type, content_disposition_type="inline",
                        headers={"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"})  # fmt: skip


@router.get("/quizzes/{quiz_id}/questions/{index}/cover", response_class=FileResponse)
def question_cover(
    quiz_id: uuid.UUID,
    index: QuestionIndex,
    db: DB,
    user: Listener,
    size: Annotated[int | None, Query(ge=16, le=1024)] = None,
) -> FileResponse:
    path, media_type = clips.cover_file(db, quiz.get_quiz(db, user, quiz_id), index, size)
    return FileResponse(path, media_type=media_type, content_disposition_type="inline",
                        headers={"Cache-Control": "private, max-age=3600"})  # fmt: skip


@router.post("/quizzes/{quiz_id}/answers")
def answer(quiz_id: uuid.UUID, body: AnswerIn, db: DB, user: Listener) -> dict[str, Any]:
    return quiz.answer(db, quiz.get_quiz(db, user, quiz_id), body.question, body.choice)


@router.post("/quizzes/{quiz_id}/finish")
def finish(quiz_id: uuid.UUID, body: FinishIn, db: DB, user: Listener) -> dict[str, Any]:
    return quiz.finish(db, user, quiz.get_quiz(db, user, quiz_id), leaderboard=body.leaderboard)


@router.post("/challenges", status_code=status.HTTP_201_CREATED)
def create_challenge(body: ChallengeIn, db: DB, user: Listener) -> dict[str, Any]:
    c = quiz.create_challenge(
        db, user, name=body.name, difficulty=body.difficulty, count=body.count, days=body.days
    )
    return _challenge_out(db, user, c)


@router.get("/challenges/{code}")
def get_challenge(code: str, db: DB, user: Listener) -> dict[str, Any]:
    return _challenge_out(db, user, quiz.get_challenge(db, code))


@router.post("/challenges/{code}/quiz", status_code=status.HTTP_201_CREATED)
def take_challenge(code: str, db: DB, user: Listener) -> dict[str, Any]:
    """Your attempt: an unfinished one is resumed; after your first attempt, new ones are practice."""
    return _quiz_out(quiz.take_challenge(db, user, quiz.get_challenge(db, code)))


@router.get("/challenges/{code}/leaderboard")
def challenge_leaderboard(code: str, db: DB, user: Listener) -> dict[str, Any]:
    return {"items": quiz.leaderboard(db, user, quiz.get_challenge(db, code))}


@router.get("/{period}")
def get_rewind(period: str, db: DB, user: Listener, tz: Tz = None, scope: ScopeKey = None) -> dict[str, Any]:
    """The Rewind for a period. Finished weeks, months, quarters and years are stored and stay the same. ``scope``:
    the Rewind of one artist or genre only."""
    return report.get(db, user, period, tz=tz, scope=scopes.find(db, scope))


@router.post("/{period}/regenerate")
def regenerate(period: str, db: DB, user: Listener, tz: Tz = None, scope: ScopeKey = None) -> dict[str, Any]:
    """Rebuild a stored report (and its frozen playlists) from the history and library as they are now."""
    return report.get(db, user, period, tz=tz, regenerate=True, scope=scopes.find(db, scope))


@router.get("/{period}/playlists")
def playlists(period: str, db: DB, user: Listener, tz: Tz = None) -> dict[str, Any]:
    """Frozen with a stored report (minus tracks that are gone); built live for running periods."""
    kind, p = report.parse(db, user, period, report.user_zone(db, user, tz))
    return collections.listing(db, user, kind, p)


@router.post("/{period}/playlists/{key}", status_code=status.HTTP_201_CREATED)
def save_playlist(period: str, key: str, body: SaveIn, db: DB, user: Annotated[User, Depends(require("playlists.create"))],
                  tz: Tz = None) -> dict[str, Any]:  # fmt: skip
    kind, p = report.parse(db, user, period, report.user_zone(db, user, tz))
    playlist = collections.save(db, user, kind, p, key, body.name)
    return {"playlist_id": playlist.id, "name": playlist.name}
