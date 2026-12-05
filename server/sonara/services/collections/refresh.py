"""B2 (monitoring): catalog refreshes and future releases (§51.24, §51.47), extended by Sonara Watch (§53.30-53.32).
One batched pass (``collections.catalog_refresh``, every ten minutes) claims due ``external_catalog_references``
(``next_refresh_at``, highest ``priority`` first, ``FOR UPDATE SKIP LOCKED``) of monitored artists and releases,
refreshes each identity once however many people monitor it, within the request budget
(``services/watch/schedule.PassBudget``: ``catalog_requests_per_run`` / ``catalog_requests_per_day`` and per-provider
daily caps with 429 blocks; MusicBrainz's one request per second is shared server-wide and interactive lookups come
first). New releases: verify, check eligibility, apply exclusions, create requirements, notify, apply acquisition
behaviour. Announced releases stay placeholders. A failed or partial refresh never removes what was verified. Owns
job kind ``refresh`` (one artist's or collection's catalog, now).

Phase 37 (Sonara Watch):

* **Identity, not library rows** (WC5, WC6): references are claimed by catalog identity. A monitored follow matches a
  reference by its library artist, its MusicBrainz artist id or its provider id, so an artist outside the library
  (or one whose library row was pruned) keeps being refreshed; :func:`artist_monitors` resolves monitors the same
  way. A library artist that appears later is linked to the reference and the follows.
* **Isolation** (WC9): claimed references get a lease (``next_refresh_at`` moved :data:`LEASE` ahead) and the claim
  is committed, so no lock is held during provider calls; each reference runs in its own savepoint and any error
  marks only that reference failed; the pass commits after each reference when it owns its transaction. A pass that
  dies leaves its references due again when the lease ends (restart recovery from the database alone).
* **No double browse** (WC8): a provider whose upcoming releases come from the discography it just walked
  (:data:`UPCOMING_IN_DISCOGRAPHY`) isn't asked again.
* **No dropped rebuilds** (WC7): when a refresh announces released groups to more monitored collections than
  :data:`REBUILDS_PER_RUN` (or ``announce`` reports ids in ``result["rebuild_deferred"]``), the reference keeps a
  marker (``details.rebuild_after``, ``details.rebuild_ids``); each pass first rebuilds the marked references'
  collections whose ``refreshed_at`` is older than the marker, oldest first, at most :data:`REBUILDS_PER_RUN`.
* **Adaptive schedules** (``schedule.next_refresh_at``): around a release date, something announced soon, active or
  inactive artists, the monitors' own interval, ±jitter; failures back off (``watch.backoff_*``), never before a
  provider's 429 block ends. Batched detection (``watch/detect.py``) marks references due with priority
  ``schedule.DETECTED``; the priority goes back to ``schedule.EXPLICIT`` after the refresh.
* **Budgets** (§53.32): a refused request defers (the reference stays due, or retries in :data:`RETRY_PARTIAL`), a
  daily budget reached is reported once a day (``schedule.quota_reached``), at most
  ``watch.max_discoveries_per_refresh`` new release groups are stored per refresh (the rest on the next one), and
  nothing becomes a failed job.
* **Profile priority**: the artists a pass claims are refreshed what batched detection marked first, then by the
  highest ``refresh_priority`` of their monitors' resolved profiles, then longest due (:func:`_by_profile_priority`),
  so when the request budget runs out the artists people ranked higher have gone first.
* **Pauses**: a person's pause (``monitoring_paused_reason`` ``person``) is never resumed by :func:`_enforce_caps`,
  which pauses and resumes only for the server's limit (``cap``).
* Days come from Watch's clock (``services/watch/clock.py``).

The first refresh of an artist records its existing discography without announcing it (only releases dated after
today are announced, as upcoming). Monitoring ``manual`` refreshes only when asked (and once at the start). Discover's
"New Releases From Artists You Follow" reads :func:`stored_new_releases` for artists whose catalog is fresh here.

Phase 37 moved announcing (``announce_releases``, ``eligible``, ``_notify_people``, ``_release_day``,
``stored_new_releases``) to ``announce.py``; they are re-exported here.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any

from sqlalchemy import String, and_, cast, exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, SonaraError
from sonara.models import (
    Artist,
    Collection,
    CollectionJob,
    CollectionRequirement,
    ExternalCatalogReference,
    FollowedArtist,
    ReleaseEdition,
    ReleaseGroup,
    User,
)
from sonara.services.collections import events, history, jobs

# Phase 37: announcing moved to announce.py (release intelligence); re-exported so existing callers keep working
from sonara.services.collections.announce import _notify_people as _notify_people
from sonara.services.collections.announce import _release_day as _release_day
from sonara.services.collections.announce import announce_releases as announce_releases
from sonara.services.collections.announce import classify as classify
from sonara.services.collections.announce import eligible as eligible
from sonara.services.collections.announce import stored_new_releases as stored_new_releases
from sonara.services.collections.base import NotSupported, require_enabled, settings
from sonara.services.settings import CollectionSettings
from sonara.services.watch import clock

logger = logging.getLogger(__name__)

ARTISTS_PER_RUN = 25
GROUPS_PER_RUN = 25
PAGE = 100
MAX_PAGES = 10  # an artist's first 1000 release groups
REBUILDS_PER_RUN = 20
RELEASE_DAY_PER_RUN = 50
BACKOFF_START = timedelta(hours=1)  # the defaults of watch.backoff_min_minutes / backoff_max_hours
BACKOFF_MAX = timedelta(days=7)
RETRY_PARTIAL = timedelta(hours=1)  # a refresh the budget cut short
FRESH = timedelta(minutes=10)  # a manual refresh right after another one does nothing
FAILURES_BEFORE_NOTICE = 3
AUTOMATIC = ("manual", "disabled")  # modes the scheduled pass doesn't refresh (manual: only when asked)
LEASE = timedelta(
    minutes=30
)  # a claimed reference is the pass's for this long (then due again if the pass died)
MARKERS_PER_RUN = 50  # references with deferred rebuilds looked at per run
# providers whose upcoming releases are part of the discography walk (MusicBrainz: future-dated release groups)
UPCOMING_IN_DISCOGRAPHY = frozenset({"musicbrainz"})

# the reference being refreshed: lets artist_monitors(db, None) find who monitors an artist outside the library
_current: ContextVar[ExternalCatalogReference | None] = ContextVar(
    "collections_refresh_reference", default=None
)


@dataclass(slots=True)
class Monitor:
    """Someone (or a system collection) monitoring an artist or a release."""

    user: User | None
    follow: FollowedArtist | None
    collection: Collection | None


def _counts() -> dict[str, Any]:
    return {"artists": 0, "release_groups": 0, "baseline": 0, "new_releases": 0, "new_editions": 0, "upcoming": 0,
            "ineligible": 0, "notified": 0, "failed": 0, "deferred": 0, "tracklists": 0, "rebuilt": 0,
            "paused": 0, "resumed": 0, "release_day": 0, "skipped": 0}  # fmt: skip


def is_upcoming(value: str | None, today: str | None = None) -> bool:
    """Whether a catalog date (YYYY, YYYY-MM or YYYY-MM-DD) is still to come on ``today`` (default: today in UTC,
    Watch's clock): a day date before its day, a month or a year until the whole period has ended (WC11:
    ``watch.lifecycle.date_out``). Undated: no. The refresh pass itself classifies releases with
    ``announce.classify`` (the release's own time zone, its editions and listed tracklists)."""
    from sonara.services.watch import lifecycle

    if not value or lifecycle.period(value) is None:
        return False
    day = date.fromisoformat(today) if today else clock.today_utc()
    return not lifecycle.date_out(value, day)


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _commit(db: Session) -> None:
    """Commit when the pass owns its transaction (the worker); inside a caller's savepoint, only flush."""
    db.flush()
    if not db.in_nested_transaction():
        db.commit()


# --- budget ------------------------------------------------------------------------------------------------------


def _budget(db: Session) -> Any:
    from sonara.services.watch import schedule

    return schedule.pass_budget(db)


def _spend(db: Session, budget: Any, n: int = 1, *, provider: str | None = None) -> bool:
    """Spend ``n`` requests of ``provider`` (its cap, its 429 block and the global total); a plain catalog budget
    only has the total."""
    from sonara.services.collections import limits

    spend = getattr(budget, "spend", None)
    if provider is not None and callable(spend):
        return bool(spend(provider, n))
    return bool(limits.spend_catalog(db, budget, n))


def _empty(budget: Any) -> bool:
    return bool(budget.run_left <= 0 or budget.day_left <= 0)


def _blocked(budget: Any, provider: str) -> bool:
    check = getattr(budget, "blocked", None)
    return bool(check(provider)) if callable(check) else False


def _capped(budget: Any, provider: str) -> bool:
    """The provider's daily cap (``watch.provider_requests_per_day``) leaves nothing today."""
    left = getattr(budget, "left", None)
    return provider in (getattr(budget, "caps", None) or {}) and callable(left) and int(left(provider)) <= 0


# --- who is interested -------------------------------------------------------------------------------------------


def _mbids(artist: Artist | None, ref: ExternalCatalogReference | None) -> set[uuid.UUID]:
    found: set[uuid.UUID] = set()
    if artist is not None and artist.musicbrainz_id is not None:
        found.add(artist.musicbrainz_id)
    mbid = _uuid(ref.external_id) if ref is not None and ref.provider == "musicbrainz" else None
    if mbid is not None:
        found.add(mbid)
    return found


def _artist_clause(artist: Artist | None, artist_id: uuid.UUID | None,
                   ref: ExternalCatalogReference | None = None) -> Any:  # fmt: skip
    clauses = []
    if artist_id is not None:
        clauses.append(ReleaseGroup.artist_id == artist_id)
    mbids = _mbids(artist, ref)
    if mbids:
        clauses.append(ReleaseGroup.musicbrainz_artist_id.in_(mbids))
    return or_(*clauses) if clauses else ReleaseGroup.id.is_(None)


def _follow_identity(artist: Artist | None, artist_id: uuid.UUID | None,
                     ref: ExternalCatalogReference | None) -> list[Any]:  # fmt: skip
    """Ways a follow names the artist of a reference: its library artist, MusicBrainz artist or provider id."""
    clauses: list[Any] = []
    if artist_id is not None:
        clauses.append(FollowedArtist.artist_id == artist_id)
    mbids = _mbids(artist, ref)
    if mbids:
        clauses.append(FollowedArtist.musicbrainz_artist_id.in_(mbids))
    if ref is not None:
        clauses.append(
            and_(FollowedArtist.provider == ref.provider, FollowedArtist.external_id == ref.external_id)
        )
    return clauses


def artist_monitors(db: Session, artist_id: uuid.UUID | None, *,
                    ref: ExternalCatalogReference | None = None) -> list[Monitor]:  # fmt: skip
    """People monitoring the artist (not paused), with their artist collection; and monitored artist collections
    nobody's follow links (system collections, collections created by hand). The artist is a library artist, the
    reference ``ref`` (by default the one being refreshed), or both: follows match by library artist, MusicBrainz
    artist or provider id."""
    ref = ref if ref is not None else _current.get()
    artist = db.get(Artist, artist_id) if artist_id is not None else None
    clauses = _follow_identity(artist, artist_id, ref)
    out: list[Monitor] = []
    linked: set[uuid.UUID] = set()
    follows = list(db.scalars(select(FollowedArtist).where(
        or_(*clauses), FollowedArtist.monitoring != "disabled", FollowedArtist.monitoring_paused_at.is_(None),
    ).order_by(FollowedArtist.created_at))) if clauses else []  # fmt: skip
    for follow in follows:
        user = db.get(User, follow.user_id)
        if user is None or not user.is_active:
            continue
        collection = db.get(Collection, follow.collection_id) if follow.collection_id else None
        if collection is not None:
            linked.add(collection.id)
        out.append(Monitor(user, follow, collection))
    owner_artist = artist_id if artist_id is not None else (ref.artist_id if ref is not None else None)
    if owner_artist is not None:
        for collection in db.scalars(select(Collection).where(
                Collection.kind == "artist", Collection.artist_id == owner_artist, Collection.monitoring != "disabled",
                Collection.state == "active")):  # fmt: skip
            if collection.id not in linked:
                owner = db.get(User, collection.owner_id) if collection.owner_id else None
                out.append(Monitor(owner, None, collection))
    return out


def monitored_clause(*, automatic: bool) -> Any:
    """A WHERE clause over ``external_catalog_references``: someone monitors this artist reference (an unpaused
    follow matching it by library artist, MusicBrainz id or provider id, or an active artist collection).
    ``automatic``: only modes the scheduled pass refreshes (not ``manual``)."""
    ref = ExternalCatalogReference
    off = AUTOMATIC if automatic else ("disabled",)
    matches = or_(and_(ref.artist_id.isnot(None), FollowedArtist.artist_id == ref.artist_id),
                  and_(ref.provider == "musicbrainz",
                       cast(FollowedArtist.musicbrainz_artist_id, String) == ref.external_id),
                  and_(FollowedArtist.provider == ref.provider, FollowedArtist.external_id == ref.external_id))  # fmt: skip
    follows = exists().where(FollowedArtist.monitoring.notin_(off), FollowedArtist.monitoring_paused_at.is_(None),
                             matches)  # fmt: skip
    owned = exists().where(Collection.kind == "artist", Collection.state == "active", Collection.monitoring.notin_(off),
                           ref.artist_id.isnot(None), Collection.artist_id == ref.artist_id)  # fmt: skip
    return or_(follows, owned)


def _automatic_artists(manual_too: bool) -> Any:
    """Library artists monitored (kept for callers of the Collections era; the pass claims by identity)."""
    from sqlalchemy import union

    follows = select(FollowedArtist.artist_id).where(FollowedArtist.artist_id.isnot(None),
                                                     FollowedArtist.monitoring_paused_at.is_(None))  # fmt: skip
    owned = select(Collection.artist_id).where(Collection.kind == "artist", Collection.artist_id.isnot(None),
                                               Collection.state == "active")  # fmt: skip
    off = ("disabled",) if manual_too else AUTOMATIC
    follows = follows.where(FollowedArtist.monitoring.notin_(off))
    owned = owned.where(Collection.monitoring.notin_(off))
    return union(follows, owned)


def _effective(db: Session, monitors: list[Monitor], cfg: CollectionSettings) -> list[dict[str, Any]]:
    from sonara.services.collections import monitoring

    out = []
    for m in monitors:
        if m.follow is not None and m.user is not None:
            out.append(monitoring.effective_for_follow(db, m.user, m.follow, cfg=cfg))
        elif m.collection is not None:
            out.append(monitoring.effective_for_collection(db, m.collection, cfg=cfg))
    return out


def _interval(db: Session, monitors: list[Monitor], cfg: CollectionSettings) -> timedelta:
    """How long the catalog stays fresh: the shortest interval any monitor wants (never under the server's)."""
    hours = [int(eff["refresh_interval_hours"].value) for eff in _effective(db, monitors, cfg)]
    return timedelta(
        hours=max(cfg.refresh_interval_hours, min(hours) if hours else cfg.refresh_interval_hours)
    )


def _wanted(db: Session, monitors: list[Monitor], cfg: CollectionSettings) -> timedelta | None:
    """The interval the monitors chose themselves (a profile's ``refresh_interval_hours``; never under the server's),
    or None when they all inherit the server's (then the adaptive schedule decides)."""
    chosen = [eff["refresh_interval_hours"] for eff in _effective(db, monitors, cfg)]
    if not chosen or all(s.source == "server" for s in chosen):
        return None
    return timedelta(hours=max(cfg.refresh_interval_hours, min(int(s.value) for s in chosen)))


def _dates(db: Session, clause: Any) -> tuple[date | None, date | None]:
    """(the nearest release date around or after today, the latest release date up to today) of release groups."""
    from sonara.services.watch import schedule
    from sonara.services.watch.base import settings as watch_settings

    today = clock.today_utc()
    window = today - timedelta(days=watch_settings(db).due_window_days)
    soon = db.scalar(select(func.min(ReleaseGroup.first_release_date)).where(
        clause, func.length(ReleaseGroup.first_release_date) == 10,
        ReleaseGroup.first_release_date >= window.isoformat()))  # fmt: skip
    if soon is None:  # an announced month counts from its first day (never a release-day cadence by itself)
        soon = db.scalar(select(func.min(ReleaseGroup.first_release_date)).where(
            clause, func.length(ReleaseGroup.first_release_date) == 7,
            ReleaseGroup.first_release_date > today.isoformat()[:7]))  # fmt: skip
    last = db.scalar(select(func.max(ReleaseGroup.first_release_date)).where(
        clause, func.length(ReleaseGroup.first_release_date) >= 4,
        ReleaseGroup.first_release_date <= today.isoformat()))  # fmt: skip
    return schedule.parse_day(soon), schedule.parse_day(last)


# --- failures ----------------------------------------------------------------------------------------------------


def _failed(db: Session, ref: ExternalCatalogReference, message: str, result: dict[str, Any], *,
            not_found: bool = False, code: str = "unavailable") -> None:  # fmt: skip
    """Record a failed refresh: the last verified catalog stays, the next try backs off (``watch.backoff_min_minutes``
    doubling to ``backoff_max_hours``, and not before a provider's 429 block ends); after three failures in a row
    the people monitoring it hear that the catalog service is unavailable and ``watch.monitoring_failed`` is
    emitted."""
    from sonara.services.watch import events as watch_events
    from sonara.services.watch import schedule

    now = clock.now()
    ref.failures = (ref.failures or 0) + 1
    ref.last_error, ref.last_attempt_at = message[:500], now
    if not_found:
        ref.state = "not_found"
    elif ref.fetched_at is None:
        ref.state = "error"  # nothing was ever verified; otherwise the reference keeps its last good state
    ref.next_refresh_at = schedule.next_refresh_at(
        db, ref, upcoming=None, last_release=None, failed=True, now=now
    )
    result["failed"] += 1
    if ref.failures == FAILURES_BEFORE_NOTICE:
        watch_events.emit_system(db, "watch.monitoring_failed", {
            "provider": ref.provider, "reference_kind": ref.kind, "reference_id": ref.external_id,
            "failures": ref.failures, "error_code": code, "next_attempt_at": ref.next_refresh_at})  # fmt: skip
    if ref.failures == FAILURES_BEFORE_NOTICE and ref.kind == "artist":
        monitors = artist_monitors(db, ref.artist_id, ref=ref)
        name = ref.name or "an artist you monitor"
        for m in monitors:
            if m.user is not None:
                history.record(db, m.collection, "provider_unavailable", user_id=m.user.id,
                               details={"provider": ref.provider,
                                        "artist_id": str(ref.artist_id) if ref.artist_id else None, "artist": name,
                                        "failures": ref.failures})  # fmt: skip
        _notify_people(db, monitors, "provider_unavailable", f"Couldn't check {name}'s releases",
                       f"{ref.provider} didn't answer {ref.failures} times in a row. Sonara keeps what it knew and "
                       "tries again later.",
                       data={"artist_id": str(ref.artist_id) if ref.artist_id else None, "provider": ref.provider},
                       group_key=f"collections-provider:{ref.provider}:{clock.today_utc().isoformat()}")  # fmt: skip
    db.flush()


def _provider_failed(db: Session, ref: ExternalCatalogReference, budget: Any, exc: Exception,
                     result: dict[str, Any], *, not_found: bool = False) -> None:  # fmt: skip
    """A provider error: counted for the Provider Status page, a 429 blocks the provider, the reference backs off."""
    from sonara.services.watch import schedule

    message = str(exc) or type(exc).__name__
    if not_found:
        _failed(db, ref, message, result, not_found=True, code="not_found")
        return
    until = schedule.note_failure(db, budget, ref.provider, message)
    code = "rate_limited" if until is not None else str(getattr(exc, "code", "unavailable"))
    _failed(db, ref, message, result, code=code)


def _provider(db: Session, ref: ExternalCatalogReference, result: dict[str, Any]) -> Any:
    from sonara.providers.catalog import registry
    from sonara.services.providers import disabled

    if ref.provider in disabled(db):
        ref.last_error = "An administrator turned this integration off."
        ref.next_refresh_at = clock.now() + timedelta(hours=settings(db).refresh_interval_hours)
        result["skipped"] += 1
        return None
    provider = registry.get(ref.provider)
    if provider is None or not provider.available():
        _failed(db, ref, f"{ref.provider} isn't available on this server.", result)
        return None
    return provider


# --- artists -----------------------------------------------------------------------------------------------------


def _known(db: Session, provider: str, external_id: str) -> bool:
    return db.scalar(select(ExternalCatalogReference.external_id).where(
        ExternalCatalogReference.provider == provider, ExternalCatalogReference.external_id == external_id[:200],
        ExternalCatalogReference.kind.in_(("release_group", "release"))).limit(1)) is not None  # fmt: skip


def _store(db: Session, provider_id: str, found: Any, artist_id: uuid.UUID | None,
           before: set[uuid.UUID]) -> tuple[ReleaseGroup, bool]:  # fmt: skip
    """Store a release group from a provider answer (B1); whether it's new to Sonara."""
    from sonara.services.collections import catalog

    known = _known(db, provider_id, str(found.id))
    group = catalog.store_release_group(db, provider_id, found, artist_id=artist_id)
    return group, not known and group.id not in before


def _library_artist(db: Session, ref: ExternalCatalogReference) -> Artist | None:
    """The reference's library artist; one that appeared since (same MusicBrainz id) is linked now (WC6)."""
    if ref.artist_id is not None:
        return db.get(Artist, ref.artist_id)
    mbid = _uuid(ref.external_id) if ref.provider == "musicbrainz" else None
    if mbid is None:
        return None
    artist = db.scalar(
        select(Artist).where(Artist.musicbrainz_id == mbid).order_by(Artist.created_at).limit(1)
    )
    if artist is not None:
        from sonara.services.collections import monitoring

        ref.artist_id = artist.id
        db.flush()
        monitoring.link_library_artist(db, artist)
    return artist


def _mark_rebuild(ref: ExternalCatalogReference, at: datetime, ids: list[str]) -> None:
    details = dict(ref.details or {})
    details["rebuild_after"] = min(str(details.get("rebuild_after") or at.isoformat()), at.isoformat())
    if ids:
        details["rebuild_ids"] = sorted(set(details.get("rebuild_ids") or []) | set(ids))[:500]
    ref.details = details


def _announce(db: Session, ref: ExternalCatalogReference, groups: list[ReleaseGroup], budget: Any,
              result: dict[str, Any], *, collections: int) -> None:  # fmt: skip
    """Announce new groups (``announce.announce_releases``) and keep what its rebuild cap left for later (WC7). An
    artist outside the library is announced with ``artist_id`` None (its monitors come from the reference)."""
    released = [g for g in groups if classify(db, g) != "upcoming"]
    deferred = result.setdefault("rebuild_deferred", [])
    already = len(deferred)
    at = clock.now()
    announce_releases(db, ref.artist_id, groups, provider=ref.provider, budget=budget, result=result)
    left = [str(c) for c in result.get("rebuild_deferred", [])[already:]]
    if released and (left or collections > REBUILDS_PER_RUN):
        _mark_rebuild(ref, at, left)


def refresh_reference(db: Session, ref: ExternalCatalogReference, budget: Any, result: dict[str, Any], *,
                      manual: bool = False) -> list[ReleaseGroup]:  # fmt: skip
    """Refresh one artist identity: its discography (paged, within the budget) and its announced releases. Returns
    the release groups that are new to Sonara (already announced)."""
    token = _current.set(ref)
    try:
        return _refresh_reference(db, ref, budget, result, manual=manual)
    finally:
        _current.reset(token)


def _refresh_reference(db: Session, ref: ExternalCatalogReference, budget: Any, result: dict[str, Any], *,
                       manual: bool) -> list[ReleaseGroup]:  # fmt: skip
    from sonara.providers.catalog.base import Capability, NotFoundError, ProviderError
    from sonara.services.watch import schedule
    from sonara.services.watch.base import settings as watch_settings

    now = clock.now()
    if manual and ref.fetched_at is not None and now - ref.fetched_at < FRESH:
        result["skipped"] += 1
        return []
    provider = _provider(db, ref, result)
    if provider is None:
        return []
    artist = _library_artist(db, ref)
    first = ref.fetched_at is None
    clause = _artist_clause(artist, ref.artist_id, ref)
    before = set(db.scalars(select(ReleaseGroup.id).where(clause)))
    ref.last_attempt_at = now
    cap = None if first else watch_settings(db).max_discoveries_per_refresh
    new: list[ReleaseGroup] = []
    seen = 0
    complete = failed = capped = False
    asked = 0
    try:
        for page in range(MAX_PAGES):
            if not _spend(db, budget, provider=ref.provider):
                break
            asked += 1
            found = provider.get_artist_discography(ref.external_id, limit=PAGE, offset=page * PAGE)
            for item in found:
                if not getattr(item, "id", None) or not getattr(item, "name", None):
                    continue  # identity not verifiable: nothing to store
                if cap is not None and len(new) >= cap and not _known(db, provider.id, str(item.id)):
                    capped = True  # more discoveries than one refresh takes: the rest on the next one
                    break
                group, is_new = _store(db, provider.id, item, ref.artist_id, before)
                before.add(group.id)
                seen += 1
                if is_new:
                    new.append(group)
            if capped:
                break
            if len(found) < PAGE:
                complete = True
                break
        else:
            complete = True
        if (
            complete
            and provider.supports(Capability.UPCOMING_RELEASES)
            and provider.id not in UPCOMING_IN_DISCOGRAPHY  # WC8: the walk above already listed them
            and _spend(db, budget, provider=ref.provider)
        ):
            for item in provider.get_upcoming_releases(ref.external_id, limit=50):
                if getattr(item, "id", None) and getattr(item, "name", None):
                    group, is_new = _store(db, provider.id, item, ref.artist_id, before)
                    before.add(group.id)
                    if is_new:
                        new.append(group)
    except NotFoundError as exc:
        _provider_failed(db, ref, budget, exc, result, not_found=True)
        return []
    except ProviderError as exc:  # Unsupported, Unavailable, AuthRequired…: keep the last verified state
        _provider_failed(db, ref, budget, exc, result)
        if not new or first:
            return []
        failed = True  # what was stored before the failure is real: announce it
    if not asked and not complete:  # the budget refused the first request: nothing happened, still due
        ref.next_refresh_at = now
        result["deferred"] += 1
        db.flush()
        return []
    result["artists"] += 1
    monitors = artist_monitors(db, ref.artist_id, ref=ref)
    if complete:
        upcoming, last = _dates(db, _artist_clause(artist, ref.artist_id, ref))
        ref.state, ref.fetched_at, ref.checked_at, ref.failures, ref.last_error = "ok", now, now, 0, None
        ref.next_refresh_at = schedule.next_refresh_at(db, ref, upcoming=upcoming, last_release=last, now=now,
                                                       wanted=_wanted(db, monitors, settings(db)))  # fmt: skip
        if (ref.priority or 0) >= schedule.DETECTED:
            ref.priority = schedule.EXPLICIT
            ref.details = {k: v for k, v in (ref.details or {}).items() if k != "detected_at"}
        if artist is not None:
            ref.name = artist.name[:500]
        events.emit(db, "artist.discography_updated", None, {
            "artist_id": str(ref.artist_id) if ref.artist_id else None, "name": artist.name if artist else ref.name,
            "musicbrainz_artist_id": str(artist.musicbrainz_id) if artist and artist.musicbrainz_id else (
                ref.external_id if ref.provider == "musicbrainz" else None),
            "release_groups": seen, "new_release_groups": len(new), "provider": ref.provider})  # fmt: skip
    elif not failed:  # the budget (or the discoveries cap) cut it short: try again soon
        ref.next_refresh_at = now + RETRY_PARTIAL
        result["deferred"] += 1
        if capped and cap is not None:
            schedule.report_quota(db, "max_discoveries_per_refresh", ref.provider, limit=cap, used=len(new),
                                  deferred=1)  # fmt: skip
    db.flush()
    # the first refresh records the discography; only what's still to come (precision-aware) is announced
    announce = [g for g in new if not first or classify(db, g) == "upcoming"]
    if first:
        result["baseline"] += 1
    if announce:
        collections = len({m.collection.id for m in monitors if m.collection is not None})
        _announce(db, ref, announce, budget, result, collections=collections)
    return new


# --- the new-release flow (§51.24) --------------------------------------------------------------------------------


def release_type_fits(
    primary: str | None, secondary: Iterable[str] | None, types: Iterable[str] | None
) -> bool:
    """Whether a release's types are among the wanted ones: its primary type or a secondary type is listed, and
    every secondary type is (``["album", "ep"]`` leaves out live albums and compilations; ``["album", "live"]`` takes
    studio and live albums)."""
    wanted = set(types or [])
    if not wanted:
        return True
    extra = set(secondary or [])
    return bool(({primary or "other"} | extra) & wanted) and extra <= wanted


def _group_item(group: ReleaseGroup) -> Any:
    from sonara.services.collections.exclusions import Item

    return Item(title=group.title, artist=group.artist_name or "",
                artist_id=str(group.artist_id) if group.artist_id else None, release_group_id=str(group.id),
                primary_type=group.primary_type, secondary_types=list(group.secondary_types or []),
                release_date=group.first_release_date, release_year=group.first_release_year)  # fmt: skip


def _main_edition(db: Session, group: ReleaseGroup) -> ReleaseEdition | None:
    rows = list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == group.id)))
    if not rows:
        return None
    return sorted(rows, key=lambda e: (e.status not in (None, "official"), "deluxe" in (e.edition_kinds or []),
                                       e.release_date or "9999", str(e.id)))[0]  # fmt: skip


