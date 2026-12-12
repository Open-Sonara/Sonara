"""QP: quality profiles (§52.10, §52.14) and the effective profile of a recording (decisions 2, 3).

``quality_profiles.settings`` is validated here (:func:`validate_settings`): ordered ``tiers`` with per-codec rules
(codec families, bitrate floors compared only within a codec, sample rate and bit depth ranges, lossless or verified
lossless, channels; each tier has ``key``, ``label``, ``kind`` of ``TIER_KINDS``), ``fallback`` (``mode`` of
:data:`FALLBACK_MODES`), ``monitoring``, ``improvement``, ``mastering``, ``integrity_min``, ``authenticity_min``,
``replacement`` (one of ``QualityReplacement``) and ``retention`` (a backup retention policy reference). The top-level
keys are :data:`SETTINGS_KEYS`. ``version`` bumps on every change. Personal profiles (``scope`` "personal",
``owner_id``) need ``quality.use``; system ones ``quality.manage``. Officials (:data:`OFFICIAL_KEYS`, ``official_key``
set, ``origin`` "official") are read-only and editable as copies. Imported and template profiles carry
``needs_review`` until a person reviews them, and aren't used for decisions meanwhile.

The settings document (every key present after validation; ``None`` means "the server's default")::

    tiers: [{key, label, kind, rules: [{codecs, lossless, verified, min_bitrate_kbps: {codec: kbps},
             min_sample_rate_hz, max_sample_rate_hz, min_bit_depth, max_bit_depth, min_channels, max_channels,
             max_size_mb}]}]                       # 1-12 tiers, best first; rules are alternatives
    fallback: {mode, minimum_tier}                 # minimum_tier: the lowest permitted tier's key (None: kinds decide)
    monitoring: {enabled, policy, target_tier, max_attempts}   # target_tier: the desired tier (None: first preferred)
    improvement: {min_tier_steps, bitrate_step_pct, integrity, compatibility, require_approval}
    mastering: {preference, cross_mastering}       # cross_mastering "ask" (a person decides) or "never"
    integrity_min: any | not_failed | verified | decoded
    authenticity_min: any | not_suspected | no_indicators
    replacement: QualityReplacement | None        # None: quality.replacement_default
    retention: {policy, days, keep_versions, protection}   # each None: the quality settings' backup defaults

Resolution (:func:`effective`): track → album → artist (primary) → genre (assignment priority, then genre name) →
library root → server default, whole profile, ``{profile, source, limited}`` like ``collections/monitoring.py``.
Only shared levels (``EffectiveProfile.shared``) drive shared replacement; a person's own profile and collection
profiles drive compliance display and upgrade requests only. A person chooses their own profile for display with
:func:`set_personal` (``user_preferences.preferences["quality"]["profile_id"]``).

Officials are created lazily (:func:`ensure_official` runs before listing and reading), so a server that never opens
Quality has no profile rows and its housekeeping pass stays skipped.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import QualityProfile, QualityProfileAssignment
from sonara.services.quality import history, tiers
from sonara.services.quality.base import settings as quality_settings
from sonara.services.quality.types import EffectiveProfile
from sonara.services.settings import QualityReplacement, QualityRetention

if TYPE_CHECKING:
    from sonara.models import User

OFFICIAL_KEYS = (
    "strict_audiophile",
    "flexible_audiophile",
    "balanced_listener",
    "storage_efficient",
    "original_preservation",
    "archival",
    "hybrid_cloud",
    "data_saver",
)
SETTINGS_KEYS = ("tiers", "fallback", "monitoring", "improvement", "mastering", "integrity_min", "authenticity_min",
                 "replacement", "retention")  # fmt: skip
# §52.12's fallback behaviours, as ``settings.fallback.mode``.
FALLBACK_MODES = ("strict", "acceptable", "temporary", "ask", "best_available", "existing_only")
# Collections' official profiles reference these quality officials (decisions 13).
COLLECTION_OFFICIALS = {"audiophile": "flexible_audiophile", "minimal_storage": "storage_efficient",
                        "cloud_streaming": "hybrid_cloud"}  # fmt: skip
MONITORING_POLICIES = (
    "until_preferred",
    "stop_on_acceptable",
    "preferred_mastering",
    "significant_only",
    "never",
)
INTEGRITY_MINIMUMS = ("any", "not_failed", "verified", "decoded")
AUTHENTICITY_MINIMUMS = ("any", "not_suspected", "no_indicators")
MASTERING_PREFERENCES = ("keep_current", "original", "remastered", "any")
FORMAT = "sonara.quality_profile"
FORMAT_VERSION = 1
MAX_BYTES = 64 * 1024
MAX_PROFILES = 100  # personal profiles per person
PREVIEW_ID = uuid.UUID(int=0)  # the stand-in id of settings being previewed (never stored)
# audio.preferred_formats → codec families (m4a is AAC here; ALAC is its own format)
FORMAT_FAMILIES = {"flac": "flac", "alac": "alac", "wav": "pcm", "opus": "opus", "ogg": "vorbis", "m4a": "aac",
                   "aac": "aac", "mp3": "mp3"}  # fmt: skip
# A common guideline for transparent lossy encodes (not a measurement, never used to compare codecs): shown next to
# bitrate floors in the editor and used for the default profile's floors.
BITRATE_GUIDELINE = {"opus": 128, "aac": 192, "he_aac": 64, "he_aac_v2": 48, "vorbis": 192, "mp3": 224, "wma": 192,
                     "mpc": 170, "ac3": 384, "eac3": 256, "dts": 768}  # fmt: skip
_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

# --- the settings schema -------------------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rule(_Strict):
    codecs: list[str] = Field(default_factory=list, max_length=len(tiers.CODEC_FAMILIES))
    lossless: bool | None = None
    verified: bool = False
    min_bitrate_kbps: dict[str, int] = Field(default_factory=dict)
    min_sample_rate_hz: int | None = Field(default=None, ge=8_000, le=768_000)
    max_sample_rate_hz: int | None = Field(default=None, ge=8_000, le=768_000)
    min_bit_depth: int | None = Field(default=None, ge=8, le=64)
    max_bit_depth: int | None = Field(default=None, ge=8, le=64)
    min_channels: int | None = Field(default=None, ge=1, le=16)
    max_channels: int | None = Field(default=None, ge=1, le=16)
    max_size_mb: int | None = Field(default=None, ge=1, le=100_000)


class Tier(_Strict):
    key: str = Field(min_length=1, max_length=32)
    label: str = Field(min_length=1, max_length=60)
    kind: Literal["preferred", "acceptable", "temporary", "emergency", "rejected"]
    rules: list[Rule] = Field(min_length=1, max_length=8)


class Fallback(_Strict):
    mode: Literal["strict", "acceptable", "temporary", "ask", "best_available", "existing_only"] = "temporary"
    minimum_tier: str | None = None


class Monitoring(_Strict):
    enabled: bool = False
    policy: Literal["until_preferred", "stop_on_acceptable", "preferred_mastering", "significant_only",
                    "never"] = "until_preferred"  # fmt: skip
    target_tier: str | None = None
    max_attempts: int | None = Field(default=None, ge=1, le=1000)


class ImprovementRules(_Strict):
    min_tier_steps: int = Field(default=1, ge=1, le=10)
    bitrate_step_pct: int | None = Field(default=50, ge=10, le=400)
    integrity: bool = True
    compatibility: bool = True
    require_approval: bool = False


class Mastering(_Strict):
    preference: Literal["keep_current", "original", "remastered", "any"] = "keep_current"
    cross_mastering: Literal["ask", "never"] = "ask"


class Retention(_Strict):
    policy: QualityRetention | None = None
    days: int | None = Field(default=None, ge=1, le=36_500)
    keep_versions: int | None = Field(default=None, ge=1, le=100)
    protection: Literal["protected", "standard"] | None = None


class ProfileSettings(_Strict):
    tiers: list[Tier] = Field(min_length=1, max_length=12)
    fallback: Fallback = Field(default_factory=Fallback)
    monitoring: Monitoring = Field(default_factory=Monitoring)
    improvement: ImprovementRules = Field(default_factory=ImprovementRules)
    mastering: Mastering = Field(default_factory=Mastering)
    integrity_min: Literal["any", "not_failed", "verified", "decoded"] = "not_failed"
    authenticity_min: Literal["any", "not_suspected", "no_indicators"] = "not_suspected"
    replacement: QualityReplacement | None = None
    retention: Retention = Field(default_factory=Retention)


def _fields(exc: ValidationError, prefix: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for err in exc.errors():
        name = ".".join([prefix, *(str(p) for p in err["loc"])])
        out.setdefault(name, []).append(str(err["msg"]).removeprefix("Value error, "))
    return out


def _check_rule(rule: dict[str, Any], path: str, errors: dict[str, list[str]]) -> None:
    def bad(field: str, message: str) -> None:
        errors.setdefault(f"{path}.{field}", []).append(message)

    codecs: list[str] = rule["codecs"]
    unknown = [c for c in codecs if c not in tiers.CODEC_FAMILIES]
    if unknown:
        bad("codecs", f"unknown formats: {', '.join(unknown)}")
    if len(set(codecs)) != len(codecs):
        bad("codecs", "a format is listed twice")
    lossless_only = codecs and all(c in tiers.LOSSLESS_FAMILIES for c in codecs)
    lossy_only = codecs and all(c in tiers.LOSSY_FAMILIES for c in codecs)
    if rule["verified"] and rule["lossless"] is False:
        bad("verified", "verified lossless needs lossless audio")
    if rule["verified"] and lossy_only:
        bad("verified", "verified lossless needs a lossless format")
    if rule["lossless"] is True and lossy_only:
        bad("lossless", "these formats are all lossy")
    if rule["lossless"] is False and lossless_only:
        bad("lossless", "these formats are all lossless")
    for codec, kbps in rule["min_bitrate_kbps"].items():
        if codec not in tiers.LOSSY_FAMILIES:
            bad("min_bitrate_kbps", f"a bitrate floor is for a lossy format, not {codec}")
        elif codecs and codec not in codecs:
            bad("min_bitrate_kbps", f"{codec} isn't one of this rule's formats (bitrates are compared within a "
                                    "codec)")  # fmt: skip
        if not isinstance(kbps, int) or not 8 <= kbps <= 2000:
            bad("min_bitrate_kbps", f"the floor for {codec} must be 8 to 2000 kbps")
    for low, high, what in (("min_sample_rate_hz", "max_sample_rate_hz", "sample rate"),
                            ("min_bit_depth", "max_bit_depth", "bit depth"),
                            ("min_channels", "max_channels", "channels")):  # fmt: skip
        if rule[low] is not None and rule[high] is not None and rule[low] > rule[high]:
            bad(low, f"the minimum {what} is above the maximum")


def validate_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """The normalized settings document; ``ValidationFailed`` with field paths (``settings.tiers.0.codecs`` …)."""
    return _validate(settings, prefix="settings")


def _validate(raw: Any, *, prefix: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValidationFailed({prefix: ["an object with tiers"]})
    try:
        parsed = ProfileSettings.model_validate(raw)
    except ValidationError as exc:
        raise ValidationFailed(_fields(exc, prefix)) from exc
    data = parsed.model_dump(mode="json")
    errors: dict[str, list[str]] = {}
    keys: list[str] = []
    for index, tier in enumerate(data["tiers"]):
        path = f"{prefix}.tiers.{index}"
        tier["key"] = tier["key"].strip().lower()
        tier["label"] = tier["label"].strip()
        if not _KEY.fullmatch(tier["key"]):
            errors.setdefault(f"{path}.key", []).append("lower-case letters, digits, - and _ (up to 32)")
        if not tier["label"]:
            errors.setdefault(f"{path}.label", []).append("enter a name")
        if tier["key"] in keys:
            errors.setdefault(f"{path}.key", []).append("another tier has this key")
        keys.append(tier["key"])
        for number, rule in enumerate(tier["rules"]):
            rule["codecs"] = [str(c).strip().lower() for c in rule["codecs"]]
            rule["min_bitrate_kbps"] = {
                str(k).strip().lower(): v for k, v in rule["min_bitrate_kbps"].items()
            }
            _check_rule(rule, f"{path}.rules.{number}", errors)
    usable = [t["key"] for t in data["tiers"] if t["kind"] != "rejected"]
    if not usable:
        errors.setdefault(f"{prefix}.tiers", []).append("at least one tier must accept audio (not rejected)")
    rank = {key: i for i, key in enumerate(keys)}
    minimum, target = data["fallback"]["minimum_tier"], data["monitoring"]["target_tier"]
    for value, path in (
        (minimum, f"{prefix}.fallback.minimum_tier"),
        (target, f"{prefix}.monitoring.target_tier"),
    ):
        if value is not None and value not in usable:
            errors.setdefault(path, []).append("choose one of the profile's tiers that accepts audio")
    if minimum in rank and target in rank and rank[target] > rank[minimum]:
        errors.setdefault(f"{prefix}.monitoring.target_tier", []).append(
            "the desired tier must be at or above the minimum tier"
        )
    if errors:
        raise ValidationFailed(errors)
    return data


# --- defaults and officials ----------------------------------------------------------------------------------------


def _families(formats: list[str]) -> list[str]:
    return list(dict.fromkeys(FORMAT_FAMILIES[f] for f in formats if f in FORMAT_FAMILIES))


def _settings_from(formats: list[str]) -> dict[str, Any]:
    families = _families(formats)
    lossless = [f for f in families if f in tiers.LOSSLESS_FAMILIES] or ["flac", "alac"]
    lossy = [f for f in families if f in tiers.LOSSY_FAMILIES] or ["opus", "aac", "mp3"]
    fallback_floor = {"opus": 96, "aac": 128, "vorbis": 128, "mp3": 192}
    return {
        "tiers": [
            {"key": "lossless", "label": "Lossless", "kind": "preferred",
             "rules": [{"codecs": lossless, "lossless": True}]},
            {"key": "high", "label": "High-quality lossy", "kind": "acceptable",
             "rules": [{"codecs": lossy, "min_bitrate_kbps": {c: BITRATE_GUIDELINE[c] for c in lossy}}]},
            {"key": "fallback", "label": "Lower-quality lossy", "kind": "temporary",
             "rules": [{"codecs": lossy, "min_bitrate_kbps": {c: fallback_floor.get(c, 128) for c in lossy}}]},
        ],
        "fallback": {"mode": "temporary"},
    }  # fmt: skip


def default_settings(db: Session) -> dict[str, Any]:
    """A new profile's settings, its codec order seeded from ``audio.preferred_formats`` (QM29)."""
    from sonara.services.settings import AudioSettings, get_group

    formats = [str(f) for f in get_group(db, "audio", AudioSettings).preferred_formats]
    return validate_settings(_settings_from(formats))


