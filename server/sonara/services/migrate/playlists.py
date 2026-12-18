"""Playlists (builder ML; decisions §8, spec §54.19): the ``playlists`` category handler and its bulk writer.

Contract: :func:`write_playlists` takes normalized ``PlaylistRecord`` s (from any adapter: files, iTunes XML, Spotify,
Subsonic, Plex, Jellyfin, bundles…), resolves their tracks through ``identity.resolve`` and writes playlists through a
bulk path in ``services/playlists.py``: owner = the scope's Sonara user, order kept, intentional duplicates kept,
unmatched entries as slots with snapshot and ``external_recording_id``, folders up to depth 4, ``created_at`` from the
source, conflict modes (``separate`` default, ``merge``, ``append``, ``replace`` after approval, ``skip``, ``ask``),
over 10,000 entries split into parts; every created row journaled, source ids in mappings; one summary notification
per job. ML registers ``playlists`` with ``engine.register_category``.

What "an existing playlist" means: the playlist an earlier run made from the same source playlist (its mapping), else
one of the person's own playlists with the same name (any case). Conflict modes apply to those:

* ``separate``: a new playlist next to a same-named one. A playlist this source made before is brought up to date
  (entries it lacks are added, count-aware; nothing removed) or left alone when the source didn't change.
* ``merge``: the source's entries the playlist doesn't hold yet are added at its end, count-aware (a track twice in the
  source and once in the playlist gets one more); nothing is removed or reordered.
* ``append``: the source's entries are added after the playlist's own, in order, even tracks it already holds; later
  runs add only what this source didn't append before.
* ``replace``: the playlist's entries become the source's. Its previous entries are journaled for rollback, and it
  only happens when the job's preview listed it and an administrator approved that (otherwise ``ask``).
* ``skip``: existing playlists are left alone. ``ask``: a ``playlist_conflict`` review item; the decision (keep
  separate, choose one of the person's playlists to merge into, append to or, approved by an administrator in the
  review, replace once; skip) is sticky on later runs. A chosen playlist is kept up to date afterwards (merged).

Unmatched entries keep their place as empty slots (title and artist snapshot, the external recording identity matching
keeps for them), fill on a later run once their recording resolves, and are listed with their playlists and
positions in ``unmatched_recording`` review items (option ``review_unmatched``, on by default). Other options:
``visibility`` (``private`` by default; ``keep`` uses the source's: public → everyone signed in), ``folders`` and
``artwork`` (on by default; artwork is fetched through the source's client for its own host, else through
``core/outbound``, never with credentials for another host).
"""

from __future__ import annotations

import re
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.models import (
    MigrationJob,
    MigrationJournalEntry,
    MigrationSourceMapping,
    Playlist,
    PlaylistEntry,
    PlaylistFolder,
    User,
)
from sonara.models.migrate import PLAYLIST_CONFLICTS
from sonara.services import playlists as playlist_service
from sonara.services.library.text import fold
from sonara.services.migrate import identity, mappings, references, reviews
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.base import NotSupported, SourceUnreachable
from sonara.services.migrate.engine import (
    IDENTITY_BATCH_MAX,
    BatchResult,
    PreviewContext,
    RollbackOutcome,
    StageContext,
    register_category,
)
from sonara.services.migrate.identity import Resolution

BATCH_SIZE = 20
SMART_LABEL = "Smart rules not available from this source"
REVIEW_PLAYLISTS_MAX = 20
UNMATCHED_PREVIEW_MAX = 200
ESTIMATE_BUDGET_S = 15.0
ESTIMATE_SAMPLE = 3000
ARTWORK_MAX_BYTES = 10 * 1024 * 1024
_PATH_LIKE = re.compile(r"^(?:/[^/\s]|[a-z]:[\\/]|\\\\)", re.IGNORECASE)
_USERINFO = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s@]*@", re.IGNORECASE)


# --- options ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Options:
    conflict: str = "separate"
    visibility: str = "private"
    review_unmatched: bool = True
    folders: bool = True
    artwork: bool = True


def options_of(category_options: dict[str, Any]) -> Options:
    """The category's settings from ``plans.options`` (unknown or ill-typed values fall back to the defaults)."""
    inner = category_options.get("options") if isinstance(category_options.get("options"), dict) else {}
    assert isinstance(inner, dict)
    conflict = category_options.get("conflict")
    return Options(conflict=conflict if conflict in PLAYLIST_CONFLICTS else "separate",
                   visibility="keep" if inner.get("visibility") == "keep" else "private",
                   review_unmatched=inner.get("review_unmatched") is not False,
                   folders=inner.get("folders") is not False, artwork=inner.get("artwork") is not False)  # fmt: skip


# --- identity -------------------------------------------------------------------------------------------------------


class Resolver:
    """Tracks resolved once per batch through ``identity.resolve`` (chunks of at most 3,000), with reference recordings
    for the ones the library doesn't have. While identity matching isn't available (``NotSupported``) every track is
    unmatched: a match is never guessed here."""

    def __init__(self, db: Session, source: Any, *, source_user_id: str, job: MigrationJob | None,
                 write_mappings: bool = True) -> None:  # fmt: skip
        self.db, self.source, self.source_user_id, self.job = db, source, source_user_id, job
        self.write_mappings = write_mappings
        self.available = True
        self.references_available = True
        self.results: dict[str, Resolution] = {}
        self._refs: dict[str, uuid.UUID | None] = {}

    def resolve(self, tracks: Iterable[rec.TrackRecord]) -> None:
        pending: dict[str, rec.TrackRecord] = {}
        for track in tracks:
            if track.source_id not in self.results and track.source_id not in pending:
                pending[track.source_id] = track
        if not pending or not self.available:
            return
        items = list(pending.values())
        for start in range(0, len(items), IDENTITY_BATCH_MAX):
            chunk = items[start : start + IDENTITY_BATCH_MAX]
            try:
                found = identity.resolve(self.db, self.source, chunk, source_user_id=self.source_user_id, job=self.job,
                                         write_mappings=self.write_mappings)  # fmt: skip
            except NotSupported:
                self.available = False
                return
            for track, resolution in zip(chunk, found, strict=False):
                self.results[track.source_id] = resolution

    def resolution(self, track: rec.TrackRecord) -> Resolution | None:
        return self.results.get(track.source_id)

    def track_id(self, track: rec.TrackRecord) -> uuid.UUID | None:
        found = self.results.get(track.source_id)
        return found.track_id if found is not None and found.usable() else None

    def reference(self, track: rec.TrackRecord) -> uuid.UUID | None:
        """The external recording an unmatched track's slot waits for (None while references aren't available)."""
        found = self.results.get(track.source_id)
        if found is not None and found.external_recording_id is not None:
            return found.external_recording_id
        if not self.references_available or not track.title:
            return None
        if track.source_id not in self._refs:
            try:
                self._refs[track.source_id] = references.reference_recording(self.db, track)
            except NotSupported:
                self.references_available = False
                return None
        return self._refs[track.source_id]


