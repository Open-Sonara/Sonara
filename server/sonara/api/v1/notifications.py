"""The notification center and per-user notification settings."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import Field, model_validator

from sonara.api.deps import DB, CurrentUser, no_demo
from sonara.models import Webhook
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.services import notifications as svc
from sonara.services import webhooks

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


# --- webhooks ------------------------------------------------------------------------------------------------


class WebhookOut(Schema):
    id: uuid.UUID
    name: str
    kind: Literal["discord", "generic"]
    url_hint: str
    categories: list[str]
    enabled: bool
    signed: bool
    last_status: str | None
    last_error: str | None
    last_sent_at: UTCDateTime | None
    failures: int
    created_at: UTCDateTime

    @classmethod
    def from_hook(cls, h: Webhook) -> WebhookOut:
        return cls(id=h.id, name=h.name, kind=h.kind, url_hint=h.url_hint, categories=h.categories,
                   enabled=h.enabled, signed=h.secret_encrypted is not None, last_status=h.last_status,
                   last_error=h.last_error, last_sent_at=h.last_sent_at, failures=h.failures,
                   created_at=h.created_at)  # fmt: skip


class WebhookCreatedOut(WebhookOut):
    secret: str | None = None


class WebhookIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["discord", "generic"]
    url: str = Field(min_length=8, max_length=2000)
    categories: list[str] = Field(default_factory=list, max_length=32)


class WebhookUpdateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = Field(default=None, min_length=8, max_length=2000)
    categories: list[str] | None = Field(default=None, max_length=32)
    enabled: bool | None = None


class WebhookTestOut(Schema):
    ok: bool
    status_code: int | None
    error: str | None
    webhook: WebhookOut


class WebhookSecretOut(Schema):
    secret: str


@router.get("/me/webhooks", response_model=Items[WebhookOut])
def list_webhooks(db: DB, user: CurrentUser) -> Items[WebhookOut]:
    return Items(items=[WebhookOut.from_hook(h) for h in webhooks.list_for(db, user)])


@router.post(
    "/me/webhooks",
    response_model=WebhookCreatedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(no_demo("outbound"))],
)
def create_webhook(body: WebhookIn, db: DB, user: CurrentUser) -> WebhookCreatedOut:
    """Add a webhook. A generic webhook's signing secret is shown only in this response."""
    hook, secret = webhooks.create(
        db, user, name=body.name, kind=body.kind, url=body.url, categories=body.categories
    )
    return WebhookCreatedOut(**WebhookOut.from_hook(hook).model_dump(), secret=secret)


@router.patch(
    "/me/webhooks/{webhook_id}", response_model=WebhookOut, dependencies=[Depends(no_demo("outbound"))]
)
def update_webhook(webhook_id: uuid.UUID, body: WebhookUpdateIn, db: DB, user: CurrentUser) -> WebhookOut:
    hook = webhooks.get_own(db, user, webhook_id)
    return WebhookOut.from_hook(
        webhooks.update(db, hook, {k: getattr(body, k) for k in body.model_fields_set})
    )


@router.delete("/me/webhooks/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_webhook(webhook_id: uuid.UUID, db: DB, user: CurrentUser) -> Response:
    db.delete(webhooks.get_own(db, user, webhook_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/me/webhooks/{webhook_id}/test",
    response_model=WebhookTestOut,
    dependencies=[Depends(no_demo("outbound"))],
)
def test_webhook(webhook_id: uuid.UUID, db: DB, user: CurrentUser) -> WebhookTestOut:
    """Send a test message now and report what happened."""
    hook = webhooks.get_own(db, user, webhook_id)
    outcome = webhooks.test(db, hook, user)
    return WebhookTestOut(ok=outcome.ok, status_code=outcome.status_code, error=outcome.error,
                          webhook=WebhookOut.from_hook(hook))  # fmt: skip


@router.post("/me/webhooks/{webhook_id}/secret", response_model=WebhookSecretOut)
def rotate_webhook_secret(webhook_id: uuid.UUID, db: DB, user: CurrentUser) -> WebhookSecretOut:
    """Replace a generic webhook's signing secret; the new one is shown only now."""
    return WebhookSecretOut(secret=webhooks.rotate_secret(db, webhooks.get_own(db, user, webhook_id)))
