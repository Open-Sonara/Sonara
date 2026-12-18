"""QS: storage optimization (§52.26): a report of estimated savings (labelled estimated; Storage's estimates and
``collections/preview`` costs) and actions only through existing safe paths (variant generation, replication rules),
never deleting originals.

Job kind registered here: ``optimize_preview`` (a report computed in the background; state ``ready``).

What the report finds (:data:`KINDS`), each with a count, the bytes involved and, only where removing them loses
nothing, the estimated savings:

* ``obsolete_variants``: stored streaming variants nothing sends any more: outdated ones, failed regenerations that
  left bytes behind, variants of profiles that were switched off or removed, and variants of retired assets (except
  while a promotion's refresh still keeps them for streams in progress). Action ``remove_obsolete_variants``.
* ``oversized_variants``: variants exceeding the quality target they serve: a lossy source at or below the profile's
  bitrate gets nothing smaller from it (``storage.variants.worth_making``). Action ``remove_oversized_variants``.
* ``duplicate_encodings``: open duplicate groups of identical files or re-encodes; resolved in the Duplicates view
  (its merge keeps a backup that can be put back), never here.
* ``suspected_lossy_sources``: lossless files Quality's analysis suspects of lossy origin. A large file is never
  assumed unnecessary: no savings are counted and nothing is suggested for deletion.
* ``redundant_copies``: files with copies on more than one remote location (backups of replaced assets and protected
  copies left out), with the estimated monthly cost of the extra copies from the locations' prices; changed through
  Storage's replication rules.
* ``archival``: files nobody played for :data:`ARCHIVE_AFTER_DAYS` days, when a cold or archive location exists;
  moved by a Storage tiering rule (a move, not a saving).
* ``temporary_files``: the transcoding cache, trimmed to its limit automatically (nothing to do).

Actions are previews first (:func:`preview`: an ``optimize_preview`` job ``ready`` with what would be removed, for
:data:`~sonara.services.quality.jobs.PREVIEW_TTL`); confirming one (``POST /quality/jobs/{id}/confirm``, the
:func:`_confirm` confirmer: ``quality.manage`` and ``storage.manage``) runs it as a second ``optimize_preview`` job
(``params.confirmed``), which checks every variant again and deletes it with ``storage.variants.delete_variant``
(its local file, its copies' objects, only ever variant objects, and its row). An original is never touched.
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, AudioVariant, MediaAssetLocation, QualityJob, StorageLocation
from sonara.models.quality import JOB_ACTIVE
from sonara.services.quality import jobs

if TYPE_CHECKING:
    from sonara.models import User

logger = logging.getLogger("sonara.quality.optimize")

KIND = "optimize_preview"
KINDS = ("obsolete_variants", "oversized_variants", "duplicate_encodings", "suspected_lossy_sources",
         "redundant_copies", "archival", "temporary_files")  # fmt: skip
# action -> the report item it works on
ACTIONS = {"remove_obsolete_variants": "obsolete_variants", "remove_oversized_variants": "oversized_variants"}
NOTICE = ("Estimates from the library's records and Sonara Storage's prices; real savings can differ. Originals are "
          "never deleted here.")  # fmt: skip
ARCHIVE_AFTER_DAYS = 365
PREVIEW_LIMIT = 5000
ESTIMATE_TTL_S = 900
_ESTIMATE_KEY = "sonara:quality:optimize:estimate"
_LABELS = {
    "obsolete_variants": "Obsolete streaming variants",
    "oversized_variants": "Variants larger than their quality target needs",
    "duplicate_encodings": "Duplicated encodings",
    "suspected_lossy_sources": "Lossless files suspected of lossy origin",
    "redundant_copies": "Redundant cloud copies",
    "archival": "Files that could move to archive storage",
    "temporary_files": "Temporary files",
}


def job_key(action: str, user_id: uuid.UUID) -> str:
    """``quality:optimize:<action>:<user_id>``."""
    return f"quality:optimize:{action}:{user_id}"


def _filters(filters: dict[str, Any] | None) -> set[str]:
    """Which report items to compute (``{"kinds": [...]}``; all by default)."""
    raw = dict(filters or {})
    unknown = set(raw) - {"kinds"}
    if unknown:
        raise ValidationFailed({"filters": [f"unknown filters: {', '.join(sorted(unknown))}"]})
    kinds = raw.get("kinds")
    if kinds is None:
        return set(KINDS)
    if not isinstance(kinds, list) or not all(isinstance(k, str) and k in KINDS for k in kinds):
        raise ValidationFailed({"filters.kinds": [f"must list items of {', '.join(KINDS)}"]})
    return set(kinds)


# --- streaming variants ---------------------------------------------------------------------------------------------


def _kept_by_refresh(db: Session) -> set[uuid.UUID]:
    """Assets whose variants an active promotion refresh still keeps (its previous and its new asset)."""
    from sonara.services.quality.variants import KIND as REFRESH

    out: set[uuid.UUID] = set()
    for params in db.scalars(select(QualityJob.params).where(QualityJob.kind == REFRESH,
                                                             QualityJob.state.in_(JOB_ACTIVE))):  # fmt: skip
        for key in ("old_audio_file_id", "new_audio_file_id"):
            with contextlib.suppress(ValueError, TypeError):
                out.add(uuid.UUID(str((params or {}).get(key))))
    return out


def _variant_bytes(db: Session, variant_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
    """(stored copies, bytes) of the variants' copies on storage locations."""
    out: dict[uuid.UUID, tuple[int, int]] = {}
    for start in range(0, len(variant_ids), 1000):
        chunk = variant_ids[start : start + 1000]
        for asset_id, n, size in db.execute(
            select(MediaAssetLocation.asset_id, func.count(), func.coalesce(func.sum(MediaAssetLocation.size_bytes), 0))
            .where(MediaAssetLocation.asset_type == "variant", MediaAssetLocation.state == "present",
                   MediaAssetLocation.asset_id.in_(chunk))
            .group_by(MediaAssetLocation.asset_id)
        ):  # fmt: skip
            out[asset_id] = (int(n or 0), int(size or 0))
    return out


