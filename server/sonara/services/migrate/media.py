"""Copy, move and cloud transfers (builder MA; decisions §12, spec §54.18, §54.31, §54.32): through Sonara Storage's
migration jobs (existing transfer kind, staging, checksum verification, budgets, windows, allowances).

Contract: :func:`request_transfer` creates a storage migration job for the adopted files and records its id in the
journal (``storage_job_id``); the media step raises ``engine.WaitFor("storage")`` until :func:`transfer_state` says
it finished (MA calls ``engine.wake`` when it does). Move mode only with explicit administrator authorization on a
writable source, deleting a source file only after verification, never by default; no transcoding; metadata-only
creates no copies. Rollback removes storage copies through storage job rollback and never touches source files.

The ``media`` category (registered here) runs in four parts:

1. **apply** (the records): each library the source reports and the plan selects is adopted as a library root
   (:mod:`~sonara.services.migrate.adoption`: a folder source's folder, an S3 location, or, for media servers, the
   library its folders map to through path mappings); a file record (a server's own path) is linked to the file
   Sonara catalogued at the mapped path (a ``file`` mapping), or waits for the scan of its folder; paths no mapping
   covers go to the review queue (``unresolved_path``). Nothing is scanned or copied yet.
2. **media** step: the adopted libraries are scanned one at a time with the migration context (the job waits for
   ``resources`` while a scan runs, and is woken by the scanner); then every catalogued file of a folder or S3
   source is linked (``file`` mappings, in pages of 1,000); file records waiting for a scan are settled (linked, or
   reviewed as ``unavailable_file``); then copy, move and cloud libraries get one Sonara Storage migration job each
   (verified copies; the originals stay unless move mode was authorized), and the job waits for ``storage`` (or
   ``budget``, ``quota``, ``window``: why the storage job waits) until they finish.
3. **verify** step: the storage jobs' verified and failed files are counted, deletions of originals in move mode
   journaled (``deleted_by_move``), and the work the migration's scans held back runs once: duplicate detection,
   the wishlist and Sonara Collections.
4. **rollback**: storage copies are removed through storage job rollback (files go back where they were), libraries
   the job created are removed from Sonara only when nothing else uses them (path mappings, other migrations,
   Sonara Storage copies, favorites, playlists, ratings or history on their tracks), and never a source file:
   adopted folders and buckets are left exactly as they were; originals a move deleted can't come back (said so).

The ``storage`` category links a source's storage references (an S3 location's objects, a server's file paths) to
the files Sonara catalogued there (``file`` mappings, no writes); what isn't catalogued is reviewed
(``unavailable_file``), what no mapping covers too (``unresolved_path``).

Adopted files follow no ``on_import`` replication rule and get no streaming variants during the migration
(``storage.routing.in_migration``); :func:`replicate_adopted` runs them afterwards, when an administrator approves.
"""

from __future__ import annotations

import copy
import hashlib
import logging
import os
import re
import uuid
from dataclasses import asdict
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, PathNotAllowed
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    Favorite,
    LibraryRoot,
    LibraryScan,
    ListeningEvent,
    MediaAssetLocation,
    MigrationJob,
    MigrationJobStage,
    MigrationJournalEntry,
    MigrationPathMapping,
    MigrationSourceMapping,
    PlaylistEntry,
    StorageJobItem,
    StorageLocation,
    StorageMigrationJob,
    TimeMachineMonth,
    User,
    UserRating,
)
from sonara.services.migrate import adoption, estimates, journal, mappings, paths, reviews
from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.engine import (
    BatchResult,
    ItemFailure,
    PreviewContext,
    RollbackOutcome,
    StageContext,
    StepResult,
    WaitFor,
    register_category,
    wake,
)
from sonara.services.migrate.records import LibraryRecord, TrackRecord
from sonara.services.timemachine import sealing

logger = logging.getLogger("sonara.migrate.media")

FILE_KEY_MAX = 500  # longer source paths are keyed by their SHA-256
LINK_PAGE = 1000
MAX_REVIEWS = 1000  # path reviews one job adds (the rest are counted)
MAX_SCAN_FOLDERS = 20  # folders of one library scanned one by one for file records; beyond, the whole library
SCAN_POLL = timedelta(minutes=5)  # the scanner wakes the job sooner
STORAGE_POLL = timedelta(
    minutes=2
)  # Sonara Storage wakes the job sooner (once wired, see on_storage_job_finished)
LIMIT_POLL = timedelta(minutes=30)  # budgets, quotas, windows
TRANSFER_DONE = ("completed", "completed_with_errors")
TRANSFER_ENDED = (
    "completed",
    "completed_with_errors",
    "failed",
    "cancelled",
    "rolled_back",
    "gone",
    "nothing",
)
SCAN_ENDED = ("completed", "failed", "cancelled", "gone")
ROLLBACK_INTENT = "media_rollback_roots"


# --- the media stage's state ----------------------------------------------------------------------------------------


def _blank() -> dict[str, Any]:
    return {"phase": "scan", "libraries": [], "scans": [], "settle_after": None,
            "link": {"index": 0, "after": None}, "transfers": None, "reviews": 0, "reviews_over": 0,
            "failures": []}  # fmt: skip


def _media_row(db: Session, job: MigrationJob, category: str = "media") -> MigrationJobStage | None:
    return db.scalar(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id,
                                                     MigrationJobStage.category == category,
                                                     MigrationJobStage.stage == "media"))  # fmt: skip


def _load(raw: dict[str, Any] | None) -> dict[str, Any]:
    state = _blank()
    state.update(copy.deepcopy(raw or {}))
    return state


def media_state(db: Session, job: MigrationJob) -> dict[str, Any]:
    """The media stage's state (libraries adopted, scans, transfers): a copy, for summaries."""
    row = _media_row(db, job)
    return _load(row.cursor if row is not None else None)


def _save_apply_state(ctx: StageContext, state: dict[str, Any]) -> None:
    row = _media_row(ctx.db, ctx.job, ctx.category)
    if row is not None:
        row.cursor = copy.deepcopy(state)
        ctx.db.flush()


def _wait(ctx: StageContext, state: dict[str, Any], reason: str, detail: str, after: timedelta) -> None:
    """Keep where the step is (committed: the engine rolls back what's uncommitted when it parks the job), then wait."""
    ctx.stage.cursor = copy.deepcopy(state)
    ctx.db.commit()
    raise WaitFor(reason, retry_at=utcnow() + after, detail=detail)


def file_key(path: str) -> str:
    """A file mapping's source id: the source's own path, or its SHA-256 when it's longer than an id can be."""
    if len(path) <= FILE_KEY_MAX:
        return path
    return "sha256:" + hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()


def tail(path: str, parts: int = 3) -> str:
    """The last folders and name of a path (review items and failures never carry whole paths)."""
    try:
        pieces = list(paths.parse(path, paths.guess_style(path)).parts)
    except (paths.Refused, ValueError):
        pieces = [p for p in re.split(r"[\\/]", path) if p and p not in (".", "..") and ":" not in p]
    return "/".join(pieces[-parts:])[-300:] or "?"


def _uuid(value: Any) -> uuid.UUID | None:
    return adoption._uuid(value)


def _root_name(db: Session, root_id: Any) -> str:
    root = db.get(LibraryRoot, _uuid(root_id)) if root_id else None
    return root.name if root is not None else "the library"


def _queue_scan(state: dict[str, Any], root_id: uuid.UUID, sub_path: str | None) -> None:
    """Ask for a scan of a library (or one folder of it) once; folders inside a queued folder are covered by it."""
    key = str(root_id)
    scans: list[dict[str, Any]] = state["scans"]
    for entry in scans:
        if entry["root_id"] != key:
            continue
        theirs = entry.get("sub_path")
        if theirs is None or theirs == sub_path or (sub_path and sub_path.startswith(f"{theirs}/")):
            return
    if sub_path is None:
        scans[:] = [e for e in scans if e["root_id"] != key or e["state"] != "pending"]
    elif sum(1 for e in scans if e["root_id"] == key and e["state"] == "pending") >= MAX_SCAN_FOLDERS:
        _queue_scan(state, root_id, None)
        return
    else:  # a folder that holds queued folders replaces them
        scans[:] = [e for e in scans if not (e["root_id"] == key and e["state"] == "pending" and e.get("sub_path")
                                             and str(e["sub_path"]).startswith(f"{sub_path}/"))]  # fmt: skip
    scans.append({"root_id": key, "sub_path": sub_path, "scan_id": None, "state": "pending"})


