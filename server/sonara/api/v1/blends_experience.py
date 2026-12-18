"""Sonara Blend (Phase 42), statistics, history and recaps (builder BX): ``/blends/{id}/statistics``, ``/influence``, ``/history``,
``/history/at``, ``/history/reconstruct``, ``/recaps...`` and ``/challenges...``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import Path, Query, Response, status
from fastapi.responses import FileResponse

from sonara.api.blend_common import (
    DEFAULT,
    BlendUser,
    Cursor,
    Limit,
    accepted,
    blends_router,
    job_out,
    refuse_demo,
    time_cursor,
)
from sonara.api.deps import DB, Limiter
from sonara.api.v1.rewind import Formats, Quality
from sonara.core.errors import BadRequest, BlendArchived, Forbidden
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.ratelimit import Limit as RateLimit
from sonara.models import Blend, User
from sonara.schemas.blend import BlendJobAccepted
from sonara.schemas.blend_experience import AnswerIn, ChallengeIn, ReconstructIn
from sonara.services.blend import (
    access,
    challenges,
    config,
    evolution,
    history,
    influence,
    naming,
    period,
    recaps,
    reconstruct,
    statistics,
)

router = blends_router()

Certainty = Literal["confirmed", "inferred"]
Question = Annotated[int, Path(ge=0, le=100)]


def _participant(db: DB, user: User, blend_id: uuid.UUID) -> tuple[Blend, access.Access]:
    """For what participants start together (the need ``take_part``: not viewers, nothing about them is used), and
    only while the Blend is open. The Blend's row is locked."""
    blend, granted = access.get_blend(db, user, blend_id, lock=True)
    if not access.allowed(granted.role, "take_part", config.load(blend).permissions):
        raise Forbidden(
            "Viewers listen along. Ask the owner to make you a participant.",
            details={"need": "take_part", "role": granted.role},
        )
    if not granted.take_part:  # only the Blend's status keeps them from it
        raise BlendArchived("This Blend is archived. Restore it to make changes.", details={"status": blend.status})  # fmt: skip
    return blend, granted


# --- statistics, influence, history ----------------------------------------------------------------------------------


