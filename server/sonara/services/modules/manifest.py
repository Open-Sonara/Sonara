"""Module manifests: validation, compatibility and the vocabularies modules may use.

A manifest is JSON (see MODULES.md in Open-Sonara/Sonara-Docs). Validation is strict: unknown keys are refused, every list is
bounded, identifiers follow fixed patterns, and user-interface extensions are data, never code. Compatibility
is checked against this server (``sonara_api_version`` must be ``1``; ``minimum_sonara_version`` must not be
newer than the running version).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from sonara import __version__
from sonara.core.errors import ValidationFailed

API_VERSION = "1"
ID = re.compile(r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+$")
SLUG = r"^[a-z0-9][a-z0-9_.-]{0,39}$"
SOURCE = r"^/[a-z0-9][a-z0-9/_.-]{0,100}$"
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")

# Module categories (spec §43). "Interfaces" says how a category plugs into Sonara in this build.
CAPABILITIES: dict[str, str] = {
    "discovery_provider": "catalog provider interface (search, lookups, recommendations)",
    "metadata_provider": "catalog provider interface (lookups) and events",
    "external_service": "catalog provider interface",
    "music_video_provider": "catalog provider interface (get_music_videos: YouTube, Vimeo or Dailymotion videos of a "
    "track, suggested for review like Sonara's own matches)",
    "recognition_provider": "recognition interface (identify fingerprints; audio clips with recognition:audio)",
    "acquisition_provider": "events and the Inbox: authorized files are uploaded to the Inbox (inbox:upload)",
    "library_scanner": "events and the REST API (library scans with library:scan, files to the Inbox with inbox:upload)",
    "filesystem_integration": "events and the Inbox: files are uploaded to the Inbox (inbox:upload)",
    "storage_integration": "storage adapters (the manifest's storage section, with storage:adapter): Sonara lists, reads, "
    "writes, copies and deletes media through the module, and streams it through Sonara",
    "notification_integration": "events (notification.created, with notifications:read)",
    "automation_integration": "events, the REST API and Sonara Flow (workflow triggers and actions: the manifest's "
    "automation section)",
    "ui_extension": "declarative user-interface extensions, slots and (with ui:custom_code) sandboxed components",
    "audio_analysis": "events and the REST API (analysis results, with analysis:write)",
    "recommendation_engine": "catalog provider interface (recommendations) and discovery sections",
    "export_provider": "events, the REST API and context actions",
    "theme": "declarative theme colors",
    "migration_integration": "migration adapters (the manifest's migration_adapters, with migration:adapter): Sonara "
    "Migration reads a source's records through the module's signed migration calls, one way into Sonara",
    "authentication_integration": "not available: modules can't sign people in",
}
UNSUPPORTED_CAPABILITIES = {"authentication_integration"}

# What a module may be granted. Each maps to Sonara permissions of its service account and API key scopes.
PERMISSIONS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "library:read": ("Read the library: tracks, albums, artists, artwork, lyrics and search.",
                     ("library.view", "library.stream"), ("library:read",)),
    "library:write": ("Edit metadata, tags, ratings and favorites.", ("library.view", "metadata.edit"),
                      ("library:read", "library:write")),
    "playback:read": ("See what is playing (only for people who share their listening with modules).",
                      ("library.stream",), ("playback:read",)),
    "playback:write": ("Control playback on devices.", ("library.stream",), ("playback:write",)),
    "playlists:read": ("Read playlists.", ("library.view",), ("playlists:read",)),
    "playlists:write": ("Create and edit playlists.", ("library.view", "playlists.create"),
                        ("playlists:read", "playlists:write")),
    "statistics:read": ("Read listening statistics.", ("library.stream",), ("statistics:read",)),
    "imports:create": ("Start playlist imports.", ("imports.create",), ("imports:write",)),
    "downloads:read": ("See the download queue.", ("acquisition.request",), ("downloads:read",)),
    "downloads:request": ("Request downloads from authorized sources.", ("acquisition.request",),
                          ("downloads:read", "downloads:write")),
    "events:subscribe": ("Receive events (hooks).", (), ()),
    "recognition:audio": ("Receive short audio clips (about 15 seconds) of music being recognized, including "
                          "microphone recordings, and send them to the module's recognition service.", (), ()),
    "users:read": ("Receive user.created events (user name only).", (), ()),
    "ui:custom_code": ("Show its own interface code (custom components) in people's browsers, in a sandbox without "
                       "network access or access to Sonara; only the files listed in its manifest, checked by checksum.",
                       (), ()),
    "library:scan": ("Start library scans and see their progress.", ("library.view", "library.scan"),
                     ("library:scan",)),
    "inbox:upload": ("Hand audio files to the Inbox, which checks them and sorts them into the library like any "
                     "other file.", ("inbox.upload",), ("inbox:write",)),
    "analysis:write": ("Store audio analysis results for tracks (tempo, key, energy…). Sonara keeps them apart from "
                       "its own analysis and never replaces its own values with them.", ("library.view",),
                       ("analysis:write",)),
    "notifications:read": ("Receive the notifications of people who share their activity with modules (not account "
                           "and security notifications), to pass them on elsewhere.", (), ()),
    "automation:triggers": ("Start workflows (Sonara Flow) with its own events, the triggers in its manifest. Events "
                            "about a person only reach that person's workflows, and only when they share their "
                            "activity with modules.", (), ("automation:events",)),
    "automation:actions": ("Be called by workflows (Sonara Flow) as a step, with the step's settings; Sonara signs every "
                           "call, and only calls an action for workflows whose owner holds the permission it "
                           "declares.", (), ()),
    "storage:adapter": ("Act as a storage adapter: Sonara keeps media on the module's storage service, and sends the "
                        "storage location's settings, credentials included, with each storage call.", (), ()),
    "versions:write": ("Add its own version types (the manifest's version_types) and suggest version types for tracks "
                       "(cover, nightcore, its own types…). Its suggestions are kept as its own; people's decisions "
                       "always win.", ("library.view",), ("versions:write",)),
    "watch:targets": ("Add its own kinds of monitoring targets to Sonara Watch (the manifest's watch_targets): Sonara "
                      "sends a target's settings (never who watches it) to the module's watch_check call within "
                      "Watch's request budget, and keeps what comes back as plain text.", (), ()),
    "migration:adapter": ("Act as a migration adapter (the manifest's migration_adapters): Sonara Migration sends a "
                          "migration source's settings, credentials included, with each migration call and imports "
                          "the records it returns, one way into Sonara, after a person approved a preview.", (), ()),
    "blend:extend": ("Take part in Sonara Blend (the manifest's blend_extensions) where a Blend's owner or administrator "
                     "chooses it: Sonara sends the musical taste, as proportions without names, recordings or numbers of "
                     "plays, of the participants who allow extensions. Extensions of one person's taste profile are asked "
                     "only for people who turned the module on for themselves.", (), ()),
    "insights:extend": ("Add to Sonara Insights (the manifest's insights_extensions): numbers, labels for recordings, "
                        "widgets, reports, export formats and what a storage provider charged. Sonara asks from "
                        "background jobs and keeps the answers. What is about a person is asked only after they turn "
                        "that extension on, with the totals they choose, never single plays.", (), ()),
    "visualizer:read": ("Follow what the Visualizer hears and shows (levels, frequency bands, beats, colors, the preset), "
                        "for lights, displays and other hardware. Never the sound itself, and only for people who "
                        "share their listening with modules.", ("library.stream",), ("visualizer:read",)),
    "visualizer:extend": ("Add to the Visualizer (the manifest's visualizer_extensions): presets it brings along, and "
                          "reading preset files of other programs. Presets are data: Sonara checks each one, and the "
                          "module's own code never runs in the page.", (), ()),
}  # fmt: skip
# Scopes only modules' service keys get (personal API keys can't use the endpoints behind them).
MODULE_ONLY_SCOPES = ("analysis:write", "automation:events", "versions:write")

# Events modules (and event webhooks) can receive. scope: system events, or user events (one person's activity).
HOOK_EVENTS: dict[str, tuple[str, str]] = {
    "track.discovered": ("system", "library:read"),
    "track.imported": ("system", "library:read"),
    "track.identification_requested": ("system", "library:read"),
    "track.metadata_updated": ("system", "library:read"),
    "track.analysis_completed": ("system", "library:read"),
    "track.duplicate_detected": ("system", "library:read"),
    "playlist.created": ("user", "playlists:read"),
    "playlist.updated": ("user", "playlists:read"),
    "playlist.sync_completed": ("user", "playlists:read"),
    "playback.started": ("user", "playback:read"),
    "playback.completed": ("user", "playback:read"),
    "discovery.requested": ("user", "library:read"),
    "library.scan_requested": ("system", "library:read"),
    "library.scan_completed": ("system", "library:read"),
    "download.requested": ("system", "downloads:read"),
    "download.completed": ("system", "downloads:read"),
    "rewind.generated": ("user", "statistics:read"),
    "user.created": ("system", "users:read"),
    "system.started": ("system", "events:subscribe"),
    "notification.created": ("user", "notifications:read"),
    # Phase 29 (Sonara Flow triggers)
    "track.removed": ("system", "library:read"),
    "track.identified": ("system", "library:read"),
    "track.identification_failed": ("system", "library:read"),
    "track.genre_assigned": ("system", "library:read"),
    "track.file_missing": ("system", "library:read"),
    "track.original_missing": ("system", "library:read"),
    "track.alternative_discovered": ("system", "library:read"),
    # Phase 33 (recording relationships)
    "track.alternative_imported": ("system", "library:read"),
    "track.original_discovered": ("system", "library:read"),
    "track.alternative_version_discovered": ("user", "library:read"),
    "track.relationship_established": ("system", "library:read"),
    "track.relationship_review_requested": ("system", "library:read"),
    "album.added": ("system", "library:read"),
    "artist.added": ("system", "library:read"),
    "download.started": ("system", "downloads:read"),
    "download.failed": ("system", "downloads:read"),
    "acquisition.approval_requested": ("system", "downloads:read"),
    "subscription.entry_added": ("user", "playlists:read"),
    "source.discovered": ("user", "downloads:read"),
    "playback.skipped": ("user", "playback:read"),
    "playback.paused": ("user", "playback:read"),
    "playback.queue_finished": ("user", "playback:read"),
    "playback.device_changed": ("user", "playback:read"),
    "listening.milestone": ("user", "statistics:read"),
    "track.liked": ("user", "library:read"),
    "track.disliked": ("user", "library:read"),
    "playlist.track_added": ("user", "playlists:read"),
    "artist.followed": ("user", "library:read"),
    "user.preference_changed": ("user", "library:read"),
    "maintenance.completed": ("system", "events:subscribe"),
    "storage.threshold_reached": ("system", "events:subscribe"),
    "backup.completed": ("system", "events:subscribe"),
    "integration.unavailable": ("system", "events:subscribe"),
    "module.installed": ("system", "events:subscribe"),
    "module.updated": ("system", "events:subscribe"),
    "job.failed": ("system", "events:subscribe"),
    # Phase 31 (Sonara Storage)
    "storage.quota_exceeded": ("system", "events:subscribe"),
    "storage.provider_unavailable": ("system", "events:subscribe"),
    "storage.provider_recovered": ("system", "events:subscribe"),
    "storage.cache_threshold_reached": ("system", "events:subscribe"),
    "storage.replication_completed": ("system", "events:subscribe"),
    "storage.migration_completed": ("system", "events:subscribe"),
    "storage.integrity_failed": ("system", "events:subscribe"),
    # Phase 34 (hybrid storage, bandwidth and cost protection): metering, budgets, enforcement, variants
    "storage.bandwidth_threshold_reached": ("system", "library:read"),
    "storage.request_threshold_reached": ("system", "library:read"),
    "storage.budget_threshold_reached": ("system", "library:read"),
    "storage.cache_hit_rate_low": ("system", "library:read"),
    "storage.billing_period_reset": ("system", "library:read"),
    "storage.abnormal_usage_detected": ("system", "library:read"),
    "storage.user_quota_exhausted": ("system", "library:read"),
    "storage.variant_generated": ("system", "library:read"),
    # Phase 35 (Sonara Collections): a person's collections (user; system collections emit without a person),
    # monitoring, catalog discoveries, owned-album completeness, and album and artist favorites
    "collection.created": ("user", "library:read"),
    "collection.updated": ("user", "library:read"),
    "collection.completed": ("user", "library:read"),
    "collection.incomplete": ("user", "library:read"),
    "collection.archived": ("user", "library:read"),
    "collection.threshold_reached": ("user", "library:read"),
    "collection.quota_reached": ("user", "library:read"),
    "collection.requirement_discovered": ("user", "library:read"),
    "collection.requirement_satisfied": ("user", "library:read"),
    "collection.requirement_unavailable": ("user", "library:read"),
    "collection.review_required": ("user", "library:read"),
    "artist.monitoring_enabled": ("user", "library:read"),
    "artist.monitoring_disabled": ("user", "library:read"),
    "artist.discography_updated": ("system", "library:read"),
    "release.discovered": ("system", "library:read"),
    "release.edition_discovered": ("system", "library:read"),
    "album.completed": ("system", "library:read"),
    "album.incomplete": ("system", "library:read"),
    "album.liked": ("user", "library:read"),
    "artist.liked": ("user", "library:read"),
    # Phase 36 (Sonara Quality): analysis, integrity, compliance with quality profiles, upgrades, backups of replaced
    # assets and rollbacks; all about shared assets (system), stable ids only (services/quality/events.py)
    "quality.analysis_completed": ("system", "library:read"),
    "quality.analysis_failed": ("system", "library:read"),
    "quality.integrity_failed": ("system", "library:read"),
    "quality.suspected_transcode": ("system", "library:read"),
    "quality.profile_violation": ("system", "library:read"),
    "quality.target_achieved": ("system", "library:read"),
    "quality.fallback_accepted": ("system", "library:read"),
    "quality.fallback_available": ("system", "library:read"),
    "quality.upgrade_available": ("system", "library:read"),
    "quality.approval_required": ("system", "library:read"),
    "quality.upgrade_started": ("system", "library:read"),
    "quality.upgrade_completed": ("system", "library:read"),
    "quality.upgrade_failed": ("system", "library:read"),
    "quality.preferred_changed": ("system", "library:read"),
    "quality.backup_created": ("system", "library:read"),
    "quality.backup_failed": ("system", "library:read"),
    "quality.backup_expiring": ("system", "library:read"),
    "quality.backup_expired": ("system", "library:read"),
    "quality.backup_quota_reached": ("system", "library:read"),
    "quality.rollback_completed": ("system", "library:read"),
    # Phase 37 (Sonara Watch): the shared catalog (system: a release's date, lifecycle and changes, collaborations,
    # music videos, failing providers, monitoring budgets) and one person's monitoring (user: pauses, reminders,
    # discovery search matches, external playlist changes); stable ids only (services/watch/events.py)
    "watch.release_date_changed": ("system", "library:read"),
    "watch.release_delayed": ("system", "library:read"),
    "watch.release_cancelled": ("system", "library:read"),
    "watch.release_available": ("system", "library:read"),
    "watch.catalog_changed": ("system", "library:read"),
    "watch.collaboration_discovered": ("system", "library:read"),
    "watch.music_video_discovered": ("system", "library:read"),
    "watch.monitoring_failed": ("system", "library:read"),
    "watch.quota_reached": ("system", "library:read"),
    "watch.monitoring_paused": ("user", "library:read"),
    "watch.monitoring_resumed": ("user", "library:read"),
    "watch.release_approaching": ("user", "library:read"),
    "watch.release_due": ("user", "library:read"),
    "watch.discovery_matched": ("user", "library:read"),
    "watch.playlist_changed": ("user", "library:read"),
    # Phase 38 (Sonara Migration): about the person who owns the migration; one per job step (records_imported is
    # batched), never one per record
    "migration.created": ("user", "library:read"),
    "migration.preview_completed": ("user", "library:read"),
    "migration.approved": ("user", "library:read"),
    "migration.started": ("user", "library:read"),
    "migration.stage_completed": ("user", "library:read"),
    "migration.records_imported": ("user", "library:read"),
    "migration.match_required": ("user", "library:read"),
    "migration.paused": ("user", "library:read"),
    "migration.resumed": ("user", "library:read"),
    "migration.quota_reached": ("user", "library:read"),
    "migration.completed": ("user", "library:read"),
    "migration.partially_completed": ("user", "library:read"),
    "migration.failed": ("user", "library:read"),
    "migration.rollback_started": ("user", "library:read"),
    "migration.rollback_completed": ("user", "library:read"),
    "migration.sync_completed": ("user", "library:read"),
    # Phase 40 (Sonara Vault, services/vault/registry.py EVENTS): instance-wide, payloads without paths, object
    # names, URLs or key ids
    "vault.backup_started": ("system", "events:subscribe"),
    "vault.backup_completed": ("system", "events:subscribe"),
    "vault.backup_failed": ("system", "events:subscribe"),
    "vault.backup_overdue": ("system", "events:subscribe"),
    "vault.verification_completed": ("system", "events:subscribe"),
    "vault.verification_failed": ("system", "events:subscribe"),
    "vault.restore_test_completed": ("system", "events:subscribe"),
    "vault.restore_test_failed": ("system", "events:subscribe"),
    "vault.recovery_point_created": ("system", "events:subscribe"),
    "vault.recovery_point_expiring": ("system", "events:subscribe"),
    "vault.retention_threshold_reached": ("system", "events:subscribe"),
    "vault.backup_quota_reached": ("system", "events:subscribe"),
    "vault.recovery_objective_violated": ("system", "events:subscribe"),
    "vault.restore_completed": ("system", "events:subscribe"),
    "vault.restore_failed": ("system", "events:subscribe"),
    "vault.protection_blocked": ("system", "events:subscribe"),
    # Phase 41 (Sonara Time Machine, services/timemachine/registry.py EVENTS): about one person's own listening
    # history; payloads carry ids, day-precision dates and counts only (never titles, notes or play timestamps)
    "timemachine.memory_available": ("user", "statistics:read"),
    "timemachine.anniversary_reached": ("user", "statistics:read"),
    "timemachine.forgotten_favorite_discovered": ("user", "statistics:read"),
    "timemachine.era_detected": ("user", "statistics:read"),
    "timemachine.chapter_created": ("user", "statistics:read"),
    "timemachine.milestone_discovered": ("user", "statistics:read"),
    "timemachine.historical_mix_generated": ("user", "statistics:read"),
    "timemachine.historical_recording_missing": ("user", "statistics:read"),
    "timemachine.history_import_completed": ("user", "statistics:read"),
    "timemachine.memory_rediscovered": ("user", "statistics:read"),
    # Phase 42 (Sonara Blend, services/blend/registry.py EVENTS): one copy per participant with an account (the copies
    # share occurrence_id); payloads carry ids, counts, states and days only, never names, taste or who did something
    "blend.created": ("user", "playlists:read"),
    "blend.member_joined": ("user", "playlists:read"),
    "blend.member_left": ("user", "playlists:read"),
    "blend.refreshed": ("user", "playlists:read"),
    "blend.generation_failed": ("user", "playlists:read"),
    "blend.track_suggested": ("user", "playlists:read"),
    "blend.track_approved": ("user", "playlists:read"),
    "blend.shared_favorite": ("user", "playlists:read"),
    "blend.compatibility_reached": ("user", "playlists:read"),
    "blend.discovery_liked": ("user", "playlists:read"),
    "blend.track_unavailable": ("user", "playlists:read"),
    "blend.track_available": ("user", "playlists:read"),
    "blend.milestone_reached": ("user", "playlists:read"),
    "blend.recap_ready": ("user", "playlists:read"),
    # Phase 43 (Sonara Insights, services/insights/registry.py EVENTS): about one person's own listening and reports;
    # payloads carry ids, counts, codes and days only (never names or listening times). A finding about the whole
    # library goes to who may manage the server.
    "insights.milestone_reached": ("user", "statistics:read"),
    "insights.streak_reached": ("user", "statistics:read"),
    "insights.favorite_artist_changed": ("user", "statistics:read"),
    "insights.genre_discovered": ("user", "statistics:read"),
    "insights.report_ready": ("user", "statistics:read"),
    "insights.report_failed": ("user", "statistics:read"),
    "insights.export_ready": ("user", "statistics:read"),
    "insights.completeness_dropped": ("system", "events:subscribe"),
    # Phase 44 (Sonara Visualizer, services/visualizer/registry.py EVENTS): about one person's own devices; ids,
    # preset references, codes and counts only. Never per beat: that is what /ws/visualizer is for.
    "visualizer.started": ("user", "visualizer:read"),
    "visualizer.stopped": ("user", "visualizer:read"),
    "visualizer.preset.changed": ("user", "visualizer:read"),
    "visualizer.companion.connected": ("user", "visualizer:read"),
    "visualizer.companion.disconnected": ("user", "visualizer:read"),
    "visualizer.error": ("user", "visualizer:read"),
}

THEME_COLORS = frozenset({"background", "surface", "surface_alt", "text", "text_muted", "accent", "accent_text",
                          "border", "danger", "success", "warning", "focus"})  # fmt: skip
# Places in the web app where modules can put content (frontend.slots). The value is the context Sonara passes to
# the module with the request (query parameters), and the module permission that context needs.
SLOTS: dict[str, tuple[str | None, str | None]] = {
    "home.top": (None, None),
    "home.bottom": (None, None),
    "library.top": (None, None),
    "search.top": (None, None),
    "stats.top": (None, None),
    "stats.bottom": (None, None),
    "queue.top": (None, None),
    "album.header": ("album_id", "library:read"),
    "album.footer": ("album_id", "library:read"),
    "artist.header": ("artist_id", "library:read"),
    "artist.footer": ("artist_id", "library:read"),
    "playlist.header": ("playlist_id", "playlists:read"),
    "playlist.footer": ("playlist_id", "playlists:read"),
    "track.details": ("track_id", "library:read"),
    # what someone is playing right now: playback:read, and only for people who share their listening with modules
    "now_playing.top": ("track_id", "playback:read"),
    "now_playing.bottom": ("track_id", "playback:read"),
    "player.extra": ("track_id", "playback:read"),
    "full_screen.bottom": ("track_id", "playback:read"),
}
# Custom components (ui:custom_code): what each can be used for, and what it may ask the web app for.
COMPONENT_TARGETS = ("embed", "seek_bar", "visualizer", "artwork", "background")
COMPONENT_CAPABILITIES = ("playback.state", "playback.control", "track.waveform", "audio.spectrum", "audio.analysis",
                          "navigate", "module.actions", "storage")  # fmt: skip
# Capabilities that hand the component what someone is listening to (see extensions.effective_capabilities).
LISTENING_CAPABILITIES = frozenset({"playback.state", "track.waveform", "audio.spectrum", "audio.analysis"})
# Capabilities that only fit some targets. audio.analysis (Phase 44): what the Visualizer's own analysis hears, up to 60
# times a second, for components that draw it; a seek bar has audio.spectrum.
CAPABILITY_TARGETS = {"audio.analysis": frozenset({"visualizer"})}
ASSET_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
               ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
               ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
               ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif", ".woff2": "font/woff2",
               ".wasm": "application/wasm", ".txt": "text/plain; charset=utf-8"}  # fmt: skip
MAX_ASSET_FILES, MAX_ASSET_BYTES, MAX_ASSETS_TOTAL = 30, 2 * 1024 * 1024, 5 * 1024 * 1024
# frontend groups whose items show content: blocks from the module (source) or an embed component; Rewind cards are
# declarative only (source)
CONTENT_GROUPS = ("sidebar", "dashboard_cards", "discovery_sections", "right_panels", "slots")
SOURCE_ONLY_GROUPS = ("rewind_cards",)
# what a static module (no service) can't have: these manifest fields, and any item with a source
STATIC_FORBIDDEN = ("entrypoint", "events", "provider", "config_schema", "frontend.context_actions",
                    "frontend.page_actions", "frontend.import_providers", "frontend.seek_bar_markers",
                    "frontend.settings_panels", "automation")  # fmt: skip
STATIC_PERMISSIONS = ("ui:custom_code", "visualizer:extend")
COMPONENT_HEIGHT = (40, 1200, 160)  # minimum, maximum, default (embeds)
REFRESH_S = (30, 86400, 300)  # minimum, maximum, default
ASSET_PATH = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}(/[A-Za-z0-9][A-Za-z0-9_.-]{0,80}){0,3}$"
PROVIDER_CAPABILITIES = ("track_search", "album_search", "artist_search", "playlist_import", "catalog_metadata",
                         "artwork", "music_videos", "audio_previews", "recommendations", "tracklists",
                         # Phase 35 (Sonara Collections): catalog work
                         "artist_discography", "release_groups", "release_tracklists", "upcoming_releases",
                         # Phase 37 (Sonara Watch): catalog changes, availability (and per region), event
                         # notifications, a label's releases, structured catalog search; module target types
                         # (manifest "watch_targets") are checked through the provider's watch_check call
                         "catalog_changes", "release_availability", "regional_availability", "event_notifications",
                         "label_releases", "catalog_search", "watch_targets")  # fmt: skip
CONFIG_KEY = r"^[a-z][a-z0-9_]{0,39}$"
MAX_CONFIG_FIELDS = 40
NETWORK_NOTE = ("Sonara can't enforce this: it doesn't run modules. Limit the module's network access where it runs "
                "(for example, an internal-only Docker network).")  # fmt: skip
SONARA_PERMISSIONS = ("library.view", "library.stream", "library.manage", "library.scan", "metadata.edit",
                      "playlists.create", "imports.create", "acquisition.request", "acquisition.approve",
                      "system.view", "system.manage")  # fmt: skip
# Sonara Flow (Phase 29): the manifest's "automation" section. Trigger and action ids have no dots, because node
# types are module.<module id>.<action id> and trigger.module.<module id>.<trigger id>.
AUTOMATION_ID = r"^[a-z0-9][a-z0-9_-]{0,39}$"
AUTOMATION_FIELD_TYPES = ("text", "textarea", "number", "boolean", "select", "multiselect", "duration", "datetime",
                          "template", "track", "album", "artist", "playlist", "genre", "mood", "key_value", "list")  # fmt: skip
AUTOMATION_VALUE_TYPES = ("text", "number", "boolean", "date", "duration", "bytes", "list", "object")
AUTOMATION_PATH = r"^[a-z_][a-z0-9_]{0,39}(\.[a-z_][a-z0-9_]{0,39}){0,3}$"
AUTOMATION_TIMEOUT_MS = (1000, 60_000, 10_000)  # minimum, maximum, default
MAX_AUTOMATION_ACTIONS, MAX_AUTOMATION_TRIGGERS, MAX_AUTOMATION_FIELDS = 30, 20, 30
# config keys a module action can't use (the engine keeps a node's retry policy under "retry")
AUTOMATION_RESERVED_KEYS = ("retry",)
# Sonara Storage (Phase 31): the manifest's "storage" section. Each provider becomes the storage flavor
# "<module id>:<key>" (at most 64 characters, the column's size); the module serves the signed storage calls.
STORAGE_PERMISSION, STORAGE_CAPABILITY = "storage:adapter", "storage_integration"
STORAGE_KEY = r"^[a-z][a-z0-9_]{1,31}$"
STORAGE_PROVIDER_KEYS = ("key", "name", "description", "config_schema", "capabilities", "max_object_mb")
STORAGE_CAPABILITIES = ("list", "head", "read", "range_read", "write", "delete", "server_side_copy", "usage")
STORAGE_REQUIRED_CAPABILITIES = ("list", "head", "read")
MAX_STORAGE_PROVIDERS, STORAGE_NAME_MAX, STORAGE_DESCRIPTION_MAX = 10, 80, 300
MAX_OBJECT_MB = 10_000_000  # the largest max_object_mb (0: no limit)
STORAGE_FLAVOR_MAX = 64
# Recording versions (Phase 33): the manifest's "version_types" (with the versions:write permission).
VERSIONS_PERMISSION = "versions:write"
VERSION_TYPE_SLUG = r"^[a-z][a-z0-9_]{1,31}$"
VERSION_TYPE_CATEGORIES = ("edit", "performance", "arrangement", "derivative", "release", "other")
VERSION_TYPE_KEYS = ("slug", "name", "description", "category", "same_performance", "keywords")
MAX_VERSION_TYPES, MAX_VERSION_KEYWORDS = 20, 20
# Sonara Watch (Phase 37): the manifest's "watch_targets", kinds of monitoring targets the module checks (its provider's
# watch_check call; permission watch:targets, provider capability watch_targets). Targets of a type are
# monitoring_targets rows of kind "module" with module_type "<module id>:<key>".
WATCH_TARGETS_PERMISSION, WATCH_TARGETS_CAPABILITY = "watch:targets", "watch_targets"
WATCH_TARGET_KEY = r"^[a-z][a-z0-9_]{1,31}$"
WATCH_TARGET_KEYS = ("key", "label", "description", "fields", "min_interval_minutes")
WATCH_ITEM_KINDS = ("release", "recording", "video", "announcement", "event")
WATCH_ITEM_FIELDS = ("id", "kind", "title", "artist", "release_title", "release_date", "published_at",
                     "musicbrainz_artist_id", "musicbrainz_release_group_id", "isrc", "url", "confidence")  # fmt: skip
MAX_WATCH_TARGETS, MAX_WATCH_TARGET_FIELDS, MAX_WATCH_ITEMS = 10, 10, 25
# Sonara Migration (Phase 38): the manifest's "migration_adapters", sources the module reads for Sonara Migration
# (permission migration:adapter, capability migration_integration). An adapter is "module:<module id>:<key>"; Sonara
# calls POST /sonara/v1/migration/<key>/<operation> (MIGRATION_OPERATIONS), signed, answers at most 1 MB.
MIGRATION_PERMISSION, MIGRATION_CAPABILITY = "migration:adapter", "migration_integration"
MIGRATION_ADAPTER_KEY = r"^[a-z][a-z0-9_]{1,31}$"
MIGRATION_ADAPTER_KEYS = ("key", "name", "description", "scope", "config_schema", "categories", "supported_versions",
                          "limitations")  # fmt: skip
MIGRATION_CATEGORY_KEYS = ("support", "reason", "incremental")
MIGRATION_OPERATIONS = ("test", "capabilities", "users", "records")
MAX_MIGRATION_ADAPTERS, MAX_MIGRATION_LIMITATIONS = 10, 20
MIGRATION_ADAPTER_MAX = 160  # "module:<module id>:<key>" fits migration_sources.adapter
WATCH_INTERVAL_MINUTES = (60, 10_080, 360)  # minimum, maximum, default
# Sonara Blend (Phase 42): the manifest's "blend_extensions", what the module adds to Blends (permission blend:extend).
# Sonara calls POST /sonara/v1/blend/<key>/<operation>, signed, from background jobs only; each kind has one operation.
# What is sent and what may come back: services/blend/extensions.py.
BLEND_PERMISSION = "blend:extend"
BLEND_EXTENSION_KEY = r"^[a-z][a-z0-9_]{1,31}$"
BLEND_EXTENSION_KEYS = ("key", "kind", "label", "description", "fields", "timeout_ms")
BLEND_KINDS: dict[str, str] = {
    "compatibility": "score", "taste_profile": "profile", "strategy": "rank", "rule": "filter", "voting": "decide",
    "statistics": "cards", "challenge": "questions", "artwork": "draw",
}  # fmt: skip
BLEND_TIMEOUT_MS = (500, 10_000, 5_000)  # minimum, maximum, default
MAX_BLEND_EXTENSIONS, MAX_BLEND_EXTENSION_FIELDS = 16, 10

# Sonara Insights (Phase 43): the manifest's "insights_extensions", what the module adds to Insights (permission
# insights:extend). Sonara calls POST /sonara/v1/insights/<key>/<operation>, signed, from background jobs only; each kind has
# one operation. What is sent and what may come back: services/insights/extension_contracts.py.
INSIGHTS_PERMISSION = "insights:extend"
# minimum_sonara_version of a module with insights_extensions: older servers refuse the manifest
INSIGHTS_SINCE = (1, 15, 0)
INSIGHTS_EXTENSION_KEY = r"^[a-z][a-z0-9_]{1,31}$"
INSIGHTS_KINDS: dict[str, str] = {
    "metric": "values", "dimension": "labels", "report": "document", "widget": "content", "billing": "charges",
    "export": "file",
}  # fmt: skip
# about one person or about the server; the others have one way
INSIGHTS_SCOPED = ("metric", "report", "widget")
# What an extension may ask for with each call → the module permission it needs besides insights:extend. Totals only:
# there is no input with single plays.
INSIGHTS_INPUTS: dict[str, dict[str, str]] = {
    "personal": {"listening_days": "statistics:read", "top_artists": "statistics:read",
                 "top_tracks": "statistics:read", "top_genres": "statistics:read"},
    "server": {"library_totals": "library:read"},
}  # fmt: skip
INSIGHTS_LABELS_NEED = "library:read"  # a dimension is sent titles and artists of the library's recordings
# who may see what an extension says about the server
INSIGHTS_READERS = ("system.manage", "storage.manage", "library.manage", "quality.manage", "acquisition.manage", "flow.manage")  # fmt: skip
INSIGHTS_UNITS = ("count", "ms", "percent", "ratio", "score", "days", "bytes", "bytes_per_second", "money", "bpm", "lufs",
                  "hz", "kbps", "rating")  # fmt: skip
INSIGHTS_COMBINE = ("sum", "average", "last")  # how a metric's days become weeks, months and a total
# The files a module may write → what Sonara serves them as (always as a download). Nothing a browser or a system runs.
INSIGHTS_FILES: dict[str, str] = {
    "csv": "text/csv", "tsv": "text/tab-separated-values", "txt": "text/plain", "md": "text/markdown",
    "json": "application/json", "jsonl": "application/x-ndjson", "xml": "application/xml", "yaml": "application/yaml",
    "ics": "text/calendar", "pdf": "application/pdf", "parquet": "application/vnd.apache.parquet",
    "sqlite": "application/vnd.sqlite3", "zip": "application/zip",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
}  # fmt: skip
INSIGHTS_REFRESH_HOURS = (1, 720, 24)  # minimum, maximum, default
INSIGHTS_FIRST_DAYS = (1, 3650, 365)  # how far back a metric is asked the first time
INSIGHTS_TIMEOUT_MS = (500, 10_000, 5_000)
MAX_INSIGHTS_EXTENSIONS, MAX_INSIGHTS_EXTENSION_FIELDS = 16, 10

# Sonara Visualizer (Phase 44): the manifest's "visualizer_extensions", what the module adds to it (permission
# visualizer:extend). "presets": preset files among the module's assets, checked when it's turned on and listed like
# installed ones; also for static modules. "importer": Sonara calls POST /sonara/v1/visualizer/<key>/import, signed, once
# per file somebody gives it, and checks the preset that comes back like any other. Neither runs in the page.
VISUALIZER_PERMISSION = "visualizer:extend"
# minimum_sonara_version of a module with visualizer_extensions or audio.analysis: older servers refuse the manifest
VISUALIZER_SINCE = (1, 16, 0)
VISUALIZER_EXTENSION_KEY = r"^[a-z][a-z0-9_]{1,31}$"
VISUALIZER_KINDS: dict[str, str | None] = {
    "presets": None,
    "importer": "import",
}  # kind → the operation Sonara calls
VISUALIZER_FILE_SUFFIX = r"^\.[a-z0-9]{1,12}$"
VISUALIZER_TIMEOUT_MS = (500, 30_000, 10_000)
# presets are files among the assets, so there can't be more of them than of those
MAX_VISUALIZER_EXTENSIONS, MAX_VISUALIZER_PRESETS, MAX_VISUALIZER_SUFFIXES = 8, MAX_ASSET_FILES, 8


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _Item(_Strict):
    id: str = Field(pattern=SLUG)
    title: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    permission: str | None = None  # a Sonara permission the viewer needs

    @field_validator("permission")
    @classmethod
    def _permission(cls, value: str | None) -> str | None:
        if value is not None and value not in SONARA_PERMISSIONS:
            raise ValueError(f"unknown Sonara permission {value!r}")
        return value


class _Content(_Item):
    """Something with content: declarative blocks from the module (``source``) or a custom component."""

    source: str | None = Field(default=None, pattern=SOURCE)  # GET /sonara/v1/ui<source> on the module
    component: str | None = Field(default=None, pattern=SLUG)  # an "embed" component (needs ui:custom_code)

    @model_validator(mode="after")
    def _one(self) -> _Content:
        if (self.source is None) == (self.component is None):
            raise ValueError("give either source (declarative content) or component (a custom component)")
        return self


class SidebarItem(_Content):
    icon: str | None = Field(default=None, pattern=r"^[a-z0-9-]{1,32}$")


class Card(_Content):
    refresh_s: int = Field(default=REFRESH_S[2], ge=REFRESH_S[0], le=REFRESH_S[1])


class Slot(Card):
    """Content in one of the web app's places (SLOTS); requests carry the place's context."""

    slot: str

    @field_validator("slot")
    @classmethod
    def _slot(cls, value: str) -> str:
        if value not in SLOTS:
            raise ValueError(f"unknown slot {value!r}; one of {', '.join(SLOTS)}")
        return value


class Markers(_Item):
    """Marks and ranges on the seek bar for the track being played (chapters, cue points, highlights)."""

    source: str = Field(pattern=SOURCE)


class Component(_Strict):
    """A custom component: the module's own HTML, CSS and JavaScript, run in a sandboxed frame (ui:custom_code)."""

    id: str = Field(pattern=SLUG)
    title: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    target: Literal["embed", "seek_bar", "visualizer", "artwork", "background"]
    entry: str = Field(pattern=ASSET_PATH)  # an .html file of manifest.assets
    capabilities: list[str] = Field(default_factory=list, max_length=len(COMPONENT_CAPABILITIES))
    height: int = Field(
        default=COMPONENT_HEIGHT[2], ge=COMPONENT_HEIGHT[0], le=COMPONENT_HEIGHT[1]
    )  # embeds: starting height (the component may resize itself)
    permission: str | None = None

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in COMPONENT_CAPABILITIES]
        if unknown:
            raise ValueError(f"unknown component capabilities: {', '.join(unknown)}")
        return sorted(set(value))

    @field_validator("permission")
    @classmethod
    def _permission(cls, value: str | None) -> str | None:
        if value is not None and value not in SONARA_PERMISSIONS:
            raise ValueError(f"unknown Sonara permission {value!r}")
        return value

    @field_validator("entry")
    @classmethod
    def _entry(cls, value: str) -> str:
        if not value.endswith(".html"):
            raise ValueError("an .html file")
        return value


