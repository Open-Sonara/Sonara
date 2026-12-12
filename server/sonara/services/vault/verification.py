"""Recovery point verification (owner: recovery builder, decisions §11, spec §55.17): ``verify`` jobs at the levels of
``VERIFICATION_LEVELS`` (quick listing, sampled or full reads with SHA-256), ``vault_verifications`` rows, point
verification states and the chain of incremental points.

**Levels are cumulative** (each does everything the ones before it do, for every object the point names: its
database archive, configuration snapshot, files list, catalog and every stored file entry):

* ``manifest`` — the manifest decrypts, parses, names only ``objects/…`` and its own lists, and matches the SHA-256
  recorded for the copy; the files list decrypts and every entry is valid;
* ``existence`` / ``size`` — every object is there (HEAD or stat) with its stored size;
* ``checksum`` — the stored bytes' SHA-256: the provider's full-object checksum when it keeps one, else the bytes are
  read and hashed (inside the ``restores`` transfer kind and the policy's download budget);
* ``decrypt`` — every object is decrypted (age authenticates every chunk), gunzipped when stored compressed
  (``….gz``), and the plaintext's SHA-256 and size match;
* ``database`` — the database archive is validated (``recovery_reader.check_database_archive``: members, revision,
  per-member SHA-256 when recorded, CSV row counts) and the configuration snapshot parses;
* ``chain`` — every point this one depends on (``parent_id``/``base_id``) is known, complete, not failed and its
  manifest is readable on the destination;
* ``sample_restore`` — up to 5 files are restored into ``vault/drills/<job id>/`` and checked, then removed.

``full_restore`` comes only from full-scope restore tests (``restore_tests``).

**Results**: one ``vault_verifications`` row per copy (destination) with a bounded failure list; objects' ``state``
(``missing``, ``damaged``), ``verified_at`` and ``verify_ok`` (content levels only); the copy's ``verified_at`` /
``verify_level``; the point's ``verification`` = the strongest level passed since the last failure (``failed`` when
a failure is newer than every pass) and ``verified_at`` = the latest pass. "Overdue" is computed (:func:`overdue`),
never stored. A missing or damaged object marks every point on the destination whose manifest or files list names it
``partial`` (with the reason), opens ``verification_failed`` and emits ``vault.verification_failed``; a pass emits
``vault.verification_completed``.

**Periodic verification** (maintenance step ``verification.schedule``): per enabled policy with
``verification.every_days``: a sampled check of each of its destinations (``sample_percent`` of the objects, least
recently verified first, decrypted), a ``size`` check of its newest point, and every ``full_every_days`` a full
(``sample_restore``) check of its newest point. Nothing downloads every object on every run.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import math
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    VaultDestination,
    VaultJob,
    VaultObject,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultVerification,
)
from sonara.services.vault import alerts, crypto, events, jobs, registry
from sonara.services.vault import recovery_reader as reader
from sonara.services.vault.repository import Encryption, RepositoryError, compressed, read_stream
from sonara.services.vault.store import (
    ObjectMissing,
    QuotaReached,
    StoreError,
    StoreUnavailable,
    TransferBlocked,
    VaultStore,
)

logger = logging.getLogger("sonara.vault.verification")

LEVELS: tuple[str, ...] = tuple(registry.VERIFICATION_LEVELS)
REQUESTABLE = tuple(level for level in LEVELS if level != "full_restore")
OBJECT_LEVELS = ("manifest", "existence", "size", "checksum", "decrypt")
STATE_FOR_LEVEL = {"manifest": "uploaded", "existence": "uploaded", "size": "uploaded",
                   "checksum": "integrity_verified", "decrypt": "integrity_verified", "database": "integrity_verified",
                   "chain": "integrity_verified", "sample_restore": "sample_restore_passed",
                   "full_restore": "full_restore_tested"}  # fmt: skip
STATE_ORDER = ("none", "uploaded", "integrity_verified", "sample_restore_passed", "full_restore_tested")
MAX_FAILURES = 100
SAMPLE_RESTORE_FILES = 5
SAMPLE_MAX_OBJECTS = 5000
CHECKPOINT_EVERY = 200
CHECKPOINT_EVERY_S = 60.0
USABLE_COPY_STATES = ("stored", "verified")
OVERDUE_GRACE = timedelta(
    days=2
)  # the daily pass starts a check when one is due; alert only when it didn't happen

__all__ = [
    "LEVELS",
    "REQUESTABLE",
    "chain_valid",
    "level_rank",
    "overdue",
    "record_result",
    "refresh_state",
    "start",
    "start_sample",
]


def level_rank(level: str) -> int:
    return LEVELS.index(level)


def _at_least(level: str, wanted: str) -> bool:
    return level_rank(level) >= level_rank(wanted)


# --- starting -----------------------------------------------------------------------------------------------------


def start(
    db: Session,
    *,
    point_id: uuid.UUID,
    level: str,
    origin: str,
    actor_id: uuid.UUID | None,
    destination_id: uuid.UUID | None = None,
) -> VaultJob:
    """Queue a ``verify`` job for a point at ``level`` (``VERIFICATION_LEVELS``); an active verification of the same
    point and level is returned instead of a second one."""
    if level not in REQUESTABLE:
        raise BadRequest("Unknown verification level (full restores are tested with restore tests).",
                         details={"levels": list(REQUESTABLE)})  # fmt: skip
    point = db.get(VaultRecoveryPoint, point_id)
    if point is None:
        raise NotFound("Recovery point not found.")
    if point.status not in ("complete", "partial"):
        raise Conflict("Only stored recovery points can be verified.", details={"reason": "point_not_stored"})
    copies = db.scalar(select(func.count()).select_from(VaultPointCopy).where(
        VaultPointCopy.point_id == point_id, VaultPointCopy.state.in_(USABLE_COPY_STATES),
        *([VaultPointCopy.destination_id == destination_id] if destination_id else []),
    ))  # fmt: skip
    if not copies:
        raise Conflict("The recovery point has no stored copy to verify.", details={"reason": "no_copy"})
    params: dict[str, Any] = {"level": level}
    key = f"verify:{point_id}:{level}"
    if destination_id is not None:
        params["destination_id"] = str(destination_id)
        key += f":{destination_id}"
    return jobs.create(db, "verify", job_key=key, origin=origin, actor_id=actor_id, params=params,
                       point_id=point_id, policy_id=point.policy_id, destination_id=destination_id)  # fmt: skip


def start_sample(
    db: Session, destination_id: uuid.UUID, *, percent: float, policy_id: uuid.UUID | None = None,
    origin: str = "schedule",
) -> VaultJob:  # fmt: skip
    """Queue a sampled check of a destination's objects: ``percent`` of them (at least one, at most
    :data:`SAMPLE_MAX_OBJECTS`), least recently verified first, decrypted and hashed."""
    percent = max(0.01, min(100.0, float(percent)))
    return jobs.create(db, "verify", job_key=f"verify:sample:{destination_id}", origin=origin,
                       params={"mode": "sample", "percent": percent}, destination_id=destination_id,
                       policy_id=policy_id)  # fmt: skip


# --- chains -------------------------------------------------------------------------------------------------------


def _ancestors(db: Session, point: VaultRecoveryPoint) -> tuple[list[VaultRecoveryPoint], str | None]:
    """The points ``point`` depends on (parent chain and base), and why the chain is broken (None: intact)."""
    found: list[VaultRecoveryPoint] = []
    seen = {point.id}
    current = point
    while current.parent_id is not None:
        if current.parent_id in seen or len(found) >= reader.MAX_CHAIN:
            return found, "The chain of recovery points loops or is too long."
        parent = db.get(VaultRecoveryPoint, current.parent_id)
        if parent is None:
            return found, "A recovery point this one depends on is gone."
        seen.add(parent.id)
        found.append(parent)
        current = parent
    if point.base_id is not None and point.base_id not in seen:
        base = db.get(VaultRecoveryPoint, point.base_id)
        if base is None:
            return found, "The full backup this point is based on is gone."
        found.append(base)
    return found, None


def chain_valid(db: Session, point_id: uuid.UUID) -> bool:
    """Whether the point and every point it depends on (``parent_id``/``base_id``) are complete and not damaged."""
    point = db.get(VaultRecoveryPoint, point_id)
    if point is None:
        return False
    ancestors, broken = _ancestors(db, point)
    if broken is not None:
        return False
    return all(p.status == "complete" and p.verification != "failed" for p in [point, *ancestors])


# --- point states -------------------------------------------------------------------------------------------------


def refresh_state(db: Session, point: VaultRecoveryPoint) -> str:
    """Recompute the point's ``verification`` and ``verified_at`` from its verification rows: the strongest level
    passed since the last failure (``failed`` when the latest finished result is a failure at a level no later pass
    covers); ``uploaded`` when nothing ran yet and a copy is stored. Returns the state."""
    rows = db.execute(select(VaultVerification.level, VaultVerification.status, VaultVerification.finished_at)
                      .where(VaultVerification.point_id == point.id,
                             VaultVerification.status.in_(("passed", "failed")),
                             VaultVerification.finished_at.is_not(None))
                      .order_by(VaultVerification.finished_at)).all()  # fmt: skip
    last_failure = max((r.finished_at for r in rows if r.status == "failed"), default=None)
    passes = [
        r for r in rows if r.status == "passed" and (last_failure is None or r.finished_at > last_failure)
    ]
    state = "none"
    if last_failure is not None and not passes:
        state = "failed"
    for row in passes:
        candidate = STATE_FOR_LEVEL.get(row.level, "uploaded")
        if STATE_ORDER.index(candidate) > STATE_ORDER.index(state if state in STATE_ORDER else "none"):
            state = candidate
    if state == "none":
        stored = db.scalar(select(func.count()).select_from(VaultPointCopy).where(
            VaultPointCopy.point_id == point.id, VaultPointCopy.state.in_(USABLE_COPY_STATES)))  # fmt: skip
        state = "uploaded" if stored else "none"
    point.verification = state
    if passes:
        point.verified_at = max(r.finished_at for r in passes)
    tested = [
        r.finished_at for r in rows if r.status == "passed" and r.level in ("sample_restore", "full_restore")
    ]
    if tested:
        point.restore_tested_at = max(
            [*tested, *([point.restore_tested_at] if point.restore_tested_at else [])]
        )
    db.flush()
    events.publish(db, "vault.point", {"point_id": point.id, "status": point.status,
                                       "verification": point.verification, "policy_id": point.policy_id})  # fmt: skip
    return state


def overdue(db: Session, point: VaultRecoveryPoint, *, now: datetime | None = None) -> bool:
    """Whether the point's latest passing verification is older than its policy's ``verification.every_days``
    (False when the policy sets no interval)."""
    policy = db.get(VaultPolicy, point.policy_id) if point.policy_id else None
    every = _every_days(policy)
    if every is None:
        return False
    if point.verified_at is None:
        return True
    return point.verified_at < (now or utcnow()) - timedelta(days=every)


def _every_days(policy: VaultPolicy | None) -> float | None:
    value = (policy.verification or {}).get("every_days") if policy is not None else None
    return (
        float(value) if isinstance(value, int | float) and not isinstance(value, bool) and value > 0 else None
    )


def record_result(
    db: Session,
    point: VaultRecoveryPoint,
    *,
    level: str,
    passed: bool,
    destination_id: uuid.UUID | None,
    checked: int,
    failed: int,
    details: dict[str, Any] | None = None,
    job_id: uuid.UUID | None = None,
    started_at: datetime | None = None,
) -> VaultVerification:
    """Record a finished verification (restore tests record ``sample_restore``/``full_restore`` here) and refresh
    the point's state."""
    now = utcnow()
    row = VaultVerification(point_id=point.id, destination_id=destination_id, level=level,
                            status="passed" if passed else "failed", checked=checked, failed=failed,
                            details=events.clean(details or {}), job_id=job_id, started_at=started_at or now,
                            finished_at=now)  # fmt: skip
    db.add(row)
    db.flush()
    refresh_state(db, point)
    return row


