"""Metadata conflicts (builder MI; decisions §7, spec §54.16): source metadata as ``track_sources`` rows
``mig:<adapter>`` (unverified unless identifier-backed), the metadata policies with per-field rules, manual edits and
locks protected, applied through ``metadata_change_sets`` (undoable), never file tags; artwork only when better.
MI registers the ``metadata`` and ``artwork`` categories.

**What is stored.** Every matched recording gets a ``track_sources`` row named ``mig:<adapter>`` (provenance, MX35):
its top-level values are the fields the policy applied (so re-resolving the track, after an unlock or a precedence
change, comes to the same values), ``values["candidates"]`` holds what the source said that wasn't applied (resolution
reads only known field names, so candidates never take effect on their own). The row is ``verified`` only when the
match is identifier-backed (MusicBrainz recording, ISRC or a global provider id: MD36) and the policy prefers the
source or verified data.

**Policies** (``plan.metadata_policy``: ``mode`` and per-field ``fields``; ``override_locks`` lists fields where an
administrator lets the source past a lock): ``preserve`` changes nothing (default); ``fill_missing`` and
``prefer_providers`` fill empty fields only; ``prefer_source`` applies the source's differing values and locks them
(so scans and enrichment keep them, and a later sync of the same source may update them: a lock this migration set
isn't a person's edit); ``prefer_verified`` does that for identifier-backed matches on fields no authoritative
provider set, and fills otherwise; ``merge_compatible`` fills scalars and adds credited artists when the source's
list contains Sonara's; ``ask`` fills empty fields and puts every other difference in a ``metadata_conflict`` review
item. A field a person edited (locked) is never touched unless listed in ``override_locks``. Genres from the source
join the track's genres from its other sources (the classifier merges them; ``preserve`` keeps them out).

Fields: title, artists, album (with album artist), track and disc number, year, ISRC, explicit, composer
(``extra["composer"]``) and genres. Applied changes go through ``editor.apply_source_values`` in one change set per
batch (source ``migration``), journaled per track with ``change_set_id``; rollback undoes the change set, which keeps
(``kept_modified``) what someone changed again since.

**Artwork** (``artwork`` category): ``extra["artwork_url"]`` of a matched recording becomes its album's cover only when
the album has none or the new image has more pixels (MD37), the album's artwork isn't locked, and the image is valid
(``artwork_service.store_image``, source ``migration``). URLs on the source's own server go through the source's
client (its credentials); any other address through a client without them, under the source's network policy.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artwork,
    MetadataChangeSet,
    MetadataHistory,
    MetadataLock,
    MigrationJob,
    MigrationJournalEntry,
    Track,
    TrackSource,
    User,
)
from sonara.services.migrate.base import NotSupported, SourceUnreachable
from sonara.services.migrate.engine import BatchResult, StageContext
from sonara.services.migrate.records import TrackRecord

logger = logging.getLogger("sonara.migrate.metadata")

POLICIES = ("preserve", "prefer_source", "prefer_verified", "fill_missing", "merge_compatible", "prefer_providers",
            "ask")  # fmt: skip
FIELDS = (
    "title",
    "artists",
    "album",
    "track_number",
    "disc_number",
    "year",
    "isrc",
    "explicit",
    "composer",
    "genres",
)
PREFERRING = ("prefer_source", "prefer_verified")
IDENTIFIER_METHODS = ("mbid", "isrc", "provider_id")
UNKNOWN = {"unknown artist", "unknown album", "untitled", ""}
ARTWORK_MAX_BYTES = 20 * 1024 * 1024


def source_name(adapter: str) -> str:
    """The ``track_sources.source`` of a migration source (at most 32 characters)."""
    name = f"mig:{adapter}"
    if len(name) <= 32:
        return name
    return "mig:" + adapter[:19] + "~" + hashlib.sha256(adapter.encode()).hexdigest()[:8]


@dataclass(slots=True)
class Policy:
    mode: str = "preserve"
    fields: dict[str, str] = field(default_factory=dict)
    override_locks: frozenset[str] = frozenset()

    def of(self, name: str) -> str:
        value = self.fields.get(name, self.mode)
        return value if value in POLICIES else "preserve"

    def any_preferring(self) -> bool:
        return self.mode in PREFERRING or any(v in PREFERRING for v in self.fields.values())


def policy_of(plan: Any) -> Policy:
    raw = dict(getattr(plan, "metadata_policy", None) or {})
    mode = raw.get("mode") if raw.get("mode") in POLICIES else "preserve"
    fields = {str(k): str(v) for k, v in dict(raw.get("fields") or {}).items() if v in POLICIES}
    return Policy(
        mode=str(mode),
        fields=fields,
        override_locks=frozenset(str(f) for f in raw.get("override_locks") or []),
    )


@dataclass(slots=True)
class Decision:
    """What the policy does with one record's values on its track."""

    sets: dict[str, Any] = field(default_factory=dict)  # applied and locked (the source wins)
    fills: dict[str, Any] = field(default_factory=dict)  # applied where Sonara had nothing
    candidates: dict[str, Any] = field(default_factory=dict)  # kept, not applied
    conflicts: dict[str, dict[str, Any]] = field(default_factory=dict)  # for a person (``ask``)
    locked: list[str] = field(default_factory=list)  # skipped: a person's edit
    genres: list[str] = field(default_factory=list)  # joined through the source row

    def applied(self) -> dict[str, Any]:
        return {**self.fills, **self.sets}


