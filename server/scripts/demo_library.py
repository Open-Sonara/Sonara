"""Generate a demo library: synthesized music, generated cover art, fictional artists and two synchronized lyrics.

Useful for demo servers, screenshots and end-to-end tests that need real audio (waveforms, the spectrum).

    cd server
    uv run python scripts/demo_library.py ~/Music/Demo                      # 8 albums, about 35 tracks
    uv run python scripts/demo_library.py ~/Music/Demo --albums 1 --seconds 40  # one short album

Tracks are FLAC or MP3 when FFmpeg is on the PATH (or given with --ffmpeg), WAV otherwise. Everything is generated
here: the music, the artists and the covers are made up, so the library can be shared freely.
"""

from __future__ import annotations

import io
import math
import random
import subprocess
import wave
from pathlib import Path

import numpy as np
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK
from PIL import Image, ImageDraw, ImageFilter

RATE = 44100
NOTES = {
    "C": 0,
    "C#": 1,
    "D": 2,
    "D#": 3,
    "E": 4,
    "F": 5,
    "F#": 6,
    "G": 7,
    "G#": 8,
    "A": 9,
    "A#": 10,
    "B": 11,
}

ALBUMS = [
    {"artist": "Nova Lines", "album": "Night Signals", "year": 2025, "genre": "Synthwave", "bpm": 104, "key": "A",
     "minor": True, "style": "synth", "palette": [(76, 29, 149), (219, 39, 119), (17, 12, 30)], "art": "sun",
     "format": "flac", "tracks": ["Opening Credits", "Midnight Drive", "Neon Rain", "Afterglow", "Coastline 1987"]},
    {"artist": "Aurora Fields", "album": "Lanterns", "year": 2024, "genre": "Ambient", "bpm": 72, "key": "D",
     "minor": False, "style": "ambient", "palette": [(16, 185, 129), (14, 116, 144), (6, 24, 32)], "art": "aurora",
     "format": "flac", "tracks": ["Paper Boats", "Glasshouse", "Northbound", "Slow Lights"]},
    {"artist": "Cinder & Vale", "album": "Low Light", "year": 2023, "genre": "Lo-fi", "bpm": 84, "key": "F",
     "minor": False, "style": "lofi", "palette": [(234, 88, 12), (120, 53, 15), (28, 16, 10)], "art": "grain",
     "format": "mp3", "tracks": ["Ember Line", "Hollow Hours", "Sunday Tape", "Window Seat", "Last Train Home"]},
    {"artist": "Kestrel", "album": "Field Notes", "year": 2022, "genre": "Folk", "bpm": 96, "key": "G",
     "minor": False, "style": "pluck", "palette": [(202, 178, 120), (101, 115, 66), (36, 38, 26)], "art": "rings",
     "format": "flac", "tracks": ["Low Tide", "Bramble", "Morning Ferry", "Lighthouse Keeper"]},
    {"artist": "Marlow Tide", "album": "Saltwater", "year": 2026, "genre": "House", "bpm": 120, "key": "E",
     "minor": True, "style": "house", "palette": [(37, 99, 235), (56, 189, 248), (8, 20, 48)], "art": "waves",
     "format": "mp3", "tracks": ["Undertow", "Blue Hour", "Riptide", "Harbour Lights", "Salt & Static"]},
    {"artist": "Juniper Static", "album": "Signals From Home", "year": 2021, "genre": "Downtempo", "bpm": 90,
     "key": "C", "minor": True, "style": "downtempo", "palette": [(220, 38, 38), (60, 10, 20), (12, 6, 8)],
     "art": "grid", "format": "mp3", "tracks": ["Static Bloom", "Radio Silence", "Homeward", "Red Shift"]},
    {"artist": "Halcyon Park", "album": "Weekend Static", "year": 2025, "genre": "Indie Electronic", "bpm": 122,
     "key": "A#", "minor": False, "style": "indie", "palette": [(250, 204, 21), (249, 115, 22), (40, 30, 10)],
     "art": "stripes", "format": "mp3", "tracks": ["Golden Hour", "Bike Lanes", "Polaroid", "Rooftop Summer"]},
    {"artist": "Echo Arcade", "album": "Pixel Hearts", "year": 2020, "genre": "Chiptune", "bpm": 140, "key": "E",
     "minor": False, "style": "chip", "palette": [(34, 197, 94), (217, 70, 239), (10, 10, 24)], "art": "pixels",
     "format": "mp3", "tracks": ["Insert Coin", "High Score", "Level Select", "Continue?"]},
]  # fmt: skip

