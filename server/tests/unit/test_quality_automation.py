"""Sonara Quality (Phase 36), QC without a database: Collections' judgement of an asset (the legacy rules, the
temporary-fallback rule, the states), the digest's severities and what it may hold, the Flow catalogue's quality
actions (permissions and scopes), fields and entities, the facts-aware ``audio_quality`` class, Rewind's quality cards
and the request bodies."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from sonara.services.quality import collections as qc
from sonara.services.quality import digest
from sonara.services.quality.facts import from_claims
from sonara.services.quality.types import EffectiveProfile, Evaluation, Fact


def _facts(**claimed: Any) -> Any:
    return from_claims(claimed)


# --- judging an asset ------------------------------------------------------------------------------------------------


def test_legacy_rules_only_keep_what_asks_for_something() -> None:
    assert qc.legacy_rules(None) == {}
    assert qc.legacy_rules({"lossless": False, "min_bitrate_kbps": 0, "prefer_verified": None}) == {}
    assert qc.legacy_rules({"lossless": True, "min_bitrate_kbps": 256, "profile_id": "x"}) == {
        "lossless": True, "min_bitrate_kbps": 256}  # fmt: skip


def test_legacy_evaluate_fails_only_on_known_facts() -> None:
    mp3 = _facts(codec="mp3", bitrate_kbps=192)
    flac = _facts(codec="flac", lossless=True)
    assert qc.legacy_evaluate(mp3, {"lossless": True}).compliance == "below_minimum"
    assert qc.legacy_evaluate(flac, {"lossless": True}).compliance == "preferred"
    assert qc.legacy_evaluate(mp3, {"min_bitrate_kbps": 256}).compliance == "below_minimum"
    assert qc.legacy_evaluate(mp3, {"min_bitrate_kbps": 128}).compliance == "preferred"
    # lossless files meet bitrate minimums
    assert qc.legacy_evaluate(flac, {"min_bitrate_kbps": 2000}).compliance == "preferred"
    # an unknown fact is never a failure: not assessable
    unknown = _facts()
    result = qc.legacy_evaluate(unknown, {"lossless": True})
    assert result.compliance == "not_assessable" and not result.assessable
    # an estimated bitrate doesn't decide a rule
    estimated = _facts(codec="mp3")
    estimated.bitrate_kbps = Fact(96, "estimated", "estimate")
    assert qc.legacy_evaluate(estimated, {"min_bitrate_kbps": 256}).compliance == "not_assessable"


def test_prefer_verified_makes_unverified_lossless_acceptable() -> None:
    flac = _facts(codec="flac", lossless=True)
    result = qc.legacy_evaluate(flac, {"lossless": True, "prefer_verified": True})
    assert result.compliance == "acceptable" and "verified" in result.reasons[0]


def _unbuilt(*_: Any, **__: Any) -> Any:
    """A part another builder delivers, as the foundation's stub answers before the merge."""
    from sonara.services.quality.base import NotSupported

    raise NotSupported("Not built here.")


def test_evaluate_uses_quality_profiles_then_legacy_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.quality import tiers

    mp3 = _facts(codec="mp3", bitrate_kbps=320)
    profile = EffectiveProfile(profile_id=uuid.uuid4(), name="P", version=1, settings={}, source="collection")
    # while QP's evaluator isn't available: the legacy rules decide, else not assessable (never a guess)
    monkeypatch.setattr(tiers, "evaluate", _unbuilt)
    assert qc.evaluate(mp3, profile, {"lossless": True}).compliance == "below_minimum"
    assert qc.evaluate(mp3, profile, {}).compliance == "not_assessable"
    assert qc.evaluate(mp3, EffectiveProfile.none()).compliance == "no_profile"
    legacy = EffectiveProfile(profile_id=None, name="Old", version=None, settings={qc.LEGACY: {"lossless": True}},
                              source="collection", shared=False)  # fmt: skip
    assert qc.applicable(legacy) and not qc.applicable(EffectiveProfile.none())
    assert qc.evaluate(mp3, legacy).compliance == "below_minimum"
    # once built, the evaluator wins over the legacy keys
    monkeypatch.setattr(tiers, "evaluate", lambda facts, p: qc._ev("temporary"))
    assert qc.evaluate(mp3, profile, {"lossless": True}).compliance == "temporary"