def _fetch_tracklist(
    db: Session, edition: ReleaseEdition | None, budget: Any, result: dict[str, Any]
) -> bool:
    from sonara.services.collections import catalog

    if edition is None or edition.catalog_state == "complete" or _empty(budget):
        return False
    try:
        fetched = bool(catalog.fetch_release(db, edition, budget=budget))
    except NotSupported:
        return False
    if fetched:
        result["tracklists"] += 1
    return fetched


def rebuild(db: Session, collection: Collection, result: dict[str, Any], *, acquire_new: bool = True) -> None:
    """Bring a monitored collection's requirements up to date (B1's rebuild, which applies the exclusion rules),
    then apply its acquisition mode to the new missing ones: ``wishlist`` and ``ask`` request them through the
    acquisition pipeline; ``auto`` is left to the limited ``collections.acquire`` pass."""
    from sonara.services.collections import acquire, requirements

    if collection.state != "active":
        return

    def missing() -> set[uuid.UUID]:
        return set(db.scalars(select(CollectionRequirement.id).where(
            CollectionRequirement.collection_id == collection.id, CollectionRequirement.state == "eligible",
            CollectionRequirement.satisfaction == "missing")))  # fmt: skip

    # what's missing before, so only what the rebuild adds is requested (timestamps can't tell: one transaction)
    before = missing()
    try:
        with db.begin_nested():
            requirements.rebuild(db, collection)
    except NotSupported:
        try:
            requirements.scan(db, None, collection)
        except NotSupported:
            return
        return
    collection.refreshed_at = clock.now()  # WC7: a marker older than this is done for this collection
    result["rebuilt"] += 1
    if (
        not acquire_new
        or collection.acquisition_mode not in ("wishlist", "ask")
        or collection.owner_id is None
    ):
        return
    owner = db.get(User, collection.owner_id)
    added = sorted(missing() - before)
    if owner is None or not added:
        return
    # Sonara Watch (§53.3): the owner's profile actions per release type decide what's asked for now
    wanted, wished = acquire.split_by_action(db, collection, added)
    for m in wished:
        try:
            with db.begin_nested():
                acquire.to_wishlist(db, owner, m, collection=collection)
        except SonaraError:
            result["deferred"] += 1
    if not wanted:
        return
    try:
        with db.begin_nested():
            acquire.complete(db, owner, collection, requirement_ids=wanted)
    except (NotSupported, SonaraError):  # not built yet, over a limit, or waiting for a preview: in Missing
        result["deferred"] += 1


