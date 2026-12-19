"""Statistics cards (§58.40): how they look, the picture, and cards somebody keeps. **Owned by IF.** What a card says is
counted in ``card_content``; how it is drawn is ``render/cards.py``.

* :func:`content` gives what a card says, from the cache where it can: the key names everything the numbers rest on
  (``outside.state``), so after somebody hides an artist or deletes plays there is no old answer to find.
* :func:`picture` draws it. A picture is kept under what is drawn, so it can't outlive its content.
* A kept card (``insights_cards``) is the content as it was: nothing is counted again when it's opened. ``outside.history_deleted``
  deletes those that counted days which are deleted.

Making a card shares nothing. Shares, links, the profile and embeds count on their own, as the people who see it may see it.
"""

from __future__ import annotations

import base64
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError
from redis import RedisError
from sqlalchemy import Text, cast, delete, func, or_, select, update
from sqlalchemy.orm import Session

from sonara.core import cache
from sonara.core.errors import Conflict, NotFound, ServiceUnavailable, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Artwork, InsightsCard, InsightsCardDesign, User
from sonara.services.insights import card_content, merges, notify, outside, registry
from sonara.services.insights.card_content import Built, CardAsk

if TYPE_CHECKING:
    from sonara.services.insights.render.cards import CardDesign

__all__ = ["DEFAULT", "Card", "Picture", "ask_of", "choices", "content", "delete_card", "delete_design", "design_file", "design_of", "designs",
           "drawn", "drawn_chart", "get", "inlined", "keep", "listing", "look", "make", "once", "out", "picture", "save_design", "set_default",
           "update_design"]  # fmt: skip

DEFAULT = "ink"
MAX_DESIGNS = 50
MAX_CARDS = 200
FLOW_CARDS = (
    100  # of those, what workflows made: the oldest go, or a weekly workflow would stop after four years
)
Image = Literal["png", "svg"]
MEDIA: dict[str, str] = {"png": "image/png", "svg": "image/svg+xml"}

OWN_TTL_S = 120  # the person's own preview: the picture asked for right after it, and its other formats
LIVE_TTL_S = 3600  # without a delay: others see new plays once an hour
DAILY_TTL_S = 6 * 3600
PICTURE_TTL_S = 6 * 3600
SMALL, SMALL_BYTES = (
    128,
    64 * 1024,
)  # a cover in a page's data: pixels, and what one without small versions may have
BUSY_S, WAIT_S = 30, 1.0


# --- asking once ----------------------------------------------------------------------------------------------------------


