"""Source user discovery (builder MS; decisions §17, spec §54.26): the accounts a server source has and what each
one's data the given credentials can read. The mapping actions are MX's (``accounts.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from sonara.models import MigrationSource, User
from sonara.services.migrate.base import not_built


@dataclass(slots=True)
class SourceUser:
    source_user_id: str
    name: str
    display_name: str | None = None
    is_admin: bool = False
    readable: dict[str, str] = field(default_factory=dict)  # category -> support level with these credentials


def discover(db: Session, user: User, source: MigrationSource) -> list[SourceUser]:
    """The source's accounts (plain text names; never matched to Sonara accounts automatically)."""
    not_built("Discovering source accounts")


__all__ = ["SourceUser", "discover"]
