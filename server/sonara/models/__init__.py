"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from sonara.models.accounts import (
    AuthSession,
    Device,
    Invite,
    Permission,
    Role,
    RolePermission,
    User,
    UserPreferences,
    UserRole,
)
from sonara.models.library import (
    Album,
    Artist,
    Artwork,
    AudioFile,
    LibraryRoot,
    LibraryScan,
    Track,
    TrackArtist,
)
from sonara.models.system import AuditLog, Notification, ScheduledTask, SystemSetting

__all__ = [
    "Album",
    "Artist",
    "Artwork",
    "AudioFile",
    "AuditLog",
    "AuthSession",
    "Device",
    "Invite",
    "LibraryRoot",
    "LibraryScan",
    "Notification",
    "Permission",
    "Role",
    "RolePermission",
    "ScheduledTask",
    "SystemSetting",
    "Track",
    "TrackArtist",
    "User",
    "UserPreferences",
    "UserRole",
]
