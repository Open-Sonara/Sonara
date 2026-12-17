"""B3 (acquisition): the collection acquisition pipeline (§51.17, §51.18). Reuses the wishlist and the acquisition
engine, never a downloader of its own: mode ``wishlist`` is ``wishlist.add(origin="collection")``, ``ask`` is
``acquisition.request(force_approval=True)``, ``auto`` is ``wishlist.acquire(automatic=True, strict_sources=True)``.
Automatic acquisition is layered opt-in: the server switch (``collections.auto_acquire_enabled``), the person holds
``acquisition.request``, and the collection, profile or follow says ``auto``. Every request respects authorized
sources, approvals, quotas and the limiter (``limits``); download jobs carry ``origin`` ``{"kind": "collection",
"collection_id", "missing_recording_id"}`` (plus the Flow origin when a workflow asked). The result is verified
against the requirement before it counts. Owns job kind ``complete``.

The steps of §51.18, and where they happen: (1) requirements and missing recordings (``missing.for_collection``);
(2) a recording already in the library resolves it instead (identifiers, verified matches); (3-4) the authorized
acquisition providers are searched (``finding.find``, budgeted: one search per recording a week at most when
automatic, a few per run); (5-7) a candidate must be close enough (``min_match_confidence``) and of the right
version (a cover, remix or nightcore never stands in for an original), otherwise a person decides; quality is unknown
until the file is there (yt-dlp sources don't say); (8) authorized sources only; (9-10) the limiter (storage, free
space, Sonara Storage's budget, counts, concurrency); (11) approvals (the acquisition engine's own, plus mode ``ask``);
(12) one download job per source (``job_key``) and one per recording (the missing recording keeps it); (13-17) the
acquisition engine's own verified import, tagging and storage routing (acquisitions don't pass through the Inbox);
(16, 18-20) the result is checked against the recording (``missing.verify_result``), requirements are satisfied,
statistics recomputed and events published.

Modes per scope (§51.17): the collection's own mode, capped by its profile's ``acquisition_mode``, by the owner's
Discover policy for alternative versions (Phase 33: per version type), by Sonara Watch's per-type ``actions`` map
of the owner's monitoring profile chain (Phase 37, §53.3: the action for the recording's release type or version type;
``notify`` and ``ignore`` acquire nothing; only when some level of the chain has an actions map), by the server switch
(``auto`` becomes ``ask`` while automatic acquisition is off) and by the owner's permissions (no
``acquisition.request``: wishlist). :func:`effective_mode` says which layer decided. Monitoring ``disabled`` or
``manual`` collections never acquire on their own.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, RateLimited, SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import (
    Collection,
    CollectionJob,
    CollectionProfile,
    CollectionRequirement,
    DownloadJob,
    MissingRecording,
    User,
    WishlistItem,
)
from sonara.models.acquisition import ACTIVE_JOB_STATES
from sonara.services.collections import access, events, history, jobs, limits
from sonara.services.collections import missing as missing_service
from sonara.services.collections.base import require_enabled, settings
from sonara.services.quality.types import EffectiveProfile

logger = logging.getLogger("sonara.collections.acquire")

MODE_RANK = {"disabled": 0, "suggest": 1, "wishlist": 2, "ask": 3, "auto": 4}
SEARCH_AGAIN = timedelta(days=7)  # automatic passes search one recording at most this often
SEARCH_COOLDOWN = timedelta(minutes=10)  # a person's search of the same recording
SEARCHES_PER_HOUR = 30  # a person's searches
SEARCHES_PER_RUN = 10  # the scheduled pass's searches (each one is a provider search)
CANDIDATES_PER_RUN = 200
FAIRNESS_RESERVE = 3  # of each run's picks, the longest-waiting recordings regardless of their score
UNAVAILABLE_AFTER = 3  # searches that worked and found no authorized source before "unavailable"
RELEASE_WEEK = timedelta(
    days=7
)  # Phase 37: freshly released recordings are searched on the release-week curve
AFTER_REJECTION = timedelta(days=7)
AUTOMATABLE = ("missing", "candidate_found", "wishlisted", "temporarily_unavailable", "failed")
FROM_SEARCH = (
    "missing",
    "searching",
    "candidate_found",
    "unavailable",
    "temporarily_unavailable",
    "failed",
    "review",
)
_LOCK_KEY = 0x53_4F_4E_43_4F_4C  # "SONCOL"
# what a profile's per-type action lets the acquisition mode be at most (Sonara Watch, §53.3)
ACTION_MODES = {
    "ignore": "disabled",
    "notify": "disabled",
    "wishlist": "wishlist",
    "ask": "ask",
    "auto": "auto",
}
# the resolved profile settings per collection during one scheduled pass (resolution reads several rows)
_RESOLVED: ContextVar[dict[uuid.UUID, Any] | None] = ContextVar("collections_acquire_resolved", default=None)


def _answer(m: MissingRecording, message: str | None = None, *, outcome: str | None = None,
            **extra: Any) -> dict[str, Any]:  # fmt: skip
    return {"id": str(m.id), "status": m.status, "message": message, "outcome": outcome or m.status,
            "job_id": str(m.download_job_id) if m.download_job_id else None, **extra}  # fmt: skip


# --- modes ---------------------------------------------------------------------------------------------------------


def check_collection_mode(db: Session, user: User, collection: Collection, mode: str) -> None:
    """Called by the core before a collection's ``acquisition_mode`` changes to ``mode`` (not ``disabled``): ``ask``
    and ``auto`` need ``acquisition.request``; ``auto`` also the server switch."""
    if mode in ("ask", "auto") and not user.has_permission("acquisition.request"):
        raise Forbidden("Requesting downloads needs permission to request acquisitions; choose Wishlist instead.",
                        details={"missing": ["acquisition.request"]})  # fmt: skip
    if mode == "wishlist" and not user.has_permission("library.stream"):
        raise Forbidden(
            "A wishlist needs permission to stream the library.", details={"missing": ["library.stream"]}
        )
    if mode == "auto" and not settings(db).auto_acquire_enabled:
        raise Conflict("Automatic acquisition is turned off on this server. An administrator can turn it on in the "
                       "Collections settings.", details={"reason": "auto_acquire_disabled"})  # fmt: skip


def requester_of(db: Session, collection: Collection) -> User | None:
    """Whose permissions an automatic request uses: the owner, or whoever made a system collection."""
    user_id = collection.owner_id or collection.created_by_id
    user = db.get(User, user_id) if user_id else None
    return user if user is not None and user.is_active else None


def _profile_mode(db: Session, profile_id: uuid.UUID | None) -> str | None:
    if profile_id is None:
        return None
    values = db.scalar(select(CollectionProfile.settings).where(CollectionProfile.id == profile_id)) or {}
    mode = values.get("acquisition_mode")
    if mode is None and isinstance(values.get("acquisition"), dict):
        mode = values["acquisition"].get("mode")
    return mode if mode in MODE_RANK else None


def _cap(mode: str, source: str, other: str | None, other_source: str) -> tuple[str, str]:
    if other is not None and MODE_RANK.get(other, 0) < MODE_RANK.get(mode, 0):
        return other, other_source
    return mode, source


def _resolved(db: Session, collection: Collection) -> Any:
    """The collection's effective monitoring profile settings for its owner (``watch.profiles.resolve``), or None
    for a collection without an owner."""
    if collection.owner_id is None:
        return None
    cache = _RESOLVED.get()
    if cache is not None and collection.id in cache:
        return cache[collection.id]
    from sonara.services.watch import profiles

    owner = db.get(User, collection.owner_id)
    found = (
        profiles.resolve(db, owner, collection=collection) if owner is not None and owner.is_active else None
    )
    if cache is not None:
        cache[collection.id] = found
    return found


def _release_types(db: Session, collection: Collection, requirement: CollectionRequirement | None,
                   missing: MissingRecording | None) -> tuple[str | None, list[str]] | None:  # fmt: skip
    """(primary type, secondary types) of the release a requirement (or missing recording) of the collection is on."""
    from sonara.models import ReleaseEdition, ReleaseGroup

    edition_id = requirement.edition_id if requirement is not None else None
    if edition_id is None and missing is not None:
        edition_id = db.scalar(select(CollectionRequirement.edition_id).where(
            CollectionRequirement.collection_id == collection.id,
            CollectionRequirement.missing_recording_id == missing.id,
            CollectionRequirement.edition_id.isnot(None)).limit(1)) or missing.edition_id  # fmt: skip
    if edition_id is None:
        return None
    row = db.execute(select(ReleaseGroup.primary_type, ReleaseGroup.secondary_types).join(
        ReleaseEdition, ReleaseEdition.release_group_id == ReleaseGroup.id).where(ReleaseEdition.id == edition_id)).first()  # fmt: skip
    return (row[0], list(row[1] or [])) if row is not None else None


def profile_action(db: Session, collection: Collection, *, requirement: CollectionRequirement | None = None,
                   missing: MissingRecording | None = None) -> str | None:  # fmt: skip
    """What the owner's monitoring profile chain says to do with this requirement's release (Sonara Watch's per-type
    ``actions`` map, §53.3: ``auto``, ``ask``, ``wishlist``, ``notify`` or ``ignore``, already lowered to what the
    effective acquisition mode allows); a version requirement uses its version type's action when one is set. None
    when no level of the chain has an actions map (Collections' behaviour: the acquisition mode alone)."""
    from sonara.services.watch import profiles

    resolved = _resolved(db, collection)
    actions = resolved.get("actions") if resolved is not None else None
    if actions is None or not actions.value:
        return None
    version = missing.required_version if missing is not None else None
    if version and version in actions.value:
        return str(profiles.action_for(resolved, str(version)))
    types = _release_types(db, collection, requirement, missing)
    word = profiles.release_word(types[0], types[1]) if types is not None else "default"
    return str(profiles.action_for(resolved, word))


def split_by_action(db: Session, collection: Collection,
                    requirement_ids: list[uuid.UUID]) -> tuple[list[uuid.UUID], list[MissingRecording]]:  # fmt: skip
    """New missing requirements of a monitored collection whose mode is ``wishlist`` or ``ask``, split by the owner's
    profile actions (:func:`profile_action`): (requested through the collection's mode, missing recordings that go
    to the wishlist instead because their action is ``wishlist`` under an ``ask`` collection). Requirements whose
    action is ``notify`` or ``ignore`` are in neither (nothing is requested for them)."""
    token = _RESOLVED.set({})
    try:
        if not requirement_ids or profile_action(db, collection) is None:
            return list(requirement_ids), []
        mode_rank = MODE_RANK.get(collection.acquisition_mode, 0)
        through, wished = [], []
        for requirement in db.scalars(select(CollectionRequirement).where(
                CollectionRequirement.id.in_(requirement_ids))):  # fmt: skip
            m = (
                db.get(MissingRecording, requirement.missing_recording_id)
                if requirement.missing_recording_id
                else None
            )
            action = profile_action(db, collection, requirement=requirement, missing=m)
            allowed = MODE_RANK[ACTION_MODES.get(action, "disabled")] if action is not None else mode_rank
            if allowed >= mode_rank:
                through.append(requirement.id)
            elif allowed == MODE_RANK["wishlist"] and m is not None:
                wished.append(m)
        return through, wished
    finally:
        _RESOLVED.reset(token)


def effective_mode(
    db: Session, collection: Collection, missing: MissingRecording | None = None
) -> tuple[str, str]:
    """(the acquisition mode that applies, the layer that decided: collection, profile, versions, actions, server,
    permissions or state)."""
    if collection.state != "active":
        return "disabled", "state"
    mode, source = collection.acquisition_mode, "collection"
    mode, source = _cap(mode, source, _profile_mode(db, collection.profile_id), "profile")
    requester = requester_of(db, collection)
    if missing is not None and missing.required_version and requester is not None:
        from sonara.services.external_discovery import policy as discovery_policy

        version_mode = discovery_policy.policy(db, requester).automatic_mode([missing.required_version])
        mode, source = _cap(mode, source, version_mode, "versions")
    if missing is not None and mode != "disabled":
        action = profile_action(db, collection, missing=missing)
        if action is not None:
            mode, source = _cap(mode, source, ACTION_MODES.get(action, "disabled"), "actions")
    if mode == "auto" and not settings(db).auto_acquire_enabled:
        mode, source = "ask", "server"
    if mode in ("ask", "auto") and (requester is None or not requester.has_permission("acquisition.request")):
        mode, source = "wishlist", "permissions"
    if mode == "wishlist" and requester is None:
        mode, source = "suggest", "permissions"
    return mode, source


def context_collection(db: Session, user: User, m: MissingRecording) -> Collection | None:
    """For a person's request from the missing recordings list: the collection of theirs whose acquisition mode asks
    the most of it (wishlist before request approval), so their own collection's choice applies."""
    found: Collection | None = None
    for collection in missing_service.wanting_collections(db, m.id):
        if collection.acquisition_mode not in ("wishlist", "ask"):
            continue
        if not access.can_manage(access.access(db, user, collection)):
            continue
        if found is None or MODE_RANK[collection.acquisition_mode] < MODE_RANK[found.acquisition_mode]:
            found = collection
    return found


def _explicit_mode(user: User, collection: Collection | None) -> str:
    """A person asks: their own permission decides, within a collection's wishlist or approval mode."""
    if not user.has_permission("acquisition.request"):
        return "wishlist"
    if collection is not None and collection.acquisition_mode in ("wishlist", "ask"):
        return collection.acquisition_mode
    return "auto"


# --- candidates ------------------------------------------------------------------------------------------------------


def candidate_fits(m: MissingRecording, title: str | None) -> bool:
    """Whether a source's title fits the wanted version: no other version for an original (a cover, remix or nightcore
    never stands in for it), the wanted version for a version."""
    from sonara.services.versions import detect

    slugs = detect.parse(title or "").slugs - set(missing_service.PLAIN)
    if m.required_version:
        return m.required_version in slugs
    return not slugs


def _usable(m: MissingRecording) -> list[dict[str, Any]]:
    from sonara.services.external_discovery import finding

    return [c for c in m.source_candidates or [] if isinstance(c, dict) and c.get("url") and c.get("authorized")
            and not c.get("rejected") and c.get("fits", True) and int(c.get("score") or 0) >= finding.AVAILABLE_SCORE]  # fmt: skip


def best_candidate(m: MissingRecording) -> dict[str, Any] | None:
    """The best authorized source that fits and nobody rejected (by match score)."""
    return max(_usable(m), key=lambda c: int(c.get("score") or 0), default=None)


@dataclass(frozen=True)
class Selection:
    """What an acquisition takes from the sources found (Phase 36, §52.12): ``decision`` ``acquire``, ``temporary``
    (a temporary fallback the profile allows: acquired, then kept on the upgrade watchlist), ``ask`` (a person
    chooses) or ``none``; ``entry`` the source to request for ``acquire`` and ``temporary``."""

    decision: str
    entry: dict[str, Any] | None
    reason: str | None = None
    suggested: dict[str, Any] | None = (
        None  # for ``ask``: the best alternative, shown to the person who decides
    )


def select_source(
    m: MissingRecording, profile: EffectiveProfile | None, *, confirmed: bool = False
) -> Selection:
    """The source to request. Without a quality profile the best match, as before; with one, Sonara Quality's
    ``candidates.select_for_acquisition`` decides from the sources' claimed quality (strict and acceptable-only
    profiles take nothing less and keep the requirement unresolved). A person confirming an "ask" takes the best
    alternative as a temporary fallback (Quality's next assessment confirms or clears it). While Quality's selection
    isn't built, the best match wins."""
    best = best_candidate(m)
    if profile is None or profile.profile_id is None or best is None:
        return Selection("acquire" if best else "none", best)
    from sonara.services.quality.base import NotSupported as QualityNotSupported
    from sonara.services.quality.collections import upgrades_seam

    try:
        chosen = upgrades_seam("candidates", "select_for_acquisition")(_usable(m), profile)
    except QualityNotSupported:
        return Selection("acquire", best)
    decision, entry, reason = chosen.get("decision"), chosen.get("entry"), chosen.get("reason")
    alternatives = [a.get("entry") for a in chosen.get("alternatives") or [] if isinstance(a, dict)]
    suggested = next((a for a in alternatives if isinstance(a, dict)), None)
    if decision == "ask" and confirmed:
        entry, decision = suggested, "temporary" if suggested is not None else "none"
    if decision in ("acquire", "temporary") and isinstance(entry, dict):
        return Selection(str(decision), entry, reason)
    if decision == "ask":
        return Selection("ask", None, reason or "The quality profile asks a person to choose.", suggested)
    return Selection("none", None, reason or "No source meets the collection's quality profile.")


def _quality_profile(db: Session, collection: Collection | None) -> EffectiveProfile | None:
    """The collection's effective quality profile for its acquisitions (None without a collection)."""
    if collection is None:
        return None
    from sonara.services.quality import collections as quality_collections

    return quality_collections.effective(db, collection)


def _unavailable(db: Session, m: MissingRecording) -> None:
    for collection in missing_service.wanting_collections(db, m.id):
        req = db.scalar(select(CollectionRequirement.id).where(CollectionRequirement.collection_id == collection.id,
                                                               CollectionRequirement.missing_recording_id == m.id)
                        .limit(1))  # fmt: skip
        events.emit(db, "collection.requirement_unavailable", collection, {
            "requirement_id": str(req) if req else None, "missing_recording_id": str(m.id), "title": m.title,
            "artist": m.artist_name, "reason": "no_source"})  # fmt: skip


def _search_title(m: MissingRecording) -> str:
    """The title to search for: a wanted version is named in it ("Song (Nightcore)"), so sources are scored like for
    like (an edit's length differs from the original's, so it isn't compared either)."""
    from sonara.services.versions import detect

    if not m.required_version or m.required_version in detect.parse(m.title).slugs:
        return m.title
    name = detect.NAMES.get(m.required_version) or m.required_version.replace("_", " ").title()
    return f"{m.title} ({name})"


# --- the release-week retry curve (Phase 37, decisions 8) -------------------------------------------------------------


def release_start(db: Session, m: MissingRecording, now: datetime) -> datetime | None:
    """The start (00:00 UTC) of the day the recording came out, when that day is in the last :data:`RELEASE_WEEK`:
    the earliest day date of its position (``available_since``, a pre-released single), its edition or its release
    group. Month and year dates have no release day, so no curve. None outside the release week."""
    from datetime import UTC, date, time

    from sonara.models import ReleaseEdition, ReleaseEditionTrack, ReleaseGroup

    slot = db.get(ReleaseEditionTrack, m.edition_track_id) if m.edition_track_id else None
    edition_id = m.edition_id or (slot.edition_id if slot is not None else None)
    edition = db.get(ReleaseEdition, edition_id) if edition_id else None
    group = (
        db.get(ReleaseGroup, edition.release_group_id)
        if edition is not None and edition.release_group_id
        else None
    )
    values = [slot.available_since if slot else None, edition.available_since if edition else None,
              edition.release_date if edition else None, group.first_release_date if group else None]  # fmt: skip
    days = []
    for value in values:
        if value and len(value) == 10:
            try:
                days.append(date.fromisoformat(value))
            except ValueError:
                continue
    if not days:
        return None
    start = datetime.combine(min(days), time.min, tzinfo=UTC)
    return start if start <= now < start + RELEASE_WEEK else None


def _curve_step(db: Session, m: MissingRecording, now: datetime,
                previous: tuple[datetime | None, datetime | None]) -> timedelta | None:  # fmt: skip
    """The wait before the next search on the release-week curve (``watch.release_retry_hours``: 1 h, 6 h, 24 h,
    72 h by default), each one longer than the last; None outside the release week or past the curve's end (the
    normal cadence applies)."""
    from sonara.services.watch import base as watch_base

    start = release_start(db, m, now)
    if start is None:
        return None
    searched, retry = previous
    gap = (retry - searched) if searched is not None and retry is not None and searched >= start else None
    for hours in sorted(set(watch_base.settings(db).release_retry_hours)):
        step = timedelta(hours=hours)
        if gap is None or step > gap:
            return step
    return None


def _curve_due(db: Session, m: MissingRecording, now: datetime) -> bool:
    """A freshly released recording whose curve retry is due (searched again although it was searched this week)."""
    return (m.next_retry_at is None or m.next_retry_at <= now) and release_start(db, m, now) is not None


def search(db: Session, m: MissingRecording, *, any_source: bool = False) -> str:
    """Search the authorized acquisition providers for the recording and record what was found; returns a sentence.
    A provider that fails means ``temporarily_unavailable`` (never ``unavailable``); ``unavailable`` needs
    :data:`UNAVAILABLE_AFTER` searches that worked and found nothing usable."""
    from sonara.services.external_discovery import finding

    artists = [m.artist_name] if m.artist_name else []
    try:
        found, problems = finding.find(db, title=_search_title(m), artists=artists, album=m.release_title,
                                       duration_ms=None if m.required_version else m.length_ms,
                                       any_source=any_source)  # fmt: skip
    except Exception as exc:  # a provider bug must not leave anything half-done
        logger.warning("collection source search failed", extra={"missing_id": str(m.id)}, exc_info=True)
        found, problems = [], [f"Searching failed: {type(exc).__name__}"]
    now = utcnow()
    previous = (m.last_searched_at, m.next_retry_at)
    m.last_searched_at, m.search_count = now, min(32000, m.search_count + 1)
    rejected = {c.get("url") for c in m.source_candidates or [] if isinstance(c, dict) and c.get("rejected")}
    urls = {c.get("url") for c in found}
    kept = [
        c
        for c in m.source_candidates or []
        if isinstance(c, dict) and c.get("rejected") and c.get("url") not in urls
    ]
    m.source_candidates = [{**c, "fits": candidate_fits(m, c.get("title")), "rejected": c.get("url") in rejected}
                           for c in found] + kept  # fmt: skip
    best = best_candidate(m)
    if m.status == "review" and (m.failure or {}).get("kind") == "verification":
        # a downloaded recording waits for a person: the new sources are kept, the decision stays theirs
        db.flush()
        return "Sources updated; the downloaded recording still waits for a decision."
    keep = {k: v for k, v in (m.failure or {}).items() if k == "rejected_track_ids"} or None
    if best is not None:
        m.candidate_confidence = round(int(best.get("score") or 0) / 100, 3)
        m.empty_searches, m.next_retry_at, m.deferred_reason, m.failure = 0, None, None, keep
        if m.status in FROM_SEARCH:
            m.status = "candidate_found"
        db.flush()
        return f"Found: {best.get('title')} ({best.get('provider_name') or best.get('provider')})."
    m.candidate_confidence = None
    if problems and not found:
        m.failure = {
            **(keep or {}),
            "kind": "provider",
            "message": "; ".join(problems)[:500],
            "at": now.isoformat(),
        }
        m.next_retry_at = now + timedelta(hours=6)
        if m.status in FROM_SEARCH:
            m.status = "temporarily_unavailable"
        db.flush()
        return "Some services couldn't be searched; Sonara will try again later."
    m.failure = keep
    step = _curve_step(db, m, now, previous)
    if step is not None:
        # release week: sources often appear within hours, so an empty search isn't "nothing found" yet
        m.next_retry_at = now + step
        if m.status in FROM_SEARCH:
            m.status = "missing"
    else:
        m.empty_searches = min(32000, m.empty_searches + 1)
        if m.empty_searches >= UNAVAILABLE_AFTER:
            m.next_retry_at = now + timedelta(days=30)
            if m.status in FROM_SEARCH and m.status != "unavailable":
                m.status = "unavailable"
                _unavailable(db, m)
        else:
            m.next_retry_at = now + [timedelta(days=1), timedelta(days=3)][min(m.empty_searches, 2) - 1]
            if m.status in FROM_SEARCH:
                m.status = "missing"
    db.flush()
    if found and not any(c.get("authorized") for c in found):
        names = ", ".join(dict.fromkeys(str(c.get("provider_name") or c.get("provider")) for c in found))
        return (f"Found on {names}, but no authorized source has it. An administrator can authorize sources under "
                "Settings → Acquisition.")  # fmt: skip
    if found:
        return "Found only other versions or sources someone rejected."
    return "No source was found."


def search_action(db: Session, user: User, m: MissingRecording) -> dict[str, Any]:
    """A person's search of one recording (not twice in :data:`SEARCH_COOLDOWN`, at most
    :data:`SEARCHES_PER_HOUR` an hour)."""
    from sonara.services import acquisition

    if m.status == "completed":
        return _answer(m, "It's already in the library.")
    if m.status in missing_service.ON_ITS_WAY:
        return _answer(m, "It's already on its way.")
    if m.last_searched_at is not None and m.last_searched_at > utcnow() - SEARCH_COOLDOWN:
        return _answer(m, "It was searched a moment ago.")
    _rate(user)
    message = search(db, m, any_source=acquisition.admin_any_source(db, user))
    return _answer(m, message)


def _rate(user: User) -> None:
    from sonara.core.redis import get_redis

    key = f"collections:search:{user.id}:{utcnow():%Y%m%d%H}"
    try:
        client = get_redis()
        used = int(client.incr(key))
        client.expire(key, 3600)
    except Exception:
        return
    if used > SEARCHES_PER_HOUR:
        raise RateLimited(
            3600 - utcnow().minute * 60, message="Too many searches this hour. Try again later."
        )


# --- the wishlist ------------------------------------------------------------------------------------------------------


def wishlist_entry(db: Session, user: User, m: MissingRecording) -> WishlistItem:
    """The person's wishlist entry for the recording (made when there's none), linked to it."""
    from sonara.services.external_discovery import wishlist

    item = db.scalar(select(WishlistItem).where(WishlistItem.user_id == user.id,
                                                WishlistItem.missing_recording_id == m.id).limit(1))  # fmt: skip
    if item is not None:
        if item.status == "dismissed":
            item.status = "interested"
        return item
    if m.external_recording_id is not None:
        item = wishlist.add(db, user, recording_id=m.external_recording_id, origin="collection")
    else:
        item = wishlist.add(db, user, title=m.title, artists=[m.artist_name or "Unknown artist"],
                            album=m.release_title, origin="collection", missing_recording_id=m.id,
                            duration_ms=m.length_ms, isrc=m.isrc)  # fmt: skip
    item.missing_recording_id = m.id
    if item.duration_ms is None:
        item.duration_ms = m.length_ms
    if item.isrc is None:
        item.isrc = m.isrc
    db.flush()
    return item


def to_wishlist(db: Session, user: User, m: MissingRecording, *, collection: Collection | None = None,
                message: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Put the recording on the person's wishlist (``library.stream``): the wishlist follows it from there."""
    if not user.has_permission("library.stream"):
        raise Forbidden(
            "A wishlist needs permission to stream the library.", details={"missing": ["library.stream"]}
        )
    if m.status == "completed":
        return _answer(m, "It's already in the library.", outcome="already_owned")
    item = wishlist_entry(db, user, m)
    if item.status == "added" and item.track_id is not None:
        state = missing_service.verify_result(db, m, item.track_id, job_id=None)
        if state == "verified":
            return _answer(m, "It's already in the library.", outcome="already_owned")
    if m.status in ("missing", "candidate_found", "unavailable", "temporarily_unavailable", "failed"):
        m.status = "wishlisted"
    db.flush()
    return _answer(m, message or "On your wishlist.", outcome="wishlisted", wishlist_item_id=str(item.id))


# --- requesting ----------------------------------------------------------------------------------------------------


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def defer(db: Session, m: MissingRecording, room: limits.Room, collection: Collection | None) -> None:
    """Park the recording until the limit allows more (no retry before ``retry_at``), and say so once a day."""
    m.deferred_reason = (room.reason or "limit")[:48]
    m.next_retry_at = _parse(room.retry_at) or utcnow() + limits.SHORT_WAIT
    db.flush()
    quota_reached(db, collection, room)


def quota_reached(db: Session, collection: Collection | None, room: limits.Room) -> None:
    """``collection.quota_reached`` (and a notification to the collection's owner), once a day per limit."""
    from sonara.core.redis import get_redis

    if collection is None:
        return
    target = str(collection.id) if room.scope == "collection" else str(collection.owner_id or "system")
    key = f"collections:quota:{room.scope}:{room.reason}:{target}:{utcnow().date().isoformat()}"
    try:
        if not get_redis().set(key, "1", nx=True, ex=int(timedelta(days=1).total_seconds())):
            return
    except Exception:  # Redis down: said again (the pass itself stops at server limits)
        logger.debug("quota notice not deduplicated", exc_info=True)
    events.emit(db, "collection.quota_reached", collection, {"limit": room.reason, "scope": room.scope or "server",
                                                             "value": room.value, "maximum": room.maximum})  # fmt: skip
    if collection.owner_id is not None:
        from sonara.services import notifications

        notifications.notify(db, collection.owner_id, "collections", "Automatic acquisition is waiting",
                             room.message or "A limit was reached.", data={"collection_id": str(collection.id)},
                             group_key=f"collections-quota:{utcnow().date().isoformat()}", instant=True)  # fmt: skip


def _origin(collection: Collection | None, m: MissingRecording, automatic: bool) -> dict[str, Any]:
    origin: dict[str, Any] = {"kind": "collection", "collection_id": str(collection.id) if collection else None,
                              "missing_recording_id": str(m.id), "automatic": automatic}  # fmt: skip
    flow = jobs.flow_origin()
    if flow:
        origin.update(flow)
    return origin


def _active_job(db: Session, m: MissingRecording) -> DownloadJob | None:
    if m.download_job_id is None:
        return None
    job = db.get(DownloadJob, m.download_job_id)
    return job if job is not None and job.state in ACTIVE_JOB_STATES else None


def request(db: Session, user: User | None, missing: MissingRecording, *, automatic: bool = False,
            collection: Collection | None = None, confirmed: bool = False, allow_search: bool = True,
            unnamed: bool = False) -> dict[str, Any]:  # fmt: skip
    """Request one missing recording (wishlist entry, approval or download per permissions and mode).

    ``automatic``: the scheduled pass (or a workflow) asks for ``collection``: its effective mode and the limiter
    apply, and the owner's permissions. Otherwise ``user`` asks: their permission decides (no
    ``acquisition.request``: a wishlist entry). ``confirmed``: a person accepted a candidate that wasn't close enough
    to go ahead by itself. ``unnamed``: the collections that want the recording don't say who asked (Sonara Blend:
    the person may be anonymous there). Returns ``{id, status, message, outcome, job_id}``."""
    from sonara.services import acquisition
    from sonara.services.collections import priority
    from sonara.services.external_discovery import wishlist

    m = missing
    if m.status == "completed":
        return _answer(m, "It's already in the library.", outcome="already_owned")
    if automatic and m.status in ("ignored", "excluded"):
        return _answer(m, "Ignored.", outcome="skipped")
    active = _active_job(db, m)
    if active is not None:
        if collection is not None:
            history.record(db, collection, "duplicate_avoided", merge=True,
                           details={"missing_recording_id": str(m.id), "job_id": str(active.id)})  # fmt: skip
        return _answer(m, "It's already on its way.", outcome="duplicate_avoided")
    owned = missing_service._owned_by_identifier(db, m)
    if owned is not None:
        missing_service.resolve(db, m, owned, method="identifier")
        return _answer(m, "It's already in the library.", outcome="already_owned")
    if automatic:
        if collection is None:
            raise ValueError("an automatic request needs its collection")
        mode, _ = effective_mode(db, collection, m)
        requester = requester_of(db, collection)
        if requester is None or mode == "disabled":
            return _answer(m, "Acquisition is off for this collection.", outcome="skipped")
    else:
        if user is None:
            raise ValueError("a person's request needs the person")
        requester, mode = user, _explicit_mode(user, collection)
    if m.status in ("ignored", "excluded"):  # a person asks for it again
        m.status, m.decision = "missing", "restored"
    if mode == "wishlist":
        return to_wishlist(db, requester, m, collection=collection,
                           message=None if automatic else "On your wishlist: someone who may request downloads can "
                           "acquire it from there.")  # fmt: skip
    if automatic and mode in ("ask", "auto"):
        assert collection is not None
        room = limits.acquisition_room(db, user_id=requester.id, collection_id=collection.id)
        versions = limits.version_room(db, requester.id, m) if room.allowed > 0 else None
        if versions is not None:
            room = versions
        if room.allowed <= 0:
            defer(db, m, room, collection)
            return _answer(m, room.message, outcome="deferred", deferred=room.reason)
    profile = _quality_profile(db, collection)
    chosen = select_source(m, profile, confirmed=confirmed)
    stale = (m.last_searched_at is None or m.last_searched_at < utcnow() - SEARCH_AGAIN
             or (automatic and _curve_due(db, m, utcnow())))  # fmt: skip
    searched = False
    if chosen.decision == "none" and not _usable(m) and allow_search and (stale or not automatic):
        search(db, m, any_source=False if automatic else acquisition.admin_any_source(db, requester))
        searched, chosen = True, select_source(m, profile, confirmed=confirmed)
    best = chosen.entry
    if chosen.decision == "ask":
        m.status = "review"
        m.failure = {**{k: v for k, v in (m.failure or {}).items() if k == "rejected_track_ids"}, "kind": "candidate",
                     "message": chosen.reason, "quality": True, "url": (chosen.suggested or {}).get("url"),
                     "score": (chosen.suggested or {}).get("score"), "at": utcnow().isoformat()}  # fmt: skip
        db.flush()
        missing_service.review_changed(db, m, kind="candidate")
        return _answer(m, chosen.reason, outcome="review", searched=searched)
    if best is None and _usable(m):
        return _answer(m, chosen.reason or "No source meets the collection's quality profile.", outcome="no_source",
                       searched=searched)  # fmt: skip
    if best is None:
        return _answer(m, _no_source(m), outcome="no_source" if searched or not allow_search else "not_searched",
                       searched=searched)  # fmt: skip
    confidence = int(best.get("score") or 0) / 100
    if confidence < settings(db).min_match_confidence and not confirmed:
        m.status, m.candidate_confidence = "review", confidence
        m.failure = {**{k: v for k, v in (m.failure or {}).items() if k == "rejected_track_ids"}, "kind": "candidate",
                     "message": "The best source isn't close enough to request it without a person checking it.",
                     "url": best.get("url"), "score": best.get("score"), "at": utcnow().isoformat()}  # fmt: skip
        db.flush()
        missing_service.review_changed(db, m, kind="candidate")
        return _answer(m, "A person should check the source first.", outcome="review", searched=searched)
    if mode == "suggest":
        m.status = "candidate_found"
        db.flush()
        return _answer(m, "A source was found; nothing is requested in suggestion mode.", outcome="suggested",
                       searched=searched)  # fmt: skip
    if not requester.has_permission("acquisition.request"):
        return to_wishlist(db, requester, m, collection=collection)
    item = wishlist_entry(db, requester, m)
    if item.status == "added":
        item.status = "interested"
    eff = priority.effective(m, priority.requirement_overrides(db, [m.id]).get(m.id))
    try:
        origin = _origin(collection, m, automatic)
        if chosen.decision == "temporary":
            origin["quality_fallback"] = (
                True  # on arrival: Sonara Quality's watchlist (watch.fallback_acquired)
            )
        wishlist.acquire(db, requester, item, str(best["url"]), automatic=automatic, strict_sources=automatic,
                         origin=origin, priority=priority.job_priority(eff), force_approval=mode == "ask")  # fmt: skip
    except (Forbidden, Conflict) as exc:
        if not automatic:
            raise
        m.failure = {"kind": "refused", "message": exc.message[:500], "at": utcnow().isoformat()}
        m.next_retry_at = utcnow() + timedelta(days=1)
        db.flush()
        return _answer(m, exc.message, outcome="refused", searched=searched)
    job = db.get(DownloadJob, item.download_job_id) if item.download_job_id else None
    if job is None:
        return _answer(
            m, item.message or "Nothing could be requested.", outcome="no_source", searched=searched
        )
    if m.status == "completed":  # the wishlist found the job's result already in the library (verified)
        return _answer(m, "It was already in the library.", outcome="already_owned")
    m.download_job_id, m.deferred_reason, m.next_retry_at = job.id, None, None
    m.failure = {k: v for k, v in (m.failure or {}).items() if k == "rejected_track_ids"} or None
    if not automatic and user is not None:
        m.decision, m.decided_by_id, m.decided_at = "approved", None if unnamed else user.id, utcnow()
    if job.state in ("completed", "skipped") and job.result_track_id is not None:
        if m.status not in ("completed", "review"):
            missing_service.verify_result(db, m, job.result_track_id, job_id=job.id)
        if m.status == "completed":
            return _answer(m, "It was already in the library.", outcome="already_owned")
        return _answer(m, "That source is already in the library, but it isn't verifiably this recording; a person "
                       "decides.", outcome="review")  # fmt: skip
    m.status = missing_service.JOB_STATUS.get(job.state, "queued")
    db.flush()
    targets = [collection] if collection is not None else missing_service.wanting_collections(db, m.id)[:20]
    for target in targets:
        history.record(db, target, "acquisition_requested", actor_id=None if automatic or unnamed else requester.id,
                       details={"missing_recording_id": str(m.id), "title": m.title, "artist": m.artist_name,
                                "job_id": str(job.id), "automatic": automatic})  # fmt: skip
    if job.state == "awaiting_approval":
        missing_service.review_changed(db, m, kind="acquisition")
        return _answer(m, "Requested: waiting for approval.", outcome="awaiting_approval", searched=searched)
    return _answer(m, "Requested.", outcome="requested", searched=searched)


def _no_source(m: MissingRecording) -> str:
    if m.status == "unavailable":
        return "No authorized source has it."
    if m.status == "temporarily_unavailable":
        return "Some services couldn't be searched; Sonara will try again later."
    return "No authorized source was found yet."


# --- approvals -----------------------------------------------------------------------------------------------------


def approve(db: Session, user: User, m: MissingRecording) -> dict[str, Any]:
    """Approve what waits: a download awaiting approval (``acquisition.approve``), a downloaded recording Sonara
    couldn't verify (accepted as the one wanted), or a source that wasn't close enough (then requested)."""
    from sonara.services import acquisition

    job = _active_job(db, m)
    if m.status == "awaiting_approval" and job is not None and job.state == "awaiting_approval":
        if not user.has_permission("acquisition.approve"):
            raise Forbidden("Approving downloads needs permission to approve acquisitions.",
                            details={"missing": ["acquisition.approve"]})  # fmt: skip
        acquisition.approve(db, job)
        m.status, m.decision, m.decided_by_id, m.decided_at = "queued", "approved", user.id, utcnow()
        db.flush()
        missing_service.review_changed(db, m)
        return _answer(m, "Approved: the download is queued.", outcome="requested")
    failure = m.failure or {}
    if m.status == "review" and failure.get("kind") == "verification" and failure.get("track_id"):
        missing_service.require_decide(db, user, m)
        track_id = uuid.UUID(str(failure["track_id"]))
        job_id = m.download_job_id
        missing_service.resolve(db, m, track_id, job_id=job_id, method="person", decided_by=user)
        missing_service.review_changed(db, m)
        return _answer(m, "Accepted: the recording counts as found.", outcome="already_owned")
    if m.status in ("review", "candidate_found"):
        result = request(db, user, m, automatic=False, confirmed=True)
        missing_service.review_changed(db, m)
        return result
    raise Conflict("Nothing about this recording waits for approval.", details={"status": m.status})


def reject(db: Session, user: User, m: MissingRecording) -> dict[str, Any]:
    """Reject what waits: the download awaiting approval (``acquisition.approve``), the downloaded recording (it stays
    in the library; it just doesn't count), or the source. The source is never requested for it again, and
    automatic passes leave the recording alone for a week."""
    from sonara.services import acquisition

    job = _active_job(db, m)
    now = utcnow()
    if m.status == "awaiting_approval" and job is not None and job.state == "awaiting_approval":
        if not user.has_permission("acquisition.approve"):
            raise Forbidden("Rejecting downloads needs permission to approve acquisitions.",
                            details={"missing": ["acquisition.approve"]})  # fmt: skip
        acquisition.cancel(db, job)
        job.message = "Rejected."
        missing_service.mark_candidate(m, job.source_url, rejected=True)
        m.download_job_id = None
    elif m.status == "review":
        missing_service.require_decide(db, user, m)
        failure = m.failure or {}
        if failure.get("url"):
            missing_service.mark_candidate(m, str(failure["url"]), rejected=True)
        rejected = [str(t) for t in failure.get("rejected_track_ids") or []]
        if failure.get("kind") == "verification" and failure.get("track_id"):
            rejected.append(str(failure["track_id"]))
        m.failure = {"rejected_track_ids": list(dict.fromkeys(rejected))[-50:]} if rejected else None
        m.candidate_confidence = None
    elif m.status == "candidate_found":
        missing_service.require_decide(db, user, m)
        best = best_candidate(m)
        if best is not None:
            missing_service.mark_candidate(m, str(best["url"]), rejected=True)
    else:
        raise Conflict("Nothing about this recording waits for a decision.", details={"status": m.status})
    m.status, m.decision, m.decided_by_id, m.decided_at = "missing", "rejected", user.id, now
    m.next_retry_at = now + AFTER_REJECTION
    db.flush()
    missing_service.review_changed(db, m)
    return _answer(m, "Rejected. The downloaded recording, if any, stays in the library.", outcome="rejected")


# --- completing a collection -----------------------------------------------------------------------------------------


def _targets(db: Session, collection: Collection, requirement_ids: list[uuid.UUID] | None) -> list[uuid.UUID]:
    """The missing recordings a completion asks for, highest priority first."""
    stmt = select(MissingRecording.id).join(
        CollectionRequirement, CollectionRequirement.missing_recording_id == MissingRecording.id
    ).where(CollectionRequirement.collection_id == collection.id, CollectionRequirement.state == "eligible",
            CollectionRequirement.satisfaction == "missing", MissingRecording.status != "completed")  # fmt: skip
    if requirement_ids:
        stmt = stmt.where(CollectionRequirement.id.in_(requirement_ids))
    eff = func.coalesce(MissingRecording.priority_override, MissingRecording.priority_score)
    rows = db.execute(stmt.add_columns(eff, MissingRecording.discovered_at)
                      .order_by(eff.desc(), MissingRecording.discovered_at)).all()  # fmt: skip
    return list(dict.fromkeys(r[0] for r in rows))


def missing_count(db: Session, collection: Collection, requirement_ids: list[uuid.UUID] | None = None) -> int:
    """Eligible requirements no recording satisfies (what a completion would ask for)."""
    stmt = select(func.count()).select_from(CollectionRequirement).where(
        CollectionRequirement.collection_id == collection.id, CollectionRequirement.state == "eligible",
        CollectionRequirement.satisfaction == "missing", CollectionRequirement.kind != "video")  # fmt: skip
    if requirement_ids:
        stmt = stmt.where(CollectionRequirement.id.in_(requirement_ids))
    return int(db.scalar(stmt) or 0)


def complete(db: Session, user: User, collection: Collection, *, preview_job_id: uuid.UUID | None = None,
             requirement_ids: list[uuid.UUID] | None = None) -> CollectionJob:  # fmt: skip
    """``POST /collections/{id}/complete``: request the collection's missing recordings (or ``requirement_ids``)
    through its acquisition mode. Above the confirmation thresholds a confirmed preview job is required
    (``preview_job_id``)."""
    from sonara.services.collections import preview

    cfg = require_enabled(db)
    if collection.state == "archived":
        raise Conflict(
            "Archived collections aren't completed. Restore it first.", details={"state": "archived"}
        )
    count = missing_count(db, collection, requirement_ids)
    if count == 0:
        raise Conflict("Nothing is missing from this collection.", details={"reason": "nothing_missing"})
    params: dict[str, Any] = {
        "requirement_ids": [str(r) for r in requirement_ids] if requirement_ids else None
    }
    if preview_job_id is not None:
        found = preview.confirmed_for(db, user, collection, preview_job_id)
        params["preview_job_id"] = str(found.id)
        params["requirement_ids"] = (found.params or {}).get("requirement_ids") or params["requirement_ids"]
    else:
        estimated = preview.estimated_bytes(db, count)
        if count > cfg.confirm_over_requirements or estimated > cfg.confirm_over_gb * limits.GB:
            raise Conflict("Preview this completion and confirm it first: it's larger than the server's "
                           "confirmation threshold.", details={
                               "reason": "preview_required", "missing": count, "estimated_bytes": estimated,
                               "confirm_over_requirements": cfg.confirm_over_requirements,
                               "confirm_over_gb": cfg.confirm_over_gb})  # fmt: skip
    job, _ = jobs.create(db, "complete", collection=collection, user=user, params=params,
                         job_key=f"complete:{collection.id}")  # fmt: skip
    if preview_job_id is not None:
        preview.mark_used(db, preview_job_id, job.id)
    return job


def _bucket(result: dict[str, Any]) -> str:
    outcome = str(result.get("outcome") or "")
    return {"requested": "requested", "awaiting_approval": "awaiting_approval", "wishlisted": "wishlisted",
            "already_owned": "already_owned", "duplicate_avoided": "duplicates_avoided", "deferred": "deferred",
            "review": "review", "suggested": "suggested", "no_source": "unavailable", "refused": "refused",
            "not_searched": "unavailable"}.get(outcome, "skipped")  # fmt: skip


@jobs.handler("complete")
def _complete_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """Ask for each missing recording in priority order, as the person who started it."""
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    user = db.get(User, job.created_by_id) if job.created_by_id else None
    if collection is None or user is None:
        return {"total": 0, "skipped": "gone"}
    missing_service.for_collection(db, collection)
    raw = (job.params or {}).get("requirement_ids")
    ids = _targets(db, collection, [uuid.UUID(r) for r in raw] if raw else None)
    tally: Counter[str] = Counter()
    errors: list[dict[str, str]] = []
    with missing_service.review_batch(db):
        for i, mid in enumerate(ids):
            m = db.scalar(select(MissingRecording).where(MissingRecording.id == mid).with_for_update())
            if m is None:
                continue
            try:
                with db.begin_nested():
                    tally[_bucket(request(db, user, m, automatic=False, collection=collection))] += 1
            except SonaraError as exc:
                tally["failed"] += 1
                if len(errors) < 20:
                    errors.append({"id": str(mid), "title": m.title, "message": exc.message})
            if i % 10 == 9:
                jobs.set_progress(db, job, (i + 1) / max(1, len(ids)), done=i + 1, total=len(ids))
                if not jobs.heartbeat(db, job):
                    break
    events.publish(db, collection, "collection.updated", {"change": "stats"})
    return {"total": len(ids), **dict(tally), "errors": errors}


# --- the scheduled pass ----------------------------------------------------------------------------------------------


def _due_pairs(db: Session, *, oldest: bool, limit: int) -> list[tuple[uuid.UUID, uuid.UUID]]:
    now = utcnow()
    eff = func.coalesce(MissingRecording.priority_override, MissingRecording.priority_score)
    stmt = (select(MissingRecording.id, Collection.id)
            .join(CollectionRequirement, CollectionRequirement.missing_recording_id == MissingRecording.id)
            .join(Collection, Collection.id == CollectionRequirement.collection_id)
            .where(MissingRecording.status.in_(AUTOMATABLE),
                   or_(MissingRecording.next_retry_at.is_(None), MissingRecording.next_retry_at <= now),
                   Collection.state == "active", Collection.monitoring.not_in(("disabled", "manual")),
                   Collection.acquisition_mode != "disabled", CollectionRequirement.state == "eligible",
                   CollectionRequirement.satisfaction == "missing", CollectionRequirement.kind != "video"))  # fmt: skip
    if oldest:
        stmt = stmt.order_by(MissingRecording.discovered_at, MissingRecording.id)
    else:
        stmt = stmt.order_by(eff.desc(), MissingRecording.discovered_at, MissingRecording.id)
    return [(r[0], r[1]) for r in db.execute(stmt.limit(limit)).all()]


def run_due(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.acquire``): eligible missing recordings in priority order (with aging)
    within the limits; deferred ones get ``next_retry_at`` and ``deferred_reason``. Off unless
    ``collections.auto_acquire_enabled``."""
    cfg = settings(db)
    if not (cfg.enabled and cfg.auto_acquire_enabled):
        return {"skipped": "auto_acquire_off"}
    if not db.scalar(select(func.pg_try_advisory_xact_lock(_LOCK_KEY))):
        return {"skipped": "running"}
    # a server-wide limit stops the whole run before it reads anything else (no busy retries)
    for room in (limits.count_room(db, user_id=None), limits.concurrency_room(db), limits.storage_room(db)):
        if room is not None and room.allowed <= 0:
            return {"deferred": room.reason, "retry_at": room.retry_at}
    token = _RESOLVED.set({})
    try:
        return _run_due(db)
    finally:
        _RESOLVED.reset(token)


def _run_due(db: Session) -> dict[str, Any]:
    from sonara.services.collections import priority

    pairs = _due_pairs(db, oldest=False, limit=CANDIDATES_PER_RUN)
    reserve = _due_pairs(db, oldest=True, limit=FAIRNESS_RESERVE * 4)
    ids = list(dict.fromkeys([p[0] for p in pairs] + [p[0] for p in reserve]))
    if not ids:
        return {"considered": 0}
    priority.recompute(db, ids)
    overrides = priority.requirement_overrides(db, ids)
    rows = {m.id: m for m in db.scalars(select(MissingRecording).where(MissingRecording.id.in_(ids)))}
    collections: dict[uuid.UUID, list[uuid.UUID]] = {}
    for mid, cid in [*pairs, *reserve]:
        collections.setdefault(mid, [])
        if cid not in collections[mid]:
            collections[mid].append(cid)
    ranked = sorted(
        rows.values(), key=lambda m: (-priority.effective(m, overrides.get(m.id)), m.discovered_at)
    )
    oldest = [mid for mid, _ in reserve if mid in rows][:FAIRNESS_RESERVE]
    order = list(dict.fromkeys([*oldest, *[m.id for m in ranked]]))
    tally: Counter[str] = Counter()
    searches = SEARCHES_PER_RUN
    with missing_service.review_batch(db):
        for mid in order:
            m = db.scalar(
                select(MissingRecording).where(MissingRecording.id == mid).with_for_update(skip_locked=True)
            )
            if m is None or m.status not in AUTOMATABLE:
                continue
            chosen = _choose(db, m, collections.get(mid, []))
            if chosen is None:
                tally["skipped"] += 1
                continue
            before = m.search_count
            with db.begin_nested():
                result = request(db, None, m, automatic=True, collection=chosen, allow_search=searches > 0)
            if m.search_count != before:
                searches -= 1
                tally["searched"] += 1
            bucket = _bucket(result)
            tally[bucket] += 1
            if bucket == "deferred" and (result.get("deferred") in ("daily_acquisitions", "weekly_acquisitions")
                                         and _server_full(db)):  # fmt: skip
                break
    return {"considered": len(order), **dict(tally)}


def _server_full(db: Session) -> bool:
    return limits.count_room(db, user_id=None).allowed <= 0


def _choose(db: Session, m: MissingRecording, collection_ids: list[uuid.UUID]) -> Collection | None:
    """Of the collections that want it, the one whose mode does the most."""
    best: tuple[int, Collection] | None = None
    for cid in collection_ids:
        collection = db.get(Collection, cid)
        if collection is None:
            continue
        mode, _ = effective_mode(db, collection, m)
        rank = MODE_RANK.get(mode, 0)
        if rank > 0 and (best is None or rank > best[0]):
            best = (rank, collection)
    return best[1] if best is not None else None
