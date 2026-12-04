"""Acquisition provider interface.

Providers are interchangeable: services depend on this protocol, never on yt-dlp directly. A provider
must only ever be given *canonical* source references built by Sonara (see ``youtube.parse_source``),
never raw user input.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

SourceKind = Literal["video", "track", "playlist", "channel"]
SINGLE_KINDS = ("video", "track")  # one item that can be acquired
FailureKind = Literal["transient", "unavailable", "policy", "invalid", "disk_full", "internal", "cancelled"]
# Phase 35: a bandwidth cap (bytes per second) for the download being made, set by the acquisition engine for
# automatic downloads (Sonara Collections' ``max_download_mbps``); None: no cap. A fixed number Sonara computes,
# never user input.
DOWNLOAD_RATE_BPS: ContextVar[int | None] = ContextVar("download_rate_bps", default=None)


class InvalidSource(ValueError):
    """The URL is not a supported, well-formed source for any provider."""


class AcquisitionError(Exception):
    def __init__(self, message: str, kind: FailureKind) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True, slots=True)
class SourceRef:
    provider: str
    kind: SourceKind
    id: str
    canonical_url: str

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.kind}:{self.id}"


@dataclass(slots=True)
class MediaInfo:
    """Metadata for a single item, as reported by the provider."""

    ref: SourceRef
    title: str
    uploader: str | None = None
    channel_id: str | None = None
    duration_s: int | None = None
    is_live: bool = False
    availability: str | None = (
        None  # public | unlisted | private | needs_auth | subscriber_only | premium_only
    )
    artist: str | None = None  # structured metadata (e.g. YouTube Music)
    track: str | None = None
    album: str | None = None
    release_year: int | None = None
    description: str | None = None  # the item's description (tracklists of long videos live here)
    chapters: list[dict[str, Any]] = field(default_factory=list)  # [{start_time, end_time, title}] in seconds


@dataclass(slots=True)
class CollectionInfo:
    ref: SourceRef
    title: str
    uploader: str | None
    entries: list[MediaInfo] = field(default_factory=list)


@dataclass(slots=True)
class Progress:
    downloaded_bytes: int | None = None
    total_bytes: int | None = None
    speed_bps: float | None = None
    eta_s: int | None = None


ProgressSink = Callable[[Progress], bool]
"""Called with progress updates; returning False requests cancellation."""


class AcquisitionProvider(Protocol):
    id: str
    name: str

    def parse(self, url: str) -> SourceRef: ...

    def describe(self, ref: SourceRef) -> MediaInfo: ...

    def enumerate(self, ref: SourceRef, *, limit: int) -> CollectionInfo: ...

    def search(self, query: str, *, limit: int) -> list[MediaInfo]: ...

    def acquire(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path: ...

    def health(self) -> dict[str, object]: ...
