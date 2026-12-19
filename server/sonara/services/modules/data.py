"""The data Sonara keeps for a module, and removing it ("Remove module data" when a module is unregistered).

A module's own rows (versions, permissions, configuration, log, hook deliveries, custom component files) go with
the module itself. What can outlive it, and is removed only on request:

* values of its custom metadata fields and the analysis results it stored;
* the version types it added (with their assignments; the recordings stay) and its version type suggestions;
* identifiers at its music service (``mod_…`` provider id): links of library tracks and of recordings found
  through discovery, and its place in people's discovery recommendations and provider choices;
* recognition candidates only it suggested (open recognitions; applied results stay, they changed the track);
* Sonara Collections (Phase 35): its catalog references (artists, release groups, releases at its service) and the
  recording matches it suggested that nobody reviewed;
* references to it in people's data, which is kept but unlinked: followed artists keep the artist, compilation
  sources keep their address, playlist subscriptions are paused (they can't sync without the module).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.models import (
    CompilationSource,
    DiscoveryCandidate,
    ExternalCatalogReference,
    ExternalRecordingIdentifier,
    FollowedArtist,
    ModuleAnalysisResult,
    ModuleFieldValue,
    RecordingMatch,
    SourceSubscription,
    TrackExternalId,
    TrackRecognition,
    UserDiscoveryPreferences,
)

OPEN_RECOGNITIONS = ("queued", "matched", "review", "no_match", "failed")


def provider_id(module_id: str) -> str:
    from sonara.providers.catalog.module import provider_id as pid

    return pid(module_id)


def recognizer_id(module_id: str) -> str:
    return "module:" + module_id[:56]


def _rowcount(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def _without(values: list[str] | None, unwanted: set[str]) -> list[str]:
    return [v for v in values or [] if v not in unwanted]


def _recognitions(db: Session, module_id: str) -> int:
    """Drop the module's candidates from open recognitions (a candidate others also found loses only its name)."""
    rid = recognizer_id(module_id)
    names = {rid, rid[:24]}  # recognition provider lists are 24 characters wide
    changed = 0
    for row in db.scalars(select(TrackRecognition).where(TrackRecognition.status.in_(OPEN_RECOGNITIONS))):
        mentioned = set(row.providers or []) & names or any(
            c.get("provider") in names or names & set(c.get("providers") or []) for c in row.candidates or []
        )
        if not mentioned:
            continue
        kept = []
        for candidate in row.candidates or []:
            others = _without(candidate.get("providers") or [candidate.get("provider")], names)
            if not others:
                continue
            kept.append({**candidate, "providers": others,
                         "provider": candidate.get("provider") if candidate.get("provider") not in names else others[0]})  # fmt: skip
        row.candidates = kept
        row.providers = _without(row.providers, names)
        scores = [float(c["score"]) for c in kept if isinstance(c.get("score"), int | float)]
        row.best_score = max(scores) if scores else None
        if not kept and row.status in ("matched", "review"):
            row.status = "no_match"
        changed += 1
    return changed


def remove(db: Session, module_id: str) -> dict[str, int]:
    """Remove what Sonara kept for a module (see the module docstring); returns counts per kind."""
    pid = provider_id(module_id)
    counts = {
        "field_values": _rowcount(
            db.execute(delete(ModuleFieldValue).where(ModuleFieldValue.module_id == module_id))
        ),
        "analysis_results": _rowcount(
            db.execute(delete(ModuleAnalysisResult).where(ModuleAnalysisResult.module_id == module_id))
        ),
        "track_identifiers": _rowcount(
            db.execute(delete(TrackExternalId).where(TrackExternalId.provider == pid))
        ),
        "recording_identifiers": _rowcount(
            db.execute(delete(ExternalRecordingIdentifier).where(ExternalRecordingIdentifier.provider == pid))
        ),
    }
    # Recommendations only this service made go; others just stop naming it.
    counts["recommendations"] = _rowcount(db.execute(delete(DiscoveryCandidate).where(
        DiscoveryCandidate.providers == [pid])))  # fmt: skip
    db.execute(update(DiscoveryCandidate).where(DiscoveryCandidate.providers.contains([pid]))
               .values(providers=func.array_remove(DiscoveryCandidate.providers, pid)))  # fmt: skip
    db.execute(update(UserDiscoveryPreferences).where(UserDiscoveryPreferences.providers.contains([pid]))
               .values(providers=func.array_remove(UserDiscoveryPreferences.providers, pid)))  # fmt: skip
    from sonara.services.insights.discovery import offers

    offers.module_removed(db, pid)  # Phase 43: what Insights remembers of them
    counts["followed_artists"] = _rowcount(db.execute(update(FollowedArtist).where(FollowedArtist.provider == pid)
                                                      .values(provider=None, external_id=None)))  # fmt: skip
    # Phase 35 (Sonara Collections): its catalog references, and recording matches it suggested that nobody reviewed
    counts["catalog_references"] = _rowcount(
        db.execute(delete(ExternalCatalogReference).where(ExternalCatalogReference.provider == pid))
    )
    counts["recording_matches"] = _rowcount(db.execute(delete(RecordingMatch).where(
        RecordingMatch.module_id == module_id, RecordingMatch.reviewed_at.is_(None))))  # fmt: skip
    counts["compilation_sources"] = _rowcount(
        db.execute(update(CompilationSource).where(CompilationSource.provider == pid).values(provider=None))
    )
    counts["subscriptions_paused"] = _rowcount(db.execute(
        update(SourceSubscription).where(SourceSubscription.provider == pid, SourceSubscription.enabled.is_(True))
        .values(enabled=False, last_error="Its module was removed, with its data.")))  # fmt: skip
    counts["recognitions"] = _recognitions(db, module_id)
    from sonara.services.versions import module_types

    counts.update(module_types.remove(db, module_id))
    _forget_disabled(db, pid)
    db.flush()
    return counts


def _forget_disabled(db: Session, pid: str) -> None:
    """Drop the module's service from the administrator's list of switched-off integrations."""
    from sonara.services.settings import IntegrationSettings, get_group, put_group

    cfg = get_group(db, "integrations", IntegrationSettings)
    if pid in cfg.disabled_providers:
        cfg.disabled_providers = [p for p in cfg.disabled_providers if p != pid]
        put_group(db, "integrations", cfg)