def _classified(db: Session) -> Iterator[tuple[str, AudioVariant, int]]:
    """``(kind, variant, bytes)`` for every obsolete or oversized variant that still holds bytes."""
    from sonara.services.storage import variants as stored

    current = stored.settings(db)
    enabled = {p.key: p for p in current.variant_profiles if p.enabled}
    keys = {k: stored.encoding_key(p) for k, p in enabled.items()}
    kept = _kept_by_refresh(db)
    rows = db.execute(select(AudioVariant, AudioFile).join(AudioFile, AudioFile.id == AudioVariant.audio_file_id)
                      .where(AudioVariant.state.in_(("present", "outdated", "failed")))
                      .order_by(AudioVariant.id)).all()  # fmt: skip
    copies = _variant_bytes(db, [v.id for v, _a in rows])
    for variant, audio in rows:
        nbytes = (int(variant.size_bytes or 0) if variant.local_path else 0) + copies.get(variant.id, (0, 0))[
            1
        ]
        if nbytes <= 0 or audio.id in kept:
            continue
        p = enabled.get(variant.profile_key)
        is_current = (
            p is not None and variant.state == "present" and variant.encoding_key == keys[p.key]
            and stored.is_current(variant, audio, p)
        )  # fmt: skip
        if audio.status == "retired" or not is_current:
            yield "obsolete_variants", variant, nbytes
        elif p is not None and not stored.worth_making(audio, p):
            yield "oversized_variants", variant, nbytes


def _still_removable(db: Session, kind: str, variant: AudioVariant) -> bool:
    """Checked again just before a confirmed removal (a variant regenerated meanwhile is kept)."""
    from sonara.services.storage import variants as stored

    audio = db.get(AudioFile, variant.audio_file_id)
    if audio is None or audio.id in _kept_by_refresh(db):
        return False
    p = stored.profile(db, variant.profile_key)
    current = stored.is_current(variant, audio, p)
    if kind == "obsolete_variants":
        return variant.state in ("present", "outdated", "failed") and (
            audio.status == "retired" or not current
        )
    return current and p is not None and not stored.worth_making(audio, p)


