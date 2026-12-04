"""B2 (monitoring): catalog refreshes and future releases (§51.24, §51.47). One batched pass (``collections.catalog_refresh``,
every ten minutes) claims due ``external_catalog_references`` (``next_refresh_at``, ``FOR UPDATE SKIP LOCKED``) of
monitored artists and releases, refreshes each identity once however many people follow it, within the catalog
request budget (settings ``catalog_requests_per_run`` / ``catalog_requests_per_day``; MusicBrainz's one request per
second is shared server-wide and interactive lookups come first). New releases: verify, check eligibility, apply
exclusions, create requirements, notify (category ``collections``, grouped), apply acquisition behaviour. Announced
releases stay placeholders. A failed or partial refresh never removes what was verified. Sonara Watch will extend
these rows and this schedule. Owns job kind ``refresh`` (one artist's or collection's catalog, now).

The first refresh of an artist records its existing discography without announcing it (only releases dated after
today are announced, as upcoming). Monitoring ``manual`` refreshes only when asked (and once at the start). Discover's
"New Releases From Artists You Follow" reads :func:`stored_new_releases` for artists whose catalog is fresh here.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, union
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    Collection,
    CollectionJob,
    CollectionRequirement,
    ExternalCatalogReference,
    FollowedArtist,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
    User,
)
from sonara.services.collections import events, history, jobs
from sonara.services.collections.base import NotSupported, require_enabled, settings
from sonara.services.settings import CollectionSettings

ARTISTS_PER_RUN = 25
GROUPS_PER_RUN = 25
PAGE = 100
MAX_PAGES = 10  # an artist's first 1000 release groups
REBUILDS_PER_RUN = 20
RELEASE_DAY_PER_RUN = 50
BACKOFF_START = timedelta(hours=1)
BACKOFF_MAX = timedelta(days=7)
RETRY_PARTIAL = timedelta(hours=1)  # a refresh the budget cut short
FRESH = timedelta(minutes=10)  # a manual refresh right after another one does nothing
FAILURES_BEFORE_NOTICE = 3
AUTOMATIC = ("manual", "disabled")  # modes the scheduled pass doesn't refresh (manual: only when asked)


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
    """Whether a catalog date (YYYY, YYYY-MM or YYYY-MM-DD) lies wholly after today."""
    if not value:
        return False
    today = today or date.today().isoformat()
    return value[: len(today)] > today[: len(value)]


# --- budget ------------------------------------------------------------------------------------------------------


def _budget(db: Session) -> Any:
    from sonara.services.collections import limits

    return limits.catalog_budget(db)


def _spend(db: Session, budget: Any, n: int = 1) -> bool:
    from sonara.services.collections import limits

    return bool(limits.spend_catalog(db, budget, n))


def _empty(budget: Any) -> bool:
    return bool(budget.run_left <= 0 or budget.day_left <= 0)


# --- who is interested -------------------------------------------------------------------------------------------


def _artist_clause(artist: Artist | None, artist_id: uuid.UUID | None) -> Any:
    clauses = []
    if artist_id is not None:
        clauses.append(ReleaseGroup.artist_id == artist_id)
    if artist is not None and artist.musicbrainz_id is not None:
        clauses.append(ReleaseGroup.musicbrainz_artist_id == artist.musicbrainz_id)
    return or_(*clauses) if clauses else ReleaseGroup.id.is_(None)


def artist_monitors(db: Session, artist_id: uuid.UUID) -> list[Monitor]:
    """People monitoring the artist (not paused), with their artist collection; and monitored artist collections
    nobody's follow links (system collections, collections created by hand)."""
    out: list[Monitor] = []
    linked: set[uuid.UUID] = set()
    for follow in db.scalars(select(FollowedArtist).where(FollowedArtist.artist_id == artist_id,
                                                          FollowedArtist.monitoring != "disabled",
                                                          FollowedArtist.monitoring_paused_at.is_(None))):  # fmt: skip
        user = db.get(User, follow.user_id)
        if user is None or not user.is_active:
            continue
        collection = db.get(Collection, follow.collection_id) if follow.collection_id else None
        if collection is not None:
            linked.add(collection.id)
        out.append(Monitor(user, follow, collection))
    for collection in db.scalars(select(Collection).where(Collection.kind == "artist", Collection.artist_id == artist_id,
                                                          Collection.monitoring != "disabled",
                                                          Collection.state == "active")):  # fmt: skip
        if collection.id not in linked:
            owner = db.get(User, collection.owner_id) if collection.owner_id else None
            out.append(Monitor(owner, None, collection))
    return out


