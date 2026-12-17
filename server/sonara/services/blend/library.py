"""Collections linked to a Blend (decisions §11.1; builder BL).

**Whose they are.** A linked collection is an ordinary Sonara Collection of the Blend's owner. It is made only when
someone asks for it (:func:`create`), or the owner links one of their own (:func:`link`). Whoever becomes the owner gets
the collections that were made for the Blend (:func:`on_owner_changed`); a collection the old owner linked stays theirs.
Deleting the Blend, or unlinking, keeps the collection with its owner.

**Who sees them.** Everyone in the Blend reads a linked collection through the Blend (:func:`page`: each person sees only
the recordings they may). On top of that it is shared in Collections with the participants (:func:`sync_shares`), always
in one go for the whole Blend and with its row locked. Its owner can read that list of shares, so some people aren't in it:
anonymous participants, people whose library is restricted (Collections shows titles they mustn't see) and people without
``collections.use``. While the Blend's owner is anonymous nothing is shared: a shared collection names its owner. Like
every shared collection, people with ``collections.manage`` can open it.

**What's in them.** Shared favorites, discoveries and the archive fill themselves from the Blend's signals while the
Blend's ``library`` settings say so; what has no lasting name (a recording known only by its title) is left out. Filling
only writes the rows, a Collections job does the rest. What someone took out of a collection by hand isn't put back.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, tuple_, union_all
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Blend,
    BlendCollection,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendLedgerEntry,
    BlendMember,
    BlendSnapshot,
    BlendSuggestion,
    Collection,
    CollectionRequirement,
    Genre,
    User,
)
from sonara.models.blend import COLLECTION_ROLES
from sonara.services import restrictions
from sonara.services.blend import access, config, items, signals, tick
from sonara.services.blend.items import EntryRow
from sonara.services.blend.naming import People
from sonara.services.blend.registry import Label
from sonara.services.collections import access as collection_access
from sonara.services.collections import requirements, sharing
from sonara.services.collections import service as collections
from sonara.services.collections.base import require_enabled
from sonara.services.collections.base import settings as collection_settings
from sonara.services.timemachine import keys

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_LINKS",
    "ROLES",
    "Linked",
    "add",
    "create",
    "filled",
    "known",
    "link",
    "linked",
    "links",
    "on_owner_changed",
    "owner_of",
    "page",
    "remove",
    "save",
    "sync_shares",
    "take_back",
    "unlink",
    "visible",
]

MAX_LINKS = 30  # collections one Blend can be linked to
BACKFILL = 2000  # recordings a new collection starts with at most
SOURCE = "blend"  # who added a requirement, and where a collection comes from
ROLES: dict[str, Label] = {
    "shared_favorites": Label("Shared favorites", "Tracks everyone in the Blend likes."),
    "discoveries": Label("Discoveries", "Music the Blend found that's new to someone in it."),
    "watchlist": Label("Watchlist", "Music people in the Blend want that isn't in the library yet."),
    "albums": Label("Album", "An album you want to have completely."),
    "artists": Label("Artist", "An artist whose releases you want to have."),
    "genre": Label("Genre", "Everything in the library in one genre."),
    "archive": Label("Archive", "Every track that was ever in the Blend's playlist."),
    "curated": Label("Curated", "Tracks you pick together."),
}
assert tuple(ROLES) == COLLECTION_ROLES
ONCE = ("shared_favorites", "discoveries", "watchlist", "archive")  # at most one of each
HAND_FILLED = (*ONCE, "curated")  # their members are added one by one
FILLS = {
    "shared_favorites": "fill_shared_favorites",
    "discoveries": "fill_discoveries",
    "archive": "fill_archive",
}
SHARED_WITH = "shared_with"  # blend_collections.settings: who the Blend shared it with (account ids)
FULL = "full"  # blend_collections.settings: something didn't fit anymore
FILLED_AT = "filled_at"  # blend_collections.settings of the archive: when it last took over a playlist


@dataclass(frozen=True)
class Linked:
    """A collection and what the Blend uses it for."""

    row: BlendCollection
    collection: Collection

    @property
    def role(self) -> str:
        return self.row.role

    @property
    def full(self) -> bool:
        return bool((self.row.settings or {}).get(FULL))

    @property
    def shared_with(self) -> set[uuid.UUID]:
        return {uuid.UUID(str(v)) for v in (self.row.settings or {}).get(SHARED_WITH) or []}


def owner_of(db: Session, blend: Blend) -> tuple[BlendMember, User] | None:
    """The Blend's owner, when their account is there."""
    found = db.execute(
        select(BlendMember, User)
        .join(User, User.id == BlendMember.user_id)
        .where(BlendMember.blend_id == blend.id, BlendMember.role == "owner", BlendMember.status == "active")
    ).first()
    return (found[0], found[1]) if found is not None else None