class AssetFile(_Strict):
    path: str = Field(pattern=ASSET_PATH)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("path")
    @classmethod
    def _type(cls, value: str) -> str:
        suffix = "." + value.rsplit(".", 1)[-1].lower() if "." in value else ""
        if suffix not in ASSET_TYPES:
            raise ValueError(f"file type not allowed; one of {', '.join(sorted(ASSET_TYPES))}")
        return value


class Assets(_Strict):
    """The files of the module's custom components. Sonara downloads them once (from base_url, or from the module
    itself at GET /sonara/v1/assets/<path>), checks each checksum and serves them itself."""

    base_url: str | None = Field(default=None, pattern=r"^https://[^\s?#]{4,400}/$")
    files: list[AssetFile] = Field(min_length=1, max_length=MAX_ASSET_FILES)

    @field_validator("files")
    @classmethod
    def _unique(cls, value: list[AssetFile]) -> list[AssetFile]:
        if len({f.path for f in value}) != len(value):
            raise ValueError("a file is listed twice")
        return value


class Action(_Item):
    targets: list[Literal["track", "album", "artist", "playlist"]] = Field(min_length=1, max_length=4)
    action: str = Field(pattern=SLUG)
    confirm: str | None = Field(default=None, max_length=200)
    destructive: bool = False


