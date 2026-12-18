"""Sonara Insights (Phase 43, builder IF): statistics cards, achievements, shares inside the server, links without an account,
the public profile and embeds. Who may call and what answers look like: ``api/insights_common.py``; what others may see:
``services/insights/outside.py``.

An API key reads the achievements and nothing else here: cards show what Statistics shows, but as something to pass on, and the
rest is about who sees what. Making anything that others see needs ``insights.use``; what was made can always be looked at and
taken back by its owner.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import Depends, Query, Request, Response
from sqlalchemy.orm import Session

from sonara.api.deps import DB, ClientIP, Limiter
from sonara.api.insights_common import (
    READ,
    USE,
    InsightsEditor,
    InsightsUser,
    holder,
    insights_router,
    next_time_cursor,
    refuse_demo,
    time_cursor,
)
from sonara.api.v1.public import _api_base as api_base
from sonara.core.errors import BadRequest, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.timeutil import utc_iso
from sonara.models import InsightsCard, InsightsCardDesign, InsightsShare, User
from sonara.schemas import insights_sharing as io
from sonara.services import demo
from sonara.services.insights import (
    achievements,
    card_content,
    cards,
    config,
    embeds,
    links,
    outside,
    profile,
    shares,
)

router = insights_router()

#: Signed in, not with a key: looking, and making
Viewer = Annotated[User, Depends(holder(READ))]
Maker = Annotated[User, Depends(holder(READ, USE))]
PageSize = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=500)]
Image = Literal["png", "svg"]

PICTURE_HEADERS = {
    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox",
}  # fmt: skip


def _limit(limiter: RateLimiter, user: User, what: str, per_minute: int) -> None:
    limiter.consume(Limit(f"insights-{what}:{user.id}", per_minute, 60))


def _counting(limiter: RateLimiter, user: User) -> None:
    """Cards: 60 a minute per person, so a form can ask again whenever something in it changes."""
    _limit(limiter, user, "cards", 60)


def _sharing(limiter: RateLimiter, user: User) -> None:
    """Previews for others, and making what others see: whole reports are counted again for them."""
    _limit(limiter, user, "share", 30)


def drawn(picture: cards.Picture, headers: dict[str, str] | None = None) -> Response:
    """A picture. ``X-Insights-Notes``: what to tell about it (a JSON list, percent-encoded), when there is something."""
    extra = {"X-Insights-Notes": quote(json.dumps(list(picture.notes)), safe="")} if picture.notes else {}
    return Response(picture.data, media_type=picture.media_type, headers={**(headers or PICTURE_HEADERS), **extra})  # fmt: skip


# --- cards ------------------------------------------------------------------------------------------------------------------


@router.get("/cards/options")
def insights_card_options(db: DB, user: Viewer) -> io.CardOptions:
    """The kinds of cards and the designs to choose from."""
    kinds = [
        {"key": key, "label": label, "description": description,
         "about": key if key in ("achievement", "blend") else None, "outside": key != "blend",
         "ranking": key in ("top_tracks", "top_artists")}
        for key, (label, description) in card_content.KINDS.items()
    ]  # fmt: skip
    return io.CardOptions.model_validate({"kinds": kinds, "designs": cards.choices(db, user)})


@router.get("/cards/designs")
def insights_card_designs(db: DB, user: Viewer) -> io.CardDesignList:
    """Sonara's card designs and your own."""
    return io.CardDesignList.model_validate({"items": cards.choices(db, user)})


def _design_out(db: Session, user: User, row: InsightsCardDesign) -> io.CardDesignSummary:
    return next(
        io.CardDesignSummary.model_validate(d) for d in cards.choices(db, user) if d["ref"] == str(row.id)
    )


@router.post("/cards/designs", status_code=201)
def insights_card_design_create(body: io.CardDesignIn, db: DB, user: Maker) -> io.CardDesignSummary:
    """Save a design of your own, or one from a file. 422 names the color that couldn't be read."""
    refuse_demo(user)
    if (body.design is None) == (body.file is None):
        raise ValidationFailed({"design": ["Send a design or a file."]})
    if body.design is not None:
        if not (body.name or "").strip():
            raise ValidationFailed({"name": ["Give it a name."]})
        design = cards.design_of(db, user, body.design).model_dump(mode="json")
        file: dict[str, Any] = {"format": "sonara.insights_card", "version": 1, "name": body.name, "design": design}  # fmt: skip
    else:
        file = body.file or {}
    return _design_out(db, user, cards.save_design(db, user, file, name=(body.name or "").strip() or None))


