"""Dashboards and reports in the Vault: the recycle bin, single ones from a recovery point, and what a restored server
closes.

**The recycle bin** holds the dashboard or report itself. Runs of a report go when it is deleted (their numbers are somebody's
listening), except for those kept on purpose: these are its runs again when it comes back.

**What comes back asks first.** A report that ran by itself comes back paused (:data:`PAUSED`), and its owner turns it on.
Who gets it: from the bin, everybody who got it and still has an account; from a recovery point, nobody but those who said
they don't want it, because who was taken off the list since isn't written down anywhere.

**One that is still there** (:func:`apply`) gets its content back from a recovery point, never its recipients, and stays the
default or not, as it is now.

**A restored server** is an old state of what people share. Links without an account, shares with people here, public pages and
what others read of finished reports are closed while the rows are loaded (``services/backup.AFTER_RESTORE``, on every way to restore), and
:func:`after_recovery` pauses the reports that go to others or whose owner may no longer make them. Nobody is told
about somebody's listening again until that person says so.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from sonara.models import InsightsDashboard, InsightsReport, InsightsReportRecipient, User

__all__ = ["PAUSED", "TYPES", "after_bin_restore", "after_recovery", "apply", "before_bin_restore", "deleted_setups",
           "forget_bin", "relationships", "undo"]  # fmt: skip

TYPES: dict[str, Any] = {"insights_dashboard": InsightsDashboard, "insights_report": InsightsReport}
# ``insights_reports.last_error`` of a report that came back, until it is turned on again
PAUSED = "restored"
_CONTENT = {
    "insights_dashboards": ("name", "description", "icon", "config", "template_key", "origin"),
    "insights_reports": ("name", "description", "scope", "config", "schedule", "delivery", "formats", "keep_runs"),
}  # fmt: skip
_FROM_BIN = "It was restored from the recycle bin. Look over it, then turn it on again."
_FROM_POINT = "It was restored from a recovery point. Look over it and who gets it, then turn it on again."
_SERVER = (
    "The server was restored from a backup. Look over the report and who gets it, then turn it on again."
)


def relationships(db: Session, row: InsightsDashboard | InsightsReport) -> dict[str, Any]:
    """What the recycle bin shows about one."""
    config = row.config or {}
    parts = [config] if isinstance(row, InsightsReport) else list(config.get("sections") or [])
    found: dict[str, Any] = {
        "widgets": sum(len(p.get("widgets") or []) for p in parts if isinstance(p, dict))
    }
    if isinstance(row, InsightsReport):
        others = select(InsightsReportRecipient.user_id).where(InsightsReportRecipient.report_id == row.id,
                                                               InsightsReportRecipient.status == "active")  # fmt: skip
        found |= {"scheduled": row.schedule is not None, "recipients": len(db.scalars(others).all())}
    return found


def _pause(row: Any, why: str) -> bool:
    """Off until its owner turns it on. ``row``: a report, or its row in a snapshot. One without a schedule has nothing to pause."""
    from sonara.core.timeutil import utc_iso, utcnow

    get, put = (row.get, row.__setitem__) if isinstance(row, dict) else (
        lambda name: getattr(row, name), lambda name, value: setattr(row, name, value))  # fmt: skip
    if get("schedule") is None or not get("enabled"):
        return False
    put("enabled", False)
    put("last_error", {"code": PAUSED, "message": why, "at": utc_iso(utcnow())})
    return True


def _fits(db: Session, table: str, owner_id: uuid.UUID) -> None:
    """Conflict when the person has as many as the server allows."""
    from sonara.services.insights import dashboards, reports

    owner = db.get(User, owner_id)
    if owner is not None:
        (dashboards if table == "insights_dashboards" else reports)._room(db, owner)


def _ready(db: Session, snapshot: Any, *, why: str, everybody: bool) -> None:
    """A snapshot of one that is gone, made fit to come back."""
    for row in snapshot.rows("insights_dashboards"):
        taken = select(
            exists().where(
                InsightsDashboard.user_id == uuid.UUID(str(row["user_id"])), InsightsDashboard.is_default
            )
        )
        if row.get("is_default") and db.scalar(taken):
            row["is_default"] = False
    for row in snapshot.rows("insights_reports"):
        _pause(row, why)
    data = snapshot.tables.get("insights_report_recipients")
    if data is not None and data.rows:
        ids = [uuid.UUID(str(r["user_id"])) for r in data.rows]
        here = {str(i) for i in db.scalars(select(User.id).where(User.id.in_(ids)))}
        data.rows = [r for r in data.rows if str(r["user_id"]) in here and (everybody or r["status"] == "declined")]  # fmt: skip


def _told(db: Session, row: Any) -> None:
    from sonara.services.insights import signals

    if isinstance(row, InsightsDashboard):  # their other devices load it again
        signals.send(db, "dashboard_updated", row.user_id, dashboard_id=row.id, version=row.version)


# --- the recycle bin ------------------------------------------------------------------------------------------------------


def before_bin_restore(db: Session, entry: Any, snapshot: Any) -> None:
    if entry.owner_id is not None:
        _fits(db, snapshot.root_table, entry.owner_id)
    _ready(db, snapshot, why=_FROM_BIN, everybody=True)


def after_bin_restore(db: Session, entry: Any, row: Any, actor: User | None) -> None:
    from sonara.services.insights import report_schedule

    if isinstance(row, InsightsReport):
        report_schedule.sync(db, row)
    _told(db, row)


def forget_bin(db: Session, user_id: uuid.UUID, before: datetime | None = None) -> int:
    """ "Delete all my analytics" with the dashboards: also those in the recycle bin."""
    from sonara.services.vault import deletions

    return deletions.forget_bin(
        db, user_id, types=tuple(TYPES), before=before, why="It was deleted for good."
    )


def deleted_setups(db: Session) -> list[tuple[str, datetime]]:
    """Whose dashboards and reports were deleted for good, and when: those made before then don't come back from a
    recovery point."""
    from sonara.models import VaultDeletionRecord

    found: dict[str, datetime] = {}
    records = db.scalars(
        select(VaultDeletionRecord.subject).where(
            VaultDeletionRecord.kind == "insights_data",
            VaultDeletionRecord.subject["dashboards"].as_boolean(),
        )
    )
    for subject in records:
        try:
            owner, at = (
                str(uuid.UUID(str(subject["user_id"]))),
                datetime.fromisoformat(str(subject["before"])),
            )
        except (KeyError, ValueError):
            continue
        found[owner] = max(at, found.get(owner, at))
    return list(found.items())


# --- single ones from a recovery point --------------------------------------------------------------------------------------


def apply(
    db: Session, live: Any, snapshot: Any, *, exists_here: bool, action: str, restore_id: uuid.UUID
) -> dict[str, Any]:
    """Put one back (``vault/restore_apply.apply_entity``; doesn't commit). One that is gone, or a copy: as the module says. One
    that is there: ``use_backup`` gives it the backup's content, the other choices leave it."""
    from sonara.services.vault import restore_apply, rowgraph

    table = snapshot.root_table
    model = {m.__tablename__: m for m in TYPES.values()}[table]
    root = snapshot.rows(table)[0]
    entity_id = uuid.UUID(str(root["id"]))
    if exists_here and action != "copy":
        if action != "use_backup":
            return {"outcome": "kept_current"}
        row = db.get(model, entity_id, with_for_update=True, populate_existing=True)
        if row is None:
            return {"outcome": "failed", "reason": "It was deleted while this ran."}
        before = restore_apply.only_rows(rowgraph._connection(db), table, [str(entity_id)])
        safety = rowgraph.store(db, before, owner_kind="restore_safety", owner_id=restore_id,
                                entity_type=_type_of(table), entity_id=str(entity_id))  # fmt: skip
        changed = _content(db, row, root, why=_FROM_POINT)
        return {"outcome": "replaced", "live_id": str(entity_id), "safety_snapshot_id": str(safety.id),
                "overwritten": len(changed)}  # fmt: skip
    _fits(db, table, uuid.UUID(str(root["user_id"])))
    copy = action == "copy"
    if copy:
        root["is_default"] = False
        if "insights_report_recipients" in snapshot.tables:
            snapshot.tables["insights_report_recipients"].rows = []
        snapshot.referrers = []  # its runs stay the first one's
    _ready(db, snapshot, why=_FROM_POINT, everybody=False)
    fixes = restore_apply.fix_dangling(live, snapshot)
    if not snapshot.rows(table):
        return {"outcome": "skipped", "reason": "What it belongs to (its owner) no longer exists."}
    result = rowgraph.restore(db, snapshot, mode="copy" if copy else "same_ids", conflicts="skip")
    new_id = result.id_map.get(str(entity_id), str(entity_id)) if copy else str(entity_id)
    db.expire_all()
    row = db.get(model, uuid.UUID(new_id))
    if row is None:
        return {"outcome": "failed", "reason": "It couldn't be put back."}
    after_bin_restore(db, None, row, None)
    return {"outcome": "copied" if copy else "restored", "live_id": new_id, "inserted": result.inserted,
            "relinked": result.relinked, **fixes}  # fmt: skip


def _type_of(table: str) -> str:
    return next(kind for kind, model in TYPES.items() if model.__tablename__ == table)


def _content(db: Session, row: Any, old: dict[str, Any], *, why: str) -> list[str]:
    """Give one that is there the content of ``old`` (a row of a snapshot). Returns what changed."""
    from sonara.services.insights import report_schedule

    changed = [
        name for name in _CONTENT[row.__tablename__] if name in old and old[name] != getattr(row, name)
    ]
    for name in changed:
        setattr(row, name, old[name])
    if changed:
        if isinstance(row, InsightsReport) and "schedule" in changed:
            _pause(row, why)
        row.version += 1  # an open editor learns that it's another one now
        db.flush()
        db.refresh(row)
    if isinstance(row, InsightsReport):
        report_schedule.sync(db, row)
    if changed:
        _told(db, row)
    return changed


def undo(db: Session, snapshot_row: Any) -> dict[str, Any]:
    """Undo :func:`apply` for one that was there: its content, and whether it ran by itself, as before."""
    from sonara.services.insights import report_schedule
    from sonara.services.vault import rowgraph

    entity_id = str(snapshot_row.entity_id)
    model = TYPES[snapshot_row.entity_type]
    row = db.get(model, uuid.UUID(entity_id), with_for_update=True, populate_existing=True)
    if row is None:
        return {"entity_id": entity_id, "outcome": "skipped", "reason": "It was deleted since."}
    old = rowgraph.load(snapshot_row).rows(model.__tablename__)[0]
    changed = _content(db, row, old, why=_FROM_POINT)
    if isinstance(row, InsightsReport) and (row.enabled, row.last_error) != (
        old["enabled"],
        old["last_error"],
    ):
        row.enabled, row.last_error = old["enabled"], old["last_error"]
        db.flush()
        report_schedule.sync(db, row)
    return {"entity_id": entity_id, "changed": len(changed)}


# --- a restored server -------------------------------------------------------------------------------------------------------


def after_recovery(db: Session) -> dict[str, int]:
    """After the deletions were applied again (``vault/recovery_instance.py``): reports that go to others, and those whose
    owner's account is off or lacks a permission they need, wait for their owner. Returns how many, when there are any."""
    from sonara.services.insights import report_schedule, reports

    others = exists().where(
        InsightsReportRecipient.report_id == InsightsReport.id, InsightsReportRecipient.status == "active"
    )
    rows: Iterable[Any] = db.execute(
        select(InsightsReport, User, others)
        .join(User, User.id == InsightsReport.user_id)
        .where(InsightsReport.enabled, InsightsReport.schedule.is_not(None))
        .order_by(InsightsReport.id)
    ).all()
    paused = 0
    for report, owner, shared in rows:
        needs = reports.needs_of(reports.stored(report.config)).permissions
        if (shared or not reports.can_open(owner, needs)) and _pause(report, _SERVER):
            paused += 1
            report_schedule.sync(db, report)
    db.flush()
    return {"reports_paused": paused} if paused else {}
