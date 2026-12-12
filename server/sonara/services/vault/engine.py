"""Recovery point creation (owner: engine builder, decisions §7): the ``backup`` job, which writes **one point to
every destination** of a run.

**Steps** (each resumable; the job's ``progress`` holds the phase and counts, ``<work>/state.json`` the details,
including object names, which never leave the server's work folder):

1. *plan* — the point row (its id is the job's id) and one ``uploading`` copy per destination; the real kind
   (``engine_chain``: an incremental or differential becomes a full when there is no usable base or ``full_every``
   says so); event ``vault.backup_started``.
2. *dump* — ``backup.dump_database`` in one ``REPEATABLE READ`` snapshot: the database archive (format 2), the
   media listing (``engine_media``), the catalog index and the configuration snapshot (``engine_catalog``).
3. *per destination* — the database object, the secret key (opt-in, with the rules below), the media (streamed from
   the listing: hashed only when nothing already known says what the bytes are; reused when the destination already
   holds the same plaintext SHA-256; else stored), the files list, the catalog, the configuration object and **the
   point manifest last**, then the copy is ``stored`` and ``vault_protected_assets`` updated. A destination that
   can't be reached is retried with backoff (the others go on); after the last attempt its copy is ``failed``.
4. *finish* — status ``complete`` only when every copy is stored and nothing is missing or skipped, ``partial`` with
   reasons when some part is, ``failed`` when no copy is usable; coverage per category, counts, events, alerts,
   notifications, the policy's state and (complete points) the policy's retention.

A failed run never touches earlier points, and a copy without its manifest isn't a point on that destination.
Checkpoints commit between objects (at most every 200 assets or 10 s), honour cancel and pause, and hand off after
the 30-minute run budget; a resumed job continues from its listing cursor (the entries written so far are kept,
anything after the cursor is cut).

**Secret key** (``secret_key`` category): stored as an object of its own (manifest ``secret_key``), never inside the
database archive, and listed in the point's files list as ``{"t": "file", "c": "secret_key", "path":
"config/secret.key"}`` (left out of incremental and differential comparisons: every point that stores it lists it, so
the newest point in a chain names the key it was made with). Left out (coverage ``excluded``) when it comes from ``SONARA_SECRET_KEY`` (``from_environment``) or
when the destination is an unencrypted remote one and ``storage.remote_backups_include_secret_key`` is off.

**The policy's fields** (fixed when the run is planned or queued):

* ``compression`` (manifest ``compression``): ``auto`` (one-off runs too) writes the database archive, files list and
  catalog as gzip files (level 6) and stores the configuration snapshot gzip-compressed; media and the secret key are
  stored as they are. ``gzip`` stores media and the secret key gzip-compressed as well. ``none`` compresses nothing:
  the gzip files are written at level 0 (stored blocks, the format every reader expects) and every object as it is.
  A compressed object is named ``….gz`` (``repository.put_object``); files a destination already holds are reused
  however they were stored.
* ``failure.retries``: a failed try is tried again that many times (``jobs.tries_left``; params ``retries``).
* ``failure.notify_after`` and ``notify.min_severity``: :func:`_announce_failure` and the notifications of
  :meth:`_Run.finish` (``Backup completed`` is information, only for policies that notify from ``info``).
"""

from __future__ import annotations

import contextlib
import itertools
import json
import logging
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.config import get_settings
from sonara.core.errors import BadRequest, Conflict, NotFound, SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import (
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultPointCopy,
    VaultPolicy,
    VaultProtectedAsset,
    VaultRecoveryPoint,
)
from sonara.models.vault import COMPRESSIONS
from sonara.services.vault import (
    engine_catalog,
    engine_chain,
    engine_media,
    events,
    jobs,
    registry,
    repository,
    retention_gc,
)
from sonara.services.vault.store import (
    IntegrityError,
    ObjectExists,
    QuotaReached,
    StoreError,
    StoreUnavailable,
    TransferBlocked,
)

logger = logging.getLogger("sonara.vault.engine")

STATE = "state.json"
DATABASE = "database.tar.gz"
BATCH = 200
CHECKPOINT_EVERY_S = 10.0
MEDIA = frozenset(engine_media.MEDIA_CATEGORIES)
RUNNABLE_KINDS = tuple(k for k in registry.POINT_KINDS if k != "legacy")
PRIORITIES = {"essential": 50, "normal": 0, "low": -50}
GZIP_LEVEL = 6
_REGENERABLE_NOTE = "Regenerated or transient, never backed up."

__all__ = [
    "create_point",
    "create_point_sync",
    "effective_categories",
    "lost_run",
    "resolve_destinations",
    "run_policy",
]


# --- what a run covers --------------------------------------------------------------------------------------------


def effective_categories(kind: str, categories: list[str] | tuple[str, ...]) -> list[str]:
    """The categories a point of ``kind`` holds, in registry order: ``configuration`` points hold only that,
    ``metadata``/``upgrade`` points no media, ``media`` points only media; the configuration snapshot always comes
    with the database."""
    unknown = sorted(set(categories) - set(registry.CATEGORIES))
    if unknown:
        raise BadRequest(f"Unknown backup categories: {', '.join(unknown)}.")
    chosen = [c for c in registry.CATEGORIES if c in set(categories)]
    if kind == "configuration":
        chosen = ["configuration"]
    elif kind in ("metadata", "upgrade"):
        chosen = [c for c in chosen if not registry.CATEGORIES[c].media]
    elif kind == "media":
        chosen = [c for c in chosen if registry.CATEGORIES[c].media]
    if "database" in chosen and "configuration" not in chosen:
        chosen.insert(1, "configuration")
    if not chosen:
        raise BadRequest("Choose at least one category this kind of backup can hold.")
    return chosen


def resolve_destinations(
    db: Session, destination_ids: list[uuid.UUID] | None, policy: VaultPolicy | None
) -> list[VaultDestination]:
    """The destinations of a run: the ones named, else the policy's, else this server's folder. ``Conflict`` when
    one doesn't exist or is turned off."""
    from sonara.services.vault import bootstrap

    ids = list(dict.fromkeys(destination_ids or (policy.destination_ids if policy is not None else []) or []))
    if not ids:
        builtin = bootstrap.builtin_destination(db)
        if builtin is None:
            bootstrap.ensure(db)
            builtin = bootstrap.builtin_destination(db)
        if builtin is None:
            raise Conflict("This server's backup folder isn't ready.")
        ids = [builtin.id]
    found: list[VaultDestination] = []
    for ident in ids:
        destination = db.get(VaultDestination, ident)
        if destination is None:
            raise Conflict("A backup destination of this run no longer exists.",
                           details={"reason": "destination_missing", "destination_id": str(ident)})  # fmt: skip
        if not destination.enabled:
            raise Conflict(f"The backup destination “{destination.name}” is turned off.",
                           details={"reason": "destination_disabled", "destination_id": str(ident)})  # fmt: skip
        found.append(destination)
    return found


def _queue(
    db: Session,
    *,
    policy_id: uuid.UUID | None,
    kind: str,
    categories: list[str],
    destination_ids: list[uuid.UUID],
    origin: str,
    actor_id: uuid.UUID | None,
    operation_id: uuid.UUID | None,
    note: str | None,
    enqueue: bool,
    job_key: str | None = None,
) -> tuple[VaultJob, bool]:
    if kind not in RUNNABLE_KINDS:
        raise BadRequest(f"Unknown recovery point kind {kind!r}.")
    if origin not in registry.JOB_ORIGINS:
        raise BadRequest(f"Unknown origin {origin!r}.")
    policy = None
    if policy_id is not None:
        policy = db.get(VaultPolicy, policy_id)
        if policy is None:
            raise NotFound("Backup policy not found.")
    chosen = effective_categories(kind, categories)
    destinations = resolve_destinations(db, destination_ids, policy)
    params: dict[str, Any] = {
        "kind": kind, "categories": chosen, "destination_ids": [str(d.id) for d in destinations],
        "note": (note or "").strip()[:2000] or None,
        "library_root_ids": [str(r) for r in policy.library_root_ids] if policy and policy.library_root_ids else None,
    }  # fmt: skip
    priority = PRIORITIES.get(policy.priority, 0) if policy is not None else 0
    if origin in ("cli", "operation"):
        priority = max(priority, 60)
    if policy is not None:
        from sonara.services.vault import policies

        params["retries"] = policies.failure_settings(policy)["retries"]  # jobs.tries_left
    if policy_id is not None:
        job_key = f"backup:{policy_id}"
    return jobs.create_or_get(db, "backup", job_key=job_key, origin=origin,
                              actor_id=actor_id, params=params, policy_id=policy_id, operation_id=operation_id,
                              priority=priority, enqueue=enqueue)  # fmt: skip


def create_point(
    db: Session,
    *,
    policy_id: uuid.UUID | None,
    kind: str,
    categories: list[str],
    destination_ids: list[uuid.UUID],
    origin: str,
    actor_id: uuid.UUID | None,
    operation_id: uuid.UUID | None = None,
    note: str | None = None,
) -> VaultJob:
    """Queue a ``backup`` job that creates a recovery point of ``kind`` (``POINT_KINDS``) holding ``categories``
    (registry ``CATEGORIES`` names) on ``destination_ids`` (empty: the policy's destinations, or this server's
    folder). ``origin`` is one of ``JOB_ORIGINS``. Returns the job (``job_key`` dedupes a policy's run); the point
    row is created when the job starts (its id is the job's id). Raises ``Conflict`` when a destination can't take
    the point."""
    job, _ = _queue(db, policy_id=policy_id, kind=kind, categories=categories, destination_ids=destination_ids,
                    origin=origin, actor_id=actor_id, operation_id=operation_id, note=note, enqueue=True)  # fmt: skip
    return job


