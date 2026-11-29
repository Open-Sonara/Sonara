"""Calls from Sonara to modules: signed, time-limited, size-limited, and isolated from everything else.

Every request carries ``X-Sonara-Module``, ``X-Sonara-Timestamp`` and ``X-Sonara-Signature: sha256=<hex>``, an
HMAC-SHA256 with the module's secret over ``"<timestamp>.<METHOD>.<path>.<body>"``, so a module can verify that
a call comes from its Sonara server. Responses must be JSON objects of at most 1 MB. After five failures in a row
a module is paused for a minute (calls fail fast), so a broken module never slows Sonara down; playback never
calls modules at all.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import uuid
from typing import Any

import httpx
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.crypto import decrypt_secret
from sonara.core.timeutil import utcnow
from sonara.models import Module, ModuleHealthRecord

logger = logging.getLogger(__name__)
PREFIX = "/sonara/v1"
MAX_BYTES = 1_000_000
PAUSE_AFTER = 5
PAUSE_S = 60
KEEP_RECORDS = 500


class ModuleCallError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def secret(module: Module) -> str:
    return decrypt_secret(module.secret_encrypted)


def signature(key: str, timestamp: str, method: str, path: str, body: bytes) -> str:
    message = f"{timestamp}.{method.upper()}.{path}.".encode() + body
    return "sha256=" + hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _paused(module_id: str) -> bool:
    try:
        from sonara.core.redis import get_redis

        return bool(get_redis().exists(f"modules:paused:{module_id}"))
    except Exception:
        return False


def _pause(module_id: str) -> None:
    try:
        from sonara.core.redis import get_redis

        get_redis().set(f"modules:paused:{module_id}", "1", ex=PAUSE_S)
    except Exception:
        logger.debug("could not pause module", exc_info=True)


def record(db: Session, module: Module, kind: str, status: str, detail: str | None = None,
           duration_ms: int | None = None) -> None:  # fmt: skip
    db.add(ModuleHealthRecord(module_id=module.id, kind=kind, status=status, detail=(detail or None) and detail[:2000],
                              duration_ms=duration_ms))  # fmt: skip


def call(db: Session, module: Module, method: str, path: str, body: dict[str, Any] | None = None, *,
         kind: str = "call", timeout: float = 5.0, user_id: uuid.UUID | None = None,
         require_enabled: bool = True, max_bytes: int = MAX_BYTES) -> dict[str, Any]:  # fmt: skip
    """Call ``<entrypoint>/sonara/v1<path>`` and return its JSON object, or raise :class:`ModuleCallError`.
    ``max_bytes`` caps the answer (never above :data:`MAX_BYTES`)."""
    if require_enabled and module.status != "enabled":
        raise ModuleCallError("disabled", f"{module.name} is not enabled.")
    if not module.entrypoint:
        raise ModuleCallError("static", f"{module.name} has no service to call (a static module).")
    if _paused(module.id):
        raise ModuleCallError("paused", f"{module.name} failed repeatedly; it is paused for a minute.")
    full_path = PREFIX + path
    payload = (
        json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if body is not None
        else b""
    )
    timestamp = str(int(time.time()))
    headers = {"X-Sonara-Module": module.id, "X-Sonara-Timestamp": timestamp,
               "X-Sonara-Signature": signature(secret(module), timestamp, method, full_path, payload),
               "X-Sonara-Request-Id": uuid.uuid4().hex, "Accept": "application/json"}  # fmt: skip
    if user_id is not None:
        headers["X-Sonara-User"] = str(user_id)
    started = time.monotonic()
    try:
        response = outbound.send(method, str(module.entrypoint) + full_path, content=payload if body is not None else None,
                                 headers=headers, allow_private=True, allow_http=True, timeout=timeout,
                                 max_bytes=min(max_bytes, MAX_BYTES))  # fmt: skip
    except httpx.TimeoutException as exc:
        _failed(db, module, kind, "timeout", f"{method} {path}: no answer within {timeout:g} s", started)
        raise ModuleCallError("timeout", f"{module.name} did not answer in time.") from exc
    except (httpx.HTTPError, outbound.UnsafeDestination) as exc:
        _failed(db, module, kind, "error", f"{method} {path}: {exc}", started)
        if isinstance(exc, outbound.UnsafeDestination) and "larger than" in str(exc):
            raise ModuleCallError("too_large", f"{module.name} sent an answer that is too large.") from exc
        raise ModuleCallError("unreachable", f"{module.name} can't be reached.") from exc
    elapsed = int((time.monotonic() - started) * 1000)
    if response.status_code >= 400:
        detail = f"{method} {path}: HTTP {response.status_code} {response.text[:300]}"
        _failed(db, module, kind, "error", detail, started)
        raise ModuleCallError("refused", f"{module.name} answered with an error ({response.status_code}).",
                              response.status_code)  # fmt: skip
    try:
        data = response.json() if response.content else {}
    except ValueError as exc:
        _failed(db, module, kind, "error", f"{method} {path}: the answer is not JSON", started)
        raise ModuleCallError("bad_response", f"{module.name} sent an answer Sonara can't read.") from exc
    if not isinstance(data, dict):
        _failed(db, module, kind, "error", f"{method} {path}: the answer is not a JSON object", started)
        raise ModuleCallError("bad_response", f"{module.name} sent an answer Sonara can't read.")
    module.consecutive_failures = 0
    if kind != "ui":  # UI reads are frequent; keep the log for what matters
        record(db, module, kind, "ok", f"{method} {path}", elapsed)
    return data


def get_file(db: Session, module: Module, path: str, *, max_bytes: int) -> bytes:
    """Download a file from ``<entrypoint>/sonara/v1<path>`` (signed GET), e.g. a custom component file."""
    if not module.entrypoint:
        raise ModuleCallError("static", f"{module.name} has no service to call (a static module).")
    full_path = PREFIX + path
    timestamp = str(int(time.time()))
    headers = {"X-Sonara-Module": module.id, "X-Sonara-Timestamp": timestamp,
               "X-Sonara-Signature": signature(secret(module), timestamp, "GET", full_path, b""),
               "X-Sonara-Request-Id": uuid.uuid4().hex}  # fmt: skip
    started = time.monotonic()
    try:
        response = outbound.send("GET", module.entrypoint + full_path, headers=headers, allow_private=True,
                                 allow_http=True, timeout=20.0, max_bytes=max_bytes)  # fmt: skip
    except (httpx.HTTPError, outbound.UnsafeDestination) as exc:
        _failed(db, module, "lifecycle", "error", f"GET {path}: {exc}", started)
        raise ModuleCallError("unreachable", f"{module.name} can't be reached.") from exc
    if response.status_code != 200:
        _failed(db, module, "lifecycle", "error", f"GET {path}: HTTP {response.status_code}", started)
        raise ModuleCallError("refused", f"{module.name} answered with an error ({response.status_code}).",
                              response.status_code)  # fmt: skip
    return response.content


def _failed(db: Session, module: Module, kind: str, status: str, detail: str, started: float) -> None:
    module.consecutive_failures = (module.consecutive_failures or 0) + 1
    module.last_error = detail[:1000]
    record(db, module, kind, status, detail, int((time.monotonic() - started) * 1000))
    if module.consecutive_failures >= PAUSE_AFTER:
        _pause(module.id)
        if module.health != "unhealthy":
            module.health, module.health_checked_at = "unhealthy", utcnow()
    logger.info("module call failed", extra={"module_id": module.id, "detail": detail[:200]})
