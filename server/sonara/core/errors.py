"""Typed application errors and the HTTP error envelope.

Every error response has the shape::

    {"error": {"code": "...", "message": "...", "details": {...}, "request_id": "..."}}
"""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("sonara.errors")


class SonaraError(Exception):
    """Base class for errors that map to a client-facing API error."""

    status_code = 400
    code = "bad_request"

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details
        self.headers = headers


class BadRequest(SonaraError):
    status_code, code = 400, "bad_request"


class PathNotAllowed(SonaraError):
    status_code, code = 400, "path_not_allowed"


class Unauthenticated(SonaraError):
    status_code, code = 401, "unauthenticated"


class InvalidCredentials(SonaraError):
    status_code, code = 401, "invalid_credentials"


class TwoFactorRequired(SonaraError):
    """The password was right; finish signing in with ``POST /auth/login/2fa`` and ``details.challenge``."""

    status_code, code = 401, "two_factor_required"


class InvalidCode(SonaraError):
    """A wrong two-factor code; the sign-in challenge is still open."""

    status_code, code = 401, "invalid_code"


class ChallengeExpired(SonaraError):
    """The two-factor challenge expired, was used, or closed after too many wrong codes: start again."""

    status_code, code = 401, "challenge_expired"


class Forbidden(SonaraError):
    status_code, code = 403, "forbidden"


class CsrfFailed(SonaraError):
    status_code, code = 403, "csrf_failed"


class AccountDisabled(SonaraError):
    status_code, code = 403, "account_disabled"


class RegistrationClosed(SonaraError):
    status_code, code = 403, "registration_closed"


class NotFound(SonaraError):
    status_code, code = 404, "not_found"


class Conflict(SonaraError):
    status_code, code = 409, "conflict"


class PayloadTooLarge(SonaraError):
    """A body is larger than its route takes (``details.max_bytes``). Raised before it's parsed."""

    status_code, code = 413, "payload_too_large"


class ProtectionBlocked(SonaraError):
    """Sonara Vault couldn't establish the protection an operation requires (§55.20), so the operation didn't run.
    ``details``: ``operation_id`` (the recorded ``vault_operations`` row), ``reason`` and what the reason names
    (``policy_failing``: ``policy_id``, ``policy_name``). A ``vault.manage`` holder may retry with an override reason
    (never from Flow)."""

    status_code, code = 409, "protection_blocked"

    def __init__(
        self, message: str, *, operation_id: Any, reason: str, extra: dict[str, Any] | None = None
    ) -> None:
        super().__init__(
            message, details={**(extra or {}), "operation_id": str(operation_id), "reason": reason}
        )
        self.operation_id, self.reason = operation_id, reason


class ProtectionPending(SonaraError):
    """The operation needs protection that is being established in the background (a Vault ``protect`` or backup
    job). ``details``: ``operation_id`` and ``job_id``; retry the request once the job has finished."""

    status_code, code = 409, "protection_pending"

    def __init__(self, message: str, *, operation_id: Any, job_id: Any) -> None:
        super().__init__(message, details={"operation_id": str(operation_id), "job_id": str(job_id)})
        self.operation_id, self.job_id = operation_id, job_id


class TimeMachineDisabled(Conflict):
    """Sonara Time Machine is turned off for the server (settings ``timemachine.enabled``) or by the person
    (preference ``timemachine.enabled``); only the Time Machine preferences still answer."""

    code = "timemachine_disabled"


class BlendsDisabled(Conflict):
    """Sonara Blend is turned off for the server (settings ``blend.enabled``)."""

    code = "blends_disabled"


class BlendArchived(Conflict):
    """The Blend is archived or has ended: it can be read, but nothing in it changes until it's restored."""

    code = "blend_archived"


class BlendConsentRequired(Conflict):
    """Joining needs the person's own choices for what this Blend asks for now (``details.consent_version``)."""

    code = "blend_consent_required"


class BlendFull(Conflict):
    """The Blend has as many participants as it may have (its type or the server's limit)."""

    code = "blend_full"


class BlendInvitationInvalid(NotFound):
    """The invitation doesn't exist, was used, taken back or has expired. Which one isn't said."""

    code = "blend_invitation_invalid"


class BlendOwnerMustTransfer(Conflict):
    """The owner can't leave: the Blend has to be handed over or deleted first."""

    code = "blend_owner_must_transfer"


class BlendRefreshTooSoon(Conflict):
    """A new playlist was asked for shortly after the last one; ``details.retry_at`` says when it's possible again."""

    code = "blend_refresh_too_soon"


class GuestsDisabled(Conflict):
    """Guests are turned off for the server (settings ``blend.guests_enabled``) or for this Blend."""

    code = "guests_disabled"


class InsightsDisabled(Conflict):
    """Sonara Insights (Phase 43) is off for this server (``details.reason`` ``server``) or for this person
    (``person``). Plays are still recorded; Statistics, Rewind and Time Machine go on."""

    code = "insights_disabled"


class VisualizerDisabled(Conflict):
    """The Visualizer (Phase 44) is off for this server (``details.reason`` ``server``) or for this person
    (``person``). Music and the visualizers of modules go on."""

    code = "visualizer_disabled"


class QueryTooHeavy(SonaraError):
    """Counting this takes longer than the server allows for one request. ``details.can_queue``: the same query can
    run as a job (``POST /insights/query`` with ``background``)."""

    status_code, code = 422, "query_too_heavy"


class SetupAlreadyCompleted(SonaraError):
    status_code, code = 409, "setup_already_completed"


class SetupAdminExists(SonaraError):
    status_code, code = 409, "setup_admin_exists"


