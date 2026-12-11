"""Subsonic apps (Phase 39): app passwords and Subsonic API keys as Sonara's own API shows them. Secrets appear only
in :class:`CredentialCreated`, once."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field

from sonara.models import SubsonicCredential, User
from sonara.schemas.common import Schema, UTCDateTime


class CredentialIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["password", "api_key"]


class CredentialOut(Schema):
    id: uuid.UUID
    kind: Literal["password", "api_key"]
    name: str
    hint: str = Field(description="The secret's last 4 characters.")
    created_at: UTCDateTime
    last_used_at: UTCDateTime | None
    last_client: str | None = Field(description="The app's name (its `c` parameter) when it was last used.")
    revoked_at: UTCDateTime | None

    @classmethod
    def of(cls, credential: SubsonicCredential) -> CredentialOut:
        return cls(id=credential.id, kind=credential.kind, name=credential.name, hint=credential.hint,
                   created_at=credential.created_at, last_used_at=credential.last_used_at,
                   last_client=credential.last_client, revoked_at=credential.revoked_at)  # fmt: skip


class CredentialCreated(Schema):
    credential: CredentialOut
    secret: str = Field(description="The app password or API key. Shown only once.")


class MeSubsonicOut(Schema):
    enabled: bool = Field(description="Subsonic apps are turned on on this server.")
    token_auth: bool = Field(description="The token sign-in (t and s) is accepted.")
    username: str
    server_url: str | None = Field(description="SONARA_PUBLIC_URL, or null (use the website's own address).")
    credentials: list[CredentialOut]


class AdminCredentialOut(CredentialOut):
    user_id: uuid.UUID
    username: str
    display_name: str
    last_ip: str | None

    @classmethod
    def of_owned(cls, credential: SubsonicCredential, user: User) -> AdminCredentialOut:
        base = CredentialOut.of(credential).model_dump()
        return cls(**base, user_id=user.id, username=user.username, display_name=user.display_name,
                   last_ip=str(credential.last_ip) if credential.last_ip else None)  # fmt: skip


class AdminCredentialPage(Schema):
    items: list[AdminCredentialOut]
    next_cursor: str | None
