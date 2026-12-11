"""Optional two-factor sign-in with an authenticator app (TOTP) and single-use recovery codes.

Setting up needs the password; the secret only becomes active after a code from the app has been entered,
which proves the app was set up correctly. Sign-in with a password then stops halfway: ``/auth/login``
answers ``two_factor_required`` with a short-lived challenge, and ``/auth/login/2fa`` finishes with a code
from the app or a recovery code. A code can't be used twice. Single sign-on (OpenID Connect) leaves the
second factor to the identity provider.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from sonara.core import totp
from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import ChallengeExpired, Conflict, InvalidCode, ValidationFailed
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.core.security import verify_password
from sonara.core.timeutil import utcnow
from sonara.models import TwoFactor, User
from sonara.services import audit

RECOVERY_CODES = 10
CHALLENGE_TTL_S = 300
CHALLENGE_ATTEMPTS = 5
_CHALLENGE_KEY = "2fa:challenge:"


def _hash(code: str) -> str:
    normalized = "".join(ch for ch in code.lower() if ch.isalnum())
    return hashlib.sha256(normalized.encode("ascii", "ignore")).hexdigest()


def _new_recovery_codes() -> list[str]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alike characters
    return ["-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(2))
            for _ in range(RECOVERY_CODES)]  # fmt: skip


def get(db: Session, user: User) -> TwoFactor | None:
    return db.get(TwoFactor, user.id)


def enabled(db: Session, user: User) -> bool:
    row = get(db, user)
    return row is not None and row.enabled_at is not None and row.secret_encrypted is not None


def _check_password(user: User, password: str) -> None:
    if not user.password_set or not verify_password(user.password_hash, password):
        raise ValidationFailed({"password": ["is incorrect"]})


@dataclass(frozen=True, slots=True)
class Setup:
    secret: str
    uri: str


def start_setup(db: Session, user: User, password: str) -> Setup:
    _check_password(user, password)
    if enabled(db, user):
        raise Conflict("Two-factor sign-in is already on. Turn it off first to set up a new app.")
    secret = totp.new_secret()
    row = get(db, user) or TwoFactor(user_id=user.id)
    row.pending_secret_encrypted = encrypt_secret(secret)
    db.add(row)
    db.flush()
    return Setup(secret, totp.provisioning_uri(secret, user.username))


def confirm_setup(db: Session, user: User, code: str, *, keep_session_id: uuid.UUID | None,
                  ip_address: str | None) -> list[str]:  # fmt: skip
    """Turn two-factor sign-in on with a code from the app; returns the recovery codes (shown once)."""
    row = get(db, user)
    if row is None or row.pending_secret_encrypted is None:
        raise Conflict("Start the setup first.")
    secret = decrypt_secret(row.pending_secret_encrypted)
    step = totp.verify(secret, code)
    if step is None:
        raise ValidationFailed({"code": ["doesn't match; check the time on your phone and try again"]})
    codes = _new_recovery_codes()
    row.secret_encrypted, row.pending_secret_encrypted = encrypt_secret(secret), None
    row.enabled_at, row.last_step = utcnow(), step
    row.recovery_codes = [_hash(c) for c in codes]
    db.flush()
    from sonara.services import notifications
    from sonara.services.auth import revoke_user_sessions

    revoke_user_sessions(db, user.id, except_session_id=keep_session_id)
    audit.record(
        db, "auth.2fa_enable", actor=user, target_type="user", target_id=user.id, ip_address=ip_address
    )
    notifications.notify(db, user.id, "account", "Two-factor sign-in was turned on",
                         "Your other sessions were signed out.")  # fmt: skip
    return codes


def check_code(db: Session, user: User, code: str) -> str | None:
    """Accept an app code or an unused recovery code. Returns "totp", "recovery" or None."""
    row = get(db, user)
    if row is None or row.secret_encrypted is None or row.enabled_at is None:
        return None
    step = totp.verify(decrypt_secret(row.secret_encrypted), code, last_step=row.last_step)
    if step is not None:
        row.last_step = step
        db.flush()
        return "totp"
    hashed = _hash(code)
    if len(hashed) == 64 and hashed in row.recovery_codes:
        row.recovery_codes = [h for h in row.recovery_codes if h != hashed]
        db.flush()
        return "recovery"
    return None


def disable(db: Session, user: User, *, password: str, code: str, ip_address: str | None) -> None:
    _check_password(user, password)
    if not enabled(db, user):
        return
    if check_code(db, user, code) is None:
        raise ValidationFailed({"code": ["is not valid"]})
    _remove(db, user, actor=user, ip_address=ip_address)


def reset(db: Session, user: User, *, actor: User, ip_address: str | None) -> None:
    """An administrator turns a user's two-factor sign-in off (for a lost phone and lost recovery codes)."""
    _remove(db, user, actor=actor, ip_address=ip_address)