def _automatic_artists(manual_too: bool) -> Any:
    follows = select(FollowedArtist.artist_id).where(FollowedArtist.artist_id.isnot(None),
                                                     FollowedArtist.monitoring_paused_at.is_(None))  # fmt: skip
    owned = select(Collection.artist_id).where(Collection.kind == "artist", Collection.artist_id.isnot(None),
                                               Collection.state == "active")  # fmt: skip
    off = ("disabled",) if manual_too else AUTOMATIC
    follows = follows.where(FollowedArtist.monitoring.notin_(off))
    owned = owned.where(Collection.monitoring.notin_(off))
    return union(follows, owned)


def _interval(db: Session, monitors: list[Monitor], cfg: CollectionSettings) -> timedelta:
    """How long the catalog stays fresh: the shortest interval any monitor wants (never under the server's)."""
    from sonara.services.collections import monitoring

    hours = []
    for m in monitors:
        if m.follow is not None and m.user is not None:
            eff = monitoring.effective_for_follow(db, m.user, m.follow, cfg=cfg)
        elif m.collection is not None:
            eff = monitoring.effective_for_collection(db, m.collection, cfg=cfg)
        else:
            continue
        hours.append(int(eff["refresh_interval_hours"].value))
    return timedelta(
        hours=max(cfg.refresh_interval_hours, min(hours) if hours else cfg.refresh_interval_hours)
    )


# --- failures ----------------------------------------------------------------------------------------------------


def _notify_people(db: Session, monitors: list[Monitor], event: str, title: str, body: str, *,
                   data: dict[str, Any], group_key: str) -> int:  # fmt: skip
    from sonara.services.collections import digest, monitoring

    sent = 0
    seen: set[uuid.UUID] = set()
    for m in monitors:
        if m.user is None or m.user.id in seen:
            continue
        seen.add(m.user.id)
        if m.follow is not None and not m.follow.notify:
            continue
        if m.follow is None and m.collection is not None and not monitoring.effective_for_collection(
                db, m.collection)["notify"].value:  # fmt: skip
            continue
        if digest.notify(db, m.user.id, event, title, body, data=data, group_key=group_key):
            sent += 1
    return sent


def _failed(db: Session, ref: ExternalCatalogReference, message: str, result: dict[str, Any], *,
            not_found: bool = False) -> None:  # fmt: skip
    """Record a failed refresh: the last verified catalog stays, the next try backs off (1 h doubling to 7 days);
    after three failures in a row the people monitoring it hear that the catalog service is unavailable."""
    now = utcnow()
    ref.failures = (ref.failures or 0) + 1
    ref.last_error, ref.last_attempt_at = message[:500], now
    if not_found:
        ref.state = "not_found"
    elif ref.fetched_at is None:
        ref.state = "error"  # nothing was ever verified; otherwise the reference keeps its last good state
    ref.next_refresh_at = now + min(BACKOFF_MAX, BACKOFF_START * (2 ** min(ref.failures - 1, 12)))
    result["failed"] += 1
    if ref.failures == FAILURES_BEFORE_NOTICE and ref.kind == "artist" and ref.artist_id is not None:
        monitors = artist_monitors(db, ref.artist_id)
        name = ref.name or "an artist you monitor"
        for m in monitors:
            if m.user is not None:
                history.record(db, m.collection, "provider_unavailable", user_id=m.user.id,
                               details={"provider": ref.provider, "artist_id": str(ref.artist_id), "artist": name,
                                        "failures": ref.failures})  # fmt: skip
        _notify_people(db, monitors, "provider_unavailable", f"Couldn't check {name}'s releases",
                       f"{ref.provider} didn't answer {ref.failures} times in a row. Sonara keeps what it knew and "
                       "tries again later.", data={"artist_id": str(ref.artist_id), "provider": ref.provider},
                       group_key=f"collections-provider:{ref.provider}:{date.today().isoformat()}")  # fmt: skip
    db.flush()


