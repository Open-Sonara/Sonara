"""QU: upgrade candidates (``quality_upgrade_candidates``, §52.15). Sources: ``provider`` (the existing
``external_discovery`` finding), ``library`` (another file of the track), ``duplicate`` (an open ``quality_variant``
duplicate group), ``inbox`` (a file quarantined as the same recording in better quality, decisions 6) and ``module``.
One row per ``(track_id, source_key)``; a permanent rejection stays and is never offered again. ``claimed`` holds
normalized claims (:mod:`.claims`, labelled claimed), ``match`` a :class:`~.types.MatchResult`, ``measured`` the
staged file's facts after download (QL), ``improvement`` an :class:`~.types.Improvement`.

The life of a candidate (its "upgrade" for the API): found → (review) → approved → requested (a download job) →
staged → verified → promoting → promoted; or excluded/rejected/failed/expired. ``/quality/upgrades/{id}`` is the
candidate id throughout. Job kind registered here: ``search`` (``job.track_id``; one recording's provider search
within Quality's own budget).

How :func:`record` decides a candidate's state (identity first, then the profile):

- ``excluded``: another recording (:func:`.verify.identity` says "different": a cover, live, remix, nightcore …),
  below the profile's minimum, not its preferred tier under a strict profile, a provider result under an
  "existing recording only" profile that isn't the preferred tier, not an improvement (QP's ``improve.compare``), not
  a significant one under the ``significant_only`` monitoring policy (:func:`.policy.significant`), or known to be the
  mastering the profile's ``mastering.preference`` doesn't want while the current file is known to be the wanted one
  (:func:`.verify.mastering_preference`; the note is in ``improvement.mastering_preference``).
- ``review`` (a person decides; ``improvement.review_reason``): an uncertain match (``low_confidence``), a version
  marker Sonara can't place (``version``), another mastering or mix (``mastering_different``, never automatic; also
  the preferred mastering when the current file isn't known to be it, and a known unwanted one when the current
  file's mastering isn't known), a
  profile asking for approval (``profile``), "ask before fallback" below the preferred tier
  (``ask_before_fallback``), or an Inbox file while ``quality.inbox_candidates_to_review`` is on (``inbox``).
- ``found``: offered (Available upgrades).

While QP's evaluator isn't available the candidate is kept ``found`` but marked not assessed (``improvement.assessed``
false): it is listed honestly, never treated as eligible, and never upgraded automatically. A candidate rejected once
stays rejected until what it claims changes; rejected for good, it is never offered again.
"""

from __future__ import annotations

import contextlib
import logging
import re
import uuid
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound
from sonara.core.timeutil import utcnow
from sonara.services.quality import jobs
from sonara.services.quality.base import NotSupported, QualityConflict
from sonara.services.quality.types import EffectiveProfile, Evaluation, FileFacts, MatchResult, TierMatch

if TYPE_CHECKING:
    from sonara.models import InboxItem, QualityJob, QualityUpgradeCandidate, QualityWatch, Track, User
    from sonara.services.quality.policy import Monitoring

logger = logging.getLogger("sonara.quality.candidates")

PROVIDER_TTL = timedelta(days=30)  # a provider result not found again in this long expires
DESCRIBE_TOP = 2  # YouTube results described per search (each spends one unit of the budget)
IN_PROGRESS = ("approved", "requested", "staged", "verified", "promoting", "promoted")
APPROVABLE = ("found", "review", "rejected", "failed", "expired")
NOT_ASSESSED = "Quality profiles aren't available on this server yet, so this candidate hasn't been compared."
REVIEW_REASONS = {
    "low_confidence": "The match isn't certain: a person confirms it's this recording.",
    "version": "Its title marks a version Sonara can't place.",
    "mastering_different": "It's another mastering or mix of this recording: never replaced automatically.",
    "mastering_unknown": "Its mastering can't be compared yet.",
    "profile": "The quality profile asks for approval.",
    "ask_before_fallback": "It's below the preferred quality, and the profile asks before accepting that.",
    "inbox": "A file the Inbox held for Quality review.",
}
_LINK = re.compile(r"https?://\S+")
FALLBACK_KINDS = ("acceptable", "temporary")  # tier kinds of a fallback (quality.fallback_available)
# Session.info key: a run collecting its possible fallbacks (:func:`announcing`)
_ANNOUNCE = "quality_candidates_announce"


def search_key(track_id: uuid.UUID) -> str:
    """The job key of a recording's upgrade search (one at a time)."""
    return f"quality:search:{track_id}"


def _clean_text(text: str) -> str:
    """A problem message without links (job results and watch failures never hold URLs)."""
    return _LINK.sub("<link>", text)[:200]


def _tier_json(tier: TierMatch | None) -> dict[str, Any] | None:
    if tier is None:
        return None
    return {"key": tier.key, "label": tier.label, "rank": tier.rank, "kind": tier.kind}


def fallback_mode(profile: EffectiveProfile) -> str | None:
    """The profile's fallback mode (``profiles.FALLBACK_MODES``), None without a profile."""
    if profile.profile_id is None:
        return None
    fallback = (profile.settings or {}).get("fallback")
    mode = fallback.get("mode") if isinstance(fallback, dict) else None
    return str(mode) if mode else None


def _track(db: Session, track_id: uuid.UUID) -> Track:
    from sonara.models import Track

    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    return track


# --- facts and assessment ------------------------------------------------------------------------------------------


def _file_facts(db: Session, audio_file_id: uuid.UUID | None) -> FileFacts | None:
    from sonara.services.quality import facts

    if audio_file_id is None:
        return None
    return facts.for_files(db, [audio_file_id]).get(audio_file_id)


def _candidate_facts(db: Session, row: QualityUpgradeCandidate) -> FileFacts:
    """What the candidate is: a library or duplicate file's own facts, otherwise its claims (all "claimed")."""
    from sonara.models import Track
    from sonara.services.quality import facts

    if row.source == "library":
        found = _file_facts(db, row.audio_file_id)
        if found is not None:
            return found
    if row.source == "duplicate" and row.related_track_id is not None:
        other = db.get(Track, row.related_track_id)
        found = _file_facts(db, other.primary_audio_file_id if other is not None else None)
        if found is not None:
            return found
    return facts.from_claims(row.claimed or {}, track_id=row.track_id)


