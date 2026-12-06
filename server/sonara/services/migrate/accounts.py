"""User mapping (builder MX; decisions §17, spec §54.26): source accounts → existing Sonara accounts, new inactive
accounts with a claim invitation bound to them, historical profiles, or excluded. No automatic username matching
(suggestions only), never ``email_verified`` from source data, passwords never copied. MX registers ``users``.

**Accounts.** :func:`materialize` runs at approval (``engine.approve``) for the plan's ``create`` and ``historical``
rows that have no account yet: each gets an inactive account (``services.accounts.create_inactive_user``: no usable
password, no e-mail address, disabled) named after the source account, and a ``create`` row also gets a **claim
invitation** bound to it (``invites.user_id``; ``services.auth.create_claim_invite``). Registering with that
invitation sets the account's username, password and details and activates it, so what was imported into it stays
the person's; nothing else changes about the invitation flow. A ``historical`` profile holds the data until an
administrator issues a claim link for it (:func:`claim_link`). The link's token is shown once, when it's issued, like
every invitation's; issuing a new one revokes the previous.

**Conflicts** (:func:`conflicts`) are shown before migrating: a mapping whose account was deleted (blocks approval),
several source accounts going to one Sonara account, an account mapped differently by another plan of the same
source, a disabled account, an excluded account that earlier migrations imported data for. **Suggestions**
(:func:`suggestions`) name accounts whose username, display name or address equals a source account's; they are never
applied: an administrator confirms every row (MX45).

**The ``users`` category** records what each source account became (``user`` source mappings), sends source accounts
the plan doesn't map to the review queue (``user_mapping_conflict``), and on rollback removes only the accounts the
job created that nobody claimed or used since.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.models import (
    Invite,
    MigrationJob,
    MigrationJournalEntry,
    MigrationPlan,
    MigrationSourceMapping,
    MigrationUserMapping,
    User,
)
from sonara.services import audit
from sonara.services.migrate import engine, journal, mappings, plans, reviews
from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.records import UserRecord

# accounts made for source users get the ordinary role; an administrator changes it later
ACCOUNT_ROLE = "user"
MAX_SUGGESTIONS = 3
ACCOUNT_ACTIONS = ("create", "historical")


def _manage(user: User) -> bool:
    return user.has_permission("migration.manage")


def _ready_job(db: Session, plan: MigrationPlan) -> MigrationJob | None:
    """The job being approved for this plan (the engine calls :func:`materialize` from ``approve`` while the job is
    still ``ready``)."""
    return db.scalar(select(MigrationJob).where(MigrationJob.plan_id == plan.id, MigrationJob.state == "ready")
                     .order_by(MigrationJob.created_at.desc()).limit(1))  # fmt: skip


def materialize(db: Session, plan: MigrationPlan, by: User, *, job: MigrationJob | None = None
                ) -> list[MigrationUserMapping]:  # fmt: skip
    """Create the accounts the plan's ``create``/``historical`` mappings need (inactive, no password; a claim
    invitation for ``create``) and set their ``user_id``; called at approval. Each account is journaled as created
    by the job (rollback removes it only while nobody has claimed or used it). Returns the mappings it filled in."""
    from sonara.services import accounts as people
    from sonara.services import auth

    if not _manage(by):
        raise Forbidden("Only an administrator can create accounts for other people.")
    job = job if job is not None else _ready_job(db, plan)
    done: list[MigrationUserMapping] = []
    for row in plans.user_mappings(db, plan):
        if row.action not in ACCOUNT_ACTIONS or row.user_id is not None:
            continue
        account = people.create_inactive_user(db, username_hint=row.source_user_name or row.source_user_id,
                                              display_name=row.source_user_name, role_codes=[ACCOUNT_ROLE],
                                              actor=by)  # fmt: skip
        row.user_id = account.id
        if row.action == "create":
            row.invite_id = auth.create_claim_invite(db, actor=by, user=account).invite.id
        if job is not None:
            journal.record(db, job, "created", "users", account.id, category="users", stage="apply")
        if plan.source_id is not None:
            mappings.upsert(db, plan.source_id, "user", row.source_user_id, dest_type="user", dest_id=account.id,
                            state="verified", method="manual", job_id=job.id if job is not None else None,
                            details={"action": row.action})  # fmt: skip
        audit.record(db, "migration.account_created", actor=by, target_type="user", target_id=account.id,
                     details={"plan_id": str(plan.id), "action": row.action,
                              "claim_invitation": row.invite_id is not None})  # fmt: skip
        done.append(row)
    db.flush()
    return done


def claim_link(db: Session, by: User, plan: MigrationPlan, source_user_id: str, *, email: str | None = None,
               expires_in_hours: int | None = None) -> dict[str, Any]:  # fmt: skip
    """Issue a claim link for the inactive account a ``create`` or ``historical`` mapping made (administrators). The
    token is in this answer only (like every invitation's); a previous link stops working."""
    from sonara.services import auth

    if not _manage(by):
        raise Forbidden("Only an administrator can invite people to claim their account.")
    row = db.scalar(select(MigrationUserMapping).where(MigrationUserMapping.plan_id == plan.id,
                                                       MigrationUserMapping.source_user_id == source_user_id))  # fmt: skip
    if row is None:
        raise NotFound("User mapping not found.")
    if row.action not in ACCOUNT_ACTIONS or row.user_id is None:
        raise ValidationFailed({"source_user_id": ["only accounts this migration created can be claimed; "
                                                   "approve the migration first"]})  # fmt: skip
    account = db.get(User, row.user_id)
    if account is None:
        raise NotFound("The account was deleted.")
    created = auth.create_claim_invite(db, actor=by, user=account, email=email,
                                       expires_in_hours=expires_in_hours or auth.CLAIM_HOURS)  # fmt: skip
    row.invite_id = created.invite.id
    db.flush()
    return {"invite_id": created.invite.id, "user_id": account.id, "username": account.username,
            "token": created.token, "path": f"/register?invite={created.token}",
            "expires_at": created.invite.expires_at}  # fmt: skip


def account_states(db: Session, plan: MigrationPlan) -> list[dict[str, Any]]:
    """Per mapping: the Sonara account's name and whether it is waiting to be claimed (for the plan page)."""
    rows = plans.user_mappings(db, plan)
    ids = [r.user_id for r in rows if r.user_id is not None]
    people = {u.id: u for u in db.scalars(select(User).where(User.id.in_(ids)))} if ids else {}
    invites = [r.invite_id for r in rows if r.invite_id is not None]
    pending = {i.id: i for i in db.scalars(select(Invite).where(Invite.id.in_(invites)))} if invites else {}
    out = []
    for row in rows:
        account = people.get(row.user_id) if row.user_id else None
        invite = pending.get(row.invite_id) if row.invite_id else None
        out.append({"source_user_id": row.source_user_id, "action": row.action,
                    "user_id": row.user_id, "username": account.username if account else None,
                    "display_name": account.display_name if account else None,
                    "active": bool(account and account.is_active),
                    "claimed": bool(account and account.password_set and account.is_active),
                    "invite": _invite_state(invite)})  # fmt: skip
    return out


def _invite_state(invite: Invite | None) -> dict[str, Any] | None:
    if invite is None:
        return None
    from sonara.services import auth

    return {"id": invite.id, "status": auth.invite_status(invite), "expires_at": invite.expires_at}


# --- conflicts and suggestions ----------------------------------------------------------------------------------


def _conflict(kind: str, severity: str, text: str, source_user_ids: list[str],
              user_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    return {"kind": kind, "severity": severity, "text": text, "source_user_ids": source_user_ids,
            "user_id": user_id}  # fmt: skip


def _label(row: MigrationUserMapping) -> str:
    return row.source_user_name or row.source_user_id


def conflicts(db: Session, plan: MigrationPlan) -> list[dict[str, Any]]:
    """Mapping conflicts to show before migrating (two source accounts onto one, an account mapped elsewhere,
    excluded accounts with data). ``severity`` ``blocking`` stops approval; ``warning`` is shown with the preview."""
    rows = plans.user_mappings(db, plan)
    found: list[dict[str, Any]] = []
    ids = {r.user_id for r in rows if r.user_id is not None}
    people = {u.id: u for u in db.scalars(select(User).where(User.id.in_(ids)))} if ids else {}
    for row in rows:
        if row.action == "existing":
            account = people.get(row.user_id) if row.user_id else None
            if account is None or account.kind != "person":
                found.append(_conflict("missing_account", "blocking",
                                       f"The Sonara account chosen for {_label(row)} no longer exists. Choose another "
                                       "one.", [row.source_user_id]))  # fmt: skip
            elif not account.is_active:
                found.append(_conflict("inactive_account", "warning",
                                       f"{_label(row)} goes to {account.username}, which is disabled.",
                                       [row.source_user_id], account.id))  # fmt: skip
    by_account: dict[uuid.UUID, list[MigrationUserMapping]] = {}
    for row in rows:
        if row.action != "exclude" and row.user_id is not None:
            by_account.setdefault(row.user_id, []).append(row)
    for user_id, group in by_account.items():
        if len(group) > 1:
            account = people.get(user_id)
            name = account.username if account else "one account"
            names = ", ".join(_label(r) for r in group)
            found.append(_conflict("same_account", "warning",
                                   f"{names} all go to {name}: their playlists, likes and history end up in one "
                                   "account.", [r.source_user_id for r in group], user_id))  # fmt: skip
    found.extend(_mapped_elsewhere(db, plan, rows))
    found.extend(_excluded_with_data(db, plan, rows))
    return found


def _mapped_elsewhere(
    db: Session, plan: MigrationPlan, rows: list[MigrationUserMapping]
) -> list[dict[str, Any]]:
    if plan.source_id is None or not rows:
        return []
    others = list(db.scalars(
        select(MigrationUserMapping).join(MigrationPlan, MigrationPlan.id == MigrationUserMapping.plan_id)
        .where(MigrationPlan.source_id == plan.source_id, MigrationPlan.id != plan.id,
               MigrationPlan.state != "archived", MigrationUserMapping.action != "exclude",
               MigrationUserMapping.user_id.isnot(None))
    ))  # fmt: skip
    if not others:
        return []
    found = []
    plan_names = {p.id: p.name for p in db.scalars(select(MigrationPlan).where(
        MigrationPlan.id.in_({o.plan_id for o in others})))}  # fmt: skip
    for row in rows:
        if row.action == "exclude" or row.user_id is None:
            continue
        for other in others:
            where = plan_names.get(other.plan_id, "another plan")
            if other.source_user_id == row.source_user_id and other.user_id != row.user_id:
                found.append(_conflict("mapped_elsewhere", "warning",
                                       f"In “{where}”, {_label(row)} goes to a different Sonara account.",
                                       [row.source_user_id], row.user_id))  # fmt: skip
            elif other.source_user_id != row.source_user_id and other.user_id == row.user_id:
                found.append(_conflict("mapped_elsewhere", "warning",
                                       f"In “{where}”, the account {_label(row)} goes to also receives "
                                       f"{other.source_user_name or other.source_user_id}.",
                                       [row.source_user_id, other.source_user_id], row.user_id))  # fmt: skip
    return found


def _excluded_with_data(
    db: Session, plan: MigrationPlan, rows: list[MigrationUserMapping]
) -> list[dict[str, Any]]:
    excluded = [r for r in rows if r.action == "exclude"]
    if plan.source_id is None or not excluded:
        return []
    counts = dict(db.execute(
        select(MigrationSourceMapping.source_user_id, func.count())
        .where(MigrationSourceMapping.source_id == plan.source_id,
               MigrationSourceMapping.source_user_id.in_([r.source_user_id for r in excluded]),
               MigrationSourceMapping.dest_id.isnot(None))
        .group_by(MigrationSourceMapping.source_user_id)
    ).tuples().all())  # fmt: skip
    return [_conflict("excluded_with_data", "warning",
                      f"{_label(r)} is excluded: nothing more of theirs is imported. What earlier migrations imported "
                      "for them stays where it is.", [r.source_user_id])
            for r in excluded if counts.get(r.source_user_id)]  # fmt: skip


def blocking(db: Session, plan: MigrationPlan) -> list[str]:
    """The texts of conflicts that stop a migration (approval refuses them)."""
    return [c["text"] for c in conflicts(db, plan) if c["severity"] == "blocking"]


def _field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def suggestions(db: Session, plan: MigrationPlan, source_users: list[Any]) -> list[dict[str, Any]]:
    """Suggested Sonara accounts per source account (never applied automatically): the same username, display name
    or address. Each answer row also says how the plan maps the account today, if it does."""
    mapped = {r.source_user_id: r for r in plans.user_mappings(db, plan)}
    people = list(db.scalars(select(User).where(User.kind == "person").order_by(User.username)))
    out: list[dict[str, Any]] = []
    for item in source_users:
        source_user_id = str(_field(item, "source_user_id") or "")
        if not source_user_id:
            continue
        name = str(_field(item, "name") or "").strip().lower()
        display = str(_field(item, "display_name") or "").strip().lower()
        email = str(_field(item, "email") or "").strip().lower()
        picks: list[dict[str, Any]] = []
        for person in people:
            reason = None
            if name and person.username.lower() == name:
                reason = "same username"
            elif email and person.email and person.email.lower() == email:
                reason = "same e-mail address"
            elif display and person.display_name.strip().lower() in (display, name):
                reason = "same display name"
            if reason:
                picks.append({"user_id": person.id, "username": person.username,
                              "display_name": person.display_name, "active": person.is_active, "reason": reason})  # fmt: skip
        current = mapped.get(source_user_id)
        out.append({"source_user_id": source_user_id, "name": _field(item, "name"),
                    "display_name": _field(item, "display_name"), "is_admin": bool(_field(item, "is_admin")),
                    "readable": dict(_field(item, "readable") or {}),
                    "mapping": {"action": current.action, "user_id": current.user_id} if current else None,
                    "suggestions": picks[:MAX_SUGGESTIONS]})  # fmt: skip
    return out


# --- the users category -------------------------------------------------------------------------------------------


def _approval(db: Session, job: MigrationJob, by: User) -> list[str]:
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    if plan is None:
        return []
    problems = blocking(db, plan)
    if any(
        r.action in ACCOUNT_ACTIONS and r.user_id is None for r in plans.user_mappings(db, plan)
    ) and not _manage(by):
        problems.append("Only an administrator can create accounts for other people.")
    return problems


def estimate(pctx: engine.PreviewContext) -> CategoryEstimate:
    """The preview of the accounts step: how the plan maps source accounts (counts per action), the accounts it
    would create and the conflicts to look at. Writes nothing."""
    rows = plans.user_mappings(pctx.db, pctx.plan)
    counts = {action: sum(1 for r in rows if r.action == action) for action in ("existing", "create", "historical",
                                                                                 "exclude")}  # fmt: skip
    base = pctx.adapter.estimate(pctx.adapter_ctx, "users", pctx.options)
    warnings = [c["text"] for c in conflicts(pctx.db, pctx.plan)]
    new = sum(1 for r in rows if r.action in ACCOUNT_ACTIONS and r.user_id is None)
    if new:
        warnings.append(f"{new} new account{'s' if new != 1 else ''} will be created, disabled and without a password "
                        "until claimed.")  # fmt: skip
    if not rows:
        warnings.append(
            "No source account is mapped yet: map them before approving, or their data isn't imported."
        )
    unmapped = None
    if isinstance(base.records, int):
        unmapped = max(base.records - len(rows), 0)
    return CategoryEstimate(category="users", records=base.records, matched=counts["existing"], unmatched=unmapped,
                            conflicts=sum(1 for c in conflicts(pctx.db, pctx.plan) if c["severity"] == "blocking"),
                            warnings=[*base.warnings, *warnings], details={"mappings": counts, "new_accounts": new})  # fmt: skip


def apply(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
    """Record what each source account became. Accounts were created at approval; nothing here copies a password,
    a token or an address. A source account the plan doesn't map waits in the review queue."""
    result = engine.BatchResult()
    rows = {r.source_user_id: r for r in plans.user_mappings(sctx.db, sctx.plan)} if sctx.plan else {}
    owner = sctx.job.owner_id
    for record in records:
        if not isinstance(record, UserRecord):
            result.fail(str(getattr(record, "source_user_id", "?")), "Not an account record.", "user")
            continue
        key = record.source_user_id
        row = rows.get(key)
        source_hash = mappings.source_hash({"name": record.name, "display_name": record.display_name,
                                            "is_admin": record.is_admin})  # fmt: skip
        existing = mappings.get(sctx.db, sctx.source.id, "user", key)
        if row is None:
            if mappings.skipped(existing):
                result.skipped += 1
                continue
            mapping = mappings.upsert(sctx.db, sctx.source.id, "user", key, state="review", source_hash=source_hash,
                                      details={"name": record.name}, job_id=sctx.job.id)  # fmt: skip
            if owner is not None:
                reviews.add(sctx.db, job=sctx.job, source_id=sctx.source.id, owner_id=owner,
                            kind="user_mapping_conflict", source_key=key, category="users", mapping_id=mapping.id,
                            payload={"name": record.name, "display_name": record.display_name,
                                     "is_admin": record.is_admin, "entity_type": "user",
                                     "reason": "This source account isn't mapped, so none of its data was "
                                               "imported."},
                            actions=["correct_mapping", "skip", "defer"])  # fmt: skip
            result.review += 1
            continue
        if row.action == "exclude":
            mappings.upsert(sctx.db, sctx.source.id, "user", key, state="skipped", source_hash=source_hash,
                            details={"action": "exclude"}, job_id=sctx.job.id)  # fmt: skip
            result.skipped += 1
            continue
        if row.user_id is None:
            result.fail(key, "The account for this source user wasn't created.", "user")
            continue
        mappings.upsert(sctx.db, sctx.source.id, "user", key, dest_type="user", dest_id=row.user_id,
                        state="verified", method="manual", source_hash=source_hash,
                        details={"action": row.action}, job_id=sctx.job.id)  # fmt: skip
        if row.action == "existing":
            result.matched += 1
        else:
            result.imported += 1
    return result


def rollback(db: Session, job: MigrationJob, entries: list[MigrationJournalEntry],
             dry_run: bool) -> engine.RollbackOutcome:  # fmt: skip
    """Remove the accounts the job created that nobody claimed, signed in to or received other data in since; keep
    the rest (listed). Runs after the other categories' rollbacks (the journal is walked newest first)."""
    outcome = engine.RollbackOutcome()
    for entry in entries:
        if entry.target_table != "users" or entry.op != "created":
            outcome.kept_referenced.append(entry.id)
            continue
        try:
            account = db.get(User, uuid.UUID(entry.target_id))
        except ValueError:
            outcome.review.append(entry.id)
            continue
        if account is None:
            outcome.reverted.append(entry.id)
            continue
        if account.is_active or account.password_set or account.last_login_at is not None:
            outcome.kept_modified.append(entry.id)
            outcome.notes.append(f"The account {account.username} was claimed since, so it stays.")
            continue
        others = db.scalar(select(func.count()).select_from(MigrationSourceMapping).where(
            MigrationSourceMapping.dest_type == "user", MigrationSourceMapping.dest_id == account.id,
            MigrationSourceMapping.job_id.isnot(None), MigrationSourceMapping.job_id != job.id))  # fmt: skip
        if others:
            outcome.kept_referenced.append(entry.id)
            outcome.notes.append(
                f"The account {account.username} holds data from another migration, so it stays."
            )
            continue
        if not dry_run:
            db.delete(account)
            db.flush()
        outcome.reverted.append(entry.id)
    return outcome


engine.register_category("users", estimate=estimate, apply=apply, rollback=rollback)
engine.approval_check(_approval)


__all__ = [
    "ACCOUNT_ACTIONS",
    "account_states",
    "blocking",
    "claim_link",
    "conflicts",
    "materialize",
    "suggestions",
]
