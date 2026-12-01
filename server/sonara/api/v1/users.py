from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from sonara.api.deps import DB, ClientIP, require
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.models import User
from sonara.schemas.accounts import (
    InviteCreatedOut,
    InviteCreateIn,
    InviteOut,
    RoleOut,
    UserCreateIn,
    UserOut,
    UserUpdateIn,
)
from sonara.schemas.common import Items, Page
from sonara.services import accounts, audit
from sonara.services import auth as auth_service

router = APIRouter(tags=["users"])
Admin = Annotated[User, Depends(require("users.manage"))]


@router.get("/roles", response_model=Items[RoleOut])
def list_roles(db: DB, _: Admin) -> Items[RoleOut]:
    return Items(
        items=[
            RoleOut(
                id=r.id,
                code=r.code,
                name=r.name,
                description=r.description,
                permissions=[p.code for p in r.permissions],
            )
            for r in accounts.list_roles(db)
        ]
    )


@router.get("/users", response_model=Page[UserOut])
def list_users(
    db: DB,
    _: Admin,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> Page[UserOut]:
    users, next_cursor = accounts.list_users(db, q=q, limit=limit, cursor=cursor)
    return Page(items=[UserOut.from_user(u) for u in users], next_cursor=next_cursor)


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def create_user(body: UserCreateIn, db: DB, admin: Admin, ip: ClientIP) -> UserOut:
    user = accounts.create_user(
        db,
        username=body.username,
        password=body.password,
        display_name=body.display_name,
        email=str(body.email) if body.email else None,
        role_codes=body.roles,
        actor=admin,
        ip_address=ip,
        email_verified=True,
    )
    return UserOut.from_user(user)


@router.get("/users/{user_id}", response_model=UserOut)
def get_user(user_id: uuid.UUID, db: DB, _: Admin) -> UserOut:
    return UserOut.from_user(accounts.get_user(db, user_id))


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(user_id: uuid.UUID, body: UserUpdateIn, db: DB, admin: Admin, ip: ClientIP) -> UserOut:
    user = accounts.get_user(db, user_id)
    fields = body.model_fields_set
    revoke = False
    if fields - {"restrictions"} or not fields:
        user, revoke = accounts.update_user(
            db,
            user,
            actor=admin,
            display_name=body.display_name if "display_name" in fields else None,
            email=str(body.email) if body.email else None,
            email_set="email" in fields,
            is_active=body.is_active if "is_active" in fields else None,
            role_codes=body.roles if "roles" in fields else None,
            password=body.password if "password" in fields else None,
            ip_address=ip,
        )
    if "restrictions" in fields and body.restrictions is not None:
        from sonara.services import restrictions

        user.restrictions = restrictions.validate(db, body.restrictions.model_dump(mode="json"))
        audit.record(db, "user.restrictions", actor=admin, target_type="user", target_id=user.id, ip_address=ip,
                     details=user.restrictions)  # fmt: skip
        db.flush()
    if revoke:
        auth_service.revoke_user_sessions(db, user.id)
    db.refresh(user)
    return UserOut.from_user(user)


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(user_id: uuid.UUID, db: DB, admin: Admin, ip: ClientIP) -> Response:
    accounts.delete_user(db, accounts.get_user(db, user_id), actor=admin, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/users/{user_id}/revoke-sessions", status_code=status.HTTP_204_NO_CONTENT)
def revoke_user_sessions(user_id: uuid.UUID, db: DB, admin: Admin, ip: ClientIP) -> Response:
    user = accounts.get_user(db, user_id)
    count = auth_service.revoke_user_sessions(db, user.id)
    audit.record(
        db,
        "user.revoke_sessions",
        actor=admin,
        target_type="user",
        target_id=user.id,
        ip_address=ip,
        details={"revoked": count},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/users/{user_id}/2fa", status_code=status.HTTP_204_NO_CONTENT)
def reset_two_factor(user_id: uuid.UUID, db: DB, admin: Admin, ip: ClientIP) -> Response:
    """Turn a user's two-factor sign-in off, for a lost phone and lost recovery codes."""
    from sonara.services import two_factor

    two_factor.reset(db, accounts.get_user(db, user_id), actor=admin, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/invites", response_model=Items[InviteOut])
def list_invites(db: DB, _: Admin) -> Items[InviteOut]:
    return Items(
        items=[InviteOut.from_invite(i, auth_service.invite_status(i)) for i in auth_service.list_invites(db)]
    )


@router.post("/invites", response_model=InviteCreatedOut, status_code=status.HTTP_201_CREATED)
def create_invite(body: InviteCreateIn, db: DB, admin: Admin, ip: ClientIP) -> InviteCreatedOut:
    created = auth_service.create_invite(
        db,
        actor=admin,
        role_code=body.role,
        email=str(body.email) if body.email else None,
        expires_in_hours=body.expires_in_hours,
        ip_address=ip,
    )
    db.refresh(created.invite)
    return InviteCreatedOut(
        invite=InviteOut.from_invite(created.invite, auth_service.invite_status(created.invite)),
        token=created.token,
        path=f"/register?invite={created.token}",
    )


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_invite(invite_id: uuid.UUID, db: DB, admin: Admin, ip: ClientIP) -> Response:
    auth_service.revoke_invite(db, invite_id, actor=admin, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
