"""QC: Sonara Collections integration (§52.29, decisions 10). Compliance over **owned** recordings through QP's
evaluator (Collections' ``_best_files``/``meets_quality`` delegate, assessing the preferred present asset only, QD3);
"not_applicable" without a quality profile; acceptable and temporary coverage reported separately; an owned recording
never becomes missing because of quality. ``collection_requirements.quality_state`` holds
``REQUIREMENT_QUALITY_STATES``; the matrix state "below the quality wanted" is ``below_quality`` and "Upgrade
available" is shown only when QU has a real candidate. Upgrade requests are delegated to QU's ``watch.request``.

Which profile a collection is judged by (:func:`effective`): a quality profile assigned to the collection itself
(``quality_profile_assignments`` with target ``collection``), else its collection profile's ``quality.profile_id``,
else ``quality.profile_key`` (an official quality profile, portable between servers; the official collection
profiles name theirs), else the collection profile's own legacy keys (``lossless``, ``min_bitrate_kbps``,
``prefer_verified``, and on a requirement ``min_sample_rate_hz``, ``min_bit_depth``, ``formats``) judged by
:func:`legacy_evaluate`, else none ("Not applicable"). A quality profile that needs review, or that belongs to someone
other than the collection's owner, is skipped. While QP's evaluator isn't built, a collection with a quality profile
falls back to its legacy keys, or "not assessable" without them; it is never judged by a parallel ranking.

States: the assessed asset is the track's primary file (the preferred present one: ``refresh_availability`` keeps a
pinned preferred asset primary while it's present) and only while it is present; a recording whose files are all
unreachable is ``not_assessable`` (an outage is not a quality problem). A temporary fallback someone accepted
permanently counts as ``acceptable`` (§52.29's "permanently acceptable alternatives"). Unknown facts give
``not_assessable``, never a failure (QD9).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.sql import in_values
from sonara.services.quality.base import NotSupported, QualityConflict
from sonara.services.quality.types import EffectiveProfile, Evaluation, FileFacts

if TYPE_CHECKING:
    from sonara.models import Collection, QualityProfile, QualityWatch, User

# A collection profile's own quality keys (Phase 35), still read when no quality profile applies.
LEGACY_KEYS = (
    "lossless",
    "min_bitrate_kbps",
    "min_sample_rate_hz",
    "min_bit_depth",
    "formats",
    "prefer_verified",
)
LEGACY = "legacy"  # the settings key of a legacy EffectiveProfile (no profile id)
OWNED = ("owned", "owned_quality_fail")
# recording_quality_status.compliance → collection_requirements.quality_state
STATE_OF: dict[str, str] = {"preferred": "preferred", "acceptable": "acceptable", "temporary": "temporary",
                            "below_minimum": "below_quality", "not_assessable": "not_assessable",
                            "unavailable": "not_assessable", "no_profile": "not_applicable"}  # fmt: skip
STATE_LABELS = {
    "preferred": "Preferred quality",
    "acceptable": "Acceptable quality",
    "temporary": "Temporary fallback",
    "below_quality": "Below the quality wanted",
    "not_assessable": "Quality unknown",
    "not_applicable": "Not applicable",
}
# The collection filters of §52.29 (``GET /collections/{id}/requirements?quality=``).
FILTERS = ("preferred", "acceptable", "temporary", "below_minimum", "unknown", "upgrade_available", "unavailable",
           "review")  # fmt: skip
SEMANTICS = 2  # collections.stats["quality_semantics"]: statistics counted with Quality's states (QD9)
SILENT_BATCH = 50
STALE_BATCH = 20


# --- the profile ---------------------------------------------------------------------------------------------------


def _usable(profile: QualityProfile | None, collection: Collection) -> bool:
    if profile is None or profile.needs_review:
        return False
    return profile.scope == "system" or (
        collection.owner_id is not None and profile.owner_id == collection.owner_id
    )


def _of(profile: QualityProfile, collection: Collection) -> EffectiveProfile:
    return EffectiveProfile(profile_id=profile.id, name=profile.name, version=profile.version,
                            settings=dict(profile.settings or {}), source="collection",
                            shared=collection.scope == "system")  # fmt: skip


def _collection_quality(db: Session, collection: Collection) -> tuple[dict[str, Any], str | None, str | None]:
    """The collection profile's ``quality`` document, its name and official key."""
    from sonara.models import CollectionProfile

    if collection.profile_id is None:
        return {}, None, None
    profile = db.get(CollectionProfile, collection.profile_id)
    if profile is None:
        return {}, None, None
    quality = (profile.settings or {}).get("quality")
    return (dict(quality) if isinstance(quality, dict) else {}), profile.name, profile.official_key


