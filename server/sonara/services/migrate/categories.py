"""The vocabulary every part of Sonara Migration shares: data categories (§54.4), capability support levels and
report areas (§54.7). No imports beyond the standard library, so the module manifest validator can use it.

A category is what a person ticks in the wizard and what the engine runs as stages (``migration_job_stages.category``).
They run in ``CATEGORIES`` order: accounts first, then media and the catalog it brings, then what refers to
recordings (playlists, likes, history), then monitoring and automation on top.
"""

from __future__ import annotations

from dataclasses import dataclass

# capability report (§54.7, decisions §5)
SUPPORT_LEVELS = (
    "full",
    "partial",
    "unsupported",
    "needs_permission",
    "needs_export",
    "needs_setup",
    "unknown",
)
# levels an adapter can declare statically (the others come from a live probe of the source)
DECLARED_LEVELS = ("full", "partial", "unsupported")
# levels a category can actually run with
RUNNABLE_LEVELS = ("full", "partial")
AREAS = ("libraries", "users", "media_files", "playlists", "favorites", "history", "ratings", "collections",
         "monitoring", "incremental", "export_limits", "required_permissions")  # fmt: skip


@dataclass(frozen=True, slots=True)
class CategoryInfo:
    key: str
    label: str
    description: str
    owner: str  # the builder area that implements it (documentation; see contracts.md)
    personal: bool  # a person with migration.use may import it into their own account
    # the normalized record type adapters yield for it (services/migrate/records.py); "" for a category only a
    # Sonara bundle carries (BUNDLE_ONLY: its own documents, read by the bundle adapter, never a module's records)
    record: str


_INFO = (
    CategoryInfo(
        "users",
        "Accounts",
        "Source accounts mapped to Sonara accounts (administrators only).",
        "MX",
        False,
        "user",
    ),
    CategoryInfo(
        "media",
        "Audio files",
        "The audio files themselves: adopted where they are, copied or moved.",
        "MA",
        False,
        "track",
    ),
    CategoryInfo(
        "storage",
        "Storage references",
        "Where copies of the media are kept (Sonara Storage).",
        "MA",
        False,
        "track",
    ),
    CategoryInfo(
        "library",
        "Recordings, artists and albums",
        "The catalog: recordings matched to Sonara's by "
        "identity, artists and albums, reference-only recordings for what has no file.",
        "MI",
        False,
        "track",
    ),
    CategoryInfo(
        "metadata",
        "Metadata and genres",
        "Titles, credits, genres and other tags, under the metadata policy you choose.",
        "MI",
        False,
        "track",
    ),
    CategoryInfo(
        "artwork",
        "Artwork",
        "Album and artist artwork (only when better than what Sonara has).",
        "MI",
        False,
        "track",
    ),
    CategoryInfo(
        "tags", "Custom tags", "Your own tags (library-wide: everyone sees them).", "ML", False, "tag"
    ),
    CategoryInfo(
        "playlists",
        "Playlists",
        "Playlists and playlist folders, in order, duplicates kept.",
        "ML",
        True,
        "playlist",
    ),
    CategoryInfo(
        "smart_playlists",
        "Smart playlists",
        "Smart playlists: rules where the source exposes them, otherwise their current tracks.",
        "ML",
        True,
        "smart_playlist",
    ),
    CategoryInfo("favorites", "Favorites", "Liked or starred recordings.", "ML", True, "favorite"),
    CategoryInfo(
        "ratings", "Ratings", "Recording ratings, converted to Sonara's 1-5 stars.", "ML", True, "rating"
    ),
    CategoryInfo("follows", "Followed artists", "Artists you follow.", "ML", True, "follow"),
    CategoryInfo(
        "play_counts",
        "Play counts",
        "Play and skip counts and last-played dates the source keeps without the individual plays.",
        "MH",
        True,
        "aggregate",
    ),
    CategoryInfo("history", "Listening history", "Individual plays with their dates.", "MH", True, "listen"),
    CategoryInfo("wishlist", "Wishlist", "Recordings you want but don't have.", "MI", True, "track"),
    CategoryInfo(
        "collections",
        "Collections",
        "Sonara Collections (created paused, acquisition off).",
        "MC",
        True,
        "monitor",
    ),
    CategoryInfo(
        "monitoring",
        "Monitored artists and releases",
        "Artists and releases a source monitors (imported paused).",
        "MC",
        True,
        "monitor",
    ),
    CategoryInfo(
        "quality_profiles",
        "Quality preferences",
        "Quality profiles (imported for review).",
        "MC",
        False,
        "quality_profile",
    ),
    CategoryInfo(
        "automation",
        "Automations",
        "Workflows from a Sonara bundle (imported turned off).",
        "MC",
        False,
        "",
    ),
    CategoryInfo("lyrics", "Lyrics", "Lyrics people entered (Sonara bundles only).", "MP", False, ""),
    CategoryInfo("music_videos", "Music videos", "Music video links.", "MP", False, "track"),
    CategoryInfo("preferences", "User preferences", "Supported personal preferences.", "MP", True, ""),
    CategoryInfo(
        "settings",
        "Application settings",
        "Supported server settings (administrators only).",
        "MP",
        False,
        "",
    ),
)
INFO: dict[str, CategoryInfo] = {c.key: c for c in _INFO}
CATEGORIES: tuple[str, ...] = tuple(INFO)
PERSONAL_CATEGORIES: tuple[str, ...] = tuple(c.key for c in _INFO if c.personal)
# categories only a Sonara bundle carries: module adapters may declare them only as unsupported
BUNDLE_ONLY: tuple[str, ...] = tuple(c.key for c in _INFO if not c.record)


def position(category: str) -> int:
    """The order a category runs in (unknown categories last)."""
    return CATEGORIES.index(category) if category in INFO else len(CATEGORIES)


__all__ = [
    "AREAS",
    "BUNDLE_ONLY",
    "CATEGORIES",
    "DECLARED_LEVELS",
    "INFO",
    "PERSONAL_CATEGORIES",
    "RUNNABLE_LEVELS",
    "SUPPORT_LEVELS",
    "CategoryInfo",
    "position",
]
