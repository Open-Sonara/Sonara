"""Permanent deletion from the recycle bin, and its expiry (owner: recycle builder, decisions §12, spec 55.22).

**Purge** is separate and deliberate: :func:`preview` lists what goes (recordings, files, entities), what still
refers to it (playlist slots, likes, collections, compilation parts), which recovery points still hold it and until
when (retention, provider locks), and the consequence; :func:`purge` needs the entity count as confirmation. Library
items need ``vault.manage`` and are guarded first (``protection.guard`` ``tracks.purge`` / ``audio_file.purge``: a
recovery point or a protected copy before anything is deleted). A recording's purge fills the listening history's
and playlist slots' text first (VG10, VG21), deletes the rows, deletes the files held in ``.sonara-trash`` (files
Sonara never moved stay on disk: it never deletes audio it didn't take into the bin) and writes a ``track_purge`` /
``file_purge`` deletion record with each file's library, relative path, size and SHA-256 so the scanner never
catalogues a file left in place again. Snapshot entries drop their snapshot and write ``entity_purge``.

**Expiry** (maintenance step ``recycle_bin.expire``): owners are told three days before. Snapshot entries expire by
dropping the snapshot (``entity_purge``, reason ``expired``). Library entries become ``expired`` and stay restorable
until someone purges them, unless ``recycle_bin_purge_files`` is on (then a ``purge`` job, guarded like any purge).
Nothing is ever deleted silently.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden
from sonara.core.paths import safe_join
from sonara.core.timeutil import utcnow
from sonara.db.base import Base
from sonara.models import (
    AudioFile,
    ListeningEvent,
    PlaylistEntry,
    TimeMachineMonth,
    Track,
    TrackArtist,
    User,
    VaultDeletionRecord,
    VaultDestination,
    VaultJob,
    VaultProtectedAsset,
    VaultRecycleBin,
)
from sonara.services.timemachine import sealing
from sonara.services.vault import config, deletions, events, jobs, maintenance, protection, recycle
from sonara.services.vault.recycle import GROUP_TYPES, LIBRARY_TYPES, OPEN_STATES, TRASH_DIR
from sonara.services.vault.recycle_entities import ENTITIES

logger = logging.getLogger("sonara.vault.recycle")

INLINE_TRACKS = 25  # recordings purged in the request; more go to a ``purge`` job
INLINE_HASH_BYTES = 512 * 1024 * 1024  # files left in place without a known SHA-256 hashed in the request
NOTICE_DAYS = 3

__all__ = ["expire", "preview", "purge", "purge_many", "reapply_purge"]


# --- what a purge takes -------------------------------------------------------------------------------------------


def _targets(db: Session, entry: VaultRecycleBin) -> list[VaultRecycleBin]:
    """The entries a purge of ``entry`` deletes: a group's open entries, or the entry and its open children (a
    subscription's playlist)."""
    children = list(db.scalars(select(VaultRecycleBin).where(VaultRecycleBin.group_id == entry.id,
                                                             VaultRecycleBin.state.in_(OPEN_STATES))
                               .order_by(VaultRecycleBin.created_at, VaultRecycleBin.id)))  # fmt: skip
    if entry.entity_type in GROUP_TYPES:
        return children
    return [entry, *children]


def _track_ids(entries: list[VaultRecycleBin]) -> list[uuid.UUID]:
    return [uuid.UUID(e.entity_id) for e in entries if e.entity_type == "track"]


def _guard_kind(entry: VaultRecycleBin) -> str:
    return "audio_file.purge" if entry.entity_type == "audio_file" else "tracks.purge"


def _file_ids(db: Session, entries: list[VaultRecycleBin]) -> list[uuid.UUID]:
    ids = [uuid.UUID(e.entity_id) for e in entries if e.entity_type == "audio_file"]
    tracks = _track_ids(entries)
    if tracks:
        ids.extend(db.scalars(select(AudioFile.id).where(AudioFile.track_id.in_(tracks),
                                                         AudioFile.status != "retired")))  # fmt: skip
    return list(dict.fromkeys(ids))


