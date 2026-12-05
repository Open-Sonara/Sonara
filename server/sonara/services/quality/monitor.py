"""QU: persistent quality monitoring (§52.16), the ``quality.monitor`` schedule (off by default:
``quality.monitoring_enabled``). Budgeted searches (``searches_per_run``, ``searches_per_day``) with backoff
(``search_backoff_hours`` doubling up to ``max_backoff_days``; ``max_search_attempts``) and per-provider rate limits
(Quality's own search budget, patterned on ``collections/limits.py``, QD17). State lives in ``quality_watchlist``
(``next_search_at``, ``attempts``, ``empty_searches``, ``failure``) so it survives restarts; provider failures keep
the last state; never a search per playback event. Automatic upgrade acquisitions (``auto_upgrade_enabled``, off)
always count against the shared automatic-acquisition limiter (QD12).

The search budget is counted in the database, not in memory: every ``search`` job records the UTC day it searched
on, the units it spent (one per recording searched, plus one per YouTube result described) and each provider's
outcome (``ok``, ``rate_limited``, ``error``). Today's units are the sum over today's jobs, so a restart or a second
worker never resets them. A provider that answered HTTP 429 is left out of searches for 15 minutes, doubling with
each 429 in a row up to a day; its first successful answer ends that. Manual searches ("Search for upgrade") spend
the same budget: when it's used up their job waits (``waiting_for = "budget"``) until the next UTC day.

Shared profiles (QP's ``settings.monitoring``, :mod:`.policy`): each pass puts up to :data:`SWEEP` recordings that a
shared profile with monitoring on governs and that are below their desired tier on the watchlist (reason
``below_target``; under ``preferred_mastering`` also recordings at the target whose current file is known to be
another mastering than the pinned or preferred one, reason ``mastering``), read from QP's assessed status rows (one
indexed query, no per-playback work). Entries a profile added stop again (``profile_monitoring_off``) once their
profile no longer monitors them; under ``never`` the entries Sonara added on its own (profile, temporary fallback,
integrity, suspected transcode) stop (``profile_never``) and temporary fallbacks don't join. Entries people asked
for (a person, a collection, a workflow) stay. Recordings whose last entry a person ended or that were searched as
often as allowed aren't put back on their own.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, false, func, or_, select, true, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow

if TYPE_CHECKING:
    import uuid

    from sonara.services.quality.policy import Monitoring

logger = logging.getLogger("sonara.quality.monitor")

DAY = timedelta(days=1)
BLOCK_BASE = timedelta(minutes=15)
BLOCK_MAX = timedelta(hours=24)
# temporary fallbacks and profile recordings put on the watchlist per run, and finished entries closed per run
SWEEP = 200
# recordings at their target checked per run for another mastering than the pinned or preferred one
MASTERING_SWEEP = 50
# reasons of entries a shared profile adds on its own (stopped again when the profile stops monitoring)
PROFILE_REASONS = ("below_target", "mastering")
# reasons of entries Sonara adds on its own (stopped under a profile that never monitors)
AUTOMATIC_REASONS = ("below_target", "mastering", "temporary_fallback", "integrity", "suspected_transcode")


def _day_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def today(now: datetime | None = None) -> str:
    """Today's UTC day (what search jobs record in ``result.day``)."""
    return _day_start(now or utcnow()).date().isoformat()


def resets_at(now: datetime | None = None) -> datetime:
    """When the daily search budget starts again (the next UTC midnight)."""
    return _day_start(now or utcnow()) + DAY


def _recent_results(db: Session, now: datetime, days: int = 2) -> list[dict[str, Any]]:
    from sonara.models import QualityJob

    rows = db.scalars(select(QualityJob.result).where(QualityJob.kind == "search",
                                                      QualityJob.created_at >= _day_start(now) - timedelta(days=days),
                                                      QualityJob.result.has_key("day")))  # fmt: skip
    return [r for r in rows if isinstance(r, dict)]