def links(db: Session, blend_id: uuid.UUID, *, role: str | None = None) -> list[Linked]:
    """The Blend's collections in the order they were linked."""
    query = (
        select(BlendCollection, Collection)
        .join(Collection, Collection.id == BlendCollection.collection_id)
        .where(BlendCollection.blend_id == blend_id)
        .order_by(BlendCollection.created_at, BlendCollection.collection_id)
    )
    if role is not None:
        query = query.where(BlendCollection.role == role)
    return [Linked(row, collection) for row, collection in db.execute(query).all()]


def linked(db: Session, blend: Blend, collection_id: uuid.UUID) -> Linked:
    """One of them (NotFound when the Blend has no such collection)."""
    for found in links(db, blend.id):
        if found.collection.id == collection_id:
            return found
    raise NotFound("This Blend has no such collection.")


def visible(db: Session, found: Sequence[Linked]) -> list[Linked]:
    """Without collections about an album or artist this session may not see (their name says which)."""
    albums = {a for f in found if (a := f.collection.album_id) is not None}
    artists = {a for f in found if (a := f.collection.artist_id) is not None}
    if albums:
        albums -= set(db.scalars(select(Album.id).where(Album.id.in_(albums))))
    if artists:
        artists -= set(db.scalars(select(Artist.id).where(Artist.id.in_(artists))))
    return [f for f in found if f.collection.album_id not in albums and f.collection.artist_id not in artists]


# --- linking ----------------------------------------------------------------------------------------------------------


def _check_room(db: Session, blend: Blend, role: str) -> None:
    if role not in ROLES:
        raise ValidationFailed({"role": [f"one of {', '.join(ROLES)}"]})
    there = links(db, blend.id)
    if role in ONCE and any(f.role == role for f in there):
        raise Conflict(f"This Blend has a collection for that already ({ROLES[role].label}).",
                       details={"role": role})  # fmt: skip
    if len(there) >= MAX_LINKS:
        raise Conflict(f"A Blend can have at most {MAX_LINKS} collections.", details={"limit": MAX_LINKS})


def _missing(kind: str, given: uuid.UUID | None) -> SonaraError:
    if given is not None:
        return NotFound(f"{kind.capitalize()} not found.")
    return ValidationFailed({f"{kind}_id": [f"Choose {'an' if kind[0] == 'a' else 'a'} {kind}."]})


def _subject(
    db: Session,
    role: str,
    album_id: uuid.UUID | None,
    artist_id: uuid.UUID | None,
    genre_id: uuid.UUID | None,
) -> tuple[str, dict[str, Any], str | None]:
    """The Collections kind and definition for a role, and the name of what it's about (as this session may see it)."""
    if role == "albums":
        album = db.scalar(select(Album).where(Album.id == album_id))
        if album is None:
            raise _missing("album", album_id)
        return "release", {"album_id": str(album.id)}, album.title
    if role == "artists":
        artist = db.scalar(select(Artist).where(Artist.id == artist_id))
        if artist is None:
            raise _missing("artist", artist_id)
        return "artist", {"artist_id": str(artist.id)}, artist.name
    if role == "genre":
        genre = db.scalar(select(Genre).where(Genre.id == genre_id))
        if genre is None:
            raise _missing("genre", genre_id)
        rules = {"match": "all", "rules": [{"field": "genre", "op": "eq", "value": str(genre.id)}]}
        return "dynamic", {"rules": rules}, genre.name
    return "recording_set", {}, None