def create_point_sync(
    db: Session,
    *,
    kind: str,
    categories: list[str],
    destination_ids: list[uuid.UUID],
    origin: str,
    actor_id: uuid.UUID | None,
    operation_id: uuid.UUID | None = None,
) -> VaultRecoveryPoint:
    """Create a recovery point in this process and return it once it is complete (pre-upgrade points, a protected
    operation's database point, the CLI). Commits as it goes; raises ``SonaraError`` subclasses with safe messages
    when it can't. A ``partial`` point (one destination failed, a file vanished) is returned; check its status."""
    job, _ = _queue(db, policy_id=None, kind=kind, categories=categories, destination_ids=destination_ids,
                    origin=origin, actor_id=actor_id, operation_id=operation_id, note=None, enqueue=False)  # fmt: skip
    db.commit()
    _, error = run_inline(db, job.id)
    db.expire_all()
    point = db.get(VaultRecoveryPoint, job.id)
    if point is None or point.status not in ("complete", "partial"):
        raise Conflict(error or (point.error if point is not None else None) or "The backup failed.",
                       details={"reason": "backup_failed", "job_id": str(job.id)})  # fmt: skip
    return point


def run_inline(db: Session, job_id: uuid.UUID) -> tuple[str, str | None]:
    """Run a queued backup job here (no worker, no slot): hand-offs continue at once; anything that would make the
    job wait or retry fails it instead. Returns (job status, error)."""
    from sonara.services.vault import jobs as j

    worker = j._worker_name("inline")
    claimed = db.execute(update(VaultJob).where(VaultJob.id == job_id, VaultJob.status == "queued")
                         .values(status="running", worker_id=worker, heartbeat_at=utcnow(), started_at=utcnow(),
                                 attempts=VaultJob.attempts + 1).returning(VaultJob.id)).scalar()  # fmt: skip
    db.commit()
    if claimed is None:
        raise Conflict("The backup job isn't queued.")
    with j._Heartbeat(job_id, worker):
        while True:
            job = db.get(VaultJob, job_id, populate_existing=True)
            assert job is not None
            ctx = j.JobContext(db, job, worker_id=worker)
            ctx.sync = True  # type: ignore[attr-defined]
            try:
                result = _handle(ctx)
            except j._HandOff:
                db.rollback()
                continue
            except j._Cancelled:
                db.rollback()
                return j._end(db, job_id, "cancelled"), "The backup was cancelled."
            except j._Fail as stop:
                db.rollback()
                return j._end(db, job_id, "failed", error=stop.message), stop.message
            except (j._Stop, StoreError, SonaraError) as exc:
                db.rollback()
                message = getattr(exc, "message", None) or str(exc) or type(exc).__name__
                _abandon(db, job_id, message)
                return j._end(db, job_id, "failed", error=message), message
            job = db.get(VaultJob, job_id)
            assert job is not None
            job.result = {**(job.result or {}), **(result or {})}
            return j._end(db, job_id, "completed"), None


def _abandon(db: Session, job_id: uuid.UUID, message: str) -> None:
    point = db.get(VaultRecoveryPoint, job_id)
    if point is not None and point.status == "creating":
        point.status, point.error, point.completed_at = "failed", events.scrub(message)[:2000], utcnow()
        db.execute(update(VaultPointCopy).where(VaultPointCopy.point_id == job_id,
                                                VaultPointCopy.state == "uploading")
                   .values(state="failed", error=events.scrub(message)[:2000]))  # fmt: skip
        db.flush()


# --- the job ------------------------------------------------------------------------------------------------------


def _safe(exc: BaseException) -> str:
    message = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    return events.scrub(str(message))[:1000]


class _DestinationFailed(Exception):
    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.message, self.reason = message, reason


class _Changed(Exception):
    pass


def _handle(ctx: jobs.JobContext) -> dict[str, Any]:
    run = _Run(ctx)
    try:
        return run.execute()
    except jobs._Cancelled:
        run.end_failed("The backup was cancelled.", cancelled=True)
        raise
    except jobs._Fail as stop:
        run.end_failed(stop.message)
        raise
    except jobs._Stop:
        raise
    except (TransferBlocked, QuotaReached):
        ctx.db.rollback()
        raise
    except SonaraError as exc:
        run.end_failed(exc.message)
        raise
    except Exception as exc:
        message = _safe(exc)
        logger.warning("vault backup failed", extra={"job_id": str(ctx.job.id)}, exc_info=True)
        final = run.sync or not jobs.tries_left(ctx.job)
        if final:
            run.end_failed(message)
            ctx.fail(message)
        run.attempt_failed(message)
        ctx.retry(message)


