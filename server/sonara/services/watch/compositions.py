"""WS: composition targets and alternative versions (§53.19). A composition target watches for versions of one
composition (``composition_id``; reference the MB work or the local composition): types from :data:`VERSION_TYPES`,
a confidence threshold, version and acquisition limits. Candidates come from ``external_discovery/reverse._search``
with the composition as an explicit seed and are validated by the Phase 33 relationship engine; related versions are
never treated as duplicates. Shared search results are cached per query. Matches are change events of type
``version`` (Discovery Inbox kind ``alternative_version``).

One search per reference however many people watch the composition (the union of their version types, through
``reverse.search_versions`` with a track-less seed: the composition's title and original artist), each provider's
answer to a query cached for a day; every result is checked like any reverse discovery result (the same song, says it
is that kind of version, names the original artist, a length that fits a speed change). Each person's types,
threshold and limits apply when the versions are handed to them. A version already in the library as that version is
recorded but never offered; the original in the library never makes a cover "owned" (versions aren't duplicates).
Acquisition follows the target's ``acquisition_mode``: ``wishlist`` adds to the person's wishlist, ``auto`` requests
the download within their automatic-acquisition limits, the storage quota and the shared limiter (``acquisition.request``
needed); anything else only offers it in the Discovery Inbox.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.text import plain_text
from sonara.models import (
    Composition,
    CompositionArtist,
    ExternalCatalogReference,
    MonitoringTarget,
    Track,
    User,
    WishlistItem,
)
from sonara.providers.catalog.base import NotFoundError
from sonara.services.watch import base, changes, targets
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import ReferenceKey, RequestBudget, item_key

logger = logging.getLogger(__name__)

VERSION_TYPES = ("cover", "nightcore", "daycore", "remix", "acoustic", "instrumental", "live", "slowed", "sped_up",
                 "alternate_mix", "remaster", "re_recording")  # fmt: skip
# version type -> (version detection slug, search word)
SEARCH = {"cover": ("cover", "cover"), "nightcore": ("nightcore", "nightcore"), "daycore": ("daycore", "daycore"),
          "remix": ("remix", "remix"), "acoustic": ("acoustic", "acoustic"),
          "instrumental": ("instrumental", "instrumental"), "live": ("live", "live"), "slowed": ("slowed", "slowed"),
          "sped_up": ("sped_up", "sped up"), "alternate_mix": ("alternate_mix", "alternate mix"),
          "remaster": ("remastered", "remastered"), "re_recording": ("re_recorded", "re-recorded")}  # fmt: skip
TYPE_OF = {slug: kind for kind, (slug, _) in SEARCH.items()}
DEFAULT_TYPES = ("cover", "nightcore", "remix", "acoustic", "live", "instrumental", "sped_up", "slowed")
DEFAULT_CONFIDENCE = 0.75  # what every validated result reaches at least
DEFAULT_MAX_VERSIONS, MAX_VERSIONS = 20, 100  # new versions one check may offer a person
DEFAULT_MAX_ACQUISITIONS, MAX_ACQUISITIONS = 3, 10  # versions one check may wishlist or acquire for a person


def clean_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """``{"types": [VERSION_TYPES], "min_confidence": 0.5-1, "max_versions": 1-100, "max_acquisitions": 0-10}``
    with defaults filled in."""
    unknown = sorted(set(filters) - {"types", "min_confidence", "max_versions", "max_acquisitions"})
    if unknown:
        raise ValidationFailed({f"filters.{k}": ["not a composition filter"] for k in unknown})
    errors: dict[str, list[str]] = {}
    types = filters.get("types")
    if types is None or types == []:
        types = list(DEFAULT_TYPES)
    if not isinstance(types, list) or any(t not in VERSION_TYPES for t in types):
        errors["filters.types"] = [f"some of {', '.join(VERSION_TYPES)}"]
        types = []
    confidence = filters.get("min_confidence", DEFAULT_CONFIDENCE)
    if isinstance(confidence, bool) or not isinstance(confidence, int | float) or not 0.5 <= confidence <= 1:
        errors["filters.min_confidence"] = ["between 0.5 and 1"]
    versions = filters.get("max_versions", DEFAULT_MAX_VERSIONS)
    if isinstance(versions, bool) or not isinstance(versions, int) or not 1 <= versions <= MAX_VERSIONS:
        errors["filters.max_versions"] = [f"between 1 and {MAX_VERSIONS}"]
    acquisitions = filters.get("max_acquisitions", DEFAULT_MAX_ACQUISITIONS)
    if (
        isinstance(acquisitions, bool)
        or not isinstance(acquisitions, int)
        or not 0 <= acquisitions <= MAX_ACQUISITIONS
    ):
        errors["filters.max_acquisitions"] = [f"between 0 and {MAX_ACQUISITIONS}"]
    if errors:
        raise ValidationFailed(errors)
    order = {t: i for i, t in enumerate(VERSION_TYPES)}
    return {"types": sorted(set(types), key=order.__getitem__), "min_confidence": round(float(confidence), 3),
            "max_versions": int(versions), "max_acquisitions": int(acquisitions)}  # fmt: skip


def _visible(db: Session, user: User, comp: Composition) -> bool:
    from sonara.services import restrictions

    if comp.original_track_id is None or not restrictions.of(user).active:
        return True
    with restrictions.scoped(db, user):
        return db.scalar(select(Track.id).where(Track.id == comp.original_track_id)) is not None


def original_artist(db: Session, comp: Composition) -> str | None:
    """Whose song it is: the composition's original artist, else its first performing or writing credit."""
    if comp.original_artist_name and comp.original_artist_name.strip():
        return comp.original_artist_name.strip()
    for credit in db.scalars(select(CompositionArtist).where(CompositionArtist.composition_id == comp.id)
                             .order_by(CompositionArtist.position)):  # fmt: skip
        if credit.name.strip():
            return credit.name.strip()
    return None


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"composition_id"}`` (one the person can see); ``filters``: ``{"types": [VERSION_TYPES],
    "min_confidence": 0-1, "max_versions": n}``."""
    clean = clean_filters(filters)
    try:
        composition_id = uuid.UUID(str(subject.get("composition_id")))
    except ValueError as exc:
        raise ValidationFailed({"subject.composition_id": ["choose a composition"]}) from exc
    comp = db.get(Composition, composition_id)
    if comp is None or not _visible(db, user, comp):
        raise NotFound("Composition not found.")
    artist = original_artist(db, comp)
    if not artist:
        raise ValidationFailed({"subject.composition_id": ["this composition has no original artist yet: add one on "
                                                           "its page first"]})  # fmt: skip
    track = db.get(Track, comp.original_track_id) if comp.original_track_id else None
    key = (ReferenceKey("musicbrainz", "work", str(comp.musicbrainz_work_id)) if comp.musicbrainz_work_id
           else ReferenceKey("local", "work", str(comp.id)))  # fmt: skip
    title = plain_text(comp.title, 200) or "Untitled"
    details: dict[str, Any] = {
        "composition_id": str(comp.id),
        "title": title,
        "artist": plain_text(artist, 200),
    }
    if track is not None:
        details.update({"isrc": track.isrc, "duration_ms": track.duration_ms})
    return TargetDraft(kind="composition", name=plain_text(f"{title} ({artist})", 300), reference=key, filters=clean,
                       composition_id=comp.id, reference_name=title, reference_details=details)  # fmt: skip


def _composition(
    db: Session, ref: ExternalCatalogReference, rows: list[MonitoringTarget]
) -> Composition | None:
    ids = [r.composition_id for r in rows if r.composition_id] + [(ref.details or {}).get("composition_id")]
    for value in ids:
        try:
            comp = db.get(Composition, uuid.UUID(str(value))) if value else None
        except ValueError:
            comp = None
        if comp is not None:
            return comp
    if ref.provider == "musicbrainz":
        try:
            work = uuid.UUID(ref.external_id)
        except ValueError:
            return None
        return db.scalar(select(Composition).where(Composition.musicbrainz_work_id == work))
    return None


def _seed(db: Session, comp: Composition, ref: ExternalCatalogReference) -> Any:
    from sonara.services.external_discovery import reverse
    from sonara.services.versions import detect

    artist = original_artist(db, comp)
    if not artist:
        raise NotFoundError("The composition has no original artist any more.")
    track = db.get(Track, comp.original_track_id) if comp.original_track_id else None
    base_title = detect.parse(comp.title).base_title or comp.title
    return reverse.Seed(None, base_title, artist, isrc=track.isrc if track else None,
                        duration_ms=track.duration_ms if track else None, name=comp.title)  # fmt: skip


def _sources(db: Session) -> list[Any]:
    from sonara.providers.catalog.base import Capability
    from sonara.services.external_discovery import sources

    return [
        s
        for s in sources.available(db)
        if s.provider is not None and s.provider.supports(Capability.TRACK_SEARCH)
    ]


def check(
    db: Session, ref: ExternalCatalogReference, targets_: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Search for new versions of the work (one shared search per reference), validate, record; returns new
    matches."""
    from sonara.services.external_discovery import reverse

    comp = _composition(db, ref, targets_)
    if comp is None:
        raise NotFoundError("The composition was removed.")
    seed = _seed(db, comp, ref)
    wanted_types = {
        t for r in targets_ for t in (r.filters or {}).get("types") or DEFAULT_TYPES if t in SEARCH
    }
    wanted = [SEARCH[t] for t in VERSION_TYPES if t in wanted_types]
    srcs = _sources(db)
    if not wanted or not srcs:
        return 0
    cap = int(base.settings(db).max_discoveries_per_refresh)
    versions, short = reverse.search_versions(db, seed, wanted, srcs, limit=cap, spend=budget.spend)
    if short and not versions:
        raise targets.Deferred()
    found: list[targets.Match] = []
    owned: list[targets.Match] = []
    for version in versions:
        rec = version.recording
        kind = TYPE_OF.get(version.slug, version.slug)
        artists = ", ".join(rec.artists[:3])
        title = plain_text(f"{rec.title} — {artists}" if artists else rec.title, 300)
        confidence = round(float(version.assessment.confidence), 3)
        event_id = changes.record(
            db, change_type="version", subject_kind="recording",
            key=changes.dedupe_key("version", ref.provider, ref.external_id, rec.id), title=title,
            provider=ref.provider, source_kind="work", source_id=ref.external_id, track_id=version.owned_track_id,
            external_recording_id=rec.id,
            details={"version_type": kind, "match_confidence": confidence, "composition_id": str(comp.id),
                     "providers": version.providers[:5], "subtitle": plain_text(artists, 300) or None,
                     "owned_track_id": str(version.owned_track_id) if version.owned_track_id else None,
                     "reasons": [plain_text(r.get("text"), 200) for r in version.assessment.reasons[:3]],
                     **({"offered": False} if version.owned_track_id else {})},
        )  # fmt: skip
        if event_id is None:
            continue
        match = targets.Match(event_id, item_key("ext", rec.id), "alternative_version", title,
                              external_recording_id=rec.id, confidence=confidence, explicit=rec.explicit,
                              facets={"version_type": kind, "confidence": confidence})  # fmt: skip
        (owned if version.owned_track_id else found).append(match)
    delivered = targets.deliver(db, targets_, found, discovery_type="version",
                                limit_of=lambda r: int((r.filters or {}).get("max_versions") or DEFAULT_MAX_VERSIONS))  # fmt: skip
    rows = {r.id: r for r in targets_}
    for target_id, mine in delivered.items():
        _acquire(db, rows[target_id], comp, mine)
    matched = sum(len(v) for v in delivered.values())
    if short:
        raise targets.Deferred(matched)
    return matched


