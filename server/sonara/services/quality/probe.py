"""QA: cheap technical probing on import and scan (§52.3): codec profile, bitrate mode, encoder, channel layout, FLAC
STREAMINFO MD5, header sample counts, ``lossless_basis`` "header", container/extension mismatches (reported, never
renamed) and unsupported formats. No decoding here (that's :mod:`.analysis` and :mod:`.integrity`).

The foundation already normalizes FFprobe codec and container names (``tags.normalize_codec``/``normalize_container``)
and fills ``codec_profile``/``channel_layout`` from FFprobe and ``lossless_basis`` "codec" on import and scan; QA
extends that through these functions. Changing ``SUPPORTED_EXTENSIONS`` is a module protocol change.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built
from sonara.services.quality.types import ProbeResult

if TYPE_CHECKING:
    from sonara.models import AudioFile


def probe_file(path: Path, *, extension: str | None = None) -> ProbeResult:
    """Header facts of a local file (FFprobe + Mutagen, no decode). ``extension`` is the name's extension (lower
    case, with the dot) to detect a container that doesn't match it. Never raises for a bad file: ``unsupported`` or
    an empty result says so. A local ``OSError`` propagates (the caller reports ``unavailable``, never corrupt)."""
    not_built("Quality probing")


def apply(audio: AudioFile, result: ProbeResult) -> None:
    """Copy a probe into the ``audio_files`` columns (``codec_profile``, ``bitrate_mode``, ``encoder``,
    ``channel_layout``; ``lossless``/``lossless_basis`` "header" when the probe decided losslessness and the current
    basis isn't "decoded"). Never changes ``codec``/``container`` set by the scanner unless they were "unknown"."""
    not_built("Quality probing")


def probe_audio(db: Session, audio: AudioFile, *, allow_fetch: bool = False) -> ProbeResult:
    """Probe one catalogued file through ``media.pass_for(db, audio, ("quality",), allow_fetch=…)`` and
    :func:`apply` it (flushed). Remote files are only fetched when ``allow_fetch`` (a background purpose, so Phase 34
    budgets apply)."""
    not_built("Quality probing")


__all__ = ["apply", "probe_audio", "probe_file"]