# --- checking one object ------------------------------------------------------------------------------------------


@dataclass
class Target:
    """One object a point names, with what is known about it."""

    name: str
    what: str  # database | config | files | catalog | audio | video | artwork | file
    sha256: bytes | None
    size: int | None
    stored_size: int | None
    stored_sha256: bytes | None


@dataclass
class Outcome:
    checked: int = 0
    failed: int = 0
    skipped: int = 0
    failures: list[dict[str, Any]] = field(default_factory=list)
    bad_names: set[str] = field(default_factory=set)
    downloaded: int = 0

    def fail(self, what: str, problem: str, name: str | None = None, *, damage: bool = True) -> None:
        self.failed += 1
        if len(self.failures) < MAX_FAILURES:
            self.failures.append({"part": what, "problem": problem})
        if name is not None and damage:
            self.bad_names.add(name)


class _Null:
    def write(self, data: bytes, /) -> int:
        return len(data)


def _stored_digest(store: VaultStore, name: str) -> tuple[bytes, int]:
    digest, size = hashlib.sha256(), 0
    with store.open(name) as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
            size += len(chunk)
    return digest.digest(), size


def _expect(db: Session, destination: VaultDestination, target: Target, encrypted: bool) -> Target:
    """Fill what the manifest didn't record from the object's row."""
    if target.stored_size is not None and target.stored_sha256 is not None:
        return target
    row = db.scalar(select(VaultObject).where(VaultObject.destination_id == destination.id,
                                              VaultObject.name == target.name))  # fmt: skip
    stored_size = target.stored_size if target.stored_size is not None else (row.stored_size if row else None)
    stored_sha = target.stored_sha256 or (row.stored_sha256 if row else None)
    if not encrypted and not compressed(target.name):  # the stored bytes are the plaintext
        stored_size = stored_size if stored_size is not None else target.size
        stored_sha = stored_sha or target.sha256
    return Target(target.name, target.what, target.sha256, target.size, stored_size, stored_sha)