def _review(ctx: StageContext, state: dict[str, Any], kind: str, key: str, payload: dict[str, Any],
            actions: list[str], mapping_id: uuid.UUID | None = None) -> bool:  # fmt: skip
    """Add a review item unless the job reached :data:`MAX_REVIEWS` (then it's only counted) or a person already
    skipped this file. True when added."""
    if int(state.get("reviews") or 0) >= MAX_REVIEWS:
        state["reviews_over"] = int(state.get("reviews_over") or 0) + 1
        return False
    owner = ctx.job.owner_id or ctx.source.owner_id
    made = reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=owner, kind=kind, source_key=key,
                       category=ctx.category, payload=payload, actions=actions, mapping_id=mapping_id)  # fmt: skip
    if made is None:
        return False
    state["reviews"] = int(state.get("reviews") or 0) + 1
    return True


# --- apply: adopting libraries, linking file records -----------------------------------------------------------------


def _adopt_record(ctx: StageContext, record: LibraryRecord, mode: str) -> tuple[list[adoption.AdoptionResult],
                                                                                list[str]]:  # fmt: skip
    """Adopt one library of the source in ``mode`` (``ADOPT_MODES``): the roots used and the folders that couldn't
    be placed (no mapping covers them and they aren't inside Sonara's library folders)."""
    adapter_id = ctx.source.adapter
    if adapter_id == "s3":
        if ctx.source.storage_location_id is None:
            raise Conflict(
                "Choose the storage location of this source first.", details={"reason": "no_location"}
            )
        sub = None if record.source_id in (".", "") else record.source_id
        return [adoption.adopt_location(ctx, location_id=ctx.source.storage_location_id, mode=mode, sub_path=sub,
                                        scan=False)], []  # fmt: skip
    if adapter_id == "filesystem":
        if not record.paths:
            raise PathNotAllowed("The folder has no path.")
        if mode == "move":
            from sonara.core.paths import directory_health

            folder = adoption.folder_of(record.paths[0])
            if not directory_health(folder).writable:
                raise Conflict("Sonara can read this folder but not write to it, so it couldn't delete the originals: "
                               "choose copy to keep them.", details={"reason": "read_only_folder"})  # fmt: skip
        return [adoption.adopt_folder(ctx, path=record.paths[0], mode=mode, scan=False, name=record.name)], []
    mapper = paths.mapper(ctx.db, ctx.source)
    done: list[adoption.AdoptionResult] = []
    unplaced: list[str] = []
    for raw in record.paths:
        placed = mapper.resolve_folder(raw)
        if placed is not None:
            done.append(
                adoption.use_root(ctx, library_root_id=placed[0], sub_path=placed[1], mode=mode, scan=False)
            )
            continue
        try:
            done.append(adoption.adopt_folder(ctx, path=raw, mode=mode, scan=False, name=record.name))
        except PathNotAllowed:
            unplaced.append(raw)
    return done, unplaced


def _adopt_library(ctx: StageContext, settings: adoption.MediaSettings, state: dict[str, Any],
                   record: LibraryRecord, result: BatchResult) -> None:  # fmt: skip
    choice = settings.choice_for(record.source_id, record.kind)
    if choice is None:
        result.skipped += 1
        return
    entry_base = {"key": record.source_id[:512], "name": (record.name or record.source_id)[:200],
                  "mode": choice.mode, "location_id": str(choice.location_id) if choice.location_id else None}  # fmt: skip
    if choice.mode in adoption.NO_FILE_MODES:
        state["libraries"].append({**entry_base, "root_id": None, "sub_path": None, "created": False,
                                   "read_only": None, "note": None})  # fmt: skip
        result.skipped += 1
        return
    problem = adoption.choice_problem(ctx.db, ctx.source, settings, choice)
    if problem:
        result.fail(record.source_id, f"“{entry_base['name']}”: {problem}", "LibraryRecord")
        return
    try:
        adopted, unplaced = _adopt_record(ctx, record, adoption.adoption_mode(choice.mode))
    except (PathNotAllowed, Conflict) as exc:
        result.fail(record.source_id, f"“{entry_base['name']}”: {exc.message}", "LibraryRecord")
        return
    for raw in unplaced:
        if _review(ctx, state, "unresolved_path", file_key(raw),
                   {"file": tail(raw), "library": entry_base["name"], "reason": "unmapped_folder",
                    "style": paths.guess_style(raw)}, ["retry", "skip", "defer"]):  # fmt: skip
            result.review += 1
    for item in adopted:
        known = any(e.get("root_id") == str(item.library_root_id) and e.get("sub_path") == item.sub_path
                    for e in state["libraries"])  # fmt: skip
        if known:
            continue
        state["libraries"].append({**entry_base, "root_id": str(item.library_root_id), "sub_path": item.sub_path,
                                   "created": item.created_root, "read_only": item.read_only, "note": item.note})  # fmt: skip
        _queue_scan(state, item.library_root_id, item.sub_path)
    # files are counted when they're catalogued and linked (the media step), not here