def create(
    db: Session,
    blend: Blend,
    role: str,
    *,
    actor: User,
    name: str | None = None,
    album_id: uuid.UUID | None = None,
    artist_id: uuid.UUID | None = None,
    genre_id: uuid.UUID | None = None,
) -> Linked:
    """Make a collection for the Blend (its row is locked; the caller checked ``curate``). It belongs to the Blend's
    owner, with monitoring and acquisition off, and starts with what the Blend has for it already."""
    require_enabled(db)
    _check_room(db, blend, role)
    found = owner_of(db, blend)
    if found is None:
        raise Conflict("This Blend has no owner at the moment. Try again in a few minutes.")
    owner = found[1]
    if not owner.has_permission("collections.use"):
        raise Conflict("This Blend's owner can't use Collections, so the Blend can't have any.",
                       details={"reason": "owner_permission"})  # fmt: skip
    kind, definition, about = _subject(db, role, album_id, artist_id, genre_id)
    title = (name or "").strip() or f"{blend.name}: {about or ROLES[role].label.lower()}"
    collection = collections.create(db, owner, kind=kind, name=title[:200], description=ROLES[role].description,
                                    definition=definition, origin=SOURCE)  # fmt: skip
    return _store(db, blend, collection, role, actor)


def link(db: Session, blend: Blend, role: str, collection_id: uuid.UUID, *, actor: User) -> Linked:
    """Use one of the owner's own collections for the Blend (only they can: it's shared with everyone in the Blend)."""
    require_enabled(db)
    _check_room(db, blend, role)
    found = owner_of(db, blend)
    if found is None or found[1].id != actor.id:
        raise Forbidden("Only the Blend's owner can link a collection of theirs.", details={"need": "owner"})
    collection, _level = collection_access.get_collection(db, actor, collection_id)
    if collection.owner_id != actor.id:
        raise Forbidden("You can only link a collection of your own.", details={"field": "collection_id"})
    if collection.state == "archived":
        raise Conflict("Restore the collection before linking it.", details={"state": "archived"})
    if role in HAND_FILLED and collection.kind not in ("recording_set", "custom"):
        raise ValidationFailed({"collection_id": ["Choose a collection you add tracks to yourself."]})
    if db.get(BlendCollection, (blend.id, collection.id)) is not None:
        raise Conflict("This Blend uses that collection already.", details={"field": "collection_id"})
    return _store(db, blend, collection, role, actor)


def _store(db: Session, blend: Blend, collection: Collection, role: str, actor: User) -> Linked:
    row = BlendCollection(blend_id=blend.id, collection_id=collection.id, role=role, settings={})
    db.add(row)
    db.flush()
    made = Linked(row, collection)
    _backfill(db, blend, made)
    _changed(db, blend, actor)
    return made


def _changed(db: Session, blend: Blend, actor: User) -> None:
    sync_shares(db, blend)
    signals.send(db, blend, "updated", actor_id=actor.id, fields=("collections",))


def unlink(db: Session, blend: Blend, collection_id: uuid.UUID, *, actor: User) -> Collection:
    """The Blend doesn't use the collection anymore: it stays with its owner, and the shares the Blend gave end."""
    found = linked(db, blend, collection_id)
    take_back(db, found)
    db.delete(found.row)
    db.flush()
    _changed(db, blend, actor)
    return found.collection


# --- who it's shared with ---------------------------------------------------------------------------------------------


def _set(found: Linked, name: str, value: Any) -> None:
    found.row.settings = {**(found.row.settings or {}), name: value}


def take_back(db: Session, found: Linked) -> None:
    """End the shares the Blend gave for one of its collections."""
    sharing.share_with_group(db, found.collection, {}, found.shared_with)
    _set(found, SHARED_WITH, [])
    db.flush()