def once(key: str, ttl_s: int, count: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """``count()``, or what it gave before. One request counts at a time; the others wait a moment for it and are sent
    away when it takes longer, so a page many people open at once costs one answer."""
    if (found := cache.get(key)) is not None:
        return dict(found)
    busy, mine = f"{key}:busy", uuid.uuid4().hex
    try:
        held = bool(get_redis().set(busy, mine, nx=True, ex=BUSY_S))
    except RedisError:  # without Redis nothing is kept and everybody counts
        return count()
    if not held:
        waited = 0.0
        while waited < WAIT_S:
            time.sleep(0.1)
            waited += 0.1
            if (found := cache.get(key)) is not None:
                return dict(found)
        raise ServiceUnavailable("This is being counted. Try again in a moment.", details={"reason": "busy"})
    try:
        made = count()
        cache.put(key, made, ttl_s)
        return made
    finally:
        try:
            if get_redis().get(busy) == mine:
                get_redis().delete(busy)
        except RedisError:
            pass


# --- what it says -----------------------------------------------------------------------------------------------------------


def ask_of(raw: Mapping[str, Any] | CardAsk, field: str = "ask") -> CardAsk:
    """A stored or sent question. ValidationFailed, with ``field`` before the names, when it isn't one."""
    if isinstance(raw, CardAsk):
        return raw
    try:
        return CardAsk.model_validate(dict(raw))
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            where = ".".join([field, *(str(p) for p in err["loc"])])
            fields.setdefault(where, []).append(str(err["msg"]).removeprefix("Value error, "))
        raise ValidationFailed(fields) from None


def content(
    db: Session,
    user: User,
    ask: CardAsk,
    *,
    outside_only: bool = False,
    delay_days: int = 0,
    now: datetime | None = None,
    fresh: bool = False,
) -> Built:
    """What the card says now (``card_content.build``), kept for a moment. ``outside_only``: for people without an account,
    kept for the day (an hour without a delay)."""
    at = now or utcnow()
    if ask.kind in ("blend", "achievement") and not outside_only:
        return card_content.build(
            db, user, ask, delay_days=delay_days, now=now
        )  # rests on more than plays; cheap
    hour = at.strftime("%Y-%m-%dT%H")
    if not outside_only:
        moment, ttl = at.strftime("%Y-%m-%dT%H:%M"), OWN_TTL_S
    elif delay_days:
        moment, ttl = outside.through(_local_day(db, user, at), delay_days).isoformat(), DAILY_TTL_S
    else:
        moment, ttl = hour, LIVE_TTL_S
    key = cache.key("insights-card", outside.state(db, user), ask.dump(), outside_only, delay_days, moment)

    def count() -> dict[str, Any]:
        made = card_content.build(db, user, ask, outside_only=outside_only, delay_days=delay_days, now=now)
        return made.dump()

    return Built.load(count() if fresh else once(key, ttl, count))


def _local_day(db: Session, user: User, at: datetime) -> date:
    from sonara.services.timemachine import preferences

    return at.astimezone(preferences.zone(db, user)).date()


# --- how it looks -----------------------------------------------------------------------------------------------------------


def _checked(raw: Mapping[str, Any]) -> CardDesign:
    """A design somebody sends or saved (``render.cards.parse`` says what is wrong, under ``design``)."""
    from sonara.services.insights.render import cards

    try:
        _, _, design = cards.parse(
            {"format": cards.FORMAT, "version": cards.FORMAT_VERSION, "name": "Design", "design": dict(raw)}
        )
    except ValidationFailed as exc:
        fields = (exc.details or {}).get("fields") or {}
        raise ValidationFailed({k.removeprefix("content."): v for k, v in fields.items()}) from None
    return design


def design_of(
    db: Session, user: User, value: str | uuid.UUID | Mapping[str, Any] | None = None
) -> CardDesign:
    """The design a card is drawn with: the key of one Sonara comes with, the id of a saved one, the design itself, or
    None for the person's usual one."""
    from sonara.services.insights.render.cards import DESIGNS

    if isinstance(value, Mapping):
        return _checked(value)
    if value is None:
        usual = db.scalar(select(InsightsCardDesign).where(InsightsCardDesign.user_id == user.id, InsightsCardDesign.is_default))  # fmt: skip
        return _checked(usual.design) if usual is not None else DESIGNS[DEFAULT].design
    if isinstance(value, str) and value in DESIGNS:
        return DESIGNS[value].design
    try:
        return _checked(_design(db, user, uuid.UUID(str(value))).design)
    except ValueError:
        raise NotFound("Design not found.") from None


def look(db: Session, user: User, value: Any = None) -> tuple[CardDesign, list[str]]:
    """:func:`design_of` for a preview: colors somebody is still choosing are moved to the nearest that can be read, and the
    fields that were moved are named."""
    from sonara.services.insights.query.schema import problems
    from sonara.services.insights.render import cards

    if not isinstance(value, Mapping):
        return design_of(db, user, value), []
    try:
        return cards.corrected(value)
    except ValidationError as exc:
        raise ValidationFailed(problems(exc, "design")) from None


def choices(db: Session, user: User) -> list[dict[str, Any]]:
    """Every design there is to choose: Sonara's, then the person's own."""
    from sonara.services.insights.render.cards import DESIGNS

    own = designs(db, user)
    usual = next((str(r.id) for r in own if r.is_default), DEFAULT)
    return [
        *({"ref": b.key, "name": b.name, "description": b.description, "own": False, "is_default": b.key == usual,
           "design": b.design.model_dump(mode="json")} for b in DESIGNS.values()),
        *({"ref": str(r.id), "name": r.name, "description": r.description, "own": True, "is_default": str(r.id) == usual,
           "design": r.design} for r in own),
    ]  # fmt: skip


def _design(db: Session, user: User, design_id: uuid.UUID) -> InsightsCardDesign:
    row = db.get(InsightsCardDesign, design_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Design not found.")
    return row


def designs(db: Session, user: User) -> list[InsightsCardDesign]:
    """The person's own designs, by name."""
    return list(
        db.scalars(
            select(InsightsCardDesign)
            .where(InsightsCardDesign.user_id == user.id)
            .order_by(func.lower(InsightsCardDesign.name), InsightsCardDesign.id)
        )
    )


def save_design(
    db: Session, user: User, content: Any, *, name: str | None = None, ref: str | None = None
) -> InsightsCardDesign:
    """Keep a card design (an ``insights_card`` file, or the content of a template of that kind). ``ref``: the template it
    came from."""
    from sonara.services.insights.render import cards

    own_name, description, design = cards.parse(content)
    count = db.scalar(
        select(func.count()).select_from(InsightsCardDesign).where(InsightsCardDesign.user_id == user.id)
    )
    if (count or 0) >= MAX_DESIGNS:
        raise Conflict(f"You can keep up to {MAX_DESIGNS} card designs. Delete one you don't need.")
    row = InsightsCardDesign(user_id=user.id, name=(name or own_name)[:100], description=description, ref=ref,
                             design=design.model_dump(mode="json"))  # fmt: skip
    db.add(row)
    db.flush()
    return row


def update_design(
    db: Session,
    user: User,
    design_id: uuid.UUID,
    *,
    name: str | None = None,
    description: str | None = None,
    design: Mapping[str, Any] | None = None,
) -> InsightsCardDesign:
    row = _design(db, user, design_id)
    if name is not None:
        if not name.strip() or len(name.strip()) > 100:
            raise ValidationFailed({"name": ["A name of 1 to 100 characters."]})
        row.name = name.strip()
    if description is not None:
        row.description = description.strip()[:1000]
    if design is not None:
        row.design = _checked(design).model_dump(mode="json")
    db.flush()
    return row


def set_default(db: Session, user: User, design_id: uuid.UUID | None) -> None:
    """The design used when none is chosen (None: Sonara's own)."""
    chosen = _design(db, user, design_id) if design_id is not None else None
    db.execute(
        update(InsightsCardDesign)
        .where(InsightsCardDesign.user_id == user.id, InsightsCardDesign.is_default)
        .values(is_default=False)
    )
    db.flush()
    if chosen is not None:
        chosen.is_default = True
    db.flush()


def delete_design(db: Session, user: User, design_id: uuid.UUID) -> None:
    """Cards, links and shares keep the look they were made with."""
    db.delete(_design(db, user, design_id))
    db.flush()


def design_file(db: Session, user: User, design_id: uuid.UUID) -> dict[str, Any]:
    """The file :func:`save_design` reads again, here or on another server."""
    from sonara.services.insights.render import cards

    row = _design(db, user, design_id)
    return cards.portable(row.name, row.description, _checked(row.design))


# --- the picture --------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Picture:
    """``notes``: what to tell the person about it (names no font on this server can draw)."""

    data: bytes
    media_type: str
    notes: tuple[str, ...] = ()


def _files(db: Session, pictures: Mapping[str, str], size: Callable[[str], int | None]) -> dict[str, tuple[bytes, str]]:  # fmt: skip
    """The image files (and what they are) by the names in the content. One that can't be read is left out, and a plain tile
    is drawn. ``size``: how large for a name (None: as it is)."""
    from sonara.services.library import artwork

    ids = {name: uuid.UUID(i) for name, i in pictures.items()}
    rows = {a.id: a for a in db.scalars(select(Artwork).where(Artwork.id.in_(ids.values())))} if ids else {}
    out = {}
    for name, artwork_id in ids.items():
        row = rows.get(artwork_id)
        if row is None:
            continue
        try:
            path, kind = artwork.resolve_file(row, size(name), db=db)
            out[name] = (path.read_bytes(), kind)
        except (OSError, ValueError):
            continue
    return out


def _images(db: Session, content: Mapping[str, Any], pictures: Mapping[str, str]) -> dict[str, bytes]:
    """The whole picture for the one the card is about, small ones for rows."""
    large = {content.get("backdrop"), (content.get("lead") or {}).get("picture")}
    return {
        n: data for n, (data, _) in _files(db, pictures, lambda name: None if name in large else 256).items()
    }


def drawn(
    db: Session,
    design: CardDesign,
    content: Mapping[str, Any],
    pictures: Mapping[str, str],
    *,
    image: Image = "png",
    name: str = "",
) -> Picture:
    """The card as a file. ``pictures``: artwork ids by the names in the content. ``name``: whose card it is, drawn only if
    the design shows it."""
    from sonara.services.insights.render import cards

    shown = cards.CardContent.model_validate(
        {**content, "name": name if design.show_name else ""}, strict=False
    )
    wanted = (
        {n: pictures[n] for n in shown.picture_names() if n in pictures} if design.artwork != "none" else {}
    )
    key = cache.key("insights-picture", cards.digest(design, shown), wanted, image)

    def draw() -> dict[str, Any]:
        scene = cards.draw(design, shown, _images(db, content, wanted))
        file = scene.png(1) if image == "png" else scene.svg()
        return {"data": base64.b64encode(file.data).decode(), "notes": file.notes}

    made = once(key, PICTURE_TTL_S, draw)
    return Picture(base64.b64decode(made["data"]), MEDIA[image], tuple(made["notes"]))


def inlined(db: Session, pictures: Mapping[str, str]) -> dict[str, str]:
    """Small versions of the covers as data, by the names in the content, for pages that draw a card themselves: a link to
    a cover would carry its id."""
    if not pictures:
        return {}

    def read() -> dict[str, Any]:
        return {name: f"data:{kind};base64,{base64.b64encode(data).decode()}"
                for name, (data, kind) in _files(db, pictures, lambda _: SMALL).items()
                if len(data) <= SMALL_BYTES}  # fmt: skip

    return dict(once(cache.key("insights-covers", dict(pictures)), PICTURE_TTL_S, read))


def picture(db: Session, user: User, built: Built, design: CardDesign, image: Image = "png") -> Picture:
    """The picture of a card that has content."""
    if built.content is None:
        raise _empty(built)
    return drawn(db, design, built.content, built.pictures, image=image, name=user.display_name)


def drawn_chart(chart: Mapping[str, Any], image: Image = "png", *, dark: bool = False) -> Picture:
    """A chart on its own (``ChartSpec`` as JSON), for pages about a report."""
    from sonara.services.insights.render import charts
    from sonara.services.insights.render.spec import ChartSpec
    from sonara.services.insights.render.theme import DARK, LIGHT

    spec = ChartSpec.model_validate(dict(chart), strict=False)

    def draw() -> dict[str, Any]:
        scene = charts.chart(spec, theme=DARK if dark else LIGHT)
        file = scene.png(2) if image == "png" else scene.svg()
        return {"data": base64.b64encode(file.data).decode(), "notes": file.notes}

    key = cache.key("insights-chart", registry.CALCULATION_VERSION, spec.model_dump(mode="json"), dark, image)
    made = once(key, PICTURE_TTL_S, draw)
    return Picture(base64.b64decode(made["data"]), MEDIA[image], tuple(made["notes"]))


def _empty(built: Built) -> Conflict:
    return Conflict(
        built.message or "There is nothing to show.", details={"reason": "empty", "code": built.reason}
    )


# --- cards that are kept -------------------------------------------------------------------------------------------------------


def _title(made: Mapping[str, Any]) -> str:
    about = (
        (made.get("lead") or {}).get("title") if made["kind"] in ("achievement", "blend") else made["heading"]
    )
    return ", ".join(p for p in (about, made.get("period")) if p)[:200]


def keep(
    db: Session,
    user: User,
    ask: CardAsk,
    design: CardDesign,
    *,
    title: str | None = None,
    origin: Literal["user", "flow"] = "user",
    key: str | None = None,
    now: datetime | None = None,
) -> InsightsCard:
    """Count a card and keep it as it is now. ``key``: the same one gives the same card. Conflict when there's nothing to show
    (``details.reason`` ``empty``) or there are too many."""
    if key is not None:
        there = db.scalar(
            select(InsightsCard).where(InsightsCard.user_id == user.id, InsightsCard.job_key == key)
        )
        if there is not None:
            return there
    # nobody passes the limit twice, and deleting history waits until this is there to be deleted
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    built = content(db, user, ask, now=now)
    if built.content is None:
        raise _empty(built)
    if origin == "flow":
        _let_go(db, user)
    count = db.scalar(select(func.count()).select_from(InsightsCard).where(InsightsCard.user_id == user.id))
    if (count or 0) >= MAX_CARDS:
        raise Conflict(
            f"You can keep up to {MAX_CARDS} cards. Delete one you don't need.", details={"reason": "limit"}
        )
    row = InsightsCard(
        user_id=user.id, kind=ask.kind, title=(title or "").strip()[:200] or _title(built.content), origin=origin, job_key=key,
        design=design.model_dump(mode="json"), first_day=_day(built.first), last_day=_day(built.last),
        data={"ask": ask.dump(), "content": built.content, "pictures": built.pictures, "names": built.names, "basis": built.basis,
              "calculation_version": registry.CALCULATION_VERSION},
    )  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _let_go(db: Session, user: User) -> None:
    """Of the cards workflows made, the newest stay."""
    old = (
        select(InsightsCard.id)
        .where(InsightsCard.user_id == user.id, InsightsCard.origin == "flow")
        .order_by(InsightsCard.created_at.desc(), InsightsCard.id.desc())
        .offset(FLOW_CARDS - 1)
    )
    db.execute(delete(InsightsCard).where(InsightsCard.id.in_(old)))


def get(db: Session, user: User, card_id: uuid.UUID) -> InsightsCard:
    row = db.get(InsightsCard, card_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Card not found.")
    return row


def listing(
    db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50
) -> list[InsightsCard]:
    """The person's cards, the newest first."""
    stmt = select(InsightsCard).where(InsightsCard.user_id == user.id)
    if before is not None:
        stmt = stmt.where(or_(InsightsCard.created_at < before[0],
                              (InsightsCard.created_at == before[0]) & (InsightsCard.id < before[1])))  # fmt: skip
    return list(
        db.scalars(stmt.order_by(InsightsCard.created_at.desc(), InsightsCard.id.desc()).limit(limit))
    )


def out(row: InsightsCard) -> dict[str, Any]:
    """A kept card for its owner."""
    return {
        "id": row.id, "kind": row.kind, "title": row.title, "created_at": utc_iso(row.created_at), "origin": row.origin,
        "first_day": row.first_day, "last_day": row.last_day, "ask": row.data["ask"], "content": row.data["content"],
        "basis": row.data["basis"], "design": row.design,
    }  # fmt: skip


def delete_card(db: Session, user: User, card_id: uuid.UUID) -> None:
    """Delete a kept card. What was shared or linked was counted on its own and stays."""
    db.delete(get(db, user, card_id))
    db.flush()


def file_of(db: Session, user: User, row: InsightsCard, image: Image) -> Picture:
    """The picture of a kept card, drawn as it was made."""
    return drawn(
        db,
        _checked(row.design),
        row.data["content"],
        row.data["pictures"],
        image=image,
        name=user.display_name,
    )


# --- for workflows ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Card:
    """``url``: the page where the person sees it."""

    id: uuid.UUID
    url: str
    size_bytes: int


def make(
    db: Session,
    user: User,
    *,
    kind: str,
    period: dict[str, Any],
    design: str | None = None,
    image: Image = "png",
    subject_id: uuid.UUID | None = None,
    by: Literal["user", "flow"] = "user",
    notify: bool = False,
    key: str | None = None,
    actor_id: uuid.UUID | None = None,
) -> Card:
    """Count a card, keep it and draw it once, so that a design or a picture that doesn't work fails here. What the person
    hides from others isn't on it (``CardAsk.hide``). ``kind``: ``card_content.KINDS`` or their other names. ``subject_id``: the
    achievement or the Blend. ``key``: the same one gives the same card, and nobody is told twice."""
    del actor_id  # nothing is logged: it's the person's own picture
    ask = ask_of({"kind": kind, "period": period, "subject_id": subject_id}, "card")
    row = keep(db, user, ask, design_of(db, user, design), origin=by, key=key)
    made = file_of(db, user, row, image)
    if notify:
        _tell(db, user, row)
    return Card(row.id, f"/insights/shared?card={row.id}", len(made.data))


def _tell(db: Session, user: User, row: InsightsCard) -> None:
    notify.send(db, user.id, "export_ready", subject=row.id, text="card_ready", card_id=row.id)


# --- a preview --------------------------------------------------------------------------------------------------------------------------


def preview(
    db: Session, user: User, ask: CardAsk, design: Any = None, *, now: datetime | None = None
) -> dict[str, Any]:
    """What a card would say and look like. ``notes``: what to tell about its PNG (``Picture.notes``; an SVG has names as text,
    so whoever opens it draws them)."""
    chosen, changed = look(db, user, design)
    built = content(db, user, ask, now=now)
    notes = picture(db, user, built, chosen, "png").notes if built.content is not None else ()
    hides = ask.hide and ask.kind not in ("achievement", "blend")
    return {
        "content": built.content, "pictures": inlined(db, built.pictures), "design": chosen.model_dump(mode="json"),
        "changed": changed, "reason": built.reason, "message": built.message, "first_day": built.first, "last_day": built.last,
        "basis": built.basis, "notes": list(notes),
        "hidden": outside.sentences(db, user, include_imported=bool(ask.include_imported)) if hides else [],
    }  # fmt: skip


# --- what else changes -------------------------------------------------------------------------------------------------------------


@merges.on_merge
def _renamed(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """A kept card still knows which track or artist it names when that becomes part of another one."""
    if kind not in ("track", "artist"):
        return
    old, new = str(source_id), str(target_id)
    for row in db.scalars(select(InsightsCard).where(cast(InsightsCard.data["names"], Text).contains(old))):
        row.data = {**row.data, "names": merges.renamed(row.data["names"], old, new)}