def test_states_rename_and_temporary_fallbacks() -> None:
    def ev(compliance: str) -> Evaluation:
        return qc._ev(compliance)

    assert qc._state(ev("below_minimum"), False) == "below_quality"  # the QD8 rename
    assert qc._state(ev("unavailable"), False) == "not_assessable"
    assert qc._state(ev("no_profile"), False) == "not_applicable"
    assert qc._state(ev("temporary"), False) == "temporary"
    assert qc._state(ev("temporary"), True) == "acceptable"  # accepted permanently
    assert qc._worse("preferred", "below_quality") == "below_quality"
    assert qc._worse("below_quality", "not_assessable") == "below_quality"
    assert qc._worse("acceptable", None) == "acceptable"
    assert set(qc.STATE_LABELS) == {"preferred", "acceptable", "temporary", "below_quality", "not_assessable",
                                    "not_applicable"}  # fmt: skip


def test_filters_are_section_52_29s() -> None:
    assert qc.FILTERS == ("preferred", "acceptable", "temporary", "below_minimum", "unknown", "upgrade_available",
                          "unavailable", "review")  # fmt: skip
    for value in qc.FILTERS:
        assert qc.filter_clause(value) is not None
    with pytest.raises(ValueError, match="strict"):
        qc.filter_clause("strict")


# --- notifications -------------------------------------------------------------------------------------------------


def test_every_quality_event_has_a_severity_and_digest_holds_only_what_it_counts() -> None:
    from sonara.services.quality.events import HOOK

    quality_events = set(HOOK)
    assert quality_events == set(digest.SEVERITY)
    assert set(digest.SEVERITY.values()) <= set(digest.SEVERITIES)
    assert digest.severity_of({"event": "quality.integrity_failed"}) == "error"
    assert digest.severity_of({"event": "quality.upgrade_completed", "severity": "warning"}) == "warning"
    assert digest.severity_of({"kind": "quality"}) is None
    # QD14: a digest never holds what it doesn't summarize
    assert digest.summarizes({"event": "quality.upgrade_completed"})
    assert not digest.summarizes({"event": "quality.backup_quota_reached"})
    assert not digest.summarizes({"event": "quality.target_achieved"})
    assert not digest.summarizes({})
    assert set(digest.SUMMARIZED) <= set(digest.SEVERITY)
    assert {key for key, _, _ in digest.LINES} == set(digest.COVERS)


def test_digest_text() -> None:
    assert digest.text({}) == ""
    assert digest.text({"upgrades_completed": 1, "integrity_failed": 2}) == (
        "1 verified quality upgrade completed\n2 damaged audio files found"
    )


def test_severity_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(digest, "min_severity", lambda db, user_id: "warning")
    assert not digest.wanted(None, uuid.uuid4(), {"event": "quality.upgrade_completed"})  # type: ignore[arg-type]
    assert digest.wanted(None, uuid.uuid4(), {"event": "quality.upgrade_failed"})  # type: ignore[arg-type]
    assert digest.wanted(None, uuid.uuid4(), {"kind": "quality", "report": True})  # type: ignore[arg-type]


# --- Flow ----------------------------------------------------------------------------------------------------------

ASKING = ("action.quality.analyze", "action.quality.verify", "action.quality.search_upgrade",
          "action.quality.request_upgrade", "action.quality.monitor", "action.quality.report")  # fmt: skip
SHARED = ("action.quality.assign_profile", "action.quality.accept_fallback", "action.quality.decide_candidate",
          "action.quality.set_preferred", "action.quality.backup", "action.quality.verify_backup",
          "action.quality.restore")  # fmt: skip


def test_quality_actions_permissions_and_scopes() -> None:
    from sonara.services.flow.nodes import get

    for type_name in ASKING:
        spec = get(type_name)
        assert spec is not None, type_name
        assert spec.permission == "quality.use" and spec.group == "Quality"
        assert spec.dry_run == "simulated" and spec.quota != "acquisition"
    for type_name in SHARED:
        spec = get(type_name)
        assert spec is not None, type_name
        # QD18: shared assets are changed by managers, in system workflows only
        assert spec.permission == "quality.manage" and tuple(spec.scopes) == ("system",), type_name
        assert spec.dry_run == "simulated"
    verify = get("action.quality.verify")
    assert verify is not None
    levels = next(f for f in verify.fields if f.key == "level")
    assert [o.value for o in levels.options or ()] == ["container", "partial_decode", "full_decode", "checksum",
                                                       "comprehensive"]  # fmt: skip
    assert verify.check({"level": "metadata"}, "personal")
    assert not verify.check({"level": "checksum"}, "personal")
    monitor = get("action.quality.monitor")
    assert monitor is not None and monitor.check({}, "system")  # a person is needed in system workflows
    assert not monitor.check({}, "personal")
    analyze = get("action.quality.analyze")
    assert analyze is not None and analyze.check({"as_user": "x"}, "personal")  # only system workflows choose


