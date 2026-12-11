"""Subsonic apps (Phase 39): your app passwords and Subsonic API keys, and everyone's for administrators.

Signed-in sessions only (Sonara API keys are refused: ``api_keys.DENIED``), and never demo guests.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.core.config import get_settings
from sonara.models import User
from sonara.schemas.subsonic import (
    AdminCredentialOut,
    AdminCredentialPage,
    CredentialCreated,
    CredentialIn,
    CredentialOut,
    MeSubsonicOut,
)
from sonara.services import audit
from sonara.services.subsonic import config, credentials

router = APIRouter(tags=["subsonic"])
SubsonicUser = Annotated[User, Depends(require("subsonic.use"))]
UserAdmin = Annotated[User, Depends(require("users.manage"))]
_NO_DEMO = [Depends(no_demo("account"))]


@router.get("/me/subsonic", response_model=MeSubsonicOut, dependencies=_NO_DEMO)
def get_mine(db: DB, user: SubsonicUser) -> MeSubsonicOut:
    """What to type into a Subsonic app (server address, username) and your credentials (never their secrets)."""
    state = config.settings(db)
    return MeSubsonicOut(enabled=state.enabled, token_auth=state.token_auth, username=user.username,
                         server_url=get_settings().public_url or None,
                         credentials=[CredentialOut.of(c) for c in credentials.list_for(db, user)])  # fmt: skip


@router.post(
    "/me/subsonic/credentials",
    status_code=status.HTTP_201_CREATED,
    response_model=CredentialCreated,
    dependencies=_NO_DEMO,
)
def create_credential(body: CredentialIn, db: DB, user: SubsonicUser, ip: ClientIP) -> CredentialCreated:
    """A new app password or Subsonic API key; the secret is in this response only. 409 at 20 live credentials."""
    credential, secret = credentials.create(db, user, name=body.name, kind=body.kind)
    audit.record(db, "subsonic.credential_create", actor=user, target_type="subsonic_credential",
                 target_id=credential.id, ip_address=ip, details={"kind": credential.kind})  # fmt: skip
    return CredentialCreated(credential=CredentialOut.of(credential), secret=secret)


@router.delete(
    "/me/subsonic/credentials/{credential_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    dependencies=_NO_DEMO,
)
def revoke_credential(credential_id: uuid.UUID, db: DB, user: SubsonicUser, ip: ClientIP) -> Response:
    """Revoke a credential (apps using it stop at once); deleting one already revoked removes it."""
    credential, deleted = credentials.revoke(db, credential_id, owner=user)
    audit.record(db, "subsonic.credential_delete" if deleted else "subsonic.credential_revoke", actor=user,
                 target_type="subsonic_credential", target_id=credential_id, ip_address=ip,
                 details={"kind": credential.kind})  # fmt: skip
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/subsonic/credentials", response_model=AdminCredentialPage)
def list_everyones(
    db: DB,
    _: UserAdmin,
    user_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
) -> AdminCredentialPage:
    """Everyone's app passwords and API keys, newest first, with their owners (never secrets)."""
    rows, next_cursor = credentials.list_all(db, user_id=user_id, limit=limit, cursor=cursor)
    return AdminCredentialPage(
        items=[AdminCredentialOut.of_owned(c, u) for c, u in rows], next_cursor=next_cursor
    )


@router.delete(
    "/subsonic/credentials/{credential_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response
)
def revoke_anyones(credential_id: uuid.UUID, db: DB, admin: UserAdmin, ip: ClientIP) -> Response:
    """Revoke anyone's credential; deleting one already revoked removes it."""
    credential, deleted = credentials.revoke(db, credential_id, owner=None)
    audit.record(db, "subsonic.credential_delete" if deleted else "subsonic.credential_revoke", actor=admin,
                 target_type="subsonic_credential", target_id=credential_id, ip_address=ip,
                 details={"kind": credential.kind, "user_id": str(credential.user_id)})  # fmt: skip
    return Response(status_code=status.HTTP_204_NO_CONTENT)
