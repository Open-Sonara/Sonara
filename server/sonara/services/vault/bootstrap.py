"""Vault's start-up work, after migrations (``sonara api``, ``sonara migrate`` and the scheduler call :func:`ensure`):

1. the built-in destination row (``<SONARA_BACKUP_DIR>/vault/repo/``, unencrypted) and its repository header — when
   the folder already holds a repository (a reinstall, a restored database), its id is adopted;
2. the steps other builders register (``bootstrap.register(name, fn, order=…)``: the Essential Protection policy
   from the legacy backup settings, legacy backup records as ``legacy`` points, the system schedule changes…), each in
   a savepoint so one failing step is logged without stopping the others;
3. ``repository.sync_from_destination`` for the built-in destination (registers points written before the Vault
   tables existed, such as the pre-upgrade point).

Idempotent and serialized across processes (transaction advisory lock ``(40, 0)``). Never raises from the callers'
point of view: :func:`ensure_quietly` logs loudly instead, so a Vault problem never stops Sonara from starting.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.models import VaultDestination
from sonara.services.vault import repository
from sonara.services.vault.store import LocalStore

logger = logging.getLogger("sonara.vault.bootstrap")

BUILTIN_NAME = "This server"
LOCK = (40, 0)

Step = Callable[[Session], dict[str, Any] | None]

__all__ = ["BUILTIN_NAME", "builtin_destination", "ensure", "ensure_quietly", "register"]


@dataclass(frozen=True)
class _Registered:
    name: str
    fn: Step
    order: int


_steps: dict[str, _Registered] = {}


def register(name: str, fn: Step, *, order: int = 100) -> None:
    """Add (or replace) a bootstrap step: ``fn(db) -> dict | None``, run after the built-in destination exists."""
    if not name or len(name) > 64:
        raise ValueError("a bootstrap step needs a short name")
    _steps[name] = _Registered(name, fn, order)


def builtin_destination(db: Session) -> VaultDestination | None:
    return db.scalar(select(VaultDestination).where(VaultDestination.kind == "builtin"))


def _ensure_builtin(db: Session) -> tuple[VaultDestination, bool]:
    from sonara.services.migrate.instance import instance_id
    from sonara.services.vault import paths

    store = LocalStore(paths.repo_dir(), label="Built-in")
    header = repository.read_header(store)
    destination = builtin_destination(db)
    created = False
    if destination is None:
        name = BUILTIN_NAME
        if db.scalar(select(VaultDestination.id).where(VaultDestination.name == name)) is not None:
            name = f"{BUILTIN_NAME} (built-in)"
        destination = VaultDestination(
            name=name, kind="builtin", prefix="", encryption="none", role_declared="auto",
            repository_id=uuid.UUID(header.repository_id) if header is not None else uuid.uuid4(),
            failure_domain={"site": "onsite", "hardware_group": "this server"},
        )  # fmt: skip
        db.add(destination)
        db.flush()
        created = True
    elif header is not None and header.repository_id != str(destination.repository_id):
        logger.warning(
            "the built-in Vault repository on disk has another id than the database: adopting the disk's"
        )
        destination.repository_id = uuid.UUID(header.repository_id)
        db.flush()
    repository.init_repository(store, repository_id=destination.repository_id,
                               encrypted=destination.encryption == "age", instance_id=instance_id(db))  # fmt: skip
    return destination, created


def ensure(db: Session) -> dict[str, Any]:
    """Run the bootstrap in the caller's transaction (the caller commits). Returns what it did."""
    from sonara.services.vault import jobs

    jobs.load_modules()
    db.execute(text("SELECT pg_advisory_xact_lock(:c, :k)"), {"c": LOCK[0], "k": LOCK[1]})
    destination, created = _ensure_builtin(db)
    summary: dict[str, Any] = {"builtin_created": created, "steps": {}}
    for step in sorted(_steps.values(), key=lambda s: (s.order, s.name)):
        try:
            with db.begin_nested():
                summary["steps"][step.name] = step.fn(db) or {}
        except Exception as exc:
            logger.exception("vault bootstrap step %s failed", step.name)
            summary["steps"][step.name] = {"error": f"{type(exc).__name__}: {exc}"[:500]}
    try:
        with db.begin_nested():
            summary["sync"] = repository.sync_from_destination(db, destination)
    except Exception as exc:
        logger.exception("registering the built-in Vault repository's points failed")
        summary["sync"] = {"error": f"{type(exc).__name__}: {exc}"[:500]}
    return summary


def ensure_quietly() -> dict[str, Any] | None:
    """:func:`ensure` in its own transaction; failures are logged (loudly) and swallowed. For start-up callers."""
    from sonara.db.session import session_scope

    try:
        with session_scope() as db:
            return ensure(db)
    except Exception:
        logger.exception("Sonara Vault couldn't prepare its built-in backup destination; backups may not run")
        return None
