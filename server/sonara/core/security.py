"""Password hashing and opaque token helpers."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from functools import lru_cache

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from sonara.core.config import get_settings

# A valid Argon2id hash of a random string, used to equalize timing when a user does not exist.
_DUMMY_PASSWORD = "sonara-timing-equalizer"  # noqa: S105 - not a credential


@lru_cache
def _hasher() -> PasswordHasher:
    if get_settings().environment == "test":
        # Cheap parameters keep the test suite fast. Never used outside tests.
        return PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1, type=Type.ID)
    # RFC 9106 "second recommended option" (low-memory): t=3, m=64 MiB, p=4.
    return PasswordHasher(
        time_cost=3, memory_cost=65536, parallelism=4, hash_len=32, salt_len=16, type=Type.ID
    )


@lru_cache
def _dummy_hash() -> str:
    return _hasher().hash(_DUMMY_PASSWORD)


def hash_password(password: str) -> str:
    return _hasher().hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Constant-ish-time verification. A ``None`` hash still performs a full hash computation."""
    try:
        return _hasher().verify(password_hash or _dummy_hash(), password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher().check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def new_token(nbytes: int = 32) -> str:
    """Return a URL-safe random token with ``nbytes`` of entropy."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> bytes:
    """Tokens are high-entropy, so a fast hash is appropriate (no need for a KDF)."""
    return hashlib.sha256(token.encode("utf-8")).digest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
