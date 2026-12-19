"""Shares inside the server (decisions §15): a copy for people who are named, or for everybody with a role. **Owned by IF.**

**What** (``kind``): a ``report`` or ``dashboard`` as it was then, counted again without what the owner hides
(``shared_pages.for_people``); a ``setup``, the dashboard or report itself to use with one's own listening; a ``card``, as it
would be behind a link. All of it is frozen: nothing is read from the owner's history when somebody opens it.

**Preview.** :func:`preview` gives exactly what is stored, with a digest. :func:`create` takes that digest and refuses when it
would be something else by now.

**Who.** Recipients are looked at again whenever they open it (:func:`opened`): still named or still in the role, still holding
every permission the numbers need. What is in somebody's library that the reader's account may not see has no name for them.
Everything else is the same 404, also for administrators.

**Afterwards.** Taking a share back deletes its content. When the owner hides more than when it was made, nobody sees it any
more and its owner is told to make it again.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import InsightsShare, InsightsShareRecipient, Role, User
from sonara.services import audit, demo
from sonara.services.insights import (
    card_content,
    cards,
    dashboards,
    frozen,
    outside,
    portable,
    registry,
    reports,
    scope,
    shared_pages,
    tick,
)
from sonara.services.insights.card_content import Built, CardAsk
from sonara.services.insights.query import engine, refs

__all__ = ["MAX_ACTIVE", "MAX_RECIPIENTS", "Wanted", "card_picture", "create", "get", "listing", "opened", "out", "preview",
           "revoke", "roles", "shared_with_me", "state_of", "use_setup"]  # fmt: skip

MAX_ACTIVE, MAX_RECIPIENTS = 200, 20
MAX_BYTES = 1_500_000
LONGEST = timedelta(days=366)
NOT_FOUND = "This isn't shared with you any more."
STAYS = "This names something only you have, like a playlist or a device. Others choose their own there."
NAMES_HIDDEN = "A filter in it names an artist or a playlist you hide, or a song or an album of theirs. Take it out first."

Kind = Literal["report", "dashboard", "setup", "card"]


@dataclass(frozen=True)
class Wanted:
    """``run_id``: a report that was made (or a kept dashboard); ``dashboard_id``: a dashboard, now or its setup;
    ``report_id``: a report's setup; ``card``: which card, with ``design`` its look."""

    kind: Kind
    run_id: uuid.UUID | None = None
    dashboard_id: uuid.UUID | None = None
    report_id: uuid.UUID | None = None
    card: CardAsk | None = None
    design: str | Mapping[str, Any] | None = None
    title: str = ""


@dataclass
class _Made:
    title: str
    data: dict[str, Any]
    permissions: list[str] = field(default_factory=list)
    left_out: list[dict[str, str]] = field(default_factory=list)
    reason: str | None = None
    include_imported: bool = True
    explicit: bool = False


# --- what is shared ----------------------------------------------------------------------------------------------------------


def _make(db: Session, user: User, wanted: Wanted, now: datetime | None) -> _Made:
    if wanted.kind == "card":
        return _card(db, user, wanted, now)
    if wanted.kind == "setup":
        return _setup(db, user, wanted)
    page = shared_pages.page_of(db, user, run_id=wanted.run_id, dashboard_id=wanted.dashboard_id, now=now)
    asked = shared_pages.for_people(db, user, page)
    texts = {w.id: {"text": w.options.text, "note": w.options.note, "metric": w.options.metric, "size": w.size.model_dump()}
             for w in page.widgets}  # fmt: skip
    answers = [{**_settled(a), **texts[a["id"]]} for a in asked.answers]
    there = {a["id"] for a in answers}
    sections = [
        {"title": s["title"], "widgets": [w for w in s["widgets"] if w in there]} for s in page.sections
    ]
    data = {"sections": [s for s in sections if s["widgets"]], "answers": answers, "as_of": page.as_of.isoformat(),
            "first": asked.first, "last": asked.last, "since": asked.since}  # fmt: skip
    reason = None if any(a["result"] is not None for a in answers) else "None of this can be shared."
    return _Made(wanted.title or page.title, data, sorted(asked.permissions), asked.left_out, reason)


