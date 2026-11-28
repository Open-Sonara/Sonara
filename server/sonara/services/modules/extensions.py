"""User-interface extensions declared by modules: data the web app renders, never code.

Extensions come from the manifest's ``frontend`` section (sidebar destinations, settings panels, dashboard cards,
context actions, import providers, discovery sections, custom metadata fields, Rewind cards, right panels, themes)
and are listed only to people whose permissions allow each item. Content for pages, cards and panels is fetched
from the module through Sonara (``GET /sonara/v1/ui/<source>``) and must follow the block schema below; anything
else is refused. There is no HTML and no script, links are https or Sonara paths, and track lists are Sonara ids.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.models import Module, ModuleFieldValue, User
from sonara.services.modules import client
from sonara.services.modules.service import granted

ITEM_GROUPS = ("sidebar", "settings_panels", "dashboard_cards", "context_actions", "page_actions", "import_providers",
               "discovery_sections", "metadata_fields", "rewind_cards", "right_panels", "themes")  # fmt: skip
SOURCE_GROUPS = ("sidebar", "dashboard_cards", "discovery_sections", "rewind_cards", "right_panels")


class ModuleUnavailable(SonaraError):
    status_code = 502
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


Block = Annotated[Heading | Text | Stats | ListBlock | Table | Tracks | Badge | Link | Button | Divider,
                  Field(discriminator="type")]  # fmt: skip


class Page(_Strict):
    title: str | None = Field(default=None, max_length=100)
    blocks: list[Block] = Field(default_factory=list, max_length=100)
    refresh_s: int | None = Field(default=None, ge=30, le=86400)


class ActionResult(_Strict):
    message: str = Field(default="Done.", max_length=300)
    blocks: list[Block] = Field(default_factory=list, max_length=50)


def _allowed(user: User, item: dict[str, Any]) -> bool:
    permission = item.get("permission")
    return permission is None or user.has_permission(permission)


def enabled_modules(db: Session) -> list[Module]:
    return list(db.scalars(select(Module).where(Module.status == "enabled").order_by(Module.name)))


def for_user(db: Session, user: User) -> list[dict[str, Any]]:
    """Every enabled module's extensions that this person may see."""
    out = []
    for module in enabled_modules(db):
        frontend = (module.manifest or {}).get("frontend") or {}
        entry: dict[str, Any] = {"module": {"id": module.id, "name": module.name, "version": module.version,
                                            "health": module.health}}  # fmt: skip
        for group in ITEM_GROUPS:
            items = [dict(i) for i in frontend.get(group) or [] if _allowed(user, i)]
            if group == "sidebar":
                for item in items:
                    item["key"] = f"module:{module.id}:{item['id']}"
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
    try:
        data = client.call(db, module, "GET", "/ui" + source, kind="ui", timeout=5.0, user_id=user.id)
    except client.ModuleCallError as exc:
        raise ModuleUnavailable(exc.message) from exc
    try:
        return Page.model_validate(data).model_dump(mode="json")
    except ValidationError as exc:
        client.record(
            db,
            module,
            "ui",
            "error",
            f"GET /ui{source}: content doesn't follow the block schema: {exc.errors()[0]['msg']}",
        )
        raise ModuleUnavailable(f"{module.name} sent content Sonara can't show.") from exc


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
