"""The method registry: ``@method("getAlbum")`` registers a handler under its Subsonic name(s).

A handler is a plain (synchronous) function taking a :class:`~sonara.services.subsonic.context.Ctx` (or, for
``public=True`` methods, a ``PublicCtx``) and returning a payload dict (``{"album": {...}}``; ``{}`` for an empty
``ok``) or a Starlette ``Response`` (binary endpoints). It raises ``SubsonicError`` for protocol errors; Sonara errors
raised by reused services are mapped by the router. Names are looked up exactly, then case-insensitively; a trailing
``.view`` is stripped by the router.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

from starlette.responses import Response

Payload = Mapping[str, Any]
Result = Payload | Response
F = TypeVar("F", bound=Callable[..., Result])


@dataclass(frozen=True, slots=True)
class Method:
    name: str
    handler: Callable[..., Result]
    public: bool  # no sign-in (getOpenSubsonicExtensions)


METHODS: dict[str, Method] = {}
_FOLDED: dict[str, str] = {}


def method(*names: str, public: bool = False) -> Callable[[F], F]:
    """Register the decorated handler under each name (``@method("getStarred", "getStarred2")``). A name registered
    twice is a programming error."""
    if not names:
        raise ValueError("a method needs at least one name")

    def register(handler: F) -> F:
        for name in names:
            if name in METHODS or name.lower() in _FOLDED:
                raise ValueError(f"Subsonic method {name!r} is registered twice")
            METHODS[name] = Method(name=name, handler=handler, public=public)
            _FOLDED[name.lower()] = name
        return handler

    return register


def lookup(name: str) -> Method | None:
    found = METHODS.get(name)
    if found is not None:
        return found
    canonical = _FOLDED.get(name.lower())
    return METHODS[canonical] if canonical is not None else None
