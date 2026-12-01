"""The managed cloud gateway (Phase 34, spec §50.21.6 "Managed cloud gateway — strict").

An optional Cloudflare Worker (``deploy/cloud-gateway``) in front of a location's private R2 bucket. When the
location's ``streaming_mode`` is ``"gateway"``, a stream request that passed the usual permission checks answers
``307`` to the Worker with a **playback token** this module signs; the Worker serves the object only within the
token's byte budget, counts range requests exactly (each byte once per token; repeats bounded), limits a user's
simultaneous streams in a Durable Object, and reports what it sent back here. Off by default; nothing here runs
for locations that don't use it.

* **The option**: ``location.options["gateway"] = {"url", "credential_id", "previous_credential_id",
  "max_streams_per_user"}``. The shared secret is a ``storage_credentials`` row of kind ``gateway`` on the
  location's provider (encrypted like every credential, never returned). Rotation: enter a new secret; the
  previous one stays accepted (by the Worker as ``GATEWAY_SECRET_PREVIOUS``, here for callbacks) until it's
  retired. :func:`configure` (``PATCH /storage/locations/{id}`` ``gateway``) and :func:`check_mode`.
* **Tokens**: ``v1.<base64url(claims JSON)>.<base64url(HMAC-SHA256)>``; the claims are listed in
  ``deploy/cloud-gateway/src/token.js``. :func:`token_for` (the contract), :func:`sign`, :func:`verify`.
* **Allowances**: when the enforcement builder's ``storage.quota`` is installed, a token's budget is reserved
  there first (strictly: no reservation, no token) and top-ups reserve more; the final usage report commits what
  was used and refunds the rest. Without it, a token's budget is the file's remaining size (or one grant).
* **Callbacks** (``POST /api/v1/storage/gateway/{location id}/{usage|reserve}``): authenticated by an HMAC of
  ``v1:<kind>:<location id>:<timestamp>:<body>`` with the location's secret (current or previous), timestamps
  within :data:`CALLBACK_WINDOW_S`, each callback id processed once (``storage_gateway_callbacks``; a repeat gets
  the first answer), rate limited per location and per failing address. Usage is recorded as
  ``delivery="gateway"`` exact bytes through metering (when installed) and as location totals in
  :mod:`storage.usage`.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import hashlib
import hmac
import importlib
import json
import logging
import re
import secrets
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import ModuleType
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.crypto import encrypt_secret
from sonara.core.errors import SonaraError, Unauthenticated, ValidationFailed
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import (
    StorageCredential,
    StorageGatewayCallback,
    StorageLocation,
    StorageProvider,
    User,
)
from sonara.services import audit
from sonara.services.storage import credentials, usage
from sonara.services.storage.base import StorageError, validate_key

logger = logging.getLogger("sonara.storage.gateway")

TOKEN_VERSION = "v1"  # noqa: S105 - the format version, not a secret
MIN_SECRET_LENGTH, MAX_SECRET_LENGTH = 32, 512
TOKEN_SKEW_S = 30  # the Worker's default CLOCK_SKEW_SECONDS
CALLBACK_WINDOW_S = 300
GRANT_BYTES = 16 * 1024**2  # what a token starts with and what one top-up adds for open-ended reads
UNKNOWN_SIZE_CAP = 4 * 1024**3  # most a token can be topped up to when the file's size isn't known
SETTLE_GRACE_S = 24 * 3600  # an expired token never reported final is settled this long after it expired
CALLBACKS_KEPT = timedelta(days=7)
MAX_BODY_BYTES = 1024 * 1024
MAX_ENTRIES = 1000
MAX_COUNT = 10**13
PER_LOCATION_PER_MINUTE = 1200
FAILURES_PER_ADDRESS = 30  # wrong signatures per client address per 10 minutes
PURPOSES = ("stream", "prefetch", "offline", "sync")
TRAFFIC_CLASS = {"stream": "interactive", "prefetch": "prefetch", "offline": "offline", "sync": "sync"}
CallbackKind = Literal["usage", "reserve"]

_RECORD = "sonara:gateway:token:{jti}"
_EXPIRY = "sonara:gateway:expiry"
_PRUNE = "sonara:gateway:prune"
_RANGE_START = re.compile(r"^\s*bytes\s*=\s*(\d+)\s*-", re.IGNORECASE)


class GatewayUnavailable(StorageError):
    """The gateway can't be used for this copy right now (its secret can't be read): the stream path tries the
    next copy, as for a provider outage."""

    status_code, code = 503, "gateway_unavailable"


class GatewayRefused(SonaraError):
    """The allowance doesn't cover this stream (no token is made). Never answered by switching to another paid
    copy."""

    status_code, code = 403, "quota_exhausted"


class InvalidToken(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --- the location option --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GatewayConfig:
    url: str
    credential_id: uuid.UUID | None
    previous_credential_id: uuid.UUID | None
    max_streams_per_user: int


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def config_of(location: StorageLocation) -> GatewayConfig | None:
    raw = (location.options or {}).get("gateway")
    if not isinstance(raw, dict) or not raw.get("url"):
        return None
    return GatewayConfig(
        url=str(raw["url"]),
        credential_id=_uuid(raw.get("credential_id")),
        previous_credential_id=_uuid(raw.get("previous_credential_id")),
        max_streams_per_user=int(raw.get("max_streams_per_user") or 0),
    )


def configured(location: StorageLocation) -> bool:
    cfg = config_of(location)
    return cfg is not None and cfg.credential_id is not None


def streams_through(location: StorageLocation) -> bool:
    """Whether stream requests for copies on ``location`` go to its gateway (reads the location row only)."""
    return location.streaming_mode == "gateway" and configured(location)


def capability(location: StorageLocation) -> dict[str, Any] | None:
    """The gateway's enforcement capabilities for :func:`metering.capabilities` (None when not configured)."""
    if not configured(location):
        return None
    return {
        "enforcement": "strict",
        "revocable": True,  # at the next top-up, or for every link at once by rotating the secret
        "range_accounting": True,
        "concurrency": True,
        "active": location.streaming_mode == "gateway",
    }


