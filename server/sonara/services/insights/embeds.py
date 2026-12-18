"""A statistics card on somebody's own website (§58.41): a picture, a small page for a frame, or a script that puts the frame
there, like the Now Playing widgets (``services/widgets.py``, which this shares tokens, domains and limits with). **Owned by IF.**

A token (``ins_…``, ``widget_tokens.kind`` ``insights_card``) opens one card and nothing else. It is part of the address, because a
picture can't send a header, so it is kept encrypted for its owner to copy again, and it never opens a Now Playing widget.
The card is counted like a live link's: as others may see it, ending ``delay_days`` ago, once a day. Whatever turns links off
turns embeds off.
"""

from __future__ import annotations

import html
import json
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.crypto import encrypt_secret
from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import User, WidgetToken
from sonara.services import audit, demo, widgets
from sonara.services.insights import card_content, cards, outside
from sonara.services.insights.card_content import Built, CardAsk
from sonara.services.insights.profile import NOT_YET

__all__ = ["KIND", "MAX_EMBEDS", "Options", "create", "data", "get", "html_page", "listing", "options_of", "out", "picture",
           "preview", "resolve", "revoke", "script", "update_embed"]  # fmt: skip

KIND = "insights_card"
PREFIX = "ins_"
MAX_EMBEDS = 20
MAX_TOKEN = 200
GONE = "Not found."
#: How wide and high the frame is by itself, per format of the card
SIZES = {"story": (360, 640), "square": (400, 400), "wide": (600, 315)}


class Options(BaseModel):
    """What an embed shows, as it is stored: ``design`` is the look itself, so changing a saved design later changes nothing on
    other people's pages."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    card: CardAsk
    design: dict[str, Any]
    delay_days: int = Field(default=1, ge=0, le=365)
    show_name: bool = False

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def read_options(
    db: Session, user: User, *, card: CardAsk, design: Any, delay_days: int, show_name: bool
) -> Options:
    """What somebody sends. ValidationFailed for what can't be shown without an account."""
    card_content.check_outside(card)
    if card.kind == "achievement":
        raise ValidationFailed({"card.kind": ["An achievement doesn't change. Share its picture or a link."]})
    look = {**cards.design_of(db, user, design).model_dump(mode="json"), "show_name": show_name}
    return Options(card=card, design=look, delay_days=delay_days, show_name=show_name)


def options_of(row: WidgetToken) -> Options | None:
    try:
        return Options.model_validate(row.options or {})
    except ValidationError:
        return None


# --- one's own ------------------------------------------------------------------------------------------------------------


def create(
    db: Session,
    user: User,
    options: Options,
    *,
    name: str = "",
    allowed_domains: list[str] | None = None,
    expires_at: datetime | None = None,
    ip: str | None = None,
) -> WidgetToken:
    """An embed. Without ``expires_at`` it works until it is taken away."""
    demo.refuse(user, "public_sharing")
    if (reason := outside.why_not(db, user)) is not None:
        outside.refuse(reason)
    count = db.scalar(
        select(func.count()).select_from(WidgetToken)
        .where(WidgetToken.user_id == user.id, WidgetToken.kind == KIND, WidgetToken.revoked_at.is_(None))
    )  # fmt: skip
    if (count or 0) >= MAX_EMBEDS:
        raise Conflict(
            f"You can have up to {MAX_EMBEDS} embeds. Take one away first.", details={"reason": "limit"}
        )
    token = PREFIX + secrets.token_urlsafe(32)
    row = WidgetToken(
        user_id=user.id, kind=KIND, name=name.strip()[:100] or card_content.KINDS[options.card.kind][0], token_hash=widgets.hashed(token),
        token_encrypted=encrypt_secret(token), prefix=token[:10], options=options.dump(),
        allowed_domains=widgets.domains(allowed_domains or []), expires_at=_future(expires_at),
    )  # fmt: skip
    db.add(row)
    db.flush()
    audit.record(db, "insights.embed.create", actor=user, target_type="widget", target_id=row.id, ip_address=ip,
                 details={"card": options.card.kind, "domains": len(row.allowed_domains)})  # fmt: skip
    return row


def _future(expires_at: datetime | None) -> datetime | None:
    if expires_at is not None and expires_at <= utcnow():
        raise ValidationFailed({"expires_at": ["Choose a time that is still to come."]})
    return expires_at


