"""Calls from Sonara to modules: signed, time-limited, size-limited, and isolated from everything else.

Every request carries ``X-Sonara-Module``, ``X-Sonara-Timestamp`` and ``X-Sonara-Signature: sha256=<hex>``, an
HMAC-SHA256 with the module's secret over ``"<timestamp>.<METHOD>.<path>.<body>"``, so a module can verify that
a call comes from its Sonara server. Responses must be JSON objects of at most 1 MB. After five failures in a row
a module is paused for a minute (calls fail fast), so a broken module never slows Sonara down; playback never
calls modules at all.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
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


def paused(module_id: str) -> bool:
    """Whether the module is paused after failing repeatedly (its calls fail fast for a minute)."""
    return _paused(module_id)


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


# --- storage calls (Phase 31: module storage adapters, services/storage/module_adapter.py) ----------------------
#
# Storage calls are signed like every call, but differ from :func:`call` in three ways: an error answer from the module
# ({error, message}: not_found, archived…) is a normal outcome handed back to the adapter, not a failure that pauses
# the module; they hold no database session (playback streams read on their own threads), so the module is read
# once into a :class:`Target`; and two of them carry bytes (``read`` answers a stream, ``PUT objects`` sends one).

STORAGE_PATH = "/storage/{key}/{operation}"
STORAGE_REQUEST_HEADER = "X-Sonara-Storage-Request"
STORAGE_MAX_LIST = 1000
# error code -> HTTP status of a module's storage answers ({"error": code, "message": text})
STORAGE_ERRORS: dict[str, int] = {
    "invalid_request": 400, "invalid_key": 400, "checksum_mismatch": 400, "size_mismatch": 400, "bad_signature": 401,
    "access_denied": 403, "not_found": 404, "method_not_allowed": 405, "archived": 409, "precondition_failed": 412,
    "too_large": 413, "invalid_range": 416, "error": 500, "not_supported": 501, "unavailable": 503,
    "quota_exceeded": 507,
}  # fmt: skip


@dataclass(frozen=True)
class Target:
    """What a storage call needs of a module, read once from the database (``repr`` never shows the secret)."""

    module_id: str
    name: str
    entrypoint: str
    secret: str = field(repr=False)

    @classmethod
    def of(cls, module: Module) -> Target:
        return cls(module.id, module.name, str(module.entrypoint or ""), secret(module))


def storage_path(provider_key: str, operation: str) -> str:
    return PREFIX + STORAGE_PATH.format(key=provider_key, operation=operation)


def _signed(target: Target, method: str, full_path: str, signed: bytes) -> dict[str, str]:
    timestamp = str(int(time.time()))
    return {"X-Sonara-Module": target.module_id, "X-Sonara-Timestamp": timestamp,
            "X-Sonara-Signature": signature(target.secret, timestamp, method, full_path, signed),
            "X-Sonara-Request-Id": uuid.uuid4().hex}  # fmt: skip


def _network_error(target: Target, exc: Exception) -> ModuleCallError:
    if isinstance(exc, httpx.TimeoutException):
        return ModuleCallError("timeout", f"{target.name} didn't answer in time.")
    if isinstance(exc, outbound.UnsafeDestination) and "larger than" in str(exc):
        return ModuleCallError("too_large", f"{target.name} sent an answer that is too large.")
    return ModuleCallError("unreachable", f"{target.name} can't be reached.")


def storage_request_header(config: dict[str, Any], key: str, size: int, sha256_hex: str) -> str:
    """The ``X-Sonara-Storage-Request`` value of an upload: base64url (no padding) of ``{config, key, size, sha256}``."""
    raw = json.dumps({"config": config, "key": key, "size": size, "sha256": sha256_hex}, ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")  # fmt: skip
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _answer(target: Target, status: int, raw: bytes) -> tuple[int, dict[str, Any]]:
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = None
    if not isinstance(data, dict):
        if status < 400:
            raise ModuleCallError("bad_response", f"{target.name} sent an answer Sonara can't read.", status)
        data = {}
    return status, data


def storage_json(target: Target, provider_key: str, operation: str, body: dict[str, Any], *,
                 timeout: float | httpx.Timeout) -> tuple[int, dict[str, Any]]:  # fmt: skip
    """A JSON storage call (test, list, head, copy, delete, usage): ``(status, answer)``. The module's error answers
    come back as they are; network failures and unreadable answers raise :class:`ModuleCallError`. ``body`` holds
    the location's settings, credentials included: it's never logged."""
    full_path = storage_path(provider_key, operation)
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {**_signed(target, "POST", full_path, payload), "Accept": "application/json"}
    try:
        response = outbound.send("POST", target.entrypoint + full_path, content=payload, headers=headers,
                                 allow_private=True, allow_http=True, timeout=timeout, max_bytes=MAX_BYTES)  # fmt: skip
    except (httpx.HTTPError, outbound.UnsafeDestination) as exc:
        raise _network_error(target, exc) from None
    return _answer(target, response.status_code, response.content)


def storage_read(target: Target, provider_key: str, body: dict[str, Any], *,
                 timeout: float | httpx.Timeout) -> outbound.Stream:  # fmt: skip
    """``POST …/read``: the answer's bytes aren't read yet. The caller checks ``status_code`` (200, 206 or an error
    answer) and closes the stream."""
    full_path = storage_path(provider_key, "read")
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {**_signed(target, "POST", full_path, payload), "Content-Type": "application/json",
               "Accept": "application/octet-stream", "Accept-Encoding": "identity"}  # fmt: skip
    try:
        return outbound.stream("POST", target.entrypoint + full_path, content=payload, headers=headers,
                               allow_private=True, allow_http=True, timeout=timeout)  # fmt: skip
    except (httpx.HTTPError, outbound.UnsafeDestination) as exc:
        raise _network_error(target, exc) from None


def storage_write(target: Target, provider_key: str, request_header: str, content: Iterable[bytes], *, size: int,
                  timeout: float | httpx.Timeout) -> tuple[int, dict[str, Any]]:  # fmt: skip
    """``PUT …/objects``: the body is the object's bytes, sent as they come; the signature covers the
    ``X-Sonara-Storage-Request`` header (see :func:`storage_request_header`) instead of the body."""
    full_path = storage_path(provider_key, "objects")
    headers = {**_signed(target, "PUT", full_path, request_header.encode("utf-8")),
               STORAGE_REQUEST_HEADER: request_header, "Content-Type": "application/octet-stream",
               "Content-Length": str(size), "Accept": "application/json"}  # fmt: skip
    try:
        answer = outbound.stream("PUT", target.entrypoint + full_path, content=content, headers=headers,
                                 allow_private=True, allow_http=True, timeout=timeout)  # fmt: skip
        try:
            raw = answer.read(MAX_BYTES)
        finally:
            answer.close()
    except (httpx.HTTPError, outbound.UnsafeDestination) as exc:
        raise _network_error(target, exc) from None
    return _answer(target, answer.status_code, raw)


def _failed(db: Session, module: Module, kind: str, status: str, detail: str, started: float) -> None:
    module.consecutive_failures = (module.consecutive_failures or 0) + 1
    module.last_error = detail[:1000]
    record(db, module, kind, status, detail, int((time.monotonic() - started) * 1000))
    if module.consecutive_failures >= PAUSE_AFTER:
        _pause(module.id)
        if module.health != "unhealthy":
            module.health, module.health_checked_at = "unhealthy", utcnow()
    logger.info("module call failed", extra={"module_id": module.id, "detail": detail[:200]})
