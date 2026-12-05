"""Sonara Quality (Phase 36), QS without a database: playback modes and their mapping onto the transcode qualities,
the listener's policy, the delivered-quality document, keeping the mode when an older player saves, preference
validation, and the stream facts of a lossy delivery."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from sonara.models import AudioFile, UserPreferences
from sonara.schemas.accounts import PreferencesIn
from sonara.services.library import transcode
from sonara.services.quality import playback


def _prefs(playback_prefs: dict[str, Any] | None) -> UserPreferences:
    return UserPreferences(user_id=uuid.uuid4(),
                           preferences={"playback": playback_prefs} if playback_prefs is not None else {})  # fmt: skip


@pytest.mark.parametrize(
    ("mode", "network", "metered", "expected"),
    [
        ("original", "local", False, "lossless"),
        ("original", "remote", True, "lossless"),  # never reduced
        ("highest_compatible", "local", False, "original"),
        ("highest_compatible", "remote", False, "original"),
        ("balanced", "local", False, "high"),
        ("balanced", "remote", False, "standard"),
        ("balanced", None, False, "high"),  # unknown network: as local
        ("data_saver", "local", False, "data_saver"),
        ("data_saver", "remote", False, "data_saver"),
        ("automatic", "local", False, "original"),
        ("automatic", "remote", False, "standard"),
        ("automatic", "local", True, "data_saver"),  # the client's metered hint
        ("automatic", "remote", True, "data_saver"),
        ("custom", "remote", True, None),  # the listener's own qualities
        (None, "local", False, None),
    ],
)
def test_modes_map_onto_the_existing_qualities(mode: str | None, network: str | None, metered: bool,
                                               expected: str | None) -> None:  # fmt: skip
    assert playback.mode_quality(mode, network, metered=metered) == expected


def test_every_mode_maps_to_a_real_transcode_quality() -> None:
    assert set(playback.ADAPTIVE_MODES) == {*playback.MODE_QUALITIES, "custom"}
    for local, remote in playback.MODE_QUALITIES.values():
        assert local in transcode.QUALITIES and remote in transcode.QUALITIES
    assert playback.METERED_QUALITY in transcode.QUALITIES
    assert playback.DEFAULT_MODE == "custom"  # nobody's playback changes until they choose a mode


def test_mode_of_reads_the_playback_preferences() -> None:
    assert playback.mode_of(None) == "custom"
    assert playback.mode_of(_prefs(None)) == "custom"
    assert playback.mode_of(_prefs({"quality_mode": "balanced"})) == "balanced"
    assert playback.mode_of(_prefs({"quality_mode": "turbo"})) == "custom"  # unknown: as unset
    assert playback.mode_of(UserPreferences(user_id=uuid.uuid4(), preferences={"playback": "x"})) == "custom"


def test_delivered_document_says_what_was_actually_sent() -> None:
    asset = uuid.uuid4()
    original = playback.delivered(playback.PlaybackChoice(asset), codec="flac", transcoded_quality=None,
                                  network="local", bit_depth=24, sample_rate_hz=96000, lossless=True)  # fmt: skip
    assert original == {"audio_file_id": str(asset), "codec": "flac", "lossless": True, "bit_depth": 24,
                        "sample_rate_hz": 96000, "transcoded": False, "quality": "original", "network": "local",
                        "fallback": False}  # fmt: skip
    lossy = playback.delivered(playback.PlaybackChoice(asset, fallback=True, fallback_reason="preferred_unreachable"),
                               codec="opus", transcoded_quality="standard", network="remote", bit_depth=24,
                               sample_rate_hz=48000, lossless=False)  # fmt: skip
    assert lossy["bit_depth"] is None  # a lossy delivery has no bit depth
    assert (lossy["transcoded"], lossy["quality"], lossy["fallback"], lossy["network"]) == (
        True, "standard", True, "remote")  # fmt: skip
    unknown = playback.delivered(playback.PlaybackChoice(asset), codec="mp3", transcoded_quality=None,
                                 network="elsewhere", lossless=False)  # fmt: skip
    assert unknown["network"] is None


def test_an_older_player_saving_keeps_the_mode() -> None:
    stored = {"playback": {"quality_mode": "balanced", "alternate_assets": False, "crossfade": 3}}
    older = {"playback": {"crossfade": 5}}
    assert playback.keep_mode(stored, older) == {
        "playback": {"crossfade": 5, "quality_mode": "balanced", "alternate_assets": False}
    }
    newer = {"playback": {"crossfade": 5, "quality_mode": "custom", "alternate_assets": True}}
    assert playback.keep_mode(stored, newer) == newer
    assert playback.keep_mode(None, older) == older
    assert playback.keep_mode(stored, {"theme": "x"}) == {"theme": "x"}


def test_preferences_validate_the_mode_and_the_switch() -> None:
    ok = PreferencesIn(preferences={"playback": {"quality_mode": "automatic", "alternate_assets": False}})
    assert ok.preferences["playback"]["quality_mode"] == "automatic"
    with pytest.raises(ValidationError, match="quality_mode"):
        PreferencesIn(preferences={"playback": {"quality_mode": "adaptive_hls"}})
    with pytest.raises(ValidationError, match="alternate_assets"):
        PreferencesIn(preferences={"playback": {"alternate_assets": "yes"}})


def test_stream_facts_of_a_lossy_delivery_say_nothing_lossless() -> None:
    audio = AudioFile(id=uuid.uuid4(), codec="flac", lossless=True, bit_depth=24, sample_rate_hz=96000)
    # a lossy delivery (a transcode of a FLAC) has no bit depth, no authenticity and is never "verified lossless";
    # no database is needed for that answer
    assert playback.stream_facts(None, audio, lossless=False) == {  # type: ignore[arg-type]
        "bit_depth": None, "authenticity": None, "verified_lossless": False}  # fmt: skip
