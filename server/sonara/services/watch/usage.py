"""WE: per-provider monitoring usage and the per-person caps (§53.31, 53.32).

Usage: Redis hot counters during a pass, rolled up into ``monitoring_provider_usage`` (provider, UTC day): requests,
errors, throttled, ``blocked_until`` after a 429 (Quality's ``monitor.py`` precedent). The Provider Status page, the
overview's ``monitoring_request_usage`` and the budget read it.

Caps (:func:`check_cap`, implemented here by the foundation so WS, WM and WN share one check): a person's follows and
monitoring targets per kind and in total, and calendar feeds. Monitoring caps (artists, releases) stay in
``collections/monitoring.py``.
"""

from __future__ import annotations

import threading
import uuid
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.models import FollowedArtist, MonitoringProviderUsage, MonitoringTarget, User, WatchCalendarFeed
from sonara.services.watch import clock
from sonara.services.watch.base import settings

FIELDS = ("requests", "errors", "throttled")
HOT_DAYS = 3  # hot counters outlive their day long enough to be rolled up
BLOCK_DAYS = 31  # a block is looked up this far back (backoff_max_hours is at most 30 days)
DEFERRED_AFTER = timedelta(hours=1)  # a reference this late (with no failure) waits for a budget
MONITORING_JOBS = ("refresh", "watch_refresh", "watch_preview")
_pending: dict[
    tuple[date, str, str], int
] = {}  # counts kept while Redis is down (this process), rolled up later
_lock = threading.Lock()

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


def _hot_key(day: date) -> str:
    return f"watch:usage:{day.isoformat()}"


def _field(provider: str, name: str) -> str:
    return f"{provider[:24]}|{name}"


def _incr(provider: str, name: str, n: int, day: date) -> int:
    """Add ``n`` to a hot counter and return its new value (process-local while Redis is down)."""
    from sonara.core.redis import get_redis

    try:
        client = get_redis()
        value = int(client.hincrby(_hot_key(day), _field(provider, name), n))
        client.expire(_hot_key(day), int(timedelta(days=HOT_DAYS).total_seconds()))
        return value
    except Exception:
        with _lock:
            key = (day, provider, name)
            _pending[key] = _pending.get(key, 0) + n
            return _pending[key]


def record(provider: str, *, requests: int = 0, errors: int = 0, throttled: int = 0) -> None:
    """Count a provider's requests, errors and 429s for today (Redis hot counter; rolled up by the pass)."""
    day = clock.today_utc()
    for name, n in (("requests", requests), ("errors", errors), ("throttled", throttled)):
        if n:
            _incr(provider, name, n, day)


def reserve(provider: str, n: int, cap: int, *, floor: int = 0) -> bool:
    """Count ``n`` requests of ``provider`` today unless that would pass ``cap`` (then nothing is counted).
    ``floor``: what the rollup already stored today (a Redis restart forgets the hot counter, never the cap)."""
    if n <= 0:
        return True
    if cap <= 0:
        return False
    day = clock.today_utc()
    after = _incr(provider, "requests", n, day)
    if max(after, floor + n) > cap:
        _incr(provider, "requests", -n, day)
        return False
    return True


def hot(day: date | None = None) -> dict[str, dict[str, int]]:
    """Today's (or ``day``'s) hot counters per provider: ``{provider: {requests, errors, throttled}}``."""
    from sonara.core.redis import get_redis

    day = day or clock.today_utc()
    out: dict[str, dict[str, int]] = {}
    try:
        raw = get_redis().hgetall(_hot_key(day))
    except Exception:
        raw = {}
    for key, value in raw.items():
        text = key.decode() if isinstance(key, bytes) else str(key)
        provider, _, name = text.rpartition("|")
        if provider and name in FIELDS:
            try:
                out.setdefault(provider, dict.fromkeys(FIELDS, 0))[name] = max(0, int(value))
            except (TypeError, ValueError):
                continue
    with _lock:
        for (when, provider, name), pending_count in _pending.items():
            if when == day:
                row = out.setdefault(provider, dict.fromkeys(FIELDS, 0))
                row[name] = row[name] + pending_count
    return out


