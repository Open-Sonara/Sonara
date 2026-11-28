"""Developer access for signed-in users: Now Playing, API keys, widgets and the public profile."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import Field

from sonara.api.deps import DB, Auth, ClientIP, CurrentUser, no_demo, require
from sonara.core.errors import Forbidden
from sonara.models import ApiKey, PublicProfile, User, WidgetToken
from sonara.models.developer import API_SCOPES
from sonara.schemas.common import Schema, UTCDateTime
from sonara.services import api_keys, audit, now_playing, widgets

router = APIRouter(tags=["developer"])
Listener = Annotated[User, Depends(require("library.stream"))]


class ApiKeyIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1, max_length=len(API_SCOPES))
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class ApiKeyOut(Schema):
    id: uuid.UUID
    name: str
    prefix: str
    scopes: list[str]
    created_at: UTCDateTime
    last_used_at: UTCDateTime | None
    expires_at: UTCDateTime | None
    revoked_at: UTCDateTime | None


class ApiKeyCreated(ApiKeyOut):
    token: str = Field(description="Shown only once.")


class WidgetIn(Schema):
    name: str = Field(default="Now Playing", min_length=1, max_length=100)
    options: dict[str, Any] = Field(default_factory=dict)
    allowed_domains: list[str] = Field(default_factory=list, max_length=20)


class WidgetPatch(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    options: dict[str, Any] | None = None
    allowed_domains: list[str] | None = Field(default=None, max_length=20)


class WidgetOut(Schema):
    id: uuid.UUID
    name: str
    prefix: str
    token: str | None = Field(default=None, description="For the owner's embed codes; null once revoked.")
    options: dict[str, Any]
    allowed_domains: list[str]
    created_at: UTCDateTime
    last_used_at: UTCDateTime | None
    revoked_at: UTCDateTime | None


class ProfileIn(Schema):
    handle: str | None = Field(default=None, max_length=32)
    now_playing: bool | None = None
    history: bool | None = None
    statistics: bool | None = None
    hide_explicit: bool | None = None
    hidden_artist_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    hidden_playlist_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    private_until: Any = Field(
        default=None, description="Read-only; ignored (so a GET response can be sent back)."
    )
    private_session: Any = Field(default=None, description="Read-only; ignored.")
    private_minutes: int | None = Field(default=None, ge=0, le=7 * 24 * 60,
                                        description="Start a private listening session for this long (0 ends it).")  # fmt: skip


class ProfileOut(Schema):
    handle: str | None
    now_playing: bool
    history: bool
    statistics: bool
    hide_explicit: bool
    hidden_artist_ids: list[uuid.UUID]
    hidden_playlist_ids: list[uuid.UUID]
    private_until: UTCDateTime | None
    private_session: bool


def _key(k: ApiKey) -> ApiKeyOut:
    return ApiKeyOut.model_validate(k, from_attributes=True)


def _widget(w: WidgetToken) -> WidgetOut:
    return WidgetOut(id=w.id, name=w.name, prefix=w.prefix, token=widgets.token_of(w), options=widgets.options_of(w).model_dump(),
                     allowed_domains=list(w.allowed_domains or []), created_at=w.created_at,
                     last_used_at=w.last_used_at, revoked_at=w.revoked_at)  # fmt: skip


def _profile(p: PublicProfile) -> ProfileOut:
    return ProfileOut(handle=p.handle, now_playing=p.now_playing, history=p.history, statistics=p.statistics,
                      hide_explicit=p.hide_explicit, hidden_artist_ids=list(p.hidden_artist_ids or []),
                      hidden_playlist_ids=list(p.hidden_playlist_ids or []), private_until=p.private_until,
                      private_session=now_playing.private_session(p))  # fmt: skip


def _no_keys(ctx: Auth) -> None:
    if ctx.api_key is not None:
        raise Forbidden("API keys can't manage keys, widgets or privacy. Sign in instead.")


# --- playback -------------------------------------------------------------------------------------------------------


@router.get("/me/now-playing")
def me_now_playing(db: DB, user: Listener) -> dict[str, Any]:
    """What you are playing now (with device details, unlike the public version)."""
    return now_playing.now_playing(db, user, public=False)


@router.get("/me/recently-played")
def me_recently_played(
    db: DB, user: Listener, limit: Annotated[int, Query(ge=1, le=50)] = 20
) -> dict[str, Any]:
    return {"items": now_playing.recently_played(db, user, public=False, limit=limit)}


@router.get("/me/playback")
def me_playback(db: DB, user: Listener) -> dict[str, Any]:
    """The playback state of your active device and your devices' presence (no positions are streamed)."""
    from sonara.services import devices as device_service

    return {
        **now_playing.now_playing(db, user, public=False),
        "devices": device_service.snapshot(db, user.id),
    }


# --- API keys --------------------------------------------------------------------------------------------------------


@router.get("/me/api-keys")
def list_keys(db: DB, user: CurrentUser, ctx: Auth) -> dict[str, Any]:
    _no_keys(ctx)
    return {"items": [_key(k) for k in api_keys.list_for(db, user)], "scopes": list(API_SCOPES)}


