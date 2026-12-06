"""Shared basics of Sonara Migration: its errors, its settings and a page of results."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import NoReturn

from sqlalchemy.orm import Session

from sonara.core.errors import SonaraError
from sonara.core.logging import redact_text
from sonara.services.collections.base import NotSupported as CollectionsNotSupported
from sonara.services.settings import MigrationSettings, get_group


class NotSupported(CollectionsNotSupported):
    """Something Sonara Migration can't do on this server (API code ``not_supported``, HTTP 501): a platform Sonara
    can't read, a module source type whose module is off or no longer offers it, or a source type or category marked
    unavailable. A subclass of Collections' error, like Watch's and Quality's. Callers handle it honestly: the route,
    step or page says what is unavailable, never fakes it."""


def unavailable(feature: str) -> NoReturn:
    """Raise :class:`NotSupported` for something Migration can't do on this server (``details.feature`` names it)."""
    raise NotSupported(f"{feature} isn't available on this server.", details={"feature": feature})


class PreviewStale(SonaraError):
    """Approval refused: the preview expired, or the plan, the source or its capabilities changed since it was made
    (``details.reason``: ``preview_expired``, ``preview_stale`` or ``fingerprint_mismatch``). Preview it again."""

    status_code, code = 409, "preview_stale"


class SourceUnreachable(SonaraError):
    """The source didn't answer, refused the credentials or isn't allowed by the network policy. The message is safe
    to show (no credentials, no full URL with secrets)."""

    status_code, code = 502, "source_unreachable"


class UnreadableFile(SonaraError):
    """An uploaded export can't be read safely (``details.reason``: ``unsafe_path``, ``link``, ``special_file``,
    ``too_many_members``, ``member_too_large``, ``too_large``, ``ratio``, ``not_an_archive``, ``encrypted``,
    ``entities``, ``malformed``, ``too_big_to_load``)."""

    status_code, code = 422, "unreadable_file"


_URL = re.compile(r"\b([a-z][a-z0-9+.-]*)://[^\s'\"<>]+", re.IGNORECASE)
_WINDOWS_PATH = re.compile(r"\b[a-z]:[\\/][^\s'\"<>]*", re.IGNORECASE)
_UNC_PATH = re.compile(r"\\\\[^\s'\"<>]+")
_POSIX_PATH = re.compile(r"(?<![\w.:/])/(?:[^\s'\"<>/]+/)+[^\s'\"<>]*")


def safe_message(text: object, limit: int = 500) -> str:
    """An error text safe to store in reports, events and API answers: secrets redacted (``core/logging``), URLs cut
    to their scheme and host, absolute paths replaced by ``[path]``, at most ``limit`` characters."""
    message = redact_text(str(text))

    def _url(match: re.Match[str]) -> str:
        rest = match.group(0).split("://", 1)[1]
        host = rest.split("/", 1)[0].rsplit("@", 1)[-1]
        return f"{match.group(1)}://{host}"

    message = _URL.sub(_url, message)
    message = _UNC_PATH.sub("[path]", message)
    message = _WINDOWS_PATH.sub("[path]", message)
    message = _POSIX_PATH.sub("[path]", message)
    return message[:limit]


def settings(db: Session) -> MigrationSettings:
    """The ``migration`` settings group (validated defaults when nothing is stored)."""
    return get_group(db, "migration", MigrationSettings)


@dataclass(slots=True)
class Page[T]:
    """One page of a list; ``next_cursor`` is opaque (``core.pagination``) and None at the end."""

    items: list[T] = field(default_factory=list)
    next_cursor: str | None = None


__all__ = [
    "NotSupported",
    "Page",
    "PreviewStale",
    "SourceUnreachable",
    "UnreadableFile",
    "settings",
    "unavailable",
]
