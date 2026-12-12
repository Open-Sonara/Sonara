"""Official backup profiles (owner: policies builder; spec §55.7, decisions §14, VX15).

Eight presets in code. "Use profile" (:func:`use`) copies one into an ordinary policy (``origin="official"``,
``profile_key`` set) with the destinations chosen in the request; that policy is the administrator's to change.
Nothing ever writes a preset over a policy again (there's no seeding at start, unlike Quality's and Collections'
official profiles), so edits are never reverted.

Pre-operation Safety isn't a policy: protection before destructive operations is configured in the Vault settings
(``vault.protection`` per operation kind, ``operation_destination_id``, ``operation_points_days``), which the
automation builder's protection framework reads. The profile links there instead of duplicating them.

What each profile can't hold in a preset is a destination: each one lists what it needs (``destinations``: how many,
off-site, encrypted, independent), and :func:`use` refuses with a clear message when the chosen destinations don't
fit.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import User, VaultDestination, VaultPolicy
from sonara.services.vault import policies

__all__ = ["PROFILES", "Profile", "list_profiles", "preset", "use"]

MEDIA = ["database", "configuration", "artwork", "audio", "retired_audio", "videos", "originals"]
EVERYTHING = [*MEDIA, "extensions"]


@dataclass(frozen=True)
class Profile:
    key: str
    name: str
    summary: str  # the spec's one line
    description: str  # what the preset does, in plain words
    policy: dict[str, Any]  # every policy field except name, description, destinations and libraries
    min_destinations: int = 1
    needs_offsite: bool = False  # at least one chosen destination is off-site
    offsite_encrypted: bool = False  # ... and that off-site copy is encrypted
    needs_independent: bool = False  # at least one chosen destination is independent of this server
    dependencies: tuple[str, ...] = ()  # what a recovery needs that a backup can't hold
    settings_link: dict[str, Any] | None = (
        None  # a profile that is configured in settings rather than a policy
    )
    notes: tuple[str, ...] = field(default=())

    @property
    def usable(self) -> bool:
        return self.settings_link is None

    def requirements(self) -> list[dict[str, Any]]:
        """The destinations the profile needs, in words and as flags (the web shows them next to the picker)."""
        out: list[dict[str, Any]] = [{"key": "count", "min": self.min_destinations,
                                      "label": "At least one destination" if self.min_destinations == 1
                                      else f"At least {self.min_destinations} destinations"}]  # fmt: skip
        if self.policy.get("encryption_required"):
            out.append({"key": "encrypted", "label": "Every destination encrypted"})
        if self.needs_independent:
            out.append({"key": "independent", "label": "A destination independent of this server"})
        if self.needs_offsite:
            out.append({"key": "offsite", "label": "An encrypted off-site destination" if self.offsite_encrypted
                        else "An off-site destination"})  # fmt: skip
        return out


def _policy(**values: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "backup_type": "full", "categories": ["database", "configuration"], "schedule": {"mode": "manual"},
        "full_every": {}, "encryption_required": False, "compression": "auto",
        "retention": {"daily": 7, "weekly": 4, "monthly": 6, "min_verified": 1},
        "verification": {"every_days": 7, "sample_percent": 5}, "restore_test": {"every_days": 30, "scope": "metadata"},
        "limits": {}, "priority": "normal", "failure": {"retries": 3, "notify_after": 1,
                                                        "block_protected_operations": False},
        "notify": {"min_severity": "warning"}, "rpo_minutes": None, "rto_minutes": None, "protection_target": "none",
    }  # fmt: skip
    base.update(values)
    return base


PROFILES: dict[str, Profile] = {
    p.key: p
    for p in (
        Profile(
            "essential_protection", "Essential Protection",
            "Daily database and configuration backups, excluding physical media.",
            "Every night at 03:00: the whole database (every account, playlist, rating and setting) and the "
            "configuration, without audio, artwork or videos. Keeps 7 daily, 4 weekly and 6 monthly points; checks "
            "every point weekly and restores a test copy of the database monthly.",
            _policy(backup_type="metadata", schedule={"mode": "daily", "time": "03:00", "jitter_s": 600},
                    verification={"every_days": 7, "sample_percent": 100},
                    priority="essential", rpo_minutes=2 * 1440),
        ),
        Profile(
            "music_library_protection", "Music Library Protection",
            "Protect database information and original media assets.",
            "Every night at 02:00: the database, configuration and the library's media (audio, artwork, videos, "
            "replaced and kept originals). Incremental, with a new full backup every 30 days. Keeps 7 daily, 4 weekly "
            "and 12 monthly points.",
            _policy(backup_type="incremental", categories=MEDIA, full_every={"days": 30},
                    schedule={"mode": "daily", "time": "02:00", "jitter_s": 900},
                    retention={"daily": 7, "weekly": 4, "monthly": 12, "min_verified": 1},
                    verification={"every_days": 7, "sample_percent": 5, "full_every_days": 90},
                    restore_test={"every_days": 30, "scope": "sample_media"}, rpo_minutes=2 * 1440),
        ),
        Profile(
            "hybrid_cloud_protection", "Hybrid Cloud Protection",
            "Maintain local backups and encrypted off-site recovery copies.",
            "The database and media every night to two places: a quick local copy for rollbacks and an encrypted "
            "off-site copy for disasters. Aims for 3-2-1 (three copies, two failure domains, one off-site).",
            _policy(backup_type="incremental", categories=MEDIA, full_every={"days": 30},
                    schedule={"mode": "daily", "time": "02:30", "jitter_s": 900},
                    retention={"daily": 7, "weekly": 4, "monthly": 12, "min_verified": 1},
                    verification={"every_days": 7, "sample_percent": 5, "full_every_days": 90},
                    restore_test={"every_days": 30, "scope": "sample_media"}, protection_target="3-2-1",
                    rpo_minutes=2 * 1440),
            min_destinations=2, needs_offsite=True, offsite_encrypted=True,
        ),
        Profile(
            "audiophile_archive", "Audiophile Archive",
            "Preserve original recordings, alternate masterings, provenance and verified historical assets.",
            "Original audio with its alternate masterings and kept versions, replaced originals, the inbox, "
            "duplicates and compilation originals, artwork and the database (provenance and history). Compression "
            "off (every file stored exactly as it is), yearly points kept forever, the two newest verified points "
            "always kept, an in-depth check every month.",
            _policy(backup_type="incremental", categories=["database", "configuration", "audio", "retired_audio",
                                                           "originals", "artwork"],
                    full_every={"days": 90}, compression="none",
                    schedule={"mode": "daily", "time": "01:30", "jitter_s": 900},
                    retention={"daily": 7, "weekly": 8, "monthly": 24, "yearly": -1, "min_verified": 2},
                    verification={"every_days": 7, "sample_percent": 10, "full_every_days": 30},
                    restore_test={"every_days": 30, "scope": "sample_media"}, priority="essential",
                    protection_target="3-2-1"),
        ),
        Profile(
            "minimal_storage", "Minimal Storage",
            "Use incremental backups, deduplication and exclusion of regenerable assets.",
            "Incremental backups of the database, audio and artwork with a new full every 90 days and a short "
            "history. Files are stored once per destination however many points use them, and transcodes, "
            "thumbnails, caches and other regenerable data are never backed up.",
            _policy(backup_type="incremental", categories=["database", "configuration", "audio", "artwork"],
                    full_every={"days": 90}, schedule={"mode": "daily", "time": "03:30", "jitter_s": 900},
                    retention={"last": 3, "daily": 7, "weekly": 4, "min_verified": 1},
                    verification={"every_days": 14, "sample_percent": 2},
                    restore_test={"every_days": 90, "scope": "metadata"}, priority="low"),
        ),
        Profile(
            "maximum_protection", "Maximum Protection",
            "Maintain independent destinations, protected retention and scheduled restore tests.",
            "Everything Sonara can back up, every 6 hours, encrypted, to at least two destinations of which one is "
            "off-site. Long retention (24 hourly, 14 daily, 8 weekly, 24 monthly, 5 yearly; the three newest "
            "verified points always kept), weekly checks and a restore test every two weeks. A failed backup is "
            "tried five more times; while its latest backup has failed, protected operations are refused until one "
            "succeeds, and you're told about every backup. Aims for 3-2-1-1-0: add a destination with "
            "provider-enforced retention (Object Lock) or an offline one for the extra 1.",
            _policy(backup_type="incremental", categories=EVERYTHING, full_every={"days": 30},
                    schedule={"mode": "interval", "every_minutes": 360, "jitter_s": 600},
                    encryption_required=True,
                    retention={"hourly": 24, "daily": 14, "weekly": 8, "monthly": 24, "yearly": 5, "min_verified": 3},
                    verification={"every_days": 7, "sample_percent": 10, "full_every_days": 30},
                    restore_test={"every_days": 14, "scope": "sample_media"}, priority="essential",
                    failure={"retries": 5, "notify_after": 1, "block_protected_operations": True},
                    notify={"min_severity": "info"}, protection_target="3-2-1-1-0", rpo_minutes=12 * 60),
            min_destinations=2, needs_offsite=True, needs_independent=True,
        ),
        Profile(
            "pre_operation_safety", "Pre-operation Safety",
            "Automatically protect affected data before destructive operations.",
            "Before deleting, merging, replacing or rewriting, Sonara keeps what the operation changes (the rows, "
            "the files, or a database point) on the operation destination, and refuses operations whose required "
            "protection can't be made. Set per operation in the Vault protection settings.",
            _policy(),
            settings_link={"group": "vault", "keys": ["protection", "operation_destination_id",
                                                      "operation_points_days"], "href": "/vault/settings#protection"},
        ),
        Profile(
            "disaster_recovery", "Disaster Recovery",
            "Create complete recoverable instance backups with documented external dependencies.",
            "A complete, encrypted backup of the whole instance every Sunday at 04:00 (database, configuration, the "
            "secret key, every media category and installed extensions) to an off-site destination, so a new server "
            "can be rebuilt from it alone. What a backup can't hold is listed below: keep it with your recovery kit.",
            _policy(backup_type="full", categories=[*EVERYTHING, "secret_key"],
                    schedule={"mode": "weekly", "time": "04:00", "days": ["sun"], "jitter_s": 900},
                    encryption_required=True,
                    retention={"weekly": 4, "monthly": 12, "yearly": 3, "min_verified": 2},
                    verification={"every_days": 7, "sample_percent": 10, "full_every_days": 30},
                    restore_test={"every_days": 30, "scope": "sample_media"}, priority="essential",
                    protection_target="3-2-1", rpo_minutes=8 * 1440),
            needs_offsite=True, offsite_encrypted=True, needs_independent=True,
            dependencies=(
                "The Vault key's recovery kit (age identity or passphrase): without it encrypted points can't be "
                "read. Keep it away from the server.",
                "The deployment files: docker-compose.yml, the .env file with SONARA_* variables, and the gateway "
                "(Caddy) configuration and domain.",
                "The Sonara version: restore with the same or a newer release.",
                "PostgreSQL of the same major version (or newer) for the database restore.",
                "Storage provider accounts: the credentials are in the database, encrypted with the secret key; the "
                "accounts themselves and their buckets must still exist.",
                "Library roots on read-only or network storage: Sonara backs up the audio it reads, but the mounts "
                "and shares are set up outside Sonara.",
                "Accounts at outside services used by modules (metadata, lyrics, scrobbling): tokens are restored "
                "with the database; the services must still accept them.",
            ),
        ),
    )
}  # fmt: skip
assert len(PROFILES) == 8


def preset(key: str) -> dict[str, Any]:
    """A profile's policy fields (a deep copy, without name, destinations or libraries)."""
    profile = PROFILES.get(key)
    if profile is None:
        raise NotFound("Profile not found.")
    return copy.deepcopy(profile.policy)


