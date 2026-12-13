"""Sonara Vault's vocabularies with their labels: data categories (§5), point kinds and states, verification
levels, protected operation kinds with their default requirement (§10), alert kinds and severities, the 16 hook
events with their payload keys (§55.34) and the realtime event types. The bare tuples live in
``sonara.models.vault`` (the CHECK constraints use them) and are re-exported here; services, routers and the web read
the labels from here. Nothing in this module touches the database."""

from __future__ import annotations

from dataclasses import dataclass

from sonara.models.vault import (
    ALERT_KINDS,
    ALERT_SEVERITIES,
    ASSET_TYPES,
    BACKUP_TYPES,
    BIN_ENTITIES,
    BIN_STATES,
    CONFLICT_POLICIES,
    COPY_STATES,
    DELETION_KINDS,
    DESTINATION_HEALTH,
    DESTINATION_KINDS,
    DESTINATION_ROLES,
    JOB_ACTIVE,
    JOB_KINDS,
    JOB_ORIGINS,
    JOB_STATUSES,
    OBJECT_KINDS,
    OBJECT_STATES,
    OPERATION_KINDS,
    OPERATION_ORIGINS,
    OPERATION_STATUSES,
    POINT_KINDS,
    POINT_STATUSES,
    REQUIREMENTS,
    RESTORE_KINDS,
    RESTORE_SOURCES,
    RESTORE_STATES,
    RESTORE_TEST_SCOPES,
    RESTORE_TEST_STATUSES,
    REVISION_ENTITIES,
    REVISION_SOURCES,
    SNAPSHOT_OWNERS,
    VERIFICATION_LEVELS,
    VERIFICATION_STATES,
)
from sonara.services.settings import VAULT_PROTECTION_DEFAULTS

__all__ = [
    "ALERTS",
    "ALERT_KINDS",
    "ALERT_SEVERITIES",
    "ASSET_TYPES",
    "BACKUP_TYPES",
    "BIN_ENTITIES",
    "BIN_STATES",
    "CATEGORIES",
    "CONFLICT_POLICIES",
    "COPY_STATES",
    "DELETION_KINDS",
    "DESTINATION_HEALTH",
    "DESTINATION_KINDS",
    "DESTINATION_ROLES",
    "EVENTS",
    "JOB_ACTIVE",
    "JOB_KINDS",
    "JOB_ORIGINS",
    "JOB_STATUSES",
    "OBJECT_KINDS",
    "OBJECT_STATES",
    "OPERATIONS",
    "OPERATION_KINDS",
    "OPERATION_ORIGINS",
    "OPERATION_STATUSES",
    "POINT_KINDS",
    "POINT_KIND_LABELS",
    "POINT_STATUSES",
    "POINT_STATUS_LABELS",
    "REALTIME_TYPES",
    "REGENERABLE",
    "REQUIREMENTS",
    "RESTORE_KINDS",
    "RESTORE_SOURCES",
    "RESTORE_STATES",
    "RESTORE_TEST_SCOPES",
    "RESTORE_TEST_STATUSES",
    "REVISION_ENTITIES",
    "REVISION_SOURCES",
    "SEVERITY_ORDER",
    "SNAPSHOT_OWNERS",
    "VERIFICATION_LEVELS",
    "VERIFICATION_LEVEL_LABELS",
    "VERIFICATION_STATES",
    "VERIFICATION_STATE_LABELS",
    "AlertKind",
    "Category",
    "Event",
    "Operation",
    "alert_kind",
    "category",
    "event",
    "operation",
]


# --- data categories (§5) -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    description: str
    media: bool  # stored as file objects (else part of the database or config objects)
    opt_in: bool = False