# --- reading values -----------------------------------------------------------------------------------------------


def _clean(value: Any) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _fold(value: Any) -> str:
    from sonara.services.library.text import fold

    return fold(_clean(value))


def source_values(record: TrackRecord) -> dict[str, Any]:
    """What a record says, in Sonara's field shapes (values a field can't take are left out)."""
    from sonara.services.library.catalog import _isrc

    out: dict[str, Any] = {}
    title = _clean(record.title)[:500]
    if title:
        out["title"] = title
    artists = [n for n in dict.fromkeys(_clean(a)[:500] for a in record.artists) if n][:20]
    if artists:
        out["artists"] = artists
    album = _clean(record.album)[:500]
    if album:
        out["album"] = (album, _clean(record.album_artist)[:500] or None)
    if isinstance(record.track_number, int) and 1 <= record.track_number <= 999:
        out["track_number"] = record.track_number
    if isinstance(record.disc_number, int) and 1 <= record.disc_number <= 99:
        out["disc_number"] = record.disc_number
    if isinstance(record.year, int) and 1000 <= record.year <= 2100:
        out["year"] = record.year
    if record.isrc and (code := _isrc(str(record.isrc))):
        out["isrc"] = code
    if isinstance(record.explicit, bool):
        out["explicit"] = record.explicit
    composer = _clean((record.extra or {}).get("composer"))[:500] if isinstance(record.extra, dict) else ""
    if composer:
        out["composer"] = composer
    genres = [g for g in dict.fromkeys(_clean(g)[:100] for g in record.genres) if g][:20]
    if genres:
        out["genres"] = genres
    return out


def _current(track: Track) -> dict[str, Any]:
    from sonara.services.library.catalog import role_ids

    names = {link.artist_id: link.artist.name for link in track.artist_links if link.artist is not None}
    album = track.album
    return {"title": track.title, "artists": [names.get(a, "") for a in role_ids(track, "primary")],
            "featured": [names.get(a, "") for a in role_ids(track, "featured")],
            "album": (album.title, album.album_artist.name if album.album_artist else None) if album else None,
            "track_number": track.track_number, "disc_number": track.disc_number, "year": track.release_year,
            "isrc": track.isrc, "explicit": track.explicit, "composer": track.composer}  # fmt: skip


def _empty(name: str, value: Any) -> bool:
    if value is None:
        return True
    if name == "artists":
        return not [a for a in value if _fold(a) not in UNKNOWN]
    if name == "album":
        return _fold(value[0]) in UNKNOWN
    if name == "title":
        return _fold(value) in UNKNOWN
    return bool(value == "" or value == [])


def _same(name: str, current: Any, wanted: Any) -> bool:
    if name == "artists":
        return [_fold(a) for a in current or []] == [_fold(a) for a in wanted or []]
    if name == "album":
        if current is None or wanted is None:
            return current is wanted
        return _fold(current[0]) == _fold(wanted[0]) and (
            not wanted[1] or _fold(current[1]) == _fold(wanted[1])
        )
    if name in ("title", "composer"):
        return _fold(current) == _fold(wanted)
    return bool(current == wanted)


def _shown(name: str, value: Any) -> Any:
    """A value as review payloads show it."""
    if name == "album" and value is not None:
        return {"title": value[0], "album_artist": value[1]}
    return value


# --- deciding -----------------------------------------------------------------------------------------------------


def identifier_backed(resolution: Any) -> bool:
    return (
        getattr(resolution, "state", None) == "verified"
        and getattr(resolution, "method", None) in IDENTIFIER_METHODS
    )


