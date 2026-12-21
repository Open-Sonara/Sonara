"""Canonical catalogue of permissions and system roles.

Migrations seed these rows; this module is what the code checks against. When adding a permission,
add it here *and* in a new migration (never edit an old one).
"""

from __future__ import annotations

from typing import Final

PERMISSIONS: Final[dict[str, str]] = {
    "library.view": "Browse the music library.",
    "library.stream": "Stream audio.",
    "library.manage": "Manage library roots, tracks, albums and artists.",
    "library.scan": "Start library scans and analysis.",
    "inbox.upload": "Hand audio files to the Inbox over the API, to be sorted into the library.",
    "metadata.edit": "Edit metadata, categories and artwork.",
    "lyrics.share": "Share lyrics with LRCLIB, a public lyrics database (shared lyrics can't be taken back).",
    "playlists.create": "Create and manage personal playlists.",
    "imports.create": "Import playlists from external sources and files.",
    "acquisition.request": "Request acquisition of missing tracks from authorized sources.",
    "acquisition.approve": "Approve or reject queued acquisitions.",
    "acquisition.manage": "Configure acquisition providers, authorized sources and limits.",
    "users.manage": "Manage users, roles and invitations.",
    "system.view": "View system health and background jobs.",
    "system.manage": "Change server settings, integrations and maintenance.",
    "audit.view": "View the audit log.",
    "flow.use": "Create, edit and run personal automations (Sonara Flow).",
    "flow.manage": "Manage system automations, anyone's workflows and runs, and the Flow settings.",
    "storage.manage": "Manage storage locations, routing, caching, migrations and replication.",
    "collections.use": "Create personal collections, monitor artists within the limits, and use collection profiles "
    "(Sonara Collections).",
    "collections.manage": "Manage shared and system collections, everyone's collection profiles and recording match "
    "reviews of shared collections.",
    "quality.use": "See audio quality, analysis and upgrade information, keep personal quality profiles and request "
    "upgrades (Sonara Quality).",
    "quality.manage": "Manage shared quality profiles and assignments, approve upgrades and changes to shared audio "
    "assets, review suspected quality problems and manage backups of replaced assets.",
    "migration.use": "Bring your own playlists, likes, ratings, follows and listening history from other music apps "
    "and export your data (Sonara Migration).",
    "migration.manage": "Connect servers, folders and storage as migration sources, adopt or copy media, import other "
    "people's data through user mappings, approve destructive migration steps, roll back any migration and change "
    "migration settings.",
    "subsonic.use": "Use Subsonic apps: create app passwords and Subsonic API keys and play the library in apps that "
    "speak the OpenSubsonic API.",
    "vault.use": "Use your recycle bin and revision history and restore your own playlists, preferences and workflows "
    "(Sonara Vault).",
    "vault.restore": "Restore library items (recordings, albums, artists, audio files, metadata) from the recycle bin, "
    "revisions and recovery points, and request library restores.",
    "vault.manage": "Manage backup policies, destinations, encryption keys, recovery points, retention, verification, "
    "restore tests, protection rules and permanent deletion (Sonara Vault).",
    "blend.use": "Create and run Blends and invite people to them (Sonara Blend).",
    "insights.use": "Create dashboards, reports and exports and share statistics (Sonara Insights).",
    "visualizer.use": "Create, import and share visualizer presets, make overlays and displays, and use lights that are "
    "open to you (Sonara Visualizer).",
}

_ALL = tuple(PERMISSIONS)
_LIBRARY_MANAGER = (
    "library.view",
    "library.stream",
    "library.manage",
    "library.scan",
    "inbox.upload",
    "metadata.edit",
    "lyrics.share",
    "playlists.create",
    "imports.create",
    "acquisition.request",
    "acquisition.approve",
    "system.view",
    "flow.use",
    "collections.use",
    "collections.manage",
    "quality.use",
    "quality.manage",
    "migration.use",
    "subsonic.use",
    "vault.use",
    "vault.restore",
    "blend.use",
    "insights.use",
    "visualizer.use",
)
_USER = (
    "library.view",
    "library.stream",
    "playlists.create",
    "imports.create",
    "flow.use",
    "collections.use",
    "quality.use",
    "migration.use",
    "subsonic.use",
    "vault.use",
    "blend.use",
    "insights.use",
    "visualizer.use",
)
_RESTRICTED = ("library.view", "library.stream")

# code -> (name, description, permissions)
SYSTEM_ROLES: Final[dict[str, tuple[str, str, tuple[str, ...]]]] = {
    "admin": ("Administrator", "Full access to every part of Sonara.", _ALL),
    "library_manager": (
        "Library manager",
        "Manages music, metadata, categories and permitted acquisitions.",
        _LIBRARY_MANAGER,
    ),
    "user": ("Standard user", "Streams music and manages personal playlists and settings.", _USER),
    "restricted": ("Restricted user", "Streams approved library content only.", _RESTRICTED),
}

ADMIN_ROLE: Final = "admin"
SELF_REGISTRATION_ROLES: Final = ("user", "restricted")
