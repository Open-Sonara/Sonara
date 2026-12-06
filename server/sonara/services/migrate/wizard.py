"""The migration wizard (builder MX; spec §54.5): server-side drafts in ``migration_plans`` (``wizard_step``),
resumable, simple and advanced modes, server-side validation per step; credentials go straight to the credential
store and never into client state (MX42).

The draft **is** the plan: each step the wizard completes is validated here and saved through ``plans.update`` (or,
for the job steps, checked against the plan's job), and ``wizard_step`` remembers the last completed step, so the
wizard resumes in any session at :func:`state`'s ``next`` step. A step may be done again (going back), which makes it
the last completed one; a step can't be skipped while an applicable step before it isn't done.

The fourteen stages (``plans.WIZARD_STEPS``) and what each saves:

1. ``source``: the source type (checked; the source itself is created with the connection).
2. ``connection``: the source, created by ``POST /migration/sources`` (the credential is sent once, stored encrypted,
   never returned); the draft points at it (``data.source_id``, also how a template's draft gets its source).
3. ``discovery``: the capability report must have been read; ``data.libraries`` (the source's library ids to import)
   go to ``source.settings.libraries``.
4. ``categories``: ``data.categories`` (``{<category>: {enabled, options}}``, at least one enabled; each one must be
   offered by the source and built on this server) and ``data.mode``.
5. ``users`` (administrators, server sources that have accounts: their report, else their adapter, offers ``users``):
   no blocking user mapping conflict (``accounts.conflicts``).
6. ``libraries`` (administrators, when media or the catalog is imported, or in advanced mode): ``data.media_mode``.
7. ``matching`` (advanced mode): ``matching``, ``metadata_policy``, ``playlist_conflict``, ``automation_policy`` and
   category options (``data.options``).
8. ``preview``: the configuration is complete; the plan becomes ``ready`` (the client then creates the job, whose
   preview writes nothing).
9. ``warnings``: ``data.job_id`` (the plan's job with a preview) and ``data.acknowledged`` true.
10. ``confirm``: ``data.job_id`` approved (``POST /jobs/{id}/approve``).
11. ``progress``, 12. ``results``, 13. ``review``: ``data.job_id`` approved, finished, finished.
14. ``sync`` (when the source supports incremental runs): ``data.sync`` when given (``manual``, or ``scheduled``
    through ``sync.schedule``); without it the plan's synchronization stays as it is (as the Synchronization part set
    it).

A draft made from a template (``templates.create_draft``) has no source and ``wizard_step`` ``source``: its
``connection`` step sets the source and keeps the template's ``template_ref`` and the categories the person may import
from that source.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, ValidationFailed
from sonara.models import MigrationJob, MigrationPlan, MigrationSource, User
from sonara.models.migrate import JOB_ACTIVE, JOB_FINISHED
from sonara.services.migrate import plans
from sonara.services.migrate.adapters.base import CapabilityReport
from sonara.services.migrate.base import NotSupported
from sonara.services.migrate.categories import CATEGORIES, INFO

STEPS = plans.WIZARD_STEPS
LABELS = {
    "source": "Source", "connection": "Connection", "discovery": "What the source offers",
    "categories": "What to import", "users": "Accounts", "libraries": "Libraries and storage",
    "matching": "Matching and conflicts", "preview": "Preview", "warnings": "Warnings and unsupported data",
    "confirm": "Confirm", "progress": "Progress", "results": "Results", "review": "Outstanding matches",
    "sync": "Synchronization",
}  # fmt: skip
# categories whose import concerns files or the shared catalog (the libraries step applies)
_LIBRARY_CATEGORIES = ("media", "storage", "library", "metadata", "artwork")
MAX_LIBRARIES = 200


def _manage(user: User) -> bool:
    return user.has_permission("migration.manage")


def _source(db: Session, plan: MigrationPlan) -> MigrationSource | None:
    return db.get(MigrationSource, plan.source_id) if plan.source_id else None


def _report(source: MigrationSource | None) -> CapabilityReport | None:
    if source is None or not source.capabilities:
        return None
    try:
        return CapabilityReport.from_json(source.capabilities)
    except (KeyError, TypeError, ValueError):
        return None


def _incremental(report: CapabilityReport | None, plan: MigrationPlan) -> bool:
    if report is None:
        return False
    area = report.areas.get("incremental")
    if area is not None and area.runnable():
        return True
    return any(report.get(c).incremental for c in plans.enabled_categories(plan))


def has_accounts(db: Session, source: MigrationSource) -> bool:
    """Whether the source has accounts to map: its capability report's ``users`` category, else its adapter's
    declaration (folders, buckets and Lidarr have none)."""
    from sonara.core.errors import NotFound
    from sonara.services.migrate.adapters import registry

    report = _report(source)
    if report is not None and "users" in report.categories:
        return report.categories["users"].level != "unsupported"
    try:
        declared = registry.get(source.adapter, db).categories.get("users")
    except (NotSupported, NotFound):
        return False
    return declared is not None and declared.level != "unsupported"


def applicable(db: Session, user: User, plan: MigrationPlan) -> dict[str, str | None]:
    """Each step: None when it applies to this draft, else why it's skipped (plain text)."""
    source = _source(db, plan)
    enabled = set(plans.enabled_categories(plan))
    out: dict[str, str | None] = dict.fromkeys(STEPS)
    if source is None or source.scope != "server" or not _manage(user):
        out["users"] = "Only for administrators migrating a server's accounts."
    elif not has_accounts(db, source):
        out["users"] = "This source has no accounts."
    if not _manage(user):
        out["libraries"] = "Only administrators choose what happens to files."
    elif not (enabled & set(_LIBRARY_CATEGORIES)) and plan.mode != "advanced":
        out["libraries"] = "Nothing in this migration concerns files or the shared catalog."
    if plan.mode != "advanced":
        out["matching"] = "The simple mode uses the recommended matching and conflict choices."
    if not _incremental(_report(source), plan):
        out["sync"] = "This source can't be synchronized incrementally."
    return out