class _Budget:
    """Download budget checks for verification reads (the policies builder's ``budgets``; skipped when absent)."""

    def __init__(self, db: Session, policy_id: uuid.UUID | None, destination: VaultDestination) -> None:
        self.db, self.policy_id, self.destination = db, policy_id, destination

    def before(self, size: int | None) -> None:
        if self.destination.kind == "builtin":
            return
        from sonara.services.vault import budgets

        try:
            reason = budgets.check_object(self.db, policy_id=self.policy_id, destination_id=self.destination.id,
                                          size=int(size or 0), direction="download")  # fmt: skip
        except NotImplementedError:
            return
        if reason:
            raise QuotaReached(reason) if reason == "quota_reached" else TransferBlocked(reason)

    def after(self, size: int) -> None:
        if self.destination.kind == "builtin" or not size:
            return
        from sonara.services.vault import budgets

        with contextlib.suppress(NotImplementedError):
            budgets.record_transfer(self.db, policy_id=self.policy_id, destination_id=self.destination.id,
                                    downloaded=size, requests=1)  # fmt: skip


class OfflineBudget(_Budget):
    """No budgets: the command line reads a repository directly, without the database."""

    def __init__(self) -> None:
        pass

    def before(self, size: int | None) -> None:
        return None

    def after(self, size: int) -> None:
        return None


