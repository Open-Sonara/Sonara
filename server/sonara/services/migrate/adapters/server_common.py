"""What the server and streaming adapters share (builder MS: ``subsonic``, ``plex``, ``jellyfin``/``emby``,
``lidarr``, ``spotify_api``, ``tidal_api``; decisions §3-§5, §13, §15).

* **Read-only by construction.** Every adapter names the source methods it may call (:func:`allow`); anything else is
  a programming error that never reaches the source (no scrobble, star, rating, playlist update or "mark played").
* **Times** from any source shape (:func:`parse_time`): ISO 8601 with or without an offset, Jellyfin's seven fraction
  digits, epoch seconds or milliseconds; dates a source uses for "never" (year 1 and the like) are ``None``.
* **Item failures** (:func:`failure`): something a source can't give for one account or one item is an
  :class:`~sonara.services.migrate.adapters.module.InvalidRecord` instance in ``Page.records`` (the engine counts it,
  the job ends "completed with errors"), never a fake record and never a failure of the other accounts' data.
* **Per-account credentials** (:func:`user_secret`): servers whose data is readable only with each account's own key
  (Subsonic) keep those keys in the source credential's ``extra`` map as ``user:<source user id>``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from sonara.core.timeutil import utcnow
from sonara.models import MigrationSource
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import AdapterContext, CapabilityReport, Support
from sonara.services.migrate.adapters.module import InvalidRecord
from sonara.services.migrate.base import SourceUnreachable, safe_message

_FRACTION = re.compile(r"(\.\d{6})\d+")
_MBID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_EARLIEST = datetime(1900, 1, 1, tzinfo=UTC)
PAGE_SIZE = 500  # records asked of a server per request (well under every documented limit)


class ReadOnlyViolation(RuntimeError):
    """An adapter tried to call a source method outside its read-only list (a bug; nothing was sent)."""


def allow(name: str, allowed: Iterable[str]) -> None:
    """Refuse a source call that isn't in the adapter's read-only list (before anything is sent)."""
    if name not in allowed:
        raise ReadOnlyViolation(f"{name!r} isn't one of this adapter's read-only calls")


def require_http(ctx: AdapterContext) -> Any:
    """The source's HTTP client (server sources always have one)."""
    if ctx.http is None or not ctx.source.base_url:
        raise SourceUnreachable("This source has no address.", details={"reason": "no_address"})
    return ctx.http


def require_credential(ctx: AdapterContext) -> Any:
    if ctx.credential is None or not ctx.credential.secret:
        raise SourceUnreachable(
            "This source has no credential: add one and test the connection again.",
            details={"reason": "no_credential"},
        )
    return ctx.credential


def user_secret(ctx: AdapterContext, source_user_id: str) -> str | None:
    """A source account's own secret, kept in the credential's ``extra`` as ``user:<source user id>``."""
    if not source_user_id or ctx.credential is None:
        return None
    return ctx.credential.extra.get(f"user:{source_user_id}") or None


def parse_time(value: Any) -> datetime | None:
    """A UTC time from what a source sent (ISO text, epoch seconds or milliseconds); None when absent or a "never"
    placeholder."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        if isinstance(value, int | float) or (isinstance(value, str) and value.strip().lstrip("-").isdigit()):
            number = float(value)
            if number <= 0:
                return None
            moment = datetime.fromtimestamp(number / 1000 if number > 1e11 else number, UTC)
        else:
            raw = _FRACTION.sub(r"\1", str(value).strip())
            if raw.endswith(("Z", "z")):
                raw = raw[:-1] + "+00:00"
            moment = datetime.fromisoformat(raw)
            moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None
    if moment < _EARLIEST or moment > utcnow() + timedelta(days=2):
        return None
    return moment


def as_dict(value: Any) -> dict[str, Any]:
    """``value`` when it is a JSON object, else an empty one (sources send anything)."""
    return value if isinstance(value, dict) else {}


def iso(moment: datetime | None) -> str | None:
    return moment.astimezone(UTC).isoformat() if moment is not None else None


def to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number


def positive(value: Any) -> int | None:
    number = to_int(value)
    return number if number is not None and number > 0 else None


def mbid(value: Any) -> str | None:
    """A MusicBrainz id when ``value`` looks like one (anything else is dropped, never guessed)."""
    text = str(value or "").strip().lower()
    return text if _MBID.match(text) else None


def mbids(values: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for value in values:
        for part in re.split(r"[;/,]", str(value or "")):
            found = mbid(part)
            if found and found not in out:
                out.append(found)
    return out[:20]


def names(values: Iterable[Any], *, limit: int = 20) -> list[str]:
    """Plain-text names, duplicates and empties removed, in order."""
    out: list[str] = []
    for value in values:
        name = rec.text(value, rec.NAME_MAX)
        if name and name not in out:
            out.append(name)
    return out[:limit]


def isrc(value: Any) -> str | None:
    """The first ISRC of a value or a list (12 characters, letters and digits)."""
    items = value if isinstance(value, list) else [value]
    for item in items:
        text = re.sub(r"[^A-Za-z0-9]", "", str(item or "")).upper()
        if len(text) == 12:
            return text
    return None


def selected_libraries(source: MigrationSource) -> list[str]:
    """The libraries an administrator picked (``settings.libraries``; empty: all)."""
    raw = (source.settings or {}).get("libraries") or []
    return [str(x) for x in raw if str(x).strip()][:100] if isinstance(raw, list) else []


def setting(source: MigrationSource, key: str) -> str | None:
    value = (source.settings or {}).get(key)
    text = str(value).strip() if value is not None else ""
    return text[:255] or None


def failure(reason: str) -> InvalidRecord:
    """An item failure for ``Page.records`` (plain text; no paths, URLs or secrets)."""
    return InvalidRecord(safe_message(reason, 300))


def version_tuple(text: Any) -> tuple[int, ...]:
    """``"1.42.1.8946-abc"`` → ``(1, 42, 1, 8946)`` (digits only, at most four parts)."""
    parts: list[int] = []
    for piece in re.split(r"[.\-+ ]", str(text or "")):
        if not piece.isdigit():
            break
        parts.append(int(piece))
        if len(parts) == 4:
            break
    return tuple(parts)


def declared(adapter_id: str, version: str | None, categories: dict[str, Support]) -> CapabilityReport:
    """A report from a declaration (a copy each time: probes narrow it)."""
    return CapabilityReport(adapter=adapter_id, version=version,
                            categories={k: Support(v.level, v.reason, v.incremental)
                                        for k, v in categories.items()})  # fmt: skip


def area(level: str, reason: str | None = None, incremental: bool = False) -> Support:
    return Support(level, reason, incremental)


def stable_id(prefix: str, value: Any) -> str:
    """A source id with a kind prefix (``track:123``), so ids of different kinds never collide in mappings."""
    return rec.source_key(f"{prefix}:{value}")


def run_marker() -> str:
    """When a pass started (kept in its cursor, so a resumed pass keeps the same incremental checkpoint)."""
    return utcnow().isoformat()


__all__ = [
    "PAGE_SIZE",
    "ReadOnlyViolation",
    "allow",
    "area",
    "as_dict",
    "declared",
    "failure",
    "iso",
    "isrc",
    "mbid",
    "mbids",
    "names",
    "parse_time",
    "positive",
    "require_credential",
    "require_http",
    "run_marker",
    "selected_libraries",
    "setting",
    "stable_id",
    "to_int",
    "user_secret",
    "version_tuple",
]  # fmt: skip
