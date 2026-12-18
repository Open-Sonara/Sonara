"""The notification center: per-user notifications, grouping, muting and live delivery.

Services call :func:`notify` (one user) or :func:`notify_permission` (everyone holding a permission) inside
their transaction. Unread notifications that share a ``group_key`` are merged, so a burst of similar events
shows up as one entry with a count. After the transaction commits, the user's connected devices get a
``notification`` event over Sonara Connect.

Categories marked ``digest`` (Collections, Quality, Watch) can come instantly or as one daily or weekly digest
(:func:`frequency`: the person's choice, else the server's default; a server that turned digests off sends everything
instantly). While a person gets a category as a digest, :func:`notify` holds its notifications (returns None) and the
category's digest pass sends one summary per period (``notify(..., digest=True)``). A category is marked ``digest``
only once its digest pass exists, so nothing is ever held without a summary (QD14); each digest category's server
default is its settings group's ``digest_frequency`` (:data:`DIGEST_DEFAULTS`).

Categories with rules of their own register a module in :data:`CATEGORY_HOOKS` (WX3), one registry instead of a branch
per category: ``wanted`` (Quality: severities below the person's threshold aren't sent), ``summarizes`` (only what the
category's digest counts is held for it; anything else is sent at once) and ``defer_outbound`` (Watch: during the
person's quiet hours the in-app notification is written as usual, but webhooks and modules wait until
:func:`deliver_deferred` finds the quiet hours over).
"""

from __future__ import annotations

import importlib
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from types import ModuleType
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import Notification, Permission, Role, RolePermission, User, UserPreferences, UserRole
from sonara.worker.dispatch import after_commit

logger = logging.getLogger(__name__)

MAX_PER_USER = 500
READ_RETENTION = timedelta(days=30)
UNREAD_RETENTION = timedelta(days=180)


@dataclass(frozen=True, slots=True)
class Category:
    key: str
    label: str
    description: str
    permission: str | None = None  # who can receive it; None = everyone
    mutable: bool = True
    digest: bool = False  # people may get it as a daily or weekly digest instead (Phase 35, B2)


