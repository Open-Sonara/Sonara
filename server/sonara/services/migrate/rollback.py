"""Rollback (builder MP; decisions §11, spec §54.39): a preview first, then a ``kind='rollback'`` job that walks the
journal backwards calling each category's registered ``rollback`` (``engine.CategoryHandler.rollback``), deletes only
journal-created rows, keeps what changed after the import or is used elsewhere (reported), restores ``before`` values
unless changed since, removes listening events by ``migration_job_id``, rolls back storage copies through storage job
rollback, never touches source files, and resumes from the journal after an interruption.

**Walking the journal.** Pending entries (``reverted_at`` null) newest first, a page of :data:`PAGE` at a time, grouped
by category: the category's registered ``rollback`` (the builder who wrote the rows knows them best) gets its entries
and says what it did with each (:class:`~sonara.services.migrate.engine.RollbackOutcome`); whatever it doesn't classify,
and categories without a handler, go through the generic rules below. Every entry ends with a ``revert_state``
(``journal.mark_reverted``) in the same transaction as the change it describes, so an interrupted rollback continues
with the entries still pending (MX63) and never undoes anything twice.

**Generic rules** (per operation):

- ``created``: the row is deleted when it still exists, nobody changed it since the migration finished (its
  ``updated_at``, when the table has one) — else ``kept_modified`` — and nothing outside the migration refers to it
  (foreign keys from rows this job didn't create, and favorites of it) — else ``kept_referenced``. A row of a
  child table that belongs to its parent (a playlist's entries, a collection's requirements…) isn't a reference.
  Recordings, albums, artists, files, library folders, accounts and storage are never deleted by these rules: they
  wait for review (removing music is a library decision, not an undo).
- ``updated``/``replaced``: ``before`` (``{"columns": {...}}`` or a plain column map) is written back unless the row
  changed since (``kept_modified``); a table without ``updated_at`` can't tell, so the entry waits for review.
  Metadata changes made through the editor (``change_set_id``) are undone through the editor's undo, which keeps the
  fields people changed since.
- ``linked``: nothing to undo (Sonara's row existed before); the entry is marked reverted.
- ``deleted_by_move``: the source copy was removed by a "move" migration; it is never recreated from here (that's
  storage's own rollback or the source's backup): review.
- entries naming a storage job (``storage_job_id``): that storage migration is rolled back once, through
  ``services/storage/jobs/migration.rollback`` (it puts files back only where the original copy still exists).

After the journal, whether or not the job journaled anything: the job's listening events
(``history.remove_job_events``, by ``migration_job_id``), the aggregate counts it created (the ``play_counts``
handler, by ``job_id``; both rebuild the statistics they raised), and the mappings of what was removed (undecided
ones are forgotten so a later run imports the items again; a person's decisions stay). Source files and the source
itself are never touched.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Table, Text, and_, delete, exists, func, literal, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from sonara.core.errors import Conflict, Forbidden
from sonara.core.timeutil import utcnow
from sonara.db.base import Base
from sonara.models import (
    ImportedPlayStatistic,
    ListeningEvent,
    MigrationJob,
    MigrationJournalEntry,
    MigrationSource,
    MigrationSourceMapping,
    User,
)
from sonara.models.migrate import JOB_ACTIVE
from sonara.services import audit
from sonara.services.migrate import events, journal
from sonara.services.migrate.base import NotSupported, safe_message

PAGE = 1000
PREVIEW_DETAIL = (
    5000  # entries a preview classifies one by one (the rest are counted per table and operation)
)
EXAMPLES = 20
REVIEW_ITEMS_MAX = 500  # rollback_conflict review items per rollback (beyond: counted only)
ROLLBACKABLE_KINDS = ("import", "sync")
ROLLBACKABLE_STATES = ("completed", "completed_with_errors", "failed", "cancelled", "rolled_back")
# never deleted by the generic rules: music, files, folders, accounts, storage (review instead)
NEVER_DELETE = frozenset({"tracks", "albums", "artists", "audio_files", "library_roots", "users", "storage_locations",
                          "media_asset_locations", "artwork", "release_groups", "compositions", "editions"})  # fmt: skip
# child tables that belong to their parent: their rows aren't "references" that keep the parent
OWNED_CHILDREN: dict[str, frozenset[str]] = {
    "playlists": frozenset({"smart_playlists", "playlist_entries", "playlist_members", "playlist_activity"}),
    "collections": frozenset({"collection_shares", "collection_requirements", "collection_history",
                              "collection_milestones", "collection_jobs"}),
    "music_videos": frozenset({"video_captions"}),
    "flow_workflows": frozenset({"flow_workflow_shares", "flow_workflow_versions", "flow_triggers"}),
    "listening_events": frozenset({"listening_event_sources"}),
    "tags": frozenset(),
    # the versions service's audit rows outlive what they describe (their links are set to null)
    "recording_relationships": frozenset({"recording_relationship_reviews"}),
}  # fmt: skip
# polymorphic references (no foreign key): (table, type column, id column, type value)
POLYMORPHIC: dict[str, tuple[str, str, str, str]] = {
    "playlists": ("favorites", "entity_type", "entity_id", "playlist"),
    "tracks": ("favorites", "entity_type", "entity_id", "track"),
    "albums": ("favorites", "entity_type", "entity_id", "album"),
    "artists": ("favorites", "entity_type", "entity_id", "artist"),
}
_IGNORED_REFERRERS = ("migration_", "audit_log", "notifications")


@dataclass(slots=True)
class Tally:
    """What a pass did (or, in a preview, would do)."""

    removed: int = 0
    restored: int = 0
    unlinked: int = 0
    kept_modified: int = 0
    kept_referenced: int = 0
    review: int = 0
    by_table: dict[str, dict[str, int]] = field(default_factory=dict)
    examples: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    storage_jobs: set[str] = field(default_factory=set)
    review_entries: list[MigrationJournalEntry] = field(default_factory=list)

    def add(self, entry: MigrationJournalEntry, outcome: str) -> None:
        """``outcome``: removed, restored, unlinked, kept_modified, kept_referenced, review."""
        setattr(self, outcome, getattr(self, outcome) + 1)
        table = self.by_table.setdefault(entry.target_table, {})
        table[outcome] = table.get(outcome, 0) + 1
        if outcome in ("kept_modified", "kept_referenced", "review"):
            sample = self.examples.setdefault(outcome, [])
            if len(sample) < EXAMPLES:
                sample.append(
                    {"table": entry.target_table, "id": entry.target_id, "category": entry.category or ""}
                )
            if outcome == "review":
                self.review_entries.append(entry)

    def note(self, text_: str) -> None:
        if text_ and text_ not in self.notes and len(self.notes) < 50:
            self.notes.append(safe_message(text_, 300))

    def kept(self) -> int:
        return self.kept_modified + self.kept_referenced

    def counts(self) -> dict[str, int]:
        return {"removed": self.removed, "restored": self.restored, "unlinked": self.unlinked,
                "kept_modified": self.kept_modified, "kept_referenced": self.kept_referenced, "review": self.review}  # fmt: skip

    def merge_into(self, counters: dict[str, Any]) -> dict[str, Any]:
        out = dict(counters)
        for key, value in self.counts().items():
            out[key] = int(out.get(key, 0)) + value
        return out


# --- authorization ----------------------------------------------------------------------------------------------


def _source(db: Session, job: MigrationJob) -> MigrationSource | None:
    return db.get(MigrationSource, job.source_id) if job.source_id else None


def can_rollback(user: User, job: MigrationJob, source: MigrationSource | None) -> bool:
    """The owner of a personal source's job; ``migration.manage`` for everything else (decisions §11)."""
    if user.has_permission("migration.manage"):
        return True
    return source is not None and source.scope == "personal" and job.owner_id == user.id


