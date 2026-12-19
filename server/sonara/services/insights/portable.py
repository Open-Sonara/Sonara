"""Dashboards and reports as files that make sense on another server (decisions §14.1).

What names something in the library by id leaves with its name instead (``entities``) and is looked up by that name where
it arrives. Ids of people, devices, playlists, collections, imports and storage locations never leave, nor do the names
somebody gave their devices and the groups of them: their
condition stays, so nobody sees wider numbers than the widget says, but it stands for nothing until it is chosen again.

::

    {"format": "sonara-insights", "format_version": 1, "kind": "dashboard", "name": "…", "description": "…", "icon": null,
     "config": {"sections": [{"title": "", "widgets": [{…, "filters": {"field": "artist", "op": "eq", "value": "@1"}}]}]},
     "entities": {"@1": {"kind": "artist", "name": "Alpha", "by": null, "mbid": null}}}

:func:`pack` makes the portable form of a definition, :func:`unpack` the one for this server: what it couldn't match is
listed, and points to an id that exists nowhere, so it shows as "no longer in your library" and matches nothing. The
files of templates (``services/templates.py``) hold the same.
"""

from __future__ import annotations

import copy
import re
import uuid
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select

from sonara.core.errors import SonaraError, ValidationFailed
from sonara.core.text import storable
from sonara.models import Album, Artist, Composition, Genre, Track, TrackArtist
from sonara.services.insights import widgets
from sonara.services.insights.query import datasets, engine, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Field as FilterField
from sonara.services.insights.query.schema import Period, parse
from sonara.services.insights.scope import as_person
from sonara.services.library.text import fold

__all__ = [
    "FORMAT",
    "KINDS",
    "MAX_FILE",
    "Packed",
    "PortableFile",
    "Unpacked",
    "filename",
    "pack",
    "read_file",
    "unnamed",
    "unpack",
]

FORMAT = "sonara-insights"
FORMAT_VERSION = 1
KINDS = ("dashboard", "report")
MAX_FILE = 512 * 1024
MAX_ENTITIES = 500
NAMED = ("artist", "album", "genre", "track", "work")  # what can be found by its name somewhere else
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_NOWHERE = uuid.UUID(
    "5f0c3f5e-58a1-4a06-9b3d-1a5a9a3f0058"
)  # ids of things that weren't found are made from this


def _stays(field: Any, value: Any) -> bool:
    """Whether a condition's value is an id, or the person's own words for a device (``l:<name>``) or a group of them."""
    if not isinstance(value, str):
        return False
    return (_UUID.search(value) is not None or field in ("device_group", "group")
            or (field in ("client", "device") and value.startswith("l:")))  # fmt: skip


class Entity(BaseModel):
    """What a portable definition names. ``kind`` None or ``name`` None: something that stays where it was."""

    model_config = ConfigDict(extra="forbid")

    kind: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, max_length=500)
    by: str | None = Field(default=None, max_length=500)
    mbid: str | None = Field(default=None, max_length=36)


class PortableFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: str = Field(pattern=f"^{FORMAT}$")
    format_version: int = Field(ge=1, le=FORMAT_VERSION)
    kind: str = Field(pattern="^(dashboard|report)$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    icon: str | None = Field(default=None, max_length=40)
    config: dict[str, Any]
    entities: dict[str, Entity] = Field(default_factory=dict, max_length=MAX_ENTITIES)
    schedule: dict[str, Any] | None = None
    min_sonara: str | None = Field(default=None, max_length=32)

    @model_validator(mode="before")
    @classmethod
    def _storable(cls, value: Any) -> Any:
        return storable(value)


def read_file(raw: Any, kind: str | None = None) -> PortableFile:
    """A file somebody chose. ValidationFailed says what is wrong with it."""
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise ValidationFailed({"file": ["isn't a dashboard or a report of Sonara Insights"]})
    if isinstance(raw.get("format_version"), int) and raw["format_version"] > FORMAT_VERSION:
        raise ValidationFailed({"file": ["was made by a newer version of Sonara"]})
    found = parse(PortableFile, raw, "file")
    if kind is not None and found.kind != kind:
        raise ValidationFailed({"file": [f"is a {found.kind}, not a {kind}"]})
    return found


def filename(name: str, kind: str) -> str:
    """``my-dashboard.sonara-dashboard.json``"""
    plain = re.sub(r"[^a-z0-9]+", "-", fold(name)).strip("-")[:60] or kind
    return f"{plain}.sonara-{kind}.json"


# --- walking a definition -----------------------------------------------------------------------------------------------


def _widgets(config: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """Every widget that is built like one. A file can have anything in their place: what reads the definition afterwards
    (``read_config``) says what is wrong with it."""
    sections = config.get("sections")
    for holder in [*(sections if isinstance(sections, list) else []), config]:
        found = holder.get("widgets") if isinstance(holder, Mapping) else None
        yield from (w for w in found if isinstance(w, dict)) if isinstance(found, list) else ()


def _question(widget: Mapping[str, Any]) -> Mapping[str, Any]:
    question = widget.get("query")
    return question if isinstance(question, Mapping) else {}


def _fields(widget: Mapping[str, Any]) -> dict[str, FilterField]:
    """The filter fields of a widget's data (none: its data isn't there)."""
    key = _question(widget).get("dataset")
    if widget.get("preset") is not None and (found := widgets.get(str(widget["preset"]))) is not None:
        key = found.query.get("dataset")
    ds = datasets.get(str(key))
    return ds.filter_fields() if ds is not None else {}


def _all_fields() -> dict[str, FilterField]:
    found: dict[str, FilterField] = {}
    for ds in datasets.all_datasets():
        for key, spec in ds.filter_fields().items():
            found.setdefault(key, spec)
    return found


def _leaves(node: Any) -> Iterator[dict[str, Any]]:
    """Every condition, to be changed in place."""
    if not isinstance(node, dict):
        return
    if "field" in node:
        yield node
        return
    for content in node.values():
        for child in content if isinstance(content, list) else [content]:
            yield from _leaves(child)


def _trees(
    config: dict[str, Any],
) -> Iterator[tuple[dict[str, Any] | None, dict[str, Any], dict[str, FilterField]]]:
    """``(widget, condition, fields)`` of every condition in a definition (widget None: the page's own filter)."""
    for leaf in _leaves(config.get("filters")):
        yield None, leaf, _all_fields()
    for widget in _widgets(config):
        fields = _fields(widget)
        for node in (widget.get("filters"), _question(widget).get("filters")):
            for leaf in _leaves(node):
                yield widget, leaf, fields


def _called(widget: Mapping[str, Any] | None) -> dict[str, Any]:
    if widget is None:
        return {"widget": None, "title": None}
    title = str(widget.get("title") or "").strip()
    try:
        title = title or widgets.title_of(widgets.read(dict(widget)))
    except SonaraError:
        title = title or str(widget.get("type"))
    return {"widget": widget.get("id"), "title": title}


# --- leaving ------------------------------------------------------------------------------------------------------------


@dataclass
class Packed:
    """``left_out``: what stays here, ``[{widget, title, field, kind}]``. ``named``: what the entities with a name are in this
    library, ``{token: (kind, id)}``; it isn't part of the file."""

    config: dict[str, Any]
    entities: dict[str, dict[str, Any]] = field(default_factory=dict)
    named: dict[str, tuple[str, str]] = field(default_factory=dict)
    left_out: list[dict[str, Any]] = field(default_factory=list)


def unnamed(kind: str | None) -> dict[str, Any]:
    """What a file says about something that stays where it was made."""
    return {"kind": kind, "name": None, "by": None, "mbid": None}


def pack(ctx: Context, config: Mapping[str, Any]) -> Packed:
    """The portable form of a dashboard's or report's definition."""
    out = Packed(copy.deepcopy(dict(config)))
    wanted: dict[str, set[str]] = {}
    found: list[tuple[dict[str, Any] | None, dict[str, Any], str | None, FilterField | None]] = []
    for widget, leaf, fields in _trees(out.config):
        spec = fields.get(str(leaf.get("field")))
        values = leaf.get("value") if isinstance(leaf.get("value"), list) else [leaf.get("value")]
        ids = [str(v) for v in values or [] if _stays(leaf.get("field"), v)]
        if not ids:
            continue
        kind = spec.entity if spec is not None else None
        found.append((widget, leaf, kind, spec))
        if kind in NAMED:
            wanted.setdefault(kind, set()).update(ids)
    names: dict[str, dict[str, Any]] = {}
    with as_person(ctx.db, ctx.user):
        for kind, ids_of in wanted.items():
            mbids = _mbids(ctx, kind, ids_of)
            for ident, label in refs.describe(ctx, kind, sorted(ids_of)).items():
                names[ident] = {"kind": kind, "name": label.label[:500], "by": (label.detail or "")[:500] or None,
                                "mbid": mbids.get(ident)}  # fmt: skip
        _pack_periods(ctx, out)
    tokens: dict[str, str] = {}

    def token(value: Any, kind: str | None, widget: dict[str, Any] | None, leaf: dict[str, Any]) -> Any:
        if not _stays(leaf.get("field"), value):
            return value
        if value not in tokens:
            tokens[value] = f"@{len(tokens) + 1}"
            known = names.get(value) if kind in NAMED else None
            out.entities[tokens[value]] = known or unnamed(kind)
            if known is not None:
                out.named[tokens[value]] = (known["kind"], value)
        if names.get(value) is None:
            entry = {**_called(widget), "field": leaf["field"], "kind": kind}
            if entry not in out.left_out:
                out.left_out.append(entry)
        return tokens[value]

    for widget, leaf, kind, _ in found:
        value = leaf["value"]
        leaf["value"] = (
            [token(v, kind, widget, leaf) for v in value]
            if isinstance(value, list)
            else token(value, kind, widget, leaf)
        )
    return out


def _pack_periods(ctx: Context, out: Packed) -> None:
    """A period that is one of the person's own (an era) becomes its dates."""

    def plain(holder: dict[str, Any], key: str, widget: dict[str, Any] | None) -> None:
        value = holder.get(key)
        if not isinstance(value, dict) or not _UUID.search(str(value.get("spec") or "")):
            return
        try:
            span = engine.span_for(ctx, None, parse(Period, value))
            holder[key] = {"from": span.first.isoformat(), "to": span.last.isoformat()}
        except SonaraError:
            del holder[key]
            out.left_out.append({**_called(widget), "field": key, "kind": "period"})

    for key in ("period", "compare"):
        plain(out.config, key, None)
        for widget in _widgets(out.config):
            plain(widget, key, widget)


def _mbids(ctx: Context, kind: str, ids: set[str]) -> dict[str, str]:
    column = {"artist": (Artist.id, Artist.musicbrainz_id), "track": (Track.id, Track.musicbrainz_recording_id),
              "album": (Album.id, Album.musicbrainz_release_id), "work": (Composition.id, Composition.musicbrainz_work_id)}.get(kind)  # fmt: skip
    if column is None:
        return {}
    good = [uuid.UUID(i) for i in ids if _is_uuid(i)]
    rows = ctx.db.execute(select(*column).where(column[0].in_(good)))
    return {str(i): str(mbid) for i, mbid in rows if mbid is not None}


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


# --- arriving -----------------------------------------------------------------------------------------------------------


@dataclass
class Unpacked:
    """``unmatched``: what isn't here, or can't be told apart, ``[{widget, title, field, kind, name, reason}]`` with reason
    ``private`` (it stayed where it was made), ``missing`` or ``several``."""

    config: dict[str, Any]
    unmatched: list[dict[str, Any]] = field(default_factory=list)


def unpack(ctx: Context, config: Mapping[str, Any], entities: Mapping[str, Any]) -> Unpacked:
    """A portable definition for this server and this person."""
    out = Unpacked(copy.deepcopy(dict(config)))
    ids: dict[str, str] = {}
    reasons: dict[str, str] = {}
    known = {key: parse(Entity, raw, f"entities.{key}") for key, raw in entities.items()}
    with as_person(ctx.db, ctx.user):
        for key, item in known.items():
            match, reason = _find(ctx, item)
            if match is None:
                reasons[key] = reason
                match = uuid.uuid5(
                    _NOWHERE, f"{item.kind}:{item.name}:{item.by}:{key if item.name is None else ''}"
                )
            ids[key] = str(match)

    def arrived(value: Any, widget: dict[str, Any] | None, leaf: dict[str, Any]) -> Any:
        if not isinstance(value, str):
            return value
        if value not in ids:
            if not value.startswith("@") and not _UUID.search(value):
                return value
            # an id in a file, or a token nothing is said about: nobody knows what it was
            entry = {
                **_called(widget),
                "field": leaf.get("field"),
                "kind": None,
                "name": None,
                "reason": "private",
            }
            if entry not in out.unmatched:
                out.unmatched.append(entry)
            return str(uuid.uuid5(_NOWHERE, value))
        if value in reasons:
            item = known[value]
            entry = {**_called(widget), "field": leaf.get("field"), "kind": item.kind, "name": item.name,
                     "reason": reasons[value]}  # fmt: skip
            if entry not in out.unmatched:
                out.unmatched.append(entry)
        return ids[value]

    for widget, leaf, _ in _trees(out.config):
        value = leaf.get("value")
        leaf["value"] = [arrived(v, widget, leaf) for v in value] if isinstance(value, list) else arrived(value, widget, leaf)  # fmt: skip
        if leaf["value"] is None:
            del leaf["value"]
    return out


def _find(ctx: Context, item: Entity) -> tuple[uuid.UUID | None, str]:
    """The thing with this name here. By its MusicBrainz id first; by name only when exactly one fits."""
    if item.name is None or item.kind not in NAMED:
        return None, "private"
    db = ctx.db
    name = fold(item.name)
    by = fold(item.by) if item.by else None
    mbid = uuid.UUID(item.mbid) if item.mbid and _is_uuid(item.mbid) else None
    model: Any
    if item.kind == "artist":
        model, exact = Artist, Artist.musicbrainz_id
        named = select(Artist.id).where(Artist.name_normalized == name)
    elif item.kind == "album":
        model, exact = Album, Album.musicbrainz_release_id
        named = select(Album.id).where(Album.title_normalized == name)
        if by:
            named = named.join(Artist, Artist.id == Album.album_artist_id).where(Artist.name_normalized == by)
    elif item.kind == "work":
        from sonara.services.versions.detect import title_key

        model, exact = Composition, Composition.musicbrainz_work_id
        named = select(Composition.id).where(Composition.title_normalized == title_key(item.name))
        if item.by:
            named = named.where(Composition.original_artist_name.icontains(item.by, autoescape=True))
    elif item.kind == "track":
        model, exact = Track, Track.musicbrainz_recording_id
        named = select(Track.id).where(Track.title_normalized == name)
        if item.by:
            first = fold(item.by.split(", ")[0])
            named = named.where(Track.id.in_(
                select(TrackArtist.track_id).join(Artist, Artist.id == TrackArtist.artist_id)
                .where(Artist.name_normalized.in_([by, first]))
            ))  # fmt: skip
    else:
        named = select(Genre.id).where(func.lower(Genre.name) == item.name.strip().lower())
        mbid = None
    if mbid is not None:
        by_id = list(db.scalars(select(model.id).where(exact == mbid).limit(2)))
        if len(by_id) == 1:
            return by_id[0], ""
    found = list(db.scalars(named.limit(2)))
    return (found[0], "") if len(found) == 1 else (None, "several" if found else "missing")
