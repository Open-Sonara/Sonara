"""User-interface extensions declared by modules: data the web app renders, and sandboxed custom components.

Extensions come from the manifest's ``frontend`` section (sidebar destinations, settings panels, dashboard cards,
context actions, import providers, discovery sections, custom metadata fields, Rewind cards, right panels, themes,
slots in the web app's places, seek bar markers, custom components) and are listed only to people whose
permissions allow each item. Content for pages, cards, panels and slots is fetched from the module through Sonara
(``GET /sonara/v1/ui/<source>``, slots with their context as query parameters) and must follow the block schema
below; anything else is refused. There is no HTML and no script in blocks, links are https or Sonara paths, and
track, album and artist lists are Sonara ids.

Custom components (``ui:custom_code``) are the exception that proves the rule: the module's own files, served by
Sonara in a sandbox without network access (see ``assets``). People get their addresses here, with the
capabilities they may use: a component that sees what someone listens to can't also send data to its module
(``module.actions``) unless the module may read playback and the person shares their listening with modules.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.models import Module, ModuleFieldValue, User
from sonara.services import hooks
from sonara.services.modules import client
from sonara.services.modules import manifest as mf
from sonara.services.modules.service import granted

ITEM_GROUPS = ("sidebar", "settings_panels", "dashboard_cards", "context_actions", "page_actions", "import_providers",
               "discovery_sections", "metadata_fields", "rewind_cards", "right_panels", "themes", "slots",
               "seek_bar_markers", "components")  # fmt: skip
SOURCE_GROUPS = (
    "sidebar",
    "dashboard_cards",
    "discovery_sections",
    "rewind_cards",
    "right_panels",
    "settings_panels",
)
CONTEXT_PARAMS = ("track_id", "album_id", "artist_id", "playlist_id")


class ModuleUnavailable(SonaraError):
    status_code = 424  # not 502, which proxies such as Cloudflare replace with their own page
    code = "module_unavailable"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _href(value: str | None) -> str | None:
    if value is None:
        return None
    if value.startswith("https://") and len(value) <= 2000:
        return value
    if value.startswith("/") and len(value) <= 300 and all(c.isalnum() or c in "/-_?=&.%" for c in value):
        return value
    raise ValueError("links must be https:// addresses or Sonara paths")


class Heading(_Strict):
    type: Literal["heading"]
    text: str = Field(max_length=120)


class Text(_Strict):
    type: Literal["text"]
    text: str = Field(max_length=2000)


class Stat(_Strict):
    type: Literal["stat"] = "stat"
    label: str = Field(max_length=60)
    value: str = Field(max_length=40)
    hint: str | None = Field(default=None, max_length=120)


class Stats(_Strict):
    type: Literal["stats"]
    items: list[Stat] = Field(max_length=8)


class ListItem(_Strict):
    title: str = Field(max_length=120)
    subtitle: str | None = Field(default=None, max_length=200)
    href: str | None = None
    track_id: uuid.UUID | None = None
    badge: str | None = Field(default=None, max_length=20)

    _check = field_validator("href")(classmethod(lambda cls, v: _href(v)))


class ListBlock(_Strict):
    type: Literal["list"]
    items: list[ListItem] = Field(max_length=50)


class Table(_Strict):
    type: Literal["table"]
    columns: list[str] = Field(max_length=8)
    rows: list[list[str]] = Field(max_length=100)

    @field_validator("rows")
    @classmethod
    def _rows(cls, value: list[list[str]]) -> list[list[str]]:
        for row in value:
            if len(row) > 8 or any(len(cell) > 200 for cell in row):
                raise ValueError("at most 8 cells of 200 characters per row")
        return value


class Tracks(_Strict):
    type: Literal["tracks"]
    track_ids: list[uuid.UUID] = Field(max_length=100)


class Badge(_Strict):
    type: Literal["badge"]
    text: str = Field(max_length=30)
    tone: Literal["neutral", "good", "warning", "bad"] = "neutral"


class Link(_Strict):
    type: Literal["link"]
    text: str = Field(max_length=120)
    href: str

    _check = field_validator("href")(classmethod(lambda cls, v: _href(v)))


class Button(_Strict):
    type: Literal["button"]
    text: str = Field(max_length=60)
    action: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,39}$")


class Divider(_Strict):
    type: Literal["divider"]


class Chip(_Strict):
    text: str = Field(max_length=40)
    href: str | None = None

    _check = field_validator("href")(classmethod(lambda cls, v: _href(v)))


class Chips(_Strict):
    type: Literal["chips"]
    items: list[Chip] = Field(max_length=20)


class Property(_Strict):
    label: str = Field(max_length=60)
    value: str = Field(max_length=300)
    href: str | None = None

    _check = field_validator("href")(classmethod(lambda cls, v: _href(v)))


class Properties(_Strict):
    type: Literal["properties"]
    items: list[Property] = Field(max_length=30)


class Progress(_Strict):
    type: Literal["progress"]
    label: str = Field(max_length=80)
    value: float = Field(ge=0)
    max: float = Field(gt=0)
    hint: str | None = Field(default=None, max_length=120)


class Callout(_Strict):
    type: Literal["callout"]
    tone: Literal["neutral", "good", "warning", "bad"] = "neutral"
    title: str | None = Field(default=None, max_length=100)
    text: str = Field(max_length=1000)


class Albums(_Strict):
    type: Literal["albums"]
    album_ids: list[uuid.UUID] = Field(max_length=50)


class Artists(_Strict):
    type: Literal["artists"]
    artist_ids: list[uuid.UUID] = Field(max_length=50)


class Input(_Strict):
    """A text field and a button that run one of the module's page actions with what was typed."""

    type: Literal["input"]
    action: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,39}$")
    placeholder: str = Field(default="", max_length=80)
    button: str = Field(max_length=40)
    value: str | None = Field(default=None, max_length=500)