def _content_hashes(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    out: dict[uuid.UUID, str] = {}
    for start in range(0, len(ids), 1000):
        for file_id, digest in db.execute(select(AudioFile.id, AudioFile.content_hash)
                                          .where(AudioFile.id.in_(ids[start : start + 1000]))):  # fmt: skip
            if digest is not None:
                out[file_id] = bytes(digest).hex()
    return out


def _checksum_hex(value: str | None) -> str | None:
    if not value or ":" not in value:
        return None
    algorithm, _sep, digest = value.partition(":")
    return digest.lower() if algorithm.lower() == "sha256" and len(digest) == 64 else None


def _link_tracks(ctx: StageContext, settings: adoption.MediaSettings, state: dict[str, Any],
                 records: list[TrackRecord], result: BatchResult) -> None:  # fmt: skip
    """File records with the source's own paths: linked to the catalogued file at the mapped path, or (mapped but
    not catalogued yet) left to the scan of its folder, or reviewed (no mapping covers it, it would leave its
    library, or two files answer it)."""
    if settings.mode == "reference_only" and not settings.libraries:
        result.skipped += len(records)
        return
    scans = settings.mode not in adoption.NO_FILE_MODES
    mapper = paths.mapper(ctx.db, ctx.source)
    rules = {r.mapping_id: r for r in mapper.rules}
    outcomes: list[tuple[TrackRecord, paths.Outcome]] = []
    for record in records:
        if not record.path:
            result.skipped += 1
            continue
        outcomes.append((record, mapper.resolve(record.path)))
    hashes = _content_hashes(ctx.db, [o.mapped.audio_file_id for _r, o in outcomes
                                      if o.mapped is not None and o.mapped.audio_file_id is not None])  # fmt: skip
    writes: list[mappings.MappingWrite] = []
    for record, outcome in outcomes:
        assert record.path is not None
        key = file_key(record.path)
        target = outcome.mapped
        if outcome.state == "mapped" and target is not None:
            details: dict[str, Any] = {
                "library_root_id": str(target.library_root_id),
                "file": target.relative_path,
            }
            if target.audio_file_id is not None:
                wanted, have = _checksum_hex(record.checksum), hashes.get(target.audio_file_id)
                if wanted and have and wanted != have:
                    writes.append(mappings.MappingWrite(entity_type="file", source_entity_id=key, state="conflicting",
                                                        method="checksum", details=details))  # fmt: skip
                    if _review(ctx, state, "unavailable_file", key,
                               {"file": tail(record.path), "reason": "different_file",
                                "library": _root_name(ctx.db, target.library_root_id)},
                               ["retry", "skip", "defer"]):  # fmt: skip
                        result.review += 1
                    continue
                writes.append(mappings.MappingWrite(entity_type="file", source_entity_id=key, dest_type="audio_file",
                                                    dest_id=target.audio_file_id, state="exact",
                                                    method="checksum" if wanted and wanted == have else "path",
                                                    details=details))  # fmt: skip
                result.matched += 1
                continue
            rule = rules.get(target.mapping_id)
            details.update({"unicode_form": rule.unicode_form if rule else "none",
                            "case_insensitive": bool(rule.case_insensitive) if rule else False})  # fmt: skip
            writes.append(mappings.MappingWrite(entity_type="file", source_entity_id=key, state="unmatched",
                                                method="path", details=details))  # fmt: skip
            if scans:
                folder = target.relative_path.rpartition("/")[0] or None
                _queue_scan(state, target.library_root_id, folder)
            continue
        writes.append(mappings.MappingWrite(entity_type="file", source_entity_id=key, state="review",
                                            details={"reason": outcome.state}))  # fmt: skip
        if _review(ctx, state, "unresolved_path", key,
                   {"file": tail(record.path), "reason": outcome.state, "style": paths.guess_style(record.path)},
                   ["retry", "skip", "defer"]):  # fmt: skip
            result.review += 1
    if writes:
        mappings.upsert_many(ctx.db, ctx.source.id, writes, job_id=ctx.job.id)


def _apply(ctx: StageContext, records: list[Any]) -> BatchResult:
    result = BatchResult()
    settings = adoption.media_settings(ctx.options)
    row = _media_row(ctx.db, ctx.job, ctx.category)
    state = _load(row.cursor if row is not None else None)
    tracks: list[TrackRecord] = []
    for record in records:
        if isinstance(record, LibraryRecord):
            _adopt_library(ctx, settings, state, record, result)
        elif isinstance(record, TrackRecord):
            tracks.append(record)
        else:
            result.skipped += 1
    if tracks:
        _link_tracks(ctx, settings, state, tracks, result)
    _save_apply_state(ctx, state)
    return result


# --- estimate -------------------------------------------------------------------------------------------------------


def _estimate(pctx: PreviewContext) -> CategoryEstimate:
    settings = adoption.media_settings(pctx.options)
    items = estimates.libraries(pctx)
    storage, storage_warnings = estimates.storage_estimate(pctx.db, items)
    out = CategoryEstimate(category=pctx.category)
    warnings: list[str] = list(settings.problems)
    with_files = [i for i in items if i.mode not in adoption.NO_FILE_MODES and not i.problem]
    if not items:
        warnings.append("No library of the source is selected." if settings.libraries
                        else "The source didn't report any library to adopt.")  # fmt: skip
    for item in items:
        if item.problem:
            warnings.append(f"“{item.name}”: {item.problem}")
        if not item.complete and item.files:
            warnings.append(f"“{item.name}”: counted the first {item.files:,} files; the folder holds more.")
        if item.unresolved:
            warnings.append(
                f"“{item.name}”: {item.unresolved} of its folders aren't covered by a path mapping."
            )
    if any(i.mode == "read_only" for i in with_files):
        warnings.append(
            "Read-only libraries stay as they are: Sonara never changes, moves or deletes their files."
        )
    if any(i.mode == "zero_copy" for i in with_files):
        warnings.append("Zero-copy libraries stay where they are, nothing copied, but they're writable: Sonara may "
                        "change files there as in any writable library (a duplicate merge or a quality upgrade can "
                        "replace or remove a file).")  # fmt: skip
    if any(i.mode == "copy" for i in with_files):
        warnings.append("Copies are verified before Sonara plays them; the originals stay where they are.")
    warnings.extend(storage_warnings)
    known = [i for i in with_files if i.files is not None]
    out.records = sum(int(i.files or 0) for i in known) if known else None
    out.bytes = sum(int(i.bytes or 0) for i in known) if known else None
    out.matched = sum(i.catalogued for i in with_files)
    if out.records is not None:
        out.unmatched = max(0, out.records - out.matched)
    out.review = sum(i.unresolved for i in items) or None
    out.destructive = list(storage.destructive)
    out.warnings = list(dict.fromkeys(warnings))
    details: dict[str, Any] = {"libraries": [i.view() for i in items], "storage": asdict(storage)}
    if pctx.source.adapter not in ("filesystem", "s3") and pctx.adapter.media == "paths":
        details["paths"] = asdict(paths.validate(pctx.db, pctx.source, sample=200))
    out.details = journal.jsonable(details)
    return out


# --- the media step -------------------------------------------------------------------------------------------------


def _scan_phase(ctx: StageContext, state: dict[str, Any]) -> StepResult:
    db = ctx.db
    from sonara.services.library.scanner import ACTIVE_STATES

    for entry in state["scans"]:
        if entry["state"] in SCAN_ENDED:
            continue
        root = db.get(LibraryRoot, _uuid(entry["root_id"]))
        if root is None:
            entry["state"] = "gone"
            state["failures"].append(
                {"key": entry["root_id"], "reason": "The library was removed before its scan."}
            )
            continue
        where = f"“{root.name}”" + (f" ({entry['sub_path']})" if entry.get("sub_path") else "")
        if entry.get("scan_id"):
            scan = db.get(LibraryScan, _uuid(entry["scan_id"]))
            if scan is None:
                entry["state"] = "gone"
                state["failures"].append(
                    {"key": entry["root_id"], "reason": f"The scan of {where} was deleted."}
                )
                continue
            if scan.state in ACTIVE_STATES:
                _wait(ctx, state, "resources", f"Scanning {where}.", SCAN_POLL)
            entry["state"] = scan.state if scan.state in SCAN_ENDED else "failed"
            if entry["state"] != "completed":
                state["failures"].append({"key": entry["root_id"],
                                          "reason": f"The scan of {where} stopped: {scan.message or scan.state}."})  # fmt: skip
            continue
        try:
            scan_id = adoption.request_scan(db, ctx.job, root.id, sub_path=entry.get("sub_path"))
        except adoption.ScanBusy:
            _wait(ctx, state, "resources", f"Waiting for another scan of “{root.name}” to finish.", SCAN_POLL)
        except PathNotAllowed as exc:
            entry["state"] = "failed"
            state["failures"].append({"key": entry["root_id"], "reason": exc.message})
            continue
        entry["scan_id"], entry["state"] = str(scan_id), "running"
        _wait(ctx, state, "resources", f"Scanning {where}.", SCAN_POLL)
    state["phase"] = "settle"
    failures = [
        ItemFailure(key=f["key"], reason=f["reason"], record_type="LibraryScan") for f in state["failures"]
    ]
    state["failures"] = []
    return StepResult(done=False, cursor=state, failures=failures)


def _settle_phase(ctx: StageContext, state: dict[str, Any]) -> StepResult:
    """File records that waited for a scan: linked to what the scan catalogued, or reviewed."""
    db = ctx.db
    query = select(MigrationSourceMapping).where(
        MigrationSourceMapping.source_id == ctx.source.id, MigrationSourceMapping.entity_type == "file",
        MigrationSourceMapping.job_id == ctx.job.id, MigrationSourceMapping.state == "unmatched",
        MigrationSourceMapping.dest_id.is_(None), MigrationSourceMapping.decision.is_(None))  # fmt: skip
    after = _uuid(state.get("settle_after"))
    if after is not None:
        query = query.where(MigrationSourceMapping.id > after)
    rows = list(db.scalars(query.order_by(MigrationSourceMapping.id).limit(LINK_PAGE)))
    if not rows:
        state["phase"] = "link"
        return StepResult(done=False, cursor=state)
    matched = review = 0
    for row in rows:
        details = dict(row.details or {})
        root_id, relative = _uuid(details.get("library_root_id")), details.get("file")
        found = None
        if root_id is not None and isinstance(relative, str) and db.get(LibraryRoot, root_id) is not None:
            found = paths.root_index(db, root_id).lookup(
                relative, unicode_form=str(details.get("unicode_form") or "none"),
                case_insensitive=bool(details.get("case_insensitive")))  # fmt: skip
        if isinstance(found, tuple):
            row.dest_type, row.dest_id, row.state = "audio_file", found[1], "exact"
            matched += 1
            continue
        row.state = "review"
        reason = "ambiguous" if found is False else "not_found"
        if _review(ctx, state, "unavailable_file", row.source_entity_id,
                   {"file": tail(str(relative or row.source_entity_id)), "reason": reason,
                    "library": _root_name(db, root_id)}, ["retry", "skip", "defer"],
                   mapping_id=row.id):  # fmt: skip
            review += 1
    state["settle_after"] = str(rows[-1].id)
    db.flush()
    return StepResult(done=False, cursor=state, counters={"matched": matched, "review": review})


def _source_path(source_adapter: str, root: LibraryRoot, relative: str) -> str:
    """How the source names a catalogued file: a folder source's own absolute path, an S3 source's key."""
    if source_adapter == "s3":
        return relative
    return os.path.join(root.path, *relative.split("/"))


def _link_phase(ctx: StageContext, state: dict[str, Any]) -> StepResult:
    """Every catalogued file of an adopted folder or bucket gets its ``file`` mapping (pages of 1,000)."""
    db = ctx.db
    libraries = [e for e in state["libraries"] if e.get("root_id")]
    link = state["link"]
    if ctx.source.adapter not in ("filesystem", "s3") or link["index"] >= len(libraries):
        state["phase"] = "transfer"
        return StepResult(done=False, cursor=state)
    entry = libraries[link["index"]]
    root = db.get(LibraryRoot, _uuid(entry["root_id"]))
    if root is None:
        link["index"], link["after"] = link["index"] + 1, None
        return StepResult(done=False, cursor=state)
    query = select(AudioFile.id, AudioFile.relative_path, AudioFile.size_bytes).where(
        AudioFile.library_root_id == root.id, AudioFile.status == "present")  # fmt: skip
    if entry.get("sub_path"):
        query = query.where(AudioFile.relative_path.startswith(f"{entry['sub_path']}/", autoescape=True))
    if link.get("after"):
        query = query.where(AudioFile.relative_path > link["after"])
    rows = db.execute(query.order_by(AudioFile.relative_path).limit(LINK_PAGE)).all()
    writes = [mappings.MappingWrite(entity_type="file", source_entity_id=file_key(_source_path(ctx.source.adapter,
                                                                                               root, rel)),
                                    dest_type="audio_file", dest_id=file_id, state="exact", method="path",
                                    details={"library_root_id": str(root.id), "file": rel, "library": entry["key"]})
              for file_id, rel, _size in rows]  # fmt: skip
    if writes:
        mappings.upsert_many(db, ctx.source.id, writes, job_id=ctx.job.id)
    if len(rows) < LINK_PAGE:
        link["index"], link["after"] = link["index"] + 1, None
    else:
        link["after"] = rows[-1][1]
    return StepResult(done=False, cursor=state,
                      counters={"imported": len(rows), "bytes": sum(int(s or 0) for _i, _r, s in rows)})  # fmt: skip


def _transfer_plan(state: dict[str, Any]) -> list[dict[str, Any]]:
    """One transfer per copy, move or cloud library, the most specific folder first (a folder inside another
    library of the job keeps its own destination)."""
    plans = [{"library": e["key"], "name": e["name"], "root_id": e["root_id"], "sub_path": e.get("sub_path"),
              "mode": e["mode"], "location_id": e["location_id"], "storage_job_id": None, "state": "pending"}
             for e in state["libraries"]
             if e.get("root_id") and e["mode"] in adoption.TRANSFER_MODES and e.get("location_id")]  # fmt: skip
    return sorted(plans, key=lambda t: -len(str(t.get("sub_path") or "")))


def _claimed_ids(db: Session, state: dict[str, Any]) -> set[uuid.UUID]:
    ids = [_uuid(t["storage_job_id"]) for t in state["transfers"] or [] if t.get("storage_job_id")]
    wanted = [i for i in ids if i is not None]
    if not wanted:
        return set()
    return set(db.scalars(select(StorageJobItem.asset_id).where(StorageJobItem.migration_job_id.in_(wanted),
                                                                StorageJobItem.asset_type == "audio")))  # fmt: skip


def _candidates(db: Session, transfer: dict[str, Any], location: StorageLocation,
                claimed: set[uuid.UUID]) -> tuple[list[uuid.UUID], int]:  # fmt: skip
    """Present files of the library (or folder) that aren't on the destination yet, nor in another transfer."""
    query = select(AudioFile.id, AudioFile.size_bytes).where(
        AudioFile.library_root_id == _uuid(transfer["root_id"]), AudioFile.status == "present")  # fmt: skip
    if transfer.get("sub_path"):
        query = query.where(AudioFile.relative_path.startswith(f"{transfer['sub_path']}/", autoescape=True))
    there = set(db.scalars(select(MediaAssetLocation.asset_id).where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.location_id == location.id,
        MediaAssetLocation.state.in_(("present", "copying")))))  # fmt: skip
    ids: list[uuid.UUID] = []
    size = 0
    for file_id, file_size in db.execute(query.order_by(AudioFile.id)):
        if file_id in claimed or file_id in there:
            continue
        ids.append(file_id)
        size += int(file_size or 0)
    return ids, size


