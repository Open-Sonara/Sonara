"""Shared shapes of Sonara Migration (defined once; contracts.md): job and stage views, preview sections, review item
views with their allowed actions. The capability report and category estimates live with the adapter protocol
(``adapters/base.py``: :class:`~sonara.services.migrate.adapters.base.CapabilityReport`,
:class:`~sonara.services.migrate.adapters.base.CategoryEstimate`).

Services return these; routers answer their ``to_json()`` as plain JSON (``schemas/migrate.py`` holds only the request
bodies).
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import MigrationJob, MigrationJobStage, MigrationReviewItem
from sonara.models.migrate import REVIEW_OPEN

# what a person can do with a review item (MX's reviews.resolve); each item lists the ones that apply to it
REVIEW_ACTIONS = ("confirm", "reject", "choose", "search", "keep_separate", "skip", "defer", "create_wishlist",
                  "correct_mapping", "retry", "dismiss")  # fmt: skip
STAGE_COUNTERS = ("discovered", "imported", "matched", "merged", "skipped", "rejected", "review", "failed",
                  "duplicates_prevented", "bytes")  # fmt: skip


@dataclass(slots=True)
class StageView:
    category: str
    stage: str
    position: int
    state: str
    counters: dict[str, int] = field(default_factory=dict)
    failures: int = 0
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass(slots=True)
class JobView:
    """A job as the Migration center shows it (no credentials, no paths)."""

    id: uuid.UUID
    kind: str
    state: str
    step: str | None
    waiting_for: str | None
    plan_id: uuid.UUID | None
    source_id: uuid.UUID | None
    owner_id: uuid.UUID | None
    counters: dict[str, Any]
    preview_at: datetime | None
    preview_expires_at: datetime | None
    approved_at: datetime | None
    approved_by_id: uuid.UUID | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    error: str | None
    automation_policy: dict[str, Any]
    open_reviews: int = 0
    rollback_of_id: uuid.UUID | None = None
    followup_reviewed_at: datetime | None = None
    stages: list[StageView] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PreviewSection:
    """One part of a preview page (§54.12): a heading, counts and plain lines. ``key`` names it for the web app
    (``categories``, ``unsupported``, ``destructive``, ``storage``, ``transfer``, ``cost``, ``quotas``,
    ``warnings``, or a category key)."""

    key: str
    title: str
    counts: dict[str, int | None] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class ReviewItemView:
    """A review item with the actions that apply to it (bulk resolution offers the actions common to a selection)."""

    id: uuid.UUID
    kind: str
    category: str | None
    state: str
    source_key: str
    source_id: uuid.UUID
    job_id: uuid.UUID | None
    owner_id: uuid.UUID
    mapping_id: uuid.UUID | None
    payload: dict[str, Any]
    actions: list[str]
    resolution: str | None
    created_at: datetime
    resolved_at: datetime | None


def stage_view(stage: MigrationJobStage) -> StageView:
    return StageView(category=stage.category, stage=stage.stage, position=stage.position, state=stage.state,
                     counters={k: int(v) for k, v in (stage.counters or {}).items() if isinstance(v, int | float)},
                     failures=len(stage.failures or []), error=stage.error, started_at=stage.started_at,
                     finished_at=stage.finished_at)  # fmt: skip


def open_reviews(db: Session, job_id: uuid.UUID) -> int:
    return int(db.scalar(select(func.count()).select_from(MigrationReviewItem).where(
        MigrationReviewItem.job_id == job_id, MigrationReviewItem.state.in_(REVIEW_OPEN))) or 0)  # fmt: skip


def open_review_groups(db: Session, job_id: uuid.UUID) -> tuple[list[str], list[str]]:
    """The categories and the kinds of a job's open review items (sorted, each once)."""
    rows = db.execute(select(MigrationReviewItem.category, MigrationReviewItem.kind).where(
        MigrationReviewItem.job_id == job_id, MigrationReviewItem.state.in_(REVIEW_OPEN)).distinct()).all()  # fmt: skip
    return sorted({str(c) for c, _ in rows if c}), sorted({str(k) for _, k in rows if k})


def job_view(db: Session, job: MigrationJob, *, with_stages: bool = True) -> JobView:
    stages: list[StageView] = []
    if with_stages:
        rows = db.scalars(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id)
                          .order_by(MigrationJobStage.position, MigrationJobStage.stage))  # fmt: skip
        stages = [stage_view(s) for s in rows]
    return JobView(id=job.id, kind=job.kind, state=job.state, step=job.step, waiting_for=job.waiting_for,
                   plan_id=job.plan_id, source_id=job.source_id, owner_id=job.owner_id,
                   counters=dict(job.counters or {}), preview_at=job.preview_at,
                   preview_expires_at=job.preview_expires_at, approved_at=job.approved_at,
                   approved_by_id=job.approved_by_id, started_at=job.started_at, finished_at=job.finished_at,
                   created_at=job.created_at, error=job.error, automation_policy=dict(job.automation_policy or {}),
                   open_reviews=open_reviews(db, job.id), rollback_of_id=job.rollback_of_id,
                   followup_reviewed_at=job.followup_reviewed_at, stages=stages)  # fmt: skip


def review_view(item: MigrationReviewItem) -> ReviewItemView:
    return ReviewItemView(id=item.id, kind=item.kind, category=item.category, state=item.state,
                          source_key=item.source_key, source_id=item.source_id, job_id=item.job_id,
                          owner_id=item.owner_id, mapping_id=item.mapping_id, payload=dict(item.payload or {}),
                          actions=[a for a in (item.actions or []) if a in REVIEW_ACTIONS],
                          resolution=item.resolution, created_at=item.created_at,
                          resolved_at=item.resolved_at)  # fmt: skip


__all__ = ["REVIEW_ACTIONS", "STAGE_COUNTERS", "JobView", "PreviewSection", "ReviewItemView", "StageView",
           "job_view", "open_reviews", "review_view", "stage_view"]  # fmt: skip
