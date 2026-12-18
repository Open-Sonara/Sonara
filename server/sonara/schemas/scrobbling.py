"""Scrobbling (Phase 43): request and response bodies. Nothing here holds a token on the way out."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from sonara.core.timeutil import utcnow
from sonara.models import ScrobbleAccount, ScrobbleItem
from sonara.schemas.common import Schema
from sonara.services.scrobble import accounts, registry


class ServiceOut(Schema):
    id: Literal["listenbrainz", "custom", "lastfm"]
    name: str
    available: bool
    reason: Literal["off", "no_server_key"] | None  # why not


class AccountOut(Schema):
    id: uuid.UUID
    service: Literal["listenbrainz", "lastfm"]
    server: str | None  # a compatible server's address; null: the service itself
    name: str  # the service's name, or the server's host
    external_user: str
    state: Literal["ok", "retrying", "paused", "disconnected", "off"]
    problem: str | None  # a sentence: why it waits or stopped
    problem_code: str | None
    retry_at: datetime | None
    paused: bool
    now_playing: bool
    include_private: bool
    include_subsonic: bool
    include_explicit: bool
    sync_loved: bool
    connected_at: datetime
    last_sent_at: datetime | None
    sent: int
    waiting: int
    not_sent: int

    @classmethod
    def of(cls, row: ScrobbleAccount, state: str, counts: dict[str, int]) -> Self:
        name = accounts.service_name(row)
        return cls(
            id=row.id, service=row.service, server=row.base_url, name=name, external_user=row.external_user,
            state=state, problem=registry.sentence(row.last_error, name), problem_code=row.last_error,
            retry_at=row.retry_at if state == "retrying" else None, paused=row.paused, now_playing=row.now_playing,
            include_private=row.include_private, include_subsonic=row.include_subsonic,
            include_explicit=row.include_explicit, sync_loved=row.sync_loved, connected_at=row.created_at,
            last_sent_at=row.last_sent_at, sent=row.sent_count, waiting=counts["waiting"],
            not_sent=counts["not_sent"],
        )  # fmt: skip


class ScrobblingOut(Schema):
    enabled: bool
    services: list[ServiceOut]
    max_accounts: int
    history_enabled: bool
    share_while_history_off: bool
    accounts: list[AccountOut]


class ScrobblingChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    share_while_history_off: bool


class ConnectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: SecretStr = Field(min_length=8, max_length=500)
    address: str | None = Field(default=None, max_length=500)


class AuthorizeOut(Schema):
    authorize_url: str


class AccountChangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paused: bool | None = None
    now_playing: bool | None = None
    include_private: bool | None = None
    include_subsonic: bool | None = None
    include_explicit: bool | None = None
    sync_loved: bool | None = None


class RetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[uuid.UUID] | None = Field(default=None, max_length=500)


class RetryOut(Schema):
    retried: int
    left: int


class NotSentOut(Schema):
    id: uuid.UUID
    kind: Literal["play", "love"]
    track_id: uuid.UUID | None
    title: str | None
    artist: str | None
    started_at: datetime
    reason: str
    reason_code: str | None
    can_retry: bool  # false: the service doesn't take plays this old anymore

    @classmethod
    def of(cls, row: ScrobbleItem, account: ScrobbleAccount) -> Self:
        oldest = registry.SERVICES[account.service].oldest
        return cls(
            id=row.id, kind=row.kind, track_id=row.track_id, title=row.payload.get("title"),
            artist=row.payload.get("artist"), started_at=row.started_at,
            reason=registry.sentence(row.reason, accounts.service_name(account)) or "", reason_code=row.reason,
            can_retry=oldest is None or row.kind != "play" or row.started_at + oldest > utcnow(),
        )  # fmt: skip
