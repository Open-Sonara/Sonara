"""Presets: the built-in ones and the rows of ``visualizer_presets`` under one roof, what a person marked about them, and
making, changing and deleting their own.

**Who sees what**: the built-in ones, their own, and what other people here share (``visibility`` ``server``). Only the
owner changes one; anybody who sees one can mark it (:func:`mark`): a favorite, not in rotations, their own values of its
controls. Marks aren't part of the preset, so they work for built-in and shared ones too and never reach its owner.

**What is stored** went through ``documents.check``. Its pictures have to be the person's own (:func:`check_images`).
``version`` guards edits: whoever saves says which version they started from (409 when there is a newer one). The state
before a change is kept as a revision, and a deleted preset goes to the recycle bin (``vault``).

``ref`` is a text everywhere (``refs``); a preset nobody can see any more answers 404, whoever asks.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, defer

from sonara.core.errors import BadRequest, Conflict, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import User, VisualizerCollection, VisualizerImage, VisualizerMark, VisualizerPreset
from sonara.models.visualizer import FLASHING, MOTION, ORIGINS
from sonara.services.visualizer import (
    catalog,
    config,
    controls,
    documents,
    events,
    overrides,
    preferences,
    refs,
    registry,
)

CHANGED = "Somebody saved this preset in the meantime. Load it again, or save yours as a copy."

__all__ = [
    "Brief",
    "Found",
    "Query",
    "brief",
    "check_collection",
    "check_images",
    "create",
    "delete",
    "fill",
    "get",
    "listing",
    "lock_person",
    "mark",
    "marks_of",
    "own",
    "preview_url",
    "readable",
    "short",
    "told",
    "update",
    "visible",
]


@dataclass(slots=True)
class Found:
    """A preset with what this person marked about it. ``row`` is None for a built-in one, ``entry`` (its part of the
    catalog) for all others."""

    ref: str
    row: VisualizerPreset | None = None
    entry: Mapping[str, Any] | None = None
    mark: VisualizerMark | None = None
    owner: str | None = None  # who shares it, when it isn't theirs

    @property
    def document(self) -> Mapping[str, Any]:
        if self.row is not None:
            return self.row.document
        assert self.entry is not None
        return catalog.builtin_documents()[str(self.entry["id"])]

    @property
    def name(self) -> str:
        return self.row.name if self.row is not None else str((self.entry or {})["name"])

    @property
    def category(self) -> str:
        return self.row.category if self.row is not None else str((self.entry or {})["category"])

    @property
    def flashing(self) -> str:
        return self.row.flashing if self.row is not None else str((self.entry or {})["flashing"])

    @property
    def motion(self) -> str:
        return self.row.motion if self.row is not None else str((self.entry or {})["motion"])

    @property
    def requirements(self) -> dict[str, Any]:
        return (
            self.row.requirements if self.row is not None else _builtin_needs(str((self.entry or {})["id"]))
        )


@lru_cache(maxsize=200)
def _builtin_needs(ident: str) -> dict[str, Any]:
    return documents.requirements(catalog.builtin_documents()[ident])


@dataclass(frozen=True, slots=True)
class Brief:
    """What another page shows of a preset (a pin, a search result, a rule)."""

    ref: str
    id: uuid.UUID | None
    name: str
    description: str
    category: str
    flashing: str
    motion: str
    preview_url: str | None


@dataclass(frozen=True, slots=True)
class Query:
    """What a list is asked for. ``origin``: ``builtin``, ``mine``, ``shared`` (by others here) or one of the origins of a
    row. ``flashing`` and ``motion``: at most that much. ``recent``: used at least once, the last one first.
    ``disabled``: also what is in categories the person switched off (they are asked for by ``category`` as well)."""

    q: str = ""
    category: str | None = None
    tag: str | None = None
    origin: str | None = None
    flashing: str | None = None
    motion: str | None = None
    favorite: bool = False
    recent: bool = False
    disabled: bool = False
    limit: int = 60
    cursor: str | None = None
    hidden: frozenset[str] = field(
        default_factory=frozenset
    )  # categories left out (filled in by ``listing``)


# Lists that show a name and a picture leave the documents in the database: 200 of them can be 50 MB
LIGHT = (defer(VisualizerPreset.document), defer(VisualizerPreset.base), defer(VisualizerPreset.source_text))
LIST_ORIGINS = ("builtin", "mine", "shared", *ORIGINS)


# --- who sees what ----------------------------------------------------------------------------------------------------


def visible(user: User) -> ColumnElement[bool]:
    """The rows this person may see and use: their own and what others share."""
    return or_(VisualizerPreset.user_id == user.id, VisualizerPreset.visibility == "server")


def lock_person(db: Session, user_id: uuid.UUID) -> None:
    """One at a time per person until the transaction ends: what counts before it adds something holds this, so a limit
    also holds when two requests come together."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(:c, hashtext(:u))"), {"c": registry.LOCK_CLASS, "u": str(user_id)}
    )


