"""The notification center: per-user notifications, grouping, muting and live delivery.

Services call :func:`notify` (one user) or :func:`notify_permission` (everyone holding a permission) inside
their transaction. Unread notifications that share a ``group_key`` are merged, so a burst of similar events
shows up as one entry with a count. After the transaction commits, the user's connected devices get a
``notification`` event over Sonara Connect.

Categories marked ``digest`` (Collections, Quality) can come instantly or as one daily or weekly digest (:func:`frequency`:
the person's choice, else the server's default; a server that turned digests off sends everything instantly). While
a person gets a category as a digest, :func:`notify` holds its notifications (returns None) and the category's
digest pass sends one summary per period (``notify(..., digest=True)``). A category is marked ``digest`` only once
its digest pass exists, so nothing is ever held without a summary (QD14); each digest category's server default is
its settings group's ``digest_frequency`` (:data:`DIGEST_DEFAULTS`). Quality also has severities: its notifications
below the person's threshold aren't sent, and only those its digest counts are held for it
(``services/quality/digest.py``: :func:`~sonara.services.quality.digest.wanted`,
:func:`~sonara.services.quality.digest.summarizes`).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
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
        # watch.digest_frequency). Until that digest is built nothing is sent in this category.
        Category(
            "watch",
            "Watch",
            "Releases of artists you follow or monitor (announced, date changed, delayed, cancelled, out), your release "
            "reminders, new discoveries from your monitoring targets and external playlists, and monitoring that "
            "needs attention.",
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
DIGEST_DEFAULTS = {"collections": "collections", "quality": "quality", "watch": "watch"}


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
    summarize it (``instant``: a share, a milestone, a limit reached, a workflow's report), which is sent now."""
    spec = CATEGORIES[category]
    user = db.get(User, user_id)
    if user is None or not user.is_active or not available(user, spec):
        return None
    if spec.mutable and category in muted(db, user_id):
        return None
    if category == "quality" and not digest:
        from sonara.services.quality import digest as quality_digest

        if not quality_digest.wanted(db, user_id, data):
            return None
        instant = instant or not quality_digest.summarizes(
            data
        )  # never held unless the digest counts it (QD14)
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
        row.title, row.body, row.data = title, body, data or {}
        row.count += 1
        row.updated_at = now
        db.flush()
    else:
        row = Notification(user_id=user_id, category=category, title=title, body=body, data=data or {},
                           group_key=group_key, updated_at=now)  # fmt: skip
        db.add(row)
        db.flush()
        # Webhooks hear about new notifications only, not every merge into an unread one.
        from sonara.services import webhooks

        webhooks.queue(db, user_id, row)
        _to_modules(db, user_id, row)
    payload = out(row)
    after_commit(db, lambda: _push(user_id, payload))
    return row


# Notifications modules never receive (notification.created), even for people who share their activity.
PRIVATE_CATEGORIES = frozenset({"account"})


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
    """Drop read notifications after 30 days, unread ones after 180, and keep at most 500 per user."""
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