CATEGORIES: dict[str, Category] = {
    c.key: c
    for c in (
        Category("database", "Database", "Every table except transient ones, captured in one consistent snapshot: "
                 "the catalog, playlists and folders, favorites and ratings, listening history, Rewind, users and "
                 "preferences, collections and monitoring profiles, Quality, Watch, Migration journals, Flow "
                 "workflows, storage and module configuration, lyrics, relationships and settings.", media=False),
        Category("configuration", "Configuration", "Settings groups, profiles, storage rules and locations without "
                 "credentials, module configurations without secrets, Flow workflows, installed themes and Vault "
                 "policies, as a file readable without the database.", media=False),
        Category("secret_key", "Secret key", "The instance secret that decrypts stored credentials. Opt-in; on an "
                 "unencrypted remote destination only when storage allows remote backups of the secret key.",
                 media=False, opt_in=True),
        Category("artwork", "Artwork", "Original cover and artist images (thumbnails are regenerated).", media=True),
        Category("audio", "Audio", "Audio files present in the selected library roots, alternate masterings and "
                 "kept versions included. Read-only roots are read, never written.", media=True),
        Category("retired_audio", "Replaced originals", "Originals Sonara Quality replaced that are still on disk "
                 "and not covered by a verified Quality backup.", media=True),
        Category("videos", "Music videos", "Music video files and uploads (captions are in the database).",
                 media=True),
        Category("originals", "Kept originals", "The inbox quarantine, the duplicates backup folder and the "
                 "compilations archive (copies of originals only), and the images added to Time Machine memories "
                 "and life chapters.", media=True),
        Category("extensions", "Extensions", "Installed module and theme files (registry downloads can be fetched "
                 "again; local uploads can't).", media=True),
    )
}  # fmt: skip

# Never backed up: regenerated or transient (the coverage report lists them as "excluded: regenerable").
REGENERABLE: dict[str, str] = {
    "transcodes": "Transcoded copies",
    "thumbnails": "Artwork thumbnails",
    "storage_cache": "The storage cache",
    "staging": "Staging areas",
    "spectrograms": "Spectrograms",
    "video_cache": "The video cache",
    "variants": "Stored streaming variants",
    "exports": "Exports",
    "migration_temp": "Migration temporary files",
    "downloads": "Downloads in progress",
    "redis": "Redis (queues and caches)",
}


def category(key: str) -> Category:
    try:
        return CATEGORIES[key]
    except KeyError:
        raise ValueError(f"unknown Vault category {key!r}") from None


# --- points, copies, verification -------------------------------------------------------------------------------

POINT_KIND_LABELS: dict[str, str] = {
    "full": "Full backup",
    "incremental": "Incremental backup",
    "differential": "Differential backup",
    "metadata": "Database and configuration",
    "media": "Media only",
    "configuration": "Configuration only",
    "operation": "Before an operation",
    "upgrade": "Before an update",
    "legacy": "Earlier database backup",
}
POINT_STATUS_LABELS: dict[str, str] = {
    "creating": "Being created",
    "complete": "Complete",
    "partial": "Partial",
    "failed": "Failed",
    "expired": "Expired",
    "deleted": "Deleted",
}
VERIFICATION_STATE_LABELS: dict[str, str] = {
    "none": "Not verified",
    "uploaded": "Stored, not verified",
    "integrity_verified": "Integrity verified",
    "sample_restore_passed": "Sample restore passed",
    "full_restore_tested": "Full restore tested",
    "failed": "Verification failed",
}
# strongest last: a point's verification is the strongest level that passed
VERIFICATION_LEVEL_LABELS: dict[str, str] = {
    "manifest": "Manifest readable",
    "existence": "Objects exist",
    "size": "Sizes match",
    "checksum": "Checksums match",
    "decrypt": "Decrypts and matches",
    "database": "Database archive valid",
    "chain": "Backup chain valid",
    "sample_restore": "Sample restored",
    "full_restore": "Full restore tested",
}

# --- protected operations (§10) ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Operation:
    kind: str
    label: str
    default: str  # required | best_effort | off
    protects: str  # what protection means for it: rows | media | database | revision | record | none


