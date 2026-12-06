"""Source mappings, the core (decisions §7): what each source entity became in Sonara, scoped by source and source
user, with decisions that stick across runs.

A mapping is keyed by ``(source_id, source_user_id, entity_type, source_entity_id)``: ids are the source's own, scoped
to the source (two installations never share one; MD8), and ``source_user_id`` is ``''`` for library entities.
``dest_type``/``dest_id`` name the Sonara row (no foreign key: many tables, and a mapping must outlive what it points
to), ``external_recording_id`` the reference-only recording of something without a file. A source id longer than the
column (512 characters) is stored as ``sha256:<hex>`` of the whole id (:func:`source_key`), on writes and lookups
alike, so two long ids never collide by truncation.

**Sticky decisions.** Once a person decided (``decision``: ``confirmed``, ``rejected``, ``separate`` or ``skip``),
automatic matching never changes the mapping's destination or state again: :func:`upsert` and :func:`upsert_many`
only refresh what the source says about it (``source_hash``, ``details``, ``last_synced_at``) and clear
``removed_at``. Only :func:`decide` (a person, through the review center or a mapping correction) changes a decided
mapping. ``skip`` means later runs leave the item alone (:func:`settled`).

The identity logic that chooses destinations is MI's (``identity.resolve``); this module only stores and reads.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import case, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import MigrationSourceMapping, User
from sonara.models.migrate import MAPPING_DECISIONS, MAPPING_ENTITY_TYPES, MAPPING_METHODS, MAPPING_STATES
from sonara.services.migrate.journal import jsonable

CHUNK = 1000
KEY_MAX = 512  # migration_source_mappings.source_entity_id
# what a decision leaves a mapping's state at
_DECIDED_STATE = {"confirmed": "verified", "rejected": "rejected", "separate": "unmatched", "skip": "skipped"}


@dataclass(slots=True)
class MappingWrite:
    """One mapping to write in bulk (:func:`upsert_many`)."""

    entity_type: str
    source_entity_id: str
    source_user_id: str = ""
    dest_type: str | None = None
    dest_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    state: str = "unmatched"
    confidence: float | None = None
    method: str | None = None
    source_hash: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def key(self) -> tuple[str, str, str]:
        return (self.source_user_id, self.entity_type, self.source_entity_id)


def source_key(source_entity_id: str) -> str:
    """A source entity id as mappings store it: as given up to :data:`KEY_MAX` characters, else ``sha256:<hex>`` of
    the whole id. Used on every write and lookup here; callers keep passing the source's own id."""
    value = str(source_entity_id)
    if len(value) <= KEY_MAX:
        return value
    return "sha256:" + hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def _check(entity_type: str, state: str, method: str | None) -> None:
    if entity_type not in MAPPING_ENTITY_TYPES:
        raise ValueError(f"unknown mapping entity type {entity_type!r}")
    if state not in MAPPING_STATES:
        raise ValueError(f"unknown mapping state {state!r}")
    if method is not None and method not in MAPPING_METHODS:
        raise ValueError(f"unknown mapping method {method!r}")


def _confidence(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(round(max(0.0, min(1.0, float(value))), 3)))


