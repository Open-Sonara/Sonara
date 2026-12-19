"""Reference-only recordings and missing references (builder MI; decisions §7, spec §54.27).

Contract: :func:`reference_recording` creates (or finds) a version-aware ``external_recordings`` row for a track
record without a file — never a bare ``tracks`` row (prune_orphans deletes those) — so playlist slots, favorites and
history keep pointing at it until the recording arrives; :func:`reconcile` fills slots and wishlist entries through
the indexed resolver; :func:`wishlist_entries` creates optional wishlist entries (``origin='migration'``,
``automatic=false``, idempotent). Never ``missing_recordings``, never acquisition from history. MI registers
``wishlist`` and ``library``.

Reference recordings are shared catalog rows (the same table Discover fills): a rollback leaves them, since other
rows may point at them by then, and they show nowhere on their own.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from typing import Any

from sqlalchemy import and_, delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    ExternalRecording,
    ExternalRecordingIdentifier,
    ImportedPlayStatistic,
    ListeningEvent,
    MigrationJob,
    MigrationJournalEntry,
    MigrationSourceMapping,
    Playlist,
    PlaylistEntry,
    WishlistItem,
)
from sonara.services.migrate.engine import StageContext
from sonara.services.migrate.records import TrackRecord

logger = logging.getLogger("sonara.migrate.references")

GLOBAL_PROVIDERS = ("spotify", "tidal", "deezer")
WISHLIST_ORIGIN = "migration"


def _mbid(value: str | None) -> uuid.UUID | None:
    from sonara.services.collections.keys import norm_uuid

    text = norm_uuid(value) if value else None
    return uuid.UUID(text) if text else None


def reference_recording(db: Session, record: TrackRecord) -> uuid.UUID:
    """The ``external_recordings`` id for a record without a file (version-aware; created when missing). A global
    provider id the recording is known by wins, then the same MusicBrainz recording or ISRC of the same version, then
    the same base title, first artist and version; "Song", "Song (Live)" and "Song (Nightcore)" stay three rows."""
    from sonara.services.collections.keys import norm_isrc
    from sonara.services.external_discovery import engine as ext

    title = (record.title or "").strip()[:500]
    if not title:
        raise ValueError("a reference recording needs a title")
    artists = [a.strip()[:300] for a in record.artists if a and a.strip()][:10]
    provider_ids = [
        (p, str(record.provider_ids[p])[:200]) for p in GLOBAL_PROVIDERS if record.provider_ids.get(p)
    ]
    wanted = ext.version_key(title)
    for provider, external_id in provider_ids:
        known = db.get(ExternalRecordingIdentifier, (provider, external_id))
        if known is not None:
            rec = db.get(ExternalRecording, known.recording_id)
            if rec is not None and ext.version_key(rec.title) == wanted:
                return rec.id
    mbid = _mbid(record.musicbrainz_recording_id or record.provider_ids.get("musicbrainz"))
    isrc = norm_isrc(record.isrc) if record.isrc else None
    row = ext.find_recording(db, title=title, artists=artists, isrc=isrc, musicbrainz_recording_id=mbid)
    if row is None:
        title_key, artist_key = ext._keys(title, artists)
        row = ExternalRecording(title=title, artists=artists, title_key=title_key, artist_key=artist_key)
        db.add(row)
    row.album = row.album or ((record.album or "").strip()[:500] or None)
    row.duration_ms = row.duration_ms or record.duration_ms
    row.isrc = row.isrc or isrc
    row.musicbrainz_recording_id = row.musicbrainz_recording_id or mbid
    row.release_year = row.release_year or (
        record.year if record.year and 1000 <= record.year <= 9999 else None
    )
    if row.explicit is None:
        row.explicit = record.explicit
    db.flush()
    if provider_ids:
        db.execute(insert(ExternalRecordingIdentifier).values(
            [{"provider": p, "external_id": e, "recording_id": row.id} for p, e in provider_ids]
        ).on_conflict_do_nothing())  # fmt: skip
    return row.id


# --- reconciling --------------------------------------------------------------------------------------------------


def reconcile(db: Session, *, user_id: uuid.UUID | None = None, limit: int = 1000) -> int:
    """Resolve unresolved references against the library (filling playlist slots and wishlist entries). Also points
    migrated history (listening events and imported play counts) and the undecided track mappings of reference
    recordings at the recording once the library has it. Bounded by ``limit`` per kind; returns how many references
    were resolved. Never creates a missing recording or asks for an acquisition."""
    from sonara.services.external_discovery import wishlist

    resolved = 0
    entries = select(PlaylistEntry).where(PlaylistEntry.external_recording_id.is_not(None),
                                          PlaylistEntry.track_id.is_(None))  # fmt: skip
    if user_id is not None:
        entries = entries.join(Playlist, Playlist.id == PlaylistEntry.playlist_id).where(
            Playlist.owner_id == user_id
        )
    resolved += wishlist.resolve_references(db, list(db.scalars(entries.limit(limit))))
    items = select(WishlistItem).where(WishlistItem.status.in_(wishlist.OPEN))
    if user_id is not None:
        items = items.where(WishlistItem.user_id == user_id)
    for item in db.scalars(items.order_by(WishlistItem.created_at).limit(limit)):
        if wishlist.resolve(db, item):
            resolved += 1
    resolved += _history(db, user_id=user_id, limit=limit)
    resolved += _mappings(db, limit=limit)
    return resolved


def reconcile_migrated(db: Session, *, limit: int = 1000) -> int:
    """The scheduled part (``wishlist.reconcile`` calls it after filling slots and entries): migrated history and
    undecided track mappings whose reference recording arrived."""
    return _history(db, user_id=None, limit=limit) + _mappings(db, limit=limit)


def _arrived(db: Session, recording_ids: list[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """Reference recordings the library has now (``local_track_id``, set only for the same version)."""
    from sonara.models import Track

    if not recording_ids:
        return {}
    rows = db.execute(select(ExternalRecording.id, ExternalRecording.local_track_id)
                      .join(Track, Track.id == ExternalRecording.local_track_id)
                      .where(in_values(ExternalRecording.id, recording_ids)))  # fmt: skip
    return {rec_id: track_id for rec_id, track_id in rows if track_id is not None}


def _history(db: Session, *, user_id: uuid.UUID | None, limit: int) -> int:
    """Imported plays and play counts of reference recordings the library has now: plays through MH's
    ``history.relink`` for each person who has such plays (it links them and rebuilds those tracks' statistics),
    imported play counts here (statistics rebuilt the same way)."""
    from sonara.models import Track
    from sonara.services import privacy
    from sonara.services.migrate import history
    from sonara.services.timemachine import sealing

    filled = 0
    people = (select(ListeningEvent.user_id)
              .join(ExternalRecording, ExternalRecording.id == ListeningEvent.external_recording_id)
              .join(Track, Track.id == ExternalRecording.local_track_id)
              .where(ListeningEvent.track_id.is_(None)))  # fmt: skip
    if user_id is not None:
        people = people.where(ListeningEvent.user_id == user_id)
    found = set(db.scalars(people.distinct().limit(limit)))
    for person in sorted(found | sealing.waiting(db, user_id)):  # Phase 43: also in months that are only sums
        filled += history.relink(db, person, limit=limit)
    touched: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    query = select(ImportedPlayStatistic.external_recording_id).where(
        ImportedPlayStatistic.track_id.is_(None), ImportedPlayStatistic.external_recording_id.is_not(None))  # fmt: skip
    if user_id is not None:
        query = query.where(ImportedPlayStatistic.user_id == user_id)
    arrived = _arrived(db, [r for r in db.scalars(query.distinct().limit(limit)) if r is not None])
    for rec_id, track_id in arrived.items():
        stmt = update(ImportedPlayStatistic).where(ImportedPlayStatistic.external_recording_id == rec_id,
                                                   ImportedPlayStatistic.track_id.is_(None))  # fmt: skip
        if user_id is not None:
            stmt = stmt.where(ImportedPlayStatistic.user_id == user_id)
        rows = db.execute(stmt.values(track_id=track_id).returning(ImportedPlayStatistic.user_id)
                          .execution_options(synchronize_session=False)).all()  # fmt: skip
        filled += len(rows)
        for row in rows:
            touched[row.user_id].add(track_id)
    for owner, tracks in touched.items():
        privacy.rebuild_track_statistics(db, owner, sorted(tracks, key=str))
    return filled


def _mappings(db: Session, *, limit: int) -> int:
    """Undecided unmatched track mappings whose reference recording arrived: they point at the track now (``high``:
    the resolver's same-version match; a person's decision is never changed)."""
    rows = list(db.execute(select(MigrationSourceMapping.id, MigrationSourceMapping.external_recording_id).where(
        MigrationSourceMapping.entity_type == "track", MigrationSourceMapping.decision.is_(None),
        MigrationSourceMapping.state == "unmatched", MigrationSourceMapping.dest_id.is_(None),
        MigrationSourceMapping.external_recording_id.is_not(None)).limit(limit)))  # fmt: skip
    arrived = _arrived(db, list({r.external_recording_id for r in rows if r.external_recording_id}))
    updated = 0
    for mapping_id, rec_id in rows:
        track_id = arrived.get(rec_id) if rec_id is not None else None
        if track_id is None:
            continue
        db.execute(update(MigrationSourceMapping).where(MigrationSourceMapping.id == mapping_id,
                                                        MigrationSourceMapping.decision.is_(None))
                   .values(dest_type="track", dest_id=track_id, state="high", method="metadata", confidence=0.95,
                           updated_at=utcnow()))  # fmt: skip
        updated += 1
    return updated


# --- wishlist entries (MD44) ----------------------------------------------------------------------------------------


def wishlist_entries(ctx: StageContext, items: list[tuple[TrackRecord, Any]]) -> int:
    """Optional wishlist entries for unmatched items when the plan asks (idempotent through mappings). ``items`` are
    ``(TrackRecord, Resolution)`` pairs; recordings already in the library are left out, an entry that exists (even
    dismissed) is never created again or reopened. Entries are ``origin='migration'``, ``automatic=false`` (no
    acquisition, no storage quota) and journaled. Returns how many were created."""
    from sonara.services.external_discovery.wishlist import _title_key

    user_id = ctx.user_id
    if user_id is None:
        return 0
    rows: dict[uuid.UUID, dict[str, Any]] = {}
    for record, resolution in items:
        if resolution is not None and getattr(resolution, "usable", lambda: False)():
            continue
        if getattr(resolution, "state", None) == "skipped" or not (record.title or "").strip():
            continue
        rec_id = getattr(resolution, "external_recording_id", None) or reference_recording(ctx.db, record)
        if rec_id in rows:
            continue
        rec = ctx.db.get(ExternalRecording, rec_id)
        if rec is None:
            continue
        rows[rec_id] = {"id": uuid.uuid4(), "user_id": user_id, "recording_id": rec_id, "title": rec.title,
                        "artists": list(rec.artists), "album": rec.album, "duration_ms": rec.duration_ms,
                        "isrc": rec.isrc, "status": "interested", "origin": WISHLIST_ORIGIN, "automatic": False,
                        "title_key": _title_key(rec.title)}  # fmt: skip
    if not rows:
        return 0
    stmt = (
        insert(WishlistItem)
        .values(list(rows.values()))
        .on_conflict_do_nothing(
            index_elements=["user_id", "recording_id"], index_where=WishlistItem.recording_id.is_not(None)
        )
    )
    created = [row.id for row in ctx.db.execute(stmt.returning(WishlistItem.id))]
    if created:
        from sonara.services.migrate import journal

        journal.record_many(ctx.db, ctx.job, "created", "discovery_wishlist", created, category=ctx.category)
        _discovery_follows(ctx.db, user_id, [r for r, v in rows.items() if v["id"] in set(created)])
    return len(created)


def _discovery_follows(db: Session, user_id: uuid.UUID, recording_ids: list[uuid.UUID]) -> None:
    """Discover's "On your wishlist" follows the entries (as ``wishlist.add`` does)."""
    from sonara.models import DiscoveryCandidate

    if recording_ids:
        db.execute(update(DiscoveryCandidate).where(DiscoveryCandidate.user_id == user_id,
                                                    in_values(DiscoveryCandidate.recording_id, recording_ids),
                                                    DiscoveryCandidate.status == "new")
                   .values(status="wishlisted").execution_options(synchronize_session=False))  # fmt: skip


# --- the wishlist category ----------------------------------------------------------------------------------------


def _estimate_wishlist(pctx: Any) -> Any:
    from sonara.services.migrate import identity
    from sonara.services.migrate.adapters.base import CategoryEstimate

    opts = identity.match_options(pctx.db, pctx.plan)
    records: list[TrackRecord] = []
    complete = True
    totals: list[int | None] = []
    for scope in pctx.users or []:
        sample, done, count = _sample_scope(pctx, scope.source_user_id)
        records.extend(sample)
        complete = complete and done
        totals.append(len(sample) if done else count)
    total = sum(t for t in totals if t is not None) if all(t is not None for t in totals) else None
    counts = identity.estimate(pctx.db, pctx.source, records, budget_s=10.0, options=opts)
    full = complete and counts["sampled"] == len(records)
    est = CategoryEstimate(category=pctx.category, records=len(records) if complete else total,
                           details={"sample": counts, "complete": full})  # fmt: skip
    if full:
        est.matched = counts["exact"] + counts["verified"]
        est.unmatched = counts["candidate"] + counts["unmatched"] + counts["conflicting"]
    else:
        est.warnings.append(f"Estimated on {counts['sampled']} wishlist entries.")
    est.warnings.append("Wishlist entries are only remembered: nothing is searched for or downloaded.")
    return est


def _sample_scope(pctx: Any, source_user_id: str) -> tuple[list[TrackRecord], bool, int | None]:
    import time

    started = time.monotonic()
    out: list[TrackRecord] = []
    total: int | None = None
    for page in pctx.adapter.iter_records(
        pctx.adapter_ctx, pctx.category, None, source_user_id=source_user_id
    ):
        if total is None and page.total is not None:
            total = int(page.total)
        out.extend(r for r in page.records if isinstance(r, TrackRecord))
        if page.cursor is None:
            return out, True, total
        if len(out) >= 10000 or time.monotonic() - started > 5.0:
            break
    return out, False, total


def _match_wishlist(ctx: StageContext, records: list[Any]) -> list[Any]:
    from sonara.services.migrate import identity

    tracks = [r for r in records if isinstance(r, TrackRecord)]
    found = identity.resolve(ctx.db, ctx.source, tracks, source_user_id=ctx.scope.source_user_id, job=ctx.job,
                             references=True)  # fmt: skip
    return list(zip(tracks, found, strict=True))


def _apply_wishlist(ctx: StageContext, pairs: list[Any]) -> Any:
    from sonara.services.migrate.engine import BatchResult

    result = BatchResult()
    wanted = []
    for record, resolution in pairs:
        if resolution.usable():
            result.matched += 1
            result.skipped += 1  # already in the library: nothing to wish for
        elif resolution.state == "skipped":
            result.skipped += 1
        elif not (record.title or "").strip():
            result.fail(resolution.source_key or "#", "A wishlist entry needs a title.", "TrackRecord")
        else:
            wanted.append((record, resolution))
    created = wishlist_entries(ctx, wanted)
    result.imported += created
    result.duplicates_prevented += (
        len({r.external_recording_id for _, r in wanted if r.external_recording_id}) - created
    )
    return result


def _rollback_wishlist(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> Any:
    """Remove the wishlist entries the job created that nobody has touched since (still ``interested``, no search,
    no download); the others stay."""
    from sonara.services.migrate.engine import RollbackOutcome

    outcome = RollbackOutcome()
    for entry in entries:
        if entry.target_table != "discovery_wishlist" or entry.op != "created":
            outcome.kept_referenced.append(entry.id)
            continue
        try:
            item_id = uuid.UUID(entry.target_id)
        except ValueError:
            outcome.kept_referenced.append(entry.id)
            continue
        item = db.get(WishlistItem, item_id)
        if item is None:
            outcome.reverted.append(entry.id)
        elif (item.status != "interested" or item.download_job_id is not None or item.searched_at is not None
              or item.note):  # fmt: skip
            outcome.kept_modified.append(entry.id)
        else:
            if not dry_run:
                db.execute(delete(WishlistItem).where(and_(WishlistItem.id == item_id)))
            outcome.reverted.append(entry.id)
    if outcome.kept_modified:
        outcome.notes.append(
            f"{len(outcome.kept_modified)} wishlist entries changed since the import were kept."
        )
    return outcome


def _register() -> None:
    from sonara.services.migrate.engine import IDENTITY_BATCH_MAX, register_category

    register_category("wishlist", estimate=_estimate_wishlist, match=_match_wishlist, apply=_apply_wishlist,
                      rollback=_rollback_wishlist, batch_size=IDENTITY_BATCH_MAX)  # fmt: skip


_register()

__all__ = ["reconcile", "reconcile_migrated", "reference_recording", "wishlist_entries"]