_LOSSY_HIGH = {"opus": 128, "aac": 192, "vorbis": 192, "mp3": 224}
_LOSSY_FAIR = {"opus": 96, "aac": 128, "vorbis": 128, "mp3": 160}
_LOSSY_LOW = {"opus": 64, "aac": 96, "vorbis": 96, "mp3": 128}


def _lossy(floors: dict[str, int]) -> dict[str, Any]:
    return {"codecs": list(floors), "min_bitrate_kbps": dict(floors)}


_RARE_LOSSLESS = ("Automatic lossless upgrades are rare: the sources Sonara may download from automatically are "
                  "mostly lossy, so genuine lossless files usually arrive through the Inbox.")  # fmt: skip

OFFICIAL: dict[str, tuple[str, str, dict[str, Any]]] = {
    "strict_audiophile": ("Strict Audiophile",
                          "Verified lossless only: lossy fallbacks are rejected, masterings are never swapped and "
                          "integrity must be checked by decoding. A lossless file counts once an analysis and a decode "
                          "check have verified it. " + _RARE_LOSSLESS,
                          {"tiers": [{"key": "verified", "label": "Verified lossless", "kind": "preferred",
                                      "rules": [{"lossless": True, "verified": True}]}],
                           "fallback": {"mode": "strict"},
                           "monitoring": {"enabled": True, "policy": "until_preferred"},
                           "improvement": {"bitrate_step_pct": None, "require_approval": True},
                           "mastering": {"preference": "keep_current", "cross_mastering": "never"},
                           "integrity_min": "decoded", "authenticity_min": "no_indicators",
                           "replacement": "replace_with_backup"}),
    "flexible_audiophile": ("Flexible Audiophile",
                            "Prefers verified lossless, accepts unverified lossless, and keeps high-quality lossy "
                            "files as temporary fallbacks while monitoring for verified lossless. " + _RARE_LOSSLESS,
                            {"tiers": [{"key": "verified", "label": "Verified lossless", "kind": "preferred",
                                        "rules": [{"lossless": True, "verified": True}]},
                                       {"key": "lossless", "label": "Lossless", "kind": "acceptable",
                                        "rules": [{"lossless": True}]},
                                       {"key": "lossy-high", "label": "High-quality lossy", "kind": "temporary",
                                        "rules": [_lossy(_LOSSY_HIGH)]}],
                             "fallback": {"mode": "temporary"},
                             "monitoring": {"enabled": True, "policy": "until_preferred", "target_tier": "verified"},
                             "improvement": {"bitrate_step_pct": None},
                             "mastering": {"preference": "keep_current", "cross_mastering": "ask"},
                             "integrity_min": "not_failed", "authenticity_min": "not_suspected",
                             "replacement": "replace_with_backup"}),
    "balanced_listener": ("Balanced Listener",
                          "Modern efficient codecs and high-quality MP3 or AAC count as good; an upgrade must be a "
                          "meaningful step, not just a higher number.",
                          {"tiers": [{"key": "good", "label": "Lossless or high-quality lossy", "kind": "preferred",
                                      "rules": [{"lossless": True}, _lossy(_LOSSY_HIGH)]},
                                     {"key": "fair", "label": "Good lossy", "kind": "acceptable",
                                      "rules": [_lossy(_LOSSY_FAIR)]},
                                     {"key": "low", "label": "Low-bitrate lossy", "kind": "temporary",
                                      "rules": [_lossy(_LOSSY_LOW)]}],
                           "fallback": {"mode": "best_available"},
                           "monitoring": {"enabled": False, "policy": "significant_only"},
                           "improvement": {"min_tier_steps": 1, "bitrate_step_pct": 50},
                           "mastering": {"preference": "any", "cross_mastering": "ask"},
                           "integrity_min": "not_failed", "authenticity_min": "any"}),
    "storage_efficient": ("Storage Efficient",
                          "Prefers efficient codecs such as Opus within a file size limit. Originals you already own "
                          "are kept: a smaller copy is added beside them, never in their place.",
                          {"tiers": [{"key": "efficient", "label": "Efficient (Opus, AAC)", "kind": "preferred",
                                      "rules": [{"codecs": ["opus", "aac"], "min_bitrate_kbps": {"opus": 96, "aac": 128},
                                                 "max_size_mb": 20}]},
                                     {"key": "other-lossy", "label": "Other lossy", "kind": "acceptable",
                                      "rules": [{"codecs": ["vorbis", "mp3"], "min_bitrate_kbps": {"vorbis": 128,
                                                                                                   "mp3": 160},
                                                 "max_size_mb": 20}]},
                                     {"key": "originals", "label": "Larger originals", "kind": "acceptable",
                                      "rules": [{}]}],
                           "fallback": {"mode": "best_available"},
                           "monitoring": {"enabled": False, "policy": "significant_only"},
                           "improvement": {"bitrate_step_pct": None, "compatibility": False},
                           "mastering": {"preference": "any", "cross_mastering": "ask"},
                           "integrity_min": "not_failed", "authenticity_min": "any", "replacement": "keep_both"}),
    "original_preservation": ("Original Preservation",
                              "Keeps every original file as it is: nothing is converted or replaced. Playback-friendly "
                              "copies come from Sonara Storage's streaming variants (Settings → Storage → "
                              "Streaming), which this profile relies on.",
                              {"tiers": [{"key": "original", "label": "Original", "kind": "preferred",
                                          "rules": [{}]}],
                               "fallback": {"mode": "existing_only"},
                               "monitoring": {"enabled": False, "policy": "never"},
                               "improvement": {"bitrate_step_pct": None, "compatibility": False},
                               "mastering": {"preference": "keep_current", "cross_mastering": "never"},
                               "integrity_min": "not_failed", "authenticity_min": "any",
                               "replacement": "never_replace"}),
    "archival": ("Archival",
                 "Preserves verified originals, their provenance and protected backup copies. Nothing is replaced: a "
                 "better file is kept beside the original. Backups go where Sonara Storage routes audio backups.",
                 {"tiers": [{"key": "verified", "label": "Verified lossless", "kind": "preferred",
                             "rules": [{"lossless": True, "verified": True}]},
                            {"key": "lossless", "label": "Lossless", "kind": "acceptable",
                             "rules": [{"lossless": True}]},
                            {"key": "original", "label": "Lossy original", "kind": "acceptable", "rules": [{}]}],
                  "fallback": {"mode": "existing_only"},
                  "monitoring": {"enabled": False, "policy": "preferred_mastering"},
                  "improvement": {"bitrate_step_pct": None, "require_approval": True},
                  "mastering": {"preference": "original", "cross_mastering": "never"},
                  "integrity_min": "verified", "authenticity_min": "not_suspected", "replacement": "keep_both",
                  "retention": {"policy": "preserve_originals", "protection": "protected"}}),
    "hybrid_cloud": ("Hybrid Cloud",
                     "Original-quality files stay on local storage; optimized playback copies for the cloud come from "
                     "Sonara Storage, which this profile relies on: streaming variants (Settings → Storage → "
                     "Streaming) and a replication rule that copies audio to a cloud location.",
                     {"tiers": [{"key": "lossless", "label": "Lossless", "kind": "preferred",
                                 "rules": [{"lossless": True}]},
                                {"key": "lossy-high", "label": "High-quality lossy", "kind": "acceptable",
                                 "rules": [_lossy(_LOSSY_HIGH)]},
                                {"key": "lossy", "label": "Lossy", "kind": "temporary",
                                 "rules": [_lossy(_LOSSY_LOW)]}],
                      "fallback": {"mode": "temporary"},
                      "monitoring": {"enabled": False, "policy": "until_preferred"},
                      "mastering": {"preference": "keep_current", "cross_mastering": "ask"},
                      "integrity_min": "not_failed", "authenticity_min": "not_suspected",
                      "replacement": "replace_with_backup"}),
    "data_saver": ("Data Saver",
                   "Keeps the higher-quality originals you have and plays compact copies away from home. It relies on "
                   "Sonara Storage's streaming variants with a data saver variant (Settings → Storage → Streaming) and "
                   "on the remote streaming quality in playback settings.",
                   {"tiers": [{"key": "original", "label": "Original", "kind": "preferred", "rules": [{}]}],
                    "fallback": {"mode": "existing_only"},
                    "monitoring": {"enabled": False, "policy": "never"},
                    "improvement": {"bitrate_step_pct": None},
                    "mastering": {"preference": "any", "cross_mastering": "ask"},
                    "integrity_min": "not_failed", "authenticity_min": "any", "replacement": "never_replace"}),
}  # fmt: skip


