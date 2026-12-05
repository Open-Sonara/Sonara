"""WE: the monitoring pass's scheduling and budgets (§53.30-53.32, 53.45). One batched pass per kind of work; no
scheduler per artist or target. ``collections.catalog_refresh`` (``collections/refresh.run_due``, WE) refreshes artist
and release references; ``watch.targets`` (:func:`run_targets`) checks monitoring targets through WS's
``targets.run_due(db, budget)``; both spend one :class:`~sonara.services.watch.types.RequestBudget`.

Adaptive ``next_refresh_at`` (:func:`next_refresh_at`): around a release date (``watch.interval_due_hours`` within
``due_window_days``), something announced within ``near_days`` (``interval_near_hours``), active artists
(``interval_far_hours``), inactive ones (``interval_inactive_hours``), never shorter than a monitor's own interval
allows; ±``jitter_pct``; failures back off from ``backoff_min_minutes`` to ``backoff_max_hours`` keeping the last
verified state; ``priority`` orders due references (explicit targets before speculative ones). All through the clock
seam.
"""

from __future__ import annotations

import random
import re
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.text import plain_text
from sonara.models import CollectionHistory, CollectionJob, ExternalCatalogReference, FollowedArtist, User
from sonara.services.watch import clock, events, history, usage
from sonara.services.watch.base import NotSupported, settings
from sonara.services.watch.types import InboxItem, InboxReason, RequestBudget, item_key

# ``external_catalog_references.priority``: higher first among due references
SPECULATIVE = 0  # discovery searches and other speculative work
EXPLICIT = 10  # what someone monitors explicitly
DETECTED = 50  # batched detection saw a new or upcoming release of a monitored artist: check it next
TOTAL = "*"  # the global catalog budget, where a provider name goes
FAILURES_BEFORE_ISSUE = (
    3  # a reference failing this often in a row is a monitoring issue in the Discovery Inbox
)
PROPOSAL_DAYS = 30  # enrollment proposals stay in the Discovery Inbox this long
_RATE_LIMITED = re.compile(r"HTTP 429|rate limit", re.IGNORECASE)


class PassBudget:
    """One pass's :class:`~sonara.services.watch.types.RequestBudget`: the global catalog budget
    (``limits.catalog_budget``: this run's share and what's left of the day), per-provider daily caps
    (``watch.provider_requests_per_day``, counted in Redis with the stored rollup as a floor) and 429 blocks. Also
    answers the legacy ``limits.CatalogBudget`` calls (``run_left``, ``day_left``, ``take``) so code that predates
    Watch can spend it. ``refused`` remembers what ran out (``cap``, ``day``, ``run``, ``blocked``) for the notice."""

    def __init__(self, db: Session, total: Any, *, caps: dict[str, int], blocks: dict[str, datetime],
                 floors: dict[str, int]) -> None:  # fmt: skip
        self.db, self.total = db, total
        self.caps, self.blocks, self.floors = dict(caps), dict(blocks), dict(floors)
        self.spent: dict[str, int] = {}
        self.refused: dict[str, str] = {}

    # RequestBudget
    def spend(self, provider: str, n: int = 1) -> bool:
        """Spend ``n`` requests of ``provider``; False (spending nothing) when it's blocked, over its cap or the
        total is spent: defer, never fail."""
        if n <= 0:
            return True
        if self.blocked(provider):
            self.refused.setdefault(provider, "blocked")
            return False
        cap = self.caps.get(provider)
        if cap is not None and not usage.reserve(provider, n, cap, floor=self.floors.get(provider, 0)):
            self.refused.setdefault(provider, "cap")
            return False
        if not self._total(n):
            if cap is not None:
                usage.record(provider, requests=-n)  # give the reservation back
            return False
        if cap is None:
            usage.record(provider, requests=n)
        self.spent[provider] = self.spent.get(provider, 0) + n
        return True

    def left(self, provider: str) -> int:
        if self.blocked(provider):
            return 0
        total = max(0, min(int(self.total.run_left), int(self.total.day_left)))
        cap = self.caps.get(provider)
        if cap is None:
            return total
        used = max(usage.hot().get(provider, {}).get("requests", 0), self.floors.get(provider, 0))
        return max(0, min(total, cap - used))

    def blocked(self, provider: str) -> bool:
        until = self.blocks.get(provider)
        return until is not None and until > clock.now()

    @property
    def empty(self) -> bool:
        return bool(self.total.run_left <= 0 or self.total.day_left <= 0)

    # the legacy CatalogBudget shape
    @property
    def run_left(self) -> int:
        return int(self.total.run_left)

    @property
    def day_left(self) -> int:
        return int(self.total.day_left)

    def take(self, n: int = 1) -> bool:
        """Spend from the total only (a caller that doesn't say which provider)."""
        return n <= 0 or self._total(n)

    def block(self, provider: str, until: datetime) -> None:
        """Stop asking ``provider`` until ``until``, in this pass and in the next ones."""
        current = self.blocks.get(provider)
        self.blocks[provider] = max(current, until) if current is not None else until
        usage.block(self.db, provider, until)

    def _total(self, n: int) -> bool:
        from sonara.services.collections import limits

        if limits.spend_catalog(self.db, self.total, n):
            return True
        self.refused.setdefault(TOTAL, "day" if self.total.day_left <= 0 else "run")
        return False