def _assess(db: Session, row: QualityUpgradeCandidate, match: MatchResult) -> dict[str, Any]:
    """The candidate under the recording's effective profile (QP): its tier, the current asset's tier, QP's
    improvement verdict and whether it's significant (:func:`.policy.significant`), with the profile's monitoring
    policy and mastering preference. Not assessed while QP's evaluator isn't available."""
    from sonara.models import QualityWatch
    from sonara.services.quality import improve, policy, profiles, tiers

    track = _track(db, row.track_id)
    try:
        profile = profiles.effective(db, [row.track_id])[row.track_id]
        current = _file_facts(db, track.primary_audio_file_id)
        candidate = _candidate_facts(db, row)
        desired_rank = None
        if row.watch_id is not None:
            entry = db.get(QualityWatch, row.watch_id)
            desired_rank = entry.target_tier_rank if entry is not None else None
        evaluation = tiers.evaluate(candidate, profile, desired_rank=desired_rank)
        current_eval = tiers.evaluate(current, profile) if current is not None else None
        improvement = improve.compare(current, candidate, profile, match=match)
    except NotSupported:
        return {"assessed": False, "eligible": False, "tier_steps": None, "requires_approval": False,
                "reasons": [NOT_ASSESSED], "codes": ["not_assessed"], "tier": None, "current_tier": None}  # fmt: skip
    verdict = improvement.to_json()
    monitoring = policy.of(profile)
    return {**verdict, "assessed": True, "significant": policy.significant(verdict),
            "monitoring_policy": monitoring.policy if monitoring.profile_id else None,
            "mastering_preference_setting": monitoring.preference if monitoring.profile_id else None,
            "profile_id": str(profile.profile_id) if profile.profile_id else None, "shared": profile.shared,
            "fallback_mode": fallback_mode(profile), "tier": _tier_json(evaluation.tier),
            "desired_tier": _tier_json(evaluation.desired), "compliance": evaluation.compliance,
            "current_tier": _tier_json(current_eval.tier) if current_eval is not None else None}  # fmt: skip


def _approval_reason(codes: Sequence[str]) -> str:
    """Why QP's verdict needs a person (``improve.compare``'s codes), as a review reason: another or an unknown
    mastering, an uncertain match, "ask before fallback", else the profile asking for approval."""
    for code, reason in (("different_mastering", "mastering_different"), ("mastering_unknown", "mastering_unknown"),
                         ("identity_review", "low_confidence"), ("ask_before_fallback", "ask_before_fallback")):  # fmt: skip
        if code in codes:
            return reason
    return "profile"


def _decide(row: QualityUpgradeCandidate, match: MatchResult, assessment: dict[str, Any], *,
            force_review: bool, preference: dict[str, Any] | None = None) -> tuple[str, str | None, str | None]:  # fmt: skip
    """(state, reason, review reason) of a candidate (see the module docstring). ``preference``: the profile's
    mastering preference applied to it (:func:`.verify.mastering_preference`)."""
    if match.verdict == "different":
        return "excluded", (match.reasons[0] if match.reasons else "It's another recording."), None
    effect = (preference or {}).get("effect")
    if effect == "exclude":
        return (
            "excluded",
            str((preference or {}).get("note") or "It's not the mastering the profile prefers."),
            None,
        )
    kind = (assessment.get("tier") or {}).get("kind")
    mode = assessment.get("fallback_mode")
    if assessment.get("assessed"):
        if kind == "rejected":
            return "excluded", "It's below the profile's minimum quality.", None
        if mode == "strict" and kind is not None and kind != "preferred":
            return "excluded", "The profile is strict: only its preferred quality is accepted.", None
        if mode == "existing_only" and row.source in ("provider", "module") and kind != "preferred":
            return "excluded", ("The profile keeps the current recording until its preferred quality is "
                                "available."), None  # fmt: skip
        if not assessment.get("eligible") and not assessment.get("requires_approval"):
            reasons = assessment.get("reasons") or []
            return (
                "excluded",
                (str(reasons[0]) if reasons else "It isn't an improvement under the profile."),
                None,
            )
        if assessment.get("monitoring_policy") == "significant_only" and not assessment.get("significant"):
            return "excluded", ("Not a significant improvement: the profile offers only candidates at least as many "
                                "tiers better as it asks for, or ones that replace a damaged or suspected file."), None  # fmt: skip
    review: str | None = None
    if match.verdict == "review":
        review = ("mastering_different" if match.mastering == "different"
                  else "version" if match.method == "version" else "low_confidence")  # fmt: skip
    elif match.mastering == "different" or effect in ("review", "preferred"):
        review = "mastering_different"
    elif assessment.get("requires_approval"):
        review = _approval_reason(assessment.get("codes") or ())
    elif mode == "ask" and assessment.get("assessed") and kind not in (None, "preferred"):
        review = "ask_before_fallback"
    elif force_review:
        review = "inbox"
    if review is not None:
        note = (preference or {}).get("note") if effect in ("review", "preferred") else None
        return "review", str(note or REVIEW_REASONS[review]), review
    return "found", None, None


def refresh_flag(db: Session, track_id: uuid.UUID) -> bool:
    """Set ``recording_quality_status.upgrade_available`` from the recording's open, eligible candidates."""
    from sonara.models import QualityUpgradeCandidate
    from sonara.services.quality import status

    available = bool(db.scalar(select(func.count()).select_from(QualityUpgradeCandidate).where(
        QualityUpgradeCandidate.track_id == track_id, QualityUpgradeCandidate.state.in_(("found", "review")),
        QualityUpgradeCandidate.improvement["eligible"].astext == "true")))  # fmt: skip
    row = status.get(db, track_id)
    if row is None and not available:
        return False
    row = row or status.ensure(db, track_id)
    row.upgrade_available = available
    return available


def review_count(db: Session) -> int:
    from sonara.models import QualityUpgradeCandidate

    return int(db.scalar(select(func.count()).select_from(QualityUpgradeCandidate)
                         .where(QualityUpgradeCandidate.state == "review")) or 0)  # fmt: skip


def review_changed(db: Session) -> None:
    """``quality.review_changed`` with the queue's size."""
    from sonara.services.quality import events

    events.publish(db, "quality.review_changed", {"count": review_count(db)})


def candidates_changed(db: Session, track_ids: Sequence[uuid.UUID]) -> None:
    """``quality.candidates_changed`` once for a run's recordings."""
    from sonara.services.quality import events

    if track_ids:
        events.publish(db, "quality.candidates_changed", {"track_ids": list(dict.fromkeys(track_ids))})


# --- recording candidates ------------------------------------------------------------------------------------------


