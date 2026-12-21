"""Sessions, login, registration and invitations."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import (
    AccountDisabled,
    Forbidden,
    InvalidCredentials,
    NotFound,
    RegistrationClosed,
    ValidationFailed,
)
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.security import (
    hash_password,
    hash_token,
    new_token,
    password_needs_rehash,
    verify_password,
)
from sonara.core.timeutil import utcnow
from sonara.models import AuthSession, Invite, MigrationSourceMapping, User
from sonara.services import accounts, audit, connections
from sonara.services.permissions import SELF_REGISTRATION_ROLES
from sonara.services.settings import AccountSettings, SetupState, get_group

# last_seen_at is refreshed at most this often to avoid a write on every request.
_TOUCH_INTERVAL = timedelta(minutes=5)


@dataclass(slots=True)
class IssuedSession:
    session: AuthSession
    token: str


def _truncate(value: str | None, length: int) -> str | None:
    return value[:length] if value else None


def create_session(
    db: Session,
    user: User,
    *,
    user_agent: str | None,
    ip_address: str | None,
    persistent: bool = True,
) -> IssuedSession:
    settings = get_settings()
    now = utcnow()
    token = new_token()
    session = AuthSession(
        user_id=user.id,
        token_hash=hash_token(token),
        csrf_token=new_token(24),
        user_agent=_truncate(user_agent, 512),
        ip_address=ip_address,
        persistent=persistent,
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(days=settings.session_absolute_days),
    )
    session.user = user
    db.add(session)
    db.flush()
    return IssuedSession(session, token)


def _is_live(session: AuthSession, now: datetime) -> bool:
    idle_limit = timedelta(days=get_settings().session_idle_days)
    return session.revoked_at is None and session.expires_at > now and session.last_seen_at + idle_limit > now


def resolve_session(db: Session, token: str, *, ip_address: str | None = None) -> AuthSession | None:
    """Return the live session for ``token`` or ``None``. Refreshes the sliding-expiry anchor."""
    if not token or len(token) > 256:
        return None
    session = db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    now = utcnow()
    if session is None or not _is_live(session, now) or not session.user.is_active:
        return None
    if now - session.last_seen_at > _TOUCH_INTERVAL:
        session.last_seen_at = now
        if ip_address:
            session.ip_address = ip_address
        db.flush()
    return session


def rotate_session(
    db: Session, current: AuthSession, *, user_agent: str | None, ip_address: str | None
) -> IssuedSession:
    # Its open connections aren't told: they end within a minute, when the browser has its new cookie
    current.revoked_at = utcnow()
    issued = create_session(
        db, current.user, user_agent=user_agent, ip_address=ip_address, persistent=current.persistent
    )
    # Keep the absolute lifetime anchored to the original login.
    issued.session.expires_at = current.expires_at
    return issued


def revoke_session(db: Session, session: AuthSession) -> None:
    if session.revoked_at is None:
        session.revoked_at = utcnow()
        db.flush()
        connections.recheck(db, session.user_id)


def revoke_user_sessions(
    db: Session, user_id: uuid.UUID, *, except_session_id: uuid.UUID | None = None
) -> int:
    stmt = (
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    if except_session_id is not None:
        stmt = stmt.where(AuthSession.id != except_session_id)
    result = db.execute(stmt.execution_options(synchronize_session=False))
    db.expire_all()
    connections.recheck(db, user_id)
    return int(getattr(result, "rowcount", 0) or 0)


def list_sessions(db: Session, user_id: uuid.UUID) -> list[AuthSession]:
    now = utcnow()
    rows = db.scalars(
        select(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None), AuthSession.expires_at > now)
        .order_by(AuthSession.last_seen_at.desc())
    )
    return [s for s in rows if _is_live(s, now)]


def get_own_session(db: Session, user_id: uuid.UUID, session_id: uuid.UUID) -> AuthSession:
    session = db.get(AuthSession, session_id)
    if session is None or session.user_id != user_id or session.revoked_at is not None:
        raise NotFound("Session not found.")
    return session


def purge_expired_sessions(db: Session, *, older_than_days: int = 7) -> int:
    """Delete sessions that expired or were revoked more than ``older_than_days`` ago."""
    cutoff = utcnow() - timedelta(days=older_than_days)
    idle_cutoff = cutoff - timedelta(days=get_settings().session_idle_days)
    result = db.execute(
        delete(AuthSession).where(
            or_(
                AuthSession.expires_at < cutoff,
                AuthSession.revoked_at < cutoff,
                AuthSession.last_seen_at < idle_cutoff,
            )
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)


def describe_agent(user_agent: str | None) -> str:
    """A short, human description of a browser user agent, like "Firefox on Windows"."""
    ua = user_agent or ""
    browser = next((name for token, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                              ("Chrome/", "Chrome"), ("Safari/", "Safari")) if token in ua), None)  # fmt: skip
    system = next((name for token, name in (("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iOS"),
                                             ("iPad", "iPadOS"), ("Mac OS X", "macOS"), ("CrOS", "ChromeOS"),
                                             ("Linux", "Linux")) if token in ua), None)  # fmt: skip
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or (ua[:60] if ua else "an unknown device")


def note_sign_in(db: Session, user: User, session: AuthSession, *, method: str = "password") -> None:
    """Tell the user about a sign-in from a browser and address not seen on their account in 90 days."""
    from sonara.services import notifications

    since = utcnow() - timedelta(days=90)
    earlier = select(AuthSession.id).where(AuthSession.user_id == user.id, AuthSession.id != session.id,
                                           AuthSession.created_at >= since)  # fmt: skip
    if db.scalar(earlier.limit(1)) is None:
        return  # first sign-in in a long time (or ever): nothing to compare with
    seen = earlier.where(AuthSession.user_agent == session.user_agent)
    if session.ip_address:
        seen = seen.where(AuthSession.ip_address == session.ip_address)
    if db.scalar(seen.limit(1)) is not None:
        return
    where = describe_agent(session.user_agent)
    body = f"{where}" + (f" from {session.ip_address}" if session.ip_address else "")
    if method != "password":
        body += f" ({method})"
    notifications.notify(db, user.id, "account", "New sign-in to your account",
                         body + ". If this wasn't you, change your password and sign out other sessions.",
                         data={"session_id": str(session.id)})  # fmt: skip


# --- Login ----------------------------------------------------------------------------------


def _login_limits(login: str, ip_address: str | None) -> tuple[Limit, ...]:
    """Failed sign-ins are limited per account and address (strict), per address, and per account overall at
    five times the strict limit. Someone guessing from one address can't lock the real user out, and guessing
    spread over many addresses is still capped."""
    settings = get_settings()
    window = settings.login_rate_limit_window_s
    account = login.strip().lower()[:254]
    limits = [
        Limit(f"login:user-ip:{account}:{ip_address or '-'}", settings.login_rate_limit_per_user, window),
        Limit(f"login:user:{account}", settings.login_rate_limit_per_user * 5, window),
    ]
    if ip_address:
        limits.append(Limit(f"login:ip:{ip_address}", settings.login_rate_limit_per_ip, window))
    return tuple(limits)


def authenticate(
    db: Session,
    limiter: RateLimiter,
    *,
    login: str,
    password: str,
    ip_address: str | None,
) -> User:
    limits = _login_limits(login, ip_address)
    limiter.consume(*limits)  # counted up front, atomically; refunded below when the password is right
    user = accounts.find_by_login(db, login)
    valid = verify_password(user.password_hash if user else None, password)
    if not valid or user is None or user.kind != "person":
        # In its own transaction: the request's is rolled back by the error raised below.
        audit.record_separately(
            "auth.login_failed",
            actor=user,
            target_type="user" if user else None,
            target_id=user.id if user else None,
            ip_address=ip_address,
            details={"login": login[:254]},
        )
        raise InvalidCredentials("Incorrect username or password.")
    if not user.is_active:
        raise AccountDisabled("This account has been disabled. Contact your administrator.")
    limiter.reset(limits[0])
    limiter.refund(*limits[1:])
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = utcnow()
    audit.record(db, "auth.login", actor=user, target_type="user", target_id=user.id, ip_address=ip_address)
    return user


def change_password(
    db: Session,
    user: User,
    *,
    current_password: str,
    new_password: str,
    keep_session_id: uuid.UUID | None,
    ip_address: str | None,
) -> None:
    if user.password_set and not verify_password(user.password_hash, current_password):
        raise ValidationFailed({"current_password": ["is incorrect"]})
    accounts.validate_password(new_password, user.username, field="new_password")
    user.password_hash = hash_password(new_password)
    user.password_changed_at = utcnow()
    user.password_set = True
    db.flush()
    revoke_user_sessions(db, user.id, except_session_id=keep_session_id)
    audit.record(
        db, "auth.password_change", actor=user, target_type="user", target_id=user.id, ip_address=ip_address
    )
    from sonara.services import notifications

    notifications.notify(db, user.id, "account", "Your password was changed",
                         "Your other sessions were signed out.")  # fmt: skip


# --- Invites & registration ----------------------------------------------------------------


@dataclass(slots=True)
class CreatedInvite:
    invite: Invite
    token: str


def invite_status(invite: Invite, now: datetime | None = None) -> str:
    now = now or utcnow()
    if invite.revoked_at is not None:
        return "revoked"
    if invite.used_at is not None:
        return "used"
    if invite.expires_at <= now:
        return "expired"
    return "pending"


def create_invite(
    db: Session,
    *,
    actor: User,
    role_code: str,
    email: str | None,
    expires_in_hours: int,
    ip_address: str | None,
) -> CreatedInvite:
    (role,) = accounts.get_roles(db, [role_code])
    token = new_token()
    invite = Invite(
        token_hash=hash_token(token),
        created_by_id=actor.id,
        role_id=role.id,
        email=accounts.normalize_email(email),
        expires_at=utcnow() + timedelta(hours=expires_in_hours),
    )
    invite.role = role
    invite.created_by = actor
    db.add(invite)
    db.flush()
    audit.record(
        db,
        "invite.create",
        actor=actor,
        target_type="invite",
        target_id=invite.id,
        ip_address=ip_address,
        details={"role": role.code, "expires_in_hours": expires_in_hours},
    )
    return CreatedInvite(invite, token)


CLAIM_HOURS = 14 * 24  # a claim invitation lasts two weeks unless the administrator chooses otherwise


def create_claim_invite(db: Session, *, actor: User, user: User, email: str | None = None,
                        expires_in_hours: int = CLAIM_HOURS, ip_address: str | None = None) -> CreatedInvite:  # fmt: skip
    """A claim invitation (Phase 38, Sonara Migration): bound to an inactive account made for someone
    (``invites.user_id``); registering with it sets that account's username, password and details and activates it
    instead of creating another account, so the data imported into it stays theirs. Earlier pending claim
    invitations for the account are revoked (one working link at a time). ``email`` is an address the administrator
    typed (never one from another app); used with that address, it counts as verified like any invitation's."""
    if user.kind != "person" or user.is_active or user.password_set:
        raise ValidationFailed({"user_id": ["only an inactive account that nobody has claimed yet"]})
    if not 1 <= expires_in_hours <= 720:
        raise ValidationFailed({"expires_in_hours": ["between 1 and 720"]})
    now = utcnow()
    db.execute(update(Invite).where(Invite.user_id == user.id, Invite.used_at.is_(None),
                                    Invite.revoked_at.is_(None)).values(revoked_at=now))  # fmt: skip
    role = user.roles[0] if user.roles else accounts.get_roles(db, ["user"])[0]
    token = new_token()
    invite = Invite(token_hash=hash_token(token), created_by_id=actor.id, role_id=role.id,
                    email=accounts.normalize_email(email), expires_at=now + timedelta(hours=expires_in_hours),
                    user_id=user.id)  # fmt: skip
    invite.role = role
    invite.created_by = actor
    db.add(invite)
    db.flush()
    audit.record(db, "invite.create", actor=actor, target_type="invite", target_id=invite.id, ip_address=ip_address,
                 details={"role": role.code, "expires_in_hours": expires_in_hours, "claims_user_id": str(user.id)})  # fmt: skip
    return CreatedInvite(invite, token)


