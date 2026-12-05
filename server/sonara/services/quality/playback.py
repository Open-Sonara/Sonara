"""QS: runtime playback asset selection (§52.24) and adaptive modes (§52.25, decisions 21 and 23).

One selection function (:func:`select`) used by ``streaming.respond`` and delivery: the preferred asset's copies first
(``tracks.primary_audio_file_id``, which honours the pin), then, when every copy is unreachable and the listener's mode
allows it (``quality.alternate_asset_fallback``, on by default; off in "original"), another present asset of the
track. Never a retired asset or a copy on a location with ``playback_allowed`` false unless explicitly authorized. An
unreachable copy is never marked corrupt. Local and remote listeners may have different policies
(``core/network.classify``).

Adaptive modes (:data:`ADAPTIVE_MODES`) map onto the existing transcode qualities and apply at track boundaries;
measured-throughput adaptive streaming isn't built (say so). :func:`delivered` builds ``listening_events.delivered``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import Track, User

ADAPTIVE_MODES = ("original", "highest_compatible", "balanced", "data_saver", "automatic", "custom")


@dataclass(frozen=True, slots=True)
class PlaybackChoice:
    """What to play: the asset, the copy (None: the library file itself), whether it is a fallback to another asset
    (``fallback_reason``: "preferred_unreachable" …) and the transcode quality the mode maps to."""

    audio_file_id: uuid.UUID
    copy_id: uuid.UUID | None = None
    fallback: bool = False
    fallback_reason: str | None = None
    quality: str | None = None


def select(db: Session, user: User, track: Track, *, network: str | None = None, mode: str | None = None,
           audio_file_id: uuid.UUID | None = None) -> PlaybackChoice:  # fmt: skip
    """Choose the asset and copy to play. ``audio_file_id`` asks for one specific non-retired asset (QX's comparison;
    ``quality.use``). ``network`` "local"/"remote" (``core/network.classify``); ``mode`` of :data:`ADAPTIVE_MODES`
    (None: the listener's playback preference)."""
    not_built("Quality playback selection")


def stream(
    db: Session, user: User, audio_file_id: uuid.UUID, request: Any, *, quality: str | None = None
) -> Any:
    """``GET /audio-files/{id}/stream``: a response streaming one specific non-retired asset (QX's comparison and
    blind tests; ``quality.use`` + ``library.stream``), through ``streaming.respond``'s machinery (ranges,
    transcoding, Phase 34 budgets) with :func:`select`'s ``audio_file_id``. Never a retired asset or a backup-only
    copy unless the caller may manage Quality."""
    not_built("Quality asset streaming")


def delivered(choice: PlaybackChoice, *, codec: str | None, transcoded_quality: str | None, network: str | None,
              bit_depth: int | None = None, sample_rate_hz: int | None = None) -> dict[str, Any]:  # fmt: skip
    """The ``listening_events.delivered`` document: ``{"audio_file_id", "codec", "bit_depth", "sample_rate_hz",
    "transcoded", "quality", "network", "fallback"}`` (what was actually delivered, from 1.8.0 on)."""
    not_built("Quality delivery capture")


__all__ = ["ADAPTIVE_MODES", "PlaybackChoice", "delivered", "select", "stream"]