def used_today(db: Session, now: datetime | None = None) -> int:
    """Search units spent today (UTC)."""
    now = now or utcnow()
    day = today(now)
    total = 0
    for result in _recent_results(db, now):
        if result.get("day") == day:
            try:
                total += int(result.get("units") or 0)
            except (TypeError, ValueError):
                continue
    return total


def units_left(db: Session, now: datetime | None = None) -> int:
    """What is left of today's search budget."""
    from sonara.services.quality.base import settings

    return max(0, settings(db).searches_per_day - used_today(db, now))


def blocked_providers(db: Session, now: datetime | None = None) -> dict[str, datetime]:
    """Providers Sonara Quality leaves out of searches for now because they answered HTTP 429, with when they may
    be asked again (15 minutes, doubling per 429 in a row, at most a day)."""
    from sonara.models import QualityJob

    now = now or utcnow()
    rows = db.execute(
        select(QualityJob.result).where(QualityJob.kind == "search", QualityJob.result.has_key("searched_at"),
                                        QualityJob.created_at >= now - timedelta(days=3))
        .order_by(QualityJob.updated_at.desc()).limit(300)
    ).scalars()  # fmt: skip
    history: dict[str, list[tuple[datetime, str]]] = {}
    for result in rows:
        if not isinstance(result, dict) or not isinstance(result.get("providers"), dict):
            continue
        try:
            at = datetime.fromisoformat(str(result["searched_at"]))
        except ValueError:
            continue
        for provider, outcome in result["providers"].items():
            history.setdefault(provider, []).append((at, str(outcome)))
    blocked: dict[str, datetime] = {}
    for provider, outcomes in history.items():
        outcomes.sort(key=lambda item: item[0], reverse=True)
        streak = 0
        latest: datetime | None = None
        for at, outcome in outcomes:
            if outcome != "rate_limited":
                break
            streak += 1
            latest = latest or at
        if streak and latest is not None:
            until = latest + min(BLOCK_BASE * 2 ** min(streak - 1, 16), BLOCK_MAX)
            if until > now:
                blocked[provider] = until
    return blocked


def budget(db: Session) -> dict[str, Any]:
    """What is left of today's search budget, per provider: ``{"searches_left", "per_provider": {…}, "resets_at"}``."""
    from sonara.services.external_discovery import finding
    from sonara.services.quality.base import settings

    cfg = settings(db)
    now = utcnow()
    day = today(now)
    used = used_today(db, now)
    blocked = blocked_providers(db, now)
    counts: Counter[str] = Counter()
    last: dict[str, str] = {}
    for result in sorted(_recent_results(db, now), key=lambda r: str(r.get("searched_at") or "")):
        providers = result.get("providers") if isinstance(result.get("providers"), dict) else {}
        for provider, outcome in (providers or {}).items():
            last[provider] = str(outcome)
            if result.get("day") == day:
                counts[provider] += 1
    try:
        searchable = finding.searchable(db)
    except Exception:  # a provider's settings can't be read: show what was searched
        logger.info("could not list searchable providers", exc_info=True)
        searchable = []
    names = sorted(set(searchable) | set(counts) | set(blocked))
    per_provider = {name: {"searches_today": counts.get(name, 0), "searchable": name in searchable,
                           "blocked_until": blocked[name].isoformat() if name in blocked else None,
                           "last_outcome": last.get(name)} for name in names}  # fmt: skip
    return {"searches_left": max(0, cfg.searches_per_day - used), "searches_per_day": cfg.searches_per_day,
            "used_today": used, "searches_per_run": cfg.searches_per_run, "monitoring_enabled": cfg.monitoring_enabled,
            "auto_upgrade_enabled": cfg.auto_upgrade_enabled, "per_provider": per_provider,
            "resets_at": resets_at(now).isoformat()}  # fmt: skip


def backoff(empty_searches: int, *, hours: int, max_days: int) -> timedelta:
    """How long to wait after ``empty_searches`` searches in a row found nothing new: ``hours`` doubling each time,
    at most ``max_days``."""
    steps = max(0, min(empty_searches - 1, 20))
    wait: timedelta = timedelta(hours=hours) * (2**steps)
    return min(wait, timedelta(days=max_days))


# --- the scheduled pass ----------------------------------------------------------------------------------------------