def get(db: Session, user: User, embed_id: uuid.UUID) -> WidgetToken:
    row = db.get(WidgetToken, embed_id)
    if row is None or row.user_id != user.id or row.kind != KIND:
        raise NotFound("Embed not found.")
    return row


def listing(db: Session, user: User) -> list[WidgetToken]:
    """The newest first; there are never many."""
    return list(
        db.scalars(select(WidgetToken).where(WidgetToken.user_id == user.id, WidgetToken.kind == KIND)
                   .order_by(WidgetToken.created_at.desc()).limit(200))
    )  # fmt: skip


def update_embed(
    db: Session,
    user: User,
    embed_id: uuid.UUID,
    *,
    changes: dict[str, Any],
    options: Options | None = None,
    ip: str | None = None,
) -> WidgetToken:
    """``changes``: ``name``, ``allowed_domains``, ``expires_at`` (None: until it is taken away), those that are there."""
    row = get(db, user, embed_id)
    if row.revoked_at is not None:
        raise Conflict("This embed was taken away. Make a new one.", details={"reason": "revoked"})
    if options is not None:
        row.options = options.dump()
    if changes.get("name"):
        row.name = str(changes["name"]).strip()[:100] or row.name
    if changes.get("allowed_domains") is not None:
        row.allowed_domains = widgets.domains(changes["allowed_domains"])
    if "expires_at" in changes:
        row.expires_at = _future(changes["expires_at"])
    db.flush()
    audit.record(db, "insights.embed.update", actor=user, target_type="widget", target_id=row.id, ip_address=ip,
                 details={"domains": len(row.allowed_domains)})  # fmt: skip
    return row


def revoke(db: Session, user: User, embed_id: uuid.UUID, *, ip: str | None = None) -> WidgetToken | None:
    """Take an embed away: it shows nothing from the next request on. One that was is removed from the list (None)."""
    row = get(db, user, embed_id)
    if not widgets.revoke(db, row):
        return None
    audit.record(
        db, "insights.embed.revoke", actor=user, target_type="widget", target_id=row.id, ip_address=ip
    )
    return row


def out(db: Session, user: User, row: WidgetToken, *, api_base: str) -> dict[str, Any]:
    """An embed for its owner, with the code for their page."""
    options = options_of(row)
    token = widgets.token_of(row)
    state = "active"
    if row.revoked_at is not None:
        state = "revoked"
    elif row.expires_at is not None and row.expires_at <= utcnow():
        state = "expired"
    elif options is None or outside.why_not(db, user) is not None:
        state = "off"
    return {
        "id": row.id, "name": row.name, "state": state, "options": options.dump() if options is not None else None,
        "allowed_domains": list(row.allowed_domains), "created_at": row.created_at, "expires_at": row.expires_at,
        "last_used_on": row.last_used_at.date() if row.last_used_at is not None else None,
        "code": _code(token, options, api_base) if token is not None and options is not None else None,
    }  # fmt: skip


def _code(token: str, options: Options, api_base: str) -> dict[str, str]:
    """What to copy: addresses of the picture, and the lines for a page."""
    base = f"{api_base}/public/insights/embeds/{token}"
    width, height = SIZES[options.design.get("format", "square")]
    title = html.escape(card_content.KINDS[options.card.kind][0], quote=True)
    return {
        "svg": f"{base}.svg", "png": f"{base}.png", "page": f"{base}.html", "json": f"{base}.json",
        "iframe": f'<iframe src="{base}.html" title="{title}" width="{width}" height="{height}" loading="lazy" '
                  f'style="border:0"></iframe>',
        "script": f'<script async src="{base}.js"></script>',
        "image": f'<img src="{base}.png" alt="{title}" width="{width}" height="{height}">',
        "markdown": f"![{card_content.KINDS[options.card.kind][0]}]({base}.png)",
    }  # fmt: skip


def preview(db: Session, user: User, options: Options, *, now: datetime | None = None) -> dict[str, Any]:
    """What the embed would show now."""
    built = _built(db, user, options, now)
    reason = outside.why_not(db, user)
    problems = [outside.NOTHING[reason]] if reason else []
    if built.message is not None:
        problems.append(built.message)
    return {"card": _card(db, user, options, built), "problems": problems,
            "hidden": outside.sentences(db, user, include_imported=bool(options.card.include_imported))}  # fmt: skip


# --- for who opens it ---------------------------------------------------------------------------------------------------------