# --- release groups ----------------------------------------------------------------------------------------------


def group_monitors(db: Session, group_id: uuid.UUID) -> list[Monitor]:
    out = []
    for collection in db.scalars(select(Collection).where(Collection.release_group_id == group_id,
                                                          Collection.kind == "release_group",
                                                          Collection.monitoring != "disabled",
                                                          Collection.state == "active")):  # fmt: skip
        owner = db.get(User, collection.owner_id) if collection.owner_id else None
        out.append(Monitor(owner, None, collection))
    return out


def refresh_group_reference(db: Session, ref: ExternalCatalogReference, budget: Any, result: dict[str, Any], *,
                            manual: bool = False) -> list[ReleaseEdition]:  # fmt: skip
    """Refresh a monitored release group: its editions (new ones announced) and the preferred edition's tracklist;
    the collections monitoring it are rebuilt when something changed (beyond :data:`REBUILDS_PER_RUN`, on the next
    passes)."""
    from sonara.providers.catalog.base import NotFoundError, ProviderError
    from sonara.services.collections import catalog
    from sonara.services.watch import schedule

    now = clock.now()
    if (
        manual and ref.fetched_at is not None and now - ref.fetched_at < FRESH
    ) or ref.release_group_id is None:
        result["skipped"] += 1
        return []
    provider = _provider(db, ref, result)
    if provider is None or not _spend(db, budget, provider=ref.provider):
        if provider is not None:
            ref.next_refresh_at = now + RETRY_PARTIAL
            result["deferred"] += 1
        return []
    group = db.get(ReleaseGroup, ref.release_group_id)
    before = set(
        db.scalars(select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == ref.release_group_id))
    )
    ref.last_attempt_at = now
    try:
        found = provider.get_release_group(ref.external_id)
        stored = catalog.store_release_group(
            db, provider.id, found, artist_id=group.artist_id if group else None
        )
    except NotFoundError as exc:
        _provider_failed(db, ref, budget, exc, result, not_found=True)
        return []
    except ProviderError as exc:
        _provider_failed(db, ref, budget, exc, result)
        return []
    first = ref.fetched_at is None
    monitors = group_monitors(db, stored.id)
    released = schedule.parse_day(stored.first_release_date)
    today = clock.today_utc()
    ref.state, ref.fetched_at, ref.checked_at, ref.failures, ref.last_error = "ok", now, now, 0, None
    ref.next_refresh_at = schedule.next_refresh_at(
        db, ref, upcoming=released, last_release=released if released is not None and released <= today else None,
        now=now, wanted=_wanted(db, monitors, settings(db)))  # fmt: skip
    result["release_groups"] += 1
    new = list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == stored.id,
                                                       ReleaseEdition.id.notin_(before or {uuid.uuid4()}))))  # fmt: skip
    changed = bool(new)
    for collection in [m.collection for m in monitors if m.collection is not None]:
        preferred = (
            db.get(ReleaseEdition, collection.edition_id)
            if collection.edition_id
            else _main_edition(db, stored)
        )
        changed = _fetch_tracklist(db, preferred, budget, result) or changed
    if new and not first:
        result["new_editions"] += len(new)
        for edition in new:
            events.emit(db, "release.edition_discovered", None, {
                "release_group_id": str(stored.id), "edition_id": str(edition.id), "title": edition.title,
                "edition_label": edition.edition_label, "country": edition.country,
                "release_date": edition.release_date})  # fmt: skip
        for m in monitors:
            if m.user is not None and m.collection is not None:
                history.record(db, m.collection, "release_discovered", user_id=m.user.id, details={
                    "release_group_id": str(stored.id), "title": stored.title, "editions": len(new),
                    "upcoming": False})  # fmt: skip
        labels = ", ".join(e.edition_label or e.title for e in new[:3])
        result["notified"] += _notify_people(
            db, monitors, "new_release", f"New edition of {stored.title}", labels,
            data={"release_group_id": str(stored.id),
                  **({"collection_id": str(monitors[0].collection.id)} if monitors and monitors[0].collection else {})},
            group_key=f"collections-edition:{stored.id}:{today.isoformat()}")  # fmt: skip
    if changed:
        collections = [m.collection for m in monitors if m.collection is not None]
        for collection in collections[:REBUILDS_PER_RUN]:
            rebuild(db, collection, result)
        if len(collections) > REBUILDS_PER_RUN:  # WC7: the rest on the next passes, never dropped
            _mark_rebuild(ref, now, [str(c.id) for c in collections[REBUILDS_PER_RUN:]])
    db.flush()
    return new