class ValidationFailed(SonaraError):
    status_code, code = 422, "validation_error"

    def __init__(self, fields: dict[str, list[str]], message: str | None = None) -> None:
        summary = message or "; ".join(f"{name}: {msgs[0]}" for name, msgs in fields.items() if msgs)
        super().__init__(summary or "Validation failed", details={"fields": fields})


class RateLimited(SonaraError):
    status_code, code = 429, "rate_limited"

    def __init__(self, retry_after_s: int, *, message: str | None = None) -> None:
        super().__init__(
            message or f"Too many attempts. Try again in {retry_after_s} seconds.",
            details={"retry_after_s": retry_after_s},
            headers={"Retry-After": str(retry_after_s)},
        )


class MaintenanceMode(SonaraError):
    """Sonara is in maintenance mode; only administrators can use it right now."""

    status_code, code = 503, "maintenance"


class IntegrationError(SonaraError):
    """A music-service integration couldn't do what was asked: unsupported, needs an account, down…"""

    def __init__(
        self, message: str, *, code: str, status_code: int, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message, details=details)
        self.code, self.status_code = code, status_code


class ServiceUnavailable(SonaraError):
    status_code, code = 503, "service_unavailable"


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def error_body(
    code: str, message: str, request: Request, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": _request_id(request),
        }
    }


_HTTP_CODES = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    416: "range_not_satisfiable",
    429: "rate_limited",
}


def _field_name(loc: tuple[Any, ...]) -> str:
    parts = [str(p) for p in loc if p not in ("body", "query", "path", "header", "cookie")]
    return ".".join(parts) or "request"


# Routes whose request bodies can hold credentials: their validation errors never repeat any part of the input
# (Pydantic's own messages sometimes quote it, and an unexpected key could be a pasted secret).
# (Phase 44: the lights of the Visualizer are entered with a key or a password)
SANITIZED_VALIDATION_PREFIXES: tuple[str, ...] = ("/api/v1/storage", "/api/v1/visualizer/lights")
_SAFE_FIELD = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
_SAFE_MESSAGES = {
    "missing": "is required",
    "extra_forbidden": "isn't an accepted field",
    "string_too_short": "is too short",
    "string_too_long": "is too long",
    "too_short": "has too few items",
    "too_long": "has too many items",
    "literal_error": "isn't one of the accepted values",
    "enum": "isn't one of the accepted values",
    "union_tag_invalid": "has an unknown kind",
    "union_tag_not_found": "needs a kind",
    "int_parsing": "must be a whole number",
    "int_type": "must be a whole number",
    "int_from_float": "must be a whole number",
    "float_parsing": "must be a number",
    "float_type": "must be a number",
    "bool_parsing": "must be true or false",
    "bool_type": "must be true or false",
    "string_type": "must be text",
    "string_pattern_mismatch": "isn't in the expected format",
    "dict_type": "must be an object",
    "model_type": "must be an object",
    "model_attributes_type": "must be an object",
    "list_type": "must be a list",
    "uuid_parsing": "must be an id",
    "uuid_type": "must be an id",
    "greater_than": "is too small",
    "greater_than_equal": "is too small",
    "less_than": "is too large",
    "less_than_equal": "is too large",
    "json_invalid": "isn't valid JSON",
    "json_type": "isn't valid JSON",
}


def _safe_field_name(loc: tuple[Any, ...]) -> str:
    parts = []
    for p in loc:
        if p in ("body", "query", "path", "header", "cookie"):
            continue
        text = str(p)
        parts.append(text if isinstance(p, int) or _SAFE_FIELD.match(text) else "*")
    return ".".join(parts) or "request"


def validation_fields(errors: Any, *, sanitize: bool) -> dict[str, list[str]]:
    """Field name -> messages for a ``RequestValidationError``. ``sanitize``: fixed messages and field names that
    never repeat the input."""
    fields: dict[str, list[str]] = {}
    for err in errors:
        if sanitize:
            name = _safe_field_name(tuple(err.get("loc", ())))
            msg = _SAFE_MESSAGES.get(str(err.get("type", "")), "isn't valid")
        else:
            name = _field_name(tuple(err.get("loc", ())))
            msg = str(err.get("msg", "invalid value")).removeprefix("Value error, ")
        bucket = fields.setdefault(name, [])
        if msg not in bucket:
            bucket.append(msg)
    return fields


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(SonaraError)
    async def _sonara_error(request: Request, exc: SonaraError) -> JSONResponse:
        return JSONResponse(
            error_body(exc.code, exc.message, request, exc.details),
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        sanitize = request.url.path.startswith(SANITIZED_VALIDATION_PREFIXES)
        fields = validation_fields(exc.errors(), sanitize=sanitize)
        summary = "; ".join(f"{k}: {v[0]}" for k, v in fields.items())
        return JSONResponse(
            error_body("validation_error", summary or "Validation failed", request, {"fields": fields}),
            status_code=422,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, "error")
        message = exc.detail if isinstance(exc.detail, str) else code.replace("_", " ").capitalize()
        return JSONResponse(
            error_body(code, message, request),
            status_code=exc.status_code,
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(OperationalError)
    async def _db_unavailable(request: Request, exc: OperationalError) -> JSONResponse:
        logger.error("database unavailable", exc_info=exc)
        return JSONResponse(
            error_body("service_unavailable", "The database is unavailable.", request),
            status_code=503,
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", extra={"path": request.url.path})
        return JSONResponse(
            error_body("internal_error", "An unexpected error occurred.", request),
            status_code=500,
        )