def waiting_reason(sjob: StorageMigrationJob) -> tuple[str, str, timedelta]:
    """Why a storage job hasn't finished, as the migration's ``waiting_for``, a plain detail and when to look again."""
    from sonara.services.storage import background
    from sonara.services.storage.jobs import common

    error = (sjob.error or "").strip()
    name = sjob.name or "Sonara Storage"
    if error.startswith(common.RESTRICTED_PREFIX):
        return "budget", error, LIMIT_POLL
    if error.startswith("The destination is full"):
        return "quota", error, LIMIT_POLL
    if error.startswith(background.WAIT_PREFIX):
        return "window", error, LIMIT_POLL
    if sjob.state == "paused":
        why = f": {error}" if error else ""
        return (
            "storage",
            f"The storage job “{name}” is paused{why}. Resume it in Settings > Storage.",
            LIMIT_POLL,
        )
    done, total = int(sjob.items_done or 0), int(sjob.items_total or 0)
    return "storage", f"Copying files with Sonara Storage ({done:,} of {total:,} done).", STORAGE_POLL


def _transfer_phase(ctx: StageContext, state: dict[str, Any]) -> StepResult:
    db = ctx.db
    from sonara.services.storage import costs, routing
    from sonara.services.storage.jobs.common import size_text

    if state.get("transfers") is None:
        state["transfers"] = _transfer_plan(state)
    settings = adoption.media_settings(ctx.options)
    for transfer in state["transfers"]:
        if transfer["state"] in TRANSFER_ENDED:
            continue
        if not transfer.get("storage_job_id"):
            location = db.get(StorageLocation, _uuid(transfer["location_id"]))
            choice = adoption.LibraryChoice(transfer["mode"], _uuid(transfer["location_id"]))
            problem = adoption.choice_problem(db, ctx.source, settings, choice)
            root = db.get(LibraryRoot, _uuid(transfer["root_id"]))
            if problem is None and root is None:
                problem = "The library was removed."
            if problem is None and transfer["mode"] == "move" and root is not None and root.read_only:
                problem = f"“{root.name}” is read-only, so Sonara never deletes files from it."
            if problem is not None or location is None:
                transfer["state"] = "failed"
                state["failures"].append({"key": transfer["library"],
                                          "reason": f"“{transfer['name']}”: {problem or 'no destination'}"})  # fmt: skip
                continue
            blocked = costs.background_block_reason(db, location, purpose="migration")
            if blocked:
                _wait(ctx, state, "budget", f"Copies to “{location.name}” wait: background work there is "
                                            f"restricted ({blocked.rstrip('.')}).", LIMIT_POLL)  # fmt: skip
            ids, needed = _candidates(db, transfer, location, _claimed_ids(db, state))
            if not ids:
                transfer["state"] = "nothing"
                continue
            free = routing.free_bytes(db, location)
            if free is not None and needed > free:
                _wait(ctx, state, "quota", f"“{location.name}” has {size_text(free)} free; {size_text(needed)} are "
                                           "needed for the copies.", LIMIT_POLL)  # fmt: skip
            try:
                storage_job_id = request_transfer(ctx, mode=transfer["mode"], location_id=location.id,
                                                  audio_file_ids=ids, verify=settings.verify)  # fmt: skip
            except Conflict as exc:
                db.rollback()
                _wait(ctx, state, "quota", exc.message, LIMIT_POLL)
            transfer.update({"storage_job_id": str(storage_job_id), "state": "running", "items": len(ids),
                             "bytes": needed})  # fmt: skip
            ctx.stage.cursor = copy.deepcopy(state)
            db.commit()
        storage_state = transfer_state(db, uuid.UUID(transfer["storage_job_id"]))
        if storage_state in TRANSFER_DONE:
            transfer["state"] = storage_state
            continue
        if storage_state in TRANSFER_ENDED:
            transfer["state"] = storage_state
            sjob = db.get(StorageMigrationJob, uuid.UUID(transfer["storage_job_id"]))
            why = sjob.error if sjob is not None and sjob.error else storage_state.replace("_", " ")
            state["failures"].append({"key": transfer["library"],
                                      "reason": f"Copying “{transfer['name']}” stopped: {why}"})  # fmt: skip
            continue
        sjob = db.get(StorageMigrationJob, uuid.UUID(transfer["storage_job_id"]))
        assert sjob is not None
        reason, detail, after = waiting_reason(sjob)
        _wait(ctx, state, reason, detail, after)
    state["phase"] = "done"
    failures = [
        ItemFailure(key=f["key"], reason=f["reason"], record_type="Transfer") for f in state["failures"]
    ]
    state["failures"] = []
    return StepResult(done=True, cursor=state, failures=failures)