def _settled(answer: Mapping[str, Any]) -> dict[str, Any]:
    """Without what is about the moment somebody asked: the same numbers are the same content."""
    plain: dict[str, Any] = json.loads(json.dumps(answer, default=str))
    if plain.get("result") is not None:
        plain["result"] |= {"cached": False, "computed_at": None}
    return plain


def _setup(db: Session, user: User, wanted: Wanted) -> _Made:
    """A dashboard or report as a file for another person: no numbers, and no ids that are the owner's own."""
    ctx = engine.context(db, user)
    config: dashboards.Config | reports.Config
    if wanted.dashboard_id is not None:
        file, left = dashboards.export_file(ctx, wanted.dashboard_id)
        config = dashboards.stored(dashboards.get(db, user, wanted.dashboard_id))
        needs = dashboards.needs_of(config)
    elif wanted.report_id is not None:
        file, left = reports.export_file(ctx, wanted.report_id)
        config = reports.stored(reports.get(db, user, wanted.report_id).config)
        needs = reports.needs_of(config)
    else:
        raise ValidationFailed({"dashboard_id": ["Choose a dashboard or a report."]})
    asks, hidden = json.dumps(config.dump(), default=str), outside.hiding(db, user)
    names = portable.pack(ctx, config.dump()).named
    # its filter would tell the name
    named = any(i in asks for i in (*hidden["artists"], *hidden["playlists"])) or outside.names_hidden(
        db, user, names.values()
    )
    plain = json.loads(json.dumps(file, default=str))
    stays = [{"widget": str(x.get("widget") or ""), "title": str(x.get("title") or ""), "code": "stays", "message": STAYS}
             for x in left]  # fmt: skip
    needed = sorted(needs.permissions) if needs.administrative else []
    return _Made(
        wanted.title or str(plain["name"]), {"file": plain, "names": {k: list(v) for k, v in names.items()}}, needed, stays,
        NAMES_HIDDEN if named else None,
    )  # fmt: skip


def _card(db: Session, user: User, wanted: Wanted, now: datetime | None) -> _Made:
    if wanted.card is None:
        raise ValidationFailed({"card": ["Say which card."]})
    card_content.check_outside(wanted.card)
    design = cards.design_of(db, user, wanted.design).model_dump(mode="json")
    built = cards.content(db, user, wanted.card, outside_only=True, now=now)
    title = wanted.title or card_content.KINDS[wanted.card.kind][0]
    data = {"built": built.dump(), "design": design, "first": built.first, "last": built.last}
    return _Made(title, data, [], [], built.message, bool(wanted.card.include_imported), explicit=True)


# --- sharing -------------------------------------------------------------------------------------------------------------------


def preview(db: Session, user: User, wanted: Wanted, *, now: datetime | None = None) -> dict[str, Any]:
    """Exactly what is stored, as somebody without any restriction reads it (``content``), its ``digest``, the ``permissions``
    readers need, what was ``left_out``, what is ``hidden`` from every number, and why it can't be shared (``problems``)."""
    made = _make(db, user, wanted, now)
    content = _content(db, None, user, wanted.kind, made.data)
    return {
        "kind": wanted.kind, "title": made.title[:200], "content": content, "digest": _digest(made),
        "permissions": made.permissions, "left_out": made.left_out, "problems": [made.reason] if made.reason else [],
        "hidden": [] if wanted.kind == "setup" else outside.sentences(db, user, include_imported=made.include_imported,
                                                                      explicit=made.explicit),
    }  # fmt: skip


def _digest(made: _Made) -> str:
    plain = {k: v for k, v in made.data.items() if k != "as_of"}
    return outside.digest([plain, made.permissions])