# --- the scheduled pass ------------------------------------------------------------------------------------------


def _pause_event(db: Session, follow: FollowedArtist, event: str, reason: str) -> None:
    from sonara.services.watch import events as watch_events

    watch_events.emit_user(db, event, follow.user_id, {
        "followed_artist_id": follow.id, "target_id": None, "artist_id": follow.artist_id,
        "musicbrainz_artist_id": follow.musicbrainz_artist_id, "name": follow.name, "reason": reason})  # fmt: skip
    watch_events.publish(db, [follow.user_id], "watch.monitoring_changed", {
        "followed_artist_id": follow.id, "state": "paused" if event == "watch.monitoring_paused" else "active"})  # fmt: skip


def _enforce_caps(db: Session, cfg: CollectionSettings, result: dict[str, Any]) -> None:
    """Pause monitoring beyond a person's limit (an administrator lowered it), newest first (reason ``cap``), and
    resume what the limit paused when there's room again. A person's own pause is never undone here. Paused artists
    aren't refreshed and send nothing; nothing is deleted."""
    from sonara.services.collections import digest
    from sonara.services.watch import history as watch_history

    cap = cfg.max_monitored_artists_per_user
    now = clock.now()
    active = (select(FollowedArtist.user_id, func.count().label("n"))
              .where(FollowedArtist.monitoring != "disabled", FollowedArtist.monitoring_paused_at.is_(None))
              .group_by(FollowedArtist.user_id).subquery())  # fmt: skip
    for user_id, n in db.execute(select(active.c.user_id, active.c.n).where(active.c.n > cap)).all():
        extra = list(db.scalars(select(FollowedArtist).where(
            FollowedArtist.user_id == user_id, FollowedArtist.monitoring != "disabled",
            FollowedArtist.monitoring_paused_at.is_(None),
        ).order_by(FollowedArtist.monitoring_started_at.desc().nulls_last()).limit(n - cap)))  # fmt: skip
        for follow in extra:
            follow.monitoring_paused_at, follow.monitoring_paused_reason = now, "cap"
            watch_history.record(db, "monitoring_paused", user_id=user_id, details={
                "artist_id": str(follow.artist_id) if follow.artist_id else None, "artist": follow.name,
                "followed_artist_id": str(follow.id), "reason": "cap"})  # fmt: skip
            _pause_event(db, follow, "watch.monitoring_paused", "cap")
        result["paused"] += len(extra)
        if extra:
            digest.notify(db, user_id, "monitoring_paused", "Monitoring paused",
                          f"You monitor more artists than this server allows ({cap}). Monitoring of "
                          f"{len(extra)} artist{'s' if len(extra) != 1 else ''} is paused; nothing was removed.",
                          group_key=f"collections-paused:{clock.today_utc().isoformat()}")  # fmt: skip
    by_cap = or_(
        FollowedArtist.monitoring_paused_reason == "cap", FollowedArtist.monitoring_paused_reason.is_(None)
    )
    paused = (select(FollowedArtist.user_id).where(FollowedArtist.monitoring != "disabled",
                                                   FollowedArtist.monitoring_paused_at.isnot(None), by_cap)
              .distinct())  # fmt: skip
    for (user_id,) in db.execute(paused).all():
        n = db.scalar(select(func.count()).select_from(FollowedArtist).where(
            FollowedArtist.user_id == user_id, FollowedArtist.monitoring != "disabled",
            FollowedArtist.monitoring_paused_at.is_(None))) or 0  # fmt: skip
        if n >= cap:
            continue
        back = list(db.scalars(select(FollowedArtist).where(
            FollowedArtist.user_id == user_id, FollowedArtist.monitoring_paused_at.isnot(None), by_cap,
            FollowedArtist.monitoring != "disabled").order_by(FollowedArtist.monitoring_started_at).limit(cap - n)))  # fmt: skip
        for follow in back:
            follow.monitoring_paused_at, follow.monitoring_paused_reason = None, None
            watch_history.record(db, "monitoring_resumed", user_id=user_id, details={
                "artist_id": str(follow.artist_id) if follow.artist_id else None, "artist": follow.name,
                "followed_artist_id": str(follow.id), "reason": "cap"})  # fmt: skip
            _pause_event(db, follow, "watch.monitoring_resumed", "cap")
        result["resumed"] += len(back)
    db.flush()


