"""QA: spectrograms (§52.7). Rendered on demand (a ``spectrogram`` job, never a long synchronous FFmpeg call in a
request, QM25) or by the runner, into a local cache folder managed like the transcode cache (LRU within
``quality.spectrogram_cache_mb``), keyed by the file's frozen ``media_version`` and :data:`ALGORITHM_VERSION`
(:func:`cache_key`), with segment zoom. A compact text summary (so the view isn't colour-only) lives in
``audio_analysis_results.spectral["summary"]``.

Job kind registered here: ``spectrogram`` (``job.audio_file_id``; ``params``: ``{"start_ms", "end_ms", "width",
"height"}``; result ``{"key": cache_key, "ready": true}``).
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import AudioFile, QualityJob, User

ALGORITHM_VERSION = 1


def cache_dir() -> Path:
    """The local spectrogram cache folder (``<cache dir>/spectrograms``; implemented)."""
    from sonara.core.config import get_settings

    return get_settings().resolved_cache_dir / "spectrograms"


def cache_key(audio: AudioFile, *, start_ms: int | None = None, end_ms: int | None = None, width: int = 1200,
              height: int = 400) -> str:  # fmt: skip
    """The cache file name of a rendering: ``<file id hex>.<media_version>.a<algorithm>.<segment>.<w>x<h>.png``
    (implemented; stable across moves because ``media_version`` is frozen)."""
    from sonara.services.library.media_key import content_version

    segment = (
        "full"
        if start_ms is None and end_ms is None
        else f"{start_ms or 0}-{end_ms if end_ms is not None else 'end'}"
    )
    return f"{audio.id.hex}.{content_version(audio)}.a{ALGORITHM_VERSION}.{segment}.{width}x{height}.png"


def cached(audio: AudioFile, *, start_ms: int | None = None, end_ms: int | None = None, width: int = 1200,
           height: int = 400) -> Path | None:  # fmt: skip
    """The cached rendering's path, or None (touches it for the LRU)."""
    not_built("Quality spectrograms")


def request(db: Session, user: User | None, audio: AudioFile, *, start_ms: int | None = None,
            end_ms: int | None = None, width: int = 1200, height: int = 400) -> tuple[Path | None, QualityJob | None]:  # fmt: skip
    """The cached path when ready, else the (deduplicated) ``spectrogram`` job that renders it: (path, None) or
    (None, job). The route answers 202 with ``job_id`` for the latter."""
    not_built("Quality spectrograms")


def render(path: Path, out: Path, *, start_ms: int | None = None, end_ms: int | None = None, width: int = 1200,
           height: int = 400) -> dict[str, Any]:  # fmt: skip
    """Render a local file's spectrogram to ``out`` (PNG) and return its compact summary (pure apart from FFmpeg)."""
    not_built("Quality spectrograms")


def prune(*, max_mb: int) -> int:
    """Evict least recently used renderings above ``max_mb``; returns how many went."""
    not_built("Quality spectrograms")


def summary(db: Session, audio_file_id: uuid.UUID) -> dict[str, Any] | None:
    """The stored compact summary (``spectral["summary"]``), or None (implemented)."""
    from sonara.models import AudioAnalysisResult

    row = db.get(AudioAnalysisResult, audio_file_id)
    value = (row.spectral or {}).get("summary") if row is not None else None
    return value if isinstance(value, dict) else None


__all__ = ["ALGORITHM_VERSION", "cache_dir", "cache_key", "cached", "prune", "render", "request", "summary"]