# --- the other items ------------------------------------------------------------------------------------------------


def _duplicates(db: Session) -> dict[str, Any]:
    """Open groups of identical files or re-encodes: what all but the largest member's file take."""
    from sonara.models import DuplicateGroup, DuplicateMember, Track

    rows = db.execute(
        select(DuplicateGroup.id, func.coalesce(AudioFile.size_bytes, 0))
        .join(DuplicateMember, DuplicateMember.group_id == DuplicateGroup.id)
        .join(Track, Track.id == DuplicateMember.track_id)
        .join(AudioFile, AudioFile.id == Track.primary_audio_file_id)
        .where(DuplicateGroup.status == "open", DuplicateGroup.duplicate_class.in_(("identical_files", "re_encode")),
               AudioFile.status == "present")
    ).all()  # fmt: skip
    groups: dict[uuid.UUID, list[int]] = {}
    for group_id, size in rows:
        groups.setdefault(group_id, []).append(int(size or 0))
    savings = sum(sum(sizes) - max(sizes) for sizes in groups.values() if len(sizes) > 1)
    count = sum(len(sizes) - 1 for sizes in groups.values() if len(sizes) > 1)
    return {"count": count, "bytes": savings, "savings_bytes": savings, "groups": len(groups)}


def _suspected(db: Session) -> dict[str, Any]:
    from sonara.models import AudioAnalysisResult

    verdict = func.coalesce(AudioAnalysisResult.authenticity_override, AudioAnalysisResult.authenticity)
    n, size = db.execute(
        select(func.count(), func.coalesce(func.sum(AudioFile.size_bytes), 0))
        .select_from(AudioFile)
        .join(AudioAnalysisResult, AudioAnalysisResult.audio_file_id == AudioFile.id)
        .where(AudioFile.status == "present", AudioFile.lossless.is_(True),
               verdict.in_(("possible_lossy_origin", "likely_lossy_origin")))
    ).one()  # fmt: skip
    return {"count": int(n or 0), "bytes": int(size or 0), "savings_bytes": None}


def _remote_locations(db: Session) -> dict[uuid.UUID, StorageLocation]:
    from sonara.services.storage import media

    return {loc.id: loc for loc in db.scalars(select(StorageLocation).where(StorageLocation.enabled.is_(True)))
            if not media._is_local(db, loc)}  # fmt: skip


def _redundant(db: Session, user: User | None) -> dict[str, Any]:
    """Files with copies on more than one remote location (backups and protected copies left out): the extra
    copies' bytes and, per priced location, what storing them costs a month (estimated)."""
    remote = _remote_locations(db)
    if not remote:
        return {"count": 0, "bytes": 0, "savings_bytes": None, "available": False,
                "unavailable_reason": "No remote storage location is set up."}  # fmt: skip
    rows = db.execute(
        select(MediaAssetLocation.asset_id, MediaAssetLocation.location_id, MediaAssetLocation.size_bytes)
        .where(MediaAssetLocation.asset_type == "audio", MediaAssetLocation.state == "present",
               MediaAssetLocation.role.in_(("secondary", "replica")), MediaAssetLocation.protected.is_(False),
               MediaAssetLocation.location_id.in_(list(remote)))
        .order_by(MediaAssetLocation.asset_id, MediaAssetLocation.location_id)
    ).all()  # fmt: skip
    by_asset: dict[uuid.UUID, list[tuple[uuid.UUID, int]]] = {}
    for asset_id, location_id, size in rows:
        by_asset.setdefault(asset_id, []).append((location_id, int(size or 0)))
    extra: dict[uuid.UUID, list[int]] = {}
    for copies in by_asset.values():
        if len(copies) < 2:
            continue
        # the copy on the highest-priority location stays; the others are the redundant ones
        ordered = sorted(copies, key=lambda c: (remote[c[0]].priority, remote[c[0]].name))
        for location_id, size in ordered[1:]:
            extra.setdefault(location_id, []).append(size)
    nbytes = sum(sum(v) for v in extra.values())
    out: dict[str, Any] = {
        "count": sum(len(v) for v in extra.values()),
        "bytes": nbytes,
        "savings_bytes": nbytes,
    }
    if (user is None or user.has_permission("storage.manage")) and extra:
        out["costs"] = _monthly_costs(db, {remote[k]: v for k, v in extra.items()})
    return out