class PageAction(_Item):
    """An action buttons on the module's own pages run (no targets)."""

    action: str = Field(pattern=SLUG)
    confirm: str | None = Field(default=None, max_length=200)
    destructive: bool = False


class ImportProvider(_Item):
    action: str = Field(pattern=SLUG)
    input: Literal["url", "text", "none"] = "url"


class MetadataField(_Item):
    entity: Literal["track", "album", "artist"]
    type: Literal["text", "number", "url", "date"] = "text"


class Theme(_Strict):
    id: str = Field(pattern=SLUG)
    name: str = Field(min_length=1, max_length=40)
    mode: Literal["dark", "light"] = "dark"
    colors: dict[str, str] = Field(max_length=16)

    @field_validator("colors")
    @classmethod
    def _colors(cls, value: dict[str, str]) -> dict[str, str]:
        for key, color in value.items():
            if key not in THEME_COLORS:
                raise ValueError(f"unknown color {key!r}")
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError(f"{key}: use #rrggbb")
        return {k: v.lower() for k, v in value.items()}


class SettingsPanel(_Item):
    """A panel in Settings. With a ``source``: the module's blocks, for each person (Settings → Module settings; its
    ``input`` and ``button`` blocks run page actions, so a module keeps per-person settings itself). Without one: the
    module's own settings form (``config_schema``), for administrators."""

    source: str | None = Field(default=None, pattern=SOURCE)