def _provider(db: Session, ref: ExternalCatalogReference, result: dict[str, Any]) -> Any:
    from sonara.providers.catalog import registry
    from sonara.services.providers import disabled

    if ref.provider in disabled(db):
        ref.last_error = "An administrator turned this integration off."
        ref.next_refresh_at = utcnow() + timedelta(hours=settings(db).refresh_interval_hours)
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


def refresh_reference(db: Session, ref: ExternalCatalogReference, budget: Any, result: dict[str, Any], *,
                      manual: bool = False) -> list[ReleaseGroup]:  # fmt: skip
    """Refresh one artist identity: its discography (paged, within the budget) and its announced releases. Returns
    the release groups that are new to Sonara (already announced)."""
    from sonara.providers.catalog.base import Capability, NotFoundError, ProviderError

    now = utcnow()
    if manual and ref.fetched_at is not None and now - ref.fetched_at < FRESH:
        result["skipped"] += 1
        return []
    provider = _provider(db, ref, result)
    if provider is None:
        return []
    artist = db.get(Artist, ref.artist_id) if ref.artist_id else None
    first = ref.fetched_at is None
    before = set(db.scalars(select(ReleaseGroup.id).where(_artist_clause(artist, ref.artist_id))))
    ref.last_attempt_at = now
    new: list[ReleaseGroup] = []
    seen = 0
    complete = failed = False
    try:
        for page in range(MAX_PAGES):
            if not _spend(db, budget):
                break
            found = provider.get_artist_discography(ref.external_id, limit=PAGE, offset=page * PAGE)
            for item in found:
                if not getattr(item, "id", None) or not getattr(item, "name", None):
                    continue  # identity not verifiable: nothing to store
                group, is_new = _store(db, provider.id, item, ref.artist_id, before)
                before.add(group.id)
                seen += 1
                if is_new:
                    new.append(group)
            if len(found) < PAGE:
                complete = True
                break
        else:
            complete = True
        if complete and provider.supports(Capability.UPCOMING_RELEASES) and _spend(db, budget):
            for item in provider.get_upcoming_releases(ref.external_id, limit=50):
                if getattr(item, "id", None) and getattr(item, "name", None):
                    group, is_new = _store(db, provider.id, item, ref.artist_id, before)
                    before.add(group.id)
                    if is_new:
                        new.append(group)
    except NotFoundError as exc:
        _failed(db, ref, str(exc) or "The catalog service doesn't know this artist.", result, not_found=True)
        return []
    except ProviderError as exc:  # Unsupported, Unavailable, AuthRequired…: keep the last verified state
        _failed(db, ref, str(exc) or type(exc).__name__, result)
        if not new or first:
            return []
        failed = True  # what was stored before the failure is real: announce it
    result["artists"] += 1
    if complete:
        monitors = artist_monitors(db, ref.artist_id) if ref.artist_id else []
        ref.state, ref.fetched_at, ref.failures, ref.last_error = "ok", now, 0, None
        ref.next_refresh_at = now + _interval(db, monitors, settings(db))
        if artist is not None:
            ref.name = artist.name[:500]
        events.emit(db, "artist.discography_updated", None, {
            "artist_id": str(ref.artist_id) if ref.artist_id else None, "name": artist.name if artist else ref.name,
            "musicbrainz_artist_id": str(artist.musicbrainz_id) if artist and artist.musicbrainz_id else None,
            "release_groups": seen, "new_release_groups": len(new), "provider": ref.provider})  # fmt: skip
    elif not failed:  # the budget cut it short: try again soon
        ref.next_refresh_at = now + RETRY_PARTIAL
        result["deferred"] += 1
    db.flush()
    today = date.today().isoformat()
    announce = [g for g in new if not first or is_upcoming(g.first_release_date, today)]
    if first:
        result["baseline"] += 1
    if announce and ref.artist_id is not None:
        announce_releases(db, ref.artist_id, announce, provider=ref.provider, budget=budget, result=result)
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