@router.put("/cards/designs/default")
def insights_card_design_default(body: io.CardDesignDefault, db: DB, user: Maker) -> io.CardDesignList:
    """The design a card gets when none is chosen (null: Sonara's own)."""
    refuse_demo(user)
    cards.set_default(db, user, body.design_id)
    return insights_card_designs(db, user)


@router.patch("/cards/designs/{design_id}")
def insights_card_design_update(
    design_id: uuid.UUID, body: io.CardDesignUpdate, db: DB, user: Maker
) -> io.CardDesignSummary:
    """Change what you send. Cards, links and embeds that were made with it keep their look."""
    refuse_demo(user)
    row = cards.update_design(
        db, user, design_id, name=body.name, description=body.description, design=body.design
    )
    return _design_out(db, user, row)


@router.delete("/cards/designs/{design_id}", status_code=204)
def insights_card_design_delete(design_id: uuid.UUID, db: DB, user: Maker) -> None:
    refuse_demo(user)
    cards.delete_design(db, user, design_id)


@router.get("/cards/designs/{design_id}/file")
def insights_card_design_file(design_id: uuid.UUID, db: DB, user: Viewer) -> io.CardDesignFile:
    """The design as a file for another person or server."""
    return io.CardDesignFile.model_validate(cards.design_file(db, user, design_id))


@router.post("/cards/preview")
def insights_card_preview(body: io.CardAskIn, db: DB, user: Viewer, limiter: Limiter) -> io.CardPreview:
    """What a card says now, without keeping it."""
    _counting(limiter, user)
    return io.CardPreview.model_validate(cards.preview(db, user, body.card, body.design))


@router.post("/cards/picture", response_class=Response)
def insights_card_draw(
    body: io.CardAskIn, db: DB, user: Viewer, limiter: Limiter, image: Image = "png"
) -> Response:
    """The picture of a card, without keeping it. 409 when there is nothing to show (``details.code`` says why)."""
    _counting(limiter, user)
    built = cards.content(db, user, body.card)
    return drawn(cards.picture(db, user, built, cards.design_of(db, user, body.design), image))


@router.get("/cards")
def insights_cards(db: DB, user: Viewer, cursor: Cursor = None, limit: PageSize = 50) -> io.KeptCardList:
    """Your cards, the newest first: those you kept and those a workflow made."""
    rows = cards.listing(db, user, before=time_cursor(cursor), limit=limit)
    return io.KeptCardList.model_validate(
        {"items": [cards.out(r) for r in rows], "next_cursor": next_time_cursor(rows, limit)}
    )


def _card_out(db: Session, user: User, row: InsightsCard) -> io.KeptCardOut:
    return io.KeptCardOut.model_validate({
        **cards.out(row), "pictures": cards.inlined(db, row.data["pictures"]),
        "notes": list(cards.file_of(db, user, row, "png").notes),
    })  # fmt: skip


@router.post("/cards", status_code=201)
def insights_card_keep(body: io.CardKeep, db: DB, user: Maker, limiter: Limiter) -> io.KeptCardOut:
    """Keep a card as it is now."""
    refuse_demo(user)
    _counting(limiter, user)
    row = cards.keep(db, user, body.card, cards.design_of(db, user, body.design), title=body.title)
    return _card_out(db, user, row)


@router.get("/cards/{card_id}.{image}", response_class=Response)
def insights_card_file(card_id: uuid.UUID, image: Image, db: DB, user: Viewer) -> Response:
    """The picture of a card you kept (``png`` or ``svg``)."""
    return drawn(cards.file_of(db, user, cards.get(db, user, card_id), image))


@router.get("/cards/{card_id}")
def insights_card(card_id: uuid.UUID, db: DB, user: Viewer) -> io.KeptCardOut:
    """A card you kept, as it was made."""
    return _card_out(db, user, cards.get(db, user, card_id))


@router.delete("/cards/{card_id}", status_code=204)
def insights_card_delete(card_id: uuid.UUID, db: DB, user: Maker) -> None:
    """Delete a card you kept. What you shared of it stays until you stop sharing it."""
    refuse_demo(user)
    cards.delete_card(db, user, card_id)


# --- achievements -----------------------------------------------------------------------------------------------------------