class _Run:
    def __init__(self, ctx: jobs.JobContext) -> None:
        self.ctx = ctx
        self.db = ctx.db
        self.job = ctx.job
        self.params = ctx.params
        self.sync = bool(getattr(ctx, "sync", False))
        self.work: Path = ctx.work_dir
        self.state: dict[str, Any] = self._load()
        self.started = time.monotonic()

    # state file ----------------------------------------------------------------------------------------------
    def _load(self) -> dict[str, Any]:
        path = self.work / STATE
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                logger.warning("a backup job's state file is unreadable; starting the job over")
        return {}

    def save(self) -> None:
        path = self.work / STATE
        temp = path.with_name(STATE + ".partial")
        temp.write_text(json.dumps(self.state, default=str), encoding="utf-8")
        os.replace(temp, path)

    # helpers ---------------------------------------------------------------------------------------------------
    @property
    def policy(self) -> VaultPolicy | None:
        return self.db.get(VaultPolicy, self.job.policy_id) if self.job.policy_id else None

    @property
    def point(self) -> VaultRecoveryPoint | None:
        return self.db.get(VaultRecoveryPoint, self.job.id)

    @property
    def categories(self) -> list[str]:
        return list(self.state.get("categories") or self.params.get("categories") or [])

    def _policy_info(self) -> tuple[uuid.UUID | None, str | None]:
        policy = self.policy
        return (policy.id, policy.name) if policy is not None else (None, None)

    @property
    def compression(self) -> str:
        """The policy's ``compression`` when the run was planned (``auto`` without a policy)."""
        value = self.state.get("compression")
        return value if value in COMPRESSIONS else "auto"

    @property
    def gzip_level(self) -> int:
        """The level of the gzip files the run writes (database archive, files list, catalog): 0 with ``none`` (the
        data is stored, not compressed, in the same container every reader expects)."""
        return 0 if self.compression == "none" else GZIP_LEVEL

    def _compress(self, kind: str) -> bool:
        """Whether an object is stored gzip-compressed (``repository.put_object(compress=…)``): the configuration
        snapshot unless ``none``; media and the secret key with ``gzip`` only."""
        if kind == "config":
            return self.compression != "none"
        return self.compression == "gzip" and kind in registry.ASSET_TYPES

    def _destination_ids(self) -> list[str]:
        return [d["id"] for d in self.state.get("destinations", [])] or list(
            self.params.get("destination_ids") or []
        )

    # the run ---------------------------------------------------------------------------------------------------
    def execute(self) -> dict[str, Any]:
        if not self.sync:  # Storage's backups transfer kind: at most max_jobs backup jobs move data at once
            from sonara.services.storage import background

            busy = background.vault_job_slot(self.db, self.job.id)
            if busy is not None:
                self.ctx.wait("transfer", retry_in=timedelta(minutes=1), detail=busy)
        phase = self.ctx.progress.get("phase") or "plan"
        if phase != "plan" and not self.state:
            phase = "plan"  # the work folder is gone: start over (nothing was written for this point yet)
        if phase == "plan":
            self.plan()
            phase = "dump"
        if phase == "dump":
            self.dump()
        for index in range(len(self.state["destinations"])):
            if self.state["destinations"][index]["stage"] not in ("done", "failed"):
                self.destination(index)
        pending = [d for d in self.state["destinations"] if d["stage"] not in ("done", "failed")]
        if pending:
            message = pending[0].get("error") or "A backup destination can't be reached."
            if not self.sync and jobs.tries_left(self.job):
                self.save()
                self.attempt_failed(message)
                self.ctx.retry(message)
            for item in pending:
                self._copy_failed(item, item.get("error") or message, reason="unavailable")
            self.save()
        return self.finish()

    # 1. plan -------------------------------------------------------------------------------------------------
    def plan(self) -> None:
        from sonara.services.migrate.instance import instance_id

        db = self.db
        policy = self.policy
        requested = str(self.params.get("kind") or "full")
        categories = effective_categories(requested, list(self.params.get("categories") or []))
        dest_ids = [uuid.UUID(d) for d in self.params.get("destination_ids") or []]
        destinations = [db.get(VaultDestination, d) for d in dest_ids]
        if not destinations or any(d is None for d in destinations):
            self.ctx.fail("A backup destination of this run no longer exists.")
        chain = engine_chain.plan_chain(db, policy=policy, kind=requested, media_categories=set(categories) & MEDIA,
                                        destination_ids=dest_ids)  # fmt: skip
        point = self.point
        if point is None:
            point = VaultRecoveryPoint(id=self.job.id, policy_id=self.job.policy_id, kind=chain.kind,
                                       parent_id=chain.parent_id, base_id=chain.base_id, status="creating",
                                       categories=categories, created_by_id=self.job.created_by_id,
                                       operation_id=self.job.operation_id, note=self.params.get("note"))  # fmt: skip
            db.add(point)
            db.flush()
        existing = set(
            db.scalars(select(VaultPointCopy.destination_id).where(VaultPointCopy.point_id == point.id))
        )
        for ident in dest_ids:
            if ident not in existing:
                db.add(VaultPointCopy(point_id=point.id, destination_id=ident, state="uploading"))
        self.job.point_id = point.id
        db.flush()
        self.state = {
            "point_id": str(point.id), "kind": chain.kind, "requested_kind": requested,
            "parent_id": str(chain.parent_id) if chain.parent_id else None,
            "base_id": str(chain.base_id) if chain.base_id else None,
            "chain": [str(c) for c in chain.chain], "full_reason": chain.reason, "categories": categories,
            "compression": policy.compression if policy is not None and policy.compression in COMPRESSIONS
            else "auto", "instance_id": instance_id(db), "started_at": utcnow().isoformat(),
            "destinations": [{"id": str(d), "stage": "database", "objects": {}, "media": {}} for d in dest_ids],
        }  # fmt: skip
        self.save()
        policy_id, policy_name = self._policy_info()
        events.emit(db, "vault.backup_started", {
            "job_id": self.job.id, "policy_id": policy_id, "policy_name": policy_name, "kind": chain.kind,
            "categories": categories, "destination_ids": dest_ids, "origin": self.job.origin})  # fmt: skip
        self._publish_point(point)
        self.ctx.checkpoint(step="plan", publish=True, phase="dump", destinations=len(dest_ids))

    # 2. dump -------------------------------------------------------------------------------------------------
    def dump(self) -> None:
        from sonara.services import backup

        self.ctx.checkpoint(step="snapshot", publish=True)
        categories = set(self.categories)
        readers: dict[str, Any] = {}
        if "database" in categories:
            readers["catalog"] = engine_catalog.catalog_reader()
        if "configuration" in categories:
            readers["config"] = engine_catalog.config_reader()
        roots = self.params.get("library_root_ids")
        selection = engine_media.Selection(frozenset(categories & MEDIA),
                                           frozenset(roots) if roots else None)  # fmt: skip
        for stale in (DATABASE, engine_media.LISTING, engine_catalog.CATALOG, engine_catalog.CONFIG):
            (self.work / stale).unlink(missing_ok=True)
        dump: dict[str, Any] = {}
        if readers or selection.any or "database" in categories:
            result = backup.dump_database(out_path=self.work / DATABASE, include_media_listing=selection.any,
                                          media=selection, readers=readers, tables="database" in categories,
                                          work_dir=self.work, compresslevel=self.gzip_level)  # fmt: skip
            manifest = result.manifest
            dump = {"boundary": result.boundary, "errors": result.reader_errors,
                    "media": result.extras.get("media_listing"), "catalog": result.extras.get("catalog"),
                    "config": result.extras.get("config")}  # fmt: skip
            if result.path is not None and result.sha256 is not None:
                dump["database"] = {
                    "sha256": result.sha256.hex(), "size": result.size, "format": manifest["format"],
                    "format_version": manifest["format_version"], "alembic_revision": manifest["alembic_revision"],
                    "tables": len(manifest["tables"]), "rows": result.rows, "members": result.members(),
                    "excluded": manifest.get("excluded") or {}, "nulled": manifest.get("nulled") or {},
                }  # fmt: skip
        if "catalog" in readers and (self.work / engine_catalog.CATALOG).is_file():
            count, sha = repository.write_jsonl(_lines(self.work / engine_catalog.CATALOG),
                                                self.work / "catalog.jsonl.gz", level=self.gzip_level)  # fmt: skip
            dump["catalog_file"] = {"lines": count, "sha256": sha.hex()}
        if "secret_key" in categories:
            settings = get_settings()
            key_file = settings.resolved_config_dir / "secret.key"
            if settings.secret_key is not None:  # SONARA_SECRET_KEY wins over a file (core/crypto.py)
                dump["key_source"] = "from_environment"
            elif key_file.is_file():
                dump["key_source"] = "file"
            else:
                dump["key_source"] = "missing"
        self.state["dump"] = dump
        for index, item in enumerate(self.state["destinations"]):
            (self.work / f"entries-{item['id']}.jsonl").unlink(missing_ok=True)
            self.state["destinations"][index] = {
                "id": item["id"],
                "stage": "database",
                "objects": {},
                "media": {},
            }
        self.state.pop("chain_built", None)
        (self.work / engine_chain.CHAIN).unlink(missing_ok=True)
        point = self.point
        if point is not None and dump.get("boundary"):
            point.boundary = dump["boundary"]
        media = dump.get("media") or {}
        self.save()
        self.ctx.checkpoint(step="snapshot", publish=True, phase="destinations",
                            assets_total=int(media.get("lines") or 0),
                            bytes_total=sum(int(c.get("bytes") or 0) for c in (media.get("categories") or {}).values()),
                            rows=int((dump.get("database") or {}).get("rows") or 0))  # fmt: skip

    def _chain_state(self) -> engine_chain.ChainState | None:
        if self.state.get("kind") not in ("incremental", "differential") or not self.state.get("chain"):
            return None
        chain = engine_chain.ChainState(self.work / engine_chain.CHAIN)
        if not chain.built:
            destination = self.db.get(VaultDestination, uuid.UUID(self._destination_ids()[0]))
            if destination is None:
                chain.close()
                raise _DestinationFailed("A backup destination of this run no longer exists.")
            chain.build(self.db, [uuid.UUID(c) for c in self.state["chain"]], destination)
        return chain

    # 3. one destination ------------------------------------------------------------------------------------------
    def destination(self, index: int) -> None:
        from sonara.services.vault import keys
        from sonara.services.vault.keys import KeyUnavailable
        from sonara.services.vault.store import open_store

        item = self.state["destinations"][index]
        db = self.db
        try:
            destination = db.get(VaultDestination, uuid.UUID(item["id"]))
            if destination is None or not destination.enabled:
                raise _DestinationFailed("The destination was removed or turned off during the backup.")
            store = open_store(db, destination)
            encryption = keys.encryption_for(db, destination)
            if repository.read_header(store) is None:
                repository.init_repository(store, repository_id=destination.repository_id,
                                           encrypted=encryption.encrypted, instance_id=self.state.get("instance_id"),
                                           key_ids=[encryption.key_id] if encryption.key_id else [])  # fmt: skip
            target = _Target(destination, store, encryption)
            with retention_gc.writing(destination.id) as writable:
                # garbage collection is removing objects here: nothing may be reused meanwhile
                if not writable:
                    if self.sync:
                        raise _DestinationFailed("Garbage collection is running on this destination; try again in "
                                                 "a few minutes.", reason="gc")  # fmt: skip
                    self.save()
                    self.db.commit()
                    self.ctx.wait("destination", retry_in=timedelta(minutes=5),
                                  detail="Garbage collection is running on this destination.")  # fmt: skip
                self._stages(item, target)
        except (jobs._Stop, TransferBlocked):
            raise
        except StoreUnavailable as exc:
            item = self._rewind(index)
            item["error"] = _safe(exc)
            item["failures"] = int(item.get("failures") or 0) + 1
            self.save()
        except QuotaReached as exc:
            item = self._rewind(index)
            self._quota_event(item, "quota_reached")
            self._copy_failed(item, _safe(exc) or "The destination is full.", reason="quota_reached")
            self.save()
            self.db.commit()
        except (
            _DestinationFailed,
            KeyUnavailable,
            repository.RepositoryError,
            IntegrityError,
            StoreError,
        ) as exc:
            item = self._rewind(index)
            reason = exc.reason if isinstance(exc, _DestinationFailed) else "error"
            self._copy_failed(item, _safe(exc), reason=reason)
            self.save()
            self.db.commit()

    def _stages(self, item: dict[str, Any], target: _Target) -> None:
        """A destination's stages, each checkpointed (database, secret key, media, lists, then the manifest)."""
        if item["stage"] == "database":
            self._put_database(item, target)
            item["stage"] = "secret_key"
            self._step(item, "database")
        if item["stage"] == "secret_key":
            self._put_secret_key(item, target)
            item["stage"] = "media"
            self._step(item, "secret_key")
        if item["stage"] == "media":
            self._media(item, target)
            item["stage"] = "lists"
            self._step(item, "media")
        if item["stage"] == "lists":
            self._put_lists(item, target)
            item["stage"] = "manifest"
            self._step(item, "lists")
        if item["stage"] == "manifest":
            self._write_manifest(item, target)
            item["stage"] = "done"
            item.pop("error", None)
            self._step(item, "manifest")

    def _rewind(self, index: int) -> dict[str, Any]:
        """After a destination failed mid-way: the database work since the last checkpoint is rolled back, and so is
        the destination's state (its cursor and counts as last saved), so a resumed run redoes exactly that part."""
        self.db.rollback()
        saved = self._load()
        if saved.get("destinations") and len(saved["destinations"]) == len(self.state["destinations"]):
            self.state["destinations"][index] = saved["destinations"][index]
        item: dict[str, Any] = self.state["destinations"][index]
        return item

    def _step(self, item: dict[str, Any], step: str) -> None:
        self.db.commit()
        self.save()
        self.ctx.checkpoint(step=step, publish=True, dest_index=self.state["destinations"].index(item))

    def _copy_failed(self, item: dict[str, Any], message: str, *, reason: str) -> None:
        item["stage"], item["error"], item["reason"] = "failed", message[:1000], reason
        self.db.execute(update(VaultPointCopy).where(VaultPointCopy.point_id == self.job.id,
                                                     VaultPointCopy.destination_id == uuid.UUID(item["id"]))
                        .values(state="failed", error=message[:2000]))  # fmt: skip

    def _quota_event(self, item: dict[str, Any], reason: str, *, limit: int | None = None,
                     used: int | None = None) -> None:  # fmt: skip
        policy_id, policy_name = self._policy_info()
        events.emit(self.db, "vault.backup_quota_reached", {
            "policy_id": policy_id, "policy_name": policy_name, "destination_id": item["id"], "reason": reason,
            "limit": limit, "used": used})  # fmt: skip

    def _check_budget(self, item: dict[str, Any], size: int) -> str | None:
        from sonara.services.vault import budgets

        try:
            return budgets.check_object(self.db, policy_id=self.job.policy_id, destination_id=uuid.UUID(item["id"]),
                                        size=size, direction="upload")  # fmt: skip
        except NotImplementedError:
            return None

    def _record(self, item: dict[str, Any], uploaded: int, requests: int) -> None:
        from sonara.services.vault import budgets

        with contextlib.suppress(NotImplementedError):
            budgets.record_transfer(self.db, policy_id=self.job.policy_id, destination_id=uuid.UUID(item["id"]),
                                    uploaded=uploaded, requests=requests)  # fmt: skip

    def _put(self, item: dict[str, Any], target: _Target, source: Path, kind: str, *,
             sha: bytes | None = None, budget: bool = True) -> repository.PutResult:  # fmt: skip
        """Store one object (checking the policy's budget first); records the transfer."""
        size = source.stat().st_size
        if budget:
            reason = self._check_budget(item, size)
            if reason is not None:
                raise _Budget(reason)
        put = repository.put_object(self.db, target.store, target.destination, source, kind, target.encryption,
                                    plaintext_sha256=sha, work_dir=self.work / "put",
                                    compress=self._compress(kind))  # fmt: skip
        self._record(item, put.uploaded_bytes, 0 if put.reused else 1)
        self._count_new(item, put)
        return put

    def _count_new(self, item: dict[str, Any], put: repository.PutResult) -> None:
        if not put.reused:
            item["bytes_new"] = int(item.get("bytes_new") or 0) + put.uploaded_bytes
            item["objects_new"] = int(item.get("objects_new") or 0) + 1

    def _put_database(self, item: dict[str, Any], target: _Target) -> None:
        info = (self.state.get("dump") or {}).get("database")
        if not info:
            return
        try:
            put = self._put(item, target, self.work / DATABASE, "database", sha=bytes.fromhex(info["sha256"]))
        except _Budget as refused:
            self._quota_event(item, refused.reason)
            raise _DestinationFailed(f"The policy's limit stopped the database backup ({refused.reason}).",
                                     reason=refused.reason) from None  # fmt: skip
        item["objects"]["database"] = _object_info(put.object)

    def _put_secret_key(self, item: dict[str, Any], target: _Target) -> None:
        from sonara.services.storage import config as storage_config

        state = (self.state.get("dump") or {}).get("key_source")
        if state is None:
            return
        if state != "file":
            item["key_state"] = state
            return
        remote = target.destination.kind != "builtin"
        if (
            remote
            and not target.encryption.encrypted
            and not storage_config.settings(self.db).remote_backups_include_secret_key
        ):
            item["key_state"] = "remote_unencrypted"
            return
        key_file = get_settings().resolved_config_dir / "secret.key"
        if not key_file.is_file():
            item["key_state"] = "missing"
            return
        staged = self.work / "secret.key"
        staged.write_bytes(key_file.read_bytes())
        try:
            put = self._put(item, target, staged, "file", budget=False)
        finally:
            staged.unlink(missing_ok=True)
        item["objects"]["secret_key"] = _object_info(put.object)
        item["key_state"] = "stored"

    # media -------------------------------------------------------------------------------------------------------
    def _media(self, item: dict[str, Any], target: _Target) -> None:
        listing = self.work / engine_media.LISTING
        plan = (self.state.get("dump") or {}).get("media")
        if not plan or not listing.is_file():
            return
        entries = self.work / f"entries-{item['id']}.jsonl"
        offset = int(item.get("entries_offset") or 0)
        with open(entries, "ab") as handle:
            handle.truncate(offset)
        counts: dict[str, Any] = item.setdefault("media", {})
        hashes = engine_media.HashCache(self.work / "hashes.sqlite")
        chain = self._chain_state()
        sources = engine_media.Sources(self.db, {"media": plan})
        last, since = time.monotonic(), 0
        try:
            with open(listing, "rb") as listed, open(entries, "ab") as out:
                listed.seek(int(item.get("listing_offset") or 0))
                while True:
                    batch: list[tuple[dict[str, Any], int]] = []
                    while len(batch) < BATCH:
                        line = listed.readline()
                        if not line:
                            break
                        if line.strip():
                            batch.append((json.loads(line), listed.tell()))
                        else:
                            item["listing_offset"] = listed.tell()
                    if not batch:
                        break
                    known = self._prefetch(target, [b[0] for b in batch])
                    for asset, end in batch:
                        entry = self._capture(asset, item, target, sources, hashes, chain, known)
                        if entry is not None:
                            out.write(
                                json.dumps(entry, separators=(",", ":"), default=str).encode("utf-8") + b"\n"
                            )
                        item["listing_offset"] = end
                        since += 1
                        if since >= BATCH or time.monotonic() - last >= CHECKPOINT_EVERY_S:
                            self._media_checkpoint(item, out, hashes, chain)
                            last, since = time.monotonic(), 0
                if chain is not None and not item.get("dels_done"):
                    for entry in chain.unseen():
                        out.write(json.dumps(entry, separators=(",", ":")).encode("utf-8") + b"\n")
                        counts["deleted"] = int(counts.get("deleted") or 0) + 1
                    item["dels_done"] = True
                self._media_checkpoint(item, out, hashes, chain)
        finally:
            hashes.close()
            if chain is not None:
                chain.close()

    def _media_checkpoint(self, item: dict[str, Any], out: Any, hashes: engine_media.HashCache,
                          chain: engine_chain.ChainState | None) -> None:  # fmt: skip
        out.flush()
        os.fsync(out.fileno())
        item["entries_offset"] = out.tell()
        hashes.commit()
        if chain is not None:
            chain.commit()
        self.db.commit()
        self.save()
        totals = self._totals()
        self.ctx.checkpoint(step="media", dest_index=self.state["destinations"].index(item),
                            assets_done=totals["assets_done"], bytes_new=totals["bytes_new"])  # fmt: skip

    def _totals(self) -> dict[str, int]:
        done = sum(int((d.get("media") or {}).get("seen") or 0) for d in self.state["destinations"])
        new = sum(int(d.get("bytes_new") or 0) for d in self.state["destinations"])
        return {"assets_done": done, "bytes_new": new}

    def _prefetch(self, target: _Target, assets: list[dict[str, Any]]) -> dict[str, Any]:
        """Batched lookups for a slice of the listing: the latest protected version of each asset on this
        destination, and the destination's present objects by plaintext SHA-256."""
        db = self.db
        ids, paths = set(), set()
        for asset in assets:
            if asset.get("t") == "file":
                paths.add(asset["path"])
            elif asset.get("id"):
                ids.add(uuid.UUID(asset["id"]))
        protected: dict[str, Any] = {}
        if ids or paths:
            rows = db.execute(
                select(VaultProtectedAsset.asset_type, VaultProtectedAsset.asset_id, VaultProtectedAsset.path_key,
                       VaultProtectedAsset.plaintext_sha256, VaultProtectedAsset.size,
                       VaultProtectedAsset.backed_up_at)
                .join(VaultObject, VaultObject.id == VaultProtectedAsset.object_id)
                .where(VaultProtectedAsset.destination_id == target.destination.id, VaultObject.state == "present",
                       or_(VaultProtectedAsset.asset_id.in_(ids), VaultProtectedAsset.path_key.in_(paths)))
            )  # fmt: skip
            for row in rows:
                key = (
                    f"file:{row.path_key}" if row.asset_type == "file" else f"{row.asset_type}:{row.asset_id}"
                )
                protected[key] = row
        shas = {bytes.fromhex(a["sha"]) for a in assets if a.get("sha")} | {
            r.plaintext_sha256 for r in protected.values()
        }
        return {"protected": protected, "objects": self._objects_by_sha(target, shas)}

    def _objects_by_sha(self, target: _Target, shas: set[bytes]) -> dict[bytes, Any]:
        if not shas:
            return {}
        rows = self.db.execute(
            select(VaultObject.id, VaultObject.name, VaultObject.plaintext_sha256, VaultObject.plaintext_size,
                   VaultObject.stored_size, VaultObject.stored_sha256)
            .where(VaultObject.destination_id == target.destination.id, VaultObject.state == "present",
                   VaultObject.plaintext_sha256.in_(list(shas)))
        )  # fmt: skip
        return {row.plaintext_sha256: row for row in rows}

    def _capture(
        self,
        asset: dict[str, Any],
        item: dict[str, Any],
        target: _Target,
        sources: engine_media.Sources,
        hashes: engine_media.HashCache,
        chain: engine_chain.ChainState | None,
        known: dict[str, Any],
    ) -> dict[str, Any] | None:
        """One listed asset on one destination: its files-list entry, or None when an incremental/differential
        point doesn't list it (unchanged since the chain)."""
        key = engine_media.item_key(asset)
        category = str(asset.get("c"))
        counts = item.setdefault("media", {})
        per = counts.setdefault("by_category", {}).setdefault(category, {
            "assets": 0, "stored": 0, "reused": 0, "unchanged": 0, "missing": 0, "changed": 0, "skipped": 0,
            "bytes": 0})  # fmt: skip
        counts["seen"] = int(counts.get("seen") or 0) + 1
        if chain is not None:
            chain.mark_seen(key)
        entry: dict[str, Any] = {
            "op": "add", "t": asset.get("t"), "cat": category, "id": asset.get("id"), "track": asset.get("track"),
            "video": asset.get("video"), "root": asset.get("root"), "path": asset.get("path"),
            "codec": asset.get("codec"), "container": asset.get("container"), "sample_rate": asset.get("sample_rate"),
            "bit_depth": asset.get("bit_depth"), "bitrate": asset.get("bitrate"), "lossless": asset.get("lossless"),
            "duration_ms": asset.get("duration_ms"), "media_version": asset.get("media_version"),
            "asset_created_at": asset.get("created"),
        }  # fmt: skip
        entry = {k: v for k, v in entry.items() if v is not None}

        def done(
            state: str, obj: Any = None, size: int | None = None, sha: bytes | None = None
        ) -> dict[str, Any]:
            per["assets"] += 1
            if obj is not None:
                entry.update(size=obj.plaintext_size, sha256=obj.plaintext_sha256.hex(), obj=obj.name,
                             stored_size=obj.stored_size,
                             stored_sha256=obj.stored_sha256.hex() if obj.stored_sha256 else None,
                             backed_up_at=utcnow().isoformat())  # fmt: skip
                per["bytes"] += int(obj.plaintext_size or 0)
            else:
                entry.update(size=size if size is not None else asset.get("size"))
                if sha is not None:
                    entry["sha256"] = sha.hex()
            entry["state"] = state
            per[{"stored": "stored", "changed_at_capture": "changed", "missing_at_capture": "missing",
                 "skipped_budget": "skipped"}[state]] += 1  # fmt: skip
            return entry

        if item.get("budget"):
            return done("skipped_budget")
        stat = sources.stat(asset)
        if stat is None:
            return done("missing_at_capture")
        listed_size = asset.get("size")
        changed = listed_size is not None and int(listed_size) != stat.size
        if not changed and stat.mtime is not None and asset.get("mtime"):
            changed = abs(stat.mtime - datetime.fromisoformat(asset["mtime"]).timestamp()) > 2.0
        hint = bytes.fromhex(asset["sha"]) if asset.get("sha") else None
        sha = hashes.get(key, stat)
        if sha is None:
            protected = known["protected"].get(key)
            if (protected is not None and protected.size == stat.size and not changed
                    and (stat.mtime is None or stat.mtime <= protected.backed_up_at.timestamp())):  # fmt: skip
                sha = protected.plaintext_sha256
        if sha is None and not changed and hint is not None:
            sha = hint
        staged: Path | None = None
        try:
            if sha is None and chain is not None:
                try:
                    sha, staged = self._read(asset, sources)
                except FileNotFoundError:
                    return done("missing_at_capture")
                hashes.put(key, stat, sha)
            if chain is not None and sha is not None and chain.same(key, sha):
                per["unchanged"] += 1
                return None
            if hint is not None and sha is not None and sha != hint:
                changed = True
            covered = (
                changed and hint is not None and hint in known["objects"]
            )  # the snapshot's bytes are stored
            obj = known["objects"].get(sha) if sha is not None else None
            if obj is None and sha is not None:
                obj = self._objects_by_sha(target, {sha}).get(sha)
            if obj is not None:
                per["reused"] += 1
                return done("changed_at_capture" if changed and not covered else "stored", obj)
            reason = self._check_budget(item, stat.size)
            if reason is not None:
                item["budget"] = reason
                self._quota_event(item, reason)
                return done("skipped_budget", size=stat.size)
            try:
                put = self._store_asset(asset, item, target, sources, staged, sha)
            except FileNotFoundError:
                return done("missing_at_capture")
            except QuotaReached:
                item["budget"] = "quota_reached"
                self._quota_event(item, "quota_reached")
                return done("skipped_budget", size=stat.size)
            except _Changed:
                return done("changed_at_capture", size=stat.size)
            actual = put.object.plaintext_sha256
            hashes.put(key, stat, actual)
            if hint is not None and actual != hint:
                changed = True
            if chain is not None and chain.same(key, actual):
                per["unchanged"] += 1
                return None
            return done("changed_at_capture" if changed and not covered else "stored", put.object)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    def _read(self, asset: dict[str, Any], sources: engine_media.Sources) -> tuple[bytes, Path | None]:
        """The SHA-256 of an asset's current bytes (a remote one is staged in the work folder and kept for the
        upload)."""
        path = sources.local_path(asset)
        if path is not None:
            return sources.hash_local(path)[0], None
        stage = self.work / "stage"
        stage.mkdir(parents=True, exist_ok=True)
        target = stage / uuid.uuid4().hex
        sha, _ = sources.stage(asset, target)
        return sha, target

    def _store_asset(
        self,
        asset: dict[str, Any],
        item: dict[str, Any],
        target: _Target,
        sources: engine_media.Sources,
        staged: Path | None,
        sha: bytes | None,
    ) -> repository.PutResult:
        """Store an asset's bytes: read in place when the destination checks what it receives (this server's folder,
        encrypted repositories, providers with SHA-256 checks), else from a verified staged copy."""
        from sonara.services.vault.store import LocalStore

        kind = str(asset.get("t"))
        compress = self._compress(kind)
        path = sources.local_path(asset)
        direct = staged is None and path is not None and (
            isinstance(target.store, LocalStore) or target.encryption.encrypted or compress
            or target.store.capabilities.provider_sha256)  # fmt: skip
        staged_sha: bytes | None
        for attempt in range(2):
            try:
                if direct and path is not None:
                    put = repository.put_object(self.db, target.store, target.destination, path, kind,
                                                target.encryption, work_dir=self.work / "put",
                                                compress=compress)  # fmt: skip
                else:
                    if staged is None:
                        stage = self.work / "stage"
                        stage.mkdir(parents=True, exist_ok=True)
                        staged = stage / uuid.uuid4().hex
                        staged_sha, _ = sources.stage(asset, staged)
                    else:
                        staged_sha = sha
                    try:
                        put = repository.put_object(self.db, target.store, target.destination, staged, kind,
                                                    target.encryption, plaintext_sha256=staged_sha,
                                                    work_dir=self.work / "put", compress=compress)  # fmt: skip
                    finally:
                        staged.unlink(missing_ok=True)
                        staged = None
                self._record(item, put.uploaded_bytes, 0 if put.reused else 1)
                self._count_new(item, put)
                return put
            except (IntegrityError, repository.RepositoryError) as exc:
                if "changed" not in str(exc) and not isinstance(exc, IntegrityError):
                    raise
                if attempt == 1:
                    raise _Changed() from exc
        raise _Changed()

    # lists, manifest ----------------------------------------------------------------------------------------------
    def _put_named(self, target: _Target, name: str, source: Path, kind: str) -> VaultObject:
        try:
            return repository.put_named(self.db, target.store, target.destination, name, source, kind,
                                        target.encryption, work_dir=self.work / "put")  # fmt: skip
        except ObjectExists:
            # Left by an earlier attempt of this job: no manifest names it yet, so it is replaced.
            target.store.delete(name)
            return repository.put_named(self.db, target.store, target.destination, name, source, kind,
                                        target.encryption, work_dir=self.work / "put")  # fmt: skip

    def _put_lists(self, item: dict[str, Any], target: _Target) -> None:
        point_id = self.job.id
        dump = self.state.get("dump") or {}
        secret = item["objects"].get("secret_key")
        extra = [_secret_key_entry(secret)] if secret else []
        if dump.get("media") is not None or extra:
            entries = self.work / f"entries-{item['id']}.jsonl"
            files = self.work / f"files-{item['id']}.jsonl.gz"
            listed = _lines(entries) if entries.is_file() else iter(())
            count, _ = repository.write_jsonl(itertools.chain(listed, extra), files, level=self.gzip_level)
            row = self._put_named(target, repository.point_file_name(point_id, "files", target.encryption), files,
                                  "manifest")  # fmt: skip
            item["objects"]["files"] = {**_object_info(row), "entries": count}
        if dump.get("catalog_file") is not None:
            row = self._put_named(target, repository.point_file_name(point_id, "catalog", target.encryption),
                                  self.work / "catalog.jsonl.gz", "catalog")  # fmt: skip
            item["objects"]["catalog"] = {**_object_info(row), "lines": dump["catalog_file"]["lines"]}
        if (self.work / engine_catalog.CONFIG).is_file():
            put = self._put(item, target, self.work / engine_catalog.CONFIG, "config", budget=False)
            item["objects"]["config"] = _object_info(put.object)

    def _copy_coverage(self, item: dict[str, Any]) -> dict[str, Any]:
        """Coverage of one copy: every category, with its state and reasons (decisions §5)."""
        dump = self.state.get("dump") or {}
        chosen = set(self.categories)
        media = dump.get("media") or {}
        by_category = (item.get("media") or {}).get("by_category") or {}
        out: dict[str, Any] = {}
        for key in registry.CATEGORIES:
            if key not in chosen:
                out[key] = {"state": "not_configured"}
                continue
            if key == "database":
                info = dump.get("database") or {}
                out[key] = {"state": "complete" if item["objects"].get("database") else "partial",
                            "tables": info.get("tables"), "rows": info.get("rows"),
                            "note": "A complete logical dump: database backups are never incremental."}  # fmt: skip
                if not item["objects"].get("catalog") and "catalog" in (dump.get("errors") or {}):
                    out[key]["catalog"] = "unavailable"
            elif key == "configuration":
                stored = bool(item["objects"].get("config"))
                out[key] = {"state": "complete" if stored else "partial"}
                if not stored:
                    out[key]["reasons"] = ["snapshot_failed"]
            elif key == "secret_key":
                state = item.get("key_state") or dump.get("key_source")
                if state == "stored":
                    out[key] = {"state": "complete"}
                else:
                    out[key] = {"state": "excluded", "reason": state or "missing", "note": {
                        "from_environment": "The secret key comes from SONARA_SECRET_KEY: keep that value safe "
                                            "yourself.",
                        "remote_unencrypted": "Not stored on an unencrypted remote destination (Storage settings "
                                              "don't allow it).",
                    }.get(state or "", "There is no secret key file to back up.")}  # fmt: skip
            elif key == "extensions":
                out[key] = {"state": "excluded", "reason": "in_database",
                            "note": "Installed modules and themes are kept in the database, which this point "
                                    "covers when it includes the database."}  # fmt: skip
            else:
                listed = (media.get("categories") or {}).get(key) or {}
                counts = by_category.get(key) or {}
                reasons = [name for name, field in (("missing_at_capture", "missing"),
                                                    ("changed_at_capture", "changed"),
                                                    ("skipped_budget", "skipped")) if counts.get(field)]  # fmt: skip
                if key in ("audio", "retired_audio") and media.get("excluded_roots"):
                    reasons.append("roots_excluded")
                out[key] = {"state": "partial" if reasons else "complete", "assets": int(listed.get("assets") or 0),
                            "bytes": int(listed.get("bytes") or 0), **{k: v for k, v in counts.items() if v},
                            **({"reasons": reasons} if reasons else {})}  # fmt: skip
        coverage: dict[str, Any] = {"categories": out, "regenerable": dict(registry.REGENERABLE),
                                    "regenerable_note": _REGENERABLE_NOTE}  # fmt: skip
        if media.get("excluded_roots"):
            coverage["excluded_roots"] = media["excluded_roots"]
        if item.get("budget"):
            coverage["budget"] = item["budget"]
        if self.state.get("full_reason") and self.state.get("requested_kind") in (
            "incremental",
            "differential",
        ):
            coverage["full_reason"] = self.state["full_reason"]
        return coverage

    def _copy_counts(self, item: dict[str, Any]) -> dict[str, Any]:
        dump = self.state.get("dump") or {}
        database = dump.get("database") or {}
        media = item.get("media") or {}
        by_category = media.get("by_category") or {}
        files = item["objects"].get("files") or {}
        return {
            "tables": database.get("tables") or 0, "rows": database.get("rows") or 0,
            "files": files.get("entries") or 0,
            "assets": sum(int(c.get("assets") or 0) for c in by_category.values()),
            "bytes_total": sum(int(c.get("bytes") or 0) for c in by_category.values())
            + int(database.get("size") or 0),
            "bytes_new": int(item.get("bytes_new") or 0), "objects_new": int(item.get("objects_new") or 0),
            "unchanged": sum(int(c.get("unchanged") or 0) for c in by_category.values()),
            "missing": sum(int(c.get("missing") or 0) for c in by_category.values()),
            "changed": sum(int(c.get("changed") or 0) for c in by_category.values()),
            "skipped": sum(int(c.get("skipped") or 0) for c in by_category.values()),
            "deleted": int(media.get("deleted") or 0),
            "catalog": (item["objects"].get("catalog") or {}).get("lines") or 0,
            "by_category": {k: {"assets": int(v.get("assets") or 0), "bytes": int(v.get("bytes") or 0)}
                            for k, v in by_category.items()},
        }  # fmt: skip

    def _write_manifest(self, item: dict[str, Any], target: _Target) -> None:
        point = self.point
        assert point is not None
        policy = self.policy
        dump = self.state.get("dump") or {}
        coverage = self._copy_coverage(item)
        complete = all(c.get("state") != "partial" for c in coverage["categories"].values())
        item["complete"] = complete
        objects = item["objects"]
        database = None
        if objects.get("database"):
            info = dump["database"]
            database = {**objects["database"], "format": info["format"], "format_version": info["format_version"],
                        "alembic_revision": info["alembic_revision"], "tables": info["tables"], "rows": info["rows"],
                        "members": info["members"], "excluded": info["excluded"], "nulled": info["nulled"]}  # fmt: skip
        manifest = {
            "id": point.id, "kind": point.kind, "policy": {"id": policy.id, "name": policy.name} if policy else None,
            "parent": point.parent_id, "base": point.base_id, "created_at": point.created_at,
            "completed_at": utcnow(), "status": "complete" if complete else "partial",
            "categories": self.categories, "coverage": coverage, "boundary": dump.get("boundary") or {},
            "counts": self._copy_counts(item), "key_id": target.encryption.key_id, "compression": self.compression,
            "database": database,
            "files": objects.get("files"), "catalog": objects.get("catalog"), "config": objects.get("config"),
            "secret_key": objects.get("secret_key"), "instance_id": self.state.get("instance_id"),
            "sonara_version": __version__, "note": point.note, "origin": self.job.origin,
            "operation_id": point.operation_id, "destination_id": target.destination.id,
        }  # fmt: skip
        stored, digest = repository.write_point_manifest(target.store, manifest, target.encryption)
        self.db.execute(update(VaultPointCopy).where(VaultPointCopy.point_id == point.id,
                                                     VaultPointCopy.destination_id == target.destination.id)
                        .values(state="stored", manifest_name=stored.name, manifest_sha256=digest,
                                retain_until=stored.retain_until, bytes_new=int(item.get("bytes_new") or 0),
                                objects_new=int(item.get("objects_new") or 0), error=None))  # fmt: skip
        item["coverage"] = coverage
        self._protect(item, target)
        self._cache_files(item, target)

    def _protect(self, item: dict[str, Any], target: _Target) -> None:
        """``vault_protected_assets``: the version each stored entry of this copy holds is now the latest protected
        one of that asset on this destination."""
        entries = self.work / f"entries-{item['id']}.jsonl"
        if not entries.is_file():
            return
        now = utcnow()

        def flush(batch: list[dict[str, Any]]) -> None:
            names = {e["obj"] for e in batch}
            ids = dict(self.db.execute(select(VaultObject.name, VaultObject.id).where(
                VaultObject.destination_id == target.destination.id, VaultObject.name.in_(names))).all())  # fmt: skip
            values = []
            for e in batch:
                object_id = ids.get(e["obj"])
                if object_id is None:
                    continue
                is_file = e.get("t") == "file"
                values.append({"id": uuid.uuid4(), "asset_type": e["t"],
                               "asset_id": None if is_file else uuid.UUID(e["id"]),
                               "path_key": e["path"] if is_file else None, "destination_id": target.destination.id,
                               "object_id": object_id, "plaintext_sha256": bytes.fromhex(e["sha256"]),
                               "size": int(e["size"]), "point_id": self.job.id, "backed_up_at": now})  # fmt: skip
            if values:
                stmt = insert(VaultProtectedAsset).values(values)
                self.db.execute(stmt.on_conflict_do_update(
                    constraint="uq_vault_protected_assets_asset",
                    set_={k: stmt.excluded[k] for k in ("object_id", "plaintext_sha256", "size", "point_id",
                                                        "backed_up_at")}))  # fmt: skip

        batch: list[dict[str, Any]] = []
        for entry in _lines(entries):
            if entry.get("op") != "add" or not entry.get("obj") or entry.get("t") not in registry.ASSET_TYPES:
                continue
            if entry.get("t") != "file" and not entry.get("id"):
                continue
            batch.append(entry)
            if len(batch) >= 500:
                flush(batch)
                batch = []
        if batch:
            flush(batch)

    def _cache_files(self, item: dict[str, Any], target: _Target) -> None:
        """Put this copy's files list in the manifest cache (later incrementals read it without a download)."""
        from sonara.services.vault import paths

        files = self.work / f"files-{item['id']}.jsonl.gz"
        if not files.is_file():
            return
        name = repository.point_file_name(self.job.id, "files", target.encryption)
        cached = paths.cache_dir(target.destination.id) / name.replace("/", "_").removesuffix(".age")
        with contextlib.suppress(OSError):
            os.replace(files, cached)

    # 4. finish ---------------------------------------------------------------------------------------------------
    def finish(self) -> dict[str, Any]:
        db = self.db
        point = self.point
        assert point is not None
        destinations = self.state["destinations"]
        stored = [d for d in destinations if d["stage"] == "done"]
        if not stored:
            message = "; ".join(sorted({d.get("error") or "not stored" for d in destinations}))[:1000]
            self.ctx.fail(f"No destination stored the backup: {message}")
        complete = len(stored) == len(destinations) and all(d.get("complete") for d in stored)
        status = "complete" if complete else "partial"
        first = stored[0]
        coverage = _merge_coverage([d["coverage"] for d in stored])
        coverage["destinations"] = {d["id"]: ({"state": "stored", "complete": bool(d.get("complete"))}
                                              if d["stage"] == "done" else
                                              {"state": "failed", "reason": d.get("reason") or "error",
                                               "error": d.get("error")}) for d in destinations}  # fmt: skip
        counts = self._copy_counts(first)
        counts["bytes_new"] = sum(int(d.get("bytes_new") or 0) for d in destinations)
        counts["objects_new"] = sum(int(d.get("objects_new") or 0) for d in destinations)
        counts["destinations"] = len(destinations)
        counts["stored_copies"] = len(stored)
        reasons = _reasons(coverage, destinations)
        point.status, point.coverage, point.counts = status, coverage, counts
        point.completed_at, point.verification = utcnow(), "uploaded"
        point.instance_complete = status == "complete" and _instance_complete(coverage)
        point.error = ("; ".join(reasons)[:2000] or None) if status == "partial" else None
        db.flush()
        policy = self.policy
        policy_id, policy_name = self._policy_info()
        started = datetime.fromisoformat(self.state.get("started_at") or utcnow().isoformat())
        duration = max(0.0, (utcnow() - started).total_seconds())
        dest_ids = [d["id"] for d in destinations]
        events.emit(db, "vault.backup_completed", {
            "job_id": self.job.id, "policy_id": policy_id, "policy_name": policy_name, "point_id": point.id,
            "kind": point.kind, "status": status, "categories": self.categories, "destination_ids": dest_ids,
            "assets": counts["assets"], "bytes_total": counts["bytes_total"], "bytes_new": counts["bytes_new"],
            "duration_s": round(duration, 1), "origin": self.job.origin})  # fmt: skip
        events.emit(db, "vault.recovery_point_created", {
            "point_id": point.id, "policy_id": policy_id, "policy_name": policy_name, "kind": point.kind,
            "status": status, "categories": self.categories, "instance_complete": point.instance_complete,
            "destination_ids": [d["id"] for d in stored], "operation_id": point.operation_id,
            "created_at": point.created_at})  # fmt: skip
        if "database" in self.categories and first["objects"].get("database"):
            from sonara.services import hooks

            hooks.emit(db, "backup.completed", {
                "backup_id": str(point.id), "kind": "scheduled" if self.job.origin == "schedule" else "manual",
                "filename": download_name(point), "size_bytes": int(first["objects"]["database"]["size"])})  # fmt: skip
        self._publish_point(point)
        subject = _alert_subject(policy_id)
        from sonara.services.vault import policies

        floor = policies.notify_floor(policy)  # the policy's notify.min_severity
        if status == "complete":
            from sonara.services.vault import alerts

            alerts.resolve(db, "backup_failed", subject)
            if policy is not None:  # information: only sent when the policy notifies from "info"
                copies = f"{len(stored)} destination{'s' if len(stored) != 1 else ''}"
                events.notify_admins(db, "Backup completed", f"{policy_name}: a complete recovery point on {copies}.",
                                     severity="info", data={"point_id": point.id, "policy_id": policy_id,
                                                            "event": "vault.backup_completed"},
                                     group_key=f"vault-backup-completed-{policy_id}", floor=floor)  # fmt: skip
        else:
            events.notify_admins(db, "Backup partly stored", f"{policy_name or 'A one-off backup'}: "
                                 f"{'; '.join(reasons) or 'some parts are missing'}.", severity="warning",
                                 data={"point_id": point.id, "policy_id": policy_id, "event": "vault.backup_completed"},
                                 group_key=f"vault-backup-partial-{policy_id or 'one-off'}", floor=floor)  # fmt: skip
        if policy is not None:
            _update_state(
                policy,
                last_run_at=utcnow().isoformat(),
                last_success_at=utcnow().isoformat(),
                last_status=status,
                last_point_id=str(point.id),
                consecutive_failures=0,
                last_error=None,
            )
        db.flush()
        if status == "complete" and policy is not None:
            self._retention(policy.id)
        return {"point_id": str(point.id), "status": status, "assets": counts["assets"],
                "bytes_new": counts["bytes_new"], "stored_copies": len(stored), "kind": point.kind}  # fmt: skip

    def _retention(self, policy_id: uuid.UUID) -> None:
        from sonara.services.vault import retention

        try:
            with self.db.begin_nested():
                retention.apply_after_backup(self.db, policy_id)
        except NotImplementedError:
            pass
        except Exception:
            logger.warning(
                "retention after a backup failed", extra={"policy_id": str(policy_id)}, exc_info=True
            )

    def _publish_point(self, point: VaultRecoveryPoint) -> None:
        publish_point(self.db, point)

    # failures ------------------------------------------------------------------------------------------------------
    def attempt_failed(self, message: str) -> None:
        """A try failed and the job will try again: say so (``will_retry``), touch nothing else."""
        self.db.rollback()
        policy_id, policy_name = self._policy_info()
        events.emit(self.db, "vault.backup_failed", {
            "job_id": self.job.id, "policy_id": policy_id, "policy_name": policy_name,
            "kind": self.state.get("kind") or self.params.get("kind"), "error": message,
            "attempts": self.job.attempts, "will_retry": True, "origin": self.job.origin})  # fmt: skip
        self.db.commit()

    def end_failed(self, message: str, *, cancelled: bool = False) -> None:
        """The run is over without a point: the point (if it was created) and its unfinished copies are failed;
        earlier points are untouched. Failures (not cancellations) are announced, alerted and counted."""
        db = self.db
        db.rollback()
        message = events.scrub(message)[:1000]
        point = self.point
        if point is not None and point.status == "creating":
            point.status, point.error, point.completed_at = "failed", message, utcnow()
            db.execute(update(VaultPointCopy).where(VaultPointCopy.point_id == point.id,
                                                    VaultPointCopy.state == "uploading")
                       .values(state="failed", error=message))  # fmt: skip
            self._publish_point(point)
        if not cancelled:
            _run_failed(db, self.policy, self.job, kind=self.state.get("kind") or self.params.get("kind"),
                        message=message)  # fmt: skip
        db.commit()