def record(db: Session, track_id: uuid.UUID, *, source: str, source_key: str, provider: str | None = None,
           url: str | None = None, title: str | None = None, claimed: dict[str, Any] | None = None,
           watch_id: uuid.UUID | None = None, audio_file_id: uuid.UUID | None = None,
           related_track_id: uuid.UUID | None = None, inbox_item_id: uuid.UUID | None = None,
           expires_at: datetime | None = None, evidence: dict[str, Any] | None = None, force_review: bool = False,
           publish: bool = True) -> tuple[QualityUpgradeCandidate | None, bool]:  # fmt: skip
    """Add or refresh a candidate; (None, False) when it was rejected permanently. Returns (row, created). Emits
    ``quality.candidates_changed`` (batched by the caller's run) and, for an eligible new one,
    ``quality.upgrade_available`` (``quality.fallback_available`` instead when the best new one is only acceptable
    or temporary and none is preferred: per call, or once per recording for a run inside :func:`announcing`; a
    fallback in review gets it too, besides ``quality.approval_required``); history ``upgrade_discovered``.

    Keyword-only extras: ``evidence`` (what identity verification reads besides the title and claims: the
    provider's artist or channel, its length, the finder's score, a duplicate group's confidence, the Inbox's
    duplicate tier), ``force_review`` (an Inbox file while ``inbox_candidates_to_review`` is on) and ``publish``
    (False when the caller sends one ``candidates_changed`` for its whole run)."""
    from sonara.models import QualityUpgradeCandidate
    from sonara.models.quality import CANDIDATE_SOURCES
    from sonara.services.quality import claims, events, history, verify

    if source not in CANDIDATE_SOURCES:
        raise ValueError(f"unknown candidate source {source!r}")
    track = _track(db, track_id)
    key = source_key[:200]
    cleaned = claims.clean(claimed)
    if provider and "provider" not in cleaned:
        cleaned["provider"] = provider
    inserted = db.execute(insert(QualityUpgradeCandidate).values(
        track_id=track_id, source=source, source_key=key, provider=provider, url=url,
        title=(title or None) and title[:500], claimed=cleaned, match={}, measured={}, improvement={},
        state="found", watch_id=watch_id, audio_file_id=audio_file_id, related_track_id=related_track_id,
        inbox_item_id=inbox_item_id, expires_at=expires_at,
    ).on_conflict_do_nothing(index_elements=["track_id", "source_key"]).returning(QualityUpgradeCandidate.id)).scalar()  # fmt: skip
    created = inserted is not None
    row = db.scalar(select(QualityUpgradeCandidate).where(QualityUpgradeCandidate.track_id == track_id,
                                                          QualityUpgradeCandidate.source_key == key)
                    .with_for_update().execution_options(populate_existing=True))  # fmt: skip
    assert row is not None
    previous = None if created else row.state
    if not created:
        if row.rejected_permanently:
            return None, False
        if row.state in IN_PROGRESS:
            return row, False
        claims_changed = len(cleaned) > 1 and cleaned != (row.claimed or {})
        row.provider, row.url = provider or row.provider, url or row.url
        row.title = ((title or None) and title[:500]) or row.title
        if len(cleaned) > 1 or not row.claimed:
            row.claimed = cleaned
        row.watch_id = watch_id or row.watch_id
        row.audio_file_id = audio_file_id or row.audio_file_id
        row.related_track_id = related_track_id or row.related_track_id
        row.inbox_item_id = inbox_item_id or row.inbox_item_id
        row.expires_at = expires_at or row.expires_at
        if row.state == "rejected" and not claims_changed:
            db.flush()
            return row, False  # rejected once: it stays rejected until what it claims changes
    if evidence is not None:
        row.match = {**(row.match or {}), "evidence": _jsonable(evidence)}
    match = verify.identity(db, track_id, row)
    row.match = {**match.to_json(), "evidence": (row.match or {}).get("evidence") or {}}
    assessment = _assess(db, row, match)
    preference = (verify.mastering_preference(db, track, row, str(assessment["mastering_preference_setting"]))
                  if assessment.get("mastering_preference_setting") else None)  # fmt: skip
    if preference is not None:
        assessment["mastering_preference"] = preference
    state, reason, review_reason = _decide(
        row, match, assessment, force_review=force_review, preference=preference
    )
    row.improvement = {**assessment, "review_reason": review_reason}
    row.state, row.reason = state, reason
    db.flush()
    refresh_flag(db, track_id)
    tier = assessment.get("tier") or {}
    if created and state in ("found", "review"):
        history.record(db, "upgrade_discovered", track=track,
                       details={"candidate_id": row.id, "source": source, "provider": provider, "state": state,
                                "tier_key": tier.get("key"), "eligible": bool(assessment.get("eligible")),
                                "assessed": bool(assessment.get("assessed"))})  # fmt: skip
    eligible = bool(assessment.get("assessed") and assessment.get("eligible"))
    offered = state == "found" and previous != "found" and eligible
    in_review = state == "review" and previous != "review"
    if (offered or in_review) and tier.get("kind") in FALLBACK_KINDS:
        # possibly a fallback: announced as one (the run's best) or, with something preferred open, as an upgrade
        pending = db.info.get(_ANNOUNCE)
        if isinstance(pending, list):
            pending.append(row)
        else:
            announce(db, [row])
    elif offered:
        _upgrade_available(db, row)
    if in_review:
        events.emit(db, "quality.approval_required", {"track_id": track_id, "candidate_id": row.id,
                                                      "quality_job_id": None, "reason": review_reason})  # fmt: skip
        review_changed(db)
    if publish:
        candidates_changed(db, [track_id])
    return row, created


def _upgrade_available(db: Session, row: QualityUpgradeCandidate) -> None:
    from sonara.services.quality import events

    improvement = row.improvement or {}
    events.emit(db, "quality.upgrade_available", {
        "track_id": row.track_id, "candidate_id": row.id, "source": row.source, "provider": row.provider,
        "tier_key": (improvement.get("tier") or {}).get("key"),
        "current_tier_key": (improvement.get("current_tier") or {}).get("key"),
        "requires_approval": bool(improvement.get("requires_approval"))})  # fmt: skip


@contextlib.contextmanager
def announcing(db: Session) -> Iterator[None]:
    """Collect the possible fallbacks :func:`record` finds inside (a search run: its provider results and local
    candidates) and :func:`announce` them once at the end, so a run sends one ``quality.fallback_available`` per
    recording, for its best candidate."""
    if isinstance(db.info.get(_ANNOUNCE), list):  # an outer run announces
        yield
        return
    db.info[_ANNOUNCE] = []
    try:
        yield
        rows: list[QualityUpgradeCandidate] = list(db.info.get(_ANNOUNCE) or [])
    finally:
        db.info.pop(_ANNOUNCE, None)
    announce(db, rows)


