"""Sonara Time Machine API shapes owned by BE (eras): listening eras, comparisons. Answers are service dicts (see
``docs/API.md``, "Listening eras, comparisons and nostalgia recommendations")."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Literal

from pydantic import Field

from sonara.schemas.common import Schema


class EraCreateIn(Schema):
    """A listening era the person names (accepted at once)."""

    title: str = Field(min_length=1, max_length=120)
    start_day: date
    end_day: date
    description: str | None = Field(default=None, max_length=2000)


class EraUpdateIn(Schema):
    """Fields to change (only those sent). ``status``: ``accepted`` or ``hidden``."""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    start_day: date | None = None
    end_day: date | None = None
    status: Literal["accepted", "hidden"] | None = None


class EraMergeIn(Schema):
    """2 to 20 of the person's eras; the earliest keeps its id."""

    ids: list[uuid.UUID] = Field(min_length=2, max_length=20)
    title: str | None = Field(default=None, min_length=1, max_length=120)


class EraSplitIn(Schema):
    """``day`` starts the second part (after the era's first day, on or before its last)."""

    day: date
    title_before: str | None = Field(default=None, min_length=1, max_length=120)
    title_after: str | None = Field(default=None, min_length=1, max_length=120)


class CompareIn(Schema):
    """2 to 6 period specs (``now`` = the last 12 months) and the dimensions to compare (default all)."""

    periods: list[Annotated[str, Field(min_length=1, max_length=400)]] = Field(min_length=2, max_length=6)
    dimensions: list[str] | None = Field(default=None, max_length=20)
    top: int = Field(default=10, ge=1, le=50)
