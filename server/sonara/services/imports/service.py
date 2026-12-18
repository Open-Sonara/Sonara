"""Playlist import workflow: parse → match (background) → review → apply as an ordered playlist."""

from __future__ import annotations

import os
import uuid
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.ordering import keys_after
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.paths import is_within
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import (
    AudioFile,
    ImportBatch,
    ImportEntry,
    LibraryRoot,
    Playlist,
    PlaylistEntry,
    PlaylistFolder,
    Track,
    User,
)
from sonara.services import matching
from sonara.services import playlists as playlist_service
from sonara.services.imports.parsers import ImportedPlaylist
from sonara.services.settings import MatchingSettings, get_group
from sonara.worker import dispatch

STALE_AFTER = timedelta(minutes=10)
MATCHED_STATUSES = ("matched",)


def thresholds(db: Session) -> matching.Thresholds:
    cfg = get_group(db, "matching", MatchingSettings)
    return matching.Thresholds(auto=cfg.auto_threshold, review=cfg.review_threshold)


# --- create -------------------------------------------------------------------------------------------------


def create_batch(
    db: Session, user: User, playlist: ImportedPlaylist, *, source_ref: str | None
) -> ImportBatch:
    batch = ImportBatch(
        owner_id=user.id,
        source_type=playlist.source_type,
        source_ref=(source_ref or "")[:2000] or None,
        name=playlist.name[:200],
        description=playlist.description[:2000],
        total=len(playlist.entries),
        heartbeat_at=utcnow(),
    )
    db.add(batch)
    db.flush()
    db.add_all(
        ImportEntry(
            batch_id=batch.id,
            position=i,
            title=e.title[:500],
            artists=[a[:500] for a in e.artists[:20]],
            album=e.album[:500] if e.album else None,
            duration_ms=e.duration_ms,
            isrc=e.isrc,
            explicit=e.explicit,
            source_id=e.source_id,
            source_url=e.source_url,
            location=e.location,
        )
        for i, e in enumerate(playlist.entries)
    )
    db.flush()
    dispatch.enqueue_after_commit(db, "imports.match", queue="interactive", batch_id=str(batch.id))
    return batch


def set_folder(
    db: Session, batch: ImportBatch, user: User, *, folder_id: uuid.UUID | None, folder_name: str | None
) -> None:
    """Remember the folder the playlist goes into when it's created (a folder named here is made only then).

    Neither given clears an earlier choice (the playlist goes to the top level).
    """
    name = (folder_name or "").strip()
    if folder_id is not None and name:
        raise ValidationFailed({"folder_name": ["choose a folder or name a new one, not both"]})
    if folder_id is not None:
        playlist_service.folder_for(db, user, folder_id=folder_id)  # checks it's the user's own
    options = {k: v for k, v in (batch.options or {}).items() if k not in ("folder_id", "folder_name")}
    if folder_id is not None:
        options["folder_id"] = str(folder_id)
    elif name:
        options["folder_name"] = name[:100]
    batch.options = options
    db.flush()


def folder_of(db: Session, batch: ImportBatch) -> tuple[uuid.UUID | None, str | None]:
    """The folder chosen for the playlist: an existing one (id, name), or (None, a name to find or make on apply)."""
    options = batch.options or {}
    raw = options.get("folder_id")
    if raw:
        try:
            folder = db.get(PlaylistFolder, uuid.UUID(str(raw)))
        except ValueError:
            folder = None
        # A folder deleted since is forgotten: the playlist goes to the top level.
        return (
            (folder.id, folder.name)
            if folder is not None and folder.owner_id == batch.owner_id
            else (None, None)
        )
    name = options.get("folder_name")
    return None, (name if isinstance(name, str) and name.strip() else None)


def _folder_on_apply(db: Session, batch: ImportBatch, user: User) -> uuid.UUID | None:
    folder_id, name = folder_of(db, batch)
    return folder_id if folder_id is not None else playlist_service.folder_for(db, user, folder_name=name)


def get_batch(db: Session, user: User, batch_id: uuid.UUID) -> ImportBatch:
    batch = db.get(ImportBatch, batch_id)
    if batch is None or batch.owner_id != user.id:
        raise NotFound("Import not found.")
    return batch