def ensure_official(db: Session) -> None:
    """Create or update the eight official profiles (idempotent; called at startup and before listing)."""
    from sqlalchemy.dialects.postgresql import insert

    current = {p.official_key: p for p in db.scalars(select(QualityProfile).where(
        QualityProfile.official_key.in_(list(OFFICIAL))))}  # fmt: skip
    changed = False
    for key, (name, description, data) in OFFICIAL.items():
        clean = validate_settings(data)
        row = current.get(key)
        if row is None:
            db.execute(insert(QualityProfile).values(
                id=uuid.uuid4(), owner_id=None, scope="system", name=name, description=description, settings=clean,
                official_key=key, origin="official", needs_review=False, version=1,
            ).on_conflict_do_nothing(index_elements=[QualityProfile.official_key],
                                     index_where=QualityProfile.official_key.isnot(None)))  # fmt: skip
            changed = True
        elif (row.name, row.description, row.settings, row.scope) != (name, description, clean, "system"):
            settings_changed = row.settings != clean
            row.name, row.description, row.settings, row.scope, row.owner_id = (
                name,
                description,
                clean,
                "system",
                None,
            )
            row.version += 1
            if settings_changed:
                from sonara.services.quality import status

                status.mark_all_dirty(db, profile_id=row.id)
            changed = True
    if changed:
        db.flush()