def _check(db: Session, job: MigrationJob, by: User) -> str | None:
    """Raise when the person may not roll the job back; return why it can't run now (None: it can)."""
    if job.kind not in ROLLBACKABLE_KINDS:
        raise Conflict(
            "Only imports and synchronizations can be rolled back.", details={"reason": "not_rollbackable"}
        )
    source = _source(db, job)
    if not can_rollback(by, job, source):
        raise Forbidden("Only an administrator can roll this migration back.")
    if job.state not in ROLLBACKABLE_STATES:
        return "running"
    if not journal.has_entries(db, job.id) and not _event_count(db, job) and not _aggregate_rows(db, job):
        return "nothing_left"  # plays and play counts aren't journaled: a history-only job still rolls back
    active = db.scalar(select(MigrationJob.id).where(
        MigrationJob.state.in_(JOB_ACTIVE), MigrationJob.id != job.id,
        ((MigrationJob.source_id == job.source_id) & MigrationJob.kind.in_(ROLLBACKABLE_KINDS))
        | ((MigrationJob.kind == "rollback") & (MigrationJob.rollback_of_id == job.id))).limit(1))  # fmt: skip
    if active is not None:
        return "source_busy"
    return None


_BLOCKED = {"running": "This migration is still in progress: cancel it or let it finish first, then roll it back.",
            "nothing_left": "Nothing is left to roll back.",
            "source_busy": "Another migration of this source (or a rollback of this one) is in progress."}  # fmt: skip