class Frontend(_Strict):
    sidebar: list[SidebarItem] = Field(default_factory=list, max_length=10)
    settings_panels: list[SettingsPanel] = Field(default_factory=list, max_length=5)
    dashboard_cards: list[Card] = Field(default_factory=list, max_length=10)
    context_actions: list[Action] = Field(default_factory=list, max_length=20)
    page_actions: list[PageAction] = Field(default_factory=list, max_length=20)
    import_providers: list[ImportProvider] = Field(default_factory=list, max_length=5)
    discovery_sections: list[Card] = Field(default_factory=list, max_length=10)
    metadata_fields: list[MetadataField] = Field(default_factory=list, max_length=20)
    rewind_cards: list[Card] = Field(default_factory=list, max_length=5)
    right_panels: list[Card] = Field(default_factory=list, max_length=5)
    themes: list[Theme] = Field(default_factory=list, max_length=5)
    slots: list[Slot] = Field(default_factory=list, max_length=20)
    seek_bar_markers: list[Markers] = Field(default_factory=list, max_length=3)
    components: list[Component] = Field(default_factory=list, max_length=10)


class ConfigField(_Strict):
    type: Literal["string", "integer", "number", "boolean"]
    title: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    default: Any = None
    enum: list[str | int | float] | None = Field(default=None, max_length=50)
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = Field(default=None, ge=1, le=10_000)
    pattern: str | None = Field(default=None, max_length=200)
    secret: bool = False
    required: bool = False


