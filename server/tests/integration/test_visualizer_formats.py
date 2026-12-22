"""Phase 44, the stored analysis of files in other formats: one song as WAV, FLAC, ALAC, MP3, AAC, Ogg Vorbis and Opus gives
the same tempo, beats, levels, loudness and side, so what the picture follows doesn't depend on how the file was encoded
(spec 59.53, "multiple audio formats"). Lossy formats leave out the very highest sounds, so the top band isn't compared."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest

from sonara.services.quality import decoding
from sonara.services.visualizer import envelope, sound
from tests import visualizer_sound as sounds

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not decoding.available(), reason="FFmpeg isn't installed"),
]

BPM = 124.0
# name: (file name, what FFmpeg encodes it with)
FORMATS = {
    "flac": ("song.flac", ["-c:a", "flac"]),
    "alac": ("alac.m4a", ["-c:a", "alac"]),
    "mp3": ("song.mp3", ["-c:a", "libmp3lame", "-b:a", "192k"]),
    "aac": ("aac.m4a", ["-c:a", "aac", "-b:a", "192k"]),
    "vorbis": ("song.ogg", ["-c:a", "libvorbis", "-q:a", "5"]),
    "opus": ("song.opus", ["-c:a", "libopus", "-b:a", "128k"]),
}
LOSSLESS = {"flac", "alac"}


def _encode(wav: Path, target: Path, codec: list[str]) -> Path:
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav), *codec,  # noqa: S603, S607
                    str(target)], check=True, timeout=120)  # fmt: skip
    return target


@pytest.fixture(scope="module")
def song(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, sound.Sound]:
    """A 30-second song, its left side twice as loud as its right, as WAV, and the analysis of that file."""
    made = sounds.four_on_the_floor(BPM, seconds=30).samples
    samples = np.stack([made[:, 0], made[:, 0] * 0.5], axis=1)
    wav = sounds.write_wav(tmp_path_factory.mktemp("formats") / "song.wav", samples)
    found = envelope.analyse(wav, channels=2)
    assert found is not None
    return wav, found


def _beats_agree(found: list[float], reference: list[float], within: float = 0.04) -> float:
    """How many of the reference's beats have one of ``found`` within 40 ms."""
    distance = np.abs(np.array(found)[:, None] - np.array(reference)[None, :])
    return float((distance.min(axis=0) < within).mean())


def _lufs(loudness: np.ndarray) -> float:
    return float(np.mean(loudness.astype(np.float64)) / 255 * 70 - 70)


@pytest.mark.parametrize("name", list(FORMATS))
def test_every_format_is_heard_the_same(song: tuple[Path, sound.Sound], name: str) -> None:
    wav, reference = song
    file_name, codec = FORMATS[name]
    found = envelope.analyse(_encode(wav, wav.parent / file_name, codec), channels=2)
    assert found is not None, f"{name} wasn't decoded"

    # the same length: an encoder's padding is taken off again
    assert abs(found.duration_ms - reference.duration_ms) <= 60, (name, found.duration_ms)
    frames = min(found.frames, reference.frames)

    # tempo within 1 %, and the same beats within 40 ms
    assert reference.bpm is not None and abs(reference.bpm - BPM) / BPM < 0.01, reference.bpm
    assert found.bpm is not None and abs(found.bpm - BPM) / BPM < 0.01, (name, found.bpm)
    assert _beats_agree(found.beats, reference.beats) >= 0.95, name

    # loudness and level: within half a LU, and the bands (but the top one) within 1.5 dB on average and moving alike
    assert abs(_lufs(found.loudness[:frames]) - _lufs(reference.loudness[:frames])) < 0.5, name
    db_per_byte = (sound.MAX_DB - sound.MIN_DB) / 255
    ours = found.bands[:frames, :-1].astype(np.float64) * db_per_byte
    theirs = reference.bands[:frames, :-1].astype(np.float64) * db_per_byte
    assert np.abs(ours.mean(axis=0) - theirs.mean(axis=0)).max() < (0.5 if name in LOSSLESS else 1.5), name
    for band in range(ours.shape[1]):
        if theirs[:, band].std() > 1:
            assert np.corrcoef(ours[:, band], theirs[:, band])[0, 1] > 0.9, (name, band)

    # the left side stays louder
    side = found.balance[:frames].astype(np.float64).mean() - 128
    assert side < -20, (name, side)
    assert abs(side - (reference.balance[:frames].astype(np.float64).mean() - 128)) < 4, name