# --- generic rules ----------------------------------------------------------------------------------------------


def _table(name: str) -> Table | None:
    return Base.metadata.tables.get(name)


def _coerce(column: Any, value: Any) -> Any:
    if value is None:
        return None
    try:
        kind = column.type.python_type
    except NotImplementedError:
        return value
    try:
        if kind is uuid.UUID and not isinstance(value, uuid.UUID):
            return uuid.UUID(str(value))
        if kind is datetime and isinstance(value, str):
            return datetime.fromisoformat(value)
        if kind is date and isinstance(value, str):
            return date.fromisoformat(value)
        if kind is Decimal and not isinstance(value, Decimal):
            return Decimal(str(value))
        if kind is int and isinstance(value, str):
            return int(value)
    except (ValueError, TypeError):
        return value
    return value


def _key(table: Table, target_id: str) -> dict[str, Any] | None:
    """The primary key values of a journaled target id (``a:b`` for composite keys)."""
    columns = list(table.primary_key.columns)
    if not columns:
        return None
    parts = target_id.split(":", len(columns) - 1) if len(columns) > 1 else [target_id]
    if len(parts) != len(columns):
        return None
    return {c.name: _coerce(c, p) for c, p in zip(columns, parts, strict=True)}


def _where_key(table: Table, key: dict[str, Any]) -> ColumnElement[bool]:
    return and_(*(table.c[name] == value for name, value in key.items()))


def _pk_text(table: Table) -> Any:
    columns = list(table.primary_key.columns)
    if len(columns) == 1:
        return func.cast(columns[0], text_type())
    return func.concat_ws(":", *(func.cast(c, text_type()) for c in columns))


def text_type() -> Any:
    return Text()


def _referrers(name: str) -> list[tuple[Table, Any, Any]]:
    """(table, column, referenced column) of foreign keys pointing at ``name`` that count as references."""
    owned = OWNED_CHILDREN.get(name, frozenset())
    out = []
    for table in Base.metadata.tables.values():
        if table.name in owned or table.name.startswith(_IGNORED_REFERRERS):
            continue
        for fk in table.foreign_keys:
            if fk.column.table.name == name and not (table.name == name and fk.parent.name == fk.column.name):
                out.append((table, fk.parent, fk.column))
    return out