def _group(db: Session, blend: Blend, owner_id: uuid.UUID) -> dict[uuid.UUID, bool]:
    """Who the Blend's collections are shared with, and whether they may curate (see the module)."""
    choices = config.load(blend).permissions
    people = {m.user_id: m for m in access.members(db, blend.id, guests=False) if m.user_id is not None}
    owner = people.pop(owner_id, None)
    if owner is None or owner.anonymous:
        return {}
    out: dict[uuid.UUID, bool] = {}
    for user in db.scalars(select(User).where(User.id.in_(list(people)))):
        member = people[user.id]
        if member.anonymous or restrictions.of(user).active:
            continue
        if user.has_permission("collections.use") or user.has_permission("collections.manage"):
            out[user.id] = access.allowed(member.role, "curate", choices)
    return out


def sync_shares(db: Session, blend: Blend) -> int:
    """Share the Blend's collections with who is in it now and take back what people who left still have (the Blend's row
    is locked, so two changes of the membership can't cross). Returns how many collections there are."""
    found = links(db, blend.id)
    if not found:
        return 0
    owner = owner_of(db, blend)
    people = _group(db, blend, owner[1].id) if owner is not None else {}
    for item in found:
        wanted: dict[uuid.UUID, str] = {}
        if owner is not None and item.collection.owner_id == owner[1].id:
            wanted = {
                u: "edit" if curates and item.role == "curated" else "view" for u, curates in people.items()
            }
        before = item.shared_with
        now = sharing.share_with_group(db, item.collection, wanted, before)
        if now != before:
            _set(item, SHARED_WITH, sorted(str(u) for u in now))
    db.flush()
    return len(found)


def on_owner_changed(db: Session, blend: Blend, new_owner: User) -> int:
    """The Blend has a new owner (a handler of ``owner_changed``): its collections go along and stay shared with the
    participants. A collection the old owner linked from their own stays theirs and isn't the Blend's anymore. Returns
    how many moved."""
    moved = 0
    for found in links(db, blend.id):
        if found.collection.owner_id == new_owner.id:
            continue
        if found.collection.origin == SOURCE:
            collections.transfer(db, found.collection, new_owner)
            moved += 1
        else:
            take_back(db, found)
            db.delete(found.row)
    db.flush()
    sync_shares(db, blend)
    return moved


# --- what's in them ---------------------------------------------------------------------------------------------------


def filled(blend: Blend, role: str) -> bool:
    """Whether the Blend adds to its collection for ``role`` by itself."""
    return role in FILLS and bool(getattr(config.load(blend).library, FILLS[role]))


def _fill(db: Session, blend: Blend, role: str, rows: Sequence[EntryRow]) -> int:
    """Add recordings to the Blend's collection for ``role`` (nothing happens when it has none). Only what its owner may
    see gets in: the collection is in their list."""
    item = next(iter(links(db, blend.id, role=role)), None)
    if item is None or not rows or item.collection.state == "archived" or item.collection.kind == "dynamic":
        return 0
    owner = db.get(User, item.collection.owner_id) if item.collection.owner_id else None
    if owner is None or not collection_settings(db).enabled:
        return 0
    wanted = _references(db, blend, owner, rows)
    with restrictions.scoped(db, owner):
        added, overflow = requirements.fill(db, item.collection, wanted, source=SOURCE)
    if overflow != item.full:
        _set(item, FULL, overflow)
        db.flush()
    return len(added)


def _references(db: Session, blend: Blend, viewer: User, rows: Sequence[EntryRow]) -> list[dict[str, Any]]:
    """How Collections names these recordings, as far as ``viewer`` may see them: the track, or the outside recording.
    Recordings known only by their title have no lasting name and are left out."""
    plain = [EntryRow(key=r.key, title=r.title, artist=r.artist, album=r.album) for r in rows]
    out: list[dict[str, Any]] = []
    for item in items.resolve(db, viewer, blend, plain, people=People()).items:
        if item.track is not None:
            out.append({"track_id": item.track.id})
        elif (external := keys.external_id(item.row.key)) is not None:
            out.append({"external_recording_id": external})
    return out