def _media_step(ctx: StageContext) -> StepResult:
    state = _load(ctx.cursor)
    phase = state.get("phase") or "scan"
    if phase == "scan":
        return _scan_phase(ctx, state)
    if phase == "settle":
        return _settle_phase(ctx, state)
    if phase == "link":
        return _link_phase(ctx, state)
    if phase == "transfer":
        return _transfer_phase(ctx, state)
    return StepResult(done=True, cursor=state)


# --- transfers ------------------------------------------------------------------------------------------------------


def request_transfer(ctx: StageContext, *, mode: str, location_id: uuid.UUID, audio_file_ids: list[uuid.UUID],
                     verify: str = "checksum") -> uuid.UUID:  # fmt: skip
    """Start a storage migration job copying (``copy``/``cloud``) or moving (``move``, authorized) the files; returns
    the storage job id (journaled).

    Move mode needs ``categories.media.options.authorize_move`` and writable libraries for every file (Sonara Storage
    deletes an original only after its copy is verified, and never on a read-only library or location). Raises
    ``Conflict`` when the destination can't take the files (the job is cancelled again, nothing is copied)."""
    from sonara.services.storage.jobs import common
    from sonara.services.storage.jobs import migration as storage_migration

    if mode not in adoption.TRANSFER_MODES:
        raise ValueError(f"not a transfer mode: {mode!r}")
    db = ctx.db
    settings = adoption.media_settings(ctx.options)
    if mode == "move" and not settings.authorize_move:
        raise Conflict("Moving deletes the originals: an administrator must authorize it first.",
                       details={"reason": "move_not_authorized"})  # fmt: skip
    destination = db.get(StorageLocation, location_id)
    if destination is None:
        raise Conflict("The destination storage location was deleted.", details={"reason": "no_location"})
    ids = list(dict.fromkeys(audio_file_ids))
    root_ids = set(db.scalars(select(AudioFile.library_root_id).where(AudioFile.id.in_(ids)).distinct()))
    if mode == "move":
        read_only = db.scalar(select(LibraryRoot.name).where(LibraryRoot.id.in_(root_ids), LibraryRoot.read_only)
                              .limit(1))  # fmt: skip
        if read_only is not None:
            raise Conflict(f"“{read_only}” is read-only, so Sonara never deletes files from it.",
                           details={"reason": "read_only_root"})  # fmt: skip
    actor = adoption._actor(db, ctx.job)
    sjob = storage_migration.create(
        db, selection={"kind": "library_roots", "ids": sorted(str(r) for r in root_ids), "filters": None,
                       "all_files": False},
        destination=destination, actor=actor, name=f"Migration: {ctx.source.name}"[:200],
        delete_source=mode == "move", verify="size" if verify == "size" else "checksum", trigger="manual",
        audio_ids=ids, origin={"migration_job_id": str(ctx.job.id), "migration_source_id": str(ctx.source.id)})  # fmt: skip
    if sjob.state == "ready":
        try:
            common.start(db, sjob, actor=actor)
        except Conflict:
            common.cancel(db, sjob, actor=actor)
            raise
    ctx.journal("created", "storage_migration_jobs", sjob.id, storage_job_id=sjob.id)
    return sjob.id


def transfer_state(db: Session, storage_job_id: uuid.UUID) -> str:
    """The storage job's state (``queued``, ``running``, ``completed``, ``failed``…)."""
    sjob = db.get(StorageMigrationJob, storage_job_id)
    if sjob is None:
        return "gone"
    db.refresh(sjob, ["state", "error", "items_done", "items_total", "items_failed"])
    return str(sjob.state)


def on_storage_job_finished(db: Session, storage_job: StorageMigrationJob) -> None:
    """Sonara Storage finished a job (merge seam: ``storage.jobs.common.finish`` calls this): the migration that
    started it is woken when it waits, and once a rollback put its files back the libraries it created are removed
    (when nothing else uses them). Never raises."""
    try:
        origin = storage_job.origin or {}
        job = (
            db.get(MigrationJob, _uuid(origin.get("migration_job_id")))
            if origin.get("migration_job_id")
            else None
        )
        if job is None:
            return
        if job.state == "waiting" and job.waiting_for in ("storage", "budget", "quota", "window"):
            wake(db, job)
        if storage_job.state == "rolled_back":
            finish_root_removals(db, job)
    except Exception:
        logger.warning("migration not updated after a storage job", extra={"storage_job_id": str(storage_job.id)},
                       exc_info=True)  # fmt: skip


# --- the verify step ------------------------------------------------------------------------------------------------