def _out(profile: Profile, used_by: list[dict[str, Any]]) -> dict[str, Any]:
    return {"key": profile.key, "name": profile.name, "summary": profile.summary,
            "description": profile.description, "usable": profile.usable, "policy": copy.deepcopy(profile.policy),
            "requirements": profile.requirements() if profile.usable else [],
            "dependencies": list(profile.dependencies), "settings_link": profile.settings_link,
            "policies": used_by}  # fmt: skip


def list_profiles(db: Session) -> list[dict[str, Any]]:
    """The eight profiles with what they need and the policies made from each (``customized``: the policy no longer
    matches the preset)."""
    made: dict[str, list[dict[str, Any]]] = {}
    for row in db.scalars(
        select(VaultPolicy).where(VaultPolicy.profile_key.is_not(None)).order_by(VaultPolicy.name)
    ):
        profile = PROFILES.get(str(row.profile_key))
        if profile is None:
            continue
        made.setdefault(profile.key, []).append({"id": row.id, "name": row.name, "enabled": row.enabled,
                                                 "customized": _customized(row, profile)})  # fmt: skip
    return [_out(p, made.get(p.key, [])) for p in PROFILES.values()]


def _customized(row: VaultPolicy, profile: Profile) -> bool:
    """Whether a policy made from ``profile`` differs from the preset (compared after the same normalization)."""
    normalized = policies.validate(None, {"name": "x", "enabled": False, **profile.policy})
    return any(getattr(row, key) != normalized[key] for key in profile.policy)