def legacy_rules(quality: Mapping[str, Any] | None) -> dict[str, Any]:
    """The legacy keys of a quality document that ask for something (``lossless: false`` asks for nothing)."""
    if not quality:
        return {}
    return {k: quality[k] for k in LEGACY_KEYS if quality.get(k) not in (None, False, [], 0, "")}


def _resolve(db: Session, collection: Collection) -> tuple[EffectiveProfile, dict[str, Any]]:
    """The effective profile and the legacy rules (kept as a fallback while QP's evaluator isn't built)."""
    profile, legacy, _ = _resolve_source(db, collection)
    return profile, legacy


def _resolve_source(
    db: Session, collection: Collection
) -> tuple[EffectiveProfile, dict[str, Any], str | None]:
    """:func:`_resolve` plus where the profile came from: ``assignment`` (a ``quality_profile_assignments`` row for the
    collection), ``profile`` (the collection profile's ``quality.profile_id``), ``official`` (its ``profile_key`` or
    the quality official its official collection profile references), ``legacy`` or None."""
    from sonara.models import QualityProfile, QualityProfileAssignment
    from sonara.services.quality.profiles import COLLECTION_OFFICIALS

    quality, name, official_key = _collection_quality(db, collection)
    legacy = legacy_rules(quality)
    assigned = db.scalars(select(QualityProfile).join(QualityProfileAssignment,
                                                      QualityProfileAssignment.profile_id == QualityProfile.id)
                          .where(QualityProfileAssignment.target_kind == "collection",
                                 QualityProfileAssignment.target_id == collection.id)
                          .order_by(QualityProfileAssignment.priority.desc(), QualityProfileAssignment.created_at,
                                    QualityProfileAssignment.id))  # fmt: skip
    for profile in assigned:
        if _usable(profile, collection):
            return _of(profile, collection), legacy, "assignment"
    raw_id = quality.get("profile_id")
    if raw_id:
        try:
            chosen = db.get(QualityProfile, uuid.UUID(str(raw_id)))
        except ValueError:
            chosen = None
        if _usable(chosen, collection):
            return _of(chosen, collection), legacy, "profile"  # type: ignore[arg-type]
    key = quality.get("profile_key") or (COLLECTION_OFFICIALS.get(official_key) if official_key else None)
    if key:
        official = db.scalar(select(QualityProfile).where(QualityProfile.official_key == key).limit(1))
        if _usable(official, collection):
            return _of(official, collection), legacy, "official"  # type: ignore[arg-type]
    if legacy:
        return EffectiveProfile(profile_id=None, name=name, version=None, settings={LEGACY: legacy},
                                source="collection", shared=False), legacy, "legacy"  # fmt: skip
    return EffectiveProfile.none(), {}, None


def effective(db: Session, collection: Collection) -> EffectiveProfile:
    """The collection's quality profile (its collection profile's ``quality.profile_id``, legacy keys readable as a
    fallback), or ``EffectiveProfile.none()``."""
    return _resolve(db, collection)[0]


def applicable(profile: EffectiveProfile) -> bool:
    """Whether a profile judges anything (a quality profile, or legacy keys)."""
    return profile.profile_id is not None or bool(profile.settings.get(LEGACY))