@router.post(
    "/me/api-keys",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiKeyCreated,
    dependencies=[Depends(no_demo("account"))],
)
def create_key(body: ApiKeyIn, db: DB, user: CurrentUser, ctx: Auth, ip: ClientIP) -> ApiKeyCreated:
    _no_keys(ctx)
    key, token = api_keys.create(
        db, user, name=body.name, scopes=body.scopes, expires_in_days=body.expires_in_days
    )
    audit.record(db, "api_key.create", actor=user, target_type="api_key", target_id=key.id, ip_address=ip,
                 details={"scopes": key.scopes})  # fmt: skip
    return ApiKeyCreated(**_key(key).model_dump(), token=token)


@router.delete("/me/api-keys/{key_id}", response_model=None)
def revoke_key(key_id: uuid.UUID, db: DB, user: CurrentUser, ctx: Auth, ip: ClientIP) -> ApiKeyOut | Response:
    """Revoke a key (returns it); deleting an already revoked key removes it for good (204)."""
    _no_keys(ctx)
    key = api_keys.revoke(db, user, key_id)
    audit.record(db, "api_key.revoke" if key else "api_key.delete", actor=user, target_type="api_key",
                 target_id=key_id, ip_address=ip)  # fmt: skip
    return _key(key) if key else Response(status_code=status.HTTP_204_NO_CONTENT)


# --- widgets ---------------------------------------------------------------------------------------------------------


@router.get("/me/widgets")
def list_widgets(db: DB, user: Listener, ctx: Auth) -> dict[str, Any]:
    _no_keys(ctx)
    return {"items": [_widget(w) for w in widgets.list_for(db, user)],
            "defaults": widgets.WidgetOptions().model_dump(), "fonts": list(widgets.FONTS)}  # fmt: skip


@router.post(
    "/me/widgets",
    status_code=status.HTTP_201_CREATED,
    response_model=WidgetOut,
    dependencies=[Depends(no_demo("public_sharing"))],
)
def create_widget(body: WidgetIn, db: DB, user: Listener, ctx: Auth) -> WidgetOut:
    _no_keys(ctx)
    widget, _token = widgets.create(
        db, user, name=body.name, options=body.options, allowed_domains=body.allowed_domains
    )
    return _widget(widget)


@router.patch(
    "/me/widgets/{widget_id}", response_model=WidgetOut, dependencies=[Depends(no_demo("public_sharing"))]
)
def update_widget(widget_id: uuid.UUID, body: WidgetPatch, db: DB, user: Listener, ctx: Auth) -> WidgetOut:
    _no_keys(ctx)
    widget = widgets.update_widget(db, widgets.own(db, user, widget_id), name=body.name, options=body.options,
                                   allowed_domains=body.allowed_domains)  # fmt: skip
    return _widget(widget)


@router.delete("/me/widgets/{widget_id}", response_model=None)
def revoke_widget(widget_id: uuid.UUID, db: DB, user: Listener, ctx: Auth) -> WidgetOut | Response:
    """Revoke a widget (returns it); deleting an already revoked widget removes it for good (204)."""
    _no_keys(ctx)
    widget = widgets.own(db, user, widget_id)
    if not widgets.revoke(db, widget):
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return _widget(widget)


@router.post("/me/widgets/preview")
def preview_widget(body: WidgetIn, db: DB, user: Listener) -> dict[str, Any]:
    """The SVG a widget with these options would show right now (for the live preview in the builder)."""
    opts = widgets.WidgetOptions.model_validate(body.options)
    row = now_playing.profile(db, user.id)
    current = now_playing.now_playing(db, user, public=True, row=row)
    last = None
    if current["track"] is None and opts.when_idle == "last_played":
        recent = now_playing.recently_played(db, user, public=True, row=row, limit=1)
        last = recent[0] if recent else None
    payload = {"now_playing": current, "last_played": last, "options": opts.model_dump()}
    return {"svg": widgets.svg(db, payload), "data": payload}


# --- public profile --------------------------------------------------------------------------------------------------


@router.get("/me/public-profile", response_model=ProfileOut)
def get_profile(db: DB, user: CurrentUser, ctx: Auth) -> ProfileOut:
    _no_keys(ctx)
    return _profile(now_playing.profile(db, user.id))


@router.put(
    "/me/public-profile", response_model=ProfileOut, dependencies=[Depends(no_demo("public_sharing"))]
)
def put_profile(body: ProfileIn, db: DB, user: CurrentUser, ctx: Auth, ip: ClientIP) -> ProfileOut:
    _no_keys(ctx)
    row = now_playing.update_profile(
        db, user, body.model_dump(exclude_unset=True, exclude={"private_until", "private_session"})
    )
    audit.record(db, "public_profile.update", actor=user, ip_address=ip,
                 details={"now_playing": row.now_playing, "history": row.history, "statistics": row.statistics})  # fmt: skip
    return _profile(row)
