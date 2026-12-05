"""``watch.cleanup`` (daily): Sonara Watch's retention. Deletes catalog change events older than
``watch.change_events_days``, notification ledger rows older than ``watch.ledger_days``, Discovery Inbox decisions
older than ``watch.inbox_state_days`` (snoozes that ended are removed at once: the item is open again), provider usage
rollups older than ``watch.usage_days``, and asks Release Radar's archive to drop snapshots past their weeks
(``radar.cleanup_snapshots``, WD). Never touches audio, playlists other than Radar snapshots, likes or history rows.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import and_, delete, or_
from sqlalchemy.orm import Session

from sonara.models import (
    CatalogChangeEvent,
    MonitoringProviderUsage,
    WatchInboxState,
    WatchNotificationLedger,
)
from sonara.services.watch import clock
from sonara.services.watch.base import NotSupported, settings


def run(db: Session) -> dict[str, Any]:
    """Apply retention once; returns counts per table (``snapshots`` None while Radar's archive isn't built)."""
    cfg = settings(db)
    now = clock.now()
    out: dict[str, Any] = {}
    out["change_events"] = db.execute(delete(CatalogChangeEvent).where(
        CatalogChangeEvent.observed_at < now - timedelta(days=cfg.change_events_days))).rowcount  # type: ignore[attr-defined]  # fmt: skip
    out["ledger"] = db.execute(delete(WatchNotificationLedger).where(
        WatchNotificationLedger.sent_at < now - timedelta(days=cfg.ledger_days))).rowcount  # type: ignore[attr-defined]  # fmt: skip
    out["inbox_state"] = db.execute(delete(WatchInboxState).where(or_(
        and_(WatchInboxState.state == "snoozed", WatchInboxState.snooze_until <= now),
        WatchInboxState.updated_at < now - timedelta(days=cfg.inbox_state_days),
    ))).rowcount  # type: ignore[attr-defined]  # fmt: skip
    out["usage"] = db.execute(delete(MonitoringProviderUsage).where(
        MonitoringProviderUsage.day < (now - timedelta(days=cfg.usage_days)).date())).rowcount  # type: ignore[attr-defined]  # fmt: skip
    from sonara.services.watch import radar

    try:
        with db.begin_nested():
            out["snapshots"] = radar.cleanup_snapshots(db, keep_weeks=cfg.snapshot_keep_weeks)
    except NotSupported:
        out["snapshots"] = None
    db.flush()
    return out


__all__ = ["run"]