def list_invites(db: Session) -> list[Invite]:
    return list(db.scalars(select(Invite).order_by(Invite.created_at.desc()).limit(500)))


def revoke_invite(db: Session, invite_id: uuid.UUID, *, actor: User, ip_address: str | None) -> None:
    invite = db.get(Invite, invite_id)
    if invite is None:
        raise NotFound("Invite not found.")
    if invite.revoked_at is None and invite.used_at is None:
        invite.revoked_at = utcnow()
        audit.record(
            db, "invite.revoke", actor=actor, target_type="invite", target_id=invite.id, ip_address=ip_address
        )
        db.flush()


def find_valid_invite(db: Session, token: str | None) -> Invite | None:
    if not token or len(token) > 256:
        return None
    invite = db.scalar(
        select(Invite).where(Invite.token_hash == hash_token(token)).with_for_update(of=Invite)
    )
    if invite is None or invite_status(invite) != "pending":
        return None
    return invite


@dataclass(frozen=True, slots=True)
class InviteClaim:
    """The account a claim invitation (Phase 38) takes over, as the register page shows it."""

    username: str
    display_name: str
    # a migration made the account for someone's account in another app, to hold what it imported from there
    imported: bool


@dataclass(frozen=True, slots=True)
class InviteCheck:
    valid: bool
    role: str | None = None
    email: str | None = None
    expires_at: datetime | None = None
    claim: InviteClaim | None = None