CATEGORIES: dict[str, Category] = {
    c.key: c
    for c in (
        Category(
            "playlists", "Playlists", "Playlists shared with you and changes collaborators make to yours."
        ),
        Category("imports", "Imports", "Imports that are ready for review or failed.", "imports.create"),
        Category(
            "subscriptions",
            "Subscriptions",
            "New tracks from synced sources and failed syncs.",
            "imports.create",
        ),
        Category(
            "downloads",
            "Downloads",
            "Failed downloads and downloads waiting for approval.",
            "acquisition.request",
        ),
        Category("library", "Library", "Library scans that finished with changes or failed.", "library.scan"),
        Category("system", "System", "Background tasks that keep failing.", "system.view"),
        Category("rewind", "Rewind", "Your Rewind for a year or month is ready."),
        Category(
            "flow",
            "Automations",
            "Approvals your workflows ask for, their messages, and workflows that were suspended.",
        ),
        Category(
            "collections",
            "Collections",
            "New releases of artists you monitor, completed albums and collections, missing recordings found, "
            "collections waiting for your review, and monitoring that was paused.",
            "collections.use",
            digest=True,
        ),
        # Phase 36: Sonara Quality (services/quality/digest.py): severities, and a digest that only holds what it
        # counts (its server default is quality.digest_frequency, "off": instant)
        Category(
            "quality",
            "Quality",
            "Upgrades and restores you started (waiting for approval or a backup location, finished or failed), "
            "quality digests and reports, and for people who manage Quality: damaged or suspected transcoded audio, "
            "and backups of replaced audio that fail their check, expire soon, run out of room or wait for a "
            "cleanup to be approved.",
            "quality.use",
            digest=True,
        ),
        # Phase 37: Sonara Watch (release announcements, date changes, cancellations, release day, reminders,
        # discoveries and monitoring problems); one Watch digest (services/watch/notify.py; server default
        # watch.digest_frequency), quiet hours deferring webhooks and modules (CATEGORY_HOOKS)
        Category(
            "watch",
            "Watch",
            "Releases of artists you follow or monitor (announced, date changed, delayed, cancelled, out), your release "
            "reminders, new discoveries from your monitoring targets and external playlists, and monitoring that "
            "needs attention.",
            "library.stream",
            digest=True,
        ),
        # Phase 38: Sonara Migration. One notification per job event (never per record): a preview ready for
        # approval, a migration that finished, partly finished, failed or reached a quota, items waiting for review,
        # a rollback that finished. Not a digest category: these are sent at once.
        Category(
            "migration",
            "Migration",
            "Your migrations from other music apps: previews ready to approve, migrations that finished, partly "
            "finished or failed, items waiting for your review, quotas reached and rollbacks.",
            "migration.use",
        ),
        # Phase 40: Sonara Vault (services/vault/events.py). Administrators (vault.manage): failed and overdue
        # backups, verification and restore test results, destinations and limits, recovery objectives, protection
        # blocks; everyone: their own restores and recycle bin entries about to expire. A severity threshold and a
        # digest of the routine ones (services/vault/notify.py); critical items are always sent at once.
        Category(
            "vault",
            "Backups and recovery",
            "Backups that failed or are overdue, verification and restore test results, backup destinations and "
            "limits that need attention, operations stopped by protection rules, your restores and items in your "
            "recycle bin that will be deleted soon.",
            "vault.use",
            digest=True,
        ),
        # Phase 41: Sonara Time Machine (services/timemachine/notify.py). Opt-in: nothing is sent until the person turns
        # on Time Machine notifications (CATEGORY_HOOKS wanted); memories of the day, anniversaries and reminders,
        # at most a few a day, held during the person's Time Machine quiet hours. Private: never sent to modules.
        Category(
            "timemachine",
            "Time Machine",
            "Memories from earlier years on today's date, musical anniversaries and the memory reminders you set "
            "(only when you turn on Time Machine notifications).",
            "library.stream",
        ),
        # Phase 42: Sonara Blend (services/blend/notify.py). Each person chooses the kinds in their Blend preferences
        # and per Blend (or mutes a Blend); texts are written for the recipient and never name someone who wants to
        # stay anonymous. Quiet hours hold what goes outside. Private: never sent to modules.
        Category(
            "blend",
            "Blends",
            "Blends you're in or invited to: invitations, suggestions, shared favorites, discoveries, recaps and "
            "problems. Choose the kinds in your Blend settings and in each Blend.",
            "library.stream",
            digest=True,
        ),
        # Phase 43: scrobbling (services/scrobble/sender.py). One notification when a service no longer accepts a
        # person's sign-in, until it is read; everything else is on the page.
        Category(
            "scrobbling",
            "Scrobbling",
            "A ListenBrainz or Last.fm account that has to be connected again before more plays are sent.",
            "library.stream",
        ),
        # Phase 43: Sonara Insights (services/insights/notify.py). Reports and files are told about at once; achievements
        # only to who turned that on, at once or as a digest. Texts name no music and no numbers about listening, so
        # webhooks and modules may get them; quiet hours hold what goes outside.
        Category(
            "insights",
            "Insights",
            "Reports and files you asked for that are ready or failed and, if you turn them on, your listening "
            "achievements.",
            "library.stream",
            digest=True,
        ),
        Category(
            "account",
            "Account and security",
            "New sign-ins, password and two-factor changes, and webhooks that stopped working.",
            mutable=False,
        ),
    )
}


def available(user: User, category: Category) -> bool:
    return category.permission is None or user.has_permission(category.permission)


def muted(db: Session, user_id: uuid.UUID) -> set[str]:
    prefs = db.get(UserPreferences, user_id)
    return set(prefs.muted_notifications or []) if prefs else set()


def set_muted(db: Session, user: User, categories: Sequence[str]) -> set[str]:
    unknown = [c for c in categories if c not in CATEGORIES]
    if unknown:
        raise ValidationFailed({"muted": [f"unknown categories: {', '.join(unknown)}"]})
    locked = [c for c in categories if not CATEGORIES[c].mutable]
    if locked:
        raise ValidationFailed({"muted": [f"can't be turned off: {', '.join(locked)}"]})
    prefs = user.preferences
    if prefs is None:
        prefs = UserPreferences(user_id=user.id)
        user.preferences = prefs
        db.add(prefs)
    prefs.muted_notifications = sorted(set(categories))
    db.flush()
    return set(prefs.muted_notifications)


# --- digests (Phase 35, B2) ------------------------------------------------------------------------------------

FREQUENCIES = ("instant", "daily", "weekly")


# digest category → the settings group whose ``digest_frequency`` ("off", "daily" or "weekly") is its server default
DIGEST_DEFAULTS = {
    "collections": "collections",
    "quality": "quality",
    "watch": "watch",
    "vault": "vault",
    "blend": "blend",
    "insights": "insights",
}


