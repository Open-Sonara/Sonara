"""Key management for the routes (owner: the recovery builder, decisions §4): the public view of a key, the recovery
passphrase rules, and rotation (job ``rotate_key``).

Rotation: a new active key is generated (the old key's offline recipients are public keys, so they are carried over
and unlock the new key too); when a destination off this server uses the old key, the job waits
(``key_not_exported``) until the new key has a recovery path of its own (kit, passphrase or offline key: the key
routes wake it). Then every destination switches to the new key (its key files written, its header listing it) and
the old key is retired: it encrypts nothing new but stays to read what it wrote. Re-encrypting old objects is not
built (they age out by retention).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import User, VaultJob, VaultKey
from sonara.services import audit
from sonara.services.vault import alerts, jobs, keys

logger = logging.getLogger("sonara.vault.keys")

PASSPHRASE_MIN = 12
PASSPHRASE_MAX = 1024
PASSPHRASE_DISTINCT = 6
WAITING_FOR = "key_not_exported"
AGE_KEYGEN_HINT = (
    "Generate an offline key with `age-keygen -pq=false -o offline-key.txt` on another computer, keep that file "
    "there, and paste the public key it prints (age1…). Post-quantum keys (age1pq…) aren't supported."
)

__all__ = ["AGE_KEYGEN_HINT", "key_out", "passphrase_problems", "start_rotation", "wake_rotations"]


def key_out(db: Session, key: VaultKey) -> dict[str, Any]:
    """A key as people see it: never its identity, its wrapped key file or naming keys."""
    using = keys.destinations_using(db, key)
    return {
        "key_id": key.key_id, "label": key.label, "recipient": key.recipient, "status": key.status,
        "created_at": key.created_at, "retired_at": key.retired_at, "kit_exported_at": key.kit_exported_at,
        "passphrase_set_at": key.passphrase_set_at,
        "offline_recipients": [{"label": r.get("label"), "recipient": r.get("recipient"),
                                "added_at": r.get("added_at")} for r in key.offline_recipients or []],
        "recovery_paths": keys.recovery_paths(key), "independent_recovery": keys.has_independent_recovery(key),
        "destinations": [{"id": d.id, "name": d.name, "kind": d.kind} for d in using],
        "rotation_job_id": _rotation(db, key),
    }  # fmt: skip


def _rotation(db: Session, key: VaultKey) -> uuid.UUID | None:
    job = jobs.active(db, f"rotate_key:{key.key_id}")
    return job.id if job is not None else None


def passphrase_problems(passphrase: str, *, username: str | None = None) -> list[str]:
    """The recovery passphrase rules: long, not one repeated pattern, not the username. Never logged."""
    problems = []
    if len(passphrase) < PASSPHRASE_MIN:
        problems.append(f"must be at least {PASSPHRASE_MIN} characters")
    if len(passphrase) > PASSPHRASE_MAX:
        problems.append(f"must be at most {PASSPHRASE_MAX} characters")
    if len(set(passphrase.lower())) < PASSPHRASE_DISTINCT:
        problems.append(f"must use at least {PASSPHRASE_DISTINCT} different characters")
    if passphrase.isdigit():
        problems.append("must not be only digits")
    if username and username.strip().lower() in passphrase.lower():
        problems.append("must not contain the username")
    return problems


def check_passphrase(passphrase: str, *, username: str | None = None) -> None:
    problems = passphrase_problems(passphrase, username=username)
    if problems:
        raise ValidationFailed({"passphrase": problems})


def start_rotation(db: Session, key: VaultKey, *, actor: User) -> tuple[VaultJob, bool]:
    """Start (or find) the rotation of ``key``. Audited."""
    if key.status != "active":
        raise Conflict("Only active keys can be rotated.", details={"reason": "key_retired"})
    job, created = jobs.create_or_get(db, "rotate_key", job_key=f"rotate_key:{key.key_id}", origin="manual",
                                      actor_id=actor.id, params={"from_key_id": key.key_id})  # fmt: skip
    if created:
        audit.record(db, "vault.key.rotate", actor=actor, target_type="vault_key", target_id=key.key_id,
                     details={"job_id": str(job.id)})  # fmt: skip
    return job, created


def wake_rotations(db: Session, key: VaultKey) -> int:
    """Wake rotations that wait for ``key`` (their new key) to get a recovery path."""
    if not keys.has_independent_recovery(key):
        return 0
    woken = 0
    for job in db.scalars(select(VaultJob).where(VaultJob.kind == "rotate_key", VaultJob.status == "waiting",
                                                 VaultJob.waiting_for == WAITING_FOR)):  # fmt: skip
        if (job.progress or {}).get("to_key_id") == key.key_id and jobs.wake(db, job):
            woken += 1
    return woken


def _actor(db: Session, job: VaultJob) -> User | None:
    return db.get(User, job.created_by_id) if job.created_by_id else None


def _run_rotate(ctx: jobs.JobContext) -> dict[str, Any]:
    db = ctx.db
    old = keys.get_key(db, str(ctx.params.get("from_key_id") or ""))
    if old is None:
        ctx.fail("The key to rotate no longer exists.")
    actor = _actor(db, ctx.job)
    new_id = ctx.progress.get("to_key_id")
    new = keys.get_key(db, str(new_id)) if new_id else None
    if new is None:
        if old.status != "active":
            ctx.fail("The key was retired meanwhile.")
        new = keys.create_key(
            db, label=f"{old.label} (rotated {utcnow().date().isoformat()})"[:100], actor=actor
        )
        carried = [
            {**r, "added_at": utcnow().isoformat()}
            for r in old.offline_recipients or []
            if r.get("recipient")
        ]
        if carried:  # public keys: the same offline identities unlock the new key
            new.offline_recipients = carried
            db.flush()
            alerts.resolve(db, "key_not_exported", ("vault_key", new.key_id))
        ctx.checkpoint(step="new_key", publish=True, to_key_id=new.key_id)
    using = keys.destinations_using(db, old)
    if any(d.kind != "builtin" for d in using) and not keys.has_independent_recovery(new):
        ctx.wait(WAITING_FOR, detail="Save a copy of the new key (recovery kit, recovery passphrase or offline key); "
                                     "the rotation continues then.")  # fmt: skip
    switched = int(ctx.progress.get("switched") or 0)
    failed_files = int(ctx.progress.get("key_files_failed") or 0)
    for destination in using:
        keys.require_usable(new, destination)
        keys.ensure_naming_key(db, destination)
        written = keys.publish_key_files(db, new, [destination])
        if written["failed"]:
            # the new key's files must be on the destination before it writes anything with that key
            ctx.retry("The new key's files couldn't be written to a destination.")
        destination.key_id = new.id
        db.flush()
        switched += 1
        failed_files += written["failed"]
        audit.record(db, "vault.key.destination_switched", actor=actor, target_type="vault_destination",
                     target_id=destination.id, details={"from_key_id": old.key_id, "to_key_id": new.key_id})  # fmt: skip
        ctx.checkpoint(step="switch", switched=switched, key_files_failed=failed_files)
    keys.retire_key(db, old, actor=actor)
    return {"from_key_id": old.key_id, "to_key_id": new.key_id, "destinations_switched": switched}


jobs.register("rotate_key", _run_rotate)