def resolve(db: Session, token: str, *, now: datetime | None = None) -> tuple[WidgetToken, User, Options]:
    """The embed, whose it is and what it shows. The same NotFound for everything that doesn't work."""
    moment = now or utcnow()
    row = None
    if token.startswith(PREFIX) and len(token) <= MAX_TOKEN:
        row = db.scalar(
            select(WidgetToken).where(
                WidgetToken.token_hash == widgets.hashed(token), WidgetToken.kind == KIND
            )
        )
    owner = db.get(User, row.user_id) if row is not None else None
    options = options_of(row) if row is not None else None
    if (
        row is None
        or owner is None
        or options is None
        or row.revoked_at is not None
        or (row.expires_at is not None and row.expires_at <= moment)
        or outside.why_not(db, owner) is not None
    ):
        raise NotFound(GONE)
    if row.last_used_at is None or moment - row.last_used_at > timedelta(hours=1):
        db.execute(update(WidgetToken).where(WidgetToken.id == row.id).values(last_used_at=moment)
                   .execution_options(synchronize_session=False))  # fmt: skip
    return row, owner, options


def _built(db: Session, owner: User, options: Options, now: datetime | None) -> Built:
    return cards.content(db, owner, options.card, outside_only=True, delay_days=options.delay_days, now=now)


def _card(db: Session, owner: User, options: Options, built: Built) -> dict[str, Any]:
    return {"content": built.content, "pictures": cards.inlined(db, built.pictures), "design": options.design,
            "name": owner.display_name if options.show_name else None, "through": built.last if built.content else None,
            "message": None if built.content is not None else NOT_YET}  # fmt: skip


def data(db: Session, token: str, *, now: datetime | None = None) -> tuple[WidgetToken, dict[str, Any]]:
    """The card as JSON."""
    row, owner, options = resolve(db, token, now=now)
    return row, _card(db, owner, options, _built(db, owner, options, now))


def picture(db: Session, token: str, image: cards.Image, *, now: datetime | None = None) -> cards.Picture:
    _, owner, options = resolve(db, token, now=now)
    built = _built(db, owner, options, now)
    if built.content is None:
        raise NotFound(GONE)
    return cards.picture(db, owner, built, cards.design_of(db, owner, options.design), image)


def html_page(db: Session, token: str, *, now: datetime | None = None) -> tuple[WidgetToken, str]:
    """A page for a frame: the picture as wide as the frame, and nothing else. No script."""
    row, owner, options = resolve(db, token, now=now)
    built = _built(db, owner, options, now)
    title = html.escape(card_content.KINDS[options.card.kind][0], quote=True)
    if built.content is None:
        body = f"<p>{html.escape(NOT_YET)}</p>"
    else:
        # relative, so it is right behind every proxy; the token is made of characters an address may have
        body = (
            f'<img src="{html.escape(token, quote=True)}.svg" alt="{html.escape(_alt(built), quote=True)}">'
        )
    return (
        row,
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex"><title>{title}</title>
<style>html,body{{margin:0;background:transparent}}img{{display:block;width:100%;height:auto}}
p{{margin:0;padding:16px;font:14px system-ui,sans-serif;color:#555}}@media(prefers-color-scheme:dark){{p{{color:#aaa}}}}</style>
</head><body>{body}</body></html>""",
    )


def _alt(built: Built) -> str:
    made = built.content or {}
    lead = made.get("lead") or {}
    said = [made.get("heading"), made.get("period"), lead.get("title"), lead.get("detail"),
            *(e["title"] for e in made.get("entries") or ())]  # fmt: skip
    return ", ".join(str(s) for s in said if s)


def script(db: Session, token: str, *, now: datetime | None = None) -> str:
    """Puts the frame where the script tag is. The frame is beside the script, wherever that was loaded from, so it works
    without knowing this server's address."""
    _, _, options = resolve(db, token, now=now)
    width, height = SIZES[options.design.get("format", "square")]
    title = json.dumps(card_content.KINDS[options.card.kind][0])
    return f"""(function(){{var s=document.currentScript;var f=document.createElement("iframe");f.src=s.src.replace(/\\.js([?#].*)?$/,".html");
f.title={title};f.loading="lazy";f.style.border="0";f.style.width=s.getAttribute("data-width")||"{width}px";
f.style.maxWidth="100%";f.style.aspectRatio="{width}/{height}";
var t=s.getAttribute("data-target");var el=t&&document.querySelector(t);(el||s.parentNode).insertBefore(f,el?null:s);}})();"""