InnerBlock = Annotated[Heading | Text | Stats | ListBlock | Table | Tracks | Badge | Link | Button | Divider | Chips
                       | Properties | Progress | Callout | Albums | Artists | Input, Field(discriminator="type")]  # fmt: skip


class Columns(_Strict):
    """Two or three columns of blocks side by side (stacked on narrow screens). Columns can't contain columns."""

    type: Literal["columns"]
    columns: list[list[InnerBlock]] = Field(min_length=2, max_length=3)

    @field_validator("columns")
    @classmethod
    def _size(cls, value: list[list[Any]]) -> list[list[Any]]:
        if sum(len(c) for c in value) > 60:
            raise ValueError("at most 60 blocks in columns")
        return value


Block = Annotated[Heading | Text | Stats | ListBlock | Table | Tracks | Badge | Link | Button | Divider | Chips
                  | Properties | Progress | Callout | Albums | Artists | Input | Columns, Field(discriminator="type")]  # fmt: skip
BLOCK_TYPES = (Heading, Text, Stats, ListBlock, Table, Tracks, Badge, Link, Button, Divider, Chips, Properties, Progress,
               Callout, Albums, Artists, Input, Columns)  # fmt: skip


class Page(_Strict):
    title: str | None = Field(default=None, max_length=100)
    blocks: list[Block] = Field(default_factory=list, max_length=100)
    refresh_s: int | None = Field(default=None, ge=30, le=86400)


class ActionResult(_Strict):
    message: str = Field(default="Done.", max_length=300)
    blocks: list[Block] = Field(default_factory=list, max_length=50)


class Marker(_Strict):
    position_ms: int = Field(ge=0)
    label: str = Field(max_length=60)
    kind: Literal["chapter", "cue", "highlight"] = "chapter"


class Range(_Strict):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    label: str = Field(max_length=60)
    tone: Literal["neutral", "good", "warning", "bad"] = "neutral"


class MarkerSet(_Strict):
    markers: list[Marker] = Field(default_factory=list, max_length=100)
    ranges: list[Range] = Field(default_factory=list, max_length=50)


def _allowed(user: User, item: dict[str, Any]) -> bool:
    permission = item.get("permission")
    return permission is None or user.has_permission(permission)


def enabled_modules(db: Session) -> list[Module]:
    return list(db.scalars(select(Module).where(Module.status == "enabled").order_by(Module.name)))