def _backfill(db: Session, blend: Blend, found: Linked) -> int:
    """What a new collection starts with: everything the Blend has for it already."""
    if not filled(blend, found.role):
        return 0
    if found.role == "shared_favorites":  # the ones that were announced
        query = (
            select(BlendLedgerEntry.subject_key)
            .where(BlendLedgerEntry.blend_id == blend.id, BlendLedgerEntry.kind == "shared_favorite",
                   BlendLedgerEntry.subject_key != "")
            .order_by(BlendLedgerEntry.created_at)
        )  # fmt: skip
    elif found.role == "discoveries":
        query = (
            select(BlendDiscovery.recording_key)
            .where(BlendDiscovery.blend_id == blend.id, BlendDiscovery.status != "rejected")
            .order_by(BlendDiscovery.first_shown_at, BlendDiscovery.recording_key)
        )
    else:
        query = (
            select(BlendEntry.recording_key)
            .join(BlendSnapshot, BlendSnapshot.id == BlendEntry.snapshot_id)
            .where(BlendSnapshot.blend_id == blend.id, BlendSnapshot.kind != "reconstructed",
                   BlendEntry.removed_at.is_(None))
            .group_by(BlendEntry.recording_key)
            .order_by(func.min(BlendEntry.first_added_at), BlendEntry.recording_key)
        )  # fmt: skip
    return _fill(db, blend, found.role, [EntryRow(key=k) for k in db.scalars(query.limit(BACKFILL))])


def known(db: Session, blend: Blend, wanted: Iterable[str]) -> dict[str, EntryRow]:
    """Those of these recording keys that the Blend knows (its playlists, what people added or suggested, discoveries),
    with the text stored for them. Nobody learns anything about a recording just because they know its id."""
    asked = list(dict.fromkeys(wanted))
    if not asked:
        return {}
    columns = ("recording_key", "title", "artist", "album", "duration_ms")

    def of(model: Any, where: Any) -> Any:
        return select(*(getattr(model, c) for c in columns)).where(
            in_values(model.recording_key, asked), where
        )

    snapshots = select(BlendSnapshot.id).where(BlendSnapshot.blend_id == blend.id)
    models: tuple[Any, ...] = (BlendCurated, BlendSuggestion, BlendDiscovery)
    parts = [
        of(BlendEntry, BlendEntry.snapshot_id.in_(snapshots)),
        *(of(m, m.blend_id == blend.id) for m in models),
    ]
    out: dict[str, EntryRow] = {}
    for key, title, artist, album, duration_ms in db.execute(union_all(*parts)):
        out.setdefault(
            key, EntryRow(key=key, title=title, artist=artist, album=album, duration_ms=duration_ms)
        )
    return out


def chosen(db: Session, blend: Blend, user: User, wanted: Sequence[str]) -> list[dict[str, Any]]:
    """The recordings someone picked, as Collections names them: what the Blend knows, and any track of the library, as
    far as they may see them. ValidationFailed for something that isn't a recording key."""
    for key in wanted:
        try:
            keys.parse(key)
        except ValueError as exc:
            raise ValidationFailed({"keys": ["One of these isn't a recording."]}) from exc
    there = known(db, blend, wanted)
    rows = [there.get(k) or EntryRow(key=k) for k in dict.fromkeys(wanted) if k in there or keys.track_id(k)]
    return _references(db, blend, user, rows)


