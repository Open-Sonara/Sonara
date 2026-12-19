"""A person's dashboards (decisions §14.1, spec 58.35): sections of widgets with one period, one comparison and one filter.

::

    {"sections": [{"title": "This month", "widgets": [<widget>, …]}], "period": {"preset": "month"},
     "compare": "previous", "filters": null, "columns": 4}

``widgets.py`` says what a widget is. Everything a widget adds to the page (a filter, its own period) is its own; the page's
filter is added to each widget whose data knows its fields, and the others say so.

**Saving** checks what is new or changed: the fields, the permissions, that every id is there and that the question can be
drawn that way. A widget that was fine once and isn't any more (an artist was deleted, a permission taken away) stays as it
is, so moving the one beside it still works; its answer says what is wrong. ``version`` guards edits: a change names the version
it was made from, and 409 says somebody (another device) saved in between.

**Data** (:func:`data`) answers all widgets at once, what is cached first, each with its own error. **Templates**
(``dashboard_templates.py``) and **files** (``portable.py``) make new dashboards; what doesn't work here is listed, and a widget
over numbers this server doesn't have says so until it has them.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.models import InsightsDashboard, User
from sonara.services.insights import config as settings
from sonara.services.insights import (
    dashboard_templates,
    portable,
    preferences,
    signals,
    widget_answers,
    widgets,
)
from sonara.services.insights.query import datasets, engine, filters, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare, Period, parse
from sonara.services.insights.scope import as_person
from sonara.services.insights.widgets import Frame, Needs, Title, Widget

__all__ = [
    "MAX_WIDGETS",
    "Config",
    "Section",
    "create",
    "data",
    "delete",
    "duplicate",
    "export_file",
    "frame_of",
    "from_template",
    "get",
    "import_file",
    "listing",
    "needs_of",
    "order",
    "out",
    "preview",
    "read_config",
    "search",
    "set_default",
    "stored",
    "templates",
    "update_dashboard",
]

MAX_WIDGETS = 40
MAX_SECTIONS = 20
MAX_BYTES = 256 * 1024
NAME_MAX, DESCRIPTION_MAX = 120, 1000
CHANGED = "This dashboard was changed somewhere else. Load it again to see the changes."


class _SectionIn(widgets.Strict):
    title: Title = ""
    widgets: list[Any] = Field(default_factory=list)


class _ConfigIn(widgets.Strict):
    sections: list[_SectionIn] = Field(default_factory=list, max_length=MAX_SECTIONS)
    period: Period | None = None
    compare: Compare | Period | None = None
    filters: dict[str, Any] | None = None
    columns: Literal[4] = 4


class Section(widgets.Strict):
    title: Title = ""
    widgets: list[Widget] = Field(default_factory=list)


class Config(widgets.Strict):
    """What a dashboard is made of. ``period`` None: the one the person's pages open with."""

    sections: list[Section] = Field(default_factory=list)
    period: Period | None = None
    compare: Compare | Period | None = None
    filters: dict[str, Any] | None = None
    columns: Literal[4] = 4

    @property
    def widgets(self) -> list[Widget]:
        return [w for section in self.sections for w in section.widgets]

    def dump(self) -> dict[str, Any]:
        """As it is stored."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def read_config(raw: Any, path: str = "config") -> Config:
    """Read a definition strictly; ValidationFailed names the place (``config.sections[0].widgets[2].size.w``)."""
    plain = parse(_ConfigIn, raw if raw is not None else {}, path)
    if sum(len(s.widgets) for s in plain.sections) > MAX_WIDGETS:
        raise ValidationFailed({path: [f"a dashboard has at most {MAX_WIDGETS} widgets"]})
    seen: set[str] = set()
    sections = [
        Section(title=section.title, widgets=widgets.read_all(section.widgets, f"{path}.sections[{i}].widgets", seen))
        for i, section in enumerate(plain.sections)
    ]  # fmt: skip
    found = Config(sections=sections, period=plain.period, compare=plain.compare, columns=plain.columns,
                   filters=widgets.tree(plain.filters, f"{path}.filters"))  # fmt: skip
    if len(json.dumps(found.dump(), ensure_ascii=False).encode()) > MAX_BYTES:
        raise ValidationFailed({path: [f"a dashboard may have {MAX_BYTES // 1024} KB"]})
    return found


def frame_of(ctx: Context, config: Config) -> Frame:
    period = config.period or Period(preset=preferences.get(ctx.db, ctx.user).default_period)
    return Frame(period, config.compare, config.filters)


def _check(ctx: Context, config: Config, before: Config | None = None, path: str = "config") -> None:
    """Whether what is new in a definition can be saved (see the module)."""
    frame = frame_of(ctx, config)
    widgets.check_page(ctx, frame, [(w, f"{path}.sections[{i}].widgets[{j}]")
                                    for i, section in enumerate(config.sections) for j, w in enumerate(section.widgets)],
                       path=path, before=before.widgets if before is not None else (),
                       before_filters=before.filters if before is not None else None)  # fmt: skip


def needs_of(config: Config) -> Needs:
    """What seeing a dashboard takes (for lists, search and API keys; nothing is asked)."""
    return widgets.needs_of(config.widgets, config.filters)


def stored(row: InsightsDashboard) -> Config:
    """What is stored, as far as it can still be read (a kind of widget from a newer version is left out)."""
    raw = row.config or {}
    sections = []
    for section in raw.get("sections") or []:
        kept = []
        for item in section.get("widgets") or []:
            try:
                kept.append(widgets.read(item))
            except ValidationFailed:
                continue
        sections.append(Section(title=str(section.get("title") or "")[:NAME_MAX], widgets=kept))
    plain = {k: raw[k] for k in ("period", "compare", "filters") if raw.get(k) is not None}
    return Config.model_validate({**plain, "sections": sections})


# --- reading ------------------------------------------------------------------------------------------------------------


def get(db: Session, user: User, dashboard_id: uuid.UUID) -> InsightsDashboard:
    row = db.scalar(
        select(InsightsDashboard).where(
            InsightsDashboard.id == dashboard_id, InsightsDashboard.user_id == user.id
        )
    )
    if row is None:
        raise NotFound("Dashboard not found.")
    return row


def listing(db: Session, user: User) -> list[InsightsDashboard]:
    stmt = select(InsightsDashboard).where(InsightsDashboard.user_id == user.id)
    return list(db.scalars(stmt.order_by(InsightsDashboard.position, InsightsDashboard.created_at)))


def summary(row: InsightsDashboard) -> dict[str, Any]:
    """A dashboard in a list."""
    config = stored(row)
    needs = needs_of(config)
    return {"id": row.id, "name": row.name, "description": row.description, "icon": row.icon, "position": row.position,
            "is_default": row.is_default, "template_key": row.template_key, "version": row.version,
            "widgets": len(config.widgets), "administrative": needs.administrative or bool(needs.permissions),
            "created_at": row.created_at, "updated_at": row.updated_at}  # fmt: skip


def out(ctx: Context, row: InsightsDashboard) -> dict[str, Any]:
    """A dashboard to show or edit: its definition, the names of everything its filters name, and what of that isn't there
    any more. ``titles``: what its widgets are called when they have no title of their own."""
    config = stored(row)
    names, gone = describe(ctx, config.widgets, config.filters)
    return {**summary(row), "config": config.dump(), "labels": names, "missing": gone,
            "titles": {w.id: widgets.title_of(w) for w in config.widgets}, "origin": row.origin}  # fmt: skip


def describe(
    ctx: Context, shown: Iterable[Widget], shared: dict[str, Any] | None
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """``({id: name}, [{widget, field, entity, id}])`` of the filters on a page (widget None: the page's own)."""
    names: dict[str, str] = {}
    gone: list[dict[str, Any]] = []
    with as_person(ctx.db, ctx.user):
        for widget in shown:
            if not (widget.query or widget.preset):
                continue
            ds = datasets.get(str(widgets.asked_or_none(widget).get("dataset")))
            node = filters.both(widget.filters, (widget.query or {}).get("filters"))
            if ds is None or node is None or not ctx.has(ds.permission):
                continue
            names |= refs.labels(ctx, node, ds.filter_fields())
            gone += [{"widget": widget.id, **found} for found in refs.missing(ctx, node, ds.filter_fields())]
        if shared:
            fields = {k: v for ds in datasets.all_datasets() if ctx.has(ds.permission) for k, v in ds.filter_fields().items()}  # fmt: skip
            names |= refs.labels(ctx, shared, fields)
            gone += [{"widget": None, **found} for found in refs.missing(ctx, shared, fields)]
    return names, gone


def data(ctx: Context, row: InsightsDashboard, **asked: Any) -> dict[str, Any]:
    """What its widgets show now (``widget_answers.answers``; for what can be asked differently see :func:`preview`)."""
    return {**_answered(ctx, stored(row), **asked), "dashboard_id": row.id, "version": row.version}


def preview(ctx: Context, raw: Any, **asked: Any) -> dict[str, Any]:
    """What a definition that isn't saved would show. ``ids``: only these widgets. ``period``, ``compare`` (``"none"``:
    not at all) and ``also`` (more conditions) replace or add to the page's for this time. ``fresh``: not from the cache."""
    return {**_answered(ctx, read_config(raw), **asked), "dashboard_id": None, "version": None}


def _answered(
    ctx: Context,
    config: Config,
    *,
    ids: Sequence[str] | None = None,
    period: Period | None = None,
    compare: Literal["none"] | Compare | Period | None = None,
    also: Mapping[str, Any] | None = None,
    fresh: bool = False,
) -> dict[str, Any]:
    frame = frame_of(ctx, config)
    if period is not None:
        frame = frame.changed(period=period)
    if compare is not None:
        frame = frame.changed(compare=None if compare == "none" else compare)
    if also is not None:
        node = widgets.tree(dict(also), "filters")
        widgets.check_frame(
            ctx, Frame(frame.period, None, node), widgets.datasets_of(config.widgets), "filters"
        )
        frame = frame.changed(filters=widgets.together(config.filters, node))
    with as_person(ctx.db, ctx.user):
        span = engine.span_for(ctx, None, frame.period)
    found = widget_answers.answers(ctx, config.widgets, frame, ids=ids, fresh=fresh)
    return {
        "period": span.out(),
        "widgets": found,
        "waiting": [w["id"] for w in found if w["state"] == "waiting"],
    }


def search(db: Session, user: User, terms: str, limit: int = 5) -> list[InsightsDashboard]:
    """Dashboards with these words in their name."""
    stmt = select(InsightsDashboard).where(InsightsDashboard.user_id == user.id)
    for word in terms.split()[:8]:
        stmt = stmt.where(InsightsDashboard.name.icontains(word, autoescape=True))
    return list(db.scalars(stmt.order_by(InsightsDashboard.position).limit(limit)))


# --- changing -----------------------------------------------------------------------------------------------------------


def _name(value: str, field: str = "name") -> str:
    name = " ".join(value.split())
    if not 1 <= len(name) <= NAME_MAX:
        raise ValidationFailed({field: [f"needs 1 to {NAME_MAX} characters"]})
    return name


def _icon(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    icon = value.strip()
    if len(icon) > 40 or not icon.replace("-", "").replace("_", "").isalnum():
        raise ValidationFailed({"icon": ["is the name of an icon"]})
    return icon


def _room(db: Session, user: User) -> int:
    """The place of a new dashboard. Conflict when there are as many as the server allows."""
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())  # so nobody passes the limit twice
    most = settings.settings(db).max_dashboards
    count, last = db.execute(
        select(func.count(), func.max(InsightsDashboard.position)).where(InsightsDashboard.user_id == user.id)
    ).one()
    if count >= most:
        raise Conflict(
            f"You can keep {most} dashboards. Delete one you no longer need.", details={"limit": most}
        )
    return (last if last is not None else -1) + 1


def _told(ctx: Context, row: InsightsDashboard, *, deleted: bool = False) -> None:
    signals.send(
        ctx.db, "dashboard_updated", ctx.user, dashboard_id=row.id, version=row.version, deleted=deleted
    )


def _add(
    ctx: Context,
    *,
    name: str,
    description: str,
    icon: str | None,
    config: Config,
    template_key: str | None = None,
    origin: dict[str, Any] | None = None,
) -> InsightsDashboard:
    position = _room(ctx.db, ctx.user)
    row = InsightsDashboard(user_id=ctx.user_id, name=_name(name), description=description.strip()[:DESCRIPTION_MAX],
                            icon=_icon(icon), config=config.dump(), position=position, template_key=template_key,
                            origin=origin)  # fmt: skip
    ctx.db.add(row)
    ctx.db.flush()
    ctx.db.refresh(row)
    _told(ctx, row)
    return row


def create(
    ctx: Context, *, name: str, description: str = "", icon: str | None = None, config: Any = None
) -> InsightsDashboard:
    read = read_config(config)
    _check(ctx, read)
    return _add(ctx, name=name, description=description, icon=icon, config=read)


def update_dashboard(
    ctx: Context,
    dashboard_id: uuid.UUID,
    *,
    version: int,
    name: str | None = None,
    description: str | None = None,
    icon: str | None = None,
    clear_icon: bool = False,
    config: Any = None,
) -> InsightsDashboard:
    """Change what is given. ``version``: the one it was made from (Conflict when there is a newer one)."""
    db = ctx.db
    row = get(db, ctx.user, dashboard_id)
    db.refresh(row, with_for_update=True)
    if row.version != version:
        raise Conflict(CHANGED, details={"current_version": row.version})
    if name is not None:
        row.name = _name(name)
    if description is not None:
        row.description = description.strip()[:DESCRIPTION_MAX]
    if icon is not None or clear_icon:
        row.icon = _icon(icon)
    if config is not None:
        read = read_config(config)
        _check(ctx, read, stored(row))
        row.config = read.dump()
    row.version += 1
    db.flush()
    db.refresh(row)
    _told(ctx, row)
    return row


def order(ctx: Context, ids: Sequence[uuid.UUID]) -> list[InsightsDashboard]:
    """Put them in this order; ones that aren't named come after them, as they were."""
    rows = {row.id: row for row in listing(ctx.db, ctx.user)}
    if set(ids) - set(rows) or len(set(ids)) != len(ids):
        raise ValidationFailed({"ids": ["name each of your dashboards once"]})
    wanted = [rows[i] for i in ids] + [row for key, row in rows.items() if key not in set(ids)]
    for position, row in enumerate(wanted):
        row.position = position
    ctx.db.flush()
    if wanted:
        _told(ctx, wanted[0])
    return wanted


def set_default(ctx: Context, dashboard_id: uuid.UUID, on: bool = True) -> InsightsDashboard:
    """The one that opens first. There is at most one."""
    row = get(ctx.db, ctx.user, dashboard_id)
    if on:
        ctx.db.execute(
            update(InsightsDashboard)
            .where(InsightsDashboard.user_id == ctx.user_id, InsightsDashboard.id != row.id)
            .values(is_default=False)
        )
    row.is_default = on
    ctx.db.flush()
    ctx.db.refresh(row)
    _told(ctx, row)
    return row


def duplicate(ctx: Context, dashboard_id: uuid.UUID, name: str | None = None) -> InsightsDashboard:
    """A copy to change. Nothing in it is checked again."""
    row = get(ctx.db, ctx.user, dashboard_id)
    called = _name(name) if name else f"{row.name[: NAME_MAX - 7]} (copy)"
    return _add(ctx, name=called, description=row.description, icon=row.icon, config=stored(row),
                template_key=row.template_key, origin=row.origin)  # fmt: skip


def delete(ctx: Context, dashboard_id: uuid.UUID) -> None:
    """Delete a dashboard; it stays in the recycle bin for a while."""
    from sonara.services.vault import recycle

    row = get(ctx.db, ctx.user, dashboard_id)
    recycle.bin_delete(ctx.db, "insights_dashboard", row, actor_id=ctx.user_id)
    _told(ctx, row, deleted=True)
    ctx.db.delete(row)
    ctx.db.flush()


# --- templates and files ------------------------------------------------------------------------------------------------


def templates(ctx: Context) -> list[dict[str, Any]]:
    """The built-in templates for this person (``dashboard_templates.py``): what each shows, and what of it isn't there."""
    found = []
    for item in dashboard_templates.TEMPLATES:
        made = dashboard_templates.build(ctx, item)
        if made.forbidden and not made.widgets:
            continue  # nothing in it is for this person
        found.append({"key": item.key, "name": item.name, "description": item.description, "icon": item.icon,
                      "available": bool(made.widgets), "widgets": [w["title"] for w in made.widgets],
                      "left_out": made.left_out})  # fmt: skip
    return found


def from_template(
    ctx: Context, key: str, name: str | None = None
) -> tuple[InsightsDashboard, list[dict[str, str]]]:
    """A new dashboard from a built-in template, and what had to be left out (``[{title, reason}]``)."""
    item = dashboard_templates.get(key)
    if item is None:
        raise NotFound("Template not found.")
    made = dashboard_templates.build(ctx, item)
    if not made.widgets:
        if made.forbidden:
            raise Forbidden("You don't have permission to see what this dashboard shows.")
        raise Conflict(
            made.left_out[0]["reason"] if made.left_out else "There is nothing in this template yet."
        )
    config = read_config(made.config)
    row = _add(ctx, name=name or item.name, description=item.description, icon=item.icon, config=config,
               template_key=item.key)  # fmt: skip
    return row, made.left_out


def export_file(ctx: Context, dashboard_id: uuid.UUID) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The dashboard as a file for another person or server, and what stays here (``portable.pack``)."""
    row = get(ctx.db, ctx.user, dashboard_id)
    packed = portable.pack(ctx, stored(row).dump())
    made = {"format": portable.FORMAT, "format_version": portable.FORMAT_VERSION, "kind": "dashboard", "name": row.name,
            "description": row.description, "icon": row.icon, "config": packed.config, "entities": packed.entities,
            "min_sonara": __version__}  # fmt: skip
    return made, packed.left_out


def import_file(
    ctx: Context,
    raw: Any,
    *,
    name: str | None = None,
    preview: bool = False,
    origin: dict[str, Any] | None = None,
) -> tuple[InsightsDashboard | None, dict[str, Any]]:
    """A dashboard from a file. The second part says what to look at: ``unmatched`` (things that aren't in this library, or
    that stayed where the file was made) and ``problems`` (widgets that can't show anything here, with the reason).
    ``preview``: only that, nothing is made."""
    file = portable.read_file(raw, "dashboard")
    unpacked = portable.unpack(ctx, file.config, file.entities)
    config = read_config(unpacked.config, "file.config")
    review = {"name": name or file.name, "widgets": len(config.widgets), "unmatched": unpacked.unmatched,
              "problems": widgets.problems(ctx, config.widgets, frame_of(ctx, config))}  # fmt: skip
    if preview:
        return None, review
    row = _add(ctx, name=name or file.name, description=file.description, icon=file.icon, config=config,
               origin=origin or {"from": "file"})  # fmt: skip
    return row, review