def announce(db: Session, rows: Sequence[QualityUpgradeCandidate]) -> None:
    """Announce new candidates that are only acceptable or temporary, per recording: ``quality.fallback_available``
    for the best when none of the recording's open candidates is preferred (:func:`fallback_event`), otherwise
    ``quality.upgrade_available`` for each one offered (an upgrade beside a better one). A candidate never sends
    both."""
    by_track: dict[uuid.UUID, list[QualityUpgradeCandidate]] = {}
    for row in rows:
        by_track.setdefault(row.track_id, []).append(row)
    for track_rows in by_track.values():
        if fallback_event(db, track_rows):
            continue
        for row in track_rows:
            if row.state == "found" and (row.improvement or {}).get("eligible"):
                _upgrade_available(db, row)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): _jsonable(v) for k, v in value.items() if not str(k).lower().endswith(("url", "path"))
        }
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def fallback_event(db: Session, rows: Sequence[QualityUpgradeCandidate]) -> bool:
    """``quality.fallback_available`` for a run's new candidates: the best of them is only acceptable or temporary and
    none of the recording's open candidates is preferred. Returns whether it was sent."""
    from sonara.models import QualityUpgradeCandidate
    from sonara.services.quality import events

    assessed = [r for r in rows if r.state in ("found", "review") and (r.improvement or {}).get("tier")]
    if not assessed:
        return False
    best = min(assessed, key=lambda r: int((r.improvement["tier"] or {}).get("rank") or 0))
    kind = best.improvement["tier"].get("kind")
    if kind not in ("acceptable", "temporary"):
        return False
    preferred = db.scalar(select(func.count()).select_from(QualityUpgradeCandidate).where(
        QualityUpgradeCandidate.track_id == best.track_id, QualityUpgradeCandidate.state.in_(("found", "review")),
        QualityUpgradeCandidate.improvement["tier"]["kind"].astext == "preferred"))  # fmt: skip
    if preferred:
        return False
    events.emit(db, "quality.fallback_available", {"track_id": best.track_id, "candidate_id": best.id,
                                                   "tier_key": best.improvement["tier"].get("key"),
                                                   "tier_kind": kind})  # fmt: skip
    return True


# --- local candidates ----------------------------------------------------------------------------------------------


def _file_claims(audio: Any) -> dict[str, Any]:
    from sonara.services.quality import claims

    return claims.normalize({"codec": audio.codec, "codec_profile": getattr(audio, "codec_profile", None),
                             "container": audio.container, "bitrate_kbps": audio.bitrate_kbps,
                             "sample_rate_hz": audio.sample_rate_hz, "bit_depth": audio.bit_depth,
                             "channels": audio.channels, "lossless": audio.lossless,
                             "size_bytes": getattr(audio, "size_bytes", None),
                             "duration_ms": audio.duration_ms}, provider="library")  # fmt: skip


def local(db: Session, track_id: uuid.UUID) -> list[QualityUpgradeCandidate]:
    """Candidates already on the server: other present files of the track, open ``quality_variant`` duplicate groups
    and quarantined Inbox files of the same recording."""
    from sonara.models import AudioFile, DuplicateGroup, DuplicateMember, InboxItem, Track

    track = _track(db, track_id)
    out: list[QualityUpgradeCandidate] = []
    files = db.scalars(select(AudioFile).where(AudioFile.track_id == track_id, AudioFile.status == "present",
                                               AudioFile.id != track.primary_audio_file_id)
                       if track.primary_audio_file_id is not None
                       else select(AudioFile).where(AudioFile.track_id == track_id, AudioFile.status == "present")).all()  # fmt: skip
    for audio in files:
        row, _ = record(db, track_id, source="library", source_key=f"file:{audio.id}", title=track.title,
                        claimed=_file_claims(audio), audio_file_id=audio.id, publish=False)  # fmt: skip
        if row is not None:
            out.append(row)
    groups = select(DuplicateMember.group_id).join(DuplicateGroup, DuplicateGroup.id == DuplicateMember.group_id).where(
        DuplicateMember.track_id == track_id, DuplicateGroup.status == "open",
        DuplicateGroup.duplicate_class == "quality_variant")  # fmt: skip
    others = db.execute(select(DuplicateMember.track_id, DuplicateGroup.id, DuplicateGroup.confidence)
                        .join(DuplicateGroup, DuplicateGroup.id == DuplicateMember.group_id)
                        .where(DuplicateMember.group_id.in_(groups), DuplicateMember.track_id != track_id)).all()  # fmt: skip
    for other_id, group_id, confidence in others:
        other = db.get(Track, other_id)
        primary = (
            db.get(AudioFile, other.primary_audio_file_id) if other and other.primary_audio_file_id else None
        )
        if other is None or primary is None or primary.status != "present":
            continue
        row, _ = record(db, track_id, source="duplicate", source_key=f"duplicate:{group_id}:{other_id}",
                        title=other.title, claimed=_file_claims(primary), related_track_id=other_id,
                        audio_file_id=primary.id, evidence={"group_id": group_id, "confidence": confidence},
                        publish=False)  # fmt: skip
        if row is not None:
            out.append(row)
    items = db.scalars(select(InboxItem).where(InboxItem.duplicate_of_track_id == track_id,
                                               InboxItem.status == "quarantined", InboxItem.reason == "duplicate",
                                               InboxItem.details["duplicate_tier"].astext == "2")).all()  # fmt: skip
    for item in items:
        row = offer_inbox(db, item, publish=False)
        if row is not None:
            out.append(row)
    return out


def _inbox_claims(item: InboxItem, meta: Any | None) -> dict[str, Any]:
    """An Inbox file's header: the tag reader's result when the Inbox passes it, otherwise the quarantined file read
    again (local, header only), otherwise what the Inbox noted."""
    from sonara.services.quality import claims

    if meta is None and item.quarantine_path:
        from sonara.core.paths import safe_join
        from sonara.services.inbox.service import quarantine_dir
        from sonara.services.library.tags import UnreadableAudio, read_metadata

        try:
            meta = read_metadata(safe_join(quarantine_dir(), item.quarantine_path))
        except (UnreadableAudio, OSError, ValueError):
            meta = None
        except Exception:  # an unsafe or unreadable path: what the Inbox noted is enough
            logger.info("could not read a quarantined file's header", exc_info=True)
            meta = None
    if meta is not None:
        raw = {"codec": meta.codec, "container": meta.container, "bitrate_kbps": meta.bitrate_kbps,
               "sample_rate_hz": meta.sample_rate_hz, "bit_depth": meta.bit_depth, "channels": meta.channels,
               "lossless": meta.lossless, "duration_ms": meta.duration_ms, "size_bytes": item.size_bytes}  # fmt: skip
    else:
        details = item.details or {}
        raw = {"codec": details.get("codec"), "bitrate_kbps": details.get("bitrate"),
               "lossless": details.get("lossless"), "size_bytes": item.size_bytes}  # fmt: skip
    return claims.normalize(raw, provider="inbox")


def _differs(db: Session, track: Track, claimed: dict[str, Any]) -> bool:
    """Whether the file is the recording at another quality at all (Phase 33's ``quality_differs``, not a ranking:
    QP's evaluator decides whether it's better). A recording without a current file always qualifies."""
    from sonara.models import AudioFile
    from sonara.services.library.duplicates import _Info, quality_differs

    current = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if current is None or current.status != "present":
        return True

    def info(lossless: Any, bitrate: Any, rate: Any, depth: Any) -> _Info:
        return _Info(id=uuid.uuid4(), isrc=None, mbid=None, title_key="", artist_key="", versions=(), duration_s=None,
                     size=None, lossless=bool(lossless), bitrate=int(bitrate or 0), sample_rate=int(rate or 0),
                     bit_depth=int(depth or 0))  # fmt: skip

    return quality_differs(info(current.lossless, current.bitrate_kbps, current.sample_rate_hz, current.bit_depth),
                           info(claimed.get("lossless"), claimed.get("bitrate_kbps"), claimed.get("sample_rate_hz"),
                                claimed.get("bit_depth")))  # fmt: skip


