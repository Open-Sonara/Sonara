"""The ``vault`` settings group and the internal ``vault_recovery`` state, read often (every protected operation,
every job claim): cached for a few seconds per process and dropped when an administrator saves the group (the
settings API calls ``invalidate``) or when the recovery state is written through ``put_recovery``."""

from __future__ import annotations

import threading
import time

from sqlalchemy.orm import Session

from sonara.services.settings import VaultRecoveryState, VaultSettings, get_group, put_group

_lock = threading.Lock()
_cache: dict[str, tuple[float, VaultSettings | VaultRecoveryState]] = {}
_TTL_S = 5.0


def settings(db: Session) -> VaultSettings:
    """The ``vault`` settings group (cached for 5 s)."""
    value = _cached("vault")
    if isinstance(value, VaultSettings):
        return value
    fresh = get_group(db, "vault", VaultSettings)
    _store("vault", fresh)
    return fresh


def recovery(db: Session) -> VaultRecoveryState:
    """The recovery-mode state (cached for 5 s; ``recovery_mode.is_active`` reads this)."""
    value = _cached("vault_recovery")
    if isinstance(value, VaultRecoveryState):
        return value
    fresh = get_group(db, "vault_recovery", VaultRecoveryState)
    _store("vault_recovery", fresh)
    return fresh


def put_recovery(db: Session, state: VaultRecoveryState) -> VaultRecoveryState:
    """Write the recovery state and drop the cache (this process now, the others within 5 s)."""
    saved = put_group(db, "vault_recovery", state)
    invalidate()
    assert isinstance(saved, VaultRecoveryState)
    return saved


def invalidate() -> None:
    with _lock:
        _cache.clear()


def _cached(key: str) -> VaultSettings | VaultRecoveryState | None:
    with _lock:
        entry = _cache.get(key)
        if entry is not None and time.monotonic() - entry[0] < _TTL_S:
            return entry[1]
    return None


def _store(key: str, value: VaultSettings | VaultRecoveryState) -> None:
    with _lock:
        _cache[key] = (time.monotonic(), value)