def _expire(db: Session, now: datetime) -> int:
    """Provider candidates nobody acted on and no search found again before ``expires_at``."""
    from sonara.models import QualityUpgradeCandidate
    from sonara.services.quality import candidates

    rows = db.execute(update(QualityUpgradeCandidate)
                      .where(QualityUpgradeCandidate.state == "found", QualityUpgradeCandidate.expires_at < now)
                      .values(state="expired", reason="Not found again since; it may be gone.")
                      .returning(QualityUpgradeCandidate.track_id)).scalars().all()  # fmt: skip
    for track_id in set(rows):
        candidates.refresh_flag(db, track_id)
    return len(rows)


def _shared_monitoring(db: Session) -> dict[uuid.UUID, Monitoring]:
    """Every shared profile in use for decisions (not waiting for review) with its monitoring settings."""
    from sonara.models import QualityProfile
    from sonara.services.quality import policy

    rows = db.execute(select(QualityProfile.id, QualityProfile.settings).where(
        QualityProfile.scope == "system", QualityProfile.needs_review.is_(False)))  # fmt: skip
    return {profile_id: policy.of_settings(profile_id, settings) for profile_id, settings in rows}


def _unwatched_conditions() -> list[Any]:
    """Status rows not on the watchlist, not accepted, and not left alone (:func:`.watch.left_alone_ids`)."""
    from sonara.models import QualityWatch, RecordingQualityStatus
    from sonara.models.quality import WATCH_ACTIVE
    from sonara.services.quality import watch

    watched = select(QualityWatch.track_id).where(QualityWatch.status.in_(WATCH_ACTIVE))
    return [RecordingQualityStatus.accepted_permanently.is_(False), RecordingQualityStatus.track_id.not_in(watched),
            RecordingQualityStatus.track_id.not_in(watch.left_alone_ids())]  # fmt: skip


def _watch_fallbacks(db: Session, profiles: dict[uuid.UUID, Monitoring]) -> int:
    """Temporary fallbacks (QP's assessment) that aren't on the watchlist yet enter it (52.12), unless a person
    ended their monitoring or accepted them, they were searched as often as allowed, or their shared profile never
    monitors."""
    from sonara.models import RecordingQualityStatus
    from sonara.services.quality import watch
    from sonara.services.quality.base import QualityConflict

    never = [profile_id for profile_id, m in profiles.items() if m.policy == "never"]
    ids = list(db.scalars(select(RecordingQualityStatus.track_id).where(
        or_(RecordingQualityStatus.temporary.is_(True), RecordingQualityStatus.tier_kind.in_(("temporary", "emergency"))),
        *_unwatched_conditions(),
        or_(RecordingQualityStatus.profile_id.is_(None), RecordingQualityStatus.profile_id.not_in(never)) if never else true(),
    ).limit(SWEEP)))  # fmt: skip
    added = 0
    for track_id in ids:
        try:
            watch.request(db, None, track_id, reason="temporary_fallback")
        except QualityConflict:
            continue
        added += 1
    return added


def _stop_profile_entries(db: Session, profiles: dict[uuid.UUID, Monitoring]) -> int:
    """Entries a profile added whose recording's shared profile no longer monitors it (``profile_monitoring_off``),
    and entries Sonara added on its own under a profile that never monitors (``profile_never``)."""
    from sonara.models import QualityWatch, RecordingQualityStatus
    from sonara.models.quality import WATCH_ACTIVE
    from sonara.services.quality import watch

    watching = [profile_id for profile_id, m in profiles.items() if m.watches]
    never = [profile_id for profile_id, m in profiles.items() if m.policy == "never"]
    profile_of = RecordingQualityStatus.profile_id
    added_by_profile = and_(QualityWatch.reason.in_(PROFILE_REASONS), QualityWatch.requested_profile_id.is_not(None),
                            QualityWatch.requested_by_id.is_(None),
                            or_(profile_of.is_(None), profile_of.not_in(watching)) if watching else true())  # fmt: skip
    automatic_under_never = (
        and_(QualityWatch.reason.in_(AUTOMATIC_REASONS), profile_of.in_(never)) if never else false()
    )
    rows = db.execute(select(QualityWatch, profile_of)
                      .outerjoin(RecordingQualityStatus, RecordingQualityStatus.track_id == QualityWatch.track_id)
                      .where(QualityWatch.status.in_(WATCH_ACTIVE), or_(added_by_profile, automatic_under_never))
                      .limit(SWEEP)).all()  # fmt: skip
    for entry, profile_id in rows:
        watch.stop(db, entry, "profile_never" if profile_id in never else "profile_monitoring_off")
    if rows:
        from sonara.services.quality import events

        events.status_changed(db, [entry.track_id for entry, _ in rows])
    return len(rows)


