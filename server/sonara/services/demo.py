"""Demo mode (``SONARA_DEMO_MODE``): a public demo server visitors can try without an account.

Visitors press "Try the demo" and get a temporary guest account (``users.kind = 'demo'``) with its own session.
Guests can browse and play the whole library and use everything that belongs to them: playlists, smart
playlists, favorites, ratings, history, statistics, layouts, themes, queues, devices and imports. After
``SONARA_DEMO_GUEST_HOURS`` the guest and everything it created are deleted (the scheduler checks every ten
minutes); a burst of visitors is bounded by ``SONARA_DEMO_MAX_GUESTS`` and a per-address limit.

Guests can't change what other people see, bring content in, take audio files out, make the server contact
addresses they type, make anything public, or spend the operator's paid services. Each refusal is one of the
``RESTRICTED`` features (error code ``demo_restricted``), so the web app can label the controls instead of
hiding them. Guests are never listed to other people, and other people are never listed to guests.

The operator's own accounts (the first administrator and anyone invited) are ordinary accounts and are not
restricted. Public registration is closed while demo mode is on; invitations still work.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import NotFound, ServiceUnavailable, SonaraError
from sonara.core.security import hash_password, new_token
from sonara.core.timeutil import utcnow
from sonara.models import Permission, Role, User, UserPreferences
from sonara.models.accounts import UserRole

GUEST_KIND = "demo"
ROLE_CODE = "demo"
# What a guest may do through permissions. Everything else that needs no permission but would let a visitor
# affect other people or the operator is refused per feature (RESTRICTED) for guests.
GUEST_PERMISSIONS = ("library.view", "library.stream", "playlists.create", "imports.create")
RESTRICTED: dict[str, str] = {
    "uploads": "Uploading files (playlist covers)",
    "file_downloads": "Offline downloads (streaming works) and file locations in playlist exports",
    "acquisition": "Finding and requesting music from download sources",
    "outbound": "Subscriptions, feeds, YouTube imports and webhooks (addresses Sonara would contact for you)",
    "public_sharing": "Sharing playlists with other people, public profiles and widgets",
    "account": "Passwords, email, two-step sign-in, linked accounts (Spotify, TIDAL, single sign-on) and API keys",
    "paid_services": "Paid recognition services (recognition modules still work)",
    "shared_changes": "Changes other people would see (fetching lyrics, original recordings, compilation tracks)",
}


class DemoRestricted(SonaraError):
    status_code = 403
    code = "demo_restricted"


@dataclass(frozen=True, slots=True)
class Guest:
    user: User
    expires_at: datetime


def enabled() -> bool:
    return get_settings().demo_mode


def is_guest(user: User | None) -> bool:
    return user is not None and user.kind == GUEST_KIND


def refuse(user: User | None, feature: str) -> None:
    """Raise ``demo_restricted`` when a guest tries a restricted feature (no-op for everyone else)."""
    if is_guest(user):
        raise DemoRestricted(
            f"Not available in the demo: {RESTRICTED[feature]}.", details={"feature": feature}
        )


def guest_hours() -> int:
    return get_settings().demo_guest_hours


def expires_at(user: User) -> datetime:
    return user.created_at + timedelta(hours=guest_hours())


def public_info() -> dict[str, Any]:
    """What the sign-in page needs (``GET /auth/demo``)."""
    settings = get_settings()
    return {"enabled": settings.demo_mode, "guest_hours": settings.demo_guest_hours if settings.demo_mode else None,
            "restricted": RESTRICTED if settings.demo_mode else {}}  # fmt: skip


def info_for(user: User) -> dict[str, Any] | None:
    """Demo details for ``GET /auth/me`` (None when demo mode is off)."""
    if not enabled():
        return None
    guest = is_guest(user)
    return {"guest": guest, "expires_at": expires_at(user) if guest else None, "guest_hours": guest_hours(),
            "restricted": RESTRICTED if guest else {}}  # fmt: skip


def _role(db: Session) -> Role:
    role = db.scalar(select(Role).where(Role.code == ROLE_CODE))
    if role is None:
        role = Role(code=ROLE_CODE, name="Demo visitor", is_system=True,
                    description="Temporary guests of the demo (SONARA_DEMO_MODE); removed after a few hours")  # fmt: skip
        db.add(role)
        db.flush()
    wanted = set(GUEST_PERMISSIONS)
    if {p.code for p in role.permissions} != wanted:
        role.permissions = list(db.scalars(select(Permission).where(Permission.code.in_(wanted))))
        db.flush()
    return role


def guest_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User).where(User.kind == GUEST_KIND)) or 0)


def create_guest(db: Session) -> Guest:
    """A new guest account (the caller signs it in). Expired guests are removed first."""
    settings = get_settings()
    if not settings.demo_mode:
        raise NotFound("This server isn't a demo.")
    purge(db)
    if guest_count(db) >= settings.demo_max_guests:
        raise ServiceUnavailable("The demo is full right now. Try again in a few minutes.")
    for _ in range(5):
        username = f"guest-{secrets.token_hex(4)}"
        if db.scalar(select(User.id).where(func.lower(User.username) == username)) is None:
            break
    user = User(username=username, display_name="Demo guest", password_hash=hash_password(new_token()),
                password_set=False, kind=GUEST_KIND, roles=[_role(db)],
                preferences=UserPreferences())  # fmt: skip
    db.add(user)
    db.flush()
    db.refresh(user)  # created_at from the database
    return Guest(user, expires_at(user))


def remove(db: Session, user: User) -> None:
    """Delete one guest now (it signed out) and what it made."""
    from sonara.models import RewindChallenge

    if not is_guest(user):
        return
    db.execute(delete(RewindChallenge).where(RewindChallenge.created_by_id == user.id))
    db.delete(user)
    db.flush()


def purge(db: Session, *, everyone: bool = False) -> int:
    """Delete expired guests and everything they created; every guest when demo mode is off."""
    query = select(User).where(User.kind == GUEST_KIND)
    if enabled() and not everyone:
        query = query.where(User.created_at < utcnow() - timedelta(hours=guest_hours()))
    from sonara.models import RewindChallenge

    guests = list(db.scalars(query.limit(500)).all())
    if guests:
        # what a guest made that would otherwise outlive it (created_by is set to null on delete)
        db.execute(delete(RewindChallenge).where(RewindChallenge.created_by_id.in_([g.id for g in guests])))
    removed = 0
    for user in guests:
        db.delete(user)
        removed += 1
    db.flush()
    if not enabled() or everyone:
        db.execute(delete(Role).where(Role.code == ROLE_CODE, ~exists().where(UserRole.role_id == Role.id)))
    return removed