# --- parts ----------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Part:
    """A playlist as Sonara writes it: the whole source playlist, or one of its parts of at most 10,000 entries."""

    record: rec.PlaylistRecord
    number: int
    items: list[rec.PlaylistItem]

    @property
    def key(self) -> str:
        return (
            self.record.source_id
            if self.number == 1
            else f"{self.record.source_id}#part{self.number}"[: rec.ID_MAX]
        )

    @property
    def name(self) -> str:
        base = playlist_service.import_name(self.record.name)
        if self.number == 1:
            return base
        suffix = f" (part {self.number})"
        return base[: 200 - len(suffix)].rstrip() + suffix

    def digest(self) -> str:
        return mappings.source_hash({"name": self.record.name, "description": self.record.description,
                                     "folder": self.record.folder_path, "visibility": self.record.visibility,
                                     "items": [(i.position, i.track.source_id) for i in self.items]})  # fmt: skip


def parts_of(record: rec.PlaylistRecord) -> list[Part]:
    """A record split into parts of at most 10,000 entries (an adapter may hand over a part already: ``extra.part``)."""
    first = record.extra.get("part") if isinstance(record.extra, dict) else None
    number = first if isinstance(first, int) and 1 <= first <= 10_000 else 1
    items = sorted(record.items, key=lambda i: i.position)
    if not items:
        return [Part(record, number, [])]
    size = playlist_service.MAX_ENTRIES
    return [
        Part(record, number + n, items[start : start + size])
        for n, start in enumerate(range(0, len(items), size))
    ]


def _artists(track: rec.TrackRecord) -> str | None:
    return ", ".join(a for a in track.artists if a)[:500] or None