def ensure_identity_references(db: Session, *, musicbrainz_ids: Iterable[str] | None = None,
                               limit: int = 100) -> int:  # fmt: skip
    """Catalog references for monitored follows that name an artist only by catalog identity (outside the library,
    or a MusicBrainz id found later); ``musicbrainz_ids`` limits it to those artists. Returns references made."""
    from sonara.services.collections import monitoring

    ref = ExternalCatalogReference
    missing = ~exists().where(ref.provider == "musicbrainz", ref.kind == "artist",
                              ref.external_id == cast(FollowedArtist.musicbrainz_artist_id, String))  # fmt: skip
    stmt = select(FollowedArtist).where(FollowedArtist.monitoring != "disabled",
                                        FollowedArtist.musicbrainz_artist_id.isnot(None), missing)  # fmt: skip
    if musicbrainz_ids is not None:
        wanted = [m for m in (_uuid(v) for v in musicbrainz_ids) if m is not None]
        if not wanted:
            return 0
        stmt = stmt.where(FollowedArtist.musicbrainz_artist_id.in_(wanted))
    made = 0
    for follow in db.scalars(stmt.limit(limit)):
        made += len(monitoring.ensure_follow_refs(db, follow))
    return made


def _ensure_references(db: Session) -> None:
    """Monitored library artists with a MusicBrainz id but no catalog reference yet (enrichment found the id after
    monitoring began), and monitored follows known only by catalog identity."""
    from sonara.services.collections import monitoring

    rows = db.execute(select(Artist, FollowedArtist).join(FollowedArtist, FollowedArtist.artist_id == Artist.id).where(
        FollowedArtist.monitoring != "disabled", Artist.musicbrainz_id.isnot(None),
        ~select(ExternalCatalogReference.external_id).where(
            ExternalCatalogReference.kind == "artist", ExternalCatalogReference.artist_id == Artist.id).exists(),
    ).limit(100)).all()  # fmt: skip
    for artist, follow in rows:
        monitoring.ensure_artist_refs(db, artist, follow)
    ensure_identity_references(db)