def _acquire(db: Session, row: MonitoringTarget, comp: Composition, mine: list[targets.Match]) -> int:
    """The target's acquisition mode for what it was just handed: ``wishlist`` or ``auto`` (within limits)."""
    from sonara.services.external_discovery import quota, wishlist
    from sonara.services.external_discovery.policy import policy, room

    if row.acquisition_mode not in ("wishlist", "auto") or not mine:
        return 0
    user = db.get(User, row.user_id)
    if user is None:
        return 0
    limit = int((row.filters or {}).get("max_acquisitions", DEFAULT_MAX_ACQUISITIONS))
    automatic = row.acquisition_mode == "auto" and user.has_permission("acquisition.request")
    if automatic:
        limit = min(limit, room(db, user, policy(db, user)))
    done = 0
    for match in sorted(mine, key=lambda m: -(m.confidence or 0)):
        if done >= limit or match.external_recording_id is None:
            break
        if db.scalar(select(WishlistItem.id).where(WishlistItem.user_id == user.id,
                                                   WishlistItem.recording_id == match.external_recording_id)):  # fmt: skip
            continue
        item = wishlist.add(db, user, recording_id=match.external_recording_id, origin="reverse",
                            related_track_id=comp.original_track_id,
                            note=plain_text(f"Sonara Watch: a version of {comp.title}", 200))  # fmt: skip
        done += 1
        if not automatic or item.status == "added" or quota.problem(db):
            continue
        try:
            wishlist.acquire(db, user, item, automatic=True, origin={"watch_target_id": str(row.id)})
        except Exception as exc:  # the entry stays on the wishlist with the reason
            item.message = plain_text(exc, 500)
            logger.info("watch: automatic version acquisition refused: %s", exc)
    return done


__all__ = ["VERSION_TYPES", "check", "clean_filters", "prepare"]