LYRICS = {
    "Midnight Drive": ["City lights in the rear view", "Radio low, just me and you", "Every sign says keep going",
                       "Midnight drive, the road is glowing", "Hold the wheel, hold the night", "Chasing stars in neon light",
                       "We don't need a destination", "Just the hum of the conversation"],
    "Paper Boats": ["Fold the morning into paper", "Set it down on quiet water", "Watch it drift beyond the lanterns",
                    "Every light a little harbour", "Slowly, slowly, let it go", "Where it lands we'll never know"],
    "Golden Hour": ["Sun is low on the avenue", "Everything's a warmer hue", "Hands up out the window now",
                    "Golden hour, we don't know how", "Hold it still, the light won't stay", "Summer's only one more day"],
}  # fmt: skip


def freq(semitone_from_a4: float) -> float:
    return 440.0 * 2 ** (semitone_from_a4 / 12)


def chord_progression(root: int, minor: bool) -> list[list[int]]:
    # semitones relative to A4 for each chord: i-VI-III-VII (minor) or I-V-vi-IV (major)
    base = root - 9 - 12  # one octave below the key's root near A3
    steps = [(0, "m"), (8, "M"), (3, "M"), (10, "M")] if minor else [(0, "M"), (7, "M"), (9, "m"), (5, "M")]
    chords = []
    for offset, quality in steps:
        third = 3 if quality == "m" else 4
        chords.append([base + offset, base + offset + third, base + offset + 7])
    return chords


def envelope(n: int, attack: float, release: float) -> np.ndarray:
    a, r = max(1, int(attack * RATE)), max(1, int(release * RATE))
    env = np.ones(n)
    env[:a] = np.linspace(0, 1, min(a, n))[: min(a, n)]
    if r < n:
        env[-r:] *= np.linspace(1, 0, r)
    return env


def osc(kind: str, f: float, t: np.ndarray) -> np.ndarray:
    phase = 2 * np.pi * f * t
    if kind == "sine":
        return np.sin(phase)
    if kind == "square":
        return np.sign(np.sin(phase)) * 0.6
    if kind == "saw":
        return 2 * ((f * t) % 1) - 1
    if kind == "tri":
        return 2 * np.abs(2 * ((f * t) % 1) - 1) - 1
    raise ValueError(kind)


def smooth(signal: np.ndarray, width: int) -> np.ndarray:
    kernel = np.ones(width) / width
    return np.convolve(signal, kernel, mode="same")