def _remove(db: Session, user: User, *, actor: User, ip_address: str | None) -> None:
    row = get(db, user)
    if row is not None:
        db.delete(row)
        db.flush()
    from sonara.services import notifications

    audit.record(db, "auth.2fa_disable", actor=actor, target_type="user", target_id=user.id, ip_address=ip_address,
                 details={"by_admin": actor.id != user.id})  # fmt: skip
    by = "by an administrator" if actor.id != user.id else ""
    notifications.notify(db, user.id, "account", f"Two-factor sign-in was turned off {by}".strip(),
                         "Turn it on again in Settings → Account to protect your account.")  # fmt: skip


def new_recovery_codes(db: Session, user: User, password: str) -> list[str]:
    _check_password(user, password)
    row = get(db, user)
    if row is None or row.enabled_at is None:
        raise Conflict("Two-factor sign-in is off.")
    codes = _new_recovery_codes()
    row.recovery_codes = [_hash(c) for c in codes]
    db.flush()
    return codes


# --- sign-in challenge -------------------------------------------------------------------------------------------


def issue_challenge(user: User, *, remember: bool, issue_token: bool) -> str:
    token = secrets.token_urlsafe(32)
    record = {"user_id": str(user.id), "remember": remember, "issue_token": issue_token, "attempts": 0}
    get_redis().set(_CHALLENGE_KEY + _hash(token), json.dumps(record), ex=CHALLENGE_TTL_S)
    return token


@dataclass(frozen=True, slots=True)
class Challenge:
    user_id: uuid.UUID
    remember: bool
    issue_token: bool


def complete_challenge(db: Session, limiter: RateLimiter, token: str, code: str, *,
                       ip_address: str | None) -> tuple[User, Challenge, str]:  # fmt: skip
    """Check the code for a sign-in challenge. Returns the user, the challenge and the method used."""
    key = _CHALLENGE_KEY + _hash(token)
    client = get_redis()
    raw = client.get(key)
    if not raw:
        raise ChallengeExpired("This sign-in has expired. Enter your password again.")
    record = json.loads(raw)
    user = db.get(User, uuid.UUID(record["user_id"]))
    if user is None or not user.is_active:
        client.delete(key)
        raise ChallengeExpired("This sign-in has expired. Enter your password again.")
    limits = (Limit(f"2fa:user:{user.id}", 10, 900), Limit(f"2fa:user-day:{user.id}", 30, 86400))
    limiter.consume(*limits)
    attempts_key = key + ":attempts"
    attempts = int(client.incr(attempts_key))
    client.expire(attempts_key, CHALLENGE_TTL_S)
    if attempts > CHALLENGE_ATTEMPTS:
        client.delete(key)
        raise ChallengeExpired("Too many wrong codes. Enter your password again.")
    method = check_code(db, user, code)
    if method is None:
        record["attempts"] = attempts
        if attempts >= CHALLENGE_ATTEMPTS:
            client.delete(key)
            # In their own transactions: the request's is rolled back by the error raised.
            audit.record_separately("auth.2fa_failed", actor=user, target_type="user", target_id=user.id,
                                    ip_address=ip_address, details={"challenge_closed": True})  # fmt: skip
            raise ChallengeExpired("Too many wrong codes. Enter your password again.")
        ttl = client.ttl(key)
        client.set(key, json.dumps(record), ex=ttl if isinstance(ttl, int) and ttl > 0 else CHALLENGE_TTL_S)
        audit.record_separately(
            "auth.2fa_failed", actor=user, target_type="user", target_id=user.id, ip_address=ip_address
        )
        raise InvalidCode("That code isn't right.")
    client.delete(key)
    limiter.reset(limits[0])
    limiter.refund(limits[1])
    return user, Challenge(user.id, bool(record["remember"]), bool(record["issue_token"])), method