def budget(db: Session) -> RequestBudget:
    """This pass's request budget: the global catalog budget (``collections.catalog_requests_per_run`` / ``_per_day``)
    and per-provider daily caps (``watch.provider_requests_per_day``), Redis hot counters, the
    ``monitoring_provider_usage`` rollup and per-provider 429 blocks."""
    return pass_budget(db)


def pass_budget(db: Session) -> PassBudget:
    """:func:`budget` with its concrete type (the refresh pass also uses ``refused`` and ``block``)."""
    from sonara.services.collections import limits

    floors = {provider: int(values.get("requests", 0)) for provider, values in usage.today(db).items()}
    return PassBudget(db, limits.catalog_budget(db), caps=settings(db).provider_requests_per_day,
                      blocks=usage.blocks(db), floors=floors)  # fmt: skip


# --- failures and rate limiting -----------------------------------------------------------------------------------


def rate_limited(provider: str, message: str) -> bool:
    """Whether a provider error says it is rate limiting (HTTP 429; MusicBrainz answers 503 when over its limit)."""
    if _RATE_LIMITED.search(message):
        return True
    return provider == "musicbrainz" and "HTTP 503" in message


def note_failure(db: Session, spent: Any, provider: str, message: str) -> datetime | None:
    """Count a failed provider request; after a 429 block the provider (``backoff_min_minutes`` doubling per 429
    today, at most ``backoff_max_hours``) and return until when (None: not rate limited)."""
    throttled = rate_limited(provider, message)
    usage.record(provider, errors=1, throttled=1 if throttled else 0)
    if not throttled:
        return None
    cfg = settings(db)
    streak = max(1, int(usage.today(db).get(provider, {}).get("throttled", 1)))
    delay = min(
        timedelta(hours=cfg.backoff_max_hours),
        timedelta(minutes=cfg.backoff_min_minutes) * 2 ** min(streak - 1, 16),
    )
    until: datetime = clock.now() + delay
    if isinstance(spent, PassBudget):
        spent.block(provider, until)
    else:
        usage.block(db, provider, until)
    return until


# --- adaptive schedules -------------------------------------------------------------------------------------------


def parse_day(value: str | None) -> date | None:
    """A catalog date's first day (``YYYY`` → January 1st, ``YYYY-MM`` → the 1st); None when unreadable."""
    if not value:
        return None
    parts = value.split("-")
    try:
        return date(
            int(parts[0]), int(parts[1]) if len(parts) > 1 else 1, int(parts[2]) if len(parts) > 2 else 1
        )
    except (ValueError, IndexError):
        return None