def decide(track: Track, values: dict[str, Any], policy: Policy, *, locks: set[str], migration_locks: set[str],
           backed: bool, authoritative: set[str]) -> Decision:  # fmt: skip
    """The policy applied to one track (pure: nothing written). ``locks`` are the track's locked fields,
    ``migration_locks`` those a migration locked itself (not a person's edit), ``authoritative`` the fields an
    identifier-verified provider set."""
    out = Decision()
    current = _current(track)
    for name in FIELDS:
        if name not in values:
            continue
        wanted = values[name]
        pol = policy.of(name)
        if name == "genres":
            if pol != "preserve":
                out.genres = list(wanted)
            else:
                out.candidates[name] = wanted
            continue
        have = current[name]
        if _same(name, have, wanted):
            continue
        if name in locks and name not in migration_locks and name not in policy.override_locks:
            out.locked.append(name)
            out.candidates[name] = _shown(name, wanted)
            continue
        empty = _empty(name, have)
        if pol == "preserve":
            out.candidates[name] = _shown(name, wanted)
        elif pol in ("fill_missing", "prefer_providers"):
            if empty:
                out.fills[name] = wanted
            else:
                out.candidates[name] = _shown(name, wanted)
        elif pol == "prefer_source":
            out.sets[name] = wanted
        elif pol == "prefer_verified":
            if backed and name not in authoritative:
                out.sets[name] = wanted
            elif empty:
                out.fills[name] = wanted
            else:
                out.candidates[name] = _shown(name, wanted)
        elif pol == "merge_compatible":
            if empty:
                out.fills[name] = wanted
            elif name == "artists" and _extends(have + current["featured"], wanted):
                out.sets[name] = list(dict.fromkeys([*have, *[a for a in wanted if _fold(a) not in
                                                               {_fold(x) for x in have + current["featured"]}]]))  # fmt: skip
            else:
                out.candidates[name] = _shown(name, wanted)
        elif pol == "ask":
            if empty:
                out.fills[name] = wanted
            else:
                out.conflicts[name] = {"current": _shown(name, have), "source": _shown(name, wanted)}
                out.candidates[name] = _shown(name, wanted)
    return out


def _extends(have: list[str], wanted: list[str]) -> bool:
    """Whether the source's artists contain all of Sonara's and more (a featured artist added: compatible)."""
    mine = {_fold(a) for a in have if a}
    theirs = {_fold(a) for a in wanted if a}
    return bool(mine) and mine < theirs


