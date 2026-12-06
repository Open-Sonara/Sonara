"""Cutover (builder MP; decisions §15, spec §54.34): a checklist per plan and "Final sync" / "Mark as cut over"
(records the time; never touches the source).

Each item is ``{key, label, state, detail}`` with ``state`` ``ok`` (nothing to do), ``attention`` (look before you
stop using the old app) or ``unknown`` (Sonara can't tell yet, e.g. nothing was imported). "Final sync" is an ordinary
sync (``POST /plans/{id}/sync``); marking a plan as cut over only records who and when.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    MigrationJob,
    MigrationJobStage,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSource,
    MigrationSourceMapping,
    Track,
    User,
)
from sonara.models.migrate import REVIEW_OPEN
from sonara.services import audit
from sonara.services.migrate import plans

DONE = ("completed", "completed_with_errors")
_PLAYLIST_REVIEWS = ("unmatched_recording", "playlist_conflict", "unresolved_path", "unavailable_file")


def _item(key: str, label: str, state: str, detail: str) -> dict[str, Any]:
    return {"key": key, "label": label, "state": state, "detail": detail}


def _jobs(db: Session, plan: MigrationPlan) -> list[MigrationJob]:
    return list(db.scalars(select(MigrationJob).where(MigrationJob.plan_id == plan.id,
                                                      MigrationJob.kind.in_(("import", "sync")),
                                                      MigrationJob.state.in_(DONE))
                           .order_by(MigrationJob.finished_at.desc())))  # fmt: skip


def _date(value: Any) -> str:
    return value.strftime("%Y-%m-%d %H:%M UTC") if value is not None else "never"


def _media(db: Session, plan: MigrationPlan, source: MigrationSource, wanted: list[str]) -> dict[str, Any]:
    label = "Media available"
    if not ({"media", "library"} & set(wanted)):
        return _item("media", label, "ok", "No audio files are part of this migration.")
    tracks = select(MigrationSourceMapping.dest_id).where(
        MigrationSourceMapping.source_id == source.id, MigrationSourceMapping.entity_type == "track",
        MigrationSourceMapping.dest_id.isnot(None))  # fmt: skip
    total = int(db.scalar(select(func.count()).select_from(Track).where(Track.id.in_(tracks))) or 0)
    if not total:
        return _item(
            "media", label, "unknown", "No recordings were matched or imported from this source yet."
        )
    missing = int(db.scalar(select(func.count()).select_from(Track).outerjoin(
        AudioFile, AudioFile.id == Track.primary_audio_file_id).where(
        Track.id.in_(tracks), (AudioFile.id.is_(None)) | (AudioFile.status != "present"))) or 0)  # fmt: skip
    if missing:
        return _item("media", label, "attention", f"{missing:,} of {total:,} recordings from this source have no "
                                                  "playable file in Sonara.")  # fmt: skip
    return _item("media", label, "ok", f"All {total:,} recordings from this source have a playable file.")


def _reviews(db: Session, source: MigrationSource, kinds: tuple[str, ...] | None = None) -> int:
    query = select(func.count()).select_from(MigrationReviewItem).where(
        MigrationReviewItem.source_id == source.id, MigrationReviewItem.state.in_(REVIEW_OPEN))  # fmt: skip
    if kinds is not None:
        query = query.where(MigrationReviewItem.kind.in_(kinds))
    return int(db.scalar(query) or 0)


def _stage_state(db: Session, jobs: list[MigrationJob], category: str) -> str | None:
    """The best outcome a category's apply stage had in the plan's finished runs."""
    states = list(db.scalars(select(MigrationJobStage.state).where(
        MigrationJobStage.job_id.in_([j.id for j in jobs]), MigrationJobStage.category == category,
        MigrationJobStage.stage == "apply")))  # fmt: skip
    for wanted in ("completed", "completed_with_errors", "failed", "skipped"):
        if wanted in states:
            return wanted
    return None


def checklist(db: Session, plan: MigrationPlan, by: User) -> list[dict[str, Any]]:
    """``[{key, label, state: ok|attention|unknown, detail}]``: media available, playlists resolved, history imported,
    accounts mapped, storage reachable, open reviews, changes since the first import."""
    if not plans.can_see(by, plan):
        raise Forbidden("This plan isn't yours.")
    source = db.get(MigrationSource, plan.source_id) if plan.source_id else None
    if source is None:
        raise Conflict("This plan's source was removed.", details={"reason": "no_source"})
    wanted = plans.enabled_categories(plan)
    jobs = _jobs(db, plan)
    items = [_media(db, plan, source, wanted)]

    label = "Playlists resolved"
    if not ({"playlists", "smart_playlists"} & set(wanted)):
        items.append(_item("playlists", label, "ok", "Playlists aren't part of this migration."))
    else:
        state = _stage_state(db, jobs, "playlists") or _stage_state(db, jobs, "smart_playlists")
        open_items = _reviews(db, source, _PLAYLIST_REVIEWS)
        unmatched = int(db.scalar(select(func.count()).select_from(MigrationSourceMapping).where(
            MigrationSourceMapping.source_id == source.id, MigrationSourceMapping.entity_type == "playlist_entry",
            MigrationSourceMapping.state.in_(("unmatched", "review", "conflicting")))) or 0)  # fmt: skip
        if state is None:
            items.append(_item("playlists", label, "unknown", "Playlists haven't been imported yet."))
        elif open_items or unmatched or state != "completed":
            items.append(_item("playlists", label, "attention",
                               f"{unmatched:,} playlist entries aren't matched to a recording; {open_items:,} items "
                               "wait for review."))  # fmt: skip
        else:
            items.append(_item("playlists", label, "ok", "Every playlist entry is matched."))

    label = "History imported"
    if "history" not in wanted and "play_counts" not in wanted:
        items.append(_item("history", label, "ok", "Listening history isn't part of this migration."))
    else:
        states = [s for s in (_stage_state(db, jobs, "history"), _stage_state(db, jobs, "play_counts")) if s]
        if not states:
            items.append(_item("history", label, "unknown", "Listening history hasn't been imported yet."))
        elif all(s == "completed" for s in states):
            items.append(_item("history", label, "ok", "Listening history was imported."))
        else:
            items.append(_item("history", label, "attention", "Some listening history wasn't imported (see the "
                                                              "migration report)."))  # fmt: skip

    label = "Accounts mapped"
    mapped = plans.user_mappings(db, plan)
    open_accounts = [m for m in mapped if m.action != "exclude" and m.user_id is None]
    if source.scope == "personal":
        items.append(_item("accounts", label, "ok", "Your own data goes into your account."))
    elif not mapped:
        items.append(_item("accounts", label, "unknown", "No source accounts are mapped to Sonara accounts."))
    elif open_accounts:
        items.append(_item("accounts", label, "attention", f"{len(open_accounts):,} source accounts don't have a "
                                                           "Sonara account yet."))  # fmt: skip
    else:
        items.append(_item("accounts", label, "ok", f"{len(mapped):,} source accounts are mapped."))

    label = "Storage reachable"
    if source.storage_location_id is None and plan.media_mode not in ("copy", "move", "cloud"):
        items.append(_item("storage", label, "ok", "This migration doesn't use Sonara Storage."))
    else:
        from sonara.models import StorageLocation

        location = db.get(StorageLocation, source.storage_location_id) if source.storage_location_id else None
        if location is None:
            items.append(
                _item("storage", label, "unknown", "Check Storage for the locations your copies went to.")
            )
        elif not location.enabled:
            items.append(_item("storage", label, "attention", f"The storage location “{location.name}” is "
                                                              "turned off."))  # fmt: skip
        else:
            items.append(_item("storage", label, "ok", f"The storage location “{location.name}” is on."))

    open_total = _reviews(db, source)
    items.append(_item("reviews", "Open reviews", "attention" if open_total else "ok",
                       f"{open_total:,} items wait for your decision." if open_total else "Nothing waits for review."))  # fmt: skip

    label = "Changes since the first import"
    if not jobs:
        items.append(_item("changes", label, "unknown", "Nothing has been imported from this source yet."))
    else:
        first = min((j.finished_at for j in jobs if j.finished_at), default=None)
        last_sync = next((j.finished_at for j in jobs if j.kind == "sync"), None)
        removed = int(db.scalar(select(func.count()).select_from(MigrationSourceMapping).where(
            MigrationSourceMapping.source_id == source.id, MigrationSourceMapping.removed_at.isnot(None))) or 0)  # fmt: skip
        detail = (f"First imported {_date(first)}; last synchronized {_date(last_sync)}. "
                  f"{removed:,} items were removed at the source since (nothing was deleted in Sonara).")  # fmt: skip
        items.append(_item("changes", label, "attention" if removed or last_sync is None else "ok", detail))
    return items


def mark_cut_over(db: Session, plan: MigrationPlan, by: User) -> MigrationPlan:
    """Record that the person stopped using the old app (who and when). Never touches the source; a scheduled sync
    keeps running until it's set back to manual."""
    if plan.owner_id != by.id and not by.has_permission("migration.manage"):
        raise Forbidden("Only the plan's owner or an administrator can mark it as cut over.")
    if not _jobs(db, plan):
        raise Conflict("Import from this source at least once before marking it as cut over.",
                       details={"reason": "nothing_imported"})  # fmt: skip
    plan.cutover_at, plan.cutover_by_id = utcnow(), by.id
    plans.touch(plan)
    audit.record(db, "migration.cutover", actor=by, target_type="migration_plan", target_id=plan.id,
                 details={"source_id": str(plan.source_id) if plan.source_id else None})  # fmt: skip
    db.flush()
    return plan


__all__ = ["checklist", "mark_cut_over"]
