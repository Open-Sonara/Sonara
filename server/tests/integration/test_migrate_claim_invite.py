"""Sonara Migration (Phase 38): what the register page learns from a claim invitation (``GET /auth/invites/{token}``).
A claim invitation names the inactive account registering takes over (its username and display name) and whether a
migration set it up with imported data. Ordinary invitations carry no claim, and nothing is said about an invitation
that can't be used: unknown, revoked, expired, used, or bound to an account that is in use by now."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Invite, MigrationSource, User
from sonara.services import accounts as people
from sonara.services import auth
from sonara.services.migrate import mappings
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration
API = "/api/v1"
INVALID = {"valid": False, "role": None, "email": None, "expires_at": None, "claim": None}


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _guest(app: Any) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return ApiClient(raw)


def _inactive(db: Session, name: str) -> User:
    return people.create_inactive_user(
        db, username_hint=name, display_name=name, role_codes=["user"], actor=_admin(db)
    )


def test_claim_invitations_name_the_account_and_say_it_holds_imported_data(
    client: TestClient, app: Any, db: Session
) -> None:
    admin = complete_setup(client)
    guest = _guest(app)

    # an ordinary invitation carries no claim
    ordinary = admin.post(f"{API}/invites", json={"role": "user", "expires_in_hours": 1})
    assert ordinary.status_code == 201, ordinary.text
    checked = guest.get(f"{API}/auth/invites/{ordinary.json()['token']}").json()
    assert checked["valid"] is True and checked["claim"] is None

    # an account a migration made for someone's account in another app
    bob = _inactive(db, "Bob Builder")
    source = MigrationSource(
        adapter="center_server", name="Old server", owner_id=_admin(db).id, scope="server"
    )
    db.add(source)
    db.flush()
    mappings.upsert(db, source.id, "user", "u2", dest_type="user", dest_id=bob.id, state="verified", method="manual",
                    details={"action": "create"})  # fmt: skip
    token = auth.create_claim_invite(db, actor=_admin(db), user=bob).token
    # an inactive account an administrator set up without a migration behind it
    carol = _inactive(db, "carol")
    carol_token = auth.create_claim_invite(db, actor=_admin(db), user=carol, email="carol@example.org").token
    db.commit()

    checked = guest.get(f"{API}/auth/invites/{token}").json()
    assert checked["valid"] is True and checked["role"] == "user" and checked["email"] is None
    assert checked["claim"] == {"username": "bob.builder", "display_name": "Bob Builder", "imported": True}
    checked = guest.get(f"{API}/auth/invites/{carol_token}").json()
    assert checked["email"] == "carol@example.org"
    assert checked["claim"] == {"username": "carol", "display_name": "carol", "imported": False}

    # once used, nothing about the account is told any more
    claimed = guest.post(f"{API}/auth/register", json={"username": "bobby", "password": "bobs-own-password-1",
                                                       "invite_token": token})  # fmt: skip
    assert claimed.status_code == 201, claimed.text
    assert _guest(app).get(f"{API}/auth/invites/{token}").json() == INVALID


def test_claim_invitations_that_cant_be_used_say_nothing(client: TestClient, app: Any, db: Session) -> None:
    complete_setup(client)
    guest = _guest(app)
    revoked, expired, in_use = _inactive(db, "dave"), _inactive(db, "erin"), _inactive(db, "frank")
    tokens: dict[str, str] = {}
    for name, account in (("revoked", revoked), ("expired", expired), ("in_use", in_use)):
        created = auth.create_claim_invite(db, actor=_admin(db), user=account)
        tokens[name] = created.token
        if name == "revoked":
            auth.revoke_invite(db, created.invite.id, actor=_admin(db), ip_address=None)
        elif name == "expired":
            created.invite.expires_at = utcnow() - timedelta(minutes=1)
    # the account was put to use another way (an administrator activated it and set a password)
    in_use.is_active = True
    in_use.password_set = True
    db.commit()

    for token in tokens.values():
        assert guest.get(f"{API}/auth/invites/{token}").json() == INVALID
    assert guest.get(f"{API}/auth/invites/not-a-real-token").json() == INVALID
    # registering with them is refused too
    for token in tokens.values():
        refused = guest.post(f"{API}/auth/register", json={"username": "someone", "password": "a-strong-password-1",
                                                           "invite_token": token})  # fmt: skip
        assert refused.status_code == 403, refused.text
    assert db.scalar(select(Invite).where(Invite.user_id == in_use.id)) is not None