def _stored(db: Session, day: date) -> dict[str, MonitoringProviderUsage]:
    return {
        r.provider: r
        for r in db.scalars(select(MonitoringProviderUsage).where(MonitoringProviderUsage.day == day))
    }


def today(db: Session) -> dict[str, dict[str, int]]:
    """Today's counts per provider: the larger of the hot counter and the stored rollup, field by field."""
    day = clock.today_utc()
    out = {p: dict(v) for p, v in hot(day).items()}
    for provider, row in _stored(db, day).items():
        mine = out.setdefault(provider, dict.fromkeys(FIELDS, 0))
        for name in FIELDS:
            mine[name] = max(mine[name], int(getattr(row, name) or 0))
    return out


def rollup(db: Session) -> int:
    """Store today's and yesterday's hot counters in ``monitoring_provider_usage`` (each field keeps the larger of
    the stored value and Redis's; counts kept while Redis was down are added). Returns the rows written."""
    table = MonitoringProviderUsage
    written = 0
    now_day = clock.today_utc()
    with _lock:
        pending = dict(_pending)
        _pending.clear()
    for day in (now_day - timedelta(days=1), now_day):
        counted = hot(day)  # Redis only: the pending counts were taken out above and are added instead
        extra: dict[str, dict[str, int]] = {}
        for (when, provider, name), value in pending.items():
            if when == day:
                extra.setdefault(provider, dict.fromkeys(FIELDS, 0))[name] += value
        for provider in sorted(set(counted) | set(extra)):
            values = counted.get(provider, dict.fromkeys(FIELDS, 0))
            added = extra.get(provider, dict.fromkeys(FIELDS, 0))
            stmt = insert(table).values(provider=provider[:24], day=day,
                                        **{n: values[n] + added[n] for n in FIELDS})  # fmt: skip
            stmt = stmt.on_conflict_do_update(index_elements=["provider", "day"], set_={
                n: func.greatest(getattr(table, n), values[n]) + added[n] for n in FIELDS} | {"updated_at": func.now()})  # fmt: skip
            db.execute(stmt)
            written += 1
    if written:
        db.flush()
    return written


def block(db: Session, provider: str, until: datetime) -> None:
    """Stop asking ``provider`` until ``until`` (a 429 or Retry-After): stored on today's usage row."""
    table = MonitoringProviderUsage
    stmt = insert(table).values(provider=provider[:24], day=clock.today_utc(), blocked_until=until)
    stmt = stmt.on_conflict_do_update(index_elements=["provider", "day"], set_={
        "blocked_until": func.greatest(func.coalesce(table.blocked_until, until), until),
        "updated_at": func.now()})  # fmt: skip
    db.execute(stmt)
    db.flush()


def blocks(db: Session) -> dict[str, datetime]:
    """Providers blocked now, with when they may be asked again."""
    now = clock.now()
    rows = db.execute(select(MonitoringProviderUsage.provider, func.max(MonitoringProviderUsage.blocked_until))
                      .where(MonitoringProviderUsage.blocked_until > now,
                             MonitoringProviderUsage.day >= clock.today_utc() - timedelta(days=BLOCK_DAYS))
                      .group_by(MonitoringProviderUsage.provider)).all()  # fmt: skip
    return {provider: until for provider, until in rows if until is not None}


def blocked_until(db: Session, provider: str) -> datetime | None:
    """When a blocked provider may be asked again (None: not blocked)."""
    return blocks(db).get(provider)


