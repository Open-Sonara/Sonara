"""Imported play counts (builder MH; decisions §10, spec §54.22): ``imported_play_statistics`` rows ("150 plays stay
150 plays"), never events; the combination rule in ``privacy.rebuild_track_statistics`` (never a sum of sources).
MH registers ``play_counts``.

* One row per person, source and recording (``source_key``), upserted: a later run with a newer ``as_of`` updates the
  row (journaled ``updated`` with the previous values, so rollback can restore them); an older or identical report
  never overwrites a newer one. A row keeps the job that created it (``job_id``).
* The recording is resolved through ``identity.resolve`` (until identity matching is built every row stays
  unmatched, with its names and a reference recording when references exist); per-track statistics combine the
  counts with listening events as ``max(events, count + events after as_of)``, so a count never adds to plays the
  same source also imported as events (``events_imported`` notes when the plan imports both).
* Counts are never turned into listening events and never appear in a period's statistics or Rewind (they have no
  dates); statistics' ``coverage`` reports them apart.
* Other builders call :func:`write_aggregates` from their own handlers (iTunes, beets, Subsonic, Jellyfin, Plex):
  it works for whatever category the stage runs.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import Table, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import ImportedPlayStatistic, MigrationJob, MigrationJournalEntry, User
from sonara.services.migrate import context as mctx
from sonara.services.migrate import plans
from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.adapters.history_common import SkippedItem
from sonara.services.migrate.base import NotSupported
from sonara.services.migrate.engine import (
    BatchResult,
    PreviewContext,
    RollbackOutcome,
    StageContext,
    register_category,
)
from sonara.services.migrate.records import AggregateRecord, TrackRecord

TABLE = "imported_play_statistics"
MAX_COUNT = 10_000_000
SNAPSHOT_MAX = 500
FUTURE_SLACK = timedelta(days=1)
# what an update can change (and rollback restores)
FIELDS = ("track_id", "external_recording_id", "play_count", "skip_count", "first_played_at", "last_played_at",
          "listened_ms", "as_of", "events_imported", "title_snapshot", "artist_snapshot", "album_snapshot")  # fmt: skip


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


@dataclass(slots=True)
class _Row:
    record: AggregateRecord
    key: str
    as_of: datetime
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None


def _checked(records: Iterable[Any], result: BatchResult, now: datetime) -> list[_Row]:
    rows: dict[str, _Row] = {}
    for number, record in enumerate(records, start=1):
        if isinstance(record, SkippedItem):
            result.skipped += 1
            continue
        if not isinstance(record, AggregateRecord):
            result.fail(f"#{number}", "Not a play count record.", type(record).__name__)
            continue
        key = str(record.source_key or "")[:512]
        if not key:
            result.fail(f"#{number}", "The play count has no recording id at its source.", "AggregateRecord")
            continue
        as_of = _aware(record.as_of)
        if as_of is None or as_of > now + FUTURE_SLACK:
            result.fail(key, "The date of the counts is missing or in the future.", "AggregateRecord")
            continue
        counts = (record.play_count, record.skip_count, record.listened_ms or 0)
        if any(not isinstance(c, int) or isinstance(c, bool) or c < 0 for c in counts):
            result.fail(key, "Play counts must be whole numbers, zero or more.", "AggregateRecord")
            continue
        if record.play_count > MAX_COUNT or record.skip_count > MAX_COUNT:
            result.fail(key, "The play count is implausibly large.", "AggregateRecord")
            continue
        previous = rows.get(key)
        if previous is not None:
            result.skipped += 1  # listed twice in one batch: the newer report wins
            if previous.as_of >= as_of:
                continue
        rows[key] = _Row(record=record, key=key, as_of=as_of)
    return list(rows.values())


def _resolve(ctx: StageContext, rows: list[_Row]) -> None:
    from sonara.services.migrate import identity, references

    distinct: dict[str, TrackRecord] = {}
    for row in rows:
        distinct.setdefault(row.record.track.source_id or row.key, row.record.track)
    keys = list(distinct)
    try:
        resolutions: list[Any] = list(identity.resolve(ctx.db, ctx.source, [distinct[k] for k in keys],
                                                       source_user_id=ctx.scope.source_user_id, job=ctx.job))  # fmt: skip
    except NotSupported:
        resolutions = [None] * len(keys)
    by_key = dict(zip(keys, resolutions, strict=False))
    reference_ids: dict[str, uuid.UUID | None] = {}
    references_built = True
    for row in rows:
        key = row.record.track.source_id or row.key
        resolution = by_key.get(key)
        if resolution is not None and resolution.usable():
            row.track_id = resolution.track_id
            continue
        if resolution is not None and resolution.external_recording_id is not None:
            row.external_recording_id = resolution.external_recording_id
            continue
        if key not in reference_ids and references_built:
            try:
                reference_ids[key] = references.reference_recording(ctx.db, row.record.track)
            except NotSupported:
                references_built = False
        row.external_recording_id = reference_ids.get(key)


def _values(row: _Row, events_imported: bool) -> dict[str, Any]:
    record, track = row.record, row.record.track
    unmatched = row.track_id is None
    return {
        "track_id": row.track_id, "external_recording_id": row.external_recording_id if unmatched else None,
        "play_count": record.play_count, "skip_count": record.skip_count,
        "first_played_at": _aware(record.first_played_at), "last_played_at": _aware(record.last_played_at),
        "listened_ms": record.listened_ms, "as_of": row.as_of, "events_imported": events_imported,
        "title_snapshot": (track.title or "")[:SNAPSHOT_MAX] or None,
        "artist_snapshot": ", ".join(track.artists or [])[:SNAPSHOT_MAX] or None,
        "album_snapshot": (track.album or "")[:SNAPSHOT_MAX] or None,
    }  # fmt: skip


def write_aggregates(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Upsert ``AggregateRecord`` s as ``imported_play_statistics`` rows for ``ctx.scope.user_id``."""
    db, source, job = ctx.db, ctx.source, ctx.job
    result = BatchResult()
    user_id = ctx.user_id
    if user_id is None:
        for number, record in enumerate(records, start=1):
            result.fail(str(getattr(record, "source_key", "") or f"#{number}"),
                        "No Sonara account to import these play counts into.", "AggregateRecord")  # fmt: skip
        return result
    user = db.get(User, user_id)
    if user is None or not user.history_enabled:
        result.skipped += len(records)
        result.fail(
            "play_counts", "Listening history is turned off for this account; no play counts were imported."
        )
        return result
    rows = _checked(records, result, utcnow())
    if not rows:
        return result
    events_imported = "history" in plans.enabled_categories(ctx.plan) if ctx.plan is not None else False
    with mctx.historical():
        _resolve(ctx, rows)
        result.matched += sum(1 for r in rows if r.track_id is not None)
        existing = {e.source_key: e for e in db.scalars(select(ImportedPlayStatistic).where(
            ImportedPlayStatistic.user_id == user_id, ImportedPlayStatistic.source_id == source.id,
            in_values(ImportedPlayStatistic.source_key, [r.key for r in rows])))}  # fmt: skip
        new: list[dict[str, Any]] = []
        for row in rows:
            values = _values(row, events_imported)
            current = existing.get(row.key)
            if current is None:
                new.append({"id": uuid.uuid4(), "user_id": user_id, "source_id": source.id, "source_key": row.key,
                            "job_id": job.id, **values})  # fmt: skip
                continue
            current_as_of = _aware(current.as_of)
            if current_as_of is not None and current_as_of > row.as_of:
                result.skipped += 1  # an older report never overwrites a newer one
                continue
            before = {name: getattr(current, name) for name in FIELDS}
            if all(before[name] == values[name] for name in FIELDS if name != "as_of") or (
                    current.track_id is not None and values["track_id"] is None
                    and all(before[n] == values[n] for n in ("play_count", "skip_count", "listened_ms",
                                                             "first_played_at", "last_played_at"))):  # fmt: skip
                result.skipped += 1  # nothing new (a match made since is kept)
                continue
            if current.track_id is not None and values["track_id"] is None:
                # keep a decided match
                values["track_id"], values["external_recording_id"] = current.track_id, None
            ctx.journal("updated", TABLE, current.id, before=before)
            for name, value in values.items():
                setattr(current, name, value)
            current.sealed_after = None  # summarized plays after ``as_of`` are counted by their days again
            result.merged += 1
        if new:
            table = cast(Table, ImportedPlayStatistic.__table__)  # Core executemany: one statement, paged
            created = db.execute(
                insert(table).on_conflict_do_nothing(index_elements=["user_id", "source_id", "source_key"])
                .returning(table.c.id), new
            ).all()  # fmt: skip
            result.imported += len(created)
            result.skipped += len(new) - len(created)
        db.flush()
    return result