def eligible(db: Session, group: ReleaseGroup, m: Monitor, cfg: CollectionSettings) -> str | None:
    """Why a release isn't for this monitor (None: it is): the release types, the mode (existing or future by the
    day monitoring began, studio albums) and the exclusion rules."""
    from sonara.services.collections import exclusions, monitoring

    if m.follow is not None and m.user is not None:
        eff = monitoring.effective_for_follow(db, m.user, m.follow, cfg=cfg)
        started = m.follow.monitoring_started_at
    elif m.collection is not None:
        eff = monitoring.effective_for_collection(db, m.collection, cfg=cfg)
        started = m.collection.created_at
    else:
        return "no_monitor"
    if not release_type_fits(group.primary_type, group.secondary_types, eff["release_types"].value):
        return "release_type"
    item = _group_item(group)
    mode = {"started": started.date().isoformat() if started else None, "existing": bool(eff["existing"].value),
            "future": bool(eff["future"].value), "studio": eff["mode"].value == "studio", "bonus": True,
            "alternatives": True, "videos": True}  # fmt: skip
    reason = exclusions.mode_reason(item, mode)
    if reason and reason != "mode:not_released_yet":
        return reason
    if m.collection is not None:
        rules, ctx = exclusions._rules_for(db, m.collection)
        reason = exclusions.reason_for(item, rules, ctx)
        if reason:
            return reason
    return None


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
    result["rebuilt"] += 1
    if (
        not acquire_new
        or collection.acquisition_mode not in ("wishlist", "ask")
        or collection.owner_id is None
    ):
        return
    owner = db.get(User, collection.owner_id)
    wanted = sorted(missing() - before)
    if owner is None or not wanted:
        return
    try:
        with db.begin_nested():
            acquire.complete(db, owner, collection, requirement_ids=wanted)
    except (NotSupported, SonaraError):  # not built yet, over a limit, or waiting for a preview: in Missing
        result["deferred"] += 1