def _snapshot_title(track: rec.TrackRecord) -> str | None:
    if track.title:
        return track.title[:500]
    named = (
        track.path
        or (track.extra or {}).get("relative_path")
        or (track.extra or {}).get("url")
        or track.source_id
    )
    text = str(named or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return text[:500] or None


def _entry_key(track_id: uuid.UUID | None, external: uuid.UUID | None, title: str | None, artist: str | None
               ) -> tuple[str, str]:  # fmt: skip
    """What makes two entries "the same" for merging: the library track, else the recording a slot waits for, else
    its snapshot text."""
    if track_id is not None:
        return ("track", str(track_id))
    if external is not None:
        return ("recording", str(external))
    return ("text", f"{fold(title or '')}\x1f{fold(artist or '')}")


def _safe(value: str | None) -> str | None:
    """Text for a review payload: never a path or a URL with credentials (``events.clean`` refuses them)."""
    if not value:
        return value
    if _USERINFO.search(value):
        return None
    if _PATH_LIKE.search(value):
        return value.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or None
    return value


# --- writing --------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Write:
    """What one batch writes once at the end: mappings, journal entries and review items."""

    playlist_maps: list[mappings.MappingWrite] = field(default_factory=list)
    entry_maps: list[mappings.MappingWrite] = field(default_factory=list)
    created_playlists: list[str] = field(default_factory=list)
    created_entries: list[str] = field(default_factory=list)
    created_folders: list[str] = field(default_factory=list)
    unmatched: dict[str, tuple[rec.TrackRecord, list[dict[str, Any]]]] = field(default_factory=dict)


def _owner(ctx: StageContext) -> tuple[User | None, str | None]:
    if ctx.user_id is None:
        return None, "No Sonara account is mapped for this source account."
    owner = ctx.db.get(User, ctx.user_id)
    if owner is None:
        return None, "The Sonara account this source account is mapped to no longer exists."
    if not owner.has_permission("playlists.create"):
        return None, f"{owner.username} can't create playlists on this server."
    return owner, None


def _replace_approved(job: MigrationJob) -> bool:
    """Whether the job's approved preview listed replacing playlists (the approval then confirmed it)."""
    if job.approved_at is None:
        return False
    return any(isinstance(item, dict) and item.get("category") == "playlists" and item.get("kind") == "replace_playlists"
               for item in (job.preview or {}).get("destructive") or [])  # fmt: skip


def _ours(db: Session, mapping: MigrationSourceMapping | None, owner: User) -> Playlist | None:
    """The playlist an earlier run made (or merged into) from this source playlist, if it still exists."""
    if mapping is None:
        return None
    candidates = []
    if mapping.dest_type == "playlist" and mapping.dest_id is not None:
        candidates.append(mapping.dest_id)
    remembered = (mapping.details or {}).get("playlist_id")
    if isinstance(remembered, str):
        with suppress(ValueError):
            candidates.append(uuid.UUID(remembered))
    for candidate in candidates:
        playlist = db.get(Playlist, candidate)
        if (
            playlist is not None
            and playlist.owner_id == owner.id
            and playlist.kind in playlist_service.MANUAL_KINDS
        ):
            return playlist
    return None


def chosen_mode(mapping: MigrationSourceMapping | None) -> str | None:
    """How a person chose in the review queue to bring this source playlist into one of theirs (``merge``,
    ``append``, ``replace``; ``replaced`` once done), if they did."""
    value = (mapping.details or {}).get("review_mode") if mapping is not None else None
    return value if isinstance(value, str) else None


def _named(db: Session, owner: User, name: str, exclude: Iterable[uuid.UUID] = ()) -> Playlist | None:
    """The person's own manual playlist with this name (any case), the oldest first."""
    query = select(Playlist).where(Playlist.owner_id == owner.id, Playlist.kind.in_(playlist_service.MANUAL_KINDS),
                                   func.lower(Playlist.name) == name.lower())  # fmt: skip
    skip = list(exclude)
    if skip:
        query = query.where(Playlist.id.not_in(skip))
    return db.scalar(query.order_by(Playlist.created_at, Playlist.id).limit(1))


def _visibility(record: rec.PlaylistRecord, opts: Options, owner: User) -> str:
    if opts.visibility != "keep" or owner.kind == "demo":
        return "private"
    return {"public": "authenticated", "shared": "shared"}.get(record.visibility, "private")


def _description(record: rec.PlaylistRecord) -> str:
    text = record.description or ""
    if record.smart:
        return f"{SMART_LABEL}: this is a snapshot of its tracks when it was imported." + (
            f"\n\n{text}" if text else ""
        )
    return text


def _artwork(ctx: StageContext, url: str) -> bytes | None:
    """The source's artwork for a playlist, or None (never fails the playlist). The source's own client (with its
    credentials) only for the source's own host; anything else through ``core/outbound`` without credentials."""
    from sonara.core import outbound

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    base = urlsplit(ctx.source.base_url or "") if ctx.source.base_url else None
    try:
        if ctx.adapter_ctx.http is not None and base is not None and base.hostname == parts.hostname:
            response = ctx.adapter_ctx.http.request("GET", url, max_bytes=ARTWORK_MAX_BYTES)
        else:
            if parts.scheme != "https":
                return None
            _, response = outbound.fetch(url, allow_private=False, allow_http=False, max_bytes=ARTWORK_MAX_BYTES,
                                         timeout=15.0)  # fmt: skip
    except (SourceUnreachable, outbound.UnsafeDestination, OSError, ValueError):
        return None
    except Exception:
        return None
    if response.status_code != 200 or not response.content:
        return None
    return bytes(response.content)


def _entries_for(part: Part, resolver: Resolver) -> list[tuple[rec.PlaylistItem, playlist_service.BulkEntry]]:
    out = []
    for item in part.items:
        track = item.track
        track_id = resolver.track_id(track)
        external = None if track_id is not None else resolver.reference(track)
        out.append((item, playlist_service.BulkEntry(track_id=track_id, title=_snapshot_title(track),
                                                     artist=_artists(track), external_recording_id=external,
                                                     added_at=item.added_at)))  # fmt: skip
    return out


def _existing_keys(
    db: Session, playlist_id: uuid.UUID, only: set[uuid.UUID] | None = None
) -> Counter[tuple[str, str]]:
    rows = db.execute(select(PlaylistEntry.id, PlaylistEntry.track_id, PlaylistEntry.external_recording_id,
                             PlaylistEntry.title_snapshot, PlaylistEntry.artist_snapshot)
                      .where(PlaylistEntry.playlist_id == playlist_id))  # fmt: skip
    counts: Counter[tuple[str, str]] = Counter()
    for entry_id, track_id, external, title, artist in rows:
        if only is None or entry_id in only:
            counts[_entry_key(track_id, external, title, artist)] += 1
    return counts


def _missing(planned: list[tuple[rec.PlaylistItem, playlist_service.BulkEntry]], have: Counter[tuple[str, str]]
             ) -> list[tuple[rec.PlaylistItem, playlist_service.BulkEntry]]:  # fmt: skip
    """The planned entries beyond what ``have`` already counts, in order (count-aware)."""
    used: Counter[tuple[str, str]] = Counter()
    out = []
    for item, entry in planned:
        key = _entry_key(entry.track_id, entry.external_recording_id, entry.title, entry.artist)
        if used[key] < have[key]:
            used[key] += 1
            continue
        out.append((item, entry))
    return out


def _entry_ids_of_source(
    db: Session, ctx: StageContext, part: Part, playlist_id: uuid.UUID
) -> set[uuid.UUID]:
    """The entries of ``playlist_id`` this source playlist put there on earlier runs (its entry mappings)."""
    keys = [f"{part.record.source_id}#{i.position}" for i in part.items]
    found = mappings.get_many(
        ctx.db, ctx.source.id, "playlist_entry", keys, source_user_id=ctx.scope.source_user_id
    )
    ids = [m.dest_id for m in found.values() if m.dest_type == "playlist_entry" and m.dest_id is not None]
    if not ids:
        return set()
    return set(db.scalars(select(PlaylistEntry.id).where(PlaylistEntry.playlist_id == playlist_id,
                                                         PlaylistEntry.id.in_(ids))))  # fmt: skip


def _fill_slots(ctx: StageContext, part: Part, playlist: Playlist, resolver: Resolver) -> int:
    """Empty slots this source made in ``playlist`` whose recording resolves now get their track (journaled)."""
    keys = {f"{part.record.source_id}#{i.position}": i for i in part.items}
    found = mappings.get_many(
        ctx.db, ctx.source.id, "playlist_entry", list(keys), source_user_id=ctx.scope.source_user_id
    )
    wanted: dict[uuid.UUID, uuid.UUID] = {}
    for key, mapping in found.items():
        item = keys.get(key)
        if item is None or mapping.dest_id is None or mapping.dest_type != "playlist_entry":
            continue
        track_id = resolver.track_id(item.track)
        if track_id is not None:
            wanted[mapping.dest_id] = track_id
    if not wanted:
        return 0
    empty = list(ctx.db.scalars(select(PlaylistEntry.id).where(PlaylistEntry.playlist_id == playlist.id,
                                                               PlaylistEntry.id.in_(list(wanted)),
                                                               PlaylistEntry.track_id.is_(None))))  # fmt: skip
    for entry_id in empty:
        ctx.db.execute(
            update(PlaylistEntry).where(PlaylistEntry.id == entry_id).values(track_id=wanted[entry_id])
        )
        ctx.journal("updated", "playlist_entries", entry_id, before={"track_id": None})
    return len(empty)


def _entry_mapping(ctx: StageContext, part: Part, item: rec.PlaylistItem, entry: playlist_service.BulkEntry,
                   entry_id: uuid.UUID | None, resolver: Resolver, playlist_id: uuid.UUID) -> mappings.MappingWrite:  # fmt: skip
    found = resolver.resolution(item.track)
    usable = entry.track_id is not None
    return mappings.MappingWrite(entity_type="playlist_entry", source_entity_id=f"{part.record.source_id}#{item.position}",
                                 source_user_id=ctx.scope.source_user_id,
                                 dest_type="playlist_entry" if entry_id is not None else None, dest_id=entry_id,
                                 external_recording_id=entry.external_recording_id,
                                 state=found.state if usable and found is not None else "unmatched",
                                 confidence=found.confidence if usable and found is not None else None,
                                 method=found.method if usable and found is not None else None,
                                 details={"playlist_id": str(playlist_id), "track": item.track.source_id[:512]})  # fmt: skip


def _note_unmatched(
    write: _Write, part: Part, planned: list[tuple[rec.PlaylistItem, playlist_service.BulkEntry]]
) -> int:
    count = 0
    for item, entry in planned:
        if entry.track_id is not None:
            continue
        count += 1
        _, where = write.unmatched.setdefault(item.track.source_id, (item.track, []))
        if len(where) < REVIEW_PLAYLISTS_MAX:
            where.append({"name": part.name, "position": item.position + 1})
    return count


def _add(ctx: StageContext, write: _Write, part: Part, playlist: Playlist, owner: User, resolver: Resolver,
         chosen: list[tuple[rec.PlaylistItem, playlist_service.BulkEntry]], result: BatchResult) -> list[uuid.UUID]:  # fmt: skip
    """Append ``chosen`` (within the playlist's room) and map them; the rest of a full playlist are item failures."""
    room = playlist_service.room_left(ctx.db, playlist)
    if len(chosen) > room:
        result.fail(part.key, f"{playlist.name} is full ({playlist_service.MAX_ENTRIES} entries): "
                              f"{len(chosen) - room} entries weren't added.", "PlaylistRecord")  # fmt: skip
        chosen = chosen[:room]
    ids = playlist_service.bulk_add_entries(ctx.db, playlist, [e for _, e in chosen], added_by_id=owner.id,
                                            change_source="migration")  # fmt: skip
    write.created_entries.extend(str(i) for i in ids)
    for (item, entry), entry_id in zip(chosen, ids, strict=True):
        write.entry_maps.append(_entry_mapping(ctx, part, item, entry, entry_id, resolver, playlist.id))
    return ids


def _create(ctx: StageContext, write: _Write, part: Part, owner: User, opts: Options, resolver: Resolver,
            planned: list[tuple[rec.PlaylistItem, playlist_service.BulkEntry]], result: BatchResult,
            folder_cache: dict[tuple[uuid.UUID | None, str], uuid.UUID]) -> None:  # fmt: skip
    """A new playlist for the part, in its folder (created where missing), with its artwork and entries."""
    folder_id = None
    flattened = False
    record = part.record
    if opts.folders and record.folder_path:
        folder_id, created, flattened = playlist_service.bulk_folder(
            ctx.db, owner, record.folder_path, cache=folder_cache
        )
        write.created_folders.extend(str(f) for f in created)
    playlist = playlist_service.bulk_create(ctx.db, owner, name=part.name, description=_description(record),
                                            folder_id=folder_id, visibility=_visibility(record, opts, owner),
                                            created_at=record.created_at)  # fmt: skip
    write.created_playlists.append(str(playlist.id))
    artwork = False
    if opts.artwork and record.artwork_url and part.number == 1:
        data = _artwork(ctx, record.artwork_url)
        artwork = data is not None and playlist_service.import_cover(ctx.db, playlist, data)
    _add(ctx, write, part, playlist, owner, resolver, planned, result)
    _note_unmatched(write, part, planned)
    result.imported += 1
    result.matched += sum(1 for _, e in planned if e.track_id is not None)
    playlist_service._recount(ctx.db, playlist)
    extra: dict[str, Any] = {"flattened_folder": True} if flattened else {}
    if record.artwork_url and not artwork:
        extra["artwork"] = "not imported"
    _map_playlist(ctx, write, part, state="exact", playlist=playlist, digest=part.digest(), extra=extra)


def _map_playlist(ctx: StageContext, write: _Write, part: Part, *, state: str, playlist: Playlist | None,
                  digest: str, extra: dict[str, Any] | None = None) -> None:  # fmt: skip
    # the category that wrote it: smart-playlist snapshots share the ``playlist`` type, and removal marking at
    # finalize must never flag another category's playlists (``reports._mark_removals``)
    details: dict[str, Any] = {"entries": len(part.items), "part": part.number, "category": ctx.category}
    if playlist is not None:
        details.update(playlist_id=str(playlist.id), name=playlist.name)
    if part.record.created_at is not None:
        details["source_created_at"] = part.record.created_at.isoformat()
    if part.record.updated_at is not None:
        details["source_updated_at"] = part.record.updated_at.isoformat()
    fmt = part.record.extra.get("format") if isinstance(part.record.extra, dict) else None
    if isinstance(fmt, str):
        details["format"] = fmt[:32]
    details.update(extra or {})
    write.playlist_maps.append(mappings.MappingWrite(entity_type="playlist", source_entity_id=part.key,
                                                     source_user_id=ctx.scope.source_user_id,
                                                     dest_type="playlist" if playlist is not None else None,
                                                     dest_id=playlist.id if playlist is not None else None,
                                                     state=state, source_hash=digest, details=details))  # fmt: skip


def _conflict_review(ctx: StageContext, part: Part, target: Playlist, owner: User) -> None:
    mapping = mappings.upsert(ctx.db, ctx.source.id, "playlist", part.key, source_user_id=ctx.scope.source_user_id,
                              state="review", job_id=ctx.job.id)  # fmt: skip
    reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=owner.id, kind="playlist_conflict",
                source_key=part.key, category=ctx.category, mapping_id=mapping.id,
                payload={"name": _safe(part.name), "entries": len(part.items), "existing_playlist_id": target.id,
                         "existing_name": _safe(target.name), "existing_entries": target.entry_count},
                actions=["keep_separate", "choose", "skip", "defer"])  # fmt: skip