def check_url(value: Any) -> str:
    """An https address of the Worker (a path is allowed, no query, fragment or user info), without a trailing
    slash."""
    text = str(value or "").strip()
    parts = urlsplit(text)
    if (
        len(text) > 2048
        or parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
    ):
        raise ValidationFailed(
            {"gateway.url": ["must be the Worker's https address, like https://media.example.com"]}
        )
    try:
        _ = parts.port
    except ValueError:
        raise ValidationFailed({"gateway.url": ["has a port that isn't a number"]}) from None
    return text.rstrip("/")


def fingerprint(secret: str) -> str:
    """Eight hex digits of the secret's SHA-256: enough to tell secrets apart, nothing to guess one from."""
    return "sha256:" + hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]


def _secret_text(value: Any) -> str | None:
    if value is None:
        return None
    raw = value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
    text = raw.strip()
    if len(text) < MIN_SECRET_LENGTH or len(text) > MAX_SECRET_LENGTH or any(ord(c) < 0x21 for c in text):
        raise ValidationFailed({"gateway.secret": [f"must be {MIN_SECRET_LENGTH} to {MAX_SECRET_LENGTH} characters, "
                                                   "without spaces"]})  # fmt: skip
    return text


def _retire(db: Session, credential_id: uuid.UUID | None) -> None:
    cred = db.get(StorageCredential, credential_id) if credential_id else None
    if cred is not None and cred.kind == "gateway" and cred.state != "retired":
        cred.state, cred.retired_at = "retired", utcnow()


def configure(
    db: Session,
    location: StorageLocation,
    provider: StorageProvider,
    spec: dict[str, Any] | None,
    *,
    actor: User | None,
    ip_address: str | None = None,
) -> list[str]:
    """Set up, change or remove (``spec`` None) the location's gateway. A new ``secret`` becomes the one Sonara
    signs with; the one before stays accepted until ``retire_previous``. Returns the changed field names."""
    old = config_of(location)
    options = dict(location.options or {})
    if spec is None:
        if old is None:
            return []
        if location.streaming_mode == "gateway":
            raise ValidationFailed({"gateway": ["choose another streaming mode before removing the gateway"]})
        _retire(db, old.credential_id)
        _retire(db, old.previous_credential_id)
        options.pop("gateway", None)
        location.options = options
        audit.record(db, "storage.location.gateway", actor=actor, target_type="storage_location",
                     target_id=location.id, ip_address=ip_address,
                     details={"name": location.name, "removed": True})  # fmt: skip
        return ["gateway"]
    if provider.kind != "s3":
        raise ValidationFailed(
            {"gateway": ["the cloud gateway is for S3-compatible locations (Cloudflare R2)"]}
        )
    url = check_url(spec.get("url"))
    secret = _secret_text(spec.get("secret"))
    current = old.credential_id if old else None
    previous = old.previous_credential_id if old else None
    if secret is None and current is None:
        raise ValidationFailed({"gateway.secret": ["is required: the secret the Worker was given"]})
    rotated = retired = False
    if spec.get("retire_previous") and previous is not None:
        _retire(db, previous)
        previous, retired = None, True
    if secret is not None:
        if current is not None:
            if previous is not None:  # only one previous secret stays accepted
                _retire(db, previous)
            previous, rotated = current, True
        cred = StorageCredential(provider_id=provider.id, kind="gateway", state="active",
                                 label=f"Cloud gateway: {location.name}"[:100],
                                 secret_encrypted=encrypt_secret(secret), key_hint=fingerprint(secret),
                                 reference={"location_id": str(location.id)}, activated_at=utcnow(),
                                 created_by_id=actor.id if actor else None)  # fmt: skip
        db.add(cred)
        db.flush()
        current = cred.id
    max_streams = spec.get("max_streams_per_user")
    if max_streams is None:
        max_streams = old.max_streams_per_user if old else 0
    if not isinstance(max_streams, int) or not 0 <= max_streams <= 100:
        raise ValidationFailed({"gateway.max_streams_per_user": ["must be 0 (no limit) to 100"]})
    options["gateway"] = {
        "url": url,
        "credential_id": str(current),
        "previous_credential_id": str(previous) if previous else None,
        "max_streams_per_user": max_streams,
    }
    if options == (location.options or {}) and not rotated:
        return []
    location.options = options
    audit.record(db, "storage.location.gateway", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address,
                 details={"name": location.name, "url": url, "secret_changed": secret is not None,
                          "previous_kept": previous is not None, "previous_retired": retired,
                          "max_streams_per_user": max_streams})  # fmt: skip
    return ["gateway"]


