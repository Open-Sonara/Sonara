"""Downloads (58.30): one's own, or everybody's for those who manage them.

Rates come only from what was recorded while it happened: what is known from before that is a list of what arrived, and
what failed then is mostly gone. What can't be worked out from it is said on its own line (``earlier``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import and_, exists, func, select

from sonara.models import (
    AcquisitionLog,
    DownloadJob,
    ImportBatch,
    ImportEntry,
    QualityUpgradeCandidate,
    Track,
    UserTrackStatistics,
)
from sonara.models.acquisition import ACTIVE_JOB_STATES
from sonara.models.quality import CANDIDATE_OPEN
from sonara.services.insights import registry
from sonara.services.insights.infrastructure.acquisition import own_only
from sonara.services.insights.infrastructure.sections import Nothing, Page, known
from sonara.services.insights.query import Period
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare

__all__ = ["page"]

ENDED = ["requested", "completed", "failed", "skipped", "cancelled", "success_rate"]
BY = ["completed", "failed", "success_rate", "average_time", "received_bytes", "retries"]
ARRIVED = [
    "completed",
    "average_time",
    "received_bytes",
]  # a file that didn't arrive has no format or quality
UPGRADES = {"field": "origin", "op": "eq", "value": "quality_upgrade"}


def page(ctx: Context, period: Period, compare: Compare | None) -> dict[str, Any]:
    found = Page(ctx, "acquisition", dataset="acquisition", period=period, compare=compare)
    found.add("downloads", lambda: _downloads(found))
    found.add("sources", lambda: _by(found, "provider", "module", "origin"))
    found.add("failures", lambda: _failures(found))
    found.add("formats", lambda: _formats(found))
    found.add("pending", lambda: _pending(ctx))
    found.add("upgrades", lambda: _upgrades(ctx, found))
    found.add("matching", lambda: _matching(ctx, found))
    found.add("unplayed", lambda: _unplayed(ctx))
    found.add("earlier", lambda: _earlier(ctx))
    return {"scope": "own" if own_only(ctx) else "everyone", **found.out()}


def _downloads(page: Page) -> dict[str, Any] | None:
    total = page.ask("acquisition", ENDED, compare=True)
    if not known(total):
        return None
    return {
        "total": total,
        "details": page.ask("acquisition", ["average_time", "received_bytes", "retries"], compare=True),
        "over_time": page.ask("acquisition", ["completed", "failed", "received_bytes"], [page.grain]),
    }


def _by(page: Page, *dimensions: str, metrics: list[str] = BY) -> dict[str, Any] | None:
    answers = {f"by_{d}": page.ask("acquisition", metrics, [d], limit=20, other=True) for d in dimensions}
    return answers if any(known(a) for a in answers.values()) else None


def _formats(page: Page) -> dict[str, Any] | None:
    kinds, files = _by(page, "media"), _by(page, "quality", "codec", metrics=ARRIVED)
    return {**kinds, **files} if kinds and files else None


def _failures(page: Page) -> dict[str, Any]:
    by_reason = page.ask("acquisition", ["failed", "retries"], ["failure"])
    if not known(by_reason):
        raise Nothing("Nothing failed in this period.")
    return {
        "by_reason": by_reason,
        "by_provider": page.ask("acquisition", ["failed", "retries"], ["provider", "failure"]),
    }


def _pending(ctx: Context) -> dict[str, Any]:
    """What is waiting or running now."""
    stmt = select(DownloadJob.state, func.count(), func.count(DownloadJob.next_attempt_at)).where(
        DownloadJob.state.in_(ACTIVE_JOB_STATES)
    )
    if own_only(ctx):
        stmt = stmt.where(DownloadJob.requested_by_id == ctx.user_id)
    states = {state: (n, again) for state, n, again in ctx.db.execute(stmt.group_by(DownloadJob.state))}
    count = {state: n for state, (n, _again) in states.items()}
    return {
        "queued": count.pop("queued", 0), "awaiting_approval": count.pop("awaiting_approval", 0), "paused": count.pop("paused", 0),
        "running": sum(count.values()), "waiting_to_retry": states.get("queued", (0, 0))[1],
    }  # fmt: skip


def _upgrades(ctx: Context, page: Page) -> dict[str, Any]:
    """Better files that were looked for: whether they arrived, and whether they were good enough to take over."""
    ctx.require("quality.use", "Quality upgrades")
    if own_only(ctx):
        raise Nothing(
            "Upgrades belong to the library, not to one person. Those who manage downloads see them."
        )
    start, end = _moments(page)
    candidate = QualityUpgradeCandidate
    rows = ctx.db.execute(
        select(candidate.state, func.count())
        .where(candidate.updated_at >= start, candidate.updated_at < end)
        .group_by(candidate.state)
    )
    states = {str(state): int(n) for state, n in rows}
    downloads = page.ask("acquisition", ["completed", "failed", "success_rate"], filters=UPGRADES)
    if not states and not known(downloads):
        raise Nothing("No better files were looked for in this period.")
    taken, refused, failed = (states.get(s, 0) for s in ("promoted", "rejected", "failed"))
    decided = taken + refused + failed
    return {
        "downloads": downloads, "taken": taken, "refused": refused, "failed": failed,
        "open": sum(states.get(s, 0) for s in CANDIDATE_OPEN),
        "success_rate": round(100 * taken / decided, 1) if decided else None, "decided": decided,
    }  # fmt: skip


def _matching(ctx: Context, page: Page) -> dict[str, Any]:
    """How often Sonara's suggestion was right, of the imported entries a person looked at. Nobody checked the others,
    so nothing is said about them."""
    start, end = _moments(page)
    entry, batch = ImportEntry, ImportBatch
    suggested = entry.candidates[0]["track_id"].astext
    right = and_(entry.status == "matched", suggested == func.cast(entry.track_id, suggested.type))
    stmt = (
        select(func.count().filter(right), func.count().filter(entry.status == "matched"), func.count())
        .join(batch, batch.id == entry.batch_id)
        .where(entry.decision == "user", entry.reviewed_by_id.is_not(None), entry.status.in_(("matched", "rejected")),
               suggested.is_not(None), batch.created_at >= start, batch.created_at < end)
    )  # fmt: skip
    if own_only(ctx):
        stmt = stmt.where(batch.owner_id == ctx.user_id)
    correct, matched, reviewed = ctx.db.execute(stmt).one()
    if not reviewed:
        raise Nothing(
            "No imported entry was reviewed by a person, so it isn't known how often the suggestions are right."
        )
    enough = reviewed >= registry.MIN_PLAYS
    return {"reviewed": reviewed, "suggestion_taken": correct, "other_track_chosen": matched - correct, "refused": reviewed - matched,
            "accuracy": round(100 * correct / reviewed, 1) if enough else None, "needed": registry.MIN_PLAYS}  # fmt: skip


def _unplayed(ctx: Context) -> dict[str, Any]:
    """Songs that arrived and that nobody has played yet (for one's own downloads: not by oneself)."""
    arrived = exists().where(AcquisitionLog.track_id == Track.id, AcquisitionLog.event == "completed")
    played = exists().where(UserTrackStatistics.track_id == Track.id, UserTrackStatistics.play_count > 0)
    if own_only(ctx):
        arrived = arrived.where(AcquisitionLog.requester_id == ctx.user_id)
        played = played.where(UserTrackStatistics.user_id == ctx.user_id)
    tracks, unplayed = ctx.db.execute(
        select(func.count(), func.count().filter(~played))
        .select_from(Track)
        .where(arrived, Track.available.is_(True))
    ).one()
    if not tracks:
        raise Nothing("None of the songs in the library are known to have been downloaded.")
    return {"tracks": tracks, "never_played": unplayed, "percent": round(100 * unplayed / tracks, 1)}


def _earlier(ctx: Context) -> dict[str, Any]:
    """What is known from before downloads were recorded: only what arrived, so no rates."""
    log = AcquisitionLog
    stmt = select(
        func.count(), func.min(log.at), func.max(log.at), func.coalesce(func.sum(log.bytes), 0)
    ).where(log.basis == "backfilled", log.event == "completed")
    if own_only(ctx):
        stmt = stmt.where(log.requester_id == ctx.user_id)
    files, first, last, size = ctx.db.execute(stmt).one()
    if not files:
        raise Nothing("Nothing is known from before downloads were recorded.")
    return {"files": files, "bytes": int(size or 0), "first_at": first, "last_at": last}


def _moments(page: Page) -> tuple[datetime, datetime]:
    assert page.span is not None
    return page.span.instants(page.ctx.tz)
