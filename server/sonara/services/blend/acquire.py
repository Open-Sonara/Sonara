"""Getting music a Blend found (decisions §11.2, §11.3; builder BL). Always as the person who asks, with their permission,
limits and quality rules, through Sonara's existing requests: Blend never downloads anything itself and knows no other
way to a file.

* **Asking** (:func:`request`): the recording becomes one of Collections' missing recordings, the same row whoever wants
  it, so two Blends (or a Blend and a collection) never fetch it twice. Someone without ``acquisition.request`` gets an
  entry on their own wishlist. Nothing tells the others who asked: the Blend's discovery says "requested", and the
  collections that want it note the request without a name.
* **The watchlist** (``library`` role ``watchlist``): what people want gathers there. Nothing is fetched for it until the
  Blend's owner chooses how (:func:`set_mode`), because it happens with their permission and within their limits.
* **Arrivals** (:func:`resolve_arrivals`): imports only mark and queue (:func:`on_tracks_imported`); a task of its own, and
  ``blend.tick`` for library scans, look for what a Blend was waiting for. Whether a track is the recording was decided
  before, by the wishlist's and Collections' own matching; nothing here compares titles.
* **What can't be played anymore** (:func:`check_unavailable`): said once per track, and once when it's back.
* **Other versions** (:func:`alternatives`) of a recording that is missing.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import Select, and_, exists, func, or_, select, union
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    Blend,
    BlendCollection,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendFeedback,
    BlendLedgerEntry,
    BlendSuggestion,
    Collection,
    CollectionRequirement,
    DownloadJob,
    ExternalRecording,
    MissingRecording,
    RecordingRelationship,
    Track,
    TrackArtist,
    User,
    WishlistItem,
)
from sonara.services.blend import items, ledger, library, merges, service, signals, tick
from sonara.services.blend.items import EntryRow
from sonara.services.blend.naming import People
from sonara.services.timemachine import keys
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

__all__ = [
    "MODES",
    "TASK",
    "Alternatives",
    "Requested",
    "alternatives",
    "check_unavailable",
    "mode_of",
    "modes",
    "on_tracks_imported",
    "request",
    "resolve_arrivals",
    "set_mode",
]

TASK = "blend.arrivals"
ARRIVED = "arrived"  # ledger: the Blend was told that this recording is there
UNAVAILABLE = "unavailable"  # ledger: the Blend was told that this track can't be played
SOURCE = "blend"
MANY = 5  # more tracks than this gone at once: a drive or a storage location, not tracks to name one by one
MODES: dict[str, str] = {  # the watchlist's modes: what Collections' acquisition does with it
    "off": "Nothing is searched for or requested.",
    "suggest": "Sonara looks for sources. You decide what to request.",
    "wishlist": "What's wanted goes on your wishlist.",
    "ask": "What's found is requested and waits for approval.",
    "auto": "What's found is requested right away.",
}
_OFF = "disabled"
_OWNED = ("owned", "owned_quality_fail")


@dataclass(frozen=True)
class Requested:
    """What became of a request. ``id``: the download job, the wishlist entry or the track that is there (None when it
    belongs to someone else). ``message``: a sentence for the person who asked."""

    state: Literal["requested", "already_requested", "wishlist", "in_library"]
    id: uuid.UUID | None = None
    message: str | None = None


# --- asking -----------------------------------------------------------------------------------------------------------


def request(db: Session, blend: Blend, discovery: BlendDiscovery, user: User) -> Requested:
    """Ask for a discovery that isn't in the library (someone without ``acquisition.request`` gets a wishlist entry). A
    source that isn't allowed, or a limit of the person's, raises as it does everywhere else.

    Asking again (a workflow may run twice) makes no second request: the discovery remembers the missing recording, and
    its track as soon as one is known."""
    seen = items.resolve_one(db, user, blend, EntryRow.of(discovery), people=People())
    if seen is None:
        raise NotFound("This discovery doesn't exist.")
    external = (
        db.get(ExternalRecording, discovery.external_recording_id)
        if discovery.external_recording_id
        else None
    )
    if seen.track is not None:
        if external is not None and external.local_track_id == seen.track.id:
            _known(db, discovery, seen.track.id)
        return Requested("in_library", seen.track.id, "It's in your library.")
    if external is None:
        return _wish_by_title(db, discovery, user)
    missing = _missing(db, external)
    discovery.missing_recording_id = missing.id
    answer = _ask(db, user, missing)
    found = _state(db, user, missing, answer)
    if found.state == "in_library" and found.id is not None:
        _known(db, discovery, found.id)
    if (
        found.state in ("requested", "already_requested")
        and discovery.status == "new"
        and blend.status in service.OPEN
    ):
        discovery.status = "requested"
        db.flush()
    return found


def _known(db: Session, discovery: BlendDiscovery, track_id: uuid.UUID) -> None:
    """The discovery turned out to be in the library: it says so from now on, and a worker does the rest (its key, what it
    is in other Blends, telling people: :func:`resolve_arrivals`)."""
    if discovery.resolved_track_id is None and keys.track_id(discovery.recording_key) is None:
        discovery.resolved_track_id = track_id
        db.flush()
        dispatch.enqueue_after_commit(db, TASK, queue="blend")


def _missing(db: Session, external: ExternalRecording) -> MissingRecording:
    """The one missing recording for something from outside, locked: two people asking at the same moment make one
    request. The identity is the one a requirement for it gets (``requirements``)."""
    from sonara.services.collections import keys as identities
    from sonara.services.collections import missing
    from sonara.services.versions import detect

    versions = detect.parse(external.title).slugs - set(missing.PLAIN)
    row = missing.ensure(
        db, identity_key=identities.identity_key(isrc=external.isrc, external_recording_id=external.id),
        title=external.title, artist_name=", ".join(external.artists) or None, release_title=external.album,
        length_ms=external.duration_ms, isrc=external.isrc, external_recording_id=external.id,
        musicbrainz_recording_id=external.musicbrainz_recording_id, source=SOURCE,
        required_version=next(iter(versions)) if len(versions) == 1 else None,
    )  # fmt: skip
    db.flush()
    return db.scalars(
        select(MissingRecording)
        .where(MissingRecording.id == row.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def _ask(db: Session, user: User, missing: MissingRecording) -> dict[str, Any]:
    from sonara.services.collections import acquire

    searched = missing.last_searched_at
    fresh = searched is None or searched < utcnow() - acquire.SEARCH_COOLDOWN
    return acquire.request(db, user, missing, collection=acquire.context_collection(db, user, missing),
                           allow_search=fresh, unnamed=True)  # fmt: skip


def _state(db: Session, user: User, missing: MissingRecording, answer: dict[str, Any]) -> Requested:
    from sonara.services.collections import acquire

    outcome, message = answer.get("outcome"), answer.get("message")
    if outcome == "already_owned":
        track = db.scalar(select(Track.id).where(Track.id == missing.resolved_track_id))
        return Requested("in_library", track, message)
    if outcome in ("requested", "awaiting_approval", "duplicate_avoided"):
        job = db.get(DownloadJob, missing.download_job_id) if missing.download_job_id else None
        mine = job is not None and job.requested_by_id == user.id
        state: Literal["requested", "already_requested"] = (
            "already_requested" if outcome == "duplicate_avoided" else "requested"
        )
        return Requested(state, missing.download_job_id if mine else None, message)
    if "wishlist_item_id" not in answer:  # no source, or one a person should check: it stays wanted
        answer = {**acquire.to_wishlist(db, user, missing), "message": message}
    return Requested("wishlist", uuid.UUID(str(answer["wishlist_item_id"])), answer.get("message"))


def _wish_by_title(db: Session, discovery: BlendDiscovery, user: User) -> Requested:
    """A recording known only by its title: nothing can be requested for it, but the wishlist finds it when it comes."""
    from sonara.services.external_discovery import wishlist

    if not discovery.title or not discovery.artist:
        raise Conflict(
            "Nothing is known about this recording anymore.", details={"reason": "unknown_recording"}
        )
    if not user.has_permission("library.stream"):
        raise Forbidden(
            "A wishlist needs permission to stream the library.", details={"missing": ["library.stream"]}
        )
    item = db.scalar(
        select(WishlistItem).where(
            WishlistItem.user_id == user.id, WishlistItem.title == discovery.title,
            WishlistItem.artists == [discovery.artist], WishlistItem.status.not_in(("added", "dismissed")),
        ).limit(1)
    )  # fmt: skip
    if item is None:
        item = wishlist.add(db, user, title=discovery.title, artists=[discovery.artist], album=discovery.album,
                            duration_ms=discovery.duration_ms)  # fmt: skip
    return Requested("wishlist", item.id, "On your wishlist.")


# --- the watchlist's mode ---------------------------------------------------------------------------------------------


def mode_of(db: Session, collection: Collection) -> dict[str, Any]:
    """``{mode, effective, limited_by}`` of a Blend's watchlist: what its owner chose, what it comes to now, and what
    lowers it (``server``, ``permissions``, ``profile``, ``versions``, ``actions``, ``state``, or ``monitoring`` when
    Collections doesn't watch it)."""
    from sonara.services.collections import acquire
    from sonara.services.collections.base import settings

    chosen = collection.acquisition_mode
    effective, layer = acquire.effective_mode(db, collection)
    if chosen != _OFF and (collection.monitoring in (_OFF, "manual") or not settings(db).monitoring_enabled):
        effective, layer = _OFF, "monitoring"
    return {
        "mode": "off" if chosen == _OFF else chosen,
        "effective": "off" if effective == _OFF else effective,
        "limited_by": layer if effective != chosen else None,
    }


def modes(db: Session, owner: User | None) -> list[dict[str, Any]]:
    """The modes as a choice: ``{id, description, available, reason}`` (why one can't be chosen at the moment)."""
    from sonara.services.collections.base import settings

    cfg = settings(db)
    out = []
    for mode, description in MODES.items():
        reason = None
        if mode != "off" and not cfg.monitoring_enabled:
            reason = "Monitoring is turned off in Collections on this server."
        elif mode in ("ask", "auto") and (owner is None or not owner.has_permission("acquisition.request")):
            reason = "The owner can't request music on this server."
        elif mode == "auto" and not cfg.auto_acquire_enabled:
            reason = "Automatic requests are turned off on this server."
        out.append({"id": mode, "description": description, "available": reason is None, "reason": reason})
    return out


def set_mode(db: Session, blend: Blend, mode: str, *, actor: User) -> Collection:
    """How the watchlist's music is fetched. Only the collection's owner chooses: it is requested in their name, with
    their permission, limits and quality profile (``collections.service`` checks them)."""
    from sonara.services.collections import access as collection_access
    from sonara.services.collections import service as collections

    if mode not in MODES:
        raise ValidationFailed({"mode": [f"one of {', '.join(MODES)}"]})
    found = next(iter(library.links(db, blend.id, role="watchlist")), None)
    if found is None:
        raise NotFound("This Blend has no watchlist yet.")
    if found.collection.owner_id != actor.id:
        raise Forbidden("Only the owner decides how the watchlist's music is requested: it happens in their name.",
                        details={"need": "owner"})  # fmt: skip
    _collection, level = collection_access.get_collection(db, actor, found.collection.id, "manage")
    stored = _OFF if mode == "off" else mode
    collections.update(db, actor, found.collection, level,
                       {"monitoring": _OFF if mode == "off" else "full", "acquisition_mode": stored})  # fmt: skip
    signals.send(db, blend, "updated", actor_id=actor.id, fields=("collections",))
    return found.collection


# --- arrivals ---------------------------------------------------------------------------------------------------------


def on_tracks_imported(db: Session, track_ids: Iterable[uuid.UUID]) -> None:
    """Called where music is imported (downloads, the inbox), after the wishlist and Collections matched it. Only asks a
    worker to look; never fails the import."""
    if not list(track_ids):
        return
    try:
        with db.begin_nested():
            if db.scalar(select(exists().where(Blend.status.in_(service.OPEN)))):
                dispatch.enqueue_after_commit(db, TASK, queue="blend")
    except Exception:
        logger.warning("could not tell Blend about new music", exc_info=True)


def _waiting() -> Select[Any]:
    """The outside recordings Blends know: in the playlist as it stands, added, suggested, discovered or voted on."""
    current = select(Blend.current_snapshot_id).where(Blend.current_snapshot_id.is_not(None))
    parts: list[Any] = [
        select(BlendEntry.external_recording_id).where(
            BlendEntry.snapshot_id.in_(current), BlendEntry.recording_key.startswith("x:")
        )
    ]
    for model in (BlendCurated, BlendSuggestion, BlendDiscovery, BlendFeedback):
        parts.append(select(model.external_recording_id).where(model.recording_key.startswith("x:")))
    return select(union(*parts).subquery().c.external_recording_id)


def _found(db: Session, limit: int) -> dict[uuid.UUID, uuid.UUID]:
    """Which of them are in the library now: ``{external recording: track}``."""
    waiting = _waiting()
    here = and_(Track.deleted_at.is_(None), Track.available.is_(True))
    by_wishlist = (
        select(ExternalRecording.id, ExternalRecording.local_track_id)
        .join(Track, Track.id == ExternalRecording.local_track_id)
        .where(ExternalRecording.id.in_(waiting), here)
        .limit(limit)
    )
    by_collections = (
        select(MissingRecording.external_recording_id, MissingRecording.resolved_track_id)
        .join(Track, Track.id == MissingRecording.resolved_track_id)
        .where(
            MissingRecording.external_recording_id.in_(waiting), MissingRecording.status == "completed", here
        )
        .limit(limit)
    )
    by_request = (  # asked for as the same recording from another provider (one ISRC, two entries)
        select(BlendDiscovery.external_recording_id, MissingRecording.resolved_track_id)
        .join(MissingRecording, MissingRecording.id == BlendDiscovery.missing_recording_id)
        .join(Track, Track.id == MissingRecording.resolved_track_id)
        .where(BlendDiscovery.recording_key.startswith("x:"), MissingRecording.status == "completed", here)
        .limit(limit)
    )
    out: dict[uuid.UUID, uuid.UUID] = {}
    for query in (by_wishlist, by_collections, by_request):
        for external_id, track_id in db.execute(query):
            if external_id is not None and track_id is not None:
                out.setdefault(external_id, track_id)
    return out


def _touched(db: Session, external_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    from sonara.models import BlendSnapshot

    wanted = [f"x:{i}" for i in external_ids]
    out = set(
        db.scalars(
            select(BlendSnapshot.blend_id)
            .join(BlendEntry, BlendEntry.snapshot_id == BlendSnapshot.id)
            .where(in_values(BlendEntry.recording_key, wanted))
        )
    )
    for model in (BlendCurated, BlendSuggestion, BlendDiscovery, BlendFeedback):
        out |= set(db.scalars(select(model.blend_id).where(in_values(model.recording_key, wanted))))
    return out


def _lock(db: Session, blend_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Blend]:
    """Their rows, locked in the order ``service.mark_dirty`` locks them."""
    rows = db.scalars(
        select(Blend)
        .where(Blend.id.in_(list(blend_ids)))
        .order_by(Blend.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {b.id: b for b in rows}


@dataclass
class _News:
    """What to tell one Blend: each recording once, with the discovery it was."""

    tracks: dict[uuid.UUID, uuid.UUID | None] = field(default_factory=dict)


def resolve_arrivals(
    db: Session, *, imported: bool = False, now: datetime | None = None, limit: int = 500
) -> int:
    """Find what Blends were waiting for and is in the library now. Its key becomes the track's everywhere (votes, pins,
    playlists: ``merges.arrived``), a discovery becomes ``available``, ``track_available`` is sent once per Blend and
    recording, and the playlists are out of date (one ``mark_dirty`` for all Blends). ``imported``: music just came in,
    so Blends that follow new music are marked as well. Returns how many recordings arrived."""
    now = now or utcnow()
    found = _found(db, limit)
    wanted = _watched(db, limit)
    blends = (
        _lock(db, _touched(db, list(found)) | {blend_id for blend_id, _ in wanted}) if found or wanted else {}
    )
    news: dict[uuid.UUID, _News] = {blend_id: _News() for blend_id in blends}
    for external_id, track_id in found.items():
        _note(db, f"x:{external_id}", track_id, blends, news)
        merges.arrived(db, external_id, track_id)
    for blend_id, track_id in wanted:
        if blend_id in news:
            news[blend_id].tracks.setdefault(track_id, None)
    for blend_id, told in news.items():
        for track_id, discovery_id in told.tracks.items():
            if (
                ledger.once(db, blend_id, ARRIVED, f"t:{track_id}")
                and blends[blend_id].status in service.OPEN
            ):
                signals.send(db, blends[blend_id], "track_available", recording_key=f"t:{track_id}",
                             track_id=track_id, discovery_id=discovery_id)  # fmt: skip
    dirty = {blend_id for blend_id, told in news.items() if told.tracks}
    if imported:
        follows = Blend.refresh["on_new_music"].as_boolean().is_(True)
        dirty |= set(db.scalars(select(Blend.id).where(Blend.status.in_(service.OPEN), follows)))
    service.mark_dirty(db, dirty, "new_music", now=now)
    return len(found)


def _note(
    db: Session, key: str, track_id: uuid.UUID, blends: dict[uuid.UUID, Blend], news: dict[uuid.UUID, _News]
) -> None:
    """Which Blends waited for it: they discovered, added or suggested it, or it's in their playlist (a vote alone isn't
    waiting). Discoveries are marked."""
    for discovery in db.scalars(select(BlendDiscovery).where(BlendDiscovery.recording_key == key)):
        discovery.resolved_track_id = track_id
        if discovery.status in ("new", "requested"):
            discovery.status = "available"
        if discovery.status != "rejected" and discovery.blend_id in news:
            news[discovery.blend_id].tracks[track_id] = discovery.id
    current = {b.current_snapshot_id: b.id for b in blends.values() if b.current_snapshot_id is not None}
    there = set(
        db.scalars(
            select(BlendEntry.snapshot_id).where(BlendEntry.recording_key == key, BlendEntry.removed_at.is_(None),
                                                 BlendEntry.snapshot_id.in_(list(current)))
        )
    )  # fmt: skip
    waiting = {current[s] for s in there}
    waiting |= set(db.scalars(select(BlendCurated.blend_id).where(BlendCurated.recording_key == key)))
    waiting |= set(
        db.scalars(
            select(BlendSuggestion.blend_id).where(
                BlendSuggestion.recording_key == key, BlendSuggestion.status == "pending"
            )
        )
    )
    for blend_id in waiting:
        if blend_id in news:
            news[blend_id].tracks.setdefault(track_id, None)
    db.flush()


def _watched(db: Session, limit: int) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """What is owned on the Blends' watchlists now and wasn't told yet: ``(blend, track)``."""
    told = select(BlendLedgerEntry.id).where(
        BlendLedgerEntry.blend_id == BlendCollection.blend_id,
        BlendLedgerEntry.kind == ARRIVED,
        BlendLedgerEntry.subject_key == func.concat("t:", CollectionRequirement.satisfied_track_id),
    )
    rows = db.execute(
        select(BlendCollection.blend_id, CollectionRequirement.satisfied_track_id)
        .join(CollectionRequirement, CollectionRequirement.collection_id == BlendCollection.collection_id)
        .where(
            BlendCollection.role == "watchlist",
            CollectionRequirement.state == "eligible",
            CollectionRequirement.satisfaction.in_(_OWNED),
            CollectionRequirement.satisfied_track_id.is_not(None),
            ~told.exists(),
        )
        .limit(limit)
    )
    return [(blend_id, track_id) for blend_id, track_id in rows if track_id is not None]


@tick.step("library.arrivals", order=120)
def _arrivals_step(db: Session, now: datetime) -> int:
    """What library scans brought (imports are looked at when they happen)."""
    return resolve_arrivals(db, now=now)


# --- what can't be played anymore -------------------------------------------------------------------------------------


def check_unavailable(db: Session, *, now: datetime | None = None, limit: int = 200) -> int:
    """Tracks of the current playlists that can't be played anymore (``track_unavailable``: ``unavailable``, or ``gone``
    when they were deleted), each once, and once more when they're back (``track_available``). When many go at once, a
    drive or storage location is away: that is nothing to name track by track, so it's only remembered. Returns how many
    changed."""
    del now
    gone = or_(Track.id.is_(None), Track.available.is_(False), Track.deleted_at.is_not(None))
    subject = func.concat("t:", BlendEntry.track_id)
    told = select(BlendLedgerEntry.id).where(
        BlendLedgerEntry.blend_id == Blend.id,
        BlendLedgerEntry.kind == UNAVAILABLE,
        BlendLedgerEntry.subject_key == subject,
    )
    rows = db.execute(
        select(Blend.id, BlendEntry.recording_key, BlendEntry.track_id, Track.id.label("there"))
        .join(BlendEntry, BlendEntry.snapshot_id == Blend.current_snapshot_id)
        .outerjoin(Track, Track.id == BlendEntry.track_id)
        .where(Blend.status.in_(service.OPEN), BlendEntry.track_id.is_not(None), BlendEntry.removed_at.is_(None), gone,
               ~told.exists())
        .order_by(Blend.id, BlendEntry.position)
        .limit(limit * (MANY + 1))
    ).all()  # fmt: skip
    lost: dict[uuid.UUID, list[Any]] = {}
    for row in rows:
        lost.setdefault(row.id, []).append(row)
    back = db.execute(
        select(BlendLedgerEntry.blend_id, Track.id, BlendLedgerEntry.data)
        .join(Track, BlendLedgerEntry.subject_key == func.concat("t:", Track.id))
        .where(BlendLedgerEntry.kind == UNAVAILABLE, Track.available.is_(True), Track.deleted_at.is_(None))
        .order_by(BlendLedgerEntry.blend_id)
        .limit(limit)
    ).all()
    blends = _lock(db, {*lost, *(row[0] for row in back)})
    for blend_id, found in lost.items():
        quiet = len(found) > MANY
        for row in found:
            key = f"t:{row.track_id}"
            if not ledger.once(db, blend_id, UNAVAILABLE, key, data={"quiet": quiet}) or quiet:
                continue
            signals.send(db, blends[blend_id], "track_unavailable", recording_key=row.recording_key,
                         track_id=row.track_id, state="gone" if row.there is None else "unavailable")  # fmt: skip
    for blend_id, track_id, data in back:
        ledger.forget(db, blend_id, UNAVAILABLE, f"t:{track_id}")
        if not (data or {}).get("quiet") and blends[blend_id].status in service.OPEN:
            signals.send(
                db, blends[blend_id], "track_available", recording_key=f"t:{track_id}", track_id=track_id
            )
    return sum(len(found) for found in lost.values()) + len(back)


@tick.step("library.unavailable", every=timedelta(hours=1), order=130)
def _unavailable_step(db: Session, now: datetime) -> int:
    return check_unavailable(db, now=now)


# --- other versions ---------------------------------------------------------------------------------------------------


@dataclass
class Alternatives:
    """Instead of a recording that isn't there: other versions of it in the library the person may see (``versions``: the
    version types of each), and its missing recording when they can open it in Collections."""

    found: items.Resolved
    versions: dict[uuid.UUID, list[dict[str, str]]] = field(default_factory=dict)
    missing: MissingRecording | None = None


def alternatives(db: Session, blend: Blend, user: User, key: str) -> Alternatives:
    """Other versions of a recording this Blend knows, for choosing one to suggest instead (NotFound for a recording
    it doesn't know, or that the person may not see)."""
    from sonara.services.collections import missing
    from sonara.services.versions import detect
    from sonara.services.versions import service as versions

    row = library.known(db, blend, [key]).get(key)
    if row is None or items.resolve_one(db, user, blend, row, people=People()) is None:
        raise NotFound("This Blend doesn't know that recording.")
    track = db.scalar(select(Track).where(Track.id == keys.track_id(key)))
    external = db.get(ExternalRecording, x) if (x := keys.external_id(key)) else None
    title, artists = row.title, [row.artist] if row.artist else []
    if track is not None:
        title, artists = track.title, [a.name for a in track.display_artists]
    elif external is not None:
        title, artists = external.title, list(external.artists)
    ids: list[uuid.UUID] = []
    if track is not None:  # recordings of the same song
        songs = select(RecordingRelationship.composition_id).where(
            RecordingRelationship.track_id == track.id, RecordingRelationship.kind == "recording_of",
            RecordingRelationship.status != "rejected")  # fmt: skip
        ids += db.scalars(
            select(RecordingRelationship.track_id).where(
                RecordingRelationship.composition_id.in_(songs), RecordingRelationship.kind == "recording_of",
                RecordingRelationship.status != "rejected").limit(50)
        ).all()  # fmt: skip
    base = detect.title_key(title)
    if base and artists:  # the same title by the same artist, whatever is written behind it
        names = [a.lower() for a in artists]
        by_name = db.scalars(
            select(Track)
            .join(TrackArtist, TrackArtist.track_id == Track.id)
            .join(Artist, Artist.id == TrackArtist.artist_id)
            .where(Track.title_normalized.startswith(base, autoescape=True), func.lower(Artist.name).in_(names),
                   TrackArtist.role == "primary", Track.available.is_(True))
            .order_by(Track.title_normalized, Track.id)
            .limit(100)
        ).unique()  # fmt: skip
        ids += [t.id for t in by_name if detect.title_key(t.title) == base]
    own = {track.id} if track is not None else set()
    if external is not None and external.local_track_id is not None:
        own.add(external.local_track_id)
    wanted = [i for i in dict.fromkeys(ids) if i not in own][:20]
    found = items.resolve(
        db, user, blend, [EntryRow(key=f"t:{i}") for i in wanted], unavailable="skip", people=People()
    )
    found.hidden = 0  # how many versions there are that they may not see is nothing to tell
    out = Alternatives(found)
    names_of = {slug: kind.name for slug, kind in versions.types_map(db).items()}
    for track_id, slugs in versions.active_types(db, wanted).items():
        out.versions[track_id] = [{"id": s, "label": names_of.get(s, s)} for s in slugs]
    if external is not None:
        asked = select(BlendDiscovery.missing_recording_id).where(
            BlendDiscovery.blend_id == blend.id, BlendDiscovery.recording_key == key,
            BlendDiscovery.missing_recording_id.is_not(None))  # fmt: skip
        out.missing = db.scalar(
            select(MissingRecording)
            .where(
                or_(MissingRecording.external_recording_id == external.id, MissingRecording.id.in_(asked)),
                missing._visible(user),
            )
            .limit(1)
        )
    return out