def default_frequency(db: Session, category: str) -> str:
    """The server's default for a digest category: ``instant`` when digests are off on the server."""
    group = DIGEST_DEFAULTS.get(category)
    if group is None:
        return "instant"
    from sonara.services.settings import GROUPS, get_group

    value = str(getattr(get_group(db, group, GROUPS[group]), "digest_frequency", "off"))
    return "instant" if value == "off" else value


def chosen_frequency(db: Session, user_id: uuid.UUID, category: str) -> str | None:
    """What the person chose for a category (None: the server's default)."""
    prefs = db.get(UserPreferences, user_id)
    chosen = ((prefs.preferences or {}).get("notification_frequency") or {}).get(category) if prefs else None
    return chosen if chosen in FREQUENCIES else None


def frequency(db: Session, user_id: uuid.UUID, category: str) -> str:
    """How the person gets a category now: ``instant``, ``daily`` or ``weekly`` (digest categories only)."""
    spec = CATEGORIES.get(category)
    if spec is None or not spec.digest:
        return "instant"
    default = default_frequency(db, category)
    if default == "instant":
        return "instant"
    return chosen_frequency(db, user_id, category) or default


def set_frequency(db: Session, user: User, category: str, value: str | None) -> None:
    """Choose a digest category's frequency (None: back to the server's default)."""
    spec = CATEGORIES.get(category)
    if spec is None or not spec.digest:
        raise ValidationFailed({"category": ["this category has no digest"]})
    if value is not None and value not in FREQUENCIES:
        raise ValidationFailed({"frequency": [f"one of {', '.join(FREQUENCIES)}"]})
    prefs = user.preferences
    if prefs is None:
        prefs = UserPreferences(user_id=user.id)
        user.preferences = prefs
        db.add(prefs)
    chosen = dict((prefs.preferences or {}).get("notification_frequency") or {})
    if value is None:
        chosen.pop(category, None)
    else:
        chosen[category] = value
    prefs.preferences = {**(prefs.preferences or {}), "notification_frequency": chosen}
    db.flush()


# --- per-category rules (Phase 37, WX3) -----------------------------------------------------------------------------

# Category → the module with its rules. A module may define any of (one it leaves out changes nothing):
#   wanted(db, user_id, data) -> bool          False: the person doesn't get it at all (Quality: below their threshold)
#   summarizes(data) -> bool                   True: the category's digest counts it, so it may be held for the digest;
#                                              False: it's sent at once (nothing is held that no digest mentions, QD14)
#   defer_outbound(db, user_id, data) -> bool  True: write the in-app notification now, but webhooks and modules wait
#                                              (Watch's quiet hours) until deliver_deferred() finds the reason gone
# Modules are imported when first needed, so a category's module may import this one.
CATEGORY_HOOKS: dict[str, str] = {
    "collections": "sonara.services.collections.digest",
    "quality": "sonara.services.quality.digest",
    "watch": "sonara.services.watch.notify",
    "vault": "sonara.services.vault.notify",
    "timemachine": "sonara.services.timemachine.notify",
    "blend": "sonara.services.blend.notify",
    "insights": "sonara.services.insights.notify",
}
# ``data[OUTBOUND]`` is "deferred" while a notification's webhooks and module delivery wait
OUTBOUND = "outbound"
DEFERRED_PER_RUN = 500


def hooks_for(category: str) -> ModuleType | None:
    """The module with a category's rules (None: the category has none)."""
    name = CATEGORY_HOOKS.get(category)
    return importlib.import_module(name) if name else None


