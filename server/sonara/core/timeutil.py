from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    """Timezone-aware current time in UTC. Never use naive datetimes in Sonara."""
    return datetime.now(UTC)
