"""Generate small, valid audio files with tags for tests (no binary fixtures in the repository)."""

from __future__ import annotations

import io
import struct
import wave
from pathlib import Path

import numpy as np
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, TSRC, TXXX
from mutagen.wave import WAVE
from PIL import Image

_MP3_FRAME_HEADER = bytes([0xFF, 0xFB, 0x90, 0x44])  # MPEG-1 Layer III, 128 kbps, 44.1 kHz, joint stereo
_MP3_FRAME_LEN = 417  # 144 * 128000 / 44100
_SAMPLES_PER_FRAME = 1152


def png_bytes(color: tuple[int, int, int] = (200, 60, 40), size: int = 300) -> bytes:
    image = Image.new("RGB", (size, size), color)
    for x in range(size // 2):
        for y in range(size // 3):
            image.putpixel((x, y), (20, 120, 200))
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def make_mp3(
    path: Path,
    *,
    title: str | None = "Song",
    artist: str | list[str] | None = "Artist",
    album: str | None = "Album",
    album_artist: str | None = None,
    track: str | None = "1/10",
    disc: str | None = None,
    year: str | None = "2020",
    genre: str | None = None,
    isrc: str | None = None,
    explicit: bool | None = None,
    seconds: float = 3.0,
    picture: bytes | None = None,
) -> Path:
    frames = max(1, int(seconds * 44100 / _SAMPLES_PER_FRAME))
    frame = _MP3_FRAME_HEADER + bytes(_MP3_FRAME_LEN - len(_MP3_FRAME_HEADER))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(frame * frames)
    tags = ID3()
    if title is not None:
        tags.add(TIT2(encoding=3, text=title))
    if artist is not None:
        tags.add(TPE1(encoding=3, text=artist if isinstance(artist, list) else [artist]))
    if album is not None:
        tags.add(TALB(encoding=3, text=album))
    if album_artist is not None:
        tags.add(TPE2(encoding=3, text=album_artist))
    if track is not None:
        tags.add(TRCK(encoding=3, text=track))
    if disc is not None:
        tags.add(TPOS(encoding=3, text=disc))
    if year is not None:
        tags.add(TDRC(encoding=3, text=year))
    if genre is not None:
        tags.add(TCON(encoding=3, text=genre))
    if isrc is not None:
        tags.add(TSRC(encoding=3, text=isrc))
    if explicit is not None:
        tags.add(TXXX(encoding=3, desc="ITUNESADVISORY", text="1" if explicit else "2"))
    if picture is not None:
        tags.add(APIC(encoding=3, mime="image/png", type=3, desc="cover", data=picture))
    tags.save(path)
    return path


def make_flac(
    path: Path,
    *,
    tags: dict[str, str | list[str]] | None = None,
    seconds: float = 4.0,
    sample_rate: int = 96000,
    bits: int = 24,
    picture: bytes | None = None,
) -> Path:
    total = int(seconds * sample_rate)
    # STREAMINFO: block sizes, frame sizes, then 20-bit rate | 3-bit channels-1 | 5-bit bps-1 | 36-bit samples.
    packed = (sample_rate << 44) | ((2 - 1) << 41) | ((bits - 1) << 36) | total
    streaminfo = struct.pack(">HH", 4096, 4096) + b"\x00" * 6 + packed.to_bytes(8, "big") + b"\x00" * 16
    header = bytes([0x80]) + len(streaminfo).to_bytes(3, "big")  # last metadata block, type STREAMINFO
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC" + header + streaminfo)
    audio = FLAC(path)
    for key, value in (tags or {}).items():
        audio[key] = value if isinstance(value, list) else [value]
    if picture is not None:
        pic = Picture()
        pic.type = 3
        pic.mime = "image/png"
        pic.data = picture
        audio.add_picture(pic)
    audio.save()
    return path


def make_wav(path: Path, *, title: str = "Wave", artist: str = "Wave Artist", seconds: float = 1.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * int(8000 * seconds))
    audio = WAVE(path)
    audio.add_tags()
    assert audio.tags is not None
    audio.tags.add(TIT2(encoding=3, text=title))
    audio.tags.add(TPE1(encoding=3, text=artist))
    audio.save()
    return path


def music_like(seed: int, seconds: float = 60.0, rate: int = 44100) -> np.ndarray:
    """Music-like test audio (Phase 33): a gliding melody with harmonics, a bass line, a sweeping pad and noise on the
    beat, so audio comparisons have something to hold on to (silence and steady tones don't)."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * rate)) / rate
    notes = 220 * 2 ** (rng.integers(0, 24, size=int(seconds * 4) + 2) / 12)
    step = np.floor(t * 4).astype(int)
    glide = np.clip((t * 4 - step) * 6, 0, 1)
    phase = np.cumsum(notes[step + 1] ** glide * notes[step] ** (1 - glide)) / rate
    envelope = 0.6 + 0.4 * np.sin(2 * np.pi * rng.uniform(2, 5) * t)
    bass = 55 * 2 ** (rng.integers(0, 12, size=int(seconds) + 2) / 12)
    pad = 440 * 2 ** (0.5 * np.sin(2 * np.pi * rng.uniform(0.05, 0.2) * t))
    signal = (0.35 * envelope * np.sin(2 * np.pi * phase) + 0.15 * envelope * np.sin(4 * np.pi * phase)
              + 0.25 * np.sin(2 * np.pi * np.cumsum(bass[np.floor(t).astype(int)]) / rate)
              + 0.1 * np.sin(2 * np.pi * np.cumsum(pad) / rate)
              + 0.2 * (np.mod(t, 0.5) < 0.03) * rng.standard_normal(t.size))  # fmt: skip
    return np.asarray(signal / np.max(np.abs(signal)) * 0.8)


def write_wav(path: Path, signal: np.ndarray, rate: int = 44100) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(signal, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def tag_wav(path: Path, *, title: str, artist: str, album: str | None = None) -> Path:
    audio = WAVE(path)
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    audio.tags.add(TIT2(encoding=3, text=title))
    audio.tags.add(TPE1(encoding=3, text=artist))
    if album is not None:
        audio.tags.add(TALB(encoding=3, text=album))
    audio.save()
    return path