def describe(db: Session, collection: Collection) -> dict[str, Any]:
    """What the API shows of a collection's quality profile: ``{applicable, id, name, source (assignment | profile |
    official | legacy | null), legacy}``."""
    profile, legacy, source = _resolve_source(db, collection)
    if profile.profile_id is None:
        return {"applicable": bool(legacy), "id": None, "name": profile.name if legacy else None,
                "source": source, "legacy": legacy or None}  # fmt: skip
    return {"applicable": True, "id": str(profile.profile_id), "name": profile.name, "source": source,
            "legacy": None}  # fmt: skip


# --- judging -------------------------------------------------------------------------------------------------------


def _ev(compliance: str, *reasons: str) -> Evaluation:
    return Evaluation(profile_id=None, profile_version=None, tier=None, desired=None,
                      compliance=compliance,  # type: ignore[arg-type]
                      assessable=compliance not in ("not_assessable", "unavailable", "no_profile"),
                      reasons=tuple(reasons))  # fmt: skip


def _number(fact: Any) -> float | None:
    """A claimed or measured number (estimates don't decide a legacy rule)."""
    if not fact.known or fact.provenance == "estimated":
        return None
    try:
        return float(fact.value)
    except (TypeError, ValueError):
        return None


def legacy_evaluate(facts: FileFacts, rules: Mapping[str, Any]) -> Evaluation:
    """A collection profile's legacy keys judged on an asset's facts (no tiers): ``below_minimum`` when a known fact
    fails a rule, ``not_assessable`` when a rule needs a fact nobody knows (an unknown bitrate is no longer a failure,
    QD9), ``acceptable`` for lossless that isn't verified lossless when ``prefer_verified`` asks for it (decisions 5),
    ``preferred`` otherwise. Lossless files meet bitrate minimums; ``min_bit_depth`` applies to lossless files only
    (their effective bit depth when measured)."""
    from sonara.services.quality.facts import verified_lossless

    unknown: list[str] = []
    lossless = facts.lossless.value if facts.lossless.known else None
    if rules.get("lossless"):
        if lossless is None:
            unknown.append("Whether the file is lossless is unknown.")
        elif not lossless:
            return _ev("below_minimum", "Not lossless.")
    formats = rules.get("formats")
    if isinstance(formats, list) and formats:
        codec = facts.codec.value if facts.codec.known else None
        if codec is None:
            unknown.append("The format is unknown.")
        elif codec not in formats:
            return _ev("below_minimum", f"{codec} isn't one of the formats wanted.")
    minimum = rules.get("min_bitrate_kbps")
    if isinstance(minimum, int | float) and minimum and lossless is not True:
        bitrate = _number(facts.bitrate_kbps)
        if bitrate is None:
            unknown.append("The bitrate is unknown.")
        elif bitrate < minimum:
            return _ev("below_minimum", f"{int(bitrate)} kbps is below {int(minimum)} kbps.")
    rate = rules.get("min_sample_rate_hz")
    if isinstance(rate, int | float) and rate:
        found = _number(facts.sample_rate_hz)
        if found is None:
            unknown.append("The sample rate is unknown.")
        elif found < rate:
            return _ev("below_minimum", f"{int(found)} Hz is below {int(rate)} Hz.")
    depth = rules.get("min_bit_depth")
    if isinstance(depth, int | float) and depth and lossless is True:
        found = _number(facts.effective_bit_depth) or _number(facts.bit_depth)
        if found is None:
            unknown.append("The bit depth is unknown.")
        elif found < depth:
            return _ev("below_minimum", f"{int(found)}-bit is below {int(depth)}-bit.")
    if unknown:
        return _ev("not_assessable", *unknown)
    if rules.get("prefer_verified") and not verified_lossless(facts):
        return _ev("acceptable", "Not verified lossless yet.")
    return _ev("preferred")


