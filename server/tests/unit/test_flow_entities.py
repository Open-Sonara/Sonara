"""Sonara Flow entities without a database: lazy entity values, the audio quality rule, the field catalogue."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

from sonara.services.flow import expr, fields
from sonara.services.flow.entities import LazyDict, audio_quality
from sonara.services.flow.nodes import get
from sonara.services.modules.manifest import HOOK_EVENTS


def test_lazy_dict_computes_each_key_once_and_only_when_read() -> None:
    calls: list[str] = []

    def loader(name: str, value: Any) -> Any:
        def load() -> Any:
            calls.append(name)
            return value

        return load

    d = LazyDict({"title": "Song"}, {"bpm": loader("bpm", 120), "moods": loader("moods", ["calm"])})
    assert d["title"] == "Song" and calls == []
    assert "bpm" in d and calls == []  # membership doesn't load
    assert d.get("bpm") == 120 and d["bpm"] == 120 and calls == ["bpm"]
    assert d.get("missing", "x") == "x" and len(d) == 3
    # Looking at the whole dict loads the rest: iteration, items, JSON, expressions, equality.
    assert json.loads(json.dumps(d)) == {"title": "Song", "bpm": 120, "moods": ["calm"]}
    assert calls == ["bpm", "moods"]
    assert isinstance(d, dict) and dict(d) == d.materialize() == {
        "title": "Song",
        "bpm": 120,
        "moods": ["calm"],
    }
    assert expr.to_json(LazyDict({}, {"a": lambda: 1})) == {"a": 1}
    assert expr.evaluate("track.bpm", {"track": LazyDict({}, {"bpm": lambda: 99})}) == 99


def _audio(**kw: Any) -> Any:
    base = {
        "lossless": False,
        "bit_depth": None,
        "sample_rate_hz": 44100,
        "bitrate_kbps": None,
        "codec": "mp3",
    }
    return SimpleNamespace(**(base | kw))


def test_audio_quality_rule() -> None:
    assert audio_quality(None) is None
    assert (
        audio_quality(_audio(lossless=True, codec="flac", bit_depth=24, sample_rate_hz=96000))
        == "hires_lossless"
    )
    assert (
        audio_quality(_audio(lossless=True, codec="flac", bit_depth=16, sample_rate_hz=96000))
        == "hires_lossless"
    )
    assert (
        audio_quality(_audio(lossless=True, codec="flac", bit_depth=16, sample_rate_hz=44100)) == "lossless"
    )
    assert audio_quality(_audio(bitrate_kbps=320)) == "high_lossy"
    assert audio_quality(_audio(bitrate_kbps=192)) == "low_lossy"
    assert audio_quality(_audio(bitrate_kbps=192, codec="opus")) == "high_lossy"
    assert audio_quality(_audio(bitrate_kbps=128, codec="aac")) == "low_lossy"
    assert audio_quality(_audio()) is None  # lossy without a known bitrate


def test_field_catalogue_covers_the_spec() -> None:
    ids = {f["id"] for f in fields.catalogue()}
    spec = {
        "track.title", "track.artist", "track.album", "track.genre", "track.subgenre", "track.mood", "track.language",
        "track.release_year", "track.version_types", "track.explicit", "track.tags", "track.bpm", "track.key",
        "track.duration", "track.codec", "track.bitrate", "track.sample_rate", "track.bit_depth", "track.file_size",
        "track.audio_quality", "track.fingerprint_confidence", "track.metadata_confidence", "track.exists_locally",
        "track.original_exists", "track.has_music_video", "track.has_duplicates", "track.album_complete",
        "track.playlist_ids", "track.library_root_id", "track.missing_metadata", "listening.play_count",
        "listening.skip_count", "listening.last_played", "listening.favorite", "listening.rating",
        "listening.listened_time", "listening.top_artist", "system.free_bytes", "system.download_queue",
        "system.worker_available", "system.available_providers", "system.time_of_day", "system.day_of_week",
        "user.permissions",
    }  # fmt: skip
    assert spec <= ids
    by_id = {f["id"]: f for f in fields.catalogue()}
    assert (
        by_id["track.playlist_ids"]["entity"] == "playlist" and by_id["track.playlist_ids"]["type"] == "list"
    )
    assert by_id["track.library_root_id"]["entity"] == "library_root"
    assert by_id["track.title"]["subject"] == "track" and by_id["system.free_bytes"]["subject"] is None
    assert [o["value"] for o in by_id["track.audio_quality"]["options"]] == ["hires_lossless", "lossless",
                                                                              "high_lossy", "low_lossy"]  # fmt: skip
    assert {o["value"] for o in by_id["track.missing_metadata"]["options"]} == {"title", "artist", "album", "year",
                                                                                 "genre", "artwork"}  # fmt: skip
    for spec_field in by_id.values():
        assert spec_field["operators"] == list(fields.OPERATORS[spec_field["type"]])


def test_every_event_has_a_described_trigger() -> None:
    from sonara.services.flow.nodes.triggers import EVENTS

    assert [e for e in HOOK_EVENTS if e not in EVENTS] == []
    for event_type, info in EVENTS.items():
        assert event_type in HOOK_EVENTS, event_type
        assert info.label and info.description and info.group in ("Library", "Acquisition", "Playback", "User",
                                                                   "System", "Collections", "Quality", "Watch",
                                                                   "Migration", "Vault", "Time Machine",
                                                                   "Blend", "Insights", "Visualizer")  # fmt: skip
        node = get(f"trigger.{event_type}")
        assert node is not None and node.label == info.label
    liked = {p.path for p in get("trigger.track.liked").produces}  # type: ignore[union-attr]
    assert {"track_id", "track.title", "track.play_count", "user.name", "event.at"} <= liked
    removed = {p.path for p in get("trigger.track.removed").produces}  # type: ignore[union-attr]
    assert "title" in removed and "track.title" not in removed  # it's gone: no entity fields
