"""B3 (acquisition): completion previews (§51.21). A preview is a ``preview`` job: estimated in the background,
then ``ready`` with ``result`` (expected artists, releases and recordings, compatible recordings already owned,
missing, excluded, unverified, duplicates avoided, estimated local and cloud storage, acquisition and replication
bandwidth, estimated monthly cost — every estimate labelled estimated with Sonara Storage's cost notice —, quotas,
unavailable candidates, policies), waiting for a person to confirm it. Changing the collection's rules invalidates it.
Above ``confirm_over_requirements`` / ``confirm_over_gb`` completion needs a confirmed preview. Owns job kind
``preview``.

Sizes are estimates: acquisition sources don't say how big a file will be before it's downloaded, so a recording's
size is its length times the average bitrate of what Sonara acquired before (or of the library, or 160 kbps), and
costs come from the prices entered for the storage locations (``storage.jobs.migration.estimate_cost``; local disks
aren't priced). The rules a preview was made for are fingerprinted (``params.rules``); a confirmation of a preview
whose collection changed since is refused.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Text, and_, cast, distinct, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    Collection,
    CollectionJob,
    CollectionProfile,
    CollectionRequirement,
    MissingRecording,
    StorageLocation,
    Track,
    User,
)
from sonara.services.collections import access, jobs, limits
from sonara.services.collections.base import require_enabled, settings

DEFAULT_BYTES_PER_MS = 20.0  # 160 kbps
DEFAULT_LENGTH_MS = 240_000
MIN_SAMPLE = 5  # acquired files needed before their average bitrate is used
ITEMS = 50


def _fingerprint(db: Session, collection: Collection, params: dict[str, Any]) -> str:
    """The rules a preview was made for: the definition, profile, modes, which requirements are eligible, excluded
    or ignored, and the preview's own options."""
    states = {s: int(n) for s, n in db.execute(select(CollectionRequirement.state, func.count())
                                               .where(CollectionRequirement.collection_id == collection.id)
                                               .group_by(CollectionRequirement.state))}  # fmt: skip
    data = {"kind": collection.kind, "definition": collection.definition, "profile": str(collection.profile_id),
            "monitoring": collection.monitoring, "acquisition": collection.acquisition_mode, "states": states,
            "requirement_ids": params.get("requirement_ids"), "replication": params.get("include_replication")}  # fmt: skip
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def create(db: Session, user: User, collection: Collection, options: dict[str, Any]) -> CollectionJob:
    """``POST /collections/{id}/preview``: a preview job (deduplicated per collection and rules)."""
    require_enabled(db)
    if collection.state == "archived":
        raise Conflict(
            "Archived collections aren't completed. Restore it first.", details={"state": "archived"}
        )
    ids = options.get("requirement_ids")
    params: dict[str, Any] = {"requirement_ids": sorted(str(i) for i in ids) if ids else None,
                              "include_replication": bool(options.get("include_replication", True))}  # fmt: skip
    params["rules"] = _fingerprint(db, collection, params)
    job, _ = jobs.create(db, "preview", collection=collection, user=user, params=params,
                         job_key=f"preview:{collection.id}:{params['rules'][:16]}")  # fmt: skip
    return job


# --- the estimate ----------------------------------------------------------------------------------------------------


def bytes_per_ms(db: Session) -> tuple[float, str]:
    """Average bytes per millisecond of audio: of what Sonara acquired, else of the library, else 160 kbps."""
    for basis, condition in (
        ("acquired", AudioFile.source_key.is_not(None)),
        ("library", AudioFile.id.is_not(None)),
    ):
        size, length, n = db.execute(select(func.sum(AudioFile.size_bytes), func.sum(AudioFile.duration_ms),
                                            func.count()).where(AudioFile.status == "present", condition,
                                                                AudioFile.duration_ms > 0)).one()  # fmt: skip
        if n and n >= MIN_SAMPLE and length:
            return float(size) / float(length), basis
    return DEFAULT_BYTES_PER_MS, "default"