class UrlPattern(_Strict):
    kind: Literal["track", "album", "artist", "playlist"]
    pattern: str = Field(min_length=5, max_length=300)

    @field_validator("pattern")
    @classmethod
    def _pattern(cls, value: str) -> str:
        if "(?P<id>" not in value or not value.startswith("^https://"):
            raise ValueError("an anchored https pattern with a named group (?P<id>…)")
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"not a valid pattern: {exc}") from exc
        return value


class ProviderSpec(_Strict):
    name: str | None = Field(default=None, max_length=60)
    capabilities: list[str] = Field(min_length=1, max_length=len(PROVIDER_CAPABILITIES))
    url_patterns: list[UrlPattern] = Field(default_factory=list, max_length=5)

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in PROVIDER_CAPABILITIES]
        if unknown:
            raise ValueError(f"unknown provider capabilities: {', '.join(unknown)}")
        return sorted(set(value))


class Hooks(_Strict):
    timeout_ms: int = Field(default=5000, ge=500, le=10_000)
    retries: int = Field(default=3, ge=0, le=5)


class Network(_Strict):
    required: bool = True


class AutomationOption(_Strict):
    value: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=100)


class AutomationShowIf(_Strict):
    field: str = Field(pattern=CONFIG_KEY)
    equals: str | int | float | bool


class AutomationField(_Strict):
    """A setting of a module action, shown in the workflow editor (the shape of Flow's node fields, safe types)."""

    key: str = Field(pattern=CONFIG_KEY)
    label: str = Field(min_length=1, max_length=80)
    type: Literal["text", "textarea", "number", "boolean", "select", "multiselect", "duration", "datetime", "template",
                  "track", "album", "artist", "playlist", "genre", "mood", "key_value", "list"]  # fmt: skip
    required: bool = False
    expressions: bool = True  # the value may contain {{ expressions }}
    help: str | None = Field(default=None, max_length=300)
    default: str | int | float | bool | list[str] | None = None
    options: list[AutomationOption] | None = Field(default=None, max_length=50)
    min: float | None = None
    max: float | None = None
    placeholder: str | None = Field(default=None, max_length=200)
    secret: bool = False  # stored encrypted, never shown again and never exported
    show_if: AutomationShowIf | None = None

    @field_validator("key")
    @classmethod
    def _reserved(cls, value: str) -> str:
        if value in AUTOMATION_RESERVED_KEYS:
            raise ValueError(f"{value!r} is reserved")
        return value

    @model_validator(mode="after")
    def _shape(self) -> AutomationField:
        if self.type in ("select", "multiselect") and not self.options:
            raise ValueError(f"{self.key}: {self.type} fields need options")
        if self.secret and self.type != "text":
            raise ValueError(f"{self.key}: only text fields can be secret")
        return self


class AutomationProduced(_Strict):
    """An output (actions) or payload value (triggers), offered for autocomplete as nodes.<id>.<path>/trigger.<path>."""

    path: str = Field(pattern=AUTOMATION_PATH)
    type: Literal["text", "number", "boolean", "date", "duration", "bytes", "list", "object"] = "text"
    label: str = Field(min_length=1, max_length=80)


AutomationScope = Literal["personal", "shared", "system"]


def _all_scopes() -> list[AutomationScope]:
    return ["personal", "shared", "system"]


class AutomationTrigger(_Strict):
    """A trigger the module fires (POST /api/v1/modules/self/automation/events): trigger.module.<module>.<id>."""

    id: str = Field(pattern=AUTOMATION_ID)
    label: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    produces: list[AutomationProduced] = Field(default_factory=list, max_length=MAX_AUTOMATION_FIELDS)


class AutomationAction(_Strict):
    """An action workflows run (signed POST /sonara/v1/automation/actions/<id>): module.<module>.<id>. A condition
    is an action whose output holds a boolean (followed by an If node)."""

    id: str = Field(pattern=AUTOMATION_ID)
    label: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    fields: list[AutomationField] = Field(default_factory=list, max_length=MAX_AUTOMATION_FIELDS)
    produces: list[AutomationProduced] = Field(default_factory=list, max_length=MAX_AUTOMATION_FIELDS)
    destructive: bool = False
    idempotent: bool = False  # safe to call again with the same step (retries, restarts)
    permission: str | None = None  # a Sonara permission the workflow's owner must hold
    scopes: list[AutomationScope] = Field(default_factory=_all_scopes, min_length=1, max_length=3)
    dry_run: bool = False  # it handles test runs (dry_run: true) without changing anything; otherwise skipped
    timeout_ms: int = Field(
        default=AUTOMATION_TIMEOUT_MS[2], ge=AUTOMATION_TIMEOUT_MS[0], le=AUTOMATION_TIMEOUT_MS[1]
    )

    @field_validator("permission")
    @classmethod
    def _permission(cls, value: str | None) -> str | None:
        if value is not None and value not in SONARA_PERMISSIONS:
            raise ValueError(f"unknown Sonara permission {value!r}")
        return value

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, value: list[AutomationScope]) -> list[AutomationScope]:
        return [s for s in _all_scopes() if s in value]

    @model_validator(mode="after")
    def _fields(self) -> AutomationAction:
        keys = [f.key for f in self.fields]
        if len(keys) != len(set(keys)):
            raise ValueError(f"{self.id}: a field key is used twice")
        for spec in self.fields:
            if spec.show_if is not None and spec.show_if.field not in keys:
                raise ValueError(f"{self.id}.{spec.key}: show_if refers to an unknown field")
        return self


class StorageProviderSpec(_Strict):
    """One storage adapter (flavor ``<module id>:<key>``): its settings form, what it can do and its size limit."""

    key: str = Field(pattern=STORAGE_KEY)
    name: str = Field(min_length=1, max_length=STORAGE_NAME_MAX)
    description: str | None = Field(default="", max_length=STORAGE_DESCRIPTION_MAX)
    # the location's settings (the module config_schema format; "secret": true marks credentials)
    config_schema: dict[str, ConfigField] = Field(default_factory=dict, max_length=MAX_CONFIG_FIELDS)
    capabilities: list[str] = Field(min_length=1, max_length=len(STORAGE_CAPABILITIES))
    max_object_mb: int = Field(default=0, ge=0, le=MAX_OBJECT_MB, strict=True)  # 0: no limit

    @field_validator("config_schema")
    @classmethod
    def _config_keys(cls, value: dict[str, ConfigField]) -> dict[str, ConfigField]:
        for key in value:
            if not re.fullmatch(CONFIG_KEY, key):
                raise ValueError(f"config key {key!r}: lower case letters, digits and _")
        return value

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in STORAGE_CAPABILITIES]
        if unknown:
            raise ValueError(f"unknown storage capabilities: {', '.join(unknown)}")
        if len(set(value)) != len(value):
            raise ValueError("a capability is listed twice")
        missing = [c for c in STORAGE_REQUIRED_CAPABILITIES if c not in value]
        if missing:
            raise ValueError(f"every storage adapter needs {', '.join(missing)}")
        return [c for c in STORAGE_CAPABILITIES if c in value]


class Storage(_Strict):
    """Storage adapters the module provides (needs the storage:adapter permission and storage_integration)."""

    providers: list[StorageProviderSpec] = Field(min_length=1, max_length=MAX_STORAGE_PROVIDERS)

    @field_validator("providers")
    @classmethod
    def _unique(cls, value: list[StorageProviderSpec]) -> list[StorageProviderSpec]:
        if len({p.key for p in value}) != len(value):
            raise ValueError("a key is used twice")
        return value


class VersionTypeSpec(_Strict):
    """A version type the module adds (slug, name, category; keywords find it in titles)."""

    slug: str = Field(pattern=VERSION_TYPE_SLUG)
    name: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    category: Literal["edit", "performance", "arrangement", "derivative", "release", "other"] = "other"
    same_performance: bool = False
    keywords: list[str] = Field(default_factory=list, max_length=MAX_VERSION_KEYWORDS)

    @field_validator("keywords")
    @classmethod
    def _keywords(cls, value: list[str]) -> list[str]:
        from sonara.services.versions.detect import clean_keywords

        return clean_keywords(value)


