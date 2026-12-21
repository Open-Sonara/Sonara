"""Collections: presets that take turns (``visualizer_collections``).

``config`` (:class:`CollectionConfig`) holds the presets by reference with their weights, the ``order``, when to ``switch``, the
``transition`` (null: each preset's own) and where the collection plays by itself: on some of the person's ``devices``, on
kinds of devices (``device_types``) or with some ``themes``. The one of ``preferences.rotation_collection`` plays everywhere
else. What takes turns on a screen is up to the browser; :func:`resolved` gives it everything it needs for that in one answer:
the presets that can be shown there, and why the others can't.

**Who sees what** is as with presets: one's own and what others share (``visibility`` ``server``). Whoever sees a shared one
sees only the presets in it that they may see; the devices in it are its owner's and never leave.

A preset that is gone stays in the list (it can come back from the recycle bin) and is passed over.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import Field, ValidationError, field_validator
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.models import Device, Theme, User, VisualizerCollection, VisualizerPreset
from sonara.services.visualizer import catalog, documents, overrides, preferences, presets, refs
from sonara.services.visualizer.preferences import _Part, problems

__all__ = [
    "DEFAULT_THEME",
    "MAX",
    "MAX_ITEMS",
    "CollectionConfig",
    "DeviceType",
    "Item",
    "Seen",
    "Switch",
    "Transition",
    "changed",
    "copy",
    "create",
    "delete",
    "find",
    "get",
    "listing",
    "look_up",
    "own",
    "placed",
    "read_config",
    "reset",
    "resolved",
    "state_of",
    "tolerant",
    "update",
    "visible",
    "why_not",
]  # fmt: skip

MAX = 100  # of a person
DEFAULT_THEME = "default"  # in ``themes`` and in rules: Sonara's own look, nobody chose a theme
MAX_ITEMS = 200
MAX_PLACES = 20
CHANGED = "Somebody saved this collection in the meantime. Load it again, or save yours as a copy."
DeviceType = Literal["browser", "desktop", "mobile", "tablet", "tv", "speaker", "other"]
DEVICE_TYPES = get_args(DeviceType)


class Item(_Part):
    """``weight``: with the order ``weighted``, how much more often than one with 1 it comes."""

    ref: refs.PresetRef
    weight: int = Field(default=1, ge=1, le=10)


class Switch(_Part):
    """When the next one comes: with every song, after ``seconds``, after ``beats`` that were heard, or in the first quiet
    part after ``seconds``. The last two need an analysis; without one it's the next song."""

    on: Literal["track", "time", "beat", "quiet"] = "track"
    seconds: int = Field(default=120, ge=10, le=3600)
    beats: int = Field(default=64, ge=4, le=1024)


class Transition(_Part):
    type: str = Field(max_length=40)
    duration: float = Field(default=1.5, ge=0, le=documents.TRANSITION)

    @field_validator("type")
    @classmethod
    def _known(cls, value: str) -> str:
        known = catalog.catalog().transitions
        if value not in known:
            raise ValueError(f"isn't a transition: one of {', '.join(sorted(known))}")
        return value


class CollectionConfig(_Part):
    items: list[Item] = Field(default_factory=list, max_length=MAX_ITEMS)
    order: Literal["sequential", "random", "weighted"] = "sequential"
    switch: Switch = Field(default_factory=Switch)
    transition: Transition | None = None
    devices: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_PLACES)
    device_types: list[DeviceType] = Field(default_factory=list, max_length=len(DEVICE_TYPES))
    themes: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list, max_length=MAX_PLACES
    )

    @field_validator("items")
    @classmethod
    def _once(cls, value: list[Item]) -> list[Item]:
        seen: set[str] = set()
        for item in value:
            if item.ref in seen:
                raise ValueError(f"has {item.ref} twice: give it a weight instead")
            seen.add(item.ref)
        return value

    @field_validator("devices", "device_types", "themes")
    @classmethod
    def _unique(cls, value: list[Any]) -> list[Any]:
        return list(dict.fromkeys(value))

    @property
    def refs(self) -> list[str]:
        return [i.ref for i in self.items]

    @property
    def placed(self) -> bool:
        """Whether it plays by itself in some places."""
        return bool(self.devices or self.device_types or self.themes)