def relies_on(db: Session, profile: QualityProfile) -> list[dict[str, Any]]:
    """The storage and playback settings an official profile relies on, and whether each is on (§52.14: Hybrid
    Cloud, Data Saver and the preservation profiles can't create variants or backups by themselves)."""
    from sonara.models import StorageRoutingRule
    from sonara.services.settings import StreamingSettings, get_group

    key = profile.official_key
    if key not in ("hybrid_cloud", "data_saver", "original_preservation", "archival"):
        return []
    streaming = get_group(db, "storage_streaming", StreamingSettings)
    out: list[dict[str, Any]] = []
    if key in ("hybrid_cloud", "data_saver", "original_preservation"):
        out.append({"key": "storage_streaming.variants_enabled", "label": "Streaming variants (Settings → Storage → "
                    "Streaming)", "on": streaming.variants_enabled})  # fmt: skip
    if key == "hybrid_cloud":
        rule = db.scalar(select(func.count()).select_from(StorageRoutingRule).where(
            StorageRoutingRule.enabled.is_(True), StorageRoutingRule.content_type.in_(("audio", "lossless")),
            StorageRoutingRule.action.in_(("replicate", "migrate"))))  # fmt: skip
        out.append({"key": "storage.routing.audio", "label": "A routing rule that copies audio to another location "
                    "(Settings → Storage → Rules)", "on": bool(rule)})  # fmt: skip
    if key == "data_saver":
        saver = any(p.enabled and p.quality == "data_saver" for p in streaming.variant_profiles)
        out.append({"key": "storage_streaming.variant_profiles.data_saver", "label": "A data saver variant profile "
                    "(Settings → Storage → Streaming)", "on": saver})  # fmt: skip
    if key == "archival":
        rule = db.scalar(select(func.count()).select_from(StorageRoutingRule).where(
            StorageRoutingRule.enabled.is_(True), StorageRoutingRule.content_type == "audio_backups"))  # fmt: skip
        out.append({"key": "storage.routing.audio_backups", "label": "A routing rule for audio backups (Settings → "
                    "Storage → Rules)", "on": bool(rule)})  # fmt: skip
    return out


# --- reading -------------------------------------------------------------------------------------------------------


def _visible_to(user: User, profile: QualityProfile) -> bool:
    return profile.scope == "system" or profile.owner_id == user.id