def _referenced(db: Session, original: MigrationJob, table: Table, key: dict[str, Any]) -> bool:
    """Whether a row is used by something this job didn't create (foreign keys and favorites)."""
    for referrer, column, target in _referrers(table.name):
        if target.name not in key:
            continue
        created = exists().where(MigrationJournalEntry.job_id == original.id,
                                 MigrationJournalEntry.target_table == referrer.name,
                                 MigrationJournalEntry.op == "created",
                                 MigrationJournalEntry.target_id == _pk_text(referrer))  # fmt: skip
        query = select(literal(1)).select_from(referrer).where(column == key[target.name], ~created).limit(1)
        if db.scalar(query) is not None:
            return True
    poly = POLYMORPHIC.get(table.name)
    if poly is not None and len(key) == 1:
        ref_table = _table(poly[0])
        if ref_table is not None:
            value = next(iter(key.values()))
            created = exists().where(MigrationJournalEntry.job_id == original.id,
                                     MigrationJournalEntry.target_table == ref_table.name,
                                     MigrationJournalEntry.op == "created",
                                     MigrationJournalEntry.target_id == _pk_text(ref_table))  # fmt: skip
            query = select(literal(1)).select_from(ref_table).where(
                ref_table.c[poly[1]] == poly[3], ref_table.c[poly[2]] == value, ~created).limit(1)  # fmt: skip
            if db.scalar(query) is not None:
                return True
    return False


def _changed_since(row: Any, table: Table, finished: datetime) -> bool | None:
    """True/False from ``updated_at``; None when the table has no ``updated_at`` (can't tell)."""
    if "updated_at" not in table.c:
        return None
    value = row._mapping.get("updated_at")
    return value is not None and value > finished


def _finished(original: MigrationJob) -> datetime:
    return original.finished_at or utcnow()


def generic_entry(db: Session, original: MigrationJob, entry: MigrationJournalEntry, tally: Tally) -> str:
    """Undo one journal entry with the generic rules; returns its ``revert_state`` (the change, if any, is made)."""
    if entry.op == "linked":
        tally.add(entry, "unlinked")
        return "reverted"
    if entry.storage_job_id is not None:
        tally.storage_jobs.add(str(entry.storage_job_id))
    if entry.op == "deleted_by_move":
        tally.add(entry, "review")
        tally.note("A “move” migration removed files from the source; they're never recreated by a "
                   "rollback. Restore them from the source's backup if you need them.")  # fmt: skip
        return "review"
    table = _table(entry.target_table)
    key = _key(table, entry.target_id) if table is not None else None
    if table is None or key is None:
        tally.add(entry, "review")
        tally.note(f"Rows of {entry.target_table} can't be rolled back automatically.")
        return "review"
    row = db.execute(select(table).where(_where_key(table, key))).first()
    finished = _finished(original)
    if entry.op == "created":
        if row is None:
            tally.add(entry, "removed")
            return "reverted"
        if table.name in NEVER_DELETE:
            tally.add(entry, "review")
            tally.note("Recordings, files, folders and accounts a migration added stay in the library; remove them "
                       "there if you don't want them.")  # fmt: skip
            return "review"
        if _changed_since(row, table, finished):
            tally.add(entry, "kept_modified")
            return "kept_modified"
        if _referenced(db, original, table, key):
            tally.add(entry, "kept_referenced")
            return "kept_referenced"
        db.execute(delete(table).where(_where_key(table, key)))
        tally.add(entry, "removed")
        return "reverted"
    # updated / replaced
    if entry.change_set_id is not None:
        return _undo_change_set(db, original, entry, tally)
    if row is None:
        tally.add(entry, "kept_modified")
        tally.note("Some rows the migration changed were deleted since; there was nothing to restore.")
        return "kept_modified"
    changed = _changed_since(row, table, finished)
    if changed is None:
        tally.add(entry, "review")
        tally.note(f"Changes to {entry.target_table} can't be checked for later edits; they wait for review.")
        return "review"
    if changed:
        tally.add(entry, "kept_modified")
        return "kept_modified"
    before = entry.before or {}
    nested = before.get("columns")
    columns: dict[str, Any] = nested if isinstance(nested, dict) else before
    values = {name: _coerce(table.c[name], value) for name, value in columns.items()
              if name in table.c and name not in key}  # fmt: skip
    if not values:
        tally.add(entry, "review")
        return "review"
    if "updated_at" in table.c and "updated_at" not in values:
        values["updated_at"] = utcnow()
    db.execute(update(table).where(_where_key(table, key)).values(**values))
    tally.add(entry, "restored")
    return "reverted"