_OPERATION_TEXT: dict[str, tuple[str, str]] = {
    "library_root.remove": ("Removing a library root", "database"),
    "tracks.purge": ("Permanently deleting recordings", "rows"),
    "audio_file.purge": ("Permanently deleting audio files", "media"),
    "duplicates.merge": ("Merging duplicates", "rows"),
    "inbox.rollback": ("Rolling back an inbox import", "rows"),
    "inbox.delete_file": ("Deleting an inbox file", "media"),
    "compilations.remove_original": ("Removing a compilation original", "media"),
    "quality.replace": ("Replacing audio with a better version", "media"),
    "storage.delete_source": ("Deleting the source copy after a storage move", "media"),
    "library.rewrite_tags": ("Writing tags into audio files", "media"),
    "library.organize": ("Organizing files", "none"),
    "metadata.merge": ("Merging artists or albums", "rows"),
    "metadata.bulk_edit": ("Bulk metadata edits", "none"),
    "playlist.replace": ("Replacing a playlist's contents", "revision"),
    "migration.import": ("Importing from another music app", "database"),
    "user.delete": ("Deleting an account", "database"),
    "flow.replace": ("Replacing a workflow", "none"),
    "settings.change": ("Changing settings", "none"),
    "db.upgrade": ("Updating Sonara's database", "database"),
    "collections.cleanup": ("Cleaning up a collection", "media"),
    "privacy.delete": ("Deleting personal data", "record"),
    "flow.checkpoint": ("A workflow's recovery point", "none"),
}
OPERATIONS: dict[str, Operation] = {
    kind: Operation(kind, _OPERATION_TEXT[kind][0], VAULT_PROTECTION_DEFAULTS[kind], _OPERATION_TEXT[kind][1])
    for kind in OPERATION_KINDS
}


def operation(kind: str) -> Operation:
    try:
        return OPERATIONS[kind]
    except KeyError:
        raise ValueError(f"unknown protected operation {kind!r}") from None


# --- alerts -------------------------------------------------------------------------------------------------------

SEVERITY_ORDER = {"info": 0, "warning": 1, "critical": 2}


@dataclass(frozen=True)
class AlertKind:
    kind: str
    label: str
    severity: str  # the usual severity (callers may raise it)


ALERTS: dict[str, AlertKind] = {
    a.kind: a
    for a in (
        AlertKind("backup_failed", "Backup failed", "critical"),
        AlertKind("backup_overdue", "Backup overdue", "warning"),
        AlertKind("verification_failed", "Verification failed", "critical"),
        AlertKind("verification_overdue", "Verification overdue", "warning"),
        AlertKind("restore_test_failed", "Restore test failed", "critical"),
        AlertKind("restore_test_overdue", "Restore test overdue", "warning"),
        AlertKind("rpo_violated", "Recovery point objective missed", "critical"),
        AlertKind("rto_violated", "Recovery time objective at risk", "warning"),
        AlertKind("destination_unavailable", "Destination unavailable", "critical"),
        AlertKind("quota_reached", "Backup limit reached", "warning"),
        AlertKind("chain_invalid", "Backup chain broken", "critical"),
        AlertKind("key_not_exported", "Encryption key has no recovery copy", "warning"),
        AlertKind("unprotected_assets", "Unprotected data", "warning"),
        AlertKind("point_expiring", "Recovery point expiring", "info"),
        AlertKind("protection_blocked", "Operation blocked by protection", "warning"),
    )
}
assert set(ALERTS) == set(ALERT_KINDS)


def alert_kind(kind: str) -> AlertKind:
    try:
        return ALERTS[kind]
    except KeyError:
        raise ValueError(f"unknown Vault alert kind {kind!r}") from None


# --- hook events (§55.34) -----------------------------------------------------------------------------------------

T, N, B, D, L, BY = "text", "number", "boolean", "date", "list", "bytes"


@dataclass(frozen=True)
class Event:
    """A ``vault.*`` hook event: its trigger label and description in Sonara Flow, and the payload keys with their
    Flow types. ``events.emit`` refuses keys not listed here."""

    name: str
    label: str
    description: str
    payload: dict[str, str]


