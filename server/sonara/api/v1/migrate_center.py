"""Sonara Migration (Phase 38), the Migration center's own routes (builder MX): the data categories with whether each
is built here, a job's measured metrics, the wizard's state of a draft, user mapping suggestions and states, claim
links for accounts a migration made, and review counts. Every route needs ``migration.use`` (administrator routes
``migration.manage`` too), refuses demo guests and is out of reach of API keys (``api/migrate_common``). The
overview, plans, jobs and reviews themselves are in ``migrate.py`` and ``migrate_jobs.py``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sonara.api.deps import DB
from sonara.api.migrate_common import MigrationAdmin, Migrator, migration_router, obj, out
from sonara.core.errors import Forbidden
from sonara.schemas.migrate_center import MigrationClaimLinkIn
from sonara.services.migrate import accounts, engine, overview, plans, reviews, sources, users, wizard
from sonara.services.migrate.categories import CATEGORIES, INFO, PERSONAL_CATEGORIES

router = migration_router()


@router.get("/categories")
def migration_categories(user: Migrator) -> dict[str, Any]:
    """Every data category in the order it runs: label, description, whether a person may import it into their own
    account (``personal``), whether it needs an administrator (``manage_only``) and whether importing it is built on
    this server (``built``; a category that isn't is never offered as working)."""
    handlers = engine.handlers()
    return {"items": [{"key": key, "label": INFO[key].label, "description": INFO[key].description,
                       "personal": key in PERSONAL_CATEGORIES, "manage_only": key in plans.MANAGE_ONLY,
                       "built": key in handlers} for key in CATEGORIES]}  # fmt: skip


@router.get("/jobs/{job_id}/metrics")
def migration_job_metrics(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """A job as the dashboard shows it (§54.41): source platform, mode, current stage, progress, records processed,
    imported, matched, duplicates prevented, waiting for review, failed, bytes, measured speed, remaining work, the
    limits that apply, and an estimated time left only once enough measurements exist (``eta_reason`` otherwise)."""
    return obj(overview.job_metrics(db, engine.get_job(db, user, job_id)))


@router.get("/plans/{plan_id}/wizard")
def migration_plan_wizard_state(plan_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """The draft's wizard: each step (whether it applies to this plan and why not, done), the last completed one and
    the next, and the plan's latest job."""
    return obj(wizard.state(db, user, plans.get_for(db, user, plan_id)))


@router.get("/plans/{plan_id}/user-suggestions")
def migration_plan_user_suggestions(plan_id: uuid.UUID, db: DB, user: MigrationAdmin) -> dict[str, Any]:
    """The source's accounts (read from the source; MS) with suggested Sonara accounts (same username, display name or
    address) and the plan's current mapping. Suggestions are never applied: confirm each row."""
    plan = plans.get_for(db, user, plan_id)
    if plan.source_id is None:
        return {"items": []}
    found = users.discover(db, user, sources.get_for(db, user, plan.source_id))
    return {"items": out(accounts.suggestions(db, plan, list(found)))}


@router.get("/plans/{plan_id}/accounts")
def migration_plan_accounts(plan_id: uuid.UUID, db: DB, user: MigrationAdmin) -> dict[str, Any]:
    """Per user mapping: the Sonara account (name, whether active or claimed) and its claim invitation's state."""
    plan = plans.get_for(db, user, plan_id)
    return {"items": out(accounts.account_states(db, plan)), "conflicts": out(accounts.conflicts(db, plan))}


@router.post("/plans/{plan_id}/user-mappings/{source_user_id}/claim-link")
def migration_plan_claim_link(plan_id: uuid.UUID, source_user_id: str, body: MigrationClaimLinkIn, db: DB,
                              user: MigrationAdmin) -> dict[str, Any]:  # fmt: skip
    """A claim link for the inactive account a ``create`` or ``historical`` mapping made: whoever registers with it
    sets that account's username and password and gets the data imported into it. The token is in this answer only;
    issuing a new link revokes the previous one."""
    plan = plans.get_for(db, user, plan_id)
    return obj(accounts.claim_link(db, user, plan, source_user_id, email=str(body.email) if body.email else None,
                                   expires_in_hours=body.expires_in_hours))  # fmt: skip


@router.get("/reviews/counts")
def migration_review_counts(db: DB, user: Migrator, everyone: bool = False) -> dict[str, Any]:
    """Open and deferred review items you can decide, per kind (``everyone`` for administrators)."""
    if everyone and not user.has_permission("migration.manage"):
        raise Forbidden("Only administrators see everyone's review items.")
    return obj(reviews.counts(db, user, everyone=everyone))