def _undo_change_set(db: Session, original: MigrationJob, entry: MigrationJournalEntry, tally: Tally) -> str:
    from sonara.models import MetadataChangeSet
    from sonara.services.metadata import editor

    change_set = db.get(MetadataChangeSet, entry.change_set_id)
    if change_set is None or change_set.undone_at is not None:
        tally.add(entry, "restored")
        return "reverted"
    actor = db.get(User, original.owner_id) if original.owner_id else None
    if actor is None:
        tally.add(entry, "review")
        return "review"
    try:
        with db.begin_nested():
            _, conflicts = editor.undo(db, actor, change_set)
    except Conflict as exc:
        tally.add(entry, "review")
        tally.note(exc.message)
        return "review"
    if conflicts:
        tally.add(entry, "kept_modified")
        tally.note("Metadata fields people changed after the migration were kept.")
        return "kept_modified"
    tally.add(entry, "restored")
    return "reverted"


# --- one page ---------------------------------------------------------------------------------------------------


_OUTCOME_OF = {"reverted": None, "kept_modified": "kept_modified", "kept_referenced": "kept_referenced",
               "review": "review"}  # fmt: skip


def process(db: Session, original: MigrationJob, page: list[MigrationJournalEntry], tally: Tally, *,
            dry_run: bool) -> None:  # fmt: skip
    """Undo a page of entries (newest first) and mark each. ``dry_run``: the registered handlers only classify;
    the generic rules still run (callers wrap a preview in a savepoint that is rolled back)."""
    from sonara.services.migrate import engine

    by_category: dict[str, list[MigrationJournalEntry]] = defaultdict(list)
    for entry in page:
        by_category[entry.category or ""].append(entry)
    states: dict[str, list[uuid.UUID]] = defaultdict(list)
    for category, entries in by_category.items():
        handler = engine.handler_for(category) if category else None
        leftovers = entries
        if handler is not None and handler.rollback is not None:
            try:
                outcome = handler.rollback(db, original, list(entries), dry_run)
            except NotSupported:
                outcome = None
            if outcome is not None:
                done: set[uuid.UUID] = set()
                index = {e.id: e for e in entries}
                for state, ids in (("reverted", outcome.reverted), ("kept_modified", outcome.kept_modified),
                                   ("kept_referenced", outcome.kept_referenced), ("review", outcome.review)):  # fmt: skip
                    for entry_id in ids:
                        found = index.get(entry_id)
                        if found is None or entry_id in done:
                            continue
                        entry = found
                        done.add(entry_id)
                        states[state].append(entry_id)
                        label = _OUTCOME_OF[state] or ("restored" if entry.op in ("updated", "replaced") else
                                                       "unlinked" if entry.op == "linked" else "removed")  # fmt: skip
                        tally.add(entry, label)
                        if entry.storage_job_id is not None:
                            tally.storage_jobs.add(str(entry.storage_job_id))
                for note in outcome.notes:
                    tally.note(note)
                leftovers = [e for e in entries if e.id not in done]
        for entry in leftovers:
            savepoint = db.begin_nested()
            try:
                state = generic_entry(db, original, entry, tally)
                savepoint.commit()
            except IntegrityError:  # something refers to it through a key the rules didn't see: keep it
                savepoint.rollback()
                tally.add(entry, "kept_referenced")
                state = "kept_referenced"
            states[state].append(entry.id)
    for state, ids in states.items():
        journal.mark_reverted(db, ids, state)
    db.flush()


# --- preview ----------------------------------------------------------------------------------------------------


def _event_count(db: Session, original: MigrationJob) -> int:
    return int(db.scalar(select(func.count()).select_from(ListeningEvent)
                         .where(ListeningEvent.migration_job_id == original.id)) or 0)  # fmt: skip


def _aggregate_rows(db: Session, original: MigrationJob) -> int:
    return int(db.scalar(select(func.count()).select_from(ImportedPlayStatistic)
                         .where(ImportedPlayStatistic.job_id == original.id)) or 0)  # fmt: skip