_POLICY = {"policy_id": T, "policy_name": T}
EVENTS: dict[str, Event] = {
    e.name: e
    for e in (
        Event("vault.backup_started", "Backup started", "A backup job started writing a recovery point.",
              {"job_id": T, **_POLICY, "kind": T, "categories": L, "destination_ids": L, "origin": T}),
        Event("vault.backup_completed", "Backup completed", "A backup finished and its recovery point is stored "
              "(status complete or partial; partial lists what is missing in the point's coverage).",
              {"job_id": T, **_POLICY, "point_id": T, "kind": T, "status": T, "categories": L, "destination_ids": L,
               "assets": N, "bytes_total": BY, "bytes_new": BY, "duration_s": N, "origin": T}),
        Event("vault.backup_failed", "Backup failed", "A backup job failed (will_retry: it will try again).",
              {"job_id": T, **_POLICY, "kind": T, "error": T, "attempts": N, "will_retry": B, "origin": T}),
        Event("vault.backup_overdue", "Backup overdue", "A policy has no successful backup within its expected "
              "interval (fires when it becomes overdue, not on every check).",
              {**_POLICY, "last_success_at": D, "overdue_minutes": N, "expected_every_minutes": N}),
        Event("vault.verification_completed", "Backup verified", "A recovery point passed a verification.",
              {"job_id": T, "point_id": T, **_POLICY, "destination_id": T, "level": T, "checked": N}),
        Event("vault.verification_failed", "Backup verification failed", "A recovery point failed a verification "
              "(missing, damaged or undecryptable objects, or a broken chain).",
              {"job_id": T, "point_id": T, **_POLICY, "destination_id": T, "level": T, "checked": N, "failed": N,
               "error": T}),
        Event("vault.restore_test_completed", "Restore test passed", "A restore test restored a recovery point into "
              "a temporary database and its checks passed.",
              {"test_id": T, "job_id": T, "point_id": T, **_POLICY, "scope": T, "duration_s": N, "checks_passed": N,
               "checks_failed": N, "media_sampled": N, "media_ok": N}),
        Event("vault.restore_test_failed", "Restore test failed", "A restore test failed or a check didn't pass.",
              {"test_id": T, "job_id": T, "point_id": T, **_POLICY, "scope": T, "duration_s": N, "checks_passed": N,
               "checks_failed": N, "error": T}),
        Event("vault.recovery_point_created", "Recovery point created", "A recovery point was written (scheduled, "
              "manual, before an operation or before an update).",
              {"point_id": T, **_POLICY, "kind": T, "status": T, "categories": L, "instance_complete": B,
               "destination_ids": L, "operation_id": T, "created_at": D}),
        Event("vault.recovery_point_expiring", "Recovery point expiring", "Retention will remove a recovery point "
              "soon (pin it to keep it).",
              {"point_id": T, **_POLICY, "kind": T, "expires_at": D, "pinned": B}),
        Event("vault.retention_threshold_reached", "Retention threshold reached", "A policy's retention would "
              "remove recovery points, or keeps more than its limits allow.",
              {**_POLICY, "destination_id": T, "points": N, "removable": N, "reason": T}),
        Event("vault.backup_quota_reached", "Backup limit reached", "A storage, transfer or cost limit stopped "
              "backups (reason quota_reached, transfer_limit or cost_limit).",
              {**_POLICY, "destination_id": T, "reason": T, "limit": N, "used": N}),
        Event("vault.recovery_objective_violated", "Recovery objective missed", "A policy's recovery point "
              "objective (age of the newest usable point) or recovery time objective (measured or estimated "
              "restore time) is not met.",
              {**_POLICY, "objective": T, "target_minutes": N, "actual_minutes": N}),
        Event("vault.restore_completed", "Restore completed", "A restore finished (status completed or partial).",
              {"restore_id": T, "job_id": T, "point_id": T, "kind": T, "source": T, "status": T, "restored": N,
               "skipped": N, "failed": N, "duration_s": N, "requested_by_id": T}),
        Event("vault.restore_failed", "Restore failed", "A restore stopped with an error.",
              {"restore_id": T, "job_id": T, "point_id": T, "kind": T, "source": T, "error": T,
               "requested_by_id": T}),
        Event("vault.protection_blocked", "Operation blocked by protection", "An operation that requires a "
              "recovery point or backup didn't run because the protection couldn't be established.",
              {"operation_id": T, "kind": T, "requirement": T, "reason": T, "origin": T, "actor_id": T,
               "summary": T}),
    )
}  # fmt: skip
assert len(EVENTS) == 16


def event(name: str) -> Event:
    try:
        return EVENTS[name]
    except KeyError:
        raise ValueError(f"unknown Vault event {name!r}") from None


# --- realtime (channel ``vault``) ---------------------------------------------------------------------------------

REALTIME_TYPES = (
    "vault.job",  # {job_id, kind, status, step, waiting_for, progress, policy_id, point_id, restore_id, test_id}
    "vault.point",  # {point_id, status, verification, policy_id}
    "vault.alert",  # {alert_id, kind, severity, state: opened | resolved}
    "vault.restore",  # {restore_id, state, kind, source}
    "vault.bin",  # {entry_id, state, entity_type}
)
