"""People and scans (B1): getUser, getUsers, getScanStatus, startScan.

``getUser`` answers for oneself, or for anyone with ``users.manage``; ``getUsers`` needs ``users.manage`` (like
Sonara's user administration); ``getScanStatus`` needs ``library.view``; ``startScan`` needs ``library.scan`` (like
Sonara's scan button). The work lives in ``sonara.services.subsonic.accounts``.
"""

from __future__ import annotations

from sonara.api.subsonic.registry import Payload, method
from sonara.services.subsonic import accounts
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import not_authorized, not_found

MANAGE_USERS = "users.manage"


@method("getUser")
def get_user(ctx: Ctx) -> Payload:
    """``username``; without it, the person signed in (as Navidrome answers, so apps that leave it out work)."""
    username = ctx.params.str("username") or ctx.user.username
    if username.strip().lower() == ctx.user.username.lower():
        return {"user": accounts.user_payloads(ctx, [ctx.user])[0]}
    if not ctx.can(MANAGE_USERS):
        raise not_authorized("You can only see your own account.")
    person = accounts.find_person(ctx, username)
    if person is None:
        raise not_found("User")
    return {"user": accounts.user_payloads(ctx, [person])[0]}


@method("getUsers")
def get_users(ctx: Ctx) -> Payload:
    ctx.require(MANAGE_USERS)
    return {"users": {"user": accounts.user_payloads(ctx, accounts.people(ctx))}}


@method("getScanStatus")
def get_scan_status(ctx: Ctx) -> Payload:
    ctx.require("library.view")
    return {"scanStatus": accounts.scan_status(ctx)}


@method("startScan")
def start_scan(ctx: Ctx) -> Payload:
    ctx.require("library.scan")
    return {"scanStatus": accounts.start_scan(ctx)}