def _watch_profiles(db: Session, profiles: dict[uuid.UUID, Monitoring]) -> int:
    """Recordings that shared profiles with monitoring on govern and that are below their desired tier (an acceptable
    tier is enough under ``stop_on_acceptable``), and under ``preferred_mastering`` recordings at the target whose
    current file is known to be another mastering, enter the watchlist (``requested_profile_id`` the profile)."""
    from sonara.models import RecordingQualityStatus, Track
    from sonara.services.quality import verify, watch
    from sonara.services.quality.base import QualityConflict

    watching = [profile_id for profile_id, m in profiles.items() if m.watches]
    if not watching:
        return 0
    status = RecordingQualityStatus
    enough = [profile_id for profile_id in watching if profiles[profile_id].policy == "stop_on_acceptable"]
    below = or_(status.compliance.in_(("below_minimum", "temporary")),
                and_(status.compliance.in_(("acceptable", "preferred")), status.tier_rank > status.desired_tier_rank))  # fmt: skip
    if enough:
        below = and_(below, or_(status.profile_id.not_in(enough),
                                func.coalesce(status.tier_kind, "").not_in(("preferred", "acceptable"))))  # fmt: skip
    rows = db.execute(select(status.track_id, status.profile_id, status.desired_tier_rank).where(
        status.profile_id.in_(watching), status.dirty.is_(False), below, *_unwatched_conditions(),
    ).order_by(status.updated_at, status.track_id).limit(SWEEP)).all()  # fmt: skip
    wanted: list[tuple[uuid.UUID, uuid.UUID | None, int | None, str]] = [
        (t, p, d, "below_target") for t, p, d in rows
    ]
    mastering = [
        profile_id for profile_id in watching if profiles[profile_id].policy == "preferred_mastering"
    ]
    if mastering and len(wanted) < SWEEP:
        by_preference = [p for p in mastering if profiles[p].preference in ("original", "remastered")]
        at_target = db.execute(select(status, Track).join(Track, Track.id == status.track_id).where(
            status.profile_id.in_(mastering), status.dirty.is_(False),
            status.compliance.in_(("acceptable", "preferred")), status.tier_rank <= status.desired_tier_rank,
            or_(status.pinned_mastering.like("file:%"), status.profile_id.in_(by_preference)) if by_preference
            else status.pinned_mastering.like("file:%"),
            *_unwatched_conditions(),
        ).order_by(func.random()).limit(min(MASTERING_SWEEP, SWEEP - len(wanted)))).all()  # fmt: skip
        for row, track in at_target:
            assert row.profile_id is not None
            answer, _ = verify.wanted_mastering(
                db, track, profiles[row.profile_id].preference, row.pinned_mastering
            )
            if answer == "no":
                wanted.append((row.track_id, row.profile_id, row.desired_tier_rank, "mastering"))
    added = 0
    for track_id, profile_id, desired, reason in wanted:
        try:
            watch.request(db, None, track_id, reason=reason, profile_id=profile_id, target_tier_rank=desired)
        except QualityConflict:
            continue
        added += 1
    return added