def read_config(raw: Any) -> CollectionConfig:
    """ValidationFailed with a path per problem (``config.items.3.weight``)."""
    try:
        return CollectionConfig.model_validate(raw)
    except ValidationError as exc:
        found = (problems(exc).details or {})["fields"]
        raise ValidationFailed({f"config.{k}": v for k, v in found.items()}) from exc


def tolerant(raw: Any) -> CollectionConfig:
    """A stored one, with the default for whatever no longer validates; an item that doesn't is left out, the others stay."""
    value = dict(raw) if isinstance(raw, dict) else {}
    kept: list[Any] = []
    items = value.get("items")
    for item in items if isinstance(items, list) else ():
        try:
            kept.append(Item.model_validate(item))
        except ValidationError:
            continue
    value["items"] = list({i.ref: i for i in kept}.values())[:MAX_ITEMS]
    return preferences.tolerant(CollectionConfig, value)


# --- reading ----------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Seen:
    """A collection as one person sees it. ``presets``: those of its presets they may see, by reference."""

    row: VisualizerCollection
    config: CollectionConfig
    mine: bool
    owner: str | None = None
    rotation: bool = False
    presets: dict[str, presets.Brief] = field(default_factory=dict)


def visible(user: User) -> ColumnElement[bool]:
    return or_(VisualizerCollection.user_id == user.id, VisualizerCollection.visibility == "server")


def _seen(db: Session, user: User, rows: list[VisualizerCollection]) -> list[Seen]:
    others = {r.user_id for r in rows if r.user_id != user.id}
    names = (
        dict(db.execute(select(User.id, User.display_name).where(User.id.in_(others))).tuples().all())
        if others
        else {}
    )
    rotation = preferences.get(db, user).rotation_collection
    found = [Seen(r, tolerant(r.config), r.user_id == user.id, names.get(r.user_id), r.id == rotation) for r in rows]  # fmt: skip
    for item in found:
        if not item.mine:  # which devices somebody has is their own business
            item.config = item.config.model_copy(update={"devices": []})
    briefs = presets.brief(db, user, {ref for item in found for ref in item.config.refs})
    for item in found:
        item.presets = {ref: briefs[ref] for ref in item.config.refs if ref in briefs}
    return found


def get(db: Session, user: User, collection_id: uuid.UUID) -> Seen:
    """One of theirs or a shared one. NotFound else."""
    found = find(db, user, collection_id)
    if found is None:
        raise NotFound("Collection not found.")
    return found


def find(db: Session, user: User, collection_id: uuid.UUID) -> Seen | None:
    """Like :func:`get`, None for one that isn't there."""
    row = db.scalar(
        select(VisualizerCollection).where(VisualizerCollection.id == collection_id, visible(user))
    )
    return _seen(db, user, [row])[0] if row is not None else None


def listing(
    db: Session, user: User, *, q: str = "", origin: str | None = None, limit: int = 60, cursor: str | None = None
) -> tuple[list[Seen], str | None]:  # fmt: skip
    """The person's own and shared ones, the one changed last first. ``origin``: ``mine`` or ``shared``."""
    model = VisualizerCollection
    stmt = select(model).where(visible(user))
    if origin == "mine":
        stmt = stmt.where(model.user_id == user.id)
    elif origin == "shared":
        stmt = stmt.where(model.user_id != user.id)
    if q.strip():
        like = presets._like(q.strip())
        stmt = stmt.where(
            or_(*(func.lower(c).like(like, escape="\\") for c in (model.name, model.description)))
        )
    if cursor is not None:
        try:
            when, ident = decode_cursor(cursor, 2)
            at, last = datetime.fromisoformat(str(when)), uuid.UUID(str(ident))
        except (TypeError, ValueError) as exc:
            raise BadRequest("Invalid cursor.") from exc
        stmt = stmt.where(or_(model.updated_at < at, (model.updated_at == at) & (model.id < last)))
    rows = list(db.scalars(stmt.order_by(model.updated_at.desc(), model.id.desc()).limit(limit + 1)))
    more = rows[limit - 1] if len(rows) > limit else None
    following = encode_cursor([more.updated_at.isoformat(), str(more.id)]) if more is not None else None
    return _seen(db, user, rows[:limit]), following