def estimated_bytes(
    db: Session, count: int, total_length_ms: int | None = None, unknown: int | None = None
) -> int:
    """Estimated size of ``count`` recordings (their known lengths, the rest at an average length)."""
    rate, _ = bytes_per_ms(db)
    if total_length_ms is None:
        return int(count * DEFAULT_LENGTH_MS * rate)
    return int((total_length_ms + (unknown or 0) * DEFAULT_LENGTH_MS) * rate)


def _requirements(collection: Collection, requirement_ids: list[str] | None) -> Any:
    clause = CollectionRequirement.collection_id == collection.id
    if requirement_ids:
        clause = and_(clause, CollectionRequirement.id.in_([uuid.UUID(r) for r in requirement_ids]))
    return clause


def _replication_targets(db: Session) -> list[StorageLocation]:
    """Locations ``on_import`` replication rules copy new audio to (if their conditions match)."""
    from sonara.services.storage import routing

    out: dict[uuid.UUID, StorageLocation] = {}
    for rule in routing.rules(db, "replicate", ("audio", "lossless"), schedule="on_import"):
        location = db.get(StorageLocation, rule.location_id)
        if location is not None and location.enabled:
            out[location.id] = location
    return list(out.values())


def _costs(db: Session, locations: list[StorageLocation], count: int, nbytes: int) -> dict[str, Any]:
    """Estimated one-time and monthly cost per priced location, summed per currency."""
    from sonara.services.storage.jobs import migration

    sizes = [max(1, nbytes // max(1, count))] * count if count else []
    per: list[dict[str, Any]] = []
    totals: dict[str, dict[str, float]] = {}
    unpriced: list[str] = []
    for location in locations:
        cost = migration.estimate_cost(db, location, sizes, {}, {}) if sizes else None
        if cost is None:
            unpriced.append(location.name)
            continue
        per.append({"location_id": str(location.id), "name": location.name, **cost})
        currency = str(cost.get("currency") or "")
        bucket = totals.setdefault(currency, {"one_time": 0.0, "storage_per_month": 0.0})
        bucket["one_time"] += float(cost.get("one_time") or 0)
        bucket["storage_per_month"] += float(cost.get("storage_per_month") or 0)
    return {"estimated": True, "notice": migration.COST_NOTICE, "locations": per,
            "totals": [{"currency": c or None, "one_time": round(v["one_time"], 4),
                        "storage_per_month": round(v["storage_per_month"], 4)} for c, v in totals.items()],
            "not_priced": unpriced}  # fmt: skip


def _quotas(db: Session, collection: Collection, requester: User | None, missing: int, nbytes: int
            ) -> list[dict[str, Any]]:  # fmt: skip
    """The limits that apply, what they allow and whether one would hold the completion back."""
    cfg = settings(db)
    out: list[dict[str, Any]] = []
    counts = limits.automatic_counts(db, user_id=requester.id if requester else None)
    for key, used, maximum, label in (
        ("server_day", counts["server_day"], cfg.max_auto_acquisitions_per_day, "Automatic acquisitions today, server"),
        ("server_week", counts["server_week"], cfg.max_auto_acquisitions_per_week, "Automatic acquisitions this week, server"),
        ("user_day", counts.get("user_day"), cfg.max_auto_acquisitions_per_user_day, "Automatic acquisitions today, owner"),
        ("user_week", counts.get("user_week"), cfg.max_auto_acquisitions_per_user_week,
         "Automatic acquisitions this week, owner"),
    ):  # fmt: skip
        if used is None:
            continue
        out.append({"key": key, "label": label, "value": used, "maximum": maximum, "unit": "acquisitions",
                    "applies_to": "automatic", "blocks": used + missing > maximum})  # fmt: skip
    if cfg.max_storage_gb > 0:
        used_bytes = limits.collection_bytes(db)
        out.append({"key": "storage_gb", "label": "Storage Collections may use", "value": used_bytes,
                    "maximum": cfg.max_storage_gb * limits.GB, "unit": "bytes", "applies_to": "automatic",
                    "blocks": used_bytes + nbytes > cfg.max_storage_gb * limits.GB})  # fmt: skip
    root = limits.destination(db)
    free = limits.free_space(db, root)
    if root is not None and free is not None:
        from sonara.services.storage import media as storage_media

        remote = storage_media.is_remote_root(root)
        floor = (cfg.min_cloud_free_gb if remote else cfg.min_free_space_gb) * limits.GB
        out.append({"key": "cloud_free_space" if remote else "free_space",
                    "label": "Room left in the remote library" if remote else "Free disk space for acquisitions",
                    "value": free, "maximum": None, "minimum": floor, "unit": "bytes", "applies_to": "all",
                    "blocks": free - nbytes < floor})  # fmt: skip
    stored = limits.storage_room(db, collection_id=collection.id)
    if stored is not None and stored.reason in ("storage_budget", "discovery_quota"):
        out.append({"key": stored.reason, "label": stored.message, "value": None, "maximum": None, "unit": None,
                    "applies_to": "automatic", "blocks": True})  # fmt: skip
    return out


def estimate(db: Session, collection: Collection, params: dict[str, Any]) -> dict[str, Any]:
    """The preview's figures (see the module docstring); every size, bandwidth and cost is labelled estimated."""
    from sonara.services import acquisition
    from sonara.services.collections import acquire
    from sonara.services.collections import missing as missing_service
    from sonara.services.storage import background
    from sonara.services.storage import media as storage_media

    cfg = settings(db)
    clause = _requirements(collection, params.get("requirement_ids"))
    req = CollectionRequirement
    by: dict[tuple[str, str], int] = {(s, sat): int(n) for s, sat, n in db.execute(
        select(req.state, req.satisfaction, func.count()).where(clause).group_by(req.state, req.satisfaction))}  # fmt: skip
    eligible = sum(n for (s, _), n in by.items() if s == "eligible")
    existing = sum(
        n for (s, sat), n in by.items() if s == "eligible" and sat in ("owned", "owned_quality_fail")
    )
    quality_fail = by.get(("eligible", "owned_quality_fail"), 0)
    unverified = by.get(("eligible", "unverified"), 0)
    missing = by.get(("eligible", "missing"), 0)
    excluded = sum(n for (s, _), n in by.items() if s != "eligible")
    eligible_clause = and_(clause, req.state == "eligible")
    artists, releases = db.execute(select(
        func.count(distinct(func.coalesce(cast(req.artist_id, Text), func.lower(req.artist_name)))),
        func.count(distinct(func.coalesce(cast(req.edition_id, Text), func.lower(req.release_title)))))
        .where(eligible_clause)).one()  # fmt: skip
    wanted = and_(eligible_clause, req.satisfaction == "missing", req.kind != "video")
    identities = int(db.scalar(select(func.count(distinct(req.identity_key))).where(wanted)) or 0)
    m = MissingRecording
    joined = select(m.id, m.status, m.isrc, m.musicbrainz_recording_id, m.length_ms, m.title, m.artist_name).join(
        req, or_(req.missing_recording_id == m.id, req.identity_key == m.identity_key)).where(wanted).distinct()  # fmt: skip
    rows = db.execute(joined).all()
    on_its_way = {r.id for r in rows if r.status in missing_service.ON_ITS_WAY}
    owned_ids = _owned_already(db, rows)
    unavailable = [r for r in rows if r.status in ("unavailable", "temporarily_unavailable")]
    ignored = {r.id for r in rows if r.status in ("ignored", "excluded")}
    known = {r.id: r for r in rows}
    to_acquire = max(0, identities - len(on_its_way) - len(owned_ids) - len(ignored))
    lengths = db.execute(select(func.coalesce(func.sum(req.length_ms), 0), func.count().filter(req.length_ms.is_(None)))
                         .where(wanted)).one()  # fmt: skip
    rate, basis = bytes_per_ms(db)
    per_requirement = (
        (int(lengths[0] or 0) + int(lengths[1] or 0) * DEFAULT_LENGTH_MS) * rate / max(1, missing)
    )
    nbytes = int(per_requirement * to_acquire)
    root = limits.destination(db)
    remote = root is not None and storage_media.is_remote_root(root)
    targets = _replication_targets(db) if params.get("include_replication", True) else []
    destinations: list[StorageLocation] = []
    if remote and root is not None:
        destinations.append(storage_media.root_location(db, root))
    destinations += [t for t in targets if t.id not in {d.id for d in destinations}]
    replication_bytes = nbytes * len(targets)
    mbps = cfg.max_download_mbps
    requester = acquire.requester_of(db, collection)
    mode, source = acquire.effective_mode(db, collection)
    profile = db.get(CollectionProfile, collection.profile_id) if collection.profile_id else None
    acq = acquisition.settings(db)
    items = db.execute(select(req.id, req.title, req.artist_name, req.release_title, req.length_ms,
                              req.missing_recording_id).where(wanted).order_by(req.sort_key, req.id).limit(ITEMS)).all()  # fmt: skip
    return {
        "estimated": True,
        "expected": {"artists": int(artists or 0), "releases": int(releases or 0), "recordings": eligible},
        "existing": existing, "quality_upgrades": quality_fail, "missing": missing, "excluded": excluded,
        "unverified": unverified,
        "duplicates_avoided": {"total": (missing - identities) + len(on_its_way) + len(owned_ids),
                               "same_recording": max(0, missing - identities), "already_requested": len(on_its_way),
                               "already_owned": len(owned_ids)},
        "to_acquire": to_acquire, "ignored": len(ignored),
        "storage": {"estimated": True, "basis": basis, "bytes_per_recording": int(per_requirement),
                    "local_bytes": 0 if remote else nbytes, "cloud_bytes": (nbytes if remote else 0) + replication_bytes,
                    "acquisition_bytes": nbytes, "replication_bytes": replication_bytes,
                    "replication_locations": [{"id": str(t.id), "name": t.name} for t in targets],
                    "acquisition_seconds": int(nbytes * 8 / (mbps * 1_000_000)) + 1 if mbps and nbytes else None,
                    "replication_seconds": background.duration_s(db, "replication", replication_bytes)
                    if replication_bytes else None},
        "cost": _costs(db, destinations, to_acquire, nbytes),
        "quotas": _quotas(db, collection, requester, to_acquire, nbytes),
        "unavailable": {"count": len(unavailable), "items": [
            {"id": str(r.id), "title": r.title, "artist": r.artist_name, "status": r.status} for r in unavailable[:20]]},
        "policies": {"mode": mode, "source": source, "collection_mode": collection.acquisition_mode,
                     "monitoring": collection.monitoring, "profile": profile.name if profile else None,
                     "auto_acquire_enabled": cfg.auto_acquire_enabled,
                     "requester_can_request": bool(requester and requester.has_permission("acquisition.request")),
                     "require_approval": acq.require_approval, "authorized_sources_only": True,
                     "quality_known_before_download": False},
        "needs_confirmation": missing > cfg.confirm_over_requirements or nbytes > cfg.confirm_over_gb * limits.GB,
        "thresholds": {"confirm_over_requirements": cfg.confirm_over_requirements,
                       "confirm_over_gb": cfg.confirm_over_gb},
        "missing_items": [{"requirement_id": str(i.id), "title": i.title, "artist": i.artist_name,
                           "release": i.release_title, "length_ms": i.length_ms,
                           "status": known[i.missing_recording_id].status
                           if i.missing_recording_id in known else "missing"} for i in items],
        "computed_at": utcnow().isoformat(),
    }  # fmt: skip


def _owned_already(db: Session, rows: Sequence[Any]) -> set[uuid.UUID]:
    """Of these missing recordings, the ones an owned track already is by its identifiers (a completion resolves them
    instead of downloading them again)."""
    isrcs = {r.isrc: r.id for r in rows if r.isrc and r.status != "completed"}
    mbids = {
        r.musicbrainz_recording_id: r.id
        for r in rows
        if r.musicbrainz_recording_id and r.status != "completed"
    }
    out: set[uuid.UUID] = set()
    if isrcs:
        out |= {
            isrcs[i] for i in db.scalars(select(Track.isrc).where(Track.isrc.in_(list(isrcs)))) if i in isrcs
        }
    if mbids:
        out |= {mbids[i] for i in db.scalars(select(Track.musicbrainz_recording_id).where(
            Track.musicbrainz_recording_id.in_(list(mbids)))) if i in mbids}  # fmt: skip
    return out


@jobs.handler("preview")
def _preview_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    collection = db.get(Collection, job.collection_id) if job.collection_id else None
    if collection is None:
        return {"skipped": "gone"}
    result = estimate(db, collection, job.params or {})
    job.state = "ready"
    return result


# --- confirming --------------------------------------------------------------------------------------------------------


def _confirm(db: Session, user: User, collection: Collection, job: CollectionJob) -> None:
    now = utcnow()
    if job.state != "ready" or (job.expires_at is not None and job.expires_at < now):
        raise Conflict("This preview has expired or was already used. Preview it again.",
                       details={"reason": "preview_expired", "state": job.state})  # fmt: skip
    if _fingerprint(db, collection, job.params or {}) != (job.params or {}).get("rules"):
        job.state, job.finished_at, job.error = "cancelled", now, "The collection changed after this preview."
        db.flush()
        raise Conflict("The collection's rules changed after this preview. Preview it again.",
                       details={"reason": "preview_stale"})  # fmt: skip
    job.state, job.finished_at = "completed", now
    job.result = {**(job.result or {}), "confirmed_at": now.isoformat(), "confirmed_by": str(user.id)}
    db.flush()


def confirmed_for(
    db: Session, user: User, collection: Collection, preview_job_id: uuid.UUID
) -> CollectionJob:
    """The confirmed preview a completion may use (a ``ready`` one is confirmed now); 409 when it can't be."""
    job = db.get(CollectionJob, preview_job_id)
    if job is None or job.kind != "preview" or job.collection_id != collection.id:
        raise NotFound("Preview not found.")
    if job.state == "ready":
        _confirm(db, user, collection, job)
    elif not (job.state == "completed" and (job.result or {}).get("confirmed_at")):
        raise Conflict("This preview isn't ready to confirm.", details={"reason": "preview_not_ready",
                                                                         "state": job.state})  # fmt: skip
    if (job.result or {}).get("complete_job_id"):
        raise Conflict("This preview was already used.", details={"reason": "preview_used"})
    return job


def mark_used(db: Session, preview_job_id: uuid.UUID, complete_job_id: uuid.UUID) -> None:
    job = db.get(CollectionJob, preview_job_id)
    if job is not None:
        job.result = {**(job.result or {}), "complete_job_id": str(complete_job_id)}
        db.flush()


def confirm(db: Session, user: User, job: CollectionJob) -> CollectionJob:
    """``POST /collection-jobs/{id}/confirm``: confirm a ``ready`` preview; starts the completion (``acquire``)."""
    from sonara.services.collections import acquire

    if job.kind != "preview" or job.collection_id is None:
        raise Conflict("Only completion previews are confirmed.", details={"kind": job.kind})
    collection, _ = access.get_collection(db, user, job.collection_id, "manage")
    return acquire.complete(db, user, collection, preview_job_id=job.id)