def _monthly_costs(db: Session, sizes: dict[StorageLocation, list[int]]) -> dict[str, Any]:
    """What keeping these copies costs per month on each priced location (``migration.estimate_cost``'s
    ``storage_per_month``), summed per currency, like Collections' previews."""
    from sonara.services.storage.jobs import migration

    per: list[dict[str, Any]] = []
    totals: dict[str, float] = {}
    unpriced: list[str] = []
    for location, values in sizes.items():
        cost = migration.estimate_cost(db, location, values, {}, {})
        if cost is None:
            unpriced.append(location.name)
            continue
        monthly = float(cost.get("storage_per_month") or 0)
        currency = str(cost.get("currency") or "")
        per.append({"location_id": str(location.id), "name": location.name, "currency": currency or None,
                    "storage_per_month": round(monthly, 4)})  # fmt: skip
        totals[currency] = totals.get(currency, 0.0) + monthly
    return {"estimated": True, "notice": migration.COST_NOTICE, "locations": per,
            "totals": [{"currency": c or None, "storage_per_month": round(v, 4)} for c, v in totals.items()],
            "not_priced": unpriced}  # fmt: skip


def _archival(db: Session) -> dict[str, Any]:
    from sonara.models import UserTrackStatistics

    if db.scalar(select(func.count()).select_from(StorageLocation).where(
            StorageLocation.enabled.is_(True), StorageLocation.tier.in_(("cold", "archive")))) == 0:  # fmt: skip
        return {"count": 0, "bytes": 0, "savings_bytes": None, "available": False,
                "unavailable_reason": "No cold or archive storage location is set up."}  # fmt: skip
    cutoff = utcnow() - timedelta(days=ARCHIVE_AFTER_DAYS)
    played = select(UserTrackStatistics.track_id).where(UserTrackStatistics.last_played_at >= cutoff)
    archived = select(MediaAssetLocation.asset_id).where(MediaAssetLocation.asset_type == "audio",
                                                         MediaAssetLocation.state.in_(("archived", "restoring")))  # fmt: skip
    n, size = db.execute(
        select(func.count(), func.coalesce(func.sum(AudioFile.size_bytes), 0)).where(
            AudioFile.status == "present", AudioFile.track_id.is_not(None), AudioFile.created_at < cutoff,
            AudioFile.track_id.not_in(played), AudioFile.id.not_in(archived))
    ).one()  # fmt: skip
    return {"count": int(n or 0), "bytes": int(size or 0), "savings_bytes": None}


def _temporary() -> dict[str, Any]:
    from sonara.services.library import transcode

    files, size = transcode.cache_usage()
    return {"count": files, "bytes": size, "savings_bytes": None}


# --- the report -----------------------------------------------------------------------------------------------------


def _item(kind: str, values: dict[str, Any], action: dict[str, Any] | None) -> dict[str, Any]:
    out = {"kind": kind, "label": _LABELS[kind], "count": 0, "bytes": 0, "savings_bytes": None, "available": True,
           "unavailable_reason": None, "action": action}  # fmt: skip
    out.update(values)
    if not out["count"]:
        out["action"] = None if action is None or action.get("type") == "preview" else action
    return out