def summary(db: Session, *, days: int = 7) -> list[dict[str, Any]]:
    """Usage per provider and day for the last ``days`` days (``GET /watch/provider-usage``): ``[{provider, day,
    requests, errors, throttled, blocked_until, cap}]``. Server-wide numbers only, no person."""
    caps = settings(db).provider_requests_per_day
    first = clock.today_utc() - timedelta(days=max(1, days) - 1)
    rows: dict[tuple[str, date], dict[str, Any]] = {}
    for row in db.scalars(select(MonitoringProviderUsage).where(MonitoringProviderUsage.day >= first)):
        rows[(row.provider, row.day)] = {"provider": row.provider, "day": row.day, "requests": row.requests,
                                         "errors": row.errors, "throttled": row.throttled,
                                         "blocked_until": row.blocked_until}  # fmt: skip
    day = clock.today_utc()
    for provider, values in hot(day).items():
        entry = rows.setdefault((provider, day), {"provider": provider, "day": day, "requests": 0, "errors": 0,
                                                  "throttled": 0, "blocked_until": None})  # fmt: skip
        for name in FIELDS:
            entry[name] = max(int(entry[name] or 0), values[name])
    out = [{**v, "cap": caps.get(v["provider"])} for v in rows.values()]
    return sorted(out, key=lambda v: (-v["day"].toordinal(), v["provider"]))


def metrics(db: Session, user: User) -> dict[str, Any]:
    """Overview metrics owned by WE: ``monitored_artists`` (the person's), ``active_monitoring_jobs`` (their running
    refresh/watch jobs), ``provider_failures`` (providers failing or blocked now), ``deferred_jobs`` (their
    references deferred by a budget), ``monitoring_request_usage`` (``{used, cap}`` of today's total)."""
    from sonara.models import Collection, CollectionJob, ExternalCatalogReference
    from sonara.models.collections import JOB_ACTIVE
    from sonara.services.collections import limits
    from sonara.services.collections.base import settings as collection_settings
    from sonara.services.watch import providers

    follows = select(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring != "disabled"
    )
    linked = select(FollowedArtist.collection_id).where(FollowedArtist.user_id == user.id,
                                                       FollowedArtist.collection_id.isnot(None))  # fmt: skip
    monitored = int(db.scalar(select(func.count()).select_from(follows.subquery())) or 0)
    monitored += int(db.scalar(select(func.count()).select_from(Collection).where(
        Collection.owner_id == user.id, Collection.kind == "artist", Collection.monitoring != "disabled",
        Collection.state == "active", Collection.id.notin_(linked))) or 0)  # fmt: skip
    jobs = int(db.scalar(select(func.count()).select_from(CollectionJob).where(
        CollectionJob.created_by_id == user.id, CollectionJob.kind.in_(MONITORING_JOBS),
        CollectionJob.state.in_(JOB_ACTIVE))) or 0)  # fmt: skip
    late = clock.now() - DEFERRED_AFTER
    mine = mine_references(user.id)
    deferred = int(db.scalar(select(func.count()).select_from(ExternalCatalogReference).where(
        ExternalCatalogReference.kind == "artist", ExternalCatalogReference.next_refresh_at < late,
        ExternalCatalogReference.failures == 0, mine)) or 0)  # fmt: skip
    failing = sum(1 for p in providers.status(db) if p.health in ("blocked", "failing"))
    cfg = collection_settings(db)
    return {"monitored_artists": monitored, "active_monitoring_jobs": jobs, "provider_failures": failing,
            "deferred_jobs": deferred,
            "monitoring_request_usage": {"used": limits.catalog_used(db), "cap": cfg.catalog_requests_per_day}}  # fmt: skip


def mine_references(user_id: uuid.UUID) -> Any:
    """A WHERE clause: artist references one person monitors (by library artist or MusicBrainz identity)."""
    from sqlalchemy import String, and_, cast, exists, or_

    from sonara.models import ExternalCatalogReference

    ref = ExternalCatalogReference
    follow = FollowedArtist
    return exists().where(
        follow.user_id == user_id, follow.monitoring != "disabled",
        or_(and_(ref.artist_id.isnot(None), follow.artist_id == ref.artist_id),
            and_(ref.provider == "musicbrainz", cast(follow.musicbrainz_artist_id, String) == ref.external_id),
            and_(follow.provider == ref.provider, follow.external_id == ref.external_id)))  # fmt: skip


__all__ = [
    "CAP_SETTINGS",
    "FIELDS",
    "block",
    "blocked_until",
    "blocks",
    "check_cap",
    "count",
    "hot",
    "metrics",
    "mine_references",
    "record",
    "reserve",
    "rollup",
    "summary",
    "today",
]