def _done_index(plan: MigrationPlan) -> int:
    if plan.wizard_step in STEPS:
        return STEPS.index(plan.wizard_step)
    return STEPS.index("connection") if plan.source_id else -1


def state(db: Session, user: User, plan: MigrationPlan) -> dict[str, Any]:
    """The draft's steps (applies or why not, done), the last completed one and the next one to do."""
    skip = applicable(db, user, plan)
    done = _done_index(plan)
    steps = [{"key": key, "label": LABELS[key], "applies": skip[key] is None, "reason": skip[key],
              "done": i <= done and skip[key] is None} for i, key in enumerate(STEPS)]  # fmt: skip
    following = [key for i, key in enumerate(STEPS) if i > done and skip[key] is None]
    latest = _latest_job(db, plan)
    return {"plan_id": plan.id, "mode": plan.mode, "steps": steps, "current": plan.wizard_step,
            "next": following[0] if following else None, "complete": not following,
            "job_id": latest.id if latest is not None else None}  # fmt: skip


def _latest_job(db: Session, plan: MigrationPlan) -> MigrationJob | None:
    return db.scalar(select(MigrationJob).where(MigrationJob.plan_id == plan.id,
                                                MigrationJob.kind.in_(("import", "sync")))
                     .order_by(MigrationJob.created_at.desc()).limit(1))  # fmt: skip


def _invalid(field: str, message: str) -> ValidationFailed:
    return ValidationFailed({field: [message]})


def _job(db: Session, plan: MigrationPlan, data: dict[str, Any]) -> MigrationJob:
    raw = data.get("job_id")
    try:
        job_id = uuid.UUID(str(raw))
    except (TypeError, ValueError):
        raise _invalid("data.job_id", "the migration's id") from None
    job = db.get(MigrationJob, job_id)
    if job is None or job.plan_id != plan.id:
        raise _invalid("data.job_id", "not a migration of this plan")
    return job


# --- the steps ----------------------------------------------------------------------------------------------------


