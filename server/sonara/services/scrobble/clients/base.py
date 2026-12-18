"""What the two services have in common: how a request can end, and requests that only reach allowed addresses.

After a request there are three answers to "did the play arrive?": yes, no, and **nobody knows** (the connection ended
after the request left). :class:`Unclear` is the third one; the sender asks the service about it before sending again.

Requests go through Migration's client (``services/migrate/http.py``, the checks of ``core/outbound``): the address is
resolved once, checked, and used; https across the internet; no redirect to another host with a token. Errors are codes
(``registry.REASONS``): nothing here puts a name, a token or a server's own words into a log or the database.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from sonara import __version__
from sonara.services.migrate.base import SourceUnreachable
from sonara.services.migrate.http import MigrationHttp, NetworkPolicy

CLIENT_NAME = "Sonara"
# ListenBrainz asks for the version and a way to reach the people behind the client
USER_AGENT = f"Sonara/{__version__} (+https://github.com/Open-Sonara/Sonara)"
TIMEOUT_S = 20.0
MAX_ANSWER_BYTES = 2 * 1024 * 1024


class ScrobbleError(Exception):
    """A request didn't do what it should. ``code``: a key of ``registry.REASONS``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class NotSent(ScrobbleError):
    """Nothing arrived, for a reason that may pass. ``after``: seconds until it's worth asking again (None: unknown)."""

    def __init__(self, code: str, after: float | None = None) -> None:
        super().__init__(code)
        self.after = after


class Unclear(ScrobbleError):
    """The request left, and no answer came back: it may have arrived."""

    def __init__(self) -> None:
        super().__init__("unclear")


class SignInRefused(ScrobbleError):
    """The person's token isn't valid (anymore)."""

    def __init__(self) -> None:
        super().__init__("sign_in_refused")


class ServerKeyRefused(ScrobbleError):
    """The server's own API key or secret isn't valid: no account at this service works until an administrator acts."""

    def __init__(self) -> None:
        super().__init__("server_key")


class Rejected(ScrobbleError):
    """The service read the request and won't take it, now or later."""


@dataclass(frozen=True, slots=True)
class Outcome:
    """What became of one play of a request."""

    status: Literal["sent", "refused", "waiting"]
    reason: str | None = None


SENT = Outcome("sent")


class Client(Protocol):
    def check(self) -> str:
        """The account's name at the service. Raises :class:`SignInRefused`."""

    def submit(self, plays: Sequence[dict[str, Any]]) -> list[Outcome]:
        """Send plays (payloads of ``queue.payload`` with ``started`` in UNIX seconds), the oldest first, in one
        request. :class:`Rejected`: one of several isn't valid, and the service doesn't say which."""

    def now_playing(self, play: dict[str, Any]) -> None: ...

    def love(self, track: dict[str, Any], loved: bool) -> Outcome: ...

    def arrived(self, plays: Sequence[dict[str, Any]]) -> set[int] | None:
        """Which of these plays (by position) the service already has; None when it can't be asked."""


class Http:
    """Requests to one service, for one account."""

    def __init__(self, secrets: Sequence[str], *, allow_private: bool = False) -> None:
        self._http = MigrationHttp(NetworkPolicy(allow_private=allow_private), secrets=tuple(secrets),
                                   timeout=TIMEOUT_S, max_bytes=MAX_ANSWER_BYTES)  # fmt: skip

    def send(self, method: str, url: str, *, headers: dict[str, str] | None = None,
             content: bytes | None = None, params: dict[str, Any] | None = None) -> httpx.Response:  # fmt: skip
        try:
            return self._http.request(method, url, params=params, content=content,
                                      headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})})  # fmt: skip
        except SourceUnreachable as exc:
            reason = (exc.details or {}).get("reason")
            if reason == "network_policy":
                raise NotSent("address_not_allowed") from None
            if reason == "dns":
                raise NotSent("unreachable") from None
            if reason == "tls":
                raise NotSent("certificate") from None
            # a timeout, a connection that ended, an answer that couldn't be read: the request may have arrived
            raise Unclear() from None


def body(response: httpx.Response) -> Any:
    """The answer's JSON, None when it isn't any."""
    try:
        return json.loads(response.content)
    except (ValueError, UnicodeDecodeError):
        return None