def check_mode(db: Session, location: StorageLocation, provider: StorageProvider) -> None:
    """``streaming_mode: "gateway"`` needs an S3 location with a configured gateway, and a private bucket: a
    location read without credentials is public, and people could fetch its files around the gateway."""
    if location.streaming_mode != "gateway":
        return
    if provider.kind != "s3":
        raise ValidationFailed(
            {"streaming_mode": ["only S3-compatible locations can stream through the gateway"]}
        )
    if not configured(location):
        raise ValidationFailed(
            {"streaming_mode": ["set up the cloud gateway first (its address and secret)"]}
        )
    cred = credentials.active(db, provider)
    if cred is None or cred.kind == "none":
        raise ValidationFailed({"streaming_mode": ["this bucket is read without credentials, so it's public and "
                                                   "people could get its files around the gateway"]})  # fmt: skip


def forget_location(db: Session, location: StorageLocation) -> None:
    """A location is being deleted: its gateway secrets go with it."""
    db.execute(delete(StorageCredential).where(
        StorageCredential.kind == "gateway",
        StorageCredential.reference["location_id"].astext == str(location.id)))  # fmt: skip


def _credential_out(cred: StorageCredential | None) -> dict[str, Any] | None:
    if cred is None or cred.state == "retired":
        return None
    return {"id": cred.id, "fingerprint": cred.key_hint, "set_at": cred.activated_at or cred.created_at,
            "last_used_at": cred.last_used_at}  # fmt: skip


def describe(db: Session, location: StorageLocation) -> dict[str, Any] | None:
    """The gateway as ``LocationOut.gateway`` shows it: never a secret, only fingerprints and dates."""
    cfg = config_of(location)
    if cfg is None:
        return None
    current = db.get(StorageCredential, cfg.credential_id) if cfg.credential_id else None
    previous = db.get(StorageCredential, cfg.previous_credential_id) if cfg.previous_credential_id else None
    return {
        "url": cfg.url,
        "secret": _credential_out(current),
        "previous_secret": _credential_out(previous),
        "max_streams_per_user": cfg.max_streams_per_user,
        "worker": {"location_id": str(location.id), "bucket": location.bucket, "key_prefix": location.prefix},
    }


def origin_of(location: StorageLocation) -> str | None:
    """The origin of the location's gateway when one is set up (in use or not, so the gateway check works before
    switching): the page's Content Security Policy must allow it (``locations.media_origins``)."""
    cfg = config_of(location)
    if cfg is None:
        return None
    parts = urlsplit(cfg.url)
    return f"{parts.scheme}://{parts.netloc}"


def check_link(db: Session, location: StorageLocation, *, user: User) -> tuple[str, datetime]:
    """A gateway address for a short silent WAV on the location (``media.DIRECT_CHECK_KEY``, uploaded once), for the
    browser to try playback through the gateway: the Worker's deployment, its secret and bucket binding, the page's
    Content Security Policy and the Worker's CORS, as the player would meet them. Works before the location
    streams through the gateway."""
    from sonara.services.storage import media, registry
    from sonara.services.storage.base import ObjectNotFound, PreconditionFailed, ReadOnlyLocation

    cfg = config_of(location)
    if cfg is None or cfg.credential_id is None:
        raise ValidationFailed({"gateway": ["set up the cloud gateway first (its address and secret)"]})
    adapter = registry.adapter_for(db, location, foreground=True)
    try:
        size = adapter.head(media.DIRECT_CHECK_KEY).size
    except ObjectNotFound:
        if location.mode == "read_only":
            raise ReadOnlyLocation("The location is read-only, so Sonara can't upload the test file. Upload any short "
                                   f"WAV as “{media.DIRECT_CHECK_KEY}” in it and try again.",
                                   location_id=location.id) from None  # fmt: skip
        data = media.silent_wav()
        with contextlib.suppress(PreconditionFailed):  # uploaded meanwhile by another check
            adapter.write_stream(media.DIRECT_CHECK_KEY, [data], size=len(data), content_type="audio/wav")
        size = len(data)
    expires = media.url_expiry(location)
    token = token_for(db, user=user, device_id=None, location=location, key=media.DIRECT_CHECK_KEY, expires_s=expires,
                      budget_bytes=size, size=size, content_type="audio/wav", top_up=False)  # fmt: skip
    return f"{cfg.url}/m/{token}", utcnow() + timedelta(seconds=expires)


# --- secrets ------------------------------------------------------------------------------------------------------


def _secret(db: Session, credential_id: uuid.UUID | None) -> str | None:
    cred = db.get(StorageCredential, credential_id) if credential_id else None
    if cred is None or cred.kind != "gateway" or cred.state == "retired":
        return None
    resolved = credentials.resolve(cred)
    return resolved.secret if resolved else None


def signing_secret(db: Session, location: StorageLocation) -> str:
    cfg = config_of(location)
    try:
        secret = _secret(db, cfg.credential_id) if cfg else None
    except StorageError:
        secret = None
    if not secret:
        raise GatewayUnavailable("The cloud gateway's secret can't be read; enter it again in the location's "
                                 "settings.", location_id=location.id)  # fmt: skip
    return secret


def accepted_secrets(db: Session, location: StorageLocation) -> list[tuple[uuid.UUID, str]]:
    """The secrets callbacks may be signed with: the current one and, during a rotation, the previous one."""
    cfg = config_of(location)
    out: list[tuple[uuid.UUID, str]] = []
    for cred_id in (cfg.credential_id, cfg.previous_credential_id) if cfg else ():
        if cred_id is None:
            continue
        with contextlib.suppress(StorageError):
            secret = _secret(db, cred_id)
            if secret:
                out.append((cred_id, secret))
    return out