def unseen_by_others(db: Session, seen: Seen) -> list[str]:
    """The presets of a shared collection that only its owner sees: the others skip them."""
    if not seen.mine or seen.row.visibility != "server":
        return []
    ids = [i for i in map(refs.preset_id, seen.config.refs) if i is not None]
    if not ids:
        return []
    stmt = select(VisualizerPreset.id).where(
        in_values(VisualizerPreset.id, ids), VisualizerPreset.visibility != "server"
    )
    private = set(db.scalars(stmt))
    return [ref for ref in seen.config.refs if refs.preset_id(ref) in private]


# --- what can be shown somewhere ----------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Playable:
    ref: str
    weight: int
    found: presets.Found


@dataclass(frozen=True, slots=True)
class Skipped:
    """``reason``: ``missing`` (gone, or no longer shared), ``left_out`` (the person took it out of rotations), ``category``
    (they switched its kind off) or ``strong`` (its effects weren't accepted on this device)."""

    ref: str
    name: str | None
    reason: str


def look_up(
    db: Session, user: User, names: Collection[str], *, whole: bool = False
) -> dict[str, presets.Found]:
    """These presets with the person's marks, by reference; what they can't see is left out. ``whole``: their documents are
    needed as well."""
    found: list[presets.Found] = []
    for name in dict.fromkeys(names):
        entry = catalog.builtin(name.partition(":")[2]) if name.startswith(refs.builtin("")) else None
        if entry is not None:
            found.append(presets.Found(name, entry=entry))
    ids = [i for i in map(refs.preset_id, names) if i is not None]
    if ids:
        stmt = select(VisualizerPreset).where(in_values(VisualizerPreset.id, ids), presets.visible(user))
        found += [presets.Found(refs.to_row(r.id), row=r)
                  for r in db.scalars(stmt if whole else stmt.options(*presets.LIGHT))]  # fmt: skip
    marks = presets.marks_of(db, user, [f.ref for f in found])
    for item in found:
        item.mark = marks.get(item.ref)
    return {f.ref: f for f in found}


def why_not(
    found: presets.Found | None, off: Collection[str], strong: bool, *, rotation: bool = True
) -> str | None:
    """Why a preset isn't chosen by itself here; None when it can be."""
    if found is None:
        return "missing"
    if rotation and found.mark is not None and found.mark.skip_rotation:
        return "left_out"
    if found.category in off:
        return "category"
    if found.flashing == "strong" and not strong:
        return "strong"
    return None


def resolved(
    db: Session, user: User, config: CollectionConfig, *, strong: bool
) -> tuple[list[Playable], list[Skipped]]:
    """What of a collection can be shown to this person, in its order. ``strong``: they accepted strong effects there."""
    off = preferences.get(db, user).disabled_categories
    known = look_up(db, user, config.refs)
    playable, skipped = [], []
    for item in config.items:
        found = known.get(item.ref)
        reason = why_not(found, off, strong)
        if reason is None and found is not None:
            playable.append(Playable(item.ref, item.weight, found))
        else:
            skipped.append(Skipped(item.ref, found.name if found is not None else None, reason or "missing"))
    return playable, skipped


# --- making and changing ------------------------------------------------------------------------------------------------------


def _text(value: str | None, name: str, most: int, *, needed: bool = False) -> str:
    text = " ".join((value or "").split()) if needed else (value or "").strip()
    if needed and not text:
        raise ValidationFailed({name: ["is missing"]})
    if len(text) > most:
        raise ValidationFailed({name: [f"is too long: at most {most} characters"]})
    return text


def _checked(db: Session, user: User, raw: Any, before: CollectionConfig | None) -> CollectionConfig:
    """A config of this person: what they add has to be there and theirs to use. What was in it already may be gone."""
    config = read_config(raw)
    old = before or CollectionConfig()
    added = [r for r in config.refs if r not in set(old.refs)]
    known = presets.brief(db, user, added)
    wrong: dict[str, list[str]] = {}
    for n, item in enumerate(config.items):
        if item.ref in added and item.ref not in known:
            wrong[f"config.items.{n}.ref"] = ["there is no such preset"]
    devices = [d for d in config.devices if d not in old.devices]
    if devices:
        here = set(
            db.scalars(select(Device.id).where(Device.user_id == user.id, in_values(Device.id, devices)))
        )
        if set(devices) - here:
            wrong["config.devices"] = ["names a device that isn't yours"]
    themes = [t for t in config.themes if t not in old.themes and t != DEFAULT_THEME]
    if themes:
        there = set(db.scalars(select(Theme.id).where(in_values(Theme.id, themes))))
        if set(themes) - there:
            wrong["config.themes"] = ["names a theme that isn't installed here"]
    if wrong:
        raise ValidationFailed(wrong)
    return config