def _listening_allowed(db: Session, module: Module, user: User, allowed: set[str]) -> bool:
    """Whether the module may learn what this person is playing (playback:read and shared listening)."""
    return "playback:read" in allowed and hooks.shares_activity(db, user.id)


def _slot_visible(db: Session, module: Module, user: User, slot: dict[str, Any], allowed: set[str]) -> bool:
    needs = mf.SLOTS.get(str(slot.get("slot")), (None, None))[1]
    if needs == "playback:read":
        return _listening_allowed(db, module, user, allowed)
    return needs is None or needs in allowed


def effective_capabilities(db: Session, module: Module, user: User, component: dict[str, Any],
                           allowed: set[str]) -> list[str]:  # fmt: skip
    caps = list(component.get("capabilities") or [])
    if (
        "module.actions" in caps
        and mf.LISTENING_CAPABILITIES & set(caps)
        and not _listening_allowed(db, module, user, allowed)
    ):
        caps.remove("module.actions")  # it could otherwise pass what someone listens to on to its module
    return caps


def for_user(db: Session, user: User) -> list[dict[str, Any]]:
    """Every enabled module's extensions that this person may see."""
    from sonara.services.modules import assets

    out = []
    for module in enabled_modules(db):
        frontend = (module.manifest or {}).get("frontend") or {}
        allowed = granted(db, module.id)
        entry: dict[str, Any] = {"module": {"id": module.id, "name": module.name, "version": module.version,
                                            "health": module.health, "runtime": module.runtime}}  # fmt: skip
        components_ready = assets.ready(db, module)
        for group in ITEM_GROUPS:
            items = [dict(i) for i in frontend.get(group) or [] if _allowed(user, i)]
            if not components_ready:  # custom components (and items showing one) need their files
                items = [i for i in items if group != "components" and not i.get("component")]
            if group == "sidebar":
                for item in items:
                    item["key"] = f"module:{module.id}:{item['id']}"
            elif group == "slots":
                items = [i for i in items if _slot_visible(db, module, user, i, allowed)]
                for item in items:
                    item["context"] = mf.SLOTS[item["slot"]][0]
            elif group == "seek_bar_markers":
                items = items if _listening_allowed(db, module, user, allowed) else []
            elif (
                group == "settings_panels"
            ):  # without a source: the module's settings form, for administrators
                items = [i for i in items if i.get("source") or user.has_permission("system.manage")]
            elif group == "components":
                for item in items:
                    item["url"] = assets.url(module, item["entry"])
                    item["capabilities"] = effective_capabilities(db, module, user, item, allowed)
            entry[group] = items
        if any(entry[g] for g in ITEM_GROUPS):
            out.append(entry)
    return out


def _module(db: Session, module_id: str) -> Module:
    module = db.get(Module, module_id)
    if module is None or module.status != "enabled":
        raise NotFound("This module is not available.")
    return module


def find_item(module: Module, group: str, item_id: str) -> dict[str, Any] | None:
    items = ((module.manifest or {}).get("frontend") or {}).get(group) or []
    return next((i for i in items if i.get("id") == item_id), None)


def destination(db: Session, user: User, key: str) -> tuple[Module, dict[str, Any]] | None:
    """The module sidebar destination behind ``module:<id>:<item>``, if it exists and is allowed."""
    try:
        _, module_id, item_id = key.split(":", 2)
    except ValueError:
        return None
    module = db.get(Module, module_id)
    if module is None or module.status != "enabled":
        return None
    item = find_item(module, "sidebar", item_id)
    return (module, item) if item is not None and _allowed(user, item) else None


def ui(db: Session, user: User, module_id: str, source: str) -> dict[str, Any]:
    """Content of a page, card or panel, fetched from the module and checked against the block schema."""
    module = _module(db, module_id)
    frontend = (module.manifest or {}).get("frontend") or {}
    item = next((i for g in SOURCE_GROUPS for i in frontend.get(g) or [] if i.get("source") == source), None)
    if item is None:
        raise NotFound("This module has no such page.")
    if not _allowed(user, item):
        raise Forbidden("You do not have permission to see this.")
    return _page(db, module, user, "/ui" + source, source)