def create(
    db: Session,
    user: User,
    wanted: Wanted,
    *,
    user_ids: Sequence[uuid.UUID] = (),
    role: str | None = None,
    expires_at: datetime | None = None,
    digest: str | None = None,
    now: datetime | None = None,
    ip: str | None = None,
) -> InsightsShare:
    """Share with people or with a role. ``digest``: of the preview the person agreed to."""
    demo.refuse(user, "public_sharing")
    people = _recipients(db, user, user_ids, role)
    moment = now or utcnow()
    if expires_at is not None and not moment < expires_at <= moment + LONGEST:
        raise ValidationFailed({"expires_at": ["Choose a day within the next year."]})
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
    lacking = [p for p in people if frozen.permissions_missing(p, made.permissions)]
    if lacking:
        raise Forbidden(
            "This has numbers about the server that not everybody you chose may see. Take those widgets out, or choose other "
            "people.", details={"reason": "permissions", "missing": made.permissions,
                                "people": [str(p.id) for p in lacking[:MAX_RECIPIENTS]] if role is None else []},
        )  # fmt: skip
    if frozen.size(made.data) > MAX_BYTES:
        raise Conflict(
            "This is too much to share at once. Take widgets out.", details={"reason": "too_large"}
        )
    active = db.scalar(select(func.count()).select_from(InsightsShare).where(
        InsightsShare.user_id == user.id, InsightsShare.revoked_at.is_(None),
        or_(InsightsShare.expires_at.is_(None), InsightsShare.expires_at > moment)))  # fmt: skip
    if (active or 0) >= MAX_ACTIVE:
        raise Conflict(
            f"You can have up to {MAX_ACTIVE} shares. Stop sharing something first.",
            details={"reason": "limit"},
        )
    row = InsightsShare(
        user_id=user.id, kind=wanted.kind, title=made.title.strip()[:200] or "Shared", permissions=made.permissions, role=role,
        data={**made.data, "hiding": outside.hiding(db, user)}, expires_at=expires_at,
    )  # fmt: skip
    db.add(row)
    db.flush()
    if role is None:
        db.add_all(InsightsShareRecipient(share_id=row.id, user_id=p.id) for p in people)
        db.flush()
    audit.record(db, "insights.share.create", actor=user, target_type="insights_share", target_id=row.id, ip_address=ip,
                 details={"kind": row.kind, "people": len(people) if role is None else 0, "role": role,
                          "administrative": bool(row.permissions)})  # fmt: skip
    return row


def _recipients(db: Session, user: User, user_ids: Sequence[uuid.UUID], role: str | None) -> list[User]:
    """Who gets it now. ValidationFailed for somebody who can't."""
    if bool(user_ids) == (role is not None):
        raise ValidationFailed({"user_ids": ["Choose people, or a role."]})
    if role is not None:
        if role == demo.ROLE_CODE or db.scalar(select(Role.id).where(Role.code == role)) is None:
            raise ValidationFailed({"role": ["There is no such role."]})
        return _members(db, role, but=user.id)
    wanted = list(dict.fromkeys(user_ids))
    if len(wanted) > MAX_RECIPIENTS:
        raise ValidationFailed({"user_ids": [f"At most {MAX_RECIPIENTS} people at once. Choose a role for more."]})  # fmt: skip
    found = {u.id: u for u in db.scalars(select(User).where(in_values(User.id, wanted)))}
    for n, one in enumerate(wanted):
        person = found.get(one)
        if person is None or not _can_read(person):
            raise ValidationFailed({f"user_ids[{n}]": ["There is no such person, or they can't use this."]})
        if person.id == user.id:
            raise ValidationFailed({f"user_ids[{n}]": ["That's you."]})
    return [found[i] for i in wanted]


def _can_read(person: User) -> bool:
    return (
        person.is_active
        and person.kind == "person"
        and not demo.is_guest(person)
        and person.has_permission("library.stream")
    )


def _members(db: Session, role: str, *, but: uuid.UUID) -> list[User]:
    stmt = (
        select(User)
        .where(User.roles.any(Role.code == role), User.is_active.is_(True), User.id != but)
        .limit(5000)
    )
    return [p for p in db.scalars(stmt) if _can_read(p)]


# --- one's own shares ----------------------------------------------------------------------------------------------------------


