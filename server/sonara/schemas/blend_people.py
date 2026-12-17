"""Request shapes of Sonara Blend's routes about people (``api/v1/blends_people.py``, Phase 42). Answers are JSON objects built
by the services, because what someone sees depends on who they are."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field, StrictBool

from sonara.schemas.blend import Body, ChoicesIn
from sonara.schemas.common import Items, Schema

__all__ = [
    "InvitationIn",
    "InvitationRenew",
    "JoinIn",
    "LeaveIn",
    "MemberUpdate",
    "People",
    "PersonOut",
    "PreviewIn",
    "PrivacyIn",
    "TransferIn",
]

InviteRole = Literal["administrator", "curator", "participant", "viewer"]


class PersonOut(Schema):
    """Someone of this server who can be invited."""

    id: uuid.UUID
    username: str
    name: str


People = Items[PersonOut]


class InvitationIn(Body):
    """Invite ``user_id``, or make a link (``user_id`` left out). ``expires_in_hours``: 1 to the server's limit (default 7
    days). ``max_uses`` is for links: how many people may join with it (null: as many as there is room for)."""

    user_id: uuid.UUID | None = None
    role: InviteRole = "participant"
    message: str | None = Field(default=None, max_length=500)
    expires_in_hours: int | None = Field(default=None, ge=1)
    max_uses: int | None = Field(default=1, ge=1, le=100)


class InvitationRenew(Body):
    expires_in_hours: int | None = Field(default=None, ge=1)


class JoinIn(Body):
    """``consent_version`` and ``choices`` as shown by ``GET /blends/invitations/{token}`` or ``GET /blends/{id}/consent`` and
    changed by the person. ``token``: from a link (left out: the invitation addressed to you). ``viewer``: only listen;
    nothing about you is used then, whatever ``choices`` says."""

    token: str | None = Field(default=None, min_length=1, max_length=200)
    consent_version: int = Field(ge=0)
    choices: ChoicesIn
    viewer: StrictBool = False


class LeaveIn(Body):
    """``keep_playlist``: your kept copy stays as an ordinary playlist of yours. ``remove_tracks``: tracks you added to the
    Blend go too (otherwise they stay, without your name)."""

    keep_playlist: StrictBool = True
    remove_tracks: StrictBool = False


class PrivacyIn(ChoicesIn):
    """Your choices for one Blend, all of them. ``consent_version``: what you were shown. When the Blend asks for more by
    now you can still share less; sharing more answers 409 ``blend_consent_required``."""

    consent_version: int = Field(ge=0)


class PreviewIn(Body):
    choices: ChoicesIn


class MemberUpdate(Body):
    """Either or both. ``role`` needs ``manage_members`` (``manage_admins`` for administrators), ``weight`` (0 to 10, null: like
    everyone else; used by the weighting ``custom``) needs ``configure``."""

    role: InviteRole | None = None
    weight: float | None = Field(default=None, ge=0, le=10)


class TransferIn(Body):
    member_id: uuid.UUID