def marks_of(db: Session, user: User, names: Collection[str]) -> dict[str, VisualizerMark]:
    if not names:
        return {}
    stmt = select(VisualizerMark).where(
        VisualizerMark.user_id == user.id, in_values(VisualizerMark.preset_ref, names)
    )
    return {m.preset_ref: m for m in db.scalars(stmt.execution_options(populate_existing=True))}


def _owners(db: Session, user: User, rows: Iterable[VisualizerPreset]) -> dict[uuid.UUID, str]:
    ids = {r.user_id for r in rows if r.user_id != user.id}
    if not ids:
        return {}
    return dict(db.execute(select(User.id, User.display_name).where(User.id.in_(ids))).tuples().all())


def _with_marks(db: Session, user: User, found: list[Found]) -> list[Found]:
    marks = marks_of(db, user, [f.ref for f in found])
    owners = _owners(db, user, [f.row for f in found if f.row is not None])
    for item in found:
        item.mark = marks.get(item.ref)
        item.owner = owners.get(item.row.user_id) if item.row is not None else None
    return found


def get(db: Session, user: User, ref: str) -> Found:
    """One preset. NotFound for one that doesn't exist or that this person may not see."""
    name = refs.read(ref)
    if name.is_builtin:
        entry = catalog.builtin(name.id)
        if entry is None:
            raise NotFound("Preset not found.")
        return _with_marks(db, user, [Found(str(name), entry=entry)])[0]
    row = db.scalar(select(VisualizerPreset).where(VisualizerPreset.id == name.preset_id, visible(user)))
    if row is None:
        raise NotFound("Preset not found.")
    return _with_marks(db, user, [Found(str(name), row=row)])[0]


def readable(db: Session, user: User, ref: str, *, field: str = "ref") -> Found:
    """Like :func:`get`, for a preset somebody names in a setting: 422 with the field instead of 404."""
    try:
        return get(db, user, ref)
    except NotFound as exc:
        raise ValidationFailed({field: ["there is no such preset"]}) from exc


def preview_url(found: Found) -> str | None:
    """Where its still picture is: a file of the website for a built-in one, else a private picture (None: it has none)."""
    if found.row is None:
        return f"/visualizer/{(found.entry or {})['id']}.webp"
    image = found.row.preview_image_id
    return f"/api/v1/visualizer/images/{image}" if image is not None else None


def brief(db: Session, user: User, names: Collection[str]) -> dict[str, Brief]:
    """Name, category and picture of these presets, by reference. What this person can't see is left out."""
    wanted, found = {n for n in names if refs.preset_id(n)}, []
    for name in dict.fromkeys(names):
        entry = catalog.builtin(name.partition(":")[2]) if name.startswith(refs.builtin("")) else None
        if entry is not None:
            found.append(Found(name, entry=entry))
    if wanted:
        ids = [i for i in map(refs.preset_id, wanted) if i is not None]
        stmt = select(VisualizerPreset).where(in_values(VisualizerPreset.id, ids), visible(user))
        rows = db.scalars(stmt.options(*LIGHT))
        found += [Found(refs.to_row(r.id), row=r) for r in rows]
    return {f.ref: short(f) for f in found}


def short(found: Found) -> Brief:
    """What other lists show of it, without its document."""
    entry, row = found.entry or {}, found.row
    return Brief(
        ref=found.ref,
        id=row.id if row is not None else None,
        name=found.name,
        description=row.description if row is not None else str(entry.get("description") or ""),
        category=found.category,
        flashing=found.flashing,
        motion=found.motion,
        preview_url=preview_url(found),
    )


def check_collection(db: Session, user: User, collection_id: uuid.UUID, *, field: str = "collection") -> None:
    """422 unless it is a collection of theirs or one that is shared."""
    model = VisualizerCollection
    theirs = or_(model.user_id == user.id, model.visibility == "server")
    if db.scalar(select(model.id).where(model.id == collection_id, theirs)) is None:
        raise ValidationFailed({field: ["there is no such collection"]})