def test_quality_fields_and_entities_are_registered() -> None:
    from sonara.services.flow import entities, fields

    catalog = fields.FIELDS
    for field_id in ("track.quality_tier", "track.quality_tier_kind", "track.quality_compliance",
                     "track.temporary_fallback", "track.fallback_accepted", "track.quality_upgrade_available",
                     "track.quality_monitoring", "track.quality_watched", "track.quality_profile_id",
                     "track.integrity_status", "track.authenticity", "track.verified_lossless",
                     "track.effective_bit_depth", "track.has_verified_backup", "system.quality_searches_left",
                     "system.backup_room_bytes", "quality_candidate.eligible", "quality_candidate.requires_approval",
                     "requirement.quality_state"):  # fmt: skip
        assert field_id in catalog, field_id
        assert catalog[field_id].group in ("Quality", "Collections"), field_id
    assert catalog["track.quality_profile_id"].entity == "quality_profile"
    compliance = {value for value, _ in catalog["track.quality_compliance"].options or ()}
    assert compliance == {"preferred", "acceptable", "temporary", "below_minimum", "not_assessable", "unavailable",
                          "no_profile"}  # fmt: skip
    for kind, key in (("quality_candidate", "candidate_id"), ("quality_backup", "backup_id"),
                      ("quality_job", "quality_job_id")):  # fmt: skip
        assert kind in entities.ENTITIES and key in entities.ENTITIES[kind].keys


def test_quality_actions_list_what_they_can_cause() -> None:
    """``emits`` (Flow's loop warnings) lists what each action can cause: what its job emits, a re-assessment of the
    recording, and everything an upgrade Quality starts emits where a search, a request or monitoring can start one."""
    from sonara.services.flow.nodes import get
    from sonara.services.quality import events

    assessed = {"quality.profile_violation", "quality.target_achieved"}
    upgraded = {"quality.upgrade_started", "quality.upgrade_completed", "quality.upgrade_failed",
                "quality.preferred_changed", "quality.backup_created", "quality.backup_failed",
                "quality.backup_quota_reached"} | assessed  # fmt: skip
    found = {"quality.upgrade_available", "quality.fallback_available", "quality.approval_required"}
    emits = {}
    for type_name in (*ASKING, *SHARED):
        spec = get(type_name)
        assert spec is not None, type_name
        assert set(spec.emits) <= set(events.HOOK), type_name
        emits[type_name] = set(spec.emits)
    for asking in (
        "action.quality.search_upgrade",
        "action.quality.request_upgrade",
        "action.quality.monitor",
    ):
        assert emits[asking] == found | upgraded, asking
    assert emits["action.quality.decide_candidate"] == upgraded | {"quality.approval_required"}
    for reassessing in ("action.quality.analyze", "action.quality.verify", "action.quality.assign_profile",
                        "action.quality.set_preferred", "action.quality.restore"):  # fmt: skip
        assert assessed <= emits[reassessing], reassessing
    assert {"quality.rollback_completed", "quality.backup_created"} <= emits["action.quality.restore"]
    assert emits["action.quality.report"] == set()


def test_quality_entities_offer_their_fields_for_autocomplete() -> None:
    """Trigger payloads with a candidate, a backup or a job offer the entity's fields (``ENTITY_PRODUCES``), exactly
    the ones the entity has; a track offers its quality fields too."""
    from sonara.models import AudioBackup, QualityJob, QualityUpgradeCandidate
    from sonara.services.flow.nodes.triggers import ENTITY_PRODUCES
    from sonara.services.quality import flow as quality_flow

    values = {
        "quality_candidate": quality_flow.candidate_values(QualityUpgradeCandidate(id=uuid.uuid4(), track_id=uuid.uuid4())),
        "quality_backup": quality_flow.backup_values(AudioBackup(id=uuid.uuid4())),
        "quality_job": quality_flow.job_values(QualityJob(id=uuid.uuid4())),
    }  # fmt: skip
    for kind, row in values.items():
        assert {path for path, _, _ in ENTITY_PRODUCES[kind]} == set(row), kind
    track = {path for path, _, _ in ENTITY_PRODUCES["track"]}
    for key in ("quality_tier", "quality_compliance", "integrity_status", "authenticity", "has_verified_backup",
                "quality_profile_id", "effective_bit_depth"):  # fmt: skip
        assert key in track, key