def list_batches(db: Session, user: User, *, limit: int = 50) -> list[ImportBatch]:
    return list(
        db.scalars(
            select(ImportBatch)
            .where(ImportBatch.owner_id == user.id)
            .order_by(ImportBatch.created_at.desc())
            .limit(limit)
        )
    )


# --- matching -----------------------------------------------------------------------------------------------------


def _file_match(db: Session, location: str) -> uuid.UUID | None:
    """An M3U path that points into a library root identifies the file directly. Phase 31: so does a
    ``storage://<location id>/<key>`` entry (what playlist exports write for files in remote libraries)."""
    if location.startswith("storage://"):
        location_id, _, key = location[len("storage://") :].partition("/")
        if not key:
            return None
        return db.scalar(
            select(AudioFile.track_id)
            .join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
            .where(LibraryRoot.path == f"storage://{location_id}", AudioFile.relative_path == key,
                   AudioFile.status == "present")
        )  # fmt: skip
    path = Path(location)
    if not path.is_absolute():
        return None
    real = Path(os.path.realpath(path))
    for root in db.scalars(select(LibraryRoot)):
        if root.path.startswith("storage://"):  # a remote library has no folder
            continue
        root_real = Path(os.path.realpath(root.path))
        if is_within(real, root_real):
            relative = real.relative_to(root_real).as_posix()
            return db.scalar(
                select(AudioFile.track_id).where(
                    AudioFile.library_root_id == root.id,
                    AudioFile.relative_path == relative,
                    AudioFile.status == "present",
                )
            )
    return None


def match_entry(
    db: Session, entry: ImportEntry, limits: matching.Thresholds, prefs: object | None = None
) -> None:
    if entry.status in ("rejected", "skipped") or entry.decision == "user":
        return
    if entry.location:
        track_id = _file_match(db, entry.location)
        if track_id is not None:
            entry.track_id, entry.score, entry.decision, entry.status = track_id, 100, "file", "matched"
            entry.factors, entry.candidates = {"identifier": "file_path"}, []
            return
    ref = matching.TrackRef(
        title=entry.title,
        artists=tuple(entry.artists or ()),
        album=entry.album,
        duration_ms=entry.duration_ms,
        isrc=entry.isrc,
        explicit=entry.explicit,
    )
    result = matching.match(
        db, ref, limits, prefs, owned=True
    )  # a recording in the recycle bin is still owned
    entry.candidates = [
        {"track_id": str(track_id), "score": s.score, "factors": s.factors}
        for track_id, s in result.candidates
    ]
    entry.decision = result.decision
    if result.best is not None:
        entry.score = result.best[1].score
        entry.factors = result.best[1].factors
    else:
        entry.score, entry.factors = None, {}
    if result.decision == "auto" and result.best is not None:
        entry.track_id, entry.status = result.best[0], "matched"
    elif result.decision == "review" and result.best is not None:
        entry.track_id, entry.status = result.best[0], "review"  # suggested, not linked until approved
    else:
        entry.track_id, entry.status = None, "unmatched"


def recount(db: Session, batch: ImportBatch) -> None:
    rows = dict(
        db.execute(
            select(ImportEntry.status, func.count())
            .where(ImportEntry.batch_id == batch.id)
            .group_by(ImportEntry.status)
        ).all()
    )
    batch.matched = int(rows.get("matched", 0))
    batch.review = int(rows.get("review", 0))
    batch.unmatched = int(rows.get("unmatched", 0)) + int(rows.get("pending", 0))
    batch.skipped = int(rows.get("skipped", 0)) + int(rows.get("rejected", 0))
    batch.duplicates_avoided = int(
        db.scalar(
            select(func.count())
            .select_from(ImportEntry)
            .where(ImportEntry.batch_id == batch.id, ImportEntry.status == "matched")
        )
        or 0
    )