# --- tokens -------------------------------------------------------------------------------------------------------


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hmac(secret: str, data: bytes) -> bytes:
    return hmac.new(secret.encode("utf-8"), data, hashlib.sha256).digest()


def sign(claims: dict[str, Any], secret: str) -> str:
    """A playback token for ``claims`` (keys sorted, UTF-8, no spaces: the bytes the Worker verifies)."""
    payload = b64url(
        json.dumps(claims, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    )
    signed = f"{TOKEN_VERSION}.{payload}"
    return f"{signed}.{b64url(_hmac(secret, signed.encode('ascii')))}"


def verify(
    token: str, secrets_: list[str], *, now: int | None = None, skew: int = TOKEN_SKEW_S
) -> dict[str, Any]:
    """The claims of a token signed with one of ``secrets_`` (compared in constant time), not expired beyond
    ``skew`` seconds. Raises :class:`InvalidToken` (``invalid_token`` or ``token_expired``)."""
    parts = token.split(".") if isinstance(token, str) and len(token) <= 4096 else []
    if len(parts) != 3 or parts[0] != TOKEN_VERSION:
        raise InvalidToken("invalid_token")
    try:
        given = b64url_decode(parts[2])
    except ValueError:
        raise InvalidToken("invalid_token") from None
    signed = f"{TOKEN_VERSION}.{parts[1]}".encode("ascii")
    valid = False
    for secret in secrets_:
        valid = hmac.compare_digest(_hmac(secret, signed), given) or valid
    if not valid:
        raise InvalidToken("invalid_token")
    try:
        claims = json.loads(b64url_decode(parts[1]).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise InvalidToken("invalid_token") from None
    if not isinstance(claims, dict) or claims.get("v") != 1:
        raise InvalidToken("invalid_token")
    current = int(time.time()) if now is None else now
    if not isinstance(claims.get("exp"), int) or not isinstance(claims.get("iat"), int):
        raise InvalidToken("invalid_token")
    if claims["iat"] > current + skew:
        raise InvalidToken("invalid_token")
    if current > claims["exp"] + skew:
        raise InvalidToken("token_expired")
    return claims


def _stream_id(user_id: uuid.UUID, device_id: uuid.UUID | None, location_id: uuid.UUID, key: str) -> str:
    """The same for every token of one user, device and file, so repeated requests count as one stream."""
    raw = f"{user_id}|{device_id or ''}|{location_id}|{key}".encode()
    return b64url(hashlib.sha256(raw).digest()[:16])


def media_class(media_type: str | None) -> str:
    return "video" if (media_type or "").startswith("video/") else "audio"


def token_for(
    db: Session,
    *,
    user: User,
    device_id: uuid.UUID | None,
    location: StorageLocation,
    key: str,
    expires_s: int,
    budget_bytes: int,
    size: int | None = None,
    content_type: str | None = None,
    purpose: str = "stream",
    stream_id: str | None = None,
    max_streams: int | None = None,
    top_up: bool = True,
    now: int | None = None,
) -> str:
    """A signed playback token for ``key`` on ``location`` (relative to the location's prefix) for ``user``.

    ``budget_bytes`` is reserved from the allowances first when enforcement is installed (raises
    :class:`GatewayRefused` when they don't cover it). ``top_up`` lets the Worker ask for more (reserved the same
    way) up to ``size``. The caller has checked the user's permissions."""
    cfg = config_of(location)
    if cfg is None:
        raise GatewayUnavailable("This location has no cloud gateway.", location_id=location.id)
    secret = signing_secret(db, location)
    issued = int(time.time()) if now is None else now
    full_key = location.prefix + validate_key(key, prefix=location.prefix)
    purpose = purpose if purpose in PURPOSES else "stream"
    mt = media_class(content_type)
    jti = secrets.token_urlsafe(16)
    budget = max(0, int(budget_bytes))
    claims: dict[str, Any] = {
        "v": 1, "loc": str(location.id), "k": full_key, "u": str(user.id),
        "d": str(device_id) if device_id else None,
        "sid": stream_id or _stream_id(user.id, device_id, location.id, full_key), "jti": jti,
        "iat": issued, "exp": issued + max(1, int(expires_s)), "b": budget,
        "sz": int(size) if size is not None else None, "ct": content_type, "mt": mt, "p": purpose,
        "ms": max(0, int(max_streams if max_streams is not None else cfg.max_streams_per_user)),
        "top": bool(top_up),
    }  # fmt: skip
    record = _new_record(claims)
    book = ledger()
    if book is not None and budget > 0:
        handle = book.reserve(db, record=record, nbytes=budget, strict=True)
        if handle is None:
            raise GatewayRefused("Your streaming allowance doesn't cover this right now.",
                                 details={"location_id": str(location.id)})  # fmt: skip
        record["reservations"].append(handle)
    try:
        _save_record(record)
    except GatewayUnavailable:
        if record["reservations"]:  # a reservation nobody could settle later: don't hand out the token
            _refund_all(db, book, record["reservations"])
            raise
        logger.warning("gateway token not recorded (top-ups for it start from its budget)")
    return sign(claims, secret)


# --- the stream path ----------------------------------------------------------------------------------------------


def _range_start(request: Any) -> int:
    match = _RANGE_START.match(request.headers.get("range") or "")
    return int(match.group(1)) if match else 0


def initial_budget(size: int | None, start: int) -> int:
    """What a new token starts with: the rest of the file from where the player starts reading, at most one
    grant (more comes through top-ups, reserved as it's needed)."""
    if size is None:
        return GRANT_BYTES
    return max(0, min(int(size) - start, GRANT_BYTES))


def _decide(db: Session, *, user: User, device_id: uuid.UUID | None, location: StorageLocation, purpose: str,
            nbytes_hint: int, subject: Any) -> Any:  # fmt: skip
    """Enforcement's decision for a gateway stream, when enforcement is installed (None otherwise)."""
    quota = _optional("sonara.services.storage.quota")
    decide = getattr(quota, "decide", None) if quota else None
    if decide is None:
        return None
    return decide(db, user=user, device_id=device_id, track_or_video=subject, location=location, purpose=purpose,
                  delivery="gateway", nbytes_hint=nbytes_hint)  # fmt: skip


def redirect(
    db: Session,
    location: StorageLocation,
    key: str,
    request: Any,
    *,
    user: Any,
    media_type: str,
    size: int | None,
    subject: Any = None,
) -> Any:
    """``307`` to the location's gateway with a new playback token (``Cache-Control: no-store``). Called by the
    stream path for a copy on a gateway location, after the route's permission checks; ``library.stream`` is
    checked again here before anything is signed."""
    from starlette.responses import RedirectResponse

    from sonara.services.storage.media import require_stream

    require_stream(user)
    cfg = config_of(location)
    if cfg is None:
        raise GatewayUnavailable("This location has no cloud gateway.", location_id=location.id)
    purpose = request.query_params.get("purpose") or "stream"
    purpose = purpose if purpose in PURPOSES else "stream"
    device_id = _uuid(request.query_params.get("device_id"))
    budget = initial_budget(size, _range_start(request))
    decision = _decide(db, user=user, device_id=device_id, location=location, purpose=purpose,
                       nbytes_hint=budget, subject=subject)  # fmt: skip
    max_streams: int | None = None
    if decision is not None:
        if getattr(decision, "allow", getattr(decision, "allowed", True)) is False:
            raise GatewayRefused(getattr(decision, "message", None) or "Your streaming allowance doesn't cover "
                                 "this right now.", details={"code": getattr(decision, "code", None)})  # fmt: skip
        limit = getattr(decision, "max_streams", None)
        max_streams = int(limit) if isinstance(limit, int) and limit > 0 else None
    if cfg.max_streams_per_user:
        max_streams = min(max_streams or cfg.max_streams_per_user, cfg.max_streams_per_user)
    from sonara.services.storage.media import url_expiry

    token = token_for(db, user=user, device_id=device_id, location=location, key=key,
                      expires_s=url_expiry(location), budget_bytes=budget, size=size, content_type=media_type,
                      purpose=purpose, max_streams=max_streams)  # fmt: skip
    return RedirectResponse(f"{cfg.url}/m/{token}", status_code=307,
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})  # fmt: skip


# --- allowances (enforcement) and metering, when installed ----------------------------------------------------


def _optional(name: str) -> ModuleType | None:
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError:
        return None


class Ledger(Protocol):
    """Where a gateway token's bytes are reserved (enforcement's ``storage.quota``). Handles are JSON values kept
    with the token's record until the final report."""

    def reserve(
        self, db: Session, *, record: dict[str, Any], nbytes: int, strict: bool
    ) -> dict[str, Any] | None:
        """Reserve ``nbytes`` for the token in ``record``; None when the allowances don't cover it."""
        ...

    def commit(self, db: Session, handle: dict[str, Any], used: int) -> None: ...

    def refund(self, db: Session, handle: dict[str, Any]) -> None: ...


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


class QuotaLedger:
    """The ledger on enforcement's ``storage.quota`` (contracts: ``reserve(db, *, key, nbytes, strict)``,
    ``commit(reservation, used)``, ``refund(reservation)``). A reservation is kept as JSON between requests:
    ``quota.dump_reservation``/``load_reservation`` when the module has them, else its dataclass fields."""

    def __init__(self, quota: ModuleType) -> None:
        self.quota = quota

    def key(self, record: dict[str, Any]) -> Any:
        fields = {"user_id": _uuid(record["user_id"]), "location_id": _uuid(record["location_id"]),
                  "device_id": _uuid(record.get("device_id")), "traffic_class": TRAFFIC_CLASS[record["purpose"]],
                  "media_type": record["media_type"]}  # fmt: skip
        make = getattr(self.quota, "key_for", None)
        return make(**fields) if callable(make) else self.quota.QuotaKey(**fields)

    def reserve(
        self, db: Session, *, record: dict[str, Any], nbytes: int, strict: bool
    ) -> dict[str, Any] | None:
        reservation = self.quota.reserve(db, key=self.key(record), nbytes=nbytes, strict=strict)
        if reservation is None:
            return None
        dump = getattr(self.quota, "dump_reservation", None)
        if callable(dump):
            data = dump(reservation)
        elif dataclasses.is_dataclass(reservation) and not isinstance(reservation, type):
            data = _jsonable(dataclasses.asdict(reservation))
        else:
            data = _jsonable(reservation)
        return {"nbytes": nbytes, "data": data}

    def _load(self, handle: dict[str, Any]) -> Any:
        load = getattr(self.quota, "load_reservation", None)
        if callable(load):
            return load(handle["data"])
        cls = getattr(self.quota, "Reservation", None)
        if isinstance(cls, type) and dataclasses.is_dataclass(cls) and isinstance(handle["data"], dict):
            return cls(**handle["data"])
        return handle["data"]

    def commit(self, db: Session, handle: dict[str, Any], used: int) -> None:
        self.quota.commit(self._load(handle), used)

    def refund(self, db: Session, handle: dict[str, Any]) -> None:
        self.quota.refund(self._load(handle))


def ledger() -> Ledger | None:
    """The allowances ledger, or None when enforcement isn't installed (then a token's budget is the only bound)."""
    quota = _optional("sonara.services.storage.quota")
    return QuotaLedger(quota) if quota is not None and hasattr(quota, "reserve") else None


def _record_transfer(**fields: Any) -> None:
    metering = _optional("sonara.services.storage.metering")
    record = getattr(metering, "record_transfer", None) if metering else None
    if record is None:
        return
    try:
        record(**fields)
    except Exception:  # metering never raises on the hot path; be sure of it here too
        logger.warning("gateway usage not recorded by metering", exc_info=True)


# --- token records (Redis) --------------------------------------------------------------------------------------


def _new_record(claims: dict[str, Any]) -> dict[str, Any]:
    return {"jti": claims["jti"], "location_id": claims["loc"], "user_id": claims["u"], "device_id": claims["d"],
            "purpose": claims["p"], "media_type": claims["mt"], "size": claims["sz"], "exp": claims["exp"],
            "granted": claims["b"], "used": 0, "reservations": []}  # fmt: skip


def _save_record(record: dict[str, Any]) -> None:
    ttl = max(60, int(record["exp"]) - int(time.time()) + SETTLE_GRACE_S * 2)
    try:
        pipe = get_redis().pipeline()
        pipe.set(_RECORD.format(jti=record["jti"]), json.dumps(record), ex=ttl)
        pipe.zadd(_EXPIRY, {record["jti"]: int(record["exp"])})
        pipe.execute()
    except Exception as exc:
        raise GatewayUnavailable("The cloud gateway can't keep track of this stream right now.") from exc


def _refund_all(db: Session, book: Ledger | None, handles: list[dict[str, Any]]) -> None:
    for handle in handles:
        if book is not None:
            with contextlib.suppress(Exception):
                book.refund(db, handle)


def _load_record(jti: str) -> dict[str, Any] | None:
    raw = get_redis().get(_RECORD.format(jti=jti))
    return json.loads(raw) if raw else None


def _drop_record(jti: str) -> None:
    pipe = get_redis().pipeline()
    pipe.delete(_RECORD.format(jti=jti))
    pipe.zrem(_EXPIRY, jti)
    pipe.execute()


@contextlib.contextmanager
def _locked(jti: str, *, wait_s: float = 10.0) -> Iterator[None]:
    """One change at a time to a token's record (a top-up and a usage report can arrive together)."""
    client = get_redis()
    key, mine = f"sonara:gateway:lock:{jti}", secrets.token_hex(8)
    deadline = time.monotonic() + wait_s
    while not client.set(key, mine, nx=True, px=30_000):
        if time.monotonic() > deadline:
            raise GatewayUnavailable("The cloud gateway is busy with this stream; try again.")
        time.sleep(0.02)
    try:
        yield
    finally:
        with contextlib.suppress(Exception):
            held = client.get(key)
            if (held.decode() if isinstance(held, bytes) else held) == mine:
                client.delete(key)


def _settle(db: Session, record: dict[str, Any]) -> None:
    """Commit what the token used, in reservation order, and refund the rest. Usage beyond the reservations (made
    without enforcement, or reported late) is charged after the fact."""
    book = ledger()
    used = int(record.get("used") or 0)
    for handle in record.get("reservations") or []:
        if book is None:
            break
        take = min(int(handle.get("nbytes") or 0), used)
        used -= take
        try:
            if take > 0:
                book.commit(db, handle, take)
            else:
                book.refund(db, handle)
        except Exception:
            logger.warning("gateway reservation not settled", exc_info=True)
    if used > 0 and record.get("reservations") and book is not None:
        _charge_late(db, record, used, book)


def _charge_late(db: Session, record: dict[str, Any], nbytes: int, book: Ledger) -> None:
    try:
        handle = book.reserve(db, record=record, nbytes=nbytes, strict=False)
        if handle is not None:
            book.commit(db, handle, nbytes)
    except Exception:
        logger.warning("late gateway usage not charged", exc_info=True)


def sweep(db: Session, *, now: int | None = None, limit: int = 200) -> int:
    """Settle tokens that expired more than :data:`SETTLE_GRACE_S` ago without a final report (the Worker's
    reports were lost): what was reported is committed, the rest refunded. Returns how many were settled."""
    current = int(time.time()) if now is None else now
    try:
        due = get_redis().zrangebyscore(_EXPIRY, 0, current - SETTLE_GRACE_S, start=0, num=limit)
    except Exception:
        return 0
    settled = 0
    for item in due:
        jti = item.decode() if isinstance(item, bytes) else str(item)
        with _locked(jti):
            record = _load_record(jti)
            if record is not None:
                _settle(db, record)
                logger.info("gateway token settled without a final report",
                            extra={"location_id": record.get("location_id"), "used": record.get("used")})  # fmt: skip
                settled += 1
            _drop_record(jti)
    return settled


# --- callbacks ----------------------------------------------------------------------------------------------------


class PayloadTooLarge(SonaraError):
    status_code, code = 413, "payload_too_large"


def _limiter() -> RateLimiter:
    return RateLimiter(get_redis())


def _failure_limit(ip_address: str | None) -> Limit:
    return Limit(f"storage-gateway-fail:{ip_address or 'unknown'}", FAILURES_PER_ADDRESS, 600)


def callback_signature(
    secret: str, kind: str, location_id: uuid.UUID | str, timestamp: str, body: bytes
) -> str:
    head = f"v1:{kind}:{location_id}:{timestamp}:".encode()
    return hmac.new(secret.encode("utf-8"), head + body, hashlib.sha256).hexdigest()


def _signatures(header: str | None) -> list[str]:
    out = []
    for part in (header or "").split(","):
        name, _, value = part.strip().partition("=")
        if name == "v1" and re.fullmatch(r"[0-9a-f]{64}", value):
            out.append(value)
    return out[:4]


def authenticate(
    db: Session,
    location_id: uuid.UUID,
    kind: str,
    *,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    ip_address: str | None,
    now: int | None = None,
) -> StorageLocation:
    """The location whose gateway signed this callback, or ``401`` (the same answer for an unknown location, a
    stale timestamp and a wrong signature). Repeated failures from one address are slowed down (``429``)."""
    limiter = _limiter()
    limiter.check(_failure_limit(ip_address))
    location = db.get(StorageLocation, location_id)
    current = int(time.time()) if now is None else now
    matched: uuid.UUID | None = None
    fresh = bool(timestamp and timestamp.isdigit() and abs(current - int(timestamp)) <= CALLBACK_WINDOW_S)
    if location is not None and fresh and configured(location):
        given = _signatures(signature)
        for cred_id, secret in accepted_secrets(db, location):
            expected = callback_signature(secret, kind, location.id, str(timestamp), body)
            if any(hmac.compare_digest(expected, g) for g in given):
                matched = cred_id
    if location is None or matched is None:
        limiter.hit(_failure_limit(ip_address))
        raise Unauthenticated(
            "This gateway call isn't signed with the location's secret, or its clock is off."
        )
    limiter.consume(Limit(f"storage-gateway:{location.id}", PER_LOCATION_PER_MINUTE, 60))
    credentials.mark_used(db, matched)
    return location


def _parse(body: bytes) -> dict[str, Any]:
    if len(body) > MAX_BODY_BYTES:
        raise PayloadTooLarge("A gateway call can be at most 1 MB.")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        data = None
    if not isinstance(data, dict) or _uuid(data.get("id")) is None:
        raise ValidationFailed({"id": ["every gateway call needs an id (a UUID)"]})
    return data


def _count(value: Any) -> int | None:
    return (
        value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_COUNT else None
    )


def _entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    jti, user_id = raw.get("token_id"), _uuid(raw.get("user_id"))
    counts = [_count(raw.get(k)) for k in ("unique_bytes", "gross_bytes", "requests")]
    if (
        not isinstance(jti, str)
        or not 0 < len(jti) <= 64
        or user_id is None
        or any(c is None for c in counts)
    ):
        return None
    purpose = raw.get("purpose") if raw.get("purpose") in PURPOSES else "stream"
    media = raw.get("media_type") if raw.get("media_type") in ("audio", "video") else "audio"
    unique, gross, requests = (int(c or 0) for c in counts)
    return {"jti": jti, "user_id": user_id, "device_id": _uuid(raw.get("device_id")), "purpose": purpose,
            "media_type": media, "unique": unique, "gross": gross, "requests": requests,
            "final": raw.get("final") is True}  # fmt: skip


def handle_usage(db: Session, location: StorageLocation, data: dict[str, Any]) -> dict[str, Any]:
    """Record a batch of usage: metering (exact bytes, ``delivery="gateway"``), the location's totals, and each
    token's use towards settling its reservations (on its final entry)."""
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise ValidationFailed({"entries": ["must be a list"]})
    accepted = ignored = 0
    for raw in entries[:MAX_ENTRIES]:
        entry = _entry(raw)
        if entry is None:
            ignored += 1
            continue
        _record_transfer(location_id=location.id, user_id=entry["user_id"], device_id=entry["device_id"],
                         media_type=entry["media_type"], traffic_class=TRAFFIC_CLASS[entry["purpose"]],
                         delivery="gateway", exact_bytes=entry["gross"], requests=entry["requests"])  # fmt: skip
        # the Worker's reads from the bucket: one class B request per request, every byte sent
        usage.count(location.id, requests_b=entry["requests"], downloaded=entry["gross"])
        _account(db, location, entry)
        accepted += 1
    ignored += max(0, len(entries) - MAX_ENTRIES)
    return {"accepted": accepted, "ignored": ignored}


def _account(db: Session, location: StorageLocation, entry: dict[str, Any]) -> None:
    with _locked(entry["jti"]):
        record = _load_record(entry["jti"])
        if record is None or record.get("location_id") != str(location.id):
            # reported after the token was settled (or never recorded): charge what was used after the fact
            book = ledger()
            if book is not None and entry["unique"] > 0:
                late = {"jti": entry["jti"], "location_id": str(location.id), "user_id": str(entry["user_id"]),
                        "device_id": str(entry["device_id"]) if entry["device_id"] else None,
                        "purpose": entry["purpose"], "media_type": entry["media_type"]}  # fmt: skip
                _charge_late(db, late, entry["unique"], book)
            return
        record["used"] = int(record.get("used") or 0) + entry["unique"]
        if entry["final"]:
            _settle(db, record)
            _drop_record(entry["jti"])
        else:
            _save_record(record)


def handle_reserve(db: Session, location: StorageLocation, data: dict[str, Any]) -> dict[str, Any]:
    """Top up a token's budget: the token must be valid, allow top-ups and belong to this location; its user must
    still be active and allowed to stream, the location still stream through the gateway. Grants at most one
    :data:`GRANT_BYTES` for an open-ended read, and never more than the file's size in all. ``granted`` is 0 with a
    ``code`` when nothing is granted."""
    nbytes = _count(data.get("nbytes"))
    token = data.get("token")
    if nbytes is None or not isinstance(token, str):
        raise ValidationFailed({"nbytes": ["must be a byte count"], "token": ["is required"]})
    try:
        claims = verify(token, [secret for _id, secret in accepted_secrets(db, location)])
    except InvalidToken as exc:
        return {"granted": 0, "code": exc.code}
    if claims.get("loc") != str(location.id):
        return {"granted": 0, "code": "wrong_location"}
    if not claims.get("top"):
        return {"granted": 0, "code": "top_up_not_allowed"}
    user = db.get(User, _uuid(claims.get("u"))) if _uuid(claims.get("u")) else None
    if user is None or not user.is_active or not user.has_permission("library.stream"):
        return {"granted": 0, "code": "not_allowed"}
    if not location.enabled or not streams_through(location):
        return {"granted": 0, "code": "gateway_off"}
    with _locked(str(claims["jti"])):
        record = _load_record(str(claims["jti"])) or _new_record(claims)
        size = claims.get("sz")
        cap = int(size) if isinstance(size, int) else UNKNOWN_SIZE_CAP
        want = min(nbytes, GRANT_BYTES) if data.get("open_ended") else nbytes
        grant = min(want, cap - int(record["granted"]))
        if grant <= 0:
            return {"granted": 0, "budget": record["granted"], "code": "file_size"}
        book = ledger()
        handle = None
        if book is not None:
            handle = book.reserve(db, record=record, nbytes=grant, strict=True)
            if handle is None:
                return {"granted": 0, "budget": record["granted"], "code": "quota_exhausted"}
            record["reservations"].append(handle)
        record["granted"] = int(record["granted"]) + grant
        try:
            _save_record(record)
        except GatewayUnavailable:
            _refund_all(db, book, [handle] if handle else [])
            return {"granted": 0, "code": "unavailable"}
    return {"granted": grant, "budget": record["granted"]}


def _prune(db: Session) -> None:
    try:
        due = get_redis().set(_PRUNE, "1", nx=True, ex=3600)
    except Exception:
        due = False
    if due:
        db.execute(
            delete(StorageGatewayCallback).where(
                StorageGatewayCallback.received_at < utcnow() - CALLBACKS_KEPT
            )
        )


def receive(
    db: Session,
    location_id: uuid.UUID,
    kind: CallbackKind,
    *,
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    ip_address: str | None,
) -> dict[str, Any]:
    """One callback, after the body was read within :data:`MAX_BODY_BYTES`: authenticate, then process its id
    once. A repeated id (a retry whose answer was lost, or a replay) gets the first answer with ``duplicate``."""
    location = authenticate(db, location_id, kind, timestamp=timestamp, signature=signature, body=body,
                            ip_address=ip_address)  # fmt: skip
    data = _parse(body)
    callback_id = _uuid(data["id"])
    # The row is inserted first: a concurrent copy of this call waits for this transaction, then sees it.
    inserted = db.execute(insert(StorageGatewayCallback)
                          .values(location_id=location.id, callback_id=callback_id, kind=kind, result={})
                          .on_conflict_do_nothing()
                          .returning(StorageGatewayCallback.callback_id)).scalar()  # fmt: skip
    if inserted is None:
        prior = db.get(StorageGatewayCallback, (location.id, callback_id))
        return {**(prior.result if prior else {}), "duplicate": True}
    result = handle_usage(db, location, data) if kind == "usage" else handle_reserve(db, location, data)
    db.execute(update(StorageGatewayCallback)
               .where(StorageGatewayCallback.location_id == location.id,
                      StorageGatewayCallback.callback_id == callback_id)
               .values(result=result))  # fmt: skip
    _prune(db)
    return result


__all__ = [
    "CALLBACK_WINDOW_S",
    "GRANT_BYTES",
    "MAX_BODY_BYTES",
    "GatewayConfig",
    "GatewayRefused",
    "GatewayUnavailable",
    "InvalidToken",
    "Ledger",
    "PayloadTooLarge",
    "QuotaLedger",
    "accepted_secrets",
    "authenticate",
    "callback_signature",
    "capability",
    "check_link",
    "check_mode",
    "check_url",
    "config_of",
    "configure",
    "configured",
    "describe",
    "forget_location",
    "handle_reserve",
    "handle_usage",
    "initial_budget",
    "ledger",
    "origin_of",
    "receive",
    "redirect",
    "sign",
    "signing_secret",
    "streams_through",
    "sweep",
    "token_for",
    "verify",
]