def evaluate(
    facts: FileFacts, profile: EffectiveProfile, legacy: Mapping[str, Any] | None = None
) -> Evaluation:
    """One asset under a collection's profile: QP's ``tiers.evaluate`` for a quality profile (its legacy rules while
    the evaluator isn't built, else not assessable), :func:`legacy_evaluate` for legacy rules, ``no_profile``
    otherwise."""
    from sonara.services.quality import tiers

    if profile.profile_id is not None:
        try:
            return tiers.evaluate(facts, profile)
        except NotSupported:
            if legacy:
                return legacy_evaluate(facts, legacy)
            return _ev("not_assessable", "Quality profiles can't be evaluated on this server yet.")
    rules = profile.settings.get(LEGACY) or legacy
    if rules:
        return legacy_evaluate(facts, rules)
    return _ev("no_profile")


def _assessed(db: Session, track_ids: list[uuid.UUID]) -> tuple[dict[uuid.UUID, FileFacts], set[uuid.UUID]]:
    """Each track's present primary asset's facts, and the tracks whose fallback was accepted permanently."""
    from sonara.models import RecordingQualityStatus, Track
    from sonara.services.quality import facts as quality_facts

    if not track_ids:
        return {}, set()
    rows = db.execute(
        select(Track.id, Track.primary_audio_file_id).where(in_values(Track.id, track_ids))
    ).all()
    primary = {tid: fid for tid, fid in rows if fid}
    by_file = quality_facts.for_files(db, primary.values())
    out = {
        tid: by_file[fid]
        for tid, fid in primary.items()
        if fid in by_file and by_file[fid].status == "present"
    }
    accepted = set(db.scalars(select(RecordingQualityStatus.track_id).where(
        in_values(RecordingQualityStatus.track_id, track_ids), RecordingQualityStatus.accepted_permanently.is_(True))))  # fmt: skip
    return out, accepted


def _state(evaluation: Evaluation, accepted: bool) -> str:
    state = STATE_OF.get(evaluation.compliance, "not_assessable")
    if state == "temporary" and accepted:
        return "acceptable"
    return state


def _worse(state: str, extra: str | None) -> str:
    """A requirement's own legacy constraint can only lower a state to ``below_quality`` or ``not_assessable``."""
    if extra == "below_quality":
        return "below_quality"
    if extra == "not_assessable" and state not in ("below_quality",):
        return "not_assessable"
    return state