def run_matching(batch_id: uuid.UUID, *, only_unmatched: bool = False) -> str:
    """Background job: match every pending entry, committing progress in chunks."""
    session_factory = get_sessionmaker()
    with session_factory() as db:
        claimed = db.execute(
            update(ImportBatch)
            .where(ImportBatch.id == batch_id, ImportBatch.state.in_(("queued",)))
            .values(state="matching", heartbeat_at=utcnow(), error=None)
            .returning(ImportBatch.id)
        ).first()
        db.commit()
        if claimed is None:
            return "skipped"
        try:
            limits = thresholds(db)
            statuses = (
                ("pending", "unmatched", "review")
                if only_unmatched
                else ("pending", "unmatched", "review", "matched")
            )
            ids = list(
                db.scalars(
                    select(ImportEntry.id)
                    .where(ImportEntry.batch_id == batch_id, ImportEntry.status.in_(statuses))
                    .order_by(ImportEntry.position)
                )
            )
            from sonara.services.versions import prefs as version_prefs

            owner = db.scalar(select(ImportBatch.owner_id).where(ImportBatch.id == batch_id))
            listener = version_prefs.load(db, owner)
            for start in range(0, len(ids), 100):
                for entry in db.scalars(
                    select(ImportEntry).where(ImportEntry.id.in_(ids[start : start + 100]))
                ):
                    match_entry(db, entry, limits, listener)
                batch = db.get(ImportBatch, batch_id)
                assert batch is not None
                if batch.state == "cancelled":
                    db.commit()
                    return "cancelled"
                batch.heartbeat_at = utcnow()
                recount(db, batch)
                db.commit()
            batch = db.get(ImportBatch, batch_id)
            assert batch is not None
            recount(db, batch)
            batch.state = "applied" if batch.playlist_id else "ready"
            if batch.playlist_id:
                _sync_playlist(db, batch)
            batch.finished_at = utcnow()
            searching = False
            if batch.state == "ready":
                from sonara.services.imports import after_match

                # What the import was asked to do next (look for or download the missing tracks); runs once.
                searching = after_match.run(db, batch)
                if not searching:
                    _notify_ready(db, batch)
            db.commit()
            return "queued" if searching else batch.state
        except Exception as exc:
            db.rollback()
            db.execute(
                update(ImportBatch)
                .where(ImportBatch.id == batch_id)
                .values(state="failed", error=f"{type(exc).__name__}: {exc}"[:2000], finished_at=utcnow())
            )
            failed = db.get(ImportBatch, batch_id)
            if failed is not None:
                from sonara.services import notifications

                notifications.notify(db, failed.owner_id, "imports", f"Import \u201c{failed.name}\u201d failed",
                                     failed.error or "", data={"import_id": str(failed.id)})  # fmt: skip
            db.commit()
            raise


def _notify_ready(db: Session, batch: ImportBatch) -> None:
    from sonara.services import notifications

    parts = [f"{batch.matched} matched"]
    if batch.review:
        parts.append(f"{batch.review} to review")
    if batch.unmatched:
        parts.append(f"{batch.unmatched} not found")
    downloads = (batch.options or {}).get("after_match_result") or {}
    if downloads.get("queued"):
        parts.append(f"{downloads['queued']} downloading")
    if downloads.get("not_authorized"):
        parts.append(f"{downloads['not_authorized']} not from an authorized source")
    notifications.notify(db, batch.owner_id, "imports", f"Import \u201c{batch.name}\u201d is ready",
                         ", ".join(parts) + ".", data={"import_id": str(batch.id)})  # fmt: skip


def retry(db: Session, batch: ImportBatch) -> ImportBatch:
    if batch.state in ("queued", "matching"):
        raise Conflict("This import is already being processed.")
    batch.state = "queued"
    batch.heartbeat_at = utcnow()
    db.flush()
    dispatch.enqueue_after_commit(
        db, "imports.match", queue="interactive", batch_id=str(batch.id), only_unmatched=True
    )
    return batch


def delete_batch(db: Session, batch: ImportBatch) -> None:
    """Delete an import and its entries. A playlist created from it is kept."""
    if batch.state == "matching":
        raise Conflict("Cancel the import before deleting it.")
    db.delete(batch)
    db.flush()


def cancel(db: Session, batch: ImportBatch) -> ImportBatch:
    if batch.state in ("queued", "matching"):
        batch.state = "cancelled"
        batch.finished_at = utcnow()
        db.flush()
    return batch


