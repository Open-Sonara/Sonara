"""Subsonic errors: what a handler raises, and how Sonara's own errors become Subsonic error codes.

Subsonic answers errors with HTTP 200 and ``status="failed"`` plus ``error: {code, message}`` (only an unknown method
answers HTTP 404). Handlers raise :class:`SubsonicError`; errors raised by reused Sonara services are mapped by
:func:`from_sonara` in the router, so handlers don't need to catch them.
"""

from __future__ import annotations

from sonara.core.errors import Forbidden, NotFound, SonaraError

GENERIC = 0
MISSING_PARAMETER = 10  # also a parameter with a wrong value (an index out of range, a malformed number)
CLIENT_MUST_UPGRADE = 20
SERVER_MUST_UPGRADE = 30
WRONG_CREDENTIALS = 40
TOKEN_AUTH_NOT_SUPPORTED = 41
AUTH_MECHANISM_NOT_SUPPORTED = 42
CONFLICTING_AUTH = 43
INVALID_API_KEY = 44
NOT_AUTHORIZED = 50
NOT_FOUND = 70


class SubsonicError(Exception):
    """A Subsonic error document. ``http_status`` stays 200 except for an unknown method (404); ``headers`` are added
    to the response (``Retry-After``)."""

    def __init__(
        self,
        code: int,
        message: str,
        *,
        help_url: str | None = None,
        headers: dict[str, str] | None = None,
        http_status: int = 200,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.help_url = help_url
        self.headers = headers
        self.http_status = http_status

    def body(self) -> dict[str, object]:
        out: dict[str, object] = {"code": self.code, "message": self.message}
        if self.help_url:
            out["helpUrl"] = self.help_url
        return out


def missing(name: str) -> SubsonicError:
    """Code 10: ``Required parameter is missing: <name>``."""
    return SubsonicError(MISSING_PARAMETER, f"Required parameter is missing: {name}")


def invalid(name: str, problem: str) -> SubsonicError:
    """Code 10 for a parameter that is present but wrong (``Parameter size must be a whole number.``)."""
    return SubsonicError(MISSING_PARAMETER, f"Parameter {name} {problem}.")


def not_found(what: str = "Item") -> SubsonicError:
    """Code 70 (an unknown id, an id that isn't a UUID, or one the person may not see: all answer the same)."""
    return SubsonicError(NOT_FOUND, f"{what} not found.")


def not_authorized(message: str = "You don't have permission to do that.") -> SubsonicError:
    return SubsonicError(NOT_AUTHORIZED, message)


def generic(message: str) -> SubsonicError:
    return SubsonicError(GENERIC, message)


def from_sonara(exc: SonaraError) -> SubsonicError:
    """Map an error raised by a reused Sonara service: not found → 70; forbidden and demo restrictions → 50; anything
    else (validation, conflicts, rate limits, stream limits, storage that can't be reached) → 0 with its message, which
    Sonara writes to be shown to people. ``Retry-After`` is kept.

    A wrong parameter value found by a service (``ValidationFailed``) answers 0 too: handlers that know a parameter
    is wrong raise code 10 themselves (``Params`` does for malformed and missing parameters)."""
    headers = dict(exc.headers) if exc.headers else None
    if isinstance(exc, NotFound) or exc.status_code == 404:
        return SubsonicError(NOT_FOUND, exc.message, headers=headers)
    if isinstance(exc, Forbidden) or exc.code == "demo_restricted":
        return SubsonicError(NOT_AUTHORIZED, exc.message, headers=headers)
    return SubsonicError(GENERIC, exc.message, headers=headers)
