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
from sonara.models.library import LibraryRoot
from sonara.models.system import AuditLog, Notification, ScheduledTask, SystemSetting

__all__ = [
    "AuditLog",
    "AuthSession",
    "Device",
    "Invite",
    "LibraryRoot",
    "Notification",
    "Permission",
    "Role",
    "RolePermission",
    "ScheduledTask",
    "SystemSetting",
    "User",
    "UserPreferences",
    "UserRole",
]