def _claim(
    db: Session, kind: str, clause: Any, limit: int
) -> list[tuple[ExternalCatalogReference, datetime | None]]:
    """Due references, most important first, leased to this pass (committed when the pass owns its transaction, so
    no lock is held while providers answer). Each comes with the time it was due."""
    now = clock.now()
    refs = list(db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.kind == kind, ExternalCatalogReference.next_refresh_at <= now, clause,
    ).order_by(ExternalCatalogReference.priority.desc(), ExternalCatalogReference.next_refresh_at)
        .limit(limit).with_for_update(skip_locked=True)))  # fmt: skip
    claimed = [(ref, ref.next_refresh_at) for ref in refs]
    for ref, _ in claimed:
        ref.next_refresh_at = now + LEASE
    _commit(db)
    return claimed


def _profile_priority(db: Session, ref: ExternalCatalogReference) -> int:
    """The highest ``refresh_priority`` (-100 to 100; 0 when nobody chose one) of the profiles resolved for the
    people monitoring an artist reference (``watch.profiles.resolve``: a follow's overrides and profile, the person's
    default profile, their Collections defaults)."""
    from sonara.services.watch import profiles

    best: int | None = None
    for m in artist_monitors(db, ref.artist_id, ref=ref):
        if m.user is None:
            continue
        found = profiles.resolve(db, m.user, follow=m.follow, collection=m.collection if m.follow is None else None,
                                 keys=["refresh_priority"]).get("refresh_priority")  # fmt: skip
        value = found.value if found is not None else None
        if isinstance(value, int) and not isinstance(value, bool):
            best = value if best is None else max(best, value)
    return best or 0