@router.get("/achievements")
def insights_achievements(
    db: DB, user: InsightsUser, family: Annotated[str | None, Query(max_length=40)] = None, cursor: Cursor = None,
    limit: PageSize = 50,
) -> io.AchievementList:  # fmt: skip
    """What your listening reached, the latest first, each dated by the play that reached it."""
    from sonara.services.insights import preferences

    if family is not None and family not in achievements.FAMILIES:
        raise ValidationFailed({"family": ["There is no such family."]})
    enabled = preferences.get(db, user).achievements
    rows = achievements.listing(db, user, family=family, before=_day_cursor(cursor), limit=limit) if enabled else []  # fmt: skip
    found = achievements.summary(db, user)
    families = [
        {"key": key, "label": f.label, "description": f.description, "count": found["families"][key] if enabled else 0}
        for key, f in achievements.FAMILIES.items()
    ]  # fmt: skip
    last = encode_cursor([rows[-1].reached_on.isoformat(), str(rows[-1].id)]) if len(rows) == limit else None
    return io.AchievementList.model_validate({
        "enabled": enabled, "ready": achievements.ready(db, user), "items": achievements.out(db, user, rows),
        "unseen": found["unseen"] if enabled else 0, "families": families, "note": achievements.DIFFERENCE, "next_cursor": last,
    })  # fmt: skip


def _day_cursor(cursor: str | None) -> tuple[date, uuid.UUID] | None:
    if not cursor:
        return None
    day, row_id = decode_cursor(cursor, 2)
    try:
        return date.fromisoformat(str(day)), uuid.UUID(str(row_id))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


@router.post("/achievements/seen")
def insights_achievements_seen(body: io.AchievementsSeen, db: DB, user: InsightsUser) -> io.AchievementsMarked:  # fmt: skip
    """They aren't new any more."""
    marked = achievements.mark_seen(db, user, body.ids)
    return io.AchievementsMarked(marked=marked, unseen=achievements.summary(db, user)["unseen"])


# --- shares inside the server ---------------------------------------------------------------------------------------------------


def _share_asked(body: io.ShareAsk) -> shares.Wanted:
    return shares.Wanted(kind=body.kind, run_id=body.run_id, dashboard_id=body.dashboard_id, report_id=body.report_id,
                         card=body.card, design=body.design, title=body.title.strip())  # fmt: skip


def _share_out(db: Session, user: User, row: InsightsShare) -> io.ShareOut:
    return io.ShareOut.model_validate(shares.out(db, user, row, shares.people_of(db, [row])[row.id]))


@router.get("/shares")
def insights_shares(db: DB, user: InsightsUser, cursor: Cursor = None, limit: PageSize = 50) -> io.ShareList:
    """What you share with people of this server, and what you did, the newest first."""
    rows = shares.listing(db, user, before=time_cursor(cursor), limit=limit)
    people = shares.people_of(db, rows)
    return io.ShareList.model_validate({
        "items": [shares.out(db, user, r, people[r.id]) for r in rows], "roles": shares.roles(db),
        "next_cursor": next_time_cursor(rows, limit),
    })  # fmt: skip


@router.post("/shares/preview", response_model=io.SharePreview, response_model_exclude_unset=True)
def insights_share_preview(body: io.ShareAsk, db: DB, user: InsightsEditor, limiter: Limiter) -> Any:
    """Exactly what is stored and who may see it. Nothing is shared yet."""
    _sharing(limiter, user)
    return shares.preview(db, user, _share_asked(body))


@router.post("/shares", status_code=201)
def insights_share_create(body: io.ShareIn, db: DB, user: InsightsEditor, limiter: Limiter, ip: ClientIP) -> io.ShareOut:  # fmt: skip
    """Share a copy with people or with a role. 403 when somebody may not see all of its numbers."""
    demo.refuse(user, "public_sharing")
    _sharing(limiter, user)
    row = shares.create(db, user, _share_asked(body), user_ids=body.user_ids, role=body.role, expires_at=body.expires_at,
                        digest=body.digest, ip=ip)  # fmt: skip
    return _share_out(db, user, row)


@router.delete("/shares/{share_id}", response_model=io.ShareOut | None)
def insights_share_revoke(share_id: uuid.UUID, db: DB, user: InsightsUser, ip: ClientIP) -> Any:
    """Stop sharing, at once. One that was stopped already is taken off the list (null)."""
    row = shares.revoke(db, user, share_id, ip=ip)
    return _share_out(db, user, row) if row is not None else None


@router.get("/shared-with-me")
def insights_shared_with_me(
    db: DB, user: InsightsUser, cursor: Cursor = None, limit: PageSize = 50
) -> io.SharedWithMeList:
    """What others share with you, the newest first."""
    rows, more = shares.shared_with_me(db, user, before=time_cursor(cursor), limit=limit)
    items = [
        {"id": r.id, "kind": r.kind, "title": r.title, "owner": owner, "created_at": r.created_at, "expires_at": r.expires_at}
        for r, owner in rows
    ]  # fmt: skip
    return io.SharedWithMeList.model_validate(
        {"items": items, "next_cursor": encode_cursor([utc_iso(more[0]), str(more[1])]) if more else None}
    )