class WatchTargetSpec(_Strict):
    """A kind of monitoring target the module adds (Sonara Watch): its settings form (``fields``, like config_schema
    but never secret) and how often a target may be checked at most."""

    key: str = Field(pattern=WATCH_TARGET_KEY)
    label: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    fields: dict[str, ConfigField] = Field(default_factory=dict, max_length=MAX_WATCH_TARGET_FIELDS)
    min_interval_minutes: int = Field(default=WATCH_INTERVAL_MINUTES[2], ge=WATCH_INTERVAL_MINUTES[0],
                                      le=WATCH_INTERVAL_MINUTES[1])  # fmt: skip

    @field_validator("fields")
    @classmethod
    def _fields(cls, value: dict[str, ConfigField]) -> dict[str, ConfigField]:
        for name, spec in value.items():
            if not re.fullmatch(CONFIG_KEY, name):
                raise ValueError(f"field {name!r}: lower case letters, digits and _")
            if spec.secret:
                raise ValueError(
                    f"field {name!r}: target settings are never secret (they belong to a person)"
                )
        return value


class MigrationCategorySpec(_Strict):
    """What a module adapter declares for one data category: full, partial or unsupported (with a reason), and
    whether it can fetch only what changed since the last run."""

    support: Literal["full", "partial", "unsupported"]
    reason: str | None = Field(default=None, max_length=300)
    incremental: bool = False

    @model_validator(mode="after")
    def _reason(self) -> MigrationCategorySpec:
        if self.support != "full" and not (self.reason or "").strip():
            raise ValueError("a partial or unsupported category needs a reason people can read")
        return self