def _room(db: Session, user: User) -> None:
    presets.lock_person(db, user.id)
    model = VisualizerCollection
    have = db.scalar(select(func.count()).select_from(model).where(model.user_id == user.id)) or 0
    if have >= MAX:
        raise Conflict(
            f"You can keep {MAX} collections. Delete one you no longer need.", details={"limit": MAX, "reason": "limit"}
        )  # fmt: skip


def _tell(db: Session, row: VisualizerCollection) -> None:
    presets.told(db, row.user_id, "collections", collection_id=row.id, version=row.version)


def create(
    db: Session, user: User, *, name: str, description: str = "", config: Any = None, origin: str = "own",
    known: bool = False, **columns: Any,
) -> VisualizerCollection:  # fmt: skip
    """A new one. ``known``: the config was made here and names what exists (a copy, an import)."""
    checked = read_config(config or {}) if known else _checked(db, user, config or {}, None)
    _room(db, user)
    row = VisualizerCollection(
        user_id=user.id, name=_text(name, "name", 100, needed=True),
        description=_text(description, "description", 1000), config=checked.model_dump(mode="json"), origin=origin,
        **columns,
    )  # fmt: skip
    db.add(row)
    db.flush()
    db.refresh(row)
    _tell(db, row)
    return row


def own(db: Session, user: User, collection_id: uuid.UUID) -> VisualizerCollection:
    """One of theirs, locked. Conflict for a shared one: it can be copied."""
    row = get(db, user, collection_id).row
    if row.user_id != user.id:
        raise Conflict("This collection isn't yours to change. Save it as a copy first.", details={"reason": "not_yours"})  # fmt: skip
    db.refresh(row, with_for_update=True)
    return row


def update(
    db: Session, user: User, collection_id: uuid.UUID, *, version: int | None, name: str | None = None,
    description: str | None = None, config: Any = None, visibility: str | None = None, rotation: bool | None = None,
    known: bool = False,
) -> VisualizerCollection:  # fmt: skip
    """Change what is given. ``version``: the one it was made from. ``rotation``: whether it's the one that plays when nothing
    else was chosen."""
    from sonara.services.visualizer import vault

    row = own(db, user, collection_id)
    if version is not None and row.version != version:
        raise Conflict(CHANGED, details={"current_version": row.version, "reason": "version"})
    values: dict[str, Any] = {}
    if name is not None:
        values["name"] = _text(name, "name", 100, needed=True)
    if description is not None:
        values["description"] = _text(description, "description", 1000)
    if config is not None:
        before = tolerant(row.config)
        checked = tolerant(config) if known else _checked(db, user, config, before)
        values["config"] = checked.model_dump(mode="json")
    if any(getattr(row, k) != v for k, v in values.items()):
        vault.captured(db, user, row)
    if visibility is not None:
        values["visibility"] = visibility
    if rotation is not None:
        _rotate(db, user, row, rotation)
    for key, value in values.items():
        setattr(row, key, value)
    row.version += 1
    db.flush()
    db.refresh(row)
    _tell(db, row)
    return row


def _rotate(db: Session, user: User, row: VisualizerCollection, on: bool) -> None:
    chosen = preferences.get(db, user).rotation_collection
    if on and chosen != row.id:
        preferences.update(db, user, {"rotation_collection": str(row.id)})
    elif not on and chosen == row.id:
        preferences.update(db, user, {"rotation_collection": None})


def delete(db: Session, user: User, collection_id: uuid.UUID) -> None:
    """Put one in the recycle bin. Its presets stay. Rules that name it are passed over."""
    from sonara.services.vault import recycle

    row = own(db, user, collection_id)
    _rotate(db, user, row, False)
    recycle.bin_delete(db, "visualizer_collection", row, actor_id=user.id)
    db.delete(row)
    db.flush()
    presets.told(db, user.id, "collections", collection_id=collection_id)