# --- lists ------------------------------------------------------------------------------------------------------------


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped.lower()}%"


def _builtin_fits(entry: Mapping[str, Any], query: Query, favorites: Collection[str]) -> bool:
    words = " ".join(
        [str(entry["name"]), str(entry.get("description") or ""), *entry.get("tags", ())]
    ).lower()
    return (
        query.origin in (None, "builtin")
        and (not query.q or query.q.strip().lower() in words)
        and query.category in (None, entry["category"])
        and entry["category"] not in query.hidden
        and (query.tag is None or query.tag in entry.get("tags", ()))
        and (query.flashing is None or FLASHING.index(entry["flashing"]) <= FLASHING.index(query.flashing))
        and (query.motion is None or MOTION.index(entry["motion"]) <= MOTION.index(query.motion))
        and (not query.favorite or refs.builtin(str(entry["id"])) in favorites)
    )


def _row_filters(user: User, query: Query) -> list[ColumnElement[bool]]:
    model = VisualizerPreset
    found: list[ColumnElement[bool]] = [visible(user)]
    if query.origin == "mine":
        found.append(model.user_id == user.id)
    elif query.origin == "shared":
        found += [model.user_id != user.id, model.origin != "module"]
    elif query.origin is not None:
        found.append(model.origin == query.origin)
        if query.origin != "module":  # those belong to the module (``extensions``), for everybody here
            found.append(model.user_id == user.id)
    if query.q.strip():
        like = _like(query.q.strip())
        words = (model.name, model.description, model.author)
        found.append(
            or_(
                *(func.lower(c).like(like, escape="\\") for c in words),
                model.tags.contains([query.q.strip()]),
            )
        )
    if query.category is not None:
        found.append(model.category == query.category)
    if query.hidden:
        found.append(model.category.not_in(query.hidden))
    if query.tag is not None:
        found.append(model.tags.contains([query.tag]))
    if query.flashing is not None:
        found.append(model.flashing.in_(FLASHING[: FLASHING.index(query.flashing) + 1]))
    if query.motion is not None:
        found.append(model.motion.in_(MOTION[: MOTION.index(query.motion) + 1]))
    if query.favorite:
        found.append(
            func.concat(f"{refs.PRESET}:", model.id).in_(_marked(user, VisualizerMark.favorite.is_(True)))
        )
    return found


def _marked(user: User, *where: ColumnElement[bool]) -> Any:
    return select(VisualizerMark.preset_ref).where(VisualizerMark.user_id == user.id, *where)


def _position(cursor: str | None) -> tuple[str, Any, Any]:
    """Where the last page ended: among the built-in ones (their place) or the rows (time and id)."""
    if cursor is None:
        return "b", 0, None
    kind, first, second = decode_cursor(cursor, 3)
    try:
        if kind == "b":
            return "b", max(0, int(first)), None
        if kind == "p":
            return "p", datetime.fromisoformat(str(first)), uuid.UUID(str(second))
        if kind == "r":
            return "r", datetime.fromisoformat(str(first)), str(second)
    except (TypeError, ValueError):
        pass
    raise BadRequest("Invalid cursor.")


def listing(db: Session, user: User, query: Query) -> tuple[list[Found], str | None]:
    """(presets, cursor of the next page): the built-in ones first, in the catalog's order, then rows, the one changed last
    first. With ``recent`` everything by when it was used."""
    if not query.disabled and query.category is None and not query.hidden:
        off = frozenset(preferences.get(db, user).disabled_categories)
        query = replace(query, hidden=off)
    if query.recent:
        return _recent(db, user, query)
    kind, first, second = _position(query.cursor)
    if kind == "r":
        raise BadRequest("Invalid cursor.")
    found: list[Found] = []
    if kind == "b":
        favorites = (
            set(db.scalars(_marked(user, VisualizerMark.favorite.is_(True)))) if query.favorite else set()
        )
        entries = [e for e in catalog.catalog().builtin if _builtin_fits(e, query, favorites)]
        page = entries[first : first + query.limit]
        found = [Found(refs.builtin(str(e["id"])), entry=e) for e in page]
        if first + len(page) < len(entries):
            return _with_marks(db, user, found), encode_cursor(["b", first + len(page), None])
    room = query.limit - len(found)
    if query.origin == "builtin":
        return _with_marks(db, user, found), None
    model = VisualizerPreset
    stmt = select(model).where(*_row_filters(user, query)).order_by(model.updated_at.desc(), model.id.desc())
    if kind == "p":
        stmt = stmt.where(or_(model.updated_at < first, (model.updated_at == first) & (model.id < second)))
    rows = list(db.scalars(stmt.limit(room + 1)))
    found += [Found(refs.to_row(r.id), row=r) for r in rows[:room]]
    following = None
    if len(rows) > room:
        # with no room left after the built-in ones, the next page starts at the first row
        last = rows[room - 1] if room else None
        following = encode_cursor(["p", last.updated_at.isoformat(), str(last.id)] if last is not None
                                  else ["b", len(catalog.catalog().builtin), None])  # fmt: skip
    return _with_marks(db, user, found), following


