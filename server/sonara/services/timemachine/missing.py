"""Missing recordings (decisions §7.4, spec 56.17). **Owned by BR (rediscovery).**

Recordings the person played that can't be played now, each with its reason (``registry.REFERENCE_REASONS``):

* ``deleted``: the track is in the recycle bin or gone (a purged track's plays keep its title and artist, so a
  recording known by name that was played in Sonara was a library track);
* ``file_missing``: the track's file is missing (``Track.available`` false);
* ``storage_unavailable``: the track is available but its file is on storage Sonara can't read now (Sonara Storage
  says ``unavailable`` or ``archived``);
* ``version_missing``: a deleted or missing track one of whose related versions (same composition, or derived from
  it) is in the library and playable;
* ``unmatched_reference``: an ``x:`` key whose reference recording Sonara knows, never matched to the library;
* ``not_imported``: an ``s:`` key (known only by title and artist) or an ``x:`` key whose reference is gone.

The whole-history list is stored (``timemachine_missing``) by the ``missing`` job (after every rollup rebuild, daily
through ``rediscovery.queue_due``, on request; computed during the request the first time for a small history); a
period's list is read live. Each item says which actions the caller may take, each mapped to an existing route with
its permission (:func:`actions`): nothing is acquired here, in bulk or on its own. Ignoring a recording creates an
exclusion with reason ``missing_ignored``: it stays out of this list (its plays still count everywhere else).

**Event**: one ``timemachine.historical_recording_missing`` per run for recordings newly missing (the count, at most
20 keys and their track ids, most played first), none on the first computation or after an import (§11.2).
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    ExternalRecording,
    MigrationReviewItem,
    RecordingRelationship,
    TimeMachineExclusion,
    TimeMachineMissing,
    Track,
    TrackArtist,
    User,
    VaultRecycleBin,
    WishlistItem,
)
from sonara.models.timemachine_rediscovery import MISSING_REASONS
from sonara.services.timemachine import events, history, items, jobs, keys, rediscovery, registry
from sonara.services.timemachine.history import HistoryScope, RecordingRow, month_start
from sonara.services.timemachine.periods import Period

logger = logging.getLogger("sonara.timemachine.missing")

__all__ = ["MAX_EVENT_KEYS", "REASONS", "actions", "add_to_wishlist", "compute", "ignore", "list_missing",
           "thresholds"]  # fmt: skip

REASONS = MISSING_REASONS
MAX_EVENT_KEYS = 20
_UNREADABLE = ("unavailable", "archived")


def thresholds() -> dict[str, Any]:
    """What shapes the stored list besides history and scope (part of the stored result's signature)."""
    return {"reasons": list(REASONS)}


# --- classifying ----------------------------------------------------------------------------------------------------


@dataclass
class Missing:
    """One missing recording: its totals over the range read and its reason; ``alternatives`` are playable related
    versions (``version_missing``)."""

    row: RecordingRow
    reason: str
    alternatives: list[uuid.UUID] = field(default_factory=list)


def _related(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Playable related versions of ``track_ids``: other recordings of the same composition, the recording each was
    derived from and those derived from it (relationships not rejected; tracks available and not deleted)."""
    if not track_ids:
        return {}
    rel = RecordingRelationship.__table__
    found: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    comps: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for track_id, kind, comp, related in db.execute(select(rel.c.track_id, rel.c.kind, rel.c.composition_id,
                                                           rel.c.related_track_id).where(
            in_values(rel.c.track_id, track_ids), rel.c.status != "rejected")):  # fmt: skip
        if kind == "recording_of" and comp is not None:
            comps[comp].add(track_id)
        elif kind == "derived_from" and related is not None:
            found[track_id].add(related)
    for track_id, related in db.execute(select(rel.c.related_track_id, rel.c.track_id).where(
            in_values(rel.c.related_track_id, track_ids), rel.c.kind == "derived_from",
            rel.c.status != "rejected")):  # fmt: skip
        found[track_id].add(related)
    if comps:
        for comp, member in db.execute(select(rel.c.composition_id, rel.c.track_id).where(
                in_values(rel.c.composition_id, list(comps)), rel.c.kind == "recording_of",
                rel.c.status != "rejected")):  # fmt: skip
            for track_id in comps[comp]:
                if member != track_id:
                    found[track_id].add(member)
    candidates = {t for ts in found.values() for t in ts}
    if not candidates:
        return {}
    table = Track.__table__
    playable = set(db.scalars(select(table.c.id).where(in_values(table.c.id, list(candidates)),
                                                       table.c.deleted_at.is_(None), table.c.available.is_(True))))  # fmt: skip
    return {t: sorted((r for r in rs if r in playable), key=str) for t, rs in found.items()
            if any(r in playable for r in rs)}  # fmt: skip


def _labels(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[str, str | None, str | None]]:
    """Title, artists (credited order, joined) and album of library tracks (deleted ones too)."""
    if not track_ids:
        return {}
    table, albums = Track.__table__, Album.__table__
    credits, people = TrackArtist.__table__, Artist.__table__
    names: dict[uuid.UUID, list[str]] = defaultdict(list)
    for track_id, name in db.execute(select(credits.c.track_id, people.c.name)
                                     .join(people, people.c.id == credits.c.artist_id)
                                     .where(in_values(credits.c.track_id, track_ids))
                                     .order_by(credits.c.track_id, credits.c.position)):  # fmt: skip
        names[track_id].append(name)
    return {t: (title, ", ".join(names.get(t, [])) or None, album) for t, title, album in db.execute(
        select(table.c.id, table.c.title, albums.c.title).outerjoin(albums, albums.c.id == table.c.album_id)
        .where(in_values(table.c.id, track_ids)))}  # fmt: skip


def classify(db: Session, rows: Sequence[RecordingRow]) -> list[Missing]:
    """The rows that can't be played now, with their reasons (rows that can be played are left out). Library
    tracks get their current title, artists and album (plays in Sonara keep no snapshots)."""
    from sonara.services.storage import media

    table = Track.__table__
    track_ids = list({r.track_id for r in rows if r.track_id is not None})
    existing: dict[uuid.UUID, tuple[datetime | None, bool, uuid.UUID | None]] = {}
    for track_id, deleted_at, available, file_id in (db.execute(
            select(table.c.id, table.c.deleted_at, table.c.available, table.c.primary_audio_file_id)
            .where(in_values(table.c.id, track_ids))) if track_ids else []):  # fmt: skip
        existing[track_id] = (deleted_at, bool(available), file_id)
    files = [f for d, a, f in existing.values() if d is None and a and f is not None]
    storage = media.availability_map(db, files) if files else {}
    unplayable = [t for t, (d, a, _) in existing.items() if d is not None or not a]
    related = _related(db, unplayable)
    ext_ids = [
        r.external_recording_id for r in rows if r.track_id is None and r.external_recording_id is not None
    ]
    known_refs = set(db.scalars(select(ExternalRecording.__table__.c.id).where(
        in_values(ExternalRecording.__table__.c.id, ext_ids)))) if ext_ids else set()  # fmt: skip
    labels = _labels(db, list(existing))
    out: list[Missing] = []
    for row in rows:
        kind = row.key[0]
        if row.track_id in labels:
            title, artist, album = labels[row.track_id]
            row = replace(row, title=title, artist=artist or row.artist, album=album or row.album)
        if kind == "t" and row.track_id is not None:
            state = existing.get(row.track_id)
            if state is None:
                out.append(Missing(row, "deleted"))
                continue
            deleted_at, available, file_id = state
            if deleted_at is None and available:
                if file_id is not None and storage.get(file_id) in _UNREADABLE:
                    out.append(Missing(row, "storage_unavailable"))
                continue
            if related.get(row.track_id):
                out.append(Missing(row, "version_missing", related[row.track_id]))
            else:
                out.append(Missing(row, "deleted" if deleted_at is not None else "file_missing"))
        elif keys.NATIVE in row.sources:  # played in Sonara: it was a library track, purged since
            out.append(Missing(row, "deleted"))
        elif kind == "x" and row.external_recording_id in known_refs:
            out.append(Missing(row, "unmatched_reference"))
        else:
            out.append(Missing(row, "not_imported"))
    return out


def _ignored(db: Session, user_id: uuid.UUID) -> set[str]:
    return set(db.scalars(select(TimeMachineExclusion.ref_key).where(
        TimeMachineExclusion.user_id == user_id, TimeMachineExclusion.kind == "recording",
        TimeMachineExclusion.reason == "missing_ignored", TimeMachineExclusion.ref_key.is_not(None))))  # fmt: skip


def _all_rows(db: Session, sc: HistoryScope) -> list[RecordingRow]:
    bounds = history.first_last(db, sc)
    if bounds is None:
        return []
    return history.recordings(db, sc, month_start(bounds[0]), max(bounds[1], sc.today))


# --- computing ------------------------------------------------------------------------------------------------------


def compute(db: Session, user: User, *, now: datetime | None = None,
            checkpoint: Callable[..., None] | None = None) -> dict[str, Any]:  # fmt: skip
    """Recompute the person's stored missing recordings over all history and send the run's event (see the module
    docstring). Flushes; the caller commits."""
    sc = history.scope(db, user, now=now)
    run = rediscovery.begin(db, user, "missing", now=now)
    rows = _all_rows(db, sc)
    if checkpoint is not None:
        checkpoint(step="classifying", recordings=len(rows))
    found = classify(db, rows)
    existing = {r.recording_key: r for r in db.scalars(select(TimeMachineMissing)
                                                       .where(TimeMachineMissing.user_id == user.id))}  # fmt: skip
    new: list[Missing] = []
    for m in found:
        r = m.row
        values = {"track_id": r.track_id, "external_recording_id": r.external_recording_id,
                  "title": r.title[:500] if r.title else None, "artist": r.artist[:500] if r.artist else None,
                  "album": r.album[:500] if r.album else None, "reason": m.reason, "plays": r.plays,
                  "listened_ms": r.listened_ms, "first_at": r.first_at, "last_at": r.last_at,
                  "computed_at": run.started_at}  # fmt: skip
        row = existing.pop(r.key, None)
        if row is None:
            db.execute(insert(TimeMachineMissing).values(user_id=user.id, recording_key=r.key,
                                                         first_seen_at=run.started_at, **values))  # fmt: skip
            new.append(m)
        else:
            for name, value in values.items():
                setattr(row, name, value)
    for row in existing.values():
        db.delete(row)
    db.flush()
    sent = False
    ignored = _ignored(db, user.id)
    announce = [m for m in new if m.row.key not in ignored]
    if announce and not run.quiet:
        hidden = rediscovery.hidden_tracks(db, sc, [m.row.track_id for m in announce])
        announce = [m for m in announce if m.row.track_id not in hidden]
        announce.sort(key=lambda m: (-m.row.plays, m.row.key))
        if announce:
            top = announce[:MAX_EVENT_KEYS]
            events.emit(db, user.id, "timemachine.historical_recording_missing", {
                "count": len(announce), "recording_keys": [m.row.key for m in top],
                "track_ids": [m.row.track_id for m in top if m.row.track_id is not None]})  # fmt: skip
            sent = True
    by_reason: dict[str, int] = defaultdict(int)
    for m in found:
        by_reason[m.reason] += 1
    summary = {"recordings": len(rows), "missing": len(found), "new": len(new), "event": sent, "quiet": run.quiet,
               "reasons": dict(by_reason)}  # fmt: skip
    rediscovery.finish(db, run, sc, extra=thresholds(), summary=summary)
    db.flush()
    return summary


# --- actions --------------------------------------------------------------------------------------------------------


@dataclass
class _Context:
    """What the caller may do, read once per page."""

    user: User
    api_key: bool
    guest: bool
    perms: set[str]
    acquisition: bool
    collections: bool
    open_reviews: bool
    bin_entries: dict[uuid.UUID, uuid.UUID]
    wishlist: dict[str, WishlistItem]
    # the page's library tracks that still exist (in the recycle bin, or without a file)
    tracks: set[uuid.UUID]


def _context(db: Session, user: User, page: Sequence[Missing], *, api_key: bool) -> _Context:
    from sonara.services import acquisition, demo
    from sonara.services.collections import base as collections_base

    perms = set(user.permission_codes)
    guest = demo.is_guest(user)
    deleted = [m.row.track_id for m in page if m.row.track_id is not None and m.reason in ("deleted",
                                                                                          "version_missing")]  # fmt: skip
    bins: dict[uuid.UUID, uuid.UUID] = {}
    if deleted and {"vault.use", "vault.restore"} <= perms and not guest and not api_key:
        for entry_id, entity_id in db.execute(select(VaultRecycleBin.id, VaultRecycleBin.entity_id).where(
                VaultRecycleBin.entity_type == "track", VaultRecycleBin.state == "trashed",
                VaultRecycleBin.restorable.is_(True),
                VaultRecycleBin.entity_id.in_([str(t) for t in deleted]))):  # fmt: skip
            bins[uuid.UUID(entity_id)] = entry_id
    reviews = False
    if "migration.use" in perms and not guest and not api_key and any(
            m.reason in ("not_imported", "unmatched_reference") for m in page):  # fmt: skip
        reviews = db.scalar(select(MigrationReviewItem.id).where(
            MigrationReviewItem.owner_id == user.id, MigrationReviewItem.kind == "unmatched_recording",
            MigrationReviewItem.state == "open").limit(1)) is not None  # fmt: skip
    collections = collections_base.settings(db).enabled
    tracks: set[uuid.UUID] = set()
    ids = [m.row.track_id for m in page if m.row.track_id is not None]
    if ids and collections and "collections.use" in perms and not api_key:
        tracks = set(db.scalars(select(Track.__table__.c.id).where(in_values(Track.__table__.c.id, ids))))
    return _Context(user=user, api_key=api_key, guest=guest, perms=perms,
                    acquisition=acquisition.settings(db).enabled and not acquisition.settings(db).paused,
                    collections=collections, open_reviews=reviews, bin_entries=bins,
                    wishlist=_wishlisted(db, user, page), tracks=tracks)  # fmt: skip


def _wish_key(title: str | None, artist: str | None) -> str:
    return f"{(title or '').strip().casefold()}\x1f{(artist or '').strip().casefold()}"


def _wishlisted(db: Session, user: User, page: Sequence[Missing]) -> dict[str, WishlistItem]:
    """The person's wishlist entries for the page's recordings (by reference recording, else title and artist)."""
    if not page:
        return {}
    refs = {m.row.external_recording_id: m.row.key for m in page if m.row.external_recording_id is not None}
    titles = {m.row.title for m in page if m.row.title}
    conds = []
    if refs:
        conds.append(WishlistItem.recording_id.in_(list(refs)))
    if titles:
        conds.append(WishlistItem.title.in_(list(titles)))
    if not conds:
        return {}
    by_title = {_wish_key(m.row.title, m.row.artist): m.row.key for m in page}
    out: dict[str, WishlistItem] = {}
    for item in db.scalars(select(WishlistItem).where(WishlistItem.user_id == user.id, or_(*conds),
                                                      WishlistItem.status != "dismissed")):  # fmt: skip
        key = refs.get(item.recording_id) if item.recording_id is not None else None
        key = key or by_title.get(_wish_key(item.title, ", ".join(item.artists or [])))
        if key is not None:
            out.setdefault(key, item)
    return out


def actions(ctx: _Context, m: Missing) -> list[dict[str, Any]]:
    """What the caller may do about one missing recording, each mapped to an existing route (paths are under
    ``/api/v1``) and only when they have its permission: ``search`` (``library.view``), ``recycle_bin`` (restore the
    track from the recycle bin: ``vault.use`` and ``vault.restore``), ``storage`` (where its files are:
    ``quality.use``), ``resolve_identity`` (Migration's unmatched-recording reviews: ``migration.use``),
    ``approve_alternative`` (play a related version instead: Time Machine substitutions), ``wishlist`` (add it to
    the wishlist), ``find_source`` and ``acquire`` (for a wishlisted one: an authorized source search; a request
    needs ``acquisition.request``), ``collection_requirement`` (``collections.use``) and ``ignore``. Writing actions
    need a signed-in session (API keys are read-only here)."""
    r = m.row
    key = r.key
    out: list[dict[str, Any]] = []
    query = " ".join(p for p in (r.title, r.artist) if p)
    if "library.view" in ctx.perms and query:
        out.append({"action": "search", "method": "GET", "path": "/search", "query": {"q": query[:200]}})
    if r.track_id is not None and "quality.use" in ctx.perms and m.reason == "storage_unavailable":
        out.append({"action": "storage", "method": "GET", "path": f"/tracks/{r.track_id}/quality/storage"})
    if ctx.open_reviews and m.reason in ("not_imported", "unmatched_reference"):
        out.append({"action": "resolve_identity", "method": "GET", "path": "/migration/reviews",
                    "query": {"kind": "unmatched_recording", "state": "open"}})  # fmt: skip
    if ctx.api_key:
        return out
    entry = ctx.bin_entries.get(r.track_id) if r.track_id is not None else None
    if entry is not None:
        out.append({"action": "recycle_bin", "method": "POST", "path": f"/vault/recycle-bin/{entry}/restore"})
    if m.reason == "version_missing" and m.alternatives:
        out.append({"action": "approve_alternative", "method": "POST", "path": "/timemachine/substitutions",
                    "body": {"recording_key": key, "track_id": str(m.alternatives[0])},
                    "alternatives": [str(a) for a in m.alternatives[:10]]})  # fmt: skip
    if m.reason in ("deleted", "file_missing", "not_imported", "unmatched_reference", "version_missing"):
        wished = ctx.wishlist.get(key)
        if wished is None:
            if r.title and (r.artist or r.external_recording_id is not None):
                out.append({"action": "wishlist", "method": "POST",
                            "path": f"/timemachine/missing-recordings/{key}/wishlist"})  # fmt: skip
        else:
            if not ctx.guest and wished.status in ("interested", "unavailable"):
                out.append({"action": "find_source", "method": "POST", "path": f"/me/wishlist/{wished.id}/find-source",
                            "wishlist_id": str(wished.id)})  # fmt: skip
            if "acquisition.request" in ctx.perms and ctx.acquisition and wished.status in (
                    "interested", "source_available", "unavailable"):  # fmt: skip
                out.append({"action": "acquire", "method": "POST", "path": f"/me/wishlist/{wished.id}/acquire",
                            "wishlist_id": str(wished.id)})  # fmt: skip
        item = _requirement_item(ctx, m)
        if "collections.use" in ctx.perms and ctx.collections and item is not None:
            out.append({"action": "collection_requirement", "method": "POST",
                        "path": "/collections/{collection_id}/requirements", "needs": ["collection_id"],
                        "body": {"items": [item]}})  # fmt: skip
    out.append(
        {"action": "ignore", "method": "POST", "path": f"/timemachine/missing-recordings/{key}/ignore"}
    )
    return out


def _requirement_item(ctx: _Context, m: Missing) -> dict[str, Any] | None:
    """The collection requirement naming the recording by id, as ``POST /collections/{id}/requirements`` takes it:
    its library track while the track still exists (in the recycle bin, without a file, a version that's gone), else
    its reference recording. None when there's no id to name it by (a title and an artist alone aren't a
    requirement)."""
    r = m.row
    if r.track_id is not None and r.track_id in ctx.tracks:
        return {"track_id": str(r.track_id)}
    if m.reason == "unmatched_reference" and r.external_recording_id is not None:
        named = {"title": r.title[:500] if r.title else None, "artist": r.artist[:500] if r.artist else None}
        return {"external_recording_id": str(r.external_recording_id)} | {k: v for k, v in named.items() if v}
    return None


# --- reading --------------------------------------------------------------------------------------------------------


def _visible(
    db: Session, sc: HistoryScope, found: list[Missing], ignored: set[str]
) -> tuple[list[Missing], int]:
    """Leave out ignored recordings and library tracks the person's restrictions hide (counted)."""
    found = [m for m in found if m.row.key not in ignored]
    hidden = rediscovery.hidden_tracks(db, sc, [m.row.track_id for m in found])
    return [m for m in found if m.row.track_id not in hidden], sum(
        1 for m in found if m.row.track_id in hidden
    )


def _row(r: TimeMachineMissing) -> RecordingRow:
    """A stored row as a recording row (a purged library track, keyed by name since, keeps its ``deleted``)."""
    purged = r.reason == "deleted" and not r.recording_key.startswith("t:")
    return RecordingRow(r.recording_key, r.track_id, r.external_recording_id, r.title, r.artist, r.album, r.plays,
                        r.plays, r.listened_ms, 0, 0, r.first_at, r.last_at,
                        frozenset({keys.NATIVE}) if purged else frozenset())  # fmt: skip


def _stored(db: Session, user: User) -> list[RecordingRow]:
    return [_row(r) for r in db.scalars(select(TimeMachineMissing).where(TimeMachineMissing.user_id == user.id)
                                        .order_by(TimeMachineMissing.plays.desc(), TimeMachineMissing.recording_key))]  # fmt: skip


def _ensure(db: Session, user: User, sc: HistoryScope) -> Any:
    if rediscovery.last_run(db, user.id, "missing") is None and rediscovery.small_history(db, user.id):
        compute(db, user)
        return None
    if rediscovery.stale(db, user, "missing", sc, extra=thresholds()):
        return rediscovery.queue(db, user.id, "missing")
    return rediscovery.active_job(db, "missing", user.id)


def list_missing(
    db: Session, user: User, *, period: Period | None = None, limit: int = 100, offset: int = 0,
    reason: str | None = None, api_key: bool = False,
) -> dict[str, Any]:  # fmt: skip
    """Recording keys with plays (in ``period``, else all history) that can't be played now, each with its reason
    (``registry.REFERENCE_REASONS``) and the actions the caller may take, most played first.
    ``{items, total, hidden, ...}``. A period is read live; all history comes from the stored list (computed now for
    a small history, else ``pending`` while the ``missing`` job runs)."""
    if reason is not None and reason not in REASONS:
        raise ValidationFailed({"reason": [f"one of {', '.join(REASONS)}"]})
    sc = history.scope(db, user)
    job = None
    if period is not None:
        end = min(period.end_day, sc.today)
        rows = history.recordings(db, sc, period.start_day, end) if period.start_day <= end else []
        found = classify(db, rows)
    else:
        job = _ensure(db, user, sc)
        stored = _stored(db, user)
        found = classify(db, stored)  # reasons as they are now (a track may be back)
    found, hidden = _visible(db, sc, found, _ignored(db, user.id))
    if reason is not None:
        found = [m for m in found if m.reason == reason]
    found.sort(key=lambda m: (-m.row.plays, m.row.key))
    page = found[offset : offset + limit]
    resolved = items.resolve(db, user, [items.Row(m.row.key, kind="reference", evidence={
        "kinds": ["played"], "plays": m.row.plays}, title=m.row.title, artist=m.row.artist, album=m.row.album)
        for m in page])  # fmt: skip
    by_key = {i.key: i for i in resolved.items}
    ctx = _context(db, user, page, api_key=api_key)
    entries: list[dict[str, Any]] = []
    for m in page:
        item = by_key.get(m.row.key)
        if item is None:
            continue
        data = item.out()
        ref = data.get("reference") or {"title": m.row.title, "artist": m.row.artist, "album": m.row.album,
                                         "external_recording_id": str(m.row.external_recording_id)
                                         if m.row.external_recording_id else None}  # fmt: skip
        data["reference"] = {**ref, "reason": m.reason, "reason_label": registry.REFERENCE_REASONS[m.reason]}
        data["playable"] = False
        data["position"] = len(entries)
        data["missing"] = {"reason": m.reason, "reason_label": registry.REFERENCE_REASONS[m.reason],
                           "plays": m.row.plays, "listened_ms": m.row.listened_ms,
                           "first_played_on": _day(m.row.first_at, sc), "last_played_on": _day(m.row.last_at, sc),
                           "alternatives": [str(a) for a in m.alternatives]}  # fmt: skip
        data["actions"] = actions(ctx, m)
        entries.append(data)
    by_reason: dict[str, int] = defaultdict(int)
    for m in found:
        by_reason[m.reason] += 1
    run = rediscovery.last_run(db, user.id, "missing") if period is None else None
    return {"items": entries, "total": len(found), "hidden": hidden + resolved.hidden, "offset": offset,
            "limit": limit, "reasons": dict(by_reason), "period": period.out() if period is not None else None,
            "computed_at": run.computed_at if run is not None else None, "pending": job is not None,
            "job_id": str(job.id) if job is not None else None,
            "warnings": [registry.warning("restricted_hidden")] if hidden or resolved.hidden else []}  # fmt: skip


def _day(at: datetime | None, sc: HistoryScope) -> date | None:
    return history.local_day(at, None, sc.tz) if at is not None else None


# --- actions on one recording ---------------------------------------------------------------------------------------


def _one(db: Session, user: User, key: str) -> Missing:
    """The person's missing recording ``key`` (NotFound when it isn't one: never played, or playable now)."""
    try:
        keys.parse(key)
    except ValueError:
        raise NotFound("Missing recording not found.") from None
    sc = history.scope(db, user, ensure=False)
    stored = db.scalar(select(TimeMachineMissing).where(TimeMachineMissing.user_id == user.id,
                                                        TimeMachineMissing.recording_key == key))  # fmt: skip
    if stored is not None:
        row = _row(stored)
    else:
        totals = history.recording_totals(db, sc, [key])
        row = totals.get(key)  # type: ignore[assignment]
        if row is None or not row.plays:
            raise NotFound("Missing recording not found.")
    found = classify(db, [row])
    visible, _ = _visible(db, sc, found, set())
    if not visible:
        raise NotFound("Missing recording not found.")
    return visible[0]


def ignore(db: Session, user: User, key: str) -> TimeMachineExclusion:
    """Leave the recording out of the missing list (an exclusion with reason ``missing_ignored``)."""
    row = _one(db, user, key).row
    return rediscovery.add_exclusion(db, user, key, "missing_ignored", title=row.title, artist=row.artist)


def add_to_wishlist(db: Session, user: User, key: str) -> WishlistItem:
    """Add the missing recording to the person's wishlist (origin ``timemachine``): by its reference recording when
    Sonara knows one, else by title and artist. Nothing is searched for or acquired."""
    from sonara.services.external_discovery import wishlist

    m = _one(db, user, key)
    r = m.row
    if r.external_recording_id is not None and m.reason == "unmatched_reference":
        return wishlist.add(db, user, recording_id=r.external_recording_id, origin="timemachine",
                            note="Played before, missing from the library (Time Machine)")  # fmt: skip
    if not r.title or not r.artist:
        raise ValidationFailed({"recording": ["Sonara doesn't know this recording's title and artist."]})
    return wishlist.add(db, user, title=r.title, artists=[r.artist], album=r.album, origin="timemachine",
                        related_track_id=m.alternatives[0] if m.alternatives else None,
                        note="Played before, missing from the library (Time Machine)")  # fmt: skip


# --- jobs and follow-ups --------------------------------------------------------------------------------------------


def _job(ctx: jobs.JobContext) -> dict[str, Any]:
    return compute(ctx.db, ctx.user, checkpoint=lambda **p: ctx.checkpoint(**p))


def _after_rebuild(db: Session, user: User) -> None:
    rediscovery.requeue(db, user, "missing")


def _register() -> None:
    from sonara.services.timemachine import aggregates

    jobs.register("missing", _job)
    aggregates.after_rebuild.register("missing", _after_rebuild, order=50, timemachine=True)


_register()
