"""System methods (foundation): ``ping``, ``getLicense``, ``getOpenSubsonicExtensions`` (no sign-in) and
``tokenInfo``."""

from __future__ import annotations

from sonara.api.subsonic.registry import Payload, method
from sonara.services.subsonic import extensions
from sonara.services.subsonic.context import Ctx, PublicCtx
from sonara.services.subsonic.errors import generic


@method("ping")
def ping(ctx: Ctx) -> Payload:
    """Checks the credentials: an empty ``ok``."""
    del ctx
    return {}


@method("getLicense")
def get_license(ctx: Ctx) -> Payload:
    del ctx
    return {"license": {"valid": True}}


@method("getOpenSubsonicExtensions", public=True)
def get_open_subsonic_extensions(ctx: PublicCtx) -> Payload:
    """The extensions Sonara supports. Needs no sign-in (works even with wrong credentials); code 0 when Subsonic apps
    are turned off."""
    del ctx
    return {"openSubsonicExtensions": extensions.advertised()}


@method("tokenInfo")
def token_info(ctx: Ctx) -> Payload:
    """Who an API key belongs to (``apiKeyAuthentication``). Signed in with an app password → code 0."""
    if ctx.credential.kind != "api_key":
        raise generic("tokenInfo describes an API key: sign in with apiKey to use it.")
    return {"tokenInfo": {"username": ctx.user.username}}