class _Budget(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Target:
    def __init__(self, destination: VaultDestination, store: Any, encryption: repository.Encryption) -> None:
        self.destination, self.store, self.encryption = destination, store, encryption


def _object_info(row: VaultObject) -> dict[str, Any]:
    return {"object": row.name, "sha256": row.plaintext_sha256.hex(), "size": row.plaintext_size,
            "stored_size": row.stored_size, "stored_sha256": row.stored_sha256.hex() if row.stored_sha256 else None}  # fmt: skip


SECRET_KEY_PATH = "config/secret.key"  # noqa: S105 - a path in the files list, not a secret


def _secret_key_entry(info: dict[str, Any]) -> dict[str, Any]:
    """The files-list entry of a stored secret key (a data-dir file; restores write it to the config folder)."""
    return {"op": "add", "t": "file", "c": "secret_key", "id": None, "path": SECRET_KEY_PATH,
            "size": info["size"], "sha256": info["sha256"], "obj": info["object"],
            "stored_size": info.get("stored_size"), "stored_sha256": info.get("stored_sha256"), "state": "stored",
            "backed_up_at": utcnow().isoformat()}  # fmt: skip


def _lines(path: Path) -> Any:
    with open(path, "rb") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


_ORDER = {"not_configured": 0, "excluded": 1, "complete": 2, "partial": 3}


def _merge_coverage(copies: list[dict[str, Any]]) -> dict[str, Any]:
    """The point's coverage: per category, the worst state among its stored copies."""
    merged: dict[str, Any] = json.loads(json.dumps(copies[0], default=str))
    for other in copies[1:]:
        for key, value in (other.get("categories") or {}).items():
            current = merged["categories"].get(key) or {"state": "not_configured"}
            if _ORDER.get(str(value.get("state")), 0) > _ORDER.get(str(current.get("state")), 0):
                merged["categories"][key] = value
    return merged


def _reasons(coverage: dict[str, Any], destinations: list[dict[str, Any]]) -> list[str]:
    labels = {"missing_at_capture": "files vanished after the snapshot",
              "changed_at_capture": "files changed after the snapshot",
              "skipped_budget": "a limit skipped media", "roots_excluded": "libraries left out",
              "snapshot_failed": "the configuration snapshot failed"}  # fmt: skip
    found: list[str] = []
    for key, value in (coverage.get("categories") or {}).items():
        if value.get("state") == "partial":
            details = ", ".join(labels.get(r, r) for r in value.get("reasons") or [])
            found.append(f"{registry.CATEGORIES[key].label}: {details or 'incomplete'}")
    failed = [d for d in destinations if d["stage"] != "done"]
    if failed:
        found.append(f"{len(failed)} of {len(destinations)} destinations failed")
    return found


def _instance_complete(coverage: dict[str, Any]) -> bool:
    cats = coverage.get("categories") or {}
    needed = ("database", "configuration", "artwork", "audio", "videos", "originals")
    if any((cats.get(k) or {}).get("state") != "complete" for k in needed):
        return False
    secret = cats.get("secret_key") or {}
    return secret.get("state") == "complete" or secret.get("reason") == "from_environment"


def _alert_subject(policy_id: uuid.UUID | None) -> tuple[str, str]:
    return ("policy", str(policy_id)) if policy_id else ("backup", "one-off")


def _update_state(policy: VaultPolicy, **changes: Any) -> None:
    policy.state = {**(policy.state or {}), **changes}


def _count_failed_run(policy: VaultPolicy | None, message: str) -> int:
    """A failed run of the policy in its ``state`` (``last_status`` failed, ``consecutive_failures`` + 1; a
    successful run sets it back to 0). Returns how many runs in a row failed (1 without a policy)."""
    if policy is None:
        return 1
    failures = int((policy.state or {}).get("consecutive_failures") or 0) + 1
    now = utcnow().isoformat()
    _update_state(policy, last_run_at=now, last_failure_at=now, last_status="failed", last_error=message,
                  consecutive_failures=failures)  # fmt: skip
    return failures


def _announce_failure(db: Session, policy: VaultPolicy | None, *, alert: str, body: str, failures: int,
                      job_id: uuid.UUID | None = None, title: str = "Backup failed") -> bool:  # fmt: skip
    """A failed run: the ``backup_failed`` alert at once (Protection Health shows it from the first failure; critical
    from the second in a row), and a notification to the people who manage backups once the policy's
    ``failure.notify_after``-th run in a row failed and not below its ``notify.min_severity`` (critical ones always
    go). One-off backups notify at their first failure. Returns whether people were notified."""
    from sonara.services.vault import alerts, policies

    policy_id, name = (policy.id, policy.name) if policy is not None else (None, None)
    severity = "critical" if failures >= 2 else "warning"
    details: dict[str, Any] = {"policy_id": policy_id, "consecutive_failures": failures}
    if job_id is not None:
        details["job_id"] = job_id
    alerts.open_alert(
        db, "backup_failed", _alert_subject(policy_id), alert, severity=severity, details=details
    )
    if policy is not None and failures < policies.failure_settings(policy)["notify_after"]:
        return False
    sent = events.notify_admins(db, title, f"{name or 'A one-off backup'}: {body}", severity=severity,
                                data={"job_id": job_id, "policy_id": policy_id, "event": "vault.backup_failed",
                                      "consecutive_failures": failures},
                                group_key=f"vault-backup-failed-{policy_id or 'one-off'}",
                                floor=policies.notify_floor(policy))  # fmt: skip
    return sent > 0


def _run_failed(
    db: Session, policy: VaultPolicy | None, job: VaultJob, *, kind: str | None, message: str
) -> None:
    """A backup job ended without a point (not cancelled): counted in the policy's state, ``vault.backup_failed``
    (no retry) and :func:`_announce_failure`."""
    failures = _count_failed_run(policy, message)
    events.emit(db, "vault.backup_failed", {
        "job_id": job.id, "policy_id": policy.id if policy else None, "policy_name": policy.name if policy else None,
        "kind": kind, "error": message, "attempts": job.attempts, "will_retry": False, "origin": job.origin})  # fmt: skip
    name = policy.name if policy is not None else "A one-off backup"
    _announce_failure(
        db, policy, alert=f"{name} failed: {message}", body=message, failures=failures, job_id=job.id
    )


def lost_run(db: Session, job: VaultJob, message: str) -> None:
    """A backup job :func:`jobs.reconcile` failed (its worker stopped with no tries left): its point fails like an
    abandoned one and the run counts and is announced as a failed run of its policy."""
    message = events.scrub(message)[:1000]
    _abandon(db, job.id, message)
    policy = db.get(VaultPolicy, job.policy_id) if job.policy_id else None
    _run_failed(db, policy, job, kind=(job.params or {}).get("kind"), message=message)


def publish_point(db: Session, point: VaultRecoveryPoint) -> None:
    """Realtime ``vault.point`` (registry payload keys) after commit."""
    events.publish(db, "vault.point", {"point_id": point.id, "status": point.status,
                                       "verification": point.verification, "policy_id": point.policy_id})  # fmt: skip


def download_name(point: VaultRecoveryPoint) -> str:
    """The file name a point's database archive is downloaded as (``/admin/backups/{id}/download``)."""
    created = point.created_at or utcnow()
    return f"sonara-backup-{created.astimezone(UTC):%Y%m%d-%H%M%S}-{point.id.hex[:6]}.tar.gz"


jobs.register("backup", _handle)


# --- scheduled policies -------------------------------------------------------------------------------------------


def run_policy(db: Session, policy_id: uuid.UUID, *, origin: str = "schedule",
               actor_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Run a policy now (the ``vault.policy`` scheduled task, ``POST /vault/backups`` with a policy): a backup job
    of the policy's type, categories and destinations. A run that overlaps the policy's active job (or another
    process starting it right now: per-policy advisory lock) is skipped and counted in ``policies.state``."""
    import zlib

    from sqlalchemy import text

    policy = db.get(VaultPolicy, policy_id)
    if policy is None:
        return {"skipped": "missing"}
    if not policy.enabled and origin == "schedule":
        return {"skipped": "disabled"}
    locked = db.execute(text("SELECT pg_try_advisory_xact_lock(:c, :k)"),
                        {"c": jobs.LOCK_CLASS, "k": zlib.crc32(f"policy:{policy.id}".encode()) & 0x7FFFFFFF}).scalar()  # fmt: skip
    active = jobs.active(db, f"backup:{policy.id}")
    if not locked or active is not None:
        state = policy.state or {}
        _update_state(policy, skipped=int(state.get("skipped") or 0) + 1, last_skipped_at=utcnow().isoformat(),
                      last_skip_reason="overlap")  # fmt: skip
        db.flush()
        return {"skipped": "overlap", "job_id": str(active.id) if active is not None else None}
    job = create_point(db, policy_id=policy.id, kind=policy.backup_type, categories=list(policy.categories or []),
                       destination_ids=list(policy.destination_ids or []), origin=origin, actor_id=actor_id)  # fmt: skip
    _update_state(policy, last_queued_at=utcnow().isoformat(), last_job_id=str(job.id))
    db.flush()
    return {"job_id": str(job.id)}


def _scheduled(db: Session, policy_id: uuid.UUID) -> dict[str, Any]:
    """The scheduled run: a policy that can't start (a destination turned off, nothing to back up) is recorded as
    a failed run, alerted and announced like one (:func:`_announce_failure`) instead of raising in the scheduler."""
    try:
        with db.begin_nested():
            return run_policy(db, policy_id)
    except SonaraError as exc:
        policy = db.get(VaultPolicy, policy_id)
        if policy is None:
            return {"skipped": "missing"}
        message = events.scrub(exc.message)[:1000]
        failures = _count_failed_run(policy, message)
        _announce_failure(db, policy, alert=f"{policy.name} couldn't start: {message}", body=message,
                          failures=failures, title="Backup couldn't start")  # fmt: skip
        db.flush()
        return {"failed": exc.message}


jobs.register_policy_runner(_scheduled)


# --- housekeeping -------------------------------------------------------------------------------------------------


def fail_abandoned_points(db: Session) -> dict[str, Any]:
    """Maintenance step ``engine.abandoned_points``: points still ``creating`` whose job ended or no longer exists
    (a worker that died for good) become ``failed``; their unfinished copies too. Earlier points are untouched."""
    active = select(VaultJob.id).where(VaultJob.status.in_(registry.JOB_ACTIVE))
    rows = list(db.scalars(select(VaultRecoveryPoint).where(VaultRecoveryPoint.status == "creating",
                                                            VaultRecoveryPoint.id.not_in(active))))  # fmt: skip
    for point in rows:
        point.status, point.completed_at = "failed", utcnow()
        point.error = point.error or "The backup stopped before it finished."
        db.execute(update(VaultPointCopy).where(VaultPointCopy.point_id == point.id,
                                                VaultPointCopy.state == "uploading")
                   .values(state="failed", error="The backup stopped before it finished."))  # fmt: skip
    db.flush()
    return {"failed": len(rows)}


def _register_maintenance() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("engine.abandoned_points", fail_abandoned_points, order=150)


_register_maintenance()