def offer_inbox(db: Session, item: InboxItem, *, meta: Any | None = None,
                publish: bool = True) -> QualityUpgradeCandidate | None:  # fmt: skip
    """Decisions 6: a file the Inbox quarantined as the same recording by its fingerprint (tier 2) that differs in
    quality becomes an ``inbox`` candidate (promoted only through the verified pipeline). The Inbox's own decision
    stays as it was; with ``quality.inbox_candidates_to_review`` on, the candidate goes to the review queue and the
    item says it's held there. Returns the candidate (None when it isn't one)."""
    from sonara.models import Track
    from sonara.services.quality.base import settings

    details = item.details or {}
    if (item.duplicate_of_track_id is None or item.status != "quarantined" or item.kind != "audio"
            or int(details.get("duplicate_tier") or 0) != 2):  # fmt: skip
        return None
    track = db.get(Track, item.duplicate_of_track_id)
    if track is None:
        return None
    claimed = _inbox_claims(item, meta)
    if not _differs(db, track, claimed):
        return None
    to_review = settings(db).inbox_candidates_to_review
    raw_tags = details.get("tags")
    tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
    row, _ = record(db, track.id, source="inbox", source_key=f"inbox:{item.id}", provider="inbox",
                    title=str(tags.get("title") or "") or None, claimed=claimed, inbox_item_id=item.id,
                    evidence={"duplicate_tier": 2}, force_review=to_review, publish=publish)  # fmt: skip
    if row is not None and to_review and row.state == "review":
        item.details = {**details, "quality_candidate_id": str(row.id)}
        item.error = ("Held in quarantine for Quality review: it's the same recording as one in your library, "
                      "possibly in better quality.")  # fmt: skip
    return row


# --- searching -----------------------------------------------------------------------------------------------------


def _source_key(entry: dict[str, Any]) -> str:
    from sonara.providers.acquisition import registry
    from sonara.providers.acquisition.base import InvalidSource

    provider, url = str(entry.get("provider") or ""), str(entry.get("url") or "")
    try:
        return registry.get(provider).parse(url).key[:200]
    except (InvalidSource, ValueError):
        return f"{provider}:{url}"[:200]


def _satisfied(db: Session, entry: QualityWatch, monitoring: Monitoring | None = None) -> str | None:
    """Why an entry is finished (``accepted``, ``target_reached``, ``acceptable_reached``), or None. The target is
    the entry's own, else the desired tier QP assessed (``monitoring.target_tier``, else the first preferred), else a
    preferred tier. The profile's policy (:mod:`.policy`): ``stop_on_acceptable`` also ends at an acceptable tier;
    ``preferred_mastering`` goes on at the target while the current file is known to be another mastering than the
    pinned or preferred one (unknown counts as reached: Sonara doesn't search for what it can't tell apart)."""
    from sonara.services.quality import policy, status, verify

    row = status.get(db, entry.track_id)
    if row is None:
        return None
    if row.accepted_permanently:
        return "accepted"
    monitoring = monitoring or policy.for_track(db, entry.track_id)
    target = entry.target_tier_rank if entry.target_tier_rank is not None else row.desired_tier_rank
    why: str | None = None
    if target is None:
        reached = row.tier_kind == "preferred"
    else:
        reached = row.tier_rank is not None and row.tier_kind != "rejected" and row.tier_rank <= target
    if reached:
        why = "target_reached"
    elif monitoring.policy == "stop_on_acceptable" and row.tier_kind in ("preferred", "acceptable"):
        why = "acceptable_reached"
    if why == "target_reached" and monitoring.policy == "preferred_mastering":
        wanted, _ = verify.wanted_mastering(db, _track(db, entry.track_id), monitoring.preference,
                                            row.pinned_mastering)  # fmt: skip
        if wanted == "no":
            return None
    return why


def close_if_finished(db: Session, entry: QualityWatch, monitoring: Monitoring | None = None) -> int:
    """Stop an entry whose recording reached its target (``satisfied``) or was accepted (``stopped``). 1 if it did."""
    from sonara.services.quality import watch

    why = _satisfied(db, entry, monitoring)
    if why is None:
        return 0
    watch.stop(db, entry, why, status="stopped" if why == "accepted" else "satisfied")
    return 1


def auto_upgrade(db: Session, entry: QualityWatch) -> str | None:
    """Start an automatic upgrade for a monitored recording when everything allows it: the server switch
    (``quality.auto_upgrade_enabled``, off), monitoring ``auto``, an entry that may download (not request only), a
    found candidate that QP assessed as an eligible improvement needing no approval, of the same recording, from a
    shared profile, and room in the shared automatic-acquisition limiter (otherwise it waits: ``deferred_reason``
    ``budget``). Returns what happened (``started``, ``deferred``, ``busy``, ``not_supported``) or None."""
    from sonara.models import QualityUpgradeCandidate
    from sonara.services.collections import limits
    from sonara.services.quality import history, status, upgrade
    from sonara.services.quality.base import settings

    if not settings(db).auto_upgrade_enabled or entry.request_only or entry.status != "active":
        return None
    row = status.get(db, entry.track_id)
    if row is None or row.monitoring != "auto" or row.accepted_permanently:
        return None
    options = db.scalars(select(QualityUpgradeCandidate).where(
        QualityUpgradeCandidate.track_id == entry.track_id, QualityUpgradeCandidate.state == "found",
        QualityUpgradeCandidate.source.in_(("provider", "inbox", "library", "module")),
        QualityUpgradeCandidate.improvement["assessed"].astext == "true",
        QualityUpgradeCandidate.improvement["eligible"].astext == "true",
        QualityUpgradeCandidate.improvement["requires_approval"].astext == "false",
        QualityUpgradeCandidate.improvement["shared"].astext == "true",
        QualityUpgradeCandidate.match["verdict"].astext == "same",
        QualityUpgradeCandidate.match["mastering"].astext != "different",
    )).all()  # fmt: skip
    if not options:
        return None
    best = min(options, key=lambda c: (int(((c.improvement or {}).get("tier") or {}).get("rank") or 99),
                                       -int((c.improvement or {}).get("tier_steps") or 0)))  # fmt: skip
    room = limits.automatic_upgrade_room(db)
    if room.allowed <= 0:
        entry.deferred_reason = "budget"
        return "deferred"
    try:  # the entry's origin: an upgrade a workflow's request led to stays inside that workflow's chain
        job = upgrade.start(db, best, user=None, origin=entry.origin)
    except NotSupported:
        entry.deferred_reason = None
        return "not_supported"
    except QualityConflict:
        return "busy"
    entry.deferred_reason = None
    history.record(db, "upgrade_approved", track=entry.track_id, origin=entry.origin,
                   details={"candidate_id": best.id, "quality_job_id": job.id, "automatic": True})  # fmt: skip
    return "started"