def _deferred(hooks: ModuleType | None, db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    from sonara.services.vault import recovery_mode

    if recovery_mode.is_active(db):  # Vault recovery mode: outbound waits for production activation
        return True
    defer = getattr(hooks, "defer_outbound", None) if hooks is not None else None
    return bool(defer is not None and defer(db, user_id, data))


def notify(
    db: Session,
    user_id: uuid.UUID,
    category: str,
    title: str,
    body: str = "",
    *,
    data: dict[str, Any] | None = None,
    group_key: str | None = None,
    digest: bool = False,
    instant: bool = False,
) -> Notification | None:
    """Add a notification (or merge it into an unread one with the same ``group_key``). In a category the person
    gets as a digest, it's held for the digest (None) unless it *is* the digest (``digest``) or the digest doesn't
    summarize it (``instant``: a share, a milestone, a limit reached, a workflow's report; or the category's
    ``summarizes`` says so), which is sent now. The category's rules (:data:`CATEGORY_HOOKS`) apply."""
    spec = CATEGORIES[category]
    user = db.get(User, user_id)
    if user is None or not user.is_active or not available(user, spec):
        return None
    if spec.mutable and category in muted(db, user_id):
        return None
    hooks = hooks_for(category)
    if hooks is not None and not digest:
        wanted = getattr(hooks, "wanted", None)
        if wanted is not None and not wanted(db, user_id, data):
            return None
        summarizes = getattr(hooks, "summarizes", None)
        if summarizes is not None:
            instant = instant or not summarizes(data)  # never held unless the digest counts it (QD14)
    if spec.digest and not digest and not instant and frequency(db, user_id, category) != "instant":
        return None
    now = utcnow()
    title, body = title[:200], body[:2000]
    row = None
    if group_key:
        row = db.scalar(
            select(Notification)
            .where(Notification.user_id == user_id, Notification.group_key == group_key,
                   Notification.read_at.is_(None))
            .with_for_update()
        )  # fmt: skip
    if row is not None:
        # a merge isn't sent outward again; a delivery still waiting (quiet hours) keeps waiting
        waiting = (row.data or {}).get(OUTBOUND) == "deferred"
        row.title, row.body, row.data = (
            title,
            body,
            {**(data or {}), **({OUTBOUND: "deferred"} if waiting else {})},
        )
        row.count += 1
        row.updated_at = now
        db.flush()
    else:
        row = Notification(user_id=user_id, category=category, title=title, body=body, data=data or {},
                           group_key=group_key, updated_at=now)  # fmt: skip
        db.add(row)
        db.flush()
        # Webhooks hear about new notifications only, not every merge into an unread one.
        if _deferred(hooks, db, user_id, row.data):
            row.data = {**(row.data or {}), OUTBOUND: "deferred"}
            db.flush()
        else:
            _outward(db, user_id, row)
    payload = out(row)
    after_commit(db, lambda: _push(user_id, payload))
    return row


def _outward(db: Session, user_id: uuid.UUID, row: Notification) -> None:
    from sonara.services import webhooks

    webhooks.queue(db, user_id, row)
    _to_modules(db, user_id, row)


def deliver_deferred(db: Session, *, limit: int = DEFERRED_PER_RUN) -> int:
    """Send notifications whose webhooks and module delivery waited (quiet hours) once their category's
    ``defer_outbound`` no longer holds them, oldest first. Returns how many went out. A notification the person
    deleted meanwhile isn't sent."""
    rows = list(db.scalars(select(Notification).where(Notification.data[OUTBOUND].astext == "deferred")
                           .order_by(Notification.created_at, Notification.id).limit(limit)))  # fmt: skip
    sent = 0
    for row in rows:
        if _deferred(hooks_for(row.category), db, row.user_id, row.data):
            continue
        row.data = {k: v for k, v in (row.data or {}).items() if k != OUTBOUND}
        db.flush()
        user = db.get(User, row.user_id)
        spec = CATEGORIES.get(row.category)
        if user is None or not user.is_active or spec is None or not available(user, spec):
            continue
        _outward(db, row.user_id, row)
        sent += 1
    return sent


# Notifications modules never receive (notification.created), even for people who share their activity.
# Phase 41: personal history stays private; Phase 42: so do the people of a Blend
PRIVATE_CATEGORIES = frozenset({"account", "timemachine", "blend", "scrobbling"})


def _to_modules(db: Session, user_id: uuid.UUID, row: Notification) -> None:
    """``notification.created`` for notification modules (notifications:read), only for people who share their
    activity with modules, and never account and security notifications."""
    if row.category in PRIVATE_CATEGORIES:
        return
    from sonara.services import hooks

    hooks.emit(db, "notification.created", {"notification_id": str(row.id), "category": row.category,
                                            "title": row.title, "body": row.body}, user_id=user_id)  # fmt: skip


def notify_permission(db: Session, permission: str, category: str, title: str, body: str = "", *,
                      data: dict[str, Any] | None = None, group_key: str | None = None,
                      instant: bool = False) -> int:  # fmt: skip
    """Notify every active user who holds ``permission`` (``instant``: as :func:`notify`)."""
    user_ids = list(
        db.scalars(
            select(UserRole.user_id)
            .join(Role, Role.id == UserRole.role_id)
            .join(RolePermission, RolePermission.role_id == Role.id)
            .join(Permission, Permission.code == RolePermission.permission_code)
            .join(User, User.id == UserRole.user_id)
            .where(Permission.code == permission, User.is_active.is_(True), User.kind == "person")
            .distinct()
        )
    )
    sent = 0
    for user_id in user_ids:
        if (
            notify(db, user_id, category, title, body, data=data, group_key=group_key, instant=instant)
            is not None
        ):
            sent += 1
    return sent


def out(n: Notification) -> dict[str, Any]:
    return {
        "id": str(n.id),
        "category": n.category,
        "title": n.title,
        "body": n.body,
        "data": n.data,
        "count": n.count,
        "read": n.read_at is not None,
        "created_at": n.created_at.isoformat() if n.created_at else utcnow().isoformat(),
        "updated_at": n.updated_at.isoformat() if n.updated_at else utcnow().isoformat(),
    }


def _push(user_id: uuid.UUID, payload: dict[str, Any]) -> None:
    from sonara.db.session import session_scope
    from sonara.services.connect import hub

    try:
        with session_scope() as db:
            count = unread_count(db, user_id)
        hub.publish(user_id, {"type": "notification", "notification": payload, "unread": count})
    except Exception:  # live delivery is best effort; the notification is already stored
        logger.warning("could not push a notification", exc_info=True)


# --- reading -------------------------------------------------------------------------------------------------


def unread_count(db: Session, user_id: uuid.UUID) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(Notification)
            .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        )
        or 0
    )