def copy(
    db: Session, user: User, collection_id: uuid.UUID, *, name: str | None = None
) -> VisualizerCollection:
    """The person's own copy. It names the same presets; those they can't see are left out. It doesn't play by itself anywhere:
    two that belong to one place would be one too many."""
    seen = get(db, user, collection_id)
    items = [i for i in seen.config.items if i.ref in seen.presets or seen.mine]
    config = seen.config.model_copy(update={"items": items, "devices": [], "device_types": [], "themes": []})
    title = name or f"{seen.row.name[:93].rstrip()} (copy)"
    return create(db, user, name=title, description=seen.row.description, origin="copy", known=True,
                  config=config.model_dump(mode="json"))  # fmt: skip


# --- installed ones: what was published, and what the person changed ------------------------------------------------------------


def state_of(name: str, description: str, config: Mapping[str, Any]) -> dict[str, Any]:
    """What ``base`` holds."""
    return {"name": name, "description": description, "config": dict(config)}


def _keyed(state: Mapping[str, Any]) -> dict[str, Any]:
    """For ``overrides``, which follows items by their ``id``."""
    config = dict(state["config"])
    items = [{"id": i["ref"], "weight": i["weight"]} for i in config.get("items") or ()]
    return {**state, "config": {**config, "items": items}}


def _plain(state: Mapping[str, Any]) -> dict[str, Any]:
    config = dict(state["config"])
    items = [{"ref": i["id"], "weight": i.get("weight", 1)} for i in config.get("items") or ()]
    return {**state, "config": {**config, "items": items}}


def changed(row: VisualizerCollection) -> dict[str, Any]:
    """What the person changed on an installed one (``overrides.diff``; empty: nothing)."""
    if row.base is None:
        return {}
    now = state_of(row.name, row.description, row.config)
    return overrides.diff(_keyed(row.base), _keyed(now))


def refresh(
    db: Session, row: VisualizerCollection, published: Mapping[str, Any], *, keep: Mapping[str, Any]
) -> list[str]:
    """What was published now, with the changes ``keep`` on top. Returns the paths that no longer fit."""
    merged, lost = overrides.apply(_keyed(published), keep)
    state = _plain(merged)
    try:
        config = read_config(state["config"])
        name = _text(str(state["name"]), "name", 100, needed=True)
        description = _text(str(state["description"]), "description", 1000)
    except ValidationFailed:
        config, lost = read_config(published["config"]), overrides.paths(keep)
        name, description = str(published["name"]), str(published["description"])
    row.name, row.description, row.config = name, description, config.model_dump(mode="json")
    row.base = dict(published)
    return lost


def reset(
    db: Session, user: User, collection_id: uuid.UUID, *, version: int | None = None
) -> VisualizerCollection:
    """An installed one as it was published. The state before is kept as an earlier version."""
    from sonara.services.visualizer import vault

    row = own(db, user, collection_id)
    if version is not None and row.version != version:
        raise Conflict(CHANGED, details={"current_version": row.version, "reason": "version"})
    if row.base is None:
        raise Conflict("Only an installed collection has a published version to go back to.",
                       details={"reason": "not_installed"})  # fmt: skip
    vault.captured(db, user, row, summary="Before it was put back to the published version", significant=True)
    refresh(db, row, row.base, keep={})
    row.version += 1
    db.flush()
    db.refresh(row)
    _tell(db, row)
    return row


def placed(db: Session, user: User) -> Iterable[tuple[uuid.UUID, str, CollectionConfig]]:
    """The person's own collections that play by themselves somewhere, the one changed last first."""
    model = VisualizerCollection
    somewhere = or_(*(func.jsonb_array_length(func.coalesce(model.config[k], func.jsonb_build_array())) > 0
                      for k in ("devices", "device_types", "themes")))  # fmt: skip
    stmt = (
        select(model).where(model.user_id == user.id, somewhere).order_by(model.updated_at.desc(), model.id)
    )
    for row in db.scalars(stmt):
        yield row.id, row.name, tolerant(row.config)