def _check_destinations(db: Session, profile: Profile, destination_ids: list[uuid.UUID]) -> None:
    from sonara.services.vault import policies_assessment

    rows = [d for d in (db.get(VaultDestination, i) for i in destination_ids) if d is not None]
    if len(rows) != len(destination_ids):
        raise ValidationFailed({"destination_ids": ["Unknown destination."]})
    if len(rows) < profile.min_destinations:
        raise ValidationFailed({"destination_ids": [f"{profile.name} needs at least {profile.min_destinations} "
                                                    f"destination{'s' if profile.min_destinations > 1 else ''}."]})  # fmt: skip
    facts = [policies_assessment.destination_facts(db, d) for d in rows]
    if profile.needs_independent and not any(f["role"] == "independent" for f in facts):
        raise Conflict(f"{profile.name} needs a destination independent of this server; the chosen ones are local "
                       "rollback copies or their role is unknown (declare the role and failure domain of a "
                       "destination elsewhere).", details={"reason": "independent_required"})  # fmt: skip
    if profile.needs_offsite:
        offsite = [f for f in facts if f["offsite"] is True]
        if not offsite:
            unsure = [f["name"] for f in facts if f["offsite"] is None]
            hint = (f" Declare whether {', '.join(unsure)} is off-site in its failure domain." if unsure
                    else " Add a destination at a cloud provider or at another site.")  # fmt: skip
            raise Conflict(f"{profile.name} needs an off-site destination and none of the chosen ones is.{hint}",
                           details={"reason": "offsite_required"})  # fmt: skip
        if profile.offsite_encrypted and not any(f["encryption"] != "none" for f in offsite):
            raise Conflict(f"{profile.name} keeps its off-site copy encrypted; encrypt the off-site destination "
                           "first.", details={"reason": "offsite_encryption_required"})  # fmt: skip


def use(
    db: Session,
    key: str,
    *,
    actor: User,
    destination_ids: list[uuid.UUID],
    name: str | None = None,
    library_root_ids: list[uuid.UUID] | None = None,
    enabled: bool = True,
    ip_address: str | None = None,
) -> VaultPolicy:
    """Create an editable policy from a profile with the chosen destinations (``origin="official"``)."""
    profile = PROFILES.get(key)
    if profile is None:
        raise NotFound("Profile not found.")
    if not profile.usable:
        raise Conflict(f"{profile.name} is set in the Vault protection settings, not as a policy.",
                       details={"reason": "settings_profile"})  # fmt: skip
    _check_destinations(db, profile, destination_ids)
    data = {**preset(key), "name": (name or "").strip() or policies.free_name(db, profile.name),
            "description": profile.summary, "destination_ids": destination_ids,
            "library_root_ids": library_root_ids, "enabled": enabled}  # fmt: skip
    return policies.create_policy(
        db, data, actor=actor, origin="official", profile_key=key, ip_address=ip_address
    )