def _recent(db: Session, user: User, query: Query) -> tuple[list[Found], str | None]:
    kind, first, second = _position(query.cursor) if query.cursor else ("r", None, None)
    if kind != "r":
        raise BadRequest("Invalid cursor.")
    model = VisualizerMark
    favorites = set(db.scalars(_marked(user, model.favorite.is_(True)))) if query.favorite else set()
    found: list[Found] = []
    while True:
        stmt = select(model).where(model.user_id == user.id, model.last_used_at.is_not(None))
        if first is not None:
            stmt = stmt.where(
                or_(model.last_used_at < first, (model.last_used_at == first) & (model.preset_ref > second))
            )
        marks = list(db.scalars(stmt.order_by(model.last_used_at.desc(), model.preset_ref).limit(200)))
        ids = [i for i in (refs.preset_id(m.preset_ref) for m in marks) if i is not None]
        filters = [*_row_filters(user, query), in_values(VisualizerPreset.id, ids)]
        rows = {r.id: r for r in db.scalars(select(VisualizerPreset).where(*filters))} if ids else {}
        for mark in marks:
            first, second = mark.last_used_at, mark.preset_ref
            ident = refs.preset_id(mark.preset_ref)
            if ident is not None:
                if ident in rows and query.origin != "builtin":
                    found.append(Found(mark.preset_ref, row=rows[ident]))
            else:
                entry = catalog.builtin(mark.preset_ref.partition(":")[2])
                if entry is not None and _builtin_fits(entry, query, favorites):
                    found.append(Found(mark.preset_ref, entry=entry))
            if len(found) == query.limit:
                assert first is not None
                return _with_marks(db, user, found), encode_cursor(["r", first.isoformat(), second])
        if len(marks) < 200:
            return _with_marks(db, user, found), None


# --- making and changing ------------------------------------------------------------------------------------------------


def told(db: Session, user_id: uuid.UUID, what: str, **ids: Any) -> None:
    """The person's other pages load something again: ``what`` is ``presets``, ``collections``, ``rules``, ``timelines`` …"""
    events.publish(db, user_id, "visualizer.settings.updated", {"what": what, **ids})


def check_images(db: Session, user: User, document: Mapping[str, Any]) -> None:
    """The pictures a document names have to be this person's own; they count as used from now on, so the tick keeps them."""
    wanted = documents.asset_ids(document)
    if not wanted:
        return
    stmt = select(VisualizerImage).where(
        in_values(VisualizerImage.id, wanted), VisualizerImage.user_id == user.id
    )
    images = list(db.scalars(stmt))
    if len(images) < len(wanted):
        raise ValidationFailed(
            {"document": ["uses a picture that isn't yours, or that is gone: upload it again"]}
        )
    for image in images:
        image.attached_at = image.attached_at or utcnow()


def fill(row: VisualizerPreset, checked: documents.Checked) -> None:
    """The columns beside the document say what is in it."""
    meta = checked.meta
    row.document = checked.document
    row.name, row.description, row.author = meta["name"], meta["description"], meta["author"]
    row.license, row.category, row.tags = meta["license"], meta["category"], meta["tags"]
    row.flashing, row.motion, row.requirements = checked.flashing, checked.motion, checked.requirements


def create(
    db: Session,
    user: User,
    document: Any,
    *,
    origin: str = "own",
    visibility: str = "private",
    checked: documents.Checked | None = None,
    **columns: Any,
) -> tuple[VisualizerPreset, list[documents.Note]]:
    """A new preset of this person, checked (or already ``checked``). ``columns``: what an import, an installation or a copy
    knows besides (``source_format``, ``ref``, ``base`` …). Conflict at the server's limit."""
    checked = checked or documents.check(document)
    check_images(db, user, checked.document)
    lock_person(db, user.id)
    most = config.settings(db).max_presets
    have = (
        db.scalar(
            select(func.count()).select_from(VisualizerPreset).where(VisualizerPreset.user_id == user.id)
        )
        or 0
    )
    if have >= most:
        raise Conflict(
            f"You can keep {most} presets. Delete one you no longer need.",
            details={"limit": most, "reason": "limit"},
        )
    row = VisualizerPreset(user_id=user.id, origin=origin, visibility=visibility, **columns)
    fill(row, checked)
    db.add(row)
    db.flush()
    told(db, user.id, "presets", preset_ref=refs.to_row(row.id))
    return row, checked.notes