def _claimable(user: User | None) -> bool:
    """Whether a claim invitation's account can still be taken over (the same rule as ``accounts.claim_user``)."""
    return user is not None and user.kind == "person" and not user.is_active and not user.password_set


def check_invite(db: Session, token: str) -> InviteCheck:
    """``GET /auth/invites/{token}``: whether the invitation can be used, with its role, address and expiry. A claim
    invitation (Phase 38) also says whose account registering takes over: its username and display name, and whether
    a migration set it up with imported data. Nothing is said about an invitation that can't be used (unknown,
    expired, revoked or used), and a claim invitation whose account is in use by now is not valid either."""
    invite = find_valid_invite(db, token)
    if invite is None:
        return InviteCheck(valid=False)
    claim: InviteClaim | None = None
    if invite.user_id is not None:
        account = db.get(User, invite.user_id)
        if account is None or not _claimable(account):
            return InviteCheck(valid=False)
        made_by_migration = db.scalar(
            select(MigrationSourceMapping.id)
            .where(MigrationSourceMapping.entity_type == "user", MigrationSourceMapping.dest_type == "user",
                   MigrationSourceMapping.dest_id == account.id)
            .limit(1)
        )  # fmt: skip
        claim = InviteClaim(username=account.username, display_name=account.display_name,
                            imported=made_by_migration is not None)  # fmt: skip
    return InviteCheck(valid=True, role=invite.role.code, email=invite.email, expires_at=invite.expires_at,
                       claim=claim)  # fmt: skip


