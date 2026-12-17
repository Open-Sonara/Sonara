"""Request and answer shapes of Sonara Blend shared by its routers (Phase 42). Each builder adds their own in
``schemas/blend_<area>.py`` (``blend_taste``, ``blend_generation``, ``blend_people``, ``blend_guests``,
``blend_voting``, ``blend_experience``, ``blend_library``, ``blend_automation``), so nobody edits the same file.

Answers are mostly JSON objects built by the encoders in ``api/blend_common.py``: what a person sees depends on who asks,
and the services already say it in the API's words. A Blend's settings are validated by ``services/blend/config.py``,
which also writes the messages, so the routes take them as objects.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, field_validator

from sonara.schemas.common import Schema, UTCDateTime
from sonara.services.blend import consent, registry
from sonara.services.blend.config import Sharing


class Body(BaseModel):
    """What a request may send (unknown fields are refused)."""

    model_config = ConfigDict(extra="forbid")


class ChoicesIn(Body):
    """What the person agrees to share, as they chose it (``POST /blends``, joining, ``PUT /{id}/privacy``). Every switch
    must be in ``sharing``: nothing counts as agreed to because it was left out."""

    sharing: dict[str, StrictBool]
    anonymous: StrictBool
    history_from: date | None = None

    @field_validator("sharing")
    @classmethod
    def _complete(cls, value: dict[str, bool]) -> dict[str, bool]:
        missing = [name for name in registry.SWITCHES if name not in value]
        unknown = [name for name in value if name not in registry.SWITCHES]
        if missing:
            raise ValueError(f"say for each of these whether you share it: {', '.join(missing)}")
        if unknown:
            raise ValueError(f"unknown: {', '.join(unknown)}")
        return value

    def choices(self) -> consent.Choices:
        return consent.Choices(
            sharing=Sharing(**self.sharing), anonymous=self.anonymous, history_from=self.history_from
        )


class BlendCreate(Body):
    """``settings``: what differs from the type's defaults (``GET /blends/options``), e.g. ``{"rules": {"artist_max":
    2}}``. ``choices``: creating a Blend is joining it."""

    name: str = Field(min_length=1, max_length=200)
    type: str = Field(max_length=16)
    description: str = Field(default="", max_length=2000)
    timezone: str | None = Field(default=None, max_length=64)
    expires_at: AwareDatetime | None = None
    allow_guests: bool = False
    settings: dict[str, Any] = Field(default_factory=dict)
    choices: ChoicesIn


class BlendUpdate(Body):
    """Any of them; objects are merged into what's there, lists replace. ``expected_version``: the ``version`` the
    changes are based on (409 ``conflict`` when someone else was faster)."""

    expected_version: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    type: str | None = Field(default=None, max_length=16)
    description: str | None = Field(default=None, max_length=2000)
    timezone: str | None = Field(default=None, max_length=64)
    expires_at: AwareDatetime | None = None
    allow_guests: bool | None = None
    paused: bool | None = None
    settings: dict[str, Any] | None = None


class BlendRestore(Body):
    expires_at: AwareDatetime | None = None


class BlendPreferencesIn(Body):
    """Any subset; ``sharing`` and ``notify`` switch by switch (validated by ``services/blend/preferences.py``)."""

    allow_invites: StrictBool | None = None
    sharing: dict[str, StrictBool] | None = None
    notify: dict[str, StrictBool] | None = None
    quiet_hours: dict[str, Any] | None = None
    modules: list[str] | None = Field(default=None, max_length=50)


BlendJobStatus = Literal["queued", "running", "waiting", "completed", "failed", "cancelled", "superseded"]


class BlendJobOut(Schema):
    """A Blend job as participants see it. ``yours``: the person asking started it. ``result`` and ``progress`` hold
    counts and ids. ``error``: what to tell people; what went wrong inside is only in the worker's log."""

    id: uuid.UUID
    blend_id: uuid.UUID | None
    kind: str
    label: str
    status: BlendJobStatus
    trigger: str | None
    origin: str
    yours: bool
    step: str | None
    waiting_for: str | None
    progress: dict[str, Any]
    result: dict[str, Any]
    error: str | None
    cancel_requested: bool
    can_cancel: bool
    next_attempt_at: UTCDateTime | None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None


class BlendJobAccepted(Schema):
    """The 202 answer of a route that started (or found) a job. Follow it with ``GET /blends/{id}/jobs`` or the real-time
    ``blend.job.updated``."""

    job: BlendJobOut