def announce_releases(db: Session, artist_id: uuid.UUID, groups: list[ReleaseGroup], *, provider: str | None,
                      budget: Any, result: dict[str, Any]) -> None:  # fmt: skip
    """The 51.24 flow for an artist's new release groups: verify the identity, check each monitor's eligibility and
    exclusions, create requirements (the tracklist first, within the budget), notify and apply acquisition."""
    cfg = settings(db)
    artist = db.get(Artist, artist_id)
    monitors = artist_monitors(db, artist_id)
    today = date.today().isoformat()
    touched: dict[uuid.UUID, Collection] = {}
    for group in groups:
        # 1. identity: the release came from this artist's catalog identity and names itself
        if not group.title or (
            group.artist_id not in (None, artist_id)
            and not (
                artist and artist.musicbrainz_id and group.musicbrainz_artist_id == artist.musicbrainz_id
            )
        ):
            result["skipped"] += 1
            continue
        upcoming = is_upcoming(group.first_release_date, today)
        result["upcoming" if upcoming else "new_releases"] += 1
        name = artist.name if artist else (group.artist_name or "")
        events.emit(db, "release.discovered", None, {
            "release_group_id": str(group.id), "title": group.title, "artist_id": str(artist_id), "artist": name,
            "release_type": group.primary_type, "release_date": group.first_release_date, "upcoming": upcoming,
            "provider": provider})  # fmt: skip
        wanted = []
        for m in monitors:
            # 2-3. eligibility and exclusions, per monitor
            why = eligible(db, group, m, cfg)
            if why is not None:
                result["ineligible"] += 1
                continue
            wanted.append(m)
            if m.user is not None:
                history.record(db, m.collection, "release_discovered", user_id=m.user.id,
                               verified=group.musicbrainz_release_group_id is not None,
                               details={"release_group_id": str(group.id), "title": group.title, "artist": name,
                                        "artist_id": str(artist_id), "release_date": group.first_release_date,
                                        "upcoming": upcoming})  # fmt: skip
            if m.collection is not None and not upcoming:
                touched[m.collection.id] = m.collection
        if not wanted:
            continue
        # 4. the tracklist, so requirements are exact (announced releases stay placeholders)
        if not upcoming:
            _fetch_tracklist(db, _main_edition(db, group), budget, result)
        # 5. notify
        kind = (group.primary_type or "release").replace("_", " ")
        when = f", {group.first_release_date}" if group.first_release_date else ""
        result["notified"] += _notify_people(
            db, wanted, "upcoming_release" if upcoming else "new_release",
            f"{name} announced {group.title}" if upcoming else f"New release from {name}",
            f"{group.title} ({kind}{when})" + (". It isn't available yet." if upcoming else "."),
            data={"artist_id": str(artist_id), "release_group_id": str(group.id), "upcoming": upcoming,
                  **({"collection_id": str(wanted[0].collection.id)} if wanted[0].collection is not None else {})},
            group_key=f"collections-release:{artist_id}:{today}")  # fmt: skip
    # 4 and 6. requirements, then the acquisition mode, once per collection
    for collection in list(touched.values())[:REBUILDS_PER_RUN]:
        rebuild(db, collection, result)
        events.publish(db, collection, "collection.updated", {"change": "stats"})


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
    the collections monitoring it are rebuilt when something changed."""
    from sonara.providers.catalog.base import NotFoundError, ProviderError
    from sonara.services.collections import catalog

    now = utcnow()
    if (
        manual and ref.fetched_at is not None and now - ref.fetched_at < FRESH
    ) or ref.release_group_id is None:
        result["skipped"] += 1
        return []
    provider = _provider(db, ref, result)
    if provider is None or not _spend(db, budget):
        if provider is not None:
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
        _failed(db, ref, str(exc) or "The catalog service doesn't know this release.", result, not_found=True)
        return []
    except ProviderError as exc:
        _failed(db, ref, str(exc) or type(exc).__name__, result)
        return []
    first = ref.fetched_at is None
    monitors = group_monitors(db, stored.id)
    ref.state, ref.fetched_at, ref.failures, ref.last_error = "ok", now, 0, None
    ref.next_refresh_at = now + _interval(db, monitors, settings(db))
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
            group_key=f"collections-edition:{stored.id}:{date.today().isoformat()}")  # fmt: skip
    if changed:
        for m in monitors[:REBUILDS_PER_RUN]:
            if m.collection is not None:
                rebuild(db, m.collection, result)
    db.flush()
    return new


# --- the scheduled pass ------------------------------------------------------------------------------------------


def _enforce_caps(db: Session, cfg: CollectionSettings, result: dict[str, Any]) -> None:
    """Pause monitoring beyond a person's limit (an administrator lowered it), newest first, and resume paused
    monitoring when there's room again. Paused artists aren't refreshed and send nothing; nothing is deleted."""
    from sonara.services.collections import digest

    cap = cfg.max_monitored_artists_per_user
    now = utcnow()
    active = (select(FollowedArtist.user_id, func.count().label("n"))
              .where(FollowedArtist.monitoring != "disabled", FollowedArtist.monitoring_paused_at.is_(None))
              .group_by(FollowedArtist.user_id).subquery())  # fmt: skip
    for user_id, n in db.execute(select(active.c.user_id, active.c.n).where(active.c.n > cap)).all():
        extra = list(db.scalars(select(FollowedArtist).where(
            FollowedArtist.user_id == user_id, FollowedArtist.monitoring != "disabled",
            FollowedArtist.monitoring_paused_at.is_(None),
        ).order_by(FollowedArtist.monitoring_started_at.desc().nulls_last()).limit(n - cap)))  # fmt: skip
        for follow in extra:
            follow.monitoring_paused_at = now
            history.record(db, None, "monitoring_paused", user_id=user_id, details={
                "artist_id": str(follow.artist_id) if follow.artist_id else None, "artist": follow.name,
                "reason": "limit"})  # fmt: skip
        result["paused"] += len(extra)
        if extra:
            digest.notify(db, user_id, "monitoring_paused", "Monitoring paused",
                          f"You monitor more artists than this server allows ({cap}). Monitoring of "
                          f"{len(extra)} artist{'s' if len(extra) != 1 else ''} is paused; nothing was removed.",
                          group_key=f"collections-paused:{date.today().isoformat()}")  # fmt: skip
    paused = (select(FollowedArtist.user_id).where(FollowedArtist.monitoring != "disabled",
                                                   FollowedArtist.monitoring_paused_at.isnot(None))
              .distinct())  # fmt: skip
    for (user_id,) in db.execute(paused).all():
        n = db.scalar(select(func.count()).select_from(FollowedArtist).where(
            FollowedArtist.user_id == user_id, FollowedArtist.monitoring != "disabled",
            FollowedArtist.monitoring_paused_at.is_(None))) or 0  # fmt: skip
        if n >= cap:
            continue
        back = list(db.scalars(select(FollowedArtist).where(
            FollowedArtist.user_id == user_id, FollowedArtist.monitoring_paused_at.isnot(None),
            FollowedArtist.monitoring != "disabled").order_by(FollowedArtist.monitoring_started_at).limit(cap - n)))  # fmt: skip
        for follow in back:
            follow.monitoring_paused_at = None
            history.record(db, None, "monitoring_resumed", user_id=user_id,
                           details={"artist_id": str(follow.artist_id) if follow.artist_id else None,
                                    "artist": follow.name})  # fmt: skip
        result["resumed"] += len(back)
    db.flush()


def _ensure_references(db: Session) -> None:
    """Monitored library artists with a MusicBrainz id but no catalog reference yet (enrichment found the id after
    monitoring began)."""
    from sonara.services.collections import monitoring

    rows = db.execute(select(Artist, FollowedArtist).join(FollowedArtist, FollowedArtist.artist_id == Artist.id).where(
        FollowedArtist.monitoring != "disabled", Artist.musicbrainz_id.isnot(None),
        ~select(ExternalCatalogReference.external_id).where(
            ExternalCatalogReference.kind == "artist", ExternalCatalogReference.artist_id == Artist.id).exists(),
    ).limit(100)).all()  # fmt: skip
    for artist, follow in rows:
        monitoring.ensure_artist_refs(db, artist, follow)


def _release_day(db: Session, result: dict[str, Any]) -> None:
    """Requirements left out because their release wasn't out yet come back on release day."""
    from sonara.services.collections import exclusions

    today = date.today().isoformat()
    released = func.coalesce(ReleaseEdition.release_date, ReleaseGroup.first_release_date)
    ids = list(db.scalars(select(CollectionRequirement.collection_id).join(
        ReleaseEdition, ReleaseEdition.id == CollectionRequirement.edition_id).outerjoin(
        ReleaseGroup, ReleaseGroup.id == ReleaseEdition.release_group_id).where(
        CollectionRequirement.exclusion_reason == "mode:not_released_yet", released <= today,
        func.length(released) >= 4).distinct().limit(RELEASE_DAY_PER_RUN)))  # fmt: skip
    for collection in db.scalars(select(Collection).where(Collection.id.in_(ids))) if ids else []:
        if exclusions.evaluate(db, collection):
            result["release_day"] += 1
            rebuild(db, collection, result)


