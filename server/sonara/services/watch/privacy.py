"""WP: a person's Watch data in the privacy export and delete flows (§53.46): follows, monitoring targets, reminders,
the notification ledger, Discovery Inbox decisions, calendar feeds (never their tokens), Radar snapshots and
generated playlists, and their ``collection_history`` rows. Shared catalog facts (release groups, change events,
availability, provider usage) belong to no one and stay.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.watch.base import not_built


def export(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    """The person's Watch data for ``services/privacy.py``'s export (JSON-serializable; no tokens)."""
    not_built("Watch privacy export")


def delete(db: Session, user_id: uuid.UUID) -> dict[str, int]:
    """Delete the person's Watch data (counts per table). Owned music, playlists they made and likes stay."""
    not_built("Watch privacy deletion")


__all__ = ["delete", "export"]