@router.get("/{blend_id}/statistics")
def blend_statistics(
    blend_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    period_key: Annotated[str, Query(alias="period", max_length=20)] = "all",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    """What was played from the Blend and what each person has to do with it, for all time, a year (``2027``), a month
    (``2027-01``) or the last days (``30d``)."""
    blend, _ = access.get_blend(db, user, blend_id)
    return statistics.of_blend(db, blend, user, period.parse(blend, period_key), limit=limit)


def _influence_cursor(cursor: str | None) -> influence.Cursor | None:
    if not cursor:
        return None
    day, row_id = decode_cursor(cursor, 2)
    try:
        return date.fromisoformat(str(day)), uuid.UUID(str(row_id))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


@router.get("/{blend_id}/influence")
def blend_influence(
    blend_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    certainty: Certainty | None = None,
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """What people found through each other: what is certain and what may be, apart. Without ``certainty`` the first
    page of both and how much came through each person; with it the list to page through."""
    blend, _ = access.get_blend(db, user, blend_id)
    people = naming.people(db, blend, user)

    def page(kind: str, after: influence.Cursor | None) -> dict[str, Any]:
        found, hidden, following = influence.listing(
            db, blend, user, kind, people=people, limit=limit, after=after
        )
        return {
            "items": found,
            "hidden": hidden,
            "next_cursor": encode_cursor([following[0].isoformat(), str(following[1])])
            if following
            else None,
        }

    if certainty is not None:
        return page(certainty, _influence_cursor(cursor))
    return {
        "confirmed": page("confirmed", None),
        "inferred": page("inferred", None),
        "contributions": influence.contributions(db, blend, user, people=people),
    }


@router.get("/{blend_id}/history")
def blend_history(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """How the Blend has changed since it was made, and what can be reconstructed from before."""
    blend, _ = access.get_blend(db, user, blend_id)
    return {
        **evolution.history(db, blend, user),
        "reconstruct": {
            "focuses": [label.out(code) for code, label in reconstruct.FOCUSES.items()],
            "note": reconstruct.NOTE,
        },
    }


@router.get("/{blend_id}/history/at")
def blend_history_at(blend_id: uuid.UUID, day: date, db: DB, user: BlendUser) -> dict[str, Any]:
    """The playlist as it was on a day: the real one, or the closest there is, said so."""
    blend, _ = access.get_blend(db, user, blend_id)
    return history.at(db, blend, user, day)


@router.post("/{blend_id}/history/reconstruct", status_code=status.HTTP_202_ACCEPTED)
def blend_reconstruct(
    blend_id: uuid.UUID, body: ReconstructIn, db: DB, user: BlendUser, limiter: Limiter
) -> BlendJobAccepted:
    """Make a playlist from what the participants listened to in a period (a job). It's a snapshot of the kind
    ``reconstructed``, never the Blend's playlist; ``result.snapshot_id`` leads to it."""
    refuse_demo(user)
    blend, granted = _participant(db, user, blend_id)
    limiter.consume(RateLimit(f"blend-reconstruct:{user.id}", 20, 3600))
    job, _ = reconstruct.start(db, blend, body.period, body.focus, body.limit, user=user)
    return accepted(job, user, granted)


# --- Blend Rewind -------------------------------------------------------------------------------------------------------


@router.get("/{blend_id}/recaps")
def blend_recaps(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """Every Blend Rewind there is, and the running month, year and all time."""
    blend, _ = access.get_blend(db, user, blend_id)
    return {"items": recaps.listing(db, blend)}


@router.get(
    "/{blend_id}/recaps/{kind}/{period_key}",
    responses={202: {"description": "It's being made: nothing is stored yet"}},
)
def blend_recap(
    blend_id: uuid.UUID,
    kind: Literal["month", "year", "lifetime"],
    period_key: Annotated[str, Path(max_length=16)],
    db: DB,
    user: BlendUser,
    response: Response,
) -> dict[str, Any]:
    """One Blend Rewind (``month/2027-01``, ``year/2027``, ``lifetime/all``). 202 with the job while it's made for the
    first time; a running period also has a ``job`` when it's being brought up to date."""
    blend, granted = access.get_blend(db, user, blend_id)
    report, job = recaps.get(db, blend, user, kind, period_key)
    if report is None:
        response.status_code = status.HTTP_202_ACCEPTED
    return {
        "recap": report,
        "job": job_out(job, user, granted).model_dump(mode="json") if job is not None else None,
    }


# --- challenges ---------------------------------------------------------------------------------------------------------


def _next(found: tuple[datetime, uuid.UUID] | None) -> str | None:
    return encode_cursor([found[0].isoformat(), str(found[1])]) if found else None


def _limit_challenges(limiter: Limiter, user: User) -> None:
    limiter.consume(RateLimit(f"blend-challenge:{user.id}", 30, 3600))


@router.get("/{blend_id}/challenges")
def blend_challenges(
    blend_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    status: Literal["open", "closed"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """The challenges of the Blend, newest first, and the kinds there are. ``modules``: whether the Blend uses an extension
    that writes questions (for the kind ``module``, and quizzes with ``modules``)."""
    blend, granted = access.get_blend(db, user, blend_id)
    items, following = challenges.listing(
        db, blend, user, granted, status=status, limit=limit, after=time_cursor(cursor)
    )
    kinds = [{**label.out(code), "quiz": code in challenges.QUIZZES} for code, label in challenges.KINDS.items()]  # fmt: skip
    return {"items": items, "next_cursor": _next(following), "kinds": kinds,
            "modules": challenges.uses_modules(db, blend)}  # fmt: skip


@router.post(
    "/{blend_id}/challenges",
    status_code=status.HTTP_201_CREATED,
    responses={
        202: {"description": "Extensions are asked for questions first: the job that makes the challenge"}
    },
)
def blend_challenge_create(
    blend_id: uuid.UUID, body: ChallengeIn, db: DB, user: BlendUser, limiter: Limiter, response: Response
) -> dict[str, Any]:
    """Make a quiz or goal for everyone in the Blend (participants). With questions from extensions it takes a moment: 202
    with ``{job}``, whose ``result`` has the ``challenge_id`` (and ``warnings`` when an extension didn't answer)."""
    refuse_demo(user)
    blend, granted = _participant(db, user, blend_id)
    _limit_challenges(limiter, user)
    wanted = body.wanted()
    if wanted.asks_modules:
        response.status_code = status.HTTP_202_ACCEPTED
        job = challenges.ask_modules(db, blend, user, granted.member_id, wanted)
        return accepted(job, user, granted).model_dump(mode="json")
    challenge = challenges.create(db, blend, user, granted.member_id, wanted)
    return challenges.get(db, blend, user, challenge.id, granted)


@router.get("/{blend_id}/challenges/{challenge_id}")
def blend_challenge(blend_id: uuid.UUID, challenge_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    blend, granted = access.get_blend(db, user, blend_id)
    return challenges.get(db, blend, user, challenge_id, granted)


@router.delete("/{blend_id}/challenges/{challenge_id}", status_code=status.HTTP_204_NO_CONTENT)
def blend_challenge_delete(blend_id: uuid.UUID, challenge_id: uuid.UUID, db: DB, user: BlendUser) -> None:
    """Delete a challenge with everyone's answers (who made it, or who runs the Blend)."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id, lock=True)
    challenges.delete(db, blend, challenge_id, granted)


@router.post("/{blend_id}/challenges/{challenge_id}/close")
def blend_challenge_close(
    blend_id: uuid.UUID, challenge_id: uuid.UUID, db: DB, user: BlendUser
) -> dict[str, Any]:
    """End a challenge now (who made it, or who runs the Blend)."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id, lock=True)
    challenges.close(db, blend, challenge_id, granted)
    return challenges.get(db, blend, user, challenge_id, granted)


@router.post("/{blend_id}/challenges/{challenge_id}/start")
def blend_challenge_start(
    blend_id: uuid.UUID, challenge_id: uuid.UUID, db: DB, user: BlendUser
) -> dict[str, Any]:
    """Take part. A quiz can be answered once; a goal counts from now on."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id)
    return challenges.start(db, blend, user, granted.member_id, challenge_id)


@router.get("/{blend_id}/challenges/{challenge_id}/questions/{index}")
def blend_challenge_question(
    blend_id: uuid.UUID, challenge_id: uuid.UUID, index: Question, db: DB, user: BlendUser
) -> dict[str, Any]:
    """One question without its answer: the next one, or one you answered (with ``result`` then)."""
    blend, granted = access.get_blend(db, user, blend_id)
    return challenges.ask(db, blend, user, granted.member_id, challenge_id, index)


@router.get(
    "/{blend_id}/challenges/{challenge_id}/questions/{index}/clip",
    response_class=FileResponse,
    responses={200: {"content": {"audio/*": {}}}, 206: {"description": "Partial content"}},
)
def blend_challenge_clip(
    blend_id: uuid.UUID,
    challenge_id: uuid.UUID,
    index: Question,
    db: DB,
    user: BlendUser,
    quality: Quality = None,
    bitrate: Annotated[int | None, Query(ge=32, le=512)] = None,
    formats: Formats = None,
    device_id: uuid.UUID | None = None,
) -> FileResponse:
    """The few seconds a question plays: without tags, in a codec the client can play (``formats``)."""
    blend, granted = access.get_blend(db, user, blend_id)
    accept = {f.strip().lower() for f in formats.split(",") if f.strip()} if formats else None
    path, media_type = challenges.clip(
        db, blend, user, granted.member_id, challenge_id, index, quality=quality, bitrate=bitrate, accept=accept,
        device_id=device_id,
    )  # fmt: skip
    return FileResponse(path, media_type=media_type, content_disposition_type="inline",
                        headers={"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"})  # fmt: skip


@router.post("/{blend_id}/challenges/{challenge_id}/answers")
def blend_challenge_answer(
    blend_id: uuid.UUID, challenge_id: uuid.UUID, body: AnswerIn, db: DB, user: BlendUser
) -> dict[str, Any]:
    """Answer the next question: whether it was right, and why."""
    refuse_demo(user)
    blend, granted = access.get_blend(db, user, blend_id)
    return challenges.answer(
        db, blend, user, granted.member_id, challenge_id, body.question, body.choice
    )  # fmt: skip
