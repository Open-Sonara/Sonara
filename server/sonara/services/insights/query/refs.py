"""Names for the ids in queries and results, and whether those things are still there.

A saved filter, dashboard or report holds ids of artists, albums, genres, playlists, devices… without a foreign key.
:func:`missing` looks them up when a definition is read (the ones that are gone are flagged, "no longer in your
library", and match nothing) and :func:`require` when one is saved. Both look as the person would: something they may not see
counts as missing, and the answer doesn't tell the two apart.

Add a kind of thing with :func:`register`::

    @refs.register("location", "Storage location", permission="storage.manage")
    def _locations(db: Session, user: User, ids: list[uuid.UUID]) -> dict[str, Label]: ...
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import Text, cast, or_, select
from sqlalchemy.orm import Session, aliased

from sonara.core.errors import ValidationFailed
from sonara.models import (
    Album,
    Artist,
    Collection,
    Composition,
    Device,
    Genre,
    MigrationSource,
    Playlist,
    TimeMachineDay,
    Track,
    TrackArtist,
    User,
)
from sonara.services.insights.query import filters
from sonara.services.insights.query.datasets import Field, Label

if TYPE_CHECKING:
    from sonara.services.insights.query.context import Context

__all__ = ["GONE", "Entity", "describe", "entity", "labels", "missing", "register", "require"]

GONE = "no longer in your library"
BATCH = 500
Finder = Callable[[Session, User, Sequence[uuid.UUID]], Mapping[str, Label]]


@dataclass(frozen=True)
class Entity:
    key: str
    label: str
    find: Finder
    permission: str | None = None


_entities: dict[str, Entity] = {}


def register(key: str, label: str, *, permission: str | None = None) -> Callable[[Finder], Finder]:
    """Decorator: how to name things of this kind. The function gives a label for every id the person may see (under their
    library restrictions, which the engine has applied to the session) and leaves the others out."""

    def decorate(fn: Finder) -> Finder:
        _entities[key] = Entity(key, label, fn, permission)
        return fn

    return decorate


def entity(key: str) -> Entity:
    try:
        return _entities[key]
    except KeyError:
        raise ValueError(f"unknown kind of thing {key!r}") from None


def describe(ctx: Context, kind: str, ids: Iterable[str]) -> dict[str, Label]:
    """Labels of these ids; those that are gone or that the person may not see are left out."""
    found = entity(kind)
    if found.permission is not None and not ctx.has(found.permission):
        return {}
    wanted: list[uuid.UUID] = []
    for value in dict.fromkeys(ids):
        try:
            wanted.append(uuid.UUID(value))
        except ValueError:
            continue
    out: dict[str, Label] = {}
    for start in range(0, len(wanted), BATCH):
        out.update(found.find(ctx.db, ctx.user, wanted[start : start + BATCH]))
    return out


def _named(node: dict[str, Any] | None, fields: Mapping[str, Field]) -> dict[str, dict[str, str]]:
    """The ids in a filter tree: ``{entity: {id: field}}``."""
    by_entity: dict[str, dict[str, str]] = {}
    for leaf in filters.leaves(node):
        spec = fields.get(str(leaf["field"]))
        if spec is None or spec.entity is None or "value" not in leaf:
            continue
        values = leaf["value"] if isinstance(leaf["value"], list) else [leaf["value"]]
        for value in values:
            by_entity.setdefault(spec.entity, {}).setdefault(str(value), spec.key)
    return by_entity


def labels(ctx: Context, node: dict[str, Any] | None, fields: Mapping[str, Field]) -> dict[str, str]:
    """``{id: name}`` of everything a filter tree names that this person may see, so a page can show it in words."""
    found: dict[str, str] = {}
    for kind, ids in _named(node, fields).items():
        found.update({ident: label.label for ident, label in describe(ctx, kind, ids).items()})
    return found


def missing(ctx: Context, node: dict[str, Any] | None, fields: Mapping[str, Field]) -> list[dict[str, str]]:
    """The ids in a filter tree that lead nowhere any more: ``[{field, entity, id}]``."""
    out: list[dict[str, str]] = []
    for kind, ids in _named(node, fields).items():
        known = describe(ctx, kind, ids)
        out += [
            {"field": name, "entity": kind, "id": ident} for ident, name in ids.items() if ident not in known
        ]
    return out


def require(
    ctx: Context, node: dict[str, Any] | None, fields: Mapping[str, Field], *, path: str = "filters"
) -> None:
    """Refuse a definition that names something that isn't there (when it is saved)."""
    gone = missing(ctx, node, fields)
    if gone:
        first = gone[0]
        name = entity(first["entity"]).label
        raise ValidationFailed({path: [f"{name} {first['id']} is {GONE}"]})