def check_object(
    store: VaultStore, target: Target, level: str, encryption: Encryption, outcome: Outcome, budget: _Budget
) -> bool | None:
    """Check one object at ``level`` (``existence`` … ``decrypt``). True: fine; False: missing or damaged (recorded
    in ``outcome``); None: not checkable at that level (no recorded checksum), counted as skipped."""
    outcome.checked += 1
    try:
        head = store.head(target.name)
    except StoreUnavailable:
        raise
    except StoreError:
        outcome.fail(target.what, "can't be read", target.name)
        return False
    if head is None:
        outcome.fail(target.what, "missing", target.name)
        return False
    if level in ("manifest", "existence"):
        return True
    if target.stored_size is not None and head.size != target.stored_size:
        outcome.fail(target.what, "wrong size", target.name)
        return False
    if level == "size":
        return True
    if level == "checksum":
        if target.stored_sha256 is None:
            outcome.skipped += 1
            return None
        if store.capabilities.provider_sha256 and head.sha256 is not None and not store.capabilities.local:
            ok = crypto.constant_time_equal(head.sha256, target.stored_sha256)
        else:
            budget.before(head.size)
            digest, size = _stored_digest(store, target.name)
            outcome.downloaded += size
            budget.after(size)
            ok = crypto.constant_time_equal(digest, target.stored_sha256)
        if not ok:
            outcome.fail(target.what, "checksum doesn't match", target.name)
        return ok
    # decrypt (and every stronger level)
    budget.before(head.size)
    try:
        with store.open(target.name) as handle:  # decrypted, and gunzipped when stored compressed
            result = read_stream(handle, _Null(), encryption, compressed_object=compressed(target.name),
                                 limit=target.size)  # fmt: skip
    except crypto.DecryptFailed:
        outcome.fail(target.what, "doesn't decrypt (wrong key, or damaged or altered data)", target.name)
        return False
    except ObjectMissing:
        outcome.fail(target.what, "missing", target.name)
        return False
    outcome.downloaded += result.stored_size
    budget.after(result.stored_size)
    if target.sha256 is not None and not crypto.constant_time_equal(result.plaintext_sha256, target.sha256):
        outcome.fail(target.what, "content doesn't match its checksum", target.name)
        return False
    if target.size is not None and result.plaintext_size != target.size:
        outcome.fail(target.what, "content doesn't have its recorded size", target.name)
        return False
    if target.stored_sha256 is not None and not crypto.constant_time_equal(result.stored_sha256,
                                                                           target.stored_sha256):  # fmt: skip
        outcome.fail(target.what, "stored bytes don't match their checksum", target.name)
        return False
    return True


# --- object state -------------------------------------------------------------------------------------------------


def _mark_objects(db: Session, destination_id: uuid.UUID, ok: list[str], bad: dict[str, str]) -> None:
    now = utcnow()
    for start_at in range(0, len(ok), 500):
        db.execute(update(VaultObject).where(VaultObject.destination_id == destination_id,
                                             VaultObject.name.in_(ok[start_at:start_at + 500]))
                   .values(verified_at=now, verify_ok=True, state="present", last_seen_at=now))  # fmt: skip
    for name, state in bad.items():
        db.execute(update(VaultObject).where(VaultObject.destination_id == destination_id, VaultObject.name == name)
                   .values(verified_at=now, verify_ok=False, state=state))  # fmt: skip
    db.flush()


def _points_referencing(
    db: Session, store: VaultStore, destination: VaultDestination, encryption: Encryption, names: set[str],
    work: Path,
) -> set[uuid.UUID]:  # fmt: skip
    """Points with a copy on ``destination`` whose manifest or files list names one of ``names`` (read from the
    repository: the database doesn't index which point holds which file)."""
    found: set[uuid.UUID] = set()
    if not names:
        return found
    point_ids = list(db.scalars(select(VaultPointCopy.point_id).where(
        VaultPointCopy.destination_id == destination.id, VaultPointCopy.state.in_((*USABLE_COPY_STATES, "failed")))))  # fmt: skip
    for point_id in point_ids:
        try:
            info = reader.read_point(store, point_id, encryption)
        except (RepositoryError, crypto.CryptoError, StoreError):
            continue
        if any(ref.object in names for _, ref in info.parts()):
            found.add(point_id)
            continue
        try:
            if any(entry.obj in names for entry in reader.iter_entries(store, info, encryption, work)):
                found.add(point_id)
        except (RepositoryError, crypto.CryptoError, StoreError):
            continue
    return found


def _damage_points(db: Session, point_ids: set[uuid.UUID], reason: str) -> None:
    for point_id in point_ids:
        point = db.get(VaultRecoveryPoint, point_id)
        if point is None:
            continue
        if point.status == "complete":
            point.status = "partial"
        point.error = reason[:2000]
        db.flush()
        events.publish(db, "vault.point", {"point_id": point.id, "status": point.status,
                                           "verification": point.verification, "policy_id": point.policy_id})  # fmt: skip


def _policy_name(db: Session, policy_id: uuid.UUID | None) -> str | None:
    policy = db.get(VaultPolicy, policy_id) if policy_id else None
    return policy.name if policy is not None else None


def _report(
    db: Session, *, point: VaultRecoveryPoint, destination: VaultDestination, level: str, passed: bool,
    checked: int, failed: int, job_id: uuid.UUID | None, message: str | None,
) -> None:  # fmt: skip
    """Events, alerts and notifications for a finished point verification."""
    payload: dict[str, Any] = {"job_id": job_id, "point_id": point.id, "policy_id": point.policy_id,
                               "policy_name": _policy_name(db, point.policy_id), "destination_id": destination.id,
                               "level": level, "checked": checked}  # fmt: skip
    subject = ("point", point.id)
    if passed:
        events.emit(db, "vault.verification_completed", payload)
        alerts.resolve(db, "verification_failed", subject)
        return
    events.emit(db, "vault.verification_failed", {**payload, "failed": failed, "error": message})
    _, opened = alerts.open_alert(db, "verification_failed", subject,
                                  f"A recovery point failed verification on “{destination.name}”: {message}",
                                  details={"point_id": str(point.id), "destination_id": str(destination.id),
                                           "level": level, "failed": failed})  # fmt: skip
    if opened:
        events.notify_admins(db, "Backup verification failed", message or "", severity="critical",
                             data={"point_id": point.id, "destination_id": destination.id, "level": level},
                             group_key=f"vault:verification:{point.id}")  # fmt: skip


