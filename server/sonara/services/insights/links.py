"""Links that work without an account (§58.41, decisions §15): ``/shared#<token>``. **Owned by IF.** The threat model is in the
phase's notes; every point of it has a test.

**The token** is 256 random bits, shown once. Only its SHA-256 is stored. It stands after ``#``, so no server sees it in an
address; the page sends it in the header ``X-Insights-Link``.

**What it opens** is settled when it's made: the profile (``live``), a card (``snapshot`` or ``live``), a report
(``snapshot``). A snapshot holds what is shown; a live one is counted again, once a day, up to ``delay_days`` ago.

**Every request** looks the link up (:func:`resolve`), and what isn't there, has ended, was taken back or whose person,
permission or server switch is gone is the same 404. So is a snapshot made when less was hidden than now
(``outside.still_fine``): its owner sees in their list that it has to be made again.

Uses are counted with the day of the last one, never with who it was.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import InsightsLink, User
from sonara.services import audit, demo
from sonara.services.insights import card_content, cards, config, outside, profile, shared_pages, tick
from sonara.services.insights.card_content import Built, CardAsk

__all__ = ["DEFAULT_DAYS", "HEADER", "MAX_LINKS", "Wanted", "card_picture", "chart_picture", "create", "get", "listing", "opened",
           "out", "preview", "resolve", "revoke", "revoke_all", "state_of", "update_link"]  # fmt: skip

HEADER = "X-Insights-Link"
DEFAULT_DAYS = 30
MAX_LINKS = 50  # that work, per person
MAX_KEPT = 200  # with those that ended
GONE = "This link doesn't work. It may have ended, or it was taken back."
MAX_TOKEN = 200

Kind = Literal["profile", "card", "report"]
Mode = Literal["snapshot", "live"]


@dataclass(frozen=True)
class Wanted:
    """What a link shows. ``card``: the question; ``design``: the look (``cards.design_of``); ``run_id`` or ``dashboard_id``:
    the report. ``show_name``: with the person's display name."""

    kind: Kind
    mode: Mode = "snapshot"
    delay_days: int = 1
    card: CardAsk | None = None
    design: str | Mapping[str, Any] | None = None
    run_id: uuid.UUID | None = None
    dashboard_id: uuid.UUID | None = None
    include_imported: bool = False
    show_name: bool = False


@dataclass
class _Made:
    """What is stored, and what the person is told about it."""

    config: dict[str, Any] = field(default_factory=dict)
    snapshot: dict[str, Any] | None = None
    page: dict[str, Any] = field(default_factory=dict)
    left_out: list[dict[str, str]] = field(default_factory=list)
    reason: str | None = None


# --- making one -----------------------------------------------------------------------------------------------------------


def _check(wanted: Wanted) -> None:
    if not 0 <= wanted.delay_days <= 365:
        raise ValidationFailed({"delay_days": ["0 to 365 days."]})
    if (wanted.kind == "card") != (wanted.card is not None):
        raise ValidationFailed({"card": ["A link to a card says which card, and only such a link."]})
    if wanted.card is not None:
        card_content.check_outside(wanted.card)
        if wanted.kind == "card" and wanted.card.kind == "achievement" and wanted.mode == "live":
            raise ValidationFailed({"mode": ["An achievement doesn't change. Share it as it is."]})
    if wanted.kind == "profile" and wanted.mode != "live":
        raise ValidationFailed({"mode": ["A link to your profile shows it as it is, so it is live."]})
    if wanted.kind == "report" and wanted.mode != "snapshot":
        raise ValidationFailed({"mode": ["A report is shared as it was made. Choose a snapshot."]})
    if (wanted.kind == "report") != (wanted.run_id is not None or wanted.dashboard_id is not None):
        raise ValidationFailed({"run_id": ["A link to a report says which report, and only such a link."]})