def _into(ctx: StageContext, write: _Write, part: Part, target: Playlist, owner: User, resolver: Resolver,
          planned: list[tuple[rec.PlaylistItem, playlist_service.BulkEntry]], mode: str, result: BatchResult,
          filled: int = 0, extra: dict[str, Any] | None = None) -> None:  # fmt: skip
    """Bring the source's entries into an existing playlist: ``merge``, ``append`` or ``replace`` (approved)."""
    replaced = False
    if mode == "merge":
        chosen = _missing(planned, _existing_keys(ctx.db, target.id))
    elif mode == "append":
        chosen = _missing(
            planned, _existing_keys(ctx.db, target.id, _entry_ids_of_source(ctx.db, ctx, part, target.id))
        )
    else:
        current = _existing_keys(ctx.db, target.id)
        if not _missing(planned, current) and sum(current.values()) == len(planned):
            chosen = []  # it holds exactly the source's entries already
        else:
            from sonara.services.vault import revisions_playlists

            revisions_playlists.capture_playlist(ctx.db, target, None, "Before a migration replaced its entries",
                                                 significant=True, source="migration")  # fmt: skip
            before = playlist_service.entry_rows(ctx.db, target.id)
            ctx.journal("replaced", "playlists", target.id, before={"entries": before, "name": target.name})
            from sonara.services.vault import protection

            operation = protection.guard(ctx.db, "playlist.replace", actor_id=ctx.job.owner_id,
                                         origin=protection.current_origin(), entities=[("playlist", str(target.id))],
                                         summary="Replacing a playlist's entries with an imported playlist's")  # fmt: skip
            ctx.db.execute(delete(PlaylistEntry).where(PlaylistEntry.playlist_id == target.id))
            ctx.db.flush()
            protection.finish(ctx.db, operation.id, status="completed")
            chosen, replaced = planned, True
    ids = _add(ctx, write, part, target, owner, resolver, chosen, result)
    _note_unmatched(write, part, chosen)
    result.matched += sum(1 for _, e in chosen if e.track_id is not None)
    if ids or replaced or filled:
        result.merged += 1
        playlist_service._recount(ctx.db, target)
    else:
        result.duplicates_prevented += 1
    _map_playlist(
        ctx,
        write,
        part,
        state="exact",
        playlist=target,
        digest=part.digest(),
        extra={"mode": mode, **(extra or {})},
    )