def _parts(db: Session, track_ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    """Compilation parts cut from these recordings: they'd lose their audio, so they block a purge."""
    from sonara.models import VirtualTrack

    if not track_ids:
        return []
    rows = db.execute(select(Track.id, Track.title, Track.deleted_at).join(VirtualTrack, VirtualTrack.track_id == Track.id)
                      .where(VirtualTrack.source_track_id.in_(track_ids)).limit(200)).all()  # fmt: skip
    return [
        {"track_id": str(t), "title": title, "in_recycle_bin": deleted is not None}
        for t, title, deleted in rows
    ]


def _shared(db: Session, track_ids: list[uuid.UUID]) -> dict[str, Any]:
    from sonara.models import CollectionRequirement, Favorite

    if not track_ids:
        return {"playlist_slots": 0, "playlists": 0, "favorites": 0, "collection_requirements": 0, "plays": 0,
                "compilation_parts": []}  # fmt: skip
    slots = db.execute(select(func.count(PlaylistEntry.id), func.count(func.distinct(PlaylistEntry.playlist_id)))
                       .where(PlaylistEntry.track_id.in_(track_ids))).one()  # fmt: skip
    favorites = db.scalar(select(func.count()).select_from(Favorite).where(
        Favorite.entity_type == "track", Favorite.entity_id.in_(track_ids))) or 0  # fmt: skip
    requirements = db.scalar(select(func.count()).select_from(CollectionRequirement).where(
        or_(CollectionRequirement.track_id.in_(track_ids),
            CollectionRequirement.satisfied_track_id.in_(track_ids)))) or 0  # fmt: skip
    plays = db.scalar(select(func.count()).select_from(ListeningEvent)
                      .where(ListeningEvent.track_id.in_(track_ids))) or 0  # fmt: skip
    # and those that are only left in sums
    plays += db.scalar(select(func.sum(TimeMachineMonth.events)).where(*sealing.of_tracks(track_ids))) or 0
    return {"playlist_slots": int(slots[0] or 0), "playlists": int(slots[1] or 0), "favorites": int(favorites),
            "collection_requirements": int(requirements), "plays": int(plays),
            "compilation_parts": _parts(db, track_ids)}  # fmt: skip


def _media_backups(db: Session, file_ids: list[uuid.UUID]) -> dict[str, Any]:
    if not file_ids:
        return {"files": 0, "points": 0, "destinations": []}
    rows = db.execute(select(VaultProtectedAsset.asset_id, VaultProtectedAsset.point_id, VaultDestination.name,
                             VaultDestination.immutable_days)
                      .join(VaultDestination, VaultDestination.id == VaultProtectedAsset.destination_id)
                      .where(VaultProtectedAsset.asset_type == "audio",
                             VaultProtectedAsset.asset_id.in_(file_ids))).all()  # fmt: skip
    destinations: dict[str, int | None] = {}
    for _, _, name, days in rows:
        destinations[name] = days
    return {"files": len({r[0] for r in rows}), "points": len({r[1] for r in rows if r[1]}),
            "destinations": [{"name": n, "immutable_days": d} for n, d in sorted(destinations.items())]}  # fmt: skip


def _held(entries: list[VaultRecycleBin]) -> list[dict[str, Any]]:
    return [f for e in entries for f in e.media or [] if f.get("state") in ("held", "moving")]


def _left(entries: list[VaultRecycleBin]) -> list[dict[str, Any]]:
    return [f for e in entries for f in e.media or [] if f.get("state") not in ("held", "moving", "deleted")]


def _consequence(entry: VaultRecycleBin, count: int, held: int, left: int, points: dict[str, Any]) -> str:
    if entry.entity_type in LIBRARY_TYPES:
        what = "file" if entry.entity_type == "audio_file" else ("recording" if count == 1 else "recordings")
        parts = [f"Deletes {count} {what} permanently: {'it' if count == 1 else 'they'} can't be restored from the "
                 "recycle bin any more. Playlist slots keep the title and artist as text, and listening history keeps "
                 "plays by name."]  # fmt: skip
        if held:
            parts.append(f"{held} file{'s' if held != 1 else ''} held in the recycle bin folder "
                         f"{'are' if held != 1 else 'is'} deleted from disk or storage.")  # fmt: skip
        if left:
            parts.append(f"{left} file{'s' if left != 1 else ''} Sonara didn't move "
                         f"{'stay' if left != 1 else 'stays'} where {'they are' if left != 1 else 'it is'} "
                         "(Sonara never deletes those); scans won't add them again.")  # fmt: skip
    else:
        noun = ENTITIES[entry.entity_type].noun
        parts = [f"Deletes the {noun} “{entry.label}” permanently: it can't be restored from the recycle bin any "
                 "more."]  # fmt: skip
    parts.append(deletions.backup_text(points))
    return " ".join(p for p in parts if p)


def preview(db: Session, entry_id: uuid.UUID, *, actor: User) -> dict[str, Any]:
    """``POST /vault/recycle-bin/{id}/purge/preview``: what a purge would delete and what it leaves (nothing is
    changed). ``count`` is the confirmation :func:`purge` needs."""
    entry = recycle.get_entry(db, actor, entry_id)
    if not recycle.can_purge(actor, entry):
        raise Forbidden(
            "Only Vault managers can delete this permanently.", details={"missing": ["vault.manage"]}
        )
    if entry.state not in OPEN_STATES:
        raise Conflict("It isn't in the recycle bin any more.", details={"state": entry.state})
    entries = _targets(db, entry)
    track_ids = _track_ids(entries)
    library = entry.entity_type in LIBRARY_TYPES
    points = deletions.points_summary(db, before=None if library else entry.created_at)
    held, left = _held(entries), _left(entries)
    shared = _shared(db, track_ids) if library else {}
    blockers = []
    if shared.get("compilation_parts"):
        blockers.append("Compilation parts are cut from these recordings: remove the parts first.")
    count = len(entries)
    out: dict[str, Any] = {
        "entry_id": entry.id, "entity_type": entry.entity_type, "label": entry.label, "count": count,
        "items": [{"entry_id": e.id, "entity_type": e.entity_type, "entity_id": e.entity_id, "label": e.label}
                  for e in entries[:200]],
        "entities": {"recordings": len(track_ids),
                     "audio_files": sum(1 for e in entries if e.entity_type == "audio_file"),
                     "other": sum(1 for e in entries if e.entity_type not in LIBRARY_TYPES)},
        "files": {"delete": len(held), "delete_bytes": sum(int(f.get("size") or 0) for f in held),
                  "left_in_place": len(left)},
        "shared": shared,
        "recovery_points": points,
        "media_backups": _media_backups(db, _file_ids(db, entries)) if library else None,
        "protection": {"kind": _guard_kind(entry), "requirement": config.settings(db).requirement(_guard_kind(entry))}
        if library else None,
        "blockers": blockers,
        "consequence": _consequence(entry, count, len(held), len(left), points),
    }  # fmt: skip
    return out


# --- purging ------------------------------------------------------------------------------------------------------


def _purge_snapshot_entry(
    db: Session, entry: VaultRecycleBin, *, actor_id: uuid.UUID | None, reason: str
) -> None:
    deletions.record(db, kind="entity_purge", actor_id=actor_id, reason=reason,
                     subject={"entity_type": entry.entity_type, "entity_id": entry.entity_id})  # fmt: skip
    recycle._drop_snapshot(db, entry)
    entry.state, entry.purged_at, entry.restorable = "purged", utcnow(), False
    entry.blocker = "Deleted permanently." if reason != "expired" else "It expired."
    db.flush()
    recycle.publish(db, entry)


_FILL_CHUNK = 5000
# The names a gone recording keeps: its title, primary artists in credit order and album title (as ``_fill_text``
# always kept them), written only where a snapshot is still empty.
_FILL_NAMES = """WITH names AS (
  SELECT t.id, left(coalesce(t.title, ''), 500) AS title,
         left(nullif((SELECT string_agg(a.name, ', ' ORDER BY ta.position) FROM track_artists ta
                      JOIN artists a ON a.id = ta.artist_id WHERE ta.track_id = t.id AND ta.role = 'primary'), ''),
              500) AS artist,
         left(nullif(al.title, ''), 500) AS album
  FROM tracks t LEFT JOIN albums al ON al.id = t.album_id WHERE t.id = ANY(:ids))"""


# Sonara Blend's tables with a recording in them (Phase 42, ``models.blend.RecordingColumns``): shown as a reference once the
# track is gone. Read from the models, so a table added later is filled in by itself.
_BLEND_ROWS = tuple(
    t.name
    for t in Base.metadata.sorted_tables
    if t.name.startswith("blend_") and {"track_id", "title", "artist", "album"} <= set(t.c.keys())
)


def fill_snapshots(db: Session, track_ids: list[uuid.UUID]) -> None:
    """Before these tracks are deleted for good: their plays, playlist slots and rows of Blends keep the recording by
    name (VG10, VG21, TI13), and Time Machine's rollups of the months holding their plays are marked for a rebuild
    (the plays are keyed by name from now on). Set-based, for any number of tracks; call it **before** the delete."""
    from sonara.services.timemachine import aggregates as timemachine_aggregates
    from sonara.services.timemachine import sealing

    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return
    db.flush()
    timemachine_aggregates.invalidate_tracks(db, ids)
    for start in range(0, len(ids), _FILL_CHUNK):
        chunk = ids[start : start + _FILL_CHUNK]
        db.execute(text(_FILL_NAMES + """
UPDATE listening_events e SET title_snapshot = coalesce(e.title_snapshot, n.title),
  artist_snapshot = coalesce(e.artist_snapshot, n.artist), album_snapshot = coalesce(e.album_snapshot, n.album)
FROM names n WHERE e.track_id = n.id
  AND (e.title_snapshot IS NULL OR e.artist_snapshot IS NULL OR e.album_snapshot IS NULL)"""), {"ids": chunk})  # fmt: skip
        db.execute(text(_FILL_NAMES + """
UPDATE playlist_entries p SET title_snapshot = coalesce(p.title_snapshot, n.title),
  artist_snapshot = coalesce(p.artist_snapshot, n.artist)
FROM names n WHERE p.track_id = n.id AND (p.title_snapshot IS NULL OR p.artist_snapshot IS NULL)"""),
                   {"ids": chunk})  # fmt: skip
        # Phase 43: plays that are only left in sums keep the recording by name as well
        names = db.execute(text(_FILL_NAMES + " SELECT id, title, artist, album FROM names"), {"ids": chunk})  # noqa: S608
        sealing.detached(db, {row.id: (row.title, row.artist, row.album) for row in names})
        for table in _BLEND_ROWS:
            db.execute(text(_FILL_NAMES + """
UPDATE {table} b SET title = coalesce(b.title, n.title), artist = coalesce(b.artist, n.artist),
  album = coalesce(b.album, n.album)
FROM names n WHERE b.track_id = n.id AND (b.title IS NULL OR b.artist IS NULL OR b.album IS NULL)""".replace("{table}", table)),
                       {"ids": chunk})  # fmt: skip


def _fill_text(db: Session, track: Track) -> None:
    """Listening history and playlist slots keep the recording by name once it's gone (VG10, VG21)."""
    fill_snapshots(db, [track.id])


def _held_file(audio: AudioFile) -> bool:
    return audio.status == "trashed" and audio.relative_path.startswith(f"{TRASH_DIR}/")


def _local_path(audio: AudioFile) -> Path | None:
    from sonara.services.storage import media

    if media.is_remote_root(audio.library_root):
        return None
    try:
        return safe_join(Path(audio.library_root.path), audio.relative_path)
    except Exception:
        return None


def _purge_fact(audio: AudioFile, *, hash_left: bool) -> dict[str, Any]:
    digest = audio.content_hash.hex() if audio.content_hash else None
    left = not _held_file(audio)
    if left and digest is None and hash_left:
        path = _local_path(audio)
        if path is not None and path.is_file():
            with contextlib.suppress(OSError):
                from sonara.services.storage.objects import sha256_file

                digest = sha256_file(path).hex()
    return {"audio_file_id": str(audio.id), "root_id": str(audio.library_root_id),
            "relative_path": audio.relative_path, "size": int(audio.size_bytes or 0), "sha256": digest,
            "mtime": audio.mtime.isoformat() if audio.mtime else None, "etag": audio.object_etag,
            "left_in_place": left}  # fmt: skip


def _delete_held(db: Session, audio: AudioFile, actor: User | None) -> None:
    """Delete a file the recycle bin holds (``.sonara-trash/<entry>/``); never any other file."""
    from sonara.services.storage import media

    if not _held_file(audio):
        return
    root = audio.library_root
    if media.is_remote_root(root):
        media.delete_primary(db, audio, actor=actor, reason="recycle bin purge")
        return
    path = _local_path(audio)
    if path is None:
        return
    path.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        path.with_suffix(".lrc").unlink(missing_ok=True)
        if path.parent.is_dir() and not any(path.parent.iterdir()):
            path.parent.rmdir()


def hard_delete_track(db: Session, track: Track, *, actor: User | None, files: bool, hash_left: bool = True
                      ) -> list[dict[str, Any]]:  # fmt: skip
    """Delete a recording's rows for good (history and slots keep its text) and, with ``files``, the files the
    recycle bin holds. Returns the purged files' facts for the deletion record."""
    from sonara.models import Favorite
    from sonara.services.library import catalog

    _fill_text(db, track)
    facts: list[dict[str, Any]] = []
    audios = list(
        db.scalars(select(AudioFile).where(AudioFile.track_id == track.id, AudioFile.status != "retired"))
    )
    for audio in audios:
        facts.append(_purge_fact(audio, hash_left=hash_left))
    album_ids = [track.album_id] if track.album_id else []
    artist_ids = list(db.scalars(select(TrackArtist.artist_id).where(TrackArtist.track_id == track.id)))
    db.execute(delete(Favorite).where(Favorite.entity_type == "track", Favorite.entity_id == track.id))
    held = [a for a in audios if _held_file(a)] if files else []
    for audio in audios:
        if audio not in held:
            db.delete(audio)
    db.delete(track)
    db.flush()
    for audio in held:  # the rows go after their files, so a failing delete leaves nothing half-done
        _delete_held(db, audio, actor)
        db.delete(audio)
    db.flush()
    catalog.prune_entities(db, album_ids=album_ids, artist_ids=artist_ids)
    return facts


def _purge_library_entry(db: Session, entry: VaultRecycleBin, *, actor: User | None, reason: str,
                         hash_left: bool = True) -> None:  # fmt: skip
    from sonara.services.library import catalog

    actor_id = actor.id if actor else None
    if entry.entity_type == "track":
        track = db.get(Track, uuid.UUID(entry.entity_id))
        facts = hard_delete_track(db, track, actor=actor, files=True, hash_left=hash_left) if track else []
        deletions.record(db, kind="track_purge", actor_id=actor_id, reason=reason,
                         subject={"track_id": entry.entity_id, "files": facts})  # fmt: skip
    else:
        audio = db.get(AudioFile, uuid.UUID(entry.entity_id))
        if audio is not None:
            fact = _purge_fact(audio, hash_left=hash_left)
            track_id = audio.track_id
            _delete_held(db, audio, actor)
            db.delete(audio)
            db.flush()
            if track_id:
                catalog.refresh_availability(db, [track_id])
                catalog.refresh_virtual(db, [track_id])
            deletions.record(db, kind="file_purge", actor_id=actor_id, reason=reason,
                             subject={"track_id": str(track_id) if track_id else None, **fact})  # fmt: skip
    entry.media = [{**f, "state": "deleted" if f.get("state") in ("held", "moving") else "left_in_place"}
                   for f in entry.media or []]  # fmt: skip
    entry.state, entry.purged_at, entry.restorable = "purged", utcnow(), False
    entry.blocker = "Deleted permanently."
    db.flush()
    recycle.publish(db, entry)


def _guard(db: Session, entry: VaultRecycleBin, entries: list[VaultRecycleBin], *, actor: User | None,
           origin: str) -> Any:  # fmt: skip
    kind = _guard_kind(entry)
    entities = [("track", e.entity_id) for e in entries if e.entity_type == "track"]
    media = [{"asset_type": "audio", "asset_id": str(i)} for i in _file_ids(db, entries)]
    count = len(entries)
    return protection.guard(db, kind, actor_id=actor.id if actor else None, origin=origin,
                            entities=entities or None, media=media or None,
                            summary=f"Permanently delete {count} item{'s' if count != 1 else ''} from the recycle bin: "
                                    f"{entry.label}"[:300])  # fmt: skip


def _inline(db: Session, entries: list[VaultRecycleBin]) -> bool:
    from sonara.services.storage import media

    if len(entries) > INLINE_TRACKS:
        return False
    files = [db.get(AudioFile, i) for i in _file_ids(db, entries)]
    unhashed = 0
    for audio in files:
        if audio is None:
            continue
        if _held_file(audio) and media.is_remote_root(audio.library_root):
            return False
        if not _held_file(audio) and audio.content_hash is None:
            unhashed += int(audio.size_bytes or 0)
    return unhashed <= INLINE_HASH_BYTES


def _confirm(entries: list[VaultRecycleBin], confirm: int) -> None:
    if confirm != len(entries):
        raise Conflict(f"Confirm with the number of things it deletes permanently ({len(entries)}).",
                       details={"reason": "confirm", "count": len(entries)})  # fmt: skip


def purge(
    db: Session, entry_id: uuid.UUID, *, actor: User, confirm: int, origin: str = "request"
) -> dict[str, Any]:
    """``POST /vault/recycle-bin/{id}/purge``: delete an entry permanently. ``confirm`` is the preview's ``count``.
    Returns ``{"purged": n, "job": VaultJob | None}`` (a job for large library purges)."""
    entry = recycle.get_entry(db, actor, entry_id, lock=True)
    if not recycle.can_purge(actor, entry):
        raise Forbidden(
            "Only Vault managers can delete this permanently.", details={"missing": ["vault.manage"]}
        )
    if entry.state not in OPEN_STATES:
        raise Conflict("It isn't in the recycle bin any more.", details={"state": entry.state})
    entries = _targets(db, entry)
    _confirm(entries, confirm)
    if entry.entity_type not in LIBRARY_TYPES:
        for target in reversed(entries):  # children first
            _purge_snapshot_entry(db, target, actor_id=actor.id, reason="purged")
        return {"purged": len(entries), "job": None}
    if _parts(db, _track_ids(entries)):
        raise Conflict("Compilation parts are cut from these recordings: remove the parts first.",
                       details={"reason": "compilation_parts"})  # fmt: skip
    operation = _guard(db, entry, entries, actor=actor, origin=origin)
    if not _inline(db, entries):
        job = jobs.create(db, "purge", job_key=f"purge:{entry.id}", origin="manual", actor_id=actor.id,
                          operation_id=operation.id, params={"entry_ids": [str(e.id) for e in entries],
                                                             "group_id": str(entry.id), "reason": "purged",
                                                             "operation_id": str(operation.id)})  # fmt: skip
        return {"purged": 0, "job": job}
    try:
        for target in entries:
            _purge_library_entry(db, target, actor=actor, reason="purged")
    except Exception as exc:
        protection.finish(db, operation.id, status="failed", error=f"{type(exc).__name__}: {exc}"[:300])
        raise
    protection.finish(db, operation.id, status="completed")
    if entry.entity_type in GROUP_TYPES:
        recycle.settle_group(db, entry)
    else:
        recycle.settle_group(db, recycle.parent_open(db, entry))
    return {"purged": len(entries), "job": None}


def purge_many(db: Session, entry_ids: list[uuid.UUID], *, actor: User, confirm: int) -> dict[str, Any]:
    """Bulk purge: ``confirm`` is the sum of the entries' counts. Each entry on its own; jobs for large ones."""
    ids = list(dict.fromkeys(entry_ids))[:200]
    total = 0
    for entry_id in ids:
        entry = recycle.get_entry(db, actor, entry_id)
        total += len(_targets(db, entry)) if entry.state in OPEN_STATES else 0
    if confirm != total:
        raise Conflict(f"Confirm with the number of things it deletes permanently ({total}).",
                       details={"reason": "confirm", "count": total})  # fmt: skip
    results: list[dict[str, Any]] = []
    for entry_id in ids:
        entry = recycle.get_entry(db, actor, entry_id)
        if entry.state not in OPEN_STATES:
            results.append(
                {"entry_id": entry_id, "ok": False, "error": "It isn't in the recycle bin any more."}
            )
            continue
        count = len(_targets(db, entry))
        try:
            with db.begin_nested():
                done = purge(db, entry_id, actor=actor, confirm=count)
            job: VaultJob | None = done["job"]
            results.append({"entry_id": entry_id, "ok": True, "purged": done["purged"],
                            "job_id": job.id if job is not None else None})  # fmt: skip
        except (Conflict, Forbidden) as exc:
            results.append({"entry_id": entry_id, "ok": False, "error": exc.message})
    return {"results": results}


def _purge_job(ctx: jobs.JobContext) -> dict[str, Any]:
    """Purge library entries one by one (guarded first when the job was started by expiry)."""
    db = ctx.db
    params = ctx.params
    entry_ids = [uuid.UUID(i) for i in params.get("entry_ids") or []]
    reason = str(params.get("reason") or "purged")
    actor = db.get(User, ctx.job.created_by_id) if ctx.job.created_by_id else None
    operation_id = params.get("operation_id") or ctx.progress.get("operation_id")
    if not operation_id:
        entries = [e for e in (db.get(VaultRecycleBin, i) for i in entry_ids) if e is not None]
        if not entries:
            return {"purged": 0}
        operation = _guard(db, entries[0], entries, actor=actor, origin="system")
        operation_id = str(operation.id)
        ctx.checkpoint(operation_id=operation_id)
    start, purged = int(ctx.progress.get("cursor") or 0), int(ctx.progress.get("purged") or 0)
    try:
        for index in range(start, len(entry_ids)):
            entry = db.get(VaultRecycleBin, entry_ids[index], with_for_update=True)
            if (
                entry is not None
                and entry.state in OPEN_STATES
                and entry.entity_type in ("track", "audio_file")
            ):
                _purge_library_entry(db, entry, actor=actor, reason=reason)
                purged += 1
            ctx.checkpoint(cursor=index + 1, purged=purged, total=len(entry_ids))
    except jobs._Stop:
        raise
    except Exception as exc:
        protection.finish(
            db, uuid.UUID(str(operation_id)), status="failed", error=f"{type(exc).__name__}"[:300]
        )
        raise
    protection.finish(db, uuid.UUID(str(operation_id)), status="completed")
    group = db.get(VaultRecycleBin, uuid.UUID(params["group_id"])) if params.get("group_id") else None
    if group is not None and group.entity_type in GROUP_TYPES:
        recycle.settle_group(db, group)
    for entry_id in entry_ids:
        entry = db.get(VaultRecycleBin, entry_id)
        if entry is not None:
            recycle.settle_group(db, recycle.parent_open(db, entry))
    return {"purged": purged, "entries": len(entry_ids)}


jobs.register("purge", _purge_job)


# --- re-applying a purge after a restore (deletions.reapply) ------------------------------------------------------


def reapply_purge(db: Session, kind: str, subject: dict[str, Any]) -> int:
    """Delete again what a purge record says (rows only: files on disk are never deleted here) and mark the recycle
    bin entries the restore brought back as purged. Returns the rows deleted."""
    from sonara.services.library import catalog

    deleted = 0
    entries: list[uuid.UUID] = []

    def open_entries(entity_type: str, entity_id: str) -> None:
        entries.extend(db.scalars(select(VaultRecycleBin.id).where(
            VaultRecycleBin.entity_type == entity_type, VaultRecycleBin.entity_id == str(entity_id),
            VaultRecycleBin.state.in_(OPEN_STATES))))  # fmt: skip

    def uid(value: Any) -> uuid.UUID | None:
        try:
            return uuid.UUID(str(value)) if value else None
        except ValueError:
            return None

    if kind == "entity_purge":
        spec = ENTITIES.get(str(subject.get("entity_type")))
        entity_id = uid(subject.get("entity_id"))
        if spec is not None and entity_id is not None:
            row = db.get(spec.model, entity_id)
            if row is not None and spec.entity_type == "blend":  # its kept playlists and collections stay
                from sonara.services.blend import vault as blend_vault

                blend_vault.drop(db, row)
                deleted += 1
            elif row is not None:
                db.delete(row)
                db.flush()
                deleted += 1
            open_entries(spec.entity_type, str(entity_id))
    elif kind == "track_purge":
        track_id = uid(subject.get("track_id"))
        track = db.get(Track, track_id) if track_id else None
        if track is not None:
            hard_delete_track(db, track, actor=None, files=False, hash_left=False)
            deleted += 1
        for fact in subject.get("files") or []:
            audio = (
                db.get(AudioFile, uid(fact.get("audio_file_id"))) if uid(fact.get("audio_file_id")) else None
            )
            if audio is not None:
                db.delete(audio)
                deleted += 1
        if track_id:
            open_entries("track", str(track_id))
    elif kind == "file_purge":
        audio_id = uid(subject.get("audio_file_id"))
        audio = db.get(AudioFile, audio_id) if audio_id else None
        if audio is not None:
            track_id = audio.track_id
            db.delete(audio)
            db.flush()
            deleted += 1
            if track_id:
                catalog.refresh_availability(db, [track_id])
        if audio_id:
            open_entries("audio_file", str(audio_id))
    db.flush()
    deletions.mark_bin_purged(db, entries)
    return deleted + len(entries)


# --- expiry (maintenance step) ------------------------------------------------------------------------------------


def _notify(db: Session, entries: list[VaultRecycleBin], now: Any) -> int:
    by_owner: dict[uuid.UUID | None, list[VaultRecycleBin]] = defaultdict(list)
    for entry in entries:
        by_owner[entry.owner_id].append(entry)
    sent = 0
    for owner_id, items in by_owner.items():
        first = min(e.expires_at for e in items if e.expires_at)
        names = ", ".join(e.label for e in items[:3]) + (
            f" and {len(items) - 3} more" if len(items) > 3 else ""
        )
        title = f"{len(items)} item{'s' if len(items) != 1 else ''} leave{'s' if len(items) == 1 else ''} the recycle bin soon"
        if owner_id is not None:
            body = (f"{names} will be deleted for good from {first:%Y-%m-%d}. Restore what you want to keep from "
                    "the recycle bin before then.")  # fmt: skip
            sent += bool(events.notify_user(db, owner_id, title, body, severity="info",
                                            data={"entries": len(items)}, group_key="vault:bin-expiry"))  # fmt: skip
        else:
            body = (f"{names} expire from {first:%Y-%m-%d}. Library items aren't deleted on their own: they wait "
                    "for someone to delete them permanently or restore them.")  # fmt: skip
            sent += events.notify_admins(db, title, body, severity="info", data={"entries": len(items)},
                                         group_key="vault:bin-expiry")  # fmt: skip
    for entry in entries:
        entry.expiry_notified_at = now
    db.flush()
    return sent


def expire(db: Session) -> dict[str, Any]:
    """The daily step: notify, expire, and (``recycle_bin_purge_files``) start purges of expired library items."""
    cfg = config.settings(db)
    now = utcnow()
    top = VaultRecycleBin.group_id.is_(None)
    soon = list(db.scalars(select(VaultRecycleBin).where(
        top, VaultRecycleBin.state == "trashed", VaultRecycleBin.expiry_notified_at.is_(None),
        VaultRecycleBin.expires_at <= now + timedelta(days=NOTICE_DAYS), VaultRecycleBin.expires_at > now)
        .limit(5000)))  # fmt: skip
    notified = _notify(db, soon, now) if soon else 0
    dropped = expired = 0
    for entry in db.scalars(select(VaultRecycleBin).where(top, VaultRecycleBin.state == "trashed",
                                                          VaultRecycleBin.expires_at <= now)
                            .order_by(VaultRecycleBin.expires_at).limit(1000)):  # fmt: skip
        if entry.entity_type in LIBRARY_TYPES:
            for target in [entry, *_targets(db, entry)]:
                if target.state == "trashed":
                    target.state = "expired"
                    expired += 1
            db.flush()
            recycle.publish(db, entry)
        else:
            for target in reversed(_targets(db, entry)):
                _purge_snapshot_entry(db, target, actor_id=None, reason="expired")
                dropped += 1
    started = 0
    if cfg.recycle_bin_purge_files:
        for entry in db.scalars(select(VaultRecycleBin).where(top, VaultRecycleBin.state == "expired",
                                                              VaultRecycleBin.entity_type.in_(LIBRARY_TYPES))
                                .limit(200)):  # fmt: skip
            targets = [t for t in _targets(db, entry) if t.entity_type in ("track", "audio_file")]
            if not targets or _parts(db, _track_ids(targets)):
                continue
            _, created = jobs.create_or_get(db, "purge", job_key=f"purge:{entry.id}", origin="system",
                                            params={"entry_ids": [str(t.id) for t in targets],
                                                    "group_id": str(entry.id), "reason": "expired"})  # fmt: skip
            started += created
    checked = 0
    for entry in db.scalars(select(VaultRecycleBin).where(VaultRecycleBin.state.in_(OPEN_STATES))
                            .order_by(VaultRecycleBin.created_at).limit(2000)):  # fmt: skip
        recycle.refresh_eligibility(db, entry)
        checked += 1
    return {"notified": notified, "expired": expired, "dropped": dropped, "purges_started": started,
            "checked": checked}  # fmt: skip


maintenance.register("recycle_bin.expire", expire, order=30)


def deletion_records(db: Session, *, kind: str | None, limit: int, cursor: Any) -> list[VaultDeletionRecord]:
    """``GET /vault/deletion-records`` (``vault.manage``), newest first."""
    from sqlalchemy import and_

    stmt = select(VaultDeletionRecord)
    if kind:
        stmt = stmt.where(VaultDeletionRecord.kind == kind)
    if cursor is not None:
        created, row_id = cursor
        stmt = stmt.where(or_(VaultDeletionRecord.created_at < created,
                              and_(VaultDeletionRecord.created_at == created, VaultDeletionRecord.id < row_id)))  # fmt: skip
    return list(db.scalars(stmt.order_by(VaultDeletionRecord.created_at.desc(), VaultDeletionRecord.id.desc())
                           .limit(limit)))  # fmt: skip
