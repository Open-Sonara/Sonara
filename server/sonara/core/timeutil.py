from __future__ import annotations

from datetime import UTC, datetime
from typing import overload


def utcnow() -> datetime:
    """Timezone-aware current time in UTC. Never use naive datetimes in Sonara."""
    return datetime.now(UTC)


@overload
def utc_iso(value: datetime) -> str: ...
@overload
def utc_iso(value: None) -> None: ...
def utc_iso(value: datetime | None) -> str | None:
    """A time as ISO-8601 text in UTC ending in ``Z`` (``2026-12-13T08:00:00Z``), as API answers write times; a naive
    time is taken as UTC. None stays None."""
    if value is None:
        return None
    moment = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return moment.isoformat().replace("+00:00", "Z")