def migration_locks(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    """Locked fields whose lock a migration set (the latest lock change was in a ``migration`` change set): not a
    person's edit, so a later sync of the same policy may update them."""
    from sonara.core.sql import in_values

    out: dict[uuid.UUID, set[str]] = defaultdict(set)
    if not track_ids:
        return out
    rows = db.execute(
        select(MetadataHistory.entity_id, MetadataHistory.field, MetadataHistory.new_locked, MetadataChangeSet.source)
        .join(MetadataChangeSet, MetadataChangeSet.id == MetadataHistory.change_set_id)
        .join(MetadataLock, (MetadataLock.entity_type == "track") & (MetadataLock.entity_id == MetadataHistory.entity_id)
              & (MetadataLock.field == MetadataHistory.field))
        .where(MetadataHistory.entity_type == "track", in_values(MetadataHistory.entity_id, track_ids),
               MetadataHistory.new_locked.is_not(None), MetadataHistory.old_locked.is_distinct_from(MetadataHistory.new_locked))
        .ext(distinct_on(MetadataHistory.entity_id, MetadataHistory.field))
        .order_by(MetadataHistory.entity_id, MetadataHistory.field, MetadataHistory.created_at.desc(),
                  MetadataHistory.id.desc()))  # fmt: skip
    for entity_id, name, new_locked, source in rows:
        if new_locked and source == "migration":
            out[entity_id].add(name)
    return out


def _authoritative(db: Session, tracks: list[Track]) -> dict[uuid.UUID, set[str]]:
    """Fields set by an identifier-verified provider (``field_sources`` naming a verified, non-file source)."""
    from sonara.core.sql import in_values

    verified: dict[uuid.UUID, set[str]] = defaultdict(set)
    ids = [t.id for t in tracks]
    if ids:
        for track_id, source in db.execute(select(TrackSource.track_id, TrackSource.source).where(
                in_values(TrackSource.track_id, ids), TrackSource.verified.is_(True),
                TrackSource.source.notin_(("embedded", "filename")))):  # fmt: skip
            verified[track_id].add(source)
    out: dict[uuid.UUID, set[str]] = {}
    for track in tracks:
        names = verified.get(track.id, set())
        out[track.id] = {f for f, s in (track.field_sources or {}).items() if s in names}
    return out


# --- applying -----------------------------------------------------------------------------------------------------


def _owner(db: Session, job: MigrationJob) -> User | None:
    return db.get(User, job.owner_id) if job.owner_id else None


def _load(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, Track]:
    from sqlalchemy.orm import selectinload

    from sonara.core.sql import in_values
    from sonara.models import TrackArtist

    if not ids:
        return {}
    stmt = (
        select(Track)
        .where(in_values(Track.id, ids))
        .options(selectinload(Track.artist_links).joinedload(TrackArtist.artist))
    )
    return {t.id: t for t in db.scalars(stmt).unique()}


def _save_row(
    ctx: StageContext, track_id: uuid.UUID, name: str, values: dict[str, Any], verified: bool
) -> None:
    """The ``mig:<adapter>`` source row (journaled: created, or updated with what it held)."""
    from sonara.services.metadata import sources

    before = ctx.db.get(TrackSource, (track_id, name))
    if before is not None:
        snapshot = {"verified": before.verified, "values": dict(before.values or {})}
        if snapshot == {"verified": verified, "values": values}:
            return
        ctx.journal("updated", "track_sources", (track_id, name), before=snapshot)
    sources.save_source(ctx.db, track_id, name, values, verified=verified)
    if before is None:
        ctx.journal("created", "track_sources", (track_id, name))
    else:
        ctx.db.expire(before)


def _row_values(decision: Decision) -> dict[str, Any]:
    applied = decision.applied()
    out: dict[str, Any] = {}
    for name, value in applied.items():
        if name == "album":
            out["album"] = value[0]
            if value[1]:
                out["album_artists"] = [value[1]]
        elif name == "year":
            out["year"] = value
        else:
            out[name] = value
    if decision.genres:
        out["genres"] = decision.genres
    if decision.candidates:
        out["candidates"] = decision.candidates
    return out


def apply_metadata(ctx: StageContext, items: list[tuple[Any, Any]]) -> BatchResult:
    """Apply source metadata of ``(TrackRecord, Resolution)`` pairs under the plan's ``metadata_policy`` (journaled
    with ``change_set_id``); conflicts the policy can't settle become review items."""
    from sonara.services.library.catalog import CatalogCache
    from sonara.services.metadata import editor, history
    from sonara.services.metadata.genres import classify_tracks
    from sonara.services.migrate import reviews

    db = ctx.db
    result = BatchResult()
    policy = policy_of(ctx.plan)
    name = source_name(ctx.source.adapter)
    usable = []
    for record, resolution in items:
        if resolution is None or not resolution.usable() or not isinstance(record, TrackRecord):
            result.skipped += 1
        else:
            usable.append((record, resolution))
    tracks = _load(db, list({r.track_id for _, r in usable}))
    ids = list(tracks)
    locks = history.locked_map(db, "track", ids)
    mine = migration_locks(db, ids)
    authority = _authoritative(db, list(tracks.values()))
    cache = CatalogCache()
    change_set: MetadataChangeSet | None = None
    genre_tracks: list[uuid.UUID] = []
    done: set[uuid.UUID] = set()
    for record, resolution in usable:
        track = tracks.get(resolution.track_id)
        if track is None or track.id in done:  # two source records of one recording: the first decides
            result.skipped += 1
            continue
        done.add(track.id)
        result.matched += 1
        backed = identifier_backed(resolution)
        decision = decide(track, source_values(record), policy, locks=locks.get(track.id, set()),
                          migration_locks=mine.get(track.id, set()), backed=backed,
                          authoritative=authority.get(track.id, set()))  # fmt: skip
        _save_row(ctx, track.id, name, _row_values(decision), backed and policy.any_preferring())
        if decision.genres:
            genre_tracks.append(track.id)
        applied = decision.applied()
        if applied:
            if change_set is None:
                owner = _owner(db, ctx.job)
                change_set = history.new_change_set(db, owner, action="migration", entity_type="track",
                                                    summary=f"Metadata from {ctx.source.name}"[:300],
                                                    source="migration")  # fmt: skip
            before = editor.track_snapshot(db, track)
            changed = editor.apply_source_values(db, track, applied, lock=set(decision.sets), change_set=change_set,
                                                 cache=cache, field_source=name)  # fmt: skip
            if changed:
                ctx.journal("updated", "tracks", track.id, before={k: before[k] for k in changed},
                            change_set_id=change_set.id, mapping_id=resolution.mapping_id)  # fmt: skip
                result.merged += 1
        if decision.conflicts:
            reviews.add(db, job=ctx.job, source_id=ctx.source.id, owner_id=ctx.job.owner_id or ctx.source.owner_id,
                        kind="metadata_conflict", source_key=f"metadata:{resolution.source_key}"[:512],
                        category=ctx.category, mapping_id=resolution.mapping_id,
                        payload={"track_id": str(track.id), "title": track.title, "fields": decision.conflicts},
                        actions=["choose", "confirm", "skip", "defer"])  # fmt: skip
            result.review += 1
        if not applied and not decision.conflicts:
            result.skipped += 1
    if genre_tracks:
        classify_tracks(db, genre_tracks, cache.genres(db))
    if change_set is not None:
        history.finish(db, change_set)
    return result


def resolve_conflict(
    db: Session, user: User, track_id: uuid.UUID, field_name: str, value: Any, *, keep: bool = False
) -> MetadataChangeSet:
    """A person's choice on a ``metadata_conflict`` review item (MX calls it): the chosen value is their edit (locked,
    like any edit in the metadata editor); ``keep`` keeps the track's current value as their choice instead."""
    if keep:
        return resolve_conflicts(db, user, track_id, {}, keep=[field_name])
    return resolve_conflicts(db, user, track_id, {field_name: value})


def resolve_conflicts(db: Session, user: User, track_id: uuid.UUID, values: dict[str, Any], *,
                      keep: Iterable[str] = ()) -> MetadataChangeSet:  # fmt: skip
    """Several choices on one ``metadata_conflict`` item as one change set: ``values`` (field → the value chosen,
    shown as the review payload shows it) become the person's edits, the fields in ``keep`` keep their current value
    as the person's choice. Every field is locked either way, so later runs and syncs leave it alone (unless the plan
    overrides locks)."""
    from sonara.core.errors import NotFound, ValidationFailed
    from sonara.services.library.catalog import CatalogCache
    from sonara.services.metadata import editor, history

    kept = list(dict.fromkeys(keep))
    allowed = [f for f in FIELDS if f != "genres"]
    unknown = [f for f in [*values, *kept] if f not in allowed]
    if unknown:
        raise ValidationFailed({"field": [f"one of {', '.join(allowed)}"]})
    if not values and not kept:
        raise ValidationFailed({"field": ["choose at least one field"]})
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    changes: dict[str, Any] = {}
    for field_name, value in values.items():
        if field_name == "album":
            album = value if isinstance(value, dict) else {"title": value}
            changes["album"] = album.get("title")
            if album.get("album_artist"):
                changes["album_artist"] = album["album_artist"]
        else:
            changes[field_name] = value
    change_set = history.new_change_set(db, user, action="edit", entity_type="track",
                                        summary=f"Chose between migrated and current values for “{track.title}”"[:300])  # fmt: skip
    editor.edit_track(db, user, track, changes, lock=[f for f in kept if f not in values], change_set=change_set,
                      cache=CatalogCache())  # fmt: skip
    return history.finish(db, change_set)


# --- fetching records ---------------------------------------------------------------------------------------------


def _pages(adapter: Any, actx: Any, category: str, cursor: dict[str, Any] | None, source_user_id: str) -> Any:
    """The category's own records, else the source's library records (the same tracks: their metadata and
    artwork come along)."""
    try:
        pages = iter(adapter.iter_records(actx, category, cursor, source_user_id=source_user_id))
        first = next(pages, None)
    except NotSupported:
        yield from adapter.iter_records(actx, "library", cursor, source_user_id=source_user_id)
        return
    if first is not None:
        yield first
        yield from pages


def _fetch(ctx: StageContext, cursor: dict[str, Any] | None) -> Any:
    yield from _pages(ctx.adapter, ctx.adapter_ctx, ctx.category, cursor, ctx.scope.source_user_id)


def _sample(pctx: Any) -> tuple[list[TrackRecord], bool]:
    """Records for a preview, as many as fit five seconds or 5,000 records; ``(records, complete)``."""
    started = time.monotonic()
    out: list[TrackRecord] = []
    for page in _pages(pctx.adapter, pctx.adapter_ctx, pctx.category, None, ""):
        out.extend(r for r in page.records if isinstance(r, TrackRecord))
        if page.cursor is None:
            return out, True
        if len(out) >= 5000 or time.monotonic() - started > 5.0:
            break
    return out, False


def _match(ctx: StageContext, records: list[Any]) -> list[Any]:
    from sonara.services.migrate import identity

    tracks = [r for r in records if isinstance(r, TrackRecord)]
    found = identity.resolve(ctx.db, ctx.source, tracks, source_user_id=ctx.scope.source_user_id, job=ctx.job)
    return list(zip(tracks, found, strict=True))


def _estimate_metadata(pctx: Any) -> Any:
    from sonara.services.migrate import identity
    from sonara.services.migrate.adapters.base import CategoryEstimate

    db = pctx.db
    policy = policy_of(pctx.plan)
    records, complete = _sample(pctx)
    resolutions = identity.resolve(db, pctx.source, records, write_mappings=False,
                                   options=identity.match_options(db, pctx.plan))  # fmt: skip
    usable = [(rec, r) for rec, r in zip(records, resolutions, strict=True) if r.usable() and r.track_id]
    tracks = _load(db, list({r.track_id for _, r in usable if r.track_id}))
    from sonara.services.metadata import history

    locks = history.locked_map(db, "track", list(tracks))
    mine = migration_locks(db, list(tracks))
    authority = _authoritative(db, list(tracks.values()))
    overwrite = fill = conflicts = locked = 0
    for rec, r in usable:
        track = tracks.get(r.track_id) if r.track_id else None
        if track is None:
            continue
        d = decide(track, source_values(rec), policy, locks=locks.get(track.id, set()),
                   migration_locks=mine.get(track.id, set()), backed=identifier_backed(r),
                   authoritative=authority.get(track.id, set()))  # fmt: skip
        overwrite += 1 if d.sets else 0
        fill += 1 if d.fills else 0
        conflicts += 1 if d.conflicts else 0
        locked += 1 if d.locked else 0
    est = CategoryEstimate(category=pctx.category, records=len(records) if complete else None,
                           details={"policy": policy.mode, "sampled": len(records), "overwrite": overwrite,
                                    "fill": fill, "conflicts": conflicts, "protected": locked,
                                    "complete": complete})  # fmt: skip
    if complete:
        est.matched = len(usable)
        est.unmatched = len(records) - len(usable)
        est.review = conflicts
        est.conflicts = conflicts
    else:
        est.warnings.append(f"Estimated on {len(records)} recordings.")
    if overwrite:
        est.destructive.append({"op": "overwrite_metadata", "count": overwrite,
                                "text": f"Replaces Sonara's values with the source's on {overwrite} recordings "
                                        f"(undoable; edited fields stay as they are)."})  # fmt: skip
    if locked:
        est.warnings.append(f"{locked} recordings have fields someone edited: those stay as they are.")
    if policy.mode == "preserve" and not policy.fields:
        est.warnings.append("Sonara's metadata is kept: the source's values are only remembered.")
    return est


def _apply(ctx: StageContext, pairs: list[Any]) -> BatchResult:
    return apply_metadata(ctx, pairs)


def _rollback_metadata(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> Any:
    """Undo the job's metadata: remove (or restore) its source rows first, then undo its change sets; fields someone
    changed again since stay (``kept_modified``)."""
    from sonara.services.library.catalog import CatalogCache
    from sonara.services.metadata import editor
    from sonara.services.metadata.genres import classify_tracks
    from sonara.services.migrate.engine import RollbackOutcome

    outcome = RollbackOutcome()
    owner = _owner(db, job)
    touched: set[uuid.UUID] = set()
    track_entries: dict[uuid.UUID, list[MigrationJournalEntry]] = defaultdict(list)
    for entry in entries:
        if entry.target_table == "track_sources":
            track_text, _, name = entry.target_id.partition(":")
            try:
                track_id = uuid.UUID(track_text)
            except ValueError:
                outcome.kept_referenced.append(entry.id)
                continue
            touched.add(track_id)
            if not dry_run:
                if entry.op == "created":
                    db.execute(
                        delete(TrackSource).where(
                            TrackSource.track_id == track_id, TrackSource.source == name
                        )
                    )
                elif entry.before is not None:
                    from sonara.services.metadata import sources

                    sources.save_source(db, track_id, name, dict(entry.before.get("values") or {}),
                                        verified=bool(entry.before.get("verified")))  # fmt: skip
            outcome.reverted.append(entry.id)
        elif entry.target_table == "tracks" and entry.change_set_id is not None:
            track_entries[entry.change_set_id].append(entry)
        else:
            outcome.kept_referenced.append(entry.id)
    for change_set_id, rows in track_entries.items():
        change_set = db.get(MetadataChangeSet, change_set_id)
        if change_set is None or change_set.undone_at is not None or owner is None:
            outcome.kept_modified.extend(e.id for e in rows)
            if owner is None:
                outcome.notes.append(
                    "The job's owner no longer exists, so its metadata changes can't be undone."
                )
            continue
        if dry_run:
            conflicts = _undo_conflicts(db, change_set_id)
        else:
            _, found = editor.undo(db, owner, change_set)
            conflicts = {uuid.UUID(c["entity_id"]) for c in found if c.get("entity_type") == "track"}
        for entry in rows:
            target = uuid.UUID(entry.target_id)
            touched.add(target)
            (outcome.kept_modified if target in conflicts else outcome.reverted).append(entry.id)
    if outcome.kept_modified:
        outcome.notes.append(f"{len(outcome.kept_modified)} recordings were edited again since the import: those "
                             "fields stay as they are.")  # fmt: skip
    if touched and not dry_run:
        classify_tracks(db, sorted(touched, key=str), CatalogCache().genres(db))
    return outcome


def _undo_conflicts(db: Session, change_set_id: uuid.UUID) -> set[uuid.UUID]:
    """Tracks of a change set with a field changed again since (what an undo would report), without undoing."""
    from sonara.services.metadata import editor, history

    out: set[uuid.UUID] = set()
    snapshots: dict[uuid.UUID, dict[str, Any]] = {}
    for entry in history.entries(db, change_set_id):
        if entry.entity_type != "track":
            continue
        if entry.entity_id not in snapshots:
            track = db.get(Track, entry.entity_id)
            if track is None:
                out.add(entry.entity_id)
                continue
            snapshots[entry.entity_id] = editor.track_snapshot(db, track)
        if not editor._same(entry.field, snapshots[entry.entity_id].get(entry.field), entry.new_value):
            out.add(entry.entity_id)
    return out


# --- artwork (MD37) -----------------------------------------------------------------------------------------------


def _image_bytes(ctx: StageContext, url: str) -> bytes | None:
    """The image at ``url``: through the source's client for its own server (and relative paths), otherwise through
    a client without the source's credentials (same network policy). None when it can't be read."""
    from sonara.services.migrate.http import MigrationHttp, policy_for

    http = ctx.adapter_ctx.http
    base = urlsplit(ctx.source.base_url or "")
    target = urlsplit(url)
    own = not target.scheme or (base.scheme and target.scheme == base.scheme and target.netloc == base.netloc)
    try:
        if own:
            if http is None:
                return None
            response = http.request("GET", url, max_bytes=ARTWORK_MAX_BYTES)
        else:
            if target.scheme not in ("http", "https"):
                return None
            response = MigrationHttp(policy_for(ctx.db, ctx.source), timeout=20.0).request(
                "GET", url, max_bytes=ARTWORK_MAX_BYTES
            )
    except (SourceUnreachable, ValueError) as exc:
        logger.info("artwork not fetched", extra={"source_id": str(ctx.source.id),
                                                   "reason": getattr(exc, "message", type(exc).__name__)})  # fmt: skip
        return None
    if not 200 <= response.status_code < 300:
        return None
    return response.content or None


def _pixels(data: bytes) -> int | None:
    """An image's pixel count from its header (None when it can't be read: ``store_image`` then refuses it)."""
    import io

    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as probe:
            width, height = probe.size
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return None
    return int(width) * int(height)


def apply_artwork(ctx: StageContext, items: list[tuple[Any, Any]]) -> BatchResult:
    """Album covers from the source, only when better than what's there (see the module docstring)."""
    from sonara.services.library import artwork as artwork_service
    from sonara.services.metadata import editor, history

    db = ctx.db
    result = BatchResult()
    policy = policy_of(ctx.plan)
    owner = _owner(db, ctx.job)
    seen: set[uuid.UUID] = set()
    for record, resolution in items:
        url = (
            (record.extra or {}).get("artwork_url")
            if isinstance(record, TrackRecord) and isinstance(record.extra, dict)
            else None
        )
        if resolution is None or not resolution.usable() or not isinstance(url, str) or not url.strip():
            result.skipped += 1
            continue
        result.matched += 1
        track = db.get(Track, resolution.track_id)
        album = db.get(Album, track.album_id) if track is not None and track.album_id else None
        if album is None or album.id in seen:
            result.skipped += 1
            continue
        seen.add(album.id)
        if (
            "artwork" in history.locked_fields(db, "album", album.id)
            and "artwork" not in policy.override_locks
        ):
            result.skipped += 1
            continue
        if policy.fields.get("artwork") == "preserve" and album.artwork_id is not None:
            result.skipped += 1  # the plan keeps covers; an album without one still gets the source's
            continue
        data = _image_bytes(ctx, url.strip())
        if data is None:
            result.fail(resolution.source_key or "#", "The cover couldn't be downloaded.", "TrackRecord")
            continue
        size = _pixels(data)
        current = db.get(Artwork, album.artwork_id) if album.artwork_id else None
        if size is not None and current is not None and size <= current.width * current.height:
            result.skipped += 1  # never a smaller or equal image over what's there (nothing is stored)
            continue
        if owner is None:
            result.fail(resolution.source_key or "#", "The job's owner no longer exists.", "TrackRecord")
            continue
        try:
            image = artwork_service.store_image(db, data, source="migration")
        except artwork_service.InvalidImage:
            result.fail(resolution.source_key or "#", "The cover isn't a usable image.", "TrackRecord")
            continue
        if image.id == album.artwork_id or (
            current is not None and image.width * image.height <= current.width * current.height
        ):
            result.skipped += 1
            continue
        before = {"artwork": str(album.artwork_id) if album.artwork_id else None}
        change_set = editor.edit_album(db, owner, album, {"artwork": str(image.id)}, lock_edited=False)
        change_set.source = "migration"
        change_set.summary = f"Cover from {ctx.source.name}"[:300]
        ctx.journal("updated", "albums", album.id, before=before, change_set_id=change_set.id)
        result.merged += 1
    return result


def _estimate_artwork(pctx: Any) -> Any:
    from sonara.services.migrate.adapters.base import CategoryEstimate

    records, complete = _sample(pctx)
    with_art = sum(1 for r in records if isinstance(r.extra, dict) and r.extra.get("artwork_url"))
    est = CategoryEstimate(category=pctx.category, records=with_art if complete else None,
                           details={"sampled": len(records), "with_artwork": with_art, "complete": complete})  # fmt: skip
    est.warnings.append("A cover replaces an album's only when it has more pixels; edited covers stay.")
    if not complete:
        est.warnings.append(f"Estimated on {len(records)} recordings.")
    return est


def _rollback_artwork(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> Any:
    """Undo cover changes (each its own change set); a cover changed again since stays."""
    from sonara.services.metadata import editor
    from sonara.services.migrate.engine import RollbackOutcome

    outcome = RollbackOutcome()
    owner = _owner(db, job)
    for entry in entries:
        if entry.target_table != "albums" or entry.change_set_id is None:
            outcome.kept_referenced.append(entry.id)
            continue
        change_set = db.get(MetadataChangeSet, entry.change_set_id)
        album = db.get(Album, uuid.UUID(entry.target_id))
        if change_set is None or album is None or owner is None or change_set.undone_at is not None:
            outcome.kept_modified.append(entry.id)
            continue
        latest = history_latest_artwork(db, album.id)
        if latest is not None and latest != entry.change_set_id:
            outcome.kept_modified.append(entry.id)
            continue
        if not dry_run:
            _, conflicts = editor.undo(db, owner, change_set)
            if conflicts:
                outcome.kept_modified.append(entry.id)
                continue
        outcome.reverted.append(entry.id)
    return outcome


def history_latest_artwork(db: Session, album_id: uuid.UUID) -> uuid.UUID | None:
    """The change set that last changed an album's cover."""
    return db.scalar(select(MetadataHistory.change_set_id).where(
        MetadataHistory.entity_type == "album", MetadataHistory.entity_id == album_id,
        MetadataHistory.field == "artwork").order_by(MetadataHistory.created_at.desc(), MetadataHistory.id.desc())
        .limit(1))  # fmt: skip


def _register() -> None:
    from sonara.services.migrate.engine import register_category

    register_category("metadata", estimate=_estimate_metadata, fetch=_fetch, match=_match, apply=_apply,
                      rollback=_rollback_metadata)  # fmt: skip
    register_category("artwork", estimate=_estimate_artwork, fetch=_fetch, match=_match, apply=apply_artwork,
                      rollback=_rollback_artwork, batch_size=200)  # fmt: skip


_register()

__all__ = ["Decision", "Policy", "apply_artwork", "apply_metadata", "decide", "policy_of", "resolve_conflict",
           "source_name", "source_values"]  # fmt: skip