def _verify_step(ctx: StageContext) -> StepResult:
    """Counts what Sonara Storage verified, journals deleted originals (move mode), and runs the work the migration's
    scans held back (duplicates, wishlist, Collections) once."""
    db = ctx.db
    if ctx.cursor and ctx.cursor.get("done"):
        return StepResult(done=True, cursor=ctx.cursor)
    state = media_state(db, ctx.job)
    counters = {"matched": 0, "failed": 0}
    failures: list[ItemFailure] = []
    for transfer in state.get("transfers") or []:
        sjob = db.get(StorageMigrationJob, _uuid(transfer.get("storage_job_id"))) if transfer.get("storage_job_id") \
            else None  # fmt: skip
        if sjob is None:
            continue
        counters["matched"] += int(sjob.items_done or 0)
        counters["failed"] += int(sjob.items_failed or 0)
        failed = db.execute(select(StorageJobItem.source_key, StorageJobItem.error).where(
            StorageJobItem.migration_job_id == sjob.id, StorageJobItem.state == "failed").limit(50)).all()  # fmt: skip
        failures.extend(ItemFailure(key=tail(key or "?"), reason=error or "The copy failed.", record_type="File")
                        for key, error in failed)  # fmt: skip
        if sjob.delete_source:
            deleted = int(db.scalar(select(func.count()).select_from(StorageJobItem).where(
                StorageJobItem.migration_job_id == sjob.id, StorageJobItem.state == "done",
                StorageJobItem.error.is_(None))) or 0)  # fmt: skip
            already = db.scalar(select(MigrationJournalEntry.id).where(
                MigrationJournalEntry.job_id == ctx.job.id, MigrationJournalEntry.op == "deleted_by_move",
                MigrationJournalEntry.target_id == str(sjob.id)).limit(1))  # fmt: skip
            if deleted and already is None:
                ctx.journal("deleted_by_move", "storage_migration_jobs", sjob.id, storage_job_id=sjob.id)
    _held_back_work(db, ctx.job)
    if state.get("reviews_over"):
        failures.append(ItemFailure(key="reviews", reason=f"{state['reviews_over']:,} more paths need attention than "
                                    "the review queue takes from one migration; correct the path mappings and run it "
                                    "again.", record_type="Path"))  # fmt: skip
    return StepResult(done=True, cursor={"done": True}, counters=counters, failures=failures)


def _held_back_work(db: Session, job: MigrationJob) -> None:
    """What a migration's scans left to its end, once for all its libraries (as a library scan would have queued)."""
    from sonara.worker import dispatch

    added, updated, moved, missing = db.execute(select(
        func.coalesce(func.sum(LibraryScan.files_added), 0), func.coalesce(func.sum(LibraryScan.files_updated), 0),
        func.coalesce(func.sum(LibraryScan.files_moved), 0), func.coalesce(func.sum(LibraryScan.files_missing), 0),
    ).where(LibraryScan.migration_job_id == job.id)).one()  # fmt: skip
    if added or updated or moved:
        dispatch.enqueue_after_commit(db, "library.duplicates", queue="default")
    if added:
        dispatch.enqueue_after_commit(db, "wishlist.reconcile", queue="default")
        from sonara.services.collections.base import any_collections

        if any_collections(db):
            dispatch.enqueue_after_commit(db, "collections.reconcile", queue="default")
    if added or updated or moved or missing:
        from sonara.services.discovery.smart import mark_dirty

        mark_dirty(db)


# --- rollback -------------------------------------------------------------------------------------------------------


def _orphaned_tracks(db: Session, root_id: uuid.UUID) -> list[uuid.UUID]:
    """Tracks whose every file is in this library (removing it would remove them)."""
    mine = select(AudioFile.track_id).where(
        AudioFile.library_root_id == root_id, AudioFile.track_id.is_not(None)
    )
    elsewhere = select(AudioFile.track_id).where(AudioFile.library_root_id != root_id, AudioFile.track_id.is_not(None),
                                                 AudioFile.status != "retired")  # fmt: skip
    return [t for t in db.scalars(mine.except_(elsewhere)) if t is not None]


def root_references(
    db: Session, job: MigrationJob, root: LibraryRoot, *, dry_run: bool = False
) -> str | None:
    """Why a library the job created must stay (plain text), or None when nothing else uses it.

    Path mappings pointing at it, another migration that adopted or linked it, Sonara Storage copies kept on its
    location, and favorites, playlist slots, ratings or listening history on tracks that only it holds. A rollback
    walks the journal backwards, so what this migration imported is gone by then; a dry run leaves out what was
    added while the job ran (and this job's history)."""
    if db.scalar(
        select(MigrationPathMapping.id).where(MigrationPathMapping.library_root_id == root.id).limit(1)
    ):
        return "path mappings point at it"
    other = db.scalar(select(MigrationJournalEntry.id).where(
        MigrationJournalEntry.target_table == "library_roots", MigrationJournalEntry.target_id == str(root.id),
        MigrationJournalEntry.job_id != job.id, MigrationJournalEntry.reverted_at.is_(None)).limit(1))  # fmt: skip
    if other is not None:
        return "another migration uses it"
    if root.storage_location_id is not None and db.scalar(select(MediaAssetLocation.id).where(
            MediaAssetLocation.location_id == root.storage_location_id,
            MediaAssetLocation.state.in_(("present", "copying", "archived", "restoring"))).limit(1)):  # fmt: skip
        return "Sonara Storage keeps copies there"
    tracks = _orphaned_tracks(db, root.id)
    if not tracks:
        return None
    window = None
    if dry_run and job.started_at is not None:
        window = (job.started_at, job.finished_at or utcnow())

    def outside(column: Any) -> Any:
        if window is None:
            return True
        return (column < window[0]) | (column > window[1])

    for start in range(0, len(tracks), 1000):
        chunk = tracks[start : start + 1000]
        checks = (
            ("favorites", select(Favorite.user_id).where(Favorite.entity_type == "track", Favorite.entity_id.in_(chunk),
                                                         outside(Favorite.created_at))),
            ("playlists", select(PlaylistEntry.id).where(PlaylistEntry.track_id.in_(chunk),
                                                         outside(PlaylistEntry.added_at))),
            ("ratings", select(UserRating.user_id).where(UserRating.track_id.in_(chunk), outside(UserRating.updated_at))),
            ("listening history", select(ListeningEvent.id).where(
                ListeningEvent.track_id.in_(chunk), ListeningEvent.migration_job_id.is_distinct_from(job.id),
                outside(ListeningEvent.created_at))),
            # plays that are only left in sums: which import they came with isn't known any more
            ("listening history", select(TimeMachineMonth.user_id).where(*sealing.of_tracks(chunk))),
        )  # fmt: skip
        for label, query in checks:
            if db.scalar(query.limit(1)) is not None:
                return f"its tracks are in {label}"
    return None