# --- point verification -------------------------------------------------------------------------------------------


def _targets(info: reader.PointInfo, entries: Iterator[reader.FileEntry]) -> Iterator[Target]:
    for what, ref in info.parts():
        yield Target(ref.object, what, ref.sha256, ref.size, ref.stored_size, ref.stored_sha256)
    for entry in entries:
        if entry.restorable and entry.obj is not None:
            yield Target(entry.obj, entry.t, entry.sha256, entry.size, entry.stored_size, entry.stored_sha256)


def _verification_row(ctx: jobs.JobContext, point: VaultRecoveryPoint, destination: VaultDestination,
                      level: str) -> VaultVerification:  # fmt: skip
    rows = dict(ctx.progress.get("rows") or {})
    existing = rows.get(str(destination.id))
    row = ctx.db.get(VaultVerification, uuid.UUID(existing)) if existing else None
    if row is None:
        row = VaultVerification(point_id=point.id, destination_id=destination.id, level=level, status="running",
                                job_id=ctx.job.id, details={})  # fmt: skip
        ctx.db.add(row)
        ctx.db.flush()
        rows[str(destination.id)] = str(row.id)
        ctx.checkpoint(rows=rows)
    return row


def _store_failures(row: VaultVerification, outcome: Outcome) -> None:
    details = dict(row.details or {})
    failures = list(details.get("failures") or [])
    failures.extend(outcome.failures[: max(0, MAX_FAILURES - len(failures))])
    details["failures"] = failures
    details["skipped"] = int(details.get("skipped") or 0) + outcome.skipped
    row.details = details
    row.checked += outcome.checked
    row.failed += outcome.failed
    outcome.failures.clear()
    outcome.checked = outcome.failed = outcome.skipped = 0


def _verify_copy(ctx: jobs.JobContext, point: VaultRecoveryPoint, copy: VaultPointCopy,
                 destination: VaultDestination, level: str) -> VaultVerification:  # fmt: skip
    from sonara.services.vault import keys, paths
    from sonara.services.vault.store import open_store

    db = ctx.db
    row = _verification_row(ctx, point, destination, level)
    store = open_store(db, destination)
    outcome = Outcome()
    work = ctx.work_dir / "lists"
    work.mkdir(parents=True, exist_ok=True)
    try:
        encryption = keys.encryption_for(db, destination, reading=True)
    except keys.KeyUnavailable as exc:
        outcome.fail("key", str(exc), damage=False)
        _store_failures(row, outcome)
        return row
    budget = _Budget(db, point.policy_id, destination)
    cursor = dict(ctx.progress.get("cursor") or {})
    start_index = int(cursor.get("index") or 0) if cursor.get("destination") == str(destination.id) else 0
    # 1. the manifest (always): readable, valid, the bytes recorded for the copy
    try:
        info = reader.read_point(store, point.id, encryption)
    except crypto.DecryptFailed:
        outcome.fail("manifest", "doesn't decrypt (wrong key, or damaged or altered data)")
        _store_failures(row, outcome)
        return row
    except ObjectMissing:
        outcome.fail("manifest", "missing")
        _store_failures(row, outcome)
        return row
    except (RepositoryError, StoreError) as exc:
        if isinstance(exc, StoreUnavailable):
            raise
        outcome.fail("manifest", str(exc)[:200])
        _store_failures(row, outcome)
        return row
    if copy.manifest_sha256 is not None and info.manifest:
        try:
            plain = _manifest_plain(store, point.id, encryption)
        except (RepositoryError, crypto.CryptoError, StoreError):
            plain = None
        if plain is not None and not crypto.constant_time_equal(hashlib.sha256(plain).digest(),
                                                                copy.manifest_sha256):  # fmt: skip
            outcome.fail("manifest", "doesn't match the manifest recorded for this copy")
    # 2. the files list parses (manifest level) and every object at the requested object level
    object_level = level if level in OBJECT_LEVELS else "decrypt"
    ok_names: list[str] = []
    bad: dict[str, str] = {}
    earlier = set(cursor.get("damaged") or []) if start_index else set()
    last = time.monotonic()
    try:
        entries = reader.iter_entries(store, info, encryption, work)
        for index, target in enumerate(_targets(info, entries)):
            if index < start_index:
                continue
            if object_level == "manifest":
                outcome.checked += 1
                continue
            target = _expect(db, destination, target, encryption.encrypted)
            result = check_object(store, target, object_level, encryption, outcome, budget)
            if result is True and _at_least(object_level, "checksum"):
                ok_names.append(target.name)
            elif result is False:
                problem = outcome.failures[-1]["problem"] if outcome.failures else ""
                bad[target.name] = "missing" if problem == "missing" else "damaged"
            if (index + 1) % CHECKPOINT_EVERY == 0 or time.monotonic() - last > CHECKPOINT_EVERY_S:
                _mark_objects(db, destination.id, ok_names, bad)
                earlier |= set(bad) | outcome.bad_names
                ok_names.clear()
                bad.clear()
                _store_failures(row, outcome)
                ctx.checkpoint(cursor={"destination": str(destination.id), "index": index + 1,
                                       "damaged": sorted(earlier)[:1000]})  # fmt: skip
                last = time.monotonic()
    except (reader.Unsafe, RepositoryError, crypto.CryptoError) as exc:
        outcome.fail("files", str(exc)[:200] if isinstance(exc, RepositoryError) else
                     "the files list doesn't decrypt or doesn't match its checksum", damage=False)  # fmt: skip
    _mark_objects(db, destination.id, ok_names, bad)
    damaged = set(bad) | set(outcome.bad_names) | earlier
    # 3. database archive and configuration snapshot
    if _at_least(level, "database"):
        _check_database(info, store, encryption, outcome, ctx.work_dir)
    # 4. chain
    if _at_least(level, "chain"):
        ancestors, broken = _ancestors(db, point)
        if broken:
            outcome.fail("chain", broken, damage=False)
        for ancestor in ancestors:
            if ancestor.status != "complete" or ancestor.verification == "failed":
                outcome.fail("chain", "a point this one depends on is incomplete or failed verification",
                             damage=False)  # fmt: skip
            try:
                reader.read_point(store, ancestor.id, encryption)
            except (RepositoryError, crypto.CryptoError, StoreError):
                outcome.fail(
                    "chain", "a point this one depends on can't be read on this destination", damage=False
                )
    # 5. sample restore
    if level == "sample_restore":
        drill = paths.drill_dir(ctx.job.id)
        try:
            _sample_restore(store, info, encryption, outcome, work, drill)
        finally:
            paths.remove(drill)
    damaged |= outcome.bad_names
    _store_failures(row, outcome)
    if damaged:
        details = dict(row.details or {})
        details["damaged_objects"] = int(details.get("damaged_objects") or 0) + len(damaged)
        row.details = details
        reason = (
            f"{len(damaged)} stored object(s) are missing or damaged on “{destination.name}” (verification)."
        )
        _damage_points(db, {point.id} | _points_referencing(db, store, destination, encryption, damaged, work),
                       reason)  # fmt: skip
    return row