def _make(db: Session, user: User, wanted: Wanted, now: datetime | None) -> _Made:
    _check(wanted)
    name = user.display_name if wanted.show_name else None
    if wanted.kind == "profile":
        return _profile(db, user, now)
    if wanted.kind == "report":
        page = shared_pages.page_of(db, user, run_id=wanted.run_id, dashboard_id=wanted.dashboard_id, now=now)
        report, asked = shared_pages.charts(db, user, page, include_imported=wanted.include_imported,
                                            delay_days=wanted.delay_days)  # fmt: skip
        shown = {"kind": "report", "name": name, "through": asked.last, "report": report}
        snapshot = {
            "report": report,
            "first": asked.first,
            "last": asked.last,
            "since": asked.since,
            "hiding": outside.hiding(db, user),
        }
        reason = None if report["sections"] else "None of this can be shown without an account."
        return _Made({"show_name": wanted.show_name}, snapshot, shown, asked.left_out, reason)
    ask, design, built = _card(db, user, wanted, now)
    made = _Made({"ask": ask.dump(), "design": design, "show_name": wanted.show_name},
                 page=_card_page(db, user, built, design, wanted.show_name), reason=built.message)  # fmt: skip
    if wanted.mode == "snapshot":
        made.snapshot = {"built": built.dump(), "first": built.first, "last": built.last, "hiding": outside.hiding(db, user)}  # fmt: skip
    return made


def _card(
    db: Session, user: User, wanted: Wanted, now: datetime | None
) -> tuple[card_content.CardAsk, dict[str, Any], Built]:
    """The card of a link: what it asks, how it looks and what it says."""
    assert wanted.card is not None
    ask = wanted.card.model_copy(update={"include_imported": wanted.include_imported})
    # the name is this link's choice: a design that shows one doesn't put it on a page for everybody
    design = {
        **cards.design_of(db, user, wanted.design).model_dump(mode="json"),
        "show_name": wanted.show_name,
    }
    built = cards.content(db, user, ask, outside_only=True, delay_days=wanted.delay_days, now=now)
    return ask, design, built


def _profile(db: Session, user: User, now: datetime | None) -> _Made:
    row = profile.get(db, user)
    settings = profile.config_of(row)
    shown = profile.page(db, user, settings, now=now)
    reason = None
    if profile.visibility(row) == "private":
        reason = "Your profile is private. Choose who sees it first."
    elif not settings.on:
        reason = "Nothing on your profile is turned on."
    return _Made(
        page={"kind": "profile", "name": shown["name"], "through": None, "profile": shown}, reason=reason
    )


def _card_page(
    db: Session, user: User, built: Built, design: Mapping[str, Any], show_name: bool
) -> dict[str, Any]:
    name = user.display_name if show_name else None
    return {
        "kind": "card", "name": name, "through": built.last,
        "card": {"content": built.content, "pictures": cards.inlined(db, built.pictures), "design": dict(design), "name": name},
    }  # fmt: skip


def preview(db: Session, user: User, wanted: Wanted, *, now: datetime | None = None) -> dict[str, Any]:
    """Exactly what a visitor would get (``page``) with the ``digest`` to send along when it's made, and for the person what
    was left out, what nobody sees in any number, and why it can't be made (``problems``)."""
    made = _make(db, user, wanted, now)
    reason = outside.why_not(db, user)
    problems = [outside.NOTHING[reason]] if reason else []
    if made.reason is not None:
        problems.append(made.reason)
    return {
        "page": made.page, "digest": _digest(made), "left_out": made.left_out, "problems": problems,
        "hidden": outside.sentences(db, user, include_imported=wanted.include_imported),
    }  # fmt: skip


def preview_picture(
    db: Session, user: User, wanted: Wanted, image: cards.Image, *, now: datetime | None = None
) -> cards.Picture:
    """The picture of a link's card before there is a link: with its delay, its imported history and its name, so it's the one
    visitors will get."""
    if wanted.kind != "card":
        raise ValidationFailed({"kind": ["Only a card has a picture."]})
    _check(wanted)
    _, design, built = _card(db, user, wanted, now)
    return cards.picture(db, user, built, cards.design_of(db, user, design), image)


