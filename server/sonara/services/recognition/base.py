"""Shared shapes for recognition: what counts as unidentified, samples, candidates and the provider interface.

A provider receives a :class:`Sample` (the file's Chromaprint fingerprint, duration and checksum) and returns
:class:`Candidate` recordings with a confidence between 0 and 1. Free providers use only what Sonara computes
locally; the optional paid services (:mod:`sonara.services.recognition.remote`) receive a short audio clip
instead, and no provider is ever mandatory. New providers implement :class:`Provider` and are added to
``service.PROVIDERS``.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import numpy as np
from sqlalchemy import ColumnElement, and_, exists, or_, select, text

from sonara.models import Artist, Track, TrackArtist
from sonara.services.library.text import fold
from sonara.services.matching import core_title

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.settings import RecognitionSettings

# Titles made only of these words, numbers and separators say nothing about the music ("track01",
# "Audio_123456", "unknown song"), nor do long hexadecimal names.
JUNK_WORDS = ("track", "trk", "audio", "song", "untitled", "unknown", "piste", "titel", "pista", "faixa",
              "traccia", "recording", "rec", "file", "mp3", "wav", "m4a", "flac")  # fmt: skip
_WORDS = "|".join(JUNK_WORDS)
_SEP = "[[:space:]_.()#-]"
_TOKEN_PG = f"(({_WORDS})?[0-9]*|[0-9a-f]{{8,}})"
JUNK_TITLE_PG = f"^{_SEP}*({_TOKEN_PG}{_SEP}+)*{_TOKEN_PG}{_SEP}*$"
_SPLIT = re.compile(r"[\s_.()#\-]+")
_TOKEN = re.compile(rf"(?:{_WORDS})?[0-9]*|[0-9a-f]{{8,}}")
UNKNOWN_ARTISTS = ("unknown artist", "unknown", "various", "")


def junk_title(title: str | None) -> bool:
    return all(_TOKEN.fullmatch(token) for token in _SPLIT.split((title or "").strip().lower()) if token)


def unidentified_reason(db: Session, track: Track) -> str | None:
    """Why ``track`` counts as unidentified, or None when its identity is known."""
    if track.musicbrainz_recording_id is not None:
        return None
    sources = track.field_sources or {}
    if sources and sources.get("title") in (None, "filename"):
        return "untagged"
    if junk_title(track.title):
        return "generic_title"
    if sources and "artists" not in sources:
        return "unknown_artist"
    primary = [link.artist_id for link in track.artist_links if link.role == "primary"]
    names = (
        set(db.scalars(select(Artist.name_normalized).where(Artist.id.in_(primary)))) if primary else set()
    )
    if not names or names <= set(UNKNOWN_ARTISTS):
        return "unknown_artist"
    return None


def unidentified_condition() -> ColumnElement[bool]:
    """SQL version of :func:`unidentified_reason` (available tracks only)."""
    sources = Track.field_sources
    has_sources = sources != text("'{}'::jsonb")
    unknown_artist = ~exists(
        select(1)
        .select_from(TrackArtist)
        .join(Artist, Artist.id == TrackArtist.artist_id)
        .where(TrackArtist.track_id == Track.id, TrackArtist.role == "primary",
               Artist.name_normalized.not_in(UNKNOWN_ARTISTS))
    )  # fmt: skip
    from sonara.models import VirtualTrack

    return and_(
        Track.available.is_(True),
        Track.musicbrainz_recording_id.is_(None),
        ~exists(select(1).select_from(VirtualTrack).where(VirtualTrack.track_id == Track.id)),
        or_(
            and_(has_sources, or_(~sources.has_key("title"), sources["title"].astext == "filename")),
            Track.title.op("~*")(JUNK_TITLE_PG),
            and_(has_sources, ~sources.has_key("artists")),
            unknown_artist,
        ),
    )


class RecognitionError(Exception):
    """Recognition failed for this track (recorded on the job)."""


class RecognitionUnavailable(RecognitionError):
    """A provider is busy or unreachable; the job is retried later."""


@dataclass(slots=True)
class Sample:
    track_id: uuid.UUID
    audio_file_id: uuid.UUID
    path: Path
    duration_s: float
    fingerprint: np.ndarray
    content_hash: bytes | None
    compressed: str | None = None  # Chromaprint's compressed form, computed when a provider needs it
    clip: bytes | None = None  # a short MP3 clip, cut when a service that listens to audio needs it
    # Phase 31: removes the staged copy of a file from a remote library (``path``) once identification is done
    cleanup: Callable[[], None] | None = None

    def close(self) -> None:
        if self.cleanup is not None:
            cleanup, self.cleanup = self.cleanup, None
            cleanup()


@dataclass(slots=True)
class Candidate:
    provider: str
    score: float  # 0..1
    recording_id: str | None = None  # MusicBrainz recording
    track_id: str | None = None  # an identified library track that is the same recording
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_s: float | None = None
    method: str = "fingerprint"  # fingerprint | checksum
    weight: int = 0  # tie-break between equal scores (e.g. how many releases carry the recording)
    values: dict[str, Any] = field(default_factory=dict)  # what applying writes as the "recognition" source
    providers: list[str] = field(default_factory=list)
    link: str | None = None  # the service's page for the song, when it gives one
    provider_name: str | None = None  # how to show the provider (a module's name, "AudD"…)

    @property
    def key(self) -> str:
        if self.recording_id:
            return f"recording:{self.recording_id}"
        if self.track_id:
            return f"track:{self.track_id}"
        return f"song:{self.song}"

    @property
    def song(self) -> str:
        return f"{fold(core_title(self.title or '') or (self.title or ''))}|{fold(self.artist or '')}"

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key, "provider": self.provider, "providers": self.providers or [self.provider],
            "score": round(self.score, 4), "method": self.method, "recording_id": self.recording_id,
            "track_id": self.track_id, "title": self.title, "artist": self.artist, "album": self.album,
            "duration_s": self.duration_s, "values": self.values, "link": self.link,
            "provider_name": self.provider_name,
        }  # fmt: skip


class Provider(Protocol):
    id: str
    name: str
    remote: bool  # asks an outside service (skipped when local results are already conclusive)

    def enabled(self, cfg: RecognitionSettings) -> bool: ...

    def identify(self, db: Session, sample: Sample) -> list[Candidate]: ...