def _page(db: Session, module: Module, user: User, path: str, source: str) -> dict[str, Any]:
    try:
        data = client.call(db, module, "GET", path, kind="ui", timeout=5.0, user_id=user.id)
    except client.ModuleCallError as exc:
        raise ModuleUnavailable(exc.message) from exc
    try:
        return Page.model_validate(data).model_dump(mode="json")
    except ValidationError as exc:
        client.record(db, module, "ui", "error",
                      f"GET /ui{source}: content doesn't follow the block schema: {exc.errors()[0]['msg']}")  # fmt: skip
        raise ModuleUnavailable(f"{module.name} sent content Sonara can't show.") from exc


def _context(slot: str, given: dict[str, uuid.UUID | None]) -> dict[str, str]:
    """The query parameters for a slot request: exactly the slot's own context."""
    wanted = mf.SLOTS[slot][0]
    extra = [k for k, v in given.items() if v is not None and k != wanted]
    if extra:
        raise ValidationFailed({extra[0]: [f"the {slot} slot doesn't take {extra[0]}"]})
    if wanted is None:
        return {}
    value = given.get(wanted)
    if value is None:
        raise ValidationFailed({wanted: [f"the {slot} slot needs {wanted}"]})
    return {wanted: str(value)}


def slot(
    db: Session, user: User, module_id: str, item_id: str, given: dict[str, uuid.UUID | None]
) -> dict[str, Any]:
    """Content of a slot item for its context (an album, a track…), checked against the block schema."""
    module = _module(db, module_id)
    item = find_item(module, "slots", item_id)
    if item is None or item.get("source") is None:
        raise NotFound("This module has no such slot content.")
    if not _allowed(user, item):
        raise Forbidden("You do not have permission to see this.")
    allowed = granted(db, module.id)
    if not _slot_visible(db, module, user, item, allowed):
        raise Forbidden(
            "This module only sees what you're playing when you share your listening with modules."
        )
    params = _context(item["slot"], given)
    query = ("?" + urlencode(params)) if params else ""
    return _page(db, module, user, "/ui" + item["source"] + query, item["source"])


def markers(db: Session, user: User, module_id: str, item_id: str, track_id: uuid.UUID) -> dict[str, Any]:
    """Marks and ranges on the seek bar for the track being played."""
    module = _module(db, module_id)
    item = find_item(module, "seek_bar_markers", item_id)
    if item is None:
        raise NotFound("This module has no such markers.")
    if not _allowed(user, item):
        raise Forbidden("You do not have permission to see this.")
    if not _listening_allowed(db, module, user, granted(db, module.id)):
        raise Forbidden(
            "This module only sees what you're playing when you share your listening with modules."
        )
    try:
        data = client.call(db, module, "GET", "/ui" + item["source"] + "?" + urlencode({"track_id": str(track_id)}),
                           kind="ui", timeout=5.0, user_id=user.id)  # fmt: skip
    except client.ModuleCallError as exc:
        raise ModuleUnavailable(exc.message) from exc
    try:
        return MarkerSet.model_validate(data).model_dump(mode="json")
    except ValidationError as exc:
        client.record(db, module, "ui", "error", f"markers {item['source']}: {exc.errors()[0]['msg']}")
        raise ModuleUnavailable(f"{module.name} sent markers Sonara can't show.") from exc


ACTION_PERMISSION = {"track": "library.view", "album": "library.view", "artist": "library.view",
                     "playlist": "library.view"}  # fmt: skip