def source_hash(record: Any) -> str:
    """A stable sha256 of what a source said about a record (dataclass or JSON), to notice changes on later runs."""
    data = (
        dataclasses.asdict(record)
        if dataclasses.is_dataclass(record) and not isinstance(record, type)
        else record
    )
    encoded = json.dumps(jsonable(data), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def settled(mapping: MigrationSourceMapping | None) -> bool:
    """Whether a person decided this mapping (automatic matching leaves it alone)."""
    return mapping is not None and mapping.decision is not None


def skipped(mapping: MigrationSourceMapping | None) -> bool:
    """Whether a person chose to skip this item on every run."""
    return mapping is not None and mapping.decision == "skip"


def get(db: Session, source_id: uuid.UUID, entity_type: str, source_entity_id: str, *,
        source_user_id: str = "") -> MigrationSourceMapping | None:  # fmt: skip
    return db.scalar(select(MigrationSourceMapping).where(
        MigrationSourceMapping.source_id == source_id, MigrationSourceMapping.source_user_id == source_user_id,
        MigrationSourceMapping.entity_type == entity_type,
        MigrationSourceMapping.source_entity_id == source_key(source_entity_id)))  # fmt: skip


def get_many(db: Session, source_id: uuid.UUID, entity_type: str, source_entity_ids: Iterable[str], *,
             source_user_id: str = "") -> dict[str, MigrationSourceMapping]:  # fmt: skip
    """Mappings by source entity id (the ids as given) for a batch (one query per 1,000 ids)."""
    keys: dict[str, list[str]] = {}
    for given in dict.fromkeys(source_entity_ids):
        keys.setdefault(source_key(given), []).append(given)
    stored = list(keys)
    out: dict[str, MigrationSourceMapping] = {}
    for start in range(0, len(stored), CHUNK):
        chunk = stored[start : start + CHUNK]
        for row in db.scalars(select(MigrationSourceMapping).where(
                MigrationSourceMapping.source_id == source_id, MigrationSourceMapping.source_user_id == source_user_id,
                MigrationSourceMapping.entity_type == entity_type,
                in_values(MigrationSourceMapping.source_entity_id, chunk))):  # fmt: skip
            for given in keys.get(row.source_entity_id, ()):
                out[given] = row
    return out


def by_dest(db: Session, dest_type: str, dest_id: uuid.UUID, *, source_id: uuid.UUID | None = None
            ) -> list[MigrationSourceMapping]:  # fmt: skip
    """The mappings pointing at a Sonara row (rollback and "where did this come from")."""
    query = select(MigrationSourceMapping).where(MigrationSourceMapping.dest_type == dest_type,
                                                 MigrationSourceMapping.dest_id == dest_id)  # fmt: skip
    if source_id is not None:
        query = query.where(MigrationSourceMapping.source_id == source_id)
    return list(db.scalars(query))


def upsert(
    db: Session,
    source_id: uuid.UUID,
    entity_type: str,
    source_entity_id: str,
    *,
    source_user_id: str = "",
    dest_type: str | None = None,
    dest_id: uuid.UUID | None = None,
    external_recording_id: uuid.UUID | None = None,
    state: str = "unmatched",
    confidence: float | None = None,
    method: str | None = None,
    source_hash: str | None = None,
    details: dict[str, Any] | None = None,
    job_id: uuid.UUID | None = None,
) -> MigrationSourceMapping:
    """Create or refresh one mapping (sticky decisions respected: see the module docstring)."""
    write = MappingWrite(entity_type=entity_type, source_entity_id=source_entity_id, source_user_id=source_user_id,
                         dest_type=dest_type, dest_id=dest_id, external_recording_id=external_recording_id,
                         state=state, confidence=confidence, method=method, source_hash=source_hash,
                         details=details or {})  # fmt: skip
    upsert_many(db, source_id, [write], job_id=job_id)
    row = get(db, source_id, entity_type, source_entity_id, source_user_id=source_user_id)
    assert row is not None
    return row


def upsert_many(db: Session, source_id: uuid.UUID, writes: Sequence[MappingWrite], *,
                job_id: uuid.UUID | None = None) -> dict[tuple[str, str, str], uuid.UUID]:  # fmt: skip
    """Create or refresh mappings in bulk (one statement per 1,000). Undecided mappings take the new destination,
    state, confidence and method; decided ones keep theirs and only refresh ``source_hash``, ``details`` (merged),
    ``last_synced_at`` and ``removed_at``. Returns the mapping id per ``(source_user_id, entity_type,
    source_entity_id)`` as given (and as stored, when :func:`source_key` hashed a long id)."""
    unique: dict[tuple[str, str, str], MappingWrite] = {}
    given: dict[tuple[str, str, str], set[tuple[str, str, str]]] = {}
    for write in writes:
        _check(write.entity_type, write.state, write.method)
        stored = (write.source_user_id, write.entity_type, source_key(write.source_entity_id))
        unique[stored] = write  # the last write of a key wins (one statement can't touch a row twice)
        given.setdefault(stored, set()).add(write.key())
    now = utcnow()
    ids: dict[tuple[str, str, str], uuid.UUID] = {}
    items = list(unique.values())
    table = MigrationSourceMapping.__table__
    for start in range(0, len(items), CHUNK):
        chunk = items[start : start + CHUNK]
        values = [{"id": uuid.uuid4(), "source_id": source_id, "source_user_id": w.source_user_id,
                   "entity_type": w.entity_type, "source_entity_id": source_key(w.source_entity_id),
                   "dest_type": w.dest_type, "dest_id": w.dest_id, "external_recording_id": w.external_recording_id,
                   "state": w.state, "confidence": _confidence(w.confidence), "method": w.method,
                   "source_hash": w.source_hash, "details": jsonable(w.details), "job_id": job_id,
                   "first_imported_at": now, "last_synced_at": now, "removed_at": None,
                   "updated_at": now} for w in chunk]  # fmt: skip
        stmt = insert(MigrationSourceMapping).values(values)
        excluded = stmt.excluded
        undecided = table.c.decision.is_(None)

        def keep_if_decided(column: str, undecided: Any = undecided, excluded: Any = excluded) -> Any:
            return case((undecided, getattr(excluded, column)), else_=table.c[column])

        upsert = stmt.on_conflict_do_update(
            index_elements=["source_id", "source_user_id", "entity_type", "source_entity_id"],
            set_={
                "dest_type": keep_if_decided("dest_type"),
                "dest_id": keep_if_decided("dest_id"),
                "external_recording_id": keep_if_decided("external_recording_id"),
                "state": keep_if_decided("state"),
                "confidence": keep_if_decided("confidence"),
                "method": keep_if_decided("method"),
                "source_hash": excluded.source_hash,
                "details": table.c.details.op("||")(excluded.details),
                "job_id": case((undecided, excluded.job_id), else_=table.c.job_id),
                "last_synced_at": excluded.last_synced_at,
                "removed_at": None,
                "updated_at": excluded.updated_at,
            },
        ).returning(table.c.id, table.c.source_user_id, table.c.entity_type, table.c.source_entity_id)
        for row in db.execute(upsert):
            stored = (row.source_user_id, row.entity_type, row.source_entity_id)
            ids[stored] = row.id
            for key in given.get(stored, ()):
                ids[key] = row.id
    return ids


def decide(
    db: Session,
    mapping: MigrationSourceMapping,
    decision: str,
    *,
    by: User | None,
    dest_type: str | None = None,
    dest_id: uuid.UUID | None = None,
    external_recording_id: uuid.UUID | None = None,
    note: str | None = None,
) -> MigrationSourceMapping:
    """A person's decision on a mapping (sticky across runs). ``confirmed`` points it at ``dest`` (or keeps its current
    destination), ``rejected`` clears the destination and remembers the rejected one in ``details.rejected``,
    ``separate`` keeps it apart from the suggested match, ``skip`` leaves the item alone on every run. The previous
    destination is kept in ``details.history``."""
    if decision not in MAPPING_DECISIONS:
        raise ValueError(f"unknown mapping decision {decision!r}")
    details = dict(mapping.details or {})
    history = list(details.get("history") or [])[-19:]
    history.append({"at": utcnow().isoformat(), "by": str(by.id) if by else None, "decision": decision,
                    "previous": {"dest_type": mapping.dest_type,
                                 "dest_id": str(mapping.dest_id) if mapping.dest_id else None,
                                 "state": mapping.state}, "note": (note or "")[:300] or None})  # fmt: skip
    details["history"] = history
    if decision == "confirmed":
        if dest_type is not None or dest_id is not None:
            mapping.dest_type, mapping.dest_id = dest_type, dest_id
        if external_recording_id is not None:
            mapping.external_recording_id = external_recording_id
        mapping.method = "manual"
        mapping.confidence = Decimal("1.000")
    elif decision == "rejected":
        if mapping.dest_id is not None:
            rejected = list(details.get("rejected") or [])
            rejected.append({"dest_type": mapping.dest_type, "dest_id": str(mapping.dest_id)})
            details["rejected"] = rejected[-50:]
        mapping.dest_type, mapping.dest_id = None, None
    mapping.details = details
    mapping.decision = decision
    mapping.state = _DECIDED_STATE[decision]
    mapping.decided_by_id = by.id if by else None
    mapping.decided_at = utcnow()
    db.flush()
    return mapping


def mark_removed(db: Session, source_id: uuid.UUID, entity_type: str, *, seen_since: datetime,
                 source_user_id: str | None = None, category: str | None = None,
                 untagged: bool = True) -> int:  # fmt: skip
    """After a full reconciliation: mark mappings the source no longer lists (not synced since ``seen_since``) as
    removed at the source. Nothing in Sonara is deleted (decisions §15). Returns how many were marked.

    ``category``: only mappings that category wrote (``details.category``; two categories share the ``playlist`` and
    ``monitor`` types), plus those without a category when ``untagged``."""
    query = update(MigrationSourceMapping).where(
        MigrationSourceMapping.source_id == source_id, MigrationSourceMapping.entity_type == entity_type,
        MigrationSourceMapping.removed_at.is_(None),
        (MigrationSourceMapping.last_synced_at.is_(None)) | (MigrationSourceMapping.last_synced_at < seen_since))  # fmt: skip
    if source_user_id is not None:
        query = query.where(MigrationSourceMapping.source_user_id == source_user_id)
    if category is not None:
        tag = MigrationSourceMapping.details["category"].astext
        query = query.where((tag == category) | (tag.is_(None)) if untagged else (tag == category))
    result = db.execute(query.values(removed_at=utcnow()))
    return int(getattr(result, "rowcount", 0) or 0)


__all__ = ["KEY_MAX", "MappingWrite", "by_dest", "decide", "get", "get_many", "mark_removed", "settled", "skipped",
           "source_hash", "source_key", "upsert", "upsert_many"]  # fmt: skip
