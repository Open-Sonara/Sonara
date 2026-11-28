"""The notification center and per-user notification settings."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response, status
from pydantic import Field, model_validator

from sonara.api.deps import DB, CurrentUser
from sonara.schemas.common import Schema, UTCDateTime
from sonara.services import notifications as svc

router = APIRouter(tags=["notifications"])


class NotificationOut(Schema):
    id: uuid.UUID
    category: str
    title: str
    body: str
    data: dict[str, Any]
    count: int
    read: bool
    created_at: UTCDateTime
    updated_at: UTCDateTime


class NotificationPage(Schema):
    items: list[NotificationOut]
    next_cursor: str | None
    unread_count: int


class UnreadOut(Schema):
    unread_count: int


class ReadIn(Schema):
    ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    all: bool = False
    read: bool = True

    @model_validator(mode="after")
    def _target(self) -> ReadIn:
        if not self.all and self.ids is None:
            raise ValueError("give ids, or all: true")
        return self


class CategoryOut(Schema):
    key: str
    label: str
    description: str
    muted: bool
    mutable: bool


class NotificationSettingsOut(Schema):
    categories: list[CategoryOut]


class NotificationSettingsIn(Schema):
    muted: list[str] = Field(default_factory=list, max_length=32)


def _out(n: Any) -> NotificationOut:
    return NotificationOut.model_validate(svc.out(n))


@router.get("/notifications", response_model=NotificationPage)
def list_notifications(
    db: DB,
    user: CurrentUser,
    unread: bool = False,
    category: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> NotificationPage:
    rows, next_cursor = svc.list_for(
        db, user, limit=limit, cursor=cursor, unread_only=unread, category=category
    )
    return NotificationPage(items=[_out(n) for n in rows], next_cursor=next_cursor,
                            unread_count=svc.unread_count(db, user.id))  # fmt: skip


@router.get("/notifications/unread-count", response_model=UnreadOut)
def unread_count(db: DB, user: CurrentUser) -> UnreadOut:
    return UnreadOut(unread_count=svc.unread_count(db, user.id))


@router.post("/notifications/read", response_model=UnreadOut)
def mark_read(body: ReadIn, db: DB, user: CurrentUser) -> UnreadOut:
    svc.mark_read(db, user, None if body.all else body.ids, read=body.read)
    return UnreadOut(unread_count=svc.unread_count(db, user.id))


@router.delete("/notifications/{notification_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_notification(notification_id: uuid.UUID, db: DB, user: CurrentUser) -> Response:
    svc.remove(db, user, notification_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/notifications", response_model=UnreadOut)
def clear_notifications(db: DB, user: CurrentUser, read_only: bool = False) -> UnreadOut:
    svc.clear(db, user, read_only=read_only)
    return UnreadOut(unread_count=svc.unread_count(db, user.id))


def _settings(db: DB, user: CurrentUser) -> NotificationSettingsOut:
    muted = svc.muted(db, user.id)
    return NotificationSettingsOut(
        categories=[
            CategoryOut(
                key=c.key, label=c.label, description=c.description, muted=c.key in muted, mutable=c.mutable
            )
            for c in svc.CATEGORIES.values()
            if svc.available(user, c)
        ]
    )


@router.get("/me/notification-settings", response_model=NotificationSettingsOut)
def get_settings(db: DB, user: CurrentUser) -> NotificationSettingsOut:
    return _settings(db, user)


@router.put("/me/notification-settings", response_model=NotificationSettingsOut)
def put_settings(body: NotificationSettingsIn, db: DB, user: CurrentUser) -> NotificationSettingsOut:
    svc.set_muted(db, user, body.muted)
    return _settings(db, user)