def get(db: Session, user: User, share_id: uuid.UUID) -> InsightsShare:
    row = db.get(InsightsShare, share_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Share not found.")
    return row


def roles(db: Session) -> list[Role]:
    """The roles something can be shared with: those whose people may listen."""
    return [r for r in db.scalars(select(Role).order_by(func.lower(Role.name)))
            if r.code != demo.ROLE_CODE and "library.stream" in {p.code for p in r.permissions}]  # fmt: skip


def listing(
    db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50
) -> list[InsightsShare]:
    """What the person shared, also what ended, the newest first."""
    return _page(db, select(InsightsShare).where(InsightsShare.user_id == user.id), before, limit)


def _page(
    db: Session, stmt: Any, before: tuple[datetime, uuid.UUID] | None, limit: int
) -> list[InsightsShare]:
    if before is not None:
        stmt = stmt.where(or_(InsightsShare.created_at < before[0],
                              (InsightsShare.created_at == before[0]) & (InsightsShare.id < before[1])))  # fmt: skip
    return list(
        db.scalars(stmt.order_by(InsightsShare.created_at.desc(), InsightsShare.id.desc()).limit(limit))
    )


def state_of(db: Session, owner: User, row: InsightsShare, *, now: datetime | None = None) -> str:
    """``active``, or why nobody sees it: ``revoked``, ``expired``, ``off`` (its owner turned Insights off or may not share any
    more), ``outdated`` (something is hidden now that wasn't then)."""
    if row.revoked_at is not None:
        return "revoked"
    if row.expires_at is not None and row.expires_at <= (now or utcnow()):
        return "expired"
    if not outside.takes_part(db, owner):
        return "off"
    data = row.data or {}
    if row.kind == "setup":  # it has no numbers, but names
        names = [(kind, ident) for kind, ident in (data.get("names") or {}).values()]
        return "outdated" if names and outside.names_hidden(db, owner, names) else "active"
    if not outside.still_fine(db, owner, data.get("hiding"), explicit=row.kind == "card"):
        return "outdated"
    return "active"


def people_of(db: Session, rows: Iterable[InsightsShare]) -> dict[uuid.UUID, list[User]]:
    """Who each is for, when it is for named people."""
    ids = [r.id for r in rows]
    found: dict[uuid.UUID, list[User]] = {i: [] for i in ids}
    if ids:
        stmt = (
            select(InsightsShareRecipient.share_id, User)
            .join(User, User.id == InsightsShareRecipient.user_id)
            .where(in_values(InsightsShareRecipient.share_id, ids))
            .order_by(func.lower(User.display_name))
        )
        for share_id, person in db.execute(stmt):
            found[share_id].append(person)
    return found


def out(db: Session, user: User, row: InsightsShare, people: Sequence[User] = ()) -> dict[str, Any]:
    """A share for its owner."""
    return {
        "id": row.id, "kind": row.kind, "title": row.title, "state": state_of(db, user, row), "role": row.role,
        "people": list(people), "permissions": list(row.permissions), "created_at": row.created_at,
        "expires_at": row.expires_at, "revoked_at": row.revoked_at,
    }  # fmt: skip


def revoke(db: Session, user: User, share_id: uuid.UUID, *, ip: str | None = None) -> InsightsShare | None:
    """Stop sharing: nobody sees it from the next request on, and its content is deleted. One that had ended by the owner's
    hand already is removed from the list (None)."""
    row = get(db, user, share_id)
    if row.revoked_at is not None:
        db.delete(row)
        db.flush()
        return None
    row.revoked_at, row.data = utcnow(), {}
    db.flush()
    audit.record(db, "insights.share.revoke", actor=user, target_type="insights_share", target_id=row.id, ip_address=ip,
                 details={"kind": row.kind})  # fmt: skip
    return row


@tick.step("shares.ended", every=timedelta(hours=1), order=325, always=True)
def _let_go(db: Session, now: datetime) -> int:
    """What a share showed isn't kept after it ended."""
    stmt = (
        update(InsightsShare).where(InsightsShare.expires_at <= now, InsightsShare.data != {}).values(data={})
    )
    return int(getattr(db.execute(stmt), "rowcount", 0) or 0)


# --- shared with me ---------------------------------------------------------------------------------------------------------------


def _for(reader: User, now: datetime) -> Any:
    """Shares that are for this person now: they are named, or have the role."""
    codes = [r.code for r in reader.roles]
    named = select(InsightsShareRecipient.share_id).where(InsightsShareRecipient.user_id == reader.id)
    return select(InsightsShare).where(
        InsightsShare.user_id != reader.id, InsightsShare.revoked_at.is_(None),
        or_(InsightsShare.expires_at.is_(None), InsightsShare.expires_at > now),
        or_(InsightsShare.id.in_(named), InsightsShare.role.in_(codes)),
        InsightsShare.permissions.contained_by(sorted(reader.permission_codes)),
    )  # fmt: skip


def shared_with_me(
    db: Session, reader: User, *, before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50, now: datetime | None = None
) -> tuple[list[tuple[InsightsShare, User]], tuple[datetime, uuid.UUID] | None]:  # fmt: skip
    """What others share with this person and they can open, with whose it is, the newest first; and where the next page
    begins (None: there is no more)."""
    if not _can_read(reader):
        return [], None
    rows = _page(db, _for(reader, now or utcnow()), before, limit + 1)
    more, rows = len(rows) > limit, rows[:limit]
    owners = {u.id: u for u in db.scalars(select(User).where(in_values(User.id, {r.user_id for r in rows})))} if rows else {}  # fmt: skip
    found = [(r, owners[r.user_id]) for r in rows
             if r.user_id in owners and state_of(db, owners[r.user_id], r, now=now) == "active"]  # fmt: skip
    return found, (rows[-1].created_at, rows[-1].id) if more else None


def _open(db: Session, reader: User, share_id: uuid.UUID, now: datetime | None) -> tuple[InsightsShare, User]:
    """The one lookup of a share by its id: everything that isn't for this person is the same NotFound."""
    row = db.scalar(_for(reader, now or utcnow()).where(InsightsShare.id == share_id)) if _can_read(reader) else None  # fmt: skip
    owner = db.get(User, row.user_id) if row is not None else None
    if row is None or owner is None or state_of(db, owner, row, now=now) != "active":
        raise NotFound(NOT_FOUND)
    return row, owner


def opened(db: Session, reader: User, share_id: uuid.UUID, *, now: datetime | None = None) -> dict[str, Any]:
    """A share as its reader sees it: ``{"id", "kind", "title", "owner", "created_at", "expires_at", "content"}``."""
    row, owner = _open(db, reader, share_id, now)
    return {"id": row.id, "kind": row.kind, "title": row.title, "owner": owner, "created_at": row.created_at,
            "expires_at": row.expires_at, "content": _content(db, reader, owner, row.kind, row.data)}  # fmt: skip


def _content(
    db: Session, reader: User | None, owner: User, kind: str, data: Mapping[str, Any]
) -> dict[str, Any]:
    """``{"page" | "setup" | "card"}``. ``reader`` None: what is stored, for the preview."""
    if kind == "setup":
        file = _file(db, reader, data)
        return {"setup": {"kind": file["kind"], "name": file["name"], "description": file.get("description") or "",
                          "file": file}}  # fmt: skip
    if kind == "card":
        built = _readable(db, reader, Built.load(dict(data["built"])))
        return {"card": {"content": built.content, "pictures": cards.inlined(db, built.pictures), "design": data["design"],
                         "name": owner.display_name if data["design"].get("show_name") else None}}  # fmt: skip
    seen = reader or owner
    stored = [
        {**a, "result": {**a["result"], "computed_at": data["as_of"]}} if a.get("result") is not None else a
        for a in data["answers"]
    ]
    answers = frozen.for_reader(db, seen, owner.id if reader is not None else uuid.UUID(int=0), stored)
    return {"page": {"sections": data["sections"], "widgets": answers, "as_of": data["as_of"], "first": data["first"],
                     "last": data["last"]}}  # fmt: skip


def _file(db: Session, reader: User | None, data: Mapping[str, Any]) -> dict[str, Any]:
    """A setup without the names of what the reader's account may not see: these conditions stay, like one about a playlist
    of the owner's."""
    file: dict[str, Any] = data["file"]
    if reader is None or not data.get("names"):
        return file
    wanted: dict[str, set[str]] = {}
    for kind, ident in data["names"].values():
        wanted.setdefault(kind, set()).add(ident)
    with scope.as_person(db, reader):
        ctx = engine.context(db, reader)
        seen = {(k, i) for k, ids in wanted.items() for i in refs.describe(ctx, k, sorted(ids))}
    unseen = {t: portable.unnamed(kind) for t, (kind, i) in data["names"].items() if (kind, i) not in seen}
    return {**file, "entities": {**file["entities"], **unseen}}


def _readable(db: Session, reader: User | None, built: Built) -> Built:
    """The card without the names and pictures of what the reader's account may not see."""
    if reader is None or built.content is None or not built.names:
        return built
    wanted: dict[str, set[str]] = {}
    for one in built.names:
        wanted.setdefault(one["kind"], set()).add(one["id"])
    with scope.as_person(db, reader):
        ctx = engine.context(db, reader)
        seen = {(k, i) for k, ids in wanted.items() for i in refs.describe(ctx, k, sorted(ids))}
    content = json.loads(json.dumps(built.content))
    named = [(_place(content, n["place"]), (n["kind"], n["id"]) in seen) for n in built.names]
    shown = {e["picture"] for e, visible in named if e is not None and visible}
    gone = {e["picture"] for e, visible in named if e is not None and not visible} - shown
    for entry, visible in named:
        if entry is not None and not visible:
            entry |= {"title": frozen.HIDDEN, "detail": "", "picture": None}
    if content.get("backdrop") in gone:
        content["backdrop"] = None
    pictures = {name: i for name, i in built.pictures.items() if name not in gone}
    return Built(content, None, built.first, built.last, pictures, [], built.basis)


def _place(content: dict[str, Any], place: str) -> dict[str, Any] | None:
    """The entry a name stands in: ``lead`` or ``entries.<n>``."""
    if place == "lead":
        found = content.get("lead")
        return found if isinstance(found, dict) else None
    number = place.partition(".")[2]
    entries = content.get("entries") or []
    return entries[int(number)] if number.isdigit() and int(number) < len(entries) else None


def card_picture(
    db: Session, reader: User, share_id: uuid.UUID, image: cards.Image, *, now: datetime | None = None
) -> cards.Picture:
    """A shared card, drawn for this reader."""
    row, owner = _open(db, reader, share_id, now)
    if row.kind != "card":
        raise NotFound(NOT_FOUND)
    built = _readable(db, reader, Built.load(dict(row.data["built"])))
    return cards.picture(db, owner, built, cards.design_of(db, owner, row.data["design"]), image)


def use_setup(db: Session, reader: User, share_id: uuid.UUID, *, name: str | None = None, look: bool = False,
              now: datetime | None = None) -> tuple[Any, dict[str, Any]]:  # fmt: skip
    """Make the shared dashboard or report one's own, with one's own listening. ``look``: only what would be different.
    Returns the new dashboard or report (None with ``look``) and what to look at (``dashboards.import_file``)."""
    row, _ = _open(db, reader, share_id, now)
    if row.kind != "setup":
        raise ValidationFailed({"share_id": ["There is nothing to use here: this shows numbers."]})
    if not reader.has_permission(registry.USE):
        raise Forbidden("You don't have permission to make dashboards and reports.", details={"missing": [registry.USE]})  # fmt: skip
    file = _file(db, reader, row.data)
    ctx = engine.context(db, reader)
    if file["kind"] == "dashboard":
        return dashboards.import_file(ctx, file, name=name, preview=look, origin={"from": "share"})
    return reports.import_file(ctx, file, name=name, preview=look)


# --- deleting --------------------------------------------------------------------------------------------------------------------


def forget(db: Session, user_id: uuid.UUID, where: Any = None) -> int:
    """Delete a person's shares (all of them, or those ``where`` says)."""
    stmt = delete(InsightsShare).where(InsightsShare.user_id == user_id)
    if where is not None:
        stmt = stmt.where(where)
    return int(getattr(db.execute(stmt.execution_options(synchronize_session=False)), "rowcount", 0) or 0)
