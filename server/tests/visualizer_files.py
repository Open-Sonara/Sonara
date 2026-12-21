"""Songs with a real file behind them, for the Visualizer's stored analysis (Phase 44).

* ``music_root(db, folder)``: the library folder files are in (one per folder; made when it's asked for first).
* ``recorded(db, folder, "Title", samples)``: a track whose WAV file holds these samples (``tests/visualizer_sound.py``).
* ``part_of(db, source, "Part", start_ms, end_ms)``: a part of a compilation, without a file of its own.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, LibraryRoot, StorageLocation, StorageProvider, Track, VirtualTrack
from tests import visualizer_sound as sounds
from tests.visualizer_helpers import song


def music_root(db: Session, folder: Path) -> LibraryRoot:
    found = db.scalar(select(LibraryRoot).where(LibraryRoot.path == str(folder)))
    if found is not None:
        return found
    provider = StorageProvider(name=f"Local {uuid.uuid4().hex[:6]}", kind="local", flavor="local")
    db.add(provider)
    db.flush()
    location = StorageLocation(provider_id=provider.id, name=provider.name, purpose="library", enabled=True,
                               health_status="healthy")  # fmt: skip
    db.add(location)
    db.flush()
    root = LibraryRoot(name=provider.name, path=str(folder), read_only=True, storage_location_id=location.id)
    db.add(root)
    db.commit()
    return root


def file_row(db: Session, folder: Path, name: str, **more: Any) -> AudioFile:
    """The row of a file that lies in ``folder``."""
    stat = (folder / name).stat()
    values = {"codec": "pcm_s16le", "container": "wav", "channels": 2, "sample_rate_hz": sounds.RATE, **more}
    audio = AudioFile(library_root_id=music_root(db, folder).id, relative_path=name, size_bytes=stat.st_size,
                      mtime=datetime.fromtimestamp(stat.st_mtime, UTC), **values)  # fmt: skip
    db.add(audio)
    db.commit()
    return audio


def recorded(db: Session, folder: Path, title: str, samples: np.ndarray, **more: Any) -> Track:
    """A track with a file; ``more`` goes to ``song`` (artist, album, …)."""
    duration_ms = round(samples.shape[0] / sounds.RATE * 1000)
    track = song(db, title, duration_ms=duration_ms, **more)
    name = f"{track.id}.wav"
    sounds.write_wav(folder / name, samples)
    audio = file_row(db, folder, name, duration_ms=duration_ms, track_id=track.id)
    track.primary_audio_file_id = audio.id
    db.commit()
    return track


def part_of(db: Session, source: Track, title: str, start_ms: int, end_ms: int) -> Track:
    track = song(db, title, duration_ms=end_ms - start_ms)
    db.add(VirtualTrack(track_id=track.id, source_track_id=source.id, start_ms=start_ms, end_ms=end_ms))
    db.commit()
    return track