def _write_part(ctx: StageContext, write: _Write, part: Part, owner: User, opts: Options, resolver: Resolver,
                mapping: MigrationSourceMapping | None, result: BatchResult,
                folder_cache: dict[tuple[uuid.UUID | None, str], uuid.UUID], replace_ok: bool) -> None:  # fmt: skip
    planned = _entries_for(part, resolver)
    decision = mapping.decision if mapping is not None else None
    if decision in ("skip", "rejected"):
        result.skipped += 1
        _map_playlist(ctx, write, part, state="skipped", playlist=None, digest=part.digest())
        return
    ours = _ours(ctx.db, mapping, owner)
    if ours is not None:
        # an earlier run's playlist (or the one a person chose): kept up to date, never asked about again
        mode = opts.conflict
        if (
            decision in ("confirmed", "separate")
            or mode in ("separate", "ask")
            or (mode == "replace" and not replace_ok)
        ):
            mode = "merge"
        extra: dict[str, Any] | None = None
        chosen = chosen_mode(mapping) if decision == "confirmed" else None
        if chosen == "append":
            mode = "append"
        elif chosen == "replace":
            # a person chose to replace its entries in the review queue (an administrator, confirming it): once,
            # journaled for rollback; later runs keep it up to date like any chosen playlist
            mode, extra = "replace", {"review_mode": "replaced"}
        if mode == "skip":
            result.skipped += 1
            _map_playlist(ctx, write, part, state="exact", playlist=ours, digest=part.digest())
            return
        filled = _fill_slots(ctx, part, ours, resolver)
        result.matched += filled
        _into(ctx, write, part, ours, owner, resolver, planned, mode, result, filled, extra)
        return
    target = None if decision in ("separate", "confirmed") else _named(ctx.db, owner, part.name)
    mode = opts.conflict
    if mode == "replace" and not replace_ok:
        mode = "ask"
    if target is None or mode == "separate":
        _create(ctx, write, part, owner, opts, resolver, planned, result, folder_cache)
    elif mode == "skip":
        result.skipped += 1
        _map_playlist(ctx, write, part, state="skipped", playlist=None, digest=part.digest(),
                      extra={"existing_playlist_id": str(target.id)})  # fmt: skip
    elif mode == "ask":
        _conflict_review(ctx, part, target, owner)
        result.review += 1
        _map_playlist(ctx, write, part, state="review", playlist=None, digest=part.digest(),
                      extra={"existing_playlist_id": str(target.id)})  # fmt: skip
    else:
        _into(ctx, write, part, target, owner, resolver, planned, mode, result)