def _aggregate_query(original: MigrationJob) -> Any:
    query = select(ImportedPlayStatistic.id).where(ImportedPlayStatistic.job_id == original.id)
    if original.started_at is not None:
        query = query.where(ImportedPlayStatistic.created_at >= original.started_at)
    return query


def rollback_preview(db: Session, job: MigrationJob, by: User) -> dict[str, Any]:
    """What rolling ``job`` back would remove, restore, keep (and why) and leave for review. Writes nothing: the
    classification runs inside a savepoint that is always rolled back."""
    blocked = _check(db, job, by)
    pending = int(db.scalar(select(func.count()).select_from(MigrationJournalEntry).where(
        MigrationJournalEntry.job_id == job.id, MigrationJournalEntry.reverted_at.is_(None))) or 0)  # fmt: skip
    tally = Tally()
    classified = 0
    savepoint = db.begin_nested()
    try:
        while classified < PREVIEW_DETAIL:
            page = journal.entries(db, job.id, pending_only=True, newest_first=True,
                                   limit=min(PAGE, PREVIEW_DETAIL - classified))  # fmt: skip
            if not page:
                break
            process(db, job, page, tally, dry_run=True)
            classified += len(page)
    finally:
        savepoint.rollback()
    rest: dict[str, dict[str, int]] = {}
    if classified < pending:
        for table, ops in journal.summary(db, job.id).items():
            rest[table] = dict(ops)
        tally.note("This migration journaled a lot: the first entries were checked one by one, the rest are counted "
                   "per table (the rollback checks each of them the same way).")  # fmt: skip
    events_count = _event_count(db, job)
    aggregates = len(list(db.scalars(_aggregate_query(job).limit(100_000))))
    if aggregates:
        tally.note("Play counts this import added are removed, and the play statistics they raised are counted "
                   "again without them.")  # fmt: skip
    return {
        "job_id": job.id, "rollbackable": blocked is None, "blocked": blocked,
        "blocked_reason": _BLOCKED.get(blocked) if blocked else None,
        "entries": pending, "classified": classified, "complete": classified >= pending,
        **tally.counts(), "by_table": tally.by_table, "unclassified_by_table": rest,
        "events": {"count": events_count, "removable": True},
        "aggregates": aggregates, "storage_jobs": len(tally.storage_jobs), "examples": tally.examples,
        "notes": [*tally.notes, "Source files and the source itself are never touched."],
    }  # fmt: skip


# --- the rollback job -------------------------------------------------------------------------------------------


def request_rollback(db: Session, job: MigrationJob, by: User) -> MigrationJob:
    """Queue a ``rollback`` job for ``job`` (409 when it can't run now: still running, nothing left, the source
    busy)."""
    blocked = _check(db, job, by)
    if blocked is not None:
        raise Conflict(_BLOCKED[blocked], details={"reason": blocked})
    from sonara.services.migrate import engine

    rollback_job = engine.create_kind_job(db, kind="rollback", owner=by, source_id=job.source_id, plan_id=job.plan_id,
                                          rollback_of=job, params={"rollback_of": str(job.id)})  # fmt: skip
    audit.record(db, "migration.rollback_requested", actor=by, target_type="migration_job", target_id=job.id,
                 details={"rollback_job_id": str(rollback_job.id)})  # fmt: skip
    return rollback_job


def _review_items(db: Session, job: MigrationJob, original: MigrationJob, entries: Iterable[MigrationJournalEntry]
                  ) -> int:  # fmt: skip
    if original.source_id is None:
        return 0
    from sonara.services.migrate import reviews

    made = int((job.intent or {}).get("review_items", 0))
    added = 0
    owner = original.owner_id or job.owner_id
    if owner is None:
        return 0
    for entry in entries:
        if made + added >= REVIEW_ITEMS_MAX:
            break
        reviews.add(db, job=original, source_id=original.source_id, owner_id=owner, kind="rollback_conflict",
                    source_key=f"rollback:{entry.target_table}:{entry.target_id}"[:512], category=entry.category,
                    payload={"table": entry.target_table, "target_id": entry.target_id, "op": entry.op,
                             "rollback_job_id": str(job.id)}, actions=["skip", "defer"])  # fmt: skip
        added += 1
    if added:
        job.intent = {**(job.intent or {}), "review_items": made + added}
    return added


