"""What a ``/rest`` handler receives."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session
from starlette.requests import Request

from sonara.models import SubsonicCredential, User
from sonara.services.subsonic.params import Params


@dataclass(slots=True)
class PublicCtx:
    """A request to a method that needs no sign-in (``getOpenSubsonicExtensions``).

    - ``db``: the request's session (committed when the handler returns, rolled back when it raises).
    - ``params``: the merged parameters.
    - ``request``: the Starlette request (headers, ``Range``, the base URL).
    - ``client``: the app's name (``c``, at most 64 characters; ``"Unknown client"`` when missing).
    - ``fmt``: ``xml``, ``json`` or ``jsonp``.
    - ``method``: the method's registered name (``getAlbum``, whatever case the app used).
    - ``ip``: the client's address (trusted proxies only), or None.
    """

    db: Session
    params: Params
    request: Request
    client: str
    fmt: str
    method: str
    ip: str | None


@dataclass(slots=True)
class Ctx(PublicCtx):
    """A signed-in request. ``user`` is active, a person, holds ``subsonic.use``, and the session already carries their
    restrictions (``restrictions.apply``), so every ORM query in the handler sees only what they may see.
    ``request.state.auth`` is set (the storage Guard reads it). ``credential`` is the app password or Subsonic API key
    the request signed in with."""

    user: User
    credential: SubsonicCredential

    def can(self, permission: str) -> bool:
        return self.user.has_permission(permission)

    def require(self, *permissions: str) -> None:
        """Code 50 unless the person holds every permission (the one Sonara's own route for the action checks)."""
        granted = self.user.permission_codes
        if any(p not in granted for p in permissions):
            from sonara.services.subsonic.errors import not_authorized

            raise not_authorized()
