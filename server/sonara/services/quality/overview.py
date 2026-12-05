"""QX: the Quality center overview (§52.30): the eleven metrics, each read from its owner's data, and the filters.
A metric whose owner isn't built yet says so (``{"available": false}``) rather than showing zero.

Every metric is a count over the recordings (tracks) the person can see: content restrictions apply because every
query reads ``tracks`` (``services/restrictions.py`` adds its criteria to them). The sources:

* ``analyzed`` / ``awaiting_analysis``: recordings whose playing asset has a current analysis (QA's
  ``audio_analysis_results``: status ok, this algorithm, the file's frozen ``media_version``) / has none yet, a stale
  one or a deferred one (the bytes weren't reachable). Failed analyses are neither (Audio Health lists them).
* ``preferred_compliance`` / ``acceptable_compliance`` / ``temporary_fallbacks``: QP's ``recording_quality_status``
  (compliance per recording, the ``temporary`` flag); ``total`` is the recordings governed by a profile.
* ``suspected_transcodes``: files whose current analysis (or a manager's override) says possible or likely lossy
  origin; a heuristic, so ``likely`` and ``possible`` are reported apart.
* ``integrity_failures``: files whose last verification failed (QA never records an outage as a failure).
* ``available_upgrades``: recordings QU flagged ``upgrade_available`` (a real candidate exists).
* ``active_upgrades``: QL's active ``upgrade`` jobs (yours, or every one with ``quality.manage``).
* ``backup_bytes``: QL's live backups of replaced audio (``audio_backups``), protected ones apart.
* ``estimated_savings_bytes``: QS's ``optimize.estimate`` (an estimate, never a promise; the whole library).

Read-only and cheap: a handful of aggregate queries, no file access, nothing queued.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from sonara.core.errors import ValidationFailed
from sonara.models import (
    AudioAnalysisResult,
    AudioBackup,
    AudioFile,
    Collection,
    CollectionRequirement,
    LibraryRoot,
    MediaAssetLocation,
    QualityJob,
    RecordingQualityStatus,
    StorageLocation,
    StorageProvider,
    Track,
    TrackArtist,
)
from sonara.models.quality import BACKUP_LIVE, JOB_ACTIVE, TIER_KINDS
from sonara.services.quality.base import NotSupported

if TYPE_CHECKING:
    from sonara.models import User

# §52.30's metrics, as keys of the overview's ``metrics`` object.
METRICS = (
    "analyzed",
    "awaiting_analysis",
    "preferred_compliance",
    "acceptable_compliance",
    "temporary_fallbacks",
    "suspected_transcodes",
    "integrity_failures",
    "available_upgrades",
    "active_upgrades",
    "backup_bytes",
    "estimated_savings_bytes",
)
# Filters (query parameters of GET /quality/overview).
FILTERS = ("library_root_id", "artist_id", "album_id", "collection_id", "codec", "tier_kind", "location_id")

# Which part of Quality each metric's data comes from (the ``feature`` an unavailable metric names).
SOURCES = {
    "analyzed": "analysis",
    "awaiting_analysis": "analysis",
    "preferred_compliance": "profiles",
    "acceptable_compliance": "profiles",
    "temporary_fallbacks": "profiles",
    "suspected_transcodes": "analysis",
    "integrity_failures": "integrity",
    "available_upgrades": "upgrades",
    "active_upgrades": "lifecycle",
    "backup_bytes": "backups",
    "estimated_savings_bytes": "optimization",
}
COMPLIANCE_KEYS = ("preferred", "acceptable", "temporary", "below_minimum", "not_assessable", "unavailable",
                   "no_profile")  # fmt: skip
MAX_OPTIONS = 200


def built(fn: Callable[..., Any]) -> bool:
    """Whether another area's function is built. Until its owner fills it, a stub's body does nothing but call
    ``base.not_built`` (so it raises ``NotSupported``); asking this costs nothing and runs nothing."""
    code = getattr(fn, "__code__", None)
    if code is None:
        return True
    names = set(code.co_names)
    return not (names and names <= {"not_built"})


def parts() -> dict[str, bool]:
    """Which parts of Quality the overview and the comparison read are built on this server (from the code, never
    from data): QA's analysis, integrity checks and spectrograms; QP's assessment (status rows, the evaluator); QU's
    candidates; QL's upgrade pipeline, backups and preferred asset; QS's storage estimate and asset streaming."""
    from sonara.services.quality import (
        analysis,
        assets,
        backups,
        candidates,
        integrity,
        optimize,
        playback,
        profiles,
        spectrogram,
        status,
        tiers,
        upgrade,
    )

    return {
        "analysis": built(analysis.record),
        "integrity": built(integrity.record),
        "spectrogram": built(spectrogram.request),
        "profiles": built(status.refresh),
        "evaluator": built(tiers.evaluate) and built(profiles.effective),
        "upgrades": built(candidates.record),
        "lifecycle": built(upgrade.start),
        "backups": built(backups.create),
        "preference": built(assets.set_preferred),
        "optimization": built(optimize.estimate),
        "streaming": built(playback.stream),
    }


def _unavailable(key: str, reason: str = "not_built") -> dict[str, Any]:
    out: dict[str, Any] = {"available": False, "value": None, "reason": reason, "feature": SOURCES[key]}
    if key == "estimated_savings_bytes":
        out["estimated"] = True
    return out


def _uuid(value: Any, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise ValidationFailed({name: ["not an id"]}) from exc


def clean_filters(db: Session, user: User, filters: dict[str, Any] | None) -> dict[str, Any]:
    """Validated filters (unknown keys and empty values dropped). A collection must be one the person can see (404
    otherwise); ``tier_kind`` must be a tier kind and needs quality profiles (501 until they're built)."""
    out: dict[str, Any] = {}
    for key, value in (filters or {}).items():
        if key not in FILTERS or value is None or value == "":
            continue
        if key == "codec":
            text = str(value).strip().lower()[:32]
            if text:
                out[key] = text
        elif key == "tier_kind":
            if value not in TIER_KINDS:
                raise ValidationFailed({"tier_kind": [f"one of {', '.join(TIER_KINDS)}"]})
            out[key] = value
        else:
            out[key] = _uuid(value, key)
    if "collection_id" in out:
        from sonara.services.collections.access import get_collection

        get_collection(db, user, out["collection_id"])
    if "tier_kind" in out and not parts()["profiles"]:
        raise NotSupported("Filtering by quality tier needs quality profiles, which aren't built on this server yet.",
                           details={"feature": "profiles", "filter": "tier_kind"})  # fmt: skip
    return out


def _at_location(audio: Any, location_id: uuid.UUID) -> Any:
    """An asset stored at a location: its library root's location, or a present copy there."""
    in_root = audio.library_root_id.in_(
        select(LibraryRoot.id).where(LibraryRoot.storage_location_id == location_id)
    )
    copy = exists().where(MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
                          MediaAssetLocation.location_id == location_id, MediaAssetLocation.state == "present")  # fmt: skip
    return or_(in_root, copy)


def conditions(filters: dict[str, Any], audio: Any, *, skip: tuple[str, ...] = ()) -> list[Any]:
    """WHERE conditions for a statement that reads ``Track`` and an audio file (``audio``: the track's playing asset
    for recording metrics, the file itself for file metrics)."""
    out: list[Any] = []
    f = {k: v for k, v in filters.items() if k not in skip}
    if "album_id" in f:
        out.append(Track.album_id == f["album_id"])
    if "artist_id" in f:
        out.append(exists().where(TrackArtist.track_id == Track.id, TrackArtist.artist_id == f["artist_id"]))
    if "collection_id" in f:
        out.append(Track.id.in_(select(CollectionRequirement.satisfied_track_id).where(
            CollectionRequirement.collection_id == f["collection_id"],
            CollectionRequirement.satisfied_track_id.isnot(None))))  # fmt: skip
    if "tier_kind" in f:
        status = aliased(RecordingQualityStatus)
        out.append(exists().where(status.track_id == Track.id, status.tier_kind == f["tier_kind"]))
    if "library_root_id" in f:
        out.append(audio.library_root_id == f["library_root_id"])
    if "codec" in f:
        out.append(audio.codec == f["codec"])
    if "location_id" in f:
        out.append(_at_location(audio, f["location_id"]))
    return out


def _recordings(db: Session, filters: dict[str, Any]) -> dict[str, int]:
    """One pass over the visible recordings: analysis state of their playing asset and their status rows."""
    from sonara.services.quality.analysis import ALGORITHM_VERSION

    primary = aliased(AudioFile)
    result = AudioAnalysisResult
    status = RecordingQualityStatus
    current = and_(
        result.algorithm_version == ALGORITHM_VERSION,
        result.content_version.is_not_distinct_from(primary.media_version),
    )
    stale = or_(
        result.algorithm_version != ALGORITHM_VERSION,
        result.content_version.is_distinct_from(primary.media_version),
    )
    has_profile = and_(status.track_id.isnot(None), status.compliance != "no_profile")
    columns = [
        func.count(Track.id).label("tracks"),
        func.count(primary.id).label("recordings"),
        func.count().filter(and_(result.status == "ok", current)).label("analyzed"),
        func.count()
        .filter(
            and_(
                primary.id.isnot(None),
                or_(result.audio_file_id.is_(None), result.status == "deferred", stale),
            )
        )
        .label("awaiting"),
        func.count().filter(and_(result.status == "failed", current)).label("analysis_failed"),
        func.count(status.track_id).label("status_rows"),
        func.count().filter(has_profile).label("with_profile"),
        func.count().filter(status.temporary.is_(True)).label("temporary"),
        func.count().filter(status.upgrade_available.is_(True)).label("upgrades"),
        *(func.count().filter(status.compliance == key).label(f"c_{key}") for key in COMPLIANCE_KEYS),
    ]
    query = (
        select(*columns)
        .select_from(Track)
        .outerjoin(primary, primary.id == Track.primary_audio_file_id)
        .outerjoin(result, result.audio_file_id == primary.id)
        .outerjoin(status, status.track_id == Track.id)
        .where(*conditions(filters, primary))
    )
    row = db.execute(query).one()
    return {key: int(value or 0) for key, value in row._mapping.items()}


def _files(db: Session, filters: dict[str, Any]) -> dict[str, int]:
    """One pass over the visible recordings' assets (retired ones aside): authenticity and integrity."""
    result = AudioAnalysisResult
    verdict = func.coalesce(result.authenticity_override, result.authenticity)
    query = (
        select(
            func.count().filter(verdict == "likely_lossy_origin").label("likely"),
            func.count().filter(verdict == "possible_lossy_origin").label("possible"),
            func.count().filter(AudioFile.integrity_status == "failed").label("integrity_failed"),
        )
        .select_from(AudioFile)
        .join(Track, Track.id == AudioFile.track_id)
        .outerjoin(
            result,
            and_(result.audio_file_id == AudioFile.id, result.content_version == AudioFile.media_version),
        )
        .where(AudioFile.status != "retired", *conditions(filters, AudioFile))
    )
    row = db.execute(query).one()
    return {key: int(value or 0) for key, value in row._mapping.items()}


def _active_upgrades(db: Session, user: User, filters: dict[str, Any]) -> dict[str, Any]:
    primary = aliased(AudioFile)
    query = (
        select(
            func.count().label("value"),
            func.count().filter(QualityJob.waiting_for == "approval").label("waiting_for_approval"),
        )
        .select_from(QualityJob)
        .join(Track, Track.id == QualityJob.track_id)
        .outerjoin(primary, primary.id == Track.primary_audio_file_id)
        .where(QualityJob.kind == "upgrade", QualityJob.state.in_(JOB_ACTIVE), *conditions(filters, primary))
    )
    manager = user.has_permission("quality.manage")
    if not manager:
        query = query.where(QualityJob.created_by_id == user.id)
    row = db.execute(query).one()
    return {"available": True, "value": int(row.value or 0), "waiting_for_approval": int(row.waiting_for_approval or 0),
            "scope": "all" if manager else "yours"}  # fmt: skip


def _backups(db: Session, filters: dict[str, Any]) -> dict[str, Any]:
    from sonara.services import restrictions

    query = select(
        func.count(AudioBackup.id).label("backups"),
        func.coalesce(func.sum(AudioBackup.size_bytes), 0).label("bytes"),
        func.coalesce(func.sum(AudioBackup.size_bytes).filter(AudioBackup.protection == "protected"), 0).label("protected"),
    ).select_from(AudioBackup).where(AudioBackup.state.in_(BACKUP_LIVE))  # fmt: skip
    location = filters.get("location_id")
    if location is not None:
        query = query.where(AudioBackup.location_id == location)
    by_track = {k: v for k, v in filters.items() if k != "location_id"}
    restricted = restrictions.current(db)
    if by_track or (restricted is not None and restricted.active):
        # Backups of the recordings the person can see (and the filters pick); backups of deleted recordings
        # count only when nothing narrows the view.
        primary = aliased(AudioFile)
        query = (query.join(Track, Track.id == AudioBackup.track_id)
                 .outerjoin(primary, primary.id == Track.primary_audio_file_id)
                 .where(*conditions(by_track, primary)))  # fmt: skip
    row = db.execute(query).one()
    return {"available": True, "value": int(row.bytes or 0), "count": int(row.backups or 0),
            "protected_bytes": int(row.protected or 0)}  # fmt: skip


def _savings(db: Session, filters: dict[str, Any]) -> dict[str, Any]:
    from sonara.services.quality import optimize

    try:
        value = optimize.estimate(db)
    except NotSupported:
        return _unavailable("estimated_savings_bytes")
    if value is None:
        return _unavailable("estimated_savings_bytes", "not_computed")
    out: dict[str, Any] = {"available": True, "value": int(value), "estimated": True}
    if filters:
        out["unfiltered"] = True  # Storage Optimization estimates the whole library
    return out


def _formats(db: Session, filters: dict[str, Any]) -> list[dict[str, Any]]:
    """Recordings by the codec of their playing asset (the other filters apply; the codec filter doesn't, so every
    choice stays listed)."""
    primary = aliased(AudioFile)
    query = (
        select(primary.codec, func.bool_or(primary.lossless).label("lossless"), func.count().label("count"))
        .select_from(Track)
        .join(primary, primary.id == Track.primary_audio_file_id)
        .where(*conditions(filters, primary, skip=("codec",)))
        .group_by(primary.codec)
        .order_by(func.count().desc(), primary.codec)
        .limit(MAX_OPTIONS)
    )
    return [
        {"codec": codec, "lossless": bool(lossless), "count": int(count)}
        for codec, lossless, count in db.execute(query)
    ]


def _options(db: Session, user: User, available: dict[str, bool]) -> dict[str, Any]:
    """What the filters can choose from: library folders (names only; a restricted person sees only theirs), the
    person's collections, storage locations (people who manage Quality or Storage) and tier kinds (with profiles).
    Artists and albums are searched."""
    from sonara.services import restrictions
    from sonara.services.collections.access import visible

    roots = select(LibraryRoot.id, LibraryRoot.name).order_by(LibraryRoot.name).limit(MAX_OPTIONS)
    restricted = restrictions.current(db)
    if restricted is not None and restricted.library_root_ids:
        roots = roots.where(LibraryRoot.id.in_(restricted.library_root_ids))
    collections = (select(Collection.id, Collection.name).where(visible(user), Collection.state != "archived")
                   .order_by(Collection.name).limit(MAX_OPTIONS))  # fmt: skip
    out: dict[str, Any] = {
        "library_roots": [{"id": str(i), "name": n} for i, n in db.execute(roots)],
        "collections": [{"id": str(i), "name": n} for i, n in db.execute(collections)],
        "locations": [],
        "tier_kinds": list(TIER_KINDS) if available["profiles"] else [],
    }
    if user.has_permission("quality.manage") or user.has_permission("storage.manage"):
        locations = (select(StorageLocation.id, StorageLocation.name, StorageProvider.name)
                     .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
                     .order_by(StorageLocation.name).limit(MAX_OPTIONS))  # fmt: skip
        out["locations"] = [{"id": str(i), "name": n, "provider": p} for i, n, p in db.execute(locations)]
    return out


def metrics(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """``{"metrics": {key: {"available": bool, "value": number|None, "estimated"?: bool}}, "filters": {...}}``.

    Also: ``parts`` (which parts of Quality are built), ``compliance`` (recordings per compliance, with
    ``unassessed`` for recordings Quality hasn't looked at; null until profiles are built), ``formats`` (recordings
    per codec of their playing asset), ``recordings`` and ``options`` for the filters."""
    clean = clean_filters(db, user, filters)
    available = parts()
    rec = _recordings(db, clean)
    out: dict[str, dict[str, Any]] = {}
    if available["analysis"]:
        out["analyzed"] = {"available": True, "value": rec["analyzed"], "total": rec["recordings"]}
        out["awaiting_analysis"] = {"available": True, "value": rec["awaiting"], "total": rec["recordings"],
                                    "failed": rec["analysis_failed"]}  # fmt: skip
    compliance: dict[str, int] | None = None
    if available["profiles"]:
        governed = rec["with_profile"]
        out["preferred_compliance"] = {"available": True, "value": rec["c_preferred"], "total": governed,
                                       "not_assessable": rec["c_not_assessable"]}  # fmt: skip
        out["acceptable_compliance"] = {"available": True, "value": rec["c_acceptable"], "total": governed,
                                        "not_assessable": rec["c_not_assessable"]}  # fmt: skip
        out["temporary_fallbacks"] = {"available": True, "value": rec["temporary"]}
        compliance = {key: rec[f"c_{key}"] for key in COMPLIANCE_KEYS}
        compliance["unassessed"] = rec["tracks"] - rec["status_rows"]
    if available["analysis"] or available["integrity"]:
        files = _files(db, clean)
        if available["analysis"]:
            out["suspected_transcodes"] = {"available": True, "value": files["likely"] + files["possible"],
                                           "likely": files["likely"], "possible": files["possible"]}  # fmt: skip
        if available["integrity"]:
            out["integrity_failures"] = {"available": True, "value": files["integrity_failed"]}
    if available["upgrades"]:
        out["available_upgrades"] = {"available": True, "value": rec["upgrades"]}
    if available["lifecycle"]:
        out["active_upgrades"] = _active_upgrades(db, user, clean)
    if available["backups"]:
        out["backup_bytes"] = _backups(db, clean)
    out["estimated_savings_bytes"] = _savings(db, clean)
    return {
        "metrics": {key: out.get(key) or _unavailable(key) for key in METRICS},
        "filters": {key: str(value) for key, value in clean.items()},
        "parts": available,
        "recordings": rec["tracks"],
        "compliance": compliance,
        "formats": _formats(db, clean),
        "options": _options(db, user, available),
    }


__all__ = ["FILTERS", "METRICS", "SOURCES", "built", "clean_filters", "conditions", "metrics", "parts"]
