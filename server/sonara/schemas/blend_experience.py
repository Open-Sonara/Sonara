"""Requests of a Blend's statistics, history and challenges (``api/v1/blends_experience.py``, Phase 42)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field, model_validator

from sonara.schemas.blend import Body
from sonara.services.blend import challenges


class ReconstructIn(Body):
    """``period``: ``created`` (around the day the Blend was made), ``ago:6m`` or a period as Time Machine writes it
    (``month:2019-07``, ``season:2025-summer``, ``year:2019``, ``range:2019-01-01..2019-03-31``, ``ago:5y``…)."""

    period: str = Field(min_length=1, max_length=60)
    focus: Literal["shared", "enjoyed", "together", "forgotten"] = "shared"
    limit: int = Field(default=50, ge=5, le=200)


class ChallengeIn(Body):
    """``count`` and ``difficulty`` are for quizzes, ``target`` for goals, ``member_id`` and ``genre_id`` for
    ``explore_genre`` (one is picked when they're left out). ``modules``: a quiz with questions from the Blend's extensions
    among Sonara's own (``kind`` ``module``: with nothing else)."""

    kind: Literal[
        "who_added", "who_plays_most", "shared_favorite", "original_recording", "guess_song", "predict_like",
        "module", "like_together", "explore_genre",
    ]  # fmt: skip
    count: int = Field(default=5, ge=3, le=10)
    difficulty: Literal["easy", "normal", "hard", "expert"] = "normal"
    target: int | None = Field(default=None, ge=1, le=100)
    member_id: uuid.UUID | None = None
    genre_id: uuid.UUID | None = None
    days: int | None = Field(default=None, ge=1, le=90)
    modules: bool = False

    @model_validator(mode="after")
    def _belongs(self) -> ChallengeIn:
        if self.modules and self.kind in challenges.GOALS:
            raise ValueError("only quizzes have questions from extensions (modules)")
        if self.target is not None and self.kind not in challenges.GOALS:
            raise ValueError("only goals have a target")
        if (self.member_id or self.genre_id) and self.kind != "explore_genre":
            raise ValueError("member_id and genre_id are for explore_genre")
        if self.genre_id is not None and self.member_id is None:
            raise ValueError("say whose favorite genre it is (member_id)")
        return self

    def wanted(self) -> challenges.Wanted:
        return challenges.Wanted(**self.model_dump())


class AnswerIn(Body):
    """``question``: its number (0 is the first), ``choice``: the number of the choice."""

    question: int = Field(ge=0, le=100)
    choice: int = Field(ge=0, le=10)
