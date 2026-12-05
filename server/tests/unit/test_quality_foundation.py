"""Sonara Quality (Phase 36) foundation without a database: the settings group, FFprobe codec normalization, file
facts and their provenance, history and event payload rules, the registries (hook and real-time events, channel,
API-key scopes, template kind, notification category, workspace destination, Celery tasks), the combined media
pass's lead purpose and the small implemented helpers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from sonara.services.library import tags
from sonara.services.library.media_key import computed_version, content_version
from sonara.services.quality import events as quality_events
from sonara.services.quality import facts, history, jobs, spectrogram, tiers
from sonara.services.quality.types import Evaluation, Fact, FileFacts
from sonara.services.settings import QualitySettings, QualityVerificationDepth

# --- settings -----------------------------------------------------------------------------------------------------


def test_everything_automatic_is_off_by_default() -> None:
    s = QualitySettings()
    for name in ("analysis_scan_enabled", "verification_scan_enabled", "monitoring_enabled", "auto_upgrade_enabled",
                 "backup_maintenance_enabled", "automatic_cleanup", "inbox_candidates_to_review",
                 "replace_without_backup_allowed"):  # fmt: skip
        assert getattr(s, name) is False, name
    assert s.replacement_default == "replace_with_backup"
    assert s.digest_frequency == "off" and s.history_days == 0
    assert s.verification == QualityVerificationDepth(acquisition="container", upgrade_candidate="full_decode",
                                                      library_scan="partial_decode", restore="full_decode")  # fmt: skip
    assert s.probe_on_import is True  # a header probe of new files only


@pytest.mark.parametrize(
    "change",
    [
        {"window_start": "25:00"},
        {"window_start": None},  # both or neither
        {"window_start": "02:00", "window_end": "02:00"},
        {"replacement_default": "replace_without_backup"},  # not allowed yet
        {"history_days": 10},
        {"max_concurrency": 0},
        {"verification": {"acquisition": "everything"}},
        {"verification": {"surprise": "container"}},
        {"backup_retention": "forever"},
        {"timezone": "Mars/Olympus"},  # an unknown zone would silently count as UTC
    ],
)
def test_settings_refuse_inconsistent_values(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        QualitySettings.model_validate({**QualitySettings().model_dump(), **change})


def test_settings_accept_consistent_changes() -> None:
    s = QualitySettings.model_validate({**QualitySettings().model_dump(), "window_start": "22:00",
                                        "window_end": "04:30", "replace_without_backup_allowed": True,
                                        "replacement_default": "replace_without_backup", "history_days": 365})  # fmt: skip
    assert s.window_end == "04:30" and s.replacement_default == "replace_without_backup"
    open_window = QualitySettings.model_validate({**QualitySettings().model_dump(), "window_start": None,
                                                  "window_end": None})  # fmt: skip
    assert open_window.window_start is None


# --- codec names (QM14) -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("pcm_s24le", "pcm"), ("pcm_f32le", "pcm"), ("pcm_mulaw", "pcm_mulaw"), ("dsd_lsbf_planar", "dsd"),
     ("wmalossless", "wma_lossless"), ("mp3float", "mp3"), ("aac_latm", "aac"), ("libopus", "opus"), ("FLAC", "flac"),
     ("", "unknown"), (None, "unknown"), ("alac", "alac")],
)  # fmt: skip
def test_ffprobe_codec_names_match_the_scanner(raw: str | None, expected: str) -> None:
    assert tags.normalize_codec(raw) == expected


def test_containers_and_profiles_normalize() -> None:
    assert tags.normalize_container("mov,mp4,m4a,3gp,3g2,mj2") == "mp4"
    assert tags.normalize_container("wv") == "wavpack"
    assert tags.normalize_container("") == "unknown"
    assert tags.normalize_profile("HE-AACv2") == "he_aac_v2"
    assert tags.normalize_profile("LC") == "lc"
    assert tags.normalize_profile("unknown") is None and tags.normalize_profile(None) is None
    assert "pcm" in tags.LOSSLESS_CODECS and "pcm_mulaw" not in tags.LOSSLESS_CODECS
    meta = tags.AudioMetadata(codec="unknown")
    assert meta.lossless_basis is None
    meta.codec = "flac"
    assert meta.lossless and meta.lossless_basis == "codec"


# --- facts and provenance -----------------------------------------------------------------------------------------


def _row(**kw: Any) -> Any:
    values: dict[str, Any] = {
        "id": uuid.uuid4(), "track_id": uuid.uuid4(), "status": "present", "codec": "flac", "container": "flac",
        "codec_profile": None, "bitrate_kbps": None, "bitrate_mode": None, "sample_rate_hz": 44100, "bit_depth": 16,
        "channels": 2, "channel_layout": None, "duration_ms": 200_000, "size_bytes": 25_000_000, "encoder": None,
        "lossless": True, "lossless_basis": "codec", "integrity_status": "unknown", "integrity_level": None,
        "source_key": None, "media_version": "0123456789abcdef",
    }  # fmt: skip
    values.update(kw)
    return SimpleNamespace(**values)


def test_row_facts_say_what_is_claimed_estimated_and_measured() -> None:
    f = facts.from_row(_row())
    assert f.codec == Fact("flac", "claimed", "tags")
    assert f.bitrate_kbps.provenance == "estimated" and f.bitrate_kbps.value == 1000  # 25 MB over 200 s
    assert f.size_bytes.provenance == "measured"
    assert f.lossless == Fact(True, "claimed", "tags") and f.lossless_basis == "codec"
    assert not f.integrity.known
    unknown = facts.from_row(_row(codec="unknown", size_bytes=0, duration_ms=None))
    assert not unknown.codec.known and not unknown.lossless.known and not unknown.bitrate_kbps.known
    decoded = facts.from_row(
        _row(lossless_basis="decoded", integrity_status="ok", integrity_level="full_decode")
    )
    assert decoded.lossless.provenance == "measured" and decoded.integrity == Fact(
        "ok", "measured", "analysis"
    )
    assert facts.from_row(_row(source_key="youtube:video:abc")).provenance_source == "youtube"


def test_analysis_overlays_measured_values_and_overrides() -> None:
    base = facts.from_row(_row(sample_rate_hz=96000, bit_depth=24))
    f = facts.with_analysis(base, measured={"sample_rate_hz": 96000, "bit_depth": 24, "effective_bit_depth": 16,
                                            "integrated_lufs": -9.5},
                            spectral={"cutoff_hz": 16000, "cutoff_confidence": 0.9},
                            authenticity="likely_lossy_origin", authenticity_confidence=0.8)  # fmt: skip
    assert f.sample_rate_hz.provenance == "measured" and f.effective_bit_depth.value == 16
    assert f.spectral_cutoff_hz == Fact(16000, "measured", "analysis", 0.9)
    assert f.authenticity == Fact("likely_lossy_origin", "measured", "analysis", 0.8)
    assert base.sample_rate_hz.provenance == "claimed"  # the input is untouched
    failed = facts.with_analysis(
        base, measured={"bit_depth": 16}, spectral={}, override="no_indicators", ok=False
    )
    assert failed.bit_depth.provenance == "claimed" and failed.authenticity == Fact("no_indicators", "claimed",
                                                                                    "override")  # fmt: skip


def test_candidate_claims_never_count_as_measured() -> None:
    f = facts.from_claims({"codec": "FLAC", "bitrate_kbps": 900, "duration_ms": 200_000, "provider": "Qobuz"})
    assert f.codec == Fact("flac", "claimed", "provider") and f.lossless.value is True
    assert f.size_bytes == Fact(22_500_000, "estimated", "estimate") and f.provenance_source == "qobuz"
    assert facts.from_claims({}).lossless.known is False
    assert facts.estimated_bitrate(None, 1000) is None and facts.estimated_size(320, 0) is None


def test_verified_lossless_needs_a_decode_integrity_and_authenticity() -> None:
    good = FileFacts(lossless=Fact(True, "measured", "analysis"), lossless_basis="decoded",
                     integrity=Fact("ok", "measured", "analysis"), integrity_level="full_decode",
                     authenticity=Fact("no_indicators", "measured", "analysis"))  # fmt: skip
    assert facts.verified_lossless(good)
    for change in ({"lossless_basis": "codec"}, {"integrity_level": "container"},
                   {"integrity": Fact("warnings", "measured")}, {"authenticity": Fact("possible_lossy_origin")},
                   {"provenance_source": "youtube"}):  # fmt: skip
        bad = FileFacts(**{**{f: getattr(good, f) for f in ("lossless", "lossless_basis", "integrity",
                                                             "integrity_level", "authenticity")}, **change})  # fmt: skip
        assert not facts.verified_lossless(bad), change
    summary = good.summary()
    assert summary["lossless"] is True and "path" not in good.to_json()


# --- history and events -------------------------------------------------------------------------------------------


def test_history_actions_are_unique_and_payloads_carry_no_paths() -> None:
    assert len(set(history.ACTIONS)) == len(history.ACTIONS)
    history._no_paths({"name": "x", "nested": [{"count": 2}]})
    for bad in ({"relative_path": "a"}, {"nested": {"signed_url": "u"}}, {"list": [{"backup_path": "p"}]}):
        with pytest.raises(ValueError, match="never stores"):
            history._no_paths(bad)
    assert history._jsonable({"id": uuid.UUID(int=1), "at": datetime(2026, 1, 1, tzinfo=UTC)}) == {
        "id": str(uuid.UUID(int=1)), "at": "2026-01-01T00:00:00+00:00"}  # fmt: skip


def test_event_payloads_refuse_paths_and_secrets_and_cap_id_lists() -> None:
    ids = [uuid.uuid4() for _ in range(quality_events.MAX_IDS + 5)]
    data = quality_events._clean({"track_ids": ids, "track_id": ids[0], "codec": "flac"})
    assert data["count"] == len(ids) and len(data["track_ids"]) == quality_events.MAX_IDS
    assert data["track_id"] == str(ids[0]) and all(isinstance(i, str) for i in data["track_ids"])
    for key in ("path", "backup_path", "url", "download_url", "token", "access_token", "password"):
        with pytest.raises(ValueError, match="never carry"):
            quality_events._clean({key: "x"})


def test_quality_events_are_registered_everywhere() -> None:
    from sonara.api.events_api import CHANNEL_PERMISSIONS
    from sonara.services import events as realtime
    from sonara.services.flow.nodes.triggers import EVENTS
    from sonara.services.modules.manifest import HOOK_EVENTS

    assert len(quality_events.HOOK) == 20 and len(set(quality_events.HOOK)) == 20
    for event in quality_events.HOOK:
        assert HOOK_EVENTS[event] == ("system", "library:read"), event
        info = EVENTS[event]
        assert info.group == "Quality", event
        # Flow resolves a payload's "job_id" to a download: quality payloads say quality_job_id
        assert "job_id" not in info.payload, event
        assert not any(k.endswith(("_path", "_url")) or k in ("path", "url") for k in info.payload), event
    for event in quality_events.REALTIME:
        assert event in realtime.TYPES, event
    assert realtime.CHANNEL_SCOPES["quality"] == "library:read"
    assert CHANNEL_PERMISSIONS["quality"] == "quality.use"
    with pytest.raises(ValueError, match="unknown quality hook event"):
        quality_events.emit(None, "quality.made_up", {})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown quality real-time event"):
        quality_events.publish(None, "quality.made_up", {})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("method", "path", "scope"),
    [("GET", "/api/v1/quality/jobs", "library:read"), ("POST", "/api/v1/quality/jobs/x/cancel", "library:write"),
     ("GET", "/api/v1/audio-files/x/analysis", "library:read"), ("POST", "/api/v1/audio-files/x/verify", "library:write"),
     ("GET", "/api/v1/tracks/x/quality", "library:read"), ("PUT", "/api/v1/tracks/x/quality/profile", "library:write"),
     ("GET", "/api/v1/quality-ish", None)],
)  # fmt: skip
def test_api_keys_cover_the_quality_routes(method: str, path: str, scope: str | None) -> None:
    from sonara.services.api_keys import needed_scope

    assert needed_scope(method, path) == scope


# --- other registries ---------------------------------------------------------------------------------------------


def test_quality_profile_is_a_template_kind() -> None:
    from typing import get_args

    from sonara.services import templates
    from sonara.services.flow.nodes.base import ENTITY_FIELDS
    from sonara.services.flow.portable import STORED_FIELDS
    from sonara.services.modules.registry import TemplateEntry

    assert "quality_profile" in templates.KINDS
    assert templates.PERMISSIONS["quality_profile"] == "quality.use"
    kind_field = TemplateEntry.model_fields["kind"].annotation
    assert "quality_profile" in get_args(kind_field)
    assert "quality_profile" in ENTITY_FIELDS and "quality_profile" in STORED_FIELDS


def test_notification_category_and_workspace_destination() -> None:
    from sonara.services import notifications, workspace

    category = notifications.CATEGORIES["quality"]
    assert category.permission == "quality.use"
    # digests of quality notifications are built (QC); only what a digest counts is held (QD14)
    assert category.digest is True
    assert notifications.DIGEST_DEFAULTS["quality"] == "quality"
    destination = next(d for d in workspace.DESTINATIONS if d.id == "quality")
    assert (destination.group, destination.permission) == ("management", "quality.use")


def test_celery_knows_the_quality_tasks() -> None:
    from sonara.worker import tasks_quality  # noqa: F401 - registers the tasks
    from sonara.worker.app import celery_app

    for name in ("quality.run", "quality.monitor", "quality.backups", "quality.digest", "quality.reconcile",
                 "quality.job"):  # fmt: skip
        assert name in celery_app.tasks, name
    assert celery_app.conf.task_routes["quality.run"] == {"queue": "analysis"}
    assert jobs.queue_for("analyze") == "analysis" and jobs.queue_for("upgrade") == "default"
    with pytest.raises(ValueError, match="unknown quality job kind"):
        jobs.handler("made_up")
    with pytest.raises(ValueError, match="unknown quality job kind"):
        jobs.confirmer("made_up")


def test_combined_passes_follow_the_strictest_purpose() -> None:
    from sonara.services.storage import media

    assert media.lead_purpose(["prefetch", "quality", "integrity"]) == "quality"
    assert media.lead_purpose(["variant", "prefetch"]) == "variant"
    assert media.lead_purpose(["read"]) == "read"
    for purpose in ("quality", "integrity", "spectrogram"):
        assert purpose in media.ANALYSIS_PURPOSES and purpose in media.BACKGROUND_PURPOSES
    with pytest.raises(ValueError, match="at least one purpose"):
        media.lead_purpose([])


def test_tier_minimums_and_spectrogram_keys() -> None:
    def evaluation(compliance: str, assessable: bool = True) -> Evaluation:
        return Evaluation(profile_id=None, profile_version=None, tier=None, desired=None,
                          compliance=compliance, assessable=assessable)  # type: ignore[arg-type]  # fmt: skip

    assert tiers.meets(evaluation("preferred"), minimum="acceptable")
    assert tiers.meets(evaluation("temporary"), minimum="temporary")
    assert not tiers.meets(evaluation("temporary"), minimum="acceptable")
    assert not tiers.meets(evaluation("preferred", assessable=False))
    with pytest.raises(ValueError, match="unknown minimum"):
        tiers.meets(evaluation("preferred"), minimum="below_minimum")
    audio = SimpleNamespace(id=uuid.UUID(int=7), media_version="00ff00ff00ff00ff", content_hash=None)
    assert (
        spectrogram.cache_key(audio)
        == f"{uuid.UUID(int=7).hex}.00ff00ff00ff00ff.a{spectrogram.ALGORITHM_VERSION}.full.1200x400.png"
    )  # type: ignore[arg-type]
    assert ".1000-end." in spectrogram.cache_key(audio, start_ms=1000)  # type: ignore[arg-type]


def test_media_keys_read_the_frozen_version() -> None:
    audio = SimpleNamespace(content_hash=None, object_etag=None, size_bytes=100,
                            mtime=datetime(2026, 1, 1, tzinfo=UTC), media_version=None)  # fmt: skip
    formula = computed_version(audio)  # type: ignore[arg-type]
    assert content_version(audio) == formula  # type: ignore[arg-type]
    audio.media_version = formula
    audio.content_hash = bytes(range(32))  # a checksum appears later
    assert content_version(audio) == formula  # type: ignore[arg-type]
    assert computed_version(audio) == bytes(range(32)).hex()[:16]  # type: ignore[arg-type]