def editable(user: User, profile: QualityProfile) -> bool:
    """Whether the person may change (or delete) the profile."""
    if profile.official_key is not None:
        return False
    if profile.scope == "system":
        return user.has_permission("quality.manage")
    return profile.owner_id == user.id


def visible(db: Session, user: User) -> list[QualityProfile]:
    """Officials, system profiles and the user's own personal ones."""
    ensure_official(db)
    rows = list(db.scalars(select(QualityProfile).where(
        (QualityProfile.scope == "system") | (QualityProfile.owner_id == user.id))))  # fmt: skip
    order = {key: i for i, key in enumerate(OFFICIAL_KEYS)}
    rows.sort(key=lambda p: (p.official_key is None, order.get(p.official_key or "", 99), p.scope != "system",
                             p.name.lower(), str(p.id)))  # fmt: skip
    return rows


def get(db: Session, user: User, profile_id: uuid.UUID) -> QualityProfile:
    """A profile the user may see; 404 otherwise."""
    profile = db.get(QualityProfile, profile_id)
    if profile is None or not _visible_to(user, profile):
        raise NotFound("Quality profile not found.")
    return profile


def usage(db: Session, profile_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """How many assignments use each profile."""
    if not profile_ids:
        return {}
    rows = db.execute(select(QualityProfileAssignment.profile_id, func.count()).where(
        QualityProfileAssignment.profile_id.in_(profile_ids)).group_by(QualityProfileAssignment.profile_id))  # fmt: skip
    return {pid: int(n) for pid, n in rows}


def out(db: Session, user: User, profile: QualityProfile, *, used_by: int | None = None) -> dict[str, Any]:
    """A profile as the API shows it (``ProfileOut``)."""
    if used_by is None:
        used_by = usage(db, [profile.id]).get(profile.id, 0)
    return {
        "id": profile.id, "name": profile.name, "description": profile.description, "scope": profile.scope,
        "origin": profile.origin, "official_key": profile.official_key, "official": profile.official_key is not None,
        "needs_review": profile.needs_review, "reviewed_at": profile.reviewed_at, "editable": editable(user, profile),
        "version": profile.version, "owner_id": profile.owner_id, "settings": dict(profile.settings or {}),
        "used_by": used_by, "relies_on": relies_on(db, profile), "created_at": profile.created_at,
        "updated_at": profile.updated_at,
    }  # fmt: skip


def options(db: Session, user: User) -> dict[str, Any]:
    """What the profile editor offers (``ProfileOptions``)."""
    from typing import get_args

    return {
        "codecs": [{"key": c, "label": tiers.CODEC_LABELS.get(c, c), "lossless": c in tiers.LOSSLESS_FAMILIES,
                    "guideline_kbps": BITRATE_GUIDELINE.get(c)} for c in tiers.CODEC_FAMILIES],
        "tier_kinds": ["preferred", "acceptable", "temporary", "emergency", "rejected"],
        "fallback_modes": list(FALLBACK_MODES),
        "monitoring_policies": list(MONITORING_POLICIES),
        "integrity_minimums": list(INTEGRITY_MINIMUMS),
        "authenticity_minimums": list(AUTHENTICITY_MINIMUMS),
        "mastering_preferences": list(MASTERING_PREFERENCES),
        "replacements": list(get_args(QualityReplacement)),
        "retentions": list(get_args(QualityRetention)),
        "can_manage": user.has_permission("quality.manage"),
        "replace_without_backup_allowed": quality_settings(db).replace_without_backup_allowed,
        "max_tiers": 12,
        "max_rules": 8,
    }  # fmt: skip


# --- changing ------------------------------------------------------------------------------------------------------


def _need_manager(user: User, what: str) -> None:
    if not user.has_permission("quality.manage"):
        raise Forbidden(f"Only quality managers can {what}.", details={"missing": ["quality.manage"]})


def _changeable(user: User, profile: QualityProfile) -> None:
    if profile.official_key is not None:
        raise Conflict("Official profiles can't be changed. Copy one to make it yours.",
                       details={"reason": "official_profile"})  # fmt: skip
    if profile.scope == "system":
        _need_manager(user, "change profiles everyone shares")
    elif profile.owner_id != user.id:
        raise NotFound("Quality profile not found.")


def _room(db: Session, user: User) -> None:
    count = db.scalar(
        select(func.count()).select_from(QualityProfile).where(QualityProfile.owner_id == user.id)
    )
    if (count or 0) >= MAX_PROFILES:
        raise Conflict(f"You can have at most {MAX_PROFILES} quality profiles.", details={"reason": "limit"})


def _name(value: str | None) -> str:
    name = (value or "").strip()[:100]
    if not name:
        raise ValidationFailed({"name": ["enter a name"]})
    return name


def _summary(profile: QualityProfile) -> dict[str, Any]:
    return {
        "profile_id": str(profile.id),
        "name": profile.name,
        "scope": profile.scope,
        "version": profile.version,
    }


def create(db: Session, user: User, *, name: str, settings: dict[str, Any], scope: str = "personal",
           description: str | None = None) -> QualityProfile:  # fmt: skip
    """A new profile (``scope`` "system" needs ``quality.manage``); history ``profile_created``."""
    if scope == "system":
        _need_manager(user, "make profiles everyone shares")
    data = validate_settings(settings)
    title = _name(name)
    if scope == "personal":
        _room(db, user)
    profile = QualityProfile(owner_id=None if scope == "system" else user.id, created_by_id=user.id, scope=scope,
                             name=title, description=(description or "").strip()[:1000] or None, settings=data,
                             origin="user", version=1)  # fmt: skip
    db.add(profile)
    db.flush()
    history.record(db, "profile_created", actor=user, details=_summary(profile))
    return profile


def update(db: Session, user: User, profile: QualityProfile, *, name: str | None = None,
           description: str | None = None, settings: dict[str, Any] | None = None) -> QualityProfile:  # fmt: skip
    """Change a profile (officials are read-only: 409), bump ``version``, mark the recordings it governs dirty
    (``status.mark_all_dirty(db, profile_id=…)``); history ``profile_changed``."""
    from sonara.services.quality import status

    _changeable(user, profile)
    from sonara.services.vault import revisions_config

    revisions_config.capture_quality_profile(db, profile, user)
    changed: list[str] = []
    if name is not None and _name(name) != profile.name:
        profile.name = _name(name)
        changed.append("name")
    if description is not None:
        text = description.strip()[:1000] or None
        if text != profile.description:
            profile.description = text
            changed.append("description")
    settings_changed = False
    if settings is not None:
        data = validate_settings(settings)
        if data != (profile.settings or {}):
            profile.settings = data
            settings_changed = True
            changed.append("settings")
    if not changed:
        return profile
    profile.version += 1
    profile.updated_at = utcnow()
    db.flush()
    if settings_changed:
        status.mark_all_dirty(db, profile_id=profile.id)
        status.schedule(db, user)
    history.record(db, "profile_changed", actor=user, details={**_summary(profile), "changed": changed})
    return profile


def delete(db: Session, user: User, profile: QualityProfile) -> None:
    """Delete a non-official profile (its assignments go; affected status rows dirty); history ``profile_deleted``."""
    from sonara.services.quality import status
    from sonara.services.vault import recycle

    _changeable(user, profile)
    assigned = int(db.scalar(select(func.count()).select_from(QualityProfileAssignment).where(
        QualityProfileAssignment.profile_id == profile.id)) or 0)  # fmt: skip
    summary = {**_summary(profile), "assignments_removed": assigned}
    recycle.bin_delete(db, "quality_profile", profile, actor_id=user.id)  # Phase 40: restorable from the bin
    status.mark_all_dirty(db, profile_id=profile.id)
    db.delete(profile)
    db.flush()
    history.record(db, "profile_deleted", actor=user, details=summary)
    if assigned:
        status.schedule(db, user)


def copy(db: Session, user: User, profile: QualityProfile, *, name: str | None = None,
         scope: str = "personal") -> QualityProfile:  # fmt: skip
    """An editable copy (of an official, typically)."""
    if scope == "system":
        _need_manager(user, "make profiles everyone shares")
    else:
        _room(db, user)
    title = _name(name or f"{profile.name} (copy)")
    clone = QualityProfile(owner_id=None if scope == "system" else user.id, created_by_id=user.id, scope=scope,
                           name=title, description=profile.description, settings=json.loads(json.dumps(profile.settings)),
                           origin="user", version=1, needs_review=profile.needs_review)  # fmt: skip
    db.add(clone)
    db.flush()
    history.record(
        db, "profile_created", actor=user, details={**_summary(clone), "copied_from": str(profile.id)}
    )
    return clone


def review(db: Session, user: User, profile: QualityProfile) -> QualityProfile:
    """Mark an imported or template profile reviewed (``needs_review`` false, ``reviewed_at``)."""
    if profile.official_key is None:
        _changeable(user, profile)
    if profile.needs_review:
        profile.needs_review, profile.reviewed_at = False, utcnow()
        profile.version += 1
        db.flush()
        history.record(
            db, "profile_changed", actor=user, details={**_summary(profile), "changed": ["reviewed"]}
        )
    return profile


# --- portable profiles ---------------------------------------------------------------------------------------------


def export_portable(profile: QualityProfile) -> dict[str, Any]:
    """The portable form (template kind ``quality_profile``'s ``content``): ``{"format": "sonara.quality_profile",
    "version": 1, "name", "description", "settings"}``, ids stripped."""
    return {"format": FORMAT, "version": FORMAT_VERSION, "name": profile.name, "description": profile.description,
            "settings": json.loads(json.dumps(profile.settings or {}))}  # fmt: skip


def _parse(content: Any) -> tuple[str, str | None, dict[str, Any], list[str]]:
    if not isinstance(content, dict):
        raise ValidationFailed({"content": ["a quality profile file (a JSON object)"]})
    try:
        size = len(json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationFailed({"content": ["the file holds values that aren't JSON"]}) from exc
    if size > MAX_BYTES:
        raise ValidationFailed({"content": [f"a profile file can be at most {MAX_BYTES // 1024} KB"]})
    if content.get("format") != FORMAT:
        raise ValidationFailed(
            {"content.format": [f'this isn\'t a Sonara quality profile ("format": "{FORMAT}")']}
        )
    version = content.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValidationFailed({"content.version": ["a number"]})
    if version > FORMAT_VERSION:
        raise ValidationFailed({"content.version": [f"made with a newer Sonara (format version {version}); update "
                                                    "Sonara to import it"]})  # fmt: skip
    if version < FORMAT_VERSION:
        raise ValidationFailed({"content.version": ["not a format version Sonara knows"]})
    name = content.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise ValidationFailed({"content.name": ["a name of 1 to 200 characters"]})
    description = content.get("description")
    if description is not None and (not isinstance(description, str) or len(description) > 2000):
        raise ValidationFailed({"content.description": ["text of at most 2000 characters"]})
    raw = content.get("settings")
    if not isinstance(raw, dict):
        raise ValidationFailed({"content.settings": ["an object with tiers"]})
    ignored = sorted(k for k in raw if k not in SETTINGS_KEYS)
    data = _validate({k: v for k, v in raw.items() if k in SETTINGS_KEYS}, prefix="content.settings")
    return name.strip()[:100], (description or "").strip()[:1000] or None, data, ignored


def parse_portable(content: dict[str, Any]) -> dict[str, Any]:
    """Check a portable profile (``templates.validate`` for kind ``quality_profile``); 422 when this server can't read
    it. Returns the validated settings."""
    return _parse(content)[2]


def import_portable(db: Session, user: User, content: dict[str, Any], *, origin: str = "import",
                    name: str | None = None, scope: str = "personal") -> tuple[QualityProfile, dict[str, Any]]:  # fmt: skip
    """Create a personal profile from a portable one, ``needs_review`` true; returns (profile, review) like
    ``collections.profiles.import_portable`` (the review says what was stripped or turned off, with
    ``needs_review``; ``templates.apply`` calls it with origin "template"). ``scope`` "system" makes a profile
    everyone shares (Sonara Migration's server-wide profiles, origin "migration": MX30); it needs ``quality.manage``
    or ``migration.manage`` (an administrator migrating a server's quality settings), never faked as a personal
    profile."""
    if scope not in ("personal", "system"):
        raise ValidationFailed({"scope": ["personal or system"]})
    if scope == "system" and not (
        user.has_permission("quality.manage") or user.has_permission("migration.manage")
    ):
        raise Forbidden("Only quality managers can make profiles everyone shares.",
                        details={"missing": ["quality.manage"]})  # fmt: skip
    title, description, data, ignored = _parse(content)
    turned_off: list[dict[str, str]] = []
    if data["monitoring"]["enabled"]:
        data["monitoring"]["enabled"] = False
        turned_off.append({"field": "monitoring.enabled",
                           "message": "Upgrade monitoring is off until you review the profile."})  # fmt: skip
    if data["replacement"] == "replace_without_backup":
        data["replacement"] = "replace_with_backup"
        turned_off.append({"field": "replacement", "message": "Replacing without a backup became replacing with a "
                           "backup; change it after reviewing if the server allows it."})  # fmt: skip
    limited: list[dict[str, str]] = []
    if scope == "personal":
        _room(db, user)
    profile = QualityProfile(owner_id=None if scope == "system" else user.id, created_by_id=user.id, scope=scope,
                             name=((name or "").strip() or title)[:100], description=description, settings=data,
                             origin=origin if origin in ("import", "template", "registry", "migration") else "import",
                             needs_review=True, version=1)  # fmt: skip
    db.add(profile)
    db.flush()
    history.record(db, "profile_created", actor=user, details={**_summary(profile), "origin": profile.origin})
    review_out = {"needs_review": True, "turned_off": turned_off, "stripped": [], "limited": limited,
                  "ignored": [{"field": k, "message": "This server doesn't know this setting."} for k in ignored]}  # fmt: skip
    return profile, review_out


# --- preview -------------------------------------------------------------------------------------------------------


def preview(db: Session, user: User, settings: dict[str, Any], *, sample: int = 2000) -> dict[str, Any]:
    """How the library would classify under ``settings`` (``POST /quality/profiles/preview``): counts per tier and
    compliance over up to ``sample`` recordings, ``{"counts", "not_assessable", "sampled", "total"}`` (honest
    counts: not assessable is its own number). The sample is deterministic (the same recordings each time)."""
    from sqlalchemy import Text

    from sonara.models import Track
    from sonara.services.quality import status

    data = validate_settings(settings)
    profile = EffectiveProfile(
        profile_id=PREVIEW_ID, name="Preview", version=None, settings=data, source=None
    )
    total = int(db.scalar(select(func.count()).select_from(Track).where(Track.available.is_(True))) or 0)
    track_ids = list(db.scalars(select(Track.id).where(Track.available.is_(True))
                                .order_by(func.md5(func.cast(Track.id, Text))).limit(max(1, min(sample, 5000)))))  # fmt: skip
    results = status.assess(db, track_ids, dict.fromkeys(track_ids, profile))
    counts: Counter[str] = Counter()
    tier_counts: Counter[str] = Counter()
    unknown_codes: Counter[str] = Counter()
    examples: dict[str, str] = {}
    for _, evaluation in results.values():
        counts[evaluation.compliance] += 1
        if evaluation.tier is not None:
            tier_counts[evaluation.tier.key] += 1
        if evaluation.compliance == "not_assessable":
            code, reason = _unknown_reason(evaluation)
            unknown_codes[code] += 1
            examples.setdefault(code, reason)
    compliance = {key: counts.get(key, 0) for key in ("preferred", "acceptable", "temporary", "below_minimum",
                                                      "not_assessable", "unavailable")}  # fmt: skip
    return {
        "counts": compliance,
        "tiers": [{"key": t["key"], "label": t["label"], "kind": t["kind"], "count": tier_counts.get(t["key"], 0)}
                  for t in data["tiers"]],
        "not_assessable": compliance["not_assessable"],
        "not_assessable_reasons": [{"code": c, "count": n, "example": examples[c]}
                                   for c, n in unknown_codes.most_common(5)],
        "sampled": len(track_ids),
        "total": total,
    }  # fmt: skip


def _unknown_reason(evaluation: Any) -> tuple[str, str]:
    """The main reason an evaluation isn't assessable: (code, reason)."""
    for dimension in evaluation.dimensions:
        integrity = dimension.key == "integrity" and dimension.state == "unknown"
        if dimension.key != "encoding" and not integrity:
            continue
        for code, reason in zip(dimension.codes, dimension.reasons, strict=False):
            if integrity or code.endswith(("_unknown", "_pending")) or code == "possibly_upsampled":
                return code, reason
    return "unknown", evaluation.reasons[0] if evaluation.reasons else "Not enough is known."


# --- the person's own profile --------------------------------------------------------------------------------------


def personal_id(db: Session, user: User) -> uuid.UUID | None:
    """The profile the person chose for their own view of compliance (``user_preferences.preferences["quality"]``)."""
    from sonara.models import UserPreferences

    row = db.get(UserPreferences, user.id)
    data = (row.preferences or {}).get("quality") if row is not None else None
    raw = data.get("profile_id") if isinstance(data, dict) else None
    try:
        return uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None


def personal(db: Session, user: User) -> QualityProfile | None:
    """The person's own profile, while they may still see it and it doesn't need review."""
    ident = personal_id(db, user)
    profile = db.get(QualityProfile, ident) if ident else None
    if profile is None or not _visible_to(user, profile) or profile.needs_review:
        return None
    return profile


def set_personal(db: Session, user: User, profile_id: uuid.UUID | None) -> QualityProfile | None:
    """Choose (or clear, with None) the profile your own view of compliance uses. It never changes shared files."""
    from sonara.models import UserPreferences

    profile = None
    if profile_id is not None:
        profile = get(db, user, profile_id)
        if profile.needs_review:
            raise Conflict("Review this profile before using it.", details={"reason": "needs_review"})
    row = db.get(UserPreferences, user.id)
    if row is None:
        row = UserPreferences(user_id=user.id)
        db.add(row)
        db.flush()
    prefs = dict(row.preferences or {})
    prefs["quality"] = {**(prefs.get("quality") or {}), "profile_id": str(profile_id) if profile_id else None}
    row.preferences = prefs
    db.flush()
    return profile


# --- the effective profile -----------------------------------------------------------------------------------------


def _limited(profile: QualityProfile, allowed: bool) -> tuple[str, ...]:
    return ("replace_without_backup",) if (profile.settings or {}).get("replacement") == "replace_without_backup" \
        and not allowed else ()  # fmt: skip


def as_effective(profile: QualityProfile, source: Any, *, shared: bool, allowed: bool) -> EffectiveProfile:
    """An :class:`EffectiveProfile` for a profile row (``allowed``: the server allows replacing without a backup)."""
    return EffectiveProfile(profile_id=profile.id, name=profile.name, version=profile.version,
                            settings=dict(profile.settings or {}), source=source, shared=shared,
                            limited=_limited(profile, allowed))  # fmt: skip


def effective(db: Session, track_ids: list[uuid.UUID], *, user: User | None = None,
              collection_id: uuid.UUID | None = None) -> dict[uuid.UUID, EffectiveProfile]:  # fmt: skip
    """The effective profile per track (every id present; ``EffectiveProfile.none()`` when nothing applies). With
    ``user``, the person's own personal profile wins for display (``shared`` false); with ``collection_id``, the
    collection's quality profile (``shared`` only for a system collection). Batched: a few queries for any number of
    tracks."""
    ids = list(dict.fromkeys(track_ids))
    out = {i: EffectiveProfile.none() for i in ids}
    if not ids:
        return out
    if collection_id is not None:
        # one resolver for a collection's quality profile: QC's (assignment, its collection profile's choice, the
        # official it references; profiles awaiting review or someone else's are skipped)
        from sonara.models import Collection
        from sonara.services.quality import collections as quality_collections

        collection = db.get(Collection, collection_id)
        chosen = quality_collections.effective(db, collection) if collection is not None else None
        found = db.get(QualityProfile, chosen.profile_id) if chosen and chosen.profile_id else None
        if found is None or chosen is None:
            return out
        allowed = quality_settings(db).replace_without_backup_allowed
        one = as_effective(found, "collection", shared=chosen.shared, allowed=allowed)
        return dict.fromkeys(ids, one)
    if user is not None:
        own = personal(db, user)
        if own is not None:
            one = as_effective(
                own, "personal", shared=False, allowed=quality_settings(db).replace_without_backup_allowed
            )
            return dict.fromkeys(ids, one)
    if not db.scalar(select(QualityProfileAssignment.id).where(QualityProfileAssignment.target_kind != "collection")
                     .limit(1)):  # fmt: skip
        return out  # nothing is assigned: the common case costs one indexed lookup
    resolved = _resolve(db, ids)
    if not resolved:
        return out
    profiles = {p.id: p for p in db.scalars(select(QualityProfile).where(
        QualityProfile.id.in_({pid for pid, _ in resolved.values()})))}  # fmt: skip
    allowed = quality_settings(db).replace_without_backup_allowed
    cache: dict[tuple[uuid.UUID, str], EffectiveProfile] = {}
    for track_id, (profile_id, source) in resolved.items():
        profile = profiles.get(profile_id)
        if profile is None or profile.needs_review:
            continue
        key = (profile_id, source)
        if key not in cache:
            cache[key] = as_effective(profile, source, shared=True, allowed=allowed)
        out[track_id] = cache[key]
    return out


def _resolve(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[uuid.UUID, str]]:
    """(profile id, source) per track from the shared assignments, in the order track → album → artist → genre →
    library root → server."""
    from sonara.models import AudioFile, Genre, Track, TrackArtist, TrackGenre
    from sonara.services.metadata.genres import USER_SOURCE, GenreIndex

    by_kind: dict[str, dict[uuid.UUID | None, tuple[uuid.UUID, int]]] = defaultdict(dict)
    for kind, target, profile_id, priority in db.execute(select(
            QualityProfileAssignment.target_kind, QualityProfileAssignment.target_id,
            QualityProfileAssignment.profile_id, QualityProfileAssignment.priority).where(
            QualityProfileAssignment.target_kind.in_(("server", "library_root", "genre", "artist")))):  # fmt: skip
        by_kind[kind][target] = (profile_id, priority)
    primary_artist = (select(TrackArtist.artist_id).where(TrackArtist.track_id == Track.id,
                                                          TrackArtist.role == "primary")
                      .order_by(TrackArtist.position).limit(1).scalar_subquery())  # fmt: skip
    primary_root = select(AudioFile.library_root_id).where(AudioFile.id == Track.primary_audio_file_id) \
        .scalar_subquery()  # fmt: skip
    any_root = (select(AudioFile.library_root_id).where(AudioFile.track_id == Track.id)
                .order_by(AudioFile.status != "present", AudioFile.created_at).limit(1).scalar_subquery())  # fmt: skip
    info: dict[uuid.UUID, tuple[uuid.UUID | None, uuid.UUID | None, uuid.UUID | None]] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        for track_id, album_id, artist_id, root_id in db.execute(select(
                Track.id, Track.album_id, primary_artist, func.coalesce(primary_root, any_root)).where(
                Track.id.in_(chunk))):  # fmt: skip
            info[track_id] = (album_id, artist_id, root_id)
    known = list(info)
    for kind, targets in (("track", known), ("album", list({a for a, _, _ in info.values() if a}))):
        for start in range(0, len(targets), 500):
            for target, profile_id, priority in db.execute(select(
                    QualityProfileAssignment.target_id, QualityProfileAssignment.profile_id,
                    QualityProfileAssignment.priority).where(QualityProfileAssignment.target_kind == kind,
                                                             QualityProfileAssignment.target_id.in_(
                                                                 targets[start : start + 500]))):  # fmt: skip
                by_kind[kind][target] = (profile_id, priority)
    genre_choice: dict[uuid.UUID, uuid.UUID] = {}
    if by_kind.get("genre"):
        index = GenreIndex.load(db)
        names = dict(
            db.execute(select(Genre.id, Genre.name).where(Genre.id.in_(list(by_kind["genre"])))).all()
        )
        own: dict[uuid.UUID, dict[str, set[uuid.UUID]]] = defaultdict(lambda: {"user": set(), "auto": set()})
        for start in range(0, len(known), 500):
            for track_id, genre_id, source in db.execute(select(TrackGenre.track_id, TrackGenre.genre_id,
                                                                TrackGenre.source).where(
                    TrackGenre.track_id.in_(known[start : start + 500]))):  # fmt: skip
                own[track_id]["user" if source == USER_SOURCE else "auto"].add(genre_id)
        for track_id, sets in own.items():
            genres = sets["user"] or sets["auto"]  # a person's genres override the automatic ones
            expanded: set[uuid.UUID] = set()
            for genre_id in genres:
                current: uuid.UUID | None = genre_id
                seen: set[uuid.UUID] = set()
                while current is not None and current not in seen:  # the genre and its parents
                    seen.add(current)
                    expanded.add(current)
                    current = index.parents.get(current)
            matches = [g for g in expanded if g in by_kind["genre"]]
            if matches:
                matches.sort(key=lambda g: (-by_kind["genre"][g][1], str(names.get(g, "")).lower(), str(g)))
                genre_choice[track_id] = matches[0]
    out: dict[uuid.UUID, tuple[uuid.UUID, str]] = {}
    server = by_kind.get("server", {}).get(None)
    for track_id, (album, artist, root) in info.items():
        levels: tuple[tuple[str, uuid.UUID | None], ...] = (
            ("track", track_id), ("album", album), ("artist", artist), ("genre", genre_choice.get(track_id)),
            ("library_root", root))  # fmt: skip
        for kind, target in levels:
            if target is not None and target in by_kind.get(kind, {}):
                out[track_id] = (by_kind[kind][target][0], kind)
                break
        else:
            if server is not None:
                out[track_id] = (server[0], "server")
    return out


__all__ = [
    "AUTHENTICITY_MINIMUMS",
    "BITRATE_GUIDELINE",
    "COLLECTION_OFFICIALS",
    "FALLBACK_MODES",
    "INTEGRITY_MINIMUMS",
    "MASTERING_PREFERENCES",
    "MONITORING_POLICIES",
    "OFFICIAL_KEYS",
    "SETTINGS_KEYS",
    "as_effective",
    "copy",
    "create",
    "default_settings",
    "delete",
    "editable",
    "effective",
    "ensure_official",
    "export_portable",
    "get",
    "import_portable",
    "options",
    "out",
    "parse_portable",
    "personal",
    "personal_id",
    "preview",
    "relies_on",
    "review",
    "set_personal",
    "update",
    "usage",
    "validate_settings",
    "visible",
]