def registration_open(db: Session) -> bool:
    if get_settings().demo_mode:
        return False  # demo guests are temporary; permanent accounts only by invitation
    setup = get_group(db, "setup", SetupState)
    return setup.completed and get_group(db, "accounts", AccountSettings).public_registration


def register(
    db: Session,
    limiter: RateLimiter,
    *,
    username: str,
    password: str,
    display_name: str | None,
    email: str | None,
    invite_token: str | None,
    ip_address: str | None,
) -> User:
    if ip_address:
        reg_limit = Limit(f"register:ip:{ip_address}", get_settings().login_rate_limit_per_ip, 3600)
        limiter.consume(reg_limit)
    if not get_group(db, "setup", SetupState).completed:
        raise RegistrationClosed("Registration opens after the initial setup is complete.")
    invite = find_valid_invite(db, invite_token) if invite_token else None
    if invite_token and invite is None:
        raise Forbidden("This invitation is invalid, expired or already used.")
    if invite is not None:
        if invite.email and accounts.normalize_email(email) != invite.email:
            raise ValidationFailed({"email": ["must match the address this invitation was sent to"]})
        if invite.user_id is not None:
            return _claim(db, invite, username=username, password=password, display_name=display_name,
                          email=email, ip_address=ip_address)  # fmt: skip
        role_code = invite.role.code
    else:
        account_settings = get_group(db, "accounts", AccountSettings)
        if not account_settings.public_registration or get_settings().demo_mode:
            raise RegistrationClosed("Registration is by invitation only.")
        role_code = account_settings.default_role
        if role_code not in SELF_REGISTRATION_ROLES:
            role_code = "user"
    user = accounts.create_user(
        db,
        username=username,
        password=password,
        display_name=display_name,
        email=email,
        role_codes=[role_code],
        ip_address=ip_address,
        # An invitation sent to an address, and used with that address, verifies it.
        email_verified=invite is not None and invite.email is not None,
    )
    if invite is not None:
        invite.used_at = utcnow()
        invite.used_by_id = user.id
        db.flush()
    audit.record(
        db,
        "auth.register",
        actor=user,
        target_type="user",
        target_id=user.id,
        ip_address=ip_address,
        details={"via_invite": invite is not None, "role": role_code},
    )
    return user


def _claim(db: Session, invite: Invite, *, username: str, password: str, display_name: str | None,
           email: str | None, ip_address: str | None) -> User:  # fmt: skip
    """Registering with a claim invitation: the bound inactive account becomes the person's (Phase 38)."""
    user = db.get(User, invite.user_id) if invite.user_id else None
    if user is None:
        raise Forbidden("This invitation is invalid, expired or already used.")
    accounts.claim_user(db, user, username=username, password=password, display_name=display_name, email=email,
                        email_verified=invite.email is not None)  # fmt: skip
    invite.used_at = utcnow()
    invite.used_by_id = user.id
    db.flush()
    audit.record(db, "auth.register", actor=user, target_type="user", target_id=user.id, ip_address=ip_address,
                 details={"via_invite": True, "claimed": True, "role": invite.role.code})  # fmt: skip
    from sonara.services import hooks

    hooks.emit(db, "user.created", {"user_id": str(user.id), "username": user.username})
    return user