class MigrationAdapterSpec(_Strict):
    """A source the module reads for Sonara Migration (adapter ``module:<module id>:<key>``): its connection form
    (``config_schema``; ``secret: true`` fields are kept encrypted with the source's credential), whether people
    (``personal``, migration.use) or administrators (``server``, migration.manage) connect it, and what it supports
    per category."""

    key: str = Field(pattern=MIGRATION_ADAPTER_KEY)
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default="", max_length=300)
    scope: Literal["personal", "server"] = "server"
    config_schema: dict[str, ConfigField] = Field(default_factory=dict, max_length=MAX_CONFIG_FIELDS)
    categories: dict[str, MigrationCategorySpec] = Field(min_length=1)
    supported_versions: str | None = Field(default=None, max_length=200)
    limitations: list[str] = Field(default_factory=list, max_length=MAX_MIGRATION_LIMITATIONS)

    @field_validator("config_schema")
    @classmethod
    def _config_keys(cls, value: dict[str, ConfigField]) -> dict[str, ConfigField]:
        for key in value:
            if not re.fullmatch(CONFIG_KEY, key):
                raise ValueError(f"config key {key!r}: lower case letters, digits and _")
        return value

    @field_validator("categories")
    @classmethod
    def _categories(cls, value: dict[str, MigrationCategorySpec]) -> dict[str, MigrationCategorySpec]:
        from sonara.services.migrate.categories import BUNDLE_ONLY, CATEGORIES

        unknown = [c for c in value if c not in CATEGORIES]
        if unknown:
            raise ValueError(f"unknown migration categories: {', '.join(unknown)}")
        bundle_only = [c for c, spec in value.items() if c in BUNDLE_ONLY and spec.support != "unsupported"]
        if bundle_only:
            raise ValueError(f"only Sonara bundles carry {', '.join(bundle_only)}: declare them unsupported")
        return value

    @field_validator("limitations")
    @classmethod
    def _limitations(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item.strip() or len(item) > 300:
                raise ValueError("each limitation is a sentence of at most 300 characters")
        return value


class BlendExtensionSpec(_Strict):
    """Something the module adds to Blends (Sonara Blend): which part (``kind``), the form a Blend's owner fills in
    (``fields``, like config_schema but never secret: they're kept with the Blend's settings) and how long Sonara waits for
    an answer. A ``taste_profile`` has no fields: each person turns it on for themselves, and their settings belong in the
    module's own settings panel."""

    key: str = Field(pattern=BLEND_EXTENSION_KEY)
    kind: Literal[
        "compatibility", "taste_profile", "strategy", "rule", "voting", "statistics", "challenge", "artwork"
    ]
    label: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    fields: dict[str, ConfigField] = Field(default_factory=dict, max_length=MAX_BLEND_EXTENSION_FIELDS)
    timeout_ms: int = Field(default=BLEND_TIMEOUT_MS[2], ge=BLEND_TIMEOUT_MS[0], le=BLEND_TIMEOUT_MS[1])

    @field_validator("fields")
    @classmethod
    def _fields(cls, value: dict[str, ConfigField]) -> dict[str, ConfigField]:
        for name, spec in value.items():
            if not re.fullmatch(CONFIG_KEY, name):
                raise ValueError(f"field {name!r}: lower case letters, digits and _")
            if spec.secret:
                raise ValueError(f"field {name!r}: a Blend's settings are never secret (use config_schema)")
        return value

    @model_validator(mode="after")
    def _personal(self) -> BlendExtensionSpec:
        if self.kind == "taste_profile" and self.fields:
            raise ValueError("a taste_profile has no fields (people's settings belong in a settings panel)")
        return self


class InsightsExtensionSpec(_Strict):
    """Something the module adds to Sonara Insights: a number per day (``metric``), labels for recordings
    (``dimension``), a small part of a dashboard (``widget``), a longer one (``report``), what a storage provider charged
    (``billing``) or a file format for exports (``export``).

    ``scope`` (metric, widget, report): ``personal``, for each person who turned it on, or ``server``, for holders of
    ``permission``. ``inputs``: the totals it would like with each call; a person may say no to each of them.
    ``fields``: the person's settings (like config_schema, never secret); settings of the whole server are the
    module's config_schema."""

    key: str = Field(pattern=INSIGHTS_EXTENSION_KEY)
    kind: Literal["metric", "dimension", "report", "widget", "billing", "export"]
    label: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    scope: Literal["personal", "server"] | None = None  # metric, report and widget only, and needed there
    permission: str | None = None  # server scope only; default system.manage
    inputs: list[str] = Field(default_factory=list, max_length=8)
    fields: dict[str, ConfigField] = Field(default_factory=dict, max_length=MAX_INSIGHTS_EXTENSION_FIELDS)
    refresh_hours: int = Field(
        default=INSIGHTS_REFRESH_HOURS[2], ge=INSIGHTS_REFRESH_HOURS[0], le=INSIGHTS_REFRESH_HOURS[1]
    )
    timeout_ms: int = Field(
        default=INSIGHTS_TIMEOUT_MS[2], ge=INSIGHTS_TIMEOUT_MS[0], le=INSIGHTS_TIMEOUT_MS[1]
    )
    # metric
    unit: str | None = None
    combine: Literal["sum", "average", "last"] | None = None
    first_days: int | None = Field(default=None, ge=INSIGHTS_FIRST_DAYS[0], le=INSIGHTS_FIRST_DAYS[1])
    # dimension
    multiple: bool | None = None  # a recording may have several of the labels
    # export
    file: str | None = None

    @field_validator("fields")
    @classmethod
    def _fields(cls, value: dict[str, ConfigField]) -> dict[str, ConfigField]:
        for name, spec in value.items():
            if not re.fullmatch(CONFIG_KEY, name):
                raise ValueError(f"field {name!r}: lower case letters, digits and _")
            if spec.secret:
                raise ValueError(
                    f"field {name!r}: a person's Insights settings are never secret (use a settings panel)"
                )
        return value

    @model_validator(mode="after")
    def _fits(self) -> InsightsExtensionSpec:
        scoped = self.kind in INSIGHTS_SCOPED
        only = {"scope": scoped, "inputs": scoped, "permission": scoped and self.scope == "server",
                "fields": self.scope == "personal" or self.kind == "export", "unit": self.kind == "metric",
                "combine": self.kind == "metric", "first_days": self.kind == "metric",
                "multiple": self.kind == "dimension", "file": self.kind == "export"}  # fmt: skip
        for name, fits in only.items():
            if not fits and getattr(self, name) not in (None, [], {}):
                kind = f"{self.scope} {self.kind}" if scoped and name != "scope" else self.kind
                raise ValueError(f"{name} means nothing for {kind} extensions")
        if scoped and self.scope is None:
            raise ValueError(f"{self.kind} extensions name their scope: personal or server")
        if self.permission is not None and self.permission not in INSIGHTS_READERS:
            raise ValueError(f"permission must be one of {', '.join(INSIGHTS_READERS)}")
        known = INSIGHTS_INPUTS.get(self.scope or "", {})
        unknown = [i for i in self.inputs if i not in known]
        if unknown:
            raise ValueError(f"unknown inputs: {', '.join(unknown)} (there are {', '.join(known)})")
        if len(set(self.inputs)) != len(self.inputs):
            raise ValueError("inputs names something twice")
        if self.kind == "metric" and self.unit not in INSIGHTS_UNITS:
            raise ValueError(f"unit must be one of {', '.join(INSIGHTS_UNITS)}")
        if self.kind == "export" and self.file not in INSIGHTS_FILES:
            raise ValueError(f"file must be one of {', '.join(INSIGHTS_FILES)}")
        return self

    def needs(self) -> set[str]:
        """The module permissions it needs besides insights:extend."""
        needed = {INSIGHTS_INPUTS[self.scope][i] for i in self.inputs} if self.scope else set()
        return needed | ({INSIGHTS_LABELS_NEED} if self.kind == "dimension" else set())


INSIGHTS_EXTENSION_KEYS = tuple(InsightsExtensionSpec.model_fields)


class VisualizerExtensionSpec(_Strict):
    """Something the module adds to the Visualizer: ``presets``, preset files among its assets (``files``), or an
    ``importer`` for files of another program (``suffixes``: which)."""

    key: str = Field(pattern=VISUALIZER_EXTENSION_KEY)
    kind: Literal["presets", "importer"]
    label: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    files: list[str] = Field(
        default_factory=list, max_length=MAX_VISUALIZER_PRESETS
    )  # presets: paths in assets
    suffixes: list[str] = Field(default_factory=list, max_length=MAX_VISUALIZER_SUFFIXES)  # importer: ".milk"
    timeout_ms: int = Field(
        default=VISUALIZER_TIMEOUT_MS[2], ge=VISUALIZER_TIMEOUT_MS[0], le=VISUALIZER_TIMEOUT_MS[1]
    )

    @model_validator(mode="after")
    def _fits(self) -> VisualizerExtensionSpec:
        needed, other = ("files", "suffixes") if self.kind == "presets" else ("suffixes", "files")
        if not getattr(self, needed):
            raise ValueError(f"{self.kind} extensions name their {needed}")
        if getattr(self, other):
            raise ValueError(f"{other} means nothing for {self.kind} extensions")
        if len(set(getattr(self, needed))) != len(getattr(self, needed)):
            raise ValueError(f"{needed} names something twice")
        if any(not re.fullmatch(ASSET_PATH, f) or not f.endswith(".json") for f in self.files):
            raise ValueError("files are .json files of the module's assets")
        if any(not re.fullmatch(VISUALIZER_FILE_SUFFIX, s) for s in self.suffixes):
            raise ValueError("suffixes look like .milk")
        return self


VISUALIZER_EXTENSION_KEYS = tuple(VisualizerExtensionSpec.model_fields)


class Automation(_Strict):
    triggers: list[AutomationTrigger] = Field(default_factory=list, max_length=MAX_AUTOMATION_TRIGGERS)
    actions: list[AutomationAction] = Field(default_factory=list, max_length=MAX_AUTOMATION_ACTIONS)

    @model_validator(mode="after")
    def _unique(self) -> Automation:
        for name, items in (("triggers", self.triggers), ("actions", self.actions)):
            ids = [i.id for i in items]
            if len(ids) != len(set(ids)):
                raise ValueError(f"automation.{name}: an id is used twice")
        return self


class Manifest(_Strict):
    id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(max_length=32)
    description: str = Field(default="", max_length=500)
    author: str = Field(default="", max_length=200)
    license: str = Field(default="", max_length=64)
    homepage: str | None = Field(default=None, max_length=500)
    repository: str | None = Field(default=None, max_length=500)
    documentation: str | None = Field(default=None, max_length=500)
    sonara_api_version: str
    minimum_sonara_version: str = "0.1.0"
    maximum_sonara_version: str | None = None
    runtime: Literal["container", "remote", "static"]  # static: no service, only frontend items and assets
    capabilities: list[str] = Field(default_factory=list, max_length=len(CAPABILITIES))
    permissions: list[str] = Field(default_factory=list, max_length=len(PERMISSIONS))
    events: list[str] = Field(default_factory=list, max_length=len(HOOK_EVENTS))
    network: Network = Field(default_factory=Network)
    entrypoint: str | None = Field(default=None, max_length=300)  # required unless runtime is static
    hooks: Hooks = Field(default_factory=Hooks)
    config_schema: dict[str, ConfigField] = Field(default_factory=dict, max_length=MAX_CONFIG_FIELDS)
    provider: ProviderSpec | None = None
    frontend: Frontend = Field(default_factory=Frontend)
    assets: Assets | None = None
    automation: Automation | None = None  # Sonara Flow triggers and actions (Phase 29)
    storage: Storage | None = None  # storage adapters (Phase 31)
    version_types: list[VersionTypeSpec] = Field(
        default_factory=list, max_length=MAX_VERSION_TYPES
    )  # Phase 33
    watch_targets: list[WatchTargetSpec] = Field(
        default_factory=list, max_length=MAX_WATCH_TARGETS
    )  # Phase 37
    migration_adapters: list[MigrationAdapterSpec] = Field(
        default_factory=list, max_length=MAX_MIGRATION_ADAPTERS
    )  # Phase 38
    blend_extensions: list[BlendExtensionSpec] = Field(
        default_factory=list, max_length=MAX_BLEND_EXTENSIONS
    )  # Phase 42
    insights_extensions: list[InsightsExtensionSpec] = Field(
        default_factory=list, max_length=MAX_INSIGHTS_EXTENSIONS
    )  # Phase 43
    visualizer_extensions: list[VisualizerExtensionSpec] = Field(
        default_factory=list, max_length=MAX_VISUALIZER_EXTENSIONS
    )  # Phase 44

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not ID.fullmatch(value):
            raise ValueError("a reverse-DNS style id like community.example.scanner (lower case)")
        return value

    @field_validator("version", "minimum_sonara_version", "maximum_sonara_version")
    @classmethod
    def _semver(cls, value: str | None) -> str | None:
        if value is not None and not SEMVER.fullmatch(value):
            raise ValueError("a version like 1.2.3")
        return value

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in CAPABILITIES]
        if unknown:
            raise ValueError(f"unknown capabilities: {', '.join(unknown)}")
        return sorted(set(value))

    @field_validator("permissions")
    @classmethod
    def _permissions(cls, value: list[str]) -> list[str]:
        unknown = [p for p in value if p not in PERMISSIONS]
        if unknown:
            raise ValueError(f"unknown permissions: {', '.join(unknown)}")
        return sorted(set(value))

    @field_validator("events")
    @classmethod
    def _events(cls, value: list[str]) -> list[str]:
        unknown = [e for e in value if e not in HOOK_EVENTS]
        if unknown:
            raise ValueError(f"unknown events: {', '.join(unknown)}")
        return sorted(set(value))

    @field_validator("entrypoint")
    @classmethod
    def _entrypoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]+(:\d{1,5})?(/[A-Za-z0-9._~/\-]*)?", value):
            raise ValueError("an http(s) address like http://example-module:8080")
        return value.rstrip("/")

    @field_validator("config_schema")
    @classmethod
    def _config_keys(cls, value: dict[str, ConfigField]) -> dict[str, ConfigField]:
        for key in value:
            if not re.fullmatch(CONFIG_KEY, key):
                raise ValueError(f"config key {key!r}: lower case letters, digits and _")
        return value

    @model_validator(mode="after")
    def _consistency(self) -> Manifest:
        if self.events and "events:subscribe" not in self.permissions:
            raise ValueError("events need the events:subscribe permission")
        if self.provider is not None and not set(self.capabilities) & {"discovery_provider", "metadata_provider",
                                                                         "external_service", "music_video_provider",
                                                                         "recommendation_engine"}:  # fmt: skip
            raise ValueError("a provider section needs a provider capability")
        if self.runtime == "static":
            self._static()
        elif self.entrypoint is None:
            raise ValueError("entrypoint: the module's address (only static modules have none)")
        self._ui()
        if self.automation is not None:
            if self.automation.triggers and "automation:triggers" not in self.permissions:
                raise ValueError("automation.triggers need the automation:triggers permission")
            if self.automation.actions and "automation:actions" not in self.permissions:
                raise ValueError("automation.actions need the automation:actions permission")
        self._storage()
        if self.version_types:
            if VERSIONS_PERMISSION not in self.permissions:
                raise ValueError(f"version_types need the {VERSIONS_PERMISSION} permission")
            if len({t.slug for t in self.version_types}) != len(self.version_types):
                raise ValueError("version_types: a slug is used twice")
        self._watch_targets()
        self._migration_adapters()
        self._blend_extensions()
        self._insights_extensions()
        self._visualizer_extensions()
        return self

    def _visualizer_extensions(self) -> None:
        """visualizer_extensions and the visualizer:extend permission go together. A static module can bring presets, but
        has no service that could read files."""
        if not self.visualizer_extensions:
            if VISUALIZER_PERMISSION in self.permissions:
                raise ValueError(f"permissions: {VISUALIZER_PERMISSION} needs visualizer_extensions")
            return
        if VISUALIZER_PERMISSION not in self.permissions:
            raise ValueError(f"visualizer_extensions need the {VISUALIZER_PERMISSION} permission")
        if len({e.key for e in self.visualizer_extensions}) != len(self.visualizer_extensions):
            raise ValueError("visualizer_extensions: a key is used twice")
        assets = {a.path for a in self.assets.files} if self.assets else set()
        for extension in self.visualizer_extensions:
            if extension.kind == "importer" and self.runtime == "static":
                raise ValueError("visualizer_extensions: a static module has no service to read files")
            missing = [f for f in extension.files if f not in assets]
            if missing:
                raise ValueError(f"visualizer_extensions.{extension.key}: {missing[0]} isn't in assets.files")
        self._since_visualizer("visualizer_extensions need")

    def _since_visualizer(self, what: str) -> None:
        if parse_version(self.minimum_sonara_version) < VISUALIZER_SINCE:
            since = ".".join(str(part) for part in VISUALIZER_SINCE)
            raise ValueError(f"{what} minimum_sonara_version {since} or later")

    def _insights_extensions(self) -> None:
        """insights_extensions and the insights:extend permission go together, and the module names every other
        permission its extensions need; static modules can't have them."""
        if not self.insights_extensions:
            if INSIGHTS_PERMISSION in self.permissions:
                raise ValueError(f"permissions: {INSIGHTS_PERMISSION} needs insights_extensions")
            return
        if self.runtime == "static":
            raise ValueError("insights_extensions: a static module has no service to ask")
        if INSIGHTS_PERMISSION not in self.permissions:
            raise ValueError(f"insights_extensions need the {INSIGHTS_PERMISSION} permission")
        if len({e.key for e in self.insights_extensions}) != len(self.insights_extensions):
            raise ValueError("insights_extensions: a key is used twice")
        for extension in self.insights_extensions:
            missing = sorted(extension.needs() - set(self.permissions))
            if missing:
                raise ValueError(f"insights_extensions: {extension.key} needs the {missing[0]} permission")
        oldest = SEMVER.fullmatch(self.minimum_sonara_version)
        if oldest is not None and tuple(int(part) for part in oldest.groups()[:3]) < INSIGHTS_SINCE:
            since = ".".join(str(part) for part in INSIGHTS_SINCE)
            raise ValueError(f"insights_extensions need minimum_sonara_version {since} or later")

    def _blend_extensions(self) -> None:
        """blend_extensions and the blend:extend permission go together; static modules can't have them."""
        if not self.blend_extensions:
            if BLEND_PERMISSION in self.permissions:
                raise ValueError(f"permissions: {BLEND_PERMISSION} needs blend_extensions")
            return
        if self.runtime == "static":
            raise ValueError("blend_extensions: a static module has no service to ask")
        if BLEND_PERMISSION not in self.permissions:
            raise ValueError(f"blend_extensions need the {BLEND_PERMISSION} permission")
        if len({e.key for e in self.blend_extensions}) != len(self.blend_extensions):
            raise ValueError("blend_extensions: a key is used twice")

    def _migration_adapters(self) -> None:
        """migration_adapters, the migration:adapter permission and the migration_integration capability go
        together; static modules can't have them (Sonara must call the module)."""
        if not self.migration_adapters:
            if MIGRATION_PERMISSION in self.permissions:
                raise ValueError(f"permissions: {MIGRATION_PERMISSION} needs migration_adapters")
            if MIGRATION_CAPABILITY in self.capabilities:
                raise ValueError(f"capabilities: {MIGRATION_CAPABILITY} needs migration_adapters")
            return
        if self.runtime == "static":
            raise ValueError("migration_adapters: a static module has no service to read sources through")
        if MIGRATION_PERMISSION not in self.permissions:
            raise ValueError(f"migration_adapters need the {MIGRATION_PERMISSION} permission")
        if MIGRATION_CAPABILITY not in self.capabilities:
            raise ValueError(f"migration_adapters need the {MIGRATION_CAPABILITY} capability")
        if len({a.key for a in self.migration_adapters}) != len(self.migration_adapters):
            raise ValueError("migration_adapters: a key is used twice")
        for adapter in self.migration_adapters:
            if len(f"module:{self.id}:{adapter.key}") > MIGRATION_ADAPTER_MAX:
                raise ValueError(f"migration_adapters.{adapter.key}: 'module:', the module id, ':' and the key "
                                 f"together are at most {MIGRATION_ADAPTER_MAX} characters")  # fmt: skip

    def _watch_targets(self) -> None:
        """watch_targets, the watch:targets permission and the provider's watch_targets capability go together."""
        capable = self.provider is not None and WATCH_TARGETS_CAPABILITY in self.provider.capabilities
        if not self.watch_targets:
            if WATCH_TARGETS_PERMISSION in self.permissions:
                raise ValueError(f"permissions: {WATCH_TARGETS_PERMISSION} needs watch_targets")
            if capable:
                raise ValueError(f"provider.capabilities: {WATCH_TARGETS_CAPABILITY} needs watch_targets")
            return
        if self.runtime == "static":
            raise ValueError("watch_targets: a static module has no service to check targets")
        if WATCH_TARGETS_PERMISSION not in self.permissions:
            raise ValueError(f"watch_targets need the {WATCH_TARGETS_PERMISSION} permission")
        if not capable:
            raise ValueError(f"watch_targets need a provider with the {WATCH_TARGETS_CAPABILITY} capability")
        if len({t.key for t in self.watch_targets}) != len(self.watch_targets):
            raise ValueError("watch_targets: a key is used twice")

    def _storage(self) -> None:
        """The storage section and its permission and capability go together; static modules can't have it."""
        if self.storage is None:
            if STORAGE_CAPABILITY in self.capabilities:
                raise ValueError(
                    f"capabilities: {STORAGE_CAPABILITY} needs the storage section (storage.providers)"
                )
            if STORAGE_PERMISSION in self.permissions:
                raise ValueError(
                    f"permissions: {STORAGE_PERMISSION} needs the storage section (storage.providers)"
                )
            return
        if self.runtime == "static":
            raise ValueError("storage: a static module has no service, so it can't provide storage")
        if STORAGE_PERMISSION not in self.permissions:
            raise ValueError(f"storage providers need the {STORAGE_PERMISSION} permission")
        if STORAGE_CAPABILITY not in self.capabilities:
            raise ValueError(f"storage providers need the {STORAGE_CAPABILITY} capability")
        for provider in self.storage.providers:
            if len(f"{self.id}:{provider.key}") > STORAGE_FLAVOR_MAX:
                raise ValueError(f"storage.providers.{provider.key}: the module id, ':' and the key together are "
                                 f"at most {STORAGE_FLAVOR_MAX} characters")  # fmt: skip

    def _static(self) -> None:
        """A static module has no service: nothing may need Sonara to call it."""
        f = self.frontend

        def present(name: str) -> bool:
            owner, _, field = name.rpartition(".")
            value = getattr(f if owner == "frontend" else self, field)
            return value is not None and value != [] and value != {}

        needs_service = [name for name in STATIC_FORBIDDEN if present(name)]
        sources = [
            i.id for group in (*CONTENT_GROUPS, *SOURCE_ONLY_GROUPS) for i in getattr(f, group) if i.source
        ]
        if needs_service or sources:
            detail = ", ".join(needs_service + [f"{s} (source)" for s in sources])
            raise ValueError(f"a static module has no service, so it can't have: {detail}")
        if set(self.permissions) - set(STATIC_PERMISSIONS):
            raise ValueError(f"a static module can only ask for {', '.join(STATIC_PERMISSIONS)}")
        if self.assets is not None and self.assets.base_url is None:
            raise ValueError("assets.base_url: a static module's files are downloaded from an https address")

    def _ui(self) -> None:
        f = self.frontend
        components = {c.id: c for c in f.components}
        if len(components) != len(f.components):
            raise ValueError("frontend.components: an id is used twice")
        if f.components and "ui:custom_code" not in self.permissions:
            raise ValueError("custom components need the ui:custom_code permission")
        if f.components and self.assets is None:
            raise ValueError("custom components need assets (the files to serve)")
        files = {a.path for a in self.assets.files} if self.assets else set()
        for component in f.components:
            if component.entry not in files:
                raise ValueError(
                    f"frontend.components.{component.id}: entry {component.entry} isn't in assets.files"
                )
            if "module.actions" in component.capabilities and not f.page_actions:
                raise ValueError(
                    f"frontend.components.{component.id}: module.actions needs frontend.page_actions"
                )
            for capability in component.capabilities:
                fits = CAPABILITY_TARGETS.get(capability)
                if fits is not None and component.target not in fits:
                    raise ValueError(f"frontend.components.{component.id}: {capability} is only for components with the "
                                     f"target {' or '.join(sorted(fits))}")  # fmt: skip
        if any("audio.analysis" in c.capabilities for c in f.components):
            self._since_visualizer("components with audio.analysis need")
        for group in (*CONTENT_GROUPS, *SOURCE_ONLY_GROUPS):
            for item in getattr(f, group):
                if item.component is None:
                    continue
                target = components.get(item.component)
                if target is None or target.target != "embed":
                    raise ValueError(f"frontend.{group}.{item.id}: component {item.component!r} isn't an embed "
                                     "component of this module")  # fmt: skip
        for card in f.rewind_cards:
            if card.component is not None:
                raise ValueError(
                    f"frontend.rewind_cards.{card.id}: Rewind cards are declarative (use source)"
                )
        for slot in f.slots:
            needs = SLOTS[slot.slot][1]
            if needs and needs not in self.permissions:
                raise ValueError(
                    f"frontend.slots.{slot.id}: the {slot.slot} slot needs the {needs} permission"
                )
        if f.seek_bar_markers and "playback:read" not in self.permissions:
            raise ValueError("frontend.seek_bar_markers needs the playback:read permission")