def _digest(made: _Made) -> str:
    return outside.digest([made.config, made.page])


def create(
    db: Session,
    user: User,
    wanted: Wanted,
    *,
    label: str = "",
    expires_at: datetime | None = None,
    digest: str | None = None,
    now: datetime | None = None,
    ip: str | None = None,
) -> tuple[InsightsLink, str]:
    """The link and its token, which is never shown again. ``digest``: of the preview the person agreed to; Conflict
    (``details.reason`` ``changed``) when it would show something else by now."""
    demo.refuse(user, "public_sharing")
    if (reason := outside.why_not(db, user)) is not None:
        outside.refuse(reason)
    moment = now or utcnow()
    until = _until(db, expires_at, moment)
    # nobody passes the limit twice, and deleting history waits until this is there to be deleted
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    made = _make(db, user, wanted, now)
    if made.reason is not None:
        raise Conflict(made.reason, details={"reason": "empty"})
    if digest is not None and digest != _digest(made):
        raise Conflict(
            "What this would show has changed. Look at it again.",
            details={"reason": "changed", "digest": _digest(made)},
        )
    _room(db, user, moment)
    token = secrets.token_urlsafe(32)
    row = InsightsLink(
        user_id=user.id, kind=wanted.kind, label=label.strip()[:120], token_hash=_hash(token), config=made.config,
        snapshot=made.snapshot, mode=wanted.mode, delay_days=wanted.delay_days, expires_at=until,
    )  # fmt: skip
    db.add(row)
    db.flush()
    audit.record(db, "insights.link.create", actor=user, target_type="insights_link", target_id=row.id, ip_address=ip,
                 details={"kind": row.kind, "mode": row.mode, "expires_at": until.isoformat()})  # fmt: skip
    return row, token


def _until(db: Session, expires_at: datetime | None, now: datetime) -> datetime:
    most = config.settings(db).link_max_days
    if expires_at is None:
        return now + timedelta(days=min(DEFAULT_DAYS, most))
    if not now < expires_at <= now + timedelta(days=most, minutes=5):
        raise ValidationFailed(
            {"expires_at": [f"A day from tomorrow on, at most {most} days ahead on this server."]}
        )
    return expires_at


def _room(db: Session, user: User, now: datetime) -> None:
    live = (InsightsLink.revoked_at.is_(None)) & (InsightsLink.expires_at > now)
    working, kept = db.execute(
        select(func.count().filter(live), func.count()).select_from(InsightsLink).where(InsightsLink.user_id == user.id)
    ).one()  # fmt: skip
    if working >= MAX_LINKS:
        raise Conflict(
            f"You can have up to {MAX_LINKS} links. Stop sharing one first.", details={"reason": "limit"}
        )
    if kept >= MAX_KEPT:  # the ended ones are only a list to look at
        old = db.scalars(select(InsightsLink).where(InsightsLink.user_id == user.id, ~live)
                         .order_by(InsightsLink.created_at).limit(kept - MAX_KEPT + 1))  # fmt: skip
        for row in old.all():
            db.delete(row)


# --- one's own links ---------------------------------------------------------------------------------------------------------