def reconcile(db: Session) -> int:
    """Requeue matching jobs whose worker died (called by the scheduler)."""
    now = utcnow()
    stale = list(
        db.scalars(
            select(ImportBatch)
            .where(
                ImportBatch.state.in_(("queued", "matching")), ImportBatch.heartbeat_at < now - STALE_AFTER
            )
            .with_for_update(skip_locked=True)
        )
    )
    for batch in stale:
        batch.state, batch.heartbeat_at = "queued", now
        dispatch.enqueue_after_commit(db, "imports.match", queue="interactive", batch_id=str(batch.id))
    return len(stale)


# --- review -------------------------------------------------------------------------------------------------------


def list_entries(
    db: Session, batch: ImportBatch, *, status: str | None, limit: int, cursor: str | None
) -> tuple[list[ImportEntry], str | None]:
    stmt = select(ImportEntry).where(ImportEntry.batch_id == batch.id).order_by(ImportEntry.position)
    if status:
        stmt = stmt.where(ImportEntry.status == status)
    if cursor:
        (last,) = decode_cursor(cursor, 1)
        stmt = stmt.where(ImportEntry.position > int(last))
    rows = list(db.scalars(stmt.limit(limit + 1)))
    next_cursor = encode_cursor([rows[limit - 1].position]) if len(rows) > limit else None
    return rows[:limit], next_cursor


def decide_entry(
    db: Session,
    batch: ImportBatch,
    entry_id: uuid.UUID,
    user: User,
    *,
    action: str,
    track_id: uuid.UUID | None,
) -> ImportEntry:
    entry = db.get(ImportEntry, entry_id)
    if entry is None or entry.batch_id != batch.id:
        raise NotFound("Import entry not found.")
    if action == "accept":
        if entry.track_id is None:
            raise ValidationFailed({"action": ["there is no suggested match to accept"]})
        entry.status = "matched"
    elif action == "select":
        if (
            track_id is None
            or db.scalar(select(Track.id).where(Track.id == track_id, Track.available.is_(True))) is None
        ):
            raise ValidationFailed({"track_id": ["choose an available track"]})
        entry.track_id, entry.status, entry.score = track_id, "matched", entry.score
    elif action == "reject":
        entry.track_id, entry.status = None, "rejected"
    elif action == "skip":
        entry.track_id, entry.status = None, "skipped"
    else:
        raise ValidationFailed({"action": ["must be accept, select, reject or skip"]})
    entry.decision = "user"
    entry.reviewed_by_id = user.id
    db.flush()
    recount(db, batch)
    if batch.playlist_id:
        _sync_playlist(db, batch)
    return entry


def approve_all(db: Session, batch: ImportBatch, user: User, *, min_score: int | None) -> int:
    floor = min_score if min_score is not None else thresholds(db).review
    result = db.execute(
        update(ImportEntry)
        .where(
            ImportEntry.batch_id == batch.id,
            ImportEntry.status == "review",
            ImportEntry.track_id.isnot(None),
            ImportEntry.score >= floor,
        )
        .values(status="matched", decision="user", reviewed_by_id=user.id)
        .execution_options(synchronize_session=False)
    )
    db.expire_all()
    recount(db, batch)
    if batch.playlist_id:
        _sync_playlist(db, batch)
    return int(getattr(result, "rowcount", 0) or 0)


# --- apply ---------------------------------------------------------------------------------------------------------