def _forget_mappings(db: Session, original: MigrationJob) -> int:
    """Mappings of rows the rollback removed: undecided ones are deleted (a later run imports the items again), a
    person's decisions stay with their destination cleared."""
    reverted = select(MigrationJournalEntry.target_id).where(
        MigrationJournalEntry.job_id == original.id, MigrationJournalEntry.op == "created",
        MigrationJournalEntry.revert_state == "reverted")  # fmt: skip
    by_entry = select(MigrationJournalEntry.mapping_id).where(
        MigrationJournalEntry.job_id == original.id, MigrationJournalEntry.op == "created",
        MigrationJournalEntry.revert_state == "reverted", MigrationJournalEntry.mapping_id.isnot(None))  # fmt: skip
    affected = (MigrationSourceMapping.id.in_(by_entry)) | (
        (MigrationSourceMapping.job_id == original.id) & MigrationSourceMapping.dest_id.isnot(None)
        & func.cast(MigrationSourceMapping.dest_id, text_type()).in_(reverted))  # fmt: skip
    removed = db.execute(
        delete(MigrationSourceMapping).where(affected, MigrationSourceMapping.decision.is_(None))
    )
    db.execute(update(MigrationSourceMapping).where(affected, MigrationSourceMapping.decision.isnot(None))
               .values(dest_id=None, dest_type=None))  # fmt: skip
    return int(getattr(removed, "rowcount", 0) or 0)


def run_job(db: Session, job: MigrationJob) -> str:
    """The ``rollback`` job runner (``engine.KIND_RUNNERS``): "done" or "stopped" (``engine.keep_going``). Phases
    (``job.intent["phase"]``): ``journal`` → ``events`` → ``aggregates`` → ``storage`` → ``finish``; each resumes
    where it stopped."""
    from sonara.services.migrate import engine

    original = db.get(MigrationJob, job.rollback_of_id) if job.rollback_of_id else None
    if original is None:
        raise Conflict("The migration to roll back is gone.", details={"reason": "no_job"})
    intent = dict(job.intent or {})
    phase = intent.get("phase") or "journal"
    if phase == "journal":
        while True:
            page = journal.entries(db, original.id, pending_only=True, newest_first=True, limit=PAGE)
            if not page:
                break
            tally = Tally()
            process(db, original, page, tally, dry_run=False)
            _review_items(db, job, original, tally.review_entries)
            job.counters = tally.merge_into(job.counters or {})
            storage = sorted(set(intent.get("storage_jobs", [])) | tally.storage_jobs)
            notes = list(dict.fromkeys(list(intent.get("notes", [])) + tally.notes))[:50]
            intent = {**dict(job.intent or {}), "phase": "journal", "storage_jobs": storage, "notes": notes}
            job.intent = intent
            db.flush()
            if not engine.keep_going(db, job):
                return "stopped"
        intent = {**dict(job.intent or {}), "phase": "events"}
        job.intent = intent
        db.flush()
        if not engine.keep_going(db, job):
            return "stopped"
    if intent.get("phase") == "events":
        from sonara.services.migrate import history

        # imported plays aren't journaled row by row: they go by ``migration_job_id`` whether or not the job has
        # journal entries (statistics, stale Rewind marks and smart playlists follow; idempotent)
        notes = list(intent.get("notes", []))
        removed = history.remove_job_events(db, original)
        counters = dict(job.counters or {})
        counters["events_removed"] = int(counters.get("events_removed", 0)) + int(removed or 0)
        job.counters = counters
        intent = {**dict(job.intent or {}), "phase": "aggregates", "notes": notes[:50]}
        job.intent = intent
        db.flush()
        if not engine.keep_going(db, job):
            return "stopped"
    if intent.get("phase") == "aggregates":
        # play counts the job created aren't journaled either: the play_counts handler removes them by ``job_id`` and
        # rebuilds the statistics they raised, whether or not the job has journal entries
        before = _aggregate_rows(db, original)
        notes = list(intent.get("notes", []))
        handler = engine.handler_for("play_counts")
        if before and handler is not None and handler.rollback is not None:
            outcome = handler.rollback(db, original, [], False)
            notes.extend(outcome.notes)
        counters = dict(job.counters or {})
        counters["aggregates_removed"] = int(counters.get("aggregates_removed", 0)) + max(
            0, before - _aggregate_rows(db, original)
        )
        job.counters = counters
        intent = {**dict(job.intent or {}), "phase": "storage", "notes": list(dict.fromkeys(notes))[:50]}
        job.intent = intent
        db.flush()
        if not engine.keep_going(db, job):
            return "stopped"
    if intent.get("phase") == "storage":
        intent = _storage_phase(db, job, intent)
        job.intent = {**intent, "phase": "finish"}
        db.flush()
        if not engine.keep_going(db, job):
            return "stopped"
    _finish(db, job, original)
    return "done"