def next_refresh_at(db: Session, ref: ExternalCatalogReference, *, upcoming: date | None,
                    last_release: date | None, failed: bool = False, now: datetime | None = None,
                    wanted: timedelta | None = None) -> datetime:  # fmt: skip
    """When a reference is due again (adaptive interval with jitter; backoff after a failure).

    * ``failed``: ``backoff_min_minutes`` doubling with ``ref.failures`` up to ``backoff_max_hours`` (no jitter), and
      never before the provider's 429 block ends; the last verified state stays.
    * ``upcoming`` (the nearest release date at day precision, or the first day of an announced month): within
      ``due_window_days`` of today (before or after) → ``interval_due_hours``; within ``near_days`` ahead →
      ``interval_near_hours``.
    * Otherwise an active artist (``last_release`` within ``active_days``, or something announced) →
      ``interval_far_hours``; else ``interval_inactive_hours``.
    * ``wanted``: the interval the monitors chose themselves (their or their profile's ``refresh_interval_hours``,
      never under the server's): it replaces the steady interval, and the release-date intervals never make it
      longer.
    * ±``jitter_pct`` so references created together spread out (MusicBrainz asks for random intervals).
    """
    cfg = settings(db)
    now = now or clock.now()
    if failed:
        failures = max(1, int(ref.failures or 1))
        delay = min(timedelta(hours=cfg.backoff_max_hours),
                    timedelta(minutes=cfg.backoff_min_minutes) * 2 ** min(failures - 1, 16))  # fmt: skip
        at: datetime = now + delay
        blocked = usage.blocked_until(db, ref.provider)
        return max(at, blocked) if blocked is not None else at
    today = now.astimezone(UTC).date()
    ahead = upcoming is not None and upcoming > today
    active = ahead or (last_release is not None and (today - last_release).days <= cfg.active_days)
    steady = timedelta(hours=cfg.interval_far_hours if active else cfg.interval_inactive_hours)
    if wanted is not None:
        steady = wanted
    interval = steady
    if upcoming is not None:
        days = (upcoming - today).days
        if abs(days) <= cfg.due_window_days:
            interval = min(steady, timedelta(hours=cfg.interval_due_hours))
        elif 0 < days <= cfg.near_days:
            interval = min(steady, timedelta(hours=cfg.interval_near_hours))
    spread = cfg.jitter_pct / 100
    return now + interval * (1 + random.uniform(-spread, spread))  # noqa: S311 - scheduling jitter, not security


# --- the monitoring target pass -----------------------------------------------------------------------------------


def run_targets(db: Session) -> dict[str, Any]:
    """``watch.targets``: build the budget and run WS's ``targets.run_due(db, budget)`` (NotSupported until WS),
    deferring with one notice and ``watch.quota_reached`` when the budget runs out. Returns counts."""
    from sonara.services.collections.base import settings as collection_settings
    from sonara.services.watch import targets, videos

    cfg = collection_settings(db)
    if not (cfg.enabled and cfg.monitoring_enabled):
        return {"skipped": "monitoring_disabled"}
    spent = pass_budget(db)
    result: dict[str, Any] = {"checked": 0, "matched": 0, "failed": 0, "deferred": 0, "videos": 0}
    unavailable: list[str] = []
    try:
        counts = targets.run_due(db, spent)
        for key in ("checked", "matched", "failed", "deferred"):
            result[key] += int(counts.get(key, 0) or 0)
    except NotSupported:
        unavailable.append("targets")
    if not spent.empty:
        try:
            result["videos"] = int(videos.discover_for_artists(db, spent, limit=20) or 0)
        except NotSupported:
            unavailable.append("videos")
    if len(unavailable) == 2:
        raise NotSupported(
            "Monitoring targets aren't built yet.", details={"feature": "The monitoring target pass"}
        )
    if unavailable:
        result["unavailable"] = unavailable
    quota_reached(db, spent, deferred=int(result["deferred"]))
    usage.rollup(db)
    return result