# --- after a pass, rollback --------------------------------------------------------------------------------------------


def finish(ctx: StageContext) -> None:
    """After a person's pass: their per-track statistics for this source's counts are rebuilt once (chunked)."""
    from sonara.services.migrate.history import after_history_change

    user_id = ctx.user_id
    if user_id is None:
        return
    track_ids = [t for t in ctx.db.scalars(select(ImportedPlayStatistic.track_id).where(
        ImportedPlayStatistic.user_id == user_id, ImportedPlayStatistic.source_id == ctx.source.id,
        ImportedPlayStatistic.track_id.isnot(None)).distinct()) if t is not None]  # fmt: skip
    after_history_change(ctx.db, user_id, track_ids=track_ids, spans=[], commit=True)


def _changed_since(db: Session, job: MigrationJob, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Rows a later job updated (their current values aren't this job's any more)."""
    if not ids:
        return set()
    keys = [str(i) for i in ids]
    found = db.scalars(select(MigrationJournalEntry.target_id).where(
        MigrationJournalEntry.target_table == TABLE, MigrationJournalEntry.op == "updated",
        MigrationJournalEntry.job_id != job.id, MigrationJournalEntry.created_at > job.created_at,
        in_values(MigrationJournalEntry.target_id, keys)))  # fmt: skip
    return {uuid.UUID(k) for k in found}


def remove_job_rows(db: Session, job: MigrationJob) -> tuple[int, int, set[tuple[uuid.UUID, uuid.UUID]]]:
    """Rollback: delete the rows a job created, except ones a later job updated since. Returns (deleted, kept,
    {(user id, track id)} whose statistics need rebuilding)."""
    rows = list(db.execute(select(ImportedPlayStatistic.id, ImportedPlayStatistic.user_id,
                                  ImportedPlayStatistic.track_id).where(ImportedPlayStatistic.job_id == job.id)))  # fmt: skip
    kept = _changed_since(db, job, [r[0] for r in rows])
    doomed = [r for r in rows if r[0] not in kept]
    for start in range(0, len(doomed), 1000):
        db.execute(delete(ImportedPlayStatistic).where(
            in_values(ImportedPlayStatistic.id, [r[0] for r in doomed[start : start + 1000]])))  # fmt: skip
    touched = {(r[1], r[2]) for r in doomed if r[2] is not None}
    return len(doomed), len(kept), touched


def rollback(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> RollbackOutcome:
    """Rollback of ``play_counts``: rows the job created are deleted (unless a later job updated them), rows it
    updated get their previous values back (unless changed again since)."""
    from sonara.services import privacy

    outcome = RollbackOutcome()
    created = int(db.scalar(select(ImportedPlayStatistic.id).where(ImportedPlayStatistic.job_id == job.id)
                            .limit(1)) is not None)  # fmt: skip
    touched: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for entry in entries:
        if entry.op != "updated" or entry.target_table != TABLE:
            continue
        try:
            row = db.get(ImportedPlayStatistic, uuid.UUID(entry.target_id))
        except ValueError:
            row = None
        if row is None:
            outcome.reverted.append(entry.id)  # already gone
            continue
        if _changed_since(db, job, [row.id]):
            outcome.kept_modified.append(entry.id)
            continue
        if not dry_run:
            before = dict(entry.before or {})
            if row.track_id is not None:
                touched.add((row.user_id, row.track_id))
            for name in FIELDS:
                if name in before:
                    setattr(row, name, _restore(name, before[name]))
            if row.track_id is not None:
                touched.add((row.user_id, row.track_id))
        outcome.reverted.append(entry.id)
    if dry_run:
        if created:
            outcome.notes.append("Play counts this import added are removed.")
        return outcome
    db.flush()
    deleted, kept, gone = remove_job_rows(db, job)
    touched |= gone
    if deleted:
        outcome.notes.append(f"{deleted:,} imported play counts were removed.")
    if kept:
        outcome.notes.append(f"{kept:,} play counts were kept: a later import updated them.")
    by_user: dict[uuid.UUID, set[uuid.UUID]] = {}
    for user_id, track_id in touched:
        by_user.setdefault(user_id, set()).add(track_id)
    for user_id, track_ids in by_user.items():
        privacy.rebuild_track_statistics(db, user_id, track_ids)
    return outcome


def _restore(name: str, value: Any) -> Any:
    if value is None:
        return None
    if name in ("track_id", "external_recording_id"):
        return uuid.UUID(str(value))
    if name in ("first_played_at", "last_played_at", "as_of"):
        return datetime.fromisoformat(str(value))
    return value


# --- preview -------------------------------------------------------------------------------------------------------------


def estimate(pctx: PreviewContext) -> CategoryEstimate:
    """The adapter's counts, and what a re-run would update."""
    est = pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, dict(pctx.options.get("options") or {}))
    est.category = pctx.category
    scope = next((u for u in pctx.users if u.user_id is not None), None)
    if scope is not None and scope.user_id is not None:
        user = pctx.db.get(User, scope.user_id)
        if user is not None and not user.history_enabled:
            est.warnings.append("Listening history is turned off for this account: no play counts will be imported "
                                "until it's turned on (Settings, Privacy).")  # fmt: skip
        stored = pctx.db.scalar(select(ImportedPlayStatistic.id).where(
            ImportedPlayStatistic.user_id == scope.user_id, ImportedPlayStatistic.source_id == pctx.source.id
        ).limit(1))  # fmt: skip
        if stored is not None:
            est.warnings.append("Play counts from this source were imported before: newer counts replace them, older "
                                "ones are left as they are.")  # fmt: skip
    est.warnings.append("Play counts are kept as counts: they raise each track's play count (never above what the "
                        "source and later plays add up to) but aren't plays with dates, so they're not in listening "
                        "history, period statistics or Rewind.")  # fmt: skip
    return est


register_category("play_counts", estimate=estimate, apply=write_aggregates, finish=finish, rollback=rollback)


__all__ = ["estimate", "finish", "remove_job_rows", "rollback", "write_aggregates"]