def _variant_items(db: Session) -> dict[str, dict[str, Any]]:
    totals = {k: {"count": 0, "bytes": 0} for k in ("obsolete_variants", "oversized_variants")}
    for kind, _variant, nbytes in _classified(db):
        totals[kind]["count"] += 1
        totals[kind]["bytes"] += nbytes
    return {k: {**v, "savings_bytes": v["bytes"]} for k, v in totals.items()}


def report(db: Session, user: User | None, *, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """``{"estimated": true, "savings_bytes", "items": [{"kind", "label", "bytes", "count", "action"}], …}``. ``user``
    None: for the server itself (a system workflow)."""
    wanted = _filters(filters)
    items: list[dict[str, Any]] = []
    if wanted & {"obsolete_variants", "oversized_variants"}:
        variants = _variant_items(db)
        for kind, action in (("obsolete_variants", "remove_obsolete_variants"),
                             ("oversized_variants", "remove_oversized_variants")):  # fmt: skip
            if kind in wanted:
                items.append(_item(kind, variants[kind], {"type": "preview", "action": action}))
    if "duplicate_encodings" in wanted:
        items.append(
            _item("duplicate_encodings", _duplicates(db), {"type": "link", "href": "/library/duplicates"})
        )
    if "suspected_lossy_sources" in wanted:
        items.append(_item("suspected_lossy_sources", _suspected(db),
                           {"type": "link", "href": "/quality/suspected-transcodes"}))  # fmt: skip
    if "redundant_copies" in wanted:
        items.append(_item("redundant_copies", _redundant(db, user),
                           {"type": "link", "href": "/settings/storage/rules"}))  # fmt: skip
    if "archival" in wanted:
        items.append(_item("archival", _archival(db), {"type": "link", "href": "/settings/storage/rules"}))
    if "temporary_files" in wanted:
        items.append(_item("temporary_files", _temporary(), None))
    savings = sum(int(i["savings_bytes"] or 0) for i in items if i["available"])
    if wanted == set(KINDS):
        _cache_estimate(savings)
    return {"estimated": True, "notice": NOTICE, "savings_bytes": savings, "items": items,
            "computed_at": utcnow().isoformat()}  # fmt: skip


def _cache_estimate(value: int) -> None:
    from sonara.core.redis import get_redis

    with contextlib.suppress(Exception):
        get_redis().set(_ESTIMATE_KEY, json.dumps(int(value)), ex=ESTIMATE_TTL_S)


def estimate(db: Session) -> int | None:
    """Estimated savings in bytes for the overview metric (None: not computed yet)."""
    from sonara.core.redis import get_redis

    try:
        raw = get_redis().get(_ESTIMATE_KEY)
    except Exception:
        raw = None
    if raw is not None:
        with contextlib.suppress(ValueError, TypeError):
            return int(json.loads(raw))
    try:
        variants = _variant_items(db)
        value = sum(int(v["savings_bytes"] or 0) for v in variants.values())
        value += int(_duplicates(db)["savings_bytes"] or 0)
        remote = _remote_locations(db)
        if remote:
            value += _redundant_bytes(db, remote)
    except Exception:
        logger.info("storage optimization estimate not computed", exc_info=True)
        return None
    _cache_estimate(value)
    return value


def _redundant_bytes(db: Session, remote: dict[uuid.UUID, StorageLocation]) -> int:
    copies = (
        select(MediaAssetLocation.asset_id, func.count().label("n"),
               func.coalesce(func.sum(MediaAssetLocation.size_bytes), 0).label("total"),
               func.coalesce(func.max(MediaAssetLocation.size_bytes), 0).label("largest"))
        .where(MediaAssetLocation.asset_type == "audio", MediaAssetLocation.state == "present",
               MediaAssetLocation.role.in_(("secondary", "replica")), MediaAssetLocation.protected.is_(False),
               MediaAssetLocation.location_id.in_(list(remote)))
        .group_by(MediaAssetLocation.asset_id)
        .subquery()
    )  # fmt: skip
    value = db.scalar(
        select(func.coalesce(func.sum(copies.c.total - copies.c.largest), 0)).where(copies.c.n > 1)
    )
    return int(value or 0)


# --- previews and confirmed runs ------------------------------------------------------------------------------------


def preview(db: Session, user: User, *, action: str, filters: dict[str, Any] | None = None) -> QualityJob:
    """An ``optimize_preview`` job for one action of the report (state ``ready`` with what would change)."""
    if action not in ACTIONS:
        raise ValidationFailed({"action": [f"must be one of {', '.join(ACTIONS)}"]})
    if filters:
        raise ValidationFailed({"filters": ["this action takes no filters"]})
    if not user.has_permission("storage.manage"):
        raise Forbidden("Removing stored streaming variants needs storage management.",
                        details={"missing": ["storage.manage"]})  # fmt: skip
    job, _created = jobs.create(
        db, KIND, user=user, params={"action": action}, job_key=job_key(action, user.id)
    )
    return job


@jobs.handler(KIND)
def _run(db: Session, job: QualityJob) -> dict[str, Any]:
    params = job.params or {}
    action = str(params.get("action") or "")
    kind = ACTIONS.get(action)
    if kind is None:
        raise ValidationFailed({"action": ["unknown optimization action"]})
    if params.get("confirmed"):
        return _apply(db, job, kind)
    chosen: list[str] = []
    count = nbytes = 0
    for item_kind, variant, size in _classified(db):
        if item_kind != kind:
            continue
        count += 1
        nbytes += size
        if len(chosen) < PREVIEW_LIMIT:
            chosen.append(str(variant.id))
    job.state = "ready"
    return {"action": action, "kind": kind, "estimated": True, "count": count, "bytes": nbytes,
            "variant_ids": chosen, "more": count > len(chosen), "notice": NOTICE}  # fmt: skip


def _apply(db: Session, job: QualityJob, kind: str) -> dict[str, Any]:
    from sonara.services.storage import variants as stored

    removed = kept = freed = 0
    ids = [uuid.UUID(str(i)) for i in (job.params or {}).get("variant_ids") or []]
    for n, variant_id in enumerate(ids):
        if n and n % 50 == 0:
            jobs.set_progress(db, job, n / len(ids))
            if not jobs.heartbeat(db, job):
                break
        variant = db.get(AudioVariant, variant_id)
        if variant is None or not _still_removable(db, kind, variant):
            kept += 1
            continue
        copies = _variant_bytes(db, [variant.id]).get(variant.id, (0, 0))[1]
        size = (int(variant.size_bytes or 0) if variant.local_path else 0) + copies
        stored.delete_variant(db, variant)
        db.flush()
        removed += 1
        freed += size
    _cache_estimate_clear()
    return {"removed": removed, "kept": kept, "freed_bytes": freed}


def _cache_estimate_clear() -> None:
    from sonara.core.redis import get_redis

    with contextlib.suppress(Exception):
        get_redis().delete(_ESTIMATE_KEY)


@jobs.confirmer(KIND)
def _confirm(db: Session, user: User, job: QualityJob) -> QualityJob:
    """Run a ready preview: a second ``optimize_preview`` job with ``params.confirmed`` (same key, so one run per
    action and person at a time) works through the preview's variants, checking each again."""
    missing = [p for p in ("quality.manage", "storage.manage") if not user.has_permission(p)]
    if missing:
        raise Forbidden("You do not have permission to do that.", details={"missing": missing})
    params = job.params or {}
    if params.get("confirmed"):
        raise ValidationFailed({"job": ["this job is already a confirmed run"]})
    result = job.result or {}
    job.state, job.finished_at = "completed", utcnow()
    db.flush()
    run, _created = jobs.create(db, KIND, user=user, job_key=job_key(str(params.get("action")), user.id),
                                params={"action": params.get("action"), "confirmed": True, "preview_id": str(job.id),
                                        "variant_ids": list(result.get("variant_ids") or [])})  # fmt: skip
    job.result = {**result, "confirmed_job_id": str(run.id)}
    return run


__all__ = ["ACTIONS", "KINDS", "NOTICE", "estimate", "job_key", "preview", "report"]