def _start_of_day(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def quota_reached(db: Session, spent: PassBudget, *, deferred: int) -> list[str]:
    """A daily budget ran out with work left: :func:`report_quota` for each (the global total or a provider's cap).
    The per-run share isn't a quota (the next run takes over). Returns the budgets reported now."""
    from sonara.services.collections import limits
    from sonara.services.collections.base import settings as collection_settings

    caps = settings(db).provider_requests_per_day
    counts = usage.today(db)
    reported: list[str] = []
    for provider, reason in sorted(spent.refused.items()):
        if reason == "cap":
            quota, limit, used = ("provider_requests_per_day", int(caps.get(provider, 0)),
                                  int(counts.get(provider, {}).get("requests", 0)))  # fmt: skip
        elif reason == "day":
            quota, limit, used = ("catalog_requests_per_day",
                                  int(collection_settings(db).catalog_requests_per_day), int(limits.catalog_used(db)))  # fmt: skip
        else:
            continue
        if report_quota(db, quota, provider, limit=limit, used=used, deferred=deferred):
            reported.append(f"{quota}:{provider}")
    return reported


def report_quota(db: Session, quota: str, provider: str, *, limit: int, used: int, deferred: int) -> bool:
    """Report a monitoring budget reached, at most once a UTC day per (``quota``, ``provider``): ``watch.quota_reached``
    (``resets_at`` the next UTC midnight), a server-wide history row ``quota_reached`` and one notice to the people
    who manage acquisition (``notify.send``, kind ``monitoring_problem``; skipped until Watch notifications are built).
    The work stays due; nothing fails. False when it was already reported today."""
    today = clock.today_utc()
    if _reported_today(db, quota, provider, today):
        return False
    details = {"quota": quota, "provider": provider, "limit": limit, "used": used, "deferred": deferred}
    history.record(db, "quota_reached", user_id=None, details=details)
    events.emit_system(
        db, "watch.quota_reached", {**details, "resets_at": _start_of_day(today + timedelta(days=1))}
    )
    _notify_managers(db, quota, provider, limit, today)
    return True


def _reported_today(db: Session, quota: str, provider: str, today: date) -> bool:
    return db.scalar(select(CollectionHistory.id).where(
        CollectionHistory.action == "quota_reached", CollectionHistory.user_id.is_(None),
        CollectionHistory.created_at >= _start_of_day(today), CollectionHistory.details["quota"].astext == quota,
        CollectionHistory.details["provider"].astext == provider).limit(1)) is not None  # fmt: skip


def _notify_managers(db: Session, quota: str, provider: str, limit: int, today: date) -> None:
    from sonara.services.watch import notify

    if quota == "max_discoveries_per_refresh":
        title = "More new releases than one check takes"
        body = (
            f"A {provider} check found more than {limit} release groups Sonara didn't know; the rest are stored "
            "by the next checks. Nothing was lost."
        )
    else:
        what = "the catalog request budget" if provider == TOTAL else f"{provider}'s daily request limit"
        title = "Monitoring waits for tomorrow's budget"
        body = (
            f"Sonara used {what} ({limit} requests today). Checks that didn't fit run tomorrow; nothing "
            "failed."
        )
    for user in db.scalars(select(User).where(User.is_active.is_(True), User.kind == "person").limit(500)):
        if not user.has_permission("acquisition.manage"):
            continue
        try:
            notify.send(db, user, "monitoring_problem", subject_key=f"quota:{quota}:{provider}:{today.isoformat()}",
                        title=title, body=body, link="/watch/providers",
                        data={"quota": quota, "provider": provider, "limit": limit}, severity="warning")  # fmt: skip
        except NotSupported:
            return


# --- the Discovery Inbox ------------------------------------------------------------------------------------------


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``engine``: the person's monitoring issues (a failing reference they rely on, refreshes
    deferred by a budget, a cap reached; kind ``monitoring_issue``) and enrollment proposals (kind
    ``artist_proposal``, item key ``artist:<mbid>``).

    Keys: a failing reference ``reference:<provider>:<kind>:<external id>``; references waiting for a budget, one
    item a day, ``reference:budget:<YYYY-MM-DD>``; a proposal ``artist:<mbid>`` (``artist:name:<name key>`` without
    one)."""
    items = [*_failing(db, user), *_waiting(db, user), *_proposals(db, user)]
    if since is not None:
        items = [i for i in items if i.observed_at >= since]
    items.sort(key=lambda i: i.observed_at, reverse=True)
    return items[: max(0, limit)]


def _failing(db: Session, user: User) -> list[InboxItem]:
    out = []
    refs = db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.kind == "artist", ExternalCatalogReference.failures >= FAILURES_BEFORE_ISSUE,
        usage.mine_references(user.id)).order_by(ExternalCatalogReference.last_attempt_at.desc()).limit(50))  # fmt: skip
    for ref in refs:
        name = ref.name or "an artist you monitor"
        mbid = _uuid(ref.external_id) if ref.provider == "musicbrainz" else None
        out.append(InboxItem(
            item_key=item_key("reference", f"{ref.provider}:{ref.kind}:{ref.external_id}"), kind="monitoring_issue",
            title=f"Couldn't check {name}'s releases", subtitle=plain_text(ref.last_error, 200) or None,
            source="engine", observed_at=ref.last_attempt_at or clock.now(),
            reasons=[InboxReason("provider_failing", f"{ref.provider} didn't answer {ref.failures} times in a row. "
                                                     "Sonara keeps what it knew and tries again later.")],
            actions=["dismiss", "snooze"], artist_id=ref.artist_id, musicbrainz_artist_id=mbid,
            details={"provider": ref.provider, "failures": ref.failures,
                     "next_check_at": ref.next_refresh_at.isoformat() if ref.next_refresh_at else None}))  # fmt: skip
    return out


def _waiting(db: Session, user: User) -> list[InboxItem]:
    from sqlalchemy import func

    late = clock.now() - usage.DEFERRED_AFTER
    waiting = int(db.scalar(select(func.count()).select_from(ExternalCatalogReference).where(
        ExternalCatalogReference.kind == "artist", ExternalCatalogReference.next_refresh_at < late,
        ExternalCatalogReference.failures == 0, usage.mine_references(user.id))) or 0)  # fmt: skip
    if not waiting:
        return []
    today = clock.today_utc()
    return [InboxItem(
        item_key=item_key("reference", f"budget:{today.isoformat()}"), kind="monitoring_issue",
        title=f"{waiting} artist{'s' if waiting != 1 else ''} wait{'s' if waiting == 1 else ''} for a check",
        subtitle="The server's monitoring request budget is spent for now; they're checked as it allows.",
        source="engine", observed_at=_start_of_day(today),
        reasons=[InboxReason("budget_deferred", "Checks beyond the request budget wait; nothing failed.")],
        actions=["dismiss"], details={"waiting": waiting})]  # fmt: skip


def _proposals(db: Session, user: User) -> list[InboxItem]:
    from sonara.services.collections import monitoring

    rows = db.scalars(select(CollectionHistory).where(
        CollectionHistory.user_id == user.id, CollectionHistory.action == "enrollment_proposed",
        CollectionHistory.created_at >= clock.now() - timedelta(days=PROPOSAL_DAYS),
    ).order_by(CollectionHistory.created_at.desc()).limit(200))  # fmt: skip
    monitored = {(f.artist_id, f.musicbrainz_artist_id) for f in db.scalars(select(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring != "disabled"))}  # fmt: skip
    monitored_ids = {a for a, _ in monitored if a is not None}
    monitored_mbids = {m for _, m in monitored if m is not None}
    declined = monitoring.declined(db, user.id)
    can_monitor = user.has_permission("collections.use")
    seen: set[str] = set()
    out = []
    for row in rows:
        details = row.details or {}
        artist_id, mbid = _uuid(details.get("artist_id")), _uuid(details.get("musicbrainz_artist_id"))
        name = str(details.get("artist") or details.get("name") or "")
        if not name or artist_id in monitored_ids or mbid in monitored_mbids or str(artist_id) in declined:
            continue
        key = item_key("artist", mbid) if mbid else item_key("artist", f"name:{_name_key(name)}")
        if key in seen:
            continue
        seen.add(key)
        reason = str(details.get("reason") or "Your automatic monitoring rules suggest this artist.")
        out.append(InboxItem(
            item_key=key, kind="artist_proposal", title=name, subtitle="Suggested by your automatic monitoring rules",
            source="engine", observed_at=row.created_at,
            reasons=[InboxReason(str(details.get("rule") or "enrollment_rule"), reason)],
            actions=(["monitor_artist"] if can_monitor else []) + ["dismiss", "snooze", "ignore"],
            artist_id=artist_id, musicbrainz_artist_id=mbid,
            details={"rule": details.get("rule"), "artist": name}))  # fmt: skip
    return out


def _uuid(value: Any) -> uuid.UUID | None:
    if value is None or value == "":
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _name_key(name: str) -> str:
    from sonara.services.library.text import fold

    return fold(name)[:150]


# --- enrollment previews ------------------------------------------------------------------------------------------


def run_preview_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """The ``watch_preview`` job: an enrollment preview (``params.user_id``, ``params.rules``) as its result."""
    from sonara.services.collections import enroll

    params = job.params or {}
    user = db.get(User, _uuid(params.get("user_id"))) if _uuid(params.get("user_id")) else None
    if user is None or not user.is_active:
        return {"items": [], "count": 0, "error": "The person is no longer on this server."}
    rules = params.get("rules") if isinstance(params.get("rules"), dict) else None
    limit = int(params.get("limit") or enroll.CANDIDATES)
    items = enroll.preview(db, user, rules=rules, limit=max(1, min(limit, enroll.CANDIDATES)))
    return {"items": [{k: str(v) if isinstance(v, uuid.UUID) else v for k, v in i.items()} for i in items],
            "count": len(items)}  # fmt: skip


__all__ = [
    "DETECTED",
    "EXPLICIT",
    "SPECULATIVE",
    "PassBudget",
    "budget",
    "inbox_items",
    "next_refresh_at",
    "note_failure",
    "parse_day",
    "pass_budget",
    "quota_reached",
    "rate_limited",
    "report_quota",
    "run_preview_job",
    "run_targets",
]