def list_for(
    db: Session, user: User, *, limit: int, cursor: str | None, unread_only: bool = False,
    category: str | None = None,
) -> tuple[list[Notification], str | None]:  # fmt: skip
    """Newest activity first; a merged notification moves up when it gets new activity."""
    stmt = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    if category:
        if category not in CATEGORIES:
            raise BadRequest("Unknown category.")
        stmt = stmt.where(Notification.category == category)
    if cursor:
        stamp, last_id = decode_cursor(cursor, 2)
        from datetime import datetime

        from sqlalchemy import and_, or_

        when = datetime.fromisoformat(str(stamp))
        try:
            last = uuid.UUID(str(last_id))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        stmt = stmt.where(
            or_(Notification.updated_at < when, and_(Notification.updated_at == when, Notification.id < last))
        )
    rows = list(
        db.scalars(stmt.order_by(Notification.updated_at.desc(), Notification.id.desc()).limit(limit + 1))
    )
    next_cursor = None
    if len(rows) > limit:
        last_row = rows[limit - 1]
        next_cursor = encode_cursor([last_row.updated_at.isoformat(), str(last_row.id)])
    return rows[:limit], next_cursor


def mark_read(db: Session, user: User, ids: Sequence[uuid.UUID] | None = None, *, read: bool = True) -> int:
    """Mark the given notifications (or all of them when ``ids`` is None) read or unread."""
    stmt = update(Notification).where(Notification.user_id == user.id)
    if ids is not None:
        if not ids:
            return 0
        stmt = stmt.where(in_values(Notification.id, ids))
    if read:
        stmt = stmt.where(Notification.read_at.is_(None)).values(read_at=utcnow())
    else:
        stmt = stmt.where(Notification.read_at.isnot(None)).values(read_at=None)
    result = db.execute(stmt.execution_options(synchronize_session=False))
    db.expire_all()
    return int(getattr(result, "rowcount", 0) or 0)


def remove(db: Session, user: User, notification_id: uuid.UUID) -> None:
    result = db.execute(
        delete(Notification).where(Notification.id == notification_id, Notification.user_id == user.id)
    )
    if not getattr(result, "rowcount", 0):
        raise NotFound("Notification not found.")


def clear(db: Session, user: User, *, read_only: bool = False) -> int:
    stmt = delete(Notification).where(Notification.user_id == user.id)
    if read_only:
        stmt = stmt.where(Notification.read_at.isnot(None))
    result = db.execute(stmt)
    return int(getattr(result, "rowcount", 0) or 0)


def purge(db: Session) -> int:
    """Drop read notifications after 30 days, unread ones after 180, and keep at most 500 per user. Deliveries that
    waited for quiet hours go out first (the hourly digest and reminder passes usually sent them already)."""
    deliver_deferred(db)
    now = utcnow()
    first = db.execute(
        delete(Notification).where(
            ((Notification.read_at.isnot(None)) & (Notification.updated_at < now - READ_RETENTION))
            | (Notification.updated_at < now - UNREAD_RETENTION)
        )
    )
    ranked = (
        select(
            Notification.id,
            func.row_number()
            .over(
                partition_by=Notification.user_id,
                order_by=(Notification.updated_at.desc(), Notification.id.desc()),
            )
            .label("rank"),
        )
    ).subquery()
    second = db.execute(
        delete(Notification).where(
            Notification.id.in_(select(ranked.c.id).where(ranked.c.rank > MAX_PER_USER))
        )
    )
    return int(getattr(first, "rowcount", 0) or 0) + int(getattr(second, "rowcount", 0) or 0)