def _describe(entries: list[dict[str, Any]], units: int, units_left: int,
              report: dict[str, str], problems: list[str]) -> int:  # fmt: skip
    """Describe the best-matching YouTube results (yt-dlp format claims), each spending a unit. Returns how many."""
    from sonara.providers.acquisition.base import AcquisitionError, InvalidSource
    from sonara.services.external_discovery import finding
    from sonara.services.quality import claims

    described = 0
    youtube = sorted(
        (e for e in entries if e.get("provider") == "youtube"), key=lambda e: -int(e.get("score") or 0)
    )
    for entry in youtube[:DESCRIBE_TOP]:
        if units + described >= units_left:
            break
        described += 1
        try:
            entry["claims"] = claims.describe_url("youtube", str(entry.get("url") or ""))
        except (AcquisitionError, InvalidSource, OSError) as exc:
            problems.append(_clean_text(f"youtube: {exc}"))
            if finding.rate_limited(exc):
                report["youtube"] = "rate_limited"
                break
    return described


def _search(db: Session, track: Track, entry: QualityWatch | None, job: QualityJob | None,
            units_left: int) -> tuple[list[QualityUpgradeCandidate], dict[str, Any]]:  # fmt: skip
    """One recording's search: providers (not the ones that asked to slow down), the top YouTube results described,
    results ranked by the profile and recorded, then the local candidates; the watch entry's bookkeeping (attempts,
    backoff, failures, stopping conditions) and an automatic upgrade where allowed. Returns (candidates, summary)."""
    from sonara.services.external_discovery import finding
    from sonara.services.quality import monitor, policy, profiles
    from sonara.services.quality.base import settings

    cfg = settings(db)
    now = utcnow()
    monitoring = policy.for_track(db, track.id)
    if entry is not None and close_if_finished(db, entry, monitoring):
        return [], {"skipped": entry.stopped_reason, "units": 0}
    blocked = monitor.blocked_providers(db, now)
    try:
        searchable = finding.searchable(db)
    except Exception:  # a provider's configuration can't be read: search the others next time
        logger.info("could not list searchable providers", exc_info=True)
        searchable = []
    wanted = [p for p in searchable if p not in blocked]
    report: dict[str, str] = {}
    problems: list[str] = []
    found: list[dict[str, Any]] = []
    units = 0
    if wanted:
        units = 1
        if job is not None:  # counted before the requests go out
            job.result = {
                **(job.result or {}),
                "day": monitor.today(now),
                "searched_at": now.isoformat(),
                "units": 1,
            }
            db.flush()
        artists = [a.name for a in track.primary_artists]
        found, raw_problems = finding.find(db, title=track.title, artists=artists,
                                           album=track.album.title if track.album is not None else None,
                                           duration_ms=track.duration_ms, providers=wanted, report=report)  # fmt: skip
        problems += [_clean_text(p) for p in raw_problems]
    owned = set(db.scalars(select_source_keys(track.id)))
    authorized = [e for e in found if e.get("authorized") and _source_key(e) not in owned]
    units += _describe(authorized, units, units_left, report, problems)
    try:
        profile = profiles.effective(db, [track.id])[track.id]
        ranked = [e for e, _ in rank_found(authorized, profile)]
    except NotSupported:
        ranked = list(authorized)
    ordered = ranked + [e for e in authorized if all(e is not r for r in ranked)]
    persisted = entry is not None and entry.id is not None
    recorded: list[tuple[QualityUpgradeCandidate, bool]] = []
    with announcing(db):  # one fallback_available per run, over the provider results and the local candidates
        for item in ordered:
            row, created = record(
                db, track.id, source="provider", source_key=_source_key(item), provider=str(item.get("provider")),
                url=str(item.get("url") or "") or None, title=item.get("title"), claimed=item.get("claims"),
                watch_id=entry.id if persisted and entry is not None else None, expires_at=now + PROVIDER_TTL,
                evidence={"artist": item.get("artist"), "channel": item.get("channel"),
                          "duration_s": item.get("duration_s"), "score": item.get("score")},
                publish=False,
            )  # fmt: skip
            if row is not None:
                recorded.append((row, created))
        local_rows = local(db, track.id)
    new_open = [r for r, created in recorded if created and r.state in ("found", "review")]
    any_ok = any(outcome == "ok" for outcome in report.values())
    outcome: str | None = None
    if entry is not None and persisted:
        if any_ok:
            entry.attempts += 1
            entry.last_searched_at, entry.failure = now, None
            if new_open:
                entry.empty_searches = 0
                entry.next_search_at = now + timedelta(hours=cfg.search_backoff_hours)
            else:
                entry.empty_searches += 1
                entry.next_search_at = now + monitor.backoff(entry.empty_searches, hours=cfg.search_backoff_hours,
                                                             max_days=cfg.max_backoff_days)  # fmt: skip
        else:  # every provider failed or none could be asked: keep the last state, look again later
            entry.failure = {"at": now.isoformat(), "providers": report, "problems": problems[:5],
                             "blocked": {p: t.isoformat() for p, t in blocked.items()},
                             "reason": "providers_failed" if report else "no_providers"}  # fmt: skip
            retry = now + timedelta(hours=cfg.search_backoff_hours)
            if not wanted and blocked:
                retry = min(retry, min(blocked.values()))
            entry.next_search_at = max(retry, now + timedelta(minutes=15))
        db.flush()
        if (not close_if_finished(db, entry, monitoring)
                and entry.attempts >= policy.attempt_cap(monitoring, cfg.max_search_attempts)):  # fmt: skip
            from sonara.services.quality import watch

            watch.stop(db, entry, "max_attempts", status="exhausted")
        outcome = auto_upgrade(db, entry)
    changed = [track.id] if recorded or local_rows else []
    candidates_changed(db, changed)
    rows = [r for r, _ in recorded] + local_rows
    summary = {"day": monitor.today(now) if units else None, "searched_at": now.isoformat() if units else None,
               "units": units, "providers": report, "problems": problems[:5],
               "blocked": sorted(blocked), "found": len(found), "authorized": len(authorized),
               "recorded": len(recorded), "new": len(new_open), "local": len(local_rows),
               "open": sum(1 for r in rows if r.state in ("found", "review")), "auto_upgrade": outcome}  # fmt: skip
    return rows, {k: v for k, v in summary.items() if v is not None}


def select_source_keys(track_id: uuid.UUID) -> Any:
    """``audio_files.source_key`` of the track's files: results that are a file it already has aren't offered."""
    from sonara.models import AudioFile

    return select(AudioFile.source_key).where(
        AudioFile.track_id == track_id, AudioFile.source_key.is_not(None)
    )


def search(
    db: Session, watch: QualityWatch, *, job: QualityJob | None = None
) -> list[QualityUpgradeCandidate]:
    """One recording's provider search (budgeted, backoff on empty results and provider errors), plus local
    candidates (:func:`local`). Provider failures keep the last state."""
    from sonara.services.quality import monitor

    rows, summary = _search(db, _track(db, watch.track_id), watch, job, monitor.units_left(db))
    if job is not None:
        job.result = {**(job.result or {}), **summary}
    return rows