# --- what Sonara knows ------------------------------------------------------------------------------------------------


def _image(artwork_id: uuid.UUID | None) -> str | None:
    from sonara.schemas.library import artwork_url

    return artwork_url(artwork_id)


@register("track", "Track")
def _tracks(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    artwork = aliased(Album)
    rows = db.execute(
        select(Track.id, Track.title, artwork.artwork_id)
        .outerjoin(artwork, artwork.id == Track.album_id)
        .where(Track.id.in_(ids))
    ).all()
    names: dict[uuid.UUID, list[str]] = {}
    for track_id, name in db.execute(
        select(TrackArtist.track_id, Artist.name)
        .join(Artist, Artist.id == TrackArtist.artist_id)
        .where(TrackArtist.track_id.in_([r.id for r in rows]), TrackArtist.role.in_(("primary", "featured")))
        .order_by(TrackArtist.track_id, TrackArtist.position)
    ):
        names.setdefault(track_id, []).append(name)
    return {str(i): Label(title, _image(art), ", ".join(names.get(i, [])) or None) for i, title, art in rows}


@register("album", "Album")
def _albums(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    rows = db.execute(
        select(Album.id, Album.title, Album.artwork_id, Artist.name)
        .outerjoin(Artist, Artist.id == Album.album_artist_id)
        .where(Album.id.in_(ids))
    )
    return {str(i): Label(title, _image(art), artist) for i, title, art, artist in rows}


@register("artist", "Artist")
def _artists(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    rows = db.execute(select(Artist.id, Artist.name, Artist.artwork_id).where(Artist.id.in_(ids)))
    return {str(i): Label(name, _image(art)) for i, name, art in rows}


@register("genre", "Genre")
def _genres(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    return {
        str(i): Label(name) for i, name in db.execute(select(Genre.id, Genre.name).where(Genre.id.in_(ids)))
    }


@register("work", "Song")
def _works(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    rows = db.execute(
        select(Composition.id, Composition.title, Composition.original_artist_name).where(
            Composition.id.in_(ids)
        )
    )
    return {str(i): Label(title, None, artist) for i, title, artist in rows}


@register("playlist", "Playlist")
def _playlists(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    from sonara.services import playlists

    rows = db.execute(
        select(Playlist.id, Playlist.name, Playlist.artwork_id).where(
            Playlist.id.in_(ids), playlists.visible_clause(user)
        )
    )
    return {str(i): Label(name, _image(art)) for i, name, art in rows}


@register("collection", "Collection")
def _collections(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    from sonara.services.collections import access

    rows = db.execute(
        select(Collection.id, Collection.name, Collection.artwork_id).where(
            Collection.id.in_(ids), access.visible(user)
        )
    )
    return {str(i): Label(name, _image(art)) for i, name, art in rows}


@register("device", "Device")
def _devices(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    rows = db.execute(select(Device.id, Device.name).where(Device.id.in_(ids), Device.user_id == user.id))
    return {str(i): Label(name) for i, name in rows}


@register("import_source", "Import")
def _import_sources(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    """Where the person's own listening was imported from: their imports, and ones somebody else ran for them."""
    used = select(TimeMachineDay.source_key).where(
        TimeMachineDay.user_id == user.id, TimeMachineDay.source_key != "native"
    )
    rows = db.execute(
        select(MigrationSource.id, MigrationSource.name).where(
            MigrationSource.id.in_(ids),
            or_(MigrationSource.owner_id == user.id, cast(MigrationSource.id, Text).in_(used)),
        )
    )
    return {str(i): Label(name) for i, name in rows}
