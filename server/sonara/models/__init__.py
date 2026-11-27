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
from sonara.models.acquisition import AcquisitionSource, DownloadJob
from sonara.models.imports import ImportBatch, ImportEntry
from sonara.models.integrations import ProviderAccount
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
from sonara.models.playback import (
    ListeningEvent,
    PlaybackQueue,
    PlaybackQueueEntry,
    UserTrackStatistics,
)
from sonara.models.playlists import Favorite, Playlist, PlaylistEntry, PlaylistFolder, UserRating
from sonara.models.subscriptions import SourceSubscription, SourceSyncRun, SubscriptionEntry
from sonara.models.system import AuditLog, Notification, ScheduledTask, SystemSetting

__all__ = [
    "AcquisitionSource",
    "Album",
    "Artist",
    "Artwork",
    "AudioFile",
    "AuditLog",
    "AuthSession",
    "Device",
    "DownloadJob",
    "Favorite",
    "ImportBatch",
    "ImportEntry",
    "Invite",
    "LibraryRoot",
    "LibraryScan",
    "ListeningEvent",
    "Notification",
    "Permission",
    "PlaybackQueue",
    "PlaybackQueueEntry",
    "Playlist",
    "PlaylistEntry",
    "PlaylistFolder",
    "ProviderAccount",
    "Role",
    "RolePermission",
    "ScheduledTask",
    "SourceSubscription",
    "SourceSyncRun",
    "SubscriptionEntry",
    "SystemSetting",
    "Track",
    "TrackArtist",
    "User",
    "UserPreferences",
    "UserRating",
    "UserRole",
    "UserTrackStatistics",
]
