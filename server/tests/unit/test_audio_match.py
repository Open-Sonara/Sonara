"""Phase 33: tempo- and pitch-adjusted audio comparison (FFmpeg-generated audio; skipped without FFmpeg)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest

from sonara.services.versions import audio_match as am
from tests.audio import music_like, write_wav


def test_plans_from_the_analysis() -> None:
    # 25 % faster by tempo and by length: one speed (the two agree), resampled first, then time-stretched.
    plans = am.plans(1.25, 0.8, 4.0)
    assert [(p.kind, p.ratio) for p in plans] == [("resample", 1.25), ("stretch", 1.25)]
    # The same tempo but a different length is an edit, not a speed change.
    assert am.plans(1.01, 0.8, 0.0) == []
    # The same length in another key: a pitch shift (up to four semitones either way).
    assert [(p.kind, p.semitones) for p in am.plans(1.0, 1.0, 3.0)] == [("pitch", 3.0)]
    assert [(p.kind, p.semitones) for p in am.plans(None, 1.01, 10.0)] == [("pitch", -2.0)]
    assert am.plans(None, 1.0, 6.0) == []
    # Implausible ratios (an octave error in the tempo) are ignored.
    assert am.plans(2.0, None, None) == []
    assert am.kind_of(am.Transform("resample", 1.25)) == "nightcore"
    assert am.kind_of(am.Transform("resample", 0.8)) == "daycore"
    assert am.kind_of(am.Transform("stretch", 1.2)) == "sped_up"
    assert am.kind_of(am.Transform("pitch", 1.0, 2.0)) is None


def test_filters_are_numbers_only() -> None:
    assert am.Transform("resample", 1.25).filter() == "aresample=44100,asetrate=35280,aresample=11025"
    assert am.Transform("stretch", 1.25).filter() == "atempo=0.800000,aresample=11025"
    assert "asetrate=37084" in am.Transform("pitch", 1.0, 3.0).filter()
    args = am.command("ffmpeg", Path("a b.mp3"), seconds=10.0, audio_filter="atempo=0.800000")
    assert args[args.index("-i") + 1] == "a b.mp3" and args[args.index("-af") + 1] == "atempo=0.800000"


def encode(binary: str, source: Path, target: Path, audio_filter: str) -> Path:
    """An MP3 of ``source`` changed by an FFmpeg filter (the way an edit channel makes a nightcore edit)."""
    subprocess.run(  # noqa: S603 - fixed arguments
        [binary, "-y", "-loglevel", "error", "-i", str(source), "-af", audio_filter, "-codec:a", "libmp3lame",
         "-b:a", "128k", str(target)], check=True)  # fmt: skip
    return target


@pytest.fixture(scope="module")
def songs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    binary = am.ffmpeg_binary()
    if binary is None:
        pytest.skip("FFmpeg is not installed")
    folder = tmp_path_factory.mktemp("audio_match")
    original = write_wav(folder / "original.wav", music_like(1))
    other = write_wav(folder / "other.wav", music_like(2))
    nightcore = "asetrate=44100*1.25,aresample=44100"
    return {
        "original": original,
        "other": other,
        "nightcore": encode(binary, original, folder / "nightcore.mp3", nightcore),
        "daycore": encode(binary, original, folder / "daycore.mp3", "asetrate=44100*0.8,aresample=44100"),
        "sped_up": encode(binary, original, folder / "sped_up.mp3", "atempo=1.2"),
        "pitched": encode(binary, original, folder / "pitched.mp3",
                          "asetrate=44100*1.189207,aresample=44100,atempo=0.840896"),
        "other_nightcore": encode(binary, other, folder / "other_nightcore.mp3", nightcore),
        "silence": write_wav(folder / "silence.wav", np.zeros(44100 * 30)),
    }  # fmt: skip


def test_a_sped_up_edit_matches_its_original(songs: dict[str, Path]) -> None:
    nightcore = am.compare_paths(songs["nightcore"], songs["original"], am.Transform("resample", 1.25))
    assert nightcore.score >= am.MATCH + 0.15 and abs(nightcore.offset_s) < 0.5
    # A slightly wrong ratio (the tempo is measured, not known) still matches.
    assert (
        am.compare_paths(songs["nightcore"], songs["original"], am.Transform("resample", 1.26)).score
        >= am.MATCH
    )
    daycore = am.compare_paths(songs["daycore"], songs["original"], am.Transform("resample", 0.8))
    assert daycore.score >= am.MATCH + 0.15
    stretched = am.compare_paths(songs["sped_up"], songs["original"], am.Transform("stretch", 1.2))
    assert stretched.score >= am.MATCH + 0.1
    pitched = am.compare_paths(songs["pitched"], songs["original"], am.Transform("pitch", 1.0, 3.0))
    assert pitched.score >= am.MATCH + 0.1
    best = am.compare_best(songs["nightcore"], songs["original"], am.plans(1.25, 0.8, 4.0))
    assert best.transform.kind == "resample" and best.score >= am.MATCH + 0.15


def test_unrelated_audio_does_not_match(songs: dict[str, Path]) -> None:
    for name in ("other_nightcore", "other"):
        result = am.compare_paths(songs[name], songs["original"], am.Transform("resample", 1.25))
        assert result.score < am.MATCH, name
    # The wrong kind of change doesn't line up either.
    assert (
        am.compare_paths(songs["nightcore"], songs["original"], am.Transform("stretch", 1.25)).score
        < am.MATCH
    )


def test_silence_is_never_compared(songs: dict[str, Path]) -> None:
    with pytest.raises(am.CompareError):
        am.compare_paths(songs["silence"], songs["silence"], am.Transform("stretch", 1.0001))