def _flush(ctx: StageContext, write: _Write, owner: User, opts: Options, resolver: Resolver) -> int:
    """Mappings, journal entries and review items of the batch. Returns how many review items were added."""
    db = ctx.db
    ids = mappings.upsert_many(db, ctx.source.id, write.playlist_maps, job_id=ctx.job.id)
    playlist_mapping = {
        str(w.dest_id): ids.get(w.key()) for w in write.playlist_maps if w.dest_id is not None
    }
    entry_ids = mappings.upsert_many(db, ctx.source.id, write.entry_maps, job_id=ctx.job.id)
    entry_mapping = {
        str(w.dest_id): entry_ids.get(w.key()) for w in write.entry_maps if w.dest_id is not None
    }
    from sonara.services.migrate import journal

    journal.record_many(db, ctx.job, "created", "playlist_folders", write.created_folders, category=ctx.category,
                        stage=ctx.stage.stage)  # fmt: skip
    journal.record_many(db, ctx.job, "created", "playlists", write.created_playlists,
                        mapping_ids={k: v for k, v in playlist_mapping.items() if v is not None},
                        category=ctx.category, stage=ctx.stage.stage)  # fmt: skip
    journal.record_many(db, ctx.job, "created", "playlist_entries", write.created_entries,
                        mapping_ids={k: v for k, v in entry_mapping.items() if v is not None},
                        category=ctx.category, stage=ctx.stage.stage)  # fmt: skip
    added = 0
    if opts.review_unmatched:
        for key, (track, where) in write.unmatched.items():
            found = resolver.resolution(track)
            # the recording's own mapping (the decision lands where identity resolution reads it)
            item = reviews.add(db, job=ctx.job, source_id=ctx.source.id, owner_id=owner.id, kind="unmatched_recording",
                               source_key=key, category=ctx.category,
                               mapping_id=found.mapping_id if found is not None else None,
                               payload={"title": _safe(track.title), "artists": [_safe(a) for a in track.artists[:10]],
                                        "album": _safe(track.album), "isrc": track.isrc,
                                        "musicbrainz_recording_id": track.musicbrainz_recording_id, "playlists": where,
                                        "entity_type": "track", "source_user_id": ctx.scope.source_user_id},
                               actions=["search", "choose", "create_wishlist", "skip", "defer"])  # fmt: skip
            added += int(item is not None)
    return added