def quality_state(db: Session, collection: Collection, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """``REQUIREMENT_QUALITY_STATES`` per owned recording under the collection's profile."""
    profile, legacy = _resolve(db, collection)
    return _states(db, profile, legacy, list(dict.fromkeys(track_ids)))


def _states(db: Session, profile: EffectiveProfile, legacy: Mapping[str, Any],
            track_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:  # fmt: skip
    if not applicable(profile):
        return dict.fromkeys(track_ids, "not_applicable")
    assessed, accepted = _assessed(db, track_ids)
    out: dict[uuid.UUID, str] = {}
    for tid in track_ids:
        facts = assessed.get(tid)
        out[tid] = (
            "not_assessable" if facts is None else _state(evaluate(facts, profile, legacy), tid in accepted)
        )
    return out


def requirement_states(db: Session, collection: Collection,
                       items: Iterable[tuple[uuid.UUID, uuid.UUID, Mapping[str, Any] | None]]) -> dict[uuid.UUID, str]:  # fmt: skip
    """States of owned requirements: ``(requirement_id, track_id, quality_constraint)`` → state. The collection's
    profile decides; a requirement's own ``quality_constraint`` (legacy keys) can only lower the state. Without a
    profile and without a constraint: ``not_applicable``."""
    items = list(items)
    if not items:
        return {}
    profile, legacy = _resolve(db, collection)
    tracks = list(dict.fromkeys(t for _, t, _ in items))
    base = _states(db, profile, legacy, tracks)
    constrained = [(r, t, legacy_rules(c)) for r, t, c in items if legacy_rules(c)]
    assessed: dict[uuid.UUID, FileFacts] = {}
    if constrained:
        assessed, _ = _assessed(db, list(dict.fromkeys(t for _, t, _ in constrained)))
    extra: dict[uuid.UUID, str] = {}
    for req_id, track_id, rules in constrained:
        facts = assessed.get(track_id)
        extra[req_id] = "not_assessable" if facts is None else STATE_OF.get(
            legacy_evaluate(facts, rules).compliance, "not_assessable")  # fmt: skip
    out: dict[uuid.UUID, str] = {}
    for req_id, track_id, _ in items:
        state = base.get(track_id, "not_assessable")
        if req_id in extra:
            state = extra[req_id] if state == "not_applicable" else _worse(state, extra[req_id])
        out[req_id] = state
    return out


def upgrade_flags(db: Session, track_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Tracks for which QU found a real upgrade candidate (``recording_quality_status.upgrade_available``)."""
    from sonara.models import RecordingQualityStatus

    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return set()
    return set(db.scalars(select(RecordingQualityStatus.track_id).where(
        in_values(RecordingQualityStatus.track_id, ids), RecordingQualityStatus.upgrade_available.is_(True))))  # fmt: skip


def filter_clause(value: str) -> Any:
    """The WHERE clause of a §52.29 collection filter over ``collection_requirements`` (owned, eligible ones)."""
    from sonara.models import (
        AudioFile,
        CollectionRequirement,
        MissingRecording,
        QualityUpgradeCandidate,
        RecordingQualityStatus,
        Track,
    )

    req = CollectionRequirement
    owned = and_(req.state == "eligible", req.satisfaction.in_(OWNED))
    if value in ("preferred", "acceptable", "temporary"):
        return and_(owned, req.quality_state == value)
    if value == "below_minimum":
        return and_(owned, req.quality_state == "below_quality")
    if value == "unknown":
        return and_(owned, or_(req.quality_state.is_(None), req.quality_state == "not_assessable"))
    if value == "upgrade_available":
        flagged = select(RecordingQualityStatus.track_id).where(
            RecordingQualityStatus.upgrade_available.is_(True)
        )
        return and_(owned, req.satisfied_track_id.in_(flagged))
    if value == "unavailable":
        failed = (select(Track.id).join(AudioFile, AudioFile.id == Track.primary_audio_file_id)
                  .where(AudioFile.integrity_status == "failed"))  # fmt: skip
        return and_(owned, or_(req.playable.is_(False), req.satisfied_track_id.in_(failed)))
    if value == "review":
        reviewing = select(QualityUpgradeCandidate.track_id).where(QualityUpgradeCandidate.state == "review")
        waiting = select(MissingRecording.id).where(
            MissingRecording.status.in_(("candidate_found", "review"))
        )
        return and_(req.state == "eligible", or_(req.satisfaction == "unverified",
                                                 and_(req.satisfaction.in_(OWNED), req.satisfied_track_id.in_(reviewing)),
                                                 req.missing_recording_id.in_(waiting)))  # fmt: skip
    raise ValueError(value)


# --- requests and re-pointing --------------------------------------------------------------------------------------


def request_upgrade(
    db: Session, user: User | None, collection: Collection, track_id: uuid.UUID
) -> QualityWatch:
    """A collection asks for a better asset: ``watch.request(…, reason="collection", collection_id=…)``."""
    from sonara.models import CollectionRequirement
    from sonara.services.quality import watch

    owned = db.scalar(select(CollectionRequirement.id).where(
        CollectionRequirement.collection_id == collection.id, CollectionRequirement.satisfied_track_id == track_id,
        CollectionRequirement.state == "eligible", CollectionRequirement.satisfaction.in_(OWNED)).limit(1))  # fmt: skip
    if owned is None:
        raise NotFound("This recording isn't one the collection owns.")
    profile = effective(db, collection)
    if not applicable(profile):
        raise QualityConflict("This collection has no quality profile, so there's nothing to upgrade towards.",
                              details={"reason": "no_profile"})  # fmt: skip
    return watch.request(db, user, track_id, reason="collection", collection_id=collection.id,
                         profile_id=profile.profile_id)  # fmt: skip


def repoint(db: Session, user: User, collection_id: uuid.UUID, from_track_id: uuid.UUID,
            to_track_id: uuid.UUID) -> int:  # fmt: skip
    """ "Use this one for my collection" (QU's review, decisions 4): re-point the collection's requirement matches
    from one mastering to another without merging tracks. Returns how many requirements changed."""
    from sonara.models import CollectionRequirement, Track
    from sonara.services.collections import access, completeness, history, requirements

    collection, _ = access.get_collection(db, user, collection_id, "edit")
    if from_track_id == to_track_id:
        return 0
    if db.scalar(select(Track.id).where(Track.id == to_track_id)) is None:  # ORM: content restrictions apply
        raise NotFound("Track not found.")
    reqs = list(db.scalars(select(CollectionRequirement).where(
        CollectionRequirement.collection_id == collection.id, CollectionRequirement.kind != "video",
        or_(CollectionRequirement.satisfied_track_id == from_track_id,
            CollectionRequirement.track_id == from_track_id))))  # fmt: skip
    if not reqs:
        return 0
    for r in reqs:
        r.track_id = to_track_id
    db.flush()
    requirements.satisfy(db, collection, reqs)
    completeness.recompute(db, collection)
    history.record(db, collection, "requirement_matched", actor_id=user.id,
                   details={"repointed": len(reqs), "from_track_id": str(from_track_id),
                            "to_track_id": str(to_track_id)})  # fmt: skip
    return len(reqs)


# --- keeping states current ----------------------------------------------------------------------------------------


def recompute_silently(db: Session) -> int:
    """One recompute of every collection's quality states without threshold events (QD9), when Quality lands."""
    from sonara.models import Collection
    from sonara.services.collections import completeness, requirements

    ids = list(db.scalars(select(Collection.id).where(Collection.stats["quality_semantics"].astext.is_(None))
                          .order_by(Collection.id).limit(SILENT_BATCH)))  # fmt: skip
    done = 0
    for collection_id in ids:
        collection = db.get(Collection, collection_id)
        if collection is None:
            continue
        with db.begin_nested():
            requirements.satisfy(db, collection)
            completeness.recompute(db, collection, silent=True)
        done += 1
    return done


def refresh_stale(db: Session, *, limit: int = STALE_BATCH) -> int:
    """Collections whose owned recordings changed since their requirements were last checked (a new quality status,
    a new preferred asset, an analysis), or whose collection profile or quality profile (assigned to the collection,
    or its collection profile's choice) was edited since, get their states and statistics again (switching a
    collection's profile or quality profile recounts at once); the first pass after Quality lands is silent
    (:func:`recompute_silently`). Part of the ``collections.reconcile`` pass; returns how many."""
    from sonara.models import (
        Collection,
        CollectionProfile,
        CollectionRequirement,
        QualityProfile,
        QualityProfileAssignment,
        RecordingQualityStatus,
        Track,
    )
    from sonara.services.collections import completeness, requirements

    done = recompute_silently(db)
    req = CollectionRequirement
    changed_status = (select(req.collection_id).join(RecordingQualityStatus,
                                                     RecordingQualityStatus.track_id == req.satisfied_track_id)
                      .where(req.satisfied_track_id.isnot(None),
                             or_(req.checked_at.is_(None), RecordingQualityStatus.updated_at > req.checked_at)))  # fmt: skip
    changed_track = (select(req.collection_id).join(Track, Track.id == req.satisfied_track_id)
                     .where(req.satisfied_track_id.isnot(None), Track.updated_at > req.checked_at))  # fmt: skip
    changed_profile = (select(req.collection_id).join(Collection, Collection.id == req.collection_id)
                       .join(CollectionProfile, CollectionProfile.id == Collection.profile_id)
                       .where(req.satisfied_track_id.isnot(None), CollectionProfile.updated_at > req.checked_at))  # fmt: skip
    assigned_quality = (select(req.collection_id)
                        .join(QualityProfileAssignment, and_(QualityProfileAssignment.target_kind == "collection",
                                                             QualityProfileAssignment.target_id == req.collection_id))
                        .join(QualityProfile, QualityProfile.id == QualityProfileAssignment.profile_id)
                        .where(req.satisfied_track_id.isnot(None), QualityProfile.updated_at > req.checked_at))  # fmt: skip
    chosen_quality = (select(req.collection_id).join(Collection, Collection.id == req.collection_id)
                      .join(CollectionProfile, CollectionProfile.id == Collection.profile_id)
                      .join(QualityProfile, cast(QualityProfile.id, String)
                            == CollectionProfile.settings["quality"]["profile_id"].astext)
                      .where(req.satisfied_track_id.isnot(None), QualityProfile.updated_at > req.checked_at))  # fmt: skip
    ids = list(db.scalars(select(Collection.id).where(
        Collection.state.in_(("active", "paused")),
        or_(Collection.id.in_(changed_status), Collection.id.in_(changed_track),
            Collection.id.in_(changed_profile), Collection.id.in_(assigned_quality),
            Collection.id.in_(chosen_quality))).order_by(Collection.id).limit(limit)))  # fmt: skip
    for collection_id in ids:
        collection = db.get(Collection, collection_id)
        if collection is None:
            continue
        with db.begin_nested():
            requirements.satisfy(db, collection)
            completeness.recompute(db, collection)
        done += 1
    return done


def upgrades_seam(module: str, name: str) -> Any:
    """A function QU added after the foundation (``watch.fallback_acquired``, ``candidates.select_for_acquisition``,
    p36/upgrades), or NotSupported until that's merged (the integrator can call them directly then)."""
    import importlib

    found = getattr(importlib.import_module(f"sonara.services.quality.{module}"), name, None)
    if found is None:
        raise NotSupported(f"Sonara Quality's {module}.{name} isn't available on this server yet.")
    return found


def after_acquired(db: Session, collection: Collection, track_ids: list[uuid.UUID], *,
                   fallbacks: Mapping[uuid.UUID, dict[str, Any] | None] | None = None) -> int:  # fmt: skip
    """A collection's acquisitions arrived. Those taken as a temporary fallback go on Sonara Quality's upgrade
    watchlist through ``watch.fallback_acquired`` (§52.10, §52.12): the ones the acquisition chose as one
    (``fallbacks``: track id → the download's origin, from ``candidates.select_for_acquisition`` saying
    ``temporary``), and, under a profile that settles for temporary fallbacks or the best available, the ones whose
    measured quality turned out to be a temporary fallback. A fallback accepted permanently stays off it. Returns how
    many went on it; nothing happens while QU's watchlist isn't built."""
    profile, legacy = _resolve(db, collection)
    chosen = dict(fallbacks or {})
    if profile.profile_id is None or not (track_ids or chosen):
        return 0
    mode = (
        (profile.settings.get("fallback") or {}).get("mode") if isinstance(profile.settings, dict) else None
    )
    measured = [t for t in dict.fromkeys(track_ids) if t not in chosen]
    if mode in ("temporary", "best_available") and measured:
        states = _states(db, profile, legacy, measured)
        chosen.update({t: None for t, state in states.items() if state == "temporary"})
    count = 0
    for track_id, origin in chosen.items():
        try:
            fallback_acquired = upgrades_seam("watch", "fallback_acquired")
            with db.begin_nested():
                entry = fallback_acquired(db, track_id, collection_id=collection.id, origin=origin)
        except NotSupported:
            return count
        except QualityConflict:
            continue
        count += entry is not None
    return count


__all__ = [
    "FILTERS",
    "LEGACY_KEYS",
    "STATE_LABELS",
    "after_acquired",
    "applicable",
    "describe",
    "effective",
    "evaluate",
    "filter_clause",
    "legacy_evaluate",
    "legacy_rules",
    "quality_state",
    "recompute_silently",
    "refresh_stale",
    "repoint",
    "request_upgrade",
    "requirement_states",
    "upgrade_flags",
    "upgrades_seam",
]  # fmt: skip