def _close_finished(db: Session, profiles: dict[uuid.UUID, Monitoring]) -> int:
    """Active entries whose recording reached its target tier (``satisfied``; an acceptable tier under
    ``stop_on_acceptable``) or whose fallback was accepted permanently (``stopped``). Under ``preferred_mastering``
    an entry at the target goes on while its current file is known to be another mastering (random order, so those
    never hold back the others)."""
    from sonara.models import QualityWatch, RecordingQualityStatus
    from sonara.services.quality import candidates, policy

    status = RecordingQualityStatus
    target = func.coalesce(QualityWatch.target_tier_rank, status.desired_tier_rank)
    enough = [profile_id for profile_id, m in profiles.items() if m.policy == "stop_on_acceptable"]
    rows = db.execute(select(QualityWatch, status)
                      .join(status, status.track_id == QualityWatch.track_id)
                      .where(QualityWatch.status.in_(("active", "paused")),
                             or_(status.accepted_permanently.is_(True),
                                 and_(target.is_(None), status.tier_kind == "preferred"),
                                 and_(status.tier_rank <= target, func.coalesce(status.tier_kind, "") != "rejected"),
                                 and_(status.tier_kind.in_(("preferred", "acceptable")), status.profile_id.in_(enough))
                                 if enough else false()))
                      .order_by(func.random()).limit(SWEEP)).all()  # fmt: skip
    monitoring = policy.for_tracks(db, [entry.track_id for entry, _ in rows])
    closed = 0
    for entry, _row in rows:
        closed += candidates.close_if_finished(db, entry, monitoring.get(entry.track_id))
    return closed


def _retry_deferred(db: Session) -> int:
    """Automatic upgrades the shared limiter deferred: try again now (still within it)."""
    from sonara.models import QualityWatch
    from sonara.services.quality import candidates
    from sonara.services.quality.base import settings

    if not settings(db).auto_upgrade_enabled:
        return 0
    started = 0
    for entry in db.scalars(select(QualityWatch).where(QualityWatch.status == "active",
                                                       QualityWatch.deferred_reason == "budget").limit(SWEEP)):  # fmt: skip
        if candidates.auto_upgrade(db, entry) == "started":
            started += 1
    return started


def run(db: Session) -> dict[str, Any]:
    """One monitoring pass: due watchlist entries within the budgets (``search`` jobs or inline searches). Returns a
    summary for the schedule run. Before searching it expires stale provider candidates, stops the entries profiles
    no longer monitor, puts temporary fallbacks and the recordings shared profiles monitor on the watchlist, closes
    entries whose target was reached and retries automatic upgrades the limiter deferred."""
    from sonara.models import QualityWatch
    from sonara.services.quality import candidates, jobs
    from sonara.services.quality.base import settings

    cfg = settings(db)
    if not cfg.monitoring_enabled:
        return {"skipped": "disabled"}
    now = utcnow()
    profiles = _shared_monitoring(db)
    summary: dict[str, Any] = {"expired": _expire(db, now), "profile_stopped": _stop_profile_entries(db, profiles),
                               "fallbacks_watched": _watch_fallbacks(db, profiles),
                               "profile_watched": _watch_profiles(db, profiles),
                               "closed": _close_finished(db, profiles), "upgrades_started": _retry_deferred(db)}  # fmt: skip
    now = utcnow()  # entries the sweeps just added are due in this pass too
    left = units_left(db, now)
    room = min(cfg.searches_per_run, left)
    queued = 0
    due = 0
    if room > 0:
        entries = db.scalars(select(QualityWatch).where(
            QualityWatch.status == "active",
            or_(QualityWatch.next_search_at.is_(None), QualityWatch.next_search_at <= now),
        ).order_by(QualityWatch.next_search_at.asc().nulls_first(), QualityWatch.created_at).limit(room * 3)).all()  # fmt: skip
        due = len(entries)
        for entry in entries:
            if queued >= room:
                break
            _, created = jobs.create(db, "search", user=None, track_id=entry.track_id,
                                     job_key=candidates.search_key(entry.track_id),
                                     params={"watch_id": str(entry.id), "scheduled": True}, origin=entry.origin)  # fmt: skip
            queued += int(created)
    summary.update(queued=queued, due=due, searches_left=left, budget_exhausted=left <= 0)
    return summary


__all__ = ["backoff", "blocked_providers", "budget", "resets_at", "run", "today", "units_left", "used_today"]