def _manifest_plain(store: VaultStore, point_id: uuid.UUID, encryption: Encryption) -> bytes:
    from sonara.services.vault.repository import _manifest_bytes

    for name in ([f"points/{point_id}.json.age"] if encryption.encrypted else []) + [
        f"points/{point_id}.json"
    ]:
        try:
            return _manifest_bytes(store, name, encryption)
        except ObjectMissing:
            continue
    raise ObjectMissing("The manifest isn't there.")


def _check_database(info: reader.PointInfo, store: VaultStore, encryption: Encryption, outcome: Outcome,
                    work_dir: Path) -> None:  # fmt: skip
    import json

    if info.database is not None:
        archive = work_dir / "database.tar.gz"
        try:
            reader.download_part(store, info.database, archive, encryption)
            result = reader.check_database_archive(archive, info.database)
            outcome.checked += 1
            for problem in result["failures"]:
                outcome.fail("database", str(problem)[:300], damage=False)
        except crypto.DecryptFailed:
            outcome.fail("database", "doesn't decrypt or doesn't match its checksum", info.database.object)
        except ObjectMissing:
            outcome.fail("database", "missing", info.database.object)
        finally:
            with contextlib.suppress(OSError):
                archive.unlink()
    if info.config is not None:
        snapshot = work_dir / "config.json"
        try:
            reader.download_part(store, info.config, snapshot, encryption)
            outcome.checked += 1
            with open(snapshot, "rb") as handle:
                if not isinstance(json.load(handle), dict):
                    outcome.fail("config", "isn't a configuration snapshot", damage=False)
        except crypto.DecryptFailed:
            outcome.fail("config", "doesn't decrypt or doesn't match its checksum", info.config.object)
        except ObjectMissing:
            outcome.fail("config", "missing", info.config.object)
        except ValueError:
            outcome.fail("config", "is unreadable", damage=False)
        finally:
            with contextlib.suppress(OSError):
                snapshot.unlink()


def _sample_restore(store: VaultStore, info: reader.PointInfo, encryption: Encryption, outcome: Outcome,
                    work: Path, drill: Path) -> int:  # fmt: skip
    """Restore up to :data:`SAMPLE_RESTORE_FILES` of the point's files into ``drill`` (audio first) and check them.
    Returns how many were restored."""
    picked: list[reader.FileEntry] = []
    for entry in reader.iter_entries(store, info, encryption, work):
        if entry.restorable:
            picked.append(entry)
            picked.sort(key=lambda e: (e.t != "audio", e.size))
            del picked[SAMPLE_RESTORE_FILES * 4 :]
    restored = 0
    for number, entry in enumerate(picked[:SAMPLE_RESTORE_FILES]):
        assert entry.obj is not None
        target = drill / f"sample-{number}"
        try:
            from sonara.services.vault.repository import get_object

            get_object(store, entry.obj, target, encryption, plaintext_sha256=entry.sha256,
                       plaintext_size=entry.size)  # fmt: skip
            restored += 1
            outcome.checked += 1
        except crypto.DecryptFailed:
            outcome.fail(entry.t, "restored file doesn't match its checksum", entry.obj)
        except ObjectMissing:
            outcome.fail(entry.t, "missing", entry.obj)
    return restored