def _by_profile_priority(
    db: Session, claimed: list[tuple[ExternalCatalogReference, datetime | None]]
) -> list[tuple[ExternalCatalogReference, datetime | None]]:
    """The claimed artist references in the order the pass refreshes them, which decides who goes first when the
    request budget runs out before the end: what batched detection marked first (``priority``), then the monitors'
    highest profile ``refresh_priority`` (:func:`_profile_priority`), then the longest due (the claim's order)."""
    if len(claimed) < 2:
        return claimed
    wanted = {(ref.provider, ref.external_id): _profile_priority(db, ref) for ref, _ in claimed}
    return sorted(
        claimed, key=lambda item: (-(item[0].priority or 0), -wanted[(item[0].provider, item[0].external_id)])
    )


def _isolated(
    db: Session, ref: ExternalCatalogReference, work: Callable[[], Any], result: dict[str, Any]
) -> None:
    """Run one reference's refresh in a savepoint: any error rolls back only its changes and marks it failed."""
    try:
        with db.begin_nested():
            work()
    except Exception as exc:  # one bad reference never rolls back (or stops) the others (WC9)
        logger.exception("catalog refresh failed", extra={"provider": ref.provider, "kind": ref.kind})
        db.refresh(ref)
        _failed(db, ref, f"Sonara couldn't refresh this ({type(exc).__name__}); it tries again later.", result,
                code="internal")  # fmt: skip


def _run_claimed(db: Session, claimed: list[tuple[ExternalCatalogReference, datetime | None]], budget: Any,
                 result: dict[str, Any],
                 refresh: Callable[[Session, ExternalCatalogReference, Any, dict[str, Any]], Any]) -> None:  # fmt: skip
    for index, (ref, due_at) in enumerate(claimed):
        if _empty(budget):  # the rest stays due as it was: deferred, not failed
            for later, was in claimed[index:]:
                later.next_refresh_at = was
            result["deferred"] += len(claimed) - index
            _commit(db)
            break
        if _blocked(budget, ref.provider):  # rate limited: asked again when the block ends
            ref.next_refresh_at = budget.blocks.get(ref.provider) or due_at
            result["deferred"] += 1
            _commit(db)
            continue
        if _capped(budget, ref.provider):  # the provider's daily cap is spent: due as it was, deferred
            ref.next_refresh_at = due_at
            result["deferred"] += 1
            budget.refused.setdefault(ref.provider, "cap")
            _commit(db)
            continue
        _isolated(db, ref, partial(refresh, db, ref, budget, result), result)
        _commit(db)


def _rebuild_deferred(db: Session, result: dict[str, Any]) -> None:
    """WC7: collections a refresh couldn't rebuild in its run (over :data:`REBUILDS_PER_RUN`), oldest first."""
    room = REBUILDS_PER_RUN
    refs = list(db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.details.has_key("rebuild_after"))
        .order_by(ExternalCatalogReference.details["rebuild_after"].astext).limit(MARKERS_PER_RUN)))  # fmt: skip
    for ref in refs:
        if room <= 0:
            break
        details = dict(ref.details or {})
        try:
            marker = datetime.fromisoformat(str(details.get("rebuild_after")))
        except ValueError:
            marker = clock.now()
        ids = [i for i in (_uuid(v) for v in details.get("rebuild_ids") or []) if i is not None]
        if ids:
            candidates = list(db.scalars(select(Collection).where(Collection.id.in_(ids))))
        elif ref.kind == "release_group" and ref.release_group_id is not None:
            candidates = [
                m.collection for m in group_monitors(db, ref.release_group_id) if m.collection is not None
            ]
        else:
            candidates = [
                m.collection for m in artist_monitors(db, ref.artist_id, ref=ref) if m.collection is not None
            ]
        stale = sorted({c.id: c for c in candidates if c.state == "active" and c.monitoring != "disabled"
                        and (c.refreshed_at is None or c.refreshed_at < marker)}.values(),
                       key=lambda c: (c.refreshed_at is not None, c.refreshed_at or marker))  # fmt: skip
        rebuilt = stale[:room]
        for collection in rebuilt:
            try:
                with db.begin_nested():
                    rebuild(db, collection, result)
            except Exception:  # one collection's rebuild never stops the others
                logger.exception("deferred rebuild failed", extra={"collection_id": str(collection.id)})
            room -= 1
        if len(rebuilt) == len(stale):  # nothing left for this marker
            details.pop("rebuild_after", None)
            details.pop("rebuild_ids", None)
        elif ids:
            details["rebuild_ids"] = [str(c.id) for c in stale[len(rebuilt) :]]
        ref.details = details
    db.flush()