@router.get("/shared-with-me/{share_id}", response_model=io.SharedWithMeOut, response_model_exclude_unset=True)  # fmt: skip
def insights_shared(share_id: uuid.UUID, db: DB, user: InsightsUser) -> Any:
    """Open what somebody shares with you. What your account may not see has no name in it."""
    return shares.opened(db, user, share_id)


@router.get("/shared-with-me/{share_id}/card.{image}", response_class=Response)
def insights_shared_card(share_id: uuid.UUID, image: Image, db: DB, user: InsightsUser) -> Response:
    """The picture of a card somebody shares with you."""
    return drawn(shares.card_picture(db, user, share_id, image))


@router.post("/shared-with-me/{share_id}/use")
def insights_shared_use(share_id: uuid.UUID, body: io.SetupUse, db: DB, user: InsightsEditor) -> io.SetupUsed:
    """Make a shared dashboard or report your own, with your listening (``preview``: only look)."""
    refuse_demo(user)
    row, review = shares.use_setup(db, user, share_id, name=body.name, look=body.preview)
    kind = shares.opened(db, user, share_id)["content"]["setup"]["kind"]
    return io.SetupUsed.model_validate({**review, "kind": kind, "id": row.id if row is not None else None})


# --- links without an account --------------------------------------------------------------------------------------------------------


def _link_asked(body: io.LinkAsk) -> links.Wanted:
    return links.Wanted(kind=body.kind, mode=body.mode, delay_days=body.delay_days, card=body.card, design=body.design,
                        run_id=body.run_id, dashboard_id=body.dashboard_id, include_imported=body.include_imported,
                        show_name=body.show_name)  # fmt: skip


@router.get("/links")
def insights_links(db: DB, user: InsightsUser, cursor: Cursor = None, limit: PageSize = 50) -> io.LinkList:
    """Your links with the day each was last opened, the newest first. A token is never shown again."""
    rows = links.listing(db, user, before=time_cursor(cursor), limit=limit)
    reason = outside.why_not(db, user)
    return io.LinkList.model_validate({
        "items": [links.out(db, user, r) for r in rows], "available": reason is None,
        "reason": outside.NOTHING[reason] if reason else None, "limit": links.MAX_LINKS,
        "max_days": config.settings(db).link_max_days, "next_cursor": next_time_cursor(rows, limit),
    })  # fmt: skip


@router.post("/links/preview")
def insights_link_preview(body: io.LinkAsk, db: DB, user: InsightsEditor, limiter: Limiter) -> io.LinkPreview:
    """Exactly what somebody without an account would get. Nothing is made yet."""
    _sharing(limiter, user)
    return io.LinkPreview.model_validate(links.preview(db, user, _link_asked(body)))


@router.post("/links/picture", response_class=Response)
def insights_link_preview_picture(
    body: io.LinkAsk, db: DB, user: InsightsEditor, limiter: Limiter, image: Image = "png"
) -> Response:
    """The picture of a link's card before there is a link (``kind: card``): the one a visitor will get."""
    _counting(limiter, user)
    return drawn(links.preview_picture(db, user, _link_asked(body), image))


@router.post("/links", status_code=201)
def insights_link_create(body: io.LinkIn, db: DB, user: InsightsEditor, limiter: Limiter, ip: ClientIP,
                         response: Response) -> io.LinkMade:  # fmt: skip
    """Make a link that works without an account. Its address is in this answer and never again."""
    demo.refuse(user, "public_sharing")
    _sharing(limiter, user)
    row, token = links.create(db, user, _link_asked(body), label=body.label, expires_at=body.expires_at,
                              digest=body.digest, ip=ip)  # fmt: skip
    response.headers["Cache-Control"] = "no-store"
    return io.LinkMade(
        link=io.LinkOut.model_validate(links.out(db, user, row)), token=token, url=f"/shared#{token}"
    )


@router.patch("/links/{link_id}")
def insights_link_update(link_id: uuid.UUID, body: io.LinkUpdate, db: DB, user: InsightsEditor, ip: ClientIP) -> io.LinkOut:  # fmt: skip
    """Another name or another end. 409 when it has ended."""
    demo.refuse(user, "public_sharing")
    row = links.update_link(db, user, link_id, label=body.label, expires_at=body.expires_at, ip=ip)
    return io.LinkOut.model_validate(links.out(db, user, row))