def parse_version(value: str) -> tuple[int, int, int]:
    match = SEMVER.fullmatch(value)
    if not match:
        return (0, 0, 0)
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def validate(data: Any) -> Manifest:
    """Parse a manifest or raise ``ValidationFailed`` with field paths (``manifest.frontend.sidebar.0.id``)."""
    if not isinstance(data, dict):
        raise ValidationFailed({"manifest": ["a JSON object"]})
    if len(json.dumps(data)) > 64_000:
        raise ValidationFailed({"manifest": ["at most 64 KB"]})
    try:
        return Manifest.model_validate(data)
    except ValidationError as exc:
        errors: dict[str, list[str]] = {}
        for err in exc.errors():
            loc = ".".join(str(p) for p in ("manifest", *err["loc"]))
            errors.setdefault(loc, []).append(str(err["msg"]).removeprefix("Value error, "))
        raise ValidationFailed(errors) from exc


def compatibility(manifest: Manifest, current: str = __version__) -> list[str]:
    """Reasons this server can't run the module (empty when compatible)."""
    return requirements(manifest.sonara_api_version, manifest.minimum_sonara_version,
                        manifest.maximum_sonara_version, current)  # fmt: skip


def requirements(
    api_version: str, minimum: str, maximum: str | None, current: str = __version__
) -> list[str]:
    """Reasons a module needing this API version and Sonara version range can't run here."""
    problems = []
    if api_version != API_VERSION:
        problems.append(f"It needs Sonara API version {api_version}; this server has {API_VERSION}.")
    if parse_version(minimum) > parse_version(current):
        problems.append(f"It needs Sonara {minimum} or newer; this server runs {current}.")
    if maximum and parse_version(maximum) < parse_version(current):
        problems.append(f"It supports Sonara up to {maximum}; this server runs {current}.")
    return problems


def warnings(manifest: Manifest) -> list[str]:
    out = []
    for cap in manifest.capabilities:
        if cap in UNSUPPORTED_CAPABILITIES:
            out.append(f"{cap}: {CAPABILITIES[cap]}.")
    if "library:write" in manifest.permissions:
        out.append("It asks to edit your library's metadata.")
    if "downloads:request" in manifest.permissions:
        out.append("It asks to request downloads; only your authorized sources are ever used.")
    if "ui:custom_code" in manifest.permissions:
        out.append(
            "It asks to run its own interface code in people's browsers (sandboxed, without network access)."
        )
    if manifest.storage is not None:
        out.append("It asks to act as a storage adapter: Sonara sends the storage locations' settings, credentials "
                   "included, to it with every storage call, and media stored there passes through it.")  # fmt: skip
    if manifest.entrypoint and manifest.entrypoint.startswith("http://") and manifest.runtime == "remote":
        out.append("Its address is not encrypted (http) and it runs outside this server.")
    if manifest.automation is not None:
        risky = [a.label for a in manifest.automation.actions if a.destructive]
        if risky:
            out.append(
                f"Some of its workflow actions can make changes that can't be undone: {', '.join(risky)}."
            )
    return out


def network(manifest: Manifest) -> dict[str, Any]:
    """What the manifest says about network access, and that Sonara can't enforce it."""
    if manifest.runtime == "static":
        return {
            "required": False,
            "enforced": False,
            "note": "Static modules have no service, so no network access.",
        }
    if manifest.network.required:
        return {"required": True, "enforced": False, "note": f"It needs network access. {NETWORK_NOTE}"}
    return {"required": False, "enforced": False,
            "note": f"It says it doesn't need network access beyond Sonara. {NETWORK_NOTE}"}  # fmt: skip


def checksum(data: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