def action(db: Session, user: User, module_id: str, action_id: str, *, target_type: str | None,
           target_ids: list[uuid.UUID], value: str | None) -> dict[str, Any]:  # fmt: skip
    """Run an action the module declared: a context action (for targets), a page action (buttons on its pages)
    or an import provider. When the same action id is declared in several places, targets pick the context
    action and no targets pick the page action or import provider."""
    module = _module(db, module_id)
    frontend = (module.manifest or {}).get("frontend") or {}
    declared = [(kind, i) for kind, group in (("context_action", "context_actions"), ("page_action", "page_actions"),
                                              ("import_provider", "import_providers"))
                for i in frontend.get(group) or [] if i.get("action") == action_id]  # fmt: skip
    if not declared:
        raise NotFound("This module has no such action.")
    wanted = "context_action" if target_ids else None
    kind, item = next(
        ((k, i) for k, i in declared if (k == "context_action") == (wanted is not None)), declared[0]
    )
    if not _allowed(user, item):
        raise Forbidden("You do not have permission to do that.")
    if kind == "context_action":
        if target_type not in (item.get("targets") or []) or not target_ids:
            raise ValidationFailed(
                {"target_type": [f"one of {', '.join(item.get('targets') or [])}, with targets"]}
            )
        if target_type is None or not user.has_permission(ACTION_PERMISSION[target_type]):
            raise Forbidden("You do not have permission to do that.")
    body = {"action": action_id, "kind": kind, "user_id": str(user.id), "target_type": target_type,
            "target_ids": [str(t) for t in target_ids[:500]], "value": value}  # fmt: skip
    try:
        data = client.call(db, module, "POST", f"/actions/{action_id}", body, kind="action", timeout=10.0,
                           user_id=user.id)  # fmt: skip
    except client.ModuleCallError as exc:
        raise ModuleUnavailable(exc.message) from exc
    try:
        return ActionResult.model_validate(data).model_dump(mode="json")
    except ValidationError as exc:
        raise ModuleUnavailable(f"{module.name} sent an answer Sonara can't show.") from exc


# --- custom metadata fields ------------------------------------------------------------------------------------


def fields_for(db: Session, user: User, entity_type: str, entity_id: uuid.UUID) -> list[dict[str, Any]]:
    """The custom fields modules declare for this kind of entity, with their stored values."""
    values = {(v.module_id, v.field_id): v.value for v in db.scalars(select(ModuleFieldValue).where(
        ModuleFieldValue.entity_type == entity_type, ModuleFieldValue.entity_id == entity_id))}  # fmt: skip
    out = []
    for module in enabled_modules(db):
        for item in ((module.manifest or {}).get("frontend") or {}).get("metadata_fields") or []:
            if item.get("entity") == entity_type and _allowed(user, item):
                out.append({"module_id": module.id, "module": module.name, "id": item["id"], "label": item["title"],
                            "type": item.get("type", "text"), "description": item.get("description"),
                            "value": values.get((module.id, item["id"]))})  # fmt: skip
    return out


def set_field(db: Session, user: User, module_id: str, field_id: str, entity_type: str, entity_id: uuid.UUID,
              value: str | None) -> None:  # fmt: skip
    module = _module(db, module_id)
    item = find_item(module, "metadata_fields", field_id)
    if item is None or item.get("entity") != entity_type:
        raise NotFound("This module has no such field.")
    if value is None or not value.strip():
        db.execute(delete(ModuleFieldValue).where(ModuleFieldValue.module_id == module_id, ModuleFieldValue.field_id == field_id,
                                                  ModuleFieldValue.entity_type == entity_type,
                                                  ModuleFieldValue.entity_id == entity_id))  # fmt: skip
        return
    value = value.strip()
    kind = item.get("type", "text")
    if len(value) > 2000:
        raise ValidationFailed({"value": ["at most 2000 characters"]})
    if kind == "number":
        try:
            float(value)
        except ValueError as exc:
            raise ValidationFailed({"value": ["a number"]}) from exc
    if kind == "url" and not value.startswith("https://"):
        raise ValidationFailed({"value": ["an https:// address"]})
    if kind == "date":
        from datetime import date

        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValidationFailed({"value": ["a date like 2026-05-31"]}) from exc
    row = db.get(ModuleFieldValue, (module_id, field_id, entity_type, entity_id))
    if row is None:
        db.add(ModuleFieldValue(module_id=module_id, field_id=field_id, entity_type=entity_type, entity_id=entity_id,
                                value=value, updated_by_id=user.id))  # fmt: skip
    else:
        row.value, row.updated_by_id = value, user.id
    db.flush()


def permissions_summary(db: Session, module: Module) -> list[str]:
    return sorted(granted(db, module.id))