def make_track(spec: dict, number: int, seconds: float, rng: random.Random) -> np.ndarray:
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    beat = 60.0 / spec["bpm"]
    bar = beat * 4
    chords = chord_progression(NOTES[spec["key"]] + (number % 3) * 0, spec["minor"])
    style = spec["style"]
    mix = np.zeros(n)
    # song structure: intro (quiet), verse, build, chorus, breakdown, chorus, outro
    shape_points = [
        (0.0, 0.25),
        (0.12, 0.5),
        (0.3, 0.65),
        (0.42, 1.0),
        (0.6, 0.45),
        (0.7, 1.0),
        (0.9, 0.8),
        (1.0, 0.0),
    ]
    xs = np.array([p[0] for p in shape_points]) * seconds
    ys = np.array([p[1] for p in shape_points])
    shape = np.interp(t, xs, ys)
    chord_len = bar * (2 if style in ("ambient", "downtempo") else 1)
    pad_kind = {"synth": "saw", "ambient": "sine", "lofi": "tri", "pluck": "tri", "house": "saw", "downtempo": "sine",
                "indie": "saw", "chip": "square"}[style]  # fmt: skip
    # pads / chords
    i = 0
    while i * chord_len < seconds:
        start = int(i * chord_len * RATE)
        end = min(n, int((i + 1) * chord_len * RATE))
        seg_t = t[start:end] - t[start]
        chord = chords[i % len(chords)]
        seg = np.zeros(end - start)
        for note in chord:
            f = freq(note + 12)
            seg += osc(pad_kind, f, seg_t) * 0.18 + osc("sine", f * 1.003, seg_t) * 0.12
        if style == "pluck":
            # arpeggiated plucks instead of a sustained pad
            seg = np.zeros(end - start)
            step = beat / 2
            k = 0
            while k * step < chord_len:
                s0 = int(k * step * RATE)
                s1 = min(len(seg), s0 + int(step * 1.6 * RATE))
                if s0 >= len(seg):
                    break
                note = chord[k % 3] + 12 + (12 if k % 4 == 3 else 0)
                tt = seg_t[s0:s1] - seg_t[s0]
                seg[s0:s1] += osc("tri", freq(note), tt) * np.exp(-tt * 5) * 0.5
                k += 1
        seg *= envelope(len(seg), 0.05 if style != "ambient" else 1.2, 0.2 if style != "ambient" else 1.0)
        mix[start:end] += seg
        i += 1
    # bass on each beat (root of the chord)
    if style not in ("ambient",):
        k = 0
        while k * beat < seconds:
            s0 = int(k * beat * RATE)
            s1 = min(n, s0 + int(beat * 0.9 * RATE))
            chord = chords[int(k * beat // chord_len) % len(chords)]
            tt = t[s0:s1] - t[s0]
            mix[s0:s1] += osc("sine", freq(chord[0] - 12), tt) * np.exp(-tt * 3) * 0.45
            k += 1
    # drums
    if style in ("synth", "house", "indie", "lofi", "downtempo", "chip"):
        noise = np.random.default_rng(rng.randint(0, 10_000)).standard_normal(int(0.2 * RATE))
        k = 0
        while k * beat < seconds:
            s0 = int(k * beat * RATE)
            section = shape[min(s0, n - 1)]
            if section > 0.4:
                # kick: a falling sine
                s1 = min(n, s0 + int(0.25 * RATE))
                tt = t[s0:s1] - t[s0]
                mix[s0:s1] += np.sin(2 * np.pi * (50 + 120 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 9) * 0.9
            # hi-hat on off-beats
            h0 = s0 + int(beat / 2 * RATE)
            h1 = min(n, h0 + len(noise))
            if h0 < n and section > 0.3:
                hat = np.diff(noise, prepend=0)[: h1 - h0] * np.exp(-np.arange(h1 - h0) / RATE * 60) * 0.12
                mix[h0:h1] += hat
            # snare on 2 and 4
            if k % 2 == 1 and section > 0.55:
                s1 = min(n, s0 + int(0.15 * RATE))
                tt = t[s0:s1] - t[s0]
                mix[s0:s1] += noise[: s1 - s0] * np.exp(-tt * 25) * 0.35
            k += 1
    # lead melody in choruses
    scale = [0, 2, 3, 5, 7, 8, 10] if spec["minor"] else [0, 2, 4, 5, 7, 9, 11]
    lead_kind = "square" if style == "chip" else ("sine" if style in ("ambient", "downtempo") else "tri")
    step = beat / (2 if style != "ambient" else 1)
    k = 0
    root = NOTES[spec["key"]] - 9
    melody = [rng.choice(scale) for _ in range(16)]
    while k * step < seconds:
        s0 = int(k * step * RATE)
        if shape[min(s0, n - 1)] > 0.85 and rng.random() > 0.25:
            s1 = min(n, s0 + int(step * 0.95 * RATE))
            tt = t[s0:s1] - t[s0]
            note = root + 12 + melody[k % 16]
            mix[s0:s1] += osc(lead_kind, freq(note), tt) * envelope(len(tt), 0.01, 0.05) * 0.22
        k += 1
    mix *= 0.35 + 0.65 * shape
    if style == "lofi":
        mix = smooth(mix, 6)
        mix += np.random.default_rng(7).standard_normal(n) * 0.004  # tape hiss
    mix /= max(1e-6, np.max(np.abs(mix)))
    return (mix * 0.85).astype(np.float32)


def cover(spec: dict, size: int = 800) -> bytes:
    a, b, dark = spec["palette"]
    image = Image.new("RGB", (size, size), dark)
    draw = ImageDraw.Draw(image)
    art = spec["art"]
    rng = random.Random(spec["album"])  # noqa: S311 - repeatable generated music, not security
    if art == "sun":  # synthwave sun over a grid
        for y in range(size):
            mix = y / size
            draw.line(
                [(0, y), (size, y)], fill=tuple(int(dark[i] * (1 - mix) + a[i] * mix * 0.6) for i in range(3))
            )
        cx, cy, r = size // 2, int(size * 0.48), int(size * 0.26)
        for y in range(cy - r, cy + r):
            mix = (y - (cy - r)) / (2 * r)
            color = tuple(int(b[i] * (1 - mix) + (250, 204, 21)[i] * mix) for i in range(3))
            half = int(math.sqrt(max(0, r * r - (y - cy) ** 2)))
            if (y - cy) > 0 and ((y - cy) // 14) % 2 == 1:
                continue
            draw.line([(cx - half, y), (cx + half, y)], fill=color)
        horizon = int(size * 0.66)
        draw.rectangle([0, horizon, size, size], fill=dark)
        for k in range(12):
            y = horizon + int((k / 12) ** 2 * (size - horizon))
            draw.line([(0, y), (size, y)], fill=b, width=2)
        for k in range(-10, 11):
            draw.line([(cx + k * 30, horizon), (cx + k * 140, size)], fill=b, width=2)
    elif art == "aurora":
        for k in range(6):
            points = [
                (x, int(size * (0.3 + 0.08 * k) + 60 * math.sin(x / 90 + k))) for x in range(0, size + 20, 20)
            ]
            draw.line(points, fill=a if k % 2 == 0 else b, width=40)
        image = image.filter(ImageFilter.GaussianBlur(28))
        draw = ImageDraw.Draw(image)
        for _ in range(140):
            x, y = rng.randrange(size), rng.randrange(int(size * 0.5))
            draw.ellipse([x, y, x + 2, y + 2], fill=(230, 240, 255))
    elif art == "grain":
        for y in range(size):
            mix = y / size
            draw.line([(0, y), (size, y)], fill=tuple(int(a[i] * (1 - mix) + b[i] * mix) for i in range(3)))
        draw.ellipse([size * 0.25, size * 0.25, size * 0.75, size * 0.75], fill=dark)
        draw.ellipse([size * 0.44, size * 0.44, size * 0.56, size * 0.56], fill=a)
        noise = np.random.default_rng(3).integers(-22, 22, (size, size, 1))
        image = Image.fromarray(np.clip(np.asarray(image).astype(int) + noise, 0, 255).astype("uint8"))
    elif art == "rings":
        image = Image.new("RGB", (size, size), a)
        draw = ImageDraw.Draw(image)
        for k in range(14, 0, -1):
            r = k * size // 28
            draw.ellipse([size // 2 - r, size // 2 - r, size // 2 + r, size // 2 + r],
                         outline=b if k % 2 else dark, width=6)  # fmt: skip
    elif art == "waves":
        for y in range(size):
            mix = y / size
            draw.line([(0, y), (size, y)], fill=tuple(int(b[i] * (1 - mix) + a[i] * mix) for i in range(3)))
        for k in range(9):
            points = [
                (x, int(size * (0.45 + 0.06 * k) + 18 * math.sin(x / 40 + k * 0.8)))
                for x in range(0, size + 10, 10)
            ]
            draw.line(points, fill=(255, 255, 255), width=3)
    elif art == "grid":
        cells = 8
        step = size // cells
        for i in range(cells):
            for j in range(cells):
                if rng.random() > 0.55:
                    draw.rectangle([i * step + 6, j * step + 6, (i + 1) * step - 6, (j + 1) * step - 6],
                                   fill=a if rng.random() > 0.3 else b)  # fmt: skip
    elif art == "stripes":
        for k in range(-size, size, 60):
            draw.polygon(
                [(k, 0), (k + 30, 0), (k + 30 + size, size), (k + size, size)], fill=a if (k // 60) % 2 else b
            )
        draw.ellipse([size * 0.3, size * 0.3, size * 0.7, size * 0.7], fill=dark)
    elif art == "pixels":
        step = size // 16
        heart = ["0110110", "1111111", "1111111", "0111110", "0011100", "0001000"]
        for y, row in enumerate(heart):
            for x, cell in enumerate(row):
                if cell == "1":
                    draw.rectangle(
                        [(x + 4.5) * step, (y + 5) * step, (x + 5.5) * step - 4, (y + 6) * step - 4], fill=b
                    )
        for _ in range(40):
            x, y = rng.randrange(16), rng.randrange(16)
            draw.rectangle([x * step, y * step, (x + 1) * step - 4, (y + 1) * step - 4], fill=a)
    out = io.BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=90)
    return out.getvalue()


def write_wav(path: Path, samples: np.ndarray) -> None:
    stereo = np.stack([samples, np.roll(samples, 220) * 0.95], axis=1)
    pcm = (stereo * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def main() -> None:
    import argparse
    import shutil

    parser = argparse.ArgumentParser(
        description="Generate a demo library (synthesized music, made-up artists)."
    )
    parser.add_argument("folder", type=Path, help="where to write Artist/Album/NN Title.ext")
    parser.add_argument("--albums", type=int, default=len(ALBUMS), help=f"how many albums (1-{len(ALBUMS)})")
    parser.add_argument("--only", nargs="*", default=[], help="only these albums or artists (by name)")
    parser.add_argument("--seconds", type=float, default=0, help="length of every track (default: 2:30-3:45)")
    parser.add_argument(
        "--ffmpeg", default=shutil.which("ffmpeg"), help="FFmpeg for FLAC and MP3 (default: on PATH)"
    )
    args = parser.parse_args()
    root, ffmpeg = args.folder, args.ffmpeg
    rng = random.Random(42)  # noqa: S311 - repeatable generated music, not security
    chosen = [a for a in ALBUMS if not args.only or a["album"] in args.only or a["artist"] in args.only]
    for spec in chosen[: max(1, min(args.albums, len(chosen)))]:
        folder = root / spec["artist"] / spec["album"]
        folder.mkdir(parents=True, exist_ok=True)
        art = cover(spec)
        (folder / "cover.jpg").write_bytes(art)
        for number, title in enumerate(spec["tracks"], 1):
            seconds = args.seconds or rng.uniform(150, 225)
            ext = spec["format"] if ffmpeg else "wav"
            target = folder / f"{number:02d} {title.replace('?', '')}.{ext}"
            if target.exists():
                continue
            samples = make_track(spec, number, seconds, rng)
            if ffmpeg:
                tmp = folder / "tmp.wav"
                write_wav(tmp, samples)
                codec = ["-c:a", "flac"] if ext == "flac" else ["-c:a", "libmp3lame", "-q:a", "2"]
                subprocess.run(  # noqa: S603 - a fixed FFmpeg command line, no shell
                    [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(tmp), *codec, str(target)],
                               check=True)  # fmt: skip
                tmp.unlink()
            else:
                write_wav(target, samples)
            tag(target, ext, spec, number, title, art)
            lines = LYRICS.get(title)
            if lines:
                start = 12.0
                gap = (seconds * 0.8 - start) / len(lines)
                lrc = [
                    f"[{int((start + k * gap) // 60):02d}:{(start + k * gap) % 60:05.2f}]{line}"
                    for k, line in enumerate(lines)
                ]
                target.with_suffix(".lrc").write_text(chr(10).join(lrc) + chr(10), encoding="utf-8")
            print("made", target.relative_to(root), f"{seconds:.0f}s")


def tag(target: Path, ext: str, spec: dict, number: int, title: str, art: bytes) -> None:
    total = str(len(spec["tracks"]))
    if ext == "flac":
        tags = FLAC(target)
        tags.update({"title": title, "artist": spec["artist"], "albumartist": spec["artist"], "album": spec["album"],
                     "date": str(spec["year"]), "genre": spec["genre"], "tracknumber": str(number), "tracktotal": total})  # fmt: skip
        picture = Picture()
        picture.type, picture.mime, picture.data = 3, "image/jpeg", art
        tags.add_picture(picture)
        tags.save()
        return
    frames = [TIT2(encoding=3, text=title), TPE1(encoding=3, text=spec["artist"]), TPE2(encoding=3, text=spec["artist"]),
              TALB(encoding=3, text=spec["album"]), TDRC(encoding=3, text=str(spec["year"])),
              TCON(encoding=3, text=spec["genre"]), TRCK(encoding=3, text=f"{number}/{total}"),
              APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=art)]  # fmt: skip
    if ext == "wav":
        from mutagen.wave import WAVE

        wav = WAVE(target)
        wav.add_tags()
        for frame in frames:
            wav.tags.add(frame)
        wav.save()
        return
    tags = ID3()
    for frame in frames:
        tags.add(frame)
    tags.save(target)


if __name__ == "__main__":
    main()
