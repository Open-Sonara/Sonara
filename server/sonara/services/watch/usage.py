"""WE: per-provider monitoring usage and the per-person caps (§53.31, 53.32).

Usage: Redis hot counters during a pass, rolled up into ``monitoring_provider_usage`` (provider, UTC day): requests,
errors, throttled, ``blocked_until`` after a 429 (Quality's ``monitor.py`` precedent). The Provider Status page, the
overview's ``monitoring_request_usage`` and the budget read it.

Caps (:func:`check_cap`, implemented here by the foundation so WS, WM and WN share one check): a person's follows and
monitoring targets per kind and in total, and calendar feeds. Monitoring caps (artists, releases) stay in
``collections/monitoring.py``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.models import FollowedArtist, MonitoringTarget, User, WatchCalendarFeed
from sonara.services.watch.base import not_built, settings

# cap kind -> the ``watch`` setting that limits it (target kinds also count against ``max_targets_per_user``)
CAP_SETTINGS = {
    "follow": "max_followed_artists_per_user",
    "composition": "max_compositions_per_user",
    "label": "max_labels_per_user",
    "credit_role": "max_credit_targets_per_user",
    "search": "max_searches_per_user",
    "feed": "max_feeds_per_user",
    "channel": "max_channels_per_user",
    "module": "max_module_targets_per_user",
    "calendar_feed": "max_calendar_feeds_per_user",
}
CAP_LABELS = {
    "follow": "follow at most {n} artists",
    "composition": "monitor at most {n} compositions",
    "label": "monitor at most {n} labels",
    "credit_role": "monitor at most {n} credits",
    "search": "keep at most {n} discovery searches",
    "feed": "watch at most {n} announcement feeds",
    "channel": "watch at most {n} channels",
    "module": "keep at most {n} module targets",
    "calendar_feed": "keep at most {n} calendar feeds",
    "targets": "keep at most {n} monitoring targets",
}


def count(db: Session, user_id: uuid.UUID, kind: str) -> int:
    """How many of a cap kind the person has now (targets: active and paused, not archived; follows: rows with
    ``followed``; calendar feeds: not revoked)."""
    if kind == "follow":
        stmt = select(func.count()).select_from(FollowedArtist).where(
            FollowedArtist.user_id == user_id, FollowedArtist.followed.is_(True))  # fmt: skip
    elif kind == "calendar_feed":
        stmt = select(func.count()).select_from(WatchCalendarFeed).where(
            WatchCalendarFeed.user_id == user_id, WatchCalendarFeed.revoked_at.is_(None))  # fmt: skip
    elif kind == "targets":
        stmt = select(func.count()).select_from(MonitoringTarget).where(
            MonitoringTarget.user_id == user_id, MonitoringTarget.state != "archived")  # fmt: skip
    elif kind in CAP_SETTINGS:
        stmt = select(func.count()).select_from(MonitoringTarget).where(
            MonitoringTarget.user_id == user_id, MonitoringTarget.kind == kind,
            MonitoringTarget.state != "archived")  # fmt: skip
    else:
        raise ValueError(f"unknown cap kind {kind}")
    return int(db.scalar(stmt) or 0)


def check_cap(db: Session, user: User | uuid.UUID, kind: str, *, adding: int = 1) -> None:
    """Refuse (Conflict, ``details={"limit": <setting>, "maximum": n}``) when adding ``adding`` more of ``kind``
    (``follow``, a target kind, or ``calendar_feed``) would pass the person's cap. Target kinds are also checked
    against ``max_targets_per_user``. Archived targets and revoked feeds don't count. Call it before inserting, in the
    same transaction."""
    if kind not in CAP_SETTINGS:
        raise ValueError(f"unknown cap kind {kind}")
    user_id = user.id if isinstance(user, User) else user
    cfg = settings(db)
    checks = [(kind, CAP_SETTINGS[kind])]
    if kind not in ("follow", "calendar_feed"):
        checks.append(("targets", "max_targets_per_user"))
    for counted, setting in checks:
        maximum = int(getattr(cfg, setting))
        if count(db, user_id, counted) + adding > maximum:
            raise Conflict(f"You can {CAP_LABELS[counted].format(n=maximum)}.",
                           details={"limit": setting, "maximum": maximum})  # fmt: skip


def record(provider: str, *, requests: int = 0, errors: int = 0, throttled: int = 0) -> None:
    """Count a provider's requests, errors and 429s for today (Redis hot counter; rolled up by the pass)."""
    not_built("Provider usage")


def block(db: Session, provider: str, until: datetime) -> None:
    """Stop asking ``provider`` until ``until`` (a 429 or Retry-After): stored on today's usage row."""
    not_built("Provider usage")


def blocked_until(db: Session, provider: str) -> datetime | None:
    """When a blocked provider may be asked again (None: not blocked)."""
    not_built("Provider usage")


def summary(db: Session, *, days: int = 7) -> list[dict[str, Any]]:
    """Usage per provider and day for the last ``days`` days (``GET /watch/provider-usage``): ``[{provider, day,
    requests, errors, throttled, blocked_until, cap}]``. Server-wide numbers only, no person."""
    not_built("Provider usage")


def metrics(db: Session, user: User) -> dict[str, Any]:
    """Overview metrics owned by WE: ``monitored_artists`` (the person's), ``active_monitoring_jobs`` (their running
    refresh/watch jobs), ``provider_failures`` (providers failing or blocked now), ``deferred_jobs`` (their
    references deferred by a budget), ``monitoring_request_usage`` (``{used, cap}`` of today's total)."""
    not_built("Monitoring metrics")


__all__ = ["CAP_SETTINGS", "block", "blocked_until", "check_cap", "count", "metrics", "record", "summary"]