def test_quality_system_values_need_quality_use(monkeypatch: pytest.MonkeyPatch) -> None:
    """``system.quality_searches_left`` and ``system.backup_room_bytes`` are Quality information: empty for an owner
    without ``quality.use``, as the track's quality fields are."""
    from sonara.core.timeutil import utcnow
    from sonara.services.flow import context, fields  # noqa: F401  (registers the system values)
    from sonara.services.quality import flow as quality_flow

    monkeypatch.setattr(quality_flow, "searches_left", lambda db: 7)
    monkeypatch.setattr(quality_flow, "backup_room_bytes", lambda db: 1024)

    def values(owner: Any) -> tuple[Any, Any]:
        ctx = context.EvalContext(object(), owner, utcnow(), context.RootScope({}), None)  # type: ignore[arg-type]
        return (context.SYSTEM_VALUES["quality_searches_left"](ctx),
                context.SYSTEM_VALUES["backup_room_bytes"](ctx))  # fmt: skip

    assert values(None) == (7, 1024)  # system workflows
    assert values(SimpleNamespace(has_permission=lambda code: code == "quality.use")) == (7, 1024)
    assert values(SimpleNamespace(has_permission=lambda code: False)) == (None, None)


def test_quality_backups_wait_for_background_transfers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Phase 34: a backup copy waits while background backups are paused, and, on a location that isn't on this
    server, while its cost restriction, a budget flag or a transfer allowance pauses background work."""
    from sonara.services.quality import backups
    from sonara.services.storage import background, costs

    paused: list[str | None] = [None]
    monkeypatch.setattr(
        background, "blocked_reason", lambda db, kind: paused[0] if kind == "backups" else None
    )
    monkeypatch.setattr(
        costs, "background_block_reason", lambda db, location: "a cost or traffic limit was reached"
    )
    local = SimpleNamespace(provider=SimpleNamespace(kind="local"))
    cloud = SimpleNamespace(provider=SimpleNamespace(kind="s3"))
    assert backups.transfer_paused(None, local) is None  # type: ignore[arg-type]
    assert backups.transfer_paused(None, cloud) == "a cost or traffic limit was reached"  # type: ignore[arg-type]
    paused[0] = f"{background.WAIT_PREFIX}background transfers are paused (budget)."
    assert backups.transfer_paused(None, local) == "background transfers are paused (budget)"  # type: ignore[arg-type]


def test_backup_and_restore_actions_can_wait_for_their_jobs() -> None:
    from sonara.services.flow.nodes import get

    for type_name in ("action.quality.backup", "action.quality.restore"):
        spec = get(type_name)
        assert spec is not None, type_name
        assert {"wait", "wait_timeout"} <= {f.key for f in spec.fields}, type_name
        assert {"quality_job_id", "state", "kind", "result"} <= {p.path for p in spec.produces}, type_name


def test_variant_profile_placeholders_name_a_default_profile() -> None:
    """The variant actions suggest a profile key that exists on a new server (templates copy it)."""
    from sonara.services.flow.nodes import get
    from sonara.services.settings import StreamingSettings

    keys = {p.key for p in StreamingSettings().variant_profiles}
    for type_name in ("action.storage.generate_variant", "action.collection.generate_variants"):
        spec = get(type_name)
        assert spec is not None, type_name
        profile = next(f for f in spec.fields if f.key == "profile")
        assert profile.placeholder in keys, type_name


def test_audio_quality_trusts_measured_bit_depth_over_the_header() -> None:
    from sonara.services.flow.entities import audio_quality

    audio = SimpleNamespace(
        lossless=True, bit_depth=24, sample_rate_hz=44100, bitrate_kbps=None, codec="flac"
    )
    assert audio_quality(audio) == "hires_lossless"  # type: ignore[arg-type]
    padded = SimpleNamespace(lossless=SimpleNamespace(known=True, value=True),
                             effective_bit_depth=SimpleNamespace(provenance="measured", value=16))  # fmt: skip
    assert audio_quality(audio, padded) == "lossless"  # type: ignore[arg-type]
    claimed = SimpleNamespace(lossless=SimpleNamespace(known=True, value=True),
                              effective_bit_depth=SimpleNamespace(provenance="claimed", value=16))  # fmt: skip
    assert audio_quality(audio, claimed) == "hires_lossless"  # type: ignore[arg-type]
    lossy = SimpleNamespace(
        lossless=False, bit_depth=None, sample_rate_hz=44100, bitrate_kbps=192, codec="opus"
    )
    assert audio_quality(lossy) == "high_lossy"  # type: ignore[arg-type]
    assert audio_quality(None) is None


# --- Rewind and request bodies ---------------------------------------------------------------------------------------


def test_rewind_quality_cards_can_be_hidden() -> None:
    from sonara.services.quality.insights import LIBRARY_CARDS, QUALITY_CARDS

    assert set(LIBRARY_CARDS) < set(QUALITY_CARDS) and "quality_listening" in QUALITY_CARDS
    user = SimpleNamespace(preferences=SimpleNamespace(preferences={"rewind": {"hidden_cards": ["quality_formats",
                                                                                                 "nope"]}}))  # fmt: skip
    from sonara.services.rewind import report

    assert report.hidden_cards(user) == {"quality_formats"}  # type: ignore[arg-type]


def test_request_bodies() -> None:
    from sonara.schemas.quality_automation import (
        CollectionUpgradeRequestsIn,
        QualityNotificationsIn,
        QualityReportIn,
    )

    body = CollectionUpgradeRequestsIn()
    assert body.states == ["below_quality", "temporary"] and body.limit == 100 and body.track_ids == []
    with pytest.raises(ValidationError):
        CollectionUpgradeRequestsIn(states=["missing"])  # type: ignore[list-item]
    with pytest.raises(ValidationError):
        QualityNotificationsIn(min_severity="loud")  # type: ignore[arg-type]
    assert QualityNotificationsIn(frequency=None).model_dump(exclude_unset=True) == {"frequency": None}
    assert QualityReportIn().period == "week"


def test_collection_acquisitions_select_through_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.models import MissingRecording
    from sonara.services.collections import acquire
    from sonara.services.quality import candidates

    good = {"url": "a", "authorized": True, "score": 95, "fits": True}
    other = {"url": "b", "authorized": True, "score": 90, "fits": True}
    m = MissingRecording(identity_key="ext:x", title="Mirage", source_candidates=[good, other])
    profile = EffectiveProfile(profile_id=uuid.uuid4(), name="P", version=1, settings={}, source="collection")
    legacy = EffectiveProfile(profile_id=None, name=None, version=0, settings={}, source="collection")
    # without a quality profile (or with legacy keys only): the best match, as before
    assert acquire.select_source(m, None) == acquire.Selection("acquire", good)
    assert acquire.select_source(m, legacy).entry == good
    # without Quality's selection (before QU's part is merged): the best match too (never a guess about quality)
    monkeypatch.delattr(candidates, "select_for_acquisition", raising=False)
    assert acquire.select_source(m, profile) == acquire.Selection("acquire", good)
    answers: dict[str, Any] = {}
    monkeypatch.setattr(candidates, "select_for_acquisition", lambda found, p: answers, raising=False)
    answers.update(decision="temporary", entry=other, alternatives=[], reason=None)
    assert acquire.select_source(m, profile) == acquire.Selection("temporary", other)
    answers.update(
        decision="ask", entry=None, alternatives=[{"entry": other, "tier": None}], reason="Ask first."
    )
    assert acquire.select_source(m, profile) == acquire.Selection("ask", None, "Ask first.", other)
    assert acquire.select_source(m, profile, confirmed=True) == acquire.Selection(
        "temporary", other, "Ask first."
    )
    answers.update(
        decision="none", entry=None, alternatives=[], reason="Nothing at a quality the profile accepts."
    )
    assert acquire.select_source(m, profile).decision == "none"
    assert acquire.select_source(MissingRecording(identity_key="ext:y", title="T", source_candidates=[]),
                                 profile).decision == "none"  # fmt: skip