def _rollback(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> RollbackOutcome:
    """Undo the media category (see the module docstring). Never deletes or overwrites a source file; originals a
    move deleted come back from Sonara Vault when it holds them (``vault.restore_backed.restore_moved_sources``)."""
    from sonara.services import library_roots
    from sonara.services.storage.jobs import common
    from sonara.services.storage.jobs import migration as storage_migration

    out = RollbackOutcome()
    actor = None
    for user_id in (job.approved_by_id, job.owner_id):
        actor = db.get(User, user_id) if user_id else None
        if actor is not None:
            break
    storage_pending = False
    moved: dict[Any, dict[str, Any]] = {}
    for entry in entries:
        if entry.op == "deleted_by_move":
            from sonara.services.vault import restore_backed

            sjob = db.get(StorageMigrationJob, entry.storage_job_id) if entry.storage_job_id else None
            where = f" in “{sjob.name}”" if sjob is not None and sjob.name else ""
            # Sonara Vault may hold the deleted originals: they come back first, so Storage's rollback can move
            # the files back below. Once per storage job: Vault journals each protected original too.
            first = entry.storage_job_id not in moved
            if first:
                moved[entry.storage_job_id] = (
                    restore_backed.restore_moved_sources(db, sjob, dry_run=dry_run)
                    if sjob is not None
                    else {}
                )
            back = moved[entry.storage_job_id]
            if first and back.get("restored"):
                out.notes.append(f"{back['restored']:,} originals moved{where} "
                                 f"{'can be' if dry_run else 'were'} brought back from Sonara Vault.")  # fmt: skip
            missing = int(back.get("not_in_vault") or 0) + int(back.get("failed") or 0)
            if back.get("candidates") and not missing:
                out.reverted.append(entry.id)
                continue
            out.kept_modified.append(entry.id)
            if first:
                out.notes.append(f"Originals moved{where} were deleted after their copies were verified: "
                                 f"{f'{missing:,} of them' if back.get('restored') else 'they'} can't be put back, "
                                 "and the copies stay.")  # fmt: skip
    for entry in entries:
        if entry.target_table != "storage_migration_jobs" or entry.op != "created":
            continue
        sjob = db.get(StorageMigrationJob, entry.storage_job_id or _uuid(entry.target_id))
        if sjob is None or sjob.state == "rolled_back":
            out.reverted.append(entry.id)
            continue
        if sjob.state == "rolling_back":
            storage_pending = True
            out.reverted.append(entry.id)
            continue
        if not dry_run and sjob.state in ("estimating", "ready", "scheduled", "running", "pausing"):
            common.cancel(db, sjob, actor=actor)
        count = storage_migration.rollbackable(db, sjob)
        if not count:
            if sjob.items_done:
                out.kept_modified.append(entry.id)
                out.notes.append(f"“{sjob.name}”: nothing can be put back (the originals are gone or the files moved "
                                 "again since); the copies stay.")  # fmt: skip
            else:
                out.reverted.append(entry.id)
            continue
        if not dry_run:
            try:
                storage_migration.rollback(db, sjob, actor=actor)
            except Conflict as exc:
                out.review.append(entry.id)
                out.notes.append(f"“{sjob.name}”: {exc.message}")
                continue
        storage_pending = True
        out.reverted.append(entry.id)
        out.notes.append(f"{count:,} files go back where they were and their copies made by “{sjob.name}” are removed "
                         "(Sonara Storage rollback).")  # fmt: skip
    deferred: list[str] = []
    for entry in entries:
        if entry.target_table != "library_roots":
            continue
        if entry.op != "created":
            out.reverted.append(entry.id)  # a library the job only reused stays as it was
            continue
        root = db.get(LibraryRoot, _uuid(entry.target_id))
        if root is None:
            out.reverted.append(entry.id)
            continue
        if storage_pending:
            out.kept_referenced.append(entry.id)
            if not dry_run:
                deferred.append(str(entry.id))
            out.notes.append(f"The library “{root.name}” is removed from Sonara once Sonara Storage has put its files "
                             "back (its folder and files are never touched).")  # fmt: skip
            continue
        why = root_references(db, job, root, dry_run=dry_run)
        if why is not None:
            out.kept_referenced.append(entry.id)
            out.notes.append(f"The library “{root.name}” stays: {why}.")
            continue
        if not dry_run:
            if actor is None:
                out.review.append(entry.id)
                out.notes.append(f"The library “{root.name}” stays: nobody who could remove it is left.")
                continue
            library_roots.delete_root(db, root, actor=actor, ip_address=None, protect=False)
        out.reverted.append(entry.id)
        out.notes.append(f"The library “{root.name}” is removed from Sonara; its folder and files are left exactly as "
                         "they were.")  # fmt: skip
    handled = set(out.reverted) | set(out.kept_modified) | set(out.kept_referenced) | set(out.review)
    for entry in entries:
        if entry.id not in handled:
            out.reverted.append(entry.id)  # nothing else of the media category changes data
    if deferred:
        job.intent = {**(job.intent or {}), ROLLBACK_INTENT: deferred}
        db.flush()
    out.notes = list(dict.fromkeys(out.notes))
    return out


def finish_root_removals(db: Session, job: MigrationJob) -> int:
    """After Sonara Storage rolled the job's copies back: remove the libraries the rollback had to keep meanwhile,
    when nothing else uses them (their journal entries become ``reverted``). Returns how many were removed."""
    from sonara.services import library_roots

    pending = [e for e in (job.intent or {}).get(ROLLBACK_INTENT) or [] if isinstance(e, str)]
    if not pending:
        return 0
    rolling = db.scalar(select(func.count()).select_from(StorageMigrationJob).where(
        StorageMigrationJob.state == "rolling_back",
        StorageMigrationJob.origin["migration_job_id"].astext == str(job.id)))  # fmt: skip
    if rolling:
        return 0
    actor = None
    for user_id in (job.approved_by_id, job.owner_id):
        actor = db.get(User, user_id) if user_id else None
        if actor is not None:
            break
    removed = 0
    for entry_id in pending:
        entry = db.get(MigrationJournalEntry, _uuid(entry_id))
        if entry is None or entry.target_table != "library_roots":
            continue
        root = db.get(LibraryRoot, _uuid(entry.target_id))
        gone = root is None
        if root is not None and actor is not None and root_references(db, job, root) is None:
            library_roots.delete_root(db, root, actor=actor, ip_address=None, protect=False)
            removed += 1
            gone = True
        if gone:
            journal.mark_reverted(db, [entry.id], "reverted")
    job.intent = {k: v for k, v in (job.intent or {}).items() if k != ROLLBACK_INTENT}
    db.flush()
    return removed


# --- after the job: replication the migration held back -------------------------------------------------------------


def linked_files(db: Session, job: MigrationJob) -> list[uuid.UUID]:
    """The present files the job linked (``file`` mappings it wrote)."""
    if job.source_id is None:
        return []
    ids = db.scalars(select(MigrationSourceMapping.dest_id).where(
        MigrationSourceMapping.source_id == job.source_id, MigrationSourceMapping.entity_type == "file",
        MigrationSourceMapping.job_id == job.id, MigrationSourceMapping.dest_type == "audio_file",
        MigrationSourceMapping.dest_id.is_not(None)))  # fmt: skip
    wanted = [i for i in ids if i is not None]
    present: list[uuid.UUID] = []
    for start in range(0, len(wanted), 1000):
        present.extend(db.scalars(select(AudioFile.id).where(AudioFile.id.in_(wanted[start : start + 1000]),
                                                             AudioFile.status == "present")))  # fmt: skip
    return present


def replicate_adopted(db: Session, job: MigrationJob, user: User) -> dict[str, Any]:
    """Run what the migration held back for the files it linked, now that an administrator approves it: ``on_import``
    replication rules (files join the rules' on-import replication jobs) and stored streaming variants when
    ``variants_on_import`` is on. Only for a finished job; recorded on the job (``intent.replication``)."""
    from sonara.services import audit
    from sonara.services.storage import routing, variants

    if job.state not in ("completed", "completed_with_errors"):
        raise Conflict(
            "Replication can be approved once the migration has finished.", details={"state": job.state}
        )
    if (job.intent or {}).get("replication"):
        raise Conflict("Replication was approved already for this migration.", details={"reason": "approved"})
    files = linked_files(db, job)
    added = routing.after_import_many(db, files)
    queued = 0
    current = variants.settings(db)
    if current.variants_enabled and current.variants_on_import:
        for start in range(0, len(files), 1000):
            chunk = files[start : start + 1000]
            for profile in variants.profiles(db):
                variants.request(db, chunk, profile.key, origin="import")
                queued += len(chunk)
    record = {"at": utcnow().isoformat(), "by_id": str(user.id), "files": len(files), "replicated": added,
              "variants": queued}  # fmt: skip
    job.intent = {**(job.intent or {}), "replication": record}
    audit.record(db, "migration.replication_approved", actor=user, target_type="migration_job", target_id=job.id,
                 details={"files": len(files), "replicated": added, "variants": queued})  # fmt: skip
    db.flush()
    return record


def summary(db: Session, job: MigrationJob) -> dict[str, Any]:
    """The media side of a job for the API: libraries adopted (and how), their scans, the storage jobs copying files,
    files linked, and whether replication waits for approval."""
    from sonara.services.storage.routing import _any_rules

    state = media_state(db, job)
    roots = {r.id: r for r in db.scalars(select(LibraryRoot).where(LibraryRoot.id.in_(
        [u for u in (_uuid(e.get("root_id")) for e in state["libraries"]) if u is not None])))}  # fmt: skip
    libraries = []
    for entry in state["libraries"]:
        root = roots.get(_uuid(entry.get("root_id"))) if entry.get("root_id") else None  # type: ignore[arg-type]
        libraries.append({"key": entry["key"], "name": entry["name"], "mode": entry["mode"],
                          "library_root_id": entry.get("root_id"), "library_name": root.name if root else None,
                          "sub_path": entry.get("sub_path"), "created": bool(entry.get("created")),
                          "read_only": root.read_only if root else entry.get("read_only"),
                          "location_id": entry.get("location_id"), "note": entry.get("note")})  # fmt: skip
    scans = []
    for entry in state["scans"]:
        scan = db.get(LibraryScan, _uuid(entry["scan_id"])) if entry.get("scan_id") else None
        root = db.get(LibraryRoot, _uuid(entry["root_id"]))
        scans.append({"library_root_id": entry["root_id"], "library_name": root.name if root else None,
                      "sub_path": entry.get("sub_path"), "scan_id": entry.get("scan_id"),
                      "state": scan.state if scan is not None else entry["state"],
                      "files_added": scan.files_added if scan else 0, "files_updated": scan.files_updated if scan else 0,
                      "files_moved": scan.files_moved if scan else 0,
                      "files_missing": scan.files_missing if scan else 0})  # fmt: skip
    transfers = []
    for entry in state.get("transfers") or _transfer_plan(state):
        sjob = (
            db.get(StorageMigrationJob, _uuid(entry["storage_job_id"]))
            if entry.get("storage_job_id")
            else None
        )
        location = db.get(StorageLocation, _uuid(entry["location_id"])) if entry.get("location_id") else None
        transfers.append({"library": entry["library"], "name": entry["name"], "mode": entry["mode"],
                          "location_id": entry.get("location_id"), "location_name": location.name if location else None,
                          "storage_job_id": entry.get("storage_job_id"),
                          "state": sjob.state if sjob is not None else entry["state"],
                          "items_total": sjob.items_total if sjob else entry.get("items"),
                          "items_done": sjob.items_done if sjob else 0, "items_failed": sjob.items_failed if sjob else 0,
                          "bytes_done": sjob.bytes_done if sjob else 0,
                          "error": sjob.error if sjob is not None else None})  # fmt: skip
    linked = int(db.scalar(select(func.count()).select_from(MigrationSourceMapping).where(
        MigrationSourceMapping.source_id == job.source_id, MigrationSourceMapping.entity_type == "file",
        MigrationSourceMapping.job_id == job.id, MigrationSourceMapping.dest_id.is_not(None))) or 0)  # fmt: skip
    approved = (job.intent or {}).get("replication")
    finished = job.state in ("completed", "completed_with_errors")
    rules = _any_rules(db, "replicate", on_import=True)
    return {"phase": state.get("phase"), "libraries": libraries, "scans": scans, "transfers": transfers,
            "files_linked": linked, "reviews_added": int(state.get("reviews") or 0),
            "reviews_over": int(state.get("reviews_over") or 0),
            "replication": {"available": finished and linked > 0 and approved is None, "on_import_rules": rules,
                            "approved": approved}}  # fmt: skip


# --- the storage category -------------------------------------------------------------------------------------------


def _storage_estimate(pctx: PreviewContext) -> CategoryEstimate:
    base = pctx.adapter.estimate(pctx.adapter_ctx, "storage", pctx.options)
    out = CategoryEstimate(category=pctx.category, records=base.records, bytes=base.bytes,
                           warnings=list(base.warnings), details=dict(base.details))  # fmt: skip
    if pctx.source.adapter == "s3" and pctx.source.storage_location_id is not None:
        location = pctx.db.get(StorageLocation, pctx.source.storage_location_id)
        from sonara.services.storage import locations as storage_locations

        root = storage_locations.library_root_of(pctx.db, location) if location is not None else None
        if root is not None:
            out.matched = estimates.catalogued(pctx.db, root.id, None)[0]
        else:
            out.matched = 0
            out.warnings.append("The location isn't a library yet: adopt it with Audio files (media) so its objects "
                                "are catalogued, then they're linked here.")  # fmt: skip
        if out.records is not None:
            out.unmatched = max(0, out.records - (out.matched or 0))
    out.warnings.append("Storage references are only linked: nothing is copied, moved or written.")
    return out


def _storage_apply(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Link storage references to catalogued files (``file`` mappings); review what isn't catalogued or mapped."""
    db = ctx.db
    result = BatchResult()
    state = {"reviews": int((ctx.job.intent or {}).get("storage_reviews") or 0), "reviews_over": 0}
    tracks = [r for r in records if isinstance(r, TrackRecord) and r.path]
    result.skipped += len(records) - len(tracks)
    # per record: (file id, path inside its library), None (placed but not catalogued), False (not placed)
    targets: dict[int, tuple[uuid.UUID, str] | bool | None] = {}
    if ctx.source.adapter == "s3":
        location = (
            db.get(StorageLocation, ctx.source.storage_location_id)
            if ctx.source.storage_location_id
            else None
        )
        from sonara.services.storage import locations as storage_locations

        root = storage_locations.library_root_of(db, location) if location is not None else None
        index = paths.root_index(db, root.id) if root is not None else None
        for number, record in enumerate(tracks):
            found = index.lookup(str(record.path)) if index is not None else False
            targets[number] = (found[1], found[0]) if isinstance(found, tuple) else (None if index else False)
    else:
        mapper = paths.mapper(db, ctx.source)
        for number, record in enumerate(tracks):
            outcome = mapper.resolve(str(record.path))
            if outcome.state != "mapped" or outcome.mapped is None:
                targets[number] = False
            elif outcome.mapped.audio_file_id is None:
                targets[number] = None
            else:
                targets[number] = (outcome.mapped.audio_file_id, outcome.mapped.relative_path)
    found_ids = [t[0] for t in targets.values() if isinstance(t, tuple)]
    sizes = dict(db.execute(select(AudioFile.id, AudioFile.size_bytes).where(AudioFile.id.in_(found_ids))).all()) \
        if found_ids else {}  # fmt: skip
    hashes = _content_hashes(db, found_ids)
    writes: list[mappings.MappingWrite] = []
    for number, record in enumerate(tracks):
        key = file_key(str(record.path))
        target = targets.get(number)
        if isinstance(target, tuple):
            file_id, relative = target
            wanted, have = _checksum_hex(record.checksum), hashes.get(file_id)
            changed = (record.size_bytes is not None and sizes.get(file_id) is not None
                       and int(record.size_bytes) != int(sizes[file_id] or 0)) or bool(wanted and have and wanted != have)  # fmt: skip
            if not changed:
                writes.append(mappings.MappingWrite(entity_type="file", source_entity_id=key, dest_type="audio_file",
                                                    dest_id=file_id, state="exact",
                                                    method="checksum" if wanted and wanted == have else "path",
                                                    details={"file": relative}))  # fmt: skip
                result.matched += 1
                continue
            reason = "changed"
        elif target is False:
            writes.append(mappings.MappingWrite(entity_type="file", source_entity_id=key, state="review",
                                                details={"reason": "unmapped"}))  # fmt: skip
            if _review(ctx, state, "unresolved_path", key, {"file": tail(str(record.path)), "reason": "unmapped"},
                       ["retry", "skip", "defer"]):  # fmt: skip
                result.review += 1
            continue
        else:
            reason = "not_catalogued"
        writes.append(mappings.MappingWrite(entity_type="file", source_entity_id=key, state="review",
                                            details={"reason": reason}))  # fmt: skip
        if _review(ctx, state, "unavailable_file", key, {"file": tail(str(record.path)), "reason": reason},
                   ["retry", "skip", "defer"]):  # fmt: skip
            result.review += 1
    if writes:
        mappings.upsert_many(db, ctx.source.id, writes, job_id=ctx.job.id)
    ctx.job.intent = {**(ctx.job.intent or {}), "storage_reviews": state["reviews"]}
    return result


register_category("media", estimate=_estimate, apply=_apply, media=_media_step, verify=_verify_step,
                  rollback=_rollback, batch_size=200)  # fmt: skip
register_category("storage", estimate=_storage_estimate, apply=_storage_apply, batch_size=1000)


__all__ = [
    "file_key",
    "finish_root_removals",
    "linked_files",
    "media_state",
    "on_storage_job_finished",
    "replicate_adopted",
    "request_transfer",
    "root_references",
    "summary",
    "tail",
    "transfer_state",
    "waiting_reason",
]