def _finish_row(row: VaultVerification) -> bool:
    row.status = "passed" if row.failed == 0 else "failed"
    row.finished_at = utcnow()
    return row.status == "passed"


def _message(row: VaultVerification) -> str:
    failures = (row.details or {}).get("failures") or []
    if not failures:
        return "Verification failed."
    first = failures[0]
    more = f" (and {row.failed - 1} more)" if row.failed > 1 else ""
    return f"{first.get('part')}: {first.get('problem')}{more}."


def _run_point(ctx: jobs.JobContext) -> dict[str, Any]:
    db, job = ctx.db, ctx.job
    level = str(ctx.params.get("level") or "manifest")
    if level not in REQUESTABLE:
        ctx.fail("Unknown verification level.")
    point = db.get(VaultRecoveryPoint, job.point_id) if job.point_id else None
    if point is None:
        ctx.fail("The recovery point no longer exists.")
    wanted = ctx.params.get("destination_id")
    copies = [c for c in db.scalars(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id)
                                    .order_by(VaultPointCopy.created_at))
              if c.state in USABLE_COPY_STATES and (not wanted or str(c.destination_id) == wanted)]  # fmt: skip
    if not copies:
        ctx.fail("The recovery point has no stored copy to verify.")
    done: dict[str, Any] = dict(ctx.progress.get("done") or {})
    for copy in copies:
        if str(copy.destination_id) in done:
            continue
        destination = db.get(VaultDestination, copy.destination_id)
        if destination is None:
            continue
        ctx.checkpoint(step=f"verify {level}"[:32])
        row = _verify_copy(ctx, point, copy, destination, level)
        passed = _finish_row(row)
        if passed:
            copy.state, copy.verified_at, copy.verify_level, copy.error = (
                "verified",
                row.finished_at,
                level,
                None,
            )
        else:
            copy.state = "stored" if copy.state == "verified" else copy.state
            copy.error = _message(row)[:2000]
        db.flush()
        refresh_state(db, point)
        _report(db, point=point, destination=destination, level=level, passed=passed, checked=row.checked,
                failed=row.failed, job_id=job.id, message=None if passed else _message(row))  # fmt: skip
        done[str(copy.destination_id)] = {"status": row.status, "checked": row.checked, "failed": row.failed}
        ctx.checkpoint(done=done, cursor={})
    _evaluate_objectives(db, point.policy_id)
    failed = sum(1 for d in done.values() if d.get("status") == "failed")
    return {"level": level, "copies": len(done), "failed_copies": failed, "verification": point.verification}


# --- sampled verification -----------------------------------------------------------------------------------------


def _run_sample(ctx: jobs.JobContext) -> dict[str, Any]:
    from sonara.services.vault import keys
    from sonara.services.vault.store import open_store

    db, job = ctx.db, ctx.job
    destination = db.get(VaultDestination, job.destination_id) if job.destination_id else None
    if destination is None:
        ctx.fail("The destination no longer exists.")
    percent = float(ctx.params.get("percent") or 5)
    total = db.scalar(select(func.count()).select_from(VaultObject).where(
        VaultObject.destination_id == destination.id, VaultObject.state != "deleted")) or 0  # fmt: skip
    wanted = min(SAMPLE_MAX_OBJECTS, total, max(1, math.ceil(total * percent / 100))) if total else 0
    progress = ctx.progress
    sampled, failed = int(progress.get("sampled") or 0), int(progress.get("failed") or 0)
    started = datetime.fromisoformat(progress["since"]) if progress.get("since") else utcnow()
    if not progress.get("since"):
        ctx.checkpoint(since=started.isoformat(), step="sample")
    store = open_store(db, destination)
    try:
        encryption = keys.encryption_for(db, destination, reading=True)
        level = "decrypt"
    except keys.KeyUnavailable:
        encryption, level = Encryption(), "checksum"
    budget = _Budget(db, job.policy_id, destination)
    damaged_all: dict[str, str] = dict(progress.get("damaged") or {})
    while sampled < wanted:
        batch = list(db.scalars(select(VaultObject).where(
            VaultObject.destination_id == destination.id, VaultObject.state != "deleted",
            (VaultObject.verified_at.is_(None)) | (VaultObject.verified_at < started),
        ).order_by(VaultObject.verified_at.asc().nullsfirst(), VaultObject.created_at, VaultObject.id)
          .limit(min(CHECKPOINT_EVERY, wanted - sampled))))  # fmt: skip
        if not batch:
            break
        ok: list[str] = []
        bad: dict[str, str] = {}
        for row in batch:
            outcome = Outcome()
            target = Target(row.name, row.kind, row.plaintext_sha256, row.plaintext_size, row.stored_size,
                            row.stored_sha256 or (row.plaintext_sha256 if row.key_id is None else None))  # fmt: skip
            object_level = level if (row.key_id is None or encryption.encrypted) else "checksum"
            result = check_object(store, target, object_level, encryption if row.key_id else Encryption(), outcome,
                                  budget)  # fmt: skip
            sampled += 1
            if result is False:
                failed += 1
                problem = outcome.failures[-1]["problem"] if outcome.failures else ""
                bad[row.name] = "missing" if problem == "missing" else "damaged"
            else:
                ok.append(row.name)
        _mark_objects(db, destination.id, ok, bad)
        damaged_all.update(bad)
        ctx.checkpoint(sampled=sampled, failed=failed, damaged=dict(list(damaged_all.items())[:MAX_FAILURES]))
    if damaged_all:
        reason = f"{len(damaged_all)} stored object(s) are missing or damaged on “{destination.name}” (sampled check)."
        points = _points_referencing(
            db, store, destination, encryption, set(damaged_all), ctx.work_dir / "lists"
        )
        _damage_points(db, points, reason)
        for point_id in points:
            point = db.get(VaultRecoveryPoint, point_id)
            if point is None:
                continue
            record_result(db, point, level=level, passed=False, destination_id=destination.id, checked=sampled,
                          failed=len(damaged_all), job_id=job.id, started_at=started,
                          details={"sampled": True, "failures": [{"part": "objects", "problem": reason}]})  # fmt: skip
            _report(db, point=point, destination=destination, level=level, passed=False, checked=sampled,
                    failed=len(damaged_all), job_id=job.id, message=reason)  # fmt: skip
    return {"mode": "sample", "objects": total, "sampled": sampled, "failed": failed, "level": level}