def apply(
    db: Session, batch: ImportBatch, user: User, *, name: str | None, skipped_in_playlist: bool = False
) -> Playlist:
    """Create the playlist in the original order. Unmatched entries keep their slot (unavailable)."""
    if batch.state in ("queued", "matching"):
        raise Conflict("Matching is still running; wait for it to finish.")
    if batch.playlist_id:
        playlist = db.get(Playlist, batch.playlist_id)
        if playlist is not None:
            _sync_playlist(db, batch)
            return playlist
    playlist = playlist_service.create_playlist(
        db,
        user,
        name=name or batch.name,
        description=batch.description,
        folder_id=_folder_on_apply(db, batch, user),
    )
    playlist.kind = "imported"
    entries = list(
        db.scalars(select(ImportEntry).where(ImportEntry.batch_id == batch.id).order_by(ImportEntry.position))
    )
    included = [e for e in entries if skipped_in_playlist or e.status not in ("skipped", "rejected")]
    for entry, position in zip(included, keys_after(None, len(included)), strict=True):
        linked = entry.track_id if entry.status == "matched" else None
        pe = PlaylistEntry(
            playlist_id=playlist.id,
            track_id=linked,
            position=position,
            added_by_id=user.id,
            title_snapshot=entry.title,
            artist_snapshot=", ".join(entry.artists or [])[:500] or None,
            external_recording_id=_reference(db, batch, user, entry) if linked is None else None,
        )
        db.add(pe)
        db.flush()
        entry.playlist_entry_id = pe.id
    batch.playlist_id = playlist.id
    batch.state = "applied"
    from sonara.services import preference_changes as changes

    # a playlist file doesn't say when a track was added: the date is the import's
    changes.log_many(db, user.id, [changes.Change("playlist_added", "track", e.track_id, playlist_id=playlist.id,
                                                  date_known=False)
                                   for e in included if e.status == "matched" and e.track_id is not None],
                     source="import")  # fmt: skip
    playlist_service._touch(db, playlist)
    from sonara.services import providers

    providers.link_import_matches(db, batch)
    return playlist


def _reference(db: Session, batch: ImportBatch, user: User, entry: ImportEntry) -> uuid.UUID | None:
    """The reference recording (``external_recordings``, version-aware) an unmatched slot waits for, so it fills by
    itself once the recording arrives (``references.reconcile``; Sonara Migration's playlists do the same). None for
    skipped entries, entries without a title and demo guests (reference recordings are shared catalog rows)."""
    from sonara.services import providers
    from sonara.services.migrate import references
    from sonara.services.migrate.records import TrackRecord

    if entry.status == "skipped" or not (entry.title or "").strip() or user.kind == "demo":
        return None
    provider_ids: dict[str, str] = {}
    provider = providers.PROVIDER_OF_SOURCE.get(batch.source_type)
    raw = (entry.source_id or "").strip()
    if provider in references.GLOBAL_PROVIDERS and raw:
        raw = raw.removeprefix(f"{provider}:track:")
        if raw and ":" not in raw and "/" not in raw:
            provider_ids[provider] = raw
    record = TrackRecord(source_id=raw or str(entry.id), title=entry.title, artists=list(entry.artists or []),
                         album=entry.album, duration_ms=entry.duration_ms, isrc=entry.isrc, explicit=entry.explicit,
                         provider_ids=provider_ids)  # fmt: skip
    try:
        with db.begin_nested():
            return references.reference_recording(db, record)
    except ValueError:
        return None


def _sync_playlist(db: Session, batch: ImportBatch) -> None:
    """Fill (or clear) playlist slots after review decisions or re-matching."""
    playlist = db.get(Playlist, batch.playlist_id) if batch.playlist_id else None
    if playlist is None:
        return
    for entry in db.scalars(
        select(ImportEntry).where(ImportEntry.batch_id == batch.id, ImportEntry.playlist_entry_id.isnot(None))
    ):
        pe = db.get(PlaylistEntry, entry.playlist_entry_id)
        if pe is None:
            continue
        desired = entry.track_id if entry.status == "matched" else None
        if pe.track_id != desired:
            pe.track_id = desired
    db.flush()
    playlist_service._touch(db, playlist)


def entry_tracks(db: Session, entries: Sequence[ImportEntry]) -> dict[uuid.UUID, Track]:
    ids = {e.track_id for e in entries if e.track_id}
    for e in entries:
        for c in e.candidates or []:
            try:
                ids.add(uuid.UUID(str(c.get("track_id"))))
            except ValueError:
                continue
    if not ids:
        return {}
    from sqlalchemy.orm import selectinload

    return {
        t.id: t
        for t in db.scalars(
            select(Track).where(in_values(Track.id, ids)).options(selectinload(Track.artist_links))
        ).unique()
    }