def write_playlists(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Write a batch of ``PlaylistRecord`` s for ``ctx.scope`` (see the module docstring)."""
    result = BatchResult()
    owner, problem = _owner(ctx)
    playlists = [r for r in records if isinstance(r, rec.PlaylistRecord)]
    for other in records:
        if not isinstance(other, rec.PlaylistRecord):
            result.fail(str(getattr(other, "source_id", "?")), "not a playlist", type(other).__name__)
    if owner is None:
        for record in playlists:
            result.fail(record.source_id, problem or "No Sonara account.", "PlaylistRecord")
        return result
    opts = options_of(ctx.options)
    resolver = Resolver(ctx.db, ctx.source, source_user_id=ctx.scope.source_user_id, job=ctx.job)
    resolver.resolve(item.track for record in playlists for item in record.items)
    parts = [part for record in playlists for part in parts_of(record)]
    existing = mappings.get_many(ctx.db, ctx.source.id, "playlist", [p.key for p in parts],
                                 source_user_id=ctx.scope.source_user_id)  # fmt: skip
    write = _Write()
    folder_cache: dict[tuple[uuid.UUID | None, str], uuid.UUID] = {}
    replace_ok = opts.conflict == "replace" and _replace_approved(ctx.job)
    for part in parts:
        _write_part(
            ctx, write, part, owner, opts, resolver, existing.get(part.key), result, folder_cache, replace_ok
        )
    result.review += _flush(ctx, write, owner, opts, resolver)
    return result


def finish(ctx: StageContext) -> None:
    """Once per person after all pages: one library refresh on their devices (the sidebar lists the new playlists)."""
    if ctx.user_id is None:
        return
    from sonara.services import events

    events.after_commit(ctx.db, [ctx.user_id], "workspace.updated", {"what": "library"})


# --- preview --------------------------------------------------------------------------------------------------------


def estimate(pctx: PreviewContext) -> CategoryEstimate:
    """Playlists, entries, unmatched entries (with their positions), conflicts and splits, without writing."""
    base = pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)
    if base.unavailable:
        return base
    opts = options_of(pctx.options)
    deadline = time.monotonic() + ESTIMATE_BUDGET_S
    playlists = entries = splits = conflicts = flattened = smart = 0
    complete = True
    targets: list[str] = []
    split_names: list[str] = []
    sample: list[tuple[rec.PlaylistItem, Part]] = []
    sample_user = pctx.users[0].source_user_id if pctx.users else ""
    for scope in pctx.users:
        owner = pctx.db.get(User, scope.user_id) if scope.user_id is not None else None
        try:
            for page in pctx.adapter.iter_records(pctx.adapter_ctx, pctx.category, None,
                                                  source_user_id=scope.source_user_id):  # fmt: skip
                for record in page.records:
                    if not isinstance(record, rec.PlaylistRecord):
                        continue
                    playlists += 1
                    smart += int(record.smart)
                    entries += len(record.items)
                    flattened += int(len(record.folder_path) > playlist_service.MAX_FOLDER_DEPTH)
                    parts = parts_of(record)
                    if len(parts) > 1 or parts[0].number > 1:
                        splits += 1
                        if len(split_names) < 10:
                            split_names.append(playlist_service.import_name(record.name))
                    for part in parts:
                        if scope.source_user_id == sample_user and len(sample) < ESTIMATE_SAMPLE:
                            sample.extend(
                                (item, part) for item in part.items[: ESTIMATE_SAMPLE - len(sample)]
                            )
                        found = _estimate_target(pctx, part, owner, scope.source_user_id, opts)
                        if found is not None:
                            conflicts += 1
                            if len(targets) < 10:
                                targets.append(found)
                if time.monotonic() > deadline:
                    complete = page.cursor is None
                    break
        except SourceUnreachable as exc:
            base.warnings.append(f"The source couldn't be read for the preview: {exc.message}")
            complete = False
        if not complete:
            break
    estimate = base
    if complete:
        estimate.records = playlists
    estimate.conflicts = conflicts or None
    details = dict(estimate.details)
    details.update(playlists=playlists, entries=entries, complete=complete, conflict_mode=opts.conflict,
                   splits=splits, split_examples=split_names, conflict_examples=targets, flattened_folders=flattened,
                   smart_snapshots=smart)  # fmt: skip
    if splits:
        estimate.warnings.append(f"{splits} playlist(s) have more than {playlist_service.MAX_ENTRIES:,} entries and "
                                 "are split into parts (\"Name (part 2)\" and so on).")  # fmt: skip
    if flattened:
        estimate.warnings.append(f"{flattened} playlist(s) sit in folders nested deeper than "
                                 f"{playlist_service.MAX_FOLDER_DEPTH} levels: the deepest folders are joined into "
                                 "one.")  # fmt: skip
    if smart:
        estimate.warnings.append(f"{smart} smart playlist(s) are imported as snapshots of their tracks: "
                                 f"{SMART_LABEL.lower()}.")  # fmt: skip
    chosen = _chosen_replacements(pctx)
    if chosen:
        estimate.warnings.append(f"{chosen} playlist(s) you chose in the review queue get their entries replaced by "
                                 "the source's (the current entries are kept for rollback).")  # fmt: skip
    if opts.conflict == "replace" and (conflicts or not complete):
        count = f"{conflicts} existing playlist(s)" if complete else "existing playlists with the same names"
        estimate.destructive.append({"kind": "replace_playlists", "count": conflicts if complete else None,
                                     "examples": targets,
                                     "text": f"Replaces the entries of {count} with the source's (the current entries "
                                             "are kept for rollback)."})  # fmt: skip
    _estimate_matching(pctx, sample, details, estimate, sample_user)
    estimate.details = details
    return estimate


def _chosen_replacements(pctx: PreviewContext) -> int:
    """Playlists a person chose in the review queue to have replaced on the next run (not done yet)."""
    return int(pctx.db.scalar(select(func.count()).select_from(MigrationSourceMapping).where(
        MigrationSourceMapping.source_id == pctx.source.id, MigrationSourceMapping.entity_type == "playlist",
        MigrationSourceMapping.decision == "confirmed",
        MigrationSourceMapping.details["review_mode"].astext == "replace")) or 0)  # fmt: skip


def _estimate_target(pctx: PreviewContext, part: Part, owner: User | None, source_user_id: str, opts: Options
                     ) -> str | None:  # fmt: skip
    """The name of the existing playlist the conflict mode applies to (None: a new playlist, or an earlier run's own
    playlist that is simply kept up to date)."""
    if owner is None:
        return None
    mapping = mappings.get(pctx.db, pctx.source.id, "playlist", part.key, source_user_id=source_user_id)
    if mapping is not None and mapping.decision is not None:
        return None
    ours = _ours(pctx.db, mapping, owner)
    if ours is not None:
        return ours.name if opts.conflict == "replace" else None
    named = _named(pctx.db, owner, part.name)
    return named.name if named is not None else None


def _estimate_matching(pctx: PreviewContext, sample: list[tuple[rec.PlaylistItem, Part]], details: dict[str, Any],
                       estimate: CategoryEstimate, source_user_id: str) -> None:  # fmt: skip
    """Expected matches (``identity.estimate``) and the unmatched entries of a sample with their positions."""
    tracks = list({item.track.source_id: item.track for item, _ in sample}.values())
    if not tracks:
        return
    try:
        counts = identity.estimate(pctx.db, pctx.source, tracks, budget_s=10.0)
    except NotSupported:
        estimate.warnings.append("Recording matching isn't available on this server yet: every entry would be kept as "
                                 "an unmatched slot until it is.")  # fmt: skip
        details["matching"] = None
        return
    details["matching"] = counts
    estimate.matched = int(counts.get("exact", 0)) + int(counts.get("verified", 0))
    estimate.unmatched = int(counts.get("unmatched", 0)) + int(counts.get("conflicting", 0))
    estimate.review = int(counts.get("candidate", 0)) or None
    resolver = Resolver(
        pctx.db, pctx.source, source_user_id=source_user_id, job=pctx.job, write_mappings=False
    )
    resolver.resolve(item.track for item, _ in sample[:500])
    if not resolver.available:
        return
    unmatched: list[dict[str, Any]] = []
    for item, part in sample[:500]:
        if resolver.track_id(item.track) is None and len(unmatched) < UNMATCHED_PREVIEW_MAX:
            unmatched.append({"playlist": part.name, "position": item.position + 1, "title": item.track.title,
                              "artists": item.track.artists[:5], "album": item.track.album})  # fmt: skip
    details["unmatched_examples"] = unmatched


# --- rollback -------------------------------------------------------------------------------------------------------


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _ids(entries: Iterable[MigrationJournalEntry]) -> set[uuid.UUID]:
    return {i for i in (_uuid(e.target_id) for e in entries) if i is not None}


def rollback(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> RollbackOutcome:
    """Undo what the job wrote: playlists it created (unless someone renamed them or added entries since), entries it
    added to existing playlists, replaced contents (put back unless changed since), filled slots, and folders it
    created once they're empty. Nothing anyone else created is removed."""
    out = RollbackOutcome()
    by_table: dict[str, list[MigrationJournalEntry]] = defaultdict(list)
    for entry in entries:
        by_table[entry.target_table].append(entry)
    created_entries = {e.target_id: e for e in by_table["playlist_entries"] if e.op == "created"}
    job_entry_ids = _ids(created_entries.values())
    handled: set[uuid.UUID] = set()
    touched: set[uuid.UUID] = set()
    removed_playlists: set[uuid.UUID] = set()
    emptied: set[uuid.UUID] = set()  # playlists whose imported entries all go
    taken_out: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)

    def current_of(playlist_id: uuid.UUID) -> set[uuid.UUID]:
        return set(db.scalars(select(PlaylistEntry.id).where(PlaylistEntry.playlist_id == playlist_id)))

    def journal_of(entry_ids: set[uuid.UUID]) -> list[MigrationJournalEntry]:
        return [created_entries[str(i)] for i in entry_ids & job_entry_ids if str(i) in created_entries]

    for entry in [e for e in by_table["playlists"] if e.op == "replaced"]:
        playlist_id = _uuid(entry.target_id)
        playlist = db.get(Playlist, playlist_id) if playlist_id else None
        if playlist is None:
            out.reverted.append(entry.id)
            continue
        current = current_of(playlist.id)
        mine = journal_of(current)
        if current - job_entry_ids:
            out.kept_modified.append(entry.id)
            out.notes.append(
                f"{playlist.name}: changed since it was replaced, so its previous entries weren't put back."
            )
            continue
        if not dry_run:
            from sonara.services.vault import revisions_playlists

            revisions_playlists.capture_playlist(db, playlist, None, "Before a migration rollback put its entries back",
                                                 significant=True, source="migration")  # fmt: skip
            playlist_service.restore_entries(db, playlist, list((entry.before or {}).get("entries") or []))
            touched.add(playlist.id)
            emptied.add(playlist.id)
        out.reverted.append(entry.id)
        out.reverted.extend(e.id for e in mine)
        handled |= _ids(mine)
    for entry in [e for e in by_table["playlists"] if e.op == "created"]:
        playlist_id = _uuid(entry.target_id)
        playlist = db.get(Playlist, playlist_id) if playlist_id else None
        if playlist is None:
            out.reverted.append(entry.id)
            continue
        current = current_of(playlist.id)
        mine = journal_of(current)
        handled |= _ids(mine)
        if current - job_entry_ids or _renamed(db, playlist):
            out.kept_modified.append(entry.id)
            out.kept_modified.extend(e.id for e in mine)
            out.notes.append(f"{playlist.name}: kept, it was changed after the import.")
            continue
        removed_playlists.add(playlist.id)
        if not dry_run:
            emptied.add(playlist.id)
            db.delete(playlist)
            db.flush()
        out.reverted.append(entry.id)
        out.reverted.extend(e.id for e in mine)
    for key, entry in created_entries.items():
        entry_id = _uuid(key)
        if entry_id is None or entry_id in handled:
            continue
        row = db.get(PlaylistEntry, entry_id)
        if row is not None and not dry_run:
            touched.add(row.playlist_id)
            if row.track_id is not None:
                taken_out[row.playlist_id].append(row.track_id)
            db.delete(row)
        out.reverted.append(entry.id)
    for entry in [e for e in by_table["playlist_entries"] if e.op == "updated"]:
        entry_id = _uuid(entry.target_id)
        row = db.get(PlaylistEntry, entry_id) if entry_id else None
        if row is not None and row.track_id is not None and not dry_run:
            row.track_id = None  # the slot this run filled is empty again
            touched.add(row.playlist_id)
        out.reverted.append(entry.id)
    if not dry_run:
        from sonara.services import preference_changes

        db.flush()
        if emptied:
            preference_changes.migration_undone(db, "playlist_added", playlist_ids=emptied)
        for playlist_id, tracks in taken_out.items():
            preference_changes.migration_undone(
                db, "playlist_added", entity_ids=tracks, playlist_ids=[playlist_id]
            )
        for playlist_id in touched:
            playlist = db.get(Playlist, playlist_id)
            if playlist is not None:
                playlist_service._recount(db, playlist)
    removed_folders: set[uuid.UUID] = set()
    pending = list(by_table["playlist_folders"])
    while (
        pending
    ):  # a folder goes once its subfolders went (entries of one batch share a time: no order to rely on)
        kept: list[MigrationJournalEntry] = []
        for entry in pending:
            folder_id = _uuid(entry.target_id)
            folder = db.get(PlaylistFolder, folder_id) if folder_id else None
            if folder is None or folder.id in removed_folders:
                out.reverted.append(entry.id)
                continue
            playlists = (
                set(db.scalars(select(Playlist.id).where(Playlist.folder_id == folder.id)))
                - removed_playlists
            )
            children = set(db.scalars(select(PlaylistFolder.id).where(PlaylistFolder.parent_id == folder.id)))
            if playlists or children - removed_folders:
                kept.append(entry)
                continue
            removed_folders.add(folder.id)
            if not dry_run:
                db.delete(folder)
                db.flush()
            out.reverted.append(entry.id)
        if len(kept) == len(pending):
            out.kept_referenced.extend(e.id for e in kept)
            break
        pending = kept
    return out


def _renamed(db: Session, playlist: Playlist) -> bool:
    """Whether someone renamed an imported playlist (its mapping remembers the name it was given)."""
    for mapping in mappings.by_dest(db, "playlist", playlist.id):
        name = (mapping.details or {}).get("name")
        if isinstance(name, str) and name != playlist.name:
            return True
    return False


register_category("playlists", estimate=estimate, apply=write_playlists, finish=finish, rollback=rollback,
                  batch_size=BATCH_SIZE)  # fmt: skip

__all__ = ["BATCH_SIZE", "SMART_LABEL", "Options", "Part", "Resolver", "estimate", "finish", "options_of", "parts_of",
           "rollback", "write_playlists"]  # fmt: skip