def _run(ctx: jobs.JobContext) -> dict[str, Any]:
    if ctx.params.get("mode") == "sample":
        return _run_sample(ctx)
    return _run_point(ctx)


def _evaluate_objectives(db: Session, policy_id: uuid.UUID | None) -> None:
    if policy_id is None:
        return
    from sonara.services.vault import objectives

    try:
        objectives.evaluate(db, policy_id, record=True)
    except Exception:  # objectives are re-evaluated by maintenance; never fail a verification over them
        logger.warning("recovery objectives couldn't be evaluated after a verification", exc_info=True)


jobs.register("verify", _run)


# --- periodic verification ----------------------------------------------------------------------------------------


def _newest_point(db: Session, policy_id: uuid.UUID) -> VaultRecoveryPoint | None:
    return db.scalar(select(VaultRecoveryPoint).where(
        VaultRecoveryPoint.policy_id == policy_id, VaultRecoveryPoint.status.in_(("complete", "partial")),
        VaultRecoveryPoint.id.in_(select(VaultPointCopy.point_id).where(
            VaultPointCopy.state.in_(USABLE_COPY_STATES))),
    ).order_by(VaultRecoveryPoint.created_at.desc()).limit(1))  # fmt: skip


def _last_pass(db: Session, point_ids: Any, levels: tuple[str, ...]) -> datetime | None:
    return db.scalar(select(func.max(VaultVerification.finished_at)).where(
        VaultVerification.point_id.in_(point_ids), VaultVerification.status == "passed",
        VaultVerification.level.in_(levels)))  # fmt: skip


def _last_sample(db: Session, destination_id: uuid.UUID) -> datetime | None:
    return db.scalar(select(func.max(VaultJob.finished_at)).where(
        VaultJob.kind == "verify", VaultJob.destination_id == destination_id, VaultJob.status == "completed",
        VaultJob.params["mode"].astext == "sample"))  # fmt: skip


def schedule(db: Session) -> dict[str, Any]:
    """Maintenance step ``verification.schedule``: start the policies' periodic checks that are due and open or
    resolve ``verification_overdue`` per policy."""
    now = utcnow()
    started = {"sample": 0, "size": 0, "full": 0, "overdue": 0}
    for policy in db.scalars(
        select(VaultPolicy).where(VaultPolicy.enabled.is_(True)).order_by(VaultPolicy.name)
    ):
        every = _every_days(policy)
        if every is None:
            continue
        config = policy.verification or {}
        raw_percent = config.get("sample_percent")
        percent = float(raw_percent) if isinstance(raw_percent, int | float) and raw_percent > 0 else 5.0
        full_every = config.get("full_every_days")
        interval = timedelta(days=every)
        for destination_id in policy.destination_ids or []:
            if db.get(VaultDestination, destination_id) is None:
                continue
            last = _last_sample(db, destination_id)
            if last is None or last < now - interval:
                start_sample(db, destination_id, percent=percent, policy_id=policy.id)
                started["sample"] += 1
        point = _newest_point(db, policy.id)
        subject = ("policy", policy.id)
        if point is None:
            continue
        policy_points = select(VaultRecoveryPoint.id).where(VaultRecoveryPoint.policy_id == policy.id)
        last_full = _last_pass(
            db, policy_points, ("decrypt", "database", "chain", "sample_restore", "full_restore")
        )
        try:
            if (
                isinstance(full_every, int | float)
                and full_every > 0
                and (last_full is None or last_full < now - timedelta(days=float(full_every)))
            ):
                start(db, point_id=point.id, level="sample_restore", origin="schedule", actor_id=None)
                started["full"] += 1
            elif point.verified_at is None or point.verified_at < now - interval:
                start(db, point_id=point.id, level="size", origin="schedule", actor_id=None)
                started["size"] += 1
        except (Conflict, NotFound):
            pass
        reference = point.verified_at or point.created_at
        if overdue(db, point, now=now) and reference < now - interval - OVERDUE_GRACE:
            started["overdue"] += 1
            alerts.open_alert(db, "verification_overdue", subject,
                              f"“{policy.name}” has no recovery point verified in the last {int(every)} day(s).",
                              details={"policy_id": str(policy.id)})  # fmt: skip
        elif not overdue(db, point, now=now):
            alerts.resolve(db, "verification_overdue", subject)
    return started


def _register_maintenance() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("verification.schedule", schedule, order=60)


_register_maintenance()