@jobs.handler("search")
def _run_search(db: Session, job: QualityJob) -> dict[str, Any]:
    """The ``search`` job: within today's budget (otherwise it waits for the next UTC day), one recording's search."""
    from sonara.models import Track
    from sonara.services.quality import monitor, watch

    track = db.get(Track, job.track_id) if job.track_id is not None else None
    if track is None:
        return {"skipped": "track_deleted"}
    left = monitor.units_left(db)
    if left <= 0:
        jobs.wait(
            db,
            job,
            "budget",
            retry_at=monitor.resets_at(),
            detail="Today's upgrade search budget is used up.",
        )
        return {"deferred": "budget"}
    _, summary = _search(db, track, watch.active_for(db, track.id), job, left)
    return summary


def request_search(db: Session, user: User | None, track_id: uuid.UUID, *,
                   origin: dict[str, Any] | None = None) -> QualityJob:  # fmt: skip
    """Queue a ``search`` job for a recording (deduplicated by ``quality:search:<track id>``)."""
    from sonara.services.quality import status

    _track(db, track_id)
    row = status.get(db, track_id)
    if row is not None and row.accepted_permanently:
        raise QualityConflict("Its current file was accepted permanently, so Sonara doesn't look for a better one.",
                              details={"reason": "accepted_permanently"})  # fmt: skip
    job, _ = jobs.create(db, "search", user=user, track_id=track_id, job_key=search_key(track_id), origin=origin,
                         params={"manual": user is not None})  # fmt: skip
    return job


def rank_found(
    found: Sequence[dict[str, Any]], profile: EffectiveProfile
) -> list[tuple[dict[str, Any], Evaluation]]:
    """Profile-aware acquisition selection: rank provider results (``external_discovery`` candidates with their
    normalized claims under ``"claims"``) through QP's evaluator on claimed facts; strict profiles drop results
    below the minimum. Used for upgrades and for Collections' missing recordings when QC passes the profile.

    Results below the profile's minimum (tier kind ``rejected``) are dropped under every profile; a strict profile
    also drops whatever isn't its preferred tier (and what can't be assessed). Inside one tier, the mastering the
    profile's ``mastering.preference`` wants comes first (a "remastered" title marker is all a result says: without
    one it may or may not be the original). Ties keep the finder's order (authorized first, then by match score)."""
    from sonara.services.quality import facts, policy, tiers, verify

    strict = fallback_mode(profile) == "strict"
    preference = policy.of_settings(profile.profile_id, profile.settings).preference

    def mastering_rank(entry: dict[str, Any]) -> int:
        """Inside one tier, the mastering the profile prefers first (known only from a "remastered" marker)."""
        remastered = "remastered" in verify.title_versions(str(entry.get("title") or ""))
        return {"original": int(remastered), "remastered": int(not remastered)}.get(preference, 0)

    ranked: list[tuple[dict[str, Any], Evaluation, FileFacts]] = []
    for entry in found:
        claimed = entry.get("claims") or {"provider": entry.get("provider")}
        candidate = facts.from_claims(claimed)
        evaluation = tiers.evaluate(candidate, profile)
        kind = evaluation.tier.kind if evaluation.tier is not None else None
        if kind == "rejected" or (strict and kind != "preferred"):
            continue
        ranked.append((entry, evaluation, candidate))

    def key(item: tuple[dict[str, Any], Evaluation, FileFacts]) -> tuple[object, ...]:
        order = tiers.sort_key(item[1], item[2])
        return (*order[:2], mastering_rank(item[0]), *order[2:])

    ranked.sort(key=key)
    return [(entry, evaluation) for entry, evaluation, _ in ranked]


def select_for_acquisition(found: Sequence[dict[str, Any]], profile: EffectiveProfile) -> dict[str, Any]:
    """52.12: what an acquisition with a resolved quality profile takes from provider results (authorized ones close
    enough to be the recording, ranked by :func:`rank_found`). ``decision``:

    - ``acquire``: the best result, at the preferred tier or a permanently acceptable one.
    - ``temporary``: the best result is a temporary fallback (or its quality can't be told before download) and the
      profile allows one (``temporary``, ``best_available``): acquire it, then :func:`.watch.fallback_acquired`
      marks it temporary and keeps monitoring.
    - ``ask``: "ask before fallback", or nothing assessable: a person chooses among ``alternatives``.
    - ``none``: nothing qualifies (strict, acceptable-only and existing-recording-only profiles keep the requirement
      unresolved rather than take less).

    Without a profile it's today's behaviour: the finder's best authorized result is acquired. An accepted fallback
    still goes through identity verification, authorization and integrity checks downstream."""
    from sonara.services.external_discovery.finding import AVAILABLE_SCORE

    usable = [e for e in found if e.get("authorized") and int(e.get("score") or 0) >= AVAILABLE_SCORE]
    mode = fallback_mode(profile)
    if mode is None:
        best = usable[0] if usable else None
        return {"decision": "acquire" if best else "none", "entry": best, "tier": None, "alternatives": [],
                "reason": None if best else "No authorized source matches this recording closely enough."}  # fmt: skip
    ranked = rank_found(usable, profile)
    alternatives = [{"entry": e, "tier": _tier_json(ev.tier)} for e, ev in ranked[:5]]
    if not ranked:
        return {"decision": "none", "entry": None, "tier": None, "alternatives": [],
                "reason": "No authorized source meets the quality profile."}  # fmt: skip
    entry, evaluation = ranked[0]
    tier = _tier_json(evaluation.tier)
    kind = evaluation.tier.kind if evaluation.tier is not None else None

    def answer(decision: str, reason: str | None = None) -> dict[str, Any]:
        chosen = entry if decision in ("acquire", "temporary") else None
        return {"decision": decision, "entry": chosen, "tier": tier if chosen else None,
                "alternatives": alternatives, "reason": reason}  # fmt: skip

    if kind == "preferred":
        return answer("acquire")
    if mode == "ask":
        return answer("ask", "The profile asks before accepting less than its preferred quality.")
    if kind == "acceptable" and mode in ("acceptable", "temporary", "best_available", "existing_only"):
        return answer("acquire")
    if mode in ("temporary", "best_available"):
        return answer("temporary")
    if kind is None:
        return answer("ask", "The sources' quality can't be told before downloading.")
    return answer("none", "Nothing at a quality the profile accepts permanently.")


# --- reading and deciding ------------------------------------------------------------------------------------------


def get(db: Session, user: User, candidate_id: uuid.UUID) -> QualityUpgradeCandidate:
    """A candidate the user may see (``quality.use``; content restrictions apply: the join reads ``tracks``); 404
    otherwise."""
    from sonara.models import QualityUpgradeCandidate, Track

    del user  # recordings are shared: everyone with quality.use sees their candidates
    row = db.scalar(select(QualityUpgradeCandidate).join(Track, Track.id == QualityUpgradeCandidate.track_id)
                    .where(QualityUpgradeCandidate.id == candidate_id))  # fmt: skip
    if row is None:
        raise NotFound("Upgrade candidate not found.")
    return row