def _claim(db: Session, kind: str, clause: Any, limit: int) -> list[ExternalCatalogReference]:
    return list(db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.kind == kind, ExternalCatalogReference.next_refresh_at <= utcnow(), clause,
    ).order_by(ExternalCatalogReference.next_refresh_at).limit(limit).with_for_update(skip_locked=True)))  # fmt: skip


def run_due(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.catalog_refresh``). Returns counts; a no-op when nothing is monitored."""
    cfg = settings(db)
    if not cfg.monitoring_enabled:
        return {"skipped": "monitoring_disabled"}
    result = _counts()
    _enforce_caps(db, cfg, result)
    _ensure_references(db)
    _release_day(db, result)
    budget = _budget(db)
    automatic = ExternalCatalogReference.artist_id.in_(_automatic_artists(False))
    starting = and_(ExternalCatalogReference.fetched_at.is_(None),
                    ExternalCatalogReference.artist_id.in_(_automatic_artists(True)))  # fmt: skip
    for ref in _claim(db, "artist", or_(automatic, starting), ARTISTS_PER_RUN):
        if _empty(budget):
            result["deferred"] += 1
            break
        refresh_reference(db, ref, budget, result)
    groups = select(Collection.release_group_id).where(
        Collection.kind == "release_group", Collection.release_group_id.isnot(None), Collection.state == "active",
        Collection.monitoring.notin_(AUTOMATIC))  # fmt: skip
    for ref in _claim(
        db, "release_group", ExternalCatalogReference.release_group_id.in_(groups), GROUPS_PER_RUN
    ):
        if _empty(budget):
            result["deferred"] += 1
            break
        refresh_group_reference(db, ref, budget, result)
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


@jobs.handler("refresh")
def _run_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """One artist's catalog (``params.artist_id``) or one monitored release group's (the job's collection), now."""
    budget = _budget(db)
    result = _counts()
    artist_id = (job.params or {}).get("artist_id")
    if artist_id:
        artist = db.get(Artist, uuid.UUID(str(artist_id)))
        if artist is None:
            return {**result, "error": "The artist is no longer in the library."}
        from sonara.services.collections import monitoring

        for ref in monitoring.artist_refs(db, artist):
            if _empty(budget):
                result["deferred"] += 1
                break
            refresh_reference(db, ref, budget, result, manual=True)
        return result
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    if collection is not None and collection.release_group_id is not None:
        from sonara.services.collections import monitoring

        for ref in monitoring.ensure_group_refs(db, collection.release_group_id):
            refresh_group_reference(db, ref, budget, result, manual=True)
    return result


# --- Discover: stored new releases (trap T13) ---------------------------------------------------------------------


def covered(db: Session, follows: Iterable[FollowedArtist]) -> set[uuid.UUID]:
    """Follows whose artist's catalog Collections keeps fresh (fetched within two refresh intervals): Discover
    reads their new releases here instead of asking a music service."""
    rows = [f for f in follows if f.artist_id is not None]
    if not rows:
        return set()
    fresh = utcnow() - timedelta(hours=2 * settings(db).refresh_interval_hours)
    ok = set(db.scalars(select(ExternalCatalogReference.artist_id).where(
        ExternalCatalogReference.kind == "artist", ExternalCatalogReference.state == "ok",
        ExternalCatalogReference.fetched_at >= fresh,
        ExternalCatalogReference.artist_id.in_({f.artist_id for f in rows}))))  # fmt: skip
    return {f.id for f in rows if f.artist_id in ok}


def stored_new_releases(db: Session, follows: Iterable[FollowedArtist], *, days: int,
                        per_release: int = 3) -> list[tuple[FollowedArtist, Any]]:  # fmt: skip
    """Tracks of releases of the followed artists dated in the last ``days`` days, from stored catalog rows (a few
    per release, in tracklist order), as Discover's external tracks."""
    from sonara.models import ExternalRecordingIdentifier
    from sonara.providers.catalog.base import ExternalTrack

    by_artist = {f.artist_id: f for f in follows if f.artist_id is not None}
    if not by_artist:
        return []
    today = date.today()
    since = (today - timedelta(days=days)).isoformat()
    groups = list(db.scalars(select(ReleaseGroup).where(
        ReleaseGroup.artist_id.in_(list(by_artist)), func.length(ReleaseGroup.first_release_date) == 10,
        ReleaseGroup.first_release_date >= since, ReleaseGroup.first_release_date <= today.isoformat(),
    ).order_by(ReleaseGroup.first_release_date.desc()).limit(50)))  # fmt: skip
    out: list[tuple[FollowedArtist, Any]] = []
    for group in groups:
        follow = by_artist[group.artist_id]  # type: ignore[index]
        edition = _main_edition(db, group)
        if edition is None:
            continue
        slots = db.scalars(select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id,
                                                             ReleaseEditionTrack.media_kind == "audio")
                           .order_by(ReleaseEditionTrack.disc_number, ReleaseEditionTrack.position).limit(per_release))  # fmt: skip
        for slot in slots:
            provider, ident, url = None, None, None
            if slot.external_recording_id is not None:
                known = db.scalar(select(ExternalRecordingIdentifier).where(
                    ExternalRecordingIdentifier.recording_id == slot.external_recording_id).limit(1))  # fmt: skip
                if known is not None:
                    provider, ident, url = known.provider, known.external_id, known.url
            if ident is None and slot.musicbrainz_recording_id is not None:
                provider, ident = "musicbrainz", str(slot.musicbrainz_recording_id)
            if ident is None or provider is None:
                continue
            out.append((follow, ExternalTrack(
                provider=provider, id=ident, title=slot.title, artists=[slot.artist_name or group.artist_name or follow.name],
                album=group.title, duration_ms=slot.length_ms, isrc=slot.isrc, release_year=group.first_release_year,
                url=url, artwork_url=edition.artwork_url, disc_number=slot.disc_number, position=slot.position,
                musicbrainz_recording_id=str(slot.musicbrainz_recording_id) if slot.musicbrainz_recording_id else None)))  # fmt: skip
    return out
