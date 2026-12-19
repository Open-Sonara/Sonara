"""Sonara Insights (Phase 43): what is known about a person's plays and whether the numbers are right, counting again, how
long data is kept, and "Delete all my analytics". Deleting listening history itself is ``DELETE /me/history``
(``api/v1/playlists.py``). Who may call and what answers look like: ``api/insights_common.py``."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, Query, status
from sqlalchemy import select

from sonara.api.deps import DB, Limiter
from sonara.api.insights_common import (
    InsightsPerson,
    InsightsUser,
    accepted,
    holder,
    insights_router,
    job_out,
    refuse_demo,
)
from sonara.core.ratelimit import Limit
from sonara.models import InsightsJob, User
from sonara.schemas.insights import InsightsJobAccepted
from sonara.schemas.insights_data import (
    AnalyticsDeletionOut,
    CheckOut,
    CoverageOut,
    GoneCount,
    InsightsDataOut,
    KeptOut,
    RetentionFoundOut,
    RetentionOut,
    RetentionPreviewIn,
    RetentionPreviewOut,
    RetentionRuleOut,
    StaysNote,
    ValidationOut,
)
from sonara.services.insights import config, integrity, privacy, registry, retention
from sonara.services.timemachine import preferences as timemachine_preferences

router = insights_router()
ServerOwner = Annotated[User, Depends(holder(retention.PERMISSION))]


# --- whether the numbers are right ---------------------------------------------------------------------------------------


def _checked(db: DB, user: User) -> dict[str, Any]:
    checks = [CheckOut(**found) for found in integrity.results(db, user)]
    running = db.scalar(
        select(InsightsJob).where(InsightsJob.user_id == user.id, InsightsJob.kind.in_(("validate", "recount")),
                                  InsightsJob.status.in_(registry.ACTIVE_JOB_STATUSES))
        .order_by(InsightsJob.created_at.desc()).limit(1)
    )  # fmt: skip
    return {"checks": checks, "checked_at": max((c.checked_at for c in checks if c.checked_at), default=None),
            "job": job_out(running) if running is not None else None}  # fmt: skip


@router.get("/data", response_model=InsightsDataOut)
def data_quality(db: DB, user: InsightsUser) -> InsightsDataOut:
    """Your data: of how many plays each thing is known and since when, what the checks found, and what is kept."""
    return InsightsDataOut(
        **_checked(db, user), timezone=timemachine_preferences.zone_name(db, user),
        calculation_version=registry.CALCULATION_VERSION,
        coverage=CoverageOut.model_validate(integrity.coverage(db, user)), kept=KeptOut(**retention.mine(db, user)),
    )  # fmt: skip


@router.get("/validation", response_model=ValidationOut)
def validation(db: DB, user: InsightsUser) -> ValidationOut:
    """What the checks of your numbers last found."""
    return ValidationOut(**_checked(db, user))


@router.post("/validation", response_model=InsightsJobAccepted, status_code=status.HTTP_202_ACCEPTED)
def check_again(db: DB, user: InsightsUser, limiter: Limiter) -> InsightsJobAccepted:
    """Check your numbers now. They are also checked once a week by themselves."""
    limiter.consume(Limit(f"insights-validate:{user.id}", 10, 3600))
    return accepted(integrity.validate(db, user)[0])


@router.post("/recount", response_model=InsightsJobAccepted, status_code=status.HTTP_202_ACCEPTED)
def recalculate(db: DB, user: InsightsUser, limiter: Limiter) -> InsightsJobAccepted:
    """Judge your plays in Sonara again by today's rules for what a play is, and count every month anew. Plays that are
    only kept as sums stay as they were counted."""
    limiter.consume(Limit(f"insights-recount:{user.id}", 5, 3600))
    return accepted(integrity.recount(db, user)[0])


# --- how long data is kept --------------------------------------------------------------------------------------------------


def _rule(rule: retention.Rule, days: int | None) -> dict[str, Any]:
    return {
        "key": rule.key,
        "label": rule.label,
        "days": days,
        "after": list(rule.after),
        "stays": rule.stays,
    }


@router.get("/retention", response_model=RetentionOut)
def kept_how_long(db: DB, user: InsightsUser) -> RetentionOut:
    """How long this server keeps detailed data, and what that means for yours."""
    limits = config.settings(db).retention
    return RetentionOut(rules=[RetentionRuleOut(**_rule(rule, getattr(limits, key))) for key, rule in retention.RULES.items()],
                        mine=KeptOut(**retention.mine(db, user)), may_change=user.has_permission(retention.PERMISSION))  # fmt: skip


@router.get("/retention/preview", response_model=RetentionPreviewOut)
def retention_preview(
    db: DB, user: ServerOwner, limiter: Limiter, wanted: Annotated[RetentionPreviewIn, Query()]
) -> RetentionPreviewOut:
    """What these limits would take from this server at the next run, before they are saved. Counts of everybody
    together, never whose."""
    limiter.consume(Limit(f"insights-retention:{user.id}", 60, 60))
    limits = config.settings(db).retention.model_copy(update=wanted.model_dump(exclude_none=True))
    items = [RetentionFoundOut(**_rule(f.rule, f.days), before=f.before, count=f.count, people=f.people, text=f.text)
             for f in retention.preview(db, limits)]  # fmt: skip
    last = db.scalar(select(InsightsJob).where(InsightsJob.kind == "cleanup", InsightsJob.user_id.is_(None))
                     .order_by(InsightsJob.created_at.desc()).limit(1))  # fmt: skip
    return RetentionPreviewOut(items=items, last_run=job_out(last) if last is not None else None)


@router.post("/retention/run", response_model=InsightsJobAccepted, status_code=status.HTTP_202_ACCEPTED)
def retention_run(db: DB, user: ServerOwner) -> InsightsJobAccepted:
    """Apply the saved limits now instead of tonight."""
    refuse_demo(user)
    return accepted(retention.start(db, origin="user", actor_id=user.id)[0])


# --- "Delete all my analytics" ------------------------------------------------------------------------------------------------


def _analytics(db: DB, found: privacy.Analytics, *, dashboards: bool, preview: bool) -> AnalyticsDeletionOut:
    from sonara.services.vault import deletions

    return AnalyticsDeletionOut(
        preview=preview, dashboards=dashboards, also=[GoneCount(**a) for a in found.also],
        stays=[StaysNote(**n) for n in found.notes], backups=deletions.backup_text(deletions.points_summary(db)),
        downloaded_files=deletions.DOWNLOADED,
    )  # fmt: skip


@router.get("/data/deletion", response_model=AnalyticsDeletionOut)
def preview_analytics_deletion(db: DB, user: InsightsPerson, dashboards: bool = False) -> AnalyticsDeletionOut:  # fmt: skip
    """What ``DELETE /insights/data`` would take now and what would stay. Also while Insights is off."""
    found = privacy.preview_analytics(db, user, dashboards=dashboards)
    return _analytics(db, found, dashboards=dashboards, preview=True)


@router.delete("/data", response_model=AnalyticsDeletionOut)
def delete_analytics(db: DB, user: InsightsPerson, dashboards: bool = False) -> AnalyticsDeletionOut:
    """Delete everything Insights worked out, stored and published about you; with ``dashboards`` also what you built
    there. Your listening history stays. Also while Insights is off."""
    refuse_demo(user)
    found = privacy.delete_analytics(db, user, dashboards=dashboards)
    return _analytics(db, found, dashboards=dashboards, preview=False)