def _active_upgrade(db: Session, candidate: QualityUpgradeCandidate) -> QualityJob | None:
    from sonara.services.quality.base import track_key

    job = jobs.active(db, track_key(candidate.track_id))
    return job if job is not None and job.kind == "upgrade" and job.candidate_id == candidate.id else None


def approve(db: Session, user: User, candidate: QualityUpgradeCandidate) -> QualityJob:
    """Approve a candidate (``quality.manage`` plus the acquisition permissions when it changes a shared asset):
    ``upgrade.start(db, candidate, user=user)``; history ``upgrade_approved``."""
    from sonara.services.quality import history, upgrade

    if not user.has_permission("quality.manage"):
        raise Forbidden("Approving an upgrade changes a shared file: it needs permission to manage Quality.",
                        details={"missing": ["quality.manage"]})  # fmt: skip
    if candidate.source in ("provider", "module") and not user.has_permission("acquisition.request"):
        raise Forbidden("This upgrade downloads a file: approving it needs permission to request acquisitions.",
                        details={"missing": ["acquisition.request"]})  # fmt: skip
    if candidate.rejected_permanently:
        raise QualityConflict(
            "This candidate was rejected for good.", details={"reason": "rejected_permanently"}
        )
    if (candidate.match or {}).get("verdict") == "different":
        raise QualityConflict("It isn't this recording, so it can't replace it.",
                              details={"reason": "different_recording"})  # fmt: skip
    if candidate.state == "excluded":
        raise QualityConflict(
            candidate.reason or "This candidate was excluded.", details={"reason": "excluded"}
        )
    if candidate.source == "duplicate":
        raise QualityConflict("This better copy is another track: merge the two in Duplicates (merging stays a "
                              "duplicate review decision).",
                              details={"reason": "merge_in_duplicates", "track_id": str(candidate.related_track_id)})  # fmt: skip
    waiting = _active_upgrade(db, candidate)
    if candidate.state not in APPROVABLE and waiting is None:
        raise QualityConflict("This candidate can't be approved now.",
                              details={"reason": "state", "state": candidate.state})  # fmt: skip
    was_review = candidate.state == "review"
    job = upgrade.start(db, candidate, user=user)
    candidate.decided_by_id, candidate.decided_at = user.id, utcnow()
    history.record(db, "upgrade_approved", track=candidate.track_id, actor=user,
                   details={"candidate_id": candidate.id, "quality_job_id": job.id, "source": candidate.source})  # fmt: skip
    db.flush()
    if was_review:
        review_changed(db)
    candidates_changed(db, [candidate.track_id])
    return job


def reject(db: Session, user: User | None, candidate: QualityUpgradeCandidate, *, permanently: bool = False,
           reason: str | None = None) -> QualityUpgradeCandidate:  # fmt: skip
    """Reject a candidate once or for good (``rejected_permanently``); history ``upgrade_rejected``.

    Rejecting for good needs ``quality.manage`` (it decides for everyone that the source is never offered again). An
    upgrade of the candidate that waits for approval is cancelled (QL); one already under way is refused (cancel
    it instead)."""
    from sonara.services.quality import history, upgrade

    if permanently and user is not None and not user.has_permission("quality.manage"):
        raise Forbidden("Rejecting a candidate for good needs permission to manage Quality.",
                        details={"missing": ["quality.manage"]})  # fmt: skip
    waiting = _active_upgrade(db, candidate)
    if waiting is not None:
        if waiting.state != "waiting" or waiting.waiting_for != "approval":
            raise QualityConflict("Its upgrade is under way: cancel the upgrade instead.",
                                  details={"reason": "in_progress", "quality_job_id": str(waiting.id)})  # fmt: skip
        if user is None or not user.has_permission("quality.manage"):
            raise Forbidden("Its upgrade waits for approval: declining it needs permission to manage Quality.",
                            details={"missing": ["quality.manage"]})  # fmt: skip
        upgrade.cancel(db, user, candidate.id)
    elif candidate.state in IN_PROGRESS:
        raise QualityConflict("Its upgrade is under way: cancel the upgrade instead.",
                              details={"reason": "in_progress"})  # fmt: skip
    was_review = candidate.state == "review"
    candidate.state = "rejected"
    candidate.rejected_permanently = candidate.rejected_permanently or permanently
    candidate.reason = (reason or "").strip()[:500] or ("Rejected for good." if permanently else "Rejected.")
    candidate.decided_by_id, candidate.decided_at = (user.id if user is not None else None), utcnow()
    db.flush()
    refresh_flag(db, candidate.track_id)
    history.record(db, "upgrade_rejected", track=candidate.track_id, actor=user,
                   details={"candidate_id": candidate.id, "permanently": permanently, "reason": candidate.reason,
                            "source": candidate.source})  # fmt: skip
    if was_review:
        review_changed(db)
    candidates_changed(db, [candidate.track_id])
    return candidate


def list_candidates(db: Session, user: User, *, state: str | None = None, track_id: uuid.UUID | None = None,
                    source: str | None = None, open_only: bool = True,
                    before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50) -> list[QualityUpgradeCandidate]:  # fmt: skip
    """Candidates the user may see, newest first (keyset on ``(updated_at, id)``). Content restrictions apply (the
    join reads ``tracks``)."""
    from sonara.models import QualityUpgradeCandidate, Track
    from sonara.models.quality import CANDIDATE_OPEN

    del user
    query = select(QualityUpgradeCandidate).join(Track, Track.id == QualityUpgradeCandidate.track_id)
    if state is not None:
        query = query.where(QualityUpgradeCandidate.state == state)
    elif open_only:
        query = query.where(QualityUpgradeCandidate.state.in_(CANDIDATE_OPEN))
    if track_id is not None:
        query = query.where(QualityUpgradeCandidate.track_id == track_id)
    if source is not None:
        query = query.where(QualityUpgradeCandidate.source == source)
    if before is not None:
        updated, ident = before
        query = query.where((QualityUpgradeCandidate.updated_at < updated)
                            | ((QualityUpgradeCandidate.updated_at == updated)
                               & (QualityUpgradeCandidate.id < ident)))  # fmt: skip
    return list(db.scalars(query.order_by(QualityUpgradeCandidate.updated_at.desc(),
                                          QualityUpgradeCandidate.id.desc()).limit(limit)))  # fmt: skip


__all__ = [
    "approve",
    "auto_upgrade",
    "close_if_finished",
    "fallback_mode",
    "get",
    "list_candidates",
    "local",
    "offer_inbox",
    "rank_found",
    "record",
    "refresh_flag",
    "reject",
    "request_search",
    "search",
    "search_key",
    "select_for_acquisition",
]