def own(db: Session, user: User, ref: str) -> VisualizerPreset:
    """The person's own preset, locked. Conflict for a built-in or shared one: it can be copied."""
    found = get(db, user, ref)
    if found.row is None or found.row.user_id != user.id:
        raise Conflict(
            "This preset isn't yours to change. Save it as a copy first.", details={"reason": "not_yours"}
        )
    db.refresh(found.row, with_for_update=True)
    return found.row


def current(row: VisualizerPreset, version: int | None) -> None:
    """Conflict when somebody saved since ``version`` (None: whoever asks doesn't mind)."""
    if version is not None and row.version != version:
        raise Conflict(CHANGED, details={"current_version": row.version, "reason": "version"})


def update(
    db: Session,
    user: User,
    ref: str,
    *,
    version: int,
    document: Any = None,
    meta: Mapping[str, Any] | None = None,
    visibility: str | None = None,
    preview_image_id: uuid.UUID | None = None,
    clear_preview: bool = False,
) -> tuple[VisualizerPreset, list[documents.Note]]:
    """Change what is given. ``version``: the one it was made from. ``meta``: single fields of the document's ``meta`` (its
    name, description, category, tags), for a change without sending the whole document. An installed preset remembers
    what is different from the published one (``overrides``)."""
    from sonara.services.visualizer import vault

    row = own(db, user, ref)
    current(row, version)
    notes: list[documents.Note] = []
    if document is not None or meta:
        raw = document if document is not None else row.document
        if meta and isinstance(raw, dict):
            raw = {**raw, "meta": {**(raw.get("meta") if isinstance(raw.get("meta"), dict) else {}), **meta}}  # type: ignore[dict-item]
        checked = documents.check(raw)
        check_images(db, user, checked.document)
        if checked.document != row.document:
            vault.captured(db, user, row)
        fill(row, checked)
        notes = checked.notes
        if row.base is not None:
            row.overrides = overrides.diff(row.base, row.document) or None
    if visibility is not None:
        row.visibility = visibility
    if preview_image_id is not None:
        image = db.get(VisualizerImage, preview_image_id)
        if image is None or image.user_id != user.id or image.kind != "preview":
            raise ValidationFailed({"preview_image_id": ["there is no such picture"]})
        image.attached_at = image.attached_at or utcnow()
        row.preview_image_id = image.id
    elif clear_preview:
        row.preview_image_id = None
    row.version += 1
    db.flush()
    db.refresh(row)
    told(db, user.id, "presets", preset_ref=ref, version=row.version)
    return row, notes


def delete(db: Session, user: User, ref: str) -> None:
    """Put one of the person's own presets in the recycle bin. Collections and rules that name it skip it until it's back."""
    from sonara.services.vault import recycle

    row = own(db, user, ref)
    recycle.bin_delete(db, "visualizer_preset", row, actor_id=user.id)
    db.delete(row)
    db.flush()
    told(db, user.id, "presets", preset_ref=ref)


# --- marks ----------------------------------------------------------------------------------------------------------------


def mark(db: Session, user: User, ref: str, changes: Mapping[str, Any]) -> Found:
    """Change what the person noted about a preset: ``favorite``, ``skip_rotation``, ``controls`` (control id → value, null
    puts one back; null for all of them)."""
    found = get(db, user, ref)
    values = {k: v for k, v in changes.items() if k in ("favorite", "skip_rotation") and v is not None}
    if "controls" in changes:
        before = (found.mark.overrides if found.mark is not None else None) or {}
        values["overrides"] = controls.merged(found.document, before, changes["controls"])
    if values:
        stmt = insert(VisualizerMark).values(user_id=user.id, preset_ref=found.ref, **values)
        stmt = stmt.on_conflict_do_update(index_elements=["user_id", "preset_ref"], set_=values)
        db.execute(stmt)
        told(db, user.id, "marks", preset_ref=found.ref)
    return get(db, user, ref)