def _step_source(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    from sonara.services.migrate.adapters import registry

    source = _source(db, plan)
    adapter_id = str(data.get("adapter") or (source.adapter if source is not None else ""))
    if not adapter_id:
        raise _invalid("data.adapter", "choose where you're coming from")
    if source is not None and adapter_id != source.adapter:
        raise _invalid(
            "data.adapter", "this draft already uses another source: start a new migration instead"
        )
    adapter = registry.get(adapter_id, db)  # NotSupported (with the reason) for sources Sonara can't read
    if not adapter.built:
        raise NotSupported(
            f"The {adapter.name} source isn't available on this server.",
            details={"feature": f"adapter:{adapter.id}"},
        )
    if not registry.allowed(user, adapter):
        raise Forbidden("Only an administrator can migrate from this kind of source.")


def _step_connection(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    from sonara.services.migrate import sources

    raw = data.get("source_id") or plan.source_id
    try:
        source_id = uuid.UUID(str(raw))
    except (TypeError, ValueError):
        raise _invalid("data.source_id", "connect the source first") from None
    source = sources.get_for(db, user, source_id)
    if not sources.can_use(user, source):
        raise Forbidden("You can only plan migrations from your own sources.")
    if source.state == "disconnected":
        raise Conflict(
            "This source is disconnected. Connect it again first.", details={"reason": "disconnected"}
        )
    if plan.source_id != source.id:
        active = db.scalar(select(MigrationJob.id).where(MigrationJob.plan_id == plan.id,
                                                         MigrationJob.state.in_(JOB_ACTIVE)).limit(1))  # fmt: skip
        if active is not None:
            raise Conflict("A migration of this plan is in progress.", details={"job_id": str(active)})
        plan.source_id = source.id
        # keep only the categories this person may import from this source (a template's draft had none)
        kept: dict[str, Any] = {}
        for category, item in (plan.categories or {}).items():
            try:
                kept.update(plans.validate_categories(user, source, {category: item}))
            except ValidationFailed:
                continue
        plan.categories = kept


def _step_discovery(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    from sonara.services.migrate import sources

    source = _require_source(db, plan)
    if _report(source) is None:
        raise _invalid("capabilities", "check what the source offers first")
    if "libraries" in data:
        raw = data.get("libraries")
        if raw is not None and (not isinstance(raw, list) or len(raw) > MAX_LIBRARIES):
            raise _invalid("data.libraries", f"a list of at most {MAX_LIBRARIES} library ids")
        chosen = [str(v)[:200] for v in raw or [] if str(v).strip()]
        settings = {**(source.settings or {})}
        if chosen:
            settings["libraries"] = chosen
        else:
            settings.pop("libraries", None)
        sources.update(db, user, source, settings_=settings)


def _require_source(db: Session, plan: MigrationPlan) -> MigrationSource:
    source = _source(db, plan)
    if source is None:
        raise Conflict("Connect the source first.", details={"reason": "no_source"})
    return source


def category_problems(db: Session, plan: MigrationPlan, wanted: list[str]) -> dict[str, list[str]]:
    """Why enabled categories can't run: not offered by the source (with its reason), or not available on this
    server."""
    from sonara.services.migrate import engine

    report = _report(_source(db, plan))
    problems: dict[str, list[str]] = {}
    for category in wanted:
        label = INFO[category].label if category in INFO else category
        support = report.get(category) if report is not None else None
        if support is not None and not support.runnable():
            problems[f"categories.{category}"] = [
                support.reason or f"The source doesn't offer {label.lower()}."
            ]
        elif engine.handler_for(category) is None:
            problems[f"categories.{category}"] = [
                f"Importing {label.lower()} isn't available on this server."
            ]
    return problems


def _step_categories(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    _require_source(db, plan)
    raw = data.get("categories")
    if not isinstance(raw, dict):
        raise _invalid("data.categories", "choose what to import")
    unknown = [c for c in raw if c not in CATEGORIES]
    if unknown:
        raise ValidationFailed({f"categories.{c}": ["unknown category"] for c in unknown})
    merged: dict[str, Any] = {}
    for category, item in raw.items():
        entry: dict[str, Any] = item if isinstance(item, dict) else {"enabled": bool(item)}
        previous: dict[str, Any] = (plan.categories or {}).get(category) or {}
        options = entry.get("options") if "options" in entry else previous.get("options")
        if options is not None and not isinstance(options, dict):
            raise ValidationFailed({f"categories.{category}.options": ["must be an object"]})
        merged[category] = {**previous, **entry, "options": dict(options or {})}
    wanted = [c for c, item in merged.items() if item.get("enabled", True)]
    if not wanted:
        raise _invalid("data.categories", "choose at least one thing to import")
    problems = category_problems(db, plan, wanted)
    if problems:
        raise ValidationFailed(problems)
    fields: dict[str, Any] = {"categories": merged}
    if data.get("mode") is not None:
        fields["mode"] = data["mode"]
    plans.update(db, user, plan, **fields)


def _step_users(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    from sonara.services.migrate import accounts

    problems = accounts.blocking(db, plan)
    if problems:
        raise ValidationFailed({"user_mappings": problems})


def _step_libraries(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    if "media_mode" in data:
        plans.update(db, user, plan, media_mode=data.get("media_mode"))


def _step_matching(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    fields: dict[str, Any] = {}
    for name in ("matching", "metadata_policy", "playlist_conflict", "automation_policy"):
        if data.get(name) is not None:
            fields[name] = data[name]
    options = data.get("options")
    if options is not None:
        if not isinstance(options, dict):
            raise _invalid("data.options", "options per category")
        categories = {c: dict(item) for c, item in (plan.categories or {}).items()}
        for category, value in options.items():
            if category not in categories:
                raise _invalid(f"data.options.{category}", "choose this category first")
            if not isinstance(value, dict):
                raise _invalid(f"data.options.{category}", "an object")
            categories[category]["options"] = value
        fields["categories"] = categories
    if fields:
        plans.update(db, user, plan, **fields)


def _step_preview(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    _require_source(db, plan)
    wanted = plans.enabled_categories(plan)
    if not wanted:
        raise _invalid("categories", "choose at least one thing to import")
    problems = category_problems(db, plan, wanted)
    if problems:
        raise ValidationFailed(problems)
    plans.update(db, user, plan, state="ready")


def _step_warnings(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    job = _job(db, plan, data)
    if not job.preview:
        raise _invalid("data.job_id", "the preview isn't ready yet")
    if data.get("acknowledged") is not True:
        raise _invalid("data.acknowledged", "confirm you've read the warnings and what can't be imported")


def _step_confirm(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    if _job(db, plan, data).approved_at is None:
        raise _invalid("data.job_id", "approve the preview first")


def _step_progress(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    _step_confirm(db, user, plan, data)


def _step_results(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    if _job(db, plan, data).state not in JOB_FINISHED:
        raise _invalid("data.job_id", "the migration hasn't finished yet")


def _step_sync(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any]) -> None:
    """``data.sync`` changes the plan's synchronization; without it the step only completes, keeping what the
    Synchronization part set (``PUT /plans/{id}/sync``), a schedule included."""
    raw = data.get("sync")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise _invalid("data.sync", "manual or scheduled")
    if raw.get("mode") == "scheduled":
        from sonara.services.migrate import sync

        sync.schedule(db, plan, user, plans.validate_sync(raw))
        return
    plans.update(db, user, plan, sync=raw)


_STEP_FUNCTIONS = {"source": _step_source, "connection": _step_connection, "discovery": _step_discovery,
                   "categories": _step_categories, "users": _step_users, "libraries": _step_libraries,
                   "matching": _step_matching, "preview": _step_preview, "warnings": _step_warnings,
                   "confirm": _step_confirm, "progress": _step_progress, "results": _step_results,
                   "review": _step_results, "sync": _step_sync}  # fmt: skip


def advance(db: Session, user: User, plan: MigrationPlan, step: str, data: dict[str, Any]) -> MigrationPlan:
    """Validate and save one wizard step (``plans.WIZARD_STEPS``) of a draft."""
    if step not in STEPS:
        raise _invalid("step", f"one of {', '.join(STEPS)}")
    if plan.owner_id != user.id and not _manage(user):
        raise Forbidden("Only the plan's owner or an administrator can change it.")
    if plan.state == "archived":
        raise Conflict("This plan is archived.", details={"state": plan.state})
    skip = applicable(db, user, plan)
    if skip[step] is not None:
        raise _invalid("step", skip[step] or "this step doesn't apply")
    index = STEPS.index(step)
    missing = [key for i, key in enumerate(STEPS) if _done_index(plan) < i < index and skip[key] is None]
    if missing:
        raise ValidationFailed({"step": [f"complete “{LABELS[missing[0]]}” first"]})
    _STEP_FUNCTIONS[step](db, user, plan, dict(data or {}))
    if index < STEPS.index("preview") and plan.state == "ready":
        plan.state = "draft"  # changed before its preview: configured again only once previewed
    plan.wizard_step = step
    plans.touch(plan)
    db.flush()
    return plan


__all__ = ["LABELS", "STEPS", "advance", "applicable", "category_problems", "has_accounts", "state"]