def add(db: Session, blend: Blend, found: Linked, wanted: Sequence[str], *, actor: User) -> tuple[int, int]:
    """Put recordings into one of the Blend's collections (the caller checked what the role may). Returns how many were
    added and how many can't be: hidden from the person, without a lasting name or, for the watchlist, in the library
    already."""
    require_enabled(db)
    _writable(found.collection)
    if found.role not in HAND_FILLED or found.collection.kind == "dynamic":
        raise Conflict("This collection follows its rules. Nothing is added to it by hand.",
                       details={"role": found.role})  # fmt: skip
    picked = chosen(db, blend, actor, wanted)
    if found.role == "watchlist":
        picked = [p for p in picked if "track_id" not in p]
    rows = requirements.add(db, actor, found.collection, picked, source=SOURCE) if picked else []
    if rows:
        signals.send(db, blend, "updated", actor_id=actor.id, fields=("collections",))
    return len(rows), len(dict.fromkeys(wanted)) - len(picked)


def remove(db: Session, blend: Blend, found: Linked, requirement_id: uuid.UUID, *, actor: User) -> None:
    """Take one recording out of one of the Blend's collections."""
    _writable(found.collection)
    requirements.remove(db, None, found.collection, requirement_id)
    signals.send(db, blend, "updated", actor_id=actor.id, fields=("collections",))


def _writable(collection: Collection) -> None:
    if collection.state == "archived":
        raise Conflict("Restore the collection before changing it.", details={"state": "archived"})


def save(
    db: Session,
    blend: Blend,
    wanted: Sequence[str],
    *,
    user: User,
    collection_id: uuid.UUID | None = None,
    name: str | None = None,
) -> tuple[Collection, int, int]:
    """Save recordings from the Blend to the person's own collections: one they can edit, or a new one called ``name``.
    Returns the collection, how many were added and how many can't be. Nobody else is told."""
    require_enabled(db)
    picked = chosen(db, blend, user, wanted)
    if not picked:
        raise ValidationFailed({"keys": ["None of these can be saved."]})
    if collection_id is not None:
        collection, _level = collection_access.get_collection(db, user, collection_id, "edit")
    elif not user.has_permission("collections.use"):
        raise Forbidden(
            "You can't make collections on this server.", details={"missing": ["collections.use"]}
        )
    else:
        collection = collections.create(db, user, kind="recording_set", name=(name or blend.name)[:200])
    added = requirements.add(db, user, collection, picked, source=SOURCE)
    return collection, len(added), len(dict.fromkeys(wanted)) - len(picked)


def page(
    db: Session,
    blend: Blend,
    viewer: User,
    found: Linked,
    *,
    limit: int,
    after: tuple[int, uuid.UUID] | None = None,
) -> tuple[items.Resolved, list[CollectionRequirement]]:
    """The recordings of one of the Blend's collections as ``viewer`` may see them, and the rows they came from (for the
    next page). ``data["requirement"]`` is the row of each."""
    query = select(CollectionRequirement).where(
        CollectionRequirement.collection_id == found.collection.id, CollectionRequirement.state == "eligible"
    )
    if after is not None:
        query = query.where(tuple_(CollectionRequirement.sort_key, CollectionRequirement.id) > after)
    rows = list(
        db.scalars(query.order_by(CollectionRequirement.sort_key, CollectionRequirement.id).limit(limit))
    )
    shown = [
        EntryRow(
            key=keys.recording_key(r.satisfied_track_id or r.track_id, r.external_recording_id, r.title, r.artist_name),
            title=r.title, artist=r.artist_name, album=r.release_title, duration_ms=r.length_ms, id=r.id,
            added_at=r.created_at, data={"requirement": r},
        )
        for r in rows
    ]  # fmt: skip
    return items.resolve(db, viewer, blend, shown, people=People()), rows


# --- what follows from what happens in the Blend ----------------------------------------------------------------------


@signals.on("member_joined", "member_left", "member_removed", "role_changed", "consent_changed", "restored",
            order=150)  # fmt: skip
def _people_changed(db: Session, blend: Blend, data: signals.Signal) -> None:
    sync_shares(db, blend)


@signals.on("updated", order=150)
def _settings_changed(db: Session, blend: Blend, data: signals.Updated) -> None:
    if "permissions" in data.fields:
        sync_shares(db, blend)