def run_due(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.catalog_refresh``). Returns counts; a no-op when nothing is monitored."""
    from sonara.services.watch import schedule, usage

    cfg = settings(db)
    if not cfg.monitoring_enabled:
        return {"skipped": "monitoring_disabled"}
    result = _counts()
    _enforce_caps(db, cfg, result)
    _ensure_references(db)
    _release_day(db, result)
    _rebuild_deferred(db, result)
    _commit(db)
    budget = _budget(db)
    ref = ExternalCatalogReference
    starting = and_(ref.fetched_at.is_(None), monitored_clause(automatic=False))
    artists = _claim(db, "artist", or_(monitored_clause(automatic=True), starting), ARTISTS_PER_RUN)
    _run_claimed(db, _by_profile_priority(db, artists), budget, result, refresh_reference)
    groups = select(Collection.release_group_id).where(
        Collection.kind == "release_group", Collection.release_group_id.isnot(None), Collection.state == "active",
        Collection.monitoring.notin_(AUTOMATIC))  # fmt: skip
    claimed = _claim(db, "release_group", ref.release_group_id.in_(groups), GROUPS_PER_RUN)
    _run_claimed(db, claimed, budget, result, refresh_group_reference)
    if isinstance(budget, schedule.PassBudget):
        schedule.quota_reached(db, budget, deferred=int(result["deferred"]))
    usage.rollup(db)
    result.pop("rebuild_deferred", None)
    db.flush()
    return result


def refresh_artist(db: Session, user: User, artist_id: uuid.UUID) -> CollectionJob | dict[str, Any]:
    """``POST /artists/{id}/refresh-discography``: refresh this artist's catalog soon (its references become due
    now, or a ``refresh`` job), within the budget. Answers 202."""
    from sonara.services.collections import monitoring

    require_enabled(db)
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise NotFound("Artist not found.")
    follow = monitoring.find_follow(db, user.id, artist)
    refs = monitoring.ensure_artist_refs(db, artist, follow, due=False)
    if not refs:
        raise Conflict("Sonara doesn't know this artist on a catalog service yet: it needs a MusicBrainz id (from "
                       "enrichment or the artist editor).", details={"reason": "no_catalog_identity"})  # fmt: skip
    collection = (
        db.get(Collection, follow.collection_id) if follow is not None and follow.collection_id else None
    )
    if collection is not None and collection.owner_id != user.id:
        collection = None
    job, _ = jobs.create(db, "refresh", collection=collection, user=user, params={"artist_id": str(artist.id)},
                         job_key=f"refresh:{artist.id}")  # fmt: skip
    return job


def refresh_follow(db: Session, user: User, follow: FollowedArtist) -> CollectionJob | dict[str, Any]:
    """Watch's ``POST /watch/artists/{id}/refresh``: a ``refresh`` job for the follow's catalog identities (library
    artist or not), or ``{"refreshed_at"}`` when they were refreshed minutes ago. Answers 202."""
    from sonara.services.collections import monitoring

    require_enabled(db)
    refs = monitoring.follow_refs(db, follow, create=True)
    if not refs:
        raise Conflict("Sonara doesn't know this artist on a catalog service yet: it needs a MusicBrainz id (from "
                       "enrichment or the artist editor).", details={"reason": "no_catalog_identity"})  # fmt: skip
    fetched = [r.fetched_at for r in refs if r.fetched_at is not None]
    if len(fetched) == len(refs) and clock.now() - min(fetched) < FRESH:
        return {"refreshed_at": max(fetched).isoformat()}
    collection = db.get(Collection, follow.collection_id) if follow.collection_id else None
    if collection is not None and collection.owner_id != user.id:
        collection = None
    key = f"refresh:{follow.artist_id}" if follow.artist_id else f"refresh:follow:{follow.id}"
    params = {
        "follow_id": str(follow.id),
        **({"artist_id": str(follow.artist_id)} if follow.artist_id else {}),
    }
    job, _ = jobs.create(db, "refresh", collection=collection, user=user, params=params, job_key=key)
    return job


def refresh_group(db: Session, user: User, collection: Collection) -> CollectionJob | dict[str, Any]:
    """Watch's ``POST /watch/releases/{id}/refresh``: a ``refresh`` job of the person's release-group collection, or
    ``{"refreshed_at"}`` when its references were refreshed minutes ago. Answers 202."""
    from sonara.services.collections import monitoring

    require_enabled(db)
    if collection.release_group_id is None:
        raise Conflict("This collection isn't a release.", details={"reason": "not_a_release"})
    refs = monitoring.ensure_group_refs(db, collection.release_group_id)
    if not refs:
        raise Conflict("Sonara doesn't know this release on a catalog service yet: it needs a MusicBrainz id.",
                       details={"reason": "no_catalog_identity"})  # fmt: skip
    fetched = [r.fetched_at for r in refs if r.fetched_at is not None]
    if len(fetched) == len(refs) and clock.now() - min(fetched) < FRESH:
        return {"refreshed_at": max(fetched).isoformat()}
    job, _ = jobs.create(db, "refresh", collection=collection, user=user,
                         params={"release_group_id": str(collection.release_group_id)},
                         job_key=f"refresh:group:{collection.release_group_id}")  # fmt: skip
    return job


@jobs.handler("refresh")
def _run_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """One artist's catalog (``params.follow_id`` or ``params.artist_id``) or one monitored release group's (the
    job's collection), now. Each reference in its own savepoint."""
    from sonara.services.collections import monitoring

    budget = _budget(db)
    result = _counts()
    params = job.params or {}
    follow = (
        db.get(FollowedArtist, _uuid(params.get("follow_id"))) if _uuid(params.get("follow_id")) else None
    )
    refs: list[ExternalCatalogReference] = []
    if follow is not None:
        refs = monitoring.follow_refs(db, follow, create=True)
    elif params.get("artist_id"):
        artist = db.get(Artist, uuid.UUID(str(params["artist_id"])))
        if artist is None:
            return {**result, "error": "The artist is no longer in the library."}
        refs = monitoring.artist_refs(db, artist)
    elif params.get("follow_id"):
        return {**result, "error": "The artist is no longer followed or monitored."}
    if refs:
        for ref in refs:
            if _empty(budget):
                result["deferred"] += 1
                break
            _isolated(db, ref, partial(refresh_reference, db, ref, budget, result, manual=True), result)
        result.pop("rebuild_deferred", None)
        return result
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    if collection is not None and collection.release_group_id is not None:
        for ref in monitoring.ensure_group_refs(db, collection.release_group_id):
            _isolated(db, ref, partial(refresh_group_reference, db, ref, budget, result, manual=True), result)
    result.pop("rebuild_deferred", None)
    return result


# --- Discover: stored new releases (trap T13) ---------------------------------------------------------------------


def covered(db: Session, follows: Iterable[FollowedArtist]) -> set[uuid.UUID]:
    """Follows whose artist's catalog Collections keeps fresh (fetched within two refresh intervals): Discover
    reads their new releases here instead of asking a music service."""
    rows = [f for f in follows if f.artist_id is not None]
    if not rows:
        return set()
    fresh = clock.now() - timedelta(hours=2 * settings(db).refresh_interval_hours)
    ok = set(db.scalars(select(ExternalCatalogReference.artist_id).where(
        ExternalCatalogReference.kind == "artist", ExternalCatalogReference.state == "ok",
        ExternalCatalogReference.fetched_at >= fresh,
        ExternalCatalogReference.artist_id.in_({f.artist_id for f in rows}))))  # fmt: skip
    return {f.id for f in rows if f.artist_id in ok}