def get(db: Session, user: User, link_id: uuid.UUID) -> InsightsLink:
    row = db.get(InsightsLink, link_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Link not found.")
    return row


def listing(
    db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50
) -> list[InsightsLink]:
    """The person's links, also those that ended, the newest first."""
    stmt = select(InsightsLink).where(InsightsLink.user_id == user.id)
    if before is not None:
        stmt = stmt.where(or_(InsightsLink.created_at < before[0],
                              (InsightsLink.created_at == before[0]) & (InsightsLink.id < before[1])))  # fmt: skip
    return list(
        db.scalars(stmt.order_by(InsightsLink.created_at.desc(), InsightsLink.id.desc()).limit(limit))
    )


def state_of(db: Session, user: User, row: InsightsLink, *, now: datetime | None = None) -> str:
    """``active``, or why it doesn't open: ``revoked``, ``expired``, ``off`` (the server, the person or the permission),
    ``outdated`` (something is hidden now that wasn't when it was made), ``private`` (the profile is)."""
    if row.revoked_at is not None:
        return "revoked"
    if _ended(db, row, now or utcnow()):
        return "expired"
    if outside.why_not(db, user) is not None:
        return "off"
    if row.mode == "snapshot" and not outside.still_fine(db, user, (row.snapshot or {}).get("hiding")):
        return "outdated"
    if row.kind == "profile" and profile.visibility(profile.get(db, user)) == "private":
        return "private"
    return "active"


def out(db: Session, user: User, row: InsightsLink) -> dict[str, Any]:
    """A link for its owner. The token isn't known any more."""
    made = row.snapshot or {}
    ask = row.config.get("ask") or {}
    return {
        "id": row.id, "kind": row.kind, "label": row.label, "mode": row.mode,
        "delay_days": row.delay_days if row.kind != "profile" else None,  # each of its statistics has its own
        "card": ask.get("kind"), "title": (made.get("report") or {}).get("title"), "state": state_of(db, user, row),
        "created_at": row.created_at, "expires_at": _end(db, row), "revoked_at": row.revoked_at,
        "last_used_on": row.last_used_on, "uses": row.uses,
    }  # fmt: skip


def update_link(
    db: Session,
    user: User,
    link_id: uuid.UUID,
    *,
    label: str | None = None,
    expires_at: datetime | None = None,
    ip: str | None = None,
) -> InsightsLink:
    """Another name, or another end. What it shows stays."""
    row = get(db, user, link_id)
    if row.revoked_at is not None or _ended(db, row, utcnow()):
        raise Conflict("This link has ended. Make a new one.", details={"reason": "ended"})
    if label is not None:
        row.label = label.strip()[:120]
    if expires_at is not None:
        row.expires_at = _until(db, expires_at, utcnow())
        audit.record(db, "insights.link.update", actor=user, target_type="insights_link", target_id=row.id, ip_address=ip,
                     details={"expires_at": row.expires_at.isoformat()})  # fmt: skip
    db.flush()
    return row


def revoke(db: Session, user: User, link_id: uuid.UUID, *, ip: str | None = None) -> InsightsLink | None:
    """Take a link back: it opens nothing from the next request on, and what it showed is deleted with it. One that was
    taken back already is removed from the list (None)."""
    row = get(db, user, link_id)
    if row.revoked_at is not None:
        db.delete(row)
        db.flush()
        return None
    row.revoked_at, row.snapshot = utcnow(), None
    db.flush()
    audit.record(db, "insights.link.revoke", actor=user, target_type="insights_link", target_id=row.id, ip_address=ip,
                 details={"kind": row.kind})  # fmt: skip
    return row


@tick.step("links.ended", every=timedelta(hours=1), order=320, always=True)
def _let_go(db: Session, now: datetime) -> int:
    """What a link showed isn't kept after it ended."""
    stmt = update(InsightsLink).where(InsightsLink.snapshot.is_not(None), InsightsLink.expires_at <= now).values(snapshot=None)  # fmt: skip
    return int(getattr(db.execute(stmt), "rowcount", 0) or 0)


def revoke_all(db: Session, user_id: uuid.UUID | None = None) -> int:
    """Take back every link of a person, or of the whole server (after a restore: links that were taken back since the
    backup would work again). Returns how many worked."""
    stmt = update(InsightsLink).where(InsightsLink.revoked_at.is_(None))
    if user_id is not None:
        stmt = stmt.where(InsightsLink.user_id == user_id)
    result = db.execute(
        stmt.values(revoked_at=utcnow(), snapshot=None).execution_options(synchronize_session="fetch")
    )
    return int(getattr(result, "rowcount", 0) or 0)


# --- opening one -------------------------------------------------------------------------------------------------------------


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _end(db: Session, row: InsightsLink) -> datetime | None:
    """When it ends: a shorter maximum an administrator set later counts for old links too."""
    most = row.created_at + timedelta(days=config.settings(db).link_max_days)
    return min(row.expires_at, most) if row.expires_at is not None else most


def _ended(db: Session, row: InsightsLink, now: datetime) -> bool:
    end = _end(db, row)
    return end is None or end <= now


def resolve(db: Session, token: str | None, *, now: datetime | None = None) -> tuple[InsightsLink, User]:
    """The link and whose it is. The same NotFound for everything that doesn't work."""
    row = (
        db.scalar(select(InsightsLink).where(InsightsLink.token_hash == _hash(token)))
        if token and len(token) <= MAX_TOKEN
        else None
    )
    owner = db.get(User, row.user_id) if row is not None else None
    if row is None or owner is None or state_of(db, owner, row, now=now) != "active":
        raise NotFound(GONE)
    return row, owner


def opened(db: Session, token: str | None, *, now: datetime | None = None) -> dict[str, Any]:
    """What a visitor sees: ``{"kind", "name", "through", "card" | "report" | "profile"}``. Counts the visit."""
    row, owner = resolve(db, token, now=now)
    page = _page(db, owner, row, now)
    today = (now or utcnow()).date()
    db.execute(update(InsightsLink).where(InsightsLink.id == row.id).values(uses=InsightsLink.uses + 1, last_used_on=today)
               .execution_options(synchronize_session=False))  # fmt: skip
    return page


def _page(db: Session, owner: User, row: InsightsLink, now: datetime | None) -> dict[str, Any]:
    name = bool(row.config.get("show_name"))
    if row.kind == "profile":
        settings = profile.behind_link(db, owner)
        if settings is None:
            raise NotFound(GONE)
        shown = profile.page(db, owner, settings, now=now)
        return {"kind": "profile", "name": shown["name"], "through": None, "profile": shown}
    if row.kind == "report":
        made = row.snapshot or {}
        return {"kind": "report", "name": owner.display_name if name else None, "through": made["last"],
                "report": made["report"]}  # fmt: skip
    built = _built(db, owner, row, now)
    if built.content is None:  # a live card whose plays are gone or too few by now
        raise NotFound(GONE)
    return _card_page(db, owner, built, row.config["design"], name)


def _built(db: Session, owner: User, row: InsightsLink, now: datetime | None) -> Built:
    if row.mode == "snapshot":
        return Built.load((row.snapshot or {})["built"])
    ask = cards.ask_of(row.config["ask"])
    return cards.content(db, owner, ask, outside_only=True, delay_days=row.delay_days, now=now)


def card_picture(
    db: Session, token: str | None, image: cards.Image, *, now: datetime | None = None
) -> cards.Picture:
    """The card behind a link, drawn."""
    row, owner = resolve(db, token, now=now)
    built = _built(db, owner, row, now) if row.kind == "card" else Built()
    if built.content is None:
        raise NotFound(GONE)
    return cards.picture(db, owner, built, cards.design_of(db, owner, row.config["design"]), image)


def chart_picture(
    db: Session, token: str | None, number: int, image: cards.Image, *, dark: bool = False, now: datetime | None = None
) -> cards.Picture:  # fmt: skip
    """One chart of the report behind a link, drawn (``number``: its place among the blocks, from 0)."""
    row, _ = resolve(db, token, now=now)
    report = (row.snapshot or {}).get("report") or {}
    blocks = [b for section in report.get("sections") or () for b in section["blocks"]]
    if row.kind != "report" or not 0 <= number < len(blocks) or blocks[number]["chart"] is None:
        raise NotFound(GONE)
    return cards.drawn_chart(blocks[number]["chart"], image, dark=dark)