def _storage_phase(db: Session, job: MigrationJob, intent: dict[str, Any]) -> dict[str, Any]:
    from sonara.models import StorageMigrationJob
    from sonara.services.storage.jobs import migration as storage_migration

    done = set(intent.get("storage_done", []))
    notes = list(intent.get("notes", []))
    actor = db.get(User, job.owner_id) if job.owner_id else None
    for storage_id in intent.get("storage_jobs", []):
        if storage_id in done:
            continue
        storage_job = db.get(StorageMigrationJob, uuid.UUID(storage_id))
        done.add(storage_id)
        if storage_job is None:
            notes.append(
                "A storage copy job of this migration was already cleaned up; its files stay where they are."
            )
            continue
        try:
            with db.begin_nested():
                storage_migration.rollback(db, storage_job, actor=actor)
        except Conflict as exc:
            notes.append(safe_message(exc.message, 300))
    return {**intent, "storage_done": sorted(done), "notes": list(dict.fromkeys(notes))[:50]}


def _finish(db: Session, job: MigrationJob, original: MigrationJob) -> None:
    forgotten = _forget_mappings(db, original)
    counters = dict(job.counters or {})
    counters["mappings_forgotten"] = forgotten
    job.counters = counters
    left = journal.has_entries(db, original.id)
    kept = int(counters.get("kept_modified", 0)) + int(counters.get("kept_referenced", 0))
    review = int(counters.get("review", 0))
    complete = not left and kept == 0 and review == 0 and not int(counters.get("events_kept", 0))
    summary = {"rollback_job_id": str(job.id), "finished_at": utcnow().isoformat(), "complete": complete,
               **{k: int(counters.get(k, 0)) for k in ("removed", "restored", "unlinked", "kept_modified",
                                                       "kept_referenced", "review", "events_removed", "events_kept",
                                                       "aggregates_removed", "mappings_forgotten")},
               "notes": list((job.intent or {}).get("notes", []))[:50]}  # fmt: skip
    original.report = {**dict(original.report or {}), "rollback": summary}
    if complete:
        original.state = "rolled_back"
    job.intent = {**dict(job.intent or {}), "phase": "done", "complete": complete}
    db.flush()
    events.emit(db, "migration.rollback_completed", job,
                {"rollback_of_id": original.id, "removed": int(counters.get("removed", 0)),
                 "restored": int(counters.get("restored", 0)), "kept": kept, "review": review})  # fmt: skip
    events.notify(db, job, "rollback_completed")
    actor = db.get(User, job.owner_id) if job.owner_id else None
    audit.record(db, "migration.rollback", actor=actor, target_type="migration_job", target_id=original.id,
                 details={"rollback_job_id": str(job.id), "removed": int(counters.get("removed", 0)),
                          "restored": int(counters.get("restored", 0)), "kept": kept, "review": review,
                          "complete": complete})  # fmt: skip


__all__ = ["NEVER_DELETE", "OWNED_CHILDREN", "PAGE", "PREVIEW_DETAIL", "Tally", "can_rollback", "generic_entry",
           "process", "request_rollback", "rollback_preview", "run_job"]  # fmt: skip
