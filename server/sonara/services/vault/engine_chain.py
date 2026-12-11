"""Incremental and differential recovery points (decisions §7).

* **Incremental**: the parent is the newest ``complete`` point of the same policy (a full or an incremental) with a
  stored copy on every destination of this run; its files list holds the assets whose SHA-256 differs from the
  parent chain's resolved state (``add``) and the assets gone since (``del``).
* **Differential**: the same against the chain's base full (``parent`` = ``base``).
* A **new full** starts when there is no usable base, a chain point is no longer complete or stored, the base doesn't
  cover the run's media categories, or the policy's ``full_every`` (``{"runs": N}`` and/or ``{"days": N}``) says so.
* The database object is always a complete dump (logical dumps aren't incremental).

The resolved state is built once per job into ``<work>/chain.sqlite`` from the chain's files lists (the manifest
cache, downloaded when missing): key → SHA-256 of the latest stored version. Assets seen in the current listing are
marked so the ``del`` entries are the keys never seen.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import VaultDestination, VaultObject, VaultPointCopy, VaultPolicy, VaultRecoveryPoint

logger = logging.getLogger("sonara.vault.engine")

CHAIN = "chain.sqlite"
_STORED_COPIES = ("stored", "verified")
_STORED_ENTRIES = ("stored", "changed_at_capture")

__all__ = ["CHAIN", "ChainPlan", "ChainState", "plan_chain"]


@dataclass
class ChainPlan:
    kind: str
    parent_id: uuid.UUID | None = None
    base_id: uuid.UUID | None = None
    chain: list[uuid.UUID] = field(default_factory=list)  # base first, then each point up to the parent
    reason: str | None = None  # why a requested incremental/differential became a full


def _stored_everywhere(db: Session, point_id: uuid.UUID, destination_ids: list[uuid.UUID]) -> bool:
    stored = set(db.scalars(select(VaultPointCopy.destination_id).where(
        VaultPointCopy.point_id == point_id, VaultPointCopy.state.in_(_STORED_COPIES))))  # fmt: skip
    return set(destination_ids) <= stored


def plan_chain(
    db: Session,
    *,
    policy: VaultPolicy | None,
    kind: str,
    media_categories: set[str],
    destination_ids: list[uuid.UUID],
) -> ChainPlan:
    """The kind this run really makes and its parent/base. Non-chain kinds pass through unchanged."""
    if kind not in ("incremental", "differential"):
        return ChainPlan(kind)
    if policy is None:
        return ChainPlan("full", reason="no_policy")
    if not media_categories:
        return ChainPlan("full", reason="no_media")
    usable = (
        select(VaultRecoveryPoint)
        .where(VaultRecoveryPoint.policy_id == policy.id, VaultRecoveryPoint.status == "complete")
        .order_by(VaultRecoveryPoint.created_at.desc())
    )
    if kind == "differential":
        candidates = db.scalars(usable.where(VaultRecoveryPoint.kind == "full").limit(20))
    else:
        candidates = db.scalars(usable.where(VaultRecoveryPoint.kind.in_(("full", "incremental"))).limit(20))
    parent = next((p for p in candidates if _stored_everywhere(db, p.id, destination_ids)), None)
    if parent is None:
        return ChainPlan("full", reason="no_base")
    base_id = parent.id if parent.kind == "full" else parent.base_id
    base = db.get(VaultRecoveryPoint, base_id) if base_id else None
    if base is None or base.kind != "full" or base.status != "complete":
        return ChainPlan("full", reason="no_base")
    if not media_categories <= set(base.categories or []):
        return ChainPlan("full", reason="categories_changed")
    every = policy.full_every or {}
    runs, days = every.get("runs"), every.get("days")
    if isinstance(runs, int) and runs > 0:
        since = db.scalar(select(func.count()).select_from(VaultRecoveryPoint).where(
            VaultRecoveryPoint.base_id == base.id, VaultRecoveryPoint.status.in_(("complete", "partial"))))  # fmt: skip
        if int(since or 0) + 1 >= runs:
            return ChainPlan("full", reason="full_every_runs")
    if isinstance(days, int | float) and days > 0 and base.created_at <= utcnow() - timedelta(days=days):
        return ChainPlan("full", reason="full_every_days")
    if kind == "differential":
        return ChainPlan("differential", parent_id=base.id, base_id=base.id, chain=[base.id])
    chain: list[uuid.UUID] = []
    current: VaultRecoveryPoint | None = parent
    while current is not None:
        if current.status != "complete" or not _stored_everywhere(db, current.id, destination_ids):
            return ChainPlan("full", reason="chain_broken")
        chain.append(current.id)
        if current.kind == "full":
            break
        current = db.get(VaultRecoveryPoint, current.parent_id) if current.parent_id else None
        if len(chain) > 10_000:
            return ChainPlan("full", reason="chain_broken")
    if not chain or chain[-1] != base.id:
        return ChainPlan("full", reason="chain_broken")
    chain.reverse()
    return ChainPlan("incremental", parent_id=parent.id, base_id=base.id, chain=chain)


class ChainState:
    """The resolved state of a chain in SQLite: ``state(key, sha, size, entry)`` and ``seen(key)``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, sha BLOB, size INTEGER, "
                          "t TEXT, id TEXT, path TEXT)")  # fmt: skip
        self.conn.execute("CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT)")

    @property
    def built(self) -> bool:
        return self.conn.execute("SELECT 1 FROM meta WHERE name = 'built'").fetchone() is not None

    def build(self, db: Session, chain: list[uuid.UUID], destination: VaultDestination) -> int:
        """Apply the chain's files lists (oldest first) from ``destination``'s manifest cache. Returns the keys."""
        from sonara.services.vault import keys, repository
        from sonara.services.vault.engine_media import item_key
        from sonara.services.vault.store import open_store

        if self.built:
            return self.count()
        store = open_store(db, destination)
        encryption = keys.encryption_for(db, destination, reading=True)
        self.conn.execute("DELETE FROM state")
        for point_id in chain:
            name = repository.point_file_name(point_id, "files", encryption)
            row = db.scalar(select(VaultObject).where(VaultObject.destination_id == destination.id,
                                                      VaultObject.name == name))  # fmt: skip
            if row is None:
                continue  # a point without media
            path = repository.cached_jsonl(store, destination.id, name, encryption,
                                           plaintext_sha256=row.plaintext_sha256)  # fmt: skip
            for entry in repository.read_jsonl(path):
                if entry.get("c") == "secret_key":
                    continue  # listed by every point that stores it, never compared (engine docstring)
                key = item_key(entry)
                if entry.get("op") == "del":
                    self.conn.execute("DELETE FROM state WHERE key = ?", (key,))
                elif (
                    entry.get("obj")
                    and entry.get("sha256")
                    and entry.get("state", "stored") in _STORED_ENTRIES
                ):
                    self.conn.execute("INSERT OR REPLACE INTO state VALUES (?, ?, ?, ?, ?, ?)",
                                      (key, bytes.fromhex(entry["sha256"]), entry.get("size"), entry.get("t"),
                                       entry.get("id"), entry.get("path")))  # fmt: skip
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES ('built', '1')")
        self.conn.commit()
        return self.count()

    def count(self) -> int:
        return int(self.conn.execute("SELECT count(*) FROM state").fetchone()[0])

    def same(self, key: str, sha: bytes) -> bool:
        row = self.conn.execute("SELECT sha FROM state WHERE key = ?", (key,)).fetchone()
        return row is not None and bytes(row[0]) == sha

    def mark_seen(self, key: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO seen VALUES (?)", (key,))

    def unseen(self) -> Iterator[dict[str, Any]]:
        """``del`` entries for the chain's assets the current listing doesn't have."""
        cursor = self.conn.execute("SELECT s.key, s.sha, s.size, s.t, s.id, s.path FROM state s "
                                   "LEFT JOIN seen ON seen.key = s.key WHERE seen.key IS NULL ORDER BY s.key")  # fmt: skip
        for key, sha, size, kind, ident, path in cursor:
            yield {"op": "del", "t": kind or key.split(":", 1)[0], "id": ident, "path": path,
                   "sha256": bytes(sha).hex(), "size": size}  # fmt: skip

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.conn.commit()
        self.conn.close()