@router.delete("/links/{link_id}", response_model=io.LinkOut | None)
def insights_link_revoke(link_id: uuid.UUID, db: DB, user: InsightsUser, ip: ClientIP) -> Any:
    """Take a link back: it opens nothing from now on. One that was taken back already is taken off the list (null)."""
    row = links.revoke(db, user, link_id, ip=ip)
    return links.out(db, user, row) if row is not None else None


# --- the public profile ----------------------------------------------------------------------------------------------------------------


@router.get("/profile")
def insights_profile(db: DB, user: InsightsUser) -> io.InsightsProfileOut:
    """What your public page shows of your statistics, and to whom."""
    return io.InsightsProfileOut.model_validate(profile.get_out(db, user))


@router.put("/profile")
def insights_profile_update(body: io.InsightsProfileIn, db: DB, user: InsightsEditor, ip: ClientIP) -> io.InsightsProfileOut:  # fmt: skip
    """Say who sees what. 403 when this server doesn't allow anything but ``private``."""
    demo.refuse(user, "public_sharing")
    profile.update(
        db, user, visibility=body.visibility, config=profile.read_config(body.config.dump()), ip=ip
    )
    return io.InsightsProfileOut.model_validate(profile.get_out(db, user))


@router.post("/profile/preview")
def insights_profile_preview(body: profile.ProfileConfig, db: DB, user: InsightsEditor, limiter: Limiter) -> io.ProfilePreview:  # fmt: skip
    """The page as others would see it with these settings, before anything is on."""
    _sharing(limiter, user)
    return io.ProfilePreview.model_validate(profile.preview(db, user, profile.read_config(body.dump())))


# --- embeds -----------------------------------------------------------------------------------------------------------------------------


def _options(db: Session, user: User, body: io.EmbedOptionsIn) -> embeds.Options:
    return embeds.read_options(db, user, card=body.card, design=body.design, delay_days=body.delay_days, show_name=body.show_name)  # fmt: skip


@router.get("/embeds")
def insights_embeds(db: DB, user: InsightsUser, request: Request) -> io.EmbedList:
    """Your cards on other websites, with the code to put them there."""
    base = api_base(request)
    items = [embeds.out(db, user, r, api_base=base) for r in embeds.listing(db, user)]
    return io.EmbedList.model_validate({"items": items, "limit": embeds.MAX_EMBEDS})


@router.post("/embeds/preview")
def insights_embed_preview(body: io.EmbedOptionsIn, db: DB, user: InsightsEditor, limiter: Limiter) -> io.EmbedPreview:  # fmt: skip
    """What the embed would show now."""
    _sharing(limiter, user)
    return io.EmbedPreview.model_validate(embeds.preview(db, user, _options(db, user, body)))


@router.post("/embeds", status_code=201)
def insights_embed_create(body: io.EmbedIn, db: DB, user: InsightsEditor, limiter: Limiter, request: Request,
                          ip: ClientIP) -> io.EmbedOut:  # fmt: skip
    demo.refuse(user, "public_sharing")
    _sharing(limiter, user)
    row = embeds.create(db, user, _options(db, user, body.options), name=body.name, allowed_domains=body.allowed_domains,
                        expires_at=body.expires_at, ip=ip)  # fmt: skip
    return io.EmbedOut.model_validate(embeds.out(db, user, row, api_base=api_base(request)))


@router.patch("/embeds/{embed_id}")
def insights_embed_update(embed_id: uuid.UUID, body: io.EmbedUpdate, db: DB, user: InsightsEditor, request: Request,
                          ip: ClientIP) -> io.EmbedOut:  # fmt: skip
    """Change what you send; what is on other pages changes with it."""
    demo.refuse(user, "public_sharing")
    sent = {k: getattr(body, k) for k in body.model_fields_set if k != "options"}
    options = _options(db, user, body.options) if body.options is not None else None
    row = embeds.update_embed(db, user, embed_id, changes=sent, options=options, ip=ip)
    return io.EmbedOut.model_validate(embeds.out(db, user, row, api_base=api_base(request)))


@router.delete("/embeds/{embed_id}", response_model=io.EmbedOut | None)
def insights_embed_revoke(
    embed_id: uuid.UUID, db: DB, user: InsightsUser, request: Request, ip: ClientIP
) -> Any:
    """Take an embed away: it shows nothing from now on. One that was already is taken off the list (null)."""
    row = embeds.revoke(db, user, embed_id, ip=ip)
    return embeds.out(db, user, row, api_base=api_base(request)) if row is not None else None