@signals.on("owner_changed", order=140)
def _owner_changed(db: Session, blend: Blend, data: signals.OwnerChanged) -> None:
    found = owner_of(db, blend)
    if found is not None:
        on_owner_changed(db, blend, found[1])


@signals.on("deleted", order=150)
def _deleted(db: Session, blend: Blend, data: signals.Deleted) -> None:
    for found in links(db, blend.id):
        take_back(db, found)


@signals.on("shared_favorite", order=300)
def _shared_favorite(db: Session, blend: Blend, data: signals.SharedFavorite) -> None:
    if filled(blend, "shared_favorites"):
        _fill(db, blend, "shared_favorites", [EntryRow(key=data.recording_key)])


@signals.on("discovery_created", order=300)
def _discovered(db: Session, blend: Blend, data: signals.DiscoveryCreated) -> None:
    if not filled(blend, "discoveries"):
        return
    rows = db.scalars(
        select(BlendDiscovery.recording_key)
        .where(BlendDiscovery.blend_id == blend.id, BlendDiscovery.id.in_(data.discovery_ids),
               BlendDiscovery.status != "rejected")
        .order_by(BlendDiscovery.first_shown_at, BlendDiscovery.recording_key)
    )  # fmt: skip
    _fill(db, blend, "discoveries", [EntryRow(key=k) for k in rows])


@signals.on("snapshot_created", order=300)
def _archived_playlist(db: Session, blend: Blend, data: signals.SnapshotCreated) -> None:
    """The tracks this playlist has and the one before it didn't: what someone took out of the archive by hand isn't put
    back with every refresh."""
    item = _archive(db, blend)
    snapshot = db.get(BlendSnapshot, data.snapshot_id) if item is not None else None
    if item is None or snapshot is None or data.kind == "reconstructed":
        return
    before = db.scalar(
        select(BlendSnapshot.id)
        .where(BlendSnapshot.blend_id == blend.id, BlendSnapshot.number < snapshot.number,
               BlendSnapshot.kind != "reconstructed")
        .order_by(BlendSnapshot.number.desc())
        .limit(1)
    )  # fmt: skip
    had = select(BlendEntry.recording_key).where(BlendEntry.snapshot_id == before)
    _archive_entries(db, blend, item, snapshot.id, BlendEntry.recording_key.not_in(had))


@signals.on("playlist_changed", order=300)
def _archived_change(db: Session, blend: Blend, data: signals.PlaylistChanged) -> None:
    """The tracks people added by hand since the archive was filled last."""
    item = _archive(db, blend)
    if item is not None:
        since = (item.row.settings or {}).get(FILLED_AT)
        after = datetime.fromisoformat(since) if since else item.row.created_at
        _archive_entries(db, blend, item, data.snapshot_id, BlendEntry.first_added_at > after)


def _archive(db: Session, blend: Blend) -> Linked | None:
    return next(iter(links(db, blend.id, role="archive")), None) if filled(blend, "archive") else None


def _archive_entries(db: Session, blend: Blend, item: Linked, snapshot_id: uuid.UUID, which: Any) -> None:
    rows = db.scalars(
        select(BlendEntry.recording_key)
        .where(BlendEntry.snapshot_id == snapshot_id, BlendEntry.removed_at.is_(None), which)
        .order_by(BlendEntry.position)
    ).all()
    _fill(db, blend, "archive", [EntryRow(key=k) for k in rows])
    _set(item, FILLED_AT, utcnow().isoformat())
    db.flush()


@tick.step("library.shares", order=150)
def _heal_shares(db: Session, now: datetime) -> int:
    """Bring the shares in line for what no signal tells: an account that was turned off or on, a permission or a
    library restriction that changed."""
    rows = db.scalars(
        select(Blend)
        .where(Blend.id.in_(select(BlendCollection.blend_id)))
        .order_by(func.random())
        .limit(tick.PER_STEP)
        .with_for_update(skip_locked=True)
    ).all()
    for blend in rows:
        sync_shares(db, blend)
    return len(rows)
